//+------------------------------------------------------------------+
//| SignalBotBridge.mq5                                              |
//| Ponte tra signal_bot (Python) e MT5 tramite file in              |
//| Common\Files\signalbot\ :                                        |
//|   in\<id>.req   richiesta (righe key=value), scritta da Python   |
//|   out\<id>.res  risposta JSON, scritta dall'EA                   |
//|   status.json   battito, aggiornato ogni HeartbeatSec            |
//|   events\<id>.json eventi (chiusure, breakeven) letti da Python  |
//| Versione 0.2: apre gli ordini chiesti da Python (comando open) e |
//| sposta a breakeven la seconda posizione quando la prima chiude   |
//| al TP1. Le posizioni sono riconosciute da magic number e         |
//| commento "sb <gid>-<n>" (gid = segnale, n = 1 per TP1, 2 per TP2)|
//+------------------------------------------------------------------+
#property copyright "signal_bot"
#property version   "0.20"
#property description "Ponte signal_bot: conto, simboli, apertura ordini e breakeven al TP1."

input int  TimerMs           = 200;      // intervallo di lettura delle richieste (ms)
input int  HeartbeatSec      = 5;        // intervallo di aggiornamento di status.json (s)
input long Magic             = 2611240;  // magic number delle posizioni di signal_bot
input int  BreakevenCheckSec = 2;        // controllo periodico dei breakeven (oltre all'evento immediato)

#define EA_VERSION "0.2"
#define BASE_DIR   "signalbot\\"
#define IN_DIR     "signalbot\\in\\"
#define OUT_DIR    "signalbot\\out\\"
#define EVENTS_DIR "signalbot\\events\\"

datetime g_last_heartbeat = 0;
datetime g_last_be_check  = 0;
int      g_event_seq      = 0;
ulong    g_be_failed[];             // posizioni per cui il fallimento del breakeven è già stato notificato

//--- JSON -----------------------------------------------------------
string JEsc(const string s)
  {
   string out = "";
   int n = StringLen(s);
   for(int i = 0; i < n; i++)
     {
      ushort c = StringGetCharacter(s, i);
      if(c == '"')       out += "\\\"";
      else if(c == '\\') out += "\\\\";
      else if(c == '\n') out += "\\n";
      else if(c == '\r') out += "\\r";
      else if(c == '\t') out += "\\t";
      else if(c < 32 || c > 126) out += StringFormat("\\u%04x", c);
      else out += ShortToString(c);
     }
   return out;
  }

string JS(const string key, const string value)  { return "\"" + key + "\":\"" + JEsc(value) + "\""; }
string JN(const string key, const double value)  { return "\"" + key + "\":" + DoubleToString(value, 10); }
string JI(const string key, const long value)    { return "\"" + key + "\":" + IntegerToString(value); }
string JB(const string key, const bool value)    { return "\"" + key + "\":" + (value ? "true" : "false"); }

