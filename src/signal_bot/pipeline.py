"""Dal messaggio Telegram alla decisione per ogni conto e, in modalità ordini veri, all'invio a MT5."""

import asyncio
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from .bridge import BridgeError
from .dedup import SignalDeduplicator
from .models import Side, SymbolSpec
from .parser import FollowUp, FollowUpKind, Signal, Unrecognized, parse
from .risk import InvalidSignal, RiskSettings, plan_lots


@dataclass(frozen=True)
class MarketData:
    balance: float
    currency: str
    open_risk: float | None     # None: c'è una posizione senza SL
    spec: SymbolSpec
    bid: float
    ask: float


@dataclass(frozen=True)
class DayPnl:
    balance: float
    realized: float             # chiuso oggi (ora del server del broker)
    floating: float             # posizioni ancora aperte

    def loss_pct(self) -> float:
        """Perdita della giornata in % del saldo di inizio giornata (positiva se in perdita)."""
        start = self.balance - self.realized
        return -(self.realized + self.floating) / start * 100 if start > 0 else 0.0


@dataclass(frozen=True)
class LegResult:
    leg: int                    # 1 = posizione con TP1, 2 = con TP2
    ok: bool
    retcode: int
    message: str
    order: int
    price: float = 0.0
    volume: float = 0.0


class Executor(Protocol):
    """Invio degli ordini a un conto (implementato dall'EA tramite bridge.MT5Executor). Metodi bloccanti."""
    def open(self, symbol: str, side: str, sl: float, legs: list[tuple[float, float]], gid: str,
             deviation: int) -> list[LegResult]: ...
    def breakeven(self, gid: str) -> dict: ...
    def day_pnl(self) -> DayPnl: ...


@dataclass(frozen=True)
class Account:
    """Un conto su cui calcolare ed eventualmente eseguire i segnali."""
    name: str
    symbols: dict[str, str]                  # nome del trader -> simbolo su questo broker
    market: Callable[[str], MarketData]      # bloccante (legge MT5): viene eseguito in un thread
    executor: Executor | None = None


@dataclass(frozen=True)
class ExecSettings:
    live: bool = False                  # False: sola lettura, nessun ordine
    min_lot_validation: bool = True     # ordini veri al lotto minimo, per i primi giorni
    max_signal_age_s: float = 20        # segnali arrivati più tardi non si eseguono
    max_moved_to_tp_r: float = 0.3      # prezzo già mosso verso il TP oltre questa quota di R: scartato
    max_moved_to_sl_r: float = 0.5      # prezzo già mosso verso lo SL oltre questa quota di R: scartato
    max_daily_loss_pct: float = 3.0     # perdita del giorno oltre questa % del saldo iniziale: stop per il conto


@dataclass
class _Group:
    gid: str
    accounts: list[str] = field(default_factory=list)   # conti su cui è stato aperto


