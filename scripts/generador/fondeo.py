#!/usr/bin/env python3
"""
Atalaya · Fondeo: simulador de exámenes de empresas de fondeo con las estrategias del generador.

Empieza un examen cada día con mercado y lo sigue operación a operación (resultado al cerrar cada una):
  - objetivo por fase (una o dos fases; la segunda empieza al día siguiente de aprobar la primera)
  - pérdida diaria: sobre el saldo al empezar el día (como FTMO y Orion)
  - pérdida máxima: fija sobre el saldo inicial o que sube con el máximo (trailing)
  - días mínimos con operaciones y, si la hay, regla del mejor día
Limitación: mira el saldo al cerrar cada operación, no las pérdidas abiertas a mitad de operación.
Cada estrategia arriesga el mismo % por operación. Escribe data/generador/fondeo.json.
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
RIESGOS = [0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0]
REGLAS = {
    "ftmo2": {"nombre": "FTMO 2 fases", "fases": [10, 5], "diaria": 5, "maxima": 10, "trailing": False, "min_dias": 4, "mejor_dia": None,
              "moneda": "€", "precios": {"10K": 89, "25K": 250, "50K": 345, "100K": 540, "200K": 1080},
              "nota_precio": "Se devuelve con el primer cobro tras aprobar.", "reparto": 80, "reembolso": True},
    "ftmo1": {"nombre": "FTMO 1 fase", "fases": [10], "diaria": 3, "maxima": 10, "trailing": False, "min_dias": 0, "mejor_dia": 50,
              "moneda": "€", "precios": {"10K": 79, "25K": 199, "50K": 319, "100K": 499, "200K": 999},
              "nota_precio": "No se devuelve.", "reparto": 80, "reembolso": False},
    "orion_std": {"nombre": "Orion Standard", "fases": [6, 6], "diaria": 3, "maxima": 6, "trailing": False, "min_dias": 4, "mejor_dia": 30,
                  "moneda": "$", "precios": {"5K": 49, "10K": 99, "25K": 209, "50K": 329, "100K": 629, "200K": 1149},
                  "nota_precio": "Precio de lista; suele haber descuentos.", "reparto": 80, "reembolso": False},
    "orion_swing": {"nombre": "Orion Swing", "fases": [8, 5], "diaria": 5, "maxima": 8, "trailing": False, "min_dias": 4, "mejor_dia": 30,
                    "moneda": "$", "precios": {"5K": 49, "10K": 99, "25K": 209, "50K": 329},
                    "nota_precio": "Precio de lista; suele haber descuentos.", "reparto": 80, "reembolso": False},
    "orion_nova": {"nombre": "Orion Nova 1 fase", "fases": [4], "diaria": 4, "maxima": 8, "trailing": True, "min_dias": 0, "mejor_dia": None,
                   "moneda": "$", "precios": {"10K": 7, "25K": 7, "50K": 7, "100K": 7},
                   "nota_precio": "Se paga una entrada pequeña y el resto solo si se aprueba (comprueba ese segundo pago en su web).", "reparto": 80, "reembolso": False},
}


def fase(days, pnl_by_day, start, objetivo, diaria, maxima, trailing, min_dias, mejor_dia, riesgo):
    """Simula una fase desde el día `start`. Devuelve (resultado, índice del día en que termina)."""
    bal = 100.0
    peak = 100.0
    traded = 0
    best = 0.0
    profit_days = []
    for d in range(start, len(days)):
        day_start = bal
        trades = pnl_by_day[d]
        if trades:
            traded += 1
        for r in trades:
            bal += r * riesgo
            peak = max(peak, bal)
            if bal <= day_start - diaria:
                return "diaria", d
            floor = (peak - maxima) if trailing else (100.0 - maxima)
            if trailing:
                floor = min(floor, 100.0)   # el suelo móvil no pasa del saldo inicial
            if bal <= floor:
                return "maxima", d
        dp = bal - day_start
        if dp > 0:
            profit_days.append(dp)
        if bal - 100.0 >= objetivo and traded >= min_dias:
            if mejor_dia and profit_days and max(profit_days) > (bal - 100.0) * mejor_dia / 100.0:
                continue   # incumple el mejor día: hay que seguir ganando
            return "aprobada", d
    return "sin_terminar", len(days) - 1


def simular(t_exit, r, regla, riesgo, d0, d1):
    days_all = (t_exit // 86400).astype(np.int64)
    first, last = d0 // 86400, d1 // 86400
    # días con mercado (lunes a viernes)
    days = [d for d in range(first, last + 1) if ((d + 3) % 7) < 5]
    idx = {d: i for i, d in enumerate(days)}
    pnl = [[] for _ in days]
    o = np.argsort(t_exit, kind="stable")
    for t, rv in zip(days_all[o], r[o]):
        if t in idx:
            pnl[idx[t]].append(float(rv))
    res = {"aprobada": 0, "diaria": 0, "maxima": 0, "sin_terminar": 0}
    dur = []
    for s in range(len(days)):
        cur, ok = s, True
        for k, obj in enumerate(regla["fases"]):
            out, end = fase(days, pnl, cur, obj, regla["diaria"], regla["maxima"], regla["trailing"],
                            regla["min_dias"], regla["mejor_dia"], riesgo)
            if out != "aprobada":
                res[out] += 1
                ok = False
                break
            cur = end + 1
        if ok:
            res["aprobada"] += 1
            dur.append(cur - s)   # días de mercado hasta aprobar todas las fases
    n = len(days)
    return {"examenes": n, **{k: round(v / n * 100, 1) if n else 0 for k, v in res.items()},
            "dias_mediana": int(np.median(dur)) if dur else None,
            "dias_rapido": int(np.percentile(dur, 10)) if dur else None}


def dias_y_pnl(t_exit, r, d0, d1):
    days_all = (t_exit // 86400).astype(np.int64)
    days = [d for d in range(d0 // 86400, d1 // 86400 + 1) if ((d + 3) % 7) < 5]
    idx = {d: i for i, d in enumerate(days)}
    pnl = [[] for _ in days]
    o = np.argsort(t_exit, kind="stable")
    for t, rv in zip(days_all[o], r[o]):
        if t in idx:
            pnl[idx[t]].append(float(rv))
    return days, pnl


def ciclo(days, pnl, regla, riesgo):
    """Compra exámenes hasta aprobar, opera la cuenta financiada cobrando cada mes y, si la pierde, vuelve a empezar.
    Devuelve cifras en % de la cuenta (el euro lo pone la página según el tamaño)."""
    compras = reembolsos = 0
    cobrado = 0.0          # % de la cuenta ya cobrado (con el reparto aplicado)
    mes_de = lambda i: datetime.fromtimestamp(int(days[min(i, len(days) - 1)]) * 86400, UTC).strftime("%Y-%m")
    por_mes = {}           # mes: {"compras": n, "cobro_pct": x, "reembolsos": n}
    def anota(i, k, v):
        m = por_mes.setdefault(mes_de(i), {"compras": 0, "cobro_pct": 0.0, "reembolsos": 0})
        m[k] += v
    dias_fin = 0
    cuentas = 0
    d = 0
    n = len(days)
    while d < n:
        compras += 1
        anota(d, "compras", 1)
        cur, ok = d, True
        for obj in regla["fases"]:
            out, end = fase(days, pnl, cur, obj, regla["diaria"], regla["maxima"], regla["trailing"],
                            regla["min_dias"], regla["mejor_dia"], riesgo)
            if out != "aprobada":
                ok = False
                d = end + 1
                break
            cur = end + 1
        if not ok:
            if out == "sin_terminar":
                break
            continue
        # cuenta financiada
        cuentas += 1
        bal, peak, primer = 100.0, 100.0, True
        mes = (days[cur] + 3) // 30 if cur < n else None
        perdida = False
        j = cur
        while j < n:
            ds = bal
            for rv in pnl[j]:
                bal += rv * riesgo
                peak = max(peak, bal)
                floor = min(peak - regla["maxima"], 100.0) if regla["trailing"] else 100.0 - regla["maxima"]
                if bal <= ds - regla["diaria"] or bal <= floor:
                    perdida = True
                    break
            dias_fin += 1
            if perdida:
                break
            m = days[j] // 30
            if j + 1 >= n or days[j + 1] // 30 != m:        # fin de mes: cobrar
                if bal > 100.0:
                    cobrado += (bal - 100.0) * regla["reparto"] / 100.0
                    anota(j, "cobro_pct", round((bal - 100.0) * regla["reparto"] / 100.0, 3))
                    if primer and regla["reembolso"]:
                        reembolsos += 1
                        anota(j, "reembolsos", 1)
                    primer = False
                    bal = peak = 100.0
            j += 1
        d = j + 1
    return {"compras": compras, "reembolsos": reembolsos, "cobrado_pct": round(cobrado, 2),
            "cuentas": cuentas, "dias_financiado": dias_fin, "dias": n, "por_mes": por_mes}


def fuentes():
    """Operaciones (fecha de cierre, R) del portfolio global y de cada portfolio por activo."""
    out = {}
    engs = {}

    def eng(a):
        if a not in engs:
            engs[a] = M.engine_for(a)
        return engs[a]

    g = M.load_json(M.DATA / "portfolio_global.json", {})
    cortes = g.get("cortes")
    pools = {}
    def pool(a):
        if a not in pools:
            pools[a] = {s["id"]: s for s in M.load_json(M.res_dir(a) / "pool.json", {}).get("estrategias", [])}
        return pools[a]

    def trades(lista):
        ts, rs = [], []
        for a, sid in lista:
            s = pool(a).get(sid)
            if not s:
                continue
            e = eng(a)
            i0 = max(210, e.idx_of(cortes["muestra"]))
            ee, x, r = e.run(s["g"], i0, e.n, copy=True)
            ts.append(e.t[x]); rs.append(r)
        if not ts:
            return None
        return np.concatenate(ts), np.concatenate(rs)

    if g.get("miembros"):
        tr = trades([(m["activo"], m["id"]) for m in g["miembros"]])
        if tr:
            out["global"] = {"nombre": f"Portfolio global ({len(g['miembros'])} estrategias)", "tr": tr}
    for a, v in M.activos().items():
        p = (M.load_json(M.res_dir(a) / "portfolio.json", {}) or {}).get("portfolio")
        if p and p.get("miembros"):
            tr = trades([(a, i) for i in p["miembros"]])
            if tr:
                out[a] = {"nombre": f"{v['nombre']} ({len(p['miembros'])} estrategias)", "tr": tr}
    # ruptura del rango de 9:00 a 9:30 de Nueva York en el Nasdaq (nasdaq.py): una operación al día, cierre a las 16:00
    nq = M.load_json(M.DATA / "nasdaq_ops.json", {})
    for k, txt in (("stop 0,45 % del precio", "nasdaq"), ("stop fijo 90 puntos", "nasdaq90")):
        if nq.get(k):
            a = np.array(nq[k], dtype=float)
            out[txt] = {"nombre": f"Nasdaq · rango de 9:00 a 9:30 de Nueva York ({k}, objetivo 1:5)",
                        "tr": (a[:, 0].astype(np.int64), a[:, 1])}
    # los demás índices con la misma regla (indices.py) y todos juntos
    ix = M.load_json(M.DATA / "indices_ops.json", {})
    nombres = {"sp500": "S&P 500", "dow": "Dow Jones", "dax": "DAX 40", "nasdaq": "Nasdaq 100"}
    sel = ix.pop("_seleccion", None)
    nombres.update({"ftse": "FTSE 100", "nikkei": "Nikkei 225", "hangseng": "Hang Seng", "asx": "ASX 200",
                    "oro": "Oro (COMEX)", "wti": "Petróleo WTI"})
    for k, v in ix.items():
        if k != "nasdaq" and v:
            a = np.array(v, dtype=float)
            out["idx_" + k] = {"nombre": f"{nombres.get(k, k)} · rango de 30 minutos antes de la apertura (stop 0,45 %, objetivo 1:5)",
                               "tr": (a[:, 0].astype(np.int64), a[:, 1])}
    sel = [k for k in (sel if sel is not None else ix) if ix.get(k)]
    if len(sel) > 1:
        a = np.array(sorted(x for k in sel for x in ix[k]), dtype=float)
        out["idx_juntos"] = {"nombre": "Selección: " + ", ".join(nombres.get(k, k) for k in sel) + " (los que ganan en los tres tramos; una operación por mercado y día)",
                             "tr": (a[:, 0].astype(np.int64), a[:, 1])}
    if ix.get("nasdaq") and ix.get("dax"):
        a = np.array(sorted(ix["nasdaq"] + ix["dax"]), dtype=float)
        out["idx_nqdax"] = {"nombre": "Nasdaq 100 + DAX 40 (rango antes de la apertura, una operación por índice y día)",
                            "tr": (a[:, 0].astype(np.int64), a[:, 1])}
    if ix.get("nasdaq") and ix.get("ftse"):
        a = np.array(sorted(ix["nasdaq"] + ix["ftse"]), dtype=float)
        out["idx_nqftse"] = {"nombre": "Nasdaq 100 + FTSE 100 (rango antes de la apertura, una operación por índice y día)",
                             "tr": (a[:, 0].astype(np.int64), a[:, 1])}
    orden = [k for k in ("idx_nqftse", "idx_nqdax", "idx_juntos", "nasdaq", "nasdaq90") if k in out] + [k for k in out if k.startswith("idx_") and k not in ("idx_juntos", "idx_nqdax", "idx_nqftse")] + [k for k in out if not k.startswith(("nasdaq", "idx_"))]
    return {k: out[k] for k in orden}, cortes


def main():
    src, cortes = fuentes()
    if not src or not cortes:
        print("Fondeo: aún no hay portfolios")
        return
    ts = lambda d: int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=UTC).timestamp())
    fin = max(int(v["tr"][0].max()) for v in src.values())
    periodos = {"examen": ("Este año (no usado para elegir)", ts(cortes["reserva"]), fin),
                "todo": (f"Desde {cortes['muestra'][:4]} (optimista: incluye los años de elección)", ts(cortes["muestra"]), fin)}
    res = {}
    for k, v in src.items():
        t, r = v["tr"]
        res[k] = {"nombre": v["nombre"], "periodos": {}}
        for pk, (pn, a, b) in periodos.items():
            res[k]["periodos"][pk] = {rk: {f"{rg:g}": simular(t, r, regla, rg, a, b) for rg in RIESGOS}
                                      for rk, regla in REGLAS.items()}
            dy, pn = dias_y_pnl(t, r, a, b)
            res[k].setdefault("ciclo", {})[pk] = {rk: {f"{rg:g}": ciclo(dy, pn, regla, rg) for rg in RIESGOS}
                                                 for rk, regla in REGLAS.items()}
    out = {"actualizado": datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ"), "riesgos": RIESGOS,
           "reglas": REGLAS, "periodos": {k: v[0] for k, v in periodos.items()}, "fuentes": res}
    (M.DATA / "fondeo.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    g = res.get("global", next(iter(res.values())))
    print("Fondeo:", ", ".join(f"{REGLAS[rk]['nombre']} al 1 %: {g['periodos']['examen'][rk]["1"]["aprobada"]} % aprobados"
                               for rk in REGLAS))


if __name__ == "__main__":
    main()