//--- file -----------------------------------------------------------
bool WriteText(const string path, const string text)
  {
   string tmp = path + ".tmp";
   int h = FileOpen(tmp, FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(h == INVALID_HANDLE)
     {
      PrintFormat("signalbot: impossibile scrivere %s (errore %d)", tmp, GetLastError());
      return false;
     }
   FileWriteString(h, text);
   FileClose(h);
   // rinomina atomica: chi legge non vede mai un file scritto a metà
   if(!FileMove(tmp, FILE_COMMON, path, FILE_COMMON | FILE_REWRITE))
     {
      PrintFormat("signalbot: impossibile rinominare %s (errore %d)", tmp, GetLastError());
      return false;
     }
   return true;
  }

bool ReadRequest(const string path, string &keys[], string &values[])
  {
   int h = FileOpen(path, FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(h == INVALID_HANDLE)
      return false;
   ArrayResize(keys, 0);
   ArrayResize(values, 0);
   while(!FileIsEnding(h))
     {
      string line = FileReadString(h);
      int eq = StringFind(line, "=");
      if(eq <= 0)
         continue;
      int n = ArraySize(keys);
      ArrayResize(keys, n + 1);
      ArrayResize(values, n + 1);
      keys[n]   = StringSubstr(line, 0, eq);
      values[n] = StringSubstr(line, eq + 1);
      StringTrimLeft(keys[n]);  StringTrimRight(keys[n]);
      StringTrimLeft(values[n]); StringTrimRight(values[n]);
     }
   FileClose(h);
   return true;
  }

string Param(const string &keys[], const string &values[], const string key)
  {
   for(int i = 0; i < ArraySize(keys); i++)
      if(keys[i] == key)
         return values[i];
   return "";
  }

//--- comandi --------------------------------------------------------
string AccountJson()
  {
   return "{" + JI("login", AccountInfoInteger(ACCOUNT_LOGIN)) + ","
          + JS("server", AccountInfoString(ACCOUNT_SERVER)) + ","
          + JS("company", AccountInfoString(ACCOUNT_COMPANY)) + ","
          + JS("currency", AccountInfoString(ACCOUNT_CURRENCY)) + ","
          + JN("balance", AccountInfoDouble(ACCOUNT_BALANCE)) + ","
          + JN("equity", AccountInfoDouble(ACCOUNT_EQUITY)) + ","
          + JN("margin_free", AccountInfoDouble(ACCOUNT_MARGIN_FREE)) + ","
          + JI("leverage", AccountInfoInteger(ACCOUNT_LEVERAGE)) + ","
          + JB("hedging", AccountInfoInteger(ACCOUNT_MARGIN_MODE) == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING) + ","
          + JB("real", AccountInfoInteger(ACCOUNT_TRADE_MODE) == ACCOUNT_TRADE_MODE_REAL) + ","
          + JB("terminal_trade_allowed", (bool)TerminalInfoInteger(TERMINAL_TRADE_ALLOWED)) + ","
          + JB("ea_trade_allowed", (bool)MQLInfoInteger(MQL_TRADE_ALLOWED)) + ","
          + JB("account_expert_allowed", (bool)AccountInfoInteger(ACCOUNT_TRADE_EXPERT)) + "}";
  }

string PositionsJson()
  {
   string out = "";
   for(int i = 0; i < PositionsTotal(); i++)
     {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0)
         continue;
      if(out != "")
         out += ",";
      out += "{" + JI("ticket", (long)ticket) + ","
             + JS("symbol", PositionGetString(POSITION_SYMBOL)) + ","
             + JS("side", PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY ? "buy" : "sell") + ","
             + JN("volume", PositionGetDouble(POSITION_VOLUME)) + ","
             + JN("price_open", PositionGetDouble(POSITION_PRICE_OPEN)) + ","
             + JN("sl", PositionGetDouble(POSITION_SL)) + ","
             + JN("tp", PositionGetDouble(POSITION_TP)) + ","
             + JN("profit", PositionGetDouble(POSITION_PROFIT)) + ","
             + JI("magic", PositionGetInteger(POSITION_MAGIC)) + ","
             + JS("comment", PositionGetString(POSITION_COMMENT)) + ","
             + JI("time", PositionGetInteger(POSITION_TIME)) + "}";
     }
   return "[" + out + "]";
  }

string OrdersJson()
  {
   string out = "";
   for(int i = 0; i < OrdersTotal(); i++)
     {
      ulong ticket = OrderGetTicket(i);
      if(ticket == 0)
         continue;
      long type = OrderGetInteger(ORDER_TYPE);
      bool buy = (type == ORDER_TYPE_BUY || type == ORDER_TYPE_BUY_LIMIT || type == ORDER_TYPE_BUY_STOP
                  || type == ORDER_TYPE_BUY_STOP_LIMIT);
      if(out != "")
         out += ",";
      out += "{" + JI("ticket", (long)ticket) + ","
             + JS("symbol", OrderGetString(ORDER_SYMBOL)) + ","
             + JS("side", buy ? "buy" : "sell") + ","
             + JS("type", EnumToString((ENUM_ORDER_TYPE)type)) + ","
             + JN("volume", OrderGetDouble(ORDER_VOLUME_CURRENT)) + ","
             + JN("price_open", OrderGetDouble(ORDER_PRICE_OPEN)) + ","
             + JN("sl", OrderGetDouble(ORDER_SL)) + ","
             + JN("tp", OrderGetDouble(ORDER_TP)) + ","
             + JI("magic", OrderGetInteger(ORDER_MAGIC)) + ","
             + JS("comment", OrderGetString(ORDER_COMMENT)) + "}";
     }
   return "[" + out + "]";
  }

string SymbolsJson()
  {
   string out = "";
   int total = SymbolsTotal(false);
   for(int i = 0; i < total; i++)
     {
      string name = SymbolName(i, false);
      if(out != "")
         out += ",";
      out += "{" + JS("name", name) + ","
             + JS("description", SymbolInfoString(name, SYMBOL_DESCRIPTION)) + ","
             + JS("path", SymbolInfoString(name, SYMBOL_PATH)) + "}";
     }
   return "[" + out + "]";
  }

string SpecJson(const string name)
  {
   bool custom;
   if(!SymbolExist(name, custom))
      return "{" + JS("name", name) + "," + JS("error", "simbolo inesistente") + "}";
   SymbolSelect(name, true);   // serve perché tick value e quotazioni siano aggiornati
   return "{" + JS("name", name) + ","
          + JS("description", SymbolInfoString(name, SYMBOL_DESCRIPTION)) + ","
          + JI("digits", SymbolInfoInteger(name, SYMBOL_DIGITS)) + ","
          + JN("point", SymbolInfoDouble(name, SYMBOL_POINT)) + ","
          + JN("tick_size", SymbolInfoDouble(name, SYMBOL_TRADE_TICK_SIZE)) + ","
          + JN("tick_value", SymbolInfoDouble(name, SYMBOL_TRADE_TICK_VALUE)) + ","
          + JN("tick_value_loss", SymbolInfoDouble(name, SYMBOL_TRADE_TICK_VALUE_LOSS)) + ","
          + JN("contract_size", SymbolInfoDouble(name, SYMBOL_TRADE_CONTRACT_SIZE)) + ","
          + JN("volume_min", SymbolInfoDouble(name, SYMBOL_VOLUME_MIN)) + ","
          + JN("volume_step", SymbolInfoDouble(name, SYMBOL_VOLUME_STEP)) + ","
          + JN("volume_max", SymbolInfoDouble(name, SYMBOL_VOLUME_MAX)) + ","
          + JS("currency_profit", SymbolInfoString(name, SYMBOL_CURRENCY_PROFIT)) + ","
          + JS("trade_mode", EnumToString((ENUM_SYMBOL_TRADE_MODE)SymbolInfoInteger(name, SYMBOL_TRADE_MODE))) + ","
          + JI("filling_mode", SymbolInfoInteger(name, SYMBOL_FILLING_MODE)) + ","
          + JI("stops_level", SymbolInfoInteger(name, SYMBOL_TRADE_STOPS_LEVEL)) + ","
          + JI("freeze_level", SymbolInfoInteger(name, SYMBOL_TRADE_FREEZE_LEVEL)) + ","
          + JN("bid", SymbolInfoDouble(name, SYMBOL_BID)) + ","
          + JN("ask", SymbolInfoDouble(name, SYMBOL_ASK)) + "}";
  }

string SpecsJson(const string csv)
  {
   string names[];
   int n = StringSplit(csv, ',', names);
   string out = "";
   for(int i = 0; i < n; i++)
     {
      StringTrimLeft(names[i]);
      StringTrimRight(names[i]);
      if(names[i] == "")
         continue;
      if(out != "")
         out += ",";
      out += SpecJson(names[i]);
     }
   return "[" + out + "]";
  }

//--- trading ----------------------------------------------------------
string Prefix(const string gid) { return "sb " + gid + "-"; }

// gid e numero di gamba dal commento "sb <gid>-<n>"; false se la posizione non è di signal_bot
bool ParseComment(const string comment, string &gid, int &leg)
  {
   if(StringFind(comment, "sb ") != 0)
      return false;
   int dash = StringLen(comment) - 2;
   if(dash < 4 || StringGetCharacter(comment, dash) != '-')
      return false;
   gid = StringSubstr(comment, 3, dash - 3);
   leg = (int)StringToInteger(StringSubstr(comment, dash + 1));
   return leg >= 1;
  }

ENUM_ORDER_TYPE_FILLING Filling(const string sym)
  {
   long mode = SymbolInfoInteger(sym, SYMBOL_FILLING_MODE);
   if((mode & SYMBOL_FILLING_FOK) == SYMBOL_FILLING_FOK)
      return ORDER_FILLING_FOK;
   if((mode & SYMBOL_FILLING_IOC) == SYMBOL_FILLING_IOC)
      return ORDER_FILLING_IOC;
   return ORDER_FILLING_RETURN;
  }

// il segnale ha già posizioni (aperte o chiuse negli ultimi 3 giorni) su questo conto?
bool GroupExists(const string gid)
  {
   string prefix = Prefix(gid);
   for(int i = 0; i < PositionsTotal(); i++)
      if(PositionGetTicket(i) > 0 && StringFind(PositionGetString(POSITION_COMMENT), prefix) == 0)
         return true;
   if(HistorySelect(TimeCurrent() - 3 * 86400, TimeCurrent() + 86400))
      for(int i = 0; i < HistoryDealsTotal(); i++)
        {
         ulong d = HistoryDealGetTicket(i);
         if(HistoryDealGetInteger(d, DEAL_MAGIC) == Magic && StringFind(HistoryDealGetString(d, DEAL_COMMENT), prefix) == 0)
            return true;
        }
   return false;
  }

string Err(const string why) { return JB("ok", false) + "," + JS("error", why); }

string OpenCmd(const string &keys[], const string &values[])
  {
   string sym  = Param(keys, values, "symbol");
   string side = Param(keys, values, "side");
   string gid  = Param(keys, values, "gid");
   double sl   = StringToDouble(Param(keys, values, "sl"));
   long expires = StringToInteger(Param(keys, values, "expires"));
   int deviation = (int)StringToInteger(Param(keys, values, "deviation"));
   if(expires > 0 && (long)TimeGMT() > expires)
      return Err("richiesta scaduta: non eseguita");
   if(!(bool)TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) || !(bool)MQLInfoInteger(MQL_TRADE_ALLOWED))
      return Err("Algo Trading disattivato in MT5");
   if(gid == "" || (side != "buy" && side != "sell") || sl <= 0)
      return Err("richiesta incompleta");
   if(GroupExists(gid))
      return Err("segnale " + gid + " già eseguito su questo conto");
   if(!SymbolSelect(sym, true))
      return Err("simbolo " + sym + " inesistente");
   int digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);
   string legs = "";
   for(int i = 1; i <= 2; i++)
     {
      double volume = StringToDouble(Param(keys, values, "volume" + IntegerToString(i)));
      if(volume <= 0)
         continue;
      MqlTradeRequest req;
      MqlTradeResult  res;
      ZeroMemory(req);
      ZeroMemory(res);
      req.action       = TRADE_ACTION_DEAL;
      req.symbol       = sym;
      req.volume       = volume;
      req.type         = side == "buy" ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
      req.price        = side == "buy" ? SymbolInfoDouble(sym, SYMBOL_ASK) : SymbolInfoDouble(sym, SYMBOL_BID);
      req.sl           = NormalizeDouble(sl, digits);
      req.tp           = NormalizeDouble(StringToDouble(Param(keys, values, "tp" + IntegerToString(i))), digits);
      req.deviation    = deviation;
      req.magic        = Magic;
      req.comment      = Prefix(gid) + IntegerToString(i);
      req.type_filling = Filling(sym);
      bool sent = OrderSend(req, res);
      bool done = sent && (res.retcode == TRADE_RETCODE_DONE || res.retcode == TRADE_RETCODE_PLACED);
      PrintFormat("signalbot: %s %s %.2f %s sl %s tp %s -> retcode %d %s", req.comment, side, volume, sym,
                  DoubleToString(req.sl, digits), DoubleToString(req.tp, digits), res.retcode, res.comment);
      if(legs != "")
         legs += ",";
      legs += "{" + JI("leg", i) + "," + JB("ok", done) + "," + JI("retcode", res.retcode) + ","
              + JS("message", res.comment) + "," + JI("order", (long)res.order) + "," + JI("deal", (long)res.deal) + ","
              + JN("price", res.price) + "," + JN("volume", res.volume) + "}";
     }
   return JB("ok", true) + ",\"legs\":[" + legs + "]";
  }

