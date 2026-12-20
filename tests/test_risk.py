import pytest

from signal_bot.models import Exposure, Side, SymbolSpec
from signal_bot.risk import (
    InvalidSignal,
    RiskSettings,
    exposure_risk,
    open_risk,
    plan_lots,
)

# Conto in USD. EURUSD: 1 lotto = 100.000, tick 0.00001 = 1 $.
EURUSD = SymbolSpec("EURUSD", tick_size=0.00001, tick_value=1.0,
                    volume_min=0.01, volume_step=0.01, volume_max=100.0)
# XAUUSD: 1 lotto = 100 oz, tick 0.01 = 1 $.
XAUUSD = SymbolSpec("XAUUSD", tick_size=0.01, tick_value=1.0,
                    volume_min=0.01, volume_step=0.01, volume_max=50.0)
SPECS = {"EURUSD": EURUSD, "XAUUSD": XAUUSD}

DEFAULT = RiskSettings(risk_pct=1.0, max_total_risk_pct=3.0)


# --- rischio di posizioni e ordini già sul conto ---------------------------

def test_exposure_risk_buy():
    # 0.5 lotti, 20 pips di SL -> 200 tick * 1 $ * 0.5 = 100 $
    exp = Exposure("EURUSD", Side.BUY, volume=0.5, price=1.1000, sl=1.0980)
    assert exposure_risk(exp, EURUSD) == pytest.approx(100.0)


def test_exposure_risk_sell():
    exp = Exposure("XAUUSD", Side.SELL, volume=0.2, price=2000.0, sl=2005.0)
    assert exposure_risk(exp, XAUUSD) == pytest.approx(100.0)


def test_exposure_at_breakeven_has_no_risk():
    exp = Exposure("EURUSD", Side.BUY, volume=1.0, price=1.1000, sl=1.1000)
    assert exposure_risk(exp, EURUSD) == 0.0


def test_exposure_with_sl_in_profit_has_no_risk():
    exp = Exposure("EURUSD", Side.SELL, volume=1.0, price=1.1000, sl=1.0950)
    assert exposure_risk(exp, EURUSD) == 0.0


def test_exposure_without_sl_is_not_computable():
    exp = Exposure("EURUSD", Side.BUY, volume=1.0, price=1.1000, sl=None)
    assert exposure_risk(exp, EURUSD) is None


def test_open_risk_sums_positions_and_pending_orders():
    exps = [
        Exposure("EURUSD", Side.BUY, 0.5, 1.1000, 1.0980),              # 100
        Exposure("XAUUSD", Side.SELL, 0.1, 2000.0, 2005.0, pending=True),  # 50
    ]
    assert open_risk(exps, SPECS) == pytest.approx(150.0)


def test_open_risk_unknown_if_any_exposure_has_no_sl():
    exps = [
        Exposure("EURUSD", Side.BUY, 0.5, 1.1000, 1.0980),
        Exposure("EURUSD", Side.BUY, 0.5, 1.1000, None),
    ]
    assert open_risk(exps, SPECS) is None


def test_open_risk_unknown_if_symbol_spec_missing():
    exps = [Exposure("GER40", Side.BUY, 1.0, 18000.0, 17950.0)]
    assert open_risk(exps, SPECS) is None


# --- calcolo lotti del nuovo segnale ---------------------------------------

def test_single_entry_full_size():
    # 1% di 10.000 = 100 $; 20 pips = 200 $/lotto -> 0.50
    plan = plan_lots(Side.SELL, [1.1000], sl=1.1020, size_factor=1.0,
                     spec=EURUSD, balance=10_000, settings=DEFAULT, open_risk=0.0)
    assert plan.lots == (0.50,)
    assert not plan.min_lot_fallback


def test_gold_single_entry():
    # 5 $ di SL = 500 tick = 500 $/lotto -> 100/500 = 0.20
    plan = plan_lots(Side.BUY, [2000.0], sl=1995.0, size_factor=1.0,
                     spec=XAUUSD, balance=10_000, settings=DEFAULT, open_risk=0.0)
    assert plan.lots == (0.20,)


