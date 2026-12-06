"""
TrendFollowingStrat.py - multi-day trend following on 6 markets.

Run it with:   python portfolio_backtest.py TrendFollowingStrat
(NOT backtest.py: this strategy holds trades for days on several markets
at once, which needs the portfolio backtester.)

Why it should work: big moves in currencies and gold come from slow changes
in interest rates and money flows, so they last for weeks. Buying new highs
and selling new lows, cutting losers quickly and letting winners run catches
part of those moves. A few large winners pay for many small losses.

The rules (BUY side; SELL is the mirror):
  1. Entry: the daily close is above the highest high of the previous
     ENTRY_DAYS days. Fill at the 04:00 server candle the next day.
  2. Stop: STOP_ATR x the 20-day ATR below the entry.
  3. Exit: the daily close is below the lowest low of the previous
     EXIT_DAYS days (fill next day at 04:00), or the stop is hit.
     No profit target: the exit trails behind, so winners can run.
  4. One position per market. Risk RISK_PER_TRADE of the balance per trade
     (half when below $10,000 or below today's start), and never more than
     MAX_OPEN_RISK of the balance at risk across all open trades.

Pass/fail rules (set before testing, see the Google Doc):
  profit factor >= 1.2 in BOTH 2022-2024 and 2025-2026, at least +0.1R per
  trade after all costs, max drawdown <= 6%, still profitable without gold
  and with swap doubled, no market makes most of the profit, never 30 days
  without a closed trade, and the challenge replay must pass.
"""

PORTFOLIO = True     # backtest.py skips this file; use portfolio_backtest.py

NOTES = ("Daily close beyond 20-day high/low -> enter next day 04:00; stop 2x ATR20; "
         "exit on close beyond opposite 10-day channel; 0.25% risk, 1.5% max open")

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
MARKETS = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "XAUUSD"]
ENTRY_DAYS = 20          # breakout of the highest high / lowest low of this many days
EXIT_DAYS = 10           # exit on a close beyond the opposite channel of this many days
ATR_DAYS = 20            # days for the average true range
STOP_ATR = 2.0           # starting stop = STOP_ATR x ATR from the entry
RISK_PER_TRADE = 0.0025  # 0.25% of the balance per trade
MAX_OPEN_RISK = 0.015    # at most 1.5% of the balance at risk across all open trades
SWAP_STRESS = False      # True = swap charges doubled, credits halved
LOT_STEP = 0.01          # smallest lot size step (0.01 on a real account)

# Baseline first ({} = no changes), then one change at a time, then the
# two baseline checks ("_name" just labels the run).
VARIANTS = [
    {},
    {"ENTRY_DAYS": 55, "EXIT_DAYS": 20},
    {"STOP_ATR": 3.0},
    {"RISK_PER_TRADE": 0.005},
    {"_name": "no_gold", "MARKETS": ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD"]},
    {"_name": "swap_x2", "SWAP_STRESS": True},
    # Research only, NOT tradeable: allows lots smaller than 0.01 so we can
    # see the strategy itself without the minimum-lot rounding on $10K.
    {"_name": "research_no_min_lot", "LOT_STEP": 0.0001},
]


def daily_signals(d1):
    """For each day (after its close): should we enter or exit?

    Every value only uses that day and the days before it. The channel is
    the PREVIOUS N days (shift(1)), so today's own high can't trigger itself.
    """
    high, low, close = d1["high"], d1["low"], d1["close"]

    entry_high = high.rolling(ENTRY_DAYS).max().shift(1)
    entry_low = low.rolling(ENTRY_DAYS).min().shift(1)
    exit_high = high.rolling(EXIT_DAYS).max().shift(1)
    exit_low = low.rolling(EXIT_DAYS).min().shift(1)

    # True range = the biggest of: today's range, or the gap from yesterday's
    # close to today's high / low. ATR = its average over ATR_DAYS days.
    prev_close = close.shift(1)
    true_range = pd.concat([high - low, (high - prev_close).abs(),
                            (low - prev_close).abs()], axis=1).max(axis=1)
    atr = true_range.rolling(ATR_DAYS).mean()

    return pd.DataFrame({
        "long_entry": close > entry_high,
        "short_entry": close < entry_low,
        "long_exit": close < exit_low,
        "short_exit": close > exit_high,
        "stop_distance": STOP_ATR * atr,
    })


import pandas as pd  # noqa: E402  (kept at the bottom so the rules read first)