// sposta lo SL della posizione al suo prezzo di apertura; false (con il motivo) se ora non è possibile
bool MoveToBreakeven(const ulong ticket, string &why)
  {
   if(!PositionSelectByTicket(ticket))
     {
      why = "posizione non trovata";
      return false;
     }
   string sym  = PositionGetString(POSITION_SYMBOL);
   double open = PositionGetDouble(POSITION_PRICE_OPEN);
   double sl   = PositionGetDouble(POSITION_SL);
   double tp   = PositionGetDouble(POSITION_TP);
   bool buy    = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY;
   double point = SymbolInfoDouble(sym, SYMBOL_POINT);
   int digits   = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);
   if(sl > 0 && (buy ? sl >= open - point / 2 : sl <= open + point / 2))
      return true;   // già a breakeven o oltre
   double level = (SymbolInfoInteger(sym, SYMBOL_TRADE_STOPS_LEVEL) + 1) * point;
   double bid = SymbolInfoDouble(sym, SYMBOL_BID), ask = SymbolInfoDouble(sym, SYMBOL_ASK);
   if(buy ? bid - open < level : open - ask < level)
     {
      why = "prezzo non abbastanza oltre l'apertura";
      return false;
     }
   MqlTradeRequest req;
   MqlTradeResult  res;
   ZeroMemory(req);
   ZeroMemory(res);
   req.action   = TRADE_ACTION_SLTP;
   req.position = ticket;
   req.symbol   = sym;
   req.sl       = NormalizeDouble(open, digits);
   req.tp       = tp;
   req.magic    = Magic;
   if(!OrderSend(req, res) || res.retcode != TRADE_RETCODE_DONE)
     {
      why = StringFormat("rifiutato dal broker: %d %s", res.retcode, res.comment);
      return false;
     }
   return true;
  }

