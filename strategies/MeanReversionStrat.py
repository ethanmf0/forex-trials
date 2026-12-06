"""
MeanReversionStrat.py - sell when price is stretched above its recent
average high, buy when it's stretched below its recent average low, and
get out once it has come back past the middle.

Run it with:   python backtest.py MeanReversionStrat EURUSD
(That runs every version listed in VARIANTS below.)

The idea, in plain English:
  1. Channel: take the last LOOKBACK candles (15 minutes each).
         average high = mean of their highs
         average low  = mean of their lows
         middle       = (average high + average low) / 2
  2. If a candle CLOSES above the average high, price is stretched up,
     so we SELL at the open of the next candle. If it closes below the
     average low, we BUY.
  3. Starting stop loss = STOP_ATR x the average candle size (ATR) away
     from the entry. Every trade has one from the moment it opens.
  4. Exit when a candle closes past the middle (below it for a sell,
     above it for a buy). The middle moves as new candles come in.
  5. Optional trailing stop: once price has moved TRAIL_ATR x ATR into
     profit, the stop follows the best price at that distance, so a
     winner can't turn back into a loser.
  6. One trade at a time. No new trades from 21:00 UK, and anything still
     open closes at 21:00 UK (spreads get very wide around 22:00, and
     FundingPips closes funded trades at 21:45).

Lot size and the risk formula (0.5% / 0.25%) are in backtest.py, the same
for every strategy.
"""

import numpy as np

from shared import entry_price, manage_trade

NOTES = ("Close beyond N-candle average high/low -> fade it; stop 1.5x ATR; "
         "exit on close past the middle; optional ATR trailing stop")

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
LOOKBACK = 20        # number of candles for the average high / average low
ATR_CANDLES = 14     # number of candles for the average candle size (ATR)
STOP_ATR = 1.5       # starting stop = 1.5 x ATR away from the entry
TRAIL_ATR = None     # trailing stop distance in ATRs; None = no trailing stop
FIRST_HOUR = 0       # UK time: first hour new trades are allowed
LAST_HOUR = 20       # UK time: last hour new trades are allowed (until 20:59)
EXIT_HOUR = 21       # UK time: close anything still open

TEST_SYMBOLS = ["EURUSD"]   # only test on these symbols

# The versions backtest.py runs. Each line overrides the settings above.
# LOOKBACK: how many candles make the "average". TRAIL_ATR: how far the
# trailing stop sits behind the price, in multiples of the average candle
# size (ATR). Using ATR rather than fixed pips means the distance grows
# on busy days and shrinks on quiet ones. 0.5 is tight, 1.5 is loose.
VARIANTS = [
    {"LOOKBACK": n, "TRAIL_ATR": t}
    for n in (10, 20, 30, 50)
    for t in (None, 0.5, 1.0, 1.5)
]


def find_trades(df, symbol):
    """Scan every candle for a signal and return the list of trades."""
    df = df.reset_index(drop=True)

    # --- Indicators. Each value only uses the current candle and the ones
    # before it, which are all finished when the candle closes. No peeking.
    df["avg_high"] = df["high"].rolling(LOOKBACK).mean()
    df["avg_low"] = df["low"].rolling(LOOKBACK).mean()
    df["mid"] = (df["avg_high"] + df["avg_low"]) / 2
    df["atr"] = (df["high"] - df["low"]).rolling(ATR_CANDLES).mean()

    close = df["close"].to_numpy()
    avg_high = df["avg_high"].to_numpy()
    avg_low = df["avg_low"].to_numpy()
    atr = df["atr"].to_numpy()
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

        if close[i] > avg_high[i]:
            direction = -1           # stretched up -> sell
        elif close[i] < avg_low[i]:
            direction = 1            # stretched down -> buy
        else:
            i += 1
            continue

        # Enter at the OPEN of the next candle.
        entry = entry_price(df.iloc[i + 1], direction, symbol)
        stop = entry - direction * STOP_ATR * atr[i]
        trail = TRAIL_ATR * atr[i] if TRAIL_ATR else None

        # Give manage_trade the rest of the day (at most 100 candles).
        bars = df.iloc[i + 1:i + 101]
        trade = manage_trade(bars, direction, entry, stop, None, symbol, EXIT_HOUR,
                             trail_distance=trail, exit_line="mid")
        trades.append(trade)

        # One trade at a time: look for the next signal after this one closed.
        i = trade["exit_index"] + 1

    return trades
