"""Stocks race bot: slow cross-sectional rotation, tranched execution.

Design (long only, four xStocks: NVDAX, QQQX, SPYX, TSLAX):

A round trip costs roughly 35-45 bps in fees, slippage and price impact,
so on a one-minute tape activity is poison: the house's own active
baselines churn themselves to a loss. This bot therefore behaves like a
disciplined holder, not a scalper:

- Every REBAL bars it ranks the four symbols by trailing LOOKBACK-bar
  return and holds the top MAX_POSITIONS whose return clears +0.1%,
  each at an equal share of a mostly-invested book. Between rebalances it
  does nothing unless a held symbol's weight drifts far from its target
  (then it trims or tops up once) or the position falls STOP below its
  entry close (a catastrophe stop; the symbol then sits out until the
  rebalance after next).
- Rotation sells leave first and the buys follow once the sells have
  filled, so a buy is always funded by cash actually in hand.
- Orders are executed in two tranches one bar apart (half now, half on
  the next batch). Fees are proportional to size, so splitting costs
  nothing extra; it halves the price impact of each fill and keeps the
  bot's order flow steady. A catastrophe stop is never tranched: it
  leaves in one order.
- Fully deterministic: every decision is a pure function of the bars
  seen so far. No clock, no network, no randomness.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

LOOKBACK = 240         # trailing-return window for ranking, in bars
REBAL = 120            # bars between rebalances
MIN_RET = 0.001        # a target symbol's trailing return must exceed +0.1%
MAX_POSITIONS = 3      # most symbols held at once
INVEST_FRAC = 0.93     # share of equity the book aims to hold in positions
DRIFT = 0.08           # trim a held symbol when its weight is this far over target (share of equity)
STOP = 0.025           # catastrophe stop: 2.5% under the entry close
TRANCHE_MIN = 50_000_000  # split an order only when it is worth at least $50
MAX_SLIPPAGE_BPS = 10_000


class SymbolState:
    __slots__ = ("closes", "entry_close", "banned_until")

    def __init__(self):
        self.closes = []          # latest close per batch (None before the first bar)
        self.entry_close = None   # close when the current position was first seen
        self.banned_until = -1    # first seq at which the symbol may be bought again


class Bot:
    def __init__(self):
        self.symbols = {}
        self.targets = []          # symbols the book currently wants to hold
        self.entering = None       # targets to start buying once sells have filled
        self.pending_sells = []    # symbols whose rotation exit needs its second tranche
        self.pending_buys = []     # (symbol, notional cap) second tranches to send next batch
        self.next_rebal = None

    def on_hello(self, state):
        for info in state.hello["symbols"]:
            self.symbols[info["symbol"]] = SymbolState()
        self.next_rebal = max(LOOKBACK, state.warmup_bars)

    def _trailing_return(self, s):
        if len(s.closes) <= LOOKBACK:
            return None
        now = s.closes[-1]
        then = s.closes[-1 - LOOKBACK]
        if now is None or then is None or then == 0:
            return None
        return now / then - 1.0

    def _target_weight(self, state):
        if not self.targets:
            return 0
        return int(state.equity * INVEST_FRAC / len(self.targets))

    def _split_buy(self, state, symbol, want, orders):
        """Append a buy of `want` for symbol, tranched; queue the second half."""
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        if want >= TRANCHE_MIN and want // 2 >= min_notional:
            first = want // 2
            self.pending_buys.append((symbol, want - first))
            want = first
        orders.append({
            "side": "buy",
            "symbol": symbol,
            "notional_quote_units": want,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        })

    def _buy_orders(self, state, symbols, orders):
        """Buys bringing the given symbols toward their target weight."""
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        cash_left = state.cash - sum(o["notional_quote_units"] for o in orders if o["side"] == "buy")
        target = self._target_weight(state)
        for symbol in symbols:
            held = state.positions.get(symbol)
            held_value = state.value(symbol, held.qty) if held else 0
            want = target - held_value
            want = min(want, state.weight_room(symbol), cash_left)
            if want < min_notional:
                continue
            self._split_buy(state, symbol, want, orders)
            cash_left -= want

    def _sell_order(self, symbol, qty):
        return {
            "side": "sell",
            "symbol": symbol,
            "qty": qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def on_batch(self, state, batch):
        for symbol, s in self.symbols.items():
            s.closes.append(state.close(symbol))
        if state.warming_up:
            return []

        # Track entries (for the catastrophe stop) and bans.
        for symbol, s in self.symbols.items():
            held = symbol in state.positions
            if held and s.entry_close is None:
                s.entry_close = state.close(symbol)
            elif not held:
                s.entry_close = None

        orders = []

        # Catastrophe stops first: they leave whole, and they cancel any
        # queued second tranche of the symbol, in or out.
        stopped = set()
        for symbol in list(state.positions):
            if symbol in self.pending_sells:
                continue
            s = self.symbols[symbol]
            close = state.close(symbol)
            if close is not None and s.entry_close is not None and close <= s.entry_close * (1.0 - STOP):
                orders.append(self._sell_order(symbol, state.positions[symbol].qty))
                s.banned_until = state.seq + 2 * REBAL
                stopped.add(symbol)
        if stopped:
            self.pending_buys = [(s, n) for s, n in self.pending_buys if s not in stopped]
            if self.entering is not None:
                self.entering = [s for s in self.entering if s not in stopped]

        # Second tranches of rotation exits: sell whatever is still held.
        if self.pending_sells:
            for symbol in self.pending_sells:
                held = state.positions.get(symbol)
                if held is not None and held.qty > 0:
                    orders.append(self._sell_order(symbol, held.qty))
            self.pending_sells = []
            if self.entering is None:
                self.entering = list(self.targets)
            return orders[: state.hello["caps"]["max_orders_per_bar"]]

        # Buys queued by the rotation whose sells have now filled.
        if self.entering is not None:
            entering, self.entering = self.entering, None
            self._buy_orders(state, entering, orders)
            return orders[: state.hello["caps"]["max_orders_per_bar"]]

        # Second tranches of buys.
        if self.pending_buys:
            queued, self.pending_buys = self.pending_buys, []
            min_notional = int(state.hello["fees"]["min_notional_quote_units"])
            cash_left = state.cash - sum(o["notional_quote_units"] for o in orders if o["side"] == "buy")
            for symbol, cap in queued:
                if symbol in stopped or state.seq < self.symbols[symbol].banned_until:
                    continue
                want = min(cap, state.weight_room(symbol), cash_left)
                if want < min_notional:
                    continue
                orders.append({
                    "side": "buy",
                    "symbol": symbol,
                    "notional_quote_units": want,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
                cash_left -= want

        if orders:
            return orders[: state.hello["caps"]["max_orders_per_bar"]]
        if state.seq < self.next_rebal:
            return []
        self.next_rebal = state.seq + REBAL

        # Rank and pick the new target set.
        ranked = []
        for symbol, s in self.symbols.items():
            ret = self._trailing_return(s)
            if ret is not None and ret > MIN_RET and state.seq >= s.banned_until:
                ranked.append((ret, symbol))
        ranked.sort(key=lambda x: (-x[0], x[1]))
        self.targets = [symbol for _ret, symbol in ranked[:MAX_POSITIONS]]

        # Rotation exits, tranched unless the position is small.
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        exits = [symbol for symbol in list(state.positions) if symbol not in self.targets]
        for symbol in exits:
            held = state.positions[symbol]
            held_value = state.value(symbol, held.qty)
            if held_value >= TRANCHE_MIN and state.value(symbol, held.qty // 2) >= min_notional and held.qty // 2 > 0:
                orders.append(self._sell_order(symbol, held.qty // 2))
                self.pending_sells.append(symbol)
            else:
                orders.append(self._sell_order(symbol, held.qty))
        if exits:
            self.entering = list(self.targets)
            return orders[: state.hello["caps"]["max_orders_per_bar"]]

        # No rotation: top up what is missing and trim large overweight.
        self._buy_orders(state, self.targets, orders)
        target = self._target_weight(state)
        for symbol in self.targets:
            held = state.positions.get(symbol)
            if held is None:
                continue
            held_value = state.value(symbol, held.qty)
            if held_value - target > state.equity * DRIFT:
                excess = held_value - target
                qty = held.qty * excess // held_value if held_value > 0 else 0
                if qty > 0 and (qty == held.qty or state.value(symbol, qty) >= min_notional):
                    orders.append(self._sell_order(symbol, qty))
        return orders[: state.hello["caps"]["max_orders_per_bar"]]


_bot = Bot()
makefun_bars.run(_bot.on_batch, on_hello=_bot.on_hello)
