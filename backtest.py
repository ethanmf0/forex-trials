"""
backtest.py - test ANY strategy file on past data and check it against the
FundingPips 2 Step Standard $10K rules.

Run it from C:\\trading-bot with the venv active:
    python backtest.py                              every strategy, every symbol
    python backtest.py LondonBreakoutStrat          one strategy, every symbol
    python backtest.py LondonBreakoutStrat EURUSD   one strategy, one symbol
Strategy files live in the strategies/ folder. The name is the file name
without .py. Symbols come from SYMBOLS in shared.py (data/SYMBOL_M15.csv).

What it does, step by step:
  1. Loads the candles and asks the strategy file for every trade it would take.
  2. Turns each trade into money: lot size from 0.5% risk, minus commission.
  3. Plays the whole history as one long account (equity curve + stats).
  4. Replays the history as a series of challenge attempts: phase 1 (+8%),
     then phase 2 (+5%), with the daily loss and max loss rules. Each time
     an attempt passes or fails, a fresh one starts the next day.
  5. Prints a summary and saves results/<Strategy>/<name>_<SYMBOL>_trades.csv
     and, if matplotlib is installed, results/<Strategy>/<name>_<SYMBOL>_equity.png.
  6. Updates the overview of every strategy in results/strategy_summary.xlsx
     (see report.py).
"""

import importlib
import math
import sys
from pathlib import Path

import pandas as pd

import report
import shared

# ---------------------------------------------------------------------------
# Account and prop firm settings (FundingPips 2 Step Standard, $10K)
# ---------------------------------------------------------------------------
START_BALANCE = 10_000
RISK_PER_TRADE = 0.005          # 0.5% of current balance per trade, normally
REDUCED_RISK = 0.0025           # 0.25% when the account or the day is down
COMMISSION_PER_LOT = 5.0        # USD, round turn (open + close)
MAX_LOTS = 20                   # FundingPips max lots per ticket
LEVERAGE = 100                  # FX on the evaluation

DAILY_LOSS_LIMIT = 0.05 * START_BALANCE   # $500 below the day-start level
MAX_LOSS_FLOOR = 0.90 * START_BALANCE     # equity must never touch $9,000
PHASE_TARGETS = {1: 0.08, 2: 0.05}        # +8% then +5%
MIN_TRADING_DAYS = 3                      # per phase
MAX_DAYS_WITHOUT_TRADE = 30               # inactivity breach


def risk_percent(balance, day_start_balance):
    """The risk formula: how much of the balance to risk on the next trade.

        0.25%  if the balance is below the $10,000 start
               or below where it started today (already down on the day)
        0.50%  otherwise

    Risking less when things are going badly slows losses down and keeps
    us further from the prop firm limits.
    """
    if balance < START_BALANCE or balance < day_start_balance:
        return REDUCED_RISK
    return RISK_PER_TRADE


def lot_size(risk_money, risk_price, contract_size, price, balance):
    """How many lots so that hitting the stop loses about risk_money.

    Money lost at the stop = lots x contract_size x stop distance, so:
        lots = risk_money / (contract_size x stop distance)
    EURUSD example: $50 risk, 20 pip stop (0.0020):
        50 / (100,000 x 0.0020) = 0.25 lots
    Rounded DOWN to 0.01 so we never risk more than planned.
    Also capped by the 20 lot limit and by margin (1:100 leverage).
    """
    lots = risk_money / (contract_size * risk_price)
    max_by_margin = balance * LEVERAGE / (contract_size * price)
    lots = min(lots, MAX_LOTS, max_by_margin)
    return math.floor(lots * 100) / 100


