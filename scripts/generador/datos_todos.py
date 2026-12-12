#!/usr/bin/env python3
"""Atalaya · Generador · descarga todos los activos activos de activos.json repartiendo el tiempo.
Primero los que ya están casi completos (rápidos) y luego reparte lo que quede entre los demás.
    python scripts/generador/datos_todos.py 30
"""
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
total = float(sys.argv[1]) if len(sys.argv) > 1 else 30
act = json.loads((ROOT / "data/generador/activos.json").read_text(encoding="utf-8"))
claves = [k for k, v in act.items() if isinstance(v, dict) and v.get("activo", True)]


def pendientes(k):
    f = ROOT / "data/generador" / k / "meta.json"
    if not f.exists():
        return 999
    return len(json.loads(f.read_text()).get("huecos", []))


claves.sort(key=pendientes)
t_end = time.time() + total * 60
for i, k in enumerate(claves):
    left = (t_end - time.time()) / 60
    if left < 0.5:
        print(f"{k}: sin tiempo en esta vuelta")
        continue
    falta = pendientes(k)
    # los casi completos con poco tiempo; el resto se reparte a partes iguales
    restantes = len(claves) - i
    mins = min(left, 3.0) if falta <= 3 else max(1.0, left / restantes)
    print(f"== {k} ({act[k]['sym']}): {falta if falta != 999 else 'todos los'} meses pendientes, {mins:.1f} min", flush=True)
    subprocess.run([sys.executable, "-u", str(ROOT / "scripts/generador/datos_oro.py"), k, f"{mins:.2f}"], check=False)
