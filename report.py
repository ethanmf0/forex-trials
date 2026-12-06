"""
report.py - keeps an Excel overview of EVERY strategy you have tested.

backtest.py calls update_summary() after each run. It:
  1. Adds one row for the run to results/run_history.csv (this CSV is the
     master copy; every run is kept, so you can see how a change you made
     to a strategy changed the results).
  2. Rebuilds results/strategy_summary.xlsx from that CSV, with 4 sheets:
       Overview     - the LATEST run of each strategy + symbol, best first
       Run history  - every run ever, newest first
       By hour      - average R per UK entry hour, latest run of each
       How to read  - what each column means
  3. Writes an "Issues" column for each run, flagging problems in plain
     English (losing money, drawdown too close to the prop firm limits, too
     few trades to trust, challenge breaches...).

Needs the openpyxl package to write Excel files:   pip install openpyxl
If Excel has the file open, Windows locks it: close it and re-run. The CSV
is still updated, so nothing is lost.
"""

from datetime import datetime
from pathlib import Path

import pandas as pd

RESULTS = Path("results")
HISTORY_CSV = RESULTS / "run_history.csv"
SUMMARY_XLSX = RESULTS / "strategy_summary.xlsx"
BY_HOUR_CSV = RESULTS / "by_hour.csv"

# Column names as they appear in Excel, in order.
COLUMNS = {
    "strategy": "Strategy",
    "symbol": "Symbol",
    "run_time": "Last run",
    "verdict": "Verdict",
    "issues": "Issues",
    "data_from": "Data from",
    "data_to": "Data to",
    "trades": "Trades",
    "trades_per_month": "Trades / month",
    "win_rate_pct": "Win rate %",
    "avg_r": "Avg R",
    "profit_factor": "Profit factor",
    "pf_2022_2024": "Profit factor 2022-24",
    "pf_2025_2026": "Profit factor 2025-26",
    "return_pct": "Return %",
    "max_dd_usd": "Max drawdown $",
    "max_dd_pct": "Max drawdown %",
    "worst_day_usd": "Worst day $",
    "longest_losing_run": "Longest losing run",
    "skipped_trades": "Trades skipped by risk rule",
    "challenges_finished": "Challenges finished",
    "challenges_passed": "Passed",
    "challenges_failed": "Failed",
    "fail_reasons": "Fail reasons",
    "avg_days_to_pass": "Avg days to pass both phases",
    "current_attempt": "Attempt still running",
    "notes": "Strategy notes",
    "settings": "Settings used",
}

HOW_TO_READ = [
    ("Verdict", "Quick label from the numbers: 'Promising' (profit factor 1.3+, at least 1.1 in "
                "both halves of the data, drawdown under 10%, passed more challenges than it failed), 'Losing' (profit factor under 1), "
                "otherwise 'Needs work'. It's a rough guide, not a reason to trade it live."),
    ("Issues", "Problems found automatically. Fix or understand these before trusting a strategy."),
    ("Trades", "Number of trades in the test. Under ~100 is too few to trust."),
    ("Win rate %", "Share of trades that made money. Means little on its own: a 35% win rate "
                   "can be profitable if winners are much bigger than losers."),
    ("Avg R", "Average result per trade in units of risk. +0.10 = on average you made 10% of "
              "what you risked per trade. Must be above 0 after costs."),
    ("Profit factor", "Money won / money lost. Above 1.0 makes money; 1.3+ is decent."),
    ("Profit factor 2022-24 / 2025-26", "The same number for each half of the data. A strategy "
                     "should work in BOTH. Good in one half only usually means curve fitting."),
    ("Trades skipped by risk rule", "Trades not taken because losing them in full could have "
                                    "broken the $500 daily limit or the $9,000 line."),
    ("By hour sheet", "Average R per trade for each UK entry hour (number of trades in brackets), "
                      "latest run of each strategy. Use it to see which hours work."),
    ("Return %", "Whole-history return on one $10K account using the risk formula "
                 "(0.5% per trade, 0.25% when the account or the day is down)."),
    ("Max drawdown", "Biggest drop from a high point, including losses on open trades. "
                     "FundingPips fails you at a 10% ($1,000) drop from the start."),
    ("Worst day $", "Worst single server day. FundingPips daily limit is $500."),
    ("Challenges", "History replayed as back-to-back FundingPips 2 Step $10K attempts. "
                   "Each pass or fail starts a fresh attempt."),
    ("Settings used", "The strategy's settings (CAPITAL_LETTER names at the top of its file) at the "
                      "time of the run, so you can tell runs apart in Run history."),
    ("Not modelled", "News: there is no news blackout yet, so results may include trades entered "
                     "right on red news. Swaps: trades close the same day, so there are none."),
]



