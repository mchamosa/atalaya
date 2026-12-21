#!/usr/bin/env python3
"""
Atalaya · Ideas: pocas ideas con un porqué, probadas en todos los activos con ajustes fijos.

No se busca la mejor combinación: cada idea tiene 4 ajustes (stop, objetivo, duración) decididos de antemano
y el resultado que cuenta es la MEDIANA de los 4. Compras y ventas van juntas (la idea en los dos sentidos).
Mismo simulador que el generador: costes de cada activo, huecos y cambio de día (20-23 UTC) sin operar.
Escribe data/generador/ideas.json.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import motor as M  # noqa: E402

UTC = timezone.utc


def niveles(E):
    t, o, h, l, c = E.t, E.o, E.h, E.l, E.c
    oh = (t % 86400) // 3600
    day = t // 86400
    uniq, first = np.unique(day, return_index=True)
    pos = np.searchsorted(uniq, day)
    hr_cierre = (oh + 1) % 24
    pc = np.concatenate(([c[0]], c[:-1]))

    def rango(h0, h1):   # máximo y mínimo de las velas que abren de h0 a h1-1, válido desde h1
        hh = np.where((oh >= h0) & (oh < h1), h, -np.inf)
        ll = np.where((oh >= h0) & (oh < h1), l, np.inf)
        rh = np.maximum.reduceat(hh, first)[pos]; rl = np.minimum.reduceat(ll, first)[pos]
        ok = (oh >= h1) & np.isfinite(rh) & np.isfinite(rl)
        return np.where(ok, rh, np.nan), np.where(ok, rl, np.nan)
    return t, o, h, l, c, oh, hr_cierre, pc, rango


def señales(E):
    t, o, h, l, c, oh, hc, pc, rango = niveles(E)
    out = {}
    # 1. rango asiático (00-07 UTC), primera ruptura entre las 07 y las 11 UTC
    ah, al = rango(0, 7)
    ventana = (hc >= 8) & (hc <= 11)
    out["asia"] = ((c > ah) & (pc <= ah) & ventana, (c < al) & (pc >= al) & ventana)
    # 2. primera hora de Nueva York (vela de las 13 UTC), ruptura entre las 14 y las 17 UTC
    nh, nl = rango(13, 14)
    v2 = (hc >= 15) & (hc <= 17)
    out["nueva_york"] = ((c > nh) & (pc <= nh) & v2, (c < nl) & (pc >= nl) & v2)
    # 3. retroceso a favor de la tendencia diaria (media de 20 días del cierre diario) con RSI(7) extremo
    day = t // 86400
    uniq, first = np.unique(day, return_index=True); pos = np.searchsorted(uniq, day)
    dclose = c[np.r_[first[1:] - 1, len(c) - 1]]
    d20 = M.sma(dclose, 20)
    pdc = np.where(pos > 0, dclose[np.maximum(pos - 1, 0)], np.nan)
    pd20 = np.where(pos > 0, d20[np.maximum(pos - 1, 0)], np.nan)
    r7 = M.rsi(c, 7)
    out["retroceso"] = ((pdc > pd20) & (r7 < 25), (pdc < pd20) & (r7 > 75))
    # 4. ruptura de máximos y mínimos de 100 velas
    hi = M.rolling_max_prev(h, 100); lo = M.rolling_min_prev(l, 100)
    out["ruptura_100"] = ((c > hi) & (pc <= hi), (c < lo) & (pc >= lo))
    return out


IDEAS = {
    "asia": {"nombre": "Ruptura del rango asiático en la apertura de Londres",
             "porque": "La sesión asiática suele moverse poco; Londres trae el volumen y a menudo rompe ese rango y sigue en esa dirección.",
             "ajustes": [(1, 1, 1, 0), (1, 3, 1, 0), (2, 3, 2, 0), (1, 6, 2, 2)]},
    "nueva_york": {"nombre": "Ruptura de la primera hora de Nueva York",
                   "porque": "La apertura americana (datos, flujo de órdenes) marca la dirección del resto de la tarde.",
                   "ajustes": [(1, 1, 1, 0), (1, 3, 1, 0), (2, 3, 2, 0), (1, 6, 2, 2)]},
    "retroceso": {"nombre": "Retroceso a favor de la tendencia diaria",
                  "porque": "En tendencia, los excesos horarios contra ella suelen corregirse: se compra la sobreventa en tendencia alcista y al revés.",
                  "ajustes": [(2, 1, 2, 0), (2, 2, 2, 0), (3, 2, 3, 0), (2, 0, 2, 3)]},
    "ruptura_100": {"nombre": "Ruptura de máximos y mínimos de 100 velas con stop dinámico",
                    "porque": "Seguimiento de tendencia clásico: las rupturas de varios días tienden a continuar; se deja correr con stop dinámico.",
                    "ajustes": [(2, 0, 4, 3), (3, 0, 4, 3), (2, 0, 5, 2), (3, 6, 4, 0)]},
}
# índices en SL_OPTS, TP_OPTS, MB_OPTS, TR_OPTS:
#   SL [1, 1.5, 2, 2.5, 3, 4] · TP [1, 1.5, 2, 3, 4, 6, sin] · MB [6, 12, 24, 48, 96, 240] · TR [0, 1, 1.5, 2, 3]


def tramo(E, g, i0, i1):
    n, net, pf, dd, wr = E.stats(g, i0, i1)
    yrs = max((E.t[min(i1, E.n) - 1] - E.t[i0]) / (365.25 * 86400), 1e-9) if i1 > i0 else 1
    return {"ops": int(n), "r": round(float(net), 2), "pf": round(float(min(pf, 99)), 2),
            "dd": round(float(dd), 2), "r_ano": round(float(net / yrs), 2)}


def evaluar(E, C, sig, ideas):
    """Prueba cada idea (señales de compra y venta) con sus ajustes fijos en un motor ya cargado."""
    out = {}
    base = E.mat
    for k, idea in ideas.items():
        lg, sh = sig[k]
        E.mat = np.ascontiguousarray(np.vstack([np.nan_to_num(lg).astype(np.uint8), np.nan_to_num(sh).astype(np.uint8)]))
        E.mat[:, :210] = 0
        filas = []
        for sl, tp, mb, tr in idea["ajustes"]:
            fila = {}
            for nombre, (i0, i1) in (("muestra", (C.is0, C.oos0)), ("fuera", (C.oos0, C.ho0)), ("reserva", (C.ho0, E.n))):
                L = tramo(E, {"dir": 1, "c": [0], "sl": sl, "tp": tp, "mb": mb, "tr": tr}, i0, i1)
                S = tramo(E, {"dir": -1, "c": [1], "sl": sl, "tp": tp, "mb": mb, "tr": tr}, i0, i1)
                yrs = max((E.t[min(i1, E.n) - 1] - E.t[i0]) / (365.25 * 86400), 1e-9)
                fila[nombre] = {"ops": L["ops"] + S["ops"], "r": round(L["r"] + S["r"], 2),
                                "r_ano": round((L["r"] + S["r"]) / yrs, 2), "compras": L["r"], "ventas": S["r"]}
            filas.append(fila)

        def rop(cm):   # R por operación (muestra + fuera de muestra), mediana de los ajustes
            vals = []
            for sl, tp, mb, tr in idea["ajustes"]:
                r = n = 0
                for d, ci in ((1, 0), (-1, 1)):
                    x = E.stats({"dir": d, "c": [ci], "sl": sl, "tp": tp, "mb": mb, "tr": tr}, C.is0, C.ho0, cost=cm)
                    r += x[1]; n += x[0]
                vals.append(r / max(n, 1))
            return round(float(np.median(vals)), 3)
        med = {n: {"r_ano": round(float(np.median([f[n]["r_ano"] for f in filas])), 2),
                   "ops": int(np.median([f[n]["ops"] for f in filas])),
                   "positivos": sum(f[n]["r"] > 0 for f in filas)} for n in ("muestra", "fuera", "reserva")}
        out[k] = {"mediana": med, "ajustes": filas, "r_op_sin_costes": rop(0.0), "r_op_con_costes": rop(1.0)}
    E.mat = base
    return out


def resumen(res):
    for v in res.values():
        tabla = list(v["activos"].values())
        v["resumen"] = {n: {"activos_positivos": sum(x["mediana"][n]["r_ano"] > 0 for x in tabla), "activos": len(tabla),
                            "r_ano_medio": round(float(np.mean([x["mediana"][n]["r_ano"] for x in tabla])), 2) if tabla else 0}
                        for n in ("muestra", "fuera", "reserva")}


def ajustes_txt(ideas):
    return {k: [f"stop {M.fmt(M.SL_OPTS[s])} ATR, " + (f"objetivo {M.fmt(M.TP_OPTS[t])} ATR" if M.TP_OPTS[t] else "sin objetivo")
                + f", máx. {M.MB_OPTS[m]} velas" + (f", stop dinámico {M.fmt(M.TR_OPTS[r])} ATR" if r else "")
                for s, t, m, r in v["ajustes"]] for k, v in ideas.items()}


def main():
    acts = {k: v for k, v in M.activos().items() if v.get("activo", True) and M.datos_listos(k)}
    cortes = M.load_json(M.DATA / "estado.json", {}).get("cortes")
    res = {k: {"nombre": v["nombre"], "porque": v["porque"], "activos": {}} for k, v in IDEAS.items()}
    for a, info in acts.items():
        E = M.engine_for(a)
        C = M.Cuts(E, cortes or M.default_cuts(E, M.load_config()))
        sig = señales(E)
        for k, v in evaluar(E, C, sig, IDEAS).items():
            v["nombre"] = info["nombre"]
            res[k]["activos"][a] = v
        print(a, "hecho", flush=True)
    resumen(res)
    out = {"actualizado": datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ"), "cortes": cortes,
           "ajustes_txt": ajustes_txt(IDEAS),
           "ideas": res}
    (M.DATA / "ideas.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    for k, v in res.items():
        print(v["nombre"], {n: (x["activos_positivos"], x["r_ano_medio"]) for n, x in v["resumen"].items()})


if __name__ == "__main__":
    main()
