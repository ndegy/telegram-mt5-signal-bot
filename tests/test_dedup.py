from datetime import datetime, timedelta, timezone

from signal_bot.dedup import SignalDeduplicator
from signal_bot.models import Side
from signal_bot.parser import Signal

T0 = datetime(2026, 11, 23, 7, 33, tzinfo=timezone.utc)
USDJPY = Signal("ALPHA", "5m", "USDJPY", Side.SELL, 158.953, 159.045, (158.861, 158.770))


def test_identical_signal_is_duplicate():
    d = SignalDeduplicator()
    assert not d.is_duplicate(USDJPY, T0)
    assert d.is_duplicate(USDJPY, T0 + timedelta(minutes=15))
    assert d.is_duplicate(USDJPY, T0 + timedelta(minutes=20))


def test_same_symbol_with_different_levels_is_a_new_signal():
    d = SignalDeduplicator()
    d.is_duplicate(USDJPY, T0)
    other = Signal("ALPHA", "5m", "USDJPY", Side.SELL, 158.919, 159.044, (158.794, 158.669))
    assert not d.is_duplicate(other, T0 + timedelta(minutes=1))


def test_tp_rounding_difference_is_still_a_duplicate():
    # #3385 e #3386 differiscono solo per il TP2 (158.770 vs 158.769): arrotondamento del bot
    d = SignalDeduplicator()
    d.is_duplicate(USDJPY, T0)
    assert d.is_duplicate(Signal("ALPHA", "5m", "USDJPY", Side.SELL, 158.953, 159.045, (158.861, 158.769)), T0)


def test_duplicate_window_expires():
    d = SignalDeduplicator(window=timedelta(hours=24))
    d.is_duplicate(USDJPY, T0)
    assert not d.is_duplicate(USDJPY, T0 + timedelta(hours=25))
