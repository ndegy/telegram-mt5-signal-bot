"""Ascolta i canali, calcola i lotti per ogni conto scelto e notifica nei Messaggi salvati.

In modalità ORDINI VERI (scelta all'avvio) invia anche gli ordini agli EA; "stop"/"start" scritti nei
Messaggi salvati sospendono e riattivano l'invio.

  .venv/bin/python -m signal_bot
"""

import argparse
import asyncio
import json
from datetime import datetime, timezone
from functools import partial

from .bridge import (BridgeError, MT5Bridge, MT5Executor, exposures_from_snapshot, files_dir_for, market_data,
                     read_events, symbol_spec)
from .config import load_config
from .dedup import SignalDeduplicator
from .parser import Signal, parse
from .pipeline import Account, Pipeline, format_event
from .risk import open_risk
from .session import ask_accounts, ask_mode, ask_risk_settings
from .tg import PROJECT_DIR, SAMPLES_DIR, make_client, resolve_channel, save_message, topic_of

LOG_FILE = PROJECT_DIR / "logs" / "events.jsonl"


def bridge_for(cfg, name: str) -> MT5Bridge:
    return MT5Bridge(files_dir_for(cfg.brokers[name].prefix))


def show_account(name: str, bridge: MT5Bridge, broker_symbols: list[str]):
    st = bridge.status()
    if st is None or st["age"] > 15:
        print(f"⚠️  [{name}] EA SignalBotBridge non attivo in MT5: i lotti non potranno essere calcolati finché non parte.")
        return
    snap = bridge.snapshot()
    a = snap["account"]
    exps = exposures_from_snapshot(snap)
    # selezionare i simboli nel Market Watch fa arrivare le quotazioni prima del primo segnale
    raw = bridge.specs(sorted(set(broker_symbols) | {e.symbol for e in exps}))
    specs = {n: symbol_spec(s) for n, s in raw.items() if "error" not in s}
    missing = [n for n, s in raw.items() if "error" in s]
    risk = open_risk(exps, specs)
    print(f"[{name}] conto {a['login']} {'REALE' if a['real'] else 'demo'} · saldo {a['balance']:.2f} {a['currency']} · "
          f"{len(snap['positions'])} posizioni, {len(snap['orders'])} ordini · rischio in essere "
          + ("NON CALCOLABILE (posizione senza SL)" if risk is None else f"{risk:.2f} ({risk / a['balance']:.2%})"))
    if missing:
        print(f"⚠️  [{name}] simboli non trovati sul broker: {', '.join(missing)}")


def prime_dedup(dedup: SignalDeduplicator, channel_names: list[str]):
    """Dopo un riavvio, i segnali delle ultime 24 ore già salvati non devono sembrare nuovi."""
    since = datetime.now(timezone.utc) - dedup.window
    records = []
    for name in channel_names:
        for path in (SAMPLES_DIR / f"{name}_history.jsonl", SAMPLES_DIR / f"{name}.jsonl"):
            if path.exists():
                records += [json.loads(line) for line in path.open(encoding="utf-8")]
    for rec in sorted(records, key=lambda r: r["date"]):
        at = datetime.fromisoformat(rec["date"])
        sig = parse(rec["text"])
        if at >= since and isinstance(sig, Signal):
            dedup.is_duplicate(sig, at)


def log_event(**fields):
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"time": datetime.now(timezone.utc).isoformat(), **fields}, ensure_ascii=False) + "\n")


EVENTS_POLL_S = 2
LIVE_EA_VERSION = "0.2"


