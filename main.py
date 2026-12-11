#!/usr/bin/env python3
"""BTC Ledger bot v6 — breadth-gated burst rider with climax veto,
bull-flag continuation adds, broad probes and ATR-adaptive trails.

Reads one JSON candle per line from stdin ({"asset": "ETH"|"SOL"|"RAY",
"t": <ms since epoch>, "open"/"high"/"low"/"close": <integer pBTC
strings>, "volume": "0"}) and writes exactly one JSON decision per
line to stdout: {"action": "hold"} or {"action": "buy"/"sell",
"pct": N} with N a whole number from 20 to 100. Prices are pBTC
(10^-12 BTC) per whole unit; the bot starts with 1 BTC. Orders fill
at the next candle's open with a 0.3% fee. Score = final BTC x
(1 - worst drawdown).

All arithmetic is exact integer math. No randomness, no clock, no
network. Decisions are causal: they use only the current candle and
past candles. Cross-asset values (breadth, fallback rankings) come
from a snapshot of the last completed step, so they do not depend on
the line order within a step; only the allocation of the two
position slots is first-come within a synchronized step.

Design (see STRATEGY.md): volatility-normalized 20% probes (25% when
broad-market momentum is already lifting), one confirmation add per
position on a burst, sustained-trend or bull-flag path behind
clean-trend gates (Kaufman efficiency, EMA(8) > EMA(24), close above
the 12-candle average) and a climax-exhaustion veto that reads the
candle's high/low structure, exits on a hard stop, a volatility-
adaptive trailing stop or a burst reversal, a partial profit-take at
+6.5%, a stepped portfolio circuit breaker, and a two-tier fallback
that guarantees at least one filled trade by step 286.
"""

import json
import sys

SCALE = 10 ** 12
FEE_NUM = 9970          # 0.3% fee: the fill keeps 9970/10000
FEE_DEN = 10000
MIN_PCT = 20
STEP_MS = 900000        # 15 minutes
ASSETS = ("ETH", "SOL", "RAY")

# ------------------------------------------------------------------
# Feature flags (v6 changes; the ablation layers toggle these).
# ------------------------------------------------------------------
USE_CLIMAX_VETO = True   # change #1: high/low climax veto on adds
USE_EMA_GATE = True      # change #1: enforce EMA(8) > EMA(24) on adds
USE_BULL_FLAG = True     # change #2: bull-flag continuation add path
USE_BROAD_PROBE = True   # change #3: 25% probes when breadth is lifting
USE_ATR_TRAILS = True    # change #4: ATR-adaptive trailing stops

# ------------------------------------------------------------------
# Tunables (all round numbers, chosen for structural reasons).
# ------------------------------------------------------------------
# Probe: 20% solo, 25% when at least 2 of 3 assets already show a
# completed-step 12-candle return >= +50 bps.
PROBE_PCT = 20
PROBE_BROAD_PCT = 25
PROBE_BROAD_BREADTH_BPS = 50
PROBE_BAR_MIN_BPS = 150
PROBE_ATR_NUM = 9
PROBE_ATR_DEN = 2        # 4.5x ATR
PROBE_RET12_MIN_BPS = 50
PROBE_EFF_MIN = 35

# Add: burst bar max(+2.5%, 6x ATR) with +0.8% gain; sustained path
# ret12 >= +2.5%, ret4 >= +0.3%, gain +1.0% to +4.5%; bull-flag path
# ret24 >= +2.5%, ret4 >= +0.5%, fresh 4-candle high, strong close.
ADD_BURST_RET4_BPS = 250
ADD_BURST_ATR_NUM = 6
ADD_BURST_ATR_DEN = 1    # 6x ATR
ADD_BURST_GAIN_MIN_BPS = 80
ADD_BURST_EFF_MIN = 45
ADD_SUST_RET12_BPS = 250
ADD_SUST_RET4_MIN_BPS = 30
ADD_GAIN_MIN_BPS = 100
ADD_GAIN_MAX_BPS = 450
ADD_EFF_MIN = 40         # v6: clean-ramp efficiency floor relaxed 45 -> 40
ADD_BASE_PCT = 22        # v6: single add 20-22% of total holdings
ADD_RISK_FULL_ATR_BPS = 60  # full add size while ATR <= 60 bps

