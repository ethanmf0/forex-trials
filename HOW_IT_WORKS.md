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
    by_hour.csv              per-hour results (the Excel's By hour sheet)
    LondonBreakoutStrat/     trades CSV + equity chart for each run
    MeanReversionStrat/      one pair of files per version tested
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
- **`resample_candles(df, hours)`** turns the 15-minute candles into 1-hour, 4-hour, etc. candles (grouped by server time, like MT5's own H1/H4 charts). A bigger candle is only finished at its start time + hours, so strategies must only use it after that. Used by TrendPullbackStrat.
- **Symbols set up:** EURUSD, GBPUSD, XAUUSD. To get GBPUSD data, run `python download_data.py` once.
- **`entry_price`** is the price you'd really get. Buys pay the ask (bid + the spread from the CSV). Both buys and sells lose 0.2 pip of slippage.
- **`manage_trade`** walks forward candle by candle until the trade closes: stop, target, exit hour, or two optional extras. If one candle touches both the stop and the target, it assumes the stop came first (the worst case).
  - **Trailing stop** (`trail_distance`): once price is that far into profit, the stop follows the best price at that distance (`stop = best price - distance` for a buy). It only moves in your favour, and only counts from the next candle.
  - **Exit line** (`exit_line`): closes the trade when a candle closes past a line, e.g. the middle of the mean reversion channel.

## strategies/LondonBreakoutStrat.py

**`find_trades`** goes through the data one UK day at a time:
   - Asian box: highest high and lowest low from 00:00 to 07:00 UK.
   - Skips the day if the box is under 10 pips (fake breakouts) or over 40 pips (stop too far).
   - From 07:00 to 10:00 UK, waits for a 15-minute candle to CLOSE outside the box.
   - Enters at the open of the NEXT candle. It can't use a candle before it has finished, so there's no looking into the future.
   - Stop loss = other side of the box. Take profit = 1.5 x the risk.
   - One trade per day.
   - Anything still open at 20:00 UK is closed, so it never holds overnight or over a weekend.

## strategies/MeanReversionStrat.py

- Channel from the last `LOOKBACK` candles: average high, average low, middle = (average high + average low) / 2.
- Candle closes above the average high: sell at the next open. Closes below the average low: buy.
- Starting stop = `STOP_ATR` x ATR (average candle size over 14 candles) from the entry.
- Exit when a candle closes past the middle. Optional trailing stop of `TRAIL_ATR` x ATR.
- New trades 00:00 to 20:59 UK, everything closed at 21:00 UK, one trade at a time.
- `VARIANTS` lists the versions to test. backtest.py runs each one and names it, e.g. `MeanReversionStrat__LOOKBACK20_TRAIL_ATR1.0`.

## backtest.py

1. **`risk_percent`** (the risk formula): risk 0.25% if the balance is below $10,000 or below where it started today, otherwise 0.5%.
2. **`lot_size`**: lots = risk money / (stop distance x contract size). It rounds down to 0.01 and is capped at 20 lots and by 1:100 margin.
3. **`trade_money`**: profit in dollars minus commission, and the worst floating loss during the trade (the prop firm rules look at equity). It **skips** a trade if losing it in full could break the $500 daily limit (or, in the challenge replay, the $9,000 line).
4. **`run_account` + `summary`**: plays every trade on one account and prints win rate, profit factor, max drawdown, worst day and return.
5. **`run_challenges`**: replays history as real challenge attempts.
   - Phase 1: +8% with at least 3 trading days. Then phase 2: +5%.
   - Fails on daily loss (equity $500 below the day's starting balance), on max loss (equity at or below $9,000) or after 30 days with no trade.
   - After each pass or fail, a new attempt starts.
6. **`save_outputs`**: writes `results/<Strategy>/<name>_<SYMBOL>_trades.csv` (one row per trade) and `..._equity.png`, in a folder per strategy.
7. The summary also prints the profit factor for 2022-2024 and 2025-2026 separately, and the average result per UK entry hour.
8. **`report.update_summary`**: adds the run to `results/run_history.csv` and rebuilds `results/strategy_summary.xlsx`.

## report.py (the Excel overview)

`results/strategy_summary.xlsx` has four sheets:

- **Overview**: the latest run of each strategy and symbol, best profit factor first. It includes a colour-coded Verdict (Promising / Needs work / Losing) and an Issues column that flags problems in plain English.
- **By hour**: average R per trade for each UK entry hour (number of trades in brackets).
- **Run history**: every run, newest first, with the settings used. Use it to see whether a change helped.
- **How to read**: what each column means.

Close the Excel file before running a backtest: Windows locks open files. If you forget, the run is still saved in `run_history.csv` and the Excel catches up next time.

## Settings to experiment with

Strategy settings (hours, `TP_R`, box size limits) are at the top of each strategy file. `RISK_PER_TRADE` is at the top of `backtest.py`. Change one thing at a time. Tuning until the past looks great is curve fitting, and it usually fails live.

## Multi-day, multi-market strategies (portfolio_backtest.py)

`backtest.py` follows one trade at a time on one market and closes everything the same day. Strategies that hold trades for days on several markets use **`portfolio_backtest.py`** instead:

```
python download_daily_data.py                     # daily + 4-hour candles, swap rates
python fill_missing_history.py                    # fills pairs MT5 only gave from 2025 (built from EUR/USD pairs)
python portfolio_backtest.py TrendFollowingStrat  # every version in VARIANTS
```

- **One account, all markets together.** Every 4-hour candle of every market is processed in time order, so several trades can be open at once and share the balance.
- **Signals from daily candles, fills on 4-hour candles.** A signal from today's close fills at the 04:00 server candle tomorrow (after the wide spreads around midnight). Stops are checked on every 4-hour candle; if a candle (or Monday after a weekend) opens past the stop, the fill is that open price.
- **Swap** comes from `data/symbol_info.csv` (MT5's current rates) and is charged every night, three times on Wednesdays. `SWAP_STRESS = True` doubles charges and halves credits.
- **Risk:** the strategy's `RISK_PER_TRADE` (halved when below $10,000 or below today's start) and `MAX_OPEN_RISK` (total risk of all open trades). Lots round down to 0.01; a trade too small for 0.01 lots is skipped and counted.
- **FundingPips rules:** daily loss measured on equity including open trades, from the higher of the day's starting balance or equity; $9,000 floor; +8% / +5% targets; 3 trading days; 30 days without a closed trade = fail.
- **Output:** `results/<Strategy>/<version>_PORTFOLIO_trades.csv`, `_by_market.csv`, `_equity.png`, and a row in `strategy_summary.xlsx` (symbol = PORTFOLIO).
- A strategy file for it sets `PORTFOLIO = True` (so `backtest.py` skips it), `MARKETS`, `RISK_PER_TRADE`, `MAX_OPEN_RISK`, and either a `daily_signals(d1)` function (each market on its own) or a `signals_all(d1s)` function (all markets together, e.g. to rank them; `CurrencyStrengthStrat` uses this).
- **Cross pairs (e.g. GBPJPY):** profit is converted to US dollars with that day's rate (e.g. USDJPY), so those USD pairs must be downloaded too. Pairs without their own costs entry use a 1.2 pip minimum spread and 0.2 pip slippage.
- **Order of events on each candle:** all exits first, then new entries, then stops. So a strategy can close a trade and reopen the same pair on the same candle (Currency Strength does this every Monday).
- **Filled-in history:** IC Markets' demo gave only 500 daily candles for some pairs (USDCAD, AUDCAD, CADJPY...). `fill_missing_history.py` builds the missing earlier candles from two other pairs (e.g. AUDCAD = EURCAD / EURAUD). Closes match real data to within about 0.5 pip; highs and lows come out a little wider than real, so stops are hit slightly more often (cautious). Real candles are never changed.
- **Stock indices (US500, US30, USTEC):** download with `python download_daily_data.py US500 US30 USTEC` (only those markets; everything else is kept). Indices have no commission at FundingPips, their swap is usually a yearly % of the price (MT5 swap_mode 5) and their triple-swap day is usually Friday; the backtester reads both from `symbol_info.csv`. Lots follow the broker's own minimum and step (often 0.1 for indices).

## live_index_dip.py (Index Dip on the DEMO account)

Runs the Index Dip rules live on the IC Markets demo, to check that real trades match the backtest before any money is involved.

```
python live_index_dip.py --dry-run --once   # test: show today's signals, place nothing
python live_index_dip.py                    # run for real on the demo; leave the terminal open
```

- **Demo only:** it stops straight away if MT5 is logged in to a real account.
- **Same rules as the backtest:** it imports `strategies/IndexDipStrat.py`, so the live rules can't drift from the tested ones.
- **Once a day at 04:00 server time:** reads the last completed daily candles, closes its trades whose exit signal fired, then buys where the buy signal fired. The stop goes to the broker with the order, so it's still there if the PC or script stops.
- **Risk:** the same formula as the backtest, plus no new trades once equity is $400 below the day's start.
- **Its own trades only:** they're tagged with magic number 240612; manual trades are never touched.
- **Logs:** `logs/live_YYYY-MM-DD.log` (every decision) and `logs/live_trades.csv` (every trade).
- The PC and MT5 should be on at 04:00 server time (02:00 UK time in winter, 01:00 in summer). If they're off, it acts at the next check that day, up to 22:00 server time.
