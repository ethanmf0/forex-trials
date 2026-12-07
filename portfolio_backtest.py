"""
portfolio_backtest.py - backtester for strategies that hold trades for days
or weeks across SEVERAL markets at once, on ONE account.

Run it with:   python portfolio_backtest.py TrendFollowingStrat
(That runs every version listed in the strategy's VARIANTS.)

Why a second backtester? backtest.py follows one trade at a time on one
market and closes everything the same day. A multi-day, multi-market
strategy needs things backtest.py doesn't do:
  - several trades open at once on different markets, sharing one balance
  - swap (overnight interest) charged every night, triple on Wednesdays
  - weekend gaps: if Monday opens past your stop, you get Monday's open
  - a cap on the total risk of all open trades together
  - FundingPips' daily loss measured on EQUITY (including open trades),
    from the higher of the day's starting balance or equity

How it works, step by step:
  1. Load daily (D1) and 4-hour (H4) candles for every market from data/.
  2. Ask the strategy for its daily signals (enter / exit, per market).
  3. Walk through every 4-hour candle of every market in time order:
       a. new server day  -> charge swap, note the day's starting levels
       b. orders from yesterday's signals fill at the 04:00 server candle
       c. stops are checked on every 4-hour candle (gaps fill at the open)
       d. equity is measured at the worst price of each candle, for the
          daily-loss and max-loss rules
  4. Report the results and update results/strategy_summary.xlsx.

It runs twice per version:
  - whole history: one account from 2003, never stops (for the stats)
  - challenge replay: FundingPips 2 Step rules, starting a new attempt
    every time one passes or fails

What a strategy file needs (see strategies/TrendFollowingStrat.py):
  PORTFOLIO = True            tells backtest.py to leave it alone
  MARKETS = [...]             symbols to trade
  RISK_PER_TRADE, MAX_OPEN_RISK
  daily_signals(d1)           returns, for each day: long_entry, short_entry,
                              long_exit, short_exit (True/False) and
                              stop_distance (in price, for a new entry)
"""

import importlib
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import report
from backtest import (COMMISSION_PER_LOT, DAILY_LOSS_LIMIT, MAX_DAYS_WITHOUT_TRADE,
                      MAX_LOSS_FLOOR, MAX_LOTS, MIN_TRADING_DAYS, PHASE_TARGETS,
                      START_BALANCE)

DATA = Path("data")
RESULTS = Path("results")

DATA_START = "2002-01-01"      # load from here (indicators need a warm-up)
TEST_START = "2003-01-01"      # count trades from here (EURUSD before 1999 isn't real)
EXEC_HOUR = 4                  # fill orders at the 04:00 server candle, after the
                               # wide spreads around the midnight rollover

# Per-market costs we add on top of the data.
#   min_spread = the spread we assume at least (the data often says 0 since
#                2013, which isn't realistic for a prop firm account)
#   slippage   = extra price lost on every market order (in and out)
COSTS = {
    "EURUSD": dict(min_spread=0.00006, slippage=0.00002),
    "GBPUSD": dict(min_spread=0.00010, slippage=0.00002),
    "USDJPY": dict(min_spread=0.008, slippage=0.002),
    "AUDUSD": dict(min_spread=0.00008, slippage=0.00002),
    "USDCAD": dict(min_spread=0.00012, slippage=0.00002),
    "NZDUSD": dict(min_spread=0.00010, slippage=0.00002),
    "USDCHF": dict(min_spread=0.00010, slippage=0.00002),
    "XAUUSD": dict(min_spread=0.25, slippage=0.10),
    # US stock indices (price in index points). FundingPips charges no
    # commission on indices, only the spread.
    "US500": dict(min_spread=0.6, slippage=0.25, commission=0.0),
    "US30": dict(min_spread=2.5, slippage=1.0, commission=0.0),
    "USTEC": dict(min_spread=1.8, slippage=0.5, commission=0.0),
    "DE40": dict(min_spread=1.2, slippage=0.5, commission=0.0),     # Germany
    "UK100": dict(min_spread=1.2, slippage=0.5, commission=0.0),    # UK
    "JP225": dict(min_spread=8.0, slippage=3.0, commission=0.0),    # Japan (yen points)
    "AUS200": dict(min_spread=1.2, slippage=0.5, commission=0.0),   # Australia
    "STOXX50": dict(min_spread=1.5, slippage=0.5, commission=0.0),  # Euro Stoxx 50
    "F40": dict(min_spread=1.2, slippage=0.5, commission=0.0),      # France
}
CROSS_MIN_SPREAD_PIPS = 1.2    # any other pair (EURJPY, AUDNZD, ...): at least 1.2 pips


