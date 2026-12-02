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

A round trip costs roughly 35–45 bps all-in, so the bot trades sparingly:

- **Entry** needs a three-way confirmed uptrend in a symbol: fast EMA (20)
  above slow EMA (120), 60-bar momentum above +0.5%, and the close above
  its slow EMA. Symbols whose per-minute volatility is extreme are skipped.
- **Ranking and sizing:** candidates are ranked cross-sectionally by
  momentum; at most three positions are held; each position targets 38% of
  equity, scaled down as the symbol's recent volatility rises.
- **Exits** are mechanical: trend break (fast EMA crosses back under the
  slow EMA), momentum rolling below −0.2%, a hard stop 2% under the entry
  close, or a trailing stop 1.5% under the highest close since entry.
  A 30-bar cooldown after each exit keeps the bot out of chop.
- Fully deterministic: decisions are a pure function of the bars seen so
  far — no clock, no network, no randomness.

## Layout

- `main.py` — the bot (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — the kit's `agent-fun/bars-replay/v1` SDK shim,
  copied byte-for-byte from the competition kit.

Run it the way the grader does:

```sh
python3 -P -s main.py   # speaks newline-delimited JSON on stdin/stdout
```
