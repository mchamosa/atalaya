"""
Atalaya · Generador · motor común: datos, biblioteca de señales, simulación y pruebas.

Una estrategia es un diccionario pequeño (el "genoma"):
    {"dir": 1 | -1, "c": [índices de señales], "sl": i, "tp": i, "mb": i}
- Entra en la apertura de la vela siguiente cuando TODAS las señales se cumplen al cierre.
- Stop y objetivo en múltiplos del ATR(14) de la vela de la señal; cierre forzoso tras "mb" velas.
- Una sola posición a la vez. Si en la misma vela se tocan stop y objetivo, cuenta el stop.
Los resultados van en R (1 R = lo que se arriesga hasta el stop) con el coste descontado.
"""
from __future__ import annotations

import csv
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

try:
    from numba import njit
except ImportError:  # funciona sin numba, pero muchísimo más lento
    def njit(*a, **k):
        if a and callable(a[0]):
            return a[0]
        return lambda f: f

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get("GEN_DATA") or ROOT / "data" / "generador")
UTC = timezone.utc

SL_OPTS = [1.0, 1.5, 2.0, 2.5, 3.0, 4.0]
TP_OPTS = [1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 0.0]        # 0 = sin objetivo
MB_OPTS = [6, 12, 24, 48, 96, 240]                   # velas máximas en la operación
TR_OPTS = [0.0, 1.0, 1.5, 2.0, 3.0]                   # stop dinámico a N ATR del mejor precio (0 = sin él)


# ---------------------------------------------------------------- datos
def load_bars(carpeta="oro"):
    rows = []
    for f in sorted((DATA / carpeta).glob("*.csv")):
        with f.open() as fh:
            rd = csv.reader(fh)
            next(rd, None)
            rows += [[float(x) for x in r[:5]] for r in rd]
    a = np.array(rows, dtype=np.float64)
    a = a[np.argsort(a[:, 0])]
    _, keep = np.unique(a[:, 0], return_index=True)
    a = a[keep]
    return a[:, 0].astype(np.int64), a[:, 1].copy(), a[:, 2].copy(), a[:, 3].copy(), a[:, 4].copy()


# ---------------------------------------------------------------- indicadores
def sma(x, n):
    out = np.full_like(x, np.nan)
    if len(x) >= n:
        cs = np.cumsum(np.insert(x, 0, 0.0))
        out[n - 1:] = (cs[n:] - cs[:-n]) / n
    return out


def ema(x, n):
    out = np.empty_like(x)
    k = 2.0 / (n + 1)
    out[0] = x[0]
    for i in range(1, len(x)):
        out[i] = out[i - 1] + k * (x[i] - out[i - 1])
    return out


def rsi(c, n):
    d = np.diff(c, prepend=c[0])
    up = np.where(d > 0, d, 0.0)
    dn = np.where(d < 0, -d, 0.0)
    au = np.empty_like(c); ad = np.empty_like(c)
    au[0] = up[0]; ad[0] = dn[0]
    for i in range(1, len(c)):
        au[i] = (au[i - 1] * (n - 1) + up[i]) / n
        ad[i] = (ad[i - 1] * (n - 1) + dn[i]) / n
    rs = au / np.where(ad == 0, 1e-12, ad)
    return 100 - 100 / (1 + rs)


def atr(h, l, c, n=14):
    pc = np.concatenate(([c[0]], c[:-1]))
    tr = np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))
    out = np.empty_like(c)
    out[0] = tr[0]
    for i in range(1, len(c)):
        out[i] = (out[i - 1] * (n - 1) + tr[i]) / n
    return out


def rolling_max_prev(x, n):
    """Máximo de las n velas anteriores (sin incluir la actual)."""
    from numpy.lib.stride_tricks import sliding_window_view
    out = np.full_like(x, np.nan)
    if len(x) > n:
        out[n:] = sliding_window_view(x, n).max(axis=1)[:-1]
    return out


def rolling_min_prev(x, n):
    from numpy.lib.stride_tricks import sliding_window_view
    out = np.full_like(x, np.nan)
    if len(x) > n:
        out[n:] = sliding_window_view(x, n).min(axis=1)[:-1]
    return out


def cross_up(a, b):
    prev = np.concatenate(([False], (a[:-1] <= b[:-1])))
    return prev & (a > b)


def cross_dn(a, b):
    prev = np.concatenate(([False], (a[:-1] >= b[:-1])))
    return prev & (a < b)


