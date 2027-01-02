"""
Atalaya · Investigador · biblioteca de indicadores y bloques.

Todo es causal: el valor de una vela solo usa esa vela y las anteriores (probar.py lo comprueba).
Cada bloque devuelve (compra, venta): dos series de sí/no, simétricas.
  DISPAROS: el momento de entrar.   FILTROS: el contexto que tiene que acompañar.
Para añadir un indicador: su función aquí y su bloque en DISPAROS o FILTROS.
"""
from __future__ import annotations

import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "generador"))
import motor as M  # noqa: E402
from motor import njit, sma, rsi, atr  # noqa: E402
from numpy.lib.stride_tricks import sliding_window_view as _sw  # noqa: E402


# ------------------------------------------------------------ utilidades
def prev(x, k=1):
    return np.concatenate((np.full(k, np.nan), x[:-k].astype(float)))


def hh(x, n):
    out = np.full(len(x), np.nan); out[n - 1:] = _sw(x, n).max(axis=1); return out


def ll(x, n):
    out = np.full(len(x), np.nan); out[n - 1:] = _sw(x, n).min(axis=1); return out


def std(x, n):
    out = np.full(len(x), np.nan); out[n - 1:] = _sw(x, n).std(axis=1); return out


def sma0(x, n):
    return sma(np.nan_to_num(np.asarray(x, float)), n)


@njit(cache=True)
def ema(x, n):
    k = 2.0 / (n + 1); out = np.empty(len(x)); out[0] = x[0]
    for i in range(1, len(x)):
        out[i] = out[i - 1] + k * (x[i] - out[i - 1])
    return out


@njit(cache=True)
def wilder(x, n):
    out = np.empty(len(x)); out[0] = x[0]
    for i in range(1, len(x)):
        out[i] = (out[i - 1] * (n - 1) + x[i]) / n
    return out


def cruza(a, b):
    """(cruza al alza, cruza a la baja)"""
    a = np.asarray(a, float); b = np.broadcast_to(np.asarray(b, float), a.shape)
    pa, pb = prev(a), prev(b)
    return (a > b) & (pa <= pb), (a < b) & (pa >= pb)


def lado(a, b):
    return np.asarray(a > b), np.asarray(a < b)


def gira(d):
    p = prev(d)
    return (d > 0) & (p < 0), (d < 0) & (p > 0)


# ------------------------------------------------------------ indicadores
@njit(cache=True)
def sar(h, l, paso=0.02, tope=0.2):
    """SAR parabólico: dirección +1 o -1."""
    n = len(h); d = np.ones(n); s = l[0]; ep = h[0]; af = paso; up = True
    for i in range(1, n):
        s = s + af * (ep - s)
        if up:
            s = min(s, l[i - 1], l[i - 2] if i > 1 else l[i - 1])
            if l[i] < s:
                up = False; s = ep; ep = l[i]; af = paso
            elif h[i] > ep:
                ep = h[i]; af = min(af + paso, tope)
        else:
            s = max(s, h[i - 1], h[i - 2] if i > 1 else h[i - 1])
            if h[i] > s:
                up = True; s = ep; ep = h[i]; af = paso
            elif l[i] < ep:
                ep = l[i]; af = min(af + paso, tope)
        d[i] = 1.0 if up else -1.0
    return d


@njit(cache=True)
def _supertrend(h, l, c, a, m):
    n = len(c); d = np.ones(n); fu = (h[0] + l[0]) / 2 + m * a[0]; fl = (h[0] + l[0]) / 2 - m * a[0]
    for i in range(1, n):
        mid = (h[i] + l[i]) / 2; u = mid + m * a[i]; b = mid - m * a[i]
        nu = u if (u < fu or c[i - 1] > fu) else fu
        nl = b if (b > fl or c[i - 1] < fl) else fl
        d[i] = (1.0 if c[i] >= nl else -1.0) if d[i - 1] > 0 else (-1.0 if c[i] <= nu else 1.0)
        fu, fl = nu, nl
    return d


def supertrend(h, l, c, n=10, m=3.0):
    return _supertrend(h, l, c, atr(h, l, c, n), m)


def adx(h, l, c, n=14):
    up = np.diff(h, prepend=h[0]); dn = -np.diff(l, prepend=l[0])
    pdm = np.where((up > dn) & (up > 0), up, 0.0); mdm = np.where((dn > up) & (dn > 0), dn, 0.0)
    a = np.maximum(atr(h, l, c, n), 1e-12)
    p, m = 100 * wilder(pdm, n) / a, 100 * wilder(mdm, n) / a
    return wilder(100 * np.abs(p - m) / np.maximum(p + m, 1e-12), n), p, m


