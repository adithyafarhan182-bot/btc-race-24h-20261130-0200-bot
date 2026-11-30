"""Fresh-leg trend rider for CBBTC/USDC — make.fun btc-race-24h-20261130-0200.

Idea: the 24h dev window is flat (+0.15%) with slow grinds and one real
rally leg, and a full-size round trip costs ~26 bps in fees, slippage and
price impact. So the bot trades rarely and only on a fresh trend: it buys
all-in when the 180-bar (3h) return crosses up through +1.00%, then rides
the leg with a 1.2% trailing stop from the peak close and a 4% take-profit.
It sits in cash the rest of the time — no chop trading, no mean reversion.

Why this shape (measured on the dev window with a faithful replay):
- buy-and-hold nets -$2.77, dip-bounce -$19.49, mean reversion and EMA
  cross are all negative on this window; the only robustly positive
  family is the fresh 180-bar momentum cross with a wide trailing stop:
  +$7.76 to +$18.30 across trailing stops 1.0-2.0% and take-profits
  2.5-10%, one round trip, max drawdown ~1.7%.
- The trailing stop is wide on purpose: 1-minute noise is ~7 bps, but
  the rally leg pulls back 0.5-0.8% on the way up; a 0.6-0.8% trail gets
  shaken out, a 1.2% trail survives it.
- A fresh cross (not a level) keeps the bot from re-entering a stale
  trend that already ran: the entry must be the moment the 3h return
  first breaks above +1%.

Protocol: agent-fun/bars-replay/v1 via the vendored SDK shim (vendor/).
The bot answers every batch with exactly one reply. All decisions are
pure integer functions of the closes seen so far: no clock, no env, no
randomness — the two graded executions agree byte for byte.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"

# 180 one-minute bars = 3 hours of closes.
MOM_N = 180
# Fresh cross: 180-bar return crosses up through +1.00% (100 bps).
MOM_THR_BPS = 100
# Take profit: +4.00% from the buy fill price.
TP_BPS = 400
# Trailing stop: sell when the close falls 1.20% below the peak close.
TRAIL_BPS = 120
# Bars to wait after a sell before the next entry.
COOLDOWN_BARS = 30
# Max slippage vs the latest close (largest 1m move on dev: ~102 bps).
MAX_SLIP_BPS = 200
BPS = 10_000


def ret_bps(now, then):
    """Integer return in bps of now vs then (both ints, then > 0)."""
    return now * BPS // then - BPS


class Rider:
    """One-position trend rider. State is only closes and fill prices."""

    def __init__(self):
        self.closes = []
        self.entry_price = None  # fill price of the open buy (int, price scale)
        self.peak = None  # highest close seen while holding
        self.last_sell_seq = -10 ** 9
        self.signal_seq = -10 ** 9  # seq of the latest fresh cross seen

    def on_batch(self, state, batch):
        if state.warming_up:
            return []
        close = state.close(SYMBOL)
        if close is None:
            return []
        self.closes.append(close)

        holding = state.positions.get(SYMBOL)
        qty = holding.qty if holding is not None else 0

        # Sync with fills reported on this batch: a buy fill opens the
        # position (record its price), a sell fill closes it. Resetting
        # here — not when the order is sent — keeps the state right if
        # an order is ever rejected and the position stays open.
        for fill in batch.get("fills", []):
            if fill.get("symbol") != SYMBOL:
                continue
            if fill.get("status") != "filled":
                continue
            if fill.get("side") == "buy" and qty > 0 and self.entry_price is None:
                self.entry_price = int(fill["price"])
                self.peak = close
            elif fill.get("side") == "sell" and qty == 0:
                self.entry_price = None
                self.peak = None

        if qty > 0:
            if self.entry_price is None:
                # Position held but no fill seen: anchor at this close so
                # the trailing stop still guards the position.
                self.entry_price = close
                self.peak = close
            if close > self.peak:
                self.peak = close
            if ret_bps(close, self.entry_price) >= TP_BPS:
                return [self._sell(state, qty)]
            if ret_bps(close, self.peak) <= -TRAIL_BPS:
                return [self._sell(state, qty)]
            return []

        # Flat: look for a fresh 180-bar momentum cross. The signal stays
        # live for 5 bars so one rejected buy (slippage) does not lose
        # the entry outright; the return must still be above threshold.
        # Needs MOM_N + 2 closes: the current and the previous bar's
        # 180-bar returns.
        if len(self.closes) <= MOM_N + 1:
            return []
        if state.seq - self.last_sell_seq < COOLDOWN_BARS:
            return []
        now_r = ret_bps(self.closes[-1], self.closes[-1 - MOM_N])
        prev_r = ret_bps(self.closes[-2], self.closes[-2 - MOM_N])
        if prev_r <= MOM_THR_BPS < now_r:
            self.signal_seq = state.seq
        if now_r > MOM_THR_BPS and state.seq - self.signal_seq <= 5:
            if state.cash >= 1_000_000:  # at least 1 USDC to spend
                return [{
                    "side": "buy",
                    "symbol": SYMBOL,
                    "notional_quote_units": state.cash,
                    "max_slippage_bps": MAX_SLIP_BPS,
                }]
        return []

    def _sell(self, state, qty):
        self.last_sell_seq = state.seq
        return {
            "side": "sell",
            "symbol": SYMBOL,
            "qty": qty,
            "max_slippage_bps": MAX_SLIP_BPS,
        }


def main():
    rider = Rider()
    makefun_bars.run(rider.on_batch)


if __name__ == "__main__":
    main()
