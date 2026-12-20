import pytest

from signal_bot.config import load_config
from signal_bot.risk import RiskSettings
from signal_bot.session import ask_risk_settings


def scripted(*answers):
    it = iter(answers)
    prompts = []

    def fake_input(prompt):
        prompts.append(prompt)
        return next(it)

    return fake_input, prompts


def test_enter_keeps_defaults():
    fake_input, _ = scripted("", "", "s")
    settings = ask_risk_settings(RiskSettings(), fake_input, print=lambda *_: None)
    assert settings == RiskSettings(risk_pct=1.0, max_total_risk_pct=3.0)


def test_custom_values_accept_comma_decimal():
    fake_input, _ = scripted("1,5", "4", "s")
    settings = ask_risk_settings(RiskSettings(), fake_input, print=lambda *_: None)
    assert settings == RiskSettings(risk_pct=1.5, max_total_risk_pct=4.0)


def test_invalid_value_is_asked_again():
    fake_input, prompts = scripted("abc", "-1", "2", "1", "5", "s")
    settings = ask_risk_settings(RiskSettings(), fake_input, print=lambda *_: None)
    # "1" come tetto è < 2% di rischio: va richiesto
    assert settings == RiskSettings(risk_pct=2.0, max_total_risk_pct=5.0)
    assert len(prompts) == 6


def test_not_confirmed_aborts():
    fake_input, _ = scripted("", "", "n")
    with pytest.raises(SystemExit):
        ask_risk_settings(RiskSettings(), fake_input, print=lambda *_: None)


