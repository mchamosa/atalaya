#!/usr/bin/env bash
# Publica solo los ficheros del investigador, sobre la última versión de main.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
RUTAS=(scripts/investigador data/investigador investigador.html)
TMP=$(mktemp -d); tar --exclude=__pycache__ --exclude=data/investigador/continuo.json --exclude=data/investigador/nasdaq.json -cf "$TMP/inv.tar" "${RUTAS[@]}"
W=$(mktemp -d); trap 'git worktree remove --force "$W/w" 2>/dev/null || true' EXIT
for i in 1 2 3 4; do
  git fetch -q origin main
  git worktree remove --force "$W/w" 2>/dev/null || true
  git worktree add -q --no-checkout --detach "$W/w" FETCH_HEAD
  git -C "$W/w" sparse-checkout set --no-cone /scripts/investigador/ /data/investigador/ /investigador.html
  git -C "$W/w" checkout -q
  tar -xf "$TMP/inv.tar" -C "$W/w"
  git -C "$W/w" add --sparse "${RUTAS[@]}"
  if git -C "$W/w" diff --cached --quiet; then echo "sin cambios"; exit 0; fi
  git -C "$W/w" commit -qm "${1:-Investigador}"
  if git -C "$W/w" push -q origin HEAD:main; then echo "publicado"; exit 0; fi
  sleep 8
done
echo "no se pudo publicar"; exit 1