def cci(h, l, c, n=20):
    tp = (h + l + c) / 3; m = sma(tp, n); md = np.full(len(c), np.nan)
    w = _sw(tp, n); md[n - 1:] = np.abs(w - w.mean(axis=1)[:, None]).mean(axis=1)
    return (tp - m) / (0.015 * np.maximum(md, 1e-12))


def williams(h, l, c, n=14):
    a, b = hh(h, n), ll(l, n); return -100 * (a - c) / np.maximum(a - b, 1e-12)


def estocastico(h, l, c, n=14, k=3, d=3):
    a, b = hh(h, n), ll(l, n); f = 100 * (c - b) / np.maximum(a - b, 1e-12)
    kk = sma0(f, k); return kk, sma0(kk, d)


def stoch_rsi(c, n=14):
    r = rsi(c, n); a, b = hh(r, n), ll(r, n); return sma0(100 * (r - b) / np.maximum(a - b, 1e-12), 3)


def aroon(h, l, n=25):
    u = np.full(len(h), np.nan); d = u.copy()
    u[n:] = 100 * _sw(h, n + 1).argmax(axis=1) / n; d[n:] = 100 * _sw(l, n + 1).argmin(axis=1) / n
    return u, d


def ichimoku(h, l, a=9, b=26, c_=52):
    t = (hh(h, a) + ll(l, a)) / 2; k = (hh(h, b) + ll(l, b)) / 2
    sa = prev((t + k) / 2, b); sb = prev((hh(h, c_) + ll(l, c_)) / 2, b)   # nube dibujada hoy, calculada hace 26 velas
    return t, k, np.fmax(sa, sb), np.fmin(sa, sb)


def wma(x, n):
    w = np.arange(1, n + 1); out = np.full(len(x), np.nan)
    out[n - 1:] = _sw(np.nan_to_num(x), n) @ w / w.sum(); return out


