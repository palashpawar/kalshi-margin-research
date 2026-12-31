# How much money should you have to put up for a Kalshi contract?

If you buy a Kalshi contract for 40 cents, you put up the full 40 cents, even if it won't settle for five months. Futures exchanges only ask for enough to cover a bad day. That's called margin.

Kalshi's clearinghouse has [filed a plan](https://www.cftc.gov/filings/orgrules/rules12082666544.pdf) to offer margin to institutions and other large traders. It was still waiting on approval when I wrote this, and the exact method is confidential. So I built a simple version from public prices to see how much money margin could free up and how often it would fall short.

## What I found

**Margin could free up about 73% of the money and still cover more than 99% of days.**

I tested it on 483 events from 2026 that I hadn't used to build it. A miss is a day when a contract lost more than its margin. Before the test, I set a goal of missing at most 1% of the time.

| | Misses | Money freed up |
|---|---|---|
| Basic margin plus scheduled dates | 1.11% | 76% |
| **With the price-swing rule added** | **0.75%** | **73%** |
| Raising everyone's margin instead | 0.93% | 73% |

The 95% range on the 0.75% is 0.63% to 0.89%, so all of it is under my goal. The price-swing rule also beat raising everyone's margin by the same total amount, so it puts the extra money in better places.

## How it works

1. **Start with past losses.** Margin covers 99% of past one-day losses. It also covers the average of the worst 2.5%, so rare big jumps count.
2. **Ask for the full amount around known dates,** like elections and primaries.
3. **Raise margin after big moves.** It goes up when the price has swung more than 5 cents in the last three days, and again past 10 cents.

I used hourly prices for settled markets on politics, elections, economics and finance. Each one traded at least 500 contracts and was scheduled to run for more than a month. I picked one market at random from each event, and I left out sports because Kalshi's plan does too.

I set the rules before scoring and scored each new one once. It's easy to keep adjusting a model until it looks good on data you've already seen.

## Limits

- **When it misses, it misses badly.** The average loss on those days was 58% of the most you could lose, and 72% of misses came after three quiet days.
- **It isn't above 99% everywhere.** Financial markets missed 1.28% of the time, and all markets missed 1.07% from September on.
- **It only covers some contracts:** more than 30 days from their scheduled close and priced from 10 to 90 cents. In my first test, contracts in their last week needed the full amount.
- **It isn't proven in a new time period.** The test markets were new, but they cover some of the same months as the data I built it on.
- **It leaves out the cost of closing a position** when few people are trading.

This isn't a trading strategy or Kalshi's model, and I'm not affiliated with Kalshi.

## Running it

You need Python 3.9 or newer and numpy. Kalshi's price data isn't in this repo, but the scripts pull it from the public API, and you don't need a key.

```bash
pip install numpy
python3 pm-project-research/margin_kill_test.py --selftest    # quick check, no data needed
python3 kalshi-listing-study/fetch.py                         # sample of settled markets, safe to stop once it starts on trades
python3 pm-project-research/margin_kill_test.py               # basic margin
python3 pm-project-research/margin_kill_test.py --event-test  # adds scheduled dates
python3 pm-project-research/margin_kill_test.py --move-test   # adds the price-swing rule
python3 pm-project-research/move_checks.py                    # misses by category and month
```

The `--move-test` download took about 40 minutes for me. Run it twice, because some requests fail the first time. Your numbers won't match mine exactly, since more markets have settled since I pulled the data on December 22, 2026.