def market_costs(symbol):
    """Costs for a market: from COSTS, or the cross-pair default.
    commission = $ per lot, charged once per trade (FX and gold: $5)."""
    if symbol in COSTS:
        return {"commission": COMMISSION_PER_LOT, **COSTS[symbol]}
    pip = 0.01 if symbol.endswith("JPY") else 0.0001
    return dict(min_spread=CROSS_MIN_SPREAD_PIPS * pip, slippage=0.2 * pip,
                commission=COMMISSION_PER_LOT)


# ---------------------------------------------------------------------------
# Market facts
# ---------------------------------------------------------------------------
def load_symbol_info():
    """Contract size, point size and swap rates saved by download_daily_data.py."""
    info = pd.read_csv(DATA / "symbol_info.csv").set_index("symbol")
    return {s: row.to_dict() for s, row in info.iterrows()}


USD_RATES = {}    # currency -> {date: how many USD one unit is worth}, see load_usd_rates


def load_usd_rates(currencies):
    """Daily USD value of each currency, from the dollar pairs' closes.
    EUR: EURUSD close.  JPY: 1 / USDJPY close.  Needed to turn profit in
    JPY, GBP, CHF ... (on cross pairs like EURJPY) into US dollars."""
    for c in currencies:
        if c == "USD" or c in USD_RATES:
            continue
        for pair, invert in ((f"{c}USD", False), (f"USD{c}", True)):
            f = DATA / f"{pair}_D1.csv"
            if f.exists():
                d1 = pd.read_csv(f, parse_dates=["time"])
                rate = 1 / d1["close"] if invert else d1["close"]
                USD_RATES[c] = dict(zip(d1["time"].dt.normalize(), rate))
                # If the dollar pair's history is short (e.g. USDCAD only from
                # 2025), fill the earlier days through the euro instead:
                # 1 CAD in USD = EURUSD / EURCAD.
                eur_c, eur_usd = DATA / f"EUR{c}_D1.csv", DATA / "EURUSD_D1.csv"
                if c != "EUR" and eur_c.exists() and eur_usd.exists():
                    a = pd.read_csv(eur_usd, parse_dates=["time"]).set_index("time")["close"]
                    b = pd.read_csv(eur_c, parse_dates=["time"]).set_index("time")["close"]
                    via_eur = (a / b).dropna()
                    for day, r in zip(via_eur.index.normalize(), via_eur):
                        USD_RATES[c].setdefault(day, r)
                break
        else:
            raise SystemExit(f"Need data/{c}USD_D1.csv or data/USD{c}_D1.csv to convert "
                             f"{c} profits to USD. Run download_daily_data.py.")


def to_usd(currency, t):
    """USD value of 1 unit of a currency on the day of time t (latest known)."""
    if currency == "USD":
        return 1.0
    rates, day = USD_RATES[currency], t.normalize()
    for _ in range(10):                     # step back over weekends / holidays
        if day in rates:
            return rates[day]
        day -= pd.Timedelta(days=1)
    return next(iter(rates.values()))       # before the data starts (rare)


