"""Impostazioni scelte a inizio sessione."""

import builtins
import dataclasses

from .pipeline import ExecSettings
from .risk import RiskSettings


def ask_risk_settings(defaults: RiskSettings, input=builtins.input, print=builtins.print) -> RiskSettings:
    """Chiede % di rischio per operazione e tetto totale; Invio mantiene il default."""
    risk_pct = _ask_pct(f"Rischio per operazione % [{defaults.risk_pct:g}]: ", defaults.risk_pct, input, print)
    cap_default = max(defaults.max_total_risk_pct, risk_pct)
    while True:
        cap = _ask_pct(f"Tetto di rischio totale % [{cap_default:g}]: ", cap_default, input, print)
        if cap >= risk_pct:
            break
        print(f"Il tetto deve essere almeno {risk_pct:g}%.")
    answer = input(f"Rischio {risk_pct:g}% per operazione, tetto {cap:g}%. Confermi? [s/n]: ").strip().lower()
    if answer not in ("s", "si", "sì", "y"):
        raise SystemExit("Sessione annullata.")
    return dataclasses.replace(defaults, risk_pct=risk_pct, max_total_risk_pct=cap)


def _ask_pct(prompt, default, input, print) -> float:
    while True:
        raw = input(prompt).strip().replace(",", ".")
        if not raw:
            return default
        try:
            value = float(raw)
        except ValueError:
            print("Inserisci un numero, es. 1 o 0,5.")
            continue
        if value <= 0:
            print("Il valore deve essere maggiore di zero.")
            continue
        return value


def ask_accounts(available: list[str], default: list[str], input=builtins.input, print=builtins.print) -> list[str]:
    """Su quali conti operare: un numero, un nome, più nomi separati da virgola o "entrambi"/"tutti"."""
    if len(available) == 1:
        return list(available)
    every = "entrambi" if len(available) == 2 else "tutti"
    options = [*available, every]
    menu = "  ".join(f"{i}) {name}" for i, name in enumerate(options, 1))
    while True:
        raw = input(f"Conti su cui operare: {menu} [{', '.join(default)}]: ").strip().lower()
        if not raw:
            return list(default)
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            raw = options[int(raw) - 1]
        if raw in ("entrambi", "tutti"):
            return list(available)
        names = [n.strip() for n in raw.split(",") if n.strip()]
        if names and all(n in available for n in names):
            return [n for n in available if n in names]
        print(f"Scelta non valida: indica un numero da 1 a {len(options)} o i nomi dei conti.")


def ask_mode(defaults: ExecSettings, input=builtins.input, print=builtins.print) -> ExecSettings:
    """Sola lettura (default) oppure ordini veri, che vanno confermati scrivendo ORDINI VERI."""
    raw = input("Modalità: 1) sola lettura  2) ORDINI VERI [1]: ").strip()
    if raw != "2":
        return dataclasses.replace(defaults, live=False)
    if input("Gli ordini verranno inviati ai conti reali. Scrivi ORDINI VERI per confermare: ").strip().upper() != "ORDINI VERI":
        print("Conferma non valida: avvio in sola lettura.")
        return dataclasses.replace(defaults, live=False)
    validation = input("Validazione: ordini al lotto minimo invece dei lotti calcolati? [S/n]: ").strip().lower()
    return dataclasses.replace(defaults, live=True, min_lot_validation=validation not in ("n", "no"))
