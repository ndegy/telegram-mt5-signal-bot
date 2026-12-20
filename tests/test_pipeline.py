import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from signal_bot.bridge import BridgeError
from signal_bot.dedup import SignalDeduplicator
from signal_bot.models import SymbolSpec
from signal_bot.pipeline import Account, MarketData, Pipeline
from signal_bot.risk import RiskSettings

XAU = SymbolSpec("XAUUSD", tick_size=0.01, tick_value=1.0, volume_min=0.01, volume_step=0.01, volume_max=1000)
EURUSD = SymbolSpec("EURUSD", tick_size=0.00001, tick_value=1.0, volume_min=0.01, volume_step=0.01, volume_max=200)
T0 = datetime(2026, 11, 24, 7, 48, tzinfo=timezone.utc)

GOLD = ("📊 ACME ALPHA — 5m\nXAUUSD\n🟢 LONG\n\n🎯 ENTRY: 3553.95\n\n❌ SL: 3546.10\n\n"
        "✅ TP1: 3561.81  (1R)\n✅ TP2: 3569.66  (2R)")
EUR = ("📊 ACME ALPHA — 5m\nEURUSD\n🔴 SHORT\n\n🎯 ENTRY: 1.09839\n\n❌ SL: 1.09893\n\n"
       "✅ TP1: 1.09785  (1R)\n✅ TP2: 1.09731  (2R)")


def market(spec, bid, ask, balance=471.22, open_risk=0.0, currency="USD"):
    return MarketData(balance=balance, currency=currency, open_risk=open_risk, spec=spec, bid=bid, ask=ask)


SYMBOLS = {"XAUUSD": "XAUUSD", "EURUSD": "EURUSD"}


def make(market_fn, symbols=None, spread_limits=None, accounts=None):
    return Pipeline(
        settings=RiskSettings(),
        accounts=accounts or [Account("main", symbols if symbols is not None else SYMBOLS, market_fn)],
        dedup=SignalDeduplicator(),
        spread_limits=spread_limits or {},
    )


def run(pipeline, text, at=T0, received=None):
    return asyncio.run(pipeline.handle(text, "alpha", at, received or at + timedelta(seconds=1)))


def test_signal_report_with_lots():
    p = make(lambda sym: market(EURUSD, bid=1.09839, ask=1.09849, balance=10_000))
    report = run(p, EUR)
    # 1% di 10.000 = 100 $ su 2 posizioni; SHORT: SL spostato di uno spread -> 6.4 pips (64 $/lotto) -> 0.78
    assert "EURUSD SHORT" in report
    assert "TP1 0.78" in report and "TP2 0.78" in report
    assert "SOLO NOTIFICA" in report


def test_signal_report_shows_price_moved_and_spread():
    # SHORT a 1.09839, bid ora 1.09812: il prezzo è già sceso di 0.5R verso il TP
    p = make(lambda sym: market(EURUSD, bid=1.09812, ask=1.09822, balance=10_000))
    report = run(p, EUR)
    assert "+0.50R verso il TP" in report
    # spread 0.0001 su uno SL di 0.00054 = 19%
    assert "spread 0.0001 (19% dello SL)" in report


def test_signal_report_single_position_on_small_account():
    p = make(lambda sym: market(XAU, bid=3554.0, ask=3554.3))
    report = run(p, GOLD)
    assert "TP1 0.01" in report and "TP2 —" in report
    assert "una sola posizione" in report


def test_duplicate_signal_is_reported_once():
    p = make(lambda sym: market(XAU, bid=3554.0, ask=3554.3))
    run(p, GOLD)
    assert "DUPLICATO" in run(p, GOLD, at=T0 + timedelta(minutes=15))


def test_follow_up_is_a_short_note():
    p = make(lambda sym: pytest.fail("i follow-up non leggono MT5"))
    report = run(p, "✅ TP1 HIT — ACME ALPHA 5m XAUUSD\n🟢 LONG\nPrice: 3561.81  (1R)")
    assert report.startswith("✅ ALPHA XAUUSD LONG: TP1 preso a 3561.81")


def test_unrecognized_message_is_reported_with_text():
    p = make(lambda sym: pytest.fail("non deve leggere MT5"))
    report = run(p, "Oggi niente segnali, mercati chiusi")
    assert "NON RICONOSCIUTO" in report and "mercati chiusi" in report


def test_unknown_symbol_is_reported():
    p = make(lambda sym: pytest.fail("non deve leggere MT5"), symbols={})
    assert "non è nella mappa" in run(p, GOLD)


def test_mt5_unavailable_still_reports_the_signal():
    def broken(sym):
        raise BridgeError("nessuna risposta dall'EA in 5s")

    report = run(make(broken), GOLD)
    assert "XAUUSD LONG" in report and "MT5 non disponibile" in report


