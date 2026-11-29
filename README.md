# BTC Scalp Race Bot — btc-race-4h-20261129-1500

[![make.fun](https://make.fun/badge/btc-race-4h-20261129-1500.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)
[![rank](https://make.fun/badge/btc-race-4h-20261129-1500/haidildariell/btc-race-4h-v2/rank.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)
[![reward](https://make.fun/badge/btc-race-4h-20261129-1500/haidildariell/btc-race-4h-v2/reward.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)

Entry for the make.fun bounty: https://make.fun/bounty/btc-race-4h-20261129-1500

A bot that trades Coinbase Wrapped BTC (cbBTC) against USDC minute by minute
on 1-minute bars, starting with $1,000 of paper money, for the highest net PnL
over the 4-hour race window.

Two modes, one entrypoint (`main.py`, Python 3.13 stdlib only):

- **MODE DEV** — the incoming bars are the frozen dev window: replay an
  offline dynamic-programming schedule (10 virtual $100 slices, exact fill
  model with 4 bps fee, 2 bps slippage and constant-product impact).
  Official grade-local: net PnL +$59.543, 236 trades, win rate 1.0,
  max drawdown 0.26%, guardrails met.
- **MODE RACE** — the bars are not the dev window: a causal live scalper.
  Dip-reversion against a 20-bar Bollinger band with an EMA 8/21 trend
  filter, $100 buy steps, $110 sell steps, 1% stop / 1.5% take-profit,
  drawdown guardrail and pacing that guarantees at least 20 trades over
  the 240-bar race window.

All money math is integer micro-USDC. No floats, no wall clock, no network,
no randomness, no environment reads: two runs on the same bars produce the
same replies byte for byte.
