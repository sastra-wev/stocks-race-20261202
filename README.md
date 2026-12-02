# Stocks Race 24h — tokenized-stock trading bot

[![Competition](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)
[![Rank](https://make.fun/badge/stocks-race-24h-20261202-0400/sastra-wev/stocks-race-20261202/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)
[![Reward](https://make.fun/badge/stocks-race-24h-20261202-0400/sastra-wev/stocks-race-20261202/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)

Entry for the make.fun competition
[stocks-race-24h-20261202-0400](https://make.fun/bounty/stocks-race-24h-20261202-0400):
a bot that trades four tokenized US stocks and ETFs (NVDAx, QQQx, SPYx and
TSLAx, as NVDAX / QQQX / SPYX / TSLAX) against USDC, minute by minute, in a
replay of their on-chain Raydium pool prices. Paper money only — every bot
starts with $1,000 and is ranked by net PnL after fees, slippage and price
impact.

## Strategy

A round trip costs roughly 35–45 bps all-in, so on a one-minute tape
activity is poison — the kit's own active baseline bots churn themselves
to a loss on the dev window. This bot behaves like a disciplined holder,
not a scalper:

- **Slow rotation:** every 120 bars it ranks the four symbols by their
  trailing 240-bar return and holds the top three whose return clears
  +0.1%, each at an equal share of a 93%-invested book.
- **Tranched execution:** rotation sells leave first and the buys follow
  once the sells have filled, so a buy is always funded by cash in hand.
  Orders are split into two halves one bar apart — fees are proportional
  to size, so splitting costs nothing and halves each fill's price
  impact.
- **Risk control:** between rebalances the bot only acts on a large
  weight drift (trim/top-up) or a catastrophe stop — a position that
  falls 2.5% under its entry close is sold whole, and the symbol sits
  out for two rebalance cycles.
- Fully deterministic: decisions are a pure function of the bars seen so
  far — no clock, no network, no randomness.

Local replay on the kit's frozen dev window (engine-faithful simulator,
two runs byte-identical): net PnL **+$11.80** on the $1,000 start, 25
filled trades, max drawdown 1.29%, $3.59 of fees. On a mirrored
(falling) copy of the same window it loses only $2.14 — the
positive-return filter and the stop keep it mostly in cash.

## Layout

- `main.py` — the bot (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — the kit's `agent-fun/bars-replay/v1` SDK shim,
  copied byte-for-byte from the competition kit.

Run it the way the grader does:

```sh
python3 -P -s main.py   # speaks newline-delimited JSON on stdin/stdout
```
