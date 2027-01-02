#!/usr/bin/env python3
"""
Atalaya · Datos del Nasdaq 100 en velas de 5 minutos (Dukascopy, USATECHIDXUSD).

Baja los ficheros diarios de 1 minuto y guarda solo la parte que hace falta para la prueba del rango de
9:00 a 9:30 de Nueva York: de 12:00 a 21:59 UTC (de 7-8 a 17-18 h en Nueva York según el horario de verano),
agrupada en velas de 5 minutos. Un CSV por año en data/generador/nasdaq/AAAA.csv y meta.json con los días hechos.
Se puede cortar y retomar: uso  nasdaq_datos.py [minutos] [clave]
Con clave (sp500, dow, dax) baja ese índice a data/generador/idx/<clave>/ con su franja horaria.
"""
from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

MINUTOS = float(sys.argv[1]) if len(sys.argv) > 1 else 45
CLAVE = sys.argv[2] if len(sys.argv) > 2 else "nasdaq"
# modo m1: velas de 1 minuto solo alrededor de la apertura (para saber qué lado rompe antes cuando en la vela
# de 5 minutos rompen los dos)
M1 = len(sys.argv) > 3 and sys.argv[3] == "m1"
# franja UTC que se guarda: Nueva York de 12 a 22 UTC; el DAX de 6 a 17 UTC (8:00 a 17:30 de Fráncfort)
# si la franja pasa por medianoche UTC (Asia, Australia) se guarda de a a 24 y de 0 a b, y se bajan también los domingos
FRANJA = {"dax": (6, 17), "ibex": (6, 17), "ftse": (5, 17), "nikkei": (23, 7), "hangseng": (0, 9), "asx": (21, 7),
          "oro": (10, 19), "wti": (11, 20),
          "wti24": (0, 24), "oro24": (0, 24), "eurusd24": (0, 24), "gbpusd24": (0, 24)}.get(CLAVE, (12, 22))
if M1:
    FRANJA = {"ftse": (6, 9), "dax": (6, 9)}.get(CLAVE, (13, 16))
ENVUELVE = FRANJA[0] > FRANJA[1]
PASO = 60 if M1 else 300


def en_franja(s):
    return (s >= FRANJA[0] * 3600 or s < FRANJA[1] * 3600) if ENVUELVE else FRANJA[0] * 3600 <= s < FRANJA[1] * 3600


def habil(d):
    return d.weekday() < 5 or (ENVUELVE and d.weekday() == 6)
sys.argv = [sys.argv[0], CLAVE]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import datos_oro as D  # noqa: E402

UTC = timezone.utc
OUT = D.ROOT / "data" / "generador" / ("nasdaq" if CLAVE == "nasdaq" else f"idx/{CLAVE}")
if M1:
    OUT = D.ROOT / "data" / "generador" / "m1" / CLAVE
INICIO = date(2012, 1, 2)


def dia(d: date):
    t0 = int(datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp())
    raw = D.get_bi5(f"{D.BASE}/{d.year}/{d.month - 1:02d}/{d.day:02d}/BID_candles_min_1.bi5")
    if raw == D.ERR:
        return d, D.ERR
    if not raw:
        return d, []
    velas = {}
    for t, o, h, l, c in D.decode(D.parse(raw, t0)):
        if not en_franja(t - t0):
            continue
        k = t - t % PASO
        if k not in velas:
            velas[k] = [k, o, h, l, c]
        else:
            b = velas[k]; b[2] = max(b[2], h); b[3] = min(b[3], l); b[4] = c
    return d, [velas[k] for k in sorted(velas)]


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    mp = OUT / "meta.json"
    meta = json.loads(mp.read_text()) if mp.exists() else {"hechos": []}
    hechos = set(meta["hechos"])
    hoy = datetime.now(UTC).date()
    pend = [INICIO + timedelta(i) for i in range((hoy - INICIO).days)]
    pend = [d for d in pend if habil(d) and d.isoformat() not in hechos]
    pend.sort(reverse=True)                       # primero lo más reciente
    print("días pendientes:", len(pend), flush=True)
    años: dict[int, dict] = {}

    def año(y):
        if y not in años:
            f = OUT / f"{y}.csv"
            años[y] = {}
            if f.exists():
                for ln in f.read_text().splitlines()[1:]:
                    x = ln.split(",")
                    años[y][int(x[0])] = [int(x[0])] + [float(v) for v in x[1:5]]
        return años[y]

    def guardar():
        for y, b in años.items():
            filas = ["t,o,h,l,c"] + [f"{t},{v[1]:.7g},{v[2]:.7g},{v[3]:.7g},{v[4]:.7g}" for t, v in sorted(b.items())]
            (OUT / f"{y}.csv").write_text("\n".join(filas) + "\n")
        meta["hechos"] = sorted(hechos)
        meta["completo"] = not any(habil(d) and d.isoformat() not in hechos
                                   for d in (INICIO + timedelta(i) for i in range((hoy - INICIO).days - 3)))
        meta["velas"] = sum(len(b) for b in años.values())
        meta["actualizado"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ")
        mp.write_text(json.dumps(meta, separators=(",", ":")))

    fin = time.time() + MINUTOS * 60
    errores = 0
    with ThreadPoolExecutor(6) as ex:
        for i in range(0, len(pend), 60):
            if time.time() > fin:
                break
            for d, velas in ex.map(dia, pend[i:i + 60]):
                if velas == D.ERR:
                    errores += 1
                    f = meta.setdefault("fallos", {})
                    f[d.isoformat()] = f.get(d.isoformat(), 0) + 1
                    if f[d.isoformat()] >= 5:          # tras 5 vueltas fallando se da por perdido
                        hechos.add(d.isoformat())
                    continue
                b = año(d.year)
                for v in velas:
                    b[v[0]] = v
                if (hoy - d).days > 3:            # los días muy recientes se vuelven a mirar
                    hechos.add(d.isoformat())
            guardar()
            print(f"  {pend[min(i + 59, len(pend) - 1)]} · hechos {len(hechos)} · errores {errores}", flush=True)
    for y in range(INICIO.year, hoy.year + 1):
        año(y)
    guardar()
    print("completo:", meta["completo"], "velas:", meta["velas"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