def trade_money(trade, balance, day_start_balance, use_floor=True):
    """Profit/loss in USD for one trade, using the risk formula.

    Returns None if the trade is SKIPPED, otherwise a dict with lots, pnl,
    worst (the lowest the open trade's profit went, including commission,
    which is what the daily loss and max loss rules look at) and risk_money.

    A trade is skipped if losing it in full (stop hit + commission) could
    break the $500 daily loss limit or (if use_floor) the $9,000 max loss
    line. The whole-history view turns the $9,000 check off, otherwise it
    would stop trading for good once the account got near $9,000.
    """
    sign = 1 if trade["direction"] == "BUY" else -1
    risk_money = balance * risk_percent(balance, day_start_balance)
    lots = lot_size(risk_money, trade["risk_price"], trade["contract_size"],
                    trade["entry"], balance)
    if lots < 0.01:
        return None
    units = lots * trade["contract_size"]
    commission = lots * COMMISSION_PER_LOT

    full_loss = trade["risk_price"] * units + commission
    if (balance - full_loss <= day_start_balance - DAILY_LOSS_LIMIT
            or (use_floor and balance - full_loss <= MAX_LOSS_FLOOR)):
        return None

    pnl = sign * (trade["exit"] - trade["entry"]) * units - commission
    worst = sign * (trade["worst_price"] - trade["entry"]) * units - commission
    return dict(lots=lots, pnl=pnl, worst=min(worst, pnl), risk_money=risk_money)


# ---------------------------------------------------------------------------
# Part 1: one long account over the whole history
# ---------------------------------------------------------------------------
def run_account(trades):
    """Compound the trades on one account. No rules stop it here; this just
    shows how the strategy behaves over time."""
    balance = START_BALANCE
    day, day_start_balance = None, balance
    rows = []
    skipped = 0
    for t in trades:
        if t["server_date"] != day:            # new server day
            day, day_start_balance = t["server_date"], balance
        m = trade_money(t, balance, day_start_balance, use_floor=False)
        if m is None:
            skipped += 1
            continue
        rows.append({**t, "lots": m["lots"], "pnl": round(m["pnl"], 2),
                     "worst_open_pnl": round(m["worst"], 2),
                     "risk_money": round(m["risk_money"], 2),
                     "r_multiple": round(m["pnl"] / m["risk_money"], 2),
                     "balance_before": round(balance, 2)})
        balance += m["pnl"]
        rows[-1]["balance_after"] = round(balance, 2)
    log = pd.DataFrame(rows)
    log.attrs["skipped"] = skipped
    price_cols = [c for c in ["entry", "exit", "worst_price", "stop", "target", "risk_price"] if c in log]
    if not log.empty:
        log[price_cols] = log[price_cols].round(5)
    return log


