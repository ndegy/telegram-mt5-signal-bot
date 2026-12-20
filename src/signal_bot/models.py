from dataclasses import dataclass
from enum import Enum


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True)
class SymbolSpec:
    """Specifiche del simbolo lette dal broker (MT5 SymbolInfo)."""

    name: str
    tick_size: float      # movimento minimo di prezzo
    tick_value: float     # valore di un tick per 1 lotto, nella valuta del conto
    volume_min: float
    volume_step: float
    volume_max: float


@dataclass(frozen=True)
class Exposure:
    """Posizione aperta o ordine pendente presente sul conto (anche se aperto a mano)."""

    symbol: str
    side: Side
    volume: float
    price: float          # prezzo di apertura, o prezzo dell'ordine se pendente
    sl: float | None
    pending: bool = False
