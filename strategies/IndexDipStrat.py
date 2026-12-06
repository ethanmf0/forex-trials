"""
IndexDipStrat.py - buy short dips in US stock indices while they are in an uptrend.

Run it with:   python portfolio_backtest.py IndexDipStrat
(needs the index data first:   python download_daily_data.py US500 US30 USTEC)

Why it should work: US stock indices have gone up over the long run (company
profits grow, and money flows in from pensions every month). Inside that
uptrend, a sharp 2-3 day drop has usually been bought back within days. So
we buy the drop and sell the bounce. Currencies have no such long-run drift,
which is one reason the earlier strategies found nothing.

The rules (BUY only, never sell short):
  1. Uptrend: the daily close is above its 200-day average.
  2. Dip: the 2-day RSI is below RSI_ENTRY (10). RSI measures how far the
     last few closes went down vs up: 0 = only down, 100 = only up.
  3. Buy at the 04:00 server candle the next day. One trade per index.
  4. Sell when a daily close is above its 5-day average (the bounce came),
     or MAX_HOLD_DAYS trading days after the last buy signal (it didn't),
     or at the stop: STOP_ATR x the 20-day ATR below the entry.
  5. Risk RISK_PER_TRADE of the balance per trade (half when below $10,000
     or below today's start), at most MAX_OPEN_RISK open in total.

Pass/fail rules (set before testing, see the Google Doc):
  profit factor >= 1.2 in BOTH 2022-2024 and 2025-2026, at least +0.1R per
  trade after all costs, max drawdown <= 6%, still profitable with swap
  doubled, no single index makes most of the profit, never 30 days without a
  closed trade, and the challenge replay must pass.
"""

PORTFOLIO = True     # backtest.py skips this file; use portfolio_backtest.py

NOTES = ("Buy US index when close > 200d avg and RSI(2) < 10; sell when close > 5d avg "
         "or after 10 days; stop 3x ATR20; 0.5% risk, 1.5% max open")

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
MARKETS = ["US500", "US30", "USTEC"]
TREND_DAYS = 200         # uptrend = close above this many days' average (0 = no filter)
RSI_DAYS = 2             # RSI length
RSI_ENTRY = 10           # buy when RSI is below this
EXIT_AVG_DAYS = 5        # sell when the close is above this many days' average
MAX_HOLD_DAYS = 10       # ...or this many trading days after the last buy signal
ATR_DAYS = 20            # days for the average true range
STOP_ATR = 3.0           # stop = STOP_ATR x ATR below the entry
RISK_PER_TRADE = 0.005   # 0.5% of the balance per trade
MAX_OPEN_RISK = 0.015    # at most 1.5% of the balance at risk across all open trades
SWAP_STRESS = False      # True = swap charges doubled, credits halved
LOT_STEP = 0.01          # smallest lot step we allow (the broker's own step also applies)

# Baseline first ({} = no changes), then one change at a time, then the
# checks ("_name" just labels the run).
VARIANTS = [
    {},
    {"RSI_ENTRY": 5},
    {"STOP_ATR": 2.0},
    {"_name": "no_trend_filter", "TREND_DAYS": 0},
    {"_name": "swap_x2", "SWAP_STRESS": True},
    # Same rules on 6 more indices (Germany, UK, Japan, Australia, Europe,
    # France): more trades, and a check that the edge isn't US-only.
    {"_name": "global_9", "MARKETS": ["US500", "US30", "USTEC", "DE40", "UK100",
                                      "JP225", "AUS200", "STOXX50", "F40"]},
    {"_name": "non_US_only", "MARKETS": ["DE40", "UK100", "JP225", "AUS200",
                                         "STOXX50", "F40"]},
    # Research only, NOT tradeable: lots smaller than the broker allows, to
    # see the strategy itself without minimum-lot rounding on $10K.
    {"_name": "research_no_min_lot", "LOT_STEP": 0.0001},
]


def rsi(close, days):
    """Relative Strength Index (Wilder's smoothing), 0 to 100.
    Average up-move / average down-move over `days`, squeezed into 0-100."""
    change = close.diff()
    up = change.clip(lower=0).ewm(alpha=1 / days, adjust=False).mean()
    down = (-change.clip(upper=0)).ewm(alpha=1 / days, adjust=False).mean()
    return 100 - 100 / (1 + up / down)


def daily_signals(d1):
    """For each day (after its close): buy or sell? Uses only that day and
    the days before it."""
    high, low, close = d1["high"], d1["low"], d1["close"]

    if TREND_DAYS:
        uptrend = close > close.rolling(TREND_DAYS).mean()
    else:
        uptrend = pd.Series(True, index=close.index)
    buy = uptrend & (rsi(close, RSI_DAYS) < RSI_ENTRY)

    # Trading days since the last buy signal (0 on the signal day itself).
    day_no = pd.Series(range(len(close)), index=close.index)
    last_buy = day_no.where(buy).ffill()
    days_since_buy = day_no - last_buy
    sell = (close > close.rolling(EXIT_AVG_DAYS).mean()) | (days_since_buy >= MAX_HOLD_DAYS)

    prev_close = close.shift(1)
    true_range = pd.concat([high - low, (high - prev_close).abs(),
                            (low - prev_close).abs()], axis=1).max(axis=1)
    atr = true_range.rolling(ATR_DAYS).mean()

    return pd.DataFrame({
        "long_entry": buy,
        "short_entry": False,
        "long_exit": sell & ~buy,      # don't sell on a day that says buy
        "short_exit": False,
        "stop_distance": STOP_ATR * atr,
    })


import pandas as pd  # noqa: E402  (kept at the bottom so the rules read first)
