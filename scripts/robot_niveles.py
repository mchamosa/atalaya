"""Robot de niveles: vigila velas de 5 minutos durante la sesión de Nueva York y apunta
operaciones simuladas de rebote en niveles de opciones calculados gratis. OFFLIT va aparte.

Regla (la misma que se explicó a Marcos):
  - Compra en suelo: una vela de 5 min cuyo mínimo toca el nivel y cierra por encima,
    viniendo el precio desde arriba. Entrada al cierre de esa vela.
  - Venta en techo: lo mismo al revés.
  - Stop: 0,35 % del precio al otro lado del nivel. Objetivo: 2 veces lo arriesgado.
  - Si no toca ni stop ni objetivo, se cierra al final de la sesión.
  - Una operación por nivel y día; una abierta a la vez por símbolo y fuente.
  - 10 € de riesgo por operación y 1,5 € de comisiones.
Avisa por ntfy de cada entrada y salida. Escribe data/robot.json.
Se para sola a las 16:00 de Nueva York o cuando se le acaba el tiempo (ROBOT_HASTA, hora NY "HH:MM").
"""
import json
import math
import os
import subprocess
import time
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

import yfinance as yf

NY = ZoneInfo("America/New_York")
BASE = os.path.join(os.path.dirname(__file__), "..")
OUT = os.path.join(BASE, "data", "robot.json")
OPC = os.path.join(BASE, "data", "opciones.json")
OFF = os.path.join(BASE, "data", "offlit_niveles.json")
EXTRA = ["AMD", "AVGO", "NFLX", "PLTR", "COIN", "JPM", "XOM", "LLY"]   # más acciones con opciones líquidas
STOP_PCT = 0.0035
R_TARGET = 2.0
RISK_EUR = 10.0
FEES_EUR = 0.7          # Interactive Brokers escalonado, ida y vuelta, unas 10 acciones


def ntfy(title, msg):
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return
    try:
        body = json.dumps({"topic": topic, "title": title, "message": msg, "tags": ["chart_with_upwards_trend"]}).encode()
        urllib.request.urlopen(urllib.request.Request("https://ntfy.sh/", data=body, method="POST",
                                                      headers={"Content-Type": "application/json"}), timeout=10)
    except Exception as ex:  # noqa: BLE001
        print("ntfy:", ex)


def free_levels(sym, n):
    """Suelos y techos gratis: muros, más los 3 strikes con más puts debajo y calls encima (±5 %)."""
    spot = n["spot"]
    near = [r for r in n.get("chart", []) if abs(r["k"] / spot - 1) <= 0.05]
    sup = {n["put_wall"]} if n.get("put_wall") else set()
    res = {n["call_wall"]} if n.get("call_wall") else set()
    sup |= {r["k"] for r in sorted([r for r in near if r["k"] < spot], key=lambda r: -r["p"])[:3]}
    res |= {r["k"] for r in sorted([r for r in near if r["k"] > spot], key=lambda r: -r["c"])[:3]}
    return sorted(sup), sorted(res)


def chart_for(sym):
    """Para los símbolos extra, saca la cadena de opciones ahora."""
    t = yf.Ticker(sym)
    h = t.history(period="5d", interval="1d")
    spot = float(h["Close"].iloc[-1])
    exps = list(t.options or [])[:4]
    agg = {}
    for e in exps:
        ch = t.option_chain(e)
        for df, key in ((ch.calls, "c"), (ch.puts, "p")):
            for r in df.itertuples():
                oi = getattr(r, "openInterest", 0) or 0
                oi = 0 if isinstance(oi, float) and math.isnan(oi) else int(oi)
                agg.setdefault(float(r.strike), {"c": 0, "p": 0})[key] += oi
        time.sleep(0.3)
    chart = [{"k": k, **v} for k, v in sorted(agg.items())]
    above = [(v["c"], k) for k, v in agg.items() if k > spot and abs(k / spot - 1) <= 0.05]
    below = [(v["p"], k) for k, v in agg.items() if k < spot and abs(k / spot - 1) <= 0.05]
    return {"spot": spot, "chart": chart, "call_wall": max(above)[1] if above else None, "put_wall": max(below)[1] if below else None}


