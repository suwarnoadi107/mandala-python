"""
Request & Conversion History Tracker Module.

Provides thread-safe tracking of API request history, query parameters,
conversion formats, response statuses, execution timings, and aggregated statistics.
Backed by Redis when available (unified across Gunicorn workers) with in-memory fallback.
"""

import os
import sys
import json
import time
import threading
from collections import deque
from datetime import datetime
from flask import request, g, has_app_context, current_app

try:
    import redis as _redis_lib
except ImportError:
    _redis_lib = None

MAX_HISTORY_ITEMS = 500
HISTORY_REDIS_KEY = "mandala_be_request_history"
HISTORY_SEQ_KEY = "mandala_be_request_history_seq"


class RequestTracker:
    """
    Thread-safe request and conversion history tracker shared via Redis with in-memory fallback.
    """

    def __init__(self, maxlen=MAX_HISTORY_ITEMS):
        self._maxlen = maxlen
        self._history = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._counter = 0
        self._redis_client = None
        self._redis_init_attempted = False

    def _get_redis(self):
        argv0 = sys.argv[0] if sys.argv else ""
        if "unittest" in argv0 or "pytest" in argv0:
            if not (has_app_context() and current_app.config.get("REDIS_HISTORY_IN_TESTING")):
                return None
        if has_app_context() and current_app.config.get("TESTING") and not current_app.config.get("REDIS_HISTORY_IN_TESTING"):
            return None
        if _redis_lib is None:
            return None
        if not self._redis_init_attempted:
            self._redis_init_attempted = True
            host = os.getenv("CACHE_REDIS_HOST", "127.0.0.1")
            port = int(os.getenv("CACHE_REDIS_PORT", "6379"))
            password = os.getenv("CACHE_REDIS_PASSWORD") or None
            timeout = float(os.getenv("CACHE_REDIS_TIMEOUT", "2"))
            try:
                client = _redis_lib.Redis(
                    host=host,
                    port=port,
                    password=password,
                    socket_connect_timeout=timeout,
                    socket_timeout=timeout,
                    decode_responses=True,
                )
                client.ping()
                self._redis_client = client
            except Exception:
                self._redis_client = None
        return self._redis_client

    def add_record(self, record: dict):
        client = self._get_redis()
        if client is not None:
            try:
                rec_id = int(client.incr(HISTORY_SEQ_KEY))
                rec_copy = dict(record)
                rec_copy["id"] = rec_id
                pipe = client.pipeline()
                pipe.lpush(HISTORY_REDIS_KEY, json.dumps(rec_copy))
                pipe.ltrim(HISTORY_REDIS_KEY, 0, self._maxlen - 1)
                pipe.execute()
                return
            except Exception:
                pass

        with self._lock:
            self._counter += 1
            record["id"] = self._counter
            self._history.appendleft(record)

    def _load_all_items(self):
        client = self._get_redis()
        if client is not None:
            try:
                raw_items = client.lrange(HISTORY_REDIS_KEY, 0, self._maxlen - 1)
                return [json.loads(x) for x in raw_items]
            except Exception:
                pass

        with self._lock:
            return list(self._history)

    def get_history(self, limit=None, datatype=None, endpoint=None):
        items = self._load_all_items()

        if datatype:
            datatype = datatype.lower().strip()
            items = [item for item in items if item.get("datatype", "").lower() == datatype]

        if endpoint:
            endpoint = endpoint.lower().strip()
            items = [item for item in items if endpoint in item.get("endpoint", "").lower()]

        if limit and isinstance(limit, int) and limit > 0:
            items = items[:limit]

        return items

    def clear(self):
        client = self._get_redis()
        if client is not None:
            try:
                client.delete(HISTORY_REDIS_KEY, HISTORY_SEQ_KEY)
            except Exception:
                pass

        with self._lock:
            self._history.clear()

    def get_stats(self):
        items = self._load_all_items()

        total_requests = len(items)
        if total_requests == 0:
            return {
                "total_requests": 0,
                "avg_duration_ms": 0,
                "status_counts": {},
                "datatype_counts": {},
                "format_counts": {},
                "top_datanames": [],
            }

        durations = [item.get("duration_ms", 0) for item in items if "duration_ms" in item]
        avg_duration = round(sum(durations) / len(durations), 2) if durations else 0

        status_counts = {}
        datatype_counts = {}
        format_counts = {}
        dataname_counts = {}

        for item in items:
            status = str(item.get("status_code", 200))
            status_counts[status] = status_counts.get(status, 0) + 1

            dtype = item.get("datatype") or "other"
            datatype_counts[dtype] = datatype_counts.get(dtype, 0) + 1

            fmt = item.get("format") or "json"
            format_counts[fmt] = format_counts.get(fmt, 0) + 1

            dname = item.get("dataname")
            if dname and dname != "-":
                dataname_counts[dname] = dataname_counts.get(dname, 0) + 1

        top_datanames = sorted(
            [{"name": k, "count": v} for k, v in dataname_counts.items()],
            key=lambda x: x["count"],
            reverse=True
        )[:5]

        return {
            "total_requests": total_requests,
            "avg_duration_ms": avg_duration,
            "status_counts": status_counts,
            "datatype_counts": datatype_counts,
            "format_counts": format_counts,
            "top_datanames": top_datanames,
        }


# Global singleton instance
tracker = RequestTracker()


def init_request_tracker(app):
    """
    Registers request timing and tracking hooks on a Flask application instance.
    """

    @app.before_request
    def before_request_hook():
        g.start_time = time.time()

    @app.after_request
    def after_request_hook(response):
        # Ignore static assets and history management endpoints
        if request.path.startswith('/static/') or request.path.endswith('/history/clear'):
            return response

        start_t = getattr(g, 'start_time', None)
        duration_ms = round((time.time() - start_t) * 1000, 2) if start_t else 0.0
        response.headers["X-Response-Time"] = f"{duration_ms:.2f}ms"

        datatype = request.args.get("datatype", "-")
        dataname = request.args.get("dataname", "-")
        location = request.args.get("location", "-")
        fmt = request.args.get("format", "json" if not request.path.endswith("/download") else "netcdf")
        client_ip = request.headers.get("X-Forwarded-For", request.remote_addr or "127.0.0.1")

        record = {
            "timestamp": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC"),
            "method": request.method,
            "endpoint": request.path,
            "query_string": request.query_string.decode('utf-8', errors='ignore'),
            "query_params": dict(request.args),
            "datatype": datatype,
            "dataname": dataname,
            "location": location,
            "format": fmt,
            "status_code": response.status_code,
            "duration_ms": duration_ms,
            "client_ip": client_ip,
        }

        tracker.add_record(record)

        # Structured access log to stdout for /internal/* endpoints in production
        if request.path.startswith("/internal/") and not (has_app_context() and current_app.config.get("TESTING")):
            cache_hdr = response.headers.get("X-Cache", "-")
            sf_hdr = response.headers.get("X-Singleflight", "-")
            content_len = response.calculate_content_length()
            bytes_str = str(content_len) if content_len is not None else "-"
            sys.stdout.write(
                f"[API] ts={record['timestamp']} method={request.method} path={request.path} "
                f"status={response.status_code} cache={cache_hdr} sf={sf_hdr} "
                f"duration_ms={duration_ms:.2f} datatype={datatype} dataname={dataname} "
                f"bytes={bytes_str} client={client_ip}\n"
            )
            sys.stdout.flush()

        return response
