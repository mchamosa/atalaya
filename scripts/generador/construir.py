#!/usr/bin/env python3
"""
Atalaya · Generador · Construir + Testear (una tanda).

Genera estrategias al azar, se queda con las que pasan el filtro de construcción en la muestra
y les pasa las pruebas. Las aprobadas se guardan en un JSON para que fusionar.py las meta en el pool.

    python scripts/generador/construir.py --tanda 3 --de 20 --minutos 300 --salida /tmp/c3.json

Usa todos los núcleos de la máquina. Se para al agotar los minutos o su cupo de intentos.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from multiprocessing import get_context

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import motor as M  # noqa: E402

ENG = CFG = CUT = ENG2 = None


def random_genome(rng, n_sig, niveles=None):
    k = int(rng.choice([1, 2, 3], p=[0.2, 0.45, 0.35]))
    c = [int(x) for x in rng.choice(n_sig, size=k, replace=False)]
    # la mitad de las veces, una de las condiciones es un nivel de sesión, de ayer, de la semana o una franja horaria
    if niveles is not None and len(niveles) and rng.random() < 0.5 and not any(x in set(niveles.tolist()) for x in c):
        c[0] = int(rng.choice(niveles))
    c = sorted(set(c))
    return {"dir": int(rng.choice([1, -1])), "c": c,
            "sl": int(rng.integers(len(M.SL_OPTS))), "tp": int(rng.integers(len(M.TP_OPTS))),
            "mb": int(rng.integers(len(M.MB_OPTS)))}


def worker(args):
    seed, quota, deadline = args
    rng = np.random.default_rng(seed)
    B = CFG["construir"]
    cnt = {"intentos": 0, "construir": 0, **{k: 0 for k in M.TEST_ORDER}}
    found = []
    n_sig = ENG.mat.shape[0]
    while cnt["intentos"] < quota:
        if cnt["intentos"] % 500 == 0 and time.time() > deadline:
            break
        cnt["intentos"] += 1
        g = random_genome(rng, n_sig, ENG.niveles)
        n, net, pf, dd, wr = ENG.stats(g, CUT.is0, CUT.oos0)
        if n < B["min_ops"] or pf < B["min_pf"] or net / n < B["min_esperanza_r"] or net < B["min_ret_dd"] * max(dd, 1.0):
            continue
        if M.tstat(ENG.r, n) < B.get("min_t", 0):
            continue
        cnt["construir"] += 1
        ok, fail, det = M.run_tests(ENG, g, CUT, CFG, rng, eng2=ENG2)
        for name in M.TEST_ORDER:
            if name == fail:
                break
            cnt[name] += 1
        if ok:
            found.append({"g": g, "muestra": {"ops": int(n), "r": round(net, 2), "pf": round(pf, 2), "dd": round(dd, 2)},
                          "pruebas": det})
    return cnt, found


def main():
    global ENG, CFG, CUT, ENG2
    ap = argparse.ArgumentParser()
    ap.add_argument("--tanda", type=int, default=0)
    ap.add_argument("--de", type=int, default=1)
    ap.add_argument("--minutos", type=float, default=10)
    ap.add_argument("--intentos", type=int, default=0, help="cupo de esta tanda (0 = el de la vuelta repartido)")
    ap.add_argument("--salida", default="candidatas.json")
    ap.add_argument("--procesos", type=int, default=0)
    ap.add_argument("--ruido", action="store_true", help="probar sobre oro barajado (vara de medir de la suerte)")
    a = ap.parse_args()

    t_start = time.time()
    CFG = M.load_config()
    ENG = M.Engine(cost=CFG["coste_usd_onza"], noise_seed=(int(time.time()) + a.tanda) if a.ruido else None)
    estado = M.load_json(M.DATA / "estado.json", {})
    cuts = estado.get("cortes") or M.default_cuts(ENG, CFG)
    CUT = M.Cuts(ENG, cuts)
    ENG2 = M.plata_engine(CFG, noise_seed=(int(time.time()) + a.tanda + 999) if a.ruido else None,
                          noise_ref=ENG.noise_ref)
    print("Plata:", f"{ENG2.n} velas" if ENG2 else "sin datos suficientes, prueba desactivada", flush=True)
    # compilar numba una vez antes de repartir
    ENG.stats({"dir": 1, "c": [0], "sl": 0, "tp": 0, "mb": 0}, CUT.is0, CUT.oos0)
    print(f"Datos: {ENG.n} velas, {ENG.mat.shape[0]} señales. Cortes: {cuts}. Preparado en {time.time()-t_start:.1f} s",
          flush=True)

    quota = a.intentos or max(1, CFG["intentos_por_vuelta"] // max(1, a.de))
    procs = a.procesos or os.cpu_count() or 1
    deadline = t_start + a.minutos * 60
    base_seed = (int(time.time() * 1000) ^ (a.tanda * 7919)) & 0x7FFFFFFF
    jobs = [(base_seed + p * 104729, quota // procs + (1 if p < quota % procs else 0), deadline) for p in range(procs)]
    with get_context("fork").Pool(procs) as pool:
        res = pool.map(worker, jobs)

    cnt = {k: sum(r[0][k] for r in res) for k in res[0][0]}
    found = [f for r in res for f in r[1]]
    secs = time.time() - t_start
    out = {"tanda": a.tanda, "ruido": bool(a.ruido), "con_plata": ENG2 is not None, "segundos": round(secs, 1), "procesos": procs, "cortes": cuts,
           "contadores": cnt, "candidatas": found}
    with open(a.salida, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False)
    rate = cnt["intentos"] / secs if secs else 0
    print(("[ORO BARAJADO] " if a.ruido else "") + f"Tanda {a.tanda}: {cnt['intentos']:,} intentos en {secs/60:.1f} min ({rate:,.0f}/s). "
          f"Construir {cnt['construir']:,}. Pruebas: " + ", ".join(f"{k} {cnt[k]}" for k in M.TEST_ORDER)
          + f". Aprobadas: {len(found)}", flush=True)


if __name__ == "__main__":
    main()
