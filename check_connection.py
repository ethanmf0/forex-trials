import MetaTrader5 as mt5

# Connect to the MT5 terminal that's open on this PC
if not mt5.initialize():
    print("Failed:", mt5.last_error())
    quit()

acc = mt5.account_info()
print("Account:", acc.login, "| Balance:", acc.balance, acc.currency)

tick = mt5.symbol_info_tick("EURUSD")
print("EURUSD bid/ask:", tick.bid, tick.ask)

mt5.shutdown()