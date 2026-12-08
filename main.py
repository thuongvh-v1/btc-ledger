#!/usr/bin/env python3
"""
BTC Ledger bot v2 -- burst rider, fill-anchored.

Starts with 1 BTC of paper money and trades ETH, SOL and RAY against BTC on
15-minute candles. Score = final BTC x (1 - worst drawdown). See STRATEGY.md.

Protocol: one JSON candle line per asset per step on stdin, answered with
exactly one JSON decision. Real line format:
  {"asset":"ETH","t":1796084100000,"open":"...","high":"...","low":"...",
   "close":"...","volume":"0"}
There is no "type" field and no "step" field; the step is derived from the
timestamps (15-minute grid). Fills happen at the next candle's OPEN for that
asset, fee 0.3% per trade.

All arithmetic is exact integer math in pBTC (10^-12 BTC); quantities are
counted in 10^-12 units. No floats for price math, no randomness, no clock,
no network. Standard library only.
"""

import json
import sys

SCALE = 10 ** 12          # pBTC per whole BTC; qty is counted in 10^-12 units
FEE_BPS = 30              # 0.30% per trade
ASSETS = ("ETH", "SOL", "RAY")
STEP_MS = 900000          # 15 minutes

# --- thresholds, in basis points (1 bp = 0.01%) unless noted otherwise ---
PROBE_RET4_BPS = 150      # probe: +1.5% over the last 4 candles (1 h)
ADD_RET4_BPS = 250        # add: +2.5% over the last 4 candles
EXIT_RET12_BPS = -200     # momentum exit: 12-candle return below -2%
TRAIL_BPS = 300           # trailing stop: 3% below the peak since fill
TRAIL_TIGHT_BPS = 200     # tightened trailing stop once +5% in profit
RATCHET_GAIN_BPS = 500    # profit at which the trailing stop tightens
HARD_STOP_BPS = 200       # hard stop: 2% below the fill price
PROFIT_TAKE_BPS = 1000    # partial profit-take at +10% from fill
ADD_MIN_GAIN_BPS = 60     # add only when the probe is +0.6% (covers fees)
EFFICIENCY_MIN = 46       # Kaufman efficiency ratio >= 0.46 for the add
MAX_POSITIONS = 2
REENTRY_COOLDOWN = 4      # candles after an exit before re-entering
MIN_HOLD_CANDLES = 8      # 2 h before momentum exit / profit-take may fire
BREAKER_BPS = 150         # portfolio drawdown that trips the breaker
BREAKER_COOLDOWN = 24     # candles of no-new-entries after a trip
ENTRY_CUTOFF_STEP = 280   # no normal entries at/after this step
FALLBACK_TIER1_STEP = 240  # relaxed probe from here if no filled trade yet
FALLBACK_TIER2_STEP = 280  # forced 20% buy from here if still no filled trade
LAST_DECISION_STEP = 286  # a decision here still fills at step 287's open


def bps_of(num, den):
    """num / den in basis points, integer, zero-guarded."""
    if den <= 0:
        return 0
    return (num * 10000) // den