def usd_per_price_unit(symbol, info, price, t):
    """US dollars made or lost per 1.00 lot when the price moves by 1.0.

    EURUSD, GBPUSD, gold: profit is already in USD -> contract size.
    USDJPY, USDCAD: profit is in JPY / CAD -> divide by the price.
    Crosses (EURJPY, AUDNZD ...): profit is in the second currency ->
    convert it with that day's USD rate.
    Example: 1 lot EURUSD (100,000 EUR), price moves 0.0010 (10 pips)
             -> 0.0010 x 100,000 = $100.
    """
    currency = info["profit_currency"]
    if currency == "USD":
        return info["contract_size"]
    if symbol == f"USD{currency}":
        return info["contract_size"] / price
    return info["contract_size"] * to_usd(currency, t)


def swap_usd_per_lot(symbol, info, direction, price, t, stress):
    """Swap for holding 1 lot for one night, in USD (+ = paid to us).

    MT5 says how its swap rate is quoted with swap_mode:
      1 = points:  swap $ = points x point size x value of 1 price unit per lot
      2 / 3 / 4 = money per lot per night (in the profit / margin / account
          currency; all USD for the markets we use)
      5 / 6 = yearly interest %: swap $ = % / 100 / 360 x price x contract
          (how many brokers quote stock indices)
    Stress test: charges doubled, credits halved.
    """
    rate = info["swap_long"] if direction == 1 else info["swap_short"]
    mode = int(info.get("swap_mode", 1))
    if mode == 0:
        return 0.0
    if mode == 1:
        usd = rate * info["point"] * usd_per_price_unit(symbol, info, price, t)
    elif mode in (2, 3, 4):
        usd = rate if mode == 4 else rate * to_usd(info["profit_currency"], t)
        # A fixed $ per lot is today's charge at today's price. On a market
        # whose price has changed a lot (US500 was 1,400 in 2012, 6,800 now)
        # that would be 5x too big in the past, so scale it by price: in
        # effect the same yearly % of the position's value as today.
        if info.get("ref_price"):
            usd *= price / info["ref_price"]
    elif mode in (5, 6):
        usd = rate / 100 / 360 * price * usd_per_price_unit(symbol, info, price, t)
    else:
        raise SystemExit(f"{symbol}: swap_mode {mode} not supported yet")
    if stress:
        usd = usd * 2 if usd < 0 else usd * 0.5
    return usd


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------
def read_d1(symbol):
    d1 = pd.read_csv(DATA / f"{symbol}_D1.csv", parse_dates=["time"])
    return d1[d1["time"] >= DATA_START].reset_index(drop=True)


def load_market(symbol, d1, sig, info):
    """Daily signals + 4-hour candles for one market, ready for the loop.
    sig = the strategy's signals for this market, one row per row of d1."""
    h4 = pd.read_csv(DATA / f"{symbol}_H4.csv", parse_dates=["time"])
    h4 = h4[h4["time"] >= DATA_START].reset_index(drop=True)
    if d1.empty or h4.empty:
        return None

    sig = sig.reset_index(drop=True).copy()
    sig["date"] = d1["time"].dt.normalize()
    # A signal from day d's close is acted on the NEXT trading day.
    sig["act_date"] = sig["date"].shift(-1)

    # The candle that fills orders on each date: the first one at or after
    # 04:00 server time (or the first of the day if there is none: gold
    # before 2016 only has one candle per day in this data).
    h4["date"] = h4["time"].dt.normalize()
    after = h4[h4["time"].dt.hour >= EXEC_HOUR].groupby("date")["time"].first()
    first = h4.groupby("date")["time"].first()
    exec_time = after.reindex(first.index).fillna(first)

    orders = {}
    for row in sig.dropna(subset=["act_date"]).itertuples():
        if row.long_entry or row.short_entry or row.long_exit or row.short_exit:
            t = exec_time.get(row.act_date)
            if t is not None:
                orders[t] = row

    s = market_costs(symbol)
    spread = np.maximum(h4["spread"].to_numpy() * info[symbol]["point"],
                        s["min_spread"])
    bars = {t: (o, h, l, c, sp) for t, o, h, l, c, sp in zip(
        h4["time"], h4["open"], h4["high"], h4["low"], h4["close"], spread)}
    # Lot steps: a real account can't go below the broker's minimum lot and
    # step (often 0.1 for indices). A research run (LOT_STEP below 0.01)
    # ignores them on purpose.
    return dict(bars=bars, orders=orders, slippage=s["slippage"],
                commission=s["commission"],
                lot_step=float(info[symbol].get("lot_step", 0.01)),
                min_lot=float(info[symbol].get("min_lot", 0.01)),
                # MT5 numbers days 0 = Sunday ... 6 = Saturday; Python 0 = Monday.
                triple_day=(int(info[symbol].get("triple_swap_day", 3)) - 1) % 7)


