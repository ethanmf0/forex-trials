"""
fill_missing_history.py - fill in history that MT5 would not download.

Run it AFTER download_daily_data.py:   python fill_missing_history.py

The problem: IC Markets' demo server only gave 500 daily candles (from 2025)
for some pairs, e.g. USDCAD, AUDCAD, CADJPY. A few others start later than
2000 (GBPNZD from 2010), and GBPJPY / GBPCHF came with no daily file at all.

The fix: a cross pair's price is set by two other pairs. For example
    AUDCAD = EURCAD / EURAUD     (CAD per EUR, divided by AUD per EUR)
because banks would make free money if it were any different. So for the
days BEFORE a pair's real history starts, this script builds its 4-hour
candles from two pairs that do have history (through EUR, or through USD
when one of the two currencies is EUR), then builds daily candles from the
4-hour ones. Real candles are never changed: only missing days are added.

Limits (say so when reporting results):
  - open and close are exact (up to rounding); high and low are estimates,
    a bit WIDER than reality, so stops get hit slightly more often than they
    would have (cautious, not flattering).
  - the spread column is 0, so the backtester uses its minimum spreads.
Safe to run more than once: a pair that already has full history is skipped.
"""

from pathlib import Path

import pandas as pd

DATA = Path(__file__).parent / "data"

CURRENCIES = ["USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD"]
PAIRS = [
    "EURUSD", "GBPUSD", "AUDUSD", "NZDUSD", "USDJPY", "USDCHF", "USDCAD",
    "EURGBP", "EURJPY", "EURCHF", "EURAUD", "EURNZD", "EURCAD",
    "GBPJPY", "GBPCHF", "GBPAUD", "GBPNZD", "GBPCAD",
    "AUDJPY", "AUDNZD", "AUDCAD", "AUDCHF",
    "NZDJPY", "NZDCHF", "NZDCAD", "CADJPY", "CADCHF", "CHFJPY",
]
COLUMNS = ["time", "open", "high", "low", "close", "tick_volume", "spread", "real_volume"]


def read(symbol, tf):
    f = DATA / f"{symbol}_{tf}.csv"
    return pd.read_csv(f, parse_dates=["time"]) if f.exists() else None


def per_base(base, cur, h4):
    """4-hour candles of 'how many cur for 1 base', e.g. base EUR, cur CAD ->
    EURCAD as it is; base EUR... if only CADEUR existed it would be flipped."""
    if base + cur in h4:
        return h4[base + cur].set_index("time")[["open", "high", "low", "close"]]
    if cur + base in h4:
        d = h4[cur + base].set_index("time")
        # Flipping a price: 1/high becomes the low and 1/low the high.
        return pd.DataFrame({"open": 1 / d["open"], "high": 1 / d["low"],
                             "low": 1 / d["high"], "close": 1 / d["close"]})
    return None


def synthetic_h4(symbol, h4):
    """Build XY 4-hour candles from base->Y divided by base->X. Tries EUR and
    USD as the base and keeps the one with the longest history."""
    x, y = symbol[:3], symbol[3:]
    best = None
    for base in ("EUR", "USD"):
        if base in (x, y):
            continue
        to_y, to_x = per_base(base, y, h4), per_base(base, x, h4)
        if to_y is None or to_x is None:
            continue
        a, b = to_y.align(to_x, join="inner")
        o, c = a["open"] / b["open"], a["close"] / b["close"]
        # Widest possible high/low (both legs at their extremes together)...
        hi_max, lo_min = a["high"] / b["low"], a["low"] / b["high"]
        # ...is too wide, so use halfway (geometric mean) between that and the
        # open/close. Still a little wider than the real candle.
        body_hi, body_lo = pd.concat([o, c], axis=1).max(axis=1), pd.concat([o, c], axis=1).min(axis=1)
        hi = (hi_max * body_hi) ** 0.5
        lo = (lo_min * body_lo) ** 0.5
        syn = pd.DataFrame({"open": o, "high": hi, "low": lo, "close": c}).dropna()
        if best is None or syn.index.min() < best.index.min():
            best = syn
    return best


def h4_to_d1(h4):
    """Daily candles from 4-hour candles, grouped by server date (the same
    way MT5 builds its own daily candles)."""
    g = h4.groupby(h4["time"].dt.normalize())
    d1 = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(),
                       "low": g["low"].min(), "close": g["close"].last(),
                       "tick_volume": g["tick_volume"].sum(), "spread": g["spread"].max(),
                       "real_volume": 0})
    return d1.rename_axis("time").reset_index()


def main():
    h4 = {s: read(s, "H4") for s in PAIRS}
    h4 = {s: d for s, d in h4.items() if d is not None}
    real_start = {s: d["time"].min() for s, d in h4.items()}

    for sym in PAIRS:
        real = h4.get(sym)
        syn = synthetic_h4(sym, {s: d for s, d in h4.items() if s != sym})
        added = 0
        if syn is not None:
            start = real["time"].min() if real is not None else pd.Timestamp.max
            early = syn[syn.index < start].reset_index()
            if len(early):
                early["tick_volume"], early["spread"], early["real_volume"] = 0, 0, 0
                new_h4 = pd.concat([early[COLUMNS], real[COLUMNS]] if real is not None
                                   else [early[COLUMNS]], ignore_index=True)
                new_h4.to_csv(DATA / f"{sym}_H4.csv", index=False)
                added = len(early)
                real = new_h4
                h4[sym] = new_h4   # later pairs can be built from this one too

        # Daily file: keep real daily candles, add days built from 4-hour ones
        # for anything earlier (or everything, if there was no daily file).
        if real is None:
            print(f"{sym}: no data and no way to build it - download it first")
            continue
        d1_real = read(sym, "D1")
        d1_built = h4_to_d1(real)
        if d1_real is not None:
            d1_built = d1_built[d1_built["time"] < d1_real["time"].min()]
            d1 = pd.concat([d1_built[COLUMNS], d1_real[COLUMNS]], ignore_index=True)
        else:
            d1 = d1_built[COLUMNS]
        if added or d1_real is None or len(d1_built):
            d1.to_csv(DATA / f"{sym}_D1.csv", index=False)
        first_real = real_start.get(sym)
        note = f"real from {first_real:%Y-%m-%d}" if first_real is not None else "no real data"
        print(f"{sym}: {added:,} 4-hour candles added before real data ({note}); "
              f"daily from {d1['time'].min():%Y-%m-%d}")


if __name__ == "__main__":
    main()