class AssetState:
    """Price history, indicators and position state for one asset."""

    def __init__(self):
        self.closes = []          # close prices (pBTC), oldest first
        self.ema_short = None     # EMA(8), 2 h
        self.ema_long = None      # EMA(24), 6 h
        self.held = False
        self.entry_fill = 0       # fill price: the next candle's OPEN
        self.peak = 0             # highest price since fill, starts at fill
        self.hold_candles = 0     # candles held since the fill
        self.added = False        # confirmation add already placed
        self.profit_taken = False
        self.last_exit_step = -10 ** 9
        self.pending_buy = None   # spend (pBTC) of a buy waiting to fill
        self.pending_sell = None  # amount (10^-12 units) of a sell waiting

    # -- indicators (all integer) -----------------------------------------

    def add_close(self, close_p):
        self.closes.append(close_p)
        if self.ema_short is None:
            self.ema_short = close_p
            self.ema_long = close_p
        else:
            self.ema_short = (2 * close_p + 7 * self.ema_short) // 9
            self.ema_long = (2 * close_p + 23 * self.ema_long) // 25

    def n(self):
        return len(self.closes)

    def ret4_bps(self):
        """Return over the last 4 candles, in bps. None if too few closes."""
        if self.n() < 5:
            return None
        ref = self.closes[-5]
        return bps_of(self.closes[-1] - ref, ref)

    def ret12_bps(self):
        """Return over the last 12 candles, in bps. None if too few."""
        if self.n() < 13:
            return None
        ref = self.closes[-13]
        return bps_of(self.closes[-1] - ref, ref)

    def sma12(self):
        """Mean of the last 12 closes. None if too few."""
        if self.n() < 12:
            return None
        return sum(self.closes[-12:]) // 12

    def efficiency(self):
        """Kaufman efficiency ratio over 12 candles, scaled 0..100."""
        if self.n() < 13:
            return None
        start = self.closes[-13]
        net = abs(self.closes[-1] - start)
        total = 0
        for i in range(self.n() - 12, self.n()):
            total += abs(self.closes[i] - self.closes[i - 1])
        if total == 0:
            return 0
        return (net * 100) // total

    def atr_bps(self):
        """Mean absolute 1-candle change over the last 16, in bps."""
        if self.n() < 17:
            return 0
        total = 0
        for i in range(self.n() - 16, self.n()):
            total += abs(self.closes[i] - self.closes[i - 1])
        avg = total // 16
        return bps_of(avg, self.closes[-1])

    def risk_factor(self):
        """0.10..1.00 scaled x100: high volatility -> low factor."""
        rf = 100 - (self.atr_bps() // 2)
        if rf < 10:
            rf = 10
        if rf > 100:
            rf = 100
        return rf

    def trend_up(self):
        if self.ema_short is None or self.ema_long is None:
            return False
        return self.ema_short > self.ema_long


class Bot:
    """Local mirror of the engine's accounting, per the kit rules."""

    def __init__(self):
        self.balance = SCALE       # 1.00 BTC in pBTC
        self.pos = {a: 0 for a in ASSETS}
        self.latest_close = {a: 0 for a in ASSETS}
        self.states = {a: AssetState() for a in ASSETS}
        self.filled_trades = 0
        self.peak_equity = SCALE
        self.breaker_until = -10 ** 9
        self.t_first = None

    def value(self, asset, price_p):
        """BTC value (pBTC) of a position at price_p: floor(q * p / 10^12)."""
        return self.pos[asset] * price_p // SCALE

    def total_holdings(self):
        """E: BTC balance + every position at its latest close."""
        total = self.balance
        for a in ASSETS:
            if self.latest_close[a] > 0 and self.pos[a] > 0:
                total += self.value(a, self.latest_close[a])
        return total

    def pending_spend(self):
        total = 0
        for a in ASSETS:
            if self.states[a].pending_buy is not None:
                total += self.states[a].pending_buy
        return total

    def any_pending_buy(self):
        for a in ASSETS:
            if self.states[a].pending_buy is not None:
                return True
        return False

    def n_positions(self):
        """Held positions plus buys waiting to fill (they will be held)."""
        n = 0
        for a in ASSETS:
            if self.states[a].held or self.states[a].pending_buy is not None:
                n += 1
        return n

    def try_buy(self, asset, pct, close_p):
        """Place a buy of pct% of total holdings, clamped to free balance.

        Returns the pct actually used, or None if no legal order exists.
        The engine rejects a buy whose spend exceeds the BTC balance less
        the spend of buys still waiting to fill, so clamp instead of
        rejecting outright (v1 dropped the whole order in that case).
        """
        total = self.total_holdings()
        if total <= 0 or close_p <= 0:
            return None
        spend = total * pct // 100
        avail = self.balance - self.pending_spend()
        if avail <= 0:
            return None
        if spend > avail:
            pct = avail * 100 // total
            if pct < 20:
                return None
            spend = total * pct // 100
        if spend <= 0:
            return None
        # Avoid a buy whose quantity would floor to 0 at the fill.
        est_qty = ((spend * (10000 - FEE_BPS) // 10000) * SCALE) // close_p
        if est_qty <= 0:
            return None
        self.states[asset].pending_buy = spend
        return pct

    def try_sell(self, asset, pct, close_p):
        """Place a sell of pct% of total holdings.

        pct >= 100 sells the whole position exactly (no flooring dust).
        Returns True if an order was placed.
        """
        qty = self.pos[asset]
        if qty <= 0 or close_p <= 0:
            return False
        if pct >= 100:
            amt = qty
        else:
            total = self.total_holdings()
            amt = ((total * pct // 100) * SCALE) // close_p
            if amt <= 0:
                return False
            if amt > qty:
                amt = qty
        self.states[asset].pending_sell = amt
        return True

    def settle(self, asset, open_p, step):
        """Settle this asset's pending order at this line's open (the fill).

        Fills happen at the next candle's open; the open on the line that
        arrives after the decision IS the fill price. Returns "buy"/"sell"
        or None. Per-asset flags are cleared only by this asset's own fill.
        """
        st = self.states[asset]
        if st.pending_buy is not None:
            spend = st.pending_buy
            st.pending_buy = None
            if open_p <= 0:
                return None
            qty = ((spend * (10000 - FEE_BPS) // 10000) * SCALE) // open_p
            if qty <= 0:
                return None  # rejected at the fill; no BTC taken
            self.balance -= spend
            self.pos[asset] += qty
            if not st.held:
                # New position (probe fill): anchor everything to the fill.
                st.held = True
                st.entry_fill = open_p  # stop anchors to the FILL, not close
                st.peak = open_p
                st.hold_candles = 0
                st.added = False
                st.profit_taken = False
            # An add fill leaves entry_fill, peak, hold_candles, added and
            # profit_taken untouched: the add must not reset the position's
            # anchors or re-arm a second add.
            self.filled_trades += 1
            return "buy"
        if st.pending_sell is not None:
            amt = st.pending_sell
            st.pending_sell = None
            if open_p <= 0:
                return None
            proceeds = (amt * open_p // SCALE) * (10000 - FEE_BPS) // 10000
            self.balance += proceeds
            self.pos[asset] -= amt
            self.filled_trades += 1
            if self.pos[asset] <= 0:
                self.pos[asset] = 0
                st.held = False
                st.entry_fill = 0
                st.peak = 0
                st.hold_candles = 0
                st.last_exit_step = step
            return "sell"
        return None


def main():
    bot = Bot()
    out = sys.stdout

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except Exception:
            out.write(json.dumps({"action": "hold"}) + "\n")
            out.flush()
            continue
        if not isinstance(d, dict):
            out.write(json.dumps({"action": "hold"}) + "\n")
            out.flush()
            continue
        try:
            asset = d["asset"]
            close_p = int(d["close"])
            open_p = int(d["open"])
            t = int(d["t"])
        except Exception:
            out.write(json.dumps({"action": "hold"}) + "\n")
            out.flush()
            continue
        if asset not in ASSETS or close_p <= 0 or open_p <= 0 or t <= 0:
            out.write(json.dumps({"action": "hold"}) + "\n")
            out.flush()
            continue

        if bot.t_first is None:
            bot.t_first = t
        step = (t - bot.t_first) // STEP_MS
        st = bot.states[asset]

        # 1. The pending order for this asset filled at this line's open.
        just_filled = bot.settle(asset, open_p, step)

        # 2. Update indicators with this candle's close.
        st.add_close(close_p)
        bot.latest_close[asset] = close_p
        if st.held:
            if just_filled != "buy":
                st.hold_candles += 1
            if close_p > st.peak:
                st.peak = close_p

        # 3. Portfolio circuit breaker, tracked on EVERY candle.
        total = bot.total_holdings()
        if total > bot.peak_equity:
            bot.peak_equity = total
        if bot.peak_equity > 0:
            dd = bps_of(bot.peak_equity - total, bot.peak_equity)
            if dd >= BREAKER_BPS:
                bot.breaker_until = step + BREAKER_COOLDOWN
                # Peak is NEVER reset downward on a trip.
        breaker_active = step < bot.breaker_until

        # 4. Decide for this line's asset only.
        action = {"action": "hold"}

        if st.pending_buy is not None or st.pending_sell is not None:
            action = {"action": "hold"}  # never stack a second order
        elif st.held:
            entry = st.entry_fill
            gain = bps_of(close_p - entry, entry) if close_p > entry else 0
            dd_fill = bps_of(entry - close_p, entry) if close_p < entry else 0
            dd_peak = bps_of(st.peak - close_p, st.peak) if close_p < st.peak else 0
            trail = TRAIL_TIGHT_BPS if gain >= RATCHET_GAIN_BPS else TRAIL_BPS
            ret12 = st.ret12_bps()

            if dd_fill >= HARD_STOP_BPS or dd_peak >= trail:
                # Hard stop from the fill, or trailing stop from the peak.
                if bot.try_sell(asset, 100, close_p):
                    action = {"action": "sell", "pct": 100}
            elif st.hold_candles >= MIN_HOLD_CANDLES and ret12 is not None \
                    and ret12 <= EXIT_RET12_BPS:
                # The burst is over.
                if bot.try_sell(asset, 100, close_p):
                    action = {"action": "sell", "pct": 100}
            elif not st.profit_taken and st.hold_candles >= MIN_HOLD_CANDLES \
                    and gain >= PROFIT_TAKE_BPS:
                # Partial profit-take: sell ~50% of the position.
                target = bot.pos[asset] // 2
                if target > 0:
                    target_value = target * close_p // SCALE
                    pct = target_value * 100 // total if total > 0 else 0
                    if 20 <= pct <= 100:
                        amt = ((total * pct // 100) * SCALE) // close_p
                        if amt > 0 and amt >= bot.pos[asset] // 4:
                            if bot.try_sell(asset, pct, close_p):
                                action = {"action": "sell", "pct": pct}
                                st.profit_taken = True
            elif not st.added and st.hold_candles >= 1 \
                    and step < ENTRY_CUTOFF_STEP and not breaker_active:
                # Confirmation add: burst confirmed AND trend is clean.
                ret4 = st.ret4_bps()
                eff = st.efficiency()
                sma = st.sma12()
                if ret4 is not None and eff is not None and sma is not None \
                        and ret4 > ADD_RET4_BPS and close_p > sma \
                        and eff >= EFFICIENCY_MIN and st.trend_up() \
                        and gain >= ADD_MIN_GAIN_BPS:
                    # Volatility-budgeted: 20-40% add, 60% total at low vol.
                    add_pct = 40 * st.risk_factor() // 100
                    if add_pct < 20:
                        add_pct = 20
                    if add_pct > 40:
                        add_pct = 40
                    used = bot.try_buy(asset, add_pct, close_p)
                    if used is not None:
                        action = {"action": "buy", "pct": used}
                        st.added = True
        else:
            # Flat: entries, in priority order: guarantee, relaxed, normal.
            # Each tier falls through to the next if it does not place.
            placed = False
            if bot.filled_trades == 0 and not bot.any_pending_buy() \
                    and FALLBACK_TIER2_STEP <= step <= LAST_DECISION_STEP:
                # Tier 2: forced 20% buy on the first asset seen. A decision
                # at step 286 still fills at step 287's open, so the trade
                # is guaranteed as long as it is placed by step 286.
                used = bot.try_buy(asset, 20, close_p)
                if used is not None:
                    action = {"action": "buy", "pct": used}
                    placed = True
            if not placed and bot.filled_trades == 0 \
                    and not bot.any_pending_buy() \
                    and FALLBACK_TIER1_STEP <= step < FALLBACK_TIER2_STEP:
                # Tier 1: buy 20% of the asset with the strongest 4-candle
                # return, if this line's asset is that asset.
                best = None
                best_ret = None
                for a in ASSETS:
                    r = bot.states[a].ret4_bps()
                    if r is None:
                        continue
                    if best_ret is None or r > best_ret:
                        best_ret = r
                        best = a
                if best is not None and asset == best:
                    used = bot.try_buy(asset, 20, close_p)
                    if used is not None:
                        action = {"action": "buy", "pct": used}
                        placed = True
            if not placed and step < ENTRY_CUTOFF_STEP and not breaker_active \
                    and bot.n_positions() < MAX_POSITIONS \
                    and step - st.last_exit_step >= REENTRY_COOLDOWN \
                    and st.n() >= 13:
                # Normal probe: burst over 1 h, 3 h return positive, close
                # above its 12-candle average.
                ret4 = st.ret4_bps()
                ret12 = st.ret12_bps()
                sma = st.sma12()
                if ret4 is not None and ret12 is not None and sma is not None \
                        and ret4 > PROBE_RET4_BPS and ret12 > 0 \
                        and close_p > sma:
                    used = bot.try_buy(asset, 20, close_p)
                    if used is not None:
                        action = {"action": "buy", "pct": used}

        out.write(json.dumps(action) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
