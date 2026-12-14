"""
Atalaya · Generador · Portfolio.

Elige del pool un grupo de estrategias que se complementen, mirando SOLO muestra y fuera de muestra:
se añaden de una en una mientras mejore la relación ganancia / caída del conjunto y no se parezcan
demasiado (correlación mensual). La reserva (el último año) no interviene en la elección: es el examen.
Cada estrategia arriesga lo mismo; los resultados van en R por estrategia (1 % de riesgo = 1 % por R).
"""
from __future__ import annotations

import numpy as np

import motor as M


def _trades(eng, g, i0, i1):
    e, x, r = eng.run(g, i0, i1, copy=True)
    return x, r


def _stats(xs, rs):
    if not len(rs):
        return 0.0, 0.0
    o = np.argsort(xs, kind="stable")
    eq = np.cumsum(rs[o])
    dd = float((np.maximum.accumulate(np.maximum(eq, 0)) - eq).max())
    return float(eq[-1]), dd


def build(eng, cut, estrategias, cfg, max_n=8, max_corr=0.5):
    def ok(s, k):
        p = (s.get("pruebas_hoy") or {}).get(k)
        return p is None or p.get("ok", False)
    con_par = any((s.get("pruebas_hoy") or {}).get("plata") for s in estrategias)
    cands = [s for s in estrategias if ok(s, "sin_tendencia") and ok(s, "plata")]
    base = "sin depender de la tendencia" + (" y confirmadas en su pareja" if con_par else "")
    if len(cands) < 3:
        cands, base = list(estrategias), "todo el pool (aún hay pocas que pasen todas las pruebas)"
    if not cands:
        return None
    months = (eng.t // 86400).astype("datetime64[D]").astype("datetime64[M]")
    m0, m1 = months[cut.is0], months[cut.ho0 - 1]
    nm = int((m1 - m0).astype(int)) + 1
    data = {}
    for s in cands:
        x, r = _trades(eng, s["g"], cut.is0, cut.ho0)
        mv = np.zeros(nm)
        np.add.at(mv, (months[x] - m0).astype(int), r)
        data[s["id"]] = (x, r, mv)

    bounds = np.linspace(cut.is0, cut.ho0, 4).astype(int)   # 3 tramos seguidos

    def score(ids):
        """El peor de los 3 tramos (ganancia / caída): premia lo que funciona siempre, no lo que brilla en uno."""
        xs = np.concatenate([data[i][0] for i in ids]); rs = np.concatenate([data[i][1] for i in ids])
        net, dd = _stats(xs, rs)
        worst = min(_stats(xs[(xs >= a) & (xs < b)], rs[(xs >= a) & (xs < b)])[0] /
                    max(_stats(xs[(xs >= a) & (xs < b)], rs[(xs >= a) & (xs < b)])[1], 1.0)
                    for a, b in zip(bounds[:-1], bounds[1:]))
        return worst, net, dd

    dirs = {s["id"]: s["g"]["dir"] for s in cands}
    data = {i: d for i, d in data.items() if score([i])[0] > 0} or data   # solo las que ganan en los 3 tramos
    chosen = [max(data, key=lambda i: score([i])[0])]
    while len(chosen) < max_n:
        best = None
        for i in data:
            if i in chosen:
                continue
            if max(abs(np.corrcoef(data[i][2], data[j][2])[0, 1]) for j in chosen) > max_corr:
                continue
            d = dirs[i]   # equilibrio: como mucho 3 de cada 4 del mismo lado si hay del otro
            if sum(dirs[j] == d for j in chosen) >= max(2, int(max_n * 0.75)) and any(dirs[k] != d for k in data):
                continue
            sc = score(chosen + [i])[0]
            if best is None or sc > best[0]:
                best = (sc, i)
        if best is None or best[0] <= score(chosen)[0]:
            break
        chosen.append(best[1])

    # evaluación en todos los tramos con las estrategias elegidas
    by_id = {s["id"]: s for s in estrategias}
    allx, allr = [], []
    for i in chosen:
        x, r = _trades(eng, by_id[i]["g"], cut.is0, eng.n)
        allx.append(x); allr.append(r)
    xs = np.concatenate(allx); rs = np.concatenate(allr)
    o = np.argsort(xs, kind="stable"); xs, rs = xs[o], rs[o]

    def seg(a, b):
        msk = (xs >= a) & (xs < b)
        net, dd = _stats(xs[msk], rs[msk])
        yrs = max((eng.t[min(b, eng.n) - 1] - eng.t[a]) / (365.25 * 86400), 1e-9)
        rr = rs[msk]
        gl = -rr[rr < 0].sum()
        return {"ops": int(msk.sum()), "r": round(net, 2), "dd": round(dd, 2), "r_ano": round(net / yrs, 2),
                "pf": round(float(rr[rr > 0].sum() / gl), 2) if gl > 0 else 99.0}

    marks = np.linspace(cut.is0, eng.n - 1, 160).astype(int)
    cum = np.concatenate(([0.0], np.cumsum(rs)))
    curva = [round(float(v), 2) for v in cum[np.searchsorted(xs, marks, side="right")]]
    mes = months[xs].astype(str)
    por_mes = {}
    for k, v in zip(mes, rs):
        por_mes[k] = round(por_mes.get(k, 0.0) + float(v), 2)
    corr = []
    for a in chosen:
        corr.append([round(float(np.corrcoef(data[a][2], data[b][2])[0, 1]), 2) if a != b else 1.0 for b in chosen])
    return {"base": base, "compras": sum(dirs[i] == 1 for i in chosen), "ventas": sum(dirs[i] == -1 for i in chosen), "candidatas": len(cands), "miembros": chosen, "correlacion": corr,
            "muestra": seg(cut.is0, cut.oos0), "fuera": seg(cut.oos0, cut.ho0), "reserva": seg(cut.ho0, eng.n),
            "conjunto": seg(cut.is0, cut.ho0), "curva": curva, "por_mes": por_mes}
