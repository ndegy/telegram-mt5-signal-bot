from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .pipeline import ExecSettings
from .risk import RiskSettings


@dataclass(frozen=True)
class Channel:
    name: str          # nome breve usato nei log e nel commento dell'ordine
    chat: str | int    # @username, link t.me, id numerico o titolo esatto della chat
    topic: str | int | None = None   # argomento, se la chat è un gruppo con argomenti
    max_spread_pct_of_sl: float | None = None   # segnale scartato se lo spread supera questa % dello SL


@dataclass(frozen=True)
class Config:
    api_id: int
    api_hash: str
    session_file: str
    channels: tuple[Channel, ...]
    risk: RiskSettings
    symbols: dict[str, str] = field(default_factory=dict)  # nome del trader -> simbolo del broker
    brokers: dict[str, "Broker"] = field(default_factory=dict)  # terminali MT5 (conti) disponibili
    default_brokers: tuple[str, ...] = ()                         # conti proposti all'avvio
    execution: ExecSettings = ExecSettings()                      # regole per gli ordini veri


@dataclass(frozen=True)
class Broker:
    prefix: str                       # prefisso Wine del terminale MT5
    symbols: dict[str, str]           # mappa completa nome del trader -> simbolo su questo broker


def load_config(path: str | Path, require_channels: bool = True) -> Config:
    raw = yaml.safe_load(Path(path).read_text()) or {}
    tg = raw.get("telegram") or {}
    channels = tuple(
        Channel(str(c["name"]), c["chat"], c.get("topic"),
                float(c["max_spread_pct_of_sl"]) if c.get("max_spread_pct_of_sl") is not None else None)
        for c in tg.get("channels") or []
    )
    if require_channels and not channels:
        raise ValueError("configurare almeno un canale Telegram in telegram.channels")
    risk = raw.get("risk") or {}
    symbols = {str(k).upper(): str(v) for k, v in (raw.get("symbols") or {}).items()}
    # senza sezione brokers c'è un solo conto: il terminale MT5 in ~/.mt5 con la mappa principale
    brokers = {
        str(name): Broker(
            prefix=str(b["prefix"]),
            # si indicano solo i nomi diversi da quelli della mappa principale
            symbols={**symbols, **{str(k).upper(): str(v) for k, v in (b.get("symbols") or {}).items()}},
        )
        for name, b in (raw.get("brokers") or {"mt5": {"prefix": "~/.mt5"}}).items()
    }
    default_brokers = tuple(str(n) for n in raw.get("default_brokers") or list(brokers)[:1])
    unknown = [n for n in default_brokers if n not in brokers]
    if unknown:
        raise ValueError(f"default_brokers: conti sconosciuti {unknown}")
    return Config(
        api_id=int(tg["api_id"]),
        api_hash=str(tg["api_hash"]),
        session_file=str(tg.get("session_file", "signal_bot.session")),
        channels=channels,
        risk=RiskSettings(
            risk_pct=float(risk.get("risk_pct", 1.0)),
            max_total_risk_pct=float(risk.get("max_total_risk_pct", 3.0)),
            min_lot_max_risk_pct=float(risk.get("min_lot_max_risk_pct", 1.5)),
            single_min_lot_max_risk_pct=float(risk.get("single_min_lot_max_risk_pct", 2.0)),
        ),
        symbols=symbols,
        brokers=brokers,
        default_brokers=default_brokers,
        execution=ExecSettings(**{k: float(v) for k, v in (raw.get("execution") or {}).items()
                                  if k in ("max_signal_age_s", "max_moved_to_tp_r", "max_moved_to_sl_r",
                                           "max_daily_loss_pct")}),
    )
