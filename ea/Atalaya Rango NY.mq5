//+------------------------------------------------------------------+
//| Atalaya Rango NY                                                 |
//| Ruptura del rango de 9:00 a 9:30 de Nueva York en el Nasdaq 100  |
//| Mismas reglas que la prueba de Atalaya (pestaña Ideas):          |
//|  - se marca el máximo y el mínimo de 9:00 a 9:30 (hora de NY)    |
//|  - se ponen dos órdenes stop, una en cada lado; la primera que   |
//|    entra anula la otra (una operación al día)                    |
//|  - stop al 0,45 % del precio (o fijo en puntos), objetivo 5 veces|
//|  - todo se cierra a las 16:00 de Nueva York                      |
//| Riesgo por operación en % del balance al empezar el día.         |
//+------------------------------------------------------------------+
#property copyright "Atalaya"
#property version   "1.30"
#property strict

#include <Trade\Trade.mqh>

input double RiesgoPct        = 0.5;    // Riesgo por operación (% del balance)
input double StopPct          = 0.45;   // Stop en % del precio de entrada (0 = usar StopPuntos)
input double StopPuntos       = 90;     // Stop fijo en puntos del índice (solo si StopPct = 0)
input double RiesgoMaxPct     = 1.0;    // Si el lote mínimo arriesga más que RiesgoPct, se acepta hasta este % (si no, no opera)
input double Objetivo         = 5.0;    // Objetivo = N veces el stop
input double TrailingR        = 2.0;    // Stop dinámico: cuando gana N veces el stop, el stop sigue al precio a N veces el stop (0 = no)
input int    ServidorMenosNY  = 7;      // Horas que va el reloj del servidor por delante de Nueva York (FTMO: 7)
input string InicioRango      = "09:00"; // Inicio del rango (hora de Nueva York)
input string FinRango         = "09:30"; // Fin del rango (hora de Nueva York)
input string Cierre           = "16:00"; // Cierre de todo (hora de Nueva York)
input double SpreadMaxPuntos  = 5;      // No poner órdenes si el diferencial es mayor (puntos del índice, 0 = sin filtro)
input double PararSiEquityPct = 0;      // Dejar de operar si la equity cae este % desde el inicio (0 = no)
input long   Magico           = 930930;

CTrade   trade;
int      diaHecho = -1;      // día (servidor) en que ya se pusieron órdenes
double   balanceDia = 0;
double   equityInicio = 0;

int Minutos(string hhmm) { return (int)StringToInteger(StringSubstr(hhmm, 0, 2)) * 60 + (int)StringToInteger(StringSubstr(hhmm, 3, 2)); }

// minuto del día en Nueva York y fecha del servidor
int MinutoNY(datetime t) { return (int)(((t - ServidorMenosNY * 3600) % 86400) / 60); }
datetime InicioDiaNY(datetime t) { datetime ny = t - ServidorMenosNY * 3600; return ny - ny % 86400 + ServidorMenosNY * 3600; }

double Punto() { return 1.0; }   // en índices el "punto" es una unidad de precio

int OnInit()
{
   trade.SetExpertMagicNumber(Magico);
   trade.SetTypeFillingBySymbol(_Symbol);   // cada bróker admite un tipo de ejecución distinto
   trade.SetDeviationInPoints(50);
   equityInicio = AccountInfoDouble(ACCOUNT_EQUITY);
   EventSetTimer(5);
   return INIT_SUCCEEDED;
}
void OnDeinit(const int r) { EventKillTimer(); }
void OnTimer() { Gestionar(); }
void OnTick()  { Gestionar(); }

