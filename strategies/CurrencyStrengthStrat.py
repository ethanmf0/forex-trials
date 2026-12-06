"""
CurrencyStrengthStrat.py - weekly currency strength ranking on the 28 pairs.

Run it with:   python portfolio_backtest.py CurrencyStrengthStrat
(NOT backtest.py: it looks at all 28 pairs together and holds trades for a
week, which needs the portfolio backtester.)

Why it should work: money moves between currencies slowly (interest rate
changes, trade flows, big funds rebalancing), so a currency that has been
strong for a few months tends to stay strong for a while longer. Buying the
strongest currency against the weakest one rides that drift. This is called
"momentum" and is one of the best-researched effects in currency markets.

The rules:
  1. Every Friday after the close, measure each of the 8 currencies
     (USD, EUR, GBP, JPY, CHF, CAD, AUD, NZD): its % change against the US
     dollar over the last LOOKBACK_WEEKS weeks. USD itself scores 0.
  2. Rank them. Buy the strongest against the weakest, using the pair that
     contains both (e.g. strongest GBP, weakest JPY -> BUY GBPJPY; strongest
     JPY, weakest EUR -> SELL EURJPY). With POSITIONS = 2, also buy the 2nd
     strongest against the 2nd weakest.
  3. Monday 04:00 server time: close last week's trades and open the new ones
     (if the same pair is picked again, it is closed and reopened, so every
     week is its own trade and the 30-day rule is never a problem).
  4. Stop: STOP_ATR x the 20-day ATR of that pair. No target: the trade just
     runs until next Monday.
  5. Risk RISK_PER_TRADE of the balance per position (half when below
     $10,000 or below today's start), at most MAX_OPEN_RISK open in total.

Pass/fail rules (set before testing, see the Google Doc):
  profit factor >= 1.2 in BOTH 2022-2024 and 2025-2026, at least +0.1R per
  trade after all costs, max drawdown <= 6%, still profitable with swap
  doubled, no single pair makes most of the profit, never 30 days without a
  closed trade, and the challenge replay must pass.
"""

PORTFOLIO = True     # backtest.py skips this file; use portfolio_backtest.py

NOTES = ("Friday rank of 8 currencies by 12-week % change vs USD; Monday 04:00 buy "
         "strongest vs weakest (+2nd vs 2nd) via the cross; stop 2x ATR20; 0.5% each")

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
CURRENCIES = ["USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD"]
MARKETS = [
    "EURUSD", "GBPUSD", "AUDUSD", "NZDUSD", "USDJPY", "USDCHF", "USDCAD",
    "EURGBP", "EURJPY", "EURCHF", "EURAUD", "EURNZD", "EURCAD",
    "GBPJPY", "GBPCHF", "GBPAUD", "GBPNZD", "GBPCAD",
    "AUDJPY", "AUDNZD", "AUDCAD", "AUDCHF",
    "NZDJPY", "NZDCHF", "NZDCAD", "CADJPY", "CADCHF", "CHFJPY",
]
LOOKBACK_WEEKS = 12      # strength = % change vs USD over this many weeks
POSITIONS = 2            # 1 = strongest vs weakest only; 2 = also 2nd vs 2nd weakest
ATR_DAYS = 20            # days for the average true range
STOP_ATR = 2.0           # stop = STOP_ATR x ATR from the entry
RISK_PER_TRADE = 0.005   # 0.5% of the balance per position
MAX_OPEN_RISK = 0.015    # at most 1.5% of the balance at risk across all open trades
SWAP_STRESS = False      # True = swap charges doubled, credits halved
LOT_STEP = 0.01          # smallest lot size step (0.01 on a real account)

# Baseline first ({} = no changes), then one change at a time, then the
# swap check ("_name" just labels the run).
VARIANTS = [
    {},
    {"LOOKBACK_WEEKS": 4},
    {"LOOKBACK_WEEKS": 26},
    {"POSITIONS": 1},
    {"_name": "swap_x2", "SWAP_STRESS": True},
    # Research only, NOT tradeable: lots smaller than 0.01, to see the
    # strategy itself without minimum-lot rounding on $10K.
    {"_name": "research_no_min_lot", "LOT_STEP": 0.0001},
]