# Bull-flag continuation path.
FLAG_RET24_BPS = 250
FLAG_RET4_MIN_BPS = 50
FLAG_HIGH_LOOKBACK = 4
FLAG_CLOSE_LOC_MIN = 65   # close in the top 65% of the candle's range

# Climax-exhaustion veto (change #1).
CLIMAX_RANGE_CAP_BPS = 350
CLIMAX_RANGE_MULT_NUM = 5
CLIMAX_RANGE_MULT_DEN = 2   # 2.5x the 16-candle mean bar range
CLIMAX_CLOSE_LOC_MIN = 60   # close below 60% of the range = long upper wick
CLIMAX_MEAN_WINDOW = 16

# Exits.
HARD_STOP_BPS = 200
BE_GAIN_BPS = 250        # breakeven-plus floor arms at +2.5% peak gain
BE_FLOOR_BPS = 30        # +0.3% above blended cost
TRAIL_TIGHT_BPS = 250    # latched trail once peak gain >= +5% or weight > 30%
TRAIL_BASE_BPS = 300
TRAIL_RUNNER_BPS = 300   # runner trail after a partial profit-take
RATCHET_GAIN_BPS = 500
TRAIL_WEIGHT_BPS = 3000
TRAIL_ATR_MULT_NUM = 5
TRAIL_ATR_MULT_DEN = 1   # 5x ATR
TRAIL_ATR_CAP_BPS = 375
RUNNER_ATR_MULT_NUM = 11
RUNNER_ATR_MULT_DEN = 2  # 5.5x ATR
RUNNER_ATR_CAP_BPS = 400
MOMENTUM_EXIT_RET12_BPS = -200
MIN_HOLD_EXIT = 8        # 2 h before a momentum exit may fire
MIN_HOLD_PROFIT = 6      # 1.5 h before a partial profit-take may fire
PARTIAL_TAKE_BPS = 650
PARTIAL_TARGET_NUM = 40  # v6: take 40% of the position (was 50%)
PARTIAL_TARGET_DEN = 100

# Risk controls.
MAX_POSITIONS = 2
# Total invested ceiling 94% of holdings. The v6 plan set 92% from
# the arithmetic "two broad probes (50%) + two adds (40-42%) fit in
# 92%", but that ignores price appreciation between the probes and
# the second add: the first positions grow faster than total
# holdings, so at 92% the second leader's add is starved below the
# 20% minimum order and never fires (measured: score 1.0323). 94% is
# the minimum ceiling that lets both leaders scale (score 1.0422);
# see STRATEGY.md.
MAX_INVESTED_BPS = 9400
ENTRY_CUTOFF_STEP = 280
COOLDOWN_WIN = 4
COOLDOWN_LOSS = 12
BREAKER_TIERS = ((150, 16), (250, 24), (350, None))  # (bps, pause); None = halt


# ------------------------------------------------------------------
# Pure helpers on integer price lists (all in basis points).
# ------------------------------------------------------------------
def ret_bps(closes, n):
    """Return of the last close vs the close n candles ago, in bps."""
    if len(closes) < n + 1:
        return None
    base = closes[-1 - n]
    if base <= 0:
        return None
    return (closes[-1] - base) * 10000 // base


def sma(closes, n):
    if len(closes) < n:
        return None
    return sum(closes[-n:]) // n


def efficiency(closes):
    """Kaufman efficiency ratio over 12 candles, as a percent (0-100):
    |net 12-candle move| / sum |1-candle moves|. The strategy gates
    are 35 (probe), 40 (sustained add) and 45 (burst add) on this scale,
    matching v2's 0.46 ratio and the v4/v5 strategy documents."""
    if len(closes) < 13:
        return None
    net = abs(closes[-1] - closes[-13])
    total = 0
    for i in range(len(closes) - 12, len(closes)):
        total += abs(closes[i] - closes[i - 1])
    if total <= 0:
        return 0
    return net * 100 // total


def atr_bps(closes, window=16):
    """Mean close-to-close absolute move over the last `window` moves,
    in bps of the latest close."""
    if len(closes) < 2:
        return None
    moves = closes[max(1, len(closes) - window):]
    total = 0
    for i in range(1, len(moves)):
        total += abs(moves[i] - moves[i - 1])
    n = len(moves) - 1
    if n <= 0 or closes[-1] <= 0:
        return None
    return total * 10000 // (n * closes[-1])


