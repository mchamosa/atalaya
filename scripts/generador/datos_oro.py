#!/usr/bin/env python3
"""
Atalaya · Generador · velas de 1 hora de oro al contado (XAUUSD) para el generador de estrategias.

Guarda un CSV por año en data/generador/oro/AAAA.csv con columnas t,o,h,l,c
(t = segundos UTC de la apertura de la vela) y data/generador/oro/meta.json.

Fuente principal: Dukascopy (precio BID, histórico desde 2012, sin clave).
  - meses cerrados: fichero mensual de velas de 1 hora
  - mes en curso (o un mes cuyo fichero aún no existe): ficheros diarios de 1 minuto agrupados a 1 hora
Respaldo si Dukascopy falla y no hay nada guardado: futuro GC=F de Yahoo (solo 730 días).

Cada pasada vuelve a pedir desde el último mes guardado, así que el histórico se completa solo.
"""
from __future__ import annotations

import csv
import json
import lzma
import struct
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
# uso: datos_oro.py <clave de activos.json, p. ej. oro, eurusd> [minutos]
_ACT = json.loads((ROOT / "data" / "generador" / "activos.json").read_text(encoding="utf-8"))
_ARG = (sys.argv[1] if len(sys.argv) > 1 else "oro")
_ALIAS = {v["sym"].upper(): k for k, v in _ACT.items() if isinstance(v, dict)}
CLAVE = _ALIAS.get(_ARG.upper(), _ARG.lower())
_A = _ACT[CLAVE]
SYM = _A["sym"]
CONF = (CLAVE, tuple(_A["rango"]), {"oro": "GC=F", "plata": "SI=F"}.get(CLAVE))
MINUTOS = float(sys.argv[2]) if len(sys.argv) > 2 else 22
OUT = ROOT / "data" / "generador" / CONF[0]
UTC = timezone.utc
START_YEAR = 2012
BASE = f"https://datafeed.dukascopy.com/datafeed/{SYM}"
S = requests.Session()
S.headers["User-Agent"] = "Mozilla/5.0 (Atalaya)"


ERR = "error"


def get_bi5(url: str):
    """Contenido descomprimido; b'' si está vacío; None si no existe (404); ERR si la red falla."""
    for intento in range(5):
        try:
            r = S.get(url, timeout=(10, 30))
            if r.status_code == 404:
                return None
            if r.status_code == 200:
                if not r.content:
                    return b""
                return lzma.decompress(r.content)
        except Exception as e:  # red o fichero corrupto
            print("  aviso", url, e, file=sys.stderr)
        time.sleep(4 * (intento + 1))
    return ERR


def parse(raw: bytes, t0: int) -> list[tuple]:
    """Registros de 24 bytes: segundos desde t0, 4 precios enteros y volumen (float)."""
    out = []
    for k in range(0, len(raw) - 23, 24):
        dt_, a, b, c, d, v = struct.unpack(">5if", raw[k:k + 24])
        out.append((t0 + dt_, a, b, c, d, v))
    return out


_ORDER = None
_DIV = None


