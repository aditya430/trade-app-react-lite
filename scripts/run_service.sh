#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
export PYTHONDONTWRITEBYTECODE=1
exec python -m uvicorn app.api_server:app --host "${LITE_HOST:-127.0.0.1}" --port "${LITE_PORT:-8001}" --workers 1
