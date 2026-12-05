# London breakout backtest: how it works

Two files. `strategy.py` decides the trades. `backtest.py` turns them into money and checks the FundingPips rules.

## strategy.py

1. **`load_candles`** reads `data/EURUSD_M15.csv`. MT5 times are broker server time (New York + 7 hours), so it works out UK time for every candle. It also keeps the server date, because the FundingPips daily loss resets at server midnight.
2. **`find_trades`** goes through the data one UK day at a time:
   - Asian box: highest high and lowest low from 00:00 to 07:00 UK.
   - Skips the day if the box is under 10 pips (fake breakouts) or over 40 pips (stop too far).
   - From 07:00 to 10:00 UK, waits for a 15-minute candle to CLOSE outside the box.
   - Enters at the open of the NEXT candle. It can't use a candle before it has finished, so there's no looking into the future.
   - Stop loss = other side of the box. Take profit = 1.5 x the risk.
   - One trade per day.
3. **`manage_trade`** walks forward candle by candle until the stop, the target or 20:00 UK (forced close, so it never holds overnight or over a weekend).
   - If one candle touches both the stop and the target, it assumes the stop came first (the worst case).

**Costs:** MT5 candles are bid prices. Buys pay the ask (bid + the spread from the CSV). Sells close at the ask. Market orders lose 0.2 pip of slippage. The $5/lot commission is charged in backtest.py.

## backtest.py

1. **`lot_size`**: lots = (0.5% of balance) / (stop distance x contract size). It rounds down to 0.01 and is capped at 20 lots and by 1:100 margin.
2. **`trade_money`**: profit in dollars minus commission. It also gives the worst floating loss during the trade, because the prop firm rules look at equity, not just closed trades.
3. **`run_account` + `summary`**: plays every trade on one account and prints win rate, profit factor, max drawdown, worst day and return.
4. **`run_challenges`**: replays history as real challenge attempts.
   - Phase 1: +8% with at least 3 trading days. Then phase 2: +5%.
   - Fails on daily loss (equity $500 below the day's starting balance), on max loss (equity at or below $9,000) or after 30 days with no trade.
   - After each pass or fail, a new attempt starts.
5. **`save_outputs`**: writes `results/trades_EURUSD.csv` (one row per trade) and `results/equity_EURUSD.png`.

## Settings to experiment with

They are at the top of each file: hours, `TP_R`, box size limits and `RISK_PER_TRADE`. Change one at a time. Tuning until the past looks great is curve fitting, and it usually fails live.
