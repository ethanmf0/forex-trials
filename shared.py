"""
shared.py - building blocks that EVERY strategy uses.

You normally don't need to change this file. A strategy file
(strategy_xxx.py) imports these helpers so it only has to describe its
own idea: when to buy/sell and where the stop and target go.

What's in here:
  SYMBOLS          per-symbol facts (point size, contract size, slippage)
  load_candles()   read data/SYMBOL_M15.csv and add UK time + server date
  resample_candles() turn 15-minute candles into 1-hour, 4-hour, ... candles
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
    "GBPUSD": dict(point=0.00001, contract_size=100_000, slippage=0.00002),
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


def resample_candles(df, hours):
    """Turn 15-minute candles (from load_candles) into bigger candles.

    hours = 1 for 1-hour candles, 4 for 4-hour candles, and so on.
    Groups by server time, so 4-hour candles start at server 00:00, 04:00,
    08:00 ... (the same blocks MT5 shows on its H4 chart).
        open  = first open      high  = highest high
        low   = lowest low      close = last close
        spread = widest spread inside the candle (slightly cautious)
    'time' and 'uk_time' are the START of the bigger candle. The candle is
    only finished at time + hours, so strategies must not use it earlier.
    """
    start = df["time"].dt.floor(f"{hours}h")
    big = df.groupby(start).agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"),
        close=("close", "last"), spread=("spread", "max"),
        uk_time=("uk_time", "first"), server_date=("server_date", "first"),
        uk_date=("uk_date", "first"))
    big.index.name = "time"
    big = big.reset_index()
    # The first 15-minute candle in a block can start late if data is
    # missing, so rebuild uk_time from the block start using that candle's
    # UK-minus-server offset (always a whole number of hours).
    first_time = df.groupby(start)["time"].first().to_numpy()
    offset = big["uk_time"].to_numpy() - first_time
    big["uk_time"] = big["time"] + offset
    return big


def entry_price(bar, direction, symbol):
    """Price you really get for a market order at this candle's OPEN.

    MT5 candles are BID prices. To buy you pay the ASK (bid + spread).
    Selling happens at the bid. Both lose a little slippage.
    """
    s = SYMBOLS[symbol]
    if direction == 1:
        return bar["open"] + bar["spread"] * s["point"] + s["slippage"]
    return bar["open"] - s["slippage"]


def manage_trade(bars, direction, entry, stop, target, symbol, exit_hour,
                 trail_distance=None, exit_line=None):
    """Walk forward candle by candle until the trade closes.

    bars      = candles starting with the ENTRY candle
    direction = 1 for BUY, -1 for SELL
    stop      = starting stop loss price (every trade needs one)
    target    = take profit price, or None for no fixed target
    exit_hour = UK hour at which any open trade is closed

    Optional extras:
    trail_distance = trailing stop. Once price has moved this far into
                     profit, the stop follows the best price at this
                     distance behind it, so it only ever locks in profit:
                         new stop = best price - trail_distance   (BUY)
                         new stop = best price + trail_distance   (SELL)
                     The stop only ever moves in our favour. None = off.
    exit_line      = name of a column in bars (e.g. "mid"). The trade is
                     closed when a candle CLOSES past that line in our
                     favour (above it for a BUY, below it for a SELL).

    How prices work:
    - For a BUY the stop/target trigger on the BID (the candle prices).
    - For a SELL we buy back at the ASK, so we add the spread to the candle.
    - If one candle touches BOTH the stop and the target we assume the stop
      came first. We can't see inside a candle, so we assume the worst.
    - The trailing stop moves at the END of each candle and only counts
      from the next one, for the same reason.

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
    best = entry           # best price seen while the trade was open
    trailing = False       # has the trailing stop started moving?

    def close(bar, price, reason):
        return {**result, "exit_time": bar.uk_time, "exit": price,
                "exit_reason": reason, "exit_index": bar.Index,
                "worst_price": _worse(worst, price, direction)}

    for bar in bars.itertuples():
        spread = bar.spread * s["point"]
        if direction == 1:
            low, high = bar.low, bar.high
        else:
            low, high = bar.low + spread, bar.high + spread

        # 1. Time exit: close at the open of the first candle at/after
        #    exit_hour. The date check also catches a trade past midnight.
        if bar.uk_time.hour >= exit_hour or bar.uk_date != first["uk_date"]:
            price = (bar.open if direction == 1 else bar.open + spread) - direction * s["slippage"]
            return close(bar, price, "time")

        # 2. Stop loss (starting stop or trailing stop).
        if (low <= stop) if direction == 1 else (high >= stop):
            # If price gapped through the stop, we get the (worse) open price.
            gap_open = bar.open if direction == 1 else bar.open + spread
            price = min(stop, gap_open) if direction == 1 else max(stop, gap_open)
            return close(bar, price - direction * s["slippage"],
                         "trailing_stop" if trailing else "stop")

        # 3. Take profit (a limit order: no slippage against us).
        if target is not None and ((high >= target) if direction == 1 else (low <= target)):
            worst = _worse(worst, low if direction == 1 else high, direction)
            return close(bar, target, "target")

        worst = _worse(worst, low if direction == 1 else high, direction)

        # 4. Exit line: the candle CLOSED past the line in our favour, so we
        #    close at that close price (bid for BUY, ask for SELL).
        if exit_line is not None:
            line = getattr(bar, exit_line)
            if direction * (bar.close - line) > 0:
                price = (bar.close if direction == 1 else bar.close + spread) - direction * s["slippage"]
                return close(bar, price, "exit_line")

        # 5. Trailing stop: update for the NEXT candle.
        if trail_distance is not None:
            best = max(best, high) if direction == 1 else min(best, low)
            new_stop = best - direction * trail_distance
            # Start trailing only once the new stop locks in at least
            # breakeven, and only ever move the stop in our favour.
            if direction * (new_stop - entry) >= 0 and direction * (new_stop - stop) > 0:
                stop = new_stop
                trailing = True

    # Data ran out before the exit (e.g. last day in the file): close at
    # the last candle's close.
    last = bars.iloc[-1]
    spread = last["spread"] * s["point"]
    price = last["close"] if direction == 1 else last["close"] + spread
    return {**result, "exit_time": last["uk_time"], "exit": price,
            "exit_reason": "end_of_data", "exit_index": bars.index[-1],
            "worst_price": _worse(worst, price, direction)}


def _worse(current_worst, price, direction):
    """Return whichever price is worse for us (lower for BUY, higher for SELL)."""
    return min(current_worst, price) if direction == 1 else max(current_worst, price)
