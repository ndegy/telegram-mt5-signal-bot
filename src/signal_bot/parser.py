"""Parser dei messaggi della sala segnali (formato generato da bot: "📊 <SALA> <STRATEGIA> — <TF>").

Ciò che non corrisponde esattamente a un formato noto diventa `Unrecognized`: mai interpretazioni a indovinare.
"""

import re
from dataclasses import dataclass
from enum import Enum

from .models import Side

_NUM = r"(\d+(?:\.\d+)?)"
_SIDE = r"[🟢🔴]\s*(LONG|SHORT)"
_R = r"\(\d+(?:\.\d+)?R\)"          # (1R) in Alpha, (2.14R) in Beta

_SIGNAL = re.compile(
    rf"""^📊\s*[A-Z]+\s+(\w+)\s*—\s*(\w+)\s*\n
    \s*([A-Z0-9.]+)\s*\n
    \s*{_SIDE}\s*\n
    \s*🎯\s*ENTRY:\s*{_NUM}\s*\n
    \s*❌\s*SL:\s*{_NUM}\s*\n
    \s*✅\s*TP1:\s*{_NUM}\s*{_R}\s*\n
    \s*✅\s*TP2:\s*{_NUM}\s*{_R}\s*$""",
    re.VERBOSE,
)

# riga "ACME ALPHA 5m GBPJPY" + direzione + prezzo, comune a tutti i follow-up
_TAIL = rf"[A-Z]+\s+(?P<strategy>\w+)\s+(?P<tf>\w+)\s+(?P<symbol>[A-Z0-9.]+)\s*\n\s*{_SIDE}\s*\n\s*Price:\s*{_NUM}(?:\s*{_R})?\s*$"
_FOLLOW_UPS = [
    (re.compile(rf"^✅\s*TP(?P<tp>\d)\s+HIT\s*—\s*(?P<closed>trade closed\s*\n\s*)?{_TAIL}"), "tp"),
    (re.compile(rf"^❌\s*SL\s+HIT\s*\n\s*{_TAIL}"), "sl"),
    (re.compile(rf"^⚪\s*SL\s*—\s*BREAKEVEN\s*\n\s*{_TAIL}"), "be"),
]


class FollowUpKind(str, Enum):
    TP_HIT = "tp_hit"
    SL_HIT = "sl_hit"
    BREAKEVEN = "breakeven"   # prezzo tornato allo SL originale dopo il TP1


@dataclass(frozen=True)
class Signal:
    strategy: str
    timeframe: str
    symbol: str
    side: Side
    entry: float
    sl: float
    tps: tuple[float, ...]

    @property
    def key(self) -> tuple:
        """Identità del segnale, per scartare le ripubblicazioni.

        I TP sono esclusi: nelle ripubblicazioni il bot a volte arrotonda il TP2 di un punto (#3385/#3386).
        """
        return (self.symbol, self.side, self.entry, self.sl)


@dataclass(frozen=True)
class FollowUp:
    kind: FollowUpKind
    strategy: str
    timeframe: str
    symbol: str
    side: Side
    price: float
    tp: int | None = None
    closed: bool = False      # "trade closed" (ultimo TP)


@dataclass(frozen=True)
class Unrecognized:
    reason: str


Parsed = Signal | FollowUp | Unrecognized


def parse(text: str | None) -> Parsed:
    text = (text or "").replace("\r\n", "\n").strip()
    # le righe vuote del bot non hanno significato
    text = re.sub(r"\n\s*\n+", "\n", text)
    if text.startswith("📊"):
        return _parse_signal(text)
    for pattern, kind in _FOLLOW_UPS:
        m = pattern.match(text)
        if m:
            return _follow_up(m, kind)
    return Unrecognized("formato non riconosciuto")


def _parse_signal(text: str) -> Parsed:
    m = _SIGNAL.match(text)
    if not m:
        return Unrecognized("segnale con formato non riconosciuto")
    strategy, tf, symbol, side, entry, sl, tp1, tp2 = m.groups()
    sig = Signal(strategy, tf, symbol, _side(side), float(entry), float(sl), (float(tp1), float(tp2)))
    sign = 1 if sig.side is Side.BUY else -1
    if sign * (sig.entry - sig.sl) <= 0:
        return Unrecognized(f"SL {sig.sl} dal lato sbagliato per {side} da {sig.entry}")
    if any(sign * (tp - sig.entry) <= 0 for tp in sig.tps):
        return Unrecognized(f"TP {sig.tps} dal lato sbagliato per {side} da {sig.entry}")
    return sig


def _follow_up(m: re.Match, kind: str) -> FollowUp:
    side, price = m.group(len(m.groups()) - 1), m.group(len(m.groups()))
    common = dict(strategy=m["strategy"], timeframe=m["tf"], symbol=m["symbol"], side=_side(side), price=float(price))
    if kind == "tp":
        return FollowUp(FollowUpKind.TP_HIT, tp=int(m["tp"]), closed=bool(m["closed"]), **common)
    return FollowUp(FollowUpKind.SL_HIT if kind == "sl" else FollowUpKind.BREAKEVEN, **common)


def _side(word: str) -> Side:
    return Side.BUY if word == "LONG" else Side.SELL
