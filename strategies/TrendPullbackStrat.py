"""
TrendPullbackStrat.py - trade WITH the 4-hour trend, entering on the first
1-hour pullback in the London morning.

Run it with:   python backtest.py TrendPullbackStrat EURUSD
               python backtest.py TrendPullbackStrat GBPUSD
(That runs every version listed in VARIANTS below.)

Why it should work: once a trend is set on the 4-hour chart, the first
London pullback is mostly profit-taking. When that is absorbed, the
original move carries on. We join the trend instead of fighting it.

The rules, in plain English (BUY side; SELL is the mirror):
  0. Build 1-hour and 4-hour candles from the 15-minute data.
  1. Trend (4-hour): the last FINISHED 4-hour candle closed above its
     50 EMA, and the 50 EMA is above the 200 EMA.
  2. Pullback (1-hour): a candle's low touched the 1-hour 20 EMA, on the
     trigger candle or one of the PULLBACK_WINDOW candles before it.
  3. Trigger: a 1-hour candle CLOSES above the previous candle's high.
     We buy at the open of the next candle (never on the touch itself).
  4. Hours: signal candles starting FIRST_HOUR to LAST_HOUR UK.
     One trade per day.
  5. Stop: whichever is further from the entry:
         swing stop = lowest low of the last SWING_CANDLES candles - 3 pips
         ATR stop   = entry - STOP_ATR x ATR
     then at least MIN_STOP_PIPS. Skip the trade if it's over MAX_STOP_PIPS.
  6. Target: TARGET_R x the stop distance. Anything still open closes at
     EXIT_HOUR UK.

Pass/fail rules (set before testing, see the Google Doc):
  profit factor >= 1.2 in BOTH 2022-2024 and 2025-2026, at least +0.1R per
  trade after costs, max drawdown <= 6%, and the baseline (no changes)
  must also make money on GBPUSD.
"""

import numpy as np
import pandas as pd

from shared import SYMBOLS, entry_price, manage_trade, resample_candles

NOTES = ("4h trend (close > EMA50 > EMA200) + 1h pullback to EMA20 + close "
         "beyond prior candle; stop max(swing-3p, ATR), min 20p; fixed R target")

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
TREND_FAST = 50        # 4-hour EMA that price must be above (buy) / below (sell)
TREND_SLOW = 200       # 4-hour EMA that TREND_FAST must be above / below
EMA_FAST = 20          # 1-hour EMA the pullback must touch
PULLBACK_WINDOW = 3    # the touch can be on the trigger candle or up to 3 before
SWING_CANDLES = 5      # candles used to find the pullback's low / high
SWING_BUFFER_PIPS = 3  # stop goes this far beyond the swing low / high
ATR_CANDLES = 14       # 1-hour candles for the average candle size (ATR)
STOP_ATR = 1.2         # ATR stop = STOP_ATR x ATR from the entry
MIN_STOP_PIPS = 20     # stop is never closer than this
MAX_STOP_PIPS = 35     # skip the trade if the stop would be further than this
TARGET_R = 2.0         # take profit = TARGET_R x the stop distance
FIRST_HOUR = 7         # UK time: first signal candle (07:00-07:59)
LAST_HOUR = 10         # UK time: last signal candle (10:00-10:59 -> enter 11:00)
EXIT_HOUR = 17         # UK time: close anything still open

TEST_SYMBOLS = ["EURUSD", "GBPUSD"]

# Baseline first ({} = no changes), then ONE change at a time.
VARIANTS = [
    {},
    {"EMA_FAST": 15},
    {"EMA_FAST": 25},
    {"STOP_ATR": 1.0},
    {"STOP_ATR": 1.5},
    {"TARGET_R": 1.5},
    {"FIRST_HOUR": 8, "LAST_HOUR": 11},
]


def ema(series, candles):
    """Exponential moving average: like an average, but recent candles
    count more. Only uses the current candle and the ones before it."""
    return series.ewm(span=candles, adjust=False).mean()


