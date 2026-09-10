-- Is the trade screen actually open? Checked in its own invocation so the
-- answer reflects the current frame, not a stale one.
print(df.global.game.main_interface.trade.open and 'TRADE OPEN' or 'TRADE CLOSED')
