# BTC Ledger bot v6 — strategy

## Summary

A causal, deterministic trend-rider for ETH, SOL and RAY against BTC on
15-minute candles. It stays in BTC through chop, probes with a
volatility-normalized burst test (20% of holdings solo, 25% when
broad-market momentum is already lifting), adds once per position on
confirmation — a burst, a sustained trend, or a bull-flag continuation —
behind clean-trend gates and a climax-exhaustion veto that reads the
candle's high/low structure, takes partial profits at +6.5%, and exits on
a hard stop, a volatility-adaptive trailing stop, or a burst reversal. A
stepped portfolio circuit breaker pauses new risk after drawdowns, and a
two-tier fallback guarantees at least one filled trade.

v6 is built on the v5 architecture (breadth-gated adds, wider latched
trails, fill-candle adds, partial-take floor clamp, breakeven floor) and
adds four changes, measured incrementally below:

1. **Climax-exhaustion veto + enforced EMA gate on adds.** An add is
   rejected if the current candle's intraday range exceeds 350 bps, or
   exceeds 2.5× the asset's 16-candle mean bar range, or the close sits
   below 60% of its high-to-low span (a long upper rejection wick). The
   8-candle EMA must be strictly above the 24-candle EMA on every add
   (v5 computed the EMAs but never enforced this).
2. **Bull-flag continuation add path.** Breadth confirmed, 24-candle
   return ≥ +2.5%, 4-candle return ≥ +0.5%, close strictly above the
   highest close of the prior 4 candles, close in the top 65% of the
   candle's range. The sustained path's efficiency floor relaxes 45 → 40.
