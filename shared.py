"""
shared.py - building blocks that EVERY strategy uses.

You normally don't need to change this file. A strategy file
(strategy_xxx.py) imports these helpers so it only has to describe its
own idea: when to buy/sell and where the stop and target go.

What's in here:
  SYMBOLS          per-symbol facts (point size, contract size, slippage)
  load_candles()   read data/SYMBOL_M15.csv and add UK time + server date
  entry_price()    the price you'd really get when entering (spread + slippage)
  manage_trade()   walk forward candle by candle until stop, target or exit time
"""

import pandas as pd

# Per-symbol facts.
#   point          = smallest price step (the 'spread' column is in points)
#   contract_size  = units per 1.00 lot (EURUSD 100,000 euros; gold 100 oz)
#   slippage       = extra price we assume we lose when a market order fills
SYMBOLS = {
    "EURUSD": dict(point=0.00001, contract_size=100_000, slippage=0.00002),
    "XAUUSD": dict(point=0.01, contract_size=100, slippage=0.10),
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
    # text dates when saving (download_data.py does), pandas reads that too.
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


def entry_price(bar, direction, symbol):
    """Price you really get for a market order at this candle's OPEN.

    MT5 candles are BID prices. To buy you pay the ASK (bid + spread).
    Selling happens at the bid. Both lose a little slippage.
    """
    s = SYMBOLS[symbol]
    if direction == 1:
        return bar["open"] + bar["spread"] * s["point"] + s["slippage"]
    return bar["open"] - s["slippage"]


def manage_trade(bars, direction, entry, stop, target, symbol, exit_hour):
    """Walk forward candle by candle until stop, target or exit_hour (UK).

    bars      = candles starting with the ENTRY candle
    direction = 1 for BUY, -1 for SELL

    For a BUY: the stop/target trigger on the BID (the candle prices).
    For a SELL: we buy back at the ASK, so we add the spread to the candle.
    If one candle touches BOTH stop and target we assume the stop came
    first. We cannot see inside the candle, so we assume the worst.

    Returns a dict that backtest.py understands (see strategies/_StrategyTemplate.py).
    """
    s = SYMBOLS[symbol]
    first = bars.iloc[0]
    result = dict(entry_time=first["uk_time"], server_date=first["server_date"],
                  uk_date=first["uk_date"],
                  direction="BUY" if direction == 1 else "SELL",
                  entry=entry, stop=stop, target=target,
                  risk_price=abs(entry - stop), contract_size=s["contract_size"])
    worst = entry          # worst price seen while the trade was open

    for _, bar in bars.iterrows():
        spread = bar["spread"] * s["point"]
        if direction == 1:
            low, high = bar["low"], bar["high"]
        else:
            low, high = bar["low"] + spread, bar["high"] + spread

        # Time exit: close at the open of the first candle at/after exit_hour.
        # The date check also catches a trade that ran past midnight.
        if bar["uk_time"].hour >= exit_hour or bar["uk_date"] != first["uk_date"]:
            price = bar["open"] if direction == 1 else bar["open"] + spread
            price -= direction * s["slippage"]
            return {**result, "exit_time": bar["uk_time"], "exit": price,
                    "exit_reason": "time", "worst_price": _worse(worst, price, direction)}

        hit_stop = low <= stop if direction == 1 else high >= stop
        hit_target = high >= target if direction == 1 else low <= target

        if hit_stop:
            # If price gapped through the stop, we get the (worse) open price.
            gap_open = bar["open"] if direction == 1 else bar["open"] + spread
            price = min(stop, gap_open) if direction == 1 else max(stop, gap_open)
            price -= direction * s["slippage"]
            return {**result, "exit_time": bar["uk_time"], "exit": price,
                    "exit_reason": "stop", "worst_price": _worse(worst, price, direction)}
        if hit_target:
            # Take profit is a limit order: no slippage against us.
            worst = _worse(worst, low if direction == 1 else high, direction)
            return {**result, "exit_time": bar["uk_time"], "exit": target,
                    "exit_reason": "target", "worst_price": worst}

        worst = _worse(worst, low if direction == 1 else high, direction)

    # Data ran out before the exit (e.g. last day in the file): close at
    # the last candle's close.
    last = bars.iloc[-1]
    spread = last["spread"] * s["point"]
    price = last["close"] if direction == 1 else last["close"] + spread
    return {**result, "exit_time": last["uk_time"], "exit": price,
            "exit_reason": "end_of_data", "worst_price": _worse(worst, price, direction)}


def _worse(current_worst, price, direction):
    """Return whichever price is worse for us (lower for BUY, higher for SELL)."""
    return min(current_worst, price) if direction == 1 else max(current_worst, price)
