#!/usr/bin/env bash
# Copia l'EA nella cartella di un terminale MT5 e lo compila con MetaEditor sotto Wine.
# Dopo la compilazione, in MT5 l'EA va (ri)attaccato al grafico perché carichi la nuova versione.
#   mql5/deploy.sh                                  terminale broker principale (~/.mt5)
#   mql5/deploy.sh ~/.mt5-alt                    altro terminale: prefisso Wine (la cartella MT5 è cercata lì)
set -euo pipefail
PREFIX="${1:-$HOME/.mt5}"
MT5="$(dirname "$(find "$PREFIX/drive_c/Program Files" -maxdepth 2 -name terminal64.exe | head -1)")"
[ -d "$MT5" ] || { echo "terminal64.exe non trovato in $PREFIX"; exit 1; }
SRC="$(cd "$(dirname "$0")" && pwd)/SignalBotBridge.mq5"
DEST="$MT5/MQL5/Experts/SignalBot"
mkdir -p "$DEST"
cp "$SRC" "$DEST/"
rm -f "$DEST/SignalBotBridge.log" "$DEST/SignalBotBridge.ex5"
# MetaEditor sotto Wine accetta solo percorsi relativi alla propria cartella
(cd "$MT5" && env -u WINEARCH WINEPREFIX="$PREFIX" wine MetaEditor64.exe \
  /compile:"MQL5\\Experts\\SignalBot\\SignalBotBridge.mq5" /log >/dev/null 2>&1 || true)
iconv -f UTF-16LE -t UTF-8 "$DEST/SignalBotBridge.log" | tr -d '\r' | grep -E 'error|warning|Result' || true
[ -f "$DEST/SignalBotBridge.ex5" ] && echo "OK: $DEST/SignalBotBridge.ex5" || { echo "compilazione fallita"; exit 1; }
