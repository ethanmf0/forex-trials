"""
_StrategyTemplate.py - copy this file to start a new strategy.

    1. Copy it inside the strategies folder, e.g. to MyIdeaStrat.py
       (no "_" at the start of the name).
    2. Change the settings and the logic inside find_trades().
    3. Run it:   python backtest.py MyIdeaStrat EURUSD
       ("python backtest.py" on its own runs every strategy.)

Files starting with "_" (like this one) are skipped when you run every
strategy, so this demo doesn't clutter the Excel summary.

Optional: give your strategy a NOTES = "..." line near the top. It's shown
in the Excel summary so you remember what the idea was.

The SAME backtest.py works for every strategy file. It handles lot size,
commission, the FundingPips rules and the report. A strategy file only has
to do one job: provide a function called find_trades(df, symbol) that
returns a list of trades.

The easy way to make each trade is to call shared.manage_trade(), which
returns everything backtest.py needs. If you build a trade dict yourself,
it must have these keys:
    entry_time, exit_time, server_date, uk_date, direction ("BUY"/"SELL"),
    entry, exit, stop, target, risk_price, contract_size, worst_price,
    exit_reason

Rules for writing a strategy so the test stays honest and FundingPips-safe:
  - Only decide using candles that have already CLOSED. Enter at the open
    of the NEXT candle (that's what entry_price() expects).
  - Always set a stop loss. Lot size is worked out from the stop distance.
  - One trade at a time (no hedging), and pass an exit_hour of 21 or earlier
    so trades close before server midnight (22:00 UK) and never sit over a
    weekend.

THE EXAMPLE BELOW IS ONLY A DEMO of the plumbing, not a strategy to trade:
at 08:00 UK it buys if yesterday closed up and sells if yesterday closed
down, with the stop at half of yesterday's range.
"""

from shared import entry_price, manage_trade

NOTES = "DEMO ONLY: follow yesterday's direction at 08:00 UK, stop = half yesterday's range"

ENTRY_HOUR = 8      # UK time
EXIT_HOUR = 20      # UK time, keep at 21 or earlier
TP_R = 1.0          # take profit = 1 x the risk


def find_trades(df, symbol):
    trades = []
    days = list(df.groupby("uk_date"))

    for (_, yesterday), (_, today) in zip(days, days[1:]):
        # Decide using YESTERDAY's finished candles only.
        y_open = yesterday["open"].iloc[0]
        y_close = yesterday["close"].iloc[-1]
        y_range = yesterday["high"].max() - yesterday["low"].min()
        if y_range <= 0 or y_close == y_open:
            continue
        direction = 1 if y_close > y_open else -1

        # Enter at the open of today's ENTRY_HOUR candle.
        today = today.reset_index(drop=True)
        start = today.index[today["uk_time"].dt.hour >= ENTRY_HOUR]
        if len(start) == 0:
            continue
        bars = today.iloc[start[0]:]
        entry = entry_price(bars.iloc[0], direction, symbol)
        stop = entry - direction * 0.5 * y_range
        target = entry + direction * TP_R * 0.5 * y_range

        trades.append(manage_trade(bars, direction, entry, stop, target,
                                   symbol, EXIT_HOUR))
    return trades
