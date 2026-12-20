# PRD — Automazione Segnali di Trading (Telegram → Calcolo Lotti → MetaTrader 5)

**Versione documento:** 1.0
**Autore:** (utente)
**Destinatario:** Claude Code

---

## 1. Contesto e problema

L'utente segue una "sala segnali" a pagamento su Telegram che invia segnali di trading su coppie forex e indici. Ogni segnale contiene:
- Direzione e strumento (es. "Short Eurusd", "Buy Gold")
- Eventuale size ridotta ("metà size", "quarter size", ecc.)
- Uno o due prezzi di entry (a mercato o range per un ordine limit/stop)
- Uno Stop Loss (SL)
- Uno o più Take Profit (TP), a volte con "TP open" (nessun target definito, gestito manualmente)

Oggi l'utente calcola manualmente, per ogni segnale, il lottaggio da usare in base a un rischio fisso dell'1% del capitale, usando un position size calculator esterno. Il processo è lento e soggetto a errori, soprattutto quando ci sono due entry con distanze diverse dallo SL.

## 2. Obiettivo

Automatizzare il processo in due fasi:

- **V1 — Calcolo assistito:** uno script legge i messaggi da un canale/gruppo Telegram, li interpreta (parsing), calcola il lottaggio corretto per il rischio impostato e mostra all'utente un riepilogo pronto per l'inserimento manuale dell'ordine sulla piattaforma.
- **V2 — Esecuzione automatica:** lo stesso sistema, oltre a calcolare, inserisce direttamente l'ordine su MetaTrader 5 (MT5), riconoscendo se si tratta di un ordine a mercato (buy/sell) o pendente (buy limit/sell limit/buy stop/sell stop).

## 3. Utenti e ambito

Utente singolo (uso personale), non un prodotto multi-tenant. Nessun requisito di scalabilità oltre il singolo account Telegram + singolo account di trading.

## 4. Assunzioni e prerequisiti

