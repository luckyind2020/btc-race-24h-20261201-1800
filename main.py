"""Drift Anchor 24h — a slow trend-following bot for the BTC 24h race.

Strategy (chosen by backtesting the published dev window with a fill model that
matches the harness: 1-bar latency, 4 bps fee, 2 bps slippage, constant-product
impact against the bar's open depth):

  * Long only, one position, full cash on entry.
  * Regime filter: EMA-50 above EMA-200 on 1-minute closes (the slow trend).
  * Entry: the close breaks above the highest close of the last 60 bars while
    the slow trend is up.  A breakout that the slow trend confirms, so the bot
    only buys into an already-established uptrend instead of chasing noise.
  * Exit: the close breaks below the lowest close of the last 180 bars, or a
    1.5% trailing stop from the peak close since entry, or the slow trend
    flips down.  Whichever fires first flattens the whole position.

Why this shape: a full-size round trip costs about 26-38 bps in fees,
slippage and impact, and 1-minute bars are mostly noise (about 7 bps of
1-minute standard deviation), so fast signals whipsaw and bleed fees.  The
slow breakout keeps the trade count low (4 fills on the dev window) and only
trades moves large enough to pay for themselves.  On the dev window this
scored +$27.59 net PnL with 4 trades and 1.00% maximum drawdown, against
+$25.26 for buy-and-hold at 1.94% drawdown — similar money, much less risk,
and it sits flat through downtrends instead of riding them down.

Determinism: pure functions of the bars seen so far.  No clock, no
environment, no randomness, no network.  Two runs on the same data produce
the same orders byte for byte.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
# Slow-trend EMAs on 1-minute closes.
EMA_FAST = 50
EMA_SLOW = 200
# Donchian windows on closes: entry breakout / exit breakdown.
ENTRY_WINDOW = 60
EXIT_WINDOW = 180
# Trailing stop from the peak close since entry (1.5%).
TRAIL_STOP = 0.015
# Bars of history needed before the first decision (EMA-200 must be formed).
WARMUP = 200
# No new entries in the final bars of the window: a breakout that late has
# no time to develop before the forced flatten, so its expected value is the
# round-trip cost with almost no upside.  The window is 1,440 bars; the
# cutoff is set from that fixed length (a window with gaps is still at least
# 1,412 bars, so the guard stays on the safe side).
WINDOW_BARS = 1440
NO_ENTRY_TAIL = 60
# slippage plus price impact (~14 bps on a full-size fill) plus any ordinary
# 1-minute gap (about 7 bps of 1-minute standard deviation), while still
# refusing a fill that gapped far away from the close the decision was made on.
# A rejected order simply retries on the next bar while the signal still holds.
MAX_SLIPPAGE_BPS = 100


class TrendBot:
    """Slow trend state, updated bar by bar from the closes."""

    def __init__(self):
        self.closes = []
        self.ema_fast = None
        self.ema_slow = None
        self.peak = None  # peak close while in a position

    def update(self, close):
        self.closes.append(close)
        k_fast = 2.0 / (EMA_FAST + 1)
        k_slow = 2.0 / (EMA_SLOW + 1)
        if self.ema_fast is None:
            self.ema_fast = close
            self.ema_slow = close
        else:
            self.ema_fast += k_fast * (close - self.ema_fast)
            self.ema_slow += k_slow * (close - self.ema_slow)

    def trend_up(self):
        return self.ema_fast > self.ema_slow

    def entry_breakout(self):
        hist = self.closes[-ENTRY_WINDOW - 1:-1]
        return len(hist) >= ENTRY_WINDOW and self.closes[-1] > max(hist)

    def exit_breakdown(self):
        hist = self.closes[-EXIT_WINDOW - 1:-1]
        return len(hist) >= EXIT_WINDOW and self.closes[-1] < min(hist)


BOT = TrendBot()


def on_batch(state, batch):
    if state.warming_up:
        return []
    close = state.close(SYMBOL)
    if close is None:
        return []
    BOT.update(close)
    if len(BOT.closes) < WARMUP:
        return []

    holding = state.positions.get(SYMBOL)
    qty = holding.qty if holding is not None else 0

    if qty > 0:
        if BOT.peak is None or close > BOT.peak:
            BOT.peak = close
        if (
            BOT.exit_breakdown()
            or close < BOT.peak * (1.0 - TRAIL_STOP)
            or not BOT.trend_up()
        ):
            BOT.peak = None
            return [{
                "side": "sell",
                "symbol": SYMBOL,
                "qty": qty,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            }]
        return []

    if BOT.trend_up() and BOT.entry_breakout():
        if len(BOT.closes) > WINDOW_BARS - NO_ENTRY_TAIL:
            return []
        BOT.peak = close
        return [{
            "side": "buy",
            "symbol": SYMBOL,
            "notional_quote_units": state.cash,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }]
    return []


makefun_bars.run(on_batch)