# ---------------------------------------------------------------------------
# The simulation
# ---------------------------------------------------------------------------
class Account:
    def __init__(self, start_time):
        self.balance = START_BALANCE
        self.positions = {}          # symbol -> dict
        self.day_start_balance = START_BALANCE
        self.day_ref = START_BALANCE        # higher of day-start balance / equity
        self.start_time = start_time
        self.last_close_time = start_time   # for the 30-day inactivity rule
        self.trading_days = set()


def simulate(strategy, markets, info, challenge=False):
    """Run the strategy over all markets on one account.

    challenge=False: whole history, never stops.
    challenge=True : FundingPips replay; returns the list of attempts too.
    """
    stress = getattr(strategy, "SWAP_STRESS", False)
    risk_pct_normal = strategy.RISK_PER_TRADE
    # Smallest lot step. Real accounts: 0.01. A research run can set the
    # strategy's LOT_STEP smaller to see the strategy without rounding.
    lot_step = getattr(strategy, "LOT_STEP", 0.01)
    max_open_risk = strategy.MAX_OPEN_RISK

    times = sorted(set().union(*(m["bars"].keys() for m in markets.values())))
    times = [t for t in times if t >= pd.Timestamp(TEST_START)]
    last_close = {}                  # symbol -> last close price seen
    trades, attempts, equity_by_day = [], [], []
    skipped = {"open_risk_cap": 0, "daily_limit": 0, "too_small": 0}
    worst_day = 0.0

    acct = Account(times[0])
    phase, phase_start, attempt_start = 1, times[0], times[0]
    phase1_days = None
    prev_date = None
    day_worst_equity = START_BALANCE
    t_now = [times[0]]               # current time, for currency conversion

    def equity(price_fn):
        """Balance + open profit/loss (incl. swap so far and commission)."""
        total = acct.balance
        for sym, p in acct.positions.items():
            price = price_fn(sym, p)
            total += (p["dir"] * (price - p["entry"]) * p["lots"]
                      * usd_per_price_unit(sym, info[sym], price, t_now[0])
                      + p["swap"] - p["lots"] * p["commission"])
        return total

    def close_position(sym, t, price, reason):
        p = acct.positions.pop(sym)
        move = p["dir"] * (price - p["entry"])
        commission = p["lots"] * p["commission"]
        pnl = move * p["lots"] * usd_per_price_unit(sym, info[sym], price, t) + p["swap"] - commission
        before = acct.balance
        acct.balance += pnl
        acct.last_close_time = t
        trades.append(dict(
            symbol=sym, direction="BUY" if p["dir"] == 1 else "SELL",
            entry_time=p["time"], exit_time=t, entry=p["entry"], exit=price,
            stop=p["stop"], lots=p["lots"], risk_money=round(p["risk"], 2),
            swap=round(p["swap"], 2), commission=round(commission, 2),
            pnl=round(pnl, 2), r_multiple=round(pnl / p["risk"], 3),
            exit_reason=reason, days_held=(t - p["time"]).days,
            balance_before=round(before, 2), balance_after=round(acct.balance, 2),
            phase=phase if challenge else None))

    def close_all(t, reason):
        for sym in list(acct.positions):
            c = last_close[sym]
            sp = markets[sym]["bars"].get(t, (c, c, c, c, 0))[4]
            d = acct.positions[sym]["dir"]
            price = c if d == 1 else c + sp      # close at bid (buy) / ask (sell)
            close_position(sym, t, price, reason)

    def new_attempt(t, result):
        nonlocal acct, phase, phase_start, attempt_start, phase1_days
        attempts.append(dict(start=attempt_start.date(), end=t.date(), result=result,
                             phase1_days=phase1_days,
                             phase2_days=(t - phase_start).days if phase == 2 else None))
        acct = Account(t)
        phase, phase_start, attempt_start, phase1_days = 1, t, t, None

    for t in times:
        date = t.normalize()
        t_now[0] = t

        # --- a. New server day: swap for last night, then the day's levels.
        if date != prev_date:
            if prev_date is not None:
                worst_day = min(worst_day, day_worst_equity - acct.day_ref)
                equity_by_day.append((prev_date, equity(lambda s, p: last_close[s])))
                # Rollover belongs to the previous day. One day a week is
                # triple (it covers the weekend): Wednesday for FX and gold,
                # often Friday for indices. Weekend days have no candles.
                for sym, p in acct.positions.items():
                    nights = 3 if prev_date.weekday() == markets[sym]["triple_day"] else 1
                    p["swap"] += nights * p["lots"] * swap_usd_per_lot(
                        sym, info[sym], p["dir"], last_close[sym], t, stress)
            eq = equity(lambda s, p: last_close[s]) if acct.positions else acct.balance
            acct.day_start_balance = acct.balance
            acct.day_ref = max(acct.balance, eq)
            day_worst_equity = eq
            prev_date = date

            # FundingPips: 30 days without a CLOSED trade = breach.
            if challenge and (t - max(acct.last_close_time, phase_start)).days > MAX_DAYS_WITHOUT_TRADE:
                close_all(t, "inactivity")
                new_attempt(t, f"FAIL phase {phase}: 30 days no trade")
                continue

        live = [(sym, m, m["bars"][t]) for sym, m in markets.items() if t in m["bars"]]

        # --- b1. Exits from yesterday's daily signals, at this candle's open.
        # All exits first, so the money they free up counts for new entries.
        for sym, m, (o, h, l, c, sp) in live:
            sig = m["orders"].get(t)
            p = acct.positions.get(sym)
            if sig is not None and p and ((p["dir"] == 1 and sig.long_exit)
                                          or (p["dir"] == -1 and sig.short_exit)):
                slip = m["slippage"]
                price = o - slip if p["dir"] == 1 else o + sp + slip
                close_position(sym, t, price, "exit_signal")

        # --- b2. Entries, at this candle's open.
        for sym, m, (o, h, l, c, sp) in live:
            sig = m["orders"].get(t)
            if sig is None or sym in acct.positions or not (sig.long_entry or sig.short_entry):
                continue
            slip = m["slippage"]
            d = 1 if sig.long_entry else -1
            entry = o + sp + slip if d == 1 else o - slip
            dist = sig.stop_distance
            if not (dist > 0):
                continue
            # Risk formula: full risk normally, half when the account is
            # below $10,000 or below today's start.
            pct = risk_pct_normal
            # Optional: a strategy can size each trade up or down with a
            # risk_mult column (e.g. 0.5 = half risk). Missing = 1.
            mult = getattr(sig, "risk_mult", 1.0)
            if mult == mult:          # skip NaN
                pct *= mult
            if acct.balance < START_BALANCE or acct.balance < acct.day_start_balance:
                pct /= 2
            per_lot = dist * usd_per_price_unit(sym, info[sym], entry, t) + m["commission"]
            step = lot_step if lot_step < 0.01 else max(lot_step, m["lot_step"])
            smallest = step if lot_step < 0.01 else max(step, m["min_lot"])
            lots = math.floor(acct.balance * pct / per_lot / step + 1e-9) * step
            lots = round(min(lots, MAX_LOTS), 6)
            risk = lots * per_lot
            open_risk = sum(q["risk"] for q in acct.positions.values())
            eq_now = equity(lambda s, q: last_close.get(s, q["entry"]))
            if lots < smallest - 1e-9:
                skipped["too_small"] += 1
            elif open_risk + risk > max_open_risk * acct.balance + 1e-9:
                skipped["open_risk_cap"] += 1
            elif eq_now - open_risk - risk <= acct.day_ref - DAILY_LOSS_LIMIT:
                skipped["daily_limit"] += 1
            elif challenge and eq_now - open_risk - risk <= MAX_LOSS_FLOOR:
                skipped["daily_limit"] += 1
            else:
                acct.positions[sym] = dict(dir=d, entry=entry, stop=entry - d * dist,
                                           lots=lots, risk=risk, swap=0.0, time=t,
                                           commission=m["commission"])
                acct.trading_days.add(date)

        # --- c. Stop loss, checked on this candle. A gap past the stop
        # fills at the open (worse than the stop).
        for sym, m, (o, h, l, c, sp) in live:
            p = acct.positions.get(sym)
            slip = m["slippage"]
            if p:
                if p["dir"] == 1 and l <= p["stop"]:
                    close_position(sym, t, min(p["stop"], o) - slip, "stop")
                elif p["dir"] == -1 and h + sp >= p["stop"]:
                    close_position(sym, t, max(p["stop"], o + sp) + slip, "stop")
            last_close[sym] = c

        # --- d. Equity at the worst price of this candle (for the limits).
        def worst_price(s, p):
            bar = markets[s]["bars"].get(t)
            if bar is None:
                return last_close[s]
            return bar[2] if p["dir"] == 1 else bar[1] + bar[4]
        eq_worst = equity(worst_price)
        day_worst_equity = min(day_worst_equity, eq_worst)

        if challenge:
            breach = None
            if eq_worst <= acct.day_ref - DAILY_LOSS_LIMIT:
                breach = "daily loss limit"
            elif eq_worst <= MAX_LOSS_FLOOR:
                breach = "max loss"
            if breach:
                close_all(t, breach)
                new_attempt(t, f"FAIL phase {phase}: {breach}")
                continue
            target = START_BALANCE * (1 + PHASE_TARGETS[phase])
            eq_close = equity(lambda s, p: last_close[s])
            if eq_close >= target and len(acct.trading_days) >= MIN_TRADING_DAYS:
                close_all(t, "target")
                if acct.balance >= target:
                    if phase == 1:
                        phase1_days = (t - phase_start).days
                        acct = Account(t)
                        phase, phase_start = 2, t
                    else:
                        new_attempt(t, "PASSED both phases")

    close_all(times[-1], "end_of_data")
    if challenge:
        attempts.append(dict(start=attempt_start.date(), end=None,
                             result=f"still running (phase {phase}, balance ${acct.balance:,.0f})",
                             phase1_days=phase1_days, phase2_days=None))
    log = pd.DataFrame(trades)
    log.attrs["skipped"] = skipped
    log.attrs["worst_day"] = worst_day
    log.attrs["equity"] = pd.DataFrame(equity_by_day, columns=["date", "equity"])
    return log, pd.DataFrame(attempts)


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------
def pf(pnl):
    won, lost = pnl[pnl > 0].sum(), -pnl[pnl <= 0].sum()
    return round(won / lost, 2) if lost else float("inf")


