"""Rehace las entradas del robot con distintos stops y objetivos (velas de 5 min de Yahoo)."""
import json, os, subprocess, sys
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "yfinance"], check=False)
import yfinance as yf
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
trades = json.load(open(os.path.join(ROOT, "data", "robot.json")))["trades"]
STOPS = [0.0015, 0.002, 0.0025, 0.003, 0.0035, 0.0045, 0.005, 0.006, 0.008, 0.01]
TGTS = [1.0, 1.5, 2.0, 3.0, None]          # None = sin objetivo, hasta el cierre
cache = {}
res = {}
used = 0
for t in trades:
    if t["sym"] not in cache:
        h = yf.Ticker(t["sym"]).history(period="10d", interval="5m", auto_adjust=False).dropna()
        cache[t["sym"]] = [(i.tz_convert(NY), r) for i, r in h.iterrows()]
    bars = [(float(r["High"]), float(r["Low"]), float(r["Close"])) for i, r in cache[t["sym"]]
            if i.date().isoformat() == t["date"] and i.strftime("%H:%M") > t["t_in"]]
    if not bars:
        continue
    used += 1
    long = t["side"] == "compra"
    sgn = 1 if long else -1
    for sp in STOPS:
        stop = t["level"] - sgn * t["entry"] * sp
        dist = abs(t["entry"] - stop)
        for tg in TGTS:
            target = t["entry"] + sgn * tg * dist if tg else None
            r = None
            for hi, lo, cl in bars:
                if (lo <= stop) if long else (hi >= stop):
                    r = -1.0; break
                if target is not None and ((hi >= target) if long else (lo <= target)):
                    r = tg; break
            if r is None:
                r = sgn * (bars[-1][2] - t["entry"]) / dist
            key = f"{sp*100:.2f}|{tg if tg else 'cierre'}"
            a = res.setdefault(key, {"n": 0, "wins": 0, "r": 0.0, "eur": 0.0, "muros_r": 0.0, "muros_n": 0})
            a["n"] += 1; a["wins"] += r > 0; a["r"] += r; a["eur"] += r * 10 - 1.5
            if t.get("muro"):
                a["muros_n"] += 1; a["muros_r"] += r
for a in res.values():
    a["r"] = round(a["r"], 2); a["eur"] = round(a["eur"], 1); a["muros_r"] = round(a["muros_r"], 2)
    a["pct"] = round(100 * a["wins"] / a["n"], 1) if a["n"] else None
out = {"operaciones": used, "res": res}
json.dump(out, open(os.path.join(ROOT, "data", "investigacion_robot_stops.json"), "w"), ensure_ascii=False, indent=1)
for k, a in sorted(res.items(), key=lambda kv: -kv[1]["eur"])[:12]:
    print(k, a)
