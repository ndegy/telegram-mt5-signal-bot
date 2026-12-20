import json
import threading
import time

import pytest

from signal_bot.bridge import BridgeError, MT5Bridge, exposures_from_snapshot, symbol_spec
from signal_bot.models import Exposure, Side


def fake_ea(base, handler, stop):
    """Imita l'EA: legge i .req, risponde con un .res."""
    inbox, outbox = base / "in", base / "out"
    while not stop.is_set():
        for req in list(inbox.glob("*.req")) if inbox.exists() else []:
            params = dict(line.split("=", 1) for line in req.read_text().splitlines() if "=" in line)
            req.unlink()
            body = {"id": req.stem, "cmd": params["cmd"], **handler(params)}
            (outbox / f"{req.stem}.res").write_text(json.dumps(body))
        time.sleep(0.005)


@pytest.fixture
def bridge_with(tmp_path):
    stop = threading.Event()
    threads = []

    def start(handler, timeout=2.0):
        bridge = MT5Bridge(tmp_path, timeout=timeout, poll=0.005)
        (bridge.base / "in").mkdir(parents=True)
        (bridge.base / "out").mkdir(parents=True)
        t = threading.Thread(target=fake_ea, args=(bridge.base, handler, stop), daemon=True)
        t.start()
        threads.append(t)
        return bridge

    yield start
    stop.set()
    for t in threads:
        t.join()


def test_request_roundtrip_passes_params(bridge_with):
    bridge = bridge_with(lambda p: {"ok": True, "echo": p.get("symbols")})
    assert bridge.request("specs", symbols="EURUSD,XAUUSD")["echo"] == "EURUSD,XAUUSD"
    assert not list((bridge.base / "out").iterdir())   # la risposta letta viene rimossa


def test_ea_error_is_raised(bridge_with):
    bridge = bridge_with(lambda p: {"ok": False, "error": "comando sconosciuto: boh"})
    with pytest.raises(BridgeError, match="sconosciuto"):
        bridge.request("boh")


def test_timeout_when_ea_is_not_running(tmp_path):
    bridge = MT5Bridge(tmp_path, timeout=0.1, poll=0.01)
    with pytest.raises(BridgeError, match="nessuna risposta"):
        bridge.request("ping")
    assert not list((bridge.base / "in").iterdir())   # la richiesta orfana viene ritirata


def test_status_missing_and_present(tmp_path):
    bridge = MT5Bridge(tmp_path)
    assert bridge.status() is None
    bridge.base.mkdir(parents=True)
    (bridge.base / "status.json").write_text('{"ea_version": "0.1", "connected": true}')
    st = bridge.status()
    assert st["connected"] and st["age"] < 5


def test_exposures_from_snapshot():
    snap = {
        "positions": [{"symbol": "EURUSD", "side": "buy", "volume": 0.5, "price_open": 1.1, "sl": 1.098},
                      {"symbol": "XAUUSD", "side": "sell", "volume": 0.1, "price_open": 2000.0, "sl": 0.0}],
        "orders": [{"symbol": "GBPUSD", "side": "sell", "volume": 0.2, "price_open": 1.3, "sl": 1.31}],
    }
    assert exposures_from_snapshot(snap) == [
        Exposure("EURUSD", Side.BUY, 0.5, 1.1, 1.098),
        Exposure("XAUUSD", Side.SELL, 0.1, 2000.0, None),          # sl 0 = nessuno SL
        Exposure("GBPUSD", Side.SELL, 0.2, 1.3, 1.31, pending=True),
    ]


def test_symbol_spec_prefers_tick_value_loss():
    spec = symbol_spec({"name": "EURJPY", "tick_size": 0.001, "tick_value": 0.64, "tick_value_loss": 0.65,
                        "volume_min": 0.01, "volume_step": 0.01, "volume_max": 100})
    assert spec.tick_value == 0.65


def test_symbol_spec_of_missing_symbol_raises():
    with pytest.raises(BridgeError, match="inesistente"):
        symbol_spec({"name": "NDQ100", "error": "simbolo inesistente"})


def test_symbol_candidates_use_aliases_and_suffixes():
    from signal_bot.mt5 import candidates
    broker = [{"name": "USTEC.r", "description": "US Tech 100 Index"}, {"name": "EURUSD.r", "description": "Euro vs Dollar"},
              {"name": "US500", "description": "US SPX 500"}, {"name": "GOLD", "description": "Gold Spot"}]
    assert candidates("NDQ100", broker) == ["USTEC.r"]
    assert candidates("EURUSD", broker) == ["EURUSD.r"]
    assert candidates("SPX500", broker) == ["US500"]
    assert candidates("XAUUSD", broker) == ["GOLD"]
    assert candidates("US30", broker) == []


# --- esecuzione tramite EA 0.2 -------------------------------------------------
from signal_bot.bridge import MT5Executor, read_events


def test_executor_open_sends_legs_and_parses_results(bridge_with):
    seen = {}

    def ea(params):
        seen.update(params)
        return {"ok": True, "legs": [
            {"leg": 1, "ok": True, "retcode": 10009, "message": "done", "order": 11, "deal": 21, "price": 1.0984, "volume": 0.04},
            {"leg": 2, "ok": False, "retcode": 10019, "message": "No money", "order": 0, "deal": 0, "price": 0, "volume": 0}]}

    results = MT5Executor(bridge_with(ea)).open("EURUSD", "sell", 1.09893, [(0.04, 1.09785), (0.04, 1.09731)], "a3384", 5)
    assert {k: seen[k] for k in ("cmd", "symbol", "side", "sl", "gid", "deviation", "volume1", "tp1", "volume2", "tp2")} == {
        "cmd": "open", "symbol": "EURUSD", "side": "sell", "sl": "1.09893", "gid": "a3384", "deviation": "5",
        "volume1": "0.04", "tp1": "1.09785", "volume2": "0.04", "tp2": "1.09731"}
    assert 0 < int(seen["expires"]) - time.time() <= 10
    assert [(r.leg, r.ok, r.order) for r in results] == [(1, True, 11), (2, False, 0)]


def test_executor_day_pnl(bridge_with):
    ex = MT5Executor(bridge_with(lambda p: {"ok": True, "balance": 9750.0, "realized": -250.0, "floating": -60.0}))
    assert round(ex.day_pnl().loss_pct(), 2) == 3.1


def test_read_events_in_order_and_removes_them(tmp_path):
    bridge = MT5Bridge(tmp_path)
    folder = bridge.base / "events"
    folder.mkdir(parents=True)
    (folder / "1795_000002.json").write_text('{"type": "breakeven", "gid": "j1"}')
    (folder / "1795_000001.json").write_text('{"type": "closed", "gid": "j1"}')
    (folder / "1795_000003.json").write_text('{"type": ')   # ancora in scrittura
    assert [e["type"] for e in read_events(bridge)] == ["closed", "breakeven"]
    assert [p.name for p in folder.iterdir()] == ["1795_000003.json"]


def test_executor_reads_open_price_from_position_when_broker_omits_it(bridge_with):
    def ea(params):
        if params["cmd"] == "snapshot":
            return {"ok": True, "account": {}, "orders": [],
                    "positions": [{"ticket": 11, "price_open": 1.09495}]}
        return {"ok": True, "legs": [{"leg": 1, "ok": True, "retcode": 10009, "message": "done", "order": 11,
                                      "deal": 21, "price": 0.0, "volume": 0.01}]}

    [r] = MT5Executor(bridge_with(ea)).open("EURUSD", "buy", 1.09255, [(0.01, 1.09507)], "t1", 5)
    assert r.price == 1.09495
