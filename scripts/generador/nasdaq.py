#!/usr/bin/env python3
"""
Atalaya · Prueba del reel: Nasdaq, rango de 9:00 a 9:30 de Nueva York en velas de 5 minutos.

Reglas tal como se cuentan: se marca el máximo y el mínimo de 9:00 a 9:30 (hora de Nueva York); se entra en cuanto
el precio rompe uno de los dos (orden en el nivel, sin esperar al cierre; si abre más allá, al precio de apertura);
stop a 90 puntos; objetivo 5 veces el stop (1:5) o 10 veces (1:10, la versión «optimizada»); una operación al día.
Variantes: stop fijo de 90 puntos o proporcional (0,45 % del precio); cerrar al final de la sesión (16:00) o dejarla
hasta stop u objetivo (máx. 10 días); con o sin «promediada» (una segunda posición igual a mitad de camino del stop).
Control: entrar cada día a las 9:30 sin esperar la ruptura, con las mismas salidas (si eso gana lo mismo, la
ruptura no aporta nada).
Costes: 2 puntos por posición. Si en una misma vela se tocan stop y objetivo, cuenta el stop.
Resultados en R: 1 R = lo que arriesga una posición. Con promediada se llega a arriesgar 1,5 R.
Escribe data/generador/nasdaq.json.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
DIR = ROOT / "data" / "generador" / "nasdaq"
UTC, NY = timezone.utc, ZoneInfo("America/New_York")
COSTE = 2.0


def cargar():
    filas = []
    for f in sorted(DIR.glob("*.csv")):
        a = np.loadtxt(f, delimiter=",", skiprows=1, ndmin=2)
        if len(a):
            filas.append(a)
    a = np.vstack(filas)
    a = a[np.argsort(a[:, 0])]
    return a[:, 0].astype(np.int64), a[:, 1], a[:, 2], a[:, 3], a[:, 4]


def dias(t):
    """Para cada día: índices de las velas y minuto de Nueva York de cada vela."""
    d_utc = t // 86400
    uniq, first = np.unique(d_utc, return_index=True)
    last = np.r_[first[1:], len(t)]
    out = []
    for d, a, b in zip(uniq, first, last):
        off = datetime.fromtimestamp(int(d) * 86400 + 15 * 3600, UTC).astimezone(NY).utcoffset().total_seconds()
        mins = ((t[a:b] + off) % 86400) // 60
        out.append((int(d), a, b, mins))
    return out


def salida(i0, fin, lado, e, sl, tp, h, l, c, add):
    """Recorre desde la vela i0 (la de entrada). Devuelve (precio de salida, índice, promediada hecha)."""
    hh, ll = h[i0:fin], l[i0:fin]
    if lado > 0:
        st, ob = ll <= sl, hh >= tp
        ad = ll <= add if add is not None else None
    else:
        st, ob = hh >= sl, ll <= tp
        ad = hh >= add if add is not None else None
    ob[0] = False                                   # en la vela de entrada solo se mira el stop
    js = np.argmax(st) if st.any() else len(st)
    jo = np.argmax(ob) if ob.any() else len(ob)
    if js <= jo and js < len(st):
        j, px = js, sl
    elif jo < len(ob):
        j, px = jo, tp
    else:
        j, px = len(st) - 1, c[fin - 1]
    hecha = bool(ad is not None and ad[:j + 1].any())
    return px, i0 + j, hecha


def simular(t, o, h, l, c, D, stop, ratio, hasta, prom, control):
    res = []                                        # (t, lado, r)
    n = len(D)
    libre = 0                                       # no se abre otra mientras siga una abierta
    for k, (d, a, b, mins) in enumerate(D):
        if a < libre:
            continue
        rng = (mins >= 540) & (mins < 570)
        ses = np.where((mins >= 570) & (mins < 960))[0]
        if rng.sum() < 5 or len(ses) < 10:
            continue
        rh, rl = h[a:b][rng].max(), l[a:b][rng].min()
        i_ses = a + ses
        if control:
            lados = [(1, i_ses[0], o[i_ses[0]]), (-1, i_ses[0], o[i_ses[0]])]
        else:
            up = h[i_ses] > rh; dn = l[i_ses] < rl
            iu = np.argmax(up) if up.any() else 10**9
            idn = np.argmax(dn) if dn.any() else 10**9
            if iu == idn == 10**9 or iu == idn:     # sin ruptura, o las dos en la misma vela: no se opera
                continue
            j = i_ses[min(iu, idn)]
            if iu < idn:
                lados = [(1, j, max(rh, o[j]))]
            else:
                lados = [(-1, j, min(rl, o[j]))]
        if hasta == "sesion":
            fin = i_ses[-1] + 1
        else:
            fin = D[min(k + 10, n - 1)][2]
        for lado, j, e in lados:
            dist = stop if stop > 1 else e * stop
            sl, tp = e - lado * dist, e + lado * ratio * dist
            add = e - lado * dist / 2 if prom else None
            px, jx, hecha = salida(j, fin, lado, e, sl, tp, h, l, c, add)
            r = (lado * (px - e) - COSTE) / dist
            if hecha:
                r += (lado * (px - add) - COSTE) / dist
            res.append((int(t[j]), lado, r))
            libre = max(libre, jx + 1)
    return res


def tramos(res, cortes):
    out = {}
    t = np.array([x[0] for x in res]); lado = np.array([x[1] for x in res]); r = np.array([x[2] for x in res])
    lim = {"muestra": (None, cortes["fuera_de_muestra"]), "fuera": (cortes["fuera_de_muestra"], cortes["reserva"]),
           "reserva": (cortes["reserva"], None)}
    for nombre, (d0, d1) in lim.items():
        m = np.ones(len(t), bool)
        if d0: m &= t >= datetime.fromisoformat(d0).replace(tzinfo=UTC).timestamp()
        if d1: m &= t < datetime.fromisoformat(d1).replace(tzinfo=UTC).timestamp()
        yrs = max((t[m].max() - t[m].min()) / (365.25 * 86400), 0.5) if m.any() else 1
        x = {}
        for nl, ml in (("total", m), ("compras", m & (lado > 0)), ("ventas", m & (lado < 0))):
            rr = r[ml]
            g, p = rr[rr > 0].sum(), -rr[rr < 0].sum()
            eq = np.cumsum(rr); dd = float((np.maximum.accumulate(np.r_[0, eq]) - np.r_[0, eq]).max()) if len(rr) else 0
            x[nl] = {"ops": int(len(rr)), "r": round(float(rr.sum()), 1), "r_ano": round(float(rr.sum() / yrs), 1),
                     "pf": round(float(min(g / p, 99)) if p > 0 else 0, 2), "dd": round(dd, 1),
                     "aciertos": round(float((rr > 0).mean() * 100), 0) if len(rr) else 0}
        out[nombre] = x
    por_ano = {}
    for ti, ri in zip(t, r):
        y = datetime.fromtimestamp(int(ti), UTC).year
        por_ano[y] = por_ano.get(y, 0) + ri
    out["por_ano"] = {str(k): round(v, 1) for k, v in sorted(por_ano.items())}
    return out


def main():
    meta = json.loads((DIR / "meta.json").read_text())
    t, o, h, l, c = cargar()
    D = dias(t)
    est = json.loads((ROOT / "data" / "generador" / "estado.json").read_text())
    cortes = est.get("cortes") or {"fuera_de_muestra": "2022-01-01", "reserva": "2026-01-01"}
    variantes = []
    ops = {}
    for stop, stxt in ((90.0, "stop fijo 90 puntos"), (0.0045, "stop 0,45 % del precio")):
        for ratio in (5, 10):
            for hasta, htxt in (("sesion", "cierre a las 16:00"), ("dias", "hasta stop u objetivo (máx. 10 días)")):
                for prom in (False, True):
                    nombre = f"{stxt} · objetivo 1:{ratio} · {htxt}" + (" · con promediada" if prom else "")
                    sim = simular(t, o, h, l, c, D, stop, ratio, hasta, prom, False)
                    if ratio == 5 and hasta == "sesion" and not prom:
                        ops[stxt] = [[x[0], round(x[2], 4)] for x in sim]
                    r = tramos(sim, cortes)
                    ctl = tramos(simular(t, o, h, l, c, D, stop, ratio, hasta, prom, True), cortes)
                    variantes.append({"nombre": nombre, "reel": stop == 90 and ratio == 5 and prom and hasta == "sesion",
                                      "ruptura": r, "control": ctl})
                    print(nombre, {k: (r[k]["total"]["r_ano"], ctl[k]["total"]["r_ano"]) for k in ("muestra", "fuera", "reserva")}, flush=True)
    out = {"actualizado": datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ"), "cortes": cortes,
           "datos": {"desde": datetime.fromtimestamp(int(t[0]), UTC).strftime("%Y-%m-%d"),
                     "hasta": datetime.fromtimestamp(int(t[-1]), UTC).strftime("%Y-%m-%d"),
                     "velas": int(len(t)), "dias": len(D), "completo": meta.get("completo", False)},
           "variantes": variantes}
    (ROOT / "data" / "generador" / "nasdaq_ops.json").write_text(json.dumps(ops, separators=(",", ":")))
    (ROOT / "data" / "generador" / "nasdaq.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
