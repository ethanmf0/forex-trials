"""
live_index_dip.py - run the Index Dip strategy live on the IC Markets DEMO.

Start it (MT5 open and logged in to the demo), then leave it running:
    python live_index_dip.py            # trades on the demo
    python live_index_dip.py --dry-run  # only logs what it WOULD do
    python live_index_dip.py --once     # do today's check now, then stop
Stop it with Ctrl+C. Restarting is safe: it remembers if today is done.

What it does, once a day at EXEC_HOUR (04:00) server time:
  1. Reads the last COMPLETED daily candles of each index.
  2. Works out the signals with strategies/IndexDipStrat.py itself, so the
     live rules are exactly the backtested rules.
  3. Exits first: sells any of its own trades whose exit signal fired.
  4. Then buys where the buy signal fired, with the stop sent to the broker
     in the same order (so the stop is there even if this script stops).

Safety:
  - Refuses to run unless MT5 says the account is a DEMO account.
  - Same risk formula as the backtest (0.5%, half when below $10,000 or
    below today's start, 1.5% max open, skip if under the minimum lot).
  - No new trades once equity is DAILY_STOP_USD below today's start.
  - Only touches its own trades (MAGIC number); manual trades are left alone.
  - Logs every decision to logs/live_YYYY-MM-DD.log and every trade to
    logs/live_trades.csv, to compare with the backtest later.
"""

import argparse
import csv
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path

import MetaTrader5 as mt5
import pandas as pd

from strategies import IndexDipStrat as strat

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
MARKETS = strat.MARKETS          # US500, US30, USTEC
EXEC_HOUR = 4                    # act at the first check at/after 04:00 server time
LAST_HOUR = 22                   # ...but not later than this (too close to the daily close)
START_BALANCE = 10_000           # below this, risk is halved (same as the backtest)
DAILY_STOP_USD = 400             # no new trades once equity is this far below today's start
MAGIC = 240612                   # tags our orders so we never touch manual trades
CHECK_EVERY_SECONDS = 60
DAILY_CANDLES = 400              # enough history for the 200-day average

LOGS = Path("logs")
STATE_FILE = LOGS / "live_state.json"
TRADES_CSV = LOGS / "live_trades.csv"


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def log(msg):
    """Print and append to today's log file."""
    LOGS.mkdir(exist_ok=True)
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line)
    with open(LOGS / f"live_{datetime.now():%Y-%m-%d}.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {}


def save_state(state):
    LOGS.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2))


def record_trade(row):
    """Append one line to logs/live_trades.csv."""
    LOGS.mkdir(exist_ok=True)
    new = not TRADES_CSV.exists()
    with open(TRADES_CSV, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(row))
        if new:
            w.writeheader()
        w.writerow(row)


def server_now():
    """Current server time, from the latest price tick (MT5 gives tick
    times in server time). None if no market has ticked in 10 minutes
    (weekend / market closed)."""
    newest = None
    for sym in MARKETS:
        tick = mt5.symbol_info_tick(sym)
        if tick and (newest is None or tick.time > newest):
            newest = tick.time
    if newest is None:
        return None
    t = datetime.fromtimestamp(newest, tz=timezone.utc).replace(tzinfo=None)
    # Compare with the PC clock in "server time": the gap between them is
    # the server's offset; a stale tick means the market is closed.
    age = time.time() - newest
    offset_hours = round(age / 3600)            # server is UTC+2/UTC+3
    if abs(age - offset_hours * 3600) > 600:
        return None
    return t


def filling_type(info):
    """Order filling mode the broker accepts for this symbol."""
    if info.filling_mode & 1:
        return mt5.ORDER_FILLING_FOK
    if info.filling_mode & 2:
        return mt5.ORDER_FILLING_IOC
    return mt5.ORDER_FILLING_RETURN


def money_per_price_unit(info):
    """Account-currency $ per 1.0 price move per 1 lot (from the broker)."""
    return info.trade_tick_value / info.trade_tick_size


def my_positions(sym):
    return [p for p in (mt5.positions_get(symbol=sym) or []) if p.magic == MAGIC]


def completed_daily_candles(sym, today):
    """Daily candles with today's unfinished one removed."""
    rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_D1, 0, DAILY_CANDLES)
    if rates is None or len(rates) == 0:
        return None
    d1 = pd.DataFrame(rates)
    d1["time"] = pd.to_datetime(d1["time"], unit="s")
    return d1[d1["time"].dt.date < today].reset_index(drop=True)


# ---------------------------------------------------------------------------
# Orders
# ---------------------------------------------------------------------------
def close_position(p, reason, dry_run):
    info = mt5.symbol_info(p.symbol)
    tick = mt5.symbol_info_tick(p.symbol)
    request = dict(action=mt5.TRADE_ACTION_DEAL, symbol=p.symbol, volume=p.volume,
                   type=mt5.ORDER_TYPE_SELL, position=p.ticket, price=tick.bid,
                   deviation=50, magic=MAGIC, comment=f"IndexDip {reason}",
                   type_time=mt5.ORDER_TIME_GTC, type_filling=filling_type(info))
    if dry_run:
        log(f"[dry run] would SELL {p.volume} {p.symbol} to close ({reason})")
        return
    result = mt5.order_send(request)
    ok = result is not None and result.retcode == mt5.TRADE_RETCODE_DONE
    log(f"CLOSE {p.symbol} {p.volume} lots ({reason}): "
        f"{'done at ' + str(result.price) if ok else 'FAILED ' + str(result)}")
    if ok:
        record_trade(dict(time=datetime.now().isoformat(timespec="seconds"), action="close",
                          symbol=p.symbol, lots=p.volume, price=result.price,
                          stop=p.sl, entry=p.price_open, reason=reason,
                          profit=round(p.profit, 2), swap=round(p.swap, 2)))


