"""
GoldDipStrat.py - the Index Dip rules on gold.

Run it with:   python portfolio_backtest.py GoldDipStrat

Why it should work: gold, like US stock indices, has risen over the long run
(it is bought as protection against inflation and crises). If short dips
inside an uptrend get bought back on indices, the same may hold for gold.
This is also the "works on a second market" check for Index Dip: same rules,
same settings, a market the rules were never designed on.

The rules (BUY only), exactly as IndexDipStrat:
  1. Uptrend: the daily close is above its 200-day average.
  2. Dip: the 2-day RSI is below RSI_ENTRY (10).
  3. Buy at the 04:00 server candle the next day.
  4. Sell when a daily close is above its 5-day average, or MAX_HOLD_DAYS
     trading days after the last buy signal, or at the stop (STOP_ATR x the
     20-day ATR below the entry).
  5. Risk RISK_PER_TRADE of the balance (half when below $10,000 or below
     today's start).
"""

PORTFOLIO = True     # backtest.py skips this file; use portfolio_backtest.py

NOTES = ("Gold: buy when close > 200d avg and RSI(2) < 10; sell when close > 5d avg "
         "or after 10 days; stop 3x ATR20; 0.5% risk")

# ---------------------------------------------------------------------------
# Settings (same as IndexDipStrat)
# ---------------------------------------------------------------------------
MARKETS = ["XAUUSD"]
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

VARIANTS = [
    {},
    {"RSI_ENTRY": 5},
    {"STOP_ATR": 2.0},
    {"_name": "no_trend_filter", "TREND_DAYS": 0},
    {"_name": "swap_x2", "SWAP_STRESS": True},
    # Research only, NOT tradeable: lots smaller than 0.01.
    {"_name": "research_no_min_lot", "LOT_STEP": 0.0001},
]


def rsi(close, days):
    """Relative Strength Index (Wilder's smoothing), 0 to 100."""
    change = close.diff()
    up = change.clip(lower=0).ewm(alpha=1 / days, adjust=False).mean()
    down = (-change.clip(upper=0)).ewm(alpha=1 / days, adjust=False).mean()
    return 100 - 100 / (1 + up / down)


def daily_signals(d1):
    """Same signals as IndexDipStrat.daily_signals (buy only)."""
    high, low, close = d1["high"], d1["low"], d1["close"]
    if TREND_DAYS:
        uptrend = close > close.rolling(TREND_DAYS).mean()
    else:
        uptrend = pd.Series(True, index=close.index)
    buy = uptrend & (rsi(close, RSI_DAYS) < RSI_ENTRY)

    day_no = pd.Series(range(len(close)), index=close.index)
    days_since_buy = day_no - day_no.where(buy).ffill()
    sell = (close > close.rolling(EXIT_AVG_DAYS).mean()) | (days_since_buy >= MAX_HOLD_DAYS)

    prev_close = close.shift(1)
    true_range = pd.concat([high - low, (high - prev_close).abs(),
                            (low - prev_close).abs()], axis=1).max(axis=1)
    atr = true_range.rolling(ATR_DAYS).mean()
    return pd.DataFrame({
        "long_entry": buy, "short_entry": False,
        "long_exit": sell & ~buy, "short_exit": False,
        "stop_distance": STOP_ATR * atr,
    })


import pandas as pd  # noqa: E402  (kept at the bottom so the rules read first)