def find_trades(df, symbol):
    """Scan every 1-hour candle for a signal and return the list of trades."""
    pip = SYMBOLS[symbol]["point"] * 10

    # --- 4-hour trend. A 4-hour candle is only known once it has finished,
    # i.e. at its start time + 4 hours ("ready_at").
    h4 = resample_candles(df, 4)
    h4["ema_fast"] = ema(h4["close"], TREND_FAST)
    h4["ema_slow"] = ema(h4["close"], TREND_SLOW)
    h4["trend"] = np.select(
        [(h4["close"] > h4["ema_fast"]) & (h4["ema_fast"] > h4["ema_slow"]),
         (h4["close"] < h4["ema_fast"]) & (h4["ema_fast"] < h4["ema_slow"])],
        [1, -1], 0)
    h4.loc[h4.index < TREND_SLOW, "trend"] = 0     # not enough history yet
    h4["ready_at"] = h4["time"] + pd.Timedelta(hours=4)

    # --- 1-hour candles. Each gets the trend from the latest 4-hour candle
    # that had finished by the time this 1-hour candle closed.
    h1 = resample_candles(df, 1)
    h1["closed_at"] = h1["time"] + pd.Timedelta(hours=1)
    h1 = pd.merge_asof(h1, h4[["ready_at", "trend"]], left_on="closed_at",
                       right_on="ready_at", direction="backward")
    h1["trend"] = h1["trend"].fillna(0).astype(int)
    h1["ema"] = ema(h1["close"], EMA_FAST)
    h1["atr"] = (h1["high"] - h1["low"]).rolling(ATR_CANDLES).mean()

    # Did a candle touch the EMA? (low at/below it for buys, high at/above
    # it for sells), and did that happen in the last PULLBACK_WINDOW+1 candles?
    touch_buy = (h1["low"] <= h1["ema"]).astype(int)
    touch_sell = (h1["high"] >= h1["ema"]).astype(int)
    h1["pulled_back_buy"] = touch_buy.rolling(PULLBACK_WINDOW + 1, min_periods=1).max()
    h1["pulled_back_sell"] = touch_sell.rolling(PULLBACK_WINDOW + 1, min_periods=1).max()
    h1["swing_low"] = h1["low"].rolling(SWING_CANDLES).min()
    h1["swing_high"] = h1["high"].rolling(SWING_CANDLES).max()

    close = h1["close"].to_numpy()
    high = h1["high"].to_numpy()
    low = h1["low"].to_numpy()
    trend = h1["trend"].to_numpy()
    atr = h1["atr"].to_numpy()
    pb_buy = h1["pulled_back_buy"].to_numpy()
    pb_sell = h1["pulled_back_sell"].to_numpy()
    swing_low = h1["swing_low"].to_numpy()
    swing_high = h1["swing_high"].to_numpy()
    hour = h1["uk_time"].dt.hour.to_numpy()
    day = h1["uk_date"].to_numpy()

    trades = []
    traded_days = set()
    i = max(ATR_CANDLES, SWING_CANDLES, 1)
    while i < len(h1) - 1:
        # Allowed hours, next candle on the same UK day, one trade per day.
        if (not (FIRST_HOUR <= hour[i] <= LAST_HOUR) or day[i + 1] != day[i]
                or day[i] in traded_days or np.isnan(atr[i])):
            i += 1
            continue

        if trend[i] == 1 and pb_buy[i] and close[i] > high[i - 1]:
            direction = 1
        elif trend[i] == -1 and pb_sell[i] and close[i] < low[i - 1]:
            direction = -1
        else:
            i += 1
            continue

        # Enter at the OPEN of the next 1-hour candle.
        entry = entry_price(h1.iloc[i + 1], direction, symbol)
        if direction == 1:
            swing_stop = swing_low[i] - SWING_BUFFER_PIPS * pip
        else:
            swing_stop = swing_high[i] + SWING_BUFFER_PIPS * pip
        atr_stop = entry - direction * STOP_ATR * atr[i]
        # "Further away" = the larger distance from the entry.
        distance = max(direction * (entry - swing_stop), direction * (entry - atr_stop))
        distance = max(distance, MIN_STOP_PIPS * pip)
        if distance > MAX_STOP_PIPS * pip:
            i += 1                       # stop too wide: skip this signal
            continue
        stop = entry - direction * distance
        target = entry + direction * TARGET_R * distance

        bars = h1.iloc[i + 1:i + 31]     # rest of the day (at most 30 candles)
        trade = manage_trade(bars, direction, entry, stop, target, symbol, EXIT_HOUR)
        trades.append(trade)
        traded_days.add(day[i])

        # One trade at a time: look again after this one closed.
        i = trade["exit_index"] + 1

    return trades
