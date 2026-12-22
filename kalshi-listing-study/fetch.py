"""Pull a random sample of settled Kalshi markets plus each one's first-24h trades into data/.

Public API, no key. Safe to re-run: finished files are skipped, so an interrupted pull resumes.
"""
from __future__ import annotations

import argparse
import calendar
import gzip
import http.client
import json
import os
import random
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

B = "https://api.elections.kalshi.com/trade-api/v2"
DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
SKIP_FREQ = {"hourly", "fifteen_min"}  # intraday crypto/index ladders: model-priced, and millions of markets
WINDOW = 24 * 3600  # only the first day after listing is studied
MIN_LIFE = 6 * 3600  # skip markets that open and settle within hours
_lock, _slot = threading.Lock(), [0.0]


def ts(s: str) -> float:
    """Kalshi ISO time -> epoch seconds. The fraction is 5 or 6 digits, which 3.9's fromisoformat rejects."""
    base, _, frac = s.rstrip("Z").partition(".")
    return calendar.timegm(time.strptime(base, "%Y-%m-%dT%H:%M:%S")) + (float("0." + frac) if frac else 0.0)


def get(path: str, rps: float) -> dict:
    """GET with a global rate limit shared by all threads; retries 429/5xx/network errors."""
    for attempt in range(6):
        with _lock:
            now = time.time()
            slot = max(_slot[0], now)
            _slot[0] = slot + 1 / rps
        time.sleep(slot - now)
        try:
            req = urllib.request.Request(B + path, headers={"User-Agent": "research-script"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code != 429 and e.code < 500:
                raise
        except (OSError, http.client.HTTPException, ValueError):
            pass
        time.sleep(2 ** attempt)
    raise RuntimeError(f"gave up after retries: {path}")


def paged(path: str, key: str, rps: float):
    cur = ""
    while True:
        r = get(path + (f"&cursor={urllib.parse.quote(cur)}" if cur else ""), rps)
        yield from r.get(key) or []
        cur = r.get("cursor")
        if not cur:
            return


def write_atomic(path: str, obj, gz: bool = False) -> None:
    tmp = path + ".tmp"
    with (gzip.open(tmp, "wt") if gz else open(tmp, "w")) as f:
        json.dump(obj, f)
    os.replace(tmp, path)


def sample_markets(s: dict, per_series: int, min_volume: float, seed: int, rps: float) -> list:
    """Settled binary markets of one series (live + historical partitions), filtered, then sampled."""
    q = f"series_ticker={urllib.parse.quote(s['ticker'])}&limit=1000"
    seen = {}
    for path in (f"/markets?{q}&status=settled", f"/historical/markets?{q}"):
        for m in paged(path, "markets", rps):
            if m.get("result") not in ("yes", "no") or m.get("mve_collection_ticker") or m["ticker"].startswith("KXMVE"):
                continue
            o, c = ts(m["open_time"]), ts(m["close_time"])
            if float(m.get("volume_fp") or 0) < min_volume or c - o < MIN_LIFE:
                continue
            seen[m["ticker"]] = {
                "ticker": m["ticker"], "event": m["event_ticker"], "series": s["ticker"],
                "category": s.get("category"), "frequency": s.get("frequency"),
                "fee_multiplier": float(s.get("fee_multiplier", 1)), "open_ts": o, "close_ts": c,
                "result": m["result"], "volume": float(m["volume_fp"]),
            }
    ms = sorted(seen.values(), key=lambda m: m["ticker"])
    return random.Random(f"{seed}:{s['ticker']}").sample(ms, min(per_series, len(ms)))


def fetch_trades(m: dict, cutoff: float, rps: float) -> list:
    """[seconds since open, yes price, contracts, taker side] for the first WINDOW, block trades dropped."""
    lo, hi = int(m["open_ts"]), int(m["open_ts"] + WINDOW)
    q = f"ticker={urllib.parse.quote(m['ticker'])}&limit=1000&min_ts={lo}&max_ts={hi}"
    # trades created before the cutoff live in /historical even when the market settled after it
    bases = (["/historical/trades"] if lo < cutoff else []) + (["/markets/trades"] if hi >= cutoff else [])
    rows = {}
    for base in bases:
        for t in paged(f"{base}?{q}", "trades", rps):
            if not t.get("is_block_trade"):
                rows[t["trade_id"]] = [round(ts(t["created_time"]) - m["open_ts"], 3),
                                       float(t["yes_price_dollars"]), float(t["count_fp"]), t["taker_side"]]
    return sorted(rows.values())


def run(fn, items: list, label: str, workers: int = 8) -> None:
    failed = 0
    with ThreadPoolExecutor(workers) as ex:
        futs = [ex.submit(fn, x) for x in items]
        for i, f in enumerate(as_completed(futs), 1):
            try:
                f.result()
            except Exception as e:  # one bad market must not kill an hour-long pull; it retries next run
                failed += 1
                print(f"  {label} error: {e}", file=sys.stderr)
            if i % 250 == 0 or i == len(futs):
                print(f"{label}: {i}/{len(futs)} ({failed} failed)", flush=True)


def fname(ticker: str) -> str:
    return ticker.replace("/", "_")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--series", type=int, default=4000, help="series to scan, from a seeded shuffle of ~16k")
    ap.add_argument("--per-series", type=int, default=40, help="max markets sampled per series")
    ap.add_argument("--min-volume", type=float, default=500, help="min lifetime contracts traded")
    ap.add_argument("--rps", type=float, default=12, help="requests/second (Kalshi basic tier allows 20)")
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    for d in ("series", "trades"):
        os.makedirs(os.path.join(DATA, d), exist_ok=True)

    cutoff = ts(get("/historical/cutoff", a.rps)["trades_created_ts"])
    series = sorted((s for s in get("/series", a.rps)["series"] if s.get("frequency") not in SKIP_FREQ),
                    key=lambda s: s["ticker"])
    random.Random(a.seed).shuffle(series)  # shuffle + prefix: a bigger --series is a superset of a smaller one
    chosen = series[: a.series]

    def do_series(s):
        p = os.path.join(DATA, "series", fname(s["ticker"]) + ".json")
        if not os.path.exists(p):
            write_atomic(p, sample_markets(s, a.per_series, a.min_volume, a.seed, a.rps))

    run(do_series, chosen, "series")
    keep = {fname(s["ticker"]) + ".json" for s in chosen}
    markets = []
    for f in sorted(keep & set(os.listdir(os.path.join(DATA, "series")))):
        with open(os.path.join(DATA, "series", f)) as fh:
            markets += json.load(fh)
    print(f"{len(markets)} markets sampled", flush=True)

    def do_trades(m):
        p = os.path.join(DATA, "trades", fname(m["ticker"]) + ".json.gz")
        if not os.path.exists(p):
            write_atomic(p, fetch_trades(m, cutoff, a.rps), gz=True)

    run(do_trades, markets, "trades")


if __name__ == "__main__":
    main()
