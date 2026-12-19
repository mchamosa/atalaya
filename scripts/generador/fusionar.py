#!/usr/bin/env python3
"""
Atalaya · Generador · Pool.

Junta lo que han encontrado las tandas (ficheros candidatas*.json de una carpeta), quita duplicados,
las mete en el pool (hasta el objetivo) y recalcula con los datos más recientes cada estrategia del pool:
muestra, fuera de muestra, reserva y "desde que entró" (seguimiento real, sin haberla elegido con esos datos).

    python scripts/generador/fusionar.py --entrada /tmp/tandas
Escribe data/generador/pool.json y data/generador/estado.json.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from datetime import datetime, timezone

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import motor as M  # noqa: E402

UTC = timezone.utc
NOW = datetime.now(UTC)


def seg(eng, g, i0, i1):
    n, net, pf, dd, wr = eng.stats(g, i0, i1)
    yrs = max((eng.t[min(i1, eng.n) - 1] - eng.t[i0]) / (365.25 * 86400), 1e-9) if i1 > i0 else 0
    return {"ops": int(n), "r": round(float(net), 2), "pf": round(float(min(pf, 99)), 2), "dd": round(float(dd), 2),
            "aciertos": round(float(wr) * 100, 1), "esperanza": round(float(net / n), 3) if n else 0.0,
            "r_ano": round(float(net / yrs), 2) if yrs else 0.0}


def seg_nc(eng, g, i0, i1):
    n, net, pf, dd, wr = eng.stats(g, i0, i1, cost=0.0)
    return {"ops": int(n), "r": round(float(net), 2), "pf": round(float(min(pf, 99)), 2)}


def curve(eng, e, x, r, i0, points=160):
    """R acumulado en `points` fechas repartidas entre i0 y la última vela."""
    marks = np.linspace(i0, eng.n - 1, points).astype(int)
    cum = np.concatenate(([0.0], np.cumsum(r)))
    pos = np.searchsorted(x, marks, side="right")   # operaciones cerradas hasta cada marca
    return [round(float(v), 2) for v in cum[pos]], [int(eng.t[m]) for m in marks]


def jaccard(a, b):
    if len(a) == 0 or len(b) == 0:
        return 0.0
    i = len(np.intersect1d(a, b, assume_unique=True))
    return i / (len(a) + len(b) - i)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--entrada", default="")
    ap.add_argument("--activo", default="oro")
    a = ap.parse_args()

    cfg = M.load_config()
    RES = M.res_dir(a.activo)
    info = M.activos().get(a.activo, {})
    eng = M.engine_for(a.activo)
    estado = M.load_json(RES / "estado.json", {})
    pool_doc = M.load_json(RES / "pool.json", {})
    pool = pool_doc.get("estrategias", [])

    files = sorted(glob.glob(os.path.join(a.entrada, "**", f"candidatas-{a.activo}-*.json"), recursive=True)) if a.entrada else []
    if a.entrada and not files:   # vueltas antiguas (solo oro): candidatas-N.json
        files = sorted(glob.glob(os.path.join(a.entrada, "**", "candidatas-[0-9]*.json"), recursive=True)) if a.activo == "oro" else []
    tandas = [M.load_json(f, None) for f in files]
    tandas = [t for t in tandas if t and t.get("activo", "oro") == a.activo]

    if not estado.get("cortes"):
        estado["cortes"] = next((t["cortes"] for t in tandas if t.get("cortes")), None) or M.default_cuts(eng, cfg)
        estado["inicio"] = NOW.strftime("%Y-%m-%d")
    cut = M.Cuts(eng, estado["cortes"])
    eng2, par = M.confirm_engine(a.activo)
    def plata(g):
        if eng2 is None:
            return None
        i0 = max(210, eng2.idx_of(cut.dates["muestra"])); i1 = eng2.idx_of(cut.dates["reserva"])
        return {"conjunto": seg(eng2, g, i0, i1), "reserva": seg(eng2, g, i1, eng2.n),
                "sin_costes": seg_nc(eng2, g, i0, i1)}

    # ---- contadores de esta vuelta
    def total(tt):
        keys = ["intentos", "geneticos", "construir", "aprobadas_azar"] + M.TEST_ORDER
        c = {k: sum(t["contadores"].get(k, 0) for t in tt) for k in keys}
        c["aprobadas"] = sum(t["contadores"].get("aprobadas", len(t["candidatas"])) for t in tt)
        c["intentos_azar"] = c["intentos"] - c["geneticos"]
        return c
    reales = [t for t in tandas if not t.get("ruido")]
    ruido = [t for t in tandas if t.get("ruido")]
    horas = sum(t["segundos"] for t in tandas) / 3600
    cr, cn = total(reales), total(ruido)

    # ---- nuevas candidatas
    have = {M.key(s["g"]) for s in pool}
    entries = {}
    def entries_of(g):
        k = M.key(g)
        if k not in entries:
            e, x, r = eng.run(g, cut.is0, cut.ho0, copy=True)
            entries[k] = e
        return entries[k]

    def score(g):
        n, net, pf, dd, wr = eng.stats(g, cut.is0, cut.ho0)
        return net / max(dd, 1.0)

    nuevas = 0
    objetivo = cfg["objetivo_pool"]
    # sin repetidas y, como mucho, las 1.500 mejores por la muestra (evita quedarse sin memoria ni tiempo)
    uniq = {}
    for t in reales:
        for c in t["candidatas"]:
            uniq.setdefault(M.key(c["g"]), c)
    pre = sorted(uniq.values(), key=lambda c: -(c.get("_sc") or c["muestra"]["r"] / max(c["muestra"]["dd"], 1.0)))[:1500]
    for t in tandas:
        t["candidatas"] = []   # liberar memoria
    cands = sorted(pre, key=lambda c: -score(c["g"]))
    for c in cands:
        g = c["g"]
        k = M.key(g)
        if k in have:
            continue
        en = entries_of(g)
        sc = score(g)
        clash = None
        for s in pool:
            if s["g"]["dir"] == g["dir"] and jaccard(en, entries_of(s["g"])) > 0.6:
                clash = s
                break
        if clash is not None:
            if sc > score(clash["g"]) and not clash.get("fija"):
                pool.remove(clash)
                have.discard(M.key(clash["g"]))
            else:
                continue
        if len(pool) >= objetivo:
            worst = min(pool, key=lambda s: score(s["g"]))
            if score(worst["g"]) >= sc:
                continue
            pool.remove(worst)
            have.discard(M.key(worst["g"]))
        pool.append({"g": g, "alta": NOW.strftime("%Y-%m-%dT%H:%MZ"), "pruebas": c["pruebas"]})
        have.add(k)
        nuevas += 1

    # ---- recalcular el pool con los datos actuales
    out = []
    for s in pool:
        g = s["g"]
        alta_i = int(np.searchsorted(eng.t, int(datetime.strptime(s["alta"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=UTC).timestamp())))
        e, x, r = eng.run(g, cut.is0, eng.n, copy=True)
        cv, _ = curve(eng, e, x, r, cut.is0)
        yrs = (eng.t[e] // 86400).astype("datetime64[D]").astype("datetime64[Y]").astype(int) + 1970
        por_ano = {int(y): round(float(r[yrs == y].sum()), 2) for y in np.unique(yrs)}
        mes = (eng.t[x] // 86400).astype("datetime64[D]").astype("datetime64[M]").astype(str)
        por_mes = {}
        for mm, rv in zip(mes, r):
            por_mes[mm] = por_mes.get(mm, 0.0) + float(rv)
        por_mes = {k: round(v, 2) for k, v in por_mes.items()}
        ultima = int(eng.t[e[-1]]) if len(e) else None
        abierta = bool(len(x) and x[-1] >= eng.n - 1)
        d = eng.describe(g)
        hoy = M.run_tests(eng, g, cut, cfg, rng=np.random.default_rng(7), stop_early=False, eng2=eng2)[2]
        out.append({
            "id": M.key(g), "g": g, "alta": s["alta"], "pruebas": s.get("pruebas", {}), "pruebas_hoy": hoy,
            "direccion": "Compra" if g["dir"] == 1 else "Venta",
            "entrada": d["entrada"], "salida": d["salida"], "condiciones": d["condiciones"],
            "muestra": seg(eng, g, cut.is0, cut.oos0), "fuera": seg(eng, g, cut.oos0, cut.ho0),
            "reserva": seg(eng, g, cut.ho0, eng.n), "conjunto": seg(eng, g, cut.is0, cut.ho0),
            "desde_alta": seg(eng, g, max(alta_i, cut.ho0), eng.n) if alta_i < eng.n else None,
            "ret_dd": round(score(g), 2), "por_ano": por_ano, "por_mes": por_mes, "curva": cv,
            "ultima_entrada": ultima, "abierta": abierta, "plata": plata(g),
        })
    # lo que hoy suspende alguna prueba (p. ej. tras corregir el simulador) sale del pool
    antes = len(out)
    out = [s for s in out if all(v.get("ok", True) for v in (s.get("pruebas_hoy") or {}).values())]
    if antes != len(out):
        print(f"Quitadas del pool {antes - len(out)} que ya no pasan las pruebas")
    out.sort(key=lambda s: -s["ret_dd"])
    import portfolio as PF
    try:
        port = PF.build(eng, cut, out, cfg)
    except Exception as ex:
        print("Portfolio: error", ex)
        port = None

    # ---- estado
    tot = estado.setdefault("totales", {"intentos": 0, "construir": 0, "aprobadas": 0, "horas": 0.0,
                                         "ruido_intentos": 0, "ruido_aprobadas": 0, "vueltas": 0})
    if tandas:
        tot["intentos"] += cr["intentos"]; tot["construir"] += cr["construir"]; tot["aprobadas"] += cr["aprobadas"]
        tot["ruido_intentos"] += cn["intentos"]; tot["ruido_aprobadas"] += cn["aprobadas"]
        for k_, c_ in (("azar", cr), ("ruido_azar", cn)):   # comparación justa: solo lo salido al azar
            tot[k_ + "_intentos"] = tot.get(k_ + "_intentos", 0) + c_["intentos_azar"]
            tot[k_ + "_aprobadas"] = tot.get(k_ + "_aprobadas", 0) + c_["aprobadas_azar"]
        tot["horas"] = round(tot["horas"] + horas, 2); tot["vueltas"] += 1
        log = estado.setdefault("vueltas", [])
        log.insert(0, {"fecha": NOW.strftime("%Y-%m-%dT%H:%MZ"), "tandas": len(reales), "tandas_ruido": len(ruido),
                       "horas": round(horas, 2), "real": cr, "ruido": cn, "nuevas_en_pool": nuevas,
                       "minutos_max": round(max((t["segundos"] for t in tandas), default=0) / 60, 1)})
        del log[60:]
        sem = estado.get("semillas_barajado", []) + [c["g"] for t in ruido for c in t["candidatas"]]
        estado["semillas_barajado"] = sem[-200:]
    completo = len(out) >= objetivo or tot["horas"] >= cfg["max_horas"]
    estado.update({
        "actualizado": NOW.strftime("%Y-%m-%dT%H:%MZ"), "pool": len(out), "objetivo_pool": objetivo,
        "max_horas": cfg["max_horas"], "intentos_por_vuelta": cfg["intentos_por_vuelta"], "completo": completo,
        "datos": {k: v for k, v in M.load_json(M.DATA / a.activo / "meta.json", {}).items() if k != "meses_ok"},
        "activo": a.activo, "nombre": info.get("nombre", a.activo), "confirma": par,
        "confirma_nombre": M.activos().get(par, {}).get("nombre") if par else None,
        "filtros": {"construir": cfg["construir"], "pruebas": cfg["pruebas"]},
        "senales": len(eng.names),
    })
    (RES / "estado.json").write_text(json.dumps(estado, ensure_ascii=False, indent=1), encoding="utf-8")
    (RES / "pool.json").write_text(json.dumps({
        "actualizado": estado["actualizado"], "cortes": estado["cortes"],
        "curva_desde": int(eng.t[cut.is0]), "curva_hasta": int(eng.t[-1]),
        "estrategias": out}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (RES / "portfolio.json").write_text(json.dumps({"actualizado": estado["actualizado"], "cortes": estado["cortes"],
        "curva_desde": int(eng.t[cut.is0]), "curva_hasta": int(eng.t[-1]), "portfolio": port},
        ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    if port:
        print(f"Portfolio: {len(port['miembros'])} estrategias ({port['base']}). Reserva: {port['reserva']['r']} R, "
              f"conjunto: {port['conjunto']['r_ano']} R/año, caída {port['conjunto']['dd']} R")
    print(f"Pool: {len(out)} ({nuevas} nuevas). Vuelta: {cr['intentos']:,} intentos, {cr['aprobadas']} aprobadas; "
          f"barajado: {cn['intentos']:,} intentos, {cn['aprobadas']} aprobadas. Horas acumuladas: {tot['horas']:.1f}")
    # para el workflow: ¿seguir?
    gh = os.environ.get("GITHUB_OUTPUT")
    if gh:
        with open(gh, "a") as fh:
            fh.write(f"completo={'true' if completo else 'false'}\n")


if __name__ == "__main__":
    main()
