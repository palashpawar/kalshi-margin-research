# How much money should you have to put up for a Kalshi contract?

If you buy a Kalshi contract for 40 cents, you put up the full 40 cents. That's the most you can lose, so nobody ever has to chase you for more. But if the contract doesn't settle for five months, that money just sits there.

Futures exchanges don't work like that. They ask for enough to cover a bad day, which is called margin. Kalshi's clearinghouse has [filed a plan](https://www.cftc.gov/filings/orgrules/rules12082666544.pdf) to do the same for event contracts, but only for institutions and other large traders, and it was still waiting on approval when I wrote this. It aims to cover more than 99% of one-day moves, but the exact method and the test results are confidential. So I built a simple version from public price data to see how much money margin could free up and how often it would come up short.

## What I did

I used hourly prices for settled Kalshi markets on politics, elections, economics and finance. I left out sports because Kalshi's plan does too. I kept markets that traded at least 500 contracts and were scheduled to run for more than a month, and picked one at random from each event. Then I cut each market's life into 24-hour periods and measured how much the YES side and the NO side lost in each one.

The basic margin comes from past one-day losses. It has to cover 99% of them, and it also has to cover the average of the worst 2.5%, because a 99% rule on its own ignores rare jumps no matter how big they are.

Then I added two rules. Traders post the full amount around dates that were known in advance, like elections and primaries. And margin goes up when a contract's price has swung more than 5 cents in the last three days, then goes up again past 10 cents. Neither idea is new, and Kalshi's plan describes similar ones. What I wanted to know was how much they help.

I fixed the rules and the pass mark before scoring, and I scored each new rule once on markets I hadn't used to design it. It's really easy to keep adjusting a model until it looks good on data you've already seen.

## What I found

The final test covered 483 events in 2026. A miss is a day when a contract lost more than its margin.

| | Misses | Money freed up |
|---|---|---|
| Basic margin plus scheduled dates | 1.11% | 76% |
| With the price-swing rule added | 0.75% | 73% |
| Raising everyone's margin instead | 0.93% | 73% |

So margin could free up about 73% of the money and still cover more than 99% of days on average. The 95% range on that 0.75% is 0.63% to 0.89%.

The last row matters most. Raising margin always cuts misses, so beating the first row doesn't prove much. The price-swing rule also beat a flat increase that ties up the same amount of money, which means it's putting the extra margin in better places.

Election days weren't the main problem. In an earlier test, adding margin around scheduled dates only got rid of about one miss in seven.

## What it doesn't do

When the model misses, it misses badly. The average loss on those days was 58% of the most you could lose. And 72% of the misses came after three quiet days, so past prices gave no warning.

It's also not above 99% everywhere. Financial markets missed 1.28% of the time, and all markets together missed 1.07% of the time from September on.

These results are only for contracts more than 30 days from their scheduled close that cost between 10 and 90 cents. In my first test, contracts in their last week needed the full amount, so I wouldn't expect margin to free up much there. I also haven't included what it costs to close a position when few people are trading, but I'm recording order books now so I can add it. And while the test markets were new, they cover some of the same months as the data I designed the rules on, so I can't say yet that this holds up in a different period.

This isn't a trading strategy, and it doesn't tell you which contracts are good bets. It's my own estimate from public data. It isn't Kalshi's model, and I'm not affiliated with Kalshi.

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
