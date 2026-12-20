"""Accesso a Telegram con l'account dell'utente (Telethon).

Comandi (dalla cartella del progetto):
  .venv/bin/python -m signal_bot.tg login       primo accesso: telefono, codice, eventuale 2FA
  .venv/bin/python -m signal_bot.tg discover    cerca la sala e ne mostra canali/argomenti
  .venv/bin/python -m signal_bot.tg collect [--history N]
                                                 salva i messaggi dei canali configurati in samples/
"""

import argparse
import asyncio
import json
import os
from pathlib import Path

from .config import Channel, Config, load_config

PROJECT_DIR = Path(__file__).resolve().parents[2]
SAMPLES_DIR = PROJECT_DIR / "samples"
GENERAL_TOPIC = 1
DISCOVER_KEYWORDS = ("signal", "alpha", "beta")


# --- funzioni pure (testate) ------------------------------------------------

def topic_of(msg) -> tuple[int, int | None]:
    """(id dell'argomento, id del messaggio a cui risponde) per un messaggio di un gruppo con argomenti."""
    r = msg.reply_to
    if r is None:
        return GENERAL_TOPIC, None
    if getattr(r, "forum_topic", False):
        if r.reply_to_top_id:
            return r.reply_to_top_id, r.reply_to_msg_id
        return r.reply_to_msg_id, None          # messaggio nell'argomento, non una risposta
    return r.reply_to_top_id or GENERAL_TOPIC, r.reply_to_msg_id


def message_record(msg, channel: str, chat_id: int, event: str) -> dict:
    topic_id, reply_to = topic_of(msg)
    media = None
    if msg.photo is not None:
        media = "photo"
    elif msg.media is not None:
        media = type(msg.media).__name__
    return {
        "channel": channel,
        "chat_id": chat_id,
        "topic_id": topic_id,
        "msg_id": msg.id,
        "reply_to_msg_id": reply_to,
        "event": event,
        "date": msg.date.isoformat() if msg.date else None,
        "edit_date": msg.edit_date.isoformat() if msg.edit_date else None,
        "text": msg.message,
        "media": media,
    }


def matches_title(title: str, wanted: str) -> bool:
    return " ".join(title.split()).casefold() == " ".join(wanted.split()).casefold()


# --- Telegram ---------------------------------------------------------------

def make_client(cfg: Config):
    from telethon import TelegramClient

    session = Path(cfg.session_file)
    if not session.is_absolute():
        session = PROJECT_DIR / session
    return TelegramClient(str(session.with_suffix("")), cfg.api_id, cfg.api_hash)


def _protect_session(cfg: Config):
    session = Path(cfg.session_file)
    if not session.is_absolute():
        session = PROJECT_DIR / session
    if session.exists():
        os.chmod(session, 0o600)


async def login(cfg: Config):
    client = make_client(cfg)
    await client.start()          # chiede telefono, codice e password 2FA sul terminale
    me = await client.get_me()
    print(f"Accesso effettuato come {me.first_name} (id {me.id}). Sessione salvata.")
    await client.disconnect()
    _protect_session(cfg)


async def _topics(client, entity) -> list:
    from telethon.tl.functions.messages import GetForumTopicsRequest

    res = await client(GetForumTopicsRequest(peer=entity, offset_date=None, offset_id=0, offset_topic=0, limit=100))
    return [t for t in res.topics if hasattr(t, "title")]


async def discover(cfg: Config):
    client = make_client(cfg)
    await client.connect()
    if not await client.is_user_authorized():
        raise SystemExit("Non autenticato: lancia prima il comando login.")
    found = False
    async for d in client.iter_dialogs():
        if not any(k in (d.name or "").casefold() for k in DISCOVER_KEYWORDS):
            continue
        found = True
        ent = d.entity
        kind = "gruppo con argomenti" if getattr(ent, "forum", False) else (
            "canale" if getattr(ent, "broadcast", False) else "gruppo/chat")
        username = f" @{ent.username}" if getattr(ent, "username", None) else ""
        print(f"- {d.name!r}  id={d.id}{username}  [{kind}]")
        if getattr(ent, "forum", False):
            for t in await _topics(client, ent):
                print(f"    argomento {t.title!r}  topic_id={t.id}")
    if not found:
        print("Nessuna chat trovata con:", ", ".join(DISCOVER_KEYWORDS))
    await client.disconnect()


