# Backtester and strategies: how it works

```
trading-bot/
  strategies/
    LondonBreakoutStrat.py   one file per strategy idea
    _StrategyTemplate.py     copy this to start a new one
  shared.py                  helpers every strategy uses
  backtest.py                one tester for ALL strategies
  report.py                  keeps the Excel overview up to date
  data/                      price CSVs from MT5
  results/                   everything the backtest saves (not in git)
    strategy_summary.xlsx    overview of every strategy
    run_history.csv          every run ever (the Excel is built from this)
    <Strategy>_<SYMBOL>_trades.csv / _equity.png
```

- A strategy file only decides WHEN to trade and where the stop and target go.
- `shared.py` loads candles, works out the real entry price after spread and slippage, and follows a trade until it exits.
- `backtest.py` sizes lots, charges commission, checks the FundingPips rules, prints the report and updates the Excel file.

Run it:

```
python backtest.py                              every strategy on every symbol
python backtest.py LondonBreakoutStrat          one strategy, every symbol
python backtest.py LondonBreakoutStrat EURUSD   one strategy, one symbol
```

To add a new idea, copy `strategies/_StrategyTemplate.py` to e.g. `strategies/MyIdeaStrat.py`, change `find_trades()`, then run `python backtest.py MyIdeaStrat EURUSD`. The template explains the rules a strategy must follow so the test stays honest. Files starting with `_` are skipped when running every strategy.

## shared.py

- **`load_candles`** reads `data/SYMBOL_M15.csv`. MT5 times are broker server time (New York + 7 hours), so it works out UK time for every candle. It also keeps the server date, because the FundingPips daily loss resets at server midnight.
- **`entry_price`** is the price you'd really get. Buys pay the ask (bid + the spread from the CSV). Both buys and sells lose 0.2 pip of slippage.
- **`manage_trade`** walks forward candle by candle until the stop, the target or the exit hour. If one candle touches both the stop and the target, it assumes the stop came first (the worst case).

## strategies/LondonBreakoutStrat.py

**`find_trades`** goes through the data one UK day at a time:
   - Asian box: highest high and lowest low from 00:00 to 07:00 UK.
   - Skips the day if the box is under 10 pips (fake breakouts) or over 40 pips (stop too far).
   - From 07:00 to 10:00 UK, waits for a 15-minute candle to CLOSE outside the box.
   - Enters at the open of the NEXT candle. It can't use a candle before it has finished, so there's no looking into the future.
   - Stop loss = other side of the box. Take profit = 1.5 x the risk.
   - One trade per day.
   - Anything still open at 20:00 UK is closed, so it never holds overnight or over a weekend.

## backtest.py

1. **`lot_size`**: lots = (0.5% of balance) / (stop distance x contract size). It rounds down to 0.01 and is capped at 20 lots and by 1:100 margin.
2. **`trade_money`**: profit in dollars minus commission. It also gives the worst floating loss during the trade, because the prop firm rules look at equity, not just closed trades.
3. **`run_account` + `summary`**: plays every trade on one account and prints win rate, profit factor, max drawdown, worst day and return.
4. **`run_challenges`**: replays history as real challenge attempts.
   - Phase 1: +8% with at least 3 trading days. Then phase 2: +5%.
   - Fails on daily loss (equity $500 below the day's starting balance), on max loss (equity at or below $9,000) or after 30 days with no trade.
   - After each pass or fail, a new attempt starts.
5. **`save_outputs`**: writes `results/<Strategy>_<SYMBOL>_trades.csv` (one row per trade) and `results/<Strategy>_<SYMBOL>_equity.png`.
6. **`report.update_summary`**: adds the run to `results/run_history.csv` and rebuilds `results/strategy_summary.xlsx`.

## report.py (the Excel overview)

`results/strategy_summary.xlsx` has three sheets:

- **Overview**: the latest run of each strategy and symbol, best profit factor first. It includes a colour-coded Verdict (Promising / Needs work / Losing) and an Issues column that flags problems in plain English.
- **Run history**: every run, newest first, with the settings used. Use it to see whether a change helped.
- **How to read**: what each column means.

Close the Excel file before running a backtest: Windows locks open files. If you forget, the run is still saved in `run_history.csv` and the Excel catches up next time.

## Settings to experiment with

Strategy settings (hours, `TP_R`, box size limits) are at the top of each strategy file. `RISK_PER_TRADE` is at the top of `backtest.py`. Change one thing at a time. Tuning until the past looks great is curve fitting, and it usually fails live.
