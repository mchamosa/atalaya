"""Robot de niveles: vigila velas de 5 minutos durante la sesión de Nueva York y apunta
operaciones simuladas de rebote en niveles de opciones (gratis) y en los de OFFLIT (capturas).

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
FEES_EUR = 1.5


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
        lv.setdefault(sym, {})["libre"] = {"sup": s, "res": r}
    for sym in EXTRA:
        try:
            s, r = free_levels(sym, chart_for(sym))
            lv.setdefault(sym, {})["libre"] = {"sup": s, "res": r}
        except Exception as ex:  # noqa: BLE001
            print("niveles", sym, ex)
    try:
        off = json.load(open(OFF))
    except Exception:  # noqa: BLE001
        off = {"log": []}
    for x in off.get("log", []):
        if x["date"] != today or x["sym"].startswith("^"):
            continue
        sup = sorted({l["price"] for l in x["levels"] if l["type"].startswith(("suelo", "proteccion"))})
        res = sorted({l["price"] for l in x["levels"] if l["type"].startswith("techo")})
        lv.setdefault(x["sym"], {})["offlit"] = {"sup": sup, "res": res}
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
    out = {}
    for src in ("libre", "offlit"):
        cl = [t for t in trades if t["src"] == src and t.get("r") is not None]
        w = [t for t in cl if t["r"] > 0]
        out[src] = {"n": len(cl), "wins": len(w), "pct": round(100 * len(w) / len(cl), 1) if cl else None,
                    "r": round(sum(t["r"] for t in cl), 2), "eur": round(sum(t["eur"] for t in cl), 2)}
    return out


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


def main():
    now = datetime.now(NY)
    today = now.date().isoformat()
    hasta = os.environ.get("ROBOT_HASTA", "16:05")
    try:
        data = json.load(open(OUT))
    except Exception:  # noqa: BLE001
        data = {"go_live": today, "trades": []}
    data.setdefault("trades", [])
    levels = load_levels(today)
    data["levels"] = {"date": today, **levels}
    used = {(t["sym"], t["src"], t["level"], t["date"]) for t in data["trades"]}
    last_push = 0
    seen = {}
    while True:
        now = datetime.now(NY)
        if now.strftime("%H:%M") >= hasta or now.weekday() >= 5:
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
                        open_trade(data, used, sym, src, "compra", k, bar, today)
                        break
                else:
                    for k in lv["res"]:
                        if (sym, src, k, today) in used:
                            continue
                        if prev["c"] < k and bar["h"] >= k > bar["c"]:
                            open_trade(data, used, sym, src, "venta", k, bar, today)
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
    save(data)
    push()


def open_trade(data, used, sym, src, side, k, bar, today):
    entry = bar["c"]
    risk = entry * STOP_PCT
    stop = k - risk if side == "compra" else k + risk
    dist = abs(entry - stop)
    target = entry + R_TARGET * dist if side == "compra" else entry - R_TARGET * dist
    t = {"date": today, "sym": sym, "src": src, "side": side, "level": k, "t_in": bar["t"], "entry": round(entry, 2),
         "stop": round(stop, 2), "target": round(target, 2), "r": None}
    data["trades"].append(t)
    used.add((sym, src, k, today))
    tag = "OFFLIT" if src == "offlit" else "gratis"
    ntfy(f"Robot: {side} {sym}", f"Nivel {k} ({tag}). Entrada {t['entry']}, stop {t['stop']}, objetivo {t['target']} (velas de 5 min, simulado)")
    print("ENTRA", t)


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
