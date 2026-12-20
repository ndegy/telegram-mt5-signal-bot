"""Comandi in sola lettura verso MT5 tramite l'EA SignalBotBridge.

  .venv/bin/python -m signal_bot.mt5 status       l'EA è vivo?
  .venv/bin/python -m signal_bot.mt5 snapshot     conto, posizioni, ordini e rischio in essere
  .venv/bin/python -m signal_bot.mt5 symbols      nomi del broker candidati per gli strumenti della sala
  .venv/bin/python -m signal_bot.mt5 specs EURUSD XAUUSD ...
  .venv/bin/python -m signal_bot.mt5 test-order EURUSD   ORDINE VERO di prova al lotto minimo (vedi cmd_test_order)
  .venv/bin/python -m signal_bot.mt5 close GID           chiude le posizioni aperte di un segnale (es. a3384)
Con --prefix ~/.mt5-alt si interroga un altro terminale (default: broker principale, ~/.mt5).
"""

import argparse
import re
import sys
import time
from datetime import datetime

from .bridge import (DEFAULT_PREFIX, BridgeError, MT5Bridge, MT5Executor, exposures_from_snapshot, files_dir_for,
                     read_events, symbol_spec)
from .risk import exposure_risk

# strumenti visti nei segnali Alpha e nomi alternativi usati dai broker
ALPHA_SYMBOLS = ["AUDUSD", "BTCUSD", "ETHUSD", "EURJPY", "EURUSD", "GBPJPY", "GBPUSD",
                 "NDQ100", "SPX500", "US30", "USDCHF", "USDJPY", "XAUUSD"]
ALIASES = {
    "NDQ100": ["NDQ100", "NAS100", "USTEC", "US100", "NASDAQ", "NQ100", "USTECH"],
    "SPX500": ["SPX500", "US500", "SP500", "SPX", "USA500"],
    "US30": ["US30", "DJ30", "WS30", "DOW", "USA30", "DJI"],
    "XAUUSD": ["XAUUSD", "GOLD"],
    "BTCUSD": ["BTCUSD", "BITCOIN"],
    "ETHUSD": ["ETHUSD", "ETHEREUM"],
}


def _norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", s.upper())


def candidates(wanted: str, broker_symbols: list[dict]) -> list[str]:
    keys = [_norm(a) for a in ALIASES.get(wanted, [wanted])]
    found = []
    for s in broker_symbols:
        name, desc = _norm(s["name"]), _norm(s.get("description", ""))
        if any(name.startswith(k) or (len(k) > 4 and k in desc) for k in keys):
            found.append(s["name"])
    return found


def cmd_status(bridge: MT5Bridge):
    st = bridge.status()
    if st is None:
        sys.exit("L'EA non ha mai scritto status.json: non è stato avviato.")
    alive = st["age"] < 15
    print(f"EA {st['ea_version']}: {'VIVO' if alive else 'FERMO'} (ultimo battito {st['age']:.0f}s fa), "
          f"conto {st['login']}, connesso={st['connected']}, "
          f"Algo Trading terminale={st['terminal_trade_allowed']} EA={st['ea_trade_allowed']}")
    if alive:
        print("ping:", bridge.request("ping")["ea_version"])


def cmd_snapshot(bridge: MT5Bridge):
    snap = bridge.snapshot()
    a = snap["account"]
    kind = "REALE" if a["real"] else "demo/contest"
    print(f"Conto {a['login']} {kind} su {a['server']} ({a['company']}), "
          f"{'hedging' if a['hedging'] else 'netting'}, leva 1:{a['leverage']}")
    print(f"Saldo {a['balance']:.2f} {a['currency']}  equity {a['equity']:.2f}  margine libero {a['margin_free']:.2f}")
    print(f"Algo Trading: terminale={a['terminal_trade_allowed']} EA={a['ea_trade_allowed']} "
          f"conto={a['account_expert_allowed']}")
    exps = exposures_from_snapshot(snap)
    symbols = sorted({e.symbol for e in exps})
    specs = {n: symbol_spec(s) for n, s in bridge.specs(symbols).items()} if symbols else {}
    total, unknown = 0.0, False
    rows = [(p, False) for p in snap["positions"]] + [(o, True) for o in snap["orders"]]
    print(f"\n{len(snap['positions'])} posizioni, {len(snap['orders'])} ordini pendenti")
    for (item, pending), exp in zip(rows, exps):
        risk = exposure_risk(exp, specs[exp.symbol]) if exp.symbol in specs else None
        if risk is None:
            unknown = True
        else:
            total += risk
        when = datetime.fromtimestamp(item["time"]).strftime("%d/%m %H:%M") if "time" in item else "pendente"
        print(f"  #{item['ticket']} {when} {item['symbol']} {item['side']} {item['volume']} @ {item['price_open']} "
              f"SL {item['sl'] or '-'} TP {item['tp'] or '-'} magic {item['magic']}  "
              f"rischio {'NON CALCOLABILE (senza SL)' if risk is None else f'{risk:.2f}'}")
    if rows:
        pct = total / a["balance"] * 100 if a["balance"] else 0
        print(f"Rischio in essere: {total:.2f} {a['currency']} ({pct:.2f}% del saldo)"
              + ("  + posizioni senza SL: il prossimo segnale andrebbe al lotto minimo" if unknown else ""))


