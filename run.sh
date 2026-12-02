#!/bin/sh
# One-command start: ./run.sh   (then open http://127.0.0.1:8787)
cd "$(dirname "$0")"
[ -f .env ] && set -a && . ./.env && set +a
( sleep 2; command -v open >/dev/null && open "http://127.0.0.1:${PORT:-8787}" ) &
exec python3 server.py