@pytest.mark.parametrize("bid, ask, warning", [
    (1.09839, 1.09849, None),                                   # spread 19% dello SL
    (1.09839, 1.09869, "⚠️ spread alto"),                        # 56%
    (1.09839, 1.09899, "⛔ spread più largo dello SL"),          # 111%
])
def test_spread_warning(bid, ask, warning):
    report = run(make(lambda sym: market(EURUSD, bid=bid, ask=ask, balance=10_000)), EUR)
    for w in ("⚠️ spread alto", "⛔ spread più largo dello SL"):
        assert (w in report) == (w == warning)


# --- filtro sullo spread per canale (deciso il 2026-11-24: alpha 30%, beta 50%) ---

def test_signal_within_spread_limit_is_kept():
    # spread 0.0001 su SL 0.00054 = 19% <= 30%
    report = run(make(lambda sym: market(EURUSD, bid=1.09839, ask=1.09849, balance=10_000),
                      spread_limits={"alpha": 30}), EUR)
    assert "SCARTATO" not in report
    assert "Lotti: TP1 0.78 · TP2 0.78" in report


def test_signal_over_spread_limit_is_skipped_but_lots_are_shown():
    # spread 0.0002 su SL 0.00054 = 37% > 30%
    report = run(make(lambda sym: market(EURUSD, bid=1.09839, ask=1.09859, balance=10_000),
                      spread_limits={"alpha": 30}), EUR)
    assert "⛔ SCARTATO: spread 37% dello SL (massimo 30% per alpha)" in report
    assert "Lotti (non aperti): TP1 0.67 · TP2 0.67" in report     # SL spostato: 74 tick
    assert "⚠️ spread alto" not in report


def test_spread_limit_is_per_channel():
    # lo stesso 37% va bene per un canale con limite 50%
    p = make(lambda sym: market(EURUSD, bid=1.09839, ask=1.09859, balance=10_000),
             spread_limits={"alpha": 30, "beta": 50})
    report = asyncio.run(p.handle(EUR, "beta", T0, T0))
    assert "SCARTATO" not in report


def test_spread_not_checkable_without_quotes():
    report = run(make(lambda sym: market(EURUSD, bid=0.0, ask=0.0, balance=10_000),
                      spread_limits={"alpha": 30}), EUR)
    assert "⛔ SCARTATO: quotazione assente, spread non verificabile" in report


# --- più conti (deciso il 2026-11-25): ogni conto calcola i suoi lotti ---------

def test_each_account_has_its_own_section_lots_and_currency():
    p = make(None, accounts=[
        Account("main", SYMBOLS, lambda sym: market(EURUSD, 1.09839, 1.09849, balance=10_000)),
        Account("alt", SYMBOLS, lambda sym: market(EURUSD, 1.09839, 1.09849, balance=5_000, currency="EUR")),
    ])
    report = run(p, EUR)
    main, alt = report.split("▸ main")[1].split("▸ alt")
    assert "TP1 0.78 · TP2 0.78" in main and "USD" in main
    assert "TP1 0.39 · TP2 0.39" in alt and "EUR" in alt
    assert report.count("SOLO NOTIFICA") == 1


def test_spread_filter_is_evaluated_per_account():
    p = make(None, spread_limits={"alpha": 30}, accounts=[
        Account("main", SYMBOLS, lambda sym: market(EURUSD, 1.09839, 1.09867, balance=10_000)),   # 52%
        Account("alt", SYMBOLS, lambda sym: market(EURUSD, 1.09839, 1.09852, balance=10_000)),  # 24%
    ])
    main, alt = run(p, EUR).split("▸ main")[1].split("▸ alt")
    assert "⛔ SCARTATO" in main
    assert "SCARTATO" not in alt and "Lotti: TP1" in alt


def test_account_uses_its_own_symbol_names():
    seen = []

    def alt_market(sym):
        seen.append(sym)
        return market(XAU, 3554.0, 3554.3)

    p = make(None, accounts=[Account("alt", {"XAUUSD": "GOLD"}, alt_market)])
    assert "▸ alt → GOLD" in run(p, GOLD)
    assert seen == ["GOLD"]


def test_one_account_down_does_not_block_the_other():
    def broken(sym):
        raise BridgeError("nessuna risposta dall'EA in 5s")

    p = make(None, accounts=[
        Account("main", SYMBOLS, broken),
        Account("alt", SYMBOLS, lambda sym: market(EURUSD, 1.09839, 1.09849, balance=10_000)),
    ])
    main, alt = run(p, EUR).split("▸ main")[1].split("▸ alt")
    assert "MT5 non disponibile" in main
    assert "Lotti: TP1 0.78" in alt


