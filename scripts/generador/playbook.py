#!/usr/bin/env python3
"""
Atalaya · "Playbook FTMO": ruptura del rango de apertura + retroceso a la EMA 20 o al nivel roto + vela de rechazo.

Reglas, en velas de 5 minutos:
  - Rango de apertura: la primera media hora de Londres (8:00-8:30 de Londres) y de Nueva York (9:30-10:00 de NY).
  - Ruptura: una vela cierra fuera del rango. Luego se espera el retroceso: el precio toca la EMA 20 o el borde roto
    del rango y esa misma vela cierra a favor (vela de rechazo). Entrada al cierre de esa vela.
  - Stop: detrás del mínimo (compras) o máximo (ventas) de las 3 últimas velas. Objetivo: 2R.
    Con "espacio": no se entra si el objetivo queda más allá del máximo o mínimo de ayer.
  - Filtro de volatilidad: el ATR(14) diario de ayer entre el 60 % y el 140 % de su media de 50 días.
  - Como mucho 2 operaciones al día; se deja de operar ese día al llegar a -2R o +2R.
  - Se buscan entradas hasta 3 horas después de la apertura; lo abierto se cierra a las 16:00 de NY
    (las de Londres, a las 16:30 de Londres si es antes).
Uso: playbook.py [clave ...]   (por defecto oro24 eurusd24 gbpusd24)
"""
import sys
from datetime import datetime, timezone
import numpy as np
import indices as X
import nasdaq as N
import motor as M

CORTES = {"fuera_de_muestra": "2022-01-01", "reserva": "2026-01-01"}
A = M.activos()


def ema(x, n):
    a = 2 / (n + 1)
    o = np.empty_like(x)
    o[0] = x[0]
    for i in range(1, len(x)):
        o[i] = a * x[i] + (1 - a) * o[i - 1]
    return o


def candidatos(t, o, h, l, c, e20, tz, apertura, cierre, coste, filtro_atr, espacio):
    """Operaciones posibles de una sesión (una por día como mucho en cada sesión)."""
    D = X.dias(t, tz)
    # máximos, mínimos y ATR diario (día local de la sesión)
    dh = np.array([h[a:b].max() for d, a, b, m in D])
    dl = np.array([l[a:b].min() for d, a, b, m in D])
    dc = np.array([c[b - 1] for d, a, b, m in D])
    pc = np.r_[dc[0], dc[:-1]]
    tr = np.maximum(dh - dl, np.maximum(abs(dh - pc), abs(dl - pc)))
    atr = np.convolve(tr, np.ones(14) / 14, "full")[:len(tr)]
    media = np.convolve(atr, np.ones(50) / 50, "full")[:len(atr)]
    out = []
    for n, (d, a, b, m) in enumerate(D):
        if n < 65:
            continue
        if filtro_atr and not (0.6 * media[n - 1] <= atr[n - 1] <= 1.4 * media[n - 1]):
            continue
        rng = np.where((m >= apertura) & (m < apertura + 30))[0]
        ses = np.where((m >= apertura + 30) & (m < cierre))[0]
        if len(rng) < 5 or len(ses) < 20:
            continue
        rh, rl = h[a + rng].max(), l[a + rng].min()
        pdh, pdl = dh[n - 1], dl[n - 1]
        lado = 0
        I = a + ses
        limite = apertura + 180
        for p, j in enumerate(I):
            if m[j - a] >= limite:
                break
            if not lado:
                if c[j] > rh:
                    lado = 1
                elif c[j] < rl:
                    lado = -1
                continue
            if lado > 0:
                toca = l[j] <= max(e20[j], rh)
                rechazo = c[j] > o[j] and c[j] > e20[j] and c[j] > rh
            else:
                toca = h[j] >= min(e20[j], rl)
                rechazo = c[j] < o[j] and c[j] < e20[j] and c[j] < rl
            if not (toca and rechazo):
                continue
            e = c[j]
            sl = l[j - 2:j + 1].min() if lado > 0 else h[j - 2:j + 1].max()
            dist = abs(e - sl)
            if dist <= 0:
                continue
            tg = e + lado * 2 * dist
            if espacio and ((lado > 0 and tg > pdh) or (lado < 0 and tg < pdl)):
                break
            px = None
            q = j
            for q in I[p + 1:]:
                if (lado > 0 and l[q] <= sl) or (lado < 0 and h[q] >= sl):
                    px = sl
                    break
                if (lado > 0 and h[q] >= tg) or (lado < 0 and l[q] <= tg):
                    px = tg
                    break
            if px is None:
                q = I[-1]
                px = c[q]
            cst = coste["abs"] + coste["rel"] * e
            out.append((int(t[j]), int(t[q]), lado, (lado * (px - e) - cst) / dist))
            break
    return out


def probar(clave, filtro_atr=True, espacio=True, sesiones=("londres", "ny"), max_dia=2, tope=2.0):
    t, o, h, l, c = X.cargar(X.ROOT / "data/generador" / f"idx/{clave}")
    a = A[clave]
    coste = {"abs": a.get("coste_abs", 0), "rel": a.get("coste_rel", 0)}
    e20 = ema(c, 20)
    todas = []
    if "londres" in sesiones:
        todas += candidatos(t, o, h, l, c, e20, "Europe/London", 480, 990, coste, filtro_atr, espacio)
    if "ny" in sesiones:
        todas += candidatos(t, o, h, l, c, e20, "America/New_York", 570, 960, coste, filtro_atr, espacio)
    todas.sort()
    res, dia, n, suma, libre = [], None, 0, 0.0, 0
    for t0, t1, s, r in todas:
        d = t0 // 86400
        if d != dia:
            dia, n, suma = d, 0, 0.0
        if n >= max_dia or abs(suma) >= tope or t0 < libre:
            continue
        res.append((t0, s, r))
        n += 1
        suma += r
        libre = t1
    return res


def resumen(res):
    T = N.tramos(res, CORTES)
    tramos = [(T[p]["total"]["r_ano"], T[p]["total"]["pf"], T[p]["total"]["aciertos"]) for p in ("muestra", "fuera", "reserva")]
    anos = {}
    for tt, s, r in res:
        anos.setdefault(datetime.fromtimestamp(tt, timezone.utc).year, []).append(r)
    return len(res), tramos, {y: (len(v), round(sum(v), 1)) for y, v in sorted(anos.items())}


if __name__ == "__main__":
    claves = sys.argv[1:] or ["oro24", "eurusd24", "gbpusd24"]
    for k in claves:
        for nombre, kw in (("completo", {}), ("sin filtro de ATR", {"filtro_atr": False}),
                           ("sin la regla del espacio", {"espacio": False}),
                           ("solo Londres", {"sesiones": ("londres",)}), ("solo Nueva York", {"sesiones": ("ny",)})):
            n, tramos, anos = resumen(probar(k, **kw))
            print(f"{k} · {nombre}: {n} operaciones | 2012-21 / 2022-25 / 2026 (R/año, PF, aciertos) {tramos}")
            print("   por años (operaciones, R):", anos, flush=True)
