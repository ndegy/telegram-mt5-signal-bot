import json
from pathlib import Path

import pytest

from signal_bot.models import Side
from signal_bot.parser import FollowUp, FollowUpKind, Signal, Unrecognized, parse

SIGNAL = ("📊 ACME ALPHA — 5m\nNDQ100\n🟢 LONG\n\n🎯 ENTRY: 29511.63000\n\n❌ SL: 29481.83000\n\n"
          "✅ TP1: 29541.43000  (1R)\n✅ TP2: 29571.24000  (2R)")
SHORT_SIGNAL = ("📊 ACME ALPHA — 5m\nGBPJPY\n🔴 SHORT\n\n🎯 ENTRY: 208.716\n\n❌ SL: 208.852\n\n"
                "✅ TP1: 208.580  (1R)\n✅ TP2: 208.444  (2R)")


def test_long_signal():
    assert parse(SIGNAL) == Signal(
        strategy="ALPHA", timeframe="5m", symbol="NDQ100", side=Side.BUY,
        entry=29511.63, sl=29481.83, tps=(29541.43, 29571.24),
    )


def test_short_signal():
    sig = parse(SHORT_SIGNAL)
    assert sig.side is Side.SELL
    assert (sig.entry, sig.sl, sig.tps) == (208.716, 208.852, (208.580, 208.444))


def test_signal_tolerates_extra_spaces_and_crlf():
    text = SHORT_SIGNAL.replace("\n", " \r\n").replace("ENTRY: ", "ENTRY:   ")
    assert parse(text) == parse(SHORT_SIGNAL)


def test_signal_dedup_key_ignores_message_differences():
    assert parse(SHORT_SIGNAL).key == ("GBPJPY", Side.SELL, 208.716, 208.852)


def test_beta_signal_with_decimal_r():
    text = ("📊 ACME BETA — 1m\nETHUSD\n🟢 LONG\n\n🎯 ENTRY: 2423.78000\n\n❌ SL: 2420.12000\n\n"
            "✅ TP1: 2431.60000  (2.14R)\n✅ TP2: 2442.31000  (5.07R)")
    assert parse(text) == Signal("BETA", "1m", "ETHUSD", Side.BUY, 2423.78, 2420.12, (2431.60, 2442.31))


def test_beta_follow_up_with_decimal_r():
    fu = parse("✅ TP1 HIT — ACME BETA 1m ETHUSD\n🟢 LONG\nPrice: 2431.60000  (2.1R)")
    assert (fu.strategy, fu.timeframe, fu.tp, fu.price) == ("BETA", "1m", 1, 2431.60)


@pytest.mark.parametrize("text, kind, tp", [
    ("✅ TP1 HIT — ACME ALPHA 5m SPX500\n🟢 LONG\nPrice: 7728.91  (1R)", FollowUpKind.TP_HIT, 1),
    ("✅ TP2 HIT — trade closed\nACME ALPHA 5m USDCHF\n🔴 SHORT\nPrice: 0.82132  (2R)", FollowUpKind.TP_HIT, 2),
    ("❌ SL HIT\nACME ALPHA 5m XAUUSD\n🟢 LONG\nPrice: 3986.88", FollowUpKind.SL_HIT, None),
    ("⚪ SL — BREAKEVEN\nACME ALPHA 5m SPX500\n🟢 LONG\nPrice: 7720.04", FollowUpKind.BREAKEVEN, None),
])
def test_follow_ups(text, kind, tp):
    fu = parse(text)
    assert isinstance(fu, FollowUp)
    assert (fu.kind, fu.tp) == (kind, tp)
    assert fu.strategy == "ALPHA" and fu.timeframe == "5m"


def test_follow_up_fields():
    fu = parse("✅ TP2 HIT — trade closed\nACME ALPHA 5m USDCHF\n🔴 SHORT\nPrice: 0.82132  (2R)")
    assert fu == FollowUp(kind=FollowUpKind.TP_HIT, strategy="ALPHA", timeframe="5m", symbol="USDCHF",
                          side=Side.SELL, price=0.82132, tp=2, closed=True)


@pytest.mark.parametrize("text", [
    "Buongiorno a tutti, oggi mercati volatili",
    "",
    # segnale troncato: manca TP2
    "📊 ACME ALPHA — 5m\nGBPJPY\n🔴 SHORT\n\n🎯 ENTRY: 208.716\n\n❌ SL: 208.852\n\n✅ TP1: 208.580  (1R)",
    # direzione sconosciuta
    SHORT_SIGNAL.replace("🔴 SHORT", "🟡 WAIT"),
])
def test_unrecognized(text):
    assert isinstance(parse(text), Unrecognized)


@pytest.mark.parametrize("text, why", [
    (SIGNAL.replace("SL: 29481.83000", "SL: 29600.00000"), "SL"),        # SL sopra l'entry su un LONG
    (SHORT_SIGNAL.replace("TP1: 208.580", "TP1: 208.900"), "TP"),        # TP sopra l'entry su uno SHORT
])
def test_incoherent_signal_is_unrecognized(text, why):
    res = parse(text)
    assert isinstance(res, Unrecognized)
    assert why in res.reason


# --- tutti i messaggi reali raccolti (samples/ non è nel repo) ---------------

SAMPLES = sorted(f for pattern in ("alpha*.jsonl", "beta*.jsonl")
                 for f in (Path(__file__).parents[1] / "samples").glob(pattern))


@pytest.mark.skipif(not SAMPLES, reason="nessun esempio in samples/")
def test_every_collected_message_is_recognized():
    texts = [json.loads(line)["text"] for f in SAMPLES for line in f.open(encoding="utf-8")]
    failed = [t for t in texts if isinstance(parse(t), Unrecognized)]
    assert not failed, f"{len(failed)} messaggi non riconosciuti, es.: {failed[:3]}"