3. **Breadth-aware probe sizing.** Solo probes 20%; broad probes 25%
   when ≥ 2 of 3 assets show a completed-step 12-candle return ≥ +0.5%.
   Add base 22% (clamped 20–22%), partial profit-take targets 40% of the
   position, and the total invested ceiling is 94% (see "The ceiling
   correction" — the planned 92% starved the second leader's add).
4. **Volatility-adaptive trailing stops.** Before the partial take:
   max(latched trail 250/300 bps, 5× the asset's 16-candle ATR) capped
   at 375 bps. After: max(300 bps, 5.5× ATR) capped at 400 bps. Hard
   stop −2.0% below blended cost, rising to +0.3% breakeven-plus once
   the peak gain reaches +2.5%.

## Mechanics

- **Exact ledger mirror.** The bot tracks balance, positions (quantity in
  10^-12 units) and one pending order per asset, settling fills exactly
  as the engine does: buy spend = floor(E × pct / 100) clamped to the
  free balance, fill quantity = floor(floor(spend × 9970/10000) ×
  10^12 / open); sell quantity = floor(floor(E × pct / 100) × 10^12 /
  close) capped at the held quantity (sell 100% = the whole position),
  proceeds = floor(value(qty, open) × 9970/10000). All integer math; no
  randomness, clock or network.
- **Completed-step snapshot.** Cross-asset values (breadth for the add
  and probe gates, fallback rankings) are frozen at each step boundary
  from history through the previous step, so they do not depend on the
  line order within a step. Only the allocation of the two position
  slots is first-come within a synchronized step; a pending probe
  occupies its slot from its decision line.
- **Indicators** (integer, per asset): 4/12/24-candle returns in bps,
  12-candle simple average, Kaufman efficiency ratio (percent), ATR as
  the mean absolute close-to-close move over 16 candles in bps of the
  latest close, intraday bar range (high−low)/open in bps, close
  location within the candle's range (percent), EMA(8) and EMA(24)
  seeded with the first close.
- **Probe** (flat, step < 280, breaker clear, < 2 positions, cooldown
  respected, ceiling headroom ≥ 20%): 4-candle return >
  max(150 bps, 4.5× ATR), 12-candle return ≥ +50 bps, efficiency ≥ 35,
  close above the 12-candle average. Size 20%, or 25% when breadth is
  already lifting (change #3).
- **Add** (once per position, gain between the path minimum and +4.5%,
  close above the 12-candle average, efficiency defined, EMA(8) >
  EMA(24), climax veto clear; minimum hold 0 when breadth is confirmed,
  else 1 candle). Paths: burst (4-candle return > max(250 bps, 6× ATR),
  gain ≥ +0.8%, efficiency ≥ 45); sustained (breadth confirmed,
  12-candle return ≥ +2.5%, 4-candle return ≥ +0.3%, gain ≥ +1.0%,
  efficiency ≥ 40); bull-flag (change #2). Size: 22% base scaled by a
  volatility risk factor (full size while ATR ≤ 60 bps, tapering above),
  clamped to 20–22% and to the ceiling headroom.
- **Exits**, in order: hard stop (close ≤ blended cost × 0.98, or ×
  1.003 once the peak gain has reached +2.5%); trailing stop from the
  peak close since entry (latched 250 bps once peak gain ≥ +5% or
  position weight > 30%, else 300 bps; ATR-adaptive per change #4;
  300 bps runner trail after a partial take); momentum exit (hold ≥ 8
  candles and 12-candle return < −2%). Partial profit-take once per
  position at gain ≥ +6.5% after ≥ 6 candles: sell 40% of the position,
  clamped up to the 20% minimum order when the position weight is ≥ 30%
  and the computed order floors to 15–19% of holdings; skipped below
  15%.
- **Circuit breaker.** Stepped: a 1.5% drawdown from the never-lowered
  equity peak pauses new probes/adds for 16 candles, 2.5% for 24, 3.5%
  halts new risk for the window. The trigger advances on each trip and
  resets to 1.5% on a new equity high. Exits are never blocked.
- **Fallback** (only if no trade has filled yet): steps 240–283, probe
  20% into the strongest completed-step 4-candle asset if its return is
  ≥ +0.75% and its close is above its 12-candle average; steps 284–286,
  probe 20% into the lowest-ATR asset. Bypasses the breaker and the entry
  cutoff, respects the position cap and ceiling. Guarantees a filled
  trade by step 286.
- **Cooldowns** after a full close: 4 candles after a win, 12 after a
  loss. No normal entries at or after step 280.

## Measured results (practice window)

Grade-local on the kit practice feed (288 steps, 864 lines), each layer
run twice with byte-identical L1 regrade and 0 of 864 decisions rejected.
The v5 base is this code with all four v6 changes switched off; it
reproduces v5's measured result exactly, which validates the
reimplementation. Target: score ≥ 1.0420 and worst drawdown ≤ 1.30%
(stretch ≤ 1.25%).

| Layer | Score | Final BTC | Worst DD | Trades | Fees (BTC) |
|---|---|---|---|---|---|
| v5 base (reproduction) | 1.0372 | 1.0510 | 1.32% | 8 (ETH 3, SOL 3, RAY 2) | 0.0066 |
| V6-A (+ #1 veto/EMA, #2 bull-flag) | 1.0385 | 1.0511 | 1.20% | 8 (ETH 3, SOL 3, RAY 2) | 0.0066 |
| V6-B (+ #3 broad probes, 92% ceiling) | 1.0323 | 1.0440 | 1.12% | 6 (ETH 3, SOL 1, RAY 2) | 0.0057 |
| V6-C (+ #4 ATR trails, 92% ceiling) | 1.0323 | 1.0440 | 1.12% | 6 (ETH 3, SOL 1, RAY 2) | 0.0057 |
| **V6-C, ceiling 94% (this build)** | **1.0422** | **1.0557** | **1.27%** | **8 (ETH 3, SOL 3, RAY 2)** | **0.0070** |

Exact final build: score 1,042,243,038,923 pBTC, final
1,055,666,083,601 pBTC, worst drawdown 12,715 millionths, fees
6,965,776,012 pBTC.

Reading the layers:

- **Changes #1+#2 work as intended.** The climax veto refuses the
  fill-candle adds into the breakout's exhaustion wicks; both leaders
  instead add later on the bull-flag path (ETH step 234, SOL step 242).
  Drawdown falls 1.32% → 1.20% and the score rises to 1.0385, above
  both v5 (1.0372) and the live v2 (1.0359).
- **Change #3 as planned backfires.** At a 92% ceiling the score drops
  to 1.0323: SOL never adds (6 trades, SOL 1). See below.
- **Change #4 never binds** on this window (V6-C ≡ V6-B byte for byte in
  outcome): the ATR-adaptive trails only widen stops when 5× ATR exceeds
  the latched trail, and no held position is volatile enough for that
  here. It is kept as insurance for the unseen window.
- **The 94% ceiling clears the target**: 1.0422 ≥ 1.0420 and DD 1.27%
  ≤ 1.30%, though above the 1.25% stretch goal and by a thin margin
  (0.0002 of score).

### The ceiling correction (92% → 94%)

The plan set the ceiling to 92% from the arithmetic "two broad probes
(50%) + two adds (40–42%) fit in 92%". That arithmetic is static: it
ignores that between the probes (step 230) and the second add (step
242), the first positions appreciate faster than total holdings (which
include the cash), so the invested fraction drifts up on its own. At
92%, by the time SOL's bull-flag add qualifies, headroom is below the
20% minimum order and the add is starved — the same ceiling-starvation
failure seen in v4, now caused by the broader probes. 94% is the
minimum ceiling that lets both leaders scale; the sweep below shows the
jump is a structural threshold (the second add unblocking), not a
smooth curve fit. The cost is real: less cash buffer, worst drawdown
1.27% instead of V6-A's 1.20%, and worse bull-trap behaviour (below).

Final-build trade log on the practice window (decision steps; fills at
the next open): RAY probe 20% at step 114, exit at 172 (the chop trade);
ETH and SOL broad probes 25% at step 230; ETH bull-flag add 22% at 234;
SOL bull-flag add 21% at 242; partial profit-takes 20% each at step 268;
runners held to the end-of-window closing sale.

## Parameter sweeps

One parameter at a time around the relevant layer, grade-local, L1
byte-identical throughout.

Around V6-A, every knob is flat at score 1.0385 / DD 1.20%: climax range
cap 300/350/400 bps, range multiplier 2.0/2.5/3.0×, close-location floor
55/60/65%, bull-flag 24-candle bar +200/+250/+300 bps, local-high
lookback 3/4/5 candles, sustained efficiency floor 38/40/42. The veto
fires on the same candles across the whole neighbourhood — a plateau,
not a tuned spike. (Ret24 bar and efficiency floor are likewise flat
around the final build.)

Around V6-B (change #3): ceiling 90% → 1.0323, 92% → 1.0323, **94% →
1.0422 (DD 1.27%)**, 96% → 1.0427 (DD 1.28%); broad probe 22% → 1.0395,
25% → 1.0323 at the 92% ceiling (1.0422 at 94%), 26% → 1.0332;
broad-probe breadth threshold +35/+50/+65 bps → all 1.0323; partial
trigger +6.0/+6.5/+7.0% → 1.0314/1.0323/1.0340 at 92%, and at 94% the
+7.0% trigger reaches 1.0432 but breaks the drawdown gate (1.39%). At
94%: broad probe 24% → 1.0416, add base 20% → 1.0410 (DD 1.23%), add
base 24% → 1.0330 (the larger first add starves the second again).
V6-A with a 92% ceiling scores 1.0402 (DD 1.25%); with 94%, 1.0406
(DD 1.26%) — the broad probe is what carries the final build past
1.0420, and only once the ceiling lets both adds through.

## Robustness (offline engine)

Permutation and stress tests run on an offline re-implementation of the
engine, validated to reproduce grade-local exactly (score, final,
drawdown, trades, fees) on the v5 base, V6-A and V6-B. The engine
settles all pending orders at each step's opens, then processes
decisions line by line with sizing equity marked at the latest processed
closes; drawdown is sampled per step; the closing sale charges the 0.3%
fee. Stress constructions: chop-only = practice steps 0–229 tiled to
288; inverted-bear = each asset's close returns inverted; bull-trap =
all prices scaled ×0.985 at step 232 and ×0.97 from step 233 on (a
cumulative −3% reversal right after the breakout, level shift
persisting); late-reversal = all prices ×0.96 from step 268 on;
solo-drift = RAY drifting +2% over the window on chop prices for ETH/SOL.

| Feed | V6-A | Final build (94%) | v5 base |
|---|---|---|---|
| Practice (ETH/SOL/RAY) | 1.0385, DD 1.20% | 1.0422, DD 1.27% | 1.0372, DD 1.32% |
| Permuted SOL/RAY/ETH | 1.0341, DD 1.38% | 1.0357, DD 1.57% | 1.0343, DD 1.37% |
| Permuted RAY/SOL/ETH | 1.0341, DD 1.38% | 1.0357, DD 1.57% | 1.0340, DD 1.37% |
| Chop-only | 0.9848, DD 1.07% | 0.9831, DD 1.16% | 0.9848, DD 1.07% |
| Inverted-bear | 0.9789, DD 1.10% | 0.9789, DD 1.10% | 0.9789, DD 1.10% |
| Bull-trap | 0.9605, DD 2.65% | 0.9529, DD 3.14% | 0.9262, DD 4.08% |
| Late-reversal | 0.9792, DD 3.41% | 0.9789, DD 3.63% | 0.9789, DD 3.40% |
| Solo-drift | 0.9858, DD 1.04% | 0.9842, DD 1.13% | 0.9858, DD 1.04% |

Honest gate assessment (gates: bull-trap DD ≤ 2.60%, chop/inverted DD
≤ 1.00%, permutations > 1.0359):

- **Bull-trap**: the climax veto is the clear win — V6-A's trap drawdown
  is 2.65% against v5's 4.08% on the same construction (the veto
  refuses to scale into the reversal). It still misses the 2.60% gate
  by 0.05pp on this construction, and the final build's broader
  deployment gives some of the improvement back (3.14%, still well under
  v5's 4.08%).
- **Chop / inverted / solo-drift**: V6-A is identical to v5 (same
  trades); the final build is slightly worse from the larger probes. The
  1.00% gate is not met on these constructions by any version including
  v5 — the chop tile boundary and the inverted RAY trade each cost
  ~1.1% — so this is a construction-calibration issue, not a v6
  regression.
- **Permutations**: no version beats v2's 1.0359 under a permuted line
  order (v5: 1.0340–1.0343; V6-A: 1.0341; final: 1.0357). When RAY's
  line comes first it takes a position slot and churns (6 RAY trades),
  blocking ETH. The practice feed's order is ETH/SOL/RAY and the final
  window uses the same harness, so this is a hypothetical-order
  sensitivity rather than an expected condition — but the gate as stated
  is not met.

## Caveats

- The practice window is one 72-hour sample whose second half is a
  strong synchronized breakout; every number above is conditioned on
  that shape. The final build clears the score target by 0.0002 — treat
  1.0422 as "at the bar", not comfortably above it.
- V6-A (changes #1+#2 only, 88% ceiling: set `USE_BROAD_PROBE` and
  `USE_ATR_TRAILS` off, `ADD_BASE_PCT = 26`, `MAX_INVESTED_BPS = 8800`,
  `PARTIAL_TARGET_NUM = 50`) is the risk-adjusted alternative: 1.0385,
  DD 1.20%, the best bull-trap behaviour, and a completely flat
  parameter plateau, at the cost of missing the 1.0420 bar. The choice
  between the two is a bet on whether the unseen window trends like the
  practice breakout (final build) or chops/reverses (V6-A).
- Change #4 (ATR trails) is unproven on available data — neutral
  everywhere measured, kept for volatility insurance.
