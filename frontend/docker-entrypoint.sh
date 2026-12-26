#!/bin/sh
set -e

WORKERS=${GUNICORN_WORKERS:-2}
THREADS=${GUNICORN_THREADS:-8}
TIMEOUT=${GUNICORN_TIMEOUT:-120}
KEEP_ALIVE=${GUNICORN_KEEP_ALIVE:-5}
LOG_LEVEL=${LOG_LEVEL:-info}
PORT=${PORT:-2008}

SSL_ARGS=""
SSL_CERT=${SSL_CERT:-}
SSL_KEY=${SSL_KEY:-}
if [ -n "$SSL_CERT" ] && [ -n "$SSL_KEY" ] && [ -f "$SSL_CERT" ] && [ -f "$SSL_KEY" ]; then
    echo "SSL certificates detected, enabling HTTPS on port ${PORT}..."
    SSL_ARGS="--certfile=${SSL_CERT} --keyfile=${SSL_KEY}"
else
    echo "Starting Mandala FE Gateway (Python) in HTTP mode on port ${PORT}..."
fi

exec gunicorn \
    --preload \
    -w "$WORKERS" \
    -k gthread \
    --threads "$THREADS" \
    --timeout "$TIMEOUT" \
    --keep-alive "$KEEP_ALIVE" \
    --log-level "$(echo "$LOG_LEVEL" | tr '[:upper:]' '[:lower:]')" \
    -b "0.0.0.0:${PORT}" \
    $SSL_ARGS \
    api:app
