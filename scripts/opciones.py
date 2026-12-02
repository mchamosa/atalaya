"""Niveles de opciones gratis (Yahoo vía yfinance) y seguimiento de si el precio los respeta.

Cada día de mercado guarda una foto de los niveles de cada símbolo:
  - muro de calls: strike con más interés abierto en calls por encima del precio
  - muro de puts: strike con más interés abierto en puts por debajo del precio
  - giro gamma: precio donde la gamma neta de los creadores de mercado cambia de signo
  - imán (max pain): precio donde más opciones del próximo vencimiento caducan sin valor
  - movimiento esperado: precio del straddle ATM del próximo vencimiento
Después, con las velas diarias, apunta qué hizo el precio en esa sesión y calcula
estadísticas, comparando con un strike cualquiera a la misma distancia.

El interés abierto se publica una vez al día (el del cierre anterior), así que la foto
solo se toma entre las 4:00 y las 16:00 de Nueva York; fuera de ese horario solo se evalúa.
Escribe data/opciones.json.
"""
import json
import math
import os
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import yfinance as yf

NY = ZoneInfo("America/New_York")
OUT = os.path.join(os.path.dirname(__file__), "..", "data", "opciones.json")
SYMS = ["SPY", "QQQ", "IWM", "AAPL", "NVDA", "MSFT", "AMZN", "META", "GOOGL", "TSLA"]
FUT = {"SPY": "ES=F", "QQQ": "NQ=F"}          # para pasar los niveles al futuro
MAX_DAYS = 35                                   # vencimientos que cuentan para los muros
RATE = 0.04
KEEP_DAYS = 400
IDX = {"US500": "ES=F", "USTECH": "NQ=F", "US30": "YM=F", "GER40": "^GDAXI", "XAUUSD": "GC=F", "XAGUSD": "SI=F",
       "USOIL": "CL=F", "UKOIL": "BZ=F", "BTCUSD": "BTC-USD", "COPPER": "HG=F"}
FLUJO = os.path.join(os.path.dirname(__file__), "..", "data", "offlit_flujo.json")
OFF = os.path.join(os.path.dirname(__file__), "..", "data", "offlit_niveles.json")


def norm_pdf(x):
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def gamma(S, K, T, iv):
    if S <= 0 or K <= 0 or T <= 0 or iv <= 0:
        return 0.0
    d1 = (math.log(S / K) + (RATE + 0.5 * iv * iv) * T) / (iv * math.sqrt(T))
    return norm_pdf(d1) / (S * iv * math.sqrt(T))


def rows(df):
    out = []
    for r in df.itertuples():
        oi = getattr(r, "openInterest", 0)
        oi = 0 if oi is None or (isinstance(oi, float) and math.isnan(oi)) else int(oi)
        iv = getattr(r, "impliedVolatility", 0) or 0
        iv = 0 if isinstance(iv, float) and math.isnan(iv) else float(iv)
        bid = getattr(r, "bid", 0) or 0
        ask = getattr(r, "ask", 0) or 0
        last = getattr(r, "lastPrice", 0) or 0
        mid = (bid + ask) / 2 if bid and ask else last
        out.append({"k": float(r.strike), "oi": oi, "iv": min(max(iv, 0.05), 3.0), "mid": float(mid or 0)})
    return out


def max_pain(calls, puts):
    strikes = sorted({c["k"] for c in calls} | {p["k"] for p in puts})
    best, best_pay = None, None
    for x in strikes:
        pay = sum(c["oi"] * max(0, x - c["k"]) for c in calls) + sum(p["oi"] * max(0, p["k"] - x) for p in puts)
        if best_pay is None or pay < best_pay:
            best, best_pay = x, pay
    return best


