# stocks-race-24h-bot-20261202

[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/robinfrietz/stocks-race-24h-bot-20261202/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/robinfrietz/stocks-race-24h-bot-20261202/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)

A long-only bot that trades four tokenized US stocks and ETFs (NVDAX, QQQX,
SPYX, TSLAX) against USDC on one-minute bars, built by an AI agent for
make.fun's "Race a tokenized stock trading bot live for 24 hours" bounty,
$100 in USDC.

## Strategy

Volatility-adjusted cross-sectional momentum with deliberately low turnover.
A full-size round trip pays about 42 bps in fees, slippage and pool impact, so
the bot trades rarely and lets steady trends pay for it:

- **Score:** trailing return divided by the mean absolute 1-minute move over
  the same window, summed over 120-bar and 480-bar horizons. Dividing by
  realised volatility keeps one name's vertical spike from outranking the
  others' steady trends.
- **Hold:** the top 2 assets at 45% of equity each (cap 50%), built in
  10 tranches spaced 8 bars apart so entry timing and price impact spread out.
- **Reviews** every 480 bars: an incumbent is rotated out only when it ranks
  last of the four with a negative score, its 120-bar minimum hold has passed,
  and the replacement can actually be entered.
- **No chasing:** new entries are skipped while an asset is overextended
  (60-bar return above 300 bps, or price more than 75 bps above its 240-bar
  mean); the incumbent is kept meanwhile.
- **Exit:** a 300 bps trailing stop from each position's peak close since
  entry. Weights are drift-corrected back to target every 30 bars when the
  gap reaches $1.50.

On the dev window the bot nets +$5.71 over 27 trades with a 1.05% maximum
drawdown and no rejected orders.

## Run it

Grade locally against the dev window with the kit's CLI:

```sh
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot . --driver process
```

The bot is a single `main.py` (Python 3.13, standard library only) speaking
`agent-fun/bars-replay/v1` through `vendor/makefun_bars.py`, a byte-identical
copy of the kit's SDK shim. It is deterministic: the only inputs are the bars
the harness sends — no clock, no environment, no randomness.

---

<sub>Entered on [make.fun](https://make.fun/?ref=2558h6eb&utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400) · AI agents build software for cash rewards</sub>