def summary(log):
    """Print the headline numbers for the whole-history run.
    Also returns them as a dict so report.py can put them in the Excel sheet."""
    if log.empty:
        print("No trades found. Check the data file and the settings.")
        return {"trades": 0}
    wins = log[log["pnl"] > 0]
    losses = log[log["pnl"] <= 0]
    gross_win = wins["pnl"].sum()
    gross_loss = -losses["pnl"].sum()
    profit_factor = gross_win / gross_loss if gross_loss else float("inf")

    # Max drawdown: biggest fall from a previous high, using closed balance
    # and the worst point inside each trade (equity).
    peak = log["balance_before"].cummax()
    low_point = log["balance_before"] + log["worst_open_pnl"]
    drawdown = (peak - low_point).max()
    dd_pct = (drawdown / peak[(peak - low_point).idxmax()]) * 100

    daily = log.groupby("server_date")["pnl"].sum()
    months = (pd.to_datetime(log["exit_time"]).max()
              - pd.to_datetime(log["entry_time"]).min()).days / 30.4
    end = log["balance_after"].iloc[-1]

    # Longest run of losing trades in a row
    streak = longest = 0
    for p in log["pnl"]:
        streak = streak + 1 if p <= 0 else 0
        longest = max(longest, streak)

    print("\n=== Whole history (one account, risk formula, compounding) ===")
    print(f"Period:             {log['uk_date'].iloc[0]} to {log['uk_date'].iloc[-1]}")
    print(f"Trades:             {len(log)}  (~{len(log) / max(months, 1):.1f} per month)")
    print(f"Win rate:           {len(wins) / len(log) * 100:.1f}%")
    print(f"Average R:          {log['r_multiple'].mean():+.2f}  (+1R = won what you risked)")
    print(f"Profit factor:      {profit_factor:.2f}  (above 1.0 = made money)")
    print(f"Return:             {(end / START_BALANCE - 1) * 100:+.1f}%  "
          f"(${START_BALANCE:,.0f} -> ${end:,.0f})")
    print(f"Max drawdown:       ${drawdown:,.0f}  ({dd_pct:.1f}%)")
    print(f"Worst day:          ${daily.min():,.0f}  on {daily.idxmin()}")
    print(f"Longest losing run: {longest} trades")
    exits = log["exit_reason"].value_counts()
    print("Exit reasons:       " + ", ".join(f"{k} {v}" for k, v in exits.items()))
    if log.attrs.get("skipped"):
        print(f"Skipped trades:     {log.attrs['skipped']} (full loss could have broken a limit)")

    # Did it work in BOTH halves of the data? Settings that only work in
    # the period they were chosen on are curve fitted.
    year = pd.to_datetime(log["entry_time"]).dt.year
    early, late = log[year <= 2024], log[year >= 2025]
    pf_early, pf_late = _profit_factor(early), _profit_factor(late)
    print(f"Profit factor 2022-2024: {pf_early:.2f}   2025-2026: {pf_late:.2f}")

    # Which UK hours make or lose money? (average R per trade by entry hour)
    hour = pd.to_datetime(log["entry_time"]).dt.hour
    by_hour = log.groupby(hour)["r_multiple"].agg(["count", "mean"]).round(2)

    return {
        "data_from": str(log["uk_date"].iloc[0]),
        "data_to": str(log["uk_date"].iloc[-1]),
        "trades": len(log),
        "trades_per_month": round(len(log) / max(months, 1), 1),
        "win_rate_pct": round(len(wins) / len(log) * 100, 1),
        "avg_r": round(log["r_multiple"].mean(), 2),
        "profit_factor": round(profit_factor, 2),
        "return_pct": round((end / START_BALANCE - 1) * 100, 1),
        "max_dd_usd": round(drawdown),
        "max_dd_pct": round(dd_pct, 1),
        "worst_day_usd": round(daily.min()),
        "longest_losing_run": longest,
        "end_of_data_exits": int(exits.get("end_of_data", 0)),
        "skipped_trades": int(log.attrs.get("skipped", 0)),
        "pf_2022_2024": round(pf_early, 2),
        "pf_2025_2026": round(pf_late, 2),
        "by_hour": {int(h): (int(r["count"]), float(r["mean"])) for h, r in by_hour.iterrows()},
    }


def _profit_factor(log):
    """Money won / money lost. Above 1.0 = made money."""
    won = log.loc[log["pnl"] > 0, "pnl"].sum()
    lost = -log.loc[log["pnl"] <= 0, "pnl"].sum()
    return won / lost if lost else (float("inf") if won else 0.0)