bool HayPosicion()
{
   for (int i = PositionsTotal() - 1; i >= 0; i--)
      if (PositionGetSymbol(i) == _Symbol && PositionGetInteger(POSITION_MAGIC) == Magico) return true;
   return false;
}
int Pendientes()
{
   int n = 0;
   for (int i = OrdersTotal() - 1; i >= 0; i--)
   {
      ulong tk = OrderGetTicket(i);
      if (OrderGetString(ORDER_SYMBOL) == _Symbol && OrderGetInteger(ORDER_MAGIC) == Magico) n++;
   }
   return n;
}
void BorrarPendientes()
{
   for (int i = OrdersTotal() - 1; i >= 0; i--)
   {
      ulong tk = OrderGetTicket(i);
      if (OrderGetString(ORDER_SYMBOL) == _Symbol && OrderGetInteger(ORDER_MAGIC) == Magico) trade.OrderDelete(tk);
   }
}
void CerrarTodo()
{
   BorrarPendientes();
   for (int i = PositionsTotal() - 1; i >= 0; i--)
      if (PositionGetSymbol(i) == _Symbol && PositionGetInteger(POSITION_MAGIC) == Magico)
         trade.PositionClose(PositionGetInteger(POSITION_TICKET));
}

double Lotes(double distancia, bool compra, double precio)
{
   double paso = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP), mn = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN), mx = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   if (distancia <= 0 || paso <= 0) return 0;
   // lo que se pierde con 1 lote si salta el stop (vale para cualquier símbolo y divisa de la cuenta)
   double perdida1 = 0;
   double sl = compra ? precio - distancia : precio + distancia;
   if (!OrderCalcProfit(compra ? ORDER_TYPE_BUY : ORDER_TYPE_SELL, _Symbol, 1.0, precio, sl, perdida1) || perdida1 == 0)
   {
      double tv = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE), ts = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
      if (tv <= 0 || ts <= 0) return 0;
      perdida1 = distancia / ts * tv;
   }
   perdida1 = MathAbs(perdida1);
   double riesgo = balanceDia * RiesgoPct / 100.0;
   double lotes = MathFloor(riesgo / perdida1 / paso) * paso;
   if (lotes < mn)
   {
      // con este riesgo no llega al lote mínimo: se usa el mínimo solo si no arriesga más de RiesgoMaxPct
      if (mn * perdida1 <= balanceDia * RiesgoMaxPct / 100.0) lotes = mn;
      else
      {
         PrintFormat("Sin operar: el lote mínimo (%.2f) arriesgaría %.0f, más del %.2f %% del balance. Sube el riesgo o el balance.", mn, mn * perdida1, RiesgoMaxPct);
         return 0;
      }
   }
   return MathMin(lotes, mx);
}

double Distancia(double precio) { return StopPct > 0 ? precio * StopPct / 100.0 : StopPuntos * Punto(); }

void Seguir()
{
   if (TrailingR <= 0) return;
   int digitos = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   for (int i = PositionsTotal() - 1; i >= 0; i--)
   {
      if (PositionGetSymbol(i) != _Symbol || PositionGetInteger(POSITION_MAGIC) != Magico) continue;
      bool compra = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY;
      double e = PositionGetDouble(POSITION_PRICE_OPEN), sl = PositionGetDouble(POSITION_SL), tp = PositionGetDouble(POSITION_TP);
      double dist = Distancia(e), p = compra ? SymbolInfoDouble(_Symbol, SYMBOL_BID) : SymbolInfoDouble(_Symbol, SYMBOL_ASK);
      double fav = compra ? p - e : e - p;
      if (fav < TrailingR * dist) continue;
      double nuevo = NormalizeDouble(compra ? p - TrailingR * dist : p + TrailingR * dist, digitos);
      if ((compra && nuevo > sl + SymbolInfoDouble(_Symbol, SYMBOL_POINT)) || (!compra && (sl == 0 || nuevo < sl - SymbolInfoDouble(_Symbol, SYMBOL_POINT))))
         trade.PositionModify(PositionGetInteger(POSITION_TICKET), nuevo, tp);
   }
}

