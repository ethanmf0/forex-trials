"""
download_daily_data.py - download DAILY (D1) and 4-HOUR (H4) candles for all 28 pairs of the
8 major currencies and gold, plus each market's contract and swap details.

Run it with MT5 open:   python download_daily_data.py

Saves:
  data/SYMBOL_D1.csv, data/SYMBOL_H4.csv   (as much history as MT5 has)
  data/symbol_info.csv                     (swap rates, triple-swap day,
                                            contract size, tick value, ...)
If a market's history looks short, set MT5 Tools > Options > Charts >
"Max bars in chart" to Unlimited, scroll back on a daily chart, run again.
"""

import os
from datetime import datetime

import MetaTrader5 as mt5
import pandas as pd

# The 8 major currencies and all 28 pairs between them, plus gold.
SYMBOLS = [
    "EURUSD", "GBPUSD", "AUDUSD", "NZDUSD", "USDJPY", "USDCHF", "USDCAD",
    "EURGBP", "EURJPY", "EURCHF", "EURAUD", "EURNZD", "EURCAD",
    "GBPJPY", "GBPCHF", "GBPAUD", "GBPNZD", "GBPCAD",
    "AUDJPY", "AUDNZD", "AUDCAD", "AUDCHF",
    "NZDJPY", "NZDCHF", "NZDCAD",
    "CADJPY", "CADCHF", "CHFJPY",
    "XAUUSD",
]
TIMEFRAMES = {"D1": mt5.TIMEFRAME_D1, "H4": mt5.TIMEFRAME_H4}
START = datetime(2000, 1, 1)   # ask for everything since 2000 (MT5 gives what it has)

print("Connecting to MT5...")
if not mt5.initialize():
    raise SystemExit(f"Couldn't connect to MT5: {mt5.last_error()}. Is MT5 open and logged in?")
os.makedirs("data", exist_ok=True)

info = []
for sym in SYMBOLS:
    if not mt5.symbol_select(sym, True):          # add it to Market Watch
        print(sym, "NOT FOUND at this broker")
        continue
    for name, tf in TIMEFRAMES.items():
        # Ask by date range rather than "the last N candles": asking for more
        # candles than MT5 has fails with "Terminal: Call failed".
        rates = mt5.copy_rates_range(sym, tf, START, datetime.now())
        if rates is None or len(rates) == 0:
            print(sym, name, "no data:", mt5.last_error())
            continue
        df = pd.DataFrame(rates)
        df["time"] = pd.to_datetime(df["time"], unit="s")   # seconds -> dates
        df.to_csv(f"data/{sym}_{name}.csv", index=False)
        print(f"{sym} {name}: {len(df):,} candles from {df['time'].iloc[0].date()}")

    i = mt5.symbol_info(sym)
    info.append(dict(
        symbol=sym, digits=i.digits, point=i.point,
        contract_size=i.trade_contract_size, tick_size=i.trade_tick_size,
        tick_value=i.trade_tick_value, profit_currency=i.currency_profit,
        swap_mode=i.swap_mode, swap_long=i.swap_long, swap_short=i.swap_short,
        triple_swap_day=i.swap_rollover3days,   # 0=Sunday ... 3=Wednesday
        spread_now=i.spread, min_lot=i.volume_min, lot_step=i.volume_step))

pd.DataFrame(info).to_csv("data/symbol_info.csv", index=False)
print(pd.DataFrame(info).to_string())
mt5.shutdown()