class Pipeline:
    def __init__(self, settings: RiskSettings, accounts: list[Account], dedup: SignalDeduplicator,
                 spread_limits: dict[str, float] | None = None, execution: ExecSettings = ExecSettings()):
        self.settings = settings
        self.accounts = accounts
        self.spread_limits = spread_limits or {}   # canale -> spread massimo in % dello SL
        self.dedup = dedup
        self.execution = execution
        self.trading_enabled = True                # interruttore "stop"/"start" dai Messaggi salvati
        self._groups: dict[tuple, _Group] = {}     # (strategia, simbolo, direzione, timeframe) -> ultimo segnale
        self._lock = asyncio.Lock()     # un segnale alla volta, anche da più canali (§4.9)

    async def handle(self, text: str, channel: str, msg_date: datetime, received_at: datetime,
                     msg_id: int | None = None) -> str:
        parsed = parse(text)
        if isinstance(parsed, Unrecognized):
            return f"❓ [{channel}] NON RICONOSCIUTO ({parsed.reason}):\n{text}"
        async with self._lock:
            if isinstance(parsed, FollowUp):
                return await self._follow_up(parsed)
            gid = f"{channel[:1]}{msg_id if msg_id is not None else int(msg_date.timestamp())}"
            return await self._signal_report(parsed, channel, msg_date, received_at, gid)

    async def _follow_up(self, fu: FollowUp) -> str:
        note = _follow_up_note(fu)
        group = self._groups.get((fu.strategy, fu.symbol, fu.side, fu.timeframe))
        if not (self.execution.live and fu.kind is FollowUpKind.TP_HIT and fu.tp == 1 and group):
            return note
        # riserva: se il conto non ha ancora spostato la TP2 a breakeven, lo fa adesso
        lines = []
        for account in self.accounts:
            if account.name in group.accounts and account.executor:
                try:
                    res = await asyncio.to_thread(account.executor.breakeven, group.gid)
                    lines.append(f"🛡️ {account.name}: TP2 a breakeven" if res.get("moved")
                                 else f"⚠️ {account.name}: breakeven non spostato ({res.get('why')})")
                except BridgeError as e:
                    lines.append(f"⚠️ {account.name}: breakeven non spostato ({e})")
        return "\n".join([note, *lines])

    async def _signal_report(self, sig: Signal, channel: str, msg_date: datetime, received_at: datetime,
                             gid: str) -> str:
        head = f"📊 [{channel}] {sig.strategy} {sig.symbol} {_side(sig.side)}"
        levels = (f"Entry {_fmt(sig.entry)} · SL {_fmt(sig.sl)} · "
                  + " · ".join(f"TP{i} {_fmt(tp)}" for i, tp in enumerate(sig.tps, 1)))
        age = (received_at - msg_date).total_seconds()
        delay = f"⏱ ritardo {age:.1f}s"
        if self.dedup.is_duplicate(sig, msg_date):
            return f"{head}\n🔁 DUPLICATO di un segnale già ricevuto: ignorato\n{levels}"
        # i conti si gestiscono in parallelo: un conto lento o fermo non ritarda gli altri
        results = await asyncio.gather(*(self._account(sig, channel, a, age, gid) for a in self.accounts))
        opened = [a.name for a, (_, ok) in zip(self.accounts, results) if ok]
        if opened:
            self._groups[(sig.strategy, sig.symbol, sig.side, sig.timeframe)] = _Group(gid, opened)
        if self.execution.live:
            mode = f"ORDINI VERI · segnale {gid}"
            if self.execution.min_lot_validation:
                mode += " · validazione al lotto minimo"
        else:
            mode = "SOLO NOTIFICA, nessun ordine inviato"
        return "\n".join([head, levels, *(text for text, _ in results), f"{delay} · {mode}"])

    async def _account(self, sig: Signal, channel: str, account: Account, age: float, gid: str) -> tuple[str, bool]:
        """Sezione della notifica per il conto, e se sono state aperte posizioni."""
        broker_symbol = account.symbols.get(sig.symbol.upper())
        if broker_symbol is None:
            return f"▸ {account.name}\n⚠️ {sig.symbol} non è nella mappa dei simboli di {account.name} (config.yaml)", False
        title = f"▸ {account.name} → {broker_symbol}"
        try:
            md = await asyncio.to_thread(account.market, broker_symbol)
        except BridgeError as e:
            return f"{title}\n⚠️ MT5 non disponibile, lotti non calcolati: {e}", False

        ex = self.execution
        sl_dist = abs(sig.entry - sig.sl)
        direction = 1 if sig.side is Side.BUY else -1
        price = md.ask if sig.side is Side.BUY else md.bid
        moved = (price - sig.entry) * direction / sl_dist
        spread = _round_to_tick(md.ask - md.bid, md.spec.tick_size)
        lines = [(f"Prezzo ora {_fmt(price)}: {moved:+.2f}R verso {'il TP' if moved >= 0 else 'lo SL'} · "
                  f"spread {_fmt(spread)} ({spread / sl_dist:.0%} dello SL)") if price else "Prezzo ora: non disponibile"]

        # motivi per non aprire, nell'ordine in cui si controllano
        skip = None
        limit = self.spread_limits.get(channel)
        if not price:
            skip = "quotazione assente, spread non verificabile" if limit is not None else None
        elif limit is not None and spread / sl_dist * 100 > limit:
            skip = f"spread {spread / sl_dist:.0%} dello SL (massimo {limit:g}% per {channel})"
        elif moved > ex.max_moved_to_tp_r:
            skip = f"prezzo già mosso {moved:+.2f}R verso il TP (massimo {ex.max_moved_to_tp_r:g}R)"
        elif moved < -ex.max_moved_to_sl_r:
            skip = f"prezzo già mosso {moved:+.2f}R verso lo SL (massimo {ex.max_moved_to_sl_r:g}R)"
        if not skip and age > ex.max_signal_age_s:
            skip = f"segnale vecchio di {age:.0f}s (massimo {ex.max_signal_age_s:g}s)"
        if not skip and price and spread >= sl_dist:
            lines.append("⛔ spread più largo dello SL: la posizione verrebbe chiusa appena aperta")
        elif not skip and price and spread >= sl_dist / 2:
            lines.append("⚠️ spread alto: oltre metà dello SL")

        # il canale calcola i livelli sul bid, ma uno SHORT si chiude all'ask: SL e TP salgono di uno spread,
        # così scattano quando il bid raggiunge i livelli del segnale (deciso il 2026-11-27)
        sl, tps = sig.sl, sig.tps
        if sig.side is Side.SELL and spread > 0:
            tick = md.spec.tick_size
            sl = _round_to_tick(sig.sl + spread, tick)
            tps = tuple(_round_to_tick(tp + spread, tick) for tp in sig.tps)
            lines.append(f"↕️ livelli SHORT spostati di uno spread ({_fmt(spread)}): SL {_fmt(sl)} · "
                         + " · ".join(f"TP{i} {_fmt(tp)}" for i, tp in enumerate(tps, 1)))

        # il lotto si calcola sulla distanza reale tra il prezzo di entrata e lo SL effettivo
        entry = price if price and direction * (price - sl) > 0 else sig.entry
        try:
            plan = plan_lots(sig.side, [entry] * len(tps), sl, 1.0, md.spec,
                             md.balance, self.settings, md.open_risk)
        except InvalidSignal as e:
            return f"{title}\n⚠️ segnale incoerente: {e}", False

        if not skip and ex.live and account.executor:
            if not self.trading_enabled:
                skip = "interruttore su STOP (scrivi \"start\" nei Messaggi salvati per riattivare)"
            else:
                try:
                    day = await asyncio.to_thread(account.executor.day_pnl)
                    if day.loss_pct() >= ex.max_daily_loss_pct:
                        skip = (f"limite di perdita giornaliera raggiunto ({day.loss_pct():.1f}% "
                                f"su {ex.max_daily_loss_pct:g}%)")
                except BridgeError as e:
                    skip = f"perdita giornaliera non verificabile: {e}"

        if skip:
            lines.append(f"⛔ SCARTATO: {skip}")
        if plan.skipped:
            lines.append("Lotti: — SEGNALE SCARTATO")
        else:
            lines.append(("Lotti (non aperti): " if skip else "Lotti: ") + _lots(plan.lots))
        risk = ("Rischio: " + (f"{plan.risk_money:.2f} {md.currency} ({plan.risk_money / md.balance:.2%} del saldo "
                               f"{md.balance:.2f})" if not math.isnan(plan.risk_money) else "non calcolabile")
                + " · in essere " + ("non calcolabile" if md.open_risk is None else f"{md.open_risk:.2f}"))
        lines += [risk, f"ℹ️ {plan.reason}"]

        opened = False
        if ex.live and account.executor and not skip and not plan.skipped:
            volumes = [md.spec.volume_min if lot and ex.min_lot_validation else lot for lot in plan.lots]
            if ex.min_lot_validation:
                lines.append(f"🧪 validazione: inviato al lotto minimo {_lots(volumes)}")
            legs = [(v, tp) for v, tp in zip(volumes, tps) if v]
            deviation = max(1, int(0.1 * sl_dist / md.spec.tick_size))   # slippage massimo: 0.1R
            try:
                results = await asyncio.to_thread(account.executor.open, broker_symbol, sig.side.value, sl,
                                                  legs, gid, deviation)
                done = [r for r in results if r.ok]
                opened = bool(done)
                if done:
                    lines.append("✅ APERTO: " + " · ".join(
                        f"TP{r.leg} {r.volume:.2f} @ {_fmt(r.price)} (#{r.order})" for r in done))
                lines += [f"❌ TP{r.leg} rifiutato: {r.retcode} {r.message}" for r in results if not r.ok]
            except BridgeError as e:
                lines.append(f"❌ ordine non inviato: {e}")
        return "\n".join([title, *lines]), opened


