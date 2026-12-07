"""
IBSStrat.py - buy US stock indices after a weak close (low IBS) in an uptrend.

Run it with:   python portfolio_backtest.py IBSStrat
(needs D1 + H4 index data:   python download_daily_data.py US500 US30 USTEC)

IBS = "internal bar strength" = where the day closed inside its own range:
    IBS = (close - low) / (high - low)
    0 = closed at the day's low, 1 = closed at the day's high.
A close right at the low (IBS near 0) usually means late selling that gets
bought back over the next few days, as long as the index is in an uptrend.

We measure IBS on the US cash session only (16:00-23:00 server time, built
from the two 4-hour candles at 16:00 and 20:00), because that's where the
real trading happens. The CFD's 24-hour day dilutes the signal.

The rules (BUY only, never sell short):
  1. Uptrend: the session close is above its 200-day average.
  2. Weak close: session IBS below IBS_ENTRY (0.2; 0.1 for USTEC, where the
     tighter version tested much better: PF 1.93 vs 1.58).
  3. Buy at the 04:00 server candle the next day. One trade per index.
  4. Sell when the session IBS is above IBS_EXIT (0.8; 0.9 for USTEC), or
     MAX_HOLD_DAYS trading days after the buy signal (2 when the index is
     unusually volatile, see HIGH_VOL_PCT), or at the stop:
     STOP_ATR x the 14-day ATR below the entry.
  5. Size: RISK_PER_TRADE of the balance, times a volatility multiplier:
     normal times = 1, calm-to-normal = 1, wild times = less (down to 0.3).
     multiplier = median 21-day variance (past year) / current 21-day
     variance, capped between VOL_MULT_MIN and 1. This halved the max
     drawdown in research (8.6% -> 4.5%) with the same profit.

Research results (quick script, per-trade R, IC costs + swap, 2012-2026):
  IBS<0.2 all 3 indices: PF 1.39 (2022-24 1.26, 2025-26 1.68), +0.11R, ~7 trades/month.
  IBS<0.1 on USTEC:      PF 1.93 (2022-24 1.68, 2025-26 1.98), +0.26R.
BUT that script only checked stops during the US session. This backtester
checks every 4-hour candle (the CFD trades ~23 hours), which is the honest
way. Results here (7 Dec 2026, entries filled at the day's first candle):
  STOP_ATR 1.5:                     PF 1.00 (min lot 0.1 skips 321 trades)
  STOP_ATR 1.5, no min lot:         PF 1.22 (1.43 before costs), 2022-24 1.15
  STOP_ATR 3.0, no min lot:         PF 1.27 (1.56 before costs), +12% in 14 years
  STOP_ATR 3.0, 1% risk:            PF 1.26, +16% in 14 years, max DD 7.6%
  Challenge replay: 0 passes (most attempts fail on 30 days without a trade).
Verdict: a real but very small edge, nowhere near the 2%/month target.
"""

PORTFOLIO = True     # backtest.py skips this file; use portfolio_backtest.py

NOTES = ("Buy US index when session close > 200d avg and session IBS < 0.2 (USTEC 0.1); "
         "sell IBS > 0.8 (USTEC 0.9) or 5 days (2 in high vol); stop 1.5x ATR14; vol-managed size")

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
MARKETS = ["US500", "US30", "USTEC"]
TREND_DAYS = 200
IBS_ENTRY = {"US500": 0.2, "US30": 0.2, "USTEC": 0.1}   # buy below this
IBS_EXIT = {"US500": 0.8, "US30": 0.8, "USTEC": 0.9}    # sell above this
MAX_HOLD_DAYS = 5         # sell after this many trading days...
HIGH_VOL_HOLD = 2         # ...or this many when volatility is high
HIGH_VOL_PCT = 0.8        # "high" = 20-day volatility above its 80th percentile (past year)
ATR_DAYS = 14
STOP_ATR = 1.5            # stop = STOP_ATR x ATR below the entry
VOL_MANAGED = True        # size by the volatility multiplier (False = always 1)
VOL_MULT_MIN = 0.3
RISK_PER_TRADE = 0.005    # 0.5% of the balance per trade (before the multiplier)
MAX_OPEN_RISK = 0.015     # at most 1.5% of the balance at risk across all open trades
SWAP_STRESS = False       # True = swap charges doubled, credits halved
LOT_STEP = 0.01           # smallest lot step we allow (the broker's own step also applies)
SESSION_HOURS = (16, 20)  # server-time H4 candles that make up the US cash session