def decode(recs: list[tuple]) -> list[list]:
    """Detecta el orden de los precios (Dukascopy usa apertura, cierre, mínimo, máximo) y el divisor."""
    global _ORDER, _DIV
    if not recs:
        return []
    if _ORDER is None:
        best = None
        for name, idx in (("ocLh", (1, 2, 3, 4)), ("ohlc", (1, 3, 4, 2))):  # posiciones de o, c, l, h
            ok = 0
            for r in recs:
                o, c, l, h = (r[i] for i in idx)
                ok += (h >= max(o, c) and l <= min(o, c))
            if best is None or ok > best[0]:
                best = (ok, idx)
        _ORDER = best[1]
        med = sorted(r[_ORDER[1]] for r in recs)[len(recs) // 2]
        for div in (1000, 100, 10, 1, 10000, 100000):
            if CONF[1][0] <= med / div <= CONF[1][1]:
                _DIV = div
                break
        else:
            _DIV = 1000
        print(f"  formato detectado: posiciones {_ORDER}, divisor {_DIV}")
    io, ic, il, ih = _ORDER
    bars = []
    for r in recs:
        o, c, l, h, v = r[io] / _DIV, r[ic] / _DIV, r[il] / _DIV, r[ih] / _DIV, r[5]
        if v <= 0 and o == c == l == h:   # horas sin mercado
            continue
        bars.append([r[0], round(o, 6), round(max(o, h, l, c), 6), round(min(o, h, l, c), 6), round(c, 6)])
    return bars


def month_hours(y: int, m: int) -> list[list] | None:
    t0 = int(datetime(y, m, 1, tzinfo=UTC).timestamp())
    raw = get_bi5(f"{BASE}/{y}/{m - 1:02d}/BID_candles_hour_1.bi5")
    if raw is None or raw == ERR:
        return raw
    return decode(parse(raw, t0))


def day_to_hours(y: int, m: int, d: int) -> list[list]:
    t0 = int(datetime(y, m, d, tzinfo=UTC).timestamp())
    raw = get_bi5(f"{BASE}/{y}/{m - 1:02d}/{d:02d}/BID_candles_min_1.bi5")
    if raw == ERR:
        return ERR
    if not raw:
        return []
    mins = decode(parse(raw, t0))
    hours: dict[int, list] = {}
    for t, o, h, l, c in mins:
        k = t - t % 3600
        if k not in hours:
            hours[k] = [k, o, h, l, c]
        else:
            b = hours[k]
            b[2] = max(b[2], h); b[3] = min(b[3], l); b[4] = c
    return [hours[k] for k in sorted(hours)]


def load_year(y: int) -> dict[int, list]:
    f = OUT / f"{y}.csv"
    if not f.exists():
        return {}
    out = {}
    with f.open() as fh:
        rd = csv.reader(fh)
        next(rd, None)
        for row in rd:
            t = int(row[0])
            out[t] = [t] + [float(x) for x in row[1:5]]
    return out


def save_year(y: int, bars: dict[int, list]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / f"{y}.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["t", "o", "h", "l", "c"])
        for t in sorted(bars):
            b = bars[t]
            w.writerow([b[0]] + [f"{x:.7g}" for x in b[1:5]])   # 7 cifras: sirve igual para el oro que para el EUR/USD


def yahoo_fallback() -> list[list]:
    import yfinance as yf
    df = yf.Ticker(CONF[2]).history(period="730d", interval="1h", auto_adjust=False)
    out = []
    for ts, r in df.iterrows():
        o, h, l, c = (float(r[k]) for k in ("Open", "High", "Low", "Close"))
        if all(x == x and x > 0 for x in (o, h, l, c)):
            t = int(ts.timestamp())
            out.append([t, round(o, 6), round(max(o, h, l, c), 6), round(min(o, h, l, c), 6), round(c, 6)])
    return out


def fetch_month(y: int, m: int, now: datetime):
    """Velas del mes; [] si no hay datos; ERR si la red falla."""
    bars = None
    if (y, m) != (now.year, now.month):
        bars = month_hours(y, m)
        if bars == ERR:
            return ERR
    reciente = (now.year * 12 + now.month) - (y * 12 + m) <= 1
    if bars is None and not reciente:   # mes antiguo sin fichero: no hay datos de ese mes
        return []
    if bars is None:   # mes en curso o anterior aún sin fichero mensual: por días
        bars = []
        d = datetime(y, m, 1, tzinfo=UTC)
        while d.month == m and d.date() <= now.date():
            b = day_to_hours(d.year, d.month, d.day)
            if b == ERR:
                return ERR
            bars += b
            d += timedelta(days=1)
    return bars


def main() -> int:
    from concurrent.futures import ThreadPoolExecutor, as_completed
    now = datetime.now(UTC)
    meta_f = OUT / "meta.json"
    meta = json.loads(meta_f.read_text()) if meta_f.exists() else {}
    todos = []
    y, m = START_YEAR, 1
    while (y, m) <= (now.year, now.month):
        todos.append(f"{y}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    if "meses_ok" in meta:
        ok = set(meta["meses_ok"])
    else:   # primera vez con este formato: vale lo guardado salvo los huecos anotados
        ok = set()
        for f in OUT.glob("*.csv") if OUT.exists() else []:
            for t in load_year(int(f.stem)):
                ok.add(datetime.fromtimestamp(t, UTC).strftime("%Y-%m"))
        ok -= set(meta.get("huecos", []))
    cur = f"{now.year}-{now.month:02d}"
    prev = todos[-2] if len(todos) > 1 else cur
    ok.discard(cur); ok.discard(prev)          # el mes en curso y el anterior se refrescan siempre
    pend = [k for k in reversed(todos) if k not in ok]   # de lo más reciente a lo más antiguo
    print(f"Meses pendientes: {len(pend)} de {len(todos)}", flush=True)

    years: dict[int, dict[int, list]] = {}
    fetched = 0
    vacios: set[str] = set()
    deadline = time.time() + MINUTOS * 60
    # el formato se detecta con el primer mes (en serie) y luego se baja en paralelo
    pool = ThreadPoolExecutor(max_workers=3)
    futs = {}
    for k in pend:
        yy, mm = map(int, k.split("-"))
        futs[pool.submit(lambda a=yy, b=mm: None if time.time() > deadline else fetch_month(a, b, now))] = k
    for f in as_completed(futs):
        k = futs[f]
        try:
            bars = f.result()
        except Exception as e:
            print(k, "error", e, flush=True)
            continue
        if bars is None:
            continue      # sin tiempo
        if bars == ERR:
            print(f"{k}: la red falla, queda para la próxima vuelta", flush=True)
            continue
        yy = int(k[:4])
        if not bars:
            vacios.add(k)
        if bars:
            fetched += len(bars)
            yb = years.setdefault(yy, load_year(yy))
            for b in bars:
                yb[b[0]] = b
        ok.add(k)
        print(f"{k}: {len(bars)} velas", flush=True)
    pool.shutdown(wait=True)

    source = f"Dukascopy ({SYM}, BID)"
    existing = list(OUT.glob("*.csv")) if OUT.exists() else []
    if fetched == 0 and not existing and CONF[2]:
        print(f"Dukascopy no responde: uso el respaldo de Yahoo ({CONF[2]}, 730 días)")
        source = f"Yahoo Finance (futuro {CONF[2]}, 730 días)"
        for b in yahoo_fallback():
            yy = datetime.fromtimestamp(b[0], UTC).year
            years.setdefault(yy, {})[b[0]] = b
    for yy, bars in years.items():
        if bars:
            save_year(yy, bars)

    files = sorted(OUT.glob("*.csv"))
    if not files:
        print(f"Sin datos de {SYM} todavía", file=sys.stderr)
        meta_f.parent.mkdir(parents=True, exist_ok=True)
        meta_f.write_text(json.dumps({"simbolo": SYM, "marco": "H1", "huecos": todos, "meses_ok": [], "velas": 0,
                                      "nota": "el servidor no ha dado datos todavía"}, ensure_ascii=False))
        return 0
    first = load_year(int(files[0].stem)); last = load_year(int(files[-1].stem))
    total = sum(sum(1 for _ in f.open()) - 1 for f in files)
    con_datos = sorted({datetime.fromtimestamp(t, UTC).strftime("%Y-%m") for f in files for t in load_year(int(f.stem))}) if files else []
    primero = con_datos[0] if con_datos else None
    for k in list(ok):   # vacío después del primer dato = fallo del servidor, se reintenta
        if k in vacios and (primero is None or k > primero) and k not in con_datos:
            ok.discard(k)
    huecos = [k for k in todos if k not in ok]
    meta = {
        "simbolo": SYM, "marco": "H1", "fuente": source if fetched or not meta.get("fuente") else meta["fuente"],
        "desde": datetime.fromtimestamp(min(first), UTC).strftime("%Y-%m-%d"),
        "hasta": datetime.fromtimestamp(max(last), UTC).strftime("%Y-%m-%d %H:%M"),
        "velas": total, "huecos": huecos, "meses_ok": sorted(ok),
        "actualizado": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    meta_f.write_text(json.dumps(meta, ensure_ascii=False, indent=1))
    print(json.dumps({k: v for k, v in meta.items() if k != "meses_ok"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