def read_csv_or_empty(path):
    """Read a CSV, or an empty table if the file is missing or empty
    (e.g. by_hour.csv after only multi-day strategies have run)."""
    if not path.exists() or path.stat().st_size == 0:
        return pd.DataFrame()
    try:
        return pd.read_csv(path)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()

def update_summary(name, symbol, strategy_module, stats, attempts):
    """Record this run and rebuild the Excel overview."""
    stats = dict(stats)
    by_hour = stats.pop("by_hour", {})
    row = {"strategy": name, "symbol": symbol,
           "run_time": datetime.now().strftime("%Y-%m-%d %H:%M"),
           **stats, **_challenge_stats(attempts),
           "notes": getattr(strategy_module, "NOTES", ""),
           "settings": _settings_text(strategy_module)}
    row["issues"] = "; ".join(_find_issues(row)) or "None found"
    row["verdict"] = _verdict(row)

    RESULTS.mkdir(exist_ok=True)
    history = read_csv_or_empty(HISTORY_CSV)
    history = pd.concat([history, pd.DataFrame([row])], ignore_index=True)
    history.to_csv(HISTORY_CSV, index=False)

    # Per-hour results: keep only the latest run of each strategy + symbol.
    hours = read_csv_or_empty(BY_HOUR_CSV)
    if not hours.empty:
        hours = hours[~((hours["strategy"] == name) & (hours["symbol"] == symbol))]
    new = pd.DataFrame([{"strategy": name, "symbol": symbol, "uk_hour": h,
                         "trades": c, "avg_r": r} for h, (c, r) in by_hour.items()])
    hours = pd.concat([hours, new], ignore_index=True)
    hours.to_csv(BY_HOUR_CSV, index=False)

    _write_excel(history, hours)


def _challenge_stats(attempts):
    """Turn the list of challenge attempts into a few numbers."""
    if attempts.empty:
        return {"challenges_finished": 0, "challenges_passed": 0, "challenges_failed": 0,
                "fail_reasons": "", "avg_days_to_pass": None, "current_attempt": ""}
    finished = attempts[attempts["end"].notna()]
    passed = finished[finished["result"].str.startswith("PASSED")]
    failed = finished[~finished["result"].str.startswith("PASSED")]
    reasons = failed["result"].str.replace("FAIL ", "", regex=False).value_counts()
    days = (passed["phase1_days"] + passed["phase2_days"]).mean() if len(passed) else None
    running = attempts[attempts["end"].isna()]["result"]
    return {
        "challenges_finished": len(finished),
        "challenges_passed": len(passed),
        "challenges_failed": len(failed),
        "fail_reasons": ", ".join(f"{k} x{v}" for k, v in reasons.items()),
        "avg_days_to_pass": round(days) if days is not None else None,
        "current_attempt": running.iloc[0] if len(running) else "",
    }


def _settings_text(module):
    """Collect the CAPITAL_LETTER settings from the strategy file."""
    parts = []
    for key in dir(module):
        if key.isupper() and key not in ("NOTES", "VARIANTS", "TEST_SYMBOLS"):
            value = getattr(module, key)
            if isinstance(value, (int, float, str, tuple, list, dict)):
                parts.append(f"{key}={value}")
    return ", ".join(parts)