void Gestionar()
{
   datetime ahora = TimeCurrent();
   int m = MinutoNY(ahora);
   MqlDateTime d; TimeToStruct(ahora - ServidorMenosNY * 3600, d);
   if (d.day_of_week == 0 || d.day_of_week == 6) return;
   int hoy = d.day_of_year;
   int digitos = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);

   // cierre de la sesión
   if (m >= Minutos(Cierre))
   {
      if (HayPosicion() || Pendientes() > 0) CerrarTodo();
      return;
   }
   Seguir();
   // si ya ha entrado una, se borra la otra orden
   if (HayPosicion() && Pendientes() > 0) BorrarPendientes();

   // poner las órdenes una vez al día, al acabar el rango
   if (diaHecho == hoy || m < Minutos(FinRango)) return;
   if (m > Minutos(FinRango) + 60) { diaHecho = hoy; return; }   // si el EA arranca tarde, ese día no opera
   if (HayPosicion() || Pendientes() > 0) { diaHecho = hoy; return; }   // tras reiniciar el EA, no duplicar órdenes
   if (PararSiEquityPct > 0 && AccountInfoDouble(ACCOUNT_EQUITY) < equityInicio * (1 - PararSiEquityPct / 100.0)) { diaHecho = hoy; return; }

   datetime base = InicioDiaNY(ahora);
   datetime t0 = base + Minutos(InicioRango) * 60, t1 = base + Minutos(FinRango) * 60 - 1;
   double hi[], lo[];
   int n1 = CopyHigh(_Symbol, PERIOD_M1, t0, t1, hi), n2 = CopyLow(_Symbol, PERIOD_M1, t0, t1, lo);
   if (n1 < 20 || n2 < 20) { diaHecho = hoy; Print("Rango incompleto (", n1, " velas): hoy no se opera"); return; }
   double rh = hi[ArrayMaximum(hi)], rl = lo[ArrayMinimum(lo)];

   double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK), bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   double spread = ask - bid;
   if (SpreadMaxPuntos > 0 && spread > SpreadMaxPuntos * Punto()) return;   // se reintenta en el siguiente tick
   balanceDia = AccountInfoDouble(ACCOUNT_BALANCE);
   diaHecho = hoy;

   datetime expira = base + Minutos(Cierre) * 60;
   double nivelC = NormalizeDouble(rh + spread, digitos);   // la compra entra cuando el precio (bid) rompe el máximo
   double nivelV = NormalizeDouble(rl, digitos);
   // compra
   if (bid > rh)                                            // ya está por encima: a mercado, como en la prueba
   {
      double dist = Distancia(ask), lot = Lotes(dist, true, ask);
      if (lot > 0) trade.Buy(lot, _Symbol, 0, NormalizeDouble(ask - dist, digitos), NormalizeDouble(ask + Objetivo * dist, digitos), "Rango NY");
      return;
   }
   if (bid < rl)
   {
      double dist = Distancia(bid), lot = Lotes(dist, false, bid);
      if (lot > 0) trade.Sell(lot, _Symbol, 0, NormalizeDouble(bid + dist, digitos), NormalizeDouble(bid - Objetivo * dist, digitos), "Rango NY");
      return;
   }
   double dC = Distancia(nivelC), dV = Distancia(nivelV);
   double lC = Lotes(dC, true, nivelC), lV = Lotes(dV, false, nivelV);
   // si el símbolo no admite órdenes con hora de caducidad, se ponen sin ella (se borran igual al cierre)
   ENUM_ORDER_TYPE_TIME tipo = ((SymbolInfoInteger(_Symbol, SYMBOL_EXPIRATION_MODE) & SYMBOL_EXPIRATION_SPECIFIED) != 0) ? ORDER_TIME_SPECIFIED : ORDER_TIME_GTC;
   if (tipo == ORDER_TIME_GTC) expira = 0;
   bool okC = true, okV = true;
   if (lC > 0) okC = trade.BuyStop(lC, nivelC, _Symbol, NormalizeDouble(nivelC - dC, digitos), NormalizeDouble(nivelC + Objetivo * dC, digitos), tipo, expira, "Rango NY");
   if (!okC) PrintFormat("Orden de compra rechazada: %u %s", trade.ResultRetcode(), trade.ResultRetcodeDescription());
   if (lV > 0) okV = trade.SellStop(lV, nivelV, _Symbol, NormalizeDouble(nivelV + dV, digitos), NormalizeDouble(nivelV - Objetivo * dV, digitos), tipo, expira, "Rango NY");
   if (!okV) PrintFormat("Orden de venta rechazada: %u %s", trade.ResultRetcode(), trade.ResultRetcodeDescription());
   PrintFormat("Rango NY %s: máximo %.2f, mínimo %.2f, lotes %.2f / %.2f, ask %.2f, bid %.2f", TimeToString(base, TIME_DATE), rh, rl, lC, lV, ask, bid);
}