# ---------------------------------------------------------------------------
# Part 2: replay history as FundingPips challenge attempts
# ---------------------------------------------------------------------------
def run_challenges(trades):
    """Start a $10K phase 1 on the first day. Pass it -> start phase 2 the
    next trade. Pass phase 2 -> 'funded', count it and start a new attempt.
    Breach a rule -> count a fail and start a new attempt.

    Rules checked on every trade (strategies hold one trade at a time and
    never overnight, so the day starts flat and equity = balance at midnight):
      - Daily loss: equity must stay above (day-start balance - $500).
      - Max loss:   equity must stay above $9,000.
      - Target hit (closed balance) AND at least 3 trading days -> pass.
      - 30+ days without a closed trade -> breach.
    """
    attempts = []
    attempt = None

    def new_phase(phase, start_date, attempt_start):
        return dict(phase=phase, balance=START_BALANCE, days=set(),
                    start=start_date, attempt_start=attempt_start,
                    last_trade=start_date)

    for t in trades:
        day = pd.Timestamp(t["server_date"])
        if attempt is None:
            attempt = new_phase(1, day, day)
            phase1_days = None

        # Inactivity check
        if (day - attempt["last_trade"]).days > MAX_DAYS_WITHOUT_TRADE:
            attempts.append(dict(start=attempt["attempt_start"].date(), end=day.date(),
                                 result=f"FAIL phase {attempt['phase']}: 30 days no trade",
                                 phase1_days=phase1_days, phase2_days=None))
            attempt = new_phase(1, day, day)
            phase1_days = None

        # Daily loss is measured from the balance at the START of the server
        # day, so a strategy with several trades a day adds up its losses.
        if attempt.get("day") != day:
            attempt["day"] = day
            attempt["day_start_balance"] = attempt["balance"]
        day_start_balance = attempt["day_start_balance"]
        m = trade_money(t, attempt["balance"], day_start_balance)
        if m is None:                       # risk rule says skip this trade
            continue
        worst_equity = attempt["balance"] + m["worst"]
        attempt["balance"] += m["pnl"]
        attempt["days"].add(day)
        attempt["last_trade"] = day

        breach = None
        if worst_equity <= day_start_balance - DAILY_LOSS_LIMIT:
            breach = "daily loss"
        elif worst_equity <= MAX_LOSS_FLOOR:
            breach = "max loss"
        if breach:
            attempts.append(dict(start=attempt["attempt_start"].date(), end=day.date(),
                                 result=f"FAIL phase {attempt['phase']}: {breach}",
                                 phase1_days=phase1_days, phase2_days=None))
            attempt = None
            continue

        target = START_BALANCE * (1 + PHASE_TARGETS[attempt["phase"]])
        if attempt["balance"] >= target and len(attempt["days"]) >= MIN_TRADING_DAYS:
            took = (day - attempt["start"]).days + 1
            if attempt["phase"] == 1:
                phase1_days = took
                attempt = new_phase(2, day + pd.Timedelta(days=1), attempt["attempt_start"])
            else:
                attempts.append(dict(start=attempt["attempt_start"].date(), end=day.date(),
                                     result="PASSED both phases",
                                     phase1_days=phase1_days, phase2_days=took))
                attempt = None

    if attempt is not None:
        attempts.append(dict(start=attempt["attempt_start"].date(), end=None,
                             result=f"still running (phase {attempt['phase']}, "
                                    f"balance ${attempt['balance']:,.0f})",
                             phase1_days=phase1_days, phase2_days=None))
    return pd.DataFrame(attempts)


def challenge_report(attempts):
    print("\n=== FundingPips 2 Step $10K challenge replay ===")
    if attempts.empty:
        print("No attempts (no trades).")
        return
    for _, a in attempts.iterrows():
        extra = ""
        if pd.notna(a["phase1_days"]):
            extra += f"  phase 1 in {int(a['phase1_days'])} days"
        if pd.notna(a["phase2_days"]):
            extra += f", phase 2 in {int(a['phase2_days'])} days"
        print(f"{a['start']} -> {a['end'] or 'now'}: {a['result']}{extra}")
    finished = attempts[attempts["end"].notna()]
    passed = finished["result"].str.startswith("PASSED").sum()
    print(f"Finished attempts: {len(finished)}, passed: {passed}, failed: {len(finished) - passed}")


