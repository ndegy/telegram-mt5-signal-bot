"""Client del ponte verso l'EA SignalBotBridge (mql5/SignalBotBridge.mq5) tramite file in Common/Files/signalbot."""

import getpass
import json
import os
import time
import uuid
from pathlib import Path

from .models import Exposure, Side, SymbolSpec

def files_dir_for(prefix: str | Path) -> str:
    """Cartella Common/Files del terminale MT5 installato nel prefisso Wine indicato."""
    return f"{prefix}/drive_c/users/{getpass.getuser()}/AppData/Roaming/MetaQuotes/Terminal/Common/Files"


DEFAULT_PREFIX = "~/.mt5"      # terminale broker principale
DEFAULT_FILES_DIR = files_dir_for(DEFAULT_PREFIX)


class BridgeError(RuntimeError):
    pass


class MT5Bridge:
    def __init__(self, files_dir: str | Path = DEFAULT_FILES_DIR, timeout: float = 5.0, poll: float = 0.02):
        self.base = Path(os.path.expanduser(str(files_dir))) / "signalbot"
        self.timeout = timeout
        self.poll = poll

    def request(self, cmd: str, timeout: float | None = None, **params: str) -> dict:
        req_id = f"{time.strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:8]}"
        inbox, outbox = self.base / "in", self.base / "out"
        inbox.mkdir(parents=True, exist_ok=True)
        outbox.mkdir(parents=True, exist_ok=True)
        lines = [f"cmd={cmd}"] + [f"{k}={v}" for k, v in params.items()]
        tmp = inbox / f"{req_id}.tmp"
        tmp.write_text("\n".join(lines) + "\n", encoding="ascii")
        os.replace(tmp, inbox / f"{req_id}.req")   # l'EA legge solo i .req completi

        res = outbox / f"{req_id}.res"
        deadline = time.monotonic() + (timeout or self.timeout)
        while time.monotonic() < deadline:
            if res.exists():
                data = json.loads(res.read_text(encoding="ascii"))
                res.unlink(missing_ok=True)
                if not data.get("ok"):
                    raise BridgeError(data.get("error", "errore sconosciuto dall'EA"))
                return data
            time.sleep(self.poll)
        (inbox / f"{req_id}.req").unlink(missing_ok=True)
        raise BridgeError(f"nessuna risposta dall'EA in {timeout or self.timeout}s: è attaccato a un grafico in MT5?")

    def status(self) -> dict | None:
        """Ultimo battito dell'EA, con l'età in secondi (`age`); None se l'EA non è mai partito."""
        path = self.base / "status.json"
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="ascii"))
        data["age"] = time.time() - path.stat().st_mtime
        return data

    def snapshot(self) -> dict:
        return self.request("snapshot")

    def specs(self, symbols: list[str]) -> dict[str, dict]:
        data = self.request("specs", symbols=",".join(symbols))
        return {s["name"]: s for s in data["specs"]}


# --- conversione verso i modelli del calcolo del rischio --------------------

def exposures_from_snapshot(snapshot: dict) -> list[Exposure]:
    """Posizioni e ordini pendenti del conto. In MT5 sl=0 vuol dire "nessuno SL"."""
    out = []
    for item, pending in [(p, False) for p in snapshot["positions"]] + [(o, True) for o in snapshot["orders"]]:
        out.append(Exposure(
            symbol=item["symbol"],
            side=Side(item["side"]),
            volume=item["volume"],
            price=item["price_open"],
            sl=item["sl"] or None,
            pending=pending,
        ))
    return out


def symbol_spec(spec: dict) -> SymbolSpec:
    if "error" in spec:
        raise BridgeError(f"{spec['name']}: {spec['error']}")
    # per il rischio conta il valore del tick in perdita; se il broker non lo fornisce si usa quello generico
    tick_value = spec.get("tick_value_loss") or spec["tick_value"]
    return SymbolSpec(
        name=spec["name"],
        tick_size=spec["tick_size"],
        tick_value=tick_value,
        volume_min=spec["volume_min"],
        volume_step=spec["volume_step"],
        volume_max=spec["volume_max"],
    )


def market_data(bridge: MT5Bridge, symbol: str):
    """Saldo, rischio in essere sul conto, specifiche e prezzo del simbolo, per il calcolo dei lotti."""
    from .pipeline import MarketData
    from .risk import open_risk

    snap = bridge.snapshot()
    exposures = exposures_from_snapshot(snap)
    raw = bridge.specs(sorted({symbol} | {e.symbol for e in exposures}))
    specs = {name: symbol_spec(s) for name, s in raw.items() if "error" not in s}
    if symbol not in specs:
        raise BridgeError(f"{symbol}: {raw.get(symbol, {}).get('error', 'specifiche non disponibili')}")
    return MarketData(
        balance=snap["account"]["balance"],
        currency=snap["account"]["currency"],
        open_risk=open_risk(exposures, specs),
        spec=specs[symbol],
        bid=raw[symbol]["bid"],
        ask=raw[symbol]["ask"],
    )


class MT5Executor:
    """Invio degli ordini tramite l'EA SignalBotBridge 0.2 (comandi open, breakeven, day_pnl)."""

    REQUEST_TTL_S = 10   # l'EA rifiuta le richieste più vecchie: mai eseguire un ordine in ritardo

    def __init__(self, bridge: MT5Bridge):
        self.bridge = bridge

    def open(self, symbol: str, side: str, sl: float, legs: list[tuple[float, float]], gid: str, deviation: int):
        from .pipeline import LegResult

        params = {"symbol": symbol, "side": side, "sl": repr(sl), "gid": gid, "deviation": str(deviation),
                  "expires": str(int(time.time()) + self.REQUEST_TTL_S)}
        for i, (volume, tp) in enumerate(legs, 1):
            params[f"volume{i}"] = repr(volume)
            params[f"tp{i}"] = repr(tp)
        data = self.bridge.request("open", timeout=15.0, **params)
        legs = data["legs"]
        if any(r["ok"] and not r["price"] for r in legs):
            # alcuni broker non restituiscono il prezzo nella risposta: si legge dalla posizione aperta
            try:
                opened = {p["ticket"]: p["price_open"] for p in self.bridge.snapshot()["positions"]}
                for r in legs:
                    r["price"] = r["price"] or opened.get(r["order"], 0.0)
            except BridgeError:
                pass
        return [LegResult(leg=r["leg"], ok=r["ok"], retcode=r["retcode"], message=r["message"], order=r["order"],
                          price=r["price"], volume=r["volume"]) for r in legs]

    def breakeven(self, gid: str) -> dict:
        return self.bridge.request("breakeven", gid=gid)

    def close(self, gid: str) -> list[dict]:
        """Chiude a mercato tutte le posizioni aperte del segnale."""
        return self.bridge.request("close", timeout=15.0, gid=gid)["closed"]

    def day_pnl(self):
        from .pipeline import DayPnl

        d = self.bridge.request("day_pnl")
        return DayPnl(balance=d["balance"], realized=d["realized"], floating=d["floating"])


def read_events(bridge: MT5Bridge) -> list[dict]:
    """Eventi scritti dall'EA (chiusure, breakeven), in ordine; i file letti vengono rimossi."""
    folder = bridge.base / "events"
    events = []
    for path in sorted(folder.glob("*.json")) if folder.exists() else []:
        try:
            events.append(json.loads(path.read_text(encoding="ascii")))
        except (json.JSONDecodeError, OSError):
            continue   # file in scrittura: si rilegge al giro successivo
        path.unlink(missing_ok=True)
    return events