def test_load_config_with_multiple_channels(tmp_path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("""
telegram:
  api_id: 123
  api_hash: abc
  channels:
    - name: sala-1
      chat: "@salasegnali"
    - name: sala-2
      chat: -1001234567890
    - name: alpha
      chat: "My Signals Room"
      topic: Alpha
risk:
  risk_pct: 1
  max_total_risk_pct: 3
symbols:
  GOLD: XAUUSD
  EURUSD: EURUSD
""")
    cfg = load_config(cfg_file)
    assert [c.name for c in cfg.channels] == ["sala-1", "sala-2", "alpha"]
    assert cfg.channels[1].chat == -1001234567890
    assert cfg.channels[1].topic is None
    assert cfg.channels[2].topic == "Alpha"
    assert cfg.risk == RiskSettings(1.0, 3.0)
    assert cfg.symbols["GOLD"] == "XAUUSD"


def test_load_config_requires_at_least_one_channel(tmp_path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("telegram: {api_id: 1, api_hash: x, channels: []}\n")
    with pytest.raises(ValueError, match="canale"):
        load_config(cfg_file)


def test_channels_optional_for_login(tmp_path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("telegram: {api_id: 1, api_hash: x}\n")
    assert load_config(cfg_file, require_channels=False).channels == ()


def test_prompt_keeps_min_lot_thresholds_from_config():
    fake_input, _ = scripted("2", "", "s")
    defaults = RiskSettings(min_lot_max_risk_pct=1.2, single_min_lot_max_risk_pct=1.8)
    settings = ask_risk_settings(defaults, fake_input, print=lambda *_: None)
    assert (settings.risk_pct, settings.min_lot_max_risk_pct, settings.single_min_lot_max_risk_pct) == (2.0, 1.2, 1.8)


def test_channel_spread_limit(tmp_path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("""
telegram:
  api_id: 1
  api_hash: x
  channels:
    - {name: alpha, chat: -100, topic: 2, max_spread_pct_of_sl: 30}
    - {name: beta, chat: -100, topic: 3}
""")
    cfg = load_config(cfg_file)
    assert [c.max_spread_pct_of_sl for c in cfg.channels] == [30.0, None]


def test_brokers_inherit_main_symbol_map(tmp_path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("""
telegram: {api_id: 1, api_hash: x, channels: [{name: alpha, chat: -100}]}
symbols: {EURUSD: EURUSD, NDQ100: NAS100}
brokers:
  main: {prefix: ~/.mt5}
  alt: {prefix: ~/.mt5-alt, symbols: {NDQ100: USTEC}}
""")
    cfg = load_config(cfg_file)
    assert cfg.brokers["main"].symbols == {"EURUSD": "EURUSD", "NDQ100": "NAS100"}
    assert cfg.brokers["alt"].symbols == {"EURUSD": "EURUSD", "NDQ100": "USTEC"}
    assert cfg.brokers["alt"].prefix == "~/.mt5-alt"


# --- scelta dei conti all'avvio ------------------------------------------------
from signal_bot.session import ask_accounts


@pytest.mark.parametrize("answer, chosen", [
    ("", ["main"]),                 # Invio: default da config
    ("1", ["main"]),
    ("2", ["alt"]),
    ("3", ["main", "alt"]),      # ultima opzione: tutti
    ("entrambi", ["main", "alt"]),
    ("alt", ["alt"]),
    (" Main , alt ", ["main", "alt"]),
])
def test_ask_accounts(answer, chosen):
    fake_input, _ = scripted(answer)
    assert ask_accounts(["main", "alt"], ["main"], fake_input, print=lambda *_: None) == chosen


def test_ask_accounts_repeats_on_invalid_answer():
    fake_input, prompts = scripted("9", "pippo", "2")
    assert ask_accounts(["main", "alt"], ["main"], fake_input, print=lambda *_: None) == ["alt"]
    assert len(prompts) == 3


def test_single_account_is_not_asked():
    fake_input, prompts = scripted()
    assert ask_accounts(["main"], ["main"], fake_input, print=lambda *_: None) == ["main"]
    assert prompts == []


def test_default_brokers_from_config(tmp_path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("""
telegram: {api_id: 1, api_hash: x, channels: [{name: alpha, chat: -100}]}
symbols: {EURUSD: EURUSD}
brokers:
  main: {prefix: ~/.mt5}
  alt: {prefix: ~/.mt5-alt}
default_brokers: [alt]
""")
    assert load_config(cfg_file).default_brokers == ("alt",)


def test_without_brokers_section_there_is_one_default_account(tmp_path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("telegram: {api_id: 1, api_hash: x, channels: [{name: alpha, chat: -100}]}\nsymbols: {EURUSD: EURUSD}\n")
    cfg = load_config(cfg_file)
    assert list(cfg.brokers) == ["mt5"] and cfg.brokers["mt5"].prefix == "~/.mt5"
    assert cfg.default_brokers == ("mt5",)


# --- modalità: sola lettura o ordini veri ----------------------------------------
from signal_bot.pipeline import ExecSettings
from signal_bot.session import ask_mode


def test_mode_default_is_read_only():
    fake_input, _ = scripted("")
    assert ask_mode(ExecSettings(), fake_input, print=lambda *_: None).live is False


def test_live_mode_needs_explicit_confirmation_and_asks_validation():
    fake_input, _ = scripted("2", "ORDINI VERI", "")
    s = ask_mode(ExecSettings(), fake_input, print=lambda *_: None)
    assert s.live and s.min_lot_validation          # Invio = validazione al lotto minimo


def test_live_mode_with_full_lots():
    fake_input, _ = scripted("2", "ordini veri", "n")
    s = ask_mode(ExecSettings(), fake_input, print=lambda *_: None)
    assert s.live and not s.min_lot_validation


def test_wrong_confirmation_falls_back_to_read_only():
    fake_input, _ = scripted("2", "si")
    assert ask_mode(ExecSettings(), fake_input, print=lambda *_: None).live is False


def test_execution_settings_from_config(tmp_path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("""
telegram: {api_id: 1, api_hash: x, channels: [{name: alpha, chat: -100}]}
execution: {max_signal_age_s: 15, max_moved_to_tp_r: 0.2, max_daily_loss_pct: 2}
""")
    ex = load_config(cfg_file).execution
    assert (ex.max_signal_age_s, ex.max_moved_to_tp_r, ex.max_moved_to_sl_r, ex.max_daily_loss_pct) == (15, 0.2, 0.5, 2)
    assert ex.live is False
