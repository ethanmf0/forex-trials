"""
strategy.py - London open breakout (the "what to trade" part).

This file only decides WHEN to buy or sell and at WHAT prices.
It knows nothing about account balance, lot sizes or prop firm rules.
That is all handled in backtest.py.

The idea, in plain English:
  1. Between 00:00 and 07:00 UK time (the quiet Asian session) price usually
     moves in a small box. We record the highest high and lowest low of that box.
  2. When London opens (07:00 UK), big traders arrive and price often breaks
     out of the box and keeps going.
  3. If a 15-minute candle CLOSES above the box, we buy at the open of the
     next candle. If it closes below the box, we sell.
  4. Stop loss = the other side of the box. Take profit = TP_R times the risk.
  5. Only one trade per day. Anything still open at 20:00 UK is closed,
     so we never hold overnight or over the weekend.

Prices in MT5 candles are BID prices. To buy you pay the ASK, which is
bid + spread. This file adds the spread (from the CSV) and a little
slippage so the results are not too optimistic.
"""

import numpy as np
import pandas as pd

# ---------------------------------------------------------------------------
# Settings you can change. Change ONE thing at a time and re-run, and be
# careful: tweaking until the numbers look great usually means the strategy
# just fits the past ("curve fitting") and will not work live.
# ---------------------------------------------------------------------------
ASIA_START_HOUR = 0    # UK time. Start of the box (inclusive).
ASIA_END_HOUR = 7      # UK time. End of the box = London open (exclusive).
ENTRY_LAST_HOUR = 10   # UK time. No new entries after this hour.
EXIT_HOUR = 20         # UK time. Close any open trade at this hour.
TP_R = 1.5             # Take profit = 1.5 x the stop loss distance.

# Per-symbol settings.
#   point          = smallest price step (the 'spread' column is in points)
#   contract_size  = units per 1.00 lot (EURUSD 100,000 euros; gold 100 oz)
#   min_range/max_range = skip days where the Asian box is too small (fake
#                    breakouts) or too big (stop too far away). In price units.
#   slippage       = extra price we assume we lose when a market order fills.
SYMBOLS = {
    "EURUSD": dict(point=0.00001, contract_size=100_000,
                   min_range=0.0010, max_range=0.0040, slippage=0.00002),
    # Gold numbers are a first guess only. Check them before trusting results.
    "XAUUSD": dict(point=0.01, contract_size=100,
                   min_range=3.0, max_range=25.0, slippage=0.10),
}


def load_candles(csv_path):
    """Read the CSV saved from MT5 and add UK time + server date columns.

    The 'time' column is broker server time. IC Markets server time is
    always New York time + 7 hours (UTC+2 in winter, UTC+3 in summer), so:
        server time - 7h = New York time  ->  convert to London time.
    This handles the UK and US clocks changing on different weeks.
    """
    df = pd.read_csv(csv_path)

    # MT5 gives time as seconds since 1970. If you already converted it to
    # text dates when saving, pandas can read that too.
    if pd.api.types.is_numeric_dtype(df["time"]):
        df["time"] = pd.to_datetime(df["time"], unit="s")
    else:
        df["time"] = pd.to_datetime(df["time"])

    df = df.sort_values("time").drop_duplicates("time").reset_index(drop=True)

    new_york = (df["time"] - pd.Timedelta(hours=7)).dt.tz_localize(
        "America/New_York", ambiguous="NaT", nonexistent="shift_forward")
    df["uk_time"] = new_york.dt.tz_convert("Europe/London").dt.tz_localize(None)

    # The prop firm daily loss limit resets at server midnight, so we group
    # days by the server date, not the UK date.
    df["server_date"] = df["time"].dt.date
    df["uk_date"] = df["uk_time"].dt.date
    return df.dropna(subset=["uk_time"])


