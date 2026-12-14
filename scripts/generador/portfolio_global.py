#!/usr/bin/env python3
"""
Atalaya · Generador · Portfolio global (varios activos).

Junta los pools de todos los activos y elige un grupo de estrategias que se complementen,
mirando solo muestra y fuera de muestra (la reserva, el último año, es el examen):
  - se añaden de una en una mientras mejore la relación ganancia / caída del conjunto
  - correlación mensual con las ya elegidas por debajo de 0,5
  - como mucho 3 por activo y 3 de cada 4 del mismo lado
Cada estrategia arriesga lo mismo. Resultados en R por estrategia.
    python scripts/generador/portfolio_global.py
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
MAX_N, MAX_ACT, MAX_CORR = 15, 3, 0.5


def ts(d):
    return int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=UTC).timestamp())


def month_index(t, t0m):
    m = (t // 86400).astype("datetime64[D]").astype("datetime64[M]")
    return (m - t0m).astype(int)


def main():
    acts = {k: v for k, v in M.activos().items() if v.get("activo", True)}
    pools, engs, cortes = {}, {}, None
    for k in acts:
        d = M.res_dir(k)
        p = M.load_json(d / "pool.json", {})
        e = M.load_json(d / "estado.json", {})
        if not p.get("estrategias") or not e.get("cortes"):
            continue
        ok = [s for s in p["estrategias"]
              if all((s.get("pruebas_hoy") or {}).get(t, {}).get("ok", True) for t in ("sin_tendencia", "plata"))]
        if not ok:
            continue
        pools[k] = ok
        engs[k] = M.engine_for(k)
        cortes = cortes or e["cortes"]
    if not pools:
        print("Portfolio global: aún no hay pools")
        return
    t_is, t_oos, t_ho = ts(cortes["muestra"]), ts(cortes["fuera_de_muestra"]), ts(cortes["reserva"])
    t0m = np.datetime64(cortes["muestra"][:7], "M")
    t_end = max(int(engs[k].t[-1]) for k in engs)

    data = {}
    for k, lst in pools.items():
        eng = engs[k]
        i_is, i_ho = max(210, eng.idx_of(cortes["muestra"])), eng.idx_of(cortes["reserva"])
        for s in lst:
            e, x, r = eng.run(s["g"], i_is, eng.n, copy=True)
            tx = eng.t[x]
            data[(k, s["id"])] = {"t": tx, "r": r, "s": s, "act": k}
    nm = int(month_index(np.array([t_ho - 1]), t0m)[0]) + 1

    def sel(d):   # solo muestra y fuera de muestra
        m = d["t"] < t_ho
        return d["t"][m], d["r"][m]

    for d in data.values():
        tx, rr = sel(d)
        mv = np.zeros(nm)
        np.add.at(mv, month_index(tx, t0m), rr)
        d["mv"] = mv

    def stats(ids, full=False, a=None, b=None):
        tt = np.concatenate([data[i]["t"] if full else sel(data[i])[0] for i in ids])
        rr = np.concatenate([data[i]["r"] if full else sel(data[i])[1] for i in ids])
        if a is not None:
            m = (tt >= a) & (tt < b); tt, rr = tt[m], rr[m]
        o = np.argsort(tt, kind="stable"); tt, rr = tt[o], rr[o]
        if not len(rr):
            return tt, rr, 0.0, 0.0
        eq = np.cumsum(rr)
        dd = float((np.maximum.accumulate(np.maximum(eq, 0)) - eq).max())
        return tt, rr, float(eq[-1]), dd

    tb = np.linspace(t_is, t_ho, 4)

    def score(ids):
        """El peor de 3 tramos seguidos (ganancia / caída)."""
        w = None
        for a, b in zip(tb[:-1], tb[1:]):
            _, _, net, dd = stats(ids, False, a, b)
            v = net / max(dd, 1.0)
            w = v if w is None else min(w, v)
        return w

    data = {i: d for i, d in data.items() if score([i]) > 0} or data   # solo las que ganan en los 3 tramos
    chosen = [max(data, key=lambda i: score([i]))]
    while len(chosen) < MAX_N:
        best = None
        for i in data:
            if i in chosen:
                continue
            if sum(data[j]["act"] == data[i]["act"] for j in chosen) >= MAX_ACT:
                continue
            d = data[i]["s"]["g"]["dir"]
            if sum(data[j]["s"]["g"]["dir"] == d for j in chosen) >= max(2, int(MAX_N * 0.75)) and \
                    any(data[k]["s"]["g"]["dir"] != d for k in data):
                continue
            if max(abs(np.corrcoef(data[i]["mv"], data[j]["mv"])[0, 1]) for j in chosen) > MAX_CORR:
                continue
            sc = score(chosen + [i])
            if best is None or sc > best[0]:
                best = (sc, i)
        if best is None or best[0] <= score(chosen):
            break
        chosen.append(best[1])

    def seg(a, b):
        tt, rr, net, dd = stats(chosen, True, a, b)
        yrs = max((min(b, t_end) - a) / (365.25 * 86400), 1e-9)
        gl = -rr[rr < 0].sum()
        return {"ops": int(len(rr)), "r": round(net, 2), "dd": round(dd, 2), "r_ano": round(net / yrs, 2),
                "pf": round(float(rr[rr > 0].sum() / gl), 2) if gl > 0 else 99.0}

    tt, rr, _, _ = stats(chosen, True)
    marks = np.linspace(t_is, t_end, 160)
    cum = np.concatenate(([0.0], np.cumsum(rr)))
    curva = [round(float(v), 2) for v in cum[np.searchsorted(tt, marks, side="right")]]
    por_mes = {}
    for k_, v in zip((tt // 86400).astype("datetime64[D]").astype("datetime64[M]").astype(str), rr):
        por_mes[k_] = round(por_mes.get(k_, 0.0) + float(v), 2)
    miembros = [{"activo": data[i]["act"], "nombre": acts[data[i]["act"]]["nombre"], "id": i[1],
                 "direccion": data[i]["s"]["direccion"], "condiciones": data[i]["s"]["condiciones"],
                 "salida": data[i]["s"]["salida"], "reserva": data[i]["s"]["reserva"]} for i in chosen]
    out = {"actualizado": datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ"), "cortes": cortes,
           "curva_desde": t_is, "curva_hasta": t_end,
           "activos": sorted({m["activo"] for m in miembros}), "candidatas": len(data),
           "activos_con_pool": sorted(pools), "miembros": miembros,
           "muestra": seg(t_is, t_oos), "fuera": seg(t_oos, t_ho), "reserva": seg(t_ho, t_end + 1),
           "conjunto": seg(t_is, t_ho), "curva": curva, "por_mes": por_mes}
    (M.DATA / "portfolio_global.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Portfolio global: {len(chosen)} estrategias de {len(out['activos'])} activos "
          f"(entre {len(data)} de {len(pools)} pools). Reserva {out['reserva']['r']} R, caída {out['reserva']['dd']} R")


if __name__ == "__main__":
    main()