async def resolve_channel(client, ch: Channel):
    """Restituisce (entity, topic_id o None)."""
    if isinstance(ch.chat, int) or str(ch.chat).startswith(("@", "https://", "t.me/")):
        entity = await client.get_entity(ch.chat)
    else:
        entity = None
        async for d in client.iter_dialogs():
            if matches_title(d.name or "", str(ch.chat)):
                entity = d.entity
                break
        if entity is None:
            raise SystemExit(f"[{ch.name}] chat {ch.chat!r} non trovata tra le tue chat")
    if ch.topic is None:
        return entity, None
    if isinstance(ch.topic, int):
        return entity, ch.topic
    for t in await _topics(client, entity):
        if matches_title(t.title, ch.topic):
            return entity, t.id
    raise SystemExit(f"[{ch.name}] argomento {ch.topic!r} non trovato in {ch.chat!r}")


def _append(path: Path, rec: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


async def save_message(client, msg, ch_name: str, chat_id: int, event: str, out: Path):
    rec = message_record(msg, ch_name, chat_id, event)
    if rec["media"] == "photo":
        media_path = SAMPLES_DIR / "media" / f"{ch_name}_{msg.id}.jpg"
        if not media_path.exists():
            await client.download_media(msg, file=str(media_path))
        rec["media_file"] = str(media_path.relative_to(PROJECT_DIR))
    _append(out, rec)
    preview = (rec["text"] or "").replace("\n", " | ")[:100]
    print(f"[{ch_name}] {event} #{msg.id} {rec['date']}: {preview}")


async def collect(cfg: Config, history: int):
    from telethon import events
    from telethon.utils import get_peer_id

    client = make_client(cfg)
    await client.connect()
    if not await client.is_user_authorized():
        raise SystemExit("Non autenticato: lancia prima il comando login.")

    watched = {}   # chat_id -> [(nome canale, topic_id)]
    for ch in cfg.channels:
        entity, topic_id = await resolve_channel(client, ch)
        chat_id = get_peer_id(entity)
        watched.setdefault(chat_id, []).append((ch.name, topic_id))
        where = f" argomento {topic_id}" if topic_id else ""
        print(f"[{ch.name}] in ascolto su {chat_id}{where}")
        if history:
            out = SAMPLES_DIR / f"{ch.name}_history.jsonl"
            out.unlink(missing_ok=True)
            kwargs = {"reply_to": topic_id} if topic_id and topic_id != GENERAL_TOPIC else {}
            msgs = [m async for m in client.iter_messages(entity, limit=history, **kwargs)]
            for m in reversed(msgs):
                await save_message(client, m, ch.name, chat_id, "history", out)
            print(f"[{ch.name}] storico: {len(msgs)} messaggi in {out.relative_to(PROJECT_DIR)}")

    async def handle(event, kind):
        for name, topic_id in watched.get(event.chat_id, []):
            if topic_id is not None and topic_of(event.message)[0] != topic_id:
                continue
            await save_message(client, event.message, name, event.chat_id, kind, SAMPLES_DIR / f"{name}.jsonl")

    chats = list(watched)
    client.add_event_handler(lambda e: handle(e, "new"), events.NewMessage(chats=chats))
    client.add_event_handler(lambda e: handle(e, "edited"), events.MessageEdited(chats=chats))
    print("In ascolto. Ctrl+C per uscire.")
    await client.run_until_disconnected()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="signal_bot.tg")
    parser.add_argument("--config", default=str(PROJECT_DIR / "config.yaml"))
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login")
    sub.add_parser("discover")
    p_collect = sub.add_parser("collect")
    p_collect.add_argument("--history", type=int, default=0, help="scarica anche gli ultimi N messaggi")
    args = parser.parse_args(argv)

    cfg = load_config(args.config, require_channels=args.cmd == "collect")
    if args.cmd == "login":
        coro = login(cfg)
    elif args.cmd == "discover":
        coro = discover(cfg)
    else:
        coro = collect(cfg, args.history)
    try:
        asyncio.run(coro)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
