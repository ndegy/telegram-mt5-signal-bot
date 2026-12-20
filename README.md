# Telegram → MT5 signal bot

A personal tool that listens to a Telegram signals room, parses each trade signal, sizes the position
from a fixed risk per trade and, when enabled, places the orders on one or more MetaTrader 5 accounts.

> ⚠️ **Not financial advice. Use at your own risk.** This bot can open real orders on live accounts.
> It was built for personal use and is published as a code sample: test it on a demo account first.

## How it works

```
Telegram (Telethon) ──► parser ──► dedup ──► risk & lot sizing ──► report in "Saved Messages"
                                                    │
                                                    └─(live mode)─► file bridge ──► MQL5 EA ──► MT5 orders
                                                                                       │
                                                         closes / breakeven events ◄───┘
```

- **Listener** (`tg.py`, `app.py`): logs in with the user's own Telegram account and follows one or more
  channels or forum topics.
- **Parser** (`parser.py`): turns bot-generated messages (entry, SL, TP1, TP2, follow-ups such as
  "TP1 HIT" or "SL — BREAKEVEN") into typed objects. Anything that does not match a known format exactly
  becomes `Unrecognized`: the bot never guesses.
- **Dedup** (`dedup.py`): drops identical signals that get re-posted.
- **Risk** (`risk.py`): risk per signal as a % of the balance, a cap on the total open risk of the account,
  and a fallback ladder for small accounts when the computed lot is below the broker minimum.
- **Filters** (`pipeline.py`): per-channel max spread as a % of the SL, max signal age, max price drift
  towards TP or SL, daily loss limit per account.
- **MT5 bridge** (`bridge.py`, `mql5/SignalBotBridge.mq5`): MT5 runs under Wine on Linux, so Python and an
  Expert Advisor talk through request/response JSON files in MT5's `Common/Files` folder. The EA opens
  two positions per signal (TP1 and TP2) and moves the second one to breakeven when the first hits TP1.
- **Multi-broker**: every signal is evaluated on each selected account with its own balance, symbol names,
  open exposure and spread. `spreadlog.py` records spreads across brokers to compare them by session.
- **Kill switch**: writing `stop` / `start` in Telegram's Saved Messages pauses and resumes live orders.

## Setup

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
cp config.example.yaml config.yaml          # Telegram API id/hash, channels, risk, brokers
.venv/bin/python -m signal_bot.tg login     # first login: phone, code, 2FA
mql5/deploy.sh                              # copy and compile the EA in the MT5 terminal
.venv/bin/python -m signal_bot              # choose accounts, risk and mode, then listen
```

Read-only helpers: `python -m signal_bot.mt5 status | snapshot | symbols | specs EURUSD`.

`config.yaml`, Telegram session files and logs are git-ignored and must never be committed.

## Tests

```bash
.venv/bin/python -m pytest
```

The parser, risk engine, pipeline, bridge and session logic are covered by unit tests that run without
Telegram or MT5. The message samples in the tests use a fictional room name.

## Notes

Code comments and the original product requirements (`docs/PRD_trading_signal_automation.md`) are in Italian.

## License

MIT
