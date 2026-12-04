#!/usr/bin/env python3
"""BTC Ledger breakout bot (btc-ledger/v1, Python 3.13 stdlib only).

Reads one closed 15-minute candle per line on stdin, quoted in pBTC
(ETH, SOL, RAY against BTC), and answers each line with exactly one JSON
decision before the next line is read. Exits at end of input.

Idea
----
The practice window (1-4 Dec 2026) is flat chop for roughly two days and
then breaks out: all three alts gain 7-10% against BTC in the last ~12
hours. Chasing every 15-minute wiggle loses to the 0.3% fee and whipsaw
(the house one-candle momentum baseline finishes far below hold), so this
bot only trades genuine multi-hour breakouts and otherwise sits in BTC:

* BUY an asset when it is up at least 1.5% over the last 6 hours and still
  up at least 0.05% over the last 4 hours, with 33% of total holdings.
  At most three positions at once, and no new entries in the last 4 steps.
* SELL it all when it trails 2.5% below its peak close since entry, falls
  4% below its entry close, or is down 1% over the last 12 hours.
* GUARD: if the bot's own estimated equity falls 3% below its peak, it
  liquidates every position and stops buying for 8 steps.

Every amount is an exact integer (pBTC); no float ever touches a price.
The bot keeps its own ledger -- BTC balance, quantities, pending orders --
mirroring the replay rules (fills at the next candle's open, 0.3% fee),
so it can size buys against unspent BTC and estimate its equity for the
guard. It is fully deterministic: the same candles always give the same
decisions, with no randomness and no wall-clock or network use.
"""

import json
import sys

STEP_MS = 15 * 60 * 1000
PBTC = 10 ** 12
START_PBTC = PBTC
FEE_BPS = 30
BPS = 10_000
ASSETS = ("ETH", "SOL", "RAY")
# Both windows in the rules are 288 fifteen-minute steps.
TOTAL_STEPS = 288

# Strategy parameters (returns / moves in parts per million).
BUY_LAG = 24            # 6 hours of closes behind the entry test
BUY_THRESH = 15_000     # +1.5% over BUY_LAG
CONFIRM_LAG = 16        # 4 hours, the trend must still be up
CONFIRM_THRESH = 500    # +0.05% over CONFIRM_LAG
SELL_LAG = 48           # 12 hours behind the exit test
SELL_THRESH = 10_000    # -1% over SELL_LAG exits
TRAIL_PPM = 25_000      # sell 2.5% below the peak close since entry
STOP_PPM = 40_000       # sell 4% below the entry close
BUY_PCT = 33            # percent of total holdings per entry
MAX_POS = 3
GUARD_PPM = 30_000      # liquidate everything at a 3% equity drawdown
COOLDOWN_STEPS = 8      # steps without new buys after a guard liquidation
NO_ENTRY_LAST = 4       # no new entries in the final steps

HOLD = '{"action":"hold"}'


def _value(qty, price):
    """pBTC that qty (10^-12 units) is worth at price pBTC per unit."""
    return qty * price // PBTC


def _after_fee(amount):
    return amount * (BPS - FEE_BPS) // BPS


def _is_price(text):
    return (
        isinstance(text, str)
        and text.isascii()
        and text.isdigit()
        and 0 < len(text) <= 20
    )