def load_levels(today):
    lv = {}
    try:
        opc = json.load(open(OPC))
    except Exception:  # noqa: BLE001
        opc = {"now": {}}
    for sym, n in opc.get("now", {}).items():
        s, r = free_levels(sym, n)
        lv.setdefault(sym, {})["libre"] = {"sup": s, "res": r, "walls": [n.get("put_wall"), n.get("call_wall")], "gex": n.get("gex")}
    for sym in EXTRA:
        try:
            ch = chart_for(sym)
            s, r = free_levels(sym, ch)
            lv.setdefault(sym, {})["libre"] = {"sup": s, "res": r, "walls": [ch.get("put_wall"), ch.get("call_wall")]}
        except Exception as ex:  # noqa: BLE001
            print("niveles", sym, ex)
    return lv


def bars5(sym):
    h = yf.Ticker(sym).history(period="1d", interval="5m", auto_adjust=False)
    out = []
    now = datetime.now(NY)
    for idx, r in h.iterrows():
        t = idx.tz_convert(NY)
        if (now - t).total_seconds() < 300:      # vela todavía abierta
            continue
        if any(math.isnan(float(r[c])) for c in ("Open", "High", "Low", "Close")):
            continue
        out.append({"t": t.strftime("%H:%M"), "o": float(r["Open"]), "h": float(r["High"]), "l": float(r["Low"]), "c": float(r["Close"])})
    return out


def save(data):
    data["stats"] = stats(data["trades"])
    with open(OUT, "w") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))


def stats(trades):
    def agg(rs):
        rs = [x for x in rs if x is not None]
        w = [x for x in rs if x["r"] > 0]
        return {"n": len(rs), "wins": len(w), "pct": round(100 * len(w) / len(rs), 1) if rs else None,
                "r": round(sum(x["r"] for x in rs), 2), "eur": round(sum(x["eur"] for x in rs), 2)}
    base = [t for t in trades if t.get("r") is not None]
    var = lambda name, sel=lambda t: True: [t["vars"][name] for t in trades if sel(t) and t.get("vars") and t["vars"].get(name) and t["vars"][name].get("r") is not None]
    cerca = lambda t: t.get("dist_pct") is not None and t["dist_pct"] < 0.15
    gpos = lambda t: (t.get("gex") or 0) > 0
    return {"libre": agg(base),
            "base": agg(base), "stop06": agg(var("stop06")), "nivel": agg(var("nivel")),
            "muros": agg([t for t in base if t.get("muro")]),
            "muros_stop06": agg(var("stop06", lambda t: t.get("muro"))),
            "puts_stop06": agg(var("stop06", lambda t: t.get("muro_puts"))),
            "cerca": agg([t for t in base if cerca(t)]),
            "gamma_pos": agg([t for t in base if gpos(t)]),
            "combo": agg([t for t in base if cerca(t) and gpos(t) and t["t_in"] >= "10:00"])}


def push():
    cmds = [
        "git config user.name 'github-actions[bot]'",
        "git config user.email '41898282+github-actions[bot]@users.noreply.github.com'",
        "cp data/robot.json /tmp/robot.json", "git fetch -q origin main", "git reset -q --hard origin/main",
        "cp /tmp/robot.json data/robot.json", "git add data/robot.json",
        "git diff --cached --quiet || git commit -qm \"Robot $(date -u +'%Y-%m-%d %H:%M') UTC\"", "git push -q",
    ]
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    for c in cmds:
        subprocess.run(c, shell=True, cwd=BASE)


