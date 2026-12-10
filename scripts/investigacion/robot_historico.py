"""Robot de niveles hacia atrás con strikes redondos como niveles (no hay histórico de interés abierto).
Velas de 5 min de Yahoo: los últimos 60 días. Misma regla que el robot: vela que toca el nivel y cierra
del otro lado, stop 0,35 % del precio al otro lado del nivel, objetivo 2R o cierre de sesión.
Después, simulación con reglas de FTMO (100.000 $, 0,25 % de riesgo, 5 posiciones a la vez)."""
import json, os, subprocess, sys, statistics as st, random, collections
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "yfinance"], check=False)
import yfinance as yf
from zoneinfo import ZoneInfo
NY = ZoneInfo("America/New_York")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SYMS = ["SPY", "QQQ", "IWM", "AAPL", "NVDA", "MSFT", "AMZN", "META", "GOOGL", "TSLA",
        "AMD", "AVGO", "NFLX", "PLTR", "COIN", "JPM", "XOM", "LLY"]
STOP, RT, FEE_R = 0.0035, 2.0, 0.03

def step(px):
    return 1 if px < 50 else 5 if px < 200 else 5 if px < 500 else 10

trades = []
for sym in SYMS:
    h = yf.Ticker(sym).history(period="60d", interval="5m", auto_adjust=False).dropna()
    days = collections.defaultdict(list)
    for i, r in h.iterrows():
        t = i.tz_convert(NY)
        days[t.date().isoformat()].append((t.strftime("%H:%M"), float(r["Open"]), float(r["High"]), float(r["Low"]), float(r["Close"])))
    prev_close = None
    for day in sorted(days):
        bars = [b for b in days[day] if "09:30" <= b[0] < "16:00"]
        if not bars:
            continue
        ref = prev_close or bars[0][1]
        prev_close = bars[-1][4]
        sp = step(ref)
        lv = [k * sp for k in range(int(ref * 0.95 // sp), int(ref * 1.05 // sp) + 2)]
        used, open_t = set(), None
        for j in range(1, len(bars)):
            tm, o, hi, lo, cl = bars[j]
            pc = bars[j - 1][4]
            if open_t:
                lg = open_t["side"] == "compra"
                if (lo <= open_t["stop"]) if lg else (hi >= open_t["stop"]):
                    open_t.update(r=-1.0, t_out=tm); trades.append(open_t); open_t = None
                elif (hi >= open_t["target"]) if lg else (lo <= open_t["target"]):
                    open_t.update(r=RT, t_out=tm); trades.append(open_t); open_t = None
                if open_t:
                    continue
            if tm < "09:35":
                continue
            for k in lv:
                if k in used:
                    continue
                side = "compra" if (pc > k and lo <= k < cl) else "venta" if (pc < k and hi >= k > cl) else None
                if not side:
                    continue
                sg = 1 if side == "compra" else -1
                stop = k - sg * cl * STOP
                dist = abs(cl - stop)
                open_t = {"date": day, "sym": sym, "side": side, "level": k, "t_in": tm, "entry": cl, "stop": stop,
                          "target": cl + sg * RT * dist, "dist_pct": 100 * abs(cl / k - 1)}
                used.add(k)
                break
        if open_t:
            lg = open_t["side"] == "compra"
            dist = abs(open_t["entry"] - open_t["stop"])
            open_t.update(r=(bars[-1][4] - open_t["entry"]) / dist * (1 if lg else -1), t_out="16:00")
            trades.append(open_t)
    print(sym, len([t for t in trades if t["sym"] == sym]))

def daily(trs, maxpos=5):
    out = {}
    for day in sorted(set(t["date"] for t in trs)):
        ts = sorted([t for t in trs if t["date"] == day], key=lambda t: t["t_in"])
        op, tk = [], []
        for t in ts:
            op = [x for x in op if x["t_out"] > t["t_in"]]
            if len(op) >= maxpos:
                continue
            op.append(t); tk.append(t["r"] - FEE_R)
        out[day] = tk
    return out

def ftmo(dr, risk=250, cap=100000):
    eq, peak, res = 0, 0, []
    phase, start, log = 1, None, []
    for day, rs in dr.items():
        d = sum(rs) * risk
        eq += d
        log.append((day, round(d), round(eq)))
    return log

summary = {}
for name, sel in [("todos", lambda t: True), ("cerca del nivel (<0,15 %)", lambda t: t["dist_pct"] < 0.15),
                  ("solo ETF", lambda t: t["sym"] in ("SPY", "QQQ", "IWM")), ("sin primera media hora", lambda t: t["t_in"] >= "10:00"),
                  ("solo compras", lambda t: t["side"] == "compra"), ("solo ventas", lambda t: t["side"] == "venta")]:
    trs = [t for t in trades if sel(t)]
    rs = [t["r"] for t in trs]
    dr = daily(trs)
    flat = [r for v in dr.values() for r in v]
    log = ftmo(dr)
    worst = min(x[1] for x in log) if log else 0
    eqs = [x[2] for x in log]
    mdd = 0; pk = 0
    for e in eqs:
        pk = max(pk, e); mdd = min(mdd, e - pk)
    # días hasta +10 % sin romper reglas, empezando en cada día posible
    starts = []
    days_l = list(dr.keys())
    for s0 in range(len(days_l)):
        eq = 0; res = None
        for k, day in enumerate(days_l[s0:], 1):
            d = sum(dr[day]) * 250
            if d <= -5000: res = ("falla_dia", k); break
            eq += d
            if eq <= -10000: res = ("falla_total", k); break
            if eq >= 10000 and k >= 4: res = ("aprueba", k); break
        starts.append(res or ("sin_terminar", None))
    c = collections.Counter(x[0] for x in starts)
    summary[name] = {"ops": len(rs), "ops_ftmo": len(flat), "aciertos": round(100 * sum(r > 0 for r in rs) / len(rs), 1) if rs else None,
                     "r_medio": round(st.mean(rs), 3) if rs else None, "r_total_ftmo": round(sum(flat), 1),
                     "usd_ftmo": round(sum(flat) * 250), "peor_dia_usd": worst, "max_caida_usd": round(mdd),
                     "sesiones": len(dr), "arranques": dict(c),
                     "dias_aprobar_mediana": st.median([x[1] for x in starts if x[0] == "aprueba"]) if c.get("aprueba") else None}
    print(name, summary[name])
json.dump({"summary": summary, "equity_todos": ftmo(daily(trades))}, open(os.path.join(ROOT, "data", "investigacion_robot_historico.json"), "w"), ensure_ascii=False, indent=1)
