#!/usr/bin/env python3
"""
Atalaya · Ruptura del rango de apertura en varios índices (Nasdaq, S&P 500, Dow Jones y DAX), velas de 5 minutos.

Las mismas reglas que nasdaq.py (la del reel), con dos franjas para el rango:
  - «antes de la apertura»: la media hora anterior a la apertura de contado (9:00-9:30 en Nueva York,
    8:30-9:00 en Fráncfort), como en el reel;
  - «primera media hora»: la media hora siguiente a la apertura (el rango de apertura clásico).
Stop al 0,45 % del precio, objetivo 1:5 o 1:10, con o sin promediada, todo se cierra al cierre de contado.
Control: entrar en el mismo momento sin esperar la ruptura. Una operación cada vez por índice.
Escribe data/generador/indices.json y las operaciones de la variante base en data/generador/indices_ops.json.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

import nasdaq as N

ROOT = Path(__file__).resolve().parents[2]
UTC = timezone.utc
INDICES = {
    "nasdaq": {"nombre": "Nasdaq 100", "dir": "nasdaq", "tz": "America/New_York", "apertura": 570, "cierre": 960, "coste": 2.0},
    "sp500": {"nombre": "S&P 500", "dir": "idx/sp500", "tz": "America/New_York", "apertura": 570, "cierre": 960, "coste": 0.7},
    "dow": {"nombre": "Dow Jones", "dir": "idx/dow", "tz": "America/New_York", "apertura": 570, "cierre": 960, "coste": 3.0},
    "dax": {"nombre": "DAX 40", "dir": "idx/dax", "tz": "Europe/Berlin", "apertura": 540, "cierre": 1050, "coste": 2.0},
    "ibex": {"nombre": "IBEX 35", "dir": "idx/ibex", "tz": "Europe/Madrid", "apertura": 540, "cierre": 1050, "coste": 5.0},
    "ftse": {"nombre": "FTSE 100", "dir": "idx/ftse", "tz": "Europe/London", "apertura": 480, "cierre": 990, "coste": 1.5},
    "nikkei": {"nombre": "Nikkei 225", "dir": "idx/nikkei", "tz": "Asia/Tokyo", "apertura": 540, "cierre": 900, "coste": 10.0},
    "hangseng": {"nombre": "Hang Seng", "dir": "idx/hangseng", "tz": "Asia/Hong_Kong", "apertura": 570, "cierre": 960, "coste": 8.0, "antes": 15},   # el CFD abre a las 9:15
    "asx": {"nombre": "ASX 200", "dir": "idx/asx", "tz": "Australia/Sydney", "apertura": 600, "cierre": 960, "coste": 2.0, "antes": 0},    # el CFD no cotiza antes de las 10:00
    "oro": {"nombre": "Oro (apertura del COMEX, 8:20 NY)", "dir": "idx/oro", "tz": "America/New_York", "apertura": 500, "cierre": 810, "coste": 0.4},
    "wti": {"nombre": "Petróleo WTI (apertura de 9:00 NY)", "dir": "idx/wti", "tz": "America/New_York", "apertura": 540, "cierre": 870, "coste": 0.04},
}
STOP = 0.0045


def hm(m):
    return f"{m // 60}:{m % 60:02d}"


def cargar(carpeta):
    filas = []
    for f in sorted(carpeta.glob("*.csv")):
        if f.stat().st_size > 20:
            a = np.loadtxt(f, delimiter=",", skiprows=1, ndmin=2)
            if len(a):
                filas.append(a)
    if not filas:
        return None
    a = np.vstack(filas)
    a = a[np.argsort(a[:, 0])]
    return a[:, 0].astype(np.int64), a[:, 1], a[:, 2], a[:, 3], a[:, 4]


def dias(t, tz):
    """Agrupa las velas por día de la hora local del mercado (sirve también si su día cruza la medianoche UTC)."""
    z = ZoneInfo(tz)
    horas = t // 3600
    uh, inv = np.unique(horas, return_inverse=True)
    offs = np.array([datetime.fromtimestamp(int(h) * 3600, UTC).astimezone(z).utcoffset().total_seconds() for h in uh])
    loc = t + offs[inv].astype(np.int64)
    dl = loc // 86400
    uniq, first = np.unique(dl, return_index=True)
    last = np.r_[first[1:], len(t)]
    return [(int(d), a, b, (loc[a:b] % 86400) // 60) for d, a, b in zip(uniq, first, last)]


def cargar_m1(clave):
    """Velas de 1 minuto alrededor de la apertura (si se han bajado): {inicio de vela de 5 min: (t, h, l)}."""
    datos = cargar(ROOT / "data" / "generador" / "m1" / clave)
    if datos is None:
        return {}
    t, o, h, l, c = datos
    k = t - t % 300
    out = {}
    for kk in np.unique(k):
        m = k == kk
        out[int(kk)] = (t[m], h[m], l[m])
    return out


AMBIGUOS = {"total": 0, "resueltos": 0}


def simular(t, o, h, l, c, D, r0, r1, cierre, ratio, prom, control, coste, m1=None):
    """Si en una vela de 5 minutos rompen los dos lados, se mira en velas de 1 minuto cuál rompió antes.
    Si no hay velas de 1 minuto o tampoco se distingue, se cuenta como una pérdida de 1 R (lo prudente):
    el robot real habría entrado en uno de los dos lados y lo normal es que le salte el stop."""
    res, libre = [], 0
    for d, a, b, mins in D:
        if a < libre:
            continue
        rng = (mins >= r0) & (mins < r1)
        ses = np.where((mins >= r1) & (mins < cierre))[0]
        if rng.sum() < 3 or len(ses) < 10:
            continue
        rh, rl = h[a:b][rng].max(), l[a:b][rng].min()
        i_ses = a + ses
        if control:
            lados = [(1, i_ses[0], o[i_ses[0]]), (-1, i_ses[0], o[i_ses[0]])]
        else:
            up, dn = h[i_ses] > rh, l[i_ses] < rl
            iu = np.argmax(up) if up.any() else 10**9
            idn = np.argmax(dn) if dn.any() else 10**9
            if iu == idn == 10**9:
                continue
            if iu == idn:                               # los dos lados en la misma vela de 5 minutos
                j = i_ses[iu]
                AMBIGUOS["total"] += 1
                lado = 0
                if m1 and int(t[j]) in m1:
                    mt, mh, ml = m1[int(t[j])]
                    u1, d1 = mh > rh, ml < rl
                    a1 = np.argmax(u1) if u1.any() else 10**9
                    b1 = np.argmax(d1) if d1.any() else 10**9
                    if a1 != b1:
                        lado = 1 if a1 < b1 else -1
                if lado == 0:
                    e = rh if o[j] <= rh else o[j]
                    res.append((int(t[j]), 1, -1 - coste / (e * STOP)))
                    libre = max(libre, j + 1)
                    continue
                AMBIGUOS["resueltos"] += 1
                lados = [(lado, j, max(rh, o[j]) if lado > 0 else min(rl, o[j]))]
            else:
                j = i_ses[min(iu, idn)]
                lados = [(1, j, max(rh, o[j]))] if iu < idn else [(-1, j, min(rl, o[j]))]
        fin = i_ses[-1] + 1
        for lado, j, e in lados:
            dist = e * STOP
            sl, tp = e - lado * dist, e + lado * ratio * dist
            add = e - lado * dist / 2 if prom else None
            px, jx, hecha = N.salida(j, fin, lado, e, sl, tp, h, l, c, add)
            r = (lado * (px - e) - coste) / dist
            if hecha:
                r += (lado * (px - add) - coste) / dist
            res.append((int(t[j]), lado, r))
            libre = max(libre, jx + 1)
    return res


def main():
    est = json.loads((ROOT / "data" / "generador" / "estado.json").read_text())
    cortes = est.get("cortes") or {"fuera_de_muestra": "2022-01-01", "reserva": "2026-01-01"}
    out = {"actualizado": datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ"), "cortes": cortes, "indices": {}}
    ops = {}
    for k, cfg in INDICES.items():
        carpeta = ROOT / "data" / "generador" / cfg["dir"]
        datos = cargar(carpeta)
        if datos is None:
            continue
        meta = json.loads((carpeta / "meta.json").read_text()) if (carpeta / "meta.json").exists() else {}
        t, o, h, l, c = datos
        D = dias(t, cfg["tz"])
        ap, ci = cfg["apertura"], cfg["cierre"]
        m1 = cargar_m1(k)
        AMBIGUOS["total"] = AMBIGUOS["resueltos"] = 0
        variantes = []
        an = cfg.get("antes", 30)
        franjas = ([(ap - an, ap, f"rango {hm(ap - an)}-{hm(ap)} (antes de la apertura)")] if an else []) + \
                  [(ap, ap + 30, f"rango {hm(ap)}-{hm(ap + 30)} (primera media hora)")]
        for r0, r1, ftxt in franjas:
            for ratio in (5, 10):
                for prom in (False, True):
                    nombre = f"{ftxt} · objetivo 1:{ratio}" + (" · con promediada" if prom else "")
                    AMBIGUOS["total"] = AMBIGUOS["resueltos"] = 0
                    sim = simular(t, o, h, l, c, D, r0, r1, ci, ratio, prom, False, cfg["coste"], m1)
                    amb = dict(AMBIGUOS)
                    ctl = simular(t, o, h, l, c, D, r0, r1, ci, ratio, prom, True, cfg["coste"], m1)
                    base = (r1 == ap or not an) and ratio == 5 and not prom
                    if base:
                        ops[k] = [[x[0], round(x[2], 4)] for x in sim]
                    if not sim:
                        continue
                    v = {"nombre": nombre, "base": base, "ruptura": N.tramos(sim, cortes), "control": N.tramos(ctl, cortes),
                         "dobles": amb}
                    variantes.append(v)
                    print(cfg["nombre"], nombre, {x: (v["ruptura"][x]["total"]["r_ano"], v["control"][x]["total"]["r_ano"])
                                                  for x in ("muestra", "fuera", "reserva")}, flush=True)
        out["indices"][k] = {"nombre": cfg["nombre"], "zona": cfg["tz"], "cierre": hm(ci),
                             "datos": {"desde": datetime.fromtimestamp(int(t[0]), UTC).strftime("%Y-%m-%d"),
                                       "hasta": datetime.fromtimestamp(int(t[-1]), UTC).strftime("%Y-%m-%d"),
                                       "dias": len(D), "completo": meta.get("completo", False)},
                             "variantes": variantes}
    # selección: los que con la variante base ganan en muestra, fuera de muestra y último año, con FB de muestra ≥ 1,10
    sel = []
    for k, I in out["indices"].items():
        b = next((v for v in I["variantes"] if v["base"]), None)
        if b and I["datos"]["completo"] and all(b["ruptura"][x]["total"]["r_ano"] > 0 for x in ("muestra", "fuera", "reserva")) \
                and b["ruptura"]["muestra"]["total"]["pf"] >= 1.10:
            sel.append(k)
    if len(sel) > 1:
        todas = sorted((x[0], 1, x[1]) for k in sel for x in ops[k])
        out["juntos"] = {"indices": [INDICES[k]["nombre"] for k in sel], "ruptura": N.tramos(todas, cortes)}
    # tabla año × mes (R y aciertos) de la variante base de cada mercado y de Nasdaq + FTSE
    def mensual(lista):
        m, ac = {}, {}
        for t, r in lista:
            d = datetime.fromtimestamp(int(t), UTC)
            y, mm = str(d.year), d.month
            m.setdefault(y, [0.0] * 12)[mm - 1] += r
            a = ac.setdefault(mm, [0, 0]); a[0] += r > 0; a[1] += 1
        return {"r": {y: [round(x, 1) for x in v] for y, v in sorted(m.items())},
                "aciertos": [round(100 * ac[i][0] / ac[i][1]) if i in ac else None for i in range(1, 13)]}
    out["mensual"] = {k: {"nombre": INDICES[k]["nombre"], **mensual(v)} for k, v in ops.items() if v}
    if ops.get("nasdaq") and ops.get("ftse"):
        out["mensual"]["nqftse"] = {"nombre": "Nasdaq 100 + FTSE 100", **mensual(sorted(ops["nasdaq"] + ops["ftse"]))}
    ops["_seleccion"] = sel
    (ROOT / "data" / "generador" / "indices_ops.json").write_text(json.dumps(ops, separators=(",", ":")))
    (ROOT / "data" / "generador" / "indices.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
