from datetime import datetime, timezone

from signal_bot.spreadlog import sample, session_of

NOW = datetime(2026, 11, 25, 14, 0, tzinfo=timezone.utc)


class FakeBridge:
    def __init__(self, specs):
        self._specs = specs

    def specs(self, names):
        return {n: self._specs.get(n, {"name": n, "error": "simbolo inesistente"}) for n in names}


def test_sample_uses_broker_names_and_skips_unquoted():
    bridge = FakeBridge({
        "EURUSD": {"name": "EURUSD", "bid": 1.1000, "ask": 1.10014},
        "USTEC": {"name": "USTEC", "bid": 0.0, "ask": 0.0},       # mercato chiuso
    })
    rows = sample("alt", bridge, {"EURUSD": "EURUSD", "NDQ100": "USTEC", "US30": "DJ30"}, NOW)
    assert rows == [{"time_utc": "2026-11-25T14:00:00+00:00", "broker": "alt", "symbol": "EURUSD",
                     "broker_symbol": "EURUSD", "bid": 1.1, "ask": 1.10014, "spread": 0.00014}]


def test_sessions():
    assert [session_of(h) for h in (3, 8, 13, 18, 22)] == ["Asia", "Londra", "Londra+NY", "New York", "chiusura"]