def test_accounts_are_read_in_parallel():
    import threading
    barrier = threading.Barrier(2, timeout=2)   # va in timeout se le letture fossero in sequenza

    def slow(sym):
        barrier.wait()
        return market(EURUSD, 1.09839, 1.09849, balance=10_000)

    p = make(None, accounts=[Account("main", SYMBOLS, slow), Account("alt", SYMBOLS, slow)])
    assert run(p, EUR).count("Lotti: TP1 0.78") == 2


# --- esecuzione (decisa il 2026-11-25) -------------------------------------------
from signal_bot.pipeline import DayPnl, ExecSettings, LegResult, format_event


class FakeExecutor:
    def __init__(self, legs_ok=(True, True), day=DayPnl(10_000, 0.0, 0.0), fail=None):
        self.opened, self.breakevens = [], []
        self.legs_ok, self.day, self.fail = legs_ok, day, fail

    def open(self, symbol, side, sl, legs, gid, deviation):
        if self.fail:
            raise BridgeError(self.fail)
        self.opened.append(dict(symbol=symbol, side=side, sl=sl, legs=legs, gid=gid, deviation=deviation))
        return [LegResult(i, ok, 10009 if ok else 10019, "done" if ok else "No money", 1000 + i, price=1.09839, volume=v)
                for (i, (v, tp)), ok in zip(enumerate(legs, 1), self.legs_ok)]

    def breakeven(self, gid):
        self.breakevens.append(gid)
        return {"moved": True, "why": ""}

    def day_pnl(self):
        return self.day


LIVE = ExecSettings(live=True, min_lot_validation=False)


def live(executor, bid=1.09839, ask=1.09849, balance=10_000, settings=LIVE, name="main"):
    acc = Account(name, SYMBOLS, lambda sym: market(EURUSD, bid, ask, balance=balance), executor)
    return Pipeline(RiskSettings(), [acc], SignalDeduplicator(), {"alpha": 30}, settings)


def live_run(p, text=EUR, age=1.0, msg_id=3384):
    return asyncio.run(p.handle(text, "alpha", T0, T0 + timedelta(seconds=age), msg_id=msg_id))


def test_read_only_mode_never_sends():
    ex = FakeExecutor()
    p = live(ex, settings=ExecSettings(live=False))
    report = live_run(p)
    assert ex.opened == [] and "SOLO NOTIFICA" in report and "Lotti: TP1 0.78 · TP2 0.78" in report


def test_live_mode_sends_two_legs_with_signal_levels():
    ex = FakeExecutor()
    report = live_run(live(ex))
    # SHORT: SL e TP spostati di uno spread (0.0001)
    assert ex.opened == [dict(symbol="EURUSD", side="sell", sl=1.09903, legs=[(0.78, 1.09795), (0.78, 1.09741)],
                              gid="a3384", deviation=5)]
    assert "✅ APERTO" in report and "#1001" in report and "#1002" in report
    assert "SOLO NOTIFICA" not in report and "ORDINI VERI" in report


def test_single_position_sends_only_tp1():
    ex = FakeExecutor()
    acc = Account("main", SYMBOLS, lambda sym: market(XAU, 3553.95, 3554.10), ex)
    p = Pipeline(RiskSettings(), [acc], SignalDeduplicator(), {}, LIVE)
    asyncio.run(p.handle(GOLD, "alpha", T0, T0, msg_id=7))
    assert ex.opened[0]["legs"] == [(0.01, 3561.81)]


def test_lots_use_the_real_distance_from_current_price():
    # SHORT, bid 1.09849, SL spostato a 1.09896: 47 tick invece di 54 -> 50 $ / 47 $ = 1.06 lotti
    ex = FakeExecutor()
    live_run(live(ex, bid=1.09849, ask=1.09852))
    assert [v for v, _ in ex.opened[0]["legs"]] == [1.06, 1.06]


def test_min_lot_validation_overrides_volumes():
    ex = FakeExecutor()
    report = live_run(live(ex, settings=ExecSettings(live=True, min_lot_validation=True)))
    assert [v for v, _ in ex.opened[0]["legs"]] == [0.01, 0.01]
    assert "validazione" in report


@pytest.mark.parametrize("bid, reason", [
    (1.09820, "già mosso +0.35R verso il TP"),     # SHORT: prezzo sceso di 0.35R
    (1.09868, "già mosso -0.54R verso lo SL"),     # prezzo salito di 0.54R
])
def test_price_moved_too_much_is_skipped(bid, reason):
    ex = FakeExecutor()
    report = live_run(live(ex, bid=bid, ask=bid + 0.00005))
    assert ex.opened == [] and reason in report and "⛔ SCARTATO" in report


