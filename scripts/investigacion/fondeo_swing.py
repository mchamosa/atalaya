#!/usr/bin/env python3
"""Examen de fondeo (reglas tipo FTMO) con las estrategias swing que funcionaron en los backtests, 2016-hoy.
Estrategias (datos diarios, acciones grandes):
  A) Ruptura del máximo de 100 sesiones con volumen (>1,5x la media de 20) y compresión (ATR relativo bajo su mediana).
     Stop y salida: mínimo de 50 sesiones (canal).
  B) Rebote en el antiguo máximo roto (soporte): ruptura de 50 sesiones, sube >=10 %, vuelve a la zona (<=2 % encima):
     compra; stop 5 % bajo el nivel; objetivo el máximo previo; salida a las 120 sesiones. Con tendencia y mercado alcista.
Cuenta 100.000 $, riesgo 0,5 % por operación (500 $), máximo 4 posiciones, una por valor, nocional por posición <= 100 %
de la cuenta. Comisión 0,01 % por lado y financiación CFD 7 % anual sobre el nocional.
Reglas: 1-Step (objetivo 10 %, pérdida diaria 3 %, máxima 10 %) y 2-Step (10 % + 5 %, diaria 5 %, máxima 10 %).
La pérdida diaria se mide con los mínimos del día (peor caso). Se empieza un examen cada mes."""
import json, os, time, datetime as dt
import numpy as np, pandas as pd
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
src = open(os.path.join(ROOT, "scripts", "investigacion", "mejora_rupturas.py")).read()
ns = {"__file__": os.path.join(ROOT, "scripts", "investigacion", "mejora_rupturas.py")}
exec(src[:src.index("FILTERS =")], ns)
load, TICKERS, spy_ok = ns["load"], ns["TICKERS"], ns["spy_ok"]
CAP, RISK, MAXPOS, FEE, FIN = 100000.0, 500.0, 4, 0.0001, 0.07 / 360
START = pd.Timestamp("2016-01-01", tz="UTC")

def cand_breakout(d, sym):
    o, h, l, c, v = [d[k].values for k in ("open", "high", "low", "close", "vol")]
    n = len(d); idx = d.index
    top = d.high.rolling(100).max().shift().values; bot = d.low.rolling(50).min().shift().values
    v20 = d.vol.rolling(20).mean().shift().values
    atr = (pd.concat([d.high - d.low, (d.high - d.close.shift()).abs(), (d.low - d.close.shift()).abs()], axis=1).max(axis=1)).rolling(20).mean().values
    ar = atr / c; armed = pd.Series(ar).rolling(250).median().values
    r126 = (d.close / d.close.shift(126) - 1).values
    out = []; i = 260
    while i < n:
        if h[i] > top[i] and v20[i] and v[i] > 1.5 * v20[i] and ar[i - 1] < armed[i - 1] and idx[i] >= START:
            ent = max(o[i], top[i]); stop = bot[i]
            if not ent > stop:
                i += 1; continue
            path = []; k = i; ex = None
            while k < n:
                st_k = bot[k] if k > i else stop
                if k > i and l[k] <= st_k:
                    ex = (k, min(o[k], st_k)); break
                path.append((idx[k], l[k] if k > i else min(l[k], ent), c[k]))
                k += 1
            out.append({"sym": sym, "kind": "ruptura", "t0": idx[i], "ent": ent, "stop": stop, "path": path,
                        "exit": (idx[ex[0]], ex[1]) if ex else None, "score": r126[i - 1]})
            i = (ex[0] + 1) if ex else n
        else:
            i += 1
    return out

def cand_support(d, sym):
    o, h, l, c = [d[k].values for k in ("open", "high", "low", "close")]
    n = len(d); idx = d.index
    top = d.high.rolling(50).max().shift().values
    ma200 = d.close.rolling(200).mean().values
    mk = spy_ok.reindex(d.index).ffill().fillna(False).values
    r126 = (d.close / d.close.shift(126) - 1).values
    out = []; i = 260
    while i < n - 2:
        if c[i] > top[i]:
            L = top[i]; peak = h[i]; pi = i; t = None
            for k in range(i + 1, min(n, i + 250)):
                if h[k] > peak: peak, pi = h[k], k
                if peak >= L * 1.10 and k > pi and l[k] <= L * 1.02:
                    t = k; break
                if l[k] < L * 0.95 and peak < L * 1.10: break
            if t is not None and idx[t] >= START and c[t - 1] > ma200[t - 1] and mk[t - 1]:
                ent = min(o[t], L * 1.02); stop = L * 0.95
                if ent > stop * 1.005:
                    path = []; ex = None
                    for k in range(t, min(n, t + 120)):
                        if l[k] <= stop:
                            ex = (k, min(o[k], stop) if k > t else stop); path.append((idx[k], l[k], c[k])); break
                        if k > t and h[k] >= peak:
                            ex = (k, max(o[k], peak)); break
                        path.append((idx[k], l[k], c[k]))
                    if ex is None and t + 119 < n:
                        ex = (t + 119, c[t + 119])
                    out.append({"sym": sym, "kind": "soporte", "t0": idx[t], "ent": ent, "stop": stop, "path": path,
                                "exit": (idx[ex[0]], ex[1]) if ex else None, "score": r126[t - 1]})
            i = max(i + 1, (t or i) + 1)
        else:
            i += 1
    return out