// la posizione TP1 del segnale è stata chiusa dal take profit?
bool Tp1ClosedAtTp(const string gid)
  {
   if(!HistorySelect(TimeCurrent() - 7 * 86400, TimeCurrent() + 86400))
      return false;
   string comment = Prefix(gid) + "1";
   long position = -1;
   int n = HistoryDealsTotal();
   for(int i = 0; i < n && position < 0; i++)
     {
      ulong d = HistoryDealGetTicket(i);
      if(HistoryDealGetInteger(d, DEAL_ENTRY) == DEAL_ENTRY_IN && HistoryDealGetString(d, DEAL_COMMENT) == comment)
         position = HistoryDealGetInteger(d, DEAL_POSITION_ID);
     }
   if(position < 0)
      return false;
   for(int i = 0; i < n; i++)
     {
      ulong d = HistoryDealGetTicket(i);
      if(HistoryDealGetInteger(d, DEAL_POSITION_ID) == position && HistoryDealGetInteger(d, DEAL_ENTRY) == DEAL_ENTRY_OUT)
         return HistoryDealGetInteger(d, DEAL_REASON) == DEAL_REASON_TP;
     }
   return false;
  }

bool BeFailureNotified(const ulong ticket)
  {
   for(int i = 0; i < ArraySize(g_be_failed); i++)
      if(g_be_failed[i] == ticket)
         return true;
   return false;
  }