def currency_vs_usd(d1s):
    """Daily closes of every currency priced in US dollars.

    EURUSD = 1.10 means 1 EUR is worth 1.10 USD, so EUR uses EURUSD as it is.
    USDJPY = 150 means 1 USD is 150 JPY, so 1 JPY is worth 1/150 USD.
    Returns one column per currency (USD is always 1), one row per date.
    (Days missing from a dollar pair are filled through the euro, see below.)
    """
    cols = {}
    for cur in CURRENCIES:
        if cur == "USD":
            continue
        if cur + "USD" in d1s:
            d = d1s[cur + "USD"]
            cols[cur] = d.set_index(d["time"].dt.normalize())["close"]
        else:
            d = d1s["USD" + cur]
            cols[cur] = 1 / d.set_index(d["time"].dt.normalize())["close"]
    table = pd.DataFrame(cols).sort_index()
    # Gaps in a dollar pair's history (e.g. USDCAD only from 2025) are filled
    # through the euro: 1 CAD in USD = EURUSD / EURCAD.
    eur = table["EUR"]
    for cur in table.columns:
        if cur != "EUR" and "EUR" + cur in d1s:
            d = d1s["EUR" + cur]
            via_eur = eur / d.set_index(d["time"].dt.normalize())["close"]
            table[cur] = table[cur].combine_first(via_eur)
    table["USD"] = 1.0
    return table


def pair_for(strong, weak):
    """The pair that holds both currencies, and the direction that is long
    the strong one: BUY if the strong currency is first, SELL if second."""
    if strong + weak in MARKETS:
        return strong + weak, 1
    return weak + strong, -1


def weekly_picks(d1s):
    """For every Friday: which pairs to hold next week, and which way.
    Returns {friday_date: [(symbol, direction), ...]}."""
    prices = currency_vs_usd(d1s)
    # Keep only the Friday closes, then % change over LOOKBACK_WEEKS Fridays.
    fridays = prices[prices.index.dayofweek == 4]
    strength = fridays.pct_change(LOOKBACK_WEEKS, fill_method=None) * 100
    picks = {}
    for date, row in strength.iterrows():
        if row.drop("USD").isna().any():
            continue  # not enough history yet for every currency
        ranked = row.sort_values(ascending=False).index.tolist()  # strongest first
        chosen = []
        for i in range(POSITIONS):
            chosen.append(pair_for(ranked[i], ranked[-1 - i]))
        picks[date] = chosen
    return picks


def signals_all(d1s):
    """Signals for every pair at once (the ranking needs all of them).

    For each pair, one row per daily candle (same order as its d1):
      long_exit / short_exit: True every Friday, so all trades close on
                              Monday 04:00 (the backtester exits before it
                              enters, so a pair picked again is reopened).
      long_entry / short_entry: True on Fridays for the pairs picked.
      stop_distance: STOP_ATR x ATR of that pair.
    """
    picks = weekly_picks(d1s)
    out = {}
    for sym, d1 in d1s.items():
        high, low, close = d1["high"], d1["low"], d1["close"]
        prev_close = close.shift(1)
        true_range = pd.concat([high - low, (high - prev_close).abs(),
                                (low - prev_close).abs()], axis=1).max(axis=1)
        atr = true_range.rolling(ATR_DAYS).mean()

        dates = d1["time"].dt.normalize()
        is_friday = dates.dt.dayofweek == 4
        long_entry = dates.map(lambda d: (sym, 1) in picks.get(d, [])).astype(bool)
        short_entry = dates.map(lambda d: (sym, -1) in picks.get(d, [])).astype(bool)

        out[sym] = pd.DataFrame({
            "long_entry": long_entry.values,
            "short_entry": short_entry.values,
            "long_exit": is_friday.values,
            "short_exit": is_friday.values,
            "stop_distance": (STOP_ATR * atr).values,
        })
    return out


import pandas as pd  # noqa: E402  (kept at the bottom so the rules read first)
