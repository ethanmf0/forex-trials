"""
download_intraday_data.py - download 5-minute candles for the US indices.

Run it with:   python download_intraday_data.py
   or pick symbols:   python download_intraday_data.py US500 USTEC

Saves data/SYMBOL_M5.csv (times are MT5 server time, like the other files).
Needed for intraday index tests such as last-30-minute momentum.

How it works: MT5 hands out history in pieces, so we ask for one month at a
time from START until today and glue the months together. Months the broker
has no data for are just skipped. At the end it prints the first and last
date it got, so you can see how far back the broker's 5-minute data goes.

If it stops after only a year or two: in MetaTrader 5 go to
Tools > Options > Charts > "Max bars in chart", set it to Unlimited,
restart MT5 and run this again.
"""
import sys
import os
from datetime import datetime

import MetaTrader5 as mt5
import pandas as pd

SYMBOLS = sys.argv[1:] or ["US500", "US30", "USTEC"]   # what to download
TIMEFRAME = mt5.TIMEFRAME_M5     # 5-minute candles (30-minute ones are built from these)
START = datetime(2012, 1, 1)     # ask from here; the broker may have less


def month_starts(start, end):
    """First day of every month from start to end, plus end itself."""
    days = list(pd.date_range(start, end, freq="MS").to_pydatetime())
    return days + [end]


if not mt5.initialize():
    print("Could not connect to MetaTrader 5:", mt5.last_error())
    sys.exit(1)
os.makedirs("data", exist_ok=True)

for sym in SYMBOLS:
    mt5.symbol_select(sym, True)          # make sure it's in Market Watch
    pieces = []
    edges = month_starts(START, datetime.now())
    for a, b in zip(edges[:-1], edges[1:]):
        rates = mt5.copy_rates_range(sym, TIMEFRAME, a, b)
        if rates is not None and len(rates):
            pieces.append(pd.DataFrame(rates))
    if not pieces:
        print(sym, "no data:", mt5.last_error())
        continue
    df = pd.concat(pieces).drop_duplicates("time").sort_values("time")
    df["time"] = pd.to_datetime(df["time"], unit="s")   # seconds to dates
    df.to_csv(f"data/{sym}_M5.csv", index=False)
    print(f"{sym}: {len(df):,} candles saved, {df['time'].iloc[0]:%Y-%m-%d} to {df['time'].iloc[-1]:%Y-%m-%d}")

mt5.shutdown()
