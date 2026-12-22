"""Kill test: does 99% one-day margin on Kalshi event contracts need close to full collateral?

    /usr/bin/python3 margin_kill_test.py --selftest   # offline check on synthetic data
    /usr/bin/python3 margin_kill_test.py              # pull (resumable), then print the verdict
    /usr/bin/python3 margin_kill_test.py --no-pull    # verdict from margin_data/ only, e.g. pulled on another machine

Each window holds one contract for 24h. The loss is the adverse move in the mark, as a share of the most that side
can lose. Margin by side and cost is the larger of the 99th percentile and the average of the worst 2.5% (expected
shortfall), fitted on the earlier half of events and scored on the later half. The percentile alone ignores jumps rarer
than 1 day in 100, however bad they are.

Rules fixed 2026-12-22, before any candles were pulled. Scope: more than 30 days to the scheduled close, side costs
10c to 90c. Intervals are 95%, resampling whole events.
    KILL      collateral released is below 20% (upper bound)
    SURVIVES  collateral released is at least 50% (lower bound) and test breaches are at most 2%
    UNCLEAR   anything else, or fewer than 100 events in either half

--event-test adds margin for scheduled events: full collateral on the windows around a day known in advance (see
event_days). Rules fixed 2026-12-22, before the markets it is scored on were pulled. Fit on every window that starts
before 2026-01-01; score later windows of markets the kill test never used; same scope as above.
    99% COVERAGE   MET if the upper bound of the breach rate is at most 1%, MISSED if the lower bound is above 1%,
                   otherwise TOO CLOSE TO CALL
    EVENT MARGIN   HELPS if the interval for the drop in breach rate is above zero

--move-test adds margin after big moves on top of event margin. When a contract's price has ranged more than 5c, or more
than 10c, over the past 3 days, its margin is refitted on windows like that and never drops below the everyday level.
Designed on the 1,274 markets above; rules fixed 2026-12-22, before pulling the markets it is scored on, which come from
series those tests never sampled. Fit on the 1,274 markets' windows before 2026-01-01; score later windows.
If 1,500 series give fewer than 1,000 long-dated markets, pull more series before scoring, never after.
    99% COVERAGE   as above
    MOVE MARGIN    HELPS if it breaches less often than a flat raise on every contract that holds the same total
                   collateral (interval for the difference above zero)
"""
import argparse
import gzip
import json
import os
import random
import re
import sys
import urllib.error
import urllib.request
from bisect import bisect_left, bisect_right
from urllib.parse import quote

try:
    import numpy as np
except ImportError:
    np = None  # pulling needs only the standard library; the analysis needs numpy

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "kalshi-listing-study"))
import fetch as K  # noqa: E402  rate-limited GET with retries, plus the cached sample of settled markets

DATA = os.path.join(HERE, "margin_data")
CATS = {"Economics", "Elections", "Financials", "Politics"}  # Klear's filing excludes sports, culture and mentions
DAY = 86400
RPS = 12
TIGHT = 0.10  # widest spread whose mid counts as a mark

MOVES = ((0.05, 0.10), (0.10, 1.0))  # 3-day price ranges that raise margin

# Event days known in advance. State primaries and runoffs 2026: fec.gov/resources/cms-content/documents/2026pdates.pdf
# (as of 2026-05-18, so a few late moves by states are included). Kalshi's own occurrence and expected-expiration
# fields are not used: some are rewritten after the fact.
GENERALS = ("20241105", "20251104", "20261103")
PRIMARIES = {
    "Alabama AL": "0519 0616 0811", "Alaska AK": "0818", "Arizona AZ": "0721", "Arkansas AR": "0303 0331",
    "California CA": "0602", "Colorado CO": "0630", "Connecticut CT": "0811", "Delaware DE": "0915",
    "Florida FL": "0818", "Georgia GA": "0519 0616", "Hawaii HI": "0808", "Idaho ID": "0519", "Illinois IL": "0317",
    "Indiana IN": "0505", "Iowa IA": "0602", "Kansas KS": "0804", "Kentucky KY": "0519", "Louisiana LA": "0516 0627 1212",
    "Maine ME": "0609", "Maryland MD": "0623", "Massachusetts MA": "0901", "Michigan MI": "0804", "Minnesota MN": "0811",
    "Mississippi MS": "0310 0407", "Missouri MO": "0804", "Montana MT": "0602", "Nebraska NE": "0512", "Nevada NV": "0609",
    "New Hampshire NH": "0908", "New Jersey NJ": "0602", "New Mexico NM": "0602", "New York NY": "0623",
    "North Carolina NC": "0303 0512", "North Dakota ND": "0609", "Ohio OH": "0505", "Oklahoma OK": "0616 0825",
    "Oregon OR": "0519", "Pennsylvania PA": "0519", "Rhode Island RI": "0909", "South Carolina SC": "0609 0623",
    "South Dakota SD": "0602 0728", "Tennessee TN": "0806", "Texas TX": "0303 0526", "Utah UT": "0623", "Vermont VT": "0811",
    "Virginia VA": "0804", "Washington WA": "0804", "West Virginia WV": "0512", "Wisconsin WI": "0811", "Wyoming WY": "0818"}