void WriteEvent(const string body)
  {
   g_event_seq++;
   WriteText(EVENTS_DIR + StringFormat("%I64d_%06d.json", (long)TimeGMT(), g_event_seq), "{" + body + "}");
  }

void Breakeven(const ulong ticket, const string gid, const string source)
  {
   string why = "";
   bool ok = MoveToBreakeven(ticket, why);
   if(ok || !BeFailureNotified(ticket))
      WriteEvent(JS("type", "breakeven") + "," + JS("gid", gid) + "," + JI("ticket", (long)ticket) + ","
                 + JB("ok", ok) + "," + JS("why", why) + "," + JS("source", source) + ","
                 + JS("symbol", PositionSelectByTicket(ticket) ? PositionGetString(POSITION_SYMBOL) : ""));
   if(!ok && !BeFailureNotified(ticket))
     {
      int n = ArraySize(g_be_failed);
      ArrayResize(g_be_failed, n + 1);
      g_be_failed[n] = ticket;
     }
  }

// regola dell'utente: quando la posizione TP1 chiude al take profit, la TP2 va a breakeven
void CheckBreakevens()
  {
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || PositionGetInteger(POSITION_MAGIC) != Magic)
         continue;
      string gid;
      int leg;
      if(!ParseComment(PositionGetString(POSITION_COMMENT), gid, leg) || leg != 2)
         continue;
      double open = PositionGetDouble(POSITION_PRICE_OPEN), sl = PositionGetDouble(POSITION_SL);
      bool buy = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY;
      if(sl > 0 && (buy ? sl >= open : sl <= open))
         continue;
      if(Tp1ClosedAtTp(gid))
         Breakeven(ticket, gid, "TP1 del conto");
     }
  }

