#!/usr/bin/env python3
"""
Atalaya · Investigador · búsqueda continua, al estilo StrategyQuant.

Recorre TODAS las combinaciones de un disparo, hasta 4 filtros y una salida, la misma regla en todos los activos.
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
import motor as M  # noqa: E402
from motor import njit  # noqa: E402
from probar import cargar, ano_de, OUT, AVISO  # noqa: E402

EST = OUT / "continuo.json"
MARCOS, ETAPAS = ("H4", "D1", "H1"), (2, 3, 4)          # etapa = filtros como máximo
A0, NA, ENTRENO, A1 = 2012, 16, 4, 2016                  # años 2012 a 2027
CARTERA, POR_DISPARO, MIN_OPS = 20, 2, 200
RONDA = 20                                               # mundos barajados por ronda
PASO = {"H1": 120, "H4": 30, "D1": 5}                    # el desplazamiento son semanas enteras: respeta la hora
SALIDAS = list(I.SALIDAS)


@njit(cache=True)
def resultados(o, h, l, c, a, hr, d, sl_, tp_, mb, tr, ca, cr, R, G, X):
    """Resultado de entrar tras cada vela i (igual que motor.simulate), con costes, sin costes, y vela de salida."""
    n = len(c)
    for i in range(n):
        X[i] = -1
        if i < 210 or i >= n - 1 or a[i] <= 0 or (hr[i + 1] >= 20 and hr[i + 1] <= 22):
            continue
        e = i + 1; ent = o[e]; risk = sl_ * a[i]; sl = ent - d * risk; tp = ent + d * tp_ * a[i]; best = ent; j = e; px = c[e]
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
            if j - e + 1 >= mb or j >= n - 1:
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
                    r = R[z]; S[k, y, 0] += 1; S[k, y, 1] += r; S[k, y, 2] += r * r; S[k, y, 3] += G[z]
                libre = X[z]


DATOS: dict = {}


def preparar(marco, gen):
    """Por activo: señales, filtros en bits y resultados de cada salida. Una vez por marco y proceso."""
    if DATOS.get("clave") == (marco, gen["n"]):
        return DATOS["a"]
    DATOS.clear(); out = []
    acts = M.activos()
    for a in gen["activos"]:
        v = cargar(a, marco); hr = ((v.t % 86400) // 3600).astype(np.int64) if marco != "D1" else np.zeros(v.n, np.int64)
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
                resultados(v.o, v.h, v.l, v.c, v.a, hr, 1 - 2 * s, M.SL_OPTS[sl], M.TP_OPTS[tp], M.MB_OPTS[mb], M.TR_OPTS[tr],
                           float(acts[a].get("coste_abs", 0)), float(acts[a].get("coste_rel", 0)), R, G, X)
                sal[nom, s] = (R, G, X)
        y = ano_de(np.r_[v.t[1:], v.t[-1]]) - A0; y[(y < 0) | (y >= NA)] = -1
        out.append({"n": v.n, "sen": sen, "mk": mks, "sal": sal, "y": y, "t": v.t})
    DATOS.update(clave=(marco, gen["n"]), a=out)
    return out


def eventos(D, d, mundo, marco, nom):
    ev, mk, R, G, X, Y, T, ini = [], [], [], [], [], [], [], [0]
    fr = np.random.default_rng(5000 + mundo).uniform(.1, .9) if mundo else 0
    for x in D:
        k = int(fr * x["n"]) // PASO[marco] * PASO[marco]
        for s in (0, 1):
            e = np.flatnonzero(x["sen"][d][s][210:]) + 210; m = x["mk"][s][e]
            if mundo:
                e = (e + k) % x["n"]; o = np.argsort(e, kind="stable"); e, m = e[o], m[o]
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
            q = ms[p:p + 4000]; S = np.zeros((len(q), NA, 4)); barrer(ev, mk, ini, R, G, X, Y, q, S)
            for j in range(A1 - A0, NA):
                w = S[:, j - ENTRENO:j]; N, s, c2 = w[..., 0].sum(1), w[..., 1].sum(1), w[..., 2].sum(1)
                N1 = np.maximum(N, 1); sd = np.sqrt(np.maximum(c2 / N1 - (s / N1) ** 2, 1e-9))
                t = np.where((N >= MIN_OPS) & ((w[..., 1] > 0).sum(1) >= 3), s / N1 / sd * np.sqrt(N1), -9)
                for z in np.argsort(-t)[:POR_DISPARO]:
                    if t[z] > 1:
                        mejores.setdefault(j, []).append([round(float(t[z]), 3), d, int(q[z]), si, int(S[z, j, 0]), round(float(S[z, j, 1]), 3), round(float(S[z, j, 3]), 3)])
    return len(ms) * len(SALIDAS), {j: sorted(v, reverse=True)[:POR_DISPARO] for j, v in mejores.items()}


def tarea(pool, etapa, marco, mundo, gen):
    n, todos = 0, {}
    for k, m in pool.imap_unordered(un_disparo, [(marco, mundo, d, etapa, gen) for d in range(len(gen["disparos"]))]):
        n += k
        for j, v in m.items():
            todos.setdefault(j, []).extend(v)
    cart = {j: sorted(v, reverse=True)[:CARTERA] for j, v in todos.items()}
    anos = {A0 + j: [sum(x[4] for x in v), round(sum(x[5] for x in v) / CARTERA, 2), round(sum(x[6] for x in v) / CARTERA, 2)] for j, v in cart.items()}
    pr = [v for y, v in anos.items() if y <= 2025]; no = sum(v[0] for v in pr)
    return n, {"r": round(sum(v[1] for v in pr), 2), "bruto": round(sum(v[2] for v in pr), 2), "ops": no, "anos": {str(k): v for k, v in sorted(anos.items())}}, cart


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
        for et in ETAPAS:
            for ma in MARCOS:
                hechos = E["resultados"].get(f"{et}|{ma}", {}).get("mundos", {})
                for w in range(ronda * RONDA + 1):
                    if str(w) not in hechos:
                        return et, ma, w
    return None


def juzgar(E, k):
    x = E["resultados"][k]; real = x["mundos"].get("0"); az = np.array([v["r"] for w, v in x["mundos"].items() if w != "0"])
    if real is None or len(az) < RONDA:
        return
    z = (real["r"] - az.mean()) / max(az.std(ddof=1), 1e-9); p = .5 * math.erfc(z / math.sqrt(2))
    lim = .05 / (len(MARCOS) * len(ETAPAS) * E["generacion"]["n"]); x2 = 2 * real["r"] - real["bruto"]
    an = [v[1] > 0 for y, v in real["anos"].items() if int(y) <= 2025]
    x["juicio"] = {"azar": round(float(az.mean()), 2), "azar_max": round(float(az.max()), 2), "p": round(float(p), 5), "umbral": round(lim, 5),
                   "doble_costes": round(x2, 2), "anos_bien": sum(an), "anos": len(an), "mundos": len(az)}
    ok = bool(p < lim and real["r"] > 0 and x2 > 0 and sum(an) >= .6 * len(an))
    if ok and not x.get("alta"):
        x["alta"] = hoy()
        AVISO.write_text(json.dumps({"fecha": hoy(), "titulo": "Investigador de Atalaya", "mensaje": f"La búsqueda continua en {k.split('|')[1]} con hasta {k.split('|')[0]} filtros pasa a simulado."}, ensure_ascii=False), encoding="utf-8")


def seguimiento(E):
    """Cartera elegida para este año en cada búsqueda ya juzgada: fija desde su alta, solo suma operaciones posteriores."""
    for k, x in E["resultados"].items():
        if not x.get("cartera"):
            continue
        marco = k.split("|")[1]; D = preparar(marco, E["generacion"]); t0 = datetime.strptime(x["cartera_alta"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc).timestamp(); n = r_ = 0
        for c in x["cartera"]:
            ev, mk, R, G, X, Y, T, ini = eventos(D, c[1], 0, marco, SALIDAS[c[3]])
            for s in range(len(ini) - 1):
                libre = -1
                for z in range(ini[s], ini[s + 1]):
                    if mk[z] & c[2] == c[2] and ev[z] >= libre and X[z] >= 0:
                        libre = X[z]
                        if T[z] >= t0 and X[z] < D[s // 2]["n"] - 1:
                            n += 1; r_ += R[z]
        x["seguimiento"] = {"ops": int(n), "r": round(float(r_) / CARTERA, 2), "hasta": hoy()}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--minutos", type=float, default=290); ap.add_argument("--procesos", type=int, default=os.cpu_count())
    a = ap.parse_args(); t0 = time.time()
    E = M.load_json(EST, None) or {"combinaciones": 0, "horas": 0, "dias": {}, "resultados": {}, "historial": [], "generacion": nueva_generacion(1)}
    if siguiente(E) is None:
        E["historial"].append({"n": E["generacion"]["n"], "fin": hoy(), "resultados": {k: v.get("juicio") for k, v in E["resultados"].items()}})
        E["generacion"] = nueva_generacion(E["generacion"]["n"] + 1); E["resultados"] = {}
    seguimiento(E); dur = {}
    while True:
        s = siguiente(E)
        if s is None or time.time() - t0 + dur.get(s[:2], 60) * 1.1 > a.minutos * 60:
            break
        et, ma, w = s; t1 = time.time(); k = f"{et}|{ma}"
        with Pool(a.procesos) as pool:
            n, res, cart = tarea(pool, et, ma, w, E["generacion"])
        dur[s[:2]] = time.time() - t1
        x = E["resultados"].setdefault(k, {"mundos": {}}); x["mundos"][str(w)] = res if w == 0 else {"r": res["r"]}; x["combinaciones"] = n
        if w == 0:
            ano = datetime.now(timezone.utc).year; x["cartera"] = cart.get(ano - A0, []); x["cartera_alta"] = hoy()
            x["cartera_txt"] = [texto(c, E["generacion"]) for c in x["cartera"]]
        E["combinaciones"] += n; juzgar(E, k); E["actualizado"] = hoy(); E["ahora"] = f"{ma}, hasta {et} filtros"
        print(s, n, res["r"], res["ops"], f"{dur[s[:2]]:.0f}s", x.get("juicio", ""), flush=True)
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