MONTHS = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()


def pick_markets(d=os.path.join(K.DATA, "series")):
    """One random market per event. Actual life is not filtered: that would drop the early jumps we need to see."""
    by = {}
    for f in sorted(os.listdir(d)):
        with open(os.path.join(d, f)) as fh:
            for m in json.load(fh):
                if m["category"] in CATS and m["close_ts"] - m["open_ts"] > DAY:
                    by.setdefault(m["event"], []).append(m)
    r = random.Random(7)
    return [r.choice(by[e]) for e in sorted(by)]


def pull_fresh_series(d, n=1500):
    """Sample settled markets from n series the listing study never touched, into d."""
    os.makedirs(d, exist_ok=True)
    seen = set(os.listdir(os.path.join(K.DATA, "series")))
    todo = [s for s in K.get("/series", RPS)["series"] if s.get("category") in CATS and s.get("frequency") not in K.SKIP_FREQ
            and K.fname(s["ticker"]) + ".json" not in seen]
    todo.sort(key=lambda s: s["ticker"])
    random.Random(7).shuffle(todo)  # shuffle then cut, so a larger n only adds series
    todo = todo[:n]

    def one(s):
        p = os.path.join(d, K.fname(s["ticker"]) + ".json")
        if not os.path.exists(p):
            K.write_atomic(p, K.sample_markets(s, 40, 500, 7, RPS))  # the listing study's own settings

    K.run(one, todo, "fresh series")


def add_schedule(ms, pull=True):
    """Set m['sched_ts'], the close a margin model would have known in advance.

    close_time is overwritten when a market closes early. Scheduled closes land on second :00 and early ones on any
    second, so an off-:00 close means early; its latest_expiration_time then stands in as a (late) schedule.
    """
    path, latest = os.path.join(DATA, "latest_expiration.json"), {}
    if os.path.exists(path):
        with open(path) as fh:
            latest = json.load(fh)
    for base in ("/historical/markets", "/markets") if pull else ():
        todo = [m["ticker"] for m in ms if len(latest.get(m["ticker"], ())) < 4]
        for i in range(0, len(todo), 50):
            q = quote(",".join(todo[i:i + 50]), safe=",")
            for x in K.paged(f"{base}?limit=1000&tickers={q}", "markets", RPS):
                exp = x.get("expected_expiration_time")
                latest[x["ticker"]] = [K.ts(x["latest_expiration_time"]), K.ts(exp) if exp else None,
                                       x.get("can_close_early"), f"{x.get('title')} | {x.get('rules_primary')}"]
    if pull:
        K.write_atomic(path, latest)
    out = [m for m in ms if m["ticker"] in latest]
    for m in out:
        on_time = int(m["close_ts"]) % 60 == 0
        m["latest"] = latest[m["ticker"]]
        m["sched_ts"] = m["close_ts"] if on_time else max(m["latest"][0], m["close_ts"])
    return out