VARIANTS = [
    {},
    {"_name": "stop3", "STOP_ATR": 3.0},
    {"_name": "stop3_risk1pct", "STOP_ATR": 3.0, "RISK_PER_TRADE": 0.01, "MAX_OPEN_RISK": 0.03},
    {"_name": "all_0.2", "IBS_ENTRY": {"US500": 0.2, "US30": 0.2, "USTEC": 0.2},
     "IBS_EXIT": {"US500": 0.8, "US30": 0.8, "USTEC": 0.8}},
    {"_name": "no_vol_sizing", "VOL_MANAGED": False},
    {"_name": "swap_x2", "SWAP_STRESS": True},
    {"_name": "research_no_min_lot", "LOT_STEP": 0.0001},
]


def session_bars(symbol, dates):
    """US cash-session high/low/close for each date, from the H4 file."""
    h4 = pd.read_csv(DATA / f"{symbol}_H4.csv", parse_dates=["time"])
    h4 = h4[h4["time"].dt.hour.isin(SESSION_HOURS)]
    s = h4.groupby(h4["time"].dt.normalize()).agg(
        high=("high", "max"), low=("low", "min"), close=("close", "last"))
    return s.reindex(dates)


def signals_all(d1s):
    """Signals for every market. Each day's signal uses only that day and
    the days before it; the backtester acts on it the next day."""
    out = {}
    for sym, d1 in d1s.items():
        dates = d1["time"].dt.normalize()
        s = session_bars(sym, dates)
        high, low, close = s["high"].values, s["low"].values, s["close"].values
        high, low, close = pd.Series(high), pd.Series(low), pd.Series(close)
        rng = (high - low).where(high > low)
        ibs = (close - low) / rng

        uptrend = close > close.rolling(TREND_DAYS).mean()
        buy = uptrend & (ibs < IBS_ENTRY[sym])

        # Volatility: 20-day stdev of session-close returns, and where it
        # sits vs the past year (for the shorter hold and the sizing).
        ret = close.pct_change()
        vol20 = ret.rolling(20).std()
        high_vol = vol20 > vol20.rolling(252, min_periods=126).quantile(HIGH_VOL_PCT)
        var21 = ret.rolling(21).var()
        mult = (var21.rolling(252, min_periods=126).median() / var21).clip(VOL_MULT_MIN, 1.0)
        if not VOL_MANAGED:
            mult = pd.Series(1.0, index=mult.index)

        # Hold limit fixed on the signal day; count trading days since it.
        hold = pd.Series(MAX_HOLD_DAYS, index=close.index).where(~high_vol, HIGH_VOL_HOLD)
        day_no = pd.Series(range(len(close)), index=close.index)
        last_buy = day_no.where(buy).ffill()
        hold_now = hold.where(buy).ffill()
        sell = (ibs > IBS_EXIT[sym]) | ((day_no - last_buy) >= hold_now)

        prev = close.shift(1)
        tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
        atr = tr.rolling(ATR_DAYS).mean()

        out[sym] = pd.DataFrame({
            "long_entry": buy.fillna(False).values,
            "short_entry": False,
            "long_exit": (sell & ~buy).fillna(False).values,
            "short_exit": False,
            "stop_distance": (STOP_ATR * atr).values,
            "risk_mult": mult.fillna(1.0).values,
        })
    return out


from pathlib import Path  # noqa: E402  (kept at the bottom so the rules read first)
import pandas as pd       # noqa: E402
DATA = Path("data")
