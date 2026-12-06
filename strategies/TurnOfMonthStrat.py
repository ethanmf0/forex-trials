"""
TurnOfMonthStrat.py - hold US stock indices over the turn of each month.

Run it with:   python portfolio_backtest.py TurnOfMonthStrat
(needs the index data:   python download_daily_data.py US500 US30 USTEC)

Why it should work: around the end and start of each month, a lot of new
money arrives in the stock market (salaries paid into pension plans, funds
investing their monthly inflows). Studies going back decades find that most
of the stock market's gains came in the few days around the turn of the
month. So we only hold the index over those days.

The rules (BUY only):
  1. At the close ENTRY_DAYS_BEFORE trading days before the month's last
     trading day, buy (fill at the 04:00 server candle the next day).
     ENTRY_DAYS_BEFORE = 1 means we are in for the month's last day.
  2. Sell after the EXIT_DAY-th trading day of the new month has closed
     (fill at 04:00 the next day). EXIT_DAY = 3: out after day 3.
  3. Stop: STOP_ATR x the 20-day ATR below the entry.
  4. Risk RISK_PER_TRADE of the balance per index (half when below $10,000
     or below today's start), at most MAX_OPEN_RISK open in total.

Note: one trade per index per month, so the gap between closed trades is
about 30 days, right at the FundingPips limit. It is meant to run next to
another strategy (e.g. Index Dip).

Pass/fail rules (set before testing, see the Google Doc):
  profit factor >= 1.2 in BOTH 2022-2024 and 2025-2026, at least +0.1R per
  trade after all costs, max drawdown <= 6%, still profitable with swap
  doubled, and no single index makes most of the profit.
"""

PORTFOLIO = True     # backtest.py skips this file; use portfolio_backtest.py

NOTES = ("Buy US500/USTEC for the month's last day + first 3 days; stop 3x ATR20; 0.5% each")

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
MARKETS = ["US500", "USTEC"]   # US30 needs a stop too small for its 0.1 lot minimum
ENTRY_DAYS_BEFORE = 1    # signal at the close this many trading days before the month's last day
EXIT_DAY = 3             # sell after this trading day of the new month has closed
ATR_DAYS = 20            # days for the average true range
STOP_ATR = 3.0           # stop = STOP_ATR x ATR below the entry
RISK_PER_TRADE = 0.005   # 0.5% of the balance per index
MAX_OPEN_RISK = 0.015    # at most 1.5% of the balance at risk across all open trades
SWAP_STRESS = False      # True = swap charges doubled, credits halved
LOT_STEP = 0.01          # smallest lot step we allow (the broker's own step also applies)

VARIANTS = [
    {},
    {"ENTRY_DAYS_BEFORE": 3},
    {"EXIT_DAY": 5},
    {"_name": "with_US30", "MARKETS": ["US500", "USTEC", "US30"]},
    {"_name": "swap_x2", "SWAP_STRESS": True},
    # Research only, NOT tradeable: lots smaller than the broker allows.
    {"_name": "research_no_min_lot", "LOT_STEP": 0.0001},
]


def daily_signals(d1):
    """Buy before the month ends, sell a few days into the new month.
    The month's last trading day is known in advance (holiday calendars are
    published), so counting trading days to the month end is not cheating."""
    high, low, close = d1["high"], d1["low"], d1["close"]
    dates = pd.Series(d1["time"].dt.normalize().values, index=d1.index)
    month = dates.dt.to_period("M")
    days_left = dates.groupby(month).cumcount(ascending=False)   # 0 = last day
    day_of_month = dates.groupby(month).cumcount() + 1            # 1 = first day

    buy = days_left == ENTRY_DAYS_BEFORE
    sell = day_of_month == EXIT_DAY

    prev_close = close.shift(1)
    true_range = pd.concat([high - low, (high - prev_close).abs(),
                            (low - prev_close).abs()], axis=1).max(axis=1)
    atr = true_range.rolling(ATR_DAYS).mean()
    return pd.DataFrame({
        "long_entry": buy, "short_entry": False,
        "long_exit": sell, "short_exit": False,
        "stop_distance": STOP_ATR * atr,
    })


import pandas as pd  # noqa: E402  (kept at the bottom so the rules read first)