def _find_issues(r):
    """Plain-English warnings based on the numbers."""
    issues = []
    if not r.get("trades"):
        return ["No trades at all: check the strategy settings for this symbol"]
    if r["trades"] < 100:
        issues.append(f"Only {r['trades']} trades: too few to trust")
    if r["profit_factor"] < 1:
        issues.append(f"Loses money after costs (profit factor {r['profit_factor']})")
    elif r["profit_factor"] < 1.2:
        issues.append(f"Edge is very thin (profit factor {r['profit_factor']})")
    if r["max_dd_pct"] >= 10:
        issues.append(f"Max drawdown {r['max_dd_pct']}% would break the 10% max loss")
    elif r["max_dd_pct"] >= 6:
        issues.append(f"Max drawdown {r['max_dd_pct']}% is close to the 10% max loss")
    if r["worst_day_usd"] <= -250:
        issues.append(f"Worst day ${-r['worst_day_usd']} used over half the $500 daily limit")
    if r["trades_per_month"] < 4:
        issues.append("Few trades per month: slow to pass, risk of the 30-day inactivity rule")
    early, late = r.get("pf_2022_2024"), r.get("pf_2025_2026")
    if early is not None and late is not None and (early >= 1) != (late >= 1):
        issues.append(f"Only works in one half of the data (PF {early} vs {late}): likely curve fitted")
    if r.get("skipped_trades"):
        issues.append(f"{r['skipped_trades']} trades skipped by the risk rule")
    if r["challenges_failed"]:
        issues.append(f"Failed challenges: {r['fail_reasons']}")
    if r["challenges_finished"] == 0:
        issues.append("Never finished a challenge in the whole history")
    if r.get("end_of_data_exits"):
        issues.append(f"{r['end_of_data_exits']} trades closed by missing data, not by the strategy")
    return issues


def _verdict(r):
    if not r.get("trades") or r["profit_factor"] < 1:
        return "Losing"
    if (r["profit_factor"] >= 1.3 and r["max_dd_pct"] < 10
            and min(r.get("pf_2022_2024", 0), r.get("pf_2025_2026", 0)) >= 1.1
            and r["challenges_passed"] > r["challenges_failed"]):
        return "Promising"
    return "Needs work"


def _write_excel(history, hours):
    try:
        import openpyxl  # noqa: F401  (only checking it's installed)
        from openpyxl.styles import Alignment, Font, PatternFill
    except ImportError:
        print("Excel summary skipped: run  pip install openpyxl  "
              f"(results are still saved in {HISTORY_CSV})")
        return

    cols = [c for c in COLUMNS if c in history.columns]
    history = history[cols]
    # Overview = latest run of each strategy + symbol, best profit factor first
    latest = (history.drop_duplicates(["strategy", "symbol"], keep="last")
              .sort_values("profit_factor", ascending=False, na_position="last"))
    newest_first = history.iloc[::-1]

    try:
        with pd.ExcelWriter(SUMMARY_XLSX, engine="openpyxl") as writer:
            latest.rename(columns=COLUMNS).to_excel(writer, sheet_name="Overview", index=False)
            newest_first.rename(columns=COLUMNS).to_excel(writer, sheet_name="Run history", index=False)
            if not hours.empty:
                cell = hours.apply(lambda h: f"{h['avg_r']:+.2f} ({int(h['trades'])})", axis=1)
                table = (hours.assign(cell=cell)
                         .pivot_table(index=["strategy", "symbol"], columns="uk_hour",
                                      values="cell", aggfunc="first").reset_index())
                table.columns = ["Strategy", "Symbol"] + [f"{int(h):02d}:00" for h in table.columns[2:]]
                table.to_excel(writer, sheet_name="By hour", index=False)
            pd.DataFrame(HOW_TO_READ, columns=["Column", "Meaning"]).to_excel(
                writer, sheet_name="How to read", index=False)

            colours = {"Promising": "C6EFCE", "Needs work": "FFEB9C", "Losing": "FFC7CE"}
            for sheet in writer.book.worksheets:
                sheet.freeze_panes = "B2"
                for cell in sheet[1]:
                    cell.font = Font(bold=True, color="FFFFFF")
                    cell.fill = PatternFill("solid", fgColor="2A6FDB")
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
                for column in sheet.columns:
                    header = column[0].value
                    wide = header in ("Issues", "Meaning", "Settings used", "Strategy notes")
                    longest = max(len(str(c.value or "")) for c in column)
                    sheet.column_dimensions[column[0].column_letter].width = (
                        60 if wide else min(max(longest, len(str(header)) // 2) + 2, 30))
                    for cell in column[1:]:
                        cell.alignment = Alignment(wrap_text=wide, vertical="top")
                        if header == "Verdict" and cell.value in colours:
                            cell.fill = PatternFill("solid", fgColor=colours[cell.value])
        print(f"Updated {SUMMARY_XLSX}")
    except PermissionError:
        print(f"Couldn't update {SUMMARY_XLSX}: close it in Excel and run again. "
              f"(This run is saved in {HISTORY_CSV}.)")