- L'utente ha accesso API a Telegram (API ID/Hash da my.telegram.org) oppure userà un bot già presente nel canale — **da chiarire con l'utente prima di iniziare lo sviluppo** (vedi §9, Domande aperte).
- L'utente fornirà una raccolta di segnali storici reali (screenshot o testo) come esempi per definire tutti i formati/varianti di messaggio da gestire.
- Il capitale/account balance è recuperabile automaticamente (V2, via MT5) o inserito manualmente in un file di configurazione (V1).
- Prezzo di mercato corrente (ask/bid) necessario per il calcolo del lotto va recuperato in tempo reale (via MT5 se disponibile, altrimenti via un'API di quotazioni).

---

## 5. VERSIONE 1 — Parsing segnali + calcolo lotti

### 5.1 Funzionalità principali

1. **Listener Telegram**
   - Si connette al canale/gruppo sorgente (client Telegram, es. libreria Telethon o Pyrogram in Python) e ascolta i nuovi messaggi in tempo reale.
   - Deve gestire anche messaggi di follow-up/modifica (es. "SL a breakeven", "chiudi metà posizione", "annullato") — almeno riconoscendoli come "messaggio non di apertura" e segnalarli, anche se in V1 non serve agire automaticamente.

2. **Parser dei segnali**
   - Estrae dal testo: strumento, direzione (buy/sell), tipo di size (full/half/quarter/altro), uno o due prezzi di entry, SL, uno o più TP.
   - Deve gestire formati con range di entry (due prezzi) e formati con singolo prezzo.
   - Deve essere costruito/validato sulla base dell'elenco di segnali storici reali forniti dall'utente (§9 — l'utente fornirà esempi prima che il parser venga finalizzato).
   - I messaggi che non corrispondono a un pattern noto devono essere segnalati come "non riconosciuti" (log + notifica), mai scartati silenziosamente.

3. **Calcolo del position size**
   - Input: saldo conto (da file di config in V1), % di rischio (default 1%, configurabile), SL in pips (calcolato dalla differenza tra prezzo di entry e SL), valore del pip per lo strumento.
   - Se il segnale ha due entry: calcolare lo SL in pips **separatamente per ciascun entry** rispetto allo stesso SL, calcolare il lotto pieno per ciascuno con il rischio configurato, poi dividere ciascun risultato per il fattore di size indicato nel segnale (es. "metà size" → /2).
   - Se il segnale ha un solo entry: calcolo standard, poi applicazione dell'eventuale fattore di size.
   - Deve supportare almeno le coppie forex principali e alcuni indici/oro (valore del pip differente da calcolare o recuperare correttamente per ciascun tipo di strumento).
   - Arrotondamento del lotto al passo minimo consentito dal broker (es. 0.01), configurabile.

4. **Output verso l'utente**
   - Per ogni segnale riconosciuto, invio di un messaggio (es. su Telegram stesso, verso una chat privata con l'utente/bot, oppure output a terminale/log) con: strumento, direzione, entry, SL, TP, lotto/i calcolato/i pronti per l'inserimento manuale.
   - Log persistente di tutti i segnali ricevuti ed elaborati (per verifica/debug successivo).

### 5.2 Requisiti non funzionali

- Linguaggio: Python (per compatibilità con librerie Telegram e successivamente con MetaTrader5 Python package in V2).
- Configurazione tramite file (es. `.env` o `config.yaml`): credenziali Telegram, saldo conto, % rischio, passo minimo lotto, canale/gruppo da ascoltare.
- Gestione errori: se manca un dato necessario (es. prezzo di mercato non disponibile), il sistema deve segnalarlo chiaramente invece di produrre un calcolo silenziosamente errato.
- Nessuna esecuzione automatica di ordini in questa versione: il sistema è solo di supporto decisionale.

### 5.3 Fuori ambito per V1

- Inserimento ordini su MT5 o altra piattaforma.
- Gestione automatica di modifiche a operazioni aperte (breakeven, chiusura parziale, trailing stop).
- Interfaccia grafica (va bene output testuale/log/messaggio Telegram).

### 5.4 Criteri di accettazione

- Dato un set di segnali di esempio forniti dall'utente, lo script produce per ciascuno il calcolo corretto del lotto (verificabile a mano con il metodo già validato manualmente dall'utente).
- I segnali con formato non riconosciuto vengono segnalati esplicitamente, non ignorati.
- Il calcolo a doppio entry con "metà size" riflette la logica già validata (SL in pips calcolato per ciascun entry, poi dimezzato).

---

## 6. VERSIONE 2 — Esecuzione automatica su MetaTrader 5

### 6.1 Funzionalità aggiuntive rispetto a V1

1. **Integrazione MT5**
   - Connessione all'account MT5 tramite il pacchetto Python ufficiale `MetaTrader5`.
   - Recupero automatico di saldo conto, prezzo bid/ask corrente, specifiche dello strumento (dimensione contratto, valore pip, passo minimo lotto, digits) — sostituendo gli input manuali di V1.

2. **Classificazione del tipo di ordine**
   - Riconoscere dal testo del segnale (o dalla relazione tra prezzo di entry indicato e prezzo di mercato corrente al momento della ricezione) se si tratta di:
     - Ordine a mercato (buy/sell) — quando l'entry coincide/è molto vicino al prezzo corrente o il segnale lo indica esplicitamente.
     - Ordine pendente buy limit / sell limit (entry migliore del prezzo corrente).
     - Ordine pendente buy stop / sell stop (entry peggiore del prezzo corrente), se questo pattern compare nei segnali storici.
   - Nel caso di doppio entry (range), inserire due ordini pendenti distinti con i lotti calcolati separatamente (come da logica V1).

3. **Invio ordine**
   - Costruzione della richiesta di trading (`order_send` di MT5) con: simbolo, tipo ordine, volume, prezzo (per i pendenti), SL, TP, eventuale commento/magic number per tracciabilità.
   - Gestione degli errori di invio (es. mercato chiuso, requote, volume non valido, simbolo non trovato) con log chiaro e nessun retry silenzioso non controllato.
   - Conferma esplicita richiesta all'utente prima dell'invio reale (almeno inizialmente), con possibilità di passare a invio automatico diretto una volta validato il sistema.

4. **Tracciabilità**
   - Ogni ordine inserito automaticamente deve essere collegato al messaggio Telegram originale (log con timestamp, testo del segnale, ticket MT5 generato).

### 6.2 Requisiti non funzionali aggiuntivi

- Ambiente di test: uso di un conto demo MT5 per la validazione prima di collegare un conto reale.
- Idempotenza: evitare il doppio inserimento dello stesso segnale in caso di riavvio dello script o di messaggi duplicati/modificati.
- Gestione del rischio: limite di sicurezza configurabile (es. rischio massimo giornaliero o numero massimo di posizioni simultanee) per evitare invii multipli accidentali.

### 6.3 Fuori ambito per V2 (possibili V3 future, solo per nota)

- Gestione automatica di modifiche post-apertura (breakeven, trailing, chiusura parziale) segnalate via Telegram.
- Dashboard/interfaccia web di monitoraggio.
- Multi-account o multi-canale.

### 6.4 Criteri di accettazione

- Su conto demo, per un segnale di esempio, lo script inserisce l'ordine corretto (tipo, simbolo, volume, prezzo, SL, TP) verificabile confrontando con l'inserimento manuale già fatto oggi dall'utente.
- Il sistema distingue correttamente ordini a mercato da ordini pendenti sull'insieme di segnali storici forniti.
- Nessun ordine duplicato viene inserito per lo stesso segnale.

---

## 7. Stack tecnico suggerito

- **Linguaggio:** Python 3.11+
- **Telegram:** Telethon o Pyrogram (client Telegram, non Bot API, se serve leggere da canali dove l'utente è solo membro)
- **MT5 (V2):** pacchetto ufficiale `MetaTrader5` (richiede terminal MT5 installato su Windows o via Wine)
- **Configurazione:** file `.env`/YAML
- **Persistenza log:** file JSON/CSV o SQLite locale (sufficiente per uso singolo utente)

## 8. Rischi noti

- Il parsing di messaggi in linguaggio semi-naturale (non un formato fisso) è la parte più fragile: la sala segnali potrebbe cambiare formato nel tempo, quindi il parser va progettato per fallire in modo visibile (segnalazione) piuttosto che produrre calcoli errati silenziosi.
- Il pacchetto Python `MetaTrader5` richiede il terminal MT5 in esecuzione sulla stessa macchina (o via Wine su Linux/Mac) — da verificare la compatibilità con l'ambiente dell'utente prima di iniziare la V2.
- Esecuzione automatica di ordini reali comporta rischio finanziario diretto: va previsto un periodo di validazione su conto demo prima del passaggio a conto reale.

## 9. Domande aperte da chiarire prima di iniziare lo sviluppo

1. Accesso al canale Telegram: l'utente userà le proprie credenziali API personali (user client) o esiste un bot ufficiale della sala segnali a cui iscriversi?
2. Elenco di segnali storici di esempio (con tutte le varianti di formato incontrate: singolo entry, doppio entry, "TP open", eventuali messaggi di modifica/chiusura) — necessario prima di finalizzare il parser.
3. Sistema operativo su cui girerà lo script (Windows nativo semplifica molto l'integrazione MT5 in V2).
4. Elenco degli strumenti effettivamente scambiati dalla sala segnali (solo forex major, o anche indici/oro/altro), per calibrare correttamente il valore del pip per strumento.