def backfill(data):
    """Rellena variantes y marca de muro en operaciones de días anteriores que no las tienen."""
    today = datetime.now(NY).date().isoformat()
    for t in [t for t in data["trades"] if t.get("r") is None and t["date"] < today]:
        try:
            h = yf.Ticker(t["sym"]).history(period="5d", interval="5m", auto_adjust=False).dropna()
            rows = [(i.tz_convert(NY), r) for i, r in h.iterrows() if i.tz_convert(NY).date().isoformat() == t["date"]]
            later = [{"t": i.strftime("%H:%M"), "o": float(r["Open"]), "h": float(r["High"]), "l": float(r["Low"]), "c": float(r["Close"])}
                     for i, r in rows if i.strftime("%H:%M") > t["t_in"]]
            closed = False
            for b in later:
                manage_vars(t, b)
                long = t["side"] == "compra"
                if (b["l"] <= t["stop"]) if long else (b["h"] >= t["stop"]):
                    close_trade(t, t["stop"], b["t"], "stop"); closed = True; break
                if (b["h"] >= t["target"]) if long else (b["l"] <= t["target"]):
                    close_trade(t, t["target"], b["t"], "objetivo"); closed = True; break
            if later:
                if not closed:
                    close_trade(t, later[-1]["c"], later[-1]["t"], "cierre de sesión")
                manage_vars(t, later[-1], final=True)
        except Exception as ex:  # noqa: BLE001
            print("cerrar atrasada", t["sym"], ex)
    todo = [t for t in data["trades"] if "vars" not in t and t.get("r") is not None]
    if not todo:
        return
    try:
        opc = json.load(open(OPC))
    except Exception:  # noqa: BLE001
        opc = {"log": []}
    walls = {(x["date"], x["sym"]): [x.get("put_wall"), x.get("call_wall")] for x in opc.get("log", [])}
    cache = {}
    for t in todo:
        w = walls.get((t["date"], t["sym"]))
        t["muro"] = bool(w and t["level"] in w)
        t["muro_puts"] = bool(w and w[0] == t["level"] and t["side"] == "compra")
        if t["sym"] not in cache:
            try:
                h = yf.Ticker(t["sym"]).history(period="5d", interval="5m", auto_adjust=False).dropna()
                cache[t["sym"]] = [(i.tz_convert(NY), r) for i, r in h.iterrows()]
            except Exception:  # noqa: BLE001
                cache[t["sym"]] = []
        bars = [{"t": i.strftime("%H:%M"), "o": float(r["Open"]), "h": float(r["High"]), "l": float(r["Low"]), "c": float(r["Close"])}
                for i, r in cache[t["sym"]] if i.date().isoformat() == t["date"] and i.strftime("%H:%M") > t["t_in"]]
        if not bars:
            continue
        long = t["side"] == "compra"
        sgn = 1 if long else -1
        dist06 = abs(t["entry"] - (t["level"] - sgn * t["entry"] * 0.006))
        st06 = t["level"] - sgn * t["entry"] * 0.006
        t["vars"] = {"stop06": {"stop": round(st06, 2), "target": round(t["entry"] + sgn * R_TARGET * dist06, 2), "r": None}, "nivel": None}
        for b in bars:
            manage_vars(t, b)
        manage_vars(t, bars[-1], final=True)


def main():
    now = datetime.now(NY)
    today = now.date().isoformat()
    hasta = os.environ.get("ROBOT_HASTA", "16:05")
    limite = time.time() + 225 * 60          # cada trabajo de GitHub dura como mucho 4 h
    try:
        data = json.load(open(OUT))
    except Exception:  # noqa: BLE001
        data = {"go_live": today, "trades": []}
    data.setdefault("trades", [])
    backfill(data)
    levels = load_levels(today)
    data["levels"] = {"date": today, **levels}
    used = {(t["sym"], t["src"], t["level"], t["date"]) for t in data["trades"]}
    last_push = 0
    seen = {}
    while True:
        now = datetime.now(NY)
        if now.strftime("%H:%M") >= hasta or now.weekday() >= 5 or time.time() > limite:
            break
        if now.strftime("%H:%M") < "09:35":
            time.sleep(30)
            continue
        for sym, srcs in levels.items():
            try:
                b = bars5(sym)
            except Exception as ex:  # noqa: BLE001
                print("velas", sym, ex)
                continue
            if len(b) < 2 or seen.get(sym) == b[-1]["t"]:
                continue
            seen[sym] = b[-1]["t"]
            prev, bar = b[-2], b[-1]
            for src, lv in srcs.items():
                for t in [t for t in data["trades"] if t["sym"] == sym and t["src"] == src and t["date"] == today]:
                    manage_vars(t, bar)
                # gestionar abiertas
                for t in [t for t in data["trades"] if t["sym"] == sym and t["src"] == src and t.get("r") is None]:
                    long = t["side"] == "compra"
                    hit_stop = bar["l"] <= t["stop"] if long else bar["h"] >= t["stop"]
                    hit_tgt = bar["h"] >= t["target"] if long else bar["l"] <= t["target"]
                    if hit_stop or hit_tgt:
                        px = t["stop"] if hit_stop else t["target"]
                        close_trade(t, px, bar["t"], "stop" if hit_stop else "objetivo")
                if any(t["sym"] == sym and t["src"] == src and t.get("r") is None for t in data["trades"]):
                    continue
                # nuevas entradas
                for k in lv["sup"]:
                    if (sym, src, k, today) in used:
                        continue
                    if prev["c"] > k and bar["l"] <= k < bar["c"]:
                        open_trade(data, used, sym, src, "compra", k, bar, today, lv)
                        break
                else:
                    for k in lv["res"]:
                        if (sym, src, k, today) in used:
                            continue
                        if prev["c"] < k and bar["h"] >= k > bar["c"]:
                            open_trade(data, used, sym, src, "venta", k, bar, today, lv)
                            break
            time.sleep(0.5)
        save(data)
        if time.time() - last_push > 900:
            push()
            last_push = time.time()
        time.sleep(45)
    # cierre de sesión: liquidar las abiertas al último precio
    if datetime.now(NY).strftime("%H:%M") >= "15:59":
        for t in [t for t in data["trades"] if t.get("r") is None and t["date"] == today]:
            try:
                b = bars5(t["sym"])
                close_trade(t, b[-1]["c"], b[-1]["t"], "cierre de sesión")
            except Exception:  # noqa: BLE001
                pass
        for t in [t for t in data["trades"] if t["date"] == today and t.get("vars")]:
            try:
                manage_vars(t, bars5(t["sym"])[-1], final=True)
            except Exception:  # noqa: BLE001
                pass
    save(data)
    push()


