#!/usr/bin/env python3
"""
Atalaya · Investigador · búsqueda continua, al estilo StrategyQuant.

Recorre TODAS las combinaciones de un disparo, hasta 4 filtros y una salida: con la misma regla en todos los
activos y, aparte, cada activo con las suyas.
Cada año se queda con las mejores según los 4 años anteriores y se apunta lo que hacen el año siguiente.
La misma búsqueda entera se repite en mundos barajados (señales desplazadas en el tiempo): es la vara de medir la suerte.
Una tarea = (etapa, marco, mundo). El mundo 0 es el real. Guarda el avance y sigue donde lo dejó.

  python scripts/investigador/continuo.py --minutos 290
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import sys
import time
from datetime import datetime, timezone
from multiprocessing import Pool

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import indicadores as I  # noqa: E402
import indices as IX  # noqa: E402
import motor as M  # noqa: E402
from motor import njit  # noqa: E402
from probar import cargar, ano_de, OUT, AVISO  # noqa: E402

EST = OUT / "continuo.json"
# etapa = filtros como máximo. En 5 minutos, hasta 3 y sin dejar nada abierto de un día para otro.
PLAN = [(2, "H4"), (2, "M5"), (2, "D1"), (2, "H1"), (3, "H4"), (3, "D1"), (3, "H1"), (3, "M5"), (4, "H4"), (4, "D1"), (4, "H1")]
A0, NA, ENTRENO, A1 = 2012, 16, 4, 2016                  # años 2012 a 2027
CARTERA, POR_DISPARO, MIN_OPS, MIN_OPS_UNO = 20, 2, 200, 60
VERSION = 2                                              # 2: además de la regla común, cada activo con sus propias reglas
RONDA = 20                                               # mundos barajados por ronda
PASO = {"H1": 120, "H4": 30, "D1": 5}                    # el desplazamiento son semanas enteras: respeta la hora
SALIDAS = list(I.SALIDAS)


@njit(cache=True)
def resultados(o, h, l, c, a, hr, fin, d, sl_, tp_, mb, tr, ca, cr, R, G, X):
    """Resultado de entrar tras cada vela i (igual que motor.simulate), con costes, sin costes, y vela de salida."""
    n = len(c)
    for i in range(n):
        X[i] = -1
        if i < 210 or i >= n - 1 or a[i] <= 0 or fin[i] != fin[i + 1] or (hr[i + 1] >= 20 and hr[i + 1] <= 22):
            continue
        e = i + 1; F = fin[e]; ent = o[e]; risk = sl_ * a[i]; sl = ent - d * risk; tp = ent + d * tp_ * a[i]; best = ent; j = e; px = c[e]
        while True:
            if hr[j] >= 20 and hr[j] <= 22 and j < n - 1:
                j += 1; continue
            if tr > 0 and (best - d * tr * a[i] - sl) * d > 0:
                sl = best - d * tr * a[i]
            ad = l[j] if d > 0 else h[j]; fa = h[j] if d > 0 else l[j]
            if (ad - sl) * d <= 0:
                px = o[j] if (o[j] - sl) * d < 0 else sl; break
            if tp_ > 0 and (fa - tp) * d >= 0:
                px = o[j] if (o[j] - tp) * d > 0 else tp; break
            if j - e + 1 >= mb or j >= F:
                px = c[j]; break
            if (fa - best) * d > 0:
                best = fa
            j += 1
        g = (px - ent) * d / risk; G[i] = g; R[i] = g - (ca + ent * cr) / risk; X[i] = j


@njit(cache=True)
def barrer(ev, mk, ini, R, G, X, Y, combos, S):
    """Suma por combinación y año. ev: velas con disparo, mk: filtros cumplidos, ini: tramos por activo y lado."""
    for k in range(len(combos)):
        q = combos[k]
        for s in range(len(ini) - 1):
            libre = -1
            for z in range(ini[s], ini[s + 1]):
                if (mk[z] & q) != q or ev[z] < libre or X[z] < 0:
                    continue
                y = Y[z]
                if y >= 0:
                    r = R[z]; w = s // 2; S[k, w, y, 0] += 1; S[k, w, y, 1] += r; S[k, w, y, 2] += r * r; S[k, w, y, 3] += G[z]
                libre = X[z]


DATOS: dict = {}


def velas(a, marco):
    """(velas, hora para evitar el cambio de día, última vela de cada sesión, costes)"""
    if marco != "M5":
        v = cargar(a, marco); hr = ((v.t % 86400) // 3600).astype(np.int64) if marco != "D1" else np.zeros(v.n, np.int64)
        x = M.activos()[a]; return v, hr, np.full(v.n, v.n - 1), float(x.get("coste_abs", 0)), float(x.get("coste_rel", 0))
    x = IX.INDICES[a]; v = I.Velas(*(z.copy() for z in IX.cargar(IX.ROOT / "data" / "generador" / x["dir"])))
    corte = np.flatnonzero(np.r_[np.diff(v.t) > 3 * 3600, True]); fin = corte[np.searchsorted(corte, np.arange(v.n))]
    return v, np.zeros(v.n, np.int64), fin, float(x["coste"]), 0.0


def preparar(marco, gen):
    """Por activo: señales, filtros en bits y resultados de cada salida. Una vez por marco y proceso."""
    if DATOS.get("clave") == (marco, gen["n"]):
        return DATOS["a"]
    DATOS.clear(); out = []
    for a in (gen["activos"] if marco != "M5" else list(IX.INDICES)):
        v, hr, fin, ca, cr = velas(a, marco); ses, ini = np.unique(fin, return_index=True)
        sen = [[np.nan_to_num(np.asarray(x, float)) > 0 for x in I.DISPAROS[k][1](v)] for k in gen["disparos"]]
        mks = [np.zeros(v.n, np.int64), np.zeros(v.n, np.int64)]
        for b, k in enumerate(gen["filtros"]):
            for s, x in enumerate(I.FILTROS[k][1](v)):
                mks[s] |= (np.nan_to_num(np.asarray(x, float)) > 0).astype(np.int64) << b
        sal = {}
        for nom in SALIDAS:
            sl, tp, mb, tr = I.SALIDAS[nom]
            for s in (0, 1):
                R, G, X = np.zeros(v.n), np.zeros(v.n), np.zeros(v.n, np.int64)
                resultados(v.o, v.h, v.l, v.c, v.a, hr, fin, 1 - 2 * s, M.SL_OPTS[sl], M.TP_OPTS[tp], M.MB_OPTS[mb], M.TR_OPTS[tr],
                           ca, cr, R, G, X)
                sal[nom, s] = (R, G, X)
        y = ano_de(np.r_[v.t[1:], v.t[-1]]) - A0; y[(y < 0) | (y >= NA)] = -1
        out.append({"n": v.n, "sen": sen, "mk": mks, "sal": sal, "y": y, "t": v.t, "ini": ini, "fin": ses, "dia": np.searchsorted(ses, np.arange(v.n))})
    DATOS.update(clave=(marco, gen["n"]), a=out)
    return out


def eventos(D, d, mundo, marco, nom):
    ev, mk, R, G, X, Y, T, ini = [], [], [], [], [], [], [], [0]
    fr = np.random.default_rng(5000 + mundo).uniform(.1, .9) if mundo else 0
    for x in D:
        k = int(fr * x["n"]) // PASO[marco] * PASO[marco] if marco != "M5" else int(fr * len(x["ini"]))
        for s in (0, 1):
            e = np.flatnonzero(x["sen"][d][s][210:]) + 210; m = x["mk"][s][e]
            if mundo:
                if marco == "M5":              # mismo momento de la sesión, otro día
                    q = x["dia"][e]; w = (q + k) % len(x["ini"]); e2 = x["ini"][w] + e - x["ini"][q]; b = e2 <= x["fin"][w]; e, m = e2[b], m[b]
                else:
                    e = (e + k) % x["n"]
                o = np.argsort(e, kind="stable"); e, m = e[o], m[o]
            r, g, sx = x["sal"][nom, s]
            ev.append(e); mk.append(m); R.append(r[e]); G.append(g[e]); X.append(sx[e]); Y.append(x["y"][e]); T.append(x["t"][np.minimum(e + 1, x["n"] - 1)])
            ini.append(ini[-1] + len(e))
    return [np.concatenate(z) for z in (ev, mk, R, G, X, Y, T)] + [np.array(ini)]


def mascaras(nf, hasta):
    return np.array([sum(1 << b for b in c) for k in range(hasta + 1) for c in itertools.combinations(range(nf), k)], np.int64)


def un_disparo(arg):
    marco, mundo, d, etapa, gen = arg
    D = preparar(marco, gen); ms = mascaras(len(gen["filtros"]), etapa); mejores = {}
    for si, nom in enumerate(SALIDAS):
        ev, mk, R, G, X, Y, _, ini = eventos(D, d, mundo, marco, nom)
        for p in range(0, len(ms), 4000):
            q = ms[p:p + 4000]; S = np.zeros((len(q), len(D), NA, 4)); barrer(ev, mk, ini, R, G, X, Y, q, S)
            for ac in range(-1, len(D)):       # -1: todos juntos; después, cada activo por separado
                U = S.sum(1) if ac < 0 else S[:, ac]; minimo = MIN_OPS if ac < 0 else MIN_OPS_UNO
                for j in range(A1 - A0, NA):
                    w = U[:, j - ENTRENO:j]; N, s, c2 = w[..., 0].sum(1), w[..., 1].sum(1), w[..., 2].sum(1)
                    N1 = np.maximum(N, 1); sd = np.sqrt(np.maximum(c2 / N1 - (s / N1) ** 2, 1e-9))
                    t = np.where((N >= minimo) & ((w[..., 1] > 0).sum(1) >= 3), s / N1 / sd * np.sqrt(N1), -9)
                    for z in (np.argpartition(-t, POR_DISPARO)[:POR_DISPARO] if len(t) > POR_DISPARO else np.argsort(-t)):
                        if t[z] > 1:
                            mejores.setdefault((ac, j), []).append([round(float(t[z]), 3), d, int(q[z]), si, int(U[z, j, 0]), round(float(U[z, j, 1]), 3), round(float(U[z, j, 3]), 3)])
    return len(ms) * len(SALIDAS), {j: sorted(v, reverse=True)[:POR_DISPARO] for j, v in mejores.items()}


def tarea(pool, etapa, marco, mundo, gen):
    n, todos = 0, {}
    for k, m in pool.imap_unordered(un_disparo, [(marco, mundo, d, etapa, gen) for d in range(len(gen["disparos"]))]):
        n += k
        for j, v in m.items():
            todos.setdefault(j, []).extend(v)
    cart = {j: sorted(v, reverse=True)[:CARTERA] for j, v in todos.items()}; res = {}
    for ac in range(-1, len(DATOS["a"])):
        anos = {A0 + j: [sum(x[4] for x in v), round(sum(x[5] for x in v) / CARTERA, 2), round(sum(x[6] for x in v) / CARTERA, 2)] for (a_, j), v in cart.items() if a_ == ac}
        pr = [v for y, v in anos.items() if y <= 2025]
        res[ac] = {"r": round(sum(v[1] for v in pr), 2), "bruto": round(sum(v[2] for v in pr), 2), "ops": sum(v[0] for v in pr), "anos": {str(k): v for k, v in sorted(anos.items())}}
    return n, res, cart


def texto(x, gen):
    f = [I.FILTROS[k][0] for b, k in enumerate(gen["filtros"]) if x[2] >> b & 1]
    return I.DISPAROS[gen["disparos"][x[1]]][0] + " · " + (" · ".join(f) or "Sin filtro") + " · " + I.salida_txt(SALIDAS[x[3]])


def nueva_generacion(n):
    acts = [k for k, v in M.activos().items() if v.get("activo", True) and M.datos_listos(k)]
    return {"n": n, "fecha": hoy(), "disparos": list(I.DISPAROS), "filtros": [k for k in I.FILTROS if k != "ninguno"], "activos": acts}


def hoy():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def siguiente(E):
    """Ronda a ronda: cada etapa y marco, el mundo real y 20 barajados; después, más mundos en todas."""
    for ronda in range(1, 11):
        for et, ma in PLAN:
            hechos = E["resultados"].get(f"{et}|{ma}", {}).get("mundos", {})
            for w in range(ronda * RONDA + 1):
                if str(w) not in hechos:
                    return et, ma, w
    return None


def lista(marco, gen):
    return gen["activos"] if marco != "M5" else list(IX.INDICES)


def veredicto(real, az, pruebas):
    z = (real["r"] - az.mean()) / max(az.std(ddof=1), 1e-9); p = .5 * math.erfc(z / math.sqrt(2)); lim = .05 / pruebas
    an = [v[1] > 0 for y, v in real["anos"].items() if int(y) <= 2025]; x2 = 2 * real["r"] - real["bruto"]
    return {"r": real["r"], "azar": round(float(az.mean()), 2), "azar_max": round(float(az.max()), 2), "p": round(float(p), 5), "umbral": round(lim, 6),
            "doble_costes": round(x2, 2), "anos_bien": sum(an), "anos": len(an), "mundos": len(az),
            "ok": bool(p < lim and real["r"] > 0 and x2 > 0 and sum(an) >= .6 * len(an))}


def juzgar(E, k):
    """La regla común y cada activo por separado. Probar en más sitios da más ocasiones de acertar por suerte: se descuenta."""
    x = E["resultados"][k]; real = x["mundos"].get("0"); az = [v for w, v in x["mundos"].items() if w != "0"]
    if real is None or len(az) < RONDA:
        return
    marco = k.split("|")[1]; nom = lista(marco, E["generacion"]); n = len(PLAN) * E["generacion"]["n"]; altas = x.setdefault("altas", {})
    x["juicio"] = veredicto(real, np.array([v["r"] for v in az]), 2 * n)
    x["por_activo"] = {a: veredicto(x["real_activo"][a], np.array([v["a"][i] for v in az]), 2 * n * len(nom)) for i, a in enumerate(nom)}
    for a, v in [("todos", x["juicio"])] + list(x["por_activo"].items()):
        if v["ok"] and a not in altas:
            altas[a] = hoy()
            AVISO.write_text(json.dumps({"fecha": hoy(), "titulo": "Investigador de Atalaya", "mensaje": f"Pasa a simulado: {a}, {marco}, hasta {k.split('|')[0]} filtros."}, ensure_ascii=False), encoding="utf-8")


def seguimiento(E):
    """Reglas elegidas para este año: fijas desde su alta, solo suman las operaciones posteriores ya cerradas."""
    for k, x in E["resultados"].items():
        if not x.get("cartera"):
            continue
        marco = k.split("|")[1]; D = preparar(marco, E["generacion"]); nom = lista(marco, E["generacion"]); x["seguimiento"] = {}
        t0 = datetime.strptime(x["cartera_alta"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc).timestamp()
        for quien, reglas in x["cartera"].items():
            DD = D if quien == "todos" else [D[nom.index(quien)]]; n = 0; r_ = 0.0
            for c in reglas:
                ev, mk, R, G, X, Y, T, ini = eventos(DD, c[1], 0, marco, SALIDAS[c[3]])
                for s in range(len(ini) - 1):
                    a, b = ini[s], ini[s + 1]; libre = -1
                    for z in a + np.flatnonzero((mk[a:b] & c[2]) == c[2]):
                        if ev[z] >= libre and X[z] >= 0:
                            libre = X[z]
                            if T[z] >= t0 and X[z] < DD[s // 2]["n"] - 1:
                                n += 1; r_ += R[z]
            x["seguimiento"][quien] = {"ops": int(n), "r": round(float(r_) / CARTERA, 2)}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--minutos", type=float, default=290); ap.add_argument("--procesos", type=int, default=os.cpu_count())
    a = ap.parse_args(); t0 = time.time()
    E = M.load_json(EST, None) or {"combinaciones": 0, "horas": 0, "dias": {}, "resultados": {}, "historial": [], "generacion": nueva_generacion(1), "version": VERSION}
    if E.get("version") != VERSION:            # cambió la forma de juzgar: se empieza otra generación
        E.update(version=VERSION, generacion=nueva_generacion(E["generacion"]["n"] + 1), resultados={})
    if siguiente(E) is None:
        E["historial"].append({"n": E["generacion"]["n"], "fin": hoy(), "resultados": {k: v.get("juicio") for k, v in E["resultados"].items()}})
        E["generacion"] = nueva_generacion(E["generacion"]["n"] + 1); E["resultados"] = {}
    seguimiento(E); dur = {}
    while True:
        s = siguiente(E)
        if s is None or time.time() - t0 + dur.get(s[:2], 60) * 1.1 > a.minutos * 60:
            break
        et, ma, w = s; t1 = time.time(); k = f"{et}|{ma}"
        preparar(ma, E["generacion"])          # antes de repartir: los procesos comparten estos datos
        with Pool(a.procesos) as pool:
            n, res, cart = tarea(pool, et, ma, w, E["generacion"])
        dur[s[:2]] = time.time() - t1
        x = E["resultados"].setdefault(k, {"mundos": {}}); nom = lista(ma, E["generacion"])
        x["mundos"][str(w)] = res[-1] if w == 0 else {"r": res[-1]["r"], "a": [res[i]["r"] for i in range(len(nom))]}; x["combinaciones"] = n
        if w == 0:
            ano = datetime.now(timezone.utc).year; x["cartera_alta"] = hoy(); x["real_activo"] = {b: res[i] for i, b in enumerate(nom)}
            x["cartera"] = {b: cart.get((i - 1, ano - A0), []) for i, b in enumerate(["todos"] + nom)}
            x["cartera_txt"] = [texto(c, E["generacion"]) for c in x["cartera"]["todos"]]
        E["combinaciones"] += n; juzgar(E, k); E["actualizado"] = hoy(); E["ahora"] = f"{ma}, hasta {et} filtros"
        print(s, n, res[-1]["r"], res[-1]["ops"], f"{dur[s[:2]]:.0f}s", x.get("juicio", ""), flush=True)
        guarda(E, t0)
    guarda(E, t0)


def guarda(E, t0):
    """Horas acumuladas: suma solo lo nuevo desde la última vez que guardó."""
    ya = E.pop("_ya", 0) if E.get("_t0") == t0 else 0
    h = (time.time() - t0) / 3600; d = hoy()[:10]; E["horas"] = round(E["horas"] + h - ya, 3)
    E["dias"][d] = round(E["dias"].get(d, 0) + h - ya, 3); E["dias"] = dict(sorted(E["dias"].items())[-14:])
    E["_ya"], E["_t0"] = h, t0
    tmp = EST.with_suffix(".tmp"); tmp.write_text(json.dumps(E, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"); tmp.replace(EST)


if __name__ == "__main__":
    main()
