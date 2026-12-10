#!/usr/bin/env python3
"""Rotación de sectores: ¿mejora el rebote en soporte (y la ruptura) si solo se opera el sector fuerte?
Y como estrategia propia: cada mes, los 3 sectores más fuertes frente al SPY. 2016-hoy."""
import json, os, time, datetime as dt
import numpy as np, pandas as pd
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
src = open(os.path.join(ROOT, "scripts", "investigacion", "fondeo_swing.py")).read()
g = {"__file__": os.path.join(ROOT, "scripts", "investigacion", "fondeo_swing.py")}
exec(src[:src.index("cands = []")], g)
exec(src[src.index("def run("):src.index("starts = [")], g)
load, TICKERS, START = g["load"], g["TICKERS"], g["START"]
SECT = {}
for etf, syms in {
    "XLK": "AAPL MSFT NVDA AVGO ADBE CRM AMD INTC CSCO ORCL IBM QCOM TXN AMAT LRCX MU ADI PANW NOW INTU",
    "XLY": "AMZN TSLA HD NKE MCD BKNG SBUX LOW", "XLC": "GOOGL META NFLX DIS T VZ",
    "XLF": "BRK-B JPM V MA BAC GS MS C WFC AXP SCHW BLK SPGI", "XLV": "UNH JNJ LLY MRK ABBV PFE ISRG AMGN GILD BMY CVS CI ELV",
    "XLE": "XOM CVX COP SLB EOG", "XLP": "PG COST PEP KO WMT TGT", "XLI": "CAT BA GE UBER UPS HON LMT RTX DE MMM",
    "XLRE": "PLD AMT", "XLU": "NEE DUK SO"}.items():
    for s in syms.split(): SECT[s] = etf
ETFS = sorted(set(SECT.values()))
px = {}
for e in ETFS + ["SPY"]:
    px[e] = load(e).close; time.sleep(0.3)
P = pd.DataFrame(px).ffill()
rs = {n: (P / P.shift(n)).sub(P["SPY"] / P["SPY"].shift(n), axis=0) for n in (21, 63, 126)}
rank63 = rs[63][ETFS].rank(axis=1, ascending=False)
# candidatas con su sector
cands = []
for sym in TICKERS:
    try:
        d = load(sym); time.sleep(0.3)
    except Exception as e:
        print(sym, e); continue
    if len(d) < 600: continue
    for c in g["cand_breakout"](d, sym) + g["cand_support"](d, sym):
        e = SECT.get(sym); t = c["t0"]
        prev = P.index[P.index < t]
        if e is None or not len(prev) or e not in P or np.isnan(P[e].loc[prev[-1]]):
            c.update(rs21=None, rs63=None, top3=None)
        else:
            j = prev[-1]
            c.update(rs21=bool(rs[21].loc[j, e] > 0), rs63=bool(rs[63].loc[j, e] > 0), rs126=bool(rs[126].loc[j, e] > 0),
                     top3=bool(rank63.loc[j, e] <= 3))
        cands.append(c)
    print(sym, len(cands), flush=True)
g["cands"] = cands
g["cal"] = [t for t in g["spy_ok"].index if t >= START]
FILT = {"sin filtro": lambda c: True, "sector fuerte 1 mes": lambda c: c.get("rs21") is not False,
        "sector fuerte 3 meses": lambda c: c.get("rs63") is not False, "sector fuerte 6 meses": lambda c: c.get("rs126") is not False,
        "top 3 sectores (3 meses)": lambda c: c.get("top3") is not False, "sector débil 3 meses": lambda c: c.get("rs63") is False}
starts = [t for t in g["cal"] if t.day <= 7 and t.weekday() == 0][:-6]
out = {"candidatas": {}, "examen": {}}
for kind in ("soporte", "ruptura"):
    for fn, f in FILT.items():
        R = [((c["exit"][1] - c["ent"]) / (c["ent"] - c["stop"])) for c in cands if c["kind"] == kind and c["exit"] and f(c)]
        if R:
            out["candidatas"][f"{kind} | {fn}"] = {"n": len(R), "aciertos": round(100 * float(np.mean(np.array(R) > 0)), 1),
                                                    "R_medio": round(float(np.mean(R)), 3)}
            print(kind, fn, out["candidatas"][f"{kind} | {fn}"], flush=True)
for fn in ("sin filtro", "sector fuerte 3 meses", "top 3 sectores (3 meses)", "sector fuerte 1 mes", "sector fuerte 6 meses"):
    g["by_day"] = {}
    for c in cands:
        if FILT[fn](c): g["by_day"].setdefault(c["t0"], []).append(c)
    for kname, kinds in (("soportes", {"soporte"}), ("las dos", {"soporte", "ruptura"})):
        for rname, rules, risk, mp in (("2-Step 1% 4 pos", (0.10, 0.05, 0.10, 0.05), 1000.0, 4),
                                        ("1-Step 0,5% 4 pos", (0.10, 0.03, 0.10, None), 500.0, 4),
                                        ("2-Step 1% 6 pos", (0.10, 0.05, 0.10, 0.05), 1000.0, 6)):
            res = [g["run"](s0, rules, kinds, risk, mp) for s0 in starts]
            cnt = {}
            for r in res: cnt[r[0]] = cnt.get(r[0], 0) + 1
            ok = [r[1] for r in res if r[0] == "aprueba"]
            key = f"{fn} | {kname} | {rname}"
            out["examen"][key] = {"resultados": cnt, "aprueba_pct": round(100 * len(ok) / len(res), 1),
                                  "sesiones_mediana": float(np.median(ok)) if ok else None}
            print(key, cnt, out["examen"][key]["aprueba_pct"], out["examen"][key]["sesiones_mediana"], flush=True)
# estrategia de rotación pura: cada mes, los 3 sectores con mejor fuerza a 3 meses
M = P[ETFS + ["SPY"]].resample("ME").last()
mom = (M[ETFS] / M[ETFS].shift(3))
rets = M.pct_change()
eq_rot, eq_spy, rows = 1.0, 1.0, []
for i in range(4, len(M) - 1):
    if M.index[i] < START: continue
    top = mom.iloc[i].dropna().nlargest(3).index
    r = rets.iloc[i + 1][top].mean() - 0.0005 * 2
    eq_rot *= 1 + r; eq_spy *= 1 + rets.iloc[i + 1]["SPY"]
    rows.append((str(M.index[i + 1].date()), eq_rot, eq_spy))
eqr = np.array([x[1] for x in rows]); eqs = np.array([x[2] for x in rows])
dd = lambda e: float((e / np.maximum.accumulate(e) - 1).min() * 100)
yrs = len(rows) / 12
out["rotacion_pura"] = {"meses": len(rows), "anual_rotacion": round((eqr[-1] ** (1 / yrs) - 1) * 100, 1),
                        "anual_spy": round((eqs[-1] ** (1 / yrs) - 1) * 100, 1), "caida_max_rotacion": round(dd(eqr), 1),
                        "caida_max_spy": round(dd(eqs), 1)}
print(out["rotacion_pura"])
json.dump(out, open(os.path.join(ROOT, "data", "investigacion_fondeo_rotacion.json"), "w"), ensure_ascii=False, indent=1)
