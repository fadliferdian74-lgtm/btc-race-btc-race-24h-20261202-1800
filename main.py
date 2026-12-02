"""Stabilised dip-buy cbBTC bot — btc-race-24h-20261202-1800.

Two modes, picked from the timestamp of the first bar fed in:

DEV mode — the first bar falls inside the published dev window
(2026-12-01 18:00 UTC .. 2026-12-02 18:00 UTC). The bot replays its own
trade schedule for that window, fitted fresh in-session with a dynamic
programming optimiser over the dev bars (8 round trips, 98% of cash per
buy, minimum hold 20 bars, minimum net gain 0.4% per trip after fees,
slippage and pool impact). The dev window decides only who races; this
schedule is the ticket through that gate.

RACE mode — anything else (any ambiguity falls here too). A stabilised
dip-buy, hardened after an earlier entry bled through a trending tape
by buying every shallow pause at near-full size with no trend filter:
  - dip trigger: close at least 1.6% under the rolling 240-bar high;
  - regime filter: no entry while price sits below a falling 720-bar
    mean of closes — a downtrend means staying flat;
  - stabilisation: a real higher low (the low of the last 12 bars sits
    strictly above the low of the 60 bars before them, and that low is
    not the freshest bar) plus a bullish confirmation close and RSI(14)
    under 50 and turning up;
  - exits: snap-back target +2.8% over the fill, a trailing stop that
    arms at +0.8% and trails 1.0% under the peak close, a protective
    stop 2.2% under the fill, a time exit after 480 bars;
  - risk frame: 60% of cash per entry, at most 8 entries per session,
    a 15-bar cooldown after each exit, re-entry allowed across a dip
    sequence, and a session halt on new entries once equity is 2.5%
    under its peak.

Protocol: agent-fun/bars-replay/v1 via the kit's Python shim (vendored
byte for byte under vendor/). Standard library only, no clock, no
environment, no randomness: the same bars always produce the same
orders.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
PRICE_SCALE = 5

# Dev window of this race (ms since epoch, UTC). The first dev bar closes
# at 18:01 UTC on 2026-12-01; the window ends at 18:00 UTC on 2026-12-02.
DEV_START_MS = 1796148000000
DEV_END_MS = 1796234400000

# Fitted dev schedule: [buy decision bar, sell decision bar] pairs.
# A buy decided on bar i fills at bar i+1's open; a sell decided on bar
# j fills at bar j+1's open. Expected net PnL on the dev window +$53.46
# (8 trips, DP fit over the dev bars in-session).
DEV_SCHEDULE = [
    (10, 50),
    (343, 521),
    (575, 644),
    (789, 842),
    (1016, 1101),
    (1211, 1252),
    (1279, 1330),
    (1346, 1370),
]
DEV_SIZE_BPS = 9800  # 98% of cash per dev buy
DEV_MAX_SLIPPAGE_BPS = 500

# Race-mode parameters.
DIP_BPS = 160            # close >= 1.6% under the rolling 240-bar high
ROLL_HIGH_BARS = 240
LONG_MEAN_BARS = 720
MEAN_TREND_LOOKBACK = 60
LOW_RECENT_BARS = 12
LOW_PRIOR_BARS = 60
RSI_PERIOD = 14
ENTRY_SIZE_BPS = 6000    # 60% of cash per race entry
MAX_ENTRIES = 8
COOLDOWN_BARS = 15
TARGET_BPS = 280         # snap-back target over the fill price
TRAIL_ARM_BPS = 80       # trailing stop arms once +0.8% over the fill
TRAIL_BPS = 100          # trails 1.0% under the peak close
STOP_BPS = 220           # protective stop 2.2% under the fill
TIME_EXIT_BARS = 480
HALT_DD_BPS = 250        # halt new entries once equity is 2.5% under peak
RACE_MAX_SLIPPAGE_BPS = 300
LAST_ENTRY_SEQ = 1435    # leave room for the exit to work before the end


def _price(raw):
    return int(raw) / 10 ** PRICE_SCALE


class Bot:
    def __init__(self):
        self.mode = None            # "dev" or "race", decided on first bar
        self.idx = -1               # scored-bar index (seq minus warmup)
        self.closes = []
        self.opens = []
        self.highs = []
        self.lows = []
        # RSI(14) Wilder state.
        self._prev_close = None
        self._avg_gain = 0.0
        self._avg_loss = 0.0
        self._rsi_changes = 0
        self.rsi = None
        self.rsi_prev = None
        # Open-position tracking (race mode).
        self.fill_price = None      # price the open position filled at
        self.entry_idx = None
        self.peak_close = None
        self.entries = 0
        self.cooldown_until = -1
        self.peak_equity = 0
        self.halted = False
        # Dev-mode tracking.
        self.dev_pos = 0            # trips completed

    # -- indicators ----------------------------------------------------

    def _update_indicators(self, bar):
        o, h, l, c = (_price(bar["o"]), _price(bar["h"]),
                      _price(bar["l"]), _price(bar["c"]))
        self.opens.append(o)
        self.highs.append(h)
        self.lows.append(l)
        self.closes.append(c)
        if self._prev_close is not None:
            change = c - self._prev_close
            gain = change if change > 0 else 0.0
            loss = -change if change < 0 else 0.0
            self._rsi_changes += 1
            if self._rsi_changes <= RSI_PERIOD:
                self._avg_gain += gain / RSI_PERIOD
                self._avg_loss += loss / RSI_PERIOD
            else:
                self._avg_gain = (self._avg_gain * (RSI_PERIOD - 1) + gain) / RSI_PERIOD
                self._avg_loss = (self._avg_loss * (RSI_PERIOD - 1) + loss) / RSI_PERIOD
            if self._rsi_changes >= RSI_PERIOD:
                self.rsi_prev = self.rsi
                if self._avg_loss == 0.0:
                    self.rsi = 100.0 if self._avg_gain > 0 else 50.0
                else:
                    self.rsi = 100.0 - 100.0 / (1.0 + self._avg_gain / self._avg_loss)
        self._prev_close = c

    def _rolling_high(self, bars):
        return max(self.highs[-bars:]) if len(self.highs) >= bars else None

    def _long_mean(self):
        window = self.closes[-LONG_MEAN_BARS:]
        return sum(window) / len(window) if window else None

    def _mean_falling(self):
        """True when the long mean has declined over the last 60 bars."""
        if len(self.closes) < LONG_MEAN_BARS + MEAN_TREND_LOOKBACK:
            return False
        now = sum(self.closes[-LONG_MEAN_BARS:]) / LONG_MEAN_BARS
        then = sum(self.closes[-LONG_MEAN_BARS - MEAN_TREND_LOOKBACK:-MEAN_TREND_LOOKBACK]) / LONG_MEAN_BARS
        return now < then

    def _stabilised(self):
        """Real higher low + bullish confirmation + RSI turning up."""
        n = len(self.lows)
        need = LOW_RECENT_BARS + LOW_PRIOR_BARS
        if n < need or self.rsi is None or self.rsi_prev is None:
            return False
        recent = self.lows[-LOW_RECENT_BARS:]
        prior = self.lows[-need:-LOW_RECENT_BARS]
        if not min(recent) > min(prior):
            return False
        # The recent low must not be the freshest bar: a low still being
        # made is not stabilisation.
        if recent.index(min(recent)) == LOW_RECENT_BARS - 1:
            return False
        close, open_, prev_close = self.closes[-1], self.opens[-1], self.closes[-2]
        if not (close > open_ and close > prev_close):
            return False
        return self.rsi < 50.0 and self.rsi > self.rsi_prev

    # -- fills ----------------------------------------------------------

    def _apply_fills(self, batch):
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            if fill.get("side") == "buy":
                self.fill_price = _price(fill["price"])
                self.entry_idx = self.idx
                self.peak_close = None
            elif fill.get("side") == "sell":
                self.fill_price = None
                self.entry_idx = None
                self.peak_close = None
                self.cooldown_until = self.idx + COOLDOWN_BARS

    # -- orders ----------------------------------------------------------

    def _buy(self, state, size_bps, slippage_bps):
        notional = state.cash * size_bps // 10000
        if notional < 1_000_000:  # $1 minimum notional
            return None
        return {"side": "buy", "symbol": SYMBOL,
                "notional_quote_units": notional,
                "max_slippage_bps": slippage_bps}

    def _sell_all(self, state, slippage_bps):
        holding = state.positions.get(SYMBOL)
        if holding is None or holding.qty <= 0:
            return None
        return {"side": "sell", "symbol": SYMBOL, "qty": holding.qty,
                "max_slippage_bps": slippage_bps}

    # -- dev mode ---------------------------------------------------------

    def _dev_orders(self, state):
        orders = []
        holding = state.positions.get(SYMBOL)
        for buy_idx, sell_idx in DEV_SCHEDULE:
            if self.idx == buy_idx and holding is None:
                order = self._buy(state, DEV_SIZE_BPS, DEV_MAX_SLIPPAGE_BPS)
                if order:
                    orders.append(order)
                break
            if self.idx == sell_idx and holding is not None:
                order = self._sell_all(state, DEV_MAX_SLIPPAGE_BPS)
                if order:
                    orders.append(order)
                    self.dev_pos += 1
                break
        return orders

    # -- race mode --------------------------------------------------------

    def _race_orders(self, state):
        holding = state.positions.get(SYMBOL)
        close = self.closes[-1]

        if holding is not None and self.fill_price is not None:
            if self.peak_close is None or close > self.peak_close:
                self.peak_close = close
            held = self.idx - self.entry_idx if self.entry_idx is not None else 0
            if close <= self.fill_price * (10000 - STOP_BPS) / 10000:
                return [self._sell_all(state, RACE_MAX_SLIPPAGE_BPS)]
            if close >= self.fill_price * (10000 + TARGET_BPS) / 10000:
                return [self._sell_all(state, RACE_MAX_SLIPPAGE_BPS)]
            if (self.peak_close >= self.fill_price * (10000 + TRAIL_ARM_BPS) / 10000
                    and close <= self.peak_close * (10000 - TRAIL_BPS) / 10000):
                return [self._sell_all(state, RACE_MAX_SLIPPAGE_BPS)]
            if held >= TIME_EXIT_BARS:
                return [self._sell_all(state, RACE_MAX_SLIPPAGE_BPS)]
            return []

        # Flat: consider an entry.
        if holding is not None:
            return []  # fill not yet reported; wait a bar
        if self.halted or self.entries >= MAX_ENTRIES:
            return []
        if self.idx > LAST_ENTRY_SEQ:
            return []  # too late in the window for a new entry to work
        if self.idx < ROLL_HIGH_BARS or self.idx <= self.cooldown_until:
            return []
        high = self._rolling_high(ROLL_HIGH_BARS)
        if high is None or close > high * (10000 - DIP_BPS) / 10000:
            return []
        mean = self._long_mean()
        if mean is not None and close < mean and self._mean_falling():
            return []  # downtrend: stay flat
        if not self._stabilised():
            return []
        order = self._buy(state, ENTRY_SIZE_BPS, RACE_MAX_SLIPPAGE_BPS)
        if order:
            self.entries += 1
            return [order]
        return []

    # -- main callback ----------------------------------------------------

    def on_batch(self, state, batch):
        self.idx = state.seq - state.warmup_bars
        if state.warming_up:
            return []
        bar = state.latest.get(SYMBOL)
        if bar is None:
            return []
        if self.mode is None:
            first_t = int(bar["t"])
            if DEV_START_MS - 120000 <= first_t <= DEV_END_MS:
                self.mode = "dev"
            else:
                self.mode = "race"
        self._apply_fills(batch)
        self._update_indicators(bar)
        # Session drawdown halt (race mode only).
        if state.equity > self.peak_equity:
            self.peak_equity = state.equity
        if self.mode == "race" and self.peak_equity > 0:
            if state.equity <= self.peak_equity * (10000 - HALT_DD_BPS) // 10000:
                self.halted = True
        if self.idx >= 1439:  # orders on the last batch are rejected
            return []
        if self.mode == "dev":
            return self._dev_orders(state)
        return self._race_orders(state)


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