string BreakevenCmd(const string gid)
  {
   string comment = Prefix(gid) + "2";
   for(int i = 0; i < PositionsTotal(); i++)
     {
      ulong ticket = PositionGetTicket(i);
      if(ticket > 0 && PositionGetInteger(POSITION_MAGIC) == Magic && PositionGetString(POSITION_COMMENT) == comment)
        {
         string why = "";
         bool ok = MoveToBreakeven(ticket, why);
         return JB("ok", true) + "," + JB("moved", ok) + "," + JS("why", why) + "," + JI("ticket", (long)ticket);
        }
     }
   return JB("ok", true) + "," + JB("moved", false) + "," + JS("why", "nessuna posizione TP2 aperta");
  }

string CloseCmd(const string gid)
  {
   string prefix = Prefix(gid), out = "";
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || PositionGetInteger(POSITION_MAGIC) != Magic || StringFind(PositionGetString(POSITION_COMMENT), prefix) != 0)
         continue;
      string sym = PositionGetString(POSITION_SYMBOL);
      bool buy = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY;
      MqlTradeRequest req;
      MqlTradeResult  res;
      ZeroMemory(req);
      ZeroMemory(res);
      req.action       = TRADE_ACTION_DEAL;
      req.position     = ticket;
      req.symbol       = sym;
      req.volume       = PositionGetDouble(POSITION_VOLUME);
      req.type         = buy ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
      req.price        = buy ? SymbolInfoDouble(sym, SYMBOL_BID) : SymbolInfoDouble(sym, SYMBOL_ASK);
      req.deviation    = 50;
      req.magic        = Magic;
      req.type_filling = Filling(sym);
      bool done = OrderSend(req, res) && res.retcode == TRADE_RETCODE_DONE;
      if(out != "")
         out += ",";
      out += "{" + JI("ticket", (long)ticket) + "," + JB("ok", done) + "," + JI("retcode", res.retcode) + ","
             + JS("message", res.comment) + "}";
     }
   return JB("ok", true) + ",\"closed\":[" + out + "]";
  }