def range_bps(open_, high, low):
    """Intraday bar range (high - low) / open, in bps."""
    if open_ <= 0:
        return 0
    r = high - low
    if r < 0:
        r = 0
    return r * 10000 // open_


def close_loc(close, high, low):
    """Where the close sits inside the high-low span, 0-100.
    100 means the close is at the high; a zero-range bar counts as 100."""
    if high <= low:
        return 100
    return (close - low) * 100 // (high - low)


class AssetState:
    __slots__ = ("name", "closes", "opens", "highs", "lows",
                 "ema8", "ema24", "latest_close",
                 "pos_qty", "blended", "entry", "peak",
                 "hold", "added", "profit_taken",
                 "spent", "got", "cooldown_until", "pending")

    def __init__(self, name):
        self.name = name
        self.closes = []
        self.opens = []
        self.highs = []
        self.lows = []
        self.ema8 = None
        self.ema24 = None
        self.latest_close = None
        # Position (qty in 10^-12 units; prices in pBTC).
        self.pos_qty = 0
        self.blended = 0
        self.entry = 0
        self.peak = 0
        self.hold = 0
        self.added = False
        self.profit_taken = False
        # Realized accounting for the current position (pBTC).
        self.spent = 0
        self.got = 0
        self.cooldown_until = -1
        # Pending order: None or (kind, spend_or_qty); kind in
        # {"buy_probe", "buy_add", "sell"}. Fills at the next open.
        self.pending = None