def check_schedule(ms):
    """Print how far the early-close guess and the stand-in schedule can be trusted."""
    early = [m for m in ms if int(m["close_ts"]) % 60]
    on_time = [m for m in ms if int(m["close_ts"]) % 60 == 0]
    print(f"{len(ms)} markets have a schedule; {len(early)} look like early closes")
    print(f"  Kalshi allows early closing on {np.mean([bool(m['latest'][2]) for m in early]):.0%} of those (want ~100%)")
    late = [m["latest"][1] - m["close_ts"] > 2 * DAY for m in on_time if m["latest"][1]]
    print(f"  {np.mean(late):.0%} of the rest were expected to expire 2+ days after closing: missed early closes (want ~0%)")
    slack = [(m["latest"][0] - m["close_ts"]) / DAY for m in on_time]
    print(f"  latest expiration runs {np.median(slack):.0f} days past the scheduled close (median), "
          f"{np.quantile(slack, .9):.0f} (90th pct); if large, results are too harsh")


def fetch_candles(m):
    p = os.path.join(DATA, "candles", K.fname(m["ticker"]) + ".json.gz")
    if os.path.exists(p):
        return
    t = quote(m["ticker"])
    for base in (f"/historical/markets/{t}", f"/series/{quote(m['series'])}/markets/{t}"):
        rows, lo = [], int(m["open_ts"])
        try:
            while lo < m["close_ts"]:  # the API allows 5,000 periods per request
                hi = min(lo + 4900 * 3600, int(m["close_ts"]) + 3600)
                rows += K.get(f"{base}/candlesticks?start_ts={lo}&end_ts={hi}&period_interval=60", RPS)["candlesticks"]
                lo = hi
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            continue  # wrong side of the live/historical cutoff
        if rows:
            K.write_atomic(p, rows, gz=True)
            return
    raise RuntimeError(f"no candles for {m['ticker']}")


def event_days(m):
    """UTC midnights of the scheduled days this market was known to depend on when it was listed."""
    days = {f"20{y}{MONTHS.index(mon) + 1:02d}{d}" for y, mon, d in
            re.findall(rf"-(\d\d)({'|'.join(MONTHS)})(\d\d)(?!\d)", m["ticker"])}
    if m["category"] in ("Elections", "Politics"):
        text = m["latest"][3]
        codes = set(re.findall(r"\b([A-Z]{2})-(?:\d{1,2}|AL)\b", text))
        codes |= set(re.findall(r"(?:^KX|-)([A-Z]{2})(?:PRIMARY|GOV|SEN|HOUSE)", m["ticker"]))
        for state, dates in PRIMARIES.items():
            if state[-2:] in codes or re.search(rf"\b{state[:-3]}\b", text):
                days |= {"2026" + d for d in dates.split()} | set(GENERALS)
    if m["category"] == "Elections":
        days |= set(GENERALS)
    out = []
    for d in days:
        try:
            out.append(K.ts(f"{d[:4]}-{d[4:6]}-{d[6:]}T00:00:00Z"))
        except ValueError:
            pass  # a ticker that only looks like a date
    return out


def px(block, key="close"):
    """Price from a candle block; the live API names fields close_dollars, the historical one close."""
    v = (block or {}).get(key + "_dollars", (block or {}).get(key))
    return None if v is None else float(v)


def mark(c):
    """(mark, tight). Mid when the spread is tight, else the last trade held inside the spread."""
    b, a = px(c.get("yes_bid")), px(c.get("yes_ask"))
    b, a = 0.0 if b is None else b, 1.0 if a is None else a
    if a - b <= TIGHT + 1e-9:
        return (a + b) / 2, True
    p = px(c.get("price"))
    p = px(c.get("price"), "previous") if p is None else p
    return (None if p is None else min(max(p, b), a)), False


def windows(m, candles):
    """Back-to-back 24h windows as (days to scheduled close, days to actual close, entry mark, exit mark, start, event,
    price range over the 3 days before entry).

    A window is an event window if it touches noon UTC of a scheduled day to the following midnight a day later, which
    covers US morning data releases and election-night counting.
    """
    qs = sorted((c["end_period_ts"],) + mark(c) for c in candles)
    qs = [q for q in qs if q[1] is not None]
    times, out, t = [q[0] for q in qs], [], m["open_ts"] + DAY
    while t < m["close_ts"]:
        i = bisect_right(times, t) - 1
        if i >= 0 and qs[i][2]:  # only open positions where there is a real two-sided market
            done = m["close_ts"] <= t + DAY
            end = float(m["result"] == "yes") if done else qs[bisect_right(times, t + DAY) - 1][1]
            event = any(t < d + 2 * DAY and t + DAY > d + DAY / 2 for d in m.get("event_days", ()))
            past = [q[1] for q in qs[bisect_left(times, t - 3 * DAY):i + 1] if q[2]] or [0]
            out.append(((m["sched_ts"] - t) / DAY, (m["close_ts"] - t) / DAY, qs[i][1], end, t, event, max(past) - min(past)))
        t += DAY
    return out


