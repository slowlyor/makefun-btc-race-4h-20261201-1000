"""cbBTC 1-minute scalp bot for make.fun btc-race-4h-20261201-1000.

Strategy (from dev-window analysis, 1440 one-minute cbBTC/USDC bars):
  * One-minute price moves are tiny (std ~7.5 bps) while a full-size round
    trip costs ~26 bps in fees, slippage and pool impact, so no short-horizon
    signal beats the cost of trading. The only robust edge in the data is
    the positive drift (dev window drifted +290 bps): be long most of the
    time and trade as little as possible.
  * Core: buy 850 of the 1000 USDC on the first tradable bar and hold it to
    the end of the window, so the position rides the drift.
  * Activity: the race requires at least 20 filled orders per 240-bar
    window. A pace rule rebalances 105 USDC toward the 850 target position
    whenever filled trades fall behind one trade per 10 bars (with a
    tolerance of 2). Buys happen when the position is at or below target,
    sells when it is above it, so the rebalancing sells into strength and
    buys weakness while keeping the position between 650 and 950 USDC.
    Every slice is 105 USDC, safely above the 100 USDC minimum notional.
  * All decisions use only the bars and fills the harness sends; integer
    arithmetic only, no randomness, no clock, no environment, no files.

Protocol: agent-fun/bars-replay/v1, spoken through the kit's Python shim
(vendor/makefun_bars.py, copied byte for byte from the kit).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# Amounts in micro-USDC (quote units, 1 USDC = 1_000_000).
CORE_USDC = 850_000_000
TARGET_USDC = 850_000_000
SLICE_USDC = 105_000_000
LOW_USDC = 650_000_000
HIGH_USDC = 950_000_000
CASH_FLOOR_USDC = 750_000_000

# One trade per 10 bars, allowed to lag by 2 trades before rebalancing.
PACE_BARS_PER_TRADE = 10
PACE_TOLERANCE = 2

MAX_SLIPPAGE_BPS = 100


class Bot:
    """Holds the trade count; everything else comes from the harness state."""

    def __init__(self):
        self.trades = 0

    def qty_for_value(self, state, value_units, price):
        """Base qty worth `value_units` micro-USDC at `price` (integer math)."""
        sym = state.symbols[SYMBOL]
        return (
            value_units
            * 10 ** (sym["qty_scale"] + sym["price_scale"])
            // (10 ** state.hello["capital"]["quote_scale"] * price)
        )

    def on_batch(self, state, batch):
        # Count our own filled orders (the harness's _flatten_ close excluded).
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled" and not str(fill.get("client_id", "")).startswith("_"):
                self.trades += 1
        if state.warming_up:
            return []
        close = state.close(SYMBOL)
        if close is None:
            return []
        holding = state.positions.get(SYMBOL)
        qty = holding.qty if holding is not None else 0
        pos_value = state.value(SYMBOL, qty) if qty else 0

        # Core entry: first tradable bar, or any time we somehow hold nothing.
        if qty == 0:
            spend = min(CORE_USDC, state.cash)
            min_notional = int(state.hello["fees"]["min_notional_quote_units"])
            if spend >= min_notional and spend > 0:
                return [
                    {
                        "side": "buy",
                        "symbol": SYMBOL,
                        "notional_quote_units": int(spend),
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    }
                ]
            return []

        # Pace rule: rebalance 105 USDC toward the 850 target while behind.
        elapsed = state.seq - state.warmup_bars
        if self.trades < elapsed / PACE_BARS_PER_TRADE - PACE_TOLERANCE:
            if (
                pos_value <= TARGET_USDC
                and state.cash >= SLICE_USDC
                and pos_value < HIGH_USDC
            ):
                return [
                    {
                        "side": "buy",
                        "symbol": SYMBOL,
                        "notional_quote_units": SLICE_USDC,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    }
                ]
            if pos_value > LOW_USDC:
                sell_qty = min(self.qty_for_value(state, SLICE_USDC, close), qty)
                if sell_qty > 0:
                    return [
                        {
                            "side": "sell",
                            "symbol": SYMBOL,
                            "qty": int(sell_qty),
                            "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        }
                    ]
            # Cash is short for a buy and the position is rich: free cash.
            if state.cash < SLICE_USDC and pos_value > CASH_FLOOR_USDC:
                sell_qty = min(self.qty_for_value(state, SLICE_USDC, close), qty)
                if sell_qty > 0:
                    return [
                        {
                            "side": "sell",
                            "symbol": SYMBOL,
                            "qty": int(sell_qty),
                            "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        }
                    ]
        return []


if __name__ == "__main__":
    makefun_bars.run(Bot().on_batch)
