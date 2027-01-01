#!/usr/bin/env python3
"""
Atalaya · Investigador · prueba plantillas al estilo StrategyQuant, pero midiendo el procedimiento entero.

Una plantilla (plantillas/NNN_nombre.json) fija ANTES de probar: porqué, marco, disparos, filtros y salidas.
Para cada activo se prueban todas las combinaciones y se hace walk-forward: cada año se elige la mejor con los
4 años anteriores y solo cuenta lo que hace el año siguiente. Así cada plantilla es UNA prueba, no miles.

  python scripts/investigador/probar.py            prueba las plantillas nuevas y actualiza las de simulado
  python scripts/investigador/probar.py --causal   solo comprueba que ningún bloque mira al futuro
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import sys
from datetime import datetime, timezone
from multiprocessing import Pool
from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import indicadores as I  # noqa: E402
import motor as M  # noqa: E402

AQUI = Path(__file__).resolve().parent
OUT = AQUI.parents[1] / "data" / "investigador"
DIARIO, AVISO = OUT / "diario.json", OUT / "aviso.json"
SEG = {"H1": 3600, "H4": 14400, "D1": 86400}
ENTRENO, PRIMER_ANO, FIN_PRUEBA, BARAJAS, MAX_COMBIS = 4, 2016, 2025, 100, 400
PREVIAS = 8          # ideas ya probadas en la página Ideas: también cuentan como intentos
REGLAS = {"min_ops": 200, "min_ops_activo": 60, "min_anos": .6, "alfa": .05}


def cargar(activo, marco):
    """Velas del marco, sin el cambio de día (20 a 22 UTC), donde los precios no son fiables."""
    t, o, h, l, c = M.load_bars(activo)
    if marco != "H1":
        seg = SEG[marco]; hr = (t % 86400) // 3600; wd = (t // 86400 + 3) % 7
        ok = ~np.isin(hr, (20, 21, 22)) & (wd < 5)
        t, o, h, l, c = (x[ok] for x in (t, o, h, l, c))
        b = t // seg * seg; _, f = np.unique(b, return_index=True); u = np.r_[f[1:] - 1, len(t) - 1]
        t, o, h, l, c = b[f].astype(np.int64), o[f].copy(), np.maximum.reduceat(h, f), np.minimum.reduceat(l, f), c[u].copy()
    return I.Velas(t, o, h, l, c)


def bloques(v, pl):
    filas = []
    for grupo, claves in ((I.DISPAROS, pl["disparos"]), (I.FILTROS, pl["filtros"])):
        for k in claves:
            filas += [np.nan_to_num(np.asarray(x, float)).astype(np.uint8) for x in grupo[k][1](v)]
    m = np.ascontiguousarray(np.vstack(filas)); m[:, :210] = 0
    return m


def combis(pl):
    nd = len(pl["disparos"])
    return [(d, f, s) for d in range(nd) for f in range(len(pl["filtros"])) for s in pl["salidas"]]


def operaciones(v, mat, pl, info, hr):
    """Para cada combinación: momentos de entrada, R con costes y R sin costes."""
    nd = len(pl["disparos"]); cap = v.n + 10; res = []
    e, x, r = np.zeros(cap, np.int64), np.zeros(cap, np.int64), np.zeros(cap)
    ca, cr = float(info.get("coste_abs", 0)), float(info.get("coste_rel", 0))
    for d, f, s in combis(pl):
        sl, tp, mb, tr = I.SALIDAS[s]; E, R = [], []; G = []
        for lado in (0, 1):
            cond = np.array([2 * d + lado, 2 * nd + 2 * f + lado], np.int64)
            m = M.simulate(mat, cond, 1 - 2 * lado, v.o, v.h, v.l, v.c, v.a, M.SL_OPTS[sl], M.TP_OPTS[tp], M.MB_OPTS[mb],
                           ca, cr, 0, v.n, e, x, r, M.TR_OPTS[tr], hr)
            ei = e[:m].copy(); E.append(ei); R.append(r[:m].copy())
            riesgo = M.SL_OPTS[sl] * v.a[ei - 1]
            G.append(r[:m] + (ca + v.o[ei] * cr) / riesgo)
        res.append((v.t[np.concatenate(E)], np.concatenate(R), np.concatenate(G)))
    return res


def ano_de(t):
    return t.astype("datetime64[s]").astype("datetime64[Y]").astype(int) + 1970


def walk_forward(ops, ult):
    """Por año: índice de la combinación elegida con los 4 anteriores, y sus operaciones de ese año."""
    anos = np.arange(PRIMER_ANO - ENTRENO, ult + 1); k = len(anos)
    n = np.zeros((len(ops), k)); s = n.copy(); q = n.copy(); idx = []
    for i, (t, r, _) in enumerate(ops):
        a = ano_de(t) - anos[0]; idx.append(a); ok = (a >= 0) & (a < k)
        n[i] = np.bincount(a[ok], minlength=k); s[i] = np.bincount(a[ok], r[ok], k); q[i] = np.bincount(a[ok], r[ok] ** 2, k)
    T, R, G, elegidas = [], [], [], {}
    for j in range(ENTRENO, k):
        N, S, Q = (z[:, j - ENTRENO:j].sum(1) for z in (n, s, q))
        sd = np.sqrt(np.maximum(Q / np.maximum(N, 1) - (S / np.maximum(N, 1)) ** 2, 1e-9))
        tt = np.where(N >= 30, S / np.maximum(N, 1) / sd * np.sqrt(np.maximum(N, 1)), -9)
        b = int(tt.argmax())
        if tt[b] < 1:            # nada convincente en el entrenamiento: ese año no se opera
            continue
        z = idx[b] == j; t, r, g = ops[b]
        T.append(t[z]); R.append(r[z]); G.append(g[z]); elegidas[int(anos[j])] = b
    vacio = np.zeros(0)
    return (np.concatenate(T) if T else vacio.astype(np.int64), np.concatenate(R) if R else vacio,
            np.concatenate(G) if G else vacio, elegidas)


def un_activo(arg):
    a, info, pl, barajas = arg
    v = cargar(a, pl["marco"]); mat = bloques(v, pl)
    hr = ((v.t % 86400) // 3600).astype(np.int64) if pl["marco"] != "D1" else np.zeros(v.n, np.int64)
    ult = int(ano_de(v.t[-1:])[0])
    t, r, g, el = walk_forward(operaciones(v, mat, pl, info, hr), ult)
    azar = []
    for b in range(barajas):       # señales desplazadas en el tiempo: mismas entradas y costes, sin relación con el precio
        k = int(np.random.default_rng(1000 + b).uniform(.1, .9) * v.n)
        m2 = np.ascontiguousarray(np.roll(mat, k, axis=1)); m2[:, :210] = 0
        t2, r2, _, _ = walk_forward(operaciones(v, m2, pl, info, hr), FIN_PRUEBA)
        azar.append((float(r2.sum()), len(r2)))
    return a, t, r, g, el, azar


def resumen(t, r):
    if not len(r):
        return {"ops": 0, "r": 0, "r_op": 0, "pf": 0, "dd": 0}
    o = np.argsort(t); q = np.cumsum(r[o]); dd = float((np.maximum.accumulate(np.r_[0, q]) - np.r_[0, q]).max())
    return {"ops": len(r), "r": round(float(r.sum()), 1), "r_op": round(float(r.mean()), 3),
            "pf": round(float(r[r > 0].sum() / max(-r[r < 0].sum(), 1e-9)), 2), "dd": round(dd, 1)}


def evaluar(pl, acts, barajas, pool):
    return pool.map(un_activo, [(a, i, pl, barajas) for a, i in acts.items()], chunksize=1)


def probar(pl, acts, pool, n_prueba):
    filas = evaluar(pl, acts, BARAJAS, pool); cs = combis(pl)
    T, R, G = (np.concatenate([f[i] for f in filas]) for i in (1, 2, 3)); A = ano_de(T)
    dentro = A <= FIN_PRUEBA; res = resumen(T[dentro], R[dentro]); x2 = float((2 * R - G)[dentro].sum())
    por_ano = {int(y): round(float(R[A == y].sum()), 1) for y in range(PRIMER_ANO, int(A.max()) + 1 if len(A) else PRIMER_ANO)}
    activos = {}
    for a, t, r, g, el, _ in filas:
        d = ano_de(t) <= FIN_PRUEBA
        activos[a] = {"nombre": acts[a]["nombre"], **resumen(t[d], r[d]),
                      "r_2026": round(float(r[ano_de(t) == 2026].sum()), 1),
                      "elegida": (lambda c: f"{I.DISPAROS[pl['disparos'][c[0]]][0]} · {I.FILTROS[pl['filtros'][c[1]]][0]} · {I.salida_txt(c[2])}")(cs[el[max(el)]]) if el else None}
    az = np.array([[x[0] for x in f[5]] for f in filas]).sum(0); na = np.array([[x[1] for x in f[5]] for f in filas]).sum(0)
    az = az / np.maximum(na, 1); z = float((res["r_op"] - az.mean()) / max(az.std(ddof=1), 1e-9))
    p = .5 * math.erfc(z / math.sqrt(2)); umbral = REGLAS["alfa"] / n_prueba
    solos = []                                  # cada activo por su cuenta, con listón propio
    for f in filas:
        q = np.array([x[0] / max(x[1], 1) for x in f[5]]); x = activos[f[0]]; d = ano_de(f[1]) <= FIN_PRUEBA
        pa = .5 * math.erfc((x["r_op"] - q.mean()) / max(q.std(ddof=1), 1e-9) / math.sqrt(2)); xx = float((2 * f[2] - f[3])[d].sum()); ya = ano_de(f[1])
        bien = [f[2][ya == y].sum() > 0 for y in range(PRIMER_ANO, FIN_PRUEBA + 1)]; x["p"] = round(pa, 4)
        if x["ops"] >= REGLAS["min_ops_activo"] and x["r"] > 0 and xx > 0 and np.mean(bien) >= REGLAS["min_anos"] and pa < umbral / 2 / len(filas):
            solos.append(f[0])
    con = [x for x in activos.values() if x["ops"] >= 30]; anos = [v for y, v in por_ano.items() if y <= FIN_PRUEBA]
    fa, fy = sum(x["r"] > 0 for x in con) / max(len(con), 1), sum(v > 0 for v in anos) / max(len(anos), 1)
    pruebas = {
        "Operaciones suficientes": [res["ops"] >= REGLAS["min_ops"], f"{res['ops']}"],
        "Gana con costes": [res["r"] > 0, f"{res['r']} R"],
        "Gana con el doble de costes": [x2 > 0, f"{x2:.1f} R"],
        "Gana en la mayoría de años": [fy >= REGLAS["min_anos"], f"{fy:.0%}"],
        "Mejor que el azar": [p < umbral / 2, f"probabilidad de ser suerte {p:.4f}, hace falta menos de {umbral / 2:.4f}"]}
    todo = all(v[0] for v in pruebas.values())
    return {"resultado": res, "sin_costes_r": round(float(G[dentro].sum()), 1), "doble_costes_r": round(x2, 1),
            "azar_r_op": round(float(az.mean()), 3), "por_ano": por_ano, "activos": activos, "combinaciones": len(cs),
            "pruebas": {k: {"ok": bool(v[0]), "valor": v[1]} for k, v in pruebas.items()},
            "activos_bien": f"{fa:.0%}", "activos_ok": list(acts) if todo else solos, "estado": "simulado" if todo or solos else "descartada"}


def causal():
    """Recorta los datos y compara: si el pasado cambia al añadir velas, el bloque mira al futuro."""
    v = cargar("oro", "H4"); malos = []
    for grupo in (I.DISPAROS, I.FILTROS):
        for k, (_, fn) in grupo.items():
            todo = [np.nan_to_num(np.asarray(x, float)) for x in fn(v)]
            if k != "ninguno" and not (40 < todo[0].sum() < v.n * .9):
                malos.append((k, "frecuencia rara", int(todo[0].sum())))
            for corte in (3000, 7777, 12001):
                w = I.Velas(*(x[:corte].copy() for x in (v.t, v.o, v.h, v.l, v.c)))
                if any(not np.array_equal(np.nan_to_num(np.asarray(y, float)), x[:corte]) for x, y in zip(todo, fn(w))):
                    malos.append((k, "mira al futuro")); break
    return malos


def valida(pl):
    assert pl["marco"] in SEG and len(pl["porque"]) > 40, "falta el porqué o el marco"
    for campo, grupo in (("disparos", I.DISPAROS), ("filtros", I.FILTROS), ("salidas", I.SALIDAS)):
        assert pl[campo] and not set(pl[campo]) - set(grupo), f"{campo}: {set(pl[campo]) - set(grupo)}"
    assert len(combis(pl)) <= MAX_COMBIS, f"demasiadas combinaciones (máximo {MAX_COMBIS})"


def main():
    malos = causal()
    if malos:
        print("BLOQUES MALOS:", malos); sys.exit(2)
    print("bloques comprobados:", len(I.DISPAROS), "disparos y", len(I.FILTROS), "filtros", flush=True)
    if "--causal" in sys.argv:
        return
    OUT.mkdir(parents=True, exist_ok=True)
    diario = M.load_json(DIARIO, {"plantillas": []}); hechas = {p["id"]: p for p in diario["plantillas"]}
    acts = {k: v for k, v in M.activos().items() if v.get("activo", True) and M.datos_listos(k)}
    assert len(acts) >= 8, "faltan datos recientes de demasiados activos"
    hoy = datetime.now(timezone.utc); avisos = []
    with Pool() as pool:
        if "--reevaluar" in sys.argv:          # solo cuando cambia la forma de juzgar, nunca para rescatar una plantilla
            for d in diario["plantillas"]:
                pl = json.loads((AQUI / "plantillas" / f"{d['id']}.json").read_text(encoding="utf-8")); d.update(probar(pl, acts, pool, d["numero"]))
                print(d["id"], d["estado"], d["activos_ok"], {a: (x["ops"], x["r"], x["p"]) for a, x in d["activos"].items()}, flush=True)
        for f in sorted((AQUI / "plantillas").glob("*.json")):
            txt = f.read_text(encoding="utf-8"); pl = json.loads(txt); sello = hashlib.sha256(txt.encode()).hexdigest()[:16]
            d = hechas.get(f.stem)
            if d:
                if d["sello"] != sello:
                    print("AVISO: plantilla cambiada después de probarla, se ignora:", f.stem); continue
                if d["estado"] == "simulado":       # solo cuentan las operaciones posteriores al alta
                    alta = datetime.fromisoformat(d["alta"]).timestamp(); filas = evaluar(pl, {k: v for k, v in acts.items() if k in d["activos_ok"]}, 0, pool)
                    t, r = (np.concatenate([x[i] for x in filas]) for i in (1, 2)); z = t >= alta
                    d["simulado"] = {**resumen(t[z], r[z]), "hasta": hoy.strftime("%Y-%m-%d")}
                continue
            valida(pl); n = PREVIAS + len(diario["plantillas"]) + 1
            d = {"id": f.stem, "sello": sello, "alta": hoy.isoformat(timespec="minutes"), "numero": n, **pl, **probar(pl, acts, pool, n)}
            diario["plantillas"].append(d); hechas[f.stem] = d
            print(f.stem, d["estado"], d["resultado"], "azar", d["azar_r_op"], {k: v["valor"] for k, v in d["pruebas"].items()}, d["por_ano"], flush=True)
            if d["estado"] == "simulado":
                avisos.append(f"{pl['nombre']}: pasa a simulado ({d['resultado']['r']} R en {d['resultado']['ops']} operaciones)")
    diario.update({"actualizado": hoy.strftime("%Y-%m-%dT%H:%MZ"), "previas": PREVIAS, "reglas": REGLAS,
                   "indicadores": [x[0] for x in I.DISPAROS.values()] + [x[0] for k, x in I.FILTROS.items() if k != "ninguno"]})
    DIARIO.write_text(json.dumps(diario, ensure_ascii=False, indent=1), encoding="utf-8")
    if avisos:
        AVISO.write_text(json.dumps({"fecha": diario["actualizado"], "titulo": "Investigador de Atalaya", "mensaje": "\n".join(avisos)}, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
