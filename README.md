# BTC Ledger — bot v6

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/thuongvh-v1/btc-ledger/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/thuongvh-v1/btc-ledger/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

Trading bot for the [BTC Ledger bounty](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4):
starts with 1 BTC of paper money, trades ETH, SOL and RAY against BTC on
15-minute candles, scored on final BTC × (1 − worst drawdown).

## Design

Breadth-gated burst rider with a climax veto: volatility-normalized probes
(20% solo, 25% when broad-market momentum is already lifting), one
confirmation add per position on a burst, sustained-trend or bull-flag
continuation path behind clean-trend gates (Kaufman efficiency, EMA(8) >
EMA(24), close above the 12-candle average) and a climax-exhaustion veto
that reads the candle's high/low structure and refuses to add into an
exhaustion wick. Exits on a hard stop (−2% from blended cost, rising to
+0.3% breakeven-plus once the peak gain reaches +2.5%), a
volatility-adaptive trailing stop, or a burst reversal. Partial
profit-take at +6.5%. Stepped portfolio circuit breaker. Two-tier fallback
guarantees at least one filled trade by step 286.

See [STRATEGY.md](STRATEGY.md) for the full design and measured results.

## Run

```sh
python3 main.py < candles.jsonl > decisions.jsonl
```

Reads JSON candle lines on stdin, answers each with exactly one JSON
decision (`{"action":"hold"}` / `{"action":"buy","pct":N}` /
`{"action":"sell","pct":N}`). Standard library only, exact integer math,
deterministic.
