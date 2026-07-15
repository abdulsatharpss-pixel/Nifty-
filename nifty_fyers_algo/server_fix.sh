#!/usr/bin/env bash
set -euo pipefail

# Run from /root/Trade2 or from the project folder.
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

echo "Project: $PROJECT_DIR"

# Pick Python 3.12 if available, else python3.
PY_BIN="${PY_BIN:-python3.12}"
if ! command -v "$PY_BIN" >/dev/null 2>&1; then
  PY_BIN="python3"
fi

echo "Using base Python: $($PY_BIN --version)"

if [ ! -d venv ]; then
  "$PY_BIN" -m venv venv
fi

VENV_PY="$PROJECT_DIR/venv/bin/python"

echo "Venv Python: $($VENV_PY --version)"

$VENV_PY -m pip install --upgrade pip setuptools wheel
$VENV_PY -m pip uninstall -y fyers-apiv3 fyers_apiv3 || true
$VENV_PY -m pip install --no-cache-dir -r requirements.txt

# Explicitly ensure NiceGUI web dependencies exist.
$VENV_PY -m pip install --no-cache-dir fastapi starlette pydantic "uvicorn[standard]" six

echo "Verifying imports..."
$VENV_PY - <<'PY'
import sys
print('python:', sys.executable)
from fastapi.responses import JSONResponse
import fastapi, nicegui, uvicorn, six
print('fastapi:', fastapi.__version__, fastapi.__file__)
print('nicegui:', nicegui.__file__)
print('uvicorn:', uvicorn.__file__)
print('six:', six.__version__, six.__file__)
print('ALL IMPORTS OK')
PY

echo "Done. Start manually with:"
echo "$VENV_PY app.py"
echo ""
echo "PM2 start command:"
echo "pm2 delete app || true"
echo "pm2 start $PROJECT_DIR/app.py --name app --interpreter $VENV_PY --cwd $PROJECT_DIR"
