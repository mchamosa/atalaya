#!/usr/bin/env python3
"""
Atalaya · Ideas en velas lentas (4 horas y diarias).

En velas de 1 hora los costes se comen la pequeña ventaja de las ideas. Con velas más largas el ATR es mayor,
el stop está más lejos y el mismo coste pesa mucho menos en R. Mismo método que ideas.py: pocas ideas con un
porqué, 4 ajustes fijos cada una, cuenta la mediana, compras y ventas juntas.
Las velas se construyen desde las de 1 hora, sin las de 20 a 22 UTC (cambio de día con precios falsos).
Escribe data/generador/ideas_lentas.json.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import motor as M  # noqa: E402
from ideas import evaluar, resumen, ajustes_txt  # noqa: E402

UTC = timezone.utc
MARCOS = {"H4": 4 * 3600, "D1": 86400}


def agrupar(t, o, h, l, c, seg):
    hr = (t % 86400) // 3600
    dow = ((t // 86400) + 3) % 7          # 0 = lunes … 6 = domingo
    ok = ~np.isin(hr, (20, 21, 22)) & (dow != 6) & (dow != 5)
    t, o, h, l, c = t[ok], o[ok], h[ok], l[ok], c[ok]
    b = t // seg * seg
    _, first = np.unique(b, return_index=True)
    last = np.r_[first[1:] - 1, len(t) - 1]
    return (b[first].astype(np.int64), o[first].copy(), np.maximum.reduceat(h, first), np.minimum.reduceat(l, first),
            c[last].copy())


def motor_lento(activo, seg):
    a = M.activos()[activo]
    E = M.Engine.__new__(M.Engine)
    E.cost, E.cost_rel, E.noise_ref = a.get("coste_abs", 0.0), a.get("coste_rel", 0.0), None
    E.t, E.o, E.h, E.l, E.c = agrupar(*M.load_bars(activo), seg)
    E.mat, E.names, E.a14 = M.build_signals(E.t, E.o, E.h, E.l, E.c)
    E.n, E.seg = len(E.t), seg
    E.hr = ((E.t % 86400) // 3600).astype(np.int64) if seg < 86400 else np.zeros(E.n, np.int64)
    cap = E.n // 2 + 10
    E.e = np.zeros(cap, np.int64); E.x = np.zeros(cap, np.int64); E.r = np.zeros(cap, np.float64)
    return E


def señales(E):
    h, l, c = E.h, E.l, E.c
    pc = np.r_[c[0], c[:-1]]
    out = {}
    por_dia = 86400 // E.seg
    for k, dias in (("ruptura_20", 20), ("ruptura_55", 55)):
        n = dias * por_dia
        hi, lo = M.rolling_max_prev(h, n), M.rolling_min_prev(l, n)
        out[k] = ((c > hi) & (pc <= hi), (c < lo) & (pc >= lo))
    s200, r2 = M.sma(c, 200), M.rsi(c, 2)
    out["rsi2"] = ((c > s200) & (r2 < 10), (c < s200) & (r2 > 90))
    e50, e200 = M.ema(c, 50), M.ema(c, 200)
    up = e50 > e200
    pup = np.r_[False, up[:-1]]
    out["cruce_medias"] = (up & ~pup, ~up & pup)
    return out


IDEAS = {
    "ruptura_20": {"nombre": "Ruptura de máximos y mínimos de 20 días",
                   "porque": "Seguimiento de tendencia clásico (tortugas): cuando el precio sale del rango de un mes suele seguir; se deja correr con stop dinámico.",
                   "ajustes": [(2, 6, 4, 4), (4, 6, 4, 4), (2, 5, 4, 0), (3, 6, 5, 3)]},
    "ruptura_55": {"nombre": "Ruptura de máximos y mínimos de 55 días",
                   "porque": "La versión lenta de las tortugas: menos señales y más grandes, pensada para las tendencias de meses.",
                   "ajustes": [(2, 6, 4, 4), (4, 6, 4, 4), (2, 5, 4, 0), (3, 6, 5, 3)]},
    "rsi2": {"nombre": "Retroceso corto con RSI(2) a favor de la media de 200",
             "porque": "Por encima de su media de 200 velas, las caídas bruscas de 2-3 velas suelen recuperarse pronto (y al revés en bajista).",
             "ajustes": [(4, 1, 1, 0), (5, 2, 1, 0), (4, 0, 0, 0), (5, 6, 0, 0)]},
    "cruce_medias": {"nombre": "Cruce de medias exponenciales 50 y 200",
                     "porque": "Entrar cuando la tendencia de medio plazo cambia de signo y aguantar mientras dure.",
                     "ajustes": [(4, 6, 5, 4), (5, 6, 5, 3), (3, 6, 5, 4), (4, 5, 5, 0)]},
}


def main():
    acts = {k: v for k, v in M.activos().items() if v.get("activo", True) and M.datos_listos(k)}
    cortes = M.load_json(M.DATA / "estado.json", {}).get("cortes")
    out = {"actualizado": datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ"), "cortes": cortes,
           "ajustes_txt": ajustes_txt(IDEAS), "marcos": {}}
    for marco, seg in MARCOS.items():
        res = {k: {"nombre": v["nombre"], "porque": v["porque"], "activos": {}} for k, v in IDEAS.items()}
        for a, info in acts.items():
            E = motor_lento(a, seg)
            C = M.Cuts(E, cortes or M.default_cuts(E, M.load_config()))
            for k, v in evaluar(E, C, señales(E), IDEAS).items():
                v["nombre"] = info["nombre"]
                res[k]["activos"][a] = v
        resumen(res)
        out["marcos"][marco] = res
        for k, v in res.items():
            print(marco, v["nombre"], {n: (x["activos_positivos"], x["r_ano_medio"]) for n, x in v["resumen"].items()}, flush=True)
    (M.DATA / "ideas_lentas.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


if __name__ == "__main__":
    main()
