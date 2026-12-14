#!/usr/bin/env bash
# ============================================================
#  Pump alert clone - Linux / macOS launcher
#  ./start.sh              run in the foreground
#  ./start.sh --once       single pass, then exit
#  ./start.sh --dry-run    print alerts instead of sending
# ============================================================
set -euo pipefail
cd "$(dirname "$0")"

PY=${PYTHON:-python3}
command -v "$PY" >/dev/null 2>&1 || { echo "[ERROR] python3 not found"; exit 1; }

if [ ! -f config.json ]; then
  echo "[setup] creating config.json from the template"
  cp config.example.json config.json
  echo "[setup] edit config.json (bot_token, chat_ids) then run:"
  echo "        $PY -m src.main --test-telegram"
  exit 0
fi

if ! "$PY" -c "import requests, bs4, lxml" >/dev/null 2>&1; then
  echo "[setup] installing dependencies"
  "$PY" -m pip install --user -r requirements.txt
fi

mkdir -p data logs
exec "$PY" -m src.main --config config.json "$@"