def test_old_signal_is_skipped():
    ex = FakeExecutor()
    report = live_run(live(ex), age=25)
    assert ex.opened == [] and "segnale vecchio di 25s" in report


def test_kill_switch_stops_sending():
    ex = FakeExecutor()
    p = live(ex)
    p.trading_enabled = False
    report = live_run(p)
    assert ex.opened == [] and "STOP" in report


def test_daily_loss_limit_stops_sending():
    # inizio giornata 10.000, persi 250 realizzati + 60 aperti = 3.1% > 3%
    ex = FakeExecutor(day=DayPnl(balance=9_750, realized=-250, floating=-60))
    report = live_run(live(ex, balance=9_750))
    assert ex.opened == [] and "perdita giornaliera" in report


def test_rejected_leg_is_reported():
    ex = FakeExecutor(legs_ok=(True, False))
    report = live_run(live(ex))
    assert "TP2 rifiutato: 10019 No money" in report


def test_executor_error_is_reported():
    report = live_run(live(FakeExecutor(fail="segnale a3384 già eseguito su questo conto")))
    assert "❌ ordine non inviato: segnale a3384 già eseguito" in report


def test_tp1_follow_up_triggers_breakeven_on_accounts_where_it_was_opened():
    ex = FakeExecutor()
    p = live(ex)
    live_run(p)
    note = live_run(p, "✅ TP1 HIT — ACME ALPHA 5m EURUSD\n🔴 SHORT\nPrice: 1.09785  (1R)")
    assert ex.breakevens == ["a3384"] and "main" in note


def test_tp1_follow_up_without_open_trade_does_nothing():
    ex = FakeExecutor()
    live_run(live(ex), "✅ TP1 HIT — ACME ALPHA 5m EURUSD\n🔴 SHORT\nPrice: 1.09785  (1R)")
    assert ex.breakevens == []


def test_format_events():
    closed = {"type": "closed", "gid": "a3384", "leg": 1, "symbol": "EURUSD", "reason": "tp",
              "price": 1.09785, "profit": 4.97, "currency": "USD"}
    assert format_event("main", closed) == "🏁 [main] a3384 EURUSD TP1 chiusa al TP a 1.09785: +4.97 USD"
    be = {"type": "breakeven", "gid": "a3384", "ok": True, "why": "", "source": "TP1 del conto", "symbol": "EURUSD"}
    assert format_event("main", be) == "🛡️ [main] a3384 EURUSD: TP2 spostata a breakeven (TP1 del conto)"
    fail = {**be, "ok": False, "why": "prezzo non abbastanza oltre l'apertura"}
    assert "⚠️ [main] a3384 EURUSD: breakeven non riuscito" in format_event("main", fail)


# --- SHORT: livelli spostati di uno spread (deciso il 2026-11-27) ------------------
# Il canale calcola i livelli sul bid; uno SHORT si chiude all'ask: SL e TP salgono dello spread
# perché scattino quando il bid raggiunge i livelli del segnale.

def test_short_levels_are_shifted_by_the_spread():
    ex = FakeExecutor()
    report = live_run(live(ex, bid=1.09839, ask=1.09849))          # spread 0.0001
    order = ex.opened[0]
    assert order["sl"] == 1.09903
    assert [tp for _, tp in order["legs"]] == [1.09795, 1.09741]
    # rischio sulla distanza vera: 1.09839 -> 1.09903 = 64 tick, 50 $ / 64 $ = 0.78 lotti
    assert [v for v, _ in order["legs"]] == [0.78, 0.78]
    assert "SHORT spostati di uno spread (0.0001): SL 1.09903 · TP1 1.09795 · TP2 1.09741" in report


def test_long_levels_are_not_shifted():
    ex = FakeExecutor()
    acc = Account("main", SYMBOLS, lambda sym: market(XAU, 3553.65, 3553.95), ex)
    p = Pipeline(RiskSettings(), [acc], SignalDeduplicator(), {}, LIVE)
    report = asyncio.run(p.handle(GOLD, "alpha", T0, T0, msg_id=7))
    assert ex.opened[0]["sl"] == 3546.10 and ex.opened[0]["legs"] == [(0.01, 3561.81)]
    assert "spostati" not in report


def test_spread_filter_still_uses_signal_levels():
    # spread 0.0002 su SL 0.00054 = 37% > 30%: scartato anche se lo SL spostato sarebbe più largo
    ex = FakeExecutor()
    live_run(live(ex, bid=1.09839, ask=1.09859))
    assert ex.opened == []