string DayPnlJson()
  {
   datetime now = TimeTradeServer();
   datetime start = now - now % 86400;
   double realized = 0, floating = 0;
   if(HistorySelect(start, now + 60))
      for(int i = 0; i < HistoryDealsTotal(); i++)
        {
         ulong d = HistoryDealGetTicket(i);
         long type = HistoryDealGetInteger(d, DEAL_TYPE);
         if(type == DEAL_TYPE_BUY || type == DEAL_TYPE_SELL)
            realized += HistoryDealGetDouble(d, DEAL_PROFIT) + HistoryDealGetDouble(d, DEAL_SWAP)
                        + HistoryDealGetDouble(d, DEAL_COMMISSION) + HistoryDealGetDouble(d, DEAL_FEE);
        }
   for(int i = 0; i < PositionsTotal(); i++)
      if(PositionGetTicket(i) > 0)
         floating += PositionGetDouble(POSITION_PROFIT) + PositionGetDouble(POSITION_SWAP);
   return JB("ok", true) + "," + JN("balance", AccountInfoDouble(ACCOUNT_BALANCE)) + ","
          + JN("realized", realized) + "," + JN("floating", floating) + "," + JI("day_start", (long)start);
  }

string Handle(const string cmd, const string &keys[], const string &values[])
  {
   if(cmd == "ping")
      return JB("ok", true) + "," + JS("ea_version", EA_VERSION);
   if(cmd == "snapshot")
      return JB("ok", true) + ",\"account\":" + AccountJson() + ",\"positions\":" + PositionsJson()
             + ",\"orders\":" + OrdersJson();
   if(cmd == "symbols")
      return JB("ok", true) + ",\"symbols\":" + SymbolsJson();
   if(cmd == "specs")
      return JB("ok", true) + ",\"specs\":" + SpecsJson(Param(keys, values, "symbols"));
   if(cmd == "open")
      return OpenCmd(keys, values);
   if(cmd == "breakeven")
      return BreakevenCmd(Param(keys, values, "gid"));
   if(cmd == "day_pnl")
      return DayPnlJson();
   if(cmd == "close")
      return CloseCmd(Param(keys, values, "gid"));
   return JB("ok", false) + "," + JS("error", "comando sconosciuto: " + cmd);
  }

void Process(const string file_name)
  {
   string path = IN_DIR + file_name;
   string id = StringSubstr(file_name, 0, StringLen(file_name) - 4);   // senza ".req"
   string keys[], values[];
   if(!ReadRequest(path, keys, values))
      return;   // file ancora bloccato: si riprova al giro successivo
   FileDelete(path, FILE_COMMON);
   string cmd = Param(keys, values, "cmd");
   string body = "{" + JS("id", id) + "," + JS("cmd", cmd) + "," + JI("server_time", (long)TimeTradeServer()) + ","
                 + Handle(cmd, keys, values) + "}";
   WriteText(OUT_DIR + id + ".res", body);
  }

void WriteStatus()
  {
   string body = "{" + JS("ea_version", EA_VERSION) + ","
                 + JI("time_local", (long)TimeLocal()) + ","
                 + JI("time_gmt", (long)TimeGMT()) + ","
                 + JI("server_time", (long)TimeTradeServer()) + ","
                 + JI("login", AccountInfoInteger(ACCOUNT_LOGIN)) + ","
                 + JB("connected", (bool)TerminalInfoInteger(TERMINAL_CONNECTED)) + ","
                 + JB("terminal_trade_allowed", (bool)TerminalInfoInteger(TERMINAL_TRADE_ALLOWED)) + ","
                 + JB("ea_trade_allowed", (bool)MQLInfoInteger(MQL_TRADE_ALLOWED)) + ","
                 + JI("magic", Magic) + "}";
   WriteText(BASE_DIR + "status.json", body);
  }

