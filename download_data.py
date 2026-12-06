import MetaTrader5 as mt5
import pandas as pd
from datetime import datetime
import os

SYMBOLS = ["EURUSD", "GBPUSD", "XAUUSD"]     # what to download
TIMEFRAME = mt5.TIMEFRAME_M15      # 15-minute candles
START = datetime(2022, 1, 1)
END = datetime.now()

mt5.initialize()
os.makedirs("data", exist_ok=True)

for sym in SYMBOLS:
    mt5.symbol_select(sym, True)   # make sure it's in Market Watch
    rates = mt5.copy_rates_range(sym, TIMEFRAME, START, END)
    if rates is None or len(rates) == 0:
        print(sym, "no data:", mt5.last_error())
        continue
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s")  # seconds to dates
    df.to_csv(f"data/{sym}_M15.csv", index=False)
    print(sym, len(df), "candles saved")

mt5.shutdown()