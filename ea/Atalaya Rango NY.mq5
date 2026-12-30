//+------------------------------------------------------------------+
//| Atalaya Rango NY                                                 |
//| Ruptura del rango de 9:00 a 9:30 de Nueva York en el Nasdaq 100  |
//| Mismas reglas que la prueba de Atalaya (pestaña Ideas):          |
//|  - se marca el máximo y el mínimo de 9:00 a 9:30 (hora de NY)    |
//|  - se entra a mercado en la primera ruptura de uno de los dos    |
//|    lados (una operación al día)                                  |
//|  - stop al 0,45 % del precio (o fijo en puntos), objetivo 5 veces|
//|  - todo se cierra a las 16:00 de Nueva York                      |
//| Riesgo por operación en % del balance al empezar el día.         |
//| 1.70: recompras en los retrocesos cuando la operación ya gana;   |
//|       todas comparten el stop, que sube con el precio.           |
//| 1.80: riesgo con freno: si el balance cae FrenoCaidaPct % desde  |
//|       el inicial, se arriesga RiesgoFrenoPct en vez de RiesgoPct.|
//+------------------------------------------------------------------+
#property copyright "Atalaya"
#property version   "1.80"
#property strict

#include <Trade\Trade.mqh>

input double RiesgoPct        = 0.75;   // Riesgo por operación (% del balance)
input double RiesgoFrenoPct   = 0.4;    // Riesgo cuando la cuenta va en pérdidas (freno)
input double FrenoCaidaPct    = 4.0;    // Se frena si el balance cae este % desde el inicial (0 = sin freno)
input double BalanceInicial   = 0;      // Balance inicial de la cuenta o del examen (0 = el que haya al arrancar el EA)
input double StopPct          = 0.45;   // Stop en % del precio de entrada (0 = usar StopPuntos)
input double StopPuntos       = 90;     // Stop fijo en puntos del índice (solo si StopPct = 0)
input double RiesgoMaxPct     = 1.0;    // Si el lote mínimo arriesga más que RiesgoPct, se acepta hasta este % (si no, no opera)
input double Objetivo         = 5.0;    // Objetivo = N veces el stop
input double TrailingR        = 1.5;    // Stop dinámico: cuando gana N veces el stop, el stop sigue al precio a N veces el stop (0 = no)
input int    ServidorMenosNY  = 7;      // Horas que va el reloj del servidor por delante de Nueva York (FTMO: 7)
input string InicioRango      = "09:00"; // Inicio del rango (hora de Nueva York)
input string FinRango         = "09:30"; // Fin del rango (hora de Nueva York)
input string Cierre           = "16:00"; // Cierre de todo (hora de Nueva York)
input bool   ConfirmarCierre  = true;   // Entrar solo cuando una vela de 5 minutos CIERRA fuera del rango (false = al primer toque)
input ENUM_TIMEFRAMES MarcoConfirmar = PERIOD_M5; // Vela que tiene que cerrar fuera del rango (M1, M5, M15...)
input int    Recompras          = 2;    // Recompras como máximo en los retrocesos (0 = no)
input double RecompraTrasR      = 1.5;  // Se arma la recompra cuando el precio avanza N veces el stop desde la última entrada
input double RecompraRetrocesoR = 0.5;  // Se recompra cuando retrocede N veces el stop desde el máximo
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
   double base = BalanceInicial > 0 ? BalanceInicial : equityInicio;
   bool freno = FrenoCaidaPct > 0 && balanceDia < base * (1 - FrenoCaidaPct / 100.0);
   double riesgo = balanceDia * (freno ? RiesgoFrenoPct : RiesgoPct) / 100.0;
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

// estado de la operación del día (la primera entrada manda: stop dinámico y objetivo salen de ella)
double   e1 = 0, dist1 = 0, lot1 = 0, mejor = 0, refRecompra = 0;
int      lado = 0, recomprasHechas = 0;
bool     armado = false;

double StopActual()
{
   for (int i = PositionsTotal() - 1; i >= 0; i--)
      if (PositionGetSymbol(i) == _Symbol && PositionGetInteger(POSITION_MAGIC) == Magico) return PositionGetDouble(POSITION_SL);
   return 0;
}

void Seguir()
{
   if (!HayPosicion()) { lado = 0; return; }
   int digitos = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   if (lado == 0)
   {
      // el EA se ha reiniciado con posiciones abiertas: se toma como primera la más antigua
      datetime t0 = 0;
      for (int i = PositionsTotal() - 1; i >= 0; i--)
      {
         if (PositionGetSymbol(i) != _Symbol || PositionGetInteger(POSITION_MAGIC) != Magico) continue;
         datetime t = (datetime)PositionGetInteger(POSITION_TIME);
         if (t0 == 0 || t < t0)
         {
            t0 = t; e1 = PositionGetDouble(POSITION_PRICE_OPEN); lot1 = PositionGetDouble(POSITION_VOLUME);
            lado = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY ? 1 : -1;
         }
      }
      dist1 = Distancia(e1); mejor = e1; refRecompra = e1; recomprasHechas = Recompras; armado = false;   // tras reiniciar no se recompra
   }
   double p = lado > 0 ? SymbolInfoDouble(_Symbol, SYMBOL_BID) : SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   if ((p - mejor) * lado > 0) mejor = p;
   if (TrailingR <= 0 || (mejor - e1) * lado < TrailingR * dist1) return;
   double nuevo = NormalizeDouble(mejor - lado * TrailingR * dist1, digitos);
   for (int i = PositionsTotal() - 1; i >= 0; i--)
   {
      if (PositionGetSymbol(i) != _Symbol || PositionGetInteger(POSITION_MAGIC) != Magico) continue;
      double sl = PositionGetDouble(POSITION_SL), tp = PositionGetDouble(POSITION_TP);
      if ((lado > 0 && nuevo > sl + SymbolInfoDouble(_Symbol, SYMBOL_POINT)) || (lado < 0 && (sl == 0 || nuevo < sl - SymbolInfoDouble(_Symbol, SYMBOL_POINT))))
         trade.PositionModify(PositionGetInteger(POSITION_TICKET), nuevo, tp);
   }
}

