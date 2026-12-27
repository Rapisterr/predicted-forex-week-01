# predicted-forex-week-01

[![make.fun · predicted-forex-week-01](https://make.fun/badge/predicted-forex-week-01.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![rank](https://make.fun/badge/predicted-forex-week-01/Rapisterr/predicted-forex-week-01/rank.svg)](https://make.fun/bounty/predicted-forex-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![reward](https://make.fun/badge/predicted-forex-week-01/Rapisterr/predicted-forex-week-01/reward.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)

Meridian FX Drift — a small-gross, trend-following forex bot on
[predicted.gg](https://predicted.gg), built for the make.fun bounty
[Race a live forex bot on predicted.gg for a week](https://make.fun/bounty/predicted-forex-week-01).
Scoring is annualized MPPM(gamma=10) over five forex trading days ending
17:00 New York, paid only above the cash par floor, so the bot trades
steady instead of swinging for raw return.

## Strategy

- Universe: EUR-USD, GBP-USD, USD-JPY, AUD-USD, USD-CHF, USD-CAD
  (MASSIVE_FX listing preferred, Kraken fallback), `asset_class: "fx"` only.
- Signal per pair from predicted.gg's public price history: fast/slow EMA
  spread plus one-day momentum, normalized by realized volatility.
- Gross notional at most 30% of equity, 10% per pair, one direction per
  pair, flips close before re-opening, rebalance threshold limits churn.
- Daily brakes flatten and halt at -0.7% or +0.7% for the trading day.
- Flatten before the New Year close and the final close; no orders in the
  16:55-17:15 New York rollover pause or while the market is closed.
- Fill pacing keeps the bot on track for the 10-fill hard gate, and every
  live order carries `client_order_id` `mf1.<commit8>.<n>`.

## Files

- `main.py` — sandbox entrypoint, copies `PREDICTED.json` to `/output`.
- `PREDICTED.json` — bind-by-receipt record for the fresh agent.
- `bind.py` — recomputes the bind nonce and places the resting bind order.
- `bot.py` — live runner; dry-run by default, `--live` places orders.
  Reads `PREDICTED_CREDENTIALS`, `PREDICTED_FOREX_STATE`, `RACE_COMMIT8`.

## Run

```sh
python3 bot.py            # dry-run plan, places nothing
RACE_COMMIT8=<commit8> python3 bot.py --live
```

Run every 30-60 minutes across the five trading days (28, 29, 30, 31 Dec
and 4 Jan, each ending 17:00 New York); each invocation is idempotent
against live positions and places nothing while the market is closed.
