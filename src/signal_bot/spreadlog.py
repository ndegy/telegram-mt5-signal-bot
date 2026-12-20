"""Registra ogni N secondi lo spread degli strumenti su più broker, per confrontarli nelle stesse ore.

  .venv/bin/python -m signal_bot.spreadlog                 registra (Ctrl+C per fermare) in logs/spreads.csv
  .venv/bin/python -m signal_bot.spreadlog --report        riepilogo per broker, strumento e sessione

I broker sono quelli della sezione `brokers` di config.yaml.
"""

import argparse
import csv
import statistics
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .bridge import BridgeError, MT5Bridge, files_dir_for
from .config import load_config
from .tg import PROJECT_DIR

LOG_FILE = PROJECT_DIR / "logs" / "spreads.csv"
FIELDS = ["time_utc", "broker", "symbol", "broker_symbol", "bid", "ask", "spread"]
# sessioni in ora UTC (inverno): Asia 00-07, Londra 07-12, Londra+New York 12-16, New York 16-21, chiusura 21-24
SESSIONS = [(0, "Asia"), (7, "Londra"), (12, "Londra+NY"), (16, "New York"), (21, "chiusura")]


def session_of(hour_utc: int) -> str:
    return [name for start, name in SESSIONS if hour_utc >= start][-1]


def sample(broker: str, bridge: MT5Bridge, symbols: dict[str, str], now: datetime) -> list[dict]:
    """Una riga per strumento quotato; gli strumenti senza quotazione (mercato chiuso) sono omessi."""
    specs = bridge.specs(sorted(set(symbols.values())))
    rows = []
    for signal_symbol, broker_symbol in sorted(symbols.items()):
        s = specs.get(broker_symbol, {})
        if "error" in s or not s.get("bid") or not s.get("ask"):
            continue
        rows.append({
            "time_utc": now.isoformat(timespec="seconds"),
            "broker": broker,
            "symbol": signal_symbol,
            "broker_symbol": broker_symbol,
            "bid": s["bid"],
            "ask": s["ask"],
            "spread": round(s["ask"] - s["bid"], 10),
        })
    return rows


def record(cfg, interval: float):
    if not cfg.brokers:
        sys.exit("Nessun broker in config.yaml → brokers.")
    bridges = {name: MT5Bridge(files_dir_for(b.prefix)) for name, b in cfg.brokers.items()}
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    new_file = not LOG_FILE.exists()
    with LOG_FILE.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, FIELDS)
        if new_file:
            writer.writeheader()
        print(f"Registro lo spread di {', '.join(bridges)} ogni {interval:g}s in {LOG_FILE.relative_to(PROJECT_DIR)}. "
              "Ctrl+C per fermare.")
        while True:
            now = datetime.now(timezone.utc)
            counts = []
            for name, bridge in bridges.items():
                try:
                    rows = sample(name, bridge, cfg.brokers[name].symbols, now)
                    writer.writerows(rows)
                    counts.append(f"{name} {len(rows)}")
                except BridgeError as e:
                    counts.append(f"{name} ERRORE ({e})")
            f.flush()
            print(f"{now:%H:%M:%S} " + " · ".join(counts))
            time.sleep(max(0.0, interval - (datetime.now(timezone.utc) - now).total_seconds()))


def report(path: Path = LOG_FILE):
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    if not rows:
        sys.exit("Nessun dato registrato.")
    brokers = sorted({r["broker"] for r in rows})
    by = defaultdict(list)   # (simbolo, broker, sessione) -> spread
    for r in rows:
        hour = datetime.fromisoformat(r["time_utc"]).hour
        by[(r["symbol"], r["broker"], session_of(hour))].append(float(r["spread"]))
        by[(r["symbol"], r["broker"], "tutto")].append(float(r["spread"]))
    print(f"{len(rows)} campioni dal {rows[0]['time_utc']} al {rows[-1]['time_utc']} (ora UTC)\n")
    sessions = ["tutto"] + [name for _, name in SESSIONS]
    print(f"{'strumento':9} {'broker':8} " + " ".join(f"{s:>11}" for s in sessions) + "   (spread mediano)")
    for symbol in sorted({r["symbol"] for r in rows}):
        for broker in brokers:
            cells = [by.get((symbol, broker, s)) for s in sessions]
            print(f"{symbol:9} {broker:8} " + " ".join(
                f"{statistics.median(c):>11.5g}" if c else f"{'-':>11}" for c in cells))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="signal_bot.spreadlog")
    parser.add_argument("--config", default=str(PROJECT_DIR / "config.yaml"))
    parser.add_argument("--interval", type=float, default=60, help="secondi tra un campione e l'altro")
    parser.add_argument("--report", action="store_true", help="mostra il riepilogo invece di registrare")
    args = parser.parse_args(argv)
    if args.report:
        report()
        return
    try:
        record(load_config(args.config), args.interval)
    except KeyboardInterrupt:
        print("\nFermato.")


if __name__ == "__main__":
    main()