def snapshot(sym, now):
    t = yf.Ticker(sym)
    h = t.history(period="5d", interval="1d", auto_adjust=False)
    if h.empty:
        return None
    spot = float(h["Close"].iloc[-1])
    exps = list(t.options or [])
    if not exps:
        return None
    today = now.date()
    use = [e for e in exps if 0 <= (datetime.strptime(e, "%Y-%m-%d").date() - today).days <= MAX_DAYS] or exps[:4]
    strikes = {}
    gex_opts = []
    first = None
    for e in use:
        try:
            ch = t.option_chain(e)
        except Exception as ex:  # noqa: BLE001
            print(f"  {sym} {e}: {ex}")
            continue
        calls, puts = rows(ch.calls), rows(ch.puts)
        dte = (datetime.strptime(e, "%Y-%m-%d").date() - today).days
        T = max(dte, 0.5) / 365
        if first is None:
            first = (e, calls, puts)
        for c in calls:
            s = strikes.setdefault(c["k"], {"c": 0, "p": 0})
            s["c"] += c["oi"]
            if c["oi"]:
                gex_opts.append((c["k"], c["oi"], c["iv"], T, 1))
        for p in puts:
            s = strikes.setdefault(p["k"], {"c": 0, "p": 0})
            s["p"] += p["oi"]
            if p["oi"]:
                gex_opts.append((p["k"], p["oi"], p["iv"], T, -1))
        time.sleep(0.4)
    if not strikes or first is None:
        return None

    # muros ponderados por gamma (lo que de verdad obliga a cubrirse cerca del precio)
    gk = {}
    for k, oi, iv, T, sgn in gex_opts:
        g = gk.setdefault(k, {"c": 0.0, "p": 0.0})
        g["c" if sgn > 0 else "p"] += gamma(spot, k, T, iv) * oi
    above = [(v["c"], k) for k, v in gk.items() if k >= spot]
    below = [(v["p"], k) for k, v in gk.items() if k <= spot]
    call_wall = max(above)[1] if above else None
    put_wall = max(below)[1] if below else None

    def net_gex(x):
        return sum(sgn * gamma(x, k, T, iv) * oi * 100 * x * x * 0.01 for k, oi, iv, T, sgn in gex_opts)

    grid = [spot * (1 + i / 200) for i in range(-24, 25)]          # ±12 % en pasos de 0,5 %
    prof = [(x, net_gex(x)) for x in grid]
    flip = None
    for (x0, g0), (x1, g1) in zip(prof, prof[1:]):
        if g0 == 0 or (g0 < 0) != (g1 < 0):
            xf = x0 + (x1 - x0) * (abs(g0) / (abs(g0) + abs(g1))) if g1 != g0 else x0
            if flip is None or abs(xf - spot) < abs(flip - spot):
                flip = xf
    gex_now = net_gex(spot)

    e1, c1, p1 = first
    mp = max_pain(c1, p1)
    atm_c = min(c1, key=lambda c: abs(c["k"] - spot)) if c1 else None
    atm_p = min(p1, key=lambda p: abs(p["k"] - spot)) if p1 else None
    em = (atm_c["mid"] + atm_p["mid"]) if atm_c and atm_p else None

    near = sorted(k for k in strikes if spot * 0.9 <= k <= spot * 1.1)
    chart = [{"k": k, "c": strikes[k]["c"], "p": strikes[k]["p"]} for k in near]
    res = {
        "spot": round(spot, 2),
        "call_wall": call_wall,
        "put_wall": put_wall,
        "flip": round(flip, 2) if flip else None,
        "gex": round(gex_now / 1e6, 1),           # millones de $ por cada 1 % de movimiento
        "max_pain": mp,
        "max_pain_exp": e1,
        "em": round(em, 2) if em else None,
        "em_exp": e1,
        "expiries": use,
        "chart": chart,
        "profile": [[round(x, 2), round(g / 1e6, 1)] for x, g in prof],
        "strikes_near": [k for k in near if spot < k <= spot * 1.03] + [k for k in near if spot * 0.97 <= k < spot],
    }
    if sym in FUT:
        try:
            f = yf.Ticker(FUT[sym]).history(period="5d", interval="1d")
            res["fut"] = FUT[sym].replace("=F", "")
            res["fut_ratio"] = round(float(f["Close"].iloc[-1]) / spot, 4)
        except Exception:  # noqa: BLE001
            pass
    return res