# ---------------------------------------------------------------- biblioteca de señales
def build_signals(t, o, h, l, c):
    """Devuelve (matriz uint8 [n_señales x n_velas], lista de descripciones)."""
    S: list[tuple[str, np.ndarray]] = []
    add = lambda name, cond: S.append((name, np.nan_to_num(cond, nan=0).astype(bool)))
    a14 = atr(h, l, c, 14)
    rng = h - l

    for n in (2, 7, 14, 21):
        r = rsi(c, n)
        for th in ((5, 10, 20) if n == 2 else (20, 30, 40)):
            add(f"RSI({n}) por debajo de {th}", r < th)
        for th in ((80, 90, 95) if n == 2 else (60, 70, 80)):
            add(f"RSI({n}) por encima de {th}", r > th)
        if n in (7, 14):
            add(f"RSI({n}) cruza al alza 50", cross_up(r, np.full_like(r, 50.0)))
            add(f"RSI({n}) cruza a la baja 50", cross_dn(r, np.full_like(r, 50.0)))

    smas = {p: sma(c, p) for p in (20, 50, 100, 200)}
    for p, s in smas.items():
        add(f"Cierre por encima de la media simple {p}", c > s)
        add(f"Cierre por debajo de la media simple {p}", c < s)
    add("Cierre más de 3 ATR por encima de la media 200", c > smas[200] + 3 * a14)
    add("Cierre más de 3 ATR por debajo de la media 200", c < smas[200] - 3 * a14)
    add("Media 50 subiendo (frente a hace 10 velas)", smas[50] > np.concatenate((np.full(10, np.nan), smas[50][:-10])))
    add("Media 50 bajando (frente a hace 10 velas)", smas[50] < np.concatenate((np.full(10, np.nan), smas[50][:-10])))

    for f, s in ((9, 21), (20, 50), (50, 200)):
        ef, es = ema(c, f), ema(c, s)
        add(f"Exponencial {f} por encima de la {s}", ef > es)
        add(f"Exponencial {f} por debajo de la {s}", ef < es)
        add(f"Exponencial {f} cruza al alza la {s}", cross_up(ef, es))
        add(f"Exponencial {f} cruza a la baja la {s}", cross_dn(ef, es))

    for n in (10, 20, 50, 100):
        add(f"Cierre rompe el máximo de las {n} velas anteriores", c > rolling_max_prev(h, n))
        add(f"Cierre rompe el mínimo de las {n} velas anteriores", c < rolling_min_prev(l, n))
    for n in (3, 5):
        add(f"Cierre por debajo del menor cierre de las {n} velas anteriores", c < rolling_min_prev(c, n))
        add(f"Cierre por encima del mayor cierre de las {n} velas anteriores", c > rolling_max_prev(c, n))

    m20 = smas[20]
    sd = np.full_like(c, np.nan)
    from numpy.lib.stride_tricks import sliding_window_view
    sd[19:] = sliding_window_view(c, 20).std(axis=1)
    add("Cierre por debajo de la banda de Bollinger inferior (20, 2)", c < m20 - 2 * sd)
    add("Cierre por encima de la banda de Bollinger superior (20, 2)", c > m20 + 2 * sd)
    bw = 4 * sd / m20
    add("Bandas de Bollinger estrechas (ancho bajo su media de 100)", bw < sma(np.nan_to_num(bw), 100) * 0.8)

    macd = ema(c, 12) - ema(c, 26)
    sig = ema(macd, 9)
    hist = macd - sig
    add("MACD por encima de su señal", hist > 0)
    add("MACD por debajo de su señal", hist < 0)
    add("MACD cruza al alza su señal", cross_up(macd, sig))
    add("MACD cruza a la baja su señal", cross_dn(macd, sig))
    add("MACD por encima de cero", macd > 0)
    add("MACD por debajo de cero", macd < 0)

    lo14 = rolling_min_prev(l, 13); hi14 = rolling_max_prev(h, 13)
    lo14 = np.minimum(lo14, l); hi14 = np.maximum(hi14, h)
    k = 100 * (c - lo14) / np.where(hi14 - lo14 == 0, np.nan, hi14 - lo14)
    k3 = sma(np.nan_to_num(k, nan=50), 3)
    add("Estocástico (14, 3) por debajo de 20", k3 < 20)
    add("Estocástico (14, 3) por encima de 80", k3 > 80)

    am = sma(a14, 50)
    add("Volatilidad alta (ATR 14 más de 1,2 veces su media de 50)", a14 > 1.2 * am)
    add("Volatilidad baja (ATR 14 menos de 0,8 veces su media de 50)", a14 < 0.8 * am)

    po, ph, pl, pc = (np.concatenate(([np.nan], x[:-1])) for x in (o, h, l, c))
    add("Vela alcista", c > o)
    add("Vela bajista", c < o)
    add("Envolvente alcista", (c > o) & (pc < po) & (c >= po) & (o <= pc))
    add("Envolvente bajista", (c < o) & (pc > po) & (c <= po) & (o >= pc))
    add("Vela interior (dentro de la anterior)", (h < ph) & (l > pl))
    add("Vela exterior (envuelve a la anterior)", (h > ph) & (l < pl))
    add("Vela grande (rango mayor de 1,5 ATR)", rng > 1.5 * a14)
    add("Cierre en el 20 % superior de la vela", (c - l) > 0.8 * rng)
    add("Cierre en el 20 % inferior de la vela", (h - c) > 0.8 * rng)
    add("Martillo (mecha inferior larga)", ((np.minimum(o, c) - l) > 0.6 * rng) & (rng > 0.5 * a14))
    add("Estrella fugaz (mecha superior larga)", ((h - np.maximum(o, c)) > 0.6 * rng) & (rng > 0.5 * a14))
    up = c > pc
    add("Tres cierres seguidos al alza", up & np.roll(up, 1) & np.roll(up, 2))
    dn = c < pc
    add("Tres cierres seguidos a la baja", dn & np.roll(dn, 1) & np.roll(dn, 2))

    # máximo y mínimo del día anterior (día UTC)
    day = t // 86400
    uniq, first_idx = np.unique(day, return_index=True)
    dh = np.maximum.reduceat(h, first_idx); dl = np.minimum.reduceat(l, first_idx)
    pos = np.searchsorted(uniq, day)
    pdh = np.where(pos > 0, dh[np.maximum(pos - 1, 0)], np.nan)
    pdl = np.where(pos > 0, dl[np.maximum(pos - 1, 0)], np.nan)
    add("Cierre por encima del máximo del día anterior", c > pdh)
    add("Cierre por debajo del mínimo del día anterior", c < pdl)

    # filtros horarios (hora de cierre de la vela en UTC) y de día
    hr = ((t % 86400) // 3600 + 1) % 24
    add("Sesión asiática (00 a 07 UTC)", (hr >= 0) & (hr < 7))
    add("Sesión de Londres (07 a 12 UTC)", (hr >= 7) & (hr < 12))
    add("Solape Londres y Nueva York (12 a 16 UTC)", (hr >= 12) & (hr < 16))
    add("Tarde de Nueva York (16 a 21 UTC)", (hr >= 16) & (hr < 21))
    add("Fuera de la sesión asiática", (hr >= 7) & (hr < 22))
    wd = ((t // 86400) + 3) % 7   # 0 = lunes (el 1/1/1970 fue jueves)
    add("Lunes", wd == 0)
    add("Viernes", wd == 4)
    add("De martes a jueves", (wd >= 1) & (wd <= 3))

    # ---- niveles de sesión, de ayer y de la semana (añadidos al final: no cambian los índices anteriores)
    oh = (t % 86400) // 3600                      # hora de apertura de la vela (UTC)
    pdc = np.where(pos > 0, c[np.maximum(first_idx[np.minimum(pos, len(first_idx) - 1)] - 1, 0)], np.nan)
    add("Cierre por encima del cierre de ayer", c > pdc)
    add("Cierre por debajo del cierre de ayer", c < pdc)
    add("A menos de 0,5 ATR del máximo de ayer", np.abs(c - pdh) < 0.5 * a14)
    add("A menos de 0,5 ATR del mínimo de ayer", np.abs(c - pdl) < 0.5 * a14)
    # rango asiático del día (velas que abren de 00 a 06 UTC), válido desde las 07
    asia_h = np.full_like(c, np.nan); asia_l = np.full_like(c, np.nan)
    ah = np.where(oh < 7, h, -np.inf); al = np.where(oh < 7, l, np.inf)
    rh = np.maximum.reduceat(ah, first_idx); rl = np.minimum.reduceat(al, first_idx)
    rh = np.where(np.isfinite(rh), rh, np.nan); rl = np.where(np.isfinite(rl), rl, np.nan)
    after = oh >= 7
    asia_h[after] = rh[pos][after]; asia_l[after] = rl[pos][after]
    add("Cierre rompe el máximo del rango asiático", c > asia_h)
    add("Cierre rompe el mínimo del rango asiático", c < asia_l)
    add("Cierre dentro del rango asiático", (c <= asia_h) & (c >= asia_l))
    ar = rh - rl
    ar20 = sma(np.nan_to_num(ar, nan=np.nanmean(ar)), 20)
    add("Rango asiático estrecho (menos de 0,8 veces su media de 20 días)", after & (ar[pos] < 0.8 * ar20[pos]))
    # primera hora de Londres (vela que abre a las 07 UTC), válida desde las 08
    lh = np.where(oh == 7, h, -np.inf); ll = np.where(oh == 7, l, np.inf)
    lrh = np.maximum.reduceat(lh, first_idx); lrl = np.minimum.reduceat(ll, first_idx)
    lon_h = np.where((oh >= 8) & np.isfinite(lrh[pos]), lrh[pos], np.nan)
    lon_l = np.where((oh >= 8) & np.isfinite(lrl[pos]), lrl[pos], np.nan)
    add("Cierre rompe el máximo de la primera hora de Londres", c > lon_h)
    add("Cierre rompe el mínimo de la primera hora de Londres", c < lon_l)
    # semana anterior (semana de lunes a domingo)
    week = (day + 3) // 7
    wu, wfirst = np.unique(week, return_index=True)
    wh = np.maximum.reduceat(h, wfirst); wl = np.minimum.reduceat(l, wfirst)
    wpos = np.searchsorted(wu, week)
    pwh = np.where(wpos > 0, wh[np.maximum(wpos - 1, 0)], np.nan)
    pwl = np.where(wpos > 0, wl[np.maximum(wpos - 1, 0)], np.nan)
    add("Cierre rompe el máximo de la semana pasada", c > pwh)
    add("Cierre rompe el mínimo de la semana pasada", c < pwl)
    # apertura del día: por encima o por debajo
    dopen = o[first_idx][pos]
    add("Cierre por encima de la apertura del día", c > dopen)
    add("Cierre por debajo de la apertura del día", c < dopen)
    # tendencia diaria: cierre de ayer frente a la media de 20 días
    dclose = c[np.r_[first_idx[1:] - 1, len(c) - 1]]
    d20 = sma(dclose, 20)
    pd20 = np.where(pos > 0, d20[np.maximum(pos - 1, 0)], np.nan)
    add("Tendencia diaria alcista (cierre de ayer sobre su media de 20 días)", pdc > pd20)
    add("Tendencia diaria bajista (cierre de ayer bajo su media de 20 días)", pdc < pd20)
    # franjas de dos horas (hora de cierre UTC)
    for a_ in (7, 9, 11, 13, 15, 17, 19):
        add(f"Franja de {a_:02d} a {a_ + 2:02d} UTC", (hr >= a_) & (hr < a_ + 2))
    add("Apertura de Nueva York (13 a 15 UTC)", (hr >= 13) & (hr < 15))

    # ---- rupturas (añadidas al final)
    prng = np.concatenate(([np.nan], rng[:-1]))
    from numpy.lib.stride_tricks import sliding_window_view as _sw
    def min_prev_incl(x, n):   # mínimo de las n últimas velas, incluida la actual
        out = np.full_like(x, np.nan)
        out[n - 1:] = _sw(x, n).min(axis=1)
        return out
    add("Vela anterior de rango estrecho (la menor de 4)", prng <= np.concatenate(([np.nan], min_prev_incl(rng, 4)[:-1])))
    add("Vela anterior de rango estrecho (la menor de 7)", prng <= np.concatenate(([np.nan], min_prev_incl(rng, 7)[:-1])))
    bwp = np.concatenate(([np.nan], bw[:-1]))
    sq = bwp <= np.concatenate(([np.nan], min_prev_incl(np.nan_to_num(bw, nan=9), 50)[:-1])) * 1.1
    hi20 = rolling_max_prev(h, 20); lo20 = rolling_min_prev(l, 20)
    add("Ruptura al alza del máximo de 20 velas tras bandas muy estrechas", (c > hi20) & sq)
    add("Ruptura a la baja del mínimo de 20 velas tras bandas muy estrechas", (c < lo20) & sq)
    add("Ruptura al alza con vela fuerte (más de 1,2 ATR y cierre arriba)", (c > hi20) & (rng > 1.2 * a14) & ((c - l) > 0.7 * rng))
    add("Ruptura a la baja con vela fuerte (más de 1,2 ATR y cierre abajo)", (c < lo20) & (rng > 1.2 * a14) & ((h - c) > 0.7 * rng))
    nh = np.where(oh == 13, h, -np.inf); nl = np.where(oh == 13, l, np.inf)
    nrh = np.maximum.reduceat(nh, first_idx); nrl = np.minimum.reduceat(nl, first_idx)
    ny_h = np.where((oh >= 14) & np.isfinite(nrh[pos]), nrh[pos], np.nan)
    ny_l = np.where((oh >= 14) & np.isfinite(nrl[pos]), nrl[pos], np.nan)
    add("Cierre rompe el máximo de la primera hora de Nueva York (13 UTC)", c > ny_h)
    add("Cierre rompe el mínimo de la primera hora de Nueva York (13 UTC)", c < ny_l)
    # vuelta al nivel roto: hace 2 a 6 velas rompió el máximo de 20 y ahora el cierre está cerca de ese nivel, sin perderlo
    brk_up = (c > hi20).astype(np.int8); brk_dn = (c < lo20).astype(np.int8)
    lvl_up = np.where(brk_up == 1, hi20, np.nan); lvl_dn = np.where(brk_dn == 1, lo20, np.nan)
    ru = np.zeros(len(c), bool); rd = np.zeros(len(c), bool)
    for kk in range(2, 7):
        lu = np.concatenate((np.full(kk, np.nan), lvl_up[:-kk])); ld = np.concatenate((np.full(kk, np.nan), lvl_dn[:-kk]))
        ru |= (l <= lu + 0.3 * a14) & (c > lu)
        rd |= (h >= ld - 0.3 * a14) & (c < ld)
    add("Vuelve a tocar el máximo de 20 velas roto hace poco y aguanta encima", ru)
    add("Vuelve a tocar el mínimo de 20 velas roto hace poco y aguanta debajo", rd)

    names = [s[0] for s in S]
    mat = np.ascontiguousarray(np.vstack([s[1] for s in S]).astype(np.uint8))
    # las primeras 210 velas no valen (medias largas sin calentar)
    mat[:, :210] = 0
    return mat, names, a14


# ---------------------------------------------------------------- simulación
@njit(cache=True)
def simulate(mat, conds, direction, o, h, l, c, a14, ksl, ktp, mb, cost, cost_rel, i0, i1,
             out_e, out_x, out_r, ktr, hr):
    """Recorre las velas [i0, i1). Devuelve el número de operaciones escritas en out_*.
    Cambio de día (velas que abren a las 20, 21 y 22 UTC, las 17:00 de Nueva York en verano e invierno):
    el diferencial se dispara y los datos de solo BID dan precios falsos. Ahí no se entra, no se sale
    y no se miran stops ni objetivos; se espera a la primera vela normal."""
    n_tr = 0
    i = i0
    nc = conds.shape[0]
    cap = out_e.shape[0]
    while i < i1 - 1:
        ok = True
        for k in range(nc):
            if mat[conds[k], i] == 0:
                ok = False
                break
        if not ok:
            i += 1
            continue
        risk = ksl * a14[i]
        if risk <= 0.0:
            i += 1
            continue
        e = i + 1
        if hr[e] >= 20 and hr[e] <= 22:
            i += 1
            continue
        ent = o[e]
        if direction == 1:
            sl = ent - risk
            tp = ent + ktp * a14[i] if ktp > 0 else 1e18
        else:
            sl = ent + risk
            tp = ent - ktp * a14[i] if ktp > 0 else -1e18
        j = e
        px = c[e]
        trd = ktr * a14[i]
        best = ent
        while True:
            if hr[j] >= 20 and hr[j] <= 22 and j < i1 - 1:   # cambio de día: precios no fiables
                j += 1
                continue
            if trd > 0.0:   # stop dinámico: sigue al mejor precio de las velas ya cerradas
                if direction == 1:
                    if best - trd > sl:
                        sl = best - trd
                else:
                    if best + trd < sl:
                        sl = best + trd
            if direction == 1:
                if l[j] <= sl:
                    px = o[j] if o[j] < sl else sl
                    break
                if h[j] >= tp:
                    px = o[j] if o[j] > tp else tp
                    break
            else:
                if h[j] >= sl:
                    px = o[j] if o[j] > sl else sl
                    break
                if l[j] <= tp:
                    px = o[j] if o[j] < tp else tp
                    break
            if j - e + 1 >= mb or j >= i1 - 1:
                px = c[j]
                break
            if direction == 1:
                if h[j] > best:
                    best = h[j]
            else:
                if l[j] < best:
                    best = l[j]
            j += 1
        if n_tr < cap:
            out_e[n_tr] = e
            out_x[n_tr] = j
            out_r[n_tr] = ((px - ent) * direction - cost - ent * cost_rel) / risk
        n_tr += 1
        i = j   # la vela de salida puede dar una señal nueva
    return min(n_tr, cap)


@njit(cache=True)
def stats(r, n):
    """(operaciones, R neto, factor de beneficio, máxima caída en R, % de aciertos)."""
    if n == 0:
        return 0, 0.0, 0.0, 0.0, 0.0
    gp = 0.0; gl = 0.0; eq = 0.0; pk = 0.0; dd = 0.0; w = 0
    for k in range(n):
        x = r[k]
        if x > 0:
            gp += x; w += 1
        else:
            gl -= x
        eq += x
        if eq > pk:
            pk = eq
        if pk - eq > dd:
            dd = pk - eq
    pf = gp / gl if gl > 0 else 99.0
    return n, eq, pf, dd, w / n


def shuffle_bars(t, o, h, l, c, seed, ref=None):
    """Oro barajado: mismas velas (rendimiento y forma) en orden aleatorio. Cualquier patrón desaparece,
    así que lo que el generador "encuentre" aquí es pura suerte. Sirve de vara de medir."""
    rng = np.random.default_rng(seed)
    pc = np.concatenate(([o[0]], c[:-1]))
    rr = np.log(c / pc); ro = np.log(o / pc); rh = np.log(h / c); rl = np.log(l / c)
    if ref is None:
        p = rng.permutation(len(c))
    else:   # mismo orden que el oro barajado (mantiene la relación entre oro y plata)
        rt, rrank = ref
        j = np.minimum(np.searchsorted(rt, t), len(rt) - 1)
        hit = np.where(rt[j] == t)[0]                  # velas de plata con su vela de oro
        ranks = rrank[j[hit]].astype(np.int64)
        order = np.argsort(ranks, kind="stable")
        p = hit[order]
        t = rt[ranks[order]]                           # cada vela de plata va con la hora de su pareja de oro
        c = c.copy()
    inv = np.empty(len(c), dtype=np.float64); inv[p] = np.arange(len(p))
    shuffle_bars.last_ref = (t.copy(), inv)
    rr, ro, rh, rl = rr[p], ro[p], rh[p], rl[p]
    c2 = c[0] * np.exp(np.cumsum(rr))
    pc2 = np.concatenate(([c[0]], c2[:-1]))
    o2 = pc2 * np.exp(ro)
    h2 = np.maximum(c2 * np.exp(rh), np.maximum(o2, c2)); l2 = np.minimum(c2 * np.exp(rl), np.minimum(o2, c2))
    return t, o2, h2, l2, c2


def tstat(r, n):
    """Estadístico t de la media de R: cuánto se aleja de cero en relación con su ruido."""
    if n < 3:
        return 0.0
    x = r[:n]
    sd = x.std(ddof=1)
    return float(x.mean() / sd * math.sqrt(n)) if sd > 0 else 0.0


class Engine:
    def __init__(self, cost=0.35, noise_seed=None, carpeta="oro", noise_ref=None, cost_rel=0.0):
        self.cost_rel = cost_rel
        self.t, self.o, self.h, self.l, self.c = load_bars(carpeta)
        self.noise_ref = None
        if noise_seed is not None:
            self.t, self.o, self.h, self.l, self.c = shuffle_bars(self.t, self.o, self.h, self.l, self.c, noise_seed, noise_ref)
            self.noise_ref = shuffle_bars.last_ref
        self.mat, self.names, self.a14 = build_signals(self.t, self.o, self.h, self.l, self.c)
        self.n = len(self.t)
        self.hr = ((self.t % 86400) // 3600).astype(np.int64)
        first_new = self.names.index("Cierre por encima del cierre de ayer")
        self.niveles = np.arange(first_new, len(self.names))   # niveles de sesión, de ayer, semana y horas
        self.cost = cost
        cap = self.n // 2 + 10
        self.e = np.zeros(cap, np.int64); self.x = np.zeros(cap, np.int64); self.r = np.zeros(cap, np.float64)

    def idx_of(self, date_str):
        ts = int(datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=UTC).timestamp())
        return int(np.searchsorted(self.t, ts))

    def run(self, g, i0, i1, cost=None, copy=False):
        """cost: multiplicador del coste (None = 1)."""
        mult = 1.0 if cost is None else cost
        conds = np.asarray(g["c"], dtype=np.int64)
        m = simulate(self.mat, conds, int(g["dir"]), self.o, self.h, self.l, self.c, self.a14,
                     SL_OPTS[g["sl"]], TP_OPTS[g["tp"]], MB_OPTS[g["mb"]],
                     self.cost * mult, self.cost_rel * mult, i0, i1, self.e, self.x, self.r,
                     TR_OPTS[g.get("tr", 0)], self.hr)
        if copy:
            return self.e[:m].copy(), self.x[:m].copy(), self.r[:m].copy()
        return m

    def stats(self, g, i0, i1, cost=None):
        m = self.run(g, i0, i1, cost)
        return stats(self.r, m)

    def describe(self, g):
        lado = "Compra" if g["dir"] == 1 else "Venta"
        conds = " y ".join((n[0].lower() + n[1:]) if n[1:2].islower() else n for n in (self.names[k] for k in g["c"]))
        tp = TP_OPTS[g["tp"]]
        sal = f"stop a {fmt(SL_OPTS[g['sl']])} ATR, " + (f"objetivo a {fmt(tp)} ATR, " if tp > 0 else "sin objetivo, ") \
            + (f"stop dinámico a {fmt(TR_OPTS[g['tr']])} ATR del mejor precio, " if g.get("tr", 0) else "") \
            + f"cierre tras {MB_OPTS[g['mb']]} velas como máximo"
        return {"entrada": f"{lado} en la apertura de la vela siguiente cuando al cierre: {conds}.",
                "salida": sal[0].upper() + sal[1:] + ".",
                "condiciones": [self.names[k] for k in g["c"]]}


def fmt(x):
    return (f"{x:.1f}".rstrip("0").rstrip(".")).replace(".", ",")


def key(g):
    k = f"{g['dir']}|{'-'.join(map(str, sorted(g['c'])))}|{g['sl']}|{g['tp']}|{g['mb']}"
    return k + (f"|t{g['tr']}" if g.get("tr", 0) else "")


def load_json(p, default):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


# ---------------------------------------------------------------- cortes y pruebas
def default_config():
    return {
        "simbolo": "XAUUSD", "marco": "H1",
        "objetivo_pool": 500, "max_horas": 1000, "intentos_por_vuelta": 10_000_000,
        "coste_usd_onza": 0.35,
        "fuera_de_muestra_anos": 4, "reserva_meses": 12,
        "construir": {"min_ops": 100, "min_pf": 1.25, "min_esperanza_r": 0.08, "min_ret_dd": 4.0, "min_t": 3.0},
        "pruebas": {
            "fuera_de_muestra": {"min_ops": 30, "min_pf": 1.20, "min_t": 2.0},
            "costes_x2": {"min_pf": 1.10},
            "vecinos": {"min_fraccion": 0.66, "min_pf": 1.05},
            "anos": {"min_fraccion": 0.6, "min_ops_ano": 5},
            "monte_carlo": {"simulaciones": 300, "percentil": 5},
            "sin_tendencia": {"min_pf": 1.15},
            "plata": {"min_pf": 1.10, "min_ops": 60},
        },
        "coste_plata_usd_onza": 0.03,
        "genetico": {"fraccion": 0.5},
    }


def load_config():
    cfg = default_config()
    user = load_json(DATA / "config.json", {})
    for k, v in user.items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            for k2, v2 in v.items():
                if isinstance(v2, dict) and isinstance(cfg[k].get(k2), dict):
                    cfg[k][k2].update(v2)
                else:
                    cfg[k][k2] = v2
        else:
            cfg[k] = v
    return cfg


def default_cuts(eng, cfg):
    """Fechas fijas: reserva = últimos N meses (no la mira ninguna prueba), fuera de muestra = los años previos."""
    last = datetime.fromtimestamp(int(eng.t[-1]), UTC)
    # reserva: desde el primer día del mes de hace N meses
    y, m = last.year, last.month - cfg["reserva_meses"] + 1
    while m <= 0:
        y, m = y - 1, m + 12
    ho = datetime(y, m, 1, tzinfo=UTC)
    oos = datetime(ho.year - cfg["fuera_de_muestra_anos"], ho.month, 1, tzinfo=UTC)
    first = datetime.fromtimestamp(int(eng.t[210]), UTC)
    return {"muestra": first.strftime("%Y-%m-%d"), "fuera_de_muestra": oos.strftime("%Y-%m-%d"),
            "reserva": ho.strftime("%Y-%m-%d")}


class Cuts:
    def __init__(self, eng, cuts):
        self.dates = cuts
        self.is0 = max(210, eng.idx_of(cuts["muestra"]))
        self.oos0 = eng.idx_of(cuts["fuera_de_muestra"])
        self.ho0 = eng.idx_of(cuts["reserva"])
        self.n = eng.n


def neighbours(g):
    out = []
    for f, opts in (("sl", SL_OPTS), ("tp", TP_OPTS), ("mb", MB_OPTS)) + ((("tr", TR_OPTS),) if g.get("tr", 0) else ()):
        for d in (-1, 1):
            v = g[f] + d
            if f == "tp" and (TP_OPTS[g["tp"]] == 0 or (0 <= v < len(opts) and TP_OPTS[v] == 0)):
                continue
            if 0 <= v < len(opts):
                out.append({**g, f: v})
    return out


def run_tests(eng, g, cut, cfg, rng=None, stop_early=True, eng2=None):
    """Pasa las pruebas en orden de coste. Devuelve (aprobada, nombre de la primera fallida, detalle)."""
    P = cfg["pruebas"]
    det = {}
    # 1. fuera de muestra
    n, net, pf, dd, wr = eng.stats(g, cut.oos0, cut.ho0)
    tv = tstat(eng.r, n)
    det["fuera_de_muestra"] = {"ops": int(n), "r": round(net, 2), "pf": round(pf, 2), "dd": round(dd, 2), "t": round(tv, 2)}
    ok = n >= P["fuera_de_muestra"]["min_ops"] and pf >= P["fuera_de_muestra"]["min_pf"] and net > 0 \
        and tv >= P["fuera_de_muestra"].get("min_t", 0)
    det["fuera_de_muestra"]["ok"] = bool(ok)
    if not ok and stop_early:
        return False, "fuera_de_muestra", det
    # 2. costes al doble (muestra + fuera de muestra)
    n, net, pf, dd, wr = eng.stats(g, cut.is0, cut.ho0, cost=2.0)
    ok = pf >= P["costes_x2"]["min_pf"]
    det["costes_x2"] = {"pf": round(pf, 2), "r": round(net, 2), "ok": bool(ok)}
    if not ok and stop_early:
        return False, "costes_x2", det
    # 3. parámetros vecinos
    nb = neighbours(g)
    good = sum(1 for v in nb if eng.stats(v, cut.is0, cut.ho0)[2] >= P["vecinos"]["min_pf"])
    frac = good / len(nb) if nb else 1.0
    ok = frac >= P["vecinos"]["min_fraccion"]
    det["vecinos"] = {"buenos": good, "total": len(nb), "ok": bool(ok)}
    if not ok and stop_early:
        return False, "vecinos", det
    # 4. estabilidad por años y 5. Monte Carlo (con las operaciones de muestra + fuera de muestra)
    e, x, r = eng.run(g, cut.is0, cut.ho0, copy=True)
    yrs = (eng.t[e] // 86400 * 86400).astype("datetime64[s]").astype("datetime64[Y]").astype(int) + 1970
    tot = pos = 0
    by_year = {}
    for yv in np.unique(yrs):
        rr = r[yrs == yv]
        by_year[int(yv)] = round(float(rr.sum()), 2)
        if len(rr) >= P["anos"]["min_ops_ano"]:
            tot += 1
            pos += rr.sum() > 0
    frac = pos / tot if tot else 0.0
    ok = frac >= P["anos"]["min_fraccion"]
    det["anos"] = {"positivos": int(pos), "total": int(tot), "por_ano": by_year, "ok": bool(ok)}
    if not ok and stop_early:
        return False, "anos", det
    # 4 bis. frente a comprar y mantener: a cada operación se le quita lo que subió o bajó el mercado de media
    # en los ~3 meses de alrededor (tendencia local, no la media de 14 años), por el tiempo que estuvo abierta.
    # Así una regla que solo «compra oro mientras el oro sube» no aprueba.
    if len(r):
        mu = local_drift(eng)[e]
        risk = SL_OPTS[g["sl"]] * eng.a14[e - 1]
        hold = (x - e + 1).astype(np.float64)
        drift = eng.o[e] * (np.exp(mu * hold) - 1.0) * g["dir"]
        ra = r - drift / np.where(risk > 0, risk, np.inf)
        gl = -ra[ra < 0].sum()
        pfa = ra[ra > 0].sum() / gl if gl > 0 else 99.0
        ok = ra.sum() > 0 and pfa >= P["sin_tendencia"]["min_pf"]
        det["sin_tendencia"] = {"r": round(float(ra.sum()), 2), "pf": round(float(min(pfa, 99)), 2),
                                "quitado": round(float(r.sum() - ra.sum()), 2), "ok": bool(ok)}
        if not ok and stop_early:
            return False, "sin_tendencia", det
    rng = rng or np.random.default_rng(12345)
    sims = P["monte_carlo"]["simulaciones"]
    idx = rng.integers(0, len(r), size=(sims, len(r)))
    samp = r[idx]
    nets = samp.sum(axis=1)
    eq = np.cumsum(samp, axis=1)
    dds = (np.maximum.accumulate(np.maximum(eq, 0), axis=1) - eq).max(axis=1)
    p_net = float(np.percentile(nets, P["monte_carlo"]["percentil"]))
    p_dd = float(np.percentile(dds, 100 - P["monte_carlo"]["percentil"]))
    ok = p_net > 0
    det["monte_carlo"] = {"r_peor": round(p_net, 2), "dd_peor": round(p_dd, 2), "ok": bool(ok)}
    if not ok and stop_early:
        return False, "monte_carlo", det
    # 6. la misma regla, sin tocar, en la plata (muestra + fuera de muestra)
    if eng2 is not None:
        i0, i1 = max(210, eng2.idx_of(cut.dates["muestra"])), eng2.idx_of(cut.dates["reserva"])
        # sin costes: aquí se comprueba que el patrón exista en la pareja; los costes ya se exigen en el activo principal
        n, net, pf, dd, wr = eng2.stats(g, i0, i1, cost=0.0)
        ok = n >= P["plata"]["min_ops"] and pf >= P["plata"]["min_pf"] and net > 0
        det["plata"] = {"ops": int(n), "r": round(net, 2), "pf": round(min(pf, 99), 2), "dd": round(dd, 2), "ok": bool(ok)}
        if not ok and stop_early:
            return False, "plata", det
    return all(v["ok"] for v in det.values()), None, det


def local_drift(eng, w=1500):
    """Deriva logarítmica media por vela en una ventana centrada de ±w velas (~3 meses en H1)."""
    d = getattr(eng, "_drift", None)
    if d is None or len(d) != eng.n:
        lc = np.log(eng.c)
        i = np.arange(eng.n)
        a, b = np.maximum(i - w, 0), np.minimum(i + w, eng.n - 1)
        d = (lc[b] - lc[a]) / np.maximum(b - a, 1)
        eng._drift = d
    return d


TEST_ORDER = ["fuera_de_muestra", "costes_x2", "vecinos", "anos", "sin_tendencia", "monte_carlo", "plata"]


def plata_engine(cfg, noise_seed=None, noise_ref=None):
    """(Compatibilidad) motor de la plata si hay histórico suficiente; si no, None."""
    meta = load_json(DATA / "plata" / "meta.json", {})
    if not meta or meta.get("desde", "9999") > "2016-01-01":
        return None
    try:
        return Engine(cost=cfg.get("coste_plata_usd_onza", 0.03), noise_seed=noise_seed, carpeta="plata", noise_ref=noise_ref)
    except Exception:
        return None


# ---------------------------------------------------------------- varios activos
def activos():
    a = load_json(DATA / "activos.json", {})
    return {k: v for k, v in a.items() if isinstance(v, dict)}


def res_dir(activo):
    """Dónde se guardan estado, pool y portfolio de un activo (el oro, en la raíz por compatibilidad)."""
    d = DATA if activo == "oro" else DATA / "res" / activo
    d.mkdir(parents=True, exist_ok=True)
    return d


def datos_listos(activo, min_anos=7):
    meta = load_json(DATA / activo / "meta.json", {})
    if not meta.get("velas") or not meta.get("desde") or not meta.get("hasta"):
        return False
    d0 = datetime.strptime(meta["desde"][:10], "%Y-%m-%d")
    d1 = datetime.strptime(meta["hasta"][:10], "%Y-%m-%d")
    reciente = (datetime.now(UTC).replace(tzinfo=None) - d1).days <= 5
    return reciente and (d1 - d0).days >= min_anos * 365


def engine_for(activo, noise_seed=None, noise_ref=None):
    a = activos().get(activo, {})
    return Engine(cost=a.get("coste_abs", 0.0), cost_rel=a.get("coste_rel", 0.0), noise_seed=noise_seed,
                  carpeta=activo, noise_ref=noise_ref)


def confirm_engine(activo, noise_seed=None, noise_ref=None):
    """Motor del activo pareja (para la prueba de confirmación) si tiene histórico desde antes de 2016."""
    par = activos().get(activo, {}).get("confirma")
    if not par:
        return None, None
    meta = load_json(DATA / par / "meta.json", {})
    if not meta.get("velas") or meta.get("desde", "9999") > "2016-01-01":
        return None, par
    try:
        return engine_for(par, noise_seed, noise_ref), par
    except Exception:
        return None, par
