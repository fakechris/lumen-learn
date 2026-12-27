#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
umask 077
export LUMEN_STUDENT_ONLY=1
exec .venv/bin/uvicorn server.app:app --host 127.0.0.1 --port "${PORT:-8000}"