def find_trades(df, symbol="EURUSD"):
    """Go through the data one UK day at a time and return a list of trades.

    Every trade is a dict with entry/exit prices (costs included) and the
    worst price it saw, so backtest.py can work out money and rule breaches.
    """
    s = SYMBOLS[symbol]
    trades = []

    for day, bars in df.groupby("uk_date"):
        hour = bars["uk_time"].dt.hour

        # --- 1. Build the Asian box using ONLY candles before London open.
        asia = bars[(hour >= ASIA_START_HOUR) & (hour < ASIA_END_HOUR)]
        if len(asia) < 20:           # missing data / holiday: skip the day
            continue
        box_high = asia["high"].max()
        box_low = asia["low"].min()
        box_size = box_high - box_low
        if not (s["min_range"] <= box_size <= s["max_range"]):
            continue

        # --- 2. Look for a breakout candle after London opens.
        # (We keep candles after EXIT_HOUR too, so manage_trade can see the
        # exit-hour candle and close the trade there.)
        session = bars[hour >= ASIA_END_HOUR].reset_index(drop=True)
        trade = None
        for i in range(len(session) - 1):
            bar = session.iloc[i]
            if bar["uk_time"].hour >= ENTRY_LAST_HOUR:
                break
            if bar["close"] > box_high:
                direction = 1        # buy
            elif bar["close"] < box_low:
                direction = -1       # sell
            else:
                continue

            # We only know the candle closed outside the box once it has
            # finished, so we enter at the OPEN of the NEXT candle.
            nxt = session.iloc[i + 1]
            spread = nxt["spread"] * s["point"]
            if direction == 1:
                entry = nxt["open"] + spread + s["slippage"]   # buy at ask
                stop = box_low
            else:
                entry = nxt["open"] - s["slippage"]             # sell at bid
                stop = box_high
            risk = abs(entry - stop)
            if risk <= 0:
                break
            target = entry + direction * TP_R * risk
            trade = manage_trade(session.iloc[i + 1:], direction, entry,
                                 stop, target, s)
            trade.update(uk_date=day, direction="BUY" if direction == 1 else "SELL",
                         stop=stop, target=target, box_size=box_size,
                         risk_price=risk, contract_size=s["contract_size"])
            break                    # one trade per day

        if trade is not None:
            trades.append(trade)

    return trades


def manage_trade(bars, direction, entry, stop, target, s):
    """Walk forward candle by candle until stop, target or the exit hour.

    For a BUY: the stop/target trigger on the BID (the candle prices).
    For a SELL: we buy back at the ASK, so we add the spread to the candle.
    If one candle touches BOTH stop and target we assume the stop came
    first. We cannot see inside the candle, so we assume the worst.
    """
    worst = entry          # worst price seen while the trade was open
    for _, bar in bars.iterrows():
        spread = bar["spread"] * s["point"]
        if direction == 1:
            low, high = bar["low"], bar["high"]
        else:
            low, high = bar["low"] + spread, bar["high"] + spread

        # Time exit: close at the open of the first candle at/after EXIT_HOUR.
        if bar["uk_time"].hour >= EXIT_HOUR:
            price = bar["open"] if direction == 1 else bar["open"] + spread
            price -= direction * s["slippage"]
            worst = _worse(worst, price, direction)
            return dict(entry_time=_entry_time(bars), exit_time=bar["uk_time"],
                        entry=entry, exit=price, exit_reason="time",
                        worst_price=worst, server_date=bars.iloc[0]["server_date"])

        hit_stop = low <= stop if direction == 1 else high >= stop
        hit_target = high >= target if direction == 1 else low <= target

        if hit_stop:
            # If price gapped through the stop, we get the (worse) open price.
            gap_open = bar["open"] if direction == 1 else bar["open"] + spread
            price = min(stop, gap_open) if direction == 1 else max(stop, gap_open)
            price -= direction * s["slippage"]
            worst = _worse(worst, price, direction)
            return dict(entry_time=_entry_time(bars), exit_time=bar["uk_time"],
                        entry=entry, exit=price, exit_reason="stop",
                        worst_price=worst, server_date=bars.iloc[0]["server_date"])
        if hit_target:
            # Take profit is a limit order: no slippage against us.
            worst = _worse(worst, low if direction == 1 else high, direction)
            return dict(entry_time=_entry_time(bars), exit_time=bar["uk_time"],
                        entry=entry, exit=target, exit_reason="target",
                        worst_price=worst, server_date=bars.iloc[0]["server_date"])

        worst = _worse(worst, low if direction == 1 else high, direction)

    # Data ran out before the exit hour (e.g. last day in the file or an
    # early close): close at the last candle's close.
    last = bars.iloc[-1]
    spread = last["spread"] * s["point"]
    price = last["close"] if direction == 1 else last["close"] + spread
    return dict(entry_time=_entry_time(bars), exit_time=last["uk_time"],
                entry=entry, exit=price, exit_reason="end_of_data",
                worst_price=_worse(worst, price, direction),
                server_date=bars.iloc[0]["server_date"])


def _worse(current_worst, price, direction):
    """Return whichever price is worse for us (lower for BUY, higher for SELL)."""
    return min(current_worst, price) if direction == 1 else max(current_worst, price)


def _entry_time(bars):
    return bars.iloc[0]["uk_time"]
