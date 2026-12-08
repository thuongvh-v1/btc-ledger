# STRATEGY.md — BTC Ledger bot v2 (burst rider, fill-anchored)

Bounty: [BTC Ledger: Trade 3 Assets, Keep the Most BTC](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
(`u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4`). The bot trades
ETH, SOL and RAY against BTC on 15-minute candles, starting from 1 BTC.
Score = final BTC × (1 − worst drawdown), so a 1% drawdown costs roughly
2% of score: the bot must earn money *and* never give much back.

## What the practice window taught us (same as v1)

The 72 h practice window (Dec 1–4, 288 steps) is about 80% sideways chop
(moves under 1% per 3 h block) plus one explosive burst in the last ~12 h,
when all three assets jump 7–10% against BTC. Two facts follow:

- **Churn is the enemy.** A 1-candle momentum rule makes 440 trades, pays
  23% of starting capital in fees, and scores 0.62 BTC. Every round trip
  costs 0.6% in fees, and fills happen at the *next* open, so the bot only
  trades when the expected move dwarfs both.
- **The burst pays for everything.** Buy-and-hold ETH scores 1.069 BTC, but
  it is an all-in bet that would be catastrophic in a down window. The bot
  therefore buys the burst, not the chop, and keeps its worst drawdown small.

## How the bot decides

All arithmetic is exact integer math (prices in pBTC, returns in basis
points). No randomness, no clock, no network. Decisions per asset, on each
candle. The step is derived from the candle timestamps (15-minute grid);
the feed carries no step field.

**Enter (flat).** Probe with 20% of total holdings when, over the last
4 candles (1 h), the asset is up more than 1.5%, its 12-candle (3 h) return
is positive, and its close is above its 12-candle average. At most 2
positions at once. The 1.5% bar is far above the chop's noise (~0.3–0.5%
per candle) and above the 0.6% round-trip fee.

**Add (holding).** If the burst confirms — 4-candle return above 2.5%
while the close is still above its 12-candle average — add once per
position, but only when the trend is clean: Kaufman efficiency ratio ≥ 0.46
over 12 candles, EMA(8) above EMA(24), and the probe already +0.6% from
its fill (so the add is profit-backed, not spike-chasing). The add is
volatility-budgeted: 20–40% of total holdings (40% × risk factor, where the
risk factor falls as recent volatility rises), so total exposure tops out
at ~60% in calm conditions and ~40% in wild ones.

**Exit (holding).** Sell 100% when either fires:
- hard stop: close more than 2% below the **fill price** (the next candle's
  open — the price the trade actually got), or
- trailing stop: close more than 3% below the highest price since the fill;
  once the position is +5% from its fill, the trailing stop tightens to 2%
  (profit ratchet), or
- the burst is over: 12-candle return below −2% after at least 2 h held.

**Partial profit-take.** At +10% from the fill, after at least 2 h held,
sell ~50% of the position and let the rest run under the trailing stop.

**Risk controls.**
- *Circuit breaker:* total equity (cash + positions at latest closes) is
  tracked on **every** candle, held or flat. If it falls ≥ 1.5% below its
  peak, new entries pause for 24 candles (6 h). The peak is **never**
  reset downward on a trip, so repeated small losses cannot compound
  unnoticed. Exits are never blocked.
- *Fee trim:* no normal entries at/after step 280; 4-candle re-entry
  cooldown after an exit on the same asset; momentum exits and
  profit-takes need at least 8 candles (2 h) held.
- *Two-tier fallback (prize bar):* if no trade has filled yet, tier 1
  from step 240 buys 20% of the asset with the strongest 4-candle return;
  tier 2 from step 280 buys 20% of the first asset seen, and a decision
  at step 286 still fills at step 287's open — so a filled trade is
  guaranteed at ~0.06% fee cost. The tiers bypass the breaker and the
  entry cutoff: eligibility outranks both.
- *Ledger:* the bot tracks its own BTC balance, positions and pending
  orders exactly as the engine does (fills at the next open, 0.3% fee,
  sells of the whole position close it exactly). Buy sizes are **clamped**
  to the free BTC balance instead of being rejected, and pending flags
  are per-asset, cleared only when that asset's own fill is observed.
  An add's fill never resets the position's anchors (entry fill, peak,
  hold time, add flag): only a probe fill starts a new position.

## What changed vs v1 (and what was adopted from Gemini)

v1's verified bugs, all fixed here:
1. Stops now anchor to the **fill price** (next candle's open), not the
   decision candle's close — v1's 3% stop could become a ~7% loss when a
   fill candle dumped by its close.
2. Sell-100 now sells the exact held quantity (no flooring dust), and
   pending flags are cleared only by the settling asset's own fill — v1
   could lock an asset out permanently.
3. `buy()` now **clamps** to the available balance instead of rejecting
   the whole order — v1 stranded capital during bursts.
4. The circuit breaker now tracks peak equity on every candle (v1 went
   blind while invested) and never resets the peak downward (v1 allowed
   death by a thousand cuts).
5. The fallback now **guarantees** a filled trade (two tiers, hard
   deadline step 286); v1's relaxed probe could still end at 0 trades.

Adopted from Gemini's independent design (its bot scored 1.0000 with
0 trades — it could not read the protocol format — but its structure was
sound): volatility-budgeted sizing, Kaufman efficiency ≥ 0.46 and
EMA(8) > EMA(24) gates on the add, hard stop −2%, progressive trailing
stop, partial profit-take at +10%, 1.5% portfolio breaker with no
downward reset, max 2 concurrent positions, and the two-tier fallback.
Not adopted: Gemini's ledger (it modelled fills at the next close and
charged the fee on top of the spend — the engine fills at the next open
and the fee is inside the fill), its SCALE = 10^8 (pBTC is 10^-12 BTC),
and its claimed "240 synthetic stress tests" (unmeasured — the web app
cannot run code).

## Measured on the practice window (kit `grade-local`, `--driver process`)

| bot | score (BTC) | final BTC | worst drawdown | trades |
| --- | --- | --- | --- | --- |
| this bot (v2) | **1.0359** | 1.0467 | 1.03% | 10 (ETH 1, SOL 1, RAY 8) |
| v1 | 1.0349 | 1.0532 | 1.73% | 10 |
| Gemini's bot | 1.0000 | 1.0000 | 0% | 0 (bar NOT met) |
| hold baseline | 1.0000 | 1.0000 | 0% | 0 (bar NOT met) |
| momentum baseline | 0.6209 | 0.7880 | 21.20% | 440 |

Two runs of the entry give byte-identical decisions (the kit's L1 regrade
reproduced the run byte for byte). 0 of 864 decisions were rejected.

## What it does not do

It does not fit parameters to the practice window: every threshold is a
round number chosen for a structural reason (noise ≪ bar ≪ burst), and the
add-on gates (efficiency, EMA, volatility budget) are first-principles
filters, not tuned values. The final window (Dec 11–14) is unseen data;
if it chops without a burst, the bot expects to finish near 1.00 BTC
with at most a ~1.5% drawdown — close to holding, but with at least one
filled trade, which holding cannot claim.
