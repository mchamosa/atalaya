#!/usr/bin/env python3
"""
Atalaya · Investigador · intento de tumbar la ruptura del Nasdaq (rango de 9:00 a 9:30 de Nueva York).

Mismas reglas que scripts/generador/nasdaq.py (objetivo 1:5, una al día, cierre a las 16:00) cambiando una cosa cada vez.
Los costes van en % del precio para que 2012 (2.700 puntos) y 2026 (más de 25.000) se traten igual.
Además lleva el simulado: operaciones posteriores al ALTA. Escribe data/investigador/nasdaq.json.
"""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI.parent / "generador"))
import nasdaq as N  # noqa: E402

OUT = AQUI.parents[1] / "data" / "investigador" / "nasdaq.json"
ALTA = "2027-01-01"
BASE = dict(stop=.0045, r0=540, r1=570, e1=960, coste=.0001, retraso=0, dobles=False, ratio=5)


def dias(t, o, h, l, c):
    out = []
    for d, a, b, m in N.dias(t):
        out.append((d, t[a:b], m, o[a:b], h[a:b], l[a:b], c[a:b]))
    return out


def simular(D, stop, r0, r1, e1, coste, retraso, dobles, ratio, azar=None):
    """Devuelve (t, r, r sin costes). retraso: velas de espera, entrando a la apertura. azar: lado al azar, misma hora."""
    res = []
    for d, t, m, o, h, l, c in D:
        g = (m >= r0) & (m < r1); s = np.where((m >= r1) & (m < 960))[0]
        if g.sum() < (r1 - r0) // 5 - 1 or len(s) < 10:
            continue
        rh, rl = h[g].max(), l[g].min(); q = s[m[s] < e1]
        up, dn = h[q] > rh, l[q] < rl
        iu = int(np.argmax(up)) if up.any() else 10**9; idn = int(np.argmax(dn)) if dn.any() else 10**9
        if min(iu, idn) == 10**9:
            continue
        j = q[min(iu, idn)]
        if iu == idn:                          # rompió los dos lados en la misma vela: no se sabe cuál fue antes
            if dobles == "pierde":
                res.append((int(t[j]), -1 - coste / (stop if stop < 1 else stop / o[j]), -1.0))
            elif dobles == "media":            # media de los dos órdenes posibles; quien entra de verdad se come una de las dos
                b = []; k_ = []
                for ld, e in ((1, max(rh, o[j])), (-1, min(rl, o[j]))):
                    jj = j + retraso
                    if retraso:
                        e = o[min(jj, s[-1])]
                    dist = stop if stop > 1 else e * stop
                    px, _, _ = N.salida(min(jj, s[-1]), s[-1] + 1, ld, e, e - ld * dist, e + ld * ratio * dist, h, l, c, None)
                    b.append(ld * (px - e) / dist); k_.append(coste * e / dist)
                res.append((int(t[j]), (sum(b) - sum(k_)) / 2, sum(b) / 2))
            continue
        lado = 1 if iu < idn else -1; e = max(rh, o[j]) if lado > 0 else min(rl, o[j])
        if retraso:
            j = j + retraso
            if j > s[-1]:
                continue
            e = o[j]
        if azar is not None and azar.random() < .5:
            lado = -lado
        dist = stop if stop > 1 else e * stop
        px, _, _ = N.salida(j, s[-1] + 1, lado, e, e - lado * dist, e + lado * ratio * dist, h, l, c, None)
        b = lado * (px - e) / dist
        res.append((int(t[j]), b - coste * e / dist, b))
    return res


def resumen(res):
    t = np.array([x[0] for x in res]); r = np.array([x[1] for x in res]); a = t.astype("datetime64[s]").astype("datetime64[Y]").astype(int) + 1970
    def f(m):
        x = r[m]; q = np.r_[0, np.cumsum(x)]
        return {"ops": int(m.sum()), "r": round(float(x.sum()), 1), "r_op": round(float(x.mean()), 3) if len(x) else 0,
                "pf": round(float(x[x > 0].sum() / max(-x[x < 0].sum(), 1e-9)), 2), "dd": round(float((np.maximum.accumulate(q) - q).max()), 1)}
    return {"2012-2021": f(a <= 2021), "2022-2025": f((a >= 2022) & (a <= 2025)), "2026": f(a == 2026),
            "por_ano": {int(y): round(float(r[a == y].sum()), 1) for y in np.unique(a)}}


