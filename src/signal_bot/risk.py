"""Calcolo dei lotti con rischio per operazione e tetto di rischio totale sul conto.

Regole (decise il 2026-11-23):
- ogni segnale rischia in tutto `risk_pct` del saldo, moltiplicato per il fattore di size del segnale;
  con più entry il rischio è diviso in parti uguali e ogni entry è calcolato sul proprio SL
  (deciso il 2026-11-23: l'1% vale per il segnale intero, non per entry come nel PRD §5.1.3);
- il rischio di tutte le posizioni e ordini pendenti sul conto più quello del nuovo segnale
  non supera `max_total_risk_pct`; se il margine non basta il segnale viene ridotto in proporzione;
- una posizione con SL a breakeven o in profitto non rischia nulla;
- se il lotto non è calcolabile (posizione aperta senza SL, tetto esaurito, lotto sotto il minimo del broker)
  si ripiega sul lotto minimo, scendendo una scala (deciso il 2026-11-24, conto piccolo):
  1. tutte le posizioni al minimo, se insieme rischiano al massimo `min_lot_max_risk_pct` (1,5%);
  2. altrimenti solo la prima (TP1) al minimo, se rischia al massimo `single_min_lot_max_risk_pct` (2%);
  3. altrimenti il segnale è scartato.
- un segnale senza SL non ha un rischio valutabile: si apre al lotto minimo (non accade con Alpha).
"""

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from .models import Exposure, Side, SymbolSpec


class InvalidSignal(ValueError):
    """Segnale incoerente (es. SL dal lato sbagliato): non va aperto."""


@dataclass(frozen=True)
class RiskSettings:
    risk_pct: float = 1.0
    max_total_risk_pct: float = 3.0
    min_lot_max_risk_pct: float = 1.5          # scala del lotto minimo, gradino 1
    single_min_lot_max_risk_pct: float = 2.0   # scala del lotto minimo, gradino 2

    def __post_init__(self):
        if self.risk_pct <= 0:
            raise ValueError("risk_pct deve essere > 0")
        if self.max_total_risk_pct < self.risk_pct:
            raise ValueError("max_total_risk_pct non può essere minore di risk_pct")


@dataclass(frozen=True)
class LotPlan:
    lots: tuple[float, ...]       # un lotto per ogni entry/TP, nello stesso ordine; 0 = posizione da non aprire
    risk_money: float             # rischio complessivo del segnale con i lotti calcolati
    min_lot_fallback: bool
    reason: str                   # spiegazione per log e notifica

    @property
    def skipped(self) -> bool:
        return not any(self.lots)


def exposure_risk(exp: Exposure, spec: SymbolSpec) -> float | None:
    """Perdita in valuta del conto se viene preso lo SL; None se non c'è SL."""
    if exp.sl is None:
        return None
    distance = exp.price - exp.sl if exp.side is Side.BUY else exp.sl - exp.price
    if distance <= 0:
        return 0.0
    return _loss_per_lot(distance, spec) * exp.volume


def open_risk(exposures: Iterable[Exposure], specs: Mapping[str, SymbolSpec]) -> float | None:
    """Rischio totale già in essere sul conto; None se anche una sola esposizione non è calcolabile."""
    total = 0.0
    for exp in exposures:
        spec = specs.get(exp.symbol)
        risk = exposure_risk(exp, spec) if spec else None
        if risk is None:
            return None
        total += risk
    return total


def plan_lots(
    side: Side,
    entries: Sequence[float],
    sl: float | None,
    size_factor: float,
    spec: SymbolSpec,
    balance: float,
    settings: RiskSettings,
    open_risk: float | None,
) -> LotPlan:
    if not entries:
        raise InvalidSignal("segnale senza entry")

    if sl is None:
        return _min_lots(entries, spec, "segnale senza SL")

    distances = [e - sl if side is Side.BUY else sl - e for e in entries]
    if any(d <= 0 for d in distances):
        raise InvalidSignal(f"SL {sl} dal lato sbagliato rispetto agli entry {list(entries)} ({side.value})")

    if open_risk is None:
        return _min_lot_ladder(distances, spec, balance, settings,
                               "rischio delle posizioni aperte non calcolabile (posizione senza SL o simbolo sconosciuto)")

    wanted = balance * settings.risk_pct / 100 * size_factor
    per_entry = wanted / len(entries)
    available = max(0.0, balance * settings.max_total_risk_pct / 100 - open_risk)
    if available <= 0:
        return _min_lot_ladder(distances, spec, balance, settings,
                               f"tetto di rischio {settings.max_total_risk_pct}% esaurito (in essere {open_risk:.2f})")

    scale = min(1.0, available / wanted)
    lots = [min(_floor_to_step(per_entry * scale / _loss_per_lot(d, spec), spec.volume_step), spec.volume_max)
            for d in distances]
    reason = f"rischio {settings.risk_pct}% x size {size_factor}"
    if scale < 1:
        reason += f", ridotto al {scale:.0%} per il tetto {settings.max_total_risk_pct}% (in essere {open_risk:.2f})"
    if any(lot < spec.volume_min for lot in lots):
        return _min_lot_ladder(distances, spec, balance, settings, reason + ", lotto sotto il minimo del broker")
    risk_money = sum(lot * _loss_per_lot(d, spec) for lot, d in zip(lots, distances))
    return LotPlan(tuple(lots), risk_money, False, reason)


def _loss_per_lot(distance: float, spec: SymbolSpec) -> float:
    return distance / spec.tick_size * spec.tick_value


def _floor_to_step(value: float, step: float) -> float:
    # tolleranza per gli errori di rappresentazione dei float (0.25 / 0.01 = 24.999999...)
    steps = math.floor(value / step + 1e-9)
    decimals = max(0, -math.floor(math.log10(step)))
    return round(steps * step, decimals)


def _min_lot_ladder(distances: Sequence[float], spec: SymbolSpec, balance: float,
                    settings: RiskSettings, why: str) -> LotPlan:
    risks = [_loss_per_lot(d, spec) * spec.volume_min for d in distances]
    pct = lambda money: money / balance * 100
    within = lambda money, limit: pct(money) <= limit + 1e-9   # 200.00000000000003 $ non supera il 2%
    if within(sum(risks), settings.min_lot_max_risk_pct):
        return LotPlan(tuple(spec.volume_min for _ in distances), sum(risks), True,
                       f"{why}: lotto minimo ({pct(sum(risks)):.2f}% del saldo)")
    if within(risks[0], settings.single_min_lot_max_risk_pct):
        lots = (spec.volume_min,) + (0.0,) * (len(distances) - 1)
        detail = "una sola posizione (TP1) al lotto minimo" if len(distances) > 1 else "lotto minimo"
        return LotPlan(lots, risks[0], True, f"{why}: {detail} ({pct(risks[0]):.2f}% del saldo)")
    return LotPlan((0.0,) * len(distances), 0.0, True,
                   f"{why}: segnale scartato, anche il lotto minimo rischia il {pct(risks[0]):.2f}% del saldo "
                   f"(massimo {settings.single_min_lot_max_risk_pct}%)")


def _min_lots(entries: Sequence[float], spec: SymbolSpec, why: str) -> LotPlan:
    return LotPlan(tuple(spec.volume_min for _ in entries), math.nan, True, f"{why}: uso il lotto minimo")