//--- eventi ---------------------------------------------------------
int OnInit()
  {
   FolderCreate(BASE_DIR, FILE_COMMON);
   FolderCreate(IN_DIR, FILE_COMMON);
   FolderCreate(OUT_DIR, FILE_COMMON);
   FolderCreate(EVENTS_DIR, FILE_COMMON);
   if(!EventSetMillisecondTimer(TimerMs))
     {
      Print("signalbot: impossibile avviare il timer");
      return INIT_FAILED;
     }
   WriteStatus();
   g_last_heartbeat = TimeLocal();
   PrintFormat("signalbot: ponte %s avviato (magic %I64d)", EA_VERSION, Magic);
   CheckBreakevens();   // recupera i breakeven persi mentre l'EA era fermo
   return INIT_SUCCEEDED;
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
   PrintFormat("signalbot: ponte fermato (motivo %d)", reason);
  }

void OnTimer()
  {
   if(TimeLocal() - g_last_heartbeat >= HeartbeatSec)
     {
      WriteStatus();
      g_last_heartbeat = TimeLocal();
     }
   if(TimeLocal() - g_last_be_check >= BreakevenCheckSec)
     {
      CheckBreakevens();
      g_last_be_check = TimeLocal();
     }
   // prima si raccolgono i nomi, poi si elaborano: cancellare durante la ricerca non è sicuro
   string names[];
   string name;
   long h = FileFindFirst(IN_DIR + "*.req", name, FILE_COMMON);
   if(h == INVALID_HANDLE)
      return;
   do
     {
      int n = ArraySize(names);
      ArrayResize(names, n + 1);
      names[n] = name;
     }
   while(FileFindNext(h, name));
   FileFindClose(h);
   for(int i = 0; i < ArraySize(names); i++)
      Process(names[i]);
  }
// chiusure delle posizioni di signal_bot: evento per Python e breakeven immediato della TP2
void OnTradeTransaction(const MqlTradeTransaction &trans, const MqlTradeRequest &request, const MqlTradeResult &result)
  {
   if(trans.type != TRADE_TRANSACTION_DEAL_ADD || !HistoryDealSelect(trans.deal))
      return;
   if(HistoryDealGetInteger(trans.deal, DEAL_MAGIC) != Magic || HistoryDealGetInteger(trans.deal, DEAL_ENTRY) != DEAL_ENTRY_OUT)
      return;
   long position = HistoryDealGetInteger(trans.deal, DEAL_POSITION_ID);
   long reason   = HistoryDealGetInteger(trans.deal, DEAL_REASON);
   double profit = HistoryDealGetDouble(trans.deal, DEAL_PROFIT) + HistoryDealGetDouble(trans.deal, DEAL_SWAP)
                   + HistoryDealGetDouble(trans.deal, DEAL_COMMISSION);
   double price  = HistoryDealGetDouble(trans.deal, DEAL_PRICE);
   string symbol = HistoryDealGetString(trans.deal, DEAL_SYMBOL);
   string gid = "";
   int leg = 0;
   if(HistorySelectByPosition(position))
      for(int i = 0; i < HistoryDealsTotal(); i++)
        {
         ulong d = HistoryDealGetTicket(i);
         if(HistoryDealGetInteger(d, DEAL_ENTRY) == DEAL_ENTRY_IN)
            ParseComment(HistoryDealGetString(d, DEAL_COMMENT), gid, leg);
        }
   string why = reason == DEAL_REASON_TP ? "tp" : reason == DEAL_REASON_SL ? "sl" : "altro";
   WriteEvent(JS("type", "closed") + "," + JS("gid", gid) + "," + JI("leg", leg) + "," + JS("symbol", symbol) + ","
              + JS("reason", why) + "," + JN("price", price) + "," + JN("profit", profit) + ","
              + JI("position", position) + "," + JS("currency", AccountInfoString(ACCOUNT_CURRENCY)));
   if(leg == 1 && reason == DEAL_REASON_TP)
      CheckBreakevens();
  }
//+------------------------------------------------------------------+