def to_rows(per_market):
    """Columns: event number (in opening order), side (0 yes, 1 no), max loss, loss, tau scheduled, tau actual, start, event,
    3-day price range."""
    rows = []
    for e, ws in enumerate(per_market):
        for sched, actual, p0, p1, *rest in ws:
            rows.append((e, 0, p0, max(0.0, p0 - p1), sched, actual, *rest))
            rows.append((e, 1, 1 - p0, max(0.0, p1 - p0), sched, actual, *rest))
    return np.array(rows, float).reshape(-1, 9)


def margin(x):
    """Larger of the 99th percentile and the mean of the worst 2.5%."""
    x = np.sort(x)
    return float(max(np.quantile(x, 0.99, method="higher"), x[-int(np.ceil(0.025 * len(x))):].mean()))


def required(train, test, event=False, move=False):
    """Margin for each test row as a share of its maximum loss, fitted on train."""
    if event:  # event windows post full collateral, so they no longer shape the everyday margin
        train = train[train[:, 7] == 0]
    need = np.ones(len(test))  # full collateral wherever train has nothing to say
    for side in (0, 1):
        for lo, hi in ((0.1, 0.5), (0.5, 0.91)):
            a, b = [(r[:, 1] == side) & (r[:, 2] >= lo) & (r[:, 2] < hi) for r in (train, test)]
            if not a.any():
                continue
            need[b] = base = margin(train[a, 3] / train[a, 2])
            for m0, m1 in MOVES if move else ():  # after a big move, raise margin; never go below the everyday level
                u, v = [x & (r[:, 8] > m0) & (r[:, 8] <= m1) for x, r in ((a, train), (b, test))]
                need[v] = max(base, margin(train[u, 3] / train[u, 2])) if u.sum() >= 100 else 1
    if event:
        need[test[:, 7] == 1] = 1
    return need


def flat_raise(need, test, held):
    """Scale every margin by one factor (capped at full collateral) until it holds the same total collateral."""
    lo, hi = 1.0, 50.0
    for _ in range(40):
        k = (lo + hi) / 2
        lo, hi = (k, hi) if (np.minimum(1, need * k) * test[:, 2]).sum() < held else (lo, k)
    return np.minimum(1, need * hi)


def grade(need, test):
    """(collateral released, breach rate, mean loss share on a breach, share of events breached)."""
    held = need * test[:, 2]
    hit = test[:, 3] > held + 1e-9
    severity = float((test[hit, 3] / test[hit, 2]).mean()) if hit.any() else 0.0
    return 1 - held.sum() / test[:, 2].sum(), float(hit.mean()), severity, len(set(test[hit, 0])) / len(set(test[:, 0]))


def score(train, test, event=False):
    return grade(required(train, test, event), test)


def in_scope(rows, tau_col=4):
    return rows[(rows[:, tau_col] > 30) & (rows[:, 2] >= 0.1 - 1e-9) & (rows[:, 2] <= 0.9 + 1e-9)]