cands = []
for sym in TICKERS:
    try:
        d = load(sym); time.sleep(0.3)
    except Exception as e:
        print(sym, e); continue
    if len(d) < 600: continue
    cands += cand_breakout(d, sym) + cand_support(d, sym)
    print(sym, len(cands), flush=True)
cal = [t for t in spy_ok.index if t >= START]
by_day = {}
for cnd in cands:
    by_day.setdefault(cnd["t0"], []).append(cnd)

def run(start, rules, kinds, risk=None, maxpos=None):
    global RISK, MAXPOS
    RISK = risk or 500.0; MAXPOS = maxpos or 4
    target, mdl, maxloss, phase2 = rules
    eq = CAP; held = []; phase = 1; base = CAP; days = 0; best_day = 0; prof_days = 0
    ph_target = target
    for day in cal:
        if day < start: continue
        days += 1
        day_open_eq = eq
        # posiciones abiertas: P/L del día
        worst = 0.0; real = 0.0; keep = []
        for p in held:
            pts = {x[0]: x for x in p["c"]["path"]}
            ex = p["c"]["exit"]
            if ex and ex[0] == day:
                pnl = p["sh"] * (ex[1] - p["last"]) - p["sh"] * ex[1] * FEE
                lowp = pts.get(day, (day, ex[1], ex[1]))[1]
                worst += p["sh"] * (min(lowp, ex[1]) - p["last"]); real += pnl
            elif day in pts:
                _, lo, cl = pts[day]
                worst += p["sh"] * (lo - p["last"]); real += p["sh"] * (cl - p["last"]) - p["sh"] * p["last"] * FIN
                p["last"] = cl; keep.append(p)
            else:
                keep.append(p)
        held = keep
        # entradas nuevas
        for c in sorted(by_day.get(day, []), key=lambda x: -(x["score"] if x["score"] == x["score"] else -9)):
            if c["kind"] not in kinds or len(held) >= MAXPOS or any(p["c"]["sym"] == c["sym"] for p in held): continue
            sh = RISK / (c["ent"] - c["stop"]); sh = min(sh, CAP / c["ent"])
            pts = {x[0]: x for x in c["path"]}
            lo, cl = pts.get(day, (day, c["ent"], c["ent"]))[1:]
            ex = c["exit"]
            if ex and ex[0] == day:
                real += sh * (ex[1] - c["ent"]) - 2 * sh * c["ent"] * FEE; worst += sh * (min(lo, ex[1]) - c["ent"])
            else:
                real += sh * (cl - c["ent"]) - sh * c["ent"] * FEE; worst += sh * (lo - c["ent"])
                held.append({"c": c, "sh": sh, "last": cl})
        if worst <= -mdl * CAP:
            return ("falla_diaria", days, phase)
        eq += real
        if eq <= CAP * (1 - maxloss):
            return ("falla_total", days, phase)
        if eq >= base + ph_target * CAP and not held and days >= 4:
            if phase2 and phase == 1:
                phase = 2; base = eq; ph_target = phase2; continue
            return ("aprueba", days, phase)
        if eq >= base + ph_target * CAP and held:
            if phase2 and phase == 1:
                phase = 2; base = eq; ph_target = phase2; continue
            return ("aprueba", days, phase)
        if days > 750:
            return ("sin_terminar", days, phase)
    return ("sin_terminar", days, phase)

starts = [t for t in cal if t.day <= 7 and t.weekday() == 0][:-6]
summary = {}
for kname, kinds in (("soportes", {"soporte"}), ("las dos", {"ruptura", "soporte"}), ("rupturas", {"ruptura"})):
    for risk, mp in ((500.0, 4), (1000.0, 4), (1000.0, 6), (1500.0, 6)):
        for rname, rules in (("1-Step", (0.10, 0.03, 0.10, None)), ("2-Step", (0.10, 0.05, 0.10, 0.05))):
            res = [run(s0, rules, kinds, risk, mp) for s0 in starts]
            cnt = {}
            for r in res: cnt[r[0]] = cnt.get(r[0], 0) + 1
            ok = [r[1] for r in res if r[0] == "aprueba"]
            key = f"{kname} | {rname} | riesgo {risk/1000:.1f}% | {mp} pos"
            summary[key] = {"examenes": len(res), "resultados": cnt, "aprueba_pct": round(100 * len(ok) / len(res), 1),
                            "sesiones_mediana": float(np.median(ok)) if ok else None, "sesiones_p75": float(np.percentile(ok, 75)) if ok else None}
            print(key, cnt, summary[key]["aprueba_pct"], summary[key]["sesiones_mediana"], flush=True)
stats = {}
for kind in ("ruptura", "soporte"):
    R = [((c["exit"][1] - c["ent"]) / (c["ent"] - c["stop"])) for c in cands if c["kind"] == kind and c["exit"]]
    stats[kind] = {"n": len(R), "R_medio": round(float(np.mean(R)), 3), "aciertos": round(100 * float(np.mean(np.array(R) > 0)), 1)}
json.dump({"run_at": dt.datetime.utcnow().isoformat() + "Z", "tickers": len(TICKERS), "candidatas": stats, "summary": summary},
          open(os.path.join(ROOT, "data", "investigacion_fondeo_swing2.json"), "w"), ensure_ascii=False, indent=1)
