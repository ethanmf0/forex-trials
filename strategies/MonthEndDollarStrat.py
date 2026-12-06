"""
MonthEndDollarStrat.py - bet against the dollar's month-to-date move in the
last few days of each month.

Run it with:   python portfolio_backtest.py MonthEndDollarStrat

Why it should work: big funds (pensions, insurers) hold shares and bonds in
other countries and rebalance back to their target mix at each month end.
If the dollar went up a lot during the month, their foreign holdings are
now "too big in dollars", so rebalancing sells dollars in the last days of
the month (and buys them after a dollar fall). Bank research has described
this flow for years; this tests whether it shows in the prices.

The rules:
  1. usd_mtd = the average % move of the US dollar against EUR, GBP, AUD and
     JPY, from last month's final daily close to today's close.
  2. At the close ENTRY_DAYS trading days before the month's last trading
     day: if usd_mtd > MIN_MOVE_PCT, sell dollars on all 4 pairs (buy EURUSD,
     GBPUSD, AUDUSD, sell USDJPY). If usd_mtd < -MIN_MOVE_PCT, buy dollars.
     Fill at the 04:00 server candle the next day.
  3. Close everything after the month's last trading day has closed (04:00
     server candle on the 1st trading day of the new month), or at the stop:
     STOP_ATR x the 20-day ATR from the entry.
  4. Risk RISK_PER_TRADE of the balance per pair (half when below $10,000 or
     below today's start), at most MAX_OPEN_RISK open in total.

Note: trades close once a month, so the gap between closed trades is about
30 days, right at the FundingPips limit. On its own this would break the
30-day rule; it is meant to run next to another strategy.

Pass/fail rules (set before testing, see the Google Doc):
  profit factor >= 1.2 in BOTH 2022-2024 and 2025-2026, at least +0.1R per
  trade after all costs, max drawdown <= 6%, still profitable with swap
  doubled, no single pair makes most of the profit, and the challenge
  replay must pass.
"""

PORTFOLIO = True     # backtest.py skips this file; use portfolio_backtest.py

NOTES = ("ENTRY_DAYS before month end: trade against USD month-to-date move on "
         "EURUSD/GBPUSD/AUDUSD/USDJPY; exit 1st day of new month; stop 2x ATR20; 0.3% each")

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
MARKETS = ["EURUSD", "GBPUSD", "AUDUSD", "USDJPY"]
ENTRY_DAYS = 4           # enter this many trading days before the month's last trading day
MIN_MOVE_PCT = 0.0       # only trade if the dollar moved more than this % (0 = always)
ATR_DAYS = 20            # days for the average true range
STOP_ATR = 2.0           # stop = STOP_ATR x ATR from the entry
RISK_PER_TRADE = 0.003   # 0.3% of the balance per pair (4 pairs = 1.2% total)
MAX_OPEN_RISK = 0.015    # at most 1.5% of the balance at risk across all open trades
SWAP_STRESS = False      # True = swap charges doubled, credits halved
LOT_STEP = 0.01          # smallest lot size step (0.01 on a real account)

VARIANTS = [
    {},
    {"ENTRY_DAYS": 2},
    {"ENTRY_DAYS": 6},
    {"MIN_MOVE_PCT": 1.0},
    {"_name": "swap_x2", "SWAP_STRESS": True},
    # Research only, NOT tradeable: lots smaller than 0.01.
    {"_name": "research_no_min_lot", "LOT_STEP": 0.0001},
]


def usd_month_to_date(d1s):
    """For every date: the average % move of USD against EUR, GBP, AUD, JPY
    since the last close of the previous month. + = dollar went up."""
    moves = {}
    for sym, d1 in d1s.items():
        close = d1.set_index(d1["time"].dt.normalize())["close"]
        month = close.index.to_period("M")
        # Last close of the previous month, lined up with every day.
        month_end = close.groupby(month).last().shift(1)
        start = pd.Series(month_end.reindex(month).values, index=close.index)
        pct = (close / start - 1) * 100
        # EURUSD up = dollar down, so flip the sign when USD is second.
        moves[sym] = pct if sym.startswith("USD") else -pct
    return pd.DataFrame(moves).sort_index().mean(axis=1)


def trading_days_left(dates):
    """For each date: how many trading days of its month come AFTER it
    (0 = the month's last trading day). Uses the market's own calendar, so
    holidays count correctly. The month's last day is known in advance."""
    s = pd.Series(dates.values, index=dates.values)
    month = s.dt.to_period("M")
    return s.groupby(month).cumcount(ascending=False)


def signals_all(d1s):
    """Signals for all 4 pairs (they share one dollar signal)."""
    usd = usd_month_to_date(d1s)
    out = {}
    for sym, d1 in d1s.items():
        high, low, close = d1["high"], d1["low"], d1["close"]
        dates = d1["time"].dt.normalize()
        left = trading_days_left(dates).values
        mtd = usd.reindex(dates).values

        entry_day = left == ENTRY_DAYS
        sell_usd = entry_day & (mtd > MIN_MOVE_PCT)
        buy_usd = entry_day & (mtd < -MIN_MOVE_PCT)
        # Selling dollars = BUY on EURUSD-style pairs, SELL on USDJPY.
        usd_first = sym.startswith("USD")
        long_entry = buy_usd if usd_first else sell_usd
        short_entry = sell_usd if usd_first else buy_usd
        month_last_day = left == 0     # exit fills next morning (new month)

        prev_close = close.shift(1)
        true_range = pd.concat([high - low, (high - prev_close).abs(),
                                (low - prev_close).abs()], axis=1).max(axis=1)
        atr = true_range.rolling(ATR_DAYS).mean()

        out[sym] = pd.DataFrame({
            "long_entry": long_entry,
            "short_entry": short_entry,
            "long_exit": month_last_day,
            "short_exit": month_last_day,
            "stop_distance": (STOP_ATR * atr).values,
        })
    return out


import pandas as pd  # noqa: E402  (kept at the bottom so the rules read first)