def summary(log, label):
    if log.empty:
        print("No trades.")
        return {"trades": 0}
    entry_year = pd.to_datetime(log["entry_time"]).dt.year
    months = (pd.to_datetime(log["exit_time"]).max() - pd.to_datetime(log["entry_time"]).min()).days / 30.4
    end = START_BALANCE + log["pnl"].sum()

    # Drawdown from the daily equity curve (closing levels).
    curve = full_attrs["equity"]["equity"]
    dd_usd = float((curve.cummax() - curve).max())
    dd_pct = float(((curve.cummax() - curve) / curve.cummax()).max() * 100)

    losing, longest = 0, 0
    for p in log["pnl"]:
        losing = losing + 1 if p <= 0 else 0
        longest = max(longest, losing)

    exits = pd.to_datetime(log["exit_time"]).sort_values()
    gaps = exits.diff().dt.days
    gap_recent = exits[exits >= "2022-01-01"].diff().dt.days
    gross = log["pnl"] - log["swap"] + log["commission"]       # before swap + commission

    by_sym = log.groupby("symbol")["pnl"].agg(["count", "sum"])
    by_sym["pf"] = log.groupby("symbol")["pnl"].apply(pf)
    by_sym["avg_r"] = log.groupby("symbol")["r_multiple"].mean().round(2)
    total_profit = by_sym["sum"].clip(lower=0).sum()
    by_sym["share_of_profit_pct"] = (by_sym["sum"].clip(lower=0) / total_profit * 100).round(0) if total_profit else 0

    print(f"\n=== {label}: whole history from {TEST_START[:4]} (one account) ===")
    print(f"Trades:             {len(log)}  (~{len(log) / max(months, 1):.1f} per month), "
          f"average hold {log['days_held'].mean():.0f} days")
    print(f"Win rate:           {(log['pnl'] > 0).mean() * 100:.1f}%")
    print(f"Average R:          {log['r_multiple'].mean():+.3f}")
    print(f"Profit factor:      {pf(log['pnl'])}  (before swap + commission: {pf(gross)})")
    print(f"Return:             {(end / START_BALANCE - 1) * 100:+.1f}%  (${end:,.0f})")
    print(f"Max drawdown:       ${dd_usd:,.0f}  ({dd_pct:.1f}%)")
    print(f"Worst day (equity): ${full_attrs['worst_day']:,.0f}")
    print(f"Longest losing run: {longest} trades")
    print(f"Swap total:         ${log['swap'].sum():,.0f}   commission total: ${log['commission'].sum():,.0f}")
    print(f"Longest gap between closed trades: {gaps.max():.0f} days "
          f"(since 2022: {gap_recent.max():.0f} days)")
    for a, b in [(2003, 2011), (2012, 2021), (2022, 2024), (2025, 2026)]:
        part = log[(entry_year >= a) & (entry_year <= b)]
        print(f"Profit factor {a}-{b}: {pf(part['pnl'])}  ({len(part)} trades, "
              f"avg R {part['r_multiple'].mean():+.2f})")
    print("By market:")
    print(by_sym.round(2).to_string())
    print("Skipped trades:", full_attrs["skipped"])

    early = log[(entry_year >= 2022) & (entry_year <= 2024)]["pnl"]
    late = log[entry_year >= 2025]["pnl"]
    return {
        "data_from": str(pd.to_datetime(log["entry_time"]).min().date()),
        "data_to": str(pd.to_datetime(log["exit_time"]).max().date()),
        "trades": len(log),
        "trades_per_month": round(len(log) / max(months, 1), 1),
        "win_rate_pct": round((log["pnl"] > 0).mean() * 100, 1),
        "avg_r": round(log["r_multiple"].mean(), 2),
        "profit_factor": pf(log["pnl"]),
        "return_pct": round((end / START_BALANCE - 1) * 100, 1),
        "max_dd_usd": round(dd_usd),
        "max_dd_pct": round(dd_pct, 1),
        "worst_day_usd": round(full_attrs["worst_day"]),
        "longest_losing_run": longest,
        "end_of_data_exits": int((log["exit_reason"] == "end_of_data").sum()),
        "skipped_trades": int(sum(full_attrs["skipped"].values())),
        "pf_2022_2024": pf(early),
        "pf_2025_2026": pf(late),
        "by_hour": {},
    }, by_sym


