#!/usr/bin/env bash
# run.sh — macOS 런처 (2026-09-25). venv 는 OneDrive 밖 ~/.venvs/ustrade, 첫 실행 시 requirements.txt 설치.
# 사용: bash run.sh dashboard [args]   → dashboard/server.py (포트 8765)
#       bash run.sh static             → 정적 서빙 8788
#       bash run.sh <python 인자...>    → venv python 으로 임의 실행 (예: bash run.sh tools/run_tests.py)
set -euo pipefail
cd "$(dirname "$0")"
VENV="$HOME/.venvs/ustrade"
PY="$(command -v python3.13 || command -v python3.12 || command -v python3)"
if [ ! -x "$VENV/bin/python" ]; then
  echo "[ustrade] venv 생성: $VENV"; "$PY" -m venv "$VENV"
  "$VENV/bin/python" -m pip install --quiet -r requirements.txt
fi
case "${1:-}" in
  dashboard) shift; exec "$VENV/bin/python" dashboard/server.py "$@";;
  static)    exec "$VENV/bin/python" -m http.server 8788 --directory dashboard;;
  "")        echo "usage: bash run.sh dashboard|static|<python args>"; exit 2;;
  *)         exec "$VENV/bin/python" "$@";;
esac