class Bot:
    def __init__(self):
        self.closes = {a: [] for a in ASSETS}
        self.latest = {}
        self.pending = {}        # asset -> (side, t decided) awaiting its fill
        self.peak_close = {a: 0 for a in ASSETS}
        self.entry_close = {a: 0 for a in ASSETS}
        # Ledger mirror (same integer rules as the replay).
        self.btc = START_PBTC
        self.qty = {a: 0 for a in ASSETS}
        self.orders = []         # (asset, side, amount, t); buy amount = spend
        self.peak_eq = START_PBTC
        self.cool_until = -1
        self.step = 0
        self._t0 = None

    # -- ledger mirror -------------------------------------------------

    def _fill_for(self, asset, open_price, t):
        """Settle this asset's pending order at the open of its next candle.

        Called when the asset's next line arrives. An order whose next
        candle never comes (a gap, or the last step) is dropped unfilled.
        """
        kept = []
        for (a, side, amount, decided) in self.orders:
            if a != asset:
                kept.append((a, side, amount, decided))
                continue
            if t != decided + STEP_MS:
                continue  # no candle at the next step: rejected, no fill
            if side == "buy":
                qty = _after_fee(amount) * PBTC // open_price
                if qty:
                    self.btc -= amount
                    self.qty[asset] += qty
            else:
                self.btc += _after_fee(_value(amount, open_price))
                self.qty[asset] -= amount
        self.orders = kept

    def _equity(self):
        total = self.btc
        for a, q in self.qty.items():
            if q > 0:
                total += _value(q, self.latest[a])
        return total

    # -- decisions ------------------------------------------------------

    def _sell(self, asset, close, t, pct=100):
        eq = self._equity()
        want = eq * pct // 100
        already = sum(
            amt for (a, s, amt, _) in self.orders
            if s == "sell" and a == asset
        )
        left = self.qty[asset] - already
        if left <= 0:
            return HOLD
        qty = want * PBTC // close
        if qty <= 0:
            return HOLD
        qty = min(qty, left)
        self.orders.append((asset, "sell", qty, t))
        self.pending[asset] = ("sell", t)
        return '{"action":"sell","pct":%d}' % pct

    def _decide(self, asset, t, close):
        history = self.closes[asset]
        eq = self._equity()

        # Equity guard: a 3% drawdown from the bot's own peak liquidates
        # everything and pauses new entries for a few steps.
        if eq < self.peak_eq * (1_000_000 - GUARD_PPM) // 1_000_000:
            if self.qty[asset] > 0:
                return self._sell(asset, close, t)
            self.cool_until = self.step + COOLDOWN_STEPS
            return HOLD
        if self.step < self.cool_until:
            return HOLD

        def ret(lag):
            if len(history) <= lag:
                return None
            return (close - history[-lag - 1]) * 1_000_000 // history[-lag - 1]

        if self.qty[asset] > 0:
            if close > self.peak_close[asset]:
                self.peak_close[asset] = close
            if TRAIL_PPM and close < self.peak_close[asset] * (1_000_000 - TRAIL_PPM) // 1_000_000:
                return self._sell(asset, close, t)
            if STOP_PPM and close < self.entry_close[asset] * (1_000_000 - STOP_PPM) // 1_000_000:
                return self._sell(asset, close, t)
            r = ret(SELL_LAG)
            if r is not None and r < -SELL_THRESH:
                return self._sell(asset, close, t)
            return HOLD

        # Not holding: enter only on a confirmed multi-hour breakout.
        if sum(1 for q in self.qty.values() if q > 0) >= MAX_POS:
            return HOLD
        if self.step >= TOTAL_STEPS - NO_ENTRY_LAST:
            return HOLD
        r = ret(BUY_LAG)
        if r is None or r < BUY_THRESH:
            return HOLD
        rc = ret(CONFIRM_LAG)
        if rc is None or rc < CONFIRM_THRESH:
            return HOLD
        waiting = sum(amt for (_, s, amt, _) in self.orders if s == "buy")
        spend = eq * BUY_PCT // 100
        if spend > self.btc - waiting:
            return HOLD
        self.orders.append((asset, "buy", spend, t))
        self.pending[asset] = ("buy", t)
        self.peak_close[asset] = close
        self.entry_close[asset] = close
        return '{"action":"buy","pct":%d}' % BUY_PCT

    def decide(self, line):
        """One decision line for one input line; unparseable input is a hold."""
        try:
            candle = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(candle, dict):
            return HOLD
        asset = candle.get("asset")
        t = candle.get("t")
        open_ = candle.get("open")
        close = candle.get("close")
        if asset not in ASSETS or type(t) is not int:
            return HOLD
        if not (_is_price(open_) and _is_price(close)):
            return HOLD
        if self._t0 is None:
            # First line seen: its close time anchors step 0. Lines of one
            # step share their close time; steps are STEP_MS apart.
            self._t0 = t
        self.step = (t - self._t0) // STEP_MS
        self._fill_for(asset, int(open_), t)
        self.latest[asset] = int(close)
        self.closes[asset].append(int(close))
        decision = self._decide(asset, t, int(close))
        eq = self._equity()
        if eq > self.peak_eq:
            self.peak_eq = eq
        return decision


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(bot.decide(line) + "\n")
        out.flush()


main()