def format_event(account: str, ev: dict) -> str:
    """Testo della notifica per un evento scritto dall'EA (chiusura o breakeven)."""
    where = f"[{account}] {ev.get('gid') or '?'} {ev.get('symbol', '')}".rstrip()
    if ev.get("type") == "closed":
        how = {"tp": " al TP", "sl": " allo SL"}.get(ev.get("reason"), "")
        return (f"🏁 {where} TP{ev.get('leg')} chiusa{how} a {_fmt(ev['price'])}: "
                f"{ev['profit']:+.2f} {ev.get('currency', '')}").rstrip()
    if ev.get("type") == "breakeven":
        if ev.get("ok"):
            return f"🛡️ {where}: TP2 spostata a breakeven ({ev.get('source')})"
        return f"⚠️ {where}: breakeven non riuscito ({ev.get('why')}), riprovo"
    return f"ℹ️ [{account}] evento {ev}"


def _follow_up_note(fu: FollowUp) -> str:
    what = {
        FollowUpKind.TP_HIT: f"TP{fu.tp} preso a {_fmt(fu.price)}" + (" (trade chiuso)" if fu.closed else ""),
        FollowUpKind.SL_HIT: f"SL preso a {_fmt(fu.price)}",
        FollowUpKind.BREAKEVEN: f"chiuso allo SL originale {_fmt(fu.price)} dopo il TP1 (pareggio)",
    }[fu.kind]
    icon = {FollowUpKind.TP_HIT: "✅", FollowUpKind.SL_HIT: "❌", FollowUpKind.BREAKEVEN: "⚪"}[fu.kind]
    return f"{icon} {fu.strategy} {fu.symbol} {_side(fu.side)}: {what}"


def _lots(lots) -> str:
    return " · ".join(f"TP{i} {lot:.2f}" if lot else f"TP{i} —" for i, lot in enumerate(lots, 1))


def _side(side: Side) -> str:
    return "LONG" if side is Side.BUY else "SHORT"


def _fmt(x: float) -> str:
    return f"{x:.10f}".rstrip("0").rstrip(".")


def _round_to_tick(x: float, tick: float) -> float:
    decimals = max(0, -math.floor(math.log10(tick)))
    return round(round(x / tick) * tick, decimals)