def main():
    t, o, h, l, c = N.cargar(); D = dias(t, o, h, l, c)
    casos = [("Base: stop 0,45 %, coste 0,01 %", {}), ("Stop fijo de 90 puntos", {"stop": 90.0}),
             ("Coste 0,03 % (unos 8 puntos hoy)", {"coste": .0003}), ("Coste 0,05 % (unos 14 puntos hoy)", {"coste": .0005}),
             ("Entrada una vela más tarde (5 min)", {"retraso": 1}), ("Entrada dos velas más tarde", {"retraso": 2}),
             ("CORREGIDA: también cuentan las velas que rompen los dos lados", {"dobles": "media"}),
             ("Corregida, coste 0,03 %", {"dobles": "media", "coste": .0003}),
             ("Corregida, rango de 9:15 a 9:30", {"dobles": "media", "r0": 555}),
             ("Corregida, una vela más tarde", {"dobles": "media", "retraso": 1}),
             ("Corregida, stop 0,30 %", {"dobles": "media", "stop": .003}), ("Corregida, stop 0,60 %", {"dobles": "media", "stop": .006}),
             ("Corregida, stop fijo de 90 puntos", {"dobles": "media", "stop": 90.0}),
             ("Caso peor: esas velas son siempre pérdida completa", {"dobles": "pierde"}),
             ("Rango de 8:45 a 9:30", {"r0": 525}), ("Rango de 9:10 a 9:30", {"r0": 550}), ("Rango de 9:15 a 9:30", {"r0": 555}),
             ("Rango de 8:30 a 9:00", {"r0": 510, "r1": 540}), ("Rango de 9:30 a 10:00", {"r0": 570, "r1": 600}),
             ("Solo rupturas antes de las 11:00", {"e1": 660}),
             ("Stop 0,30 %", {"stop": .003}), ("Stop 0,60 %", {"stop": .006}), ("Objetivo 1:3", {"ratio": 3})]
    filas = []
    for n, k in casos:
        x = resumen(simular(D, **{**BASE, **k})); filas.append({"nombre": n, **x})
        print(f"{n:64}", *[(x[p]["ops"], x[p]["r"], x[p]["pf"]) for p in ("2012-2021", "2022-2025", "2026")], flush=True)
    base = simular(D, **{**BASE, "dobles": "media"}); r = np.array([x[1] for x in base]); real = r.mean()
    az = np.array([np.mean([x[1] for x in simular(D, **{**BASE, "dobles": "media"}, azar=np.random.default_rng(i))]) for i in range(200)])
    s = np.sort(r)[::-1]; sin = {"sin las 10 mejores": round(float(s[10:].sum()), 1), "sin el 5 % mejor": round(float(s[len(s) // 20:].sum()), 1)}
    alta = datetime.fromisoformat(ALTA).replace(tzinfo=timezone.utc).timestamp()
    nuevas = [x for x in simular(D, **{**BASE, "coste": .0003, "dobles": "media"}) if x[0] >= alta]
    sim = {"alta": ALTA, "ops": len(nuevas), "r": round(sum(x[1] for x in nuevas), 1), "regla": "stop 0,45 %, objetivo 1:5, coste 0,03 %"}
    d = {"actualizado": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "casos": filas, "total_r": round(float(r.sum()), 1), **{"extremos": sin},
         "azar": {"real_r_op": round(float(real), 3), "media": round(float(az.mean()), 3), "max": round(float(az.max()), 3),
                  "z": round(float((real - az.mean()) / az.std(ddof=1)), 2)}, "simulado": sim}
    print(d["azar"], sin, d["total_r"], filas[0]["por_ano"], filas[-1]["por_ano"], sim)
    OUT.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