full_attrs = {}


def challenge_report(attempts, since="2022-01-01"):
    print("\n=== FundingPips 2 Step $10K challenge replay ===")
    done = attempts[attempts["end"].notna()]
    passed = done["result"].str.startswith("PASSED")
    print(f"Since {TEST_START[:4]}: {len(done)} finished, {passed.sum()} passed")
    recent = attempts[pd.to_datetime(attempts["start"]) >= since]
    for r in recent.itertuples():
        print(f"  {r.start} -> {r.end}: {r.result}")
    reasons = done.loc[~passed, "result"].value_counts()
    if len(reasons):
        print("Fail reasons:", ", ".join(f"{k} x{v}" for k, v in reasons.items()))


def save_outputs(log, by_sym, label, name):
    out = RESULTS / name
    out.mkdir(parents=True, exist_ok=True)
    log.to_csv(out / f"{label}_PORTFOLIO_trades.csv", index=False)
    by_sym.to_csv(out / f"{label}_PORTFOLIO_by_market.csv")
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        eq = full_attrs["equity"]
        fig, ax = plt.subplots(figsize=(11, 4))
        ax.plot(eq["date"], eq["equity"])
        ax.axhline(START_BALANCE, color="grey", lw=0.8)
        ax.set_title(f"{label}: account equity (whole history)")
        fig.tight_layout()
        fig.savefig(out / f"{label}_PORTFOLIO_equity.png", dpi=90)
        plt.close(fig)
    except ImportError:
        pass
    print(f"Saved results/{name}/{label}_PORTFOLIO_trades.csv")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def run_variant(label, name, strategy, info):
    print("\n" + "#" * 70 + f"\nStrategy: {label}   Markets: {', '.join(strategy.MARKETS)}")
    d1s = {}
    for sym in strategy.MARKETS:
        if not (DATA / f"{sym}_D1.csv").exists() or sym not in info:
            print(f"  {sym}: no data, skipped (run download_daily_data.py)")
            continue
        d1s[sym] = read_d1(sym)
    load_usd_rates({info[s]["profit_currency"] for s in d1s})
    for s, d in d1s.items():                 # latest price, for swap scaling
        info[s]["ref_price"] = float(d["close"].iloc[-1])
    # A strategy either looks at each market on its own (daily_signals) or
    # at all markets together, e.g. to rank them (signals_all).
    if hasattr(strategy, "signals_all"):
        sigs = strategy.signals_all({s: d.copy() for s, d in d1s.items()})
    else:
        sigs = {s: strategy.daily_signals(d.copy()) for s, d in d1s.items()}
    markets = {}
    for sym, d1 in d1s.items():
        m = load_market(sym, d1, sigs[sym], info)
        if m:
            markets[sym] = m
    log, _ = simulate(strategy, markets, info, challenge=False)
    full_attrs.clear()
    full_attrs.update(log.attrs)
    stats, by_sym = summary(log, label)
    _, attempts = simulate(strategy, markets, info, challenge=True)
    challenge_report(attempts)
    save_outputs(log, by_sym, label, name)
    report.update_summary(label, "PORTFOLIO", strategy, stats, attempts)


def main():
    if len(sys.argv) < 2:
        print("Usage: python portfolio_backtest.py TrendFollowingStrat")
        return
    name = sys.argv[1].removesuffix(".py")
    strategy = importlib.import_module(f"strategies.{name}")
    info = load_symbol_info()

    variants = getattr(strategy, "VARIANTS", None) or [{}]
    defaults = {k: getattr(strategy, k) for v in variants for k in v if not k.startswith("_")}
    for settings in variants:
        for key, value in {**defaults, **settings}.items():
            if not key.startswith("_"):
                setattr(strategy, key, value)
        tag = settings.get("_name") or "_".join(f"{k}{v}" for k, v in settings.items())
        run_variant(name + ("__" + tag if tag else ""), name, strategy, info)
    for key, value in defaults.items():
        setattr(strategy, key, value)


if __name__ == "__main__":
    main()