def cmd_symbols(bridge: MT5Bridge):
    broker = bridge.request("symbols")["symbols"]
    print(f"{len(broker)} simboli sul broker.\n")
    for wanted in ALPHA_SYMBOLS:
        found = candidates(wanted, broker)
        print(f"  {wanted:8} -> {', '.join(found) if found else 'NESSUN CANDIDATO'}")


def cmd_specs(bridge: MT5Bridge, names: list[str]):
    for name, s in bridge.specs(names).items():
        if "error" in s:
            print(f"{name}: {s['error']}")
            continue
        print(f"{name}: {s['description']} | digits {s['digits']} tick {s['tick_size']} = "
              f"{s['tick_value']} (loss {s['tick_value_loss']}) | contratto {s['contract_size']} | "
              f"lotti {s['volume_min']}..{s['volume_max']} passo {s['volume_step']} | "
              f"stops level {s['stops_level']} | {s['trade_mode']} | bid {s['bid']} ask {s['ask']}")


def cmd_test_order(bridge: MT5Bridge, symbol: str, wait: int):
    """Prova completa su conto vero: due posizioni BUY al lotto minimo, TP1 un punto sopra il bid (scatta al primo
    rialzo), TP2 e SL a ~20 spread. Al TP1 il prezzo è ancora sotto l'apertura: l'EA riprova il breakeven finché
    il bid supera l'apertura (~1 spread di rialzo). Attende il breakeven, poi chiude tutto."""
    from .pipeline import format_event

    st = bridge.status() or {}
    if st.get("ea_version") != "0.2":
        sys.exit(f"Serve l'EA 0.2 attivo (ora: {st.get('ea_version')}): riattacca SignalBotBridge al grafico.")
    s = bridge.specs([symbol])[symbol]
    if "error" in s or not s["ask"]:
        sys.exit(f"{symbol}: {s.get('error', 'nessuna quotazione')}")
    spread = s["ask"] - s["bid"]
    step = max(spread, (s["stops_level"] + 2) * s["point"])
    digits = s["digits"]
    price = s["ask"]
    tp1 = round(s["bid"] + (s["stops_level"] + 1) * s["point"], digits)
    sl, tp2 = round(price - 20 * step, digits), round(price + 20 * step, digits)
    gid = f"t{int(time.time())}"
    vol = s["volume_min"]
    print(f"Prova {gid}: BUY {symbol} 2 x {vol} @ ~{price}  SL {sl}  TP1 {tp1}  TP2 {tp2}")
    ex = MT5Executor(bridge)
    for r in ex.open(symbol, "buy", sl, [(vol, tp1), (vol, tp2)], gid, deviation=int(5 * step / s["point"])):
        print(f"  TP{r.leg}: {'OK' if r.ok else 'RIFIUTATO'} {r.retcode} {r.message} #{r.order} @ {r.price} x {r.volume}")
    print(f"Attendo TP1 e breakeven (massimo {wait}s)...")
    deadline, be_done = time.time() + wait, False
    while time.time() < deadline and not be_done:
        for ev in read_events(bridge):
            print("  " + format_event("prova", ev))
            be_done |= ev.get("type") == "breakeven" and ev.get("ok") and ev.get("gid") == gid
        time.sleep(1)
    print("Breakeven verificato." if be_done else "Breakeven NON verificato nel tempo di attesa.")
    for c in ex.close(gid):
        print(f"  chiusura #{c['ticket']}: {'OK' if c['ok'] else 'ERRORE'} {c['retcode']} {c['message']}")
    time.sleep(2)
    for ev in read_events(bridge):
        print("  " + format_event("prova", ev))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="signal_bot.mt5")
    parser.add_argument("--prefix", default=DEFAULT_PREFIX, help="prefisso Wine del terminale MT5")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("snapshot")
    sub.add_parser("symbols")
    p_specs = sub.add_parser("specs")
    p_specs.add_argument("names", nargs="+")
    p_test = sub.add_parser("test-order", help="ORDINE VERO di prova al lotto minimo")
    p_test.add_argument("symbol")
    p_test.add_argument("--wait", type=int, default=300, help="secondi di attesa per TP1 e breakeven")
    p_close = sub.add_parser("close", help="chiude le posizioni aperte di un segnale")
    p_close.add_argument("gid")
    args = parser.parse_args(argv)
    bridge = MT5Bridge(files_dir_for(args.prefix))
    try:
        if args.cmd == "status":
            cmd_status(bridge)
        elif args.cmd == "snapshot":
            cmd_snapshot(bridge)
        elif args.cmd == "symbols":
            cmd_symbols(bridge)
        elif args.cmd == "test-order":
            cmd_test_order(bridge, args.symbol, args.wait)
        elif args.cmd == "close":
            for c in MT5Executor(bridge).close(args.gid):
                print(f"#{c['ticket']}: {'OK' if c['ok'] else 'ERRORE'} {c['retcode']} {c['message']}")
        else:
            cmd_specs(bridge, args.names)
    except BridgeError as e:
        sys.exit(f"Errore: {e}")


if __name__ == "__main__":
    main()
