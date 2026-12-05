"""
LondonBreakoutStrat.py - London open breakout (the "what to trade" part).

This file only decides WHEN to buy or sell and at WHAT prices.
It knows nothing about account balance, lot sizes or prop firm rules.
That is all handled in backtest.py.

Run it with:   python backtest.py LondonBreakoutStrat EURUSD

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
"""

from shared import entry_price, manage_trade

# Short description shown in the Excel summary.
NOTES = "Asian box 00-07 UK, close outside box 07-10 UK, SL other side, TP 1.5R, exit 20:00 UK"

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

# Skip days where the Asian box is too small (fake breakouts) or too big
# (stop too far away). In price units: 0.0010 = 10 pips on EURUSD.
BOX_LIMITS = {
    "EURUSD": (0.0010, 0.0040),
    "XAUUSD": (3.0, 25.0),      # first guess only; too tight for today's gold
}


def find_trades(df, symbol):
    """Go through the data one UK day at a time and return a list of trades."""
    min_box, max_box = BOX_LIMITS[symbol]
    trades = []

    for day, bars in df.groupby("uk_date"):
        hour = bars["uk_time"].dt.hour

        # --- 1. Build the Asian box using ONLY candles before London open.
        asia = bars[(hour >= ASIA_START_HOUR) & (hour < ASIA_END_HOUR)]
        if len(asia) < 20:           # missing data / holiday: skip the day
            continue
        box_high = asia["high"].max()
        box_low = asia["low"].min()
        if not (min_box <= box_high - box_low <= max_box):
            continue

        # --- 2. Look for a breakout candle after London opens.
        # (We keep candles after EXIT_HOUR too, so manage_trade can see the
        # exit-hour candle and close the trade there.)
        session = bars[hour >= ASIA_END_HOUR].reset_index(drop=True)
        for i in range(len(session) - 1):
            bar = session.iloc[i]
            if bar["uk_time"].hour >= ENTRY_LAST_HOUR:
                break
            if bar["close"] > box_high:
                direction, stop = 1, box_low        # buy
            elif bar["close"] < box_low:
                direction, stop = -1, box_high      # sell
            else:
                continue

            # We only know the candle closed outside the box once it has
            # finished, so we enter at the OPEN of the NEXT candle.
            entry = entry_price(session.iloc[i + 1], direction, symbol)
            risk = direction * (entry - stop)
            if risk <= 0:            # price already jumped past the stop
                break
            target = entry + direction * TP_R * risk
            trades.append(manage_trade(session.iloc[i + 1:], direction, entry,
                                       stop, target, symbol, EXIT_HOUR))
            break                    # one trade per day

    return trades
