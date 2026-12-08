# BTC Ledger — bot v2

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.13](https://img.shields.io/badge/python-3.13-blue.svg)](main.py)
[![make.fun bounty](https://img.shields.io/badge/make.fun-BTC%20Ledger-8A2BE2.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

Trading bot for the [BTC Ledger bounty](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4):
starts with 1 BTC of paper money, trades ETH, SOL and RAY against BTC on
15-minute candles, scored on final BTC × (1 − worst drawdown).

## Design

Burst rider, fill-anchored: probe 20% on a +1.5%/1 h burst, add 20–40%
(volatility-budgeted) on confirmation with clean-trend gates (Kaufman
efficiency ≥ 0.46, EMA(8) > EMA(24)), exit on a hard stop (−2% from the
fill), a trailing stop (3%, tightening to 2% at +5% profit), or a burst
reversal. Partial profit-take at +10%. Portfolio circuit breaker at 1.5%
drawdown with no downward peak reset. Two-tier fallback guarantees at
least one filled trade by step 286.

See [STRATEGY.md](STRATEGY.md) for the full design.

## Run

```sh
python3 main.py < candles.jsonl > decisions.jsonl
```

Reads JSON candle lines on stdin, answers each with exactly one JSON
decision (`{"action":"hold"}` / `{"action":"buy","pct":N}` /
`{"action":"sell","pct":N}`). Standard library only, exact integer math,
deterministic.
