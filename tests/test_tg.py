from datetime import datetime, timezone
from types import SimpleNamespace as NS

from signal_bot.tg import matches_title, message_record, topic_of

DATE = datetime(2026, 11, 24, 9, 30, tzinfo=timezone.utc)


def msg(reply_to=None, **kw):
    base = dict(id=10, date=DATE, edit_date=None, message="SELL EURUSD", reply_to=reply_to, photo=None, media=None)
    base.update(kw)
    return NS(**base)


def header(msg_id=None, top_id=None, forum_topic=False):
    return NS(reply_to_msg_id=msg_id, reply_to_top_id=top_id, forum_topic=forum_topic)


# --- argomento (topic) di un gruppo con argomenti ---------------------------

def test_message_without_reply_is_in_general_topic():
    assert topic_of(msg()) == (1, None)


def test_message_posted_in_topic():
    # nel topic 42 senza essere una risposta: reply_to_msg_id è la radice del topic
    assert topic_of(msg(header(msg_id=42, forum_topic=True))) == (42, None)


def test_reply_inside_topic():
    assert topic_of(msg(header(msg_id=77, top_id=42, forum_topic=True))) == (42, 77)


def test_reply_in_general_topic():
    assert topic_of(msg(header(msg_id=77))) == (1, 77)


# --- record salvato -----------------------------------------------------------

def test_message_record():
    rec = message_record(msg(header(msg_id=77, top_id=42, forum_topic=True)), "alpha", chat_id=-100123, event="new")
    assert rec == {
        "channel": "alpha", "chat_id": -100123, "topic_id": 42, "msg_id": 10,
        "reply_to_msg_id": 77, "event": "new", "date": "2026-11-24T09:30:00+00:00",
        "edit_date": None, "text": "SELL EURUSD", "media": None,
    }


def test_message_record_with_photo():
    rec = message_record(msg(photo=object(), media=object()), "alpha", chat_id=1, event="history")
    assert rec["media"] == "photo"


def test_title_match_ignores_case_and_spaces():
    assert matches_title("  My Signals Room ", "my signals room")
    assert not matches_title("My Signals", "my signals room")