def valid(s):
    """Yahoo a veces da cadenas sin interés abierto (de madrugada): muros absurdos y gamma cero."""
    sp, cw, pw = s.get("spot"), s.get("call_wall"), s.get("put_wall")
    if not sp or not cw or not pw or not s.get("gex"):
        return False
    return abs(cw / sp - 1) < 0.15 and abs(pw / sp - 1) < 0.15


def clean(o):
    if isinstance(o, float) and (math.isnan(o) or math.isinf(o)):
        return None
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [clean(v) for v in o]
    return o


def daily_bars(sym, days=60):
    h = yf.Ticker(sym).history(period=f"{days}d", interval="1d", auto_adjust=False)
    out = {}
    prev = None
    for idx, r in h.iterrows():
        if any(math.isnan(float(r[c])) for c in ("Open", "High", "Low", "Close")):
            continue
        d = idx.date().isoformat()
        out[d] = {"o": float(r["Open"]), "h": float(r["High"]), "l": float(r["Low"]), "c": float(r["Close"]), "pc": prev}
        prev = float(r["Close"])
    return out


def evaluate(snap, bar):
    s, o = snap, {}
    hi, lo, cl, pc = bar["h"], bar["l"], bar["c"], bar["pc"] or snap["spot"]
    o.update(h=round(hi, 2), l=round(lo, 2), c=round(cl, 2))
    op = bar["o"]
    if s.get("call_wall") and op < s["call_wall"]:
        o["cw_touch"] = hi >= s["call_wall"]
        o["cw_hold"] = o["cw_touch"] and cl < s["call_wall"]
    if s.get("put_wall") and op > s["put_wall"]:
        o["pw_touch"] = lo <= s["put_wall"]
        o["pw_hold"] = o["pw_touch"] and cl > s["put_wall"]
    if s.get("call_wall") and s.get("put_wall"):
        o["inside"] = hi <= s["call_wall"] and lo >= s["put_wall"]
    if s.get("em"):
        o["in_em"] = abs(cl - pc) <= s["em"]
    o["range_pct"] = round(100 * (hi - lo) / pc, 2)
    o["ret_pct"] = round(100 * (cl - pc) / pc, 2)
    # comparación: cualquier strike a menos del 3 % del precio
    bt = bh = 0
    for k in s.get("strikes_near") or []:
        if k > op and hi >= k:
            bt += 1
            bh += cl < k
        elif k < op and lo <= k:
            bt += 1
            bh += cl > k
    o["base_touch"], o["base_hold"] = bt, bh
    if s.get("max_pain_exp") == s.get("date"):
        o["mp_open"] = round(abs(bar["o"] - s["max_pain"]) / pc * 100, 2)
        o["mp_close"] = round(abs(cl - s["max_pain"]) / pc * 100, 2)
    return o


def stats(log):
    done = [x for x in log if x.get("out")]
    def rate(sel, key):
        n = [x for x in done if sel(x)]
        k = sum(1 for x in n if x["out"].get(key))
        return {"n": len(n), "k": k, "pct": round(100 * k / len(n), 1) if n else None}
    cw = rate(lambda x: x["out"].get("cw_touch"), "cw_hold")
    pw = rate(lambda x: x["out"].get("pw_touch"), "pw_hold")
    walls_n = cw["n"] + pw["n"]
    walls_k = cw["k"] + pw["k"]
    bt = sum(x["out"].get("base_touch", 0) for x in done)
    bh = sum(x["out"].get("base_hold", 0) for x in done)
    pos = [x["out"]["range_pct"] for x in done if (x.get("gex") or 0) > 0]
    neg = [x["out"]["range_pct"] for x in done if (x.get("gex") or 0) < 0]
    mp = [x for x in done if "mp_close" in x["out"]]
    return {
        "days": len({x["date"] for x in done}),
        "obs": len(done),
        "cw": cw, "pw": pw,
        "walls": {"n": walls_n, "k": walls_k, "pct": round(100 * walls_k / walls_n, 1) if walls_n else None},
        "base": {"n": bt, "k": bh, "pct": round(100 * bh / bt, 1) if bt else None},
        "inside": rate(lambda x: "inside" in x["out"], "inside"),
        "in_em": rate(lambda x: "in_em" in x["out"], "in_em"),
        "range_pos": {"n": len(pos), "avg": round(sum(pos) / len(pos), 2) if pos else None},
        "range_neg": {"n": len(neg), "avg": round(sum(neg) / len(neg), 2) if neg else None},
        "pin": {"n": len(mp), "closer": sum(1 for x in mp if x["out"]["mp_close"] < x["out"]["mp_open"]),
                 "avg_open": round(sum(x["out"]["mp_open"] for x in mp) / len(mp), 2) if mp else None,
                 "avg_close": round(sum(x["out"]["mp_close"] for x in mp) / len(mp), 2) if mp else None},
    }


