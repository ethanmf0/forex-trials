"""
MeanReversionHourlyStrat.py - the same idea as MeanReversionStrat.py, but on
1-hour candles, and with an optional "bigger stretch" filter.

Run it with:   python backtest.py MeanReversionHourlyStrat EURUSD
(That runs every version listed in VARIANTS below.)

Why this version exists (see the Google Doc, Mean Reversion tab):
  On 15-minute candles the stop was only ~9 pips, so spread + slippage +
  commission cost about 0.1R on every trade, and the signal was only around
  breakeven before costs. On 1-hour candles the stop is roughly 3-4x wider,
  so the same costs become a much smaller share of each trade, and there
  are far fewer trades paying them.

The idea, in plain English:
  0. Build 1-hour candles from the 15-minute data (4 candles -> 1).
  1. Channel: take the last LOOKBACK hourly candles.
         average high = mean of their highs
         average low  = mean of their lows
         middle       = (average high + average low) / 2
  2. Stretch line: average high + STRETCH_ATR x ATR (and average low -
     STRETCH_ATR x ATR below). STRETCH_ATR = 0 is exactly the old rule.
     A bigger value only takes the more extreme moves.
  3. If an hourly candle CLOSES above the upper stretch line we SELL at the
     open of the next candle. If it closes below the lower one, we BUY.
  4. Starting stop = STOP_ATR x ATR away from the entry.
  5. Exit when a candle closes past the middle (same as before).
  6. One trade at a time. Last entry candle starts 20:00 UK (signal from
     the 19:00 candle), and anything still open closes at 21:00 UK.

Lot size and the risk formula (0.5% / 0.25%) are in backtest.py, the same
for every strategy.
"""

import numpy as np

from shared import entry_price, manage_trade

NOTES = ("1-hour candles. Close beyond avg high/low + STRETCH_ATR x ATR -> "
         "fade it; stop 1.5x ATR; exit on close past the middle")

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
LOOKBACK = 20        # number of HOURLY candles for the average high / low
ATR_CANDLES = 14     # number of hourly candles for the average candle size (ATR)
STRETCH_ATR = 0.0    # extra distance beyond the average high/low, in ATRs
STOP_ATR = 1.5       # starting stop = 1.5 x ATR away from the entry
TRAIL_ATR = None     # trailing stop distance in ATRs; None = off (it hurt on 15m)
FIRST_HOUR = 0       # UK time: first hourly candle that can give a signal
LAST_HOUR = 19       # UK time: last signal candle (19:00-19:59 -> enter 20:00)
EXIT_HOUR = 21       # UK time: close anything still open

TEST_SYMBOLS = ["EURUSD"]   # only test on these symbols

# The versions backtest.py runs. Each line overrides the settings above.
# LOOKBACK 10 / 20 / 50 hours. STRETCH_ATR 0 = plain hourly version,
# 0.5 and 1.0 = only fade bigger stretches.
VARIANTS = [
    {"LOOKBACK": n, "STRETCH_ATR": s}
    for n in (10, 20, 50)
    for s in (0.0, 0.5, 1.0)
]


def to_hourly(df):
    """Turn 15-minute candles into 1-hour candles.

    Groups by the server-time hour (server and UK hours start at the same
    minute, so each hourly candle is also a clean UK hour).
        open  = first open      high = highest high
        low   = lowest low      close = last close
        spread = widest spread in the hour (slightly cautious)
    """
    hour_start = df["time"].dt.floor("h")
    hourly = df.groupby(hour_start).agg(
        time=("time", "first"), open=("open", "first"), high=("high", "max"),
        low=("low", "min"), close=("close", "last"), spread=("spread", "max"),
        uk_time=("uk_time", "first"), server_date=("server_date", "first"),
        uk_date=("uk_date", "first"))
    # The hourly candle's time = the start of the hour, not of its first
    # 15-minute candle (which can be later if data is missing).
    hourly["uk_time"] = hourly["uk_time"].dt.floor("h")
    return hourly.reset_index(drop=True)


def find_trades(df, symbol):
    """Scan every hourly candle for a signal and return the list of trades."""
    df = to_hourly(df)

    # --- Indicators. Each value only uses the current candle and the ones
    # before it, which are all finished when the candle closes. No peeking.
    df["avg_high"] = df["high"].rolling(LOOKBACK).mean()
    df["avg_low"] = df["low"].rolling(LOOKBACK).mean()
    df["mid"] = (df["avg_high"] + df["avg_low"]) / 2
    df["atr"] = (df["high"] - df["low"]).rolling(ATR_CANDLES).mean()

    close = df["close"].to_numpy()
    atr = df["atr"].to_numpy()
    upper = (df["avg_high"] + STRETCH_ATR * df["atr"]).to_numpy()
    lower = (df["avg_low"] - STRETCH_ATR * df["atr"]).to_numpy()
    hour = df["uk_time"].dt.hour.to_numpy()
    day = df["uk_date"].to_numpy()

    trades = []
    i = max(LOOKBACK, ATR_CANDLES)
    while i < len(df) - 1:
        # Only take signals inside the allowed hours, and only if the next
        # candle (where we'd enter) is on the same UK day.
        if not (FIRST_HOUR <= hour[i] <= LAST_HOUR) or day[i + 1] != day[i] or np.isnan(atr[i]):
            i += 1
            continue

        if close[i] > upper[i]:
            direction = -1           # stretched up -> sell
        elif close[i] < lower[i]:
            direction = 1            # stretched down -> buy
        else:
            i += 1
            continue

        # Enter at the OPEN of the next hourly candle.
        entry = entry_price(df.iloc[i + 1], direction, symbol)
        stop = entry - direction * STOP_ATR * atr[i]
        trail = TRAIL_ATR * atr[i] if TRAIL_ATR else None

        # Give manage_trade the rest of the day (at most 30 hourly candles).
        bars = df.iloc[i + 1:i + 31]
        trade = manage_trade(bars, direction, entry, stop, None, symbol, EXIT_HOUR,
                             trail_distance=trail, exit_line="mid")
        trades.append(trade)

        # One trade at a time: look for the next signal after this one closed.
        i = trade["exit_index"] + 1

    return trades