def open_trade(data, used, sym, src, side, k, bar, today, lv=None):
    entry = bar["c"]
    long = side == "compra"
    sgn = 1 if long else -1

    def bracket(stop_pct, target=None):
        stop = k - sgn * entry * stop_pct
        dist = abs(entry - stop)
        tgt = target if target is not None else entry + sgn * R_TARGET * dist
        return {"stop": round(stop, 2), "target": round(tgt, 2), "r": None}

    nxt = None
    if lv:
        lvls = sorted(set(lv["sup"]) | set(lv["res"]))
        cand = [x for x in lvls if (x > entry if long else x < entry)]
        if cand:
            nxt = min(cand) if long else max(cand)
    base = bracket(STOP_PCT)
    t = {"date": today, "sym": sym, "src": src, "side": side, "level": k, "t_in": bar["t"], "entry": round(entry, 2),
         "stop": base["stop"], "target": base["target"], "r": None,
         "muro": bool(lv and k in (lv.get("walls") or [])),
         "muro_puts": bool(lv and (lv.get("walls") or [None])[0] == k and side == "compra"),
         "dist_pct": round(100 * abs(entry / k - 1), 3),
         "gex": lv.get("gex") if lv else None,
         "vars": {"stop06": bracket(0.006), "nivel": bracket(STOP_PCT, nxt) if nxt else None}}
    data["trades"].append(t)
    used.add((sym, src, k, today))
    ntfy(f"Robot: {side} {sym}", f"Nivel {k}{' (muro)' if t['muro'] else ''}. Entrada {t['entry']}, stop {t['stop']}, objetivo {t['target']} (velas de 5 min, simulado)")
    print("ENTRA", t)


def manage_vars(t, bar, final=False):
    long = t["side"] == "compra"
    for name, v in (t.get("vars") or {}).items():
        if not v or v.get("r") is not None:
            continue
        dist = abs(t["entry"] - v["stop"])
        if final:
            px, why = bar["c"], "cierre de sesión"
        else:
            hs = bar["l"] <= v["stop"] if long else bar["h"] >= v["stop"]
            ht = bar["h"] >= v["target"] if long else bar["l"] <= v["target"]
            if not (hs or ht):
                continue
            px, why = (v["stop"], "stop") if hs else (v["target"], "objetivo")
        move = (px - t["entry"]) if long else (t["entry"] - px)
        v["exit"], v["why"] = round(px, 2), why
        v["r"] = round(move / dist, 2) if dist else 0
        v["eur"] = round(v["r"] * RISK_EUR - FEES_EUR, 2)


def close_trade(t, px, when, why):
    dist = abs(t["entry"] - t["stop"])
    move = (px - t["entry"]) if t["side"] == "compra" else (t["entry"] - px)
    t["exit"] = round(px, 2)
    t["t_out"] = when
    t["why"] = why
    t["r"] = round(move / dist, 2) if dist else 0
    t["eur"] = round(t["r"] * RISK_EUR - FEES_EUR, 2)
    ntfy(f"Robot: sale {t['sym']} ({why})", f"{t['side']} desde {t['entry']} a {t['exit']}: {t['r']:+.2f} R ({t['eur']:+.2f} €)")
    print("SALE", t)


if __name__ == "__main__":
    main()