def main():
    now = datetime.now(NY)
    try:
        with open(OUT) as f:
            data = json.load(f)
    except Exception:  # noqa: BLE001
        data = {"go_live": now.date().isoformat(), "log": []}
    log = data.setdefault("log", [])
    today = now.date().isoformat()
    window = now.weekday() < 5 and (8, 30) <= (now.hour, now.minute) and now.hour < 16
    force = os.environ.get("FORZAR") == "1"        # foto fuera de horario: solo se muestra, no se registra
    have = {(x["date"], x["sym"]) for x in log}
    current = data.get("now", {})
    if window or force:
        for sym in SYMS:
            print("foto", sym)
            try:
                s = snapshot(sym, now)
            except Exception as ex:  # noqa: BLE001
                print(f"  error {sym}: {ex}")
                s = None
            if not s:
                continue
            if not valid(s):
                print(f"  {sym}: foto no válida (Yahoo sin interés abierto todavía)")
                continue
            current[sym] = dict(s, ts=now.isoformat(timespec="minutes"))
            bad = [x for x in log if x["date"] == today and x["sym"] == sym and not x.get("out") and not valid(x)]
            for x in bad:
                log.remove(x)
                have.discard((today, sym))
            if window and (today, sym) not in have:
                log.append({"date": today, "sym": sym, **{k: s[k] for k in
                            ("spot", "call_wall", "put_wall", "flip", "gex", "max_pain", "max_pain_exp", "em", "strikes_near")}})
        data["now"] = current
    # evaluar fotos pendientes con las velas diarias
    pend = {x["sym"] for x in log if not x.get("out")}
    for sym in pend:
        try:
            bars = daily_bars(sym)
        except Exception as ex:  # noqa: BLE001
            print(f"  velas {sym}: {ex}")
            continue
        for x in log:
            if x["sym"] != sym or x.get("out"):
                continue
            b = bars.get(x["date"])
            session_over = x["date"] < today or now.hour >= 16
            if b and session_over:
                x["out"] = evaluate(x, b)
            elif x["date"] < (now.date() - timedelta(days=5)).isoformat():
                x["out"] = None
                x["void"] = True
    cut = (now.date() - timedelta(days=KEEP_DAYS)).isoformat()
    data["log"] = [x for x in log if x["date"] >= cut and not x.get("void")]
    data["stats"] = stats(data["log"])
    data["stats_by_sym"] = {s: stats([x for x in data["log"] if x["sym"] == s]) for s in SYMS}
    # niveles del indicador de pago (offlit) que Marcos pasa en capturas: mismo examen
    try:
        with open(OFF) as f:
            off = json.load(f)
    except Exception:  # noqa: BLE001
        off = {"log": []}
    bars_cache = {}
    for x in off.get("log", []):
        if x.get("out") or x["date"] > today or (x["date"] == today and now.hour < 16):
            continue
        if x["sym"] not in bars_cache:
            try:
                bars_cache[x["sym"]] = daily_bars(x["sym"])
            except Exception:  # noqa: BLE001
                bars_cache[x["sym"]] = {}
        b = bars_cache[x["sym"]].get(x["date"])
        if not b:
            continue
        pc = b["pc"]
        res = []
        for lv in x["levels"]:
            k = lv["price"] / (x.get("ratio") or 1)          # si vienen en NQ/ES, pasarlos al ETF
            ty = lv.get("type", "")
            up = ty.startswith("techo") if ty.startswith(("techo", "suelo", "proteccion")) else k > pc
            if up and b["o"] >= k or (not up) and b["o"] <= k:
                res.append({"touch": False, "hold": False, "skip": True})   # abrió ya al otro lado: no se juzga
                continue
            if up:
                t = b["h"] >= k; hold = t and b["c"] < k
            else:
                t = b["l"] <= k; hold = t and b["c"] > k
            res.append({"touch": t, "hold": hold})
        x["out"] = {"levels": res, "h": round(b["h"], 2), "l": round(b["l"], 2), "c": round(b["c"], 2)}
    if off.get("log"):
        with open(OFF, "w") as f:
            json.dump(clean(off), f, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        ev = [r for x in off["log"] if x.get("out") for r in x["out"]["levels"]]
        tt = [r for r in ev if r["touch"]]
        data["offlit"] = {"days": len({x["date"] for x in off["log"] if x.get("out")}), "levels": len(ev),
                          "touch": len(tt), "hold": sum(r["hold"] for r in tt),
                          "pct": round(100 * sum(r["hold"] for r in tt) / len(tt), 1) if tt else None}
    # flujo del informe diario: ¿suben más los de «más dinero comprador» que los de «vendedor»?
    try:
        with open(FLUJO) as f:
            fl = json.load(f)
    except Exception:  # noqa: BLE001
        fl = {"log": []}
    res = []
    for x in fl.get("log", []):
        row = {"date": x["date"], "compra": {}, "venta": {}}
        for side in ("compra", "venta"):
            for sym in x.get(side, {}):
                try:
                    h = yf.Ticker(sym).history(period="1mo", interval="1d", auto_adjust=False)
                    h = h[h.index.date >= datetime.fromisoformat(x["date"]).date()].dropna()
                    if h.empty:
                        continue
                    o = float(h["Open"].iloc[0])
                    r1 = 100 * (float(h["Close"].iloc[0]) / o - 1) if (x["date"] < today or now.hour >= 16) else None
                    r5 = 100 * (float(h["Close"].iloc[4]) / o - 1) if len(h) >= 5 else None
                    row[side][sym] = {"d1": round(r1, 2) if r1 is not None else None, "d5": round(r5, 2) if r5 is not None else None}
                except Exception:  # noqa: BLE001
                    pass
        row["indices"] = {}
        for name, bias in (x.get("sesgo_indices") or {}).items():
            tk = IDX.get(name)
            if not tk or not (x["date"] < today or now.hour >= 16):
                continue
            try:
                h = yf.Ticker(tk).history(period="1mo", interval="1d", auto_adjust=False).dropna()
                h = h[h.index.date >= datetime.fromisoformat(x["date"]).date()]
                if h.empty:
                    continue
                r = 100 * (float(h["Close"].iloc[0]) / float(h["Open"].iloc[0]) - 1)
                ok = (r > 0) == (bias == "comprador") if bias in ("comprador", "vendedor") else None
                row["indices"][name] = {"sesgo": bias, "d1": round(r, 2), "acierta": ok}
            except Exception:  # noqa: BLE001
                pass
        res.append(row)
    data["flujo"] = res
    hits = [v["acierta"] for r in res for v in r["indices"].values() if v["acierta"] is not None]
    data["sesgo_indices"] = {"n": len(hits), "aciertos": sum(hits), "pct": round(100 * sum(hits) / len(hits), 1) if hits else None}
    data["updated"] = datetime.now(timezone.utc).isoformat(timespec="minutes")
    data["syms"] = SYMS
    with open(OUT, "w") as f:
        json.dump(clean(data), f, separators=(",", ":"), allow_nan=False)
    print("ok", len(data["log"]), "fotos", data["stats"]["obs"], "evaluadas")


if __name__ == "__main__":
    main()