void Recomprar()
{
   if (Recompras <= 0 || lado == 0 || recomprasHechas >= Recompras || !HayPosicion()) return;
   int digitos = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   if ((mejor - refRecompra) * lado >= RecompraTrasR * dist1) armado = true;
   if (!armado) return;
   double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK), bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   if (SpreadMaxPuntos > 0 && ask - bid > SpreadMaxPuntos * Punto()) return;
   double precio = lado > 0 ? ask : bid, nivel = mejor - lado * RecompraRetrocesoR * dist1;
   if ((precio - nivel) * lado > 0) return;                       // aún no ha retrocedido lo suficiente
   double sl = StopActual();
   if (sl == 0 || (precio - sl) * lado <= 0) return;               // el stop común tiene que quedar por debajo (compras) o por encima (ventas)
   double tp = NormalizeDouble(e1 + lado * Objetivo * dist1, digitos);
   bool ok = lado > 0 ? trade.Buy(lot1, _Symbol, 0, sl, tp, "Recompra") : trade.Sell(lot1, _Symbol, 0, sl, tp, "Recompra");
   if (ok)
   {
      recomprasHechas++; refRecompra = precio; armado = false;
      PrintFormat("Recompra %d de %d: %.2f lotes a %.2f (stop común %.2f)", recomprasHechas, Recompras, lot1, precio, sl);
   }
   else PrintFormat("Recompra rechazada: %u %s", trade.ResultRetcode(), trade.ResultRetcodeDescription());
}

// estado del día: rango medido y si ya se ha entrado
double   rangoMax = 0, rangoMin = 0;
int      diaRango = -1, diaEntrada = -1;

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
   Recomprar();
   if (m < Minutos(FinRango)) return;

   // 1) al acabar el rango, medirlo una vez
   if (diaRango != hoy)
   {
      if (m > Minutos(FinRango) + 60) { diaRango = hoy; diaEntrada = hoy; return; }   // el EA arrancó tarde: hoy no
      if (PararSiEquityPct > 0 && AccountInfoDouble(ACCOUNT_EQUITY) < equityInicio * (1 - PararSiEquityPct / 100.0)) { diaRango = hoy; diaEntrada = hoy; return; }
      datetime base = InicioDiaNY(ahora);
      datetime t0 = base + Minutos(InicioRango) * 60, t1 = base + Minutos(FinRango) * 60 - 1;
      double hi[], lo[];
      int n1 = CopyHigh(_Symbol, PERIOD_M1, t0, t1, hi), n2 = CopyLow(_Symbol, PERIOD_M1, t0, t1, lo);
      diaRango = hoy;
      if (n1 < 20 || n2 < 20) { diaEntrada = hoy; Print("Rango incompleto (", n1, " velas): hoy no se opera"); return; }
      rangoMax = hi[ArrayMaximum(hi)]; rangoMin = lo[ArrayMinimum(lo)];
      balanceDia = AccountInfoDouble(ACCOUNT_BALANCE);
      if (HayPosicion()) diaEntrada = hoy;                       // tras reiniciar el EA con una abierta
      PrintFormat("Rango NY %s: máximo %.2f, mínimo %.2f", TimeToString(base, TIME_DATE), rangoMax, rangoMin);
   }
   // 2) entrar a mercado en la primera ruptura (como en la prueba de Atalaya); una vez al día
   if (diaEntrada == hoy || HayPosicion()) return;
   double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK), bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   if (SpreadMaxPuntos > 0 && ask - bid > SpreadMaxPuntos * Punto()) return;   // diferencial anormal: se espera
   bool compra = bid > rangoMax, venta = bid < rangoMin;
   if (ConfirmarCierre)
   {
      // la última vela de 5 minutos ya cerrada, y que haya empezado después del fin del rango
      datetime tv = iTime(_Symbol, MarcoConfirmar, 1);
      if (tv < InicioDiaNY(ahora) + Minutos(FinRango) * 60) return;
      double cv = iClose(_Symbol, MarcoConfirmar, 1);
      compra = cv > rangoMax; venta = cv < rangoMin;
   }
   if (!compra && !venta) return;
   double precio = compra ? ask : bid, dist = Distancia(precio), lot = Lotes(dist, compra, precio);
   diaEntrada = hoy;
   if (lot <= 0) return;
   bool ok = compra ? trade.Buy(lot, _Symbol, 0, NormalizeDouble(ask - dist, digitos), NormalizeDouble(ask + Objetivo * dist, digitos), "Rango NY")
                    : trade.Sell(lot, _Symbol, 0, NormalizeDouble(bid + dist, digitos), NormalizeDouble(bid - Objetivo * dist, digitos), "Rango NY");
   if (!ok) { PrintFormat("Orden rechazada: %u %s", trade.ResultRetcode(), trade.ResultRetcodeDescription()); diaEntrada = -1; }
   else
   {
      e1 = precio; dist1 = dist; lot1 = lot; lado = compra ? 1 : -1; mejor = precio; refRecompra = precio; recomprasHechas = 0; armado = false;
      PrintFormat("Entrada %s %.2f lotes a %.2f (rango %.2f - %.2f)", compra ? "compra" : "venta", lot, precio, rangoMin, rangoMax);
   }
}
