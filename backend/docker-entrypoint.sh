#!/bin/sh
set -e

WORKERS=${GUNICORN_WORKERS:-3}
THREADS=${GUNICORN_THREADS:-4}
TIMEOUT=${GUNICORN_TIMEOUT:-600}
MAX_REQUESTS=${GUNICORN_MAX_REQUESTS:-100}
MAX_REQUESTS_JITTER=${GUNICORN_MAX_REQUESTS_JITTER:-10}
PORT=${PORT:-8448}

# Remove any orphaned download temp files left behind by previous crashes/restarts
rm -f /tmp/mandala_dl_* 2>/dev/null || true

SSL_ARGS=""
TLS_CERT_PATH=${TLS_CERT_PATH:-}
TLS_KEY_PATH=${TLS_KEY_PATH:-}
if [ -n "$TLS_CERT_PATH" ] && [ -n "$TLS_KEY_PATH" ] && [ -f "$TLS_CERT_PATH" ] && [ -f "$TLS_KEY_PATH" ]; then
    echo "🔒 SSL certificates detected, enabling HTTPS..."
    SSL_ARGS="--certfile=${TLS_CERT_PATH} --keyfile=${TLS_KEY_PATH}"
else
    echo "🌐 Starting in HTTP mode on port ${PORT}..."
fi

exec gunicorn \
    -w "$WORKERS" \
    --threads "$THREADS" \
    --worker-class gthread \
    --max-requests "$MAX_REQUESTS" \
    --max-requests-jitter "$MAX_REQUESTS_JITTER" \
    --timeout "$TIMEOUT" \
    -b "0.0.0.0:${PORT}" \
    $SSL_ARGS \
    api:app