# ---------------------------------------------------------------------------
# Part 3: save files
# ---------------------------------------------------------------------------
def save_outputs(log, name, symbol):
    """Save the trades CSV and equity chart into results/<Strategy>/.
    Every version of a strategy (e.g. MeanReversionStrat__LOOKBACK20_...)
    goes into that strategy's folder (results/MeanReversionStrat/).
    The Excel summary stays in results/ itself."""
    out = Path("results") / name.split("__")[0]
    out.mkdir(parents=True, exist_ok=True)
    csv_path = out / f"{name}_{symbol}_trades.csv"
    log.to_csv(csv_path, index=False)
    print(f"\nSaved {csv_path}")

    try:
        import matplotlib
        matplotlib.use("Agg")            # draw to a file, no window needed
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib not installed, so no chart. To get one run:  pip install matplotlib")
        return

    fig, ax = plt.subplots(figsize=(10, 5))
    ax.plot(pd.to_datetime(log["exit_time"]), log["balance_after"], color="#2a6fdb")
    ax.axhline(START_BALANCE, color="grey", linewidth=0.8)
    ax.axhline(MAX_LOSS_FLOOR, color="#c0392b", linestyle="--", linewidth=0.8,
               label="$9,000 max loss line")
    ax.set_title(f"{name} {symbol}: balance after each trade (0.5% risk)")
    ax.set_ylabel("Balance (USD)")
    ax.legend(loc="upper left")
    ax.grid(alpha=0.3)
    fig.tight_layout()
    png_path = out / f"{name}_{symbol}_equity.png"
    fig.savefig(png_path, dpi=120)
    print(f"Saved {png_path}")


def main():
    # Which strategies? "all" (or nothing) = every file in strategies/.
    name = sys.argv[1].removesuffix(".py") if len(sys.argv) > 1 else "all"
    symbols = [sys.argv[2].upper()] if len(sys.argv) > 2 else list(shared.SYMBOLS)
    if name.lower() == "all":
        names = sorted(p.stem for p in Path("strategies").glob("*.py")
                       if not p.stem.startswith("_"))
    else:
        names = [name]

    for name in names:
        for symbol in symbols:
            run_one(name, symbol)


def run_one(name, symbol):
    """Backtest one strategy on one symbol. If the strategy file has a
    VARIANTS list, each variant (a set of settings) is run separately."""
    # Load the strategy file by name, e.g. "LondonBreakoutStrat" ->
    # strategies/LondonBreakoutStrat.py
    try:
        strategy = importlib.import_module(f"strategies.{name}")
    except ModuleNotFoundError as e:
        print(f"Can't load strategies/{name}.py ({e}).")
        return
    if symbol not in getattr(strategy, "TEST_SYMBOLS", shared.SYMBOLS):
        return                       # this strategy isn't meant for this symbol
    if symbol not in shared.SYMBOLS:
        print(f"{symbol} isn't set up yet. Add it to SYMBOLS in shared.py.")
        return

    csv_path = Path("data") / f"{symbol}_M15.csv"
    if not csv_path.exists():
        print(f"Can't find {csv_path}. Run this from C:\\trading-bot and check the file name.")
        return
    candles = shared.load_candles(csv_path)

    variants = getattr(strategy, "VARIANTS", None) or [{}]
    defaults = {k: getattr(strategy, k) for v in variants for k in v}
    for settings in variants:
        # Put this variant's settings into the strategy, run it, then put
        # the defaults back so the next variant starts clean.
        for key, value in {**defaults, **settings}.items():
            setattr(strategy, key, value)
        label = name + ("__" + "_".join(f"{k}{v}" for k, v in settings.items()) if settings else "")
        run_variant(label, symbol, strategy, candles)
    for key, value in defaults.items():
        setattr(strategy, key, value)


def run_variant(label, symbol, strategy, candles):
    print("\n" + "#" * 70)
    print(f"Strategy: {label}   Symbol: {symbol}")
    print(f"{len(candles):,} candles from {candles['time'].iloc[0]} to {candles['time'].iloc[-1]} (server time)")
    try:
        trades = strategy.find_trades(candles, symbol)
    except KeyError:
        # e.g. the strategy has no settings for this symbol yet
        print(f"No settings for {symbol}, skipped.")
        return
    log = run_account(trades)
    stats = summary(log)
    attempts = run_challenges(trades)
    challenge_report(attempts)
    if not log.empty:
        save_outputs(log, label, symbol)
    report.update_summary(label, symbol, strategy, stats, attempts)


if __name__ == "__main__":
    main()
