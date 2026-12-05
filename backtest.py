"""
backtest.py - run the London breakout on past data and check it against the
FundingPips 2 Step Standard $10K rules.

Run it from C:\\trading-bot with the venv active:
    python backtest.py                 (uses data/EURUSD_M15.csv)
    python backtest.py XAUUSD          (uses data/XAUUSD_M15.csv)

What it does, step by step:
  1. Loads the candles and asks strategy.py for every trade it would take.
  2. Turns each trade into money: lot size from 0.5% risk, minus commission.
  3. Plays the whole history as one long account (equity curve + stats).
  4. Replays the history as a series of challenge attempts: phase 1 (+8%),
     then phase 2 (+5%), with the daily loss and max loss rules. Each time
     an attempt passes or fails, a fresh one starts the next day.
  5. Prints a summary and saves results/trades_<SYMBOL>.csv and, if
     matplotlib is installed, results/equity_<SYMBOL>.png.
"""

import math
import sys
from pathlib import Path

import pandas as pd

import strategy

# ---------------------------------------------------------------------------
# Account and prop firm settings (FundingPips 2 Step Standard, $10K)
# ---------------------------------------------------------------------------
START_BALANCE = 10_000
RISK_PER_TRADE = 0.005          # 0.5% of current balance per trade
COMMISSION_PER_LOT = 5.0        # USD, round turn (open + close)
MAX_LOTS = 20                   # FundingPips max lots per ticket
LEVERAGE = 100                  # FX on the evaluation

DAILY_LOSS_LIMIT = 0.05 * START_BALANCE   # $500 below the day-start level
MAX_LOSS_FLOOR = 0.90 * START_BALANCE     # equity must never touch $9,000
PHASE_TARGETS = {1: 0.08, 2: 0.05}        # +8% then +5%
MIN_TRADING_DAYS = 3                      # per phase
MAX_DAYS_WITHOUT_TRADE = 30               # inactivity breach


def lot_size(balance, risk_price, contract_size, price):
    """How many lots so that hitting the stop loses about RISK_PER_TRADE.

    Money lost at the stop = lots x contract_size x stop distance.
    EURUSD example: $50 risk, 20 pip stop (0.0020):
        50 / (100,000 x 0.0020) = 0.25 lots
    Rounded DOWN to 0.01 so we never risk more than planned.
    Also capped by the 20 lot limit and by margin (1:100 leverage).
    """
    risk_money = balance * RISK_PER_TRADE
    lots = risk_money / (contract_size * risk_price)
    max_by_margin = balance * LEVERAGE / (contract_size * price)
    lots = min(lots, MAX_LOTS, max_by_margin)
    return math.floor(lots * 100) / 100


def trade_money(trade, balance):
    """Profit/loss in USD for one trade at the given balance.

    Returns (lots, net_pnl, worst_pnl). worst_pnl is the lowest the open
    trade's profit went (including commission), which is what the
    daily loss and max loss rules look at, because they use EQUITY.
    """
    sign = 1 if trade["direction"] == "BUY" else -1
    lots = lot_size(balance, trade["risk_price"], trade["contract_size"], trade["entry"])
    if lots < 0.01:
        return 0.0, 0.0, 0.0
    units = lots * trade["contract_size"]
    commission = lots * COMMISSION_PER_LOT
    pnl = sign * (trade["exit"] - trade["entry"]) * units - commission
    worst = sign * (trade["worst_price"] - trade["entry"]) * units - commission
    return lots, pnl, min(worst, pnl)


# ---------------------------------------------------------------------------
# Part 1: one long account over the whole history
# ---------------------------------------------------------------------------
def run_account(trades):
    """Compound the trades on one account. No rules stop it here; this just
    shows how the strategy behaves over time."""
    balance = START_BALANCE
    rows = []
    for t in trades:
        lots, pnl, worst = trade_money(t, balance)
        r_multiple = pnl / (balance * RISK_PER_TRADE) if lots else 0.0
        rows.append({**t, "lots": lots, "pnl": round(pnl, 2),
                     "worst_open_pnl": round(worst, 2),
                     "r_multiple": round(r_multiple, 2),
                     "balance_before": round(balance, 2)})
        balance += pnl
        rows[-1]["balance_after"] = round(balance, 2)
    log = pd.DataFrame(rows)
    price_cols = ["entry", "exit", "worst_price", "stop", "target", "box_size", "risk_price"]
    if not log.empty:
        log[price_cols] = log[price_cols].round(5)
    return log


def summary(log):
    """Print the headline numbers for the whole-history run."""
    if log.empty:
        print("No trades found. Check the data file and the settings.")
        return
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

    print("\n=== Whole history (one account, 0.5% risk, compounding) ===")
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
    print("Exit reasons:       " + ", ".join(
        f"{k} {v}" for k, v in log["exit_reason"].value_counts().items()))


# ---------------------------------------------------------------------------
# Part 2: replay history as FundingPips challenge attempts
# ---------------------------------------------------------------------------
def run_challenges(trades):
    """Start a $10K phase 1 on the first day. Pass it -> start phase 2 the
    next trade. Pass phase 2 -> 'funded', count it and start a new attempt.
    Breach a rule -> count a fail and start a new attempt.

    Rules checked on every trade (we hold at most one trade per day and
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

        day_start_balance = attempt["balance"]
        lots, pnl, worst = trade_money(t, attempt["balance"])
        worst_equity = attempt["balance"] + worst
        attempt["balance"] += pnl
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
def save_outputs(log, symbol):
    out = Path("results")
    out.mkdir(exist_ok=True)
    csv_path = out / f"trades_{symbol}.csv"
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
    ax.set_title(f"London breakout {symbol}: balance after each trade (0.5% risk)")
    ax.set_ylabel("Balance (USD)")
    ax.legend(loc="upper left")
    ax.grid(alpha=0.3)
    fig.tight_layout()
    png_path = out / f"equity_{symbol}.png"
    fig.savefig(png_path, dpi=120)
    print(f"Saved {png_path}")


def main():
    symbol = sys.argv[1].upper() if len(sys.argv) > 1 else "EURUSD"
    csv_path = Path("data") / f"{symbol}_M15.csv"
    if not csv_path.exists():
        print(f"Can't find {csv_path}. Run this from C:\\trading-bot and check the file name.")
        return
    print(f"Loading {csv_path} ...")
    candles = strategy.load_candles(csv_path)
    print(f"{len(candles):,} candles from {candles['time'].iloc[0]} to {candles['time'].iloc[-1]} (server time)")

    trades = strategy.find_trades(candles, symbol)
    log = run_account(trades)
    summary(log)
    challenge_report(run_challenges(trades))
    if not log.empty:
        save_outputs(log, symbol)


if __name__ == "__main__":
    main()