def test_double_entry_full_size_splits_the_risk_of_the_whole_signal():
    # l'1% vale per il segnale intero: 50 $ per entry, ognuno sul proprio SL
    # entry1 30 pips -> 50/300 = 0.166 -> 0.16 ; entry2 20 pips -> 50/200 = 0.25
    plan = plan_lots(Side.SELL, [1.1000, 1.1010], sl=1.1030, size_factor=1.0,
                     spec=EURUSD, balance=10_000, settings=DEFAULT, open_risk=0.0)
    assert plan.lots == (0.16, 0.25)
    assert plan.risk_money == pytest.approx(98.0)


def test_double_entry_half_size():
    # metà size: 0.5% del segnale, 25 $ per entry
    # entry1 25/300 = 0.083 -> 0.08 ; entry2 25/200 = 0.125 -> 0.12
    plan = plan_lots(Side.SELL, [1.1000, 1.1010], sl=1.1030, size_factor=0.5,
                     spec=EURUSD, balance=10_000, settings=DEFAULT, open_risk=0.0)
    assert plan.lots == (0.08, 0.12)


def test_lots_are_rounded_down_never_above_risk():
    # 100 / 300 = 0.3333 -> 0.33 (mai 0.34)
    plan = plan_lots(Side.SELL, [1.1000], sl=1.1030, size_factor=1.0,
                     spec=EURUSD, balance=10_000, settings=DEFAULT, open_risk=0.0)
    assert plan.lots == (0.33,)


def test_open_positions_reduce_risk_to_remaining_cap():
    # tetto 3% = 300 $, già in essere 250 $ -> restano 50 $ -> 0.25 lotti
    plan = plan_lots(Side.SELL, [1.1000], sl=1.1020, size_factor=1.0,
                     spec=EURUSD, balance=10_000, settings=DEFAULT, open_risk=250.0)
    assert plan.lots == (0.25,)
    assert plan.risk_money == pytest.approx(50.0)
    assert not plan.min_lot_fallback


def test_open_positions_below_cap_do_not_reduce_risk():
    plan = plan_lots(Side.SELL, [1.1000], sl=1.1020, size_factor=1.0,
                     spec=EURUSD, balance=10_000, settings=DEFAULT, open_risk=200.0)
    assert plan.lots == (0.50,)


def test_cap_exhausted_opens_min_lot():
    plan = plan_lots(Side.SELL, [1.1000], sl=1.1020, size_factor=1.0,
                     spec=EURUSD, balance=10_000, settings=DEFAULT, open_risk=300.0)
    assert plan.lots == (0.01,)
    assert plan.min_lot_fallback


def test_remaining_cap_is_split_proportionally_between_entries():
    # desiderato 50+50 = 100 $, disponibili 50 $ -> ogni entry a metà
    # entry1 30 pips: 25/300 = 0.083 -> 0.08 ; entry2 20 pips: 25/200 = 0.125 -> 0.12
    plan = plan_lots(Side.SELL, [1.1000, 1.1010], sl=1.1030, size_factor=1.0,
                     spec=EURUSD, balance=10_000, settings=DEFAULT, open_risk=250.0)
    assert plan.lots == (0.08, 0.12)


def test_unknown_open_risk_opens_min_lot():
    plan = plan_lots(Side.SELL, [1.1000], sl=1.1020, size_factor=1.0,
                     spec=EURUSD, balance=10_000, settings=DEFAULT, open_risk=None)
    assert plan.lots == (0.01,)
    assert plan.min_lot_fallback
    assert "senza SL" in plan.reason


def test_signal_without_sl_opens_min_lot():
    plan = plan_lots(Side.BUY, [1.1000, 1.0990], sl=None, size_factor=1.0,
                     spec=EURUSD, balance=10_000, settings=DEFAULT, open_risk=0.0)
    assert plan.lots == (0.01, 0.01)
    assert plan.min_lot_fallback


def test_computed_lot_below_min_falls_back_to_min_lot():
    # conto piccolo: 1% di 100 = 1 $ su 20 pips -> 0.005 -> sotto il minimo
    plan = plan_lots(Side.SELL, [1.1000], sl=1.1020, size_factor=1.0,
                     spec=EURUSD, balance=100, settings=DEFAULT, open_risk=0.0)
    assert plan.lots == (0.01,)
    assert plan.min_lot_fallback


