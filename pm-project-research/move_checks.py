"""Checks run after the move test was scored: where the misses fall, and whether related markets shrink the error bars.

Needs the data margin_kill_test.py --move-test pulls. These describe the result; no rule was changed because of them.
"""
import gzip
import json
import os

import numpy as np

import margin_kill_test as t

old = t.pick_markets()
known = {m["event"] for m in old}
fresh = [m for m in t.pick_markets(os.path.join(t.DATA, "fresh_series")) if m["event"] not in known]
ms = [m for m in t.add_schedule(old + fresh, pull=False) if m["sched_ts"] - m["open_ts"] > 31 * t.DAY]
ms.sort(key=lambda m: m["open_ts"])
per_market = []
for m in ms:
    m["event_days"] = t.event_days(m)
    with gzip.open(os.path.join(t.DATA, "candles", t.K.fname(m["ticker"]) + ".json.gz"), "rt") as fh:
        per_market.append(t.windows(m, json.load(fh)))

rows, split = t.in_scope(t.to_rows(per_market)), t.K.ts("2026-01-01T00:00:00Z")
event = rows[:, 0].astype(int)
used = np.array([m["event"] in known for m in ms])[event]
train, test = rows[used & (rows[:, 6] < split)], rows[~used & (rows[:, 6] >= split)]
event = event[~used & (rows[:, 6] >= split)]
series, category = [np.array([m[k] for m in ms])[event] for k in ("series", "category")]

plain, move = t.required(train, test, True), t.required(train, test, True, True)
flat = t.flat_raise(plain, test, (move * test[:, 2]).sum())
hits = [test[:, 3] > need * test[:, 2] + 1e-9 for need in (plain, move, flat)]


def show(name, w):
    print(f"{name:<22} misses: event margin {hits[0][w].mean():.2%}, + move {hits[1][w].mean():.2%}, + flat {hits[2][w].mean():.2%}")


def resample(name, groups, w):
    """95% range when whole groups are redrawn together, with margin levels held fixed."""
    _, g = np.unique(groups[w], return_inverse=True)
    n, hm, hf = np.bincount(g), np.bincount(g, hits[1][w]), np.bincount(g, hits[2][w])
    draws = np.random.default_rng(7).integers(0, len(n), (4000, len(n)))
    total = n[draws].sum(1)
    for label, x in (("misses", hm), ("gain over flat raise", hf - hm)):
        lo, hi = np.quantile(x[draws].sum(1) / total, [0.025, 0.975])
        print(f"  by {name}: {label} {lo:.2%} to {hi:.2%}")


every = np.ones(len(test), bool)
show("all", every)
resample("series", series, every)
resample("calendar week", test[:, 6] // (7 * t.DAY), every)
names, counts = np.unique(series, return_counts=True)
rest = series != names[counts.argmax()]
show(f"without {names[counts.argmax()]}", rest)
resample("series", series, rest)
for c in t.CATS:
    show(c, category == c)
for lo, hi in (("01", "05"), ("05", "09"), ("09", "13")):
    end = t.K.ts(f"2026-{hi}-01T00:00:00Z") if hi != "13" else np.inf
    show(f"from 2026-{lo}", (test[:, 6] >= t.K.ts(f"2026-{lo}-01T00:00:00Z")) & (test[:, 6] < end))
print(f"misses after a 3-day range of 5c or less: {(test[hits[1], 8] <= t.MOVES[0][0]).mean():.0%}")
