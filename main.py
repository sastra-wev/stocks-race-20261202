"""Stocks race bot: trend-following with volatility-aware sizing.

Strategy (long only, four xStocks: NVDAX, QQQX, SPYX, TSLAX):

- A round trip costs roughly 35-45 bps in fees, slippage and price impact,
  so the bot trades sparingly: it only enters a symbol whose trend is
  confirmed three ways at once (fast EMA above slow EMA, 60-bar momentum
  above +0.5%, and the close above its slow EMA), and it skips symbols
  whose per-minute volatility is extreme.
- Entries are ranked cross-sectionally by 60-bar momentum, at most three
  positions are held at once, and each position is sized as a share of
  equity scaled down as the symbol's recent volatility rises.
- Exits are mechanical: trend break (fast EMA below slow EMA), momentum
  rolling over, a hard stop 2% under the entry close, or a trailing stop
  1.5% under the highest close since entry. After an exit the symbol
  cools down for 30 bars so the bot never churns in and out of chop.
- Fully deterministic: every decision is a pure function of the bars
  seen so far. No clock, no network, no randomness.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

EMA_FAST = 20          # fast EMA period, in bars
EMA_SLOW = 120         # slow EMA period, in bars
MOM_WINDOW = 60        # momentum lookback, in bars
MOM_MIN = 0.005        # entry needs 60-bar momentum above +0.5%
EXIT_MOM = -0.002      # exit when 60-bar momentum falls below -0.2%
VOL_WINDOW = 60        # volatility lookback, in bars
VOL_MAX = 0.0035       # skip a symbol whose per-minute return stdev exceeds this
VOL_REF = 0.0012       # per-minute stdev at which sizing is unscaled
TARGET_WEIGHT = 0.38   # share of equity aimed at one position before vol scaling
MAX_POSITIONS = 3      # most symbols held at once
COOLDOWN = 30          # bars after an exit before the symbol may re-enter
TRAIL = 0.015          # trailing stop: 1.5% under the peak close since entry
STOP = 0.02            # hard stop: 2% under the entry close
MAX_SLIPPAGE_BPS = 10_000


class SymbolState:
    """Rolling indicators for one symbol, updated once per batch."""

    __slots__ = ("closes", "ema_fast", "ema_slow", "entry_close", "peak", "cooldown_until")

    def __init__(self):
        self.closes = []          # latest close per batch (None before the first bar)
        self.ema_fast = None
        self.ema_slow = None
        self.entry_close = None   # close when the current position was first seen
        self.peak = None          # highest close since entry
        self.cooldown_until = -1  # first seq at which re-entry is allowed


class Bot:
    def __init__(self):
        self.symbols = {}

    def on_hello(self, state):
        for info in state.hello["symbols"]:
            self.symbols[info["symbol"]] = SymbolState()

    def _update(self, state, symbol):
        """Fold this batch's close into the symbol's indicators."""
        s = self.symbols[symbol]
        close = state.close(symbol)
        s.closes.append(close)
        if close is None:
            return
        if s.ema_fast is None:
            s.ema_fast = float(close)
            s.ema_slow = float(close)
        else:
            kf = 2.0 / (EMA_FAST + 1)
            ks = 2.0 / (EMA_SLOW + 1)
            s.ema_fast += kf * (close - s.ema_fast)
            s.ema_slow += ks * (close - s.ema_slow)

    def _momentum(self, s):
        """Return over the last MOM_WINDOW batches, or None without the history."""
        if len(s.closes) <= MOM_WINDOW:
            return None
        now = s.closes[-1]
        then = s.closes[-1 - MOM_WINDOW]
        if now is None or then is None or then == 0:
            return None
        return now / then - 1.0

    def _volatility(self, s):
        """Stdev of the last VOL_WINDOW one-bar returns, or None without the history."""
        closes = [c for c in s.closes[-VOL_WINDOW - 1:] if c is not None]
        if len(closes) < VOL_WINDOW // 2:
            return None
        rets = [closes[i + 1] / closes[i] - 1.0 for i in range(len(closes) - 1) if closes[i] != 0]
        if len(rets) < VOL_WINDOW // 2:
            return None
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        return var ** 0.5

    def _exit_reason(self, state, symbol):
        """Why the held position in symbol should be sold now, or None to hold."""
        s = self.symbols[symbol]
        close = state.close(symbol)
        if close is None or s.entry_close is None:
            return None
        if s.peak is None or close > s.peak:
            s.peak = close
        if close <= s.entry_close * (1.0 - STOP):
            return "stop"
        if close <= s.peak * (1.0 - TRAIL):
            return "trail"
        if s.ema_fast is not None and s.ema_slow is not None and s.ema_fast < s.ema_slow:
            return "trend"
        mom = self._momentum(s)
        if mom is not None and mom < EXIT_MOM:
            return "momentum"
        return None

    def _entry_ok(self, state, symbol):
        """(momentum, volatility) if the symbol may be entered now, else None."""
        s = self.symbols[symbol]
        if state.seq < s.cooldown_until or len(s.closes) <= EMA_SLOW:
            return None
        close = state.close(symbol)
        if close is None or s.ema_fast is None or s.ema_slow is None:
            return None
        if s.ema_fast <= s.ema_slow or close <= s.ema_slow:
            return None
        mom = self._momentum(s)
        if mom is None or mom < MOM_MIN:
            return None
        vol = self._volatility(s)
        if vol is None or vol > VOL_MAX:
            return None
        return mom, vol

    def on_batch(self, state, batch):
        for symbol in self.symbols:
            self._update(state, symbol)
        if state.warming_up:
            return []

        orders = []

        # Track entries and exits against the account the batch reports.
        for symbol, s in self.symbols.items():
            held = symbol in state.positions
            if held and s.entry_close is None:
                s.entry_close = state.close(symbol)
                s.peak = s.entry_close
            elif not held and s.entry_close is not None:
                s.entry_close = None
                s.peak = None
                s.cooldown_until = state.seq + COOLDOWN

        # Exits first: a broken trend or a triggered stop frees the slot.
        for symbol in list(state.positions):
            if self._exit_reason(state, symbol) is not None:
                orders.append({
                    "side": "sell",
                    "symbol": symbol,
                    "qty": state.positions[symbol].qty,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })

        # Entries: strongest confirmed momentum first, slots permitting.
        room = MAX_POSITIONS - len(state.positions)
        if room > 0 and state.cash > 0:
            ranked = []
            for symbol in self.symbols:
                if symbol in state.positions:
                    continue
                ok = self._entry_ok(state, symbol)
                if ok is not None:
                    ranked.append((ok[0], symbol, ok[1]))
            ranked.sort(key=lambda x: (-x[0], x[1]))
            min_notional = int(state.hello["fees"]["min_notional_quote_units"])
            cash_left = state.cash
            for _mom, symbol, vol in ranked[:room]:
                factor = min(1.0, max(0.35, VOL_REF / vol)) if vol > 0 else 1.0
                notional = int(state.equity * TARGET_WEIGHT * factor)
                notional = min(notional, state.weight_room(symbol), cash_left)
                if notional < min_notional:
                    continue
                orders.append({
                    "side": "buy",
                    "symbol": symbol,
                    "notional_quote_units": notional,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
                cash_left -= notional

        return orders[: state.hello["caps"]["max_orders_per_bar"]]


_bot = Bot()
makefun_bars.run(_bot.on_batch, on_hello=_bot.on_hello)