def test_lot_is_capped_at_volume_max():
    plan = plan_lots(Side.SELL, [1.1000], sl=1.10001, size_factor=1.0,
                     spec=EURUSD, balance=10_000_000, settings=DEFAULT, open_risk=0.0)
    assert plan.lots == (100.0,)


def test_custom_risk_pct():
    settings = RiskSettings(risk_pct=1.5, max_total_risk_pct=3.0)
    plan = plan_lots(Side.SELL, [1.1000], sl=1.1020, size_factor=1.0,
                     spec=EURUSD, balance=10_000, settings=settings, open_risk=0.0)
    assert plan.lots == (0.75,)


@pytest.mark.parametrize("side, entry, sl", [
    (Side.BUY, 1.1000, 1.1020),
    (Side.SELL, 1.1000, 1.0980),
    (Side.BUY, 1.1000, 1.1000),
])
def test_sl_on_wrong_side_is_rejected(side, entry, sl):
    with pytest.raises(InvalidSignal):
        plan_lots(side, [entry], sl=sl, size_factor=1.0,
                  spec=EURUSD, balance=10_000, settings=DEFAULT, open_risk=0.0)


@pytest.mark.parametrize("risk_pct, cap", [(0, 3), (-1, 3), (2, 1), (1, 0)])
def test_invalid_settings_rejected(risk_pct, cap):
    with pytest.raises(ValueError):
        RiskSettings(risk_pct=risk_pct, max_total_risk_pct=cap)


# --- conto piccolo: scala del lotto minimo (deciso il 2026-11-24) -----------
# Saldo reale 471.22 USD. Due posizioni (TP1, TP2) con lo stesso entry.

BAL = 471.22
ETHUSD = SymbolSpec("ETHUSD", tick_size=0.01, tick_value=1.0, volume_min=0.01, volume_step=0.01, volume_max=1000)


def two_positions(entry, sl, spec, balance=BAL, open_risk=0.0, side=Side.BUY):
    return plan_lots(side, [entry, entry], sl=sl, size_factor=1.0, spec=spec,
                     balance=balance, settings=DEFAULT, open_risk=open_risk)


def test_small_account_normal_sizing_when_lots_fit():
    # EURUSD 7 pips: 2.36 $ per posizione / 70 $ per lotto = 0.033 -> 0.03
    plan = two_positions(1.1000, 1.0993, EURUSD)
    assert plan.lots == (0.03, 0.03)
    assert not plan.min_lot_fallback and not plan.skipped


def test_two_min_lots_when_total_within_1_5_pct():
    # XAUUSD SL 3 $: 0.01 lotti = 3 $ ciascuna, 6 $ in tutto = 1.27% <= 1.5%
    plan = two_positions(3600.0, 3597.0, XAUUSD)
    assert plan.lots == (0.01, 0.01)
    assert plan.min_lot_fallback
    assert plan.risk_money == pytest.approx(6.0)


def test_single_min_lot_with_tp1_when_two_would_exceed_1_5_pct():
    # XAUUSD SL 8.10 $: 0.01 = 8.10 $ (1.72%); due = 3.44% > 1.5% -> solo la prima (TP1)
    plan = two_positions(3600.0, 3591.9, XAUUSD)
    assert plan.lots == (0.01, 0.0)
    assert plan.risk_money == pytest.approx(8.10)
    assert "una sola posizione" in plan.reason


def test_signal_skipped_when_even_one_min_lot_exceeds_2_pct():
    # ETHUSD SL 20 $: 0.01 lotti = 20 $ = 4.2% del saldo
    plan = two_positions(1800.0, 1780.0, ETHUSD)
    assert plan.lots == (0.0, 0.0)
    assert plan.skipped
    assert plan.risk_money == 0.0
    assert "scartato" in plan.reason


def test_ladder_also_applies_when_cap_is_exhausted():
    plan = two_positions(1800.0, 1780.0, ETHUSD, open_risk=BAL * 0.03)
    assert plan.skipped


def test_ladder_also_applies_when_open_risk_unknown():
    plan = two_positions(3600.0, 3591.9, XAUUSD, open_risk=None)
    assert plan.lots == (0.01, 0.0)