async def run(cfg, settings, account_names: list[str], execution):
    from telethon import events
    from telethon.utils import get_peer_id

    bridges = {name: bridge_for(cfg, name) for name in account_names}
    accounts = [Account(name, cfg.brokers[name].symbols, partial(market_data, bridges[name]), MT5Executor(bridges[name]))
                for name in account_names]
    dedup = SignalDeduplicator()
    prime_dedup(dedup, [c.name for c in cfg.channels])
    spread_limits = {c.name: c.max_spread_pct_of_sl for c in cfg.channels if c.max_spread_pct_of_sl is not None}
    pipeline = Pipeline(settings, accounts, dedup, spread_limits, execution)

    client = make_client(cfg)
    await client.connect()
    if not await client.is_user_authorized():
        raise SystemExit("Telegram: non autenticato, lancia `python -m signal_bot.tg login`.")

    watched = {}
    for ch in cfg.channels:
        entity, topic_id = await resolve_channel(client, ch)
        watched.setdefault(get_peer_id(entity), []).append((ch.name, topic_id))

    async def notify(text: str):
        print(text, "\n")
        try:
            await client.send_message("me", text)
        except Exception as e:      # la notifica non deve mai fermare l'ascolto
            print(f"⚠️  notifica non inviata: {e}")

    def channels_for(event):
        for name, topic_id in watched.get(event.chat_id, []):
            if topic_id is None or topic_of(event.message)[0] == topic_id:
                yield name

    async def on_new(event):
        received = datetime.now(timezone.utc)
        for name in channels_for(event):
            await save_message(client, event.message, name, event.chat_id, "new", SAMPLES_DIR / f"{name}.jsonl")
            try:
                report = await pipeline.handle(event.message.message, name, event.message.date, received,
                                               msg_id=event.message.id)
            except Exception as e:  # un errore su un messaggio non deve fermare l'ascolto
                report = f"💥 [{name}] errore interno su #{event.message.id}: {e!r}\n{event.message.message}"
            log_event(channel=name, msg_id=event.message.id, event="new", report=report)
            await notify(report)

    async def on_edit(event):
        for name in channels_for(event):
            await save_message(client, event.message, name, event.chat_id, "edited", SAMPLES_DIR / f"{name}.jsonl")
            report = f"✏️ [{name}] messaggio #{event.message.id} modificato (non rielaborato):\n{event.message.message}"
            log_event(channel=name, msg_id=event.message.id, event="edited", report=report)
            await notify(report)

    async def on_switch(event):
        """Interruttore: "stop" o "start" scritti nei Messaggi salvati."""
        word = event.raw_text.strip().lower()
        if not execution.live:
            await notify("ℹ️ modalità sola lettura: nessun ordine da fermare o riattivare")
            return
        pipeline.trading_enabled = word == "start"
        log_event(event="switch", state=word)
        await notify("▶️ invio ordini RIATTIVATO" if pipeline.trading_enabled
                     else "⏸️ invio ordini SOSPESO: i segnali vengono solo notificati (\"start\" per riattivare)")

    async def poll_events():
        """Chiusure e breakeven scritti dagli EA, inoltrati come notifiche."""
        while True:
            for name, bridge in bridges.items():
                try:
                    for ev in await asyncio.to_thread(read_events, bridge):
                        log_event(account=name, event="ea", data=ev)
                        await notify(format_event(name, ev))
                except Exception as e:   # un errore non deve fermare la lettura degli eventi
                    print(f"⚠️  [{name}] eventi EA non letti: {e!r}")
            await asyncio.sleep(EVENTS_POLL_S)

    chats = list(watched)
    client.add_event_handler(on_new, events.NewMessage(chats=chats))
    client.add_event_handler(on_edit, events.MessageEdited(chats=chats))
    client.add_event_handler(on_switch, events.NewMessage(chats="me", pattern=r"(?i)^\s*(stop|start)\s*$"))
    poller = asyncio.create_task(poll_events())
    names = ", ".join(c.name + (f" (spread ≤ {c.max_spread_pct_of_sl:g}% SL)" if c.max_spread_pct_of_sl else "")
                      for c in cfg.channels)
    if execution.live:
        mode = ("ORDINI VERI" + (" al lotto minimo (validazione)" if execution.min_lot_validation else "")
                + " · scrivi \"stop\" qui per sospendere l'invio")
    else:
        mode = "SOLO NOTIFICHE"
    await notify(f"🟢 signal_bot avviato su {names} · conti {', '.join(account_names)} · "
                 f"rischio {settings.risk_pct:g}% per segnale, tetto {settings.max_total_risk_pct:g}% · {mode}")
    try:
        await client.run_until_disconnected()
    finally:
        poller.cancel()
        if client.is_connected():
            await client.send_message("me", "🔴 signal_bot fermato")
            await client.disconnect()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="signal_bot")
    parser.add_argument("--config", default=str(PROJECT_DIR / "config.yaml"))
    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    account_names = ask_accounts(list(cfg.brokers), list(cfg.default_brokers))
    for name in account_names:
        try:
            show_account(name, bridge_for(cfg, name), sorted(set(cfg.brokers[name].symbols.values())))
        except BridgeError as e:
            print(f"⚠️  [{name}] MT5: {e}")
    settings = ask_risk_settings(cfg.risk)   # stesso rischio su tutti i conti scelti
    execution = ask_mode(cfg.execution)
    if execution.live:
        old = [n for n in account_names
               if (bridge_for(cfg, n).status() or {}).get("ea_version") != LIVE_EA_VERSION]
        if old:
            raise SystemExit(f"Ordini veri non avviati: su {', '.join(old)} non c'è l'EA {LIVE_EA_VERSION} attivo "
                             "(riattacca SignalBotBridge al grafico).")
    try:
        asyncio.run(run(cfg, settings, account_names, execution))
    except KeyboardInterrupt:
        print("\nFermato.")
