#!/usr/bin/env python3
"""
Atalaya · Barrido del rango de Asia con FVG (estrategia "smart money"), en velas de 5 minutos.

Reglas (horas UTC):
  - Rango de Asia: máximo y mínimo de 0:00 a 7:00. Máximo y mínimo de ayer (PDH / PDL).
  - De 7:00 a 20:00: si el precio rompe un extremo de Asia (barrido) y en el giro aparece un FVG
    (compras: mínimo de la vela j por encima del máximo de la vela j-2; ventas al revés) con el cierre ya dentro del rango,
    se pone una orden en el borde del hueco. Stop en el extremo del barrido. Objetivo según la variante.
  - Una operación al día como mucho. Lo que siga abierto se cierra a las 20:00.
Uso: asia_fvg.py [clave ...]   (por defecto wti24 oro24 eurusd24)
"""
import sys
from datetime import datetime, timezone
import numpy as np
import indices as X
import nasdaq as N
import motor as M

CORTES = {"fuera_de_muestra": "2022-01-01", "reserva": "2026-01-01"}
A = M.activos()


def probar(clave, objetivo="asia", rr=None, minimo_r=1.0):
    t, o, h, l, c = X.cargar(X.ROOT / "data/generador" / f"idx/{clave}")
    a = A[clave]
    dia = t // 86400
    seg = t % 86400
    dias = np.unique(dia)
    inicio = {d: i for d, i in zip(*np.unique(dia, return_index=True))}
    res = []
    prev = None
    for d in dias:
        i0 = inicio[d]
        i1 = i0 + np.searchsorted(dia[i0:], d, side="right")
        s = seg[i0:i1]
        if ((d + 3) % 7) > 4:
            continue
        asia = np.arange(i0, i1)[s < 7 * 3600]
        ses = np.arange(i0, i1)[(s >= 7 * 3600) & (s < 20 * 3600)]
        if prev is None or len(asia) < 60 or len(ses) < 100:
            prev = (h[i0:i1].max(), l[i0:i1].min()) if i1 > i0 else prev
            continue
        pdh, pdl = prev
        prev = (h[i0:i1].max(), l[i0:i1].min())
        ah, al = h[asia].max(), l[asia].min()
        barrido, ext = 0, None
        for p, j in enumerate(ses):
            if not barrido:
                if l[j] < al:
                    barrido, ext = 1, l[j]
                elif h[j] > ah:
                    barrido, ext = -1, h[j]
                continue
            ext = min(ext, l[j]) if barrido > 0 else max(ext, h[j])
            if barrido > 0 and l[j] > h[j - 2] and c[j] > al:
                sd, e = 1, h[j - 2]
            elif barrido < 0 and h[j] < l[j - 2] and c[j] < ah:
                sd, e = -1, l[j - 2]
            else:
                continue
            sl = ext
            dist = abs(e - sl)
            if dist <= 0:
                break
            if rr:
                tg = e + sd * rr * dist
            elif objetivo == "asia":
                tg = ah if sd > 0 else al
            else:
                tg = pdh if sd > 0 else pdl
            if (tg - e) * sd < minimo_r * dist:
                break
            resto = ses[p + 1:]
            ent = next((q for q in resto if (sd > 0 and l[q] <= e) or (sd < 0 and h[q] >= e)), None)
            if ent is None:
                break
            px = None
            for q in ses[ses >= ent]:
                if (sd > 0 and l[q] <= sl) or (sd < 0 and h[q] >= sl):
                    px = sl
                    break
                if (sd > 0 and h[q] >= tg) or (sd < 0 and l[q] <= tg):
                    px = tg
                    break
            if px is None:
                px = c[ses[-1]]
            coste = a.get("coste_abs", 0) + a.get("coste_rel", 0) * e
            res.append((int(t[ent]), sd, (sd * (px - e) - coste) / dist))
            break
    return res


def resumen(res):
    T = N.tramos(res, CORTES)
    tramos = [(T[p]["total"]["r_ano"], T[p]["total"]["pf"], T[p]["total"]["aciertos"]) for p in ("muestra", "fuera", "reserva")]
    anos = {}
    for tt, s, r in res:
        y = datetime.fromtimestamp(tt, timezone.utc).year
        anos.setdefault(y, []).append(r)
    por_ano = {y: (len(v), round(sum(v), 1)) for y, v in sorted(anos.items())}
    return len(res), tramos, por_ano


if __name__ == "__main__":
    claves = sys.argv[1:] or ["wti24", "oro24", "eurusd24"]
    for k in claves:
        for nombre, kw in (("objetivo: otro lado de Asia", {}), ("objetivo: máximo o mínimo de ayer", {"objetivo": "dia"}),
                           ("objetivo fijo 2R", {"rr": 2}), ("objetivo fijo 3R", {"rr": 3})):
            n, tramos, anos = resumen(probar(k, **kw))
            print(f"{k} · {nombre}: {n} operaciones | 2012-21 / 2022-25 / 2026 (R/año, PF, aciertos) {tramos}")
            print("   por años (operaciones, R):", anos, flush=True)