def hull(c, n=55):
    return wma(2 * wma(c, n // 2) - wma(c, n), int(n ** .5))


def eficiencia(c, n=20):
    s = sma(np.abs(np.diff(c, prepend=c[0])), n) * n
    return np.abs(c - prev(c, n)) / np.maximum(s, 1e-12)


@njit(cache=True)
def _kama(c, sc):
    out = np.empty(len(c)); out[0] = c[0]
    for i in range(1, len(c)):
        out[i] = out[i - 1] + sc[i] * (c[i] - out[i - 1])
    return out


def kama(c, n=10):
    return _kama(c, (np.nan_to_num(eficiencia(c, n)) * (2 / 3 - 2 / 31) + 2 / 31) ** 2)


def trix(c, n=15):
    e = ema(ema(ema(c, n), n), n); return e / prev(e) - 1


def vortex(h, l, c, n=14):
    tr = np.maximum(h - l, np.maximum(np.abs(h - np.r_[c[0], c[:-1]]), np.abs(l - np.r_[c[0], c[:-1]])))
    s = np.maximum(sma(tr, n), 1e-12)
    return sma(np.abs(h - np.r_[l[0], l[:-1]]), n) / s, sma(np.abs(l - np.r_[h[0], h[:-1]]), n) / s


def choppiness(h, l, c, n=14):
    tr = np.maximum(h - l, np.maximum(np.abs(h - np.r_[c[0], c[:-1]]), np.abs(l - np.r_[c[0], c[:-1]])))
    return 100 * np.log10(np.maximum(sma(tr, n) * n, 1e-12) / np.maximum(hh(h, n) - ll(l, n), 1e-12)) / np.log10(n)


@njit(cache=True)
def heikin(o, h, l, c):
    n = len(c); hc = (o + h + l + c) / 4; ho = np.empty(n); ho[0] = o[0]
    for i in range(1, n):
        ho[i] = (ho[i - 1] + hc[i - 1]) / 2
    return np.sign(hc - ho)


def awesome(h, l):
    m = (h + l) / 2; return sma(m, 5) - sma(m, 34)


def zscore(c, n=50):
    return (c - sma(c, n)) / np.maximum(std(c, n), 1e-12)


def macd(c, a=12, b=26, s=9):
    m = ema(c, a) - ema(c, b); return m, ema(m, s)


# ------------------------------------------------------------ bloques
class Velas:
    def __init__(self, t, o, h, l, c):
        self.t, self.o, self.h, self.l, self.c = t, o, h, l, c
        self.a = atr(h, l, c, 14); self.n = len(c)


def _boll(v, n=20, k=2.0):
    m, s = sma(v.c, n), std(v.c, n); return m, m + k * s, m - k * s


def _kelt(v, n=20, k=1.5):
    m = ema(v.c, n); return m, m + k * v.a, m - k * v.a


def _squeeze(v):
    _, bu, bl = _boll(v); _, ku, kl = _kelt(v)
    dentro = (bu < ku) & (bl > kl); sale = ~dentro & (prev(dentro) == 1)
    mom = v.c - (hh(v.h, 20) + ll(v.l, 20)) / 2
    return sale & (mom > 0), sale & (mom < 0)


def _inv(p):
    return p[1], p[0]


def _extremo(x, bajo, alto):
    """Vuelta desde el extremo: compra al salir de sobreventa, venta al salir de sobrecompra."""
    return cruza(x, bajo)[0], cruza(x, alto)[1]


DISPAROS = {
    "sar": ("SAR parabólico cambia de lado", lambda v: gira(sar(v.h, v.l))),
    "sar_lento": ("SAR parabólico lento (0,01 y 0,1) cambia de lado", lambda v: gira(sar(v.h, v.l, 0.01, 0.1))),
    "supertrend": ("Supertrend (10, 3) cambia de lado", lambda v: gira(supertrend(v.h, v.l, v.c))),
    "supertrend_corto": ("Supertrend (7, 2) cambia de lado", lambda v: gira(supertrend(v.h, v.l, v.c, 7, 2.0))),
    "boll_ruptura": ("Rompe la banda de Bollinger (20, 2)", lambda v: (cruza(v.c, _boll(v)[1])[0], cruza(v.c, _boll(v)[2])[1])),
    "boll_vuelta": ("Vuelve dentro de la banda de Bollinger (20, 2)", lambda v: (cruza(v.c, _boll(v)[2])[0], cruza(v.c, _boll(v)[1])[1])),
    "kelt_ruptura": ("Rompe el canal de Keltner (20, 1,5)", lambda v: (cruza(v.c, _kelt(v)[1])[0], cruza(v.c, _kelt(v)[2])[1])),
    "squeeze": ("Fin de la compresión Bollinger dentro de Keltner", _squeeze),
    "donchian20": ("Ruptura del canal Donchian de 20 velas", lambda v: (cruza(v.c, prev(hh(v.h, 20)))[0], cruza(v.c, prev(ll(v.l, 20)))[1])),
    "donchian55": ("Ruptura del canal Donchian de 55 velas", lambda v: (cruza(v.c, prev(hh(v.h, 55)))[0], cruza(v.c, prev(ll(v.l, 55)))[1])),
    "ichi_tk": ("Ichimoku: Tenkan cruza Kijun", lambda v: cruza(*ichimoku(v.h, v.l)[:2])),
    "ichi_nube": ("Ichimoku: el precio sale de la nube", lambda v: (cruza(v.c, ichimoku(v.h, v.l)[2])[0], cruza(v.c, ichimoku(v.h, v.l)[3])[1])),
    "di": ("DI+ cruza DI-", lambda v: cruza(*adx(v.h, v.l, v.c)[1:])),
    "vortex": ("Vortex (14) cruza", lambda v: cruza(*vortex(v.h, v.l, v.c))),
    "aroon": ("Aroon (25) cruza", lambda v: cruza(*aroon(v.h, v.l))),
    "macd": ("MACD cruza su señal", lambda v: cruza(*macd(v.c))),
    "macd_cero": ("MACD cruza cero", lambda v: cruza(macd(v.c)[0], 0)),
    "trix": ("TRIX (15) cruza cero", lambda v: cruza(trix(v.c), 0)),
    "awesome": ("Awesome Oscillator cruza cero", lambda v: cruza(awesome(v.h, v.l), 0)),
    "hull": ("Media de Hull (55) gira", lambda v: gira(np.sign(hull(v.c) - prev(hull(v.c))))),
    "kama": ("Precio cruza la media adaptativa KAMA (10)", lambda v: cruza(v.c, kama(v.c))),
    "ema_20_50": ("Exponencial 20 cruza la 50", lambda v: cruza(ema(v.c, 20), ema(v.c, 50))),
    "heikin": ("Heikin Ashi cambia de color", lambda v: gira(heikin(v.o, v.h, v.l, v.c))),
    "cci_ruptura": ("CCI (20) supera 100 o pierde -100", lambda v: (cruza(cci(v.h, v.l, v.c), 100)[0], cruza(cci(v.h, v.l, v.c), -100)[1])),
    "cci_vuelta": ("CCI (20) vuelve del extremo", lambda v: _extremo(cci(v.h, v.l, v.c), -100, 100)),
    "williams": ("Williams %R (14) vuelve del extremo", lambda v: _extremo(williams(v.h, v.l, v.c), -80, -20)),
    "estocastico": ("Estocástico (14, 3) vuelve del extremo", lambda v: _extremo(estocastico(v.h, v.l, v.c)[0], 20, 80)),
    "stoch_rsi": ("RSI estocástico vuelve del extremo", lambda v: _extremo(stoch_rsi(v.c), 20, 80)),
    "rsi14": ("RSI (14) vuelve de 30 o 70", lambda v: _extremo(rsi(v.c, 14), 30, 70)),
    "rsi2": ("RSI (2) bajo 10 o sobre 90", lambda v: (cruza(rsi(v.c, 2), 10)[1], cruza(rsi(v.c, 2), 90)[0])),
    "z_vuelta": ("Distancia a la media de 50 vuelve de 2 desviaciones", lambda v: _extremo(zscore(v.c), -2, 2)),
    "roc": ("Momento de 20 velas cambia de signo", lambda v: cruza(v.c, prev(v.c, 20))),
}

FILTROS = {
    "ninguno": ("Sin filtro", lambda v: (np.ones(v.n, bool), np.ones(v.n, bool))),
    "ema200": ("A favor de la exponencial de 200", lambda v: lado(v.c, ema(v.c, 200))),
    "contra_ema200": ("En contra de la exponencial de 200", lambda v: _inv(lado(v.c, ema(v.c, 200)))),
    "ema_50_200": ("Exponencial 50 a favor respecto a la 200", lambda v: lado(ema(v.c, 50), ema(v.c, 200))),
    "momento120": ("Momento de 120 velas a favor", lambda v: lado(v.c, prev(v.c, 120))),
    "supertrend": ("Supertrend (10, 3) a favor", lambda v: lado(supertrend(v.h, v.l, v.c), 0)),
    "sar": ("SAR parabólico a favor", lambda v: lado(sar(v.h, v.l), 0)),
    "nube": ("Ichimoku: precio fuera de la nube, a favor", lambda v: (v.c > ichimoku(v.h, v.l)[2], v.c < ichimoku(v.h, v.l)[3])),
    "macd_cero": ("MACD del lado de la operación", lambda v: lado(macd(v.c)[0], 0)),
    "adx_alto": ("ADX (14) sobre 25: hay tendencia", lambda v: (adx(v.h, v.l, v.c)[0] > 25,) * 2),
    "adx_bajo": ("ADX (14) bajo 20: mercado lateral", lambda v: (adx(v.h, v.l, v.c)[0] < 20,) * 2),
    "chop_bajo": ("Choppiness bajo 45: movimiento limpio", lambda v: (choppiness(v.h, v.l, v.c) < 45,) * 2),
    "chop_alto": ("Choppiness sobre 55: mercado revuelto", lambda v: (choppiness(v.h, v.l, v.c) > 55,) * 2),
    "eficiencia": ("Eficiencia de Kaufman (20) sobre 0,35", lambda v: (eficiencia(v.c) > .35,) * 2),
    "vol_alta": ("Volatilidad sobre su media", lambda v: (v.a > 1.1 * sma(v.a, 100),) * 2),
    "vol_baja": ("Volatilidad bajo su media", lambda v: (v.a < .9 * sma(v.a, 100),) * 2),
}

# salidas: (stop, objetivo, velas máximas, stop dinámico) como índices de motor.py
SALIDAS = {
    "corta": (2, 2, 1, 0), "media": (2, 3, 2, 0), "larga": (2, 5, 3, 0),
    "dinamica": (2, 6, 4, 4), "dinamica_ancha": (4, 6, 4, 4), "tiempo": (4, 6, 2, 0),
}


def salida_txt(k):
    s, t, m, r = SALIDAS[k]
    return (f"stop {M.fmt(M.SL_OPTS[s])} ATR, " + (f"objetivo {M.fmt(M.TP_OPTS[t])} ATR" if M.TP_OPTS[t] else "sin objetivo")
            + f", máx. {M.MB_OPTS[m]} velas" + (f", stop dinámico {M.fmt(M.TR_OPTS[r])} ATR" if r else ""))


# ------------------------------------------------------------ más familias y periodos
def demarker(h, l, n=14):
    u = sma(np.maximum(np.diff(h, prepend=h[0]), 0), n); d = sma(np.maximum(-np.diff(l, prepend=l[0]), 0), n)
    return 100 * u / np.maximum(u + d, 1e-12)


def regresion(c, n=50):
    """Recta de regresión de n velas: (valor final, pendiente)."""
    x = np.arange(n) - (n - 1) / 2; y = _sw(c, n); b = y @ x / (x @ x)
    v, p = np.full(len(c), np.nan), np.full(len(c), np.nan)
    p[n - 1:] = b; v[n - 1:] = y.mean(axis=1) + b * (n - 1) / 2
    return v, p


@njit(cache=True)
def _fisher(x):
    f = np.zeros(len(x)); v = 0.0
    for i in range(1, len(x)):
        v = max(min(.66 * x[i] + .67 * v, .999), -.999); f[i] = .5 * np.log((1 + v) / (1 - v)) + .5 * f[i - 1]
    return f


def fisher(h, l, n=10):
    m = (h + l) / 2; a, b = hh(m, n), ll(m, n)
    return _fisher(np.nan_to_num((m - b) / np.maximum(a - b, 1e-12) - .5))


def schaff(c, n=10):
    m = ema(c, 23) - ema(c, 50)
    for _ in range(2):
        a, b = hh(m, n), ll(m, n); m = ema(np.nan_to_num(100 * (m - b) / np.maximum(a - b, 1e-12)), 3)
    return m


def coppock(c):
    return wma(np.nan_to_num(c / prev(c, 14) - 1 + c / prev(c, 11) - 1), 10)


def dema(c, n):
    e = ema(c, n); return 2 * e - ema(e, n)


def tema(c, n):
    a = ema(c, n); b = ema(a, n); return 3 * a - 3 * b + ema(b, n)


def fractal(v):
    """Ruptura del último fractal de Williams ya confirmado (dos velas después)."""
    h, l = v.h, v.l; n = v.n; fh, fl = np.full(n, np.nan), np.full(n, np.nan)
    eh = (h[2:-2] > h[:-4]) & (h[2:-2] > h[1:-3]) & (h[2:-2] > h[3:-1]) & (h[2:-2] > h[4:])
    el = (l[2:-2] < l[:-4]) & (l[2:-2] < l[1:-3]) & (l[2:-2] < l[3:-1]) & (l[2:-2] < l[4:])
    for x, e, p in ((fh, eh, h), (fl, el, l)):
        ult = np.maximum.accumulate(np.where(np.r_[np.zeros(4, bool), e], np.arange(n), 0)); ok = ult > 0
        x[ok] = p[ult[ok] - 2]
    return cruza(v.c, prev(fh))[0], cruza(v.c, prev(fl))[1]


def _ayer(v):
    d = v.t // 86400; _, f = np.unique(d, return_index=True); p = np.searchsorted(d[f], d); q = np.maximum(p - 1, 0)
    H, L = np.maximum.reduceat(v.h, f)[q], np.minimum.reduceat(v.l, f)[q]; C = v.c[np.r_[f[1:] - 1, v.n - 1]][q]
    return tuple(np.where(p > 0, x, np.nan) for x in (H, L, C))


def _pivote(v):
    H, L, C = _ayer(v); p = (H + L + C) / 3; return p, 2 * p - L, 2 * p - H


def _envolvente(v):
    po, pc = prev(v.o), prev(v.c)
    return (v.c > v.o) & (pc < po) & (v.c >= po) & (v.o <= pc), (v.c < v.o) & (pc > po) & (v.c <= po) & (v.o >= pc)


def _mecha(v):
    r = np.maximum(v.h - v.l, 1e-12); g = r > .8 * v.a
    return g & ((np.minimum(v.o, v.c) - v.l) > .6 * r), g & ((v.h - np.maximum(v.o, v.c)) > .6 * r)


def _nr7(v):
    r = v.h - v.l; e = prev(r) <= prev(ll(r, 7)); return e & (v.c > prev(v.h)), e & (v.c < prev(v.l))


def _canal_reg(v, n=50):
    m, _ = regresion(v.c, n); s = std(v.c - np.nan_to_num(sma(v.c, n)), n); return m + 2 * s, m - 2 * s


def _num(x):
    return str(x).replace(".", ",")


D = DISPAROS
for n in (10, 100, 200):
    D[f"donchian{n}"] = (f"Ruptura del canal Donchian de {n} velas", lambda v, n=n: (cruza(v.c, prev(hh(v.h, n)))[0], cruza(v.c, prev(ll(v.l, n)))[1]))
for n, k in ((10, 1.5), (20, 2.5), (50, 2.0), (100, 2.0)):
    D[f"boll_ruptura_{n}_{k}"] = (f"Rompe la banda de Bollinger ({n}; {_num(k)})", lambda v, n=n, k=k: (cruza(v.c, _boll(v, n, k)[1])[0], cruza(v.c, _boll(v, n, k)[2])[1]))
    D[f"boll_vuelta_{n}_{k}"] = (f"Vuelve dentro de la banda de Bollinger ({n}; {_num(k)})", lambda v, n=n, k=k: (cruza(v.c, _boll(v, n, k)[2])[0], cruza(v.c, _boll(v, n, k)[1])[1]))
for n, k in ((20, 2.5), (50, 2.0)):
    D[f"kelt_ruptura_{n}_{k}"] = (f"Rompe el canal de Keltner ({n}; {_num(k)})", lambda v, n=n, k=k: (cruza(v.c, _kelt(v, n, k)[1])[0], cruza(v.c, _kelt(v, n, k)[2])[1]))
    D[f"kelt_vuelta_{n}_{k}"] = (f"Vuelve dentro del canal de Keltner ({n}; {_num(k)})", lambda v, n=n, k=k: (cruza(v.c, _kelt(v, n, k)[2])[0], cruza(v.c, _kelt(v, n, k)[1])[1]))
for n, b in ((3, 15), (7, 25), (21, 35)):
    D[f"rsi{n}"] = (f"RSI ({n}) vuelve de {b} o {100 - b}", lambda v, n=n, b=b: _extremo(rsi(v.c, n), b, 100 - b))
for n in (7, 14, 21):
    D[f"rsi{n}_50"] = (f"RSI ({n}) cruza 50", lambda v, n=n: cruza(rsi(v.c, n), 50))
for n in (14, 50):
    D[f"cci{n}_cero"] = (f"CCI ({n}) cruza cero", lambda v, n=n: cruza(cci(v.h, v.l, v.c, n), 0))
for n, m in ((14, 3.0), (20, 4.0)):
    D[f"supertrend_{n}"] = (f"Supertrend ({n}, {m:.0f}) cambia de lado", lambda v, n=n, m=m: gira(supertrend(v.h, v.l, v.c, n, m)))
for a, b in ((9, 21), (10, 30), (50, 200)):
    D[f"ema_{a}_{b}"] = (f"Exponencial {a} cruza la {b}", lambda v, a=a, b=b: cruza(ema(v.c, a), ema(v.c, b)))
    D[f"sma_{a}_{b}"] = (f"Media simple {a} cruza la {b}", lambda v, a=a, b=b: cruza(sma(v.c, a), sma(v.c, b)))
for n in (20, 50, 200):
    D[f"precio_ema{n}"] = (f"Precio cruza la exponencial de {n}", lambda v, n=n: cruza(v.c, ema(v.c, n)))
for n in (10, 60, 120):
    D[f"roc{n}"] = (f"Momento de {n} velas cambia de signo", lambda v, n=n: cruza(v.c, prev(v.c, n)))
for n in (21, 100):
    D[f"hull{n}"] = (f"Media de Hull ({n}) gira", lambda v, n=n: gira(np.sign(hull(v.c, n) - prev(hull(v.c, n)))))
for n in (20, 100):
    D[f"reg{n}"] = (f"Pendiente de la regresión de {n} velas cambia de signo", lambda v, n=n: cruza(regresion(v.c, n)[1], 0))
for n in (20, 100):
    D[f"z_vuelta{n}"] = (f"Distancia a la media de {n} vuelve de 2 desviaciones", lambda v, n=n: _extremo(zscore(v.c, n), -2, 2))
D.update({
    "sar_rapido": ("SAR parabólico rápido (0,04 y 0,4) cambia de lado", lambda v: gira(sar(v.h, v.l, .04, .4))),
    "macd_lento": ("MACD (24, 52, 18) cruza su señal", lambda v: cruza(*macd(v.c, 24, 52, 18))),
    "macd_rapido": ("MACD (5, 35, 5) cruza su señal", lambda v: cruza(*macd(v.c, 5, 35, 5))),
    "esto_kd": ("Estocástico (14, 3, 3): K cruza D", lambda v: cruza(*estocastico(v.h, v.l, v.c))),
    "esto_lento": ("Estocástico (50, 3) vuelve del extremo", lambda v: _extremo(estocastico(v.h, v.l, v.c, 50)[0], 20, 80)),
    "demarker": ("DeMarker (14) vuelve del extremo", lambda v: _extremo(demarker(v.h, v.l), 30, 70)),
    "fisher": ("Transformada de Fisher (10) cruza cero", lambda v: cruza(fisher(v.h, v.l), 0)),
    "schaff": ("Schaff Trend Cycle sale del extremo", lambda v: _extremo(schaff(v.c), 25, 75)),
    "coppock": ("Curva de Coppock cruza cero", lambda v: cruza(coppock(v.c), 0)),
    "dema": ("DEMA 20 cruza la 50", lambda v: cruza(dema(v.c, 20), dema(v.c, 50))),
    "tema": ("TEMA 20 cruza la 50", lambda v: cruza(tema(v.c, 20), tema(v.c, 50))),
    "fractal": ("Rompe el último fractal de Williams", fractal),
    "ayer": ("Rompe el máximo o mínimo del día anterior", lambda v: (cruza(v.c, _ayer(v)[0])[0], cruza(v.c, _ayer(v)[1])[1])),
    "pivote": ("Cruza el punto pivote del día", lambda v: cruza(v.c, _pivote(v)[0])),
    "pivote_r1": ("Rompe R1 o S1 del día", lambda v: (cruza(v.c, _pivote(v)[1])[0], cruza(v.c, _pivote(v)[2])[1])),
    "envolvente": ("Vela envolvente", _envolvente),
    "mecha": ("Martillo o estrella fugaz", _mecha),
    "nr7": ("Rompe tras la vela más estrecha de 7", _nr7),
    "canal_reg": ("Vuelve dentro del canal de regresión de 50", lambda v: (cruza(v.c, _canal_reg(v)[1])[0], cruza(v.c, _canal_reg(v)[0])[1])),
})
FILTROS.update({
    "ema50": ("A favor de la exponencial de 50", lambda v: lado(v.c, ema(v.c, 50))),
    "sma100": ("A favor de la media simple de 100", lambda v: lado(v.c, sma(v.c, 100))),
    "momento60": ("Momento de 60 velas a favor", lambda v: lado(v.c, prev(v.c, 60))),
    "hull": ("Media de Hull (55) a favor", lambda v: lado(hull(v.c), prev(hull(v.c)))),
    "reg100": ("Regresión de 100 velas a favor", lambda v: lado(regresion(v.c, 100)[1], 0)),
    "rsi_favor": ("RSI (14) del lado de la operación", lambda v: lado(rsi(v.c, 14), 50)),
    "di": ("DI+ y DI- a favor", lambda v: lado(*adx(v.h, v.l, v.c)[1:])),
    "aroon": ("Aroon (25) a favor", lambda v: lado(*aroon(v.h, v.l))),
    "adx_sube": ("ADX (14) subiendo", lambda v: (adx(v.h, v.l, v.c)[0] > prev(adx(v.h, v.l, v.c)[0], 5),) * 2),
    "boll_estrecha": ("Bandas de Bollinger estrechas", lambda v: (std(v.c, 20) < .8 * sma0(std(v.c, 20), 100),) * 2),
    "pivote": ("A favor del pivote del día", lambda v: lado(v.c, _pivote(v)[0])),
    "heikin": ("Heikin Ashi a favor", lambda v: lado(heikin(v.o, v.h, v.l, v.c), 0)),
})


# ------------------------------------------------------------ falsas rupturas y sesiones
def _falsa(v, alto, bajo):
    """Pasa un nivel ya conocido y cierra otra vez dentro, en la misma vela o en la siguiente."""
    pa, pb, pc = prev(alto), prev(bajo), prev(v.c)
    compra = ((v.l < bajo) & (v.c > bajo) & (pc >= bajo)) | ((pc < pb) & (v.c > pb))
    venta = ((v.h > alto) & (v.c < alto) & (pc <= alto)) | ((pc > pa) & (v.c < pa))
    return compra & ~venta, venta & ~compra


def _semana(v):
    """Máximo y mínimo de la semana anterior (de lunes a domingo)."""
    s = (v.t // 86400 + 3) // 7; _, f = np.unique(s, return_index=True); p = np.searchsorted(s[f], s); q = np.maximum(p - 1, 0)
    return tuple(np.where(p > 0, x[q], np.nan) for x in (np.maximum.reduceat(v.h, f), np.minimum.reduceat(v.l, f)))


def _hora(v):
    return (v.t % 86400) // 3600


def _asia(v):
    """Rango de las velas que abren de 00 a 06 UTC, conocido solo cuando ese tramo ha terminado."""
    d, h = v.t // 86400, _hora(v); _, f = np.unique(d, return_index=True); p = np.searchsorted(d[f], d)
    a, b = np.maximum.reduceat(np.where(h < 7, v.h, -np.inf), f), np.minimum.reduceat(np.where(h < 7, v.l, np.inf), f)
    a, b = np.where(np.isfinite(a), a, np.nan), np.where(np.isfinite(b), b, np.nan)
    return tuple(np.where(h >= 7, x[p], np.nan) for x in (a, b))


def _asia_ruptura(v):
    """Primer cierre fuera del rango asiático (la vela anterior cerraba dentro o era de la sesión asiática)."""
    a, b = _asia(v); pa, pb, pc = prev(a), prev(b), prev(v.c)
    return (v.c > a) & ~(pc > pa), (v.c < b) & ~(pc < pb)


def _asia_estrecha(v):
    a, b = _asia(v); return (a - b < 3 * v.a,) * 2


for n in (20, 55, 100):
    D[f"falsa{n}"] = (f"Falsa ruptura del extremo de {n} velas", lambda v, n=n: _falsa(v, prev(hh(v.h, n)), prev(ll(v.l, n))))
D.update({
    "falsa_ayer": ("Falsa ruptura del máximo o mínimo de ayer", lambda v: _falsa(v, *_ayer(v)[:2])),
    "falsa_semana": ("Falsa ruptura del máximo o mínimo de la semana pasada", lambda v: _falsa(v, *_semana(v))),
    "semana": ("Rompe el máximo o mínimo de la semana pasada", lambda v: (cruza(v.c, _semana(v)[0])[0], cruza(v.c, _semana(v)[1])[1])),
    "asia": ("Primer cierre fuera del rango asiático", _asia_ruptura),
})
FILTROS.update({
    "londres": ("Mañana europea (velas de 07 a 11 UTC)", lambda v: ((_hora(v) >= 7) & (_hora(v) < 12),) * 2),
    "nueva_york": ("Tarde europea (velas de 12 a 16 UTC)", lambda v: ((_hora(v) >= 12) & (_hora(v) < 17),) * 2),
    "asia_estrecha": ("Rango asiático menor de 3 ATR", _asia_estrecha),
})


# ------------------------------------------------------------ impulsos: la velocidad del movimiento, no un nivel
def _impulso(v, k=1.5):
    """Vela con cuerpo de más de k ATR (medido antes de ella) que cierra en el cuarto extremo de su rango."""
    r = np.maximum(v.h - v.l, 1e-12); q = (v.c - v.l) / r; b = (v.c - v.o) / np.maximum(prev(v.a), 1e-12)
    return (b > k) & (q > .75), (b < -k) & (q < .25)


def _impulso_pausa(v, k=1.5):
    """Impulso, una vela de pausa que conserva al menos la mitad del avance y cierre más allá del extremo de las dos."""
    s, b = _impulso(v, k); medio = (v.o + v.c) / 2; ph, pl = prev(v.h), prev(v.l); dentro = (v.h - v.l) < .6 * (ph - pl)
    alza = (prev(s) == 1) & dentro & (v.l > prev(medio)); baja = (prev(b) == 1) & dentro & (v.h < prev(medio))
    return (prev(alza) == 1) & (v.c > np.fmax(ph, prev(v.h, 2))), (prev(baja) == 1) & (v.c < np.fmin(pl, prev(v.l, 2)))


def _tres(v):
    """Tres velas seguidas del mismo color, cada cierre más lejos, que suman más de 2 ATR (medido antes de ellas)."""
    s = np.sign(v.c - v.o); d = v.c - prev(v.o, 2); a = 2 * prev(v.a, 3); p1, p2 = prev(v.c), prev(v.c, 2)
    alza = (s > 0) & (prev(s) > 0) & (prev(s, 2) > 0) & (v.c > p1) & (p1 > p2) & (d > a)
    baja = (s < 0) & (prev(s) < 0) & (prev(s, 2) < 0) & (v.c < p1) & (p1 < p2) & (d < -a)
    return alza & (prev(alza) != 1), baja & (prev(baja) != 1)


D.update({
    "impulso": ("Vela de impulso (cuerpo de más de 1,5 ATR)", _impulso),
    "impulso_fuerte": ("Vela de impulso fuerte (cuerpo de más de 2,5 ATR)", lambda v: _impulso(v, 2.5)),
    "impulso_pausa": ("Impulso, pausa y continuación", _impulso_pausa),
    "tres_velas": ("Tres velas seguidas a favor con más de 2 ATR", _tres),
})