def judge(rows, tau_col=4, reps=300):
    r = in_scope(rows, tau_col)
    events = np.unique(r[:, 0])
    halves = events[: len(events) // 2], events[len(events) // 2:]
    if len(halves[0]) < 100:
        return f"UNCLEAR: only {len(events)} events in scope"
    by = {e: r[r[:, 0] == e] for e in events}
    train, test = [np.concatenate([by[e] for e in h]) for h in halves]
    released, breach, severity, hit_events = score(train, test)
    g = np.random.default_rng(7)
    boot = [score(*[np.concatenate([by[e] for e in g.choice(h, len(h))]) for h in halves])[0] for _ in range(reps)]
    lo, hi = np.quantile(boot, [0.025, 0.975])
    word = "KILL" if hi < 0.20 else "SURVIVES" if lo >= 0.50 and breach <= 0.02 else "UNCLEAR"
    return (f"{word}: collateral released {released:.0%} (95% CI {lo:.0%} to {hi:.0%}), test breach rate {breach:.2%}, "
            f"{len(events)} events, {len(r) // 2} windows\n          when margin was breached, the average loss was "
            f"{severity:.0%} of the maximum; {hit_events:.0%} of test events had a breach")


def event_test(rows, used, reps=300):
    """`used` holds the event numbers the kill test already looked at."""
    r, split = in_scope(rows), K.ts("2026-01-01T00:00:00Z")
    train = r[r[:, 6] < split]
    test = r[(r[:, 6] >= split) & ~np.isin(r[:, 0], list(used))]
    halves = [[x[x[:, 0] == e] for e in np.unique(x[:, 0])] for x in (train, test)]
    g = np.random.default_rng(7)
    boot = []
    for _ in range(reps):
        a, b = [np.concatenate([h[i] for i in g.integers(0, len(h), len(h))]) for h in halves]
        boot.append(score(a, b)[:2] + score(a, b, True)[:2])
    boot = np.array(boot)
    lo, hi = np.quantile(boot, [0.025, 0.975], axis=0)
    plain, ev = score(train, test), score(train, test, True)
    print(f"\nfit on {len(halves[0])} events, scored on {len(halves[1])} unused ones "
          f"({len(test) // 2} windows, {test[:, 7].mean():.1%} around scheduled events)")
    for name, x, i in (("without event margin", plain, 0), ("with event margin", ev, 2)):
        print(f"{name:<21} released {x[0]:.0%} ({lo[i]:.0%} to {hi[i]:.0%}), breaches {x[1]:.2%} ({lo[i + 1]:.2%} to "
              f"{hi[i + 1]:.2%}), average loss on a breach {x[2]:.0%}, events breached {x[3]:.0%}")
    dlo, dhi = np.quantile(boot[:, 1] - boot[:, 3], [0.025, 0.975])
    print(f"99% COVERAGE: {'MET' if hi[3] <= .01 else 'MISSED' if lo[3] > .01 else 'TOO CLOSE TO CALL'}")
    print(f"EVENT MARGIN: {'HELPS' if dlo > 0 else 'NO CLEAR HELP'}, breach rate down {plain[1] - ev[1]:.2%} ({dlo:.2%} to {dhi:.2%})")


def move_test(rows, used, reps=1000):
    r, split = in_scope(rows), K.ts("2026-01-01T00:00:00Z")
    old = np.isin(r[:, 0], list(used))
    train, test = r[old & (r[:, 6] < split)], r[~old & (r[:, 6] >= split)]
    halves = [[x[x[:, 0] == e] for e in np.unique(x[:, 0])] for x in (train, test)]

    def three(a, b):
        plain, move = required(a, b, True), required(a, b, True, True)
        return [grade(n, b) for n in (plain, move, flat_raise(plain, b, (move * b[:, 2]).sum()))]

    g = np.random.default_rng(7)
    boot = np.array([[x[:2] for x in three(*[np.concatenate([h[i] for i in g.integers(0, len(h), len(h))]) for h in halves])]
                     for _ in range(reps)])
    lo, hi = np.quantile(boot, [0.025, 0.975], axis=0)
    point = three(train, test)
    print("\nmargin as a share of the most each side can lose: everyday / after a 5-10c range / after more than 10c")
    for side, name in ((0, "yes"), (1, "no")):
        for cost in (0.3, 0.7):
            probe = np.array([[0, side, cost, 0, 0, 0, 0, 0, x] for x in (0, 0.07, 0.2)])
            levels = " / ".join(f"{v:.0%}" for v in required(train, probe, True, True))
            print(f"  {name:<3} costing {'10-50c' if cost < 0.5 else '50-90c'}: {levels}")
    print(f"\nfit on {len(halves[0])} events, scored on {len(halves[1])} from unseen series ({len(test) // 2} windows, "
          f"{(test[:, 8] > MOVES[0][0]).mean():.0%} after a move over 5c)")
    for i, name in enumerate(("event margin only", "event + move margin", "event + flat raise")):
        x = point[i]
        print(f"{name:<20} released {x[0]:.0%} ({lo[i, 0]:.0%} to {hi[i, 0]:.0%}), breaches {x[1]:.2%} ({lo[i, 1]:.2%} to "
              f"{hi[i, 1]:.2%}), average loss on a breach {x[2]:.0%}, events breached {x[3]:.0%}")
    dlo, dhi = np.quantile(boot[:, 2, 1] - boot[:, 1, 1], [0.025, 0.975])
    print(f"99% COVERAGE: {'MET' if hi[1, 1] <= .01 else 'MISSED' if lo[1, 1] > .01 else 'TOO CLOSE TO CALL'}")
    print(f"MOVE MARGIN: {'HELPS' if dlo > 0 else 'NO CLEAR HELP'}, breach rate {point[2][1] - point[1][1]:.2%} below a flat "
          f"raise ({dlo:.2%} to {dhi:.2%})")


def table(rows):
    print(f"\n{'days to scheduled close':<24}{'side':<5}{'cost':<8}{'events':>7}{'windows':>9}{'margin':>12}{'lost >=90%':>12}")
    for name, lo, hi in (("7 or less", -1, 7), ("7 to 30", 7, 30), ("over 30", 30, 1e9)):
        for side in (0, 1):
            for c0, c1 in ((0, .1), (.1, .5), (.5, .9), (.9, 1.01)):
                r = rows[(rows[:, 4] > lo) & (rows[:, 4] <= hi) & (rows[:, 1] == side) & (rows[:, 2] > max(c0, 0)) &
                         (rows[:, 2] >= c0) & (rows[:, 2] < c1)]
                if len(r):
                    f = r[:, 3] / r[:, 2]
                    print(f"{name:<24}{('yes', 'no')[side]:<5}{f'{c0:.0%}-{min(c1, 1):.0%}':<8}{len(np.unique(r[:, 0])):>7}"
                          f"{len(r):>9}{margin(f):>12.0%}{(f >= .9).mean():>12.2%}")


def selftest():
    def candle(ts, b, a, last=None, live=False):
        s = "_dollars" if live else ""
        return {"end_period_ts": ts, "yes_bid": {"close" + s: b}, "yes_ask": {"close" + s: a},
                "price": {"close" + s: last, "previous" + s: None}}

    assert mark(candle(0, "0.49", "0.51")) == mark(candle(0, "0.49", "0.51", live=True)) == (0.5, True)
    assert mark(candle(0, "0.20", "0.90", "0.95")) == (0.9, False) and mark(candle(0, None, None)) == (None, False)

    # settles yes at day 10.5 of a 100-day schedule: only the last window loses, and only for the no side
    m = {"open_ts": 0, "close_ts": 10.5 * DAY, "sched_ts": 100 * DAY, "result": "yes"}
    ws = windows(m, [candle(h * 3600, "0.49", "0.51") for h in range(1, 252)])
    r = to_rows([ws])
    assert len(ws) == 10 and ws[-1] == (90.0, 0.5, 0.5, 1.0, 10 * DAY, False, 0.0), ws[-1]
    assert r[r[:, 1] == 0][:, 3].max() == 0 and (r[r[:, 1] == 1][:, 3] > 0).sum() == 1

    def fake(jump, seed):  # 300 markets, 60 daily windows each; `jump` = daily chance of settling outright
        g, out = np.random.default_rng(seed), []
        for _ in range(300):
            p, ws = g.uniform(.2, .8), []
            for d in range(60):
                hit = g.random() < jump
                q = float(g.random() < p) if hit else float(np.clip(p + g.normal(0, .01), .1, .9))
                ws.append((100.0 - d, 60.0 - d, p, q, d * DAY, False, 0.0))
                if hit:
                    break
                p = q
            out.append(ws)
        return to_rows(out)

    assert judge(fake(0, 1), reps=50).startswith("SURVIVES"), judge(fake(0, 1), reps=50)
    assert judge(fake(.06, 2), reps=50).startswith("KILL"), judge(fake(.06, 2), reps=50)
    calm, jumpy = [score(r, r) for r in (fake(0, 1), fake(.01, 3))]  # rare jumps must cost margin, not vanish
    assert calm[0] - jumpy[0] > .1 and jumpy[2] > .4, (calm, jumpy)
    assert judge(fake(0, 1)[:2000], reps=5).startswith("UNCLEAR")

    dated = {"ticker": "KXVOTE-26JAN18-16", "category": "Elections", "latest": [0, 0, True, "Who wins IL-14? | the 2026 race"]}
    days = {K.ts(f"{d}T00:00:00Z") for d in ("2026-01-18", "2026-03-17", "2024-11-05", "2025-11-04", "2026-11-03")}
    assert set(event_days(dated)) == days
    assert event_days(dict(dated, category="Economics", ticker="KXCPI-26JAN-T3")) == []
    r = fake(0, 1)
    r[::50, 3], r[::50, 7] = r[::50, 2], 1  # total losses, all on flagged days
    assert score(r, r)[0] < score(r, r, True)[0] and score(r, r, True)[1] <= .01
    r = fake(0, 1)
    r[::40, 3], r[::40, 8] = r[::40, 2] * .6, .2  # big losses, all after a big move: raise those and nothing else
    n, base = required(r, r, True, True), required(r, r, True)
    assert (n[r[:, 8] > 0] >= .59).all() and (n[r[:, 8] == 0] == base[r[:, 8] == 0]).all()
    flat = flat_raise(base, r, (n * r[:, 2]).sum())
    assert abs((flat * r[:, 2]).sum() / (n * r[:, 2]).sum() - 1) < 1e-3 and grade(n, r)[1] <= grade(flat, r)[1]
    print("selftest ok")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--events", type=int, default=500, help="long-dated events to pull, about 1-2 requests each")
    ap.add_argument("--event-test", action="store_true", help="pull every long-dated event and score event margin")
    ap.add_argument("--move-test", action="store_true", help="score margin after big moves on series never sampled before")
    ap.add_argument("--no-pull", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if not a.no_pull:
        try:
            urllib.request.urlopen(K.B + "/exchange/status", timeout=8).close()
        except OSError as e:
            sys.exit(f"Can't reach Kalshi from this network ({e}). Nothing was pulled.")
    os.makedirs(os.path.join(DATA, "candles"), exist_ok=True)

    picks = pick_markets()
    known = {m["event"] for m in picks}
    if a.move_test:
        fresh_dir = os.path.join(DATA, "fresh_series")
        if not a.no_pull:
            pull_fresh_series(fresh_dir)
        picks += [m for m in pick_markets(fresh_dir) if m["event"] not in known]
    scheduled = add_schedule(picks, pull=not a.no_pull)
    ms = [m for m in scheduled if m["sched_ts"] - m["open_ts"] > 31 * DAY]
    first = random.Random(7).sample(ms, min(a.events, len(ms)))
    used = {m["ticker"] for m in (ms if a.move_test else first) if m["event"] in known}
    ms = ms if a.event_test or a.move_test else first
    if not a.no_pull:
        K.run(fetch_candles, ms, "candles")
    if np is None:
        return print("Pulled. No numpy here: copy margin_data/ to a machine that has it and run with --no-pull.")
    check_schedule(scheduled)

    per_market, seen, missing = [], set(), 0
    for m in sorted(ms, key=lambda m: m["open_ts"]):
        p = os.path.join(DATA, "candles", K.fname(m["ticker"]) + ".json.gz")
        if not os.path.exists(p):
            missing += 1
            continue
        if m["ticker"] in used:
            seen.add(len(per_market))
        m["event_days"] = event_days(m)
        with gzip.open(p, "rt") as fh:
            per_market.append(windows(m, json.load(fh)))
    rows = to_rows(per_market)
    print(f"{len(per_market)} markets loaded, {missing} missing" + (" (re-run to retry them)" if missing else ""))
    if a.event_test:
        return event_test(rows, seen)
    if a.move_test:
        return move_test(rows, seen)
    table(rows)
    print("\nVERDICT   " + judge(rows))
    print("for contrast, on days to the actual close (peeks at the future, too kind):\n          " + judge(rows, 5))


if __name__ == "__main__":
    main()