def open_buy(sym, lots, stop_distance, dry_run):
    info = mt5.symbol_info(sym)
    tick = mt5.symbol_info_tick(sym)
    price = tick.ask
    sl = round(price - stop_distance, info.digits)
    request = dict(action=mt5.TRADE_ACTION_DEAL, symbol=sym, volume=lots,
                   type=mt5.ORDER_TYPE_BUY, price=price, sl=sl, deviation=50,
                   magic=MAGIC, comment="IndexDip buy",
                   type_time=mt5.ORDER_TIME_GTC, type_filling=filling_type(info))
    if dry_run:
        log(f"[dry run] would BUY {lots} {sym} at ~{price}, stop {sl}")
        return
    result = mt5.order_send(request)
    ok = result is not None and result.retcode == mt5.TRADE_RETCODE_DONE
    log(f"BUY {sym} {lots} lots, stop {sl}: "
        f"{'done at ' + str(result.price) if ok else 'FAILED ' + str(result)}")
    if ok:
        record_trade(dict(time=datetime.now().isoformat(timespec="seconds"), action="open",
                          symbol=sym, lots=lots, price=result.price, stop=sl,
                          entry=result.price, reason="buy signal", profit=0, swap=0))


# ---------------------------------------------------------------------------
# The daily step
# ---------------------------------------------------------------------------
def open_risk_usd():
    """$ lost if every one of our open trades hit its stop now."""
    total = 0.0
    for sym in MARKETS:
        info = mt5.symbol_info(sym)
        for p in my_positions(sym):
            if p.sl:
                total += max(p.price_open - p.sl, 0) * p.volume * money_per_price_unit(info)
    return total


def daily_step(today, day_start_balance, dry_run):
    acct = mt5.account_info()
    log(f"--- Daily check for {today}: balance ${acct.balance:,.2f}, equity ${acct.equity:,.2f}")

    # Signals from the last completed daily candle of each index.
    signals = {}
    for sym in MARKETS:
        d1 = completed_daily_candles(sym, today)
        if d1 is None or len(d1) < strat.TREND_DAYS + 5:
            log(f"{sym}: not enough daily candles, skipped")
            continue
        last = strat.daily_signals(d1).iloc[-1]
        signals[sym] = last
        log(f"{sym}: last close {d1['close'].iloc[-1]} on {d1['time'].iloc[-1].date()} -> "
            f"buy={bool(last.long_entry)} sell={bool(last.long_exit)} "
            f"stop distance={last.stop_distance:.2f}")

    # 1. Exits first.
    for sym, sig in signals.items():
        if sig.long_exit:
            for p in my_positions(sym):
                close_position(p, "exit signal", dry_run)

    # 2. Entries.
    acct = mt5.account_info()
    if acct.equity <= day_start_balance - DAILY_STOP_USD:
        log(f"Equity ${acct.equity:,.2f} is ${DAILY_STOP_USD} below today's start: no new trades")
        return
    for sym, sig in signals.items():
        if not sig.long_entry or my_positions(sym):
            continue
        dist = float(sig.stop_distance)
        if not dist > 0 or math.isnan(dist):
            continue
        info = mt5.symbol_info(sym)
        pct = strat.RISK_PER_TRADE
        if acct.balance < START_BALANCE or acct.balance < day_start_balance:
            pct /= 2
        per_lot = dist * money_per_price_unit(info)
        lots = math.floor(acct.balance * pct / per_lot / info.volume_step + 1e-9) * info.volume_step
        lots = round(min(lots, info.volume_max), 2)
        risk = lots * per_lot
        if lots < info.volume_min:
            log(f"{sym}: buy signal skipped, {acct.balance * pct:.0f}$ risk is less than the "
                f"minimum lot ({info.volume_min} lots = ${info.volume_min * per_lot:.0f})")
            continue
        if open_risk_usd() + risk > strat.MAX_OPEN_RISK * acct.balance:
            log(f"{sym}: buy signal skipped, would exceed {strat.MAX_OPEN_RISK:.1%} open risk")
            continue
        open_buy(sym, lots, dist, dry_run)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="log only, no orders")
    parser.add_argument("--once", action="store_true", help="run today's check now and stop")
    args = parser.parse_args()

    if not mt5.initialize():
        raise SystemExit(f"Couldn't connect to MT5: {mt5.last_error()}")
    acct = mt5.account_info()
    if acct.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO:
        mt5.shutdown()
        raise SystemExit("This is NOT a demo account. live_index_dip.py only runs on a demo.")
    for sym in MARKETS:
        mt5.symbol_select(sym, True)
    log(f"Started on demo account {acct.login} ({acct.server}), markets {', '.join(MARKETS)}"
        f"{', DRY RUN' if args.dry_run else ''}")

    state = load_state()
    try:
        while True:
            now = server_now()
            if args.once and now is None:
                now = datetime.now(timezone.utc).replace(tzinfo=None)   # market closed: use UTC
            if now is not None:
                today = now.date()
                # Start-of-day balance (FundingPips' daily loss counts from here).
                if state.get("day") != str(today):
                    acct = mt5.account_info()
                    state.update(day=str(today), day_start=max(acct.balance, acct.equity))
                    save_state(state)
                due = EXEC_HOUR <= now.hour <= LAST_HOUR and state.get("last_run") != str(today)
                if due or args.once:
                    daily_step(today, state["day_start"], args.dry_run)
                    if not args.dry_run:
                        state["last_run"] = str(today)
                        save_state(state)
            if args.once:
                break
            time.sleep(CHECK_EVERY_SECONDS)
    except KeyboardInterrupt:
        log("Stopped by Ctrl+C")
    finally:
        mt5.shutdown()


if __name__ == "__main__":
    main()