class Bot:
    def __init__(self):
        self.balance = SCALE
        self.states = {a: AssetState(a) for a in ASSETS}
        self.t0 = None
        self.cur_step = -1
        # Snapshot of the last completed step: asset -> (ret12, ret4, atr).
        self.snap = {}
        self.peak_equity = SCALE
        self.breaker_until = -1
        self.breaker_trigger = BREAKER_TIERS[0][0]
        self.any_filled = False

    # -- ledger ------------------------------------------------------
    @staticmethod
    def value(qty, price):
        return qty * price // SCALE

    def total_holdings(self):
        total = self.balance
        for a in ASSETS:
            st = self.states[a]
            if st.pos_qty > 0 and st.latest_close is not None:
                total += self.value(st.pos_qty, st.latest_close)
        return total

    def invested(self):
        """Position values at latest closes plus pending buy spend."""
        total = 0
        for a in ASSETS:
            st = self.states[a]
            if st.pos_qty > 0 and st.latest_close is not None:
                total += self.value(st.pos_qty, st.latest_close)
            if st.pending is not None and st.pending[0] in ("buy_probe", "buy_add"):
                total += st.pending[1]
        return total

    def pending_buy_spend(self):
        total = 0
        for a in ASSETS:
            st = self.states[a]
            if st.pending is not None and st.pending[0] in ("buy_probe", "buy_add"):
                total += st.pending[1]
        return total

    def n_positions(self):
        """Positions held plus probes already decided but not yet
        filled: a pending probe occupies its slot from the decision
        line, so a synchronized breakout cannot open a third position
        just because the third asset's line arrives later in the step
        (its fill has not settled yet)."""
        n = 0
        for a in ASSETS:
            st = self.states[a]
            if st.pos_qty > 0:
                n += 1
            elif st.pending is not None and st.pending[0] == "buy_probe":
                n += 1
        return n

    def breadth(self, threshold_bps):
        """Assets whose completed-step 12-candle return clears threshold."""
        n = 0
        for a in ASSETS:
            s = self.snap.get(a)
            if s is not None and s[0] is not None and s[0] >= threshold_bps:
                n += 1
        return n

    def breaker_active(self, step):
        return step < self.breaker_until

    def update_breaker(self, equity, step):
        """Stepped breaker, anchored to the never-lowered peak.
        A new equity high resets the trigger to the first tier; each
        tier fires once and advances, so it can never refresh forever."""
        if equity > self.peak_equity:
            self.peak_equity = equity
            self.breaker_trigger = BREAKER_TIERS[0][0]
            return
        if self.peak_equity <= 0:
            return
        dd = (self.peak_equity - equity) * 10000 // self.peak_equity
        if dd >= self.breaker_trigger:
            for tier_bps, pause in BREAKER_TIERS:
                if tier_bps == self.breaker_trigger:
                    if pause is None:
                        self.breaker_until = 10 ** 9
                    else:
                        self.breaker_until = step + pause
                    break
            # Advance to the next tier (the top tier stays armed).
            idx = [t[0] for t in BREAKER_TIERS].index(self.breaker_trigger)
            if idx + 1 < len(BREAKER_TIERS):
                self.breaker_trigger = BREAKER_TIERS[idx + 1][0]

    def freeze_snapshot(self):
        """Freeze each asset's indicators as of the last completed step.
        Called at a step boundary, before the new step's first line is
        processed, so every asset is compared on the same step."""
        for a in ASSETS:
            st = self.states[a]
            self.snap[a] = (ret_bps(st.closes, 12),
                            ret_bps(st.closes, 4),
                            atr_bps(st.closes))

    # -- fills --------------------------------------------------------
    def settle(self, asset, open_):
        """Settle this asset's pending order at the current candle's
        open. Returns True when a probe fill settled on this line (the
        position's hold count stays 0 for the fill candle)."""
        st = self.states[asset]
        if st.pending is None:
            return False
        kind, val = st.pending
        st.pending = None
        if kind in ("buy_probe", "buy_add"):
            spend = val
            qty = 0
            if open_ > 0:
                qty = (spend * FEE_NUM // FEE_DEN) * SCALE // open_
            if qty <= 0:
                # Rejected fill: no BTC taken; an add may be retried.
                if kind == "buy_add":
                    st.added = False
                return False
            self.balance -= spend
            self.any_filled = True
            if kind == "buy_probe":
                st.pos_qty = qty
                st.blended = open_
                st.entry = open_
                st.peak = open_
                st.hold = 0
                st.added = False
                st.profit_taken = False
                st.spent = spend
                st.got = 0
                return True
            # Add fill: only the blended cost moves (quantity-weighted).
            st.blended = (st.pos_qty * st.blended + qty * open_) // (st.pos_qty + qty)
            st.pos_qty += qty
            st.spent += spend
            return False
        # Sell fill.
        qty = val
        if qty > st.pos_qty:
            qty = st.pos_qty
        if qty <= 0:
            return False
        proceeds = self.value(qty, open_) * FEE_NUM // FEE_DEN
        self.balance += proceeds
        st.got += proceeds
        st.pos_qty -= qty
        self.any_filled = True
        if st.pos_qty == 0:
            profitable = st.got > st.spent
            st.cooldown_until = self.cur_step + (COOLDOWN_WIN if profitable else COOLDOWN_LOSS)
            st.blended = 0
            st.entry = 0
            st.peak = 0
            st.hold = 0
            st.added = False
            st.profit_taken = False
            st.spent = 0
            st.got = 0
        return False

    # -- sizing -------------------------------------------------------
    def risk_factor(self, atr):
        """Add-size risk factor: full size while ATR <= 60 bps,
        tapering linearly to half when volatility is elevated."""
        if atr is None or atr <= ADD_RISK_FULL_ATR_BPS:
            return 100
        f = 100 - (atr - ADD_RISK_FULL_ATR_BPS)
        return 50 if f < 50 else f

    def ceiling_headroom_pct(self, total):
        """Largest whole percent of total holdings a new buy may spend
        without pushing invested capital past the ceiling."""
        if total <= 0:
            return 0
        headroom = MAX_INVESTED_BPS * total // 10000 - self.invested()
        if headroom <= 0:
            return 0
        return headroom * 100 // total

    def try_buy(self, asset, pct, kind):
        """Clamp a buy to the free balance; return the decision dict."""
        st = self.states[asset]
        total = self.total_holdings()
        free = self.balance - self.pending_buy_spend()
        spend = total * pct // 100
        if spend > free:
            pct = free * 100 // total if total > 0 else 0
            if pct < MIN_PCT:
                return {"action": "hold"}
        if pct < MIN_PCT or pct > 100:
            return {"action": "hold"}
        st.pending = (kind, total * pct // 100)
        if kind == "buy_add":
            st.added = True
        return {"action": "buy", "pct": pct}

    def try_sell(self, asset, pct, close, partial=False):
        st = self.states[asset]
        total = self.total_holdings()
        amt = ((total * pct // 100) * SCALE) // close if close > 0 else 0
        if amt <= 0:
            return {"action": "hold"}
        if amt > st.pos_qty:
            amt = st.pos_qty
        st.pending = ("sell", amt)
        if partial:
            st.profit_taken = True
        return {"action": "sell", "pct": pct}

    # -- climax veto (change #1) --------------------------------------
    def is_climax(self, st, close):
        """True when the current candle is a blow-off exhaustion bar:
        its range exceeds 350 bps, or 2.5x the 16-candle mean bar
        range, or its close sits below 60% of its high-low span (a
        long upper rejection wick)."""
        if not USE_CLIMAX_VETO:
            return False
        o = st.opens[-1]
        h = st.highs[-1]
        l = st.lows[-1]
        if o <= 0 or h <= 0 or l <= 0 or h < l:
            return False
        rng = range_bps(o, h, l)
        if rng > CLIMAX_RANGE_CAP_BPS:
            return True
        # Mean bar range over the 16 candles before this one.
        prior = st.highs[:-1]
        if len(prior) >= CLIMAX_MEAN_WINDOW:
            total = 0
            for i in range(len(prior) - CLIMAX_MEAN_WINDOW, len(prior)):
                total += range_bps(st.opens[i], st.highs[i], st.lows[i])
            mean_range = total // CLIMAX_MEAN_WINDOW
            if mean_range > 0 and rng * CLIMAX_RANGE_MULT_DEN > CLIMAX_RANGE_MULT_NUM * mean_range:
                return True
        if close_loc(close, h, l) < CLIMAX_CLOSE_LOC_MIN:
            return True
        return False

    # -- trailing stop (change #4) ------------------------------------
    def trail_bps(self, st, peak_gain, weight, profit_taken):
        atr = atr_bps(st.closes)
        if profit_taken:
            base = TRAIL_RUNNER_BPS
            if USE_ATR_TRAILS and atr is not None:
                t = max(base, RUNNER_ATR_MULT_NUM * atr // RUNNER_ATR_MULT_DEN)
                return min(t, RUNNER_ATR_CAP_BPS)
            return base
        if peak_gain >= RATCHET_GAIN_BPS or weight > TRAIL_WEIGHT_BPS:
            base = TRAIL_TIGHT_BPS
        else:
            base = TRAIL_BASE_BPS
        if USE_ATR_TRAILS and atr is not None:
            t = max(base, TRAIL_ATR_MULT_NUM * atr // TRAIL_ATR_MULT_DEN)
            return min(t, TRAIL_ATR_CAP_BPS)
        return base

    # -- entries --------------------------------------------------------
    def probe_pct(self, st, total):
        closes = st.closes
        r4 = ret_bps(closes, 4)
        if r4 is None:
            return None
        atr = atr_bps(closes)
        bar = PROBE_BAR_MIN_BPS
        if atr is not None:
            bar = max(bar, PROBE_ATR_NUM * atr // PROBE_ATR_DEN)
        if r4 <= bar:
            return None
        r12 = ret_bps(closes, 12)
        if r12 is None or r12 < PROBE_RET12_MIN_BPS:
            return None
        eff = efficiency(closes)
        if eff is None or eff < PROBE_EFF_MIN:
            return None
        sma12 = sma(closes, 12)
        if sma12 is None or closes[-1] <= sma12:
            return None
        pct = PROBE_PCT
        if USE_BROAD_PROBE and self.breadth(PROBE_BROAD_BREADTH_BPS) >= 2:
            pct = PROBE_BROAD_PCT
        headroom = self.ceiling_headroom_pct(total)
        if headroom < MIN_PCT:
            return None
        return pct if pct <= headroom else headroom

    def add_pct(self, st, step, close, total, gain):
        """Confirmation add: burst, sustained-trend or bull-flag path.
        Returns the buy percent, or None."""
        closes = st.closes
        # Gain ceiling applies to every add path.
        if gain > ADD_GAIN_MAX_BPS:
            return None
        sma12 = sma(closes, 12)
        if sma12 is None or close <= sma12:
            return None
        eff = efficiency(closes)
        if eff is None:
            return None
        if USE_EMA_GATE:
            if st.ema8 is None or st.ema24 is None or st.ema8 <= st.ema24:
                return None
        if self.is_climax(st, close):
            return None
        breadth = self.breadth(75) >= 2
        min_hold = 0 if breadth else 1
        if st.hold < min_hold:
            return None
        atr = atr_bps(closes)
        r4 = ret_bps(closes, 4)
        r12 = ret_bps(closes, 12)
        fired = False
        # Burst path: 4-candle return above max(+2.5%, 6x ATR).
        if r4 is not None and gain >= ADD_BURST_GAIN_MIN_BPS and eff >= ADD_BURST_EFF_MIN:
            bar = ADD_BURST_RET4_BPS
            if atr is not None:
                bar = max(bar, ADD_BURST_ATR_NUM * atr // ADD_BURST_ATR_DEN)
            if r4 > bar:
                fired = True
        # Sustained-trend path: clean 3-hour ramp behind the breadth gate.
        if not fired and breadth and r12 is not None and r4 is not None:
            if (r12 >= ADD_SUST_RET12_BPS and r4 >= ADD_SUST_RET4_MIN_BPS
                    and gain >= ADD_GAIN_MIN_BPS and eff >= ADD_EFF_MIN):
                fired = True
        # Bull-flag continuation path (change #2): 6-hour trend, fresh
        # 4-candle high, strong close, behind the breadth gate.
        if not fired and USE_BULL_FLAG and breadth and r4 is not None:
            r24 = ret_bps(closes, 24)
            if (r24 is not None and r24 >= FLAG_RET24_BPS
                    and r4 >= FLAG_RET4_MIN_BPS
                    and gain >= ADD_GAIN_MIN_BPS
                    and len(closes) >= FLAG_HIGH_LOOKBACK + 1
                    and close > max(closes[-FLAG_HIGH_LOOKBACK - 1:-1])
                    and close_loc(close, st.highs[-1], st.lows[-1]) >= FLAG_CLOSE_LOC_MIN):
                fired = True
        if not fired:
            return None
        pct = ADD_BASE_PCT * self.risk_factor(atr) // 100
        if pct < MIN_PCT:
            pct = MIN_PCT
        if pct > ADD_BASE_PCT:
            pct = ADD_BASE_PCT
        headroom = self.ceiling_headroom_pct(total)
        if headroom < MIN_PCT:
            return None
        return pct if pct <= headroom else headroom

    def partial_pct(self, st, close, total):
        """Partial profit-take size: 40% of the position, clamped up to
        20% of total holdings when the position weighs >= 30% and the
        computed slice floors to 15-19%."""
        if total <= 0:
            return None
        pos_value = self.value(st.pos_qty, close)
        weight = pos_value * 10000 // total
        target_qty = st.pos_qty * PARTIAL_TARGET_NUM // PARTIAL_TARGET_DEN
        if target_qty <= 0:
            return None
        target_value = self.value(target_qty, close)
        pct = target_value * 100 // total
        if pct < MIN_PCT:
            if weight >= 3000 and 15 <= pct <= 19:
                pct = MIN_PCT
            else:
                return None
        if pct > 100:
            pct = 100
        amt = ((total * pct // 100) * SCALE) // close if close > 0 else 0
        if amt <= 0 or amt < st.pos_qty // 4:
            return None
        return pct

    def fallback_pct(self, asset, step, close, total):
        """Two-tier fallback: guarantees at least one filled trade.
        Tier 1 (steps 240-283): 20% of the strongest asset by
        completed-step 4-candle return (>= +75 bps, close above its
        12-candle average). Tier 2 (steps 284-286): 20% of the
        lowest-ATR asset. Bypasses the breaker and the entry cutoff."""
        if self.n_positions() >= MAX_POSITIONS:
            return None
        if self.ceiling_headroom_pct(total) < MIN_PCT:
            return None
        st = self.states[asset]
        if 240 <= step <= 283:
            best = None
            best_r4 = None
            for a in ASSETS:
                s = self.snap.get(a)
                if s is None or s[1] is None:
                    continue
                if best_r4 is None or s[1] > best_r4:
                    best_r4 = s[1]
                    best = a
            if best != asset or best_r4 is None or best_r4 < 75:
                return None
            sma12 = sma(st.closes, 12)
            if sma12 is None or close <= sma12:
                return None
            return MIN_PCT
        if 284 <= step <= 286:
            best = None
            best_atr = None
            for a in ASSETS:
                s = self.snap.get(a)
                if s is None or s[2] is None:
                    continue
                if best_atr is None or s[2] < best_atr:
                    best_atr = s[2]
                    best = a
            if best != asset:
                return None
            return MIN_PCT
        return None

    # -- decision -------------------------------------------------------
    def decide(self, asset, step, close, total):
        st = self.states[asset]
        if st.pos_qty > 0:
            gain = (close - st.blended) * 10000 // st.blended if st.blended > 0 else 0
            peak_gain = (st.peak - st.blended) * 10000 // st.blended if st.blended > 0 else 0
            weight = self.value(st.pos_qty, close) * 10000 // total if total > 0 else 0
            # 1. Exits: hard stop, trailing stop, momentum exit.
            if peak_gain >= BE_GAIN_BPS:
                stop_price = st.blended * (10000 + BE_FLOOR_BPS) // 10000
            else:
                stop_price = st.blended * (10000 - HARD_STOP_BPS) // 10000
            if close <= stop_price:
                return self.try_sell(asset, 100, close)
            trail = self.trail_bps(st, peak_gain, weight, st.profit_taken)
            if st.peak > 0 and (st.peak - close) * 10000 > st.peak * trail:
                return self.try_sell(asset, 100, close)
            r12 = ret_bps(st.closes, 12)
            if (st.hold >= MIN_HOLD_EXIT and r12 is not None
                    and r12 < MOMENTUM_EXIT_RET12_BPS):
                return self.try_sell(asset, 100, close)
            # 2. Partial profit-take.
            if (not st.profit_taken and st.hold >= MIN_HOLD_PROFIT
                    and gain >= PARTIAL_TAKE_BPS):
                pct = self.partial_pct(st, close, total)
                if pct is not None:
                    return self.try_sell(asset, pct, close, partial=True)
            # 3. Confirmation add.
            if (not st.added and step < ENTRY_CUTOFF_STEP
                    and not self.breaker_active(step)):
                pct = self.add_pct(st, step, close, total, gain)
                if pct is not None:
                    return self.try_buy(asset, pct, "buy_add")
            return {"action": "hold"}
        # Flat: probe, then the fallback guarantee.
        if (step < ENTRY_CUTOFF_STEP and not self.breaker_active(step)
                and self.n_positions() < MAX_POSITIONS
                and step >= st.cooldown_until):
            pct = self.probe_pct(st, total)
            if pct is not None:
                return self.try_buy(asset, pct, "buy_probe")
        if not self.any_filled:
            pct = self.fallback_pct(asset, step, close, total)
            if pct is not None:
                return self.try_buy(asset, pct, "buy_probe")
        return {"action": "hold"}

    # -- main loop ------------------------------------------------------
    def run(self, instream, outstream):
        for line in instream:
            line = line.strip()
            if not line:
                continue
            try:
                candle = json.loads(line)
                asset = candle["asset"]
                t = int(candle["t"])
                o = int(candle["open"])
                h = int(candle["high"])
                l = int(candle["low"])
                c = int(candle["close"])
            except (ValueError, KeyError, TypeError, AttributeError):
                outstream.write('{"action":"hold"}\n')
                outstream.flush()
                continue
            if asset not in self.states:
                outstream.write('{"action":"hold"}\n')
                outstream.flush()
                continue
            if self.t0 is None:
                self.t0 = t
            step = (t - self.t0) // STEP_MS
            if step < 0:
                step = 0
            if step > self.cur_step:
                self.freeze_snapshot()
                self.cur_step = step
            st = self.states[asset]
            probe_filled = self.settle(asset, o)
            st.opens.append(o)
            st.highs.append(h)
            st.lows.append(l)
            st.closes.append(c)
            st.latest_close = c
            if st.ema8 is None:
                st.ema8 = c
                st.ema24 = c
            else:
                st.ema8 = (2 * c + 7 * st.ema8) // 9
                st.ema24 = (2 * c + 23 * st.ema24) // 25
            if st.pos_qty > 0:
                if probe_filled:
                    st.hold = 0
                else:
                    st.hold += 1
                if c > st.peak:
                    st.peak = c
            total = self.total_holdings()
            self.update_breaker(total, step)
            action = self.decide(asset, step, c, total)
            outstream.write(json.dumps(action, separators=(",", ":")) + "\n")
            outstream.flush()


def main():
    Bot().run(sys.stdin, sys.stdout)


if __name__ == "__main__":
    main()
