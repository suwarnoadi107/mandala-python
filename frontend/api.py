import os
import json
import gzip
import time
import logging
import sqlite3
import base64
import hashlib
import hmac
from datetime import datetime, timedelta, timezone
from functools import wraps
from flask import Flask, request, jsonify, Response, stream_with_context, g
import requests
from requests.adapters import HTTPAdapter
import urllib3
from flask_caching import Cache
from flask_cors import CORS
from flask_jwt_extended import (
    JWTManager, create_access_token, create_refresh_token,
    jwt_required, verify_jwt_in_request, get_jwt_identity, get_jwt
)
from flasgger import Swagger
from werkzeug.security import generate_password_hash, check_password_hash
from dotenv import load_dotenv
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives import padding

# Load environment variables from .env file
load_dotenv()

# Suppress noisy TLS warnings for internal self-signed upstream certificates
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# Structured application logging
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("mandala_lta_fe")

# Shared pooled HTTP session for upstream calls (connection & TLS reuse)
HTTP_POOL_CONNECTIONS = int(os.getenv("HTTP_POOL_CONNECTIONS", 32))
HTTP_POOL_MAXSIZE = int(os.getenv("HTTP_POOL_MAXSIZE", 64))
http_session = requests.Session()
_http_adapter = HTTPAdapter(
    pool_connections=HTTP_POOL_CONNECTIONS,
    pool_maxsize=HTTP_POOL_MAXSIZE
)
http_session.mount("http://", _http_adapter)
http_session.mount("https://", _http_adapter)

# Explicit upstream timeouts: (connect_timeout_sec, read_timeout_sec)
UPSTREAM_CONNECT_TIMEOUT = float(os.getenv("UPSTREAM_CONNECT_TIMEOUT", 20))
UPSTREAM_DATA_READ_TIMEOUT = float(os.getenv("UPSTREAM_DATA_READ_TIMEOUT", 45))
UPSTREAM_META_READ_TIMEOUT = float(os.getenv("UPSTREAM_META_READ_TIMEOUT", 10))
UPSTREAM_WMS_READ_TIMEOUT = float(os.getenv("UPSTREAM_WMS_READ_TIMEOUT", 30))
UPSTREAM_WMS_SERVICE_READ_TIMEOUT = float(os.getenv("UPSTREAM_WMS_SERVICE_READ_TIMEOUT", 120))
UPSTREAM_DOWNLOAD_READ_TIMEOUT = float(os.getenv("UPSTREAM_DOWNLOAD_READ_TIMEOUT", 120))

DATA_TIMEOUT = (UPSTREAM_CONNECT_TIMEOUT, UPSTREAM_DATA_READ_TIMEOUT)
META_TIMEOUT = (UPSTREAM_CONNECT_TIMEOUT, UPSTREAM_META_READ_TIMEOUT)
WMS_TIMEOUT = (UPSTREAM_CONNECT_TIMEOUT, UPSTREAM_WMS_READ_TIMEOUT)
WMS_SERVICE_TIMEOUT = (UPSTREAM_CONNECT_TIMEOUT, UPSTREAM_WMS_SERVICE_READ_TIMEOUT)
DOWNLOAD_TIMEOUT = (UPSTREAM_CONNECT_TIMEOUT, UPSTREAM_DOWNLOAD_READ_TIMEOUT)

# Dynamic Cache TTLs (in seconds)
DATA_CACHE_TIMEOUT = int(os.getenv("DATA_CACHE_TIMEOUT", 300))
DATA_CACHE_TTL_MODEL = int(os.getenv("DATA_CACHE_TTL_MODEL", 1800))          # 30 min for model forecasts
DATA_CACHE_TTL_HISTORICAL = int(os.getenv("DATA_CACHE_TTL_HISTORICAL", 21600))  # 6 hours for past/final data
DATA_CACHE_TTL_OBS = int(os.getenv("DATA_CACHE_TTL_OBS", 300))               # 5 min for near-realtime obs
DATA_CACHE_TTL_GRID = int(os.getenv("DATA_CACHE_TTL_GRID", 300))             # 5 min for radar/grid
META_CACHE_TIMEOUT = int(os.getenv("META_CACHE_TIMEOUT", 600))
HEALTH_CACHE_TIMEOUT = int(os.getenv("HEALTH_CACHE_TIMEOUT", 60))
NEARBY_STATIONS_CACHE_TIMEOUT = int(os.getenv("NEARBY_STATIONS_CACHE_TIMEOUT", 60))

# Priority 2: Cache Key Normalization (Model Coord Rounding), Singleflight Lock, Gzip Compression
MODEL_COORD_PRECISION = int(os.getenv("MODEL_COORD_PRECISION", 2))
SINGLEFLIGHT_ENABLED = os.getenv("SINGLEFLIGHT_ENABLED", "true").lower() == "true"
SINGLEFLIGHT_LOCK_TTL = int(os.getenv("SINGLEFLIGHT_LOCK_TTL", 60))
SINGLEFLIGHT_WAIT_TIMEOUT = float(os.getenv("SINGLEFLIGHT_WAIT_TIMEOUT", 45.0))
SINGLEFLIGHT_POLL_INTERVAL = float(os.getenv("SINGLEFLIGHT_POLL_INTERVAL", 0.15))

GZIP_ENABLED = os.getenv("GZIP_ENABLED", "true").lower() == "true"
GZIP_MIN_SIZE = int(os.getenv("GZIP_MIN_SIZE", 1024))
GZIP_COMPRESS_LEVEL = int(os.getenv("GZIP_COMPRESS_LEVEL", 6))
GZIP_MIMETYPES = {
    "application/json",
    "text/plain",
    "text/html",
    "text/csv",
    "application/xml",
    "text/xml",
}

app = Flask(__name__)
CORS(
    app,
    resources={
        r"/API/*": {"origins": "*"},
        r"/wms*": {"origins": "*"},
        r"/metadata/wms/*": {"origins": "*"}
    },
    supports_credentials=True
)

# --- Environment Credentials & Config ---
DEFAULT_ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
DEFAULT_ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "demo-admin-pass")

DEFAULT_SUPER_ADMIN_USERNAME = os.getenv("SUPER_ADMIN_USERNAME", "super_admin")
DEFAULT_SUPER_ADMIN_PASSWORD = os.getenv("SUPER_ADMIN_PASSWORD", "demo-superadmin-pass")

DEFAULT_USER_USERNAME = os.getenv("USER_USERNAME", "user")
DEFAULT_USER_PASSWORD = os.getenv("USER_PASSWORD", "demo-user-pass")


# --- Encryption Helpers for Database Credentials ---
def _get_encryption_key() -> bytes:
    secret = os.getenv("DB_ENCRYPTION_KEY", "change-me-local-demo-db-encryption-key")
    return hashlib.sha256(secret.encode("utf-8")).digest()


def encrypt_username(username: str) -> str:
    """
    Encrypt username deterministically using AES-256-CBC with HMAC-derived IV.
    This allows SQL queries like 'WHERE username = ?' to work while ensuring
    raw usernames are not stored in cleartext in the database.
    """
    if not username:
        return username
    if str(username).startswith("ENC:U:"):
        return username
    key = _get_encryption_key()
    iv = hmac.new(key, username.encode("utf-8"), hashlib.sha256).digest()[:16]
    padder = padding.PKCS7(128).padder()
    padded_data = padder.update(username.encode("utf-8")) + padder.finalize()
    cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
    encryptor = cipher.encryptor()
    ct = encryptor.update(padded_data) + encryptor.finalize()
    enc_bytes = iv + ct
    return "ENC:U:" + base64.b64encode(enc_bytes).decode("utf-8")


def decrypt_username(enc_username: str) -> str:
    """
    Decrypt database username stored with ENC:U: prefix.
    Returns plain text username.
    """
    if not enc_username or not str(enc_username).startswith("ENC:U:"):
        return enc_username
    try:
        raw_b64 = enc_username[6:]
        enc_bytes = base64.b64decode(raw_b64)
        if len(enc_bytes) < 17:
            return enc_username
        iv = enc_bytes[:16]
        ct = enc_bytes[16:]
        key = _get_encryption_key()
        cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
        decryptor = cipher.decryptor()
        padded_data = decryptor.update(ct) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        data = unpadder.update(padded_data) + unpadder.finalize()
        return data.decode("utf-8")
    except Exception:
        return enc_username


def encrypt_password_hash(pwd_hash: str) -> str:
    """
    Encrypt hashed password using AES-256-CBC with a random IV.
    Ensures password hashes in the database are encrypted at rest.
    """
    if not pwd_hash:
        return pwd_hash
    if str(pwd_hash).startswith("ENC:P:"):
        return pwd_hash
    key = _get_encryption_key()
    iv = os.urandom(16)
    padder = padding.PKCS7(128).padder()
    padded_data = padder.update(pwd_hash.encode("utf-8")) + padder.finalize()
    cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
    encryptor = cipher.encryptor()
    ct = encryptor.update(padded_data) + encryptor.finalize()
    enc_bytes = iv + ct
    return "ENC:P:" + base64.b64encode(enc_bytes).decode("utf-8")


def decrypt_password_hash(enc_pwd_hash: str) -> str:
    """
    Decrypt password hash stored with ENC:P: prefix.
    Returns plain text password hash.
    """
    if not enc_pwd_hash or not str(enc_pwd_hash).startswith("ENC:P:"):
        return enc_pwd_hash
    try:
        raw_b64 = enc_pwd_hash[6:]
        enc_bytes = base64.b64decode(raw_b64)
        if len(enc_bytes) < 17:
            return enc_pwd_hash
        iv = enc_bytes[:16]
        ct = enc_bytes[16:]
        key = _get_encryption_key()
        cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
        decryptor = cipher.decryptor()
        padded_data = decryptor.update(ct) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        data = unpadder.update(padded_data) + unpadder.finalize()
        return data.decode("utf-8")
    except Exception:
        return enc_pwd_hash


# --- 1. Database Initialization (User Management & RBAC) ---
DB_PATH = os.getenv("USER_DB_PATH", "users.db")

def init_db():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'user',
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()

    # Migration: Encrypt any unencrypted existing records in DB
    cursor.execute("SELECT id, username, password_hash FROM users")
    rows = cursor.fetchall()
    for row_id, raw_u, raw_p in rows:
        needs_update = False
        enc_u = raw_u
        enc_p = raw_p
        if not str(raw_u).startswith("ENC:U:"):
            enc_u = encrypt_username(raw_u)
            needs_update = True
        if not str(raw_p).startswith("ENC:P:"):
            enc_p = encrypt_password_hash(raw_p)
            needs_update = True
        if needs_update:
            cursor.execute("UPDATE users SET username = ?, password_hash = ? WHERE id = ?", (enc_u, enc_p, row_id))
    if rows:
        conn.commit()

    # Seed default Admin account if empty
    cursor.execute("SELECT COUNT(*) FROM users")
    if cursor.fetchone()[0] == 0:
        cursor.execute(
            "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
            (encrypt_username(DEFAULT_ADMIN_USERNAME), encrypt_password_hash(generate_password_hash(DEFAULT_ADMIN_PASSWORD)), "admin")
        )
        cursor.execute(
            "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
            (encrypt_username(DEFAULT_SUPER_ADMIN_USERNAME), encrypt_password_hash(generate_password_hash(DEFAULT_SUPER_ADMIN_PASSWORD)), "super_admin")
        )
        cursor.execute(
            "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
            (encrypt_username(DEFAULT_USER_USERNAME), encrypt_password_hash(generate_password_hash(DEFAULT_USER_PASSWORD)), "user")
        )
        conn.commit()

    # Ensure super_admin exists if database was initialized previously
    enc_super_admin = encrypt_username(DEFAULT_SUPER_ADMIN_USERNAME)
    cursor.execute("SELECT COUNT(*) FROM users WHERE username = ?", (enc_super_admin,))
    if cursor.fetchone()[0] == 0:
        cursor.execute(
            "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
            (enc_super_admin, encrypt_password_hash(generate_password_hash(DEFAULT_SUPER_ADMIN_PASSWORD)), "super_admin")
        )
        conn.commit()
    conn.close()

init_db()


# --- 2. JWT Extended Configuration ---
app.config["JWT_SECRET_KEY"] = os.getenv("JWT_SECRET_KEY", "change-me-local-demo-jwt-secret-key-32bytes")
app.config["JWT_TOKEN_LOCATION"] = ["headers", "query_string"]
app.config["JWT_QUERY_STRING_NAME"] = "token"

# Role-based Token Expiry Helper Function
def get_role_token_expires(role: str) -> tuple:
    """
    Durasi Token berdasarkan Role:
    - Guest: 3 Jam (10800 detik)
    - Admin, Super Admin / Super-Admin / Super_Admin, Forecaster: 7 Hari (604800 detik)
    - Role lainnya (user, operator, analyst, dll.): 12 Jam (43200 detik)
    """
    role_norm = str(role or "guest").strip().lower().replace("_", " ").replace("-", " ")
    if role_norm in ["admin", "super admin", "forecaster"]:
        acc_sec = int(os.getenv("JWT_ACCESS_EXPIRE_ADMIN", 604800))
        ref_sec = int(os.getenv("JWT_REFRESH_EXPIRE_ADMIN", 604800))
    elif role_norm == "guest":
        acc_sec = int(os.getenv("JWT_ACCESS_EXPIRE_GUEST", 10800))
        ref_sec = int(os.getenv("JWT_REFRESH_EXPIRE_GUEST", 10800))
    else:
        acc_sec = int(os.getenv("JWT_ACCESS_EXPIRE_USER", 43200))
        ref_sec = int(os.getenv("JWT_REFRESH_EXPIRE_USER", 43200))

    return timedelta(seconds=acc_sec), timedelta(seconds=ref_sec)

jwt = JWTManager(app)

# JWT Error Handlers
@jwt.unauthorized_loader
def unauthorized_response(callback):
    return jsonify({
        "error": "authorization_required",
        "message": "Missing or invalid Authorization header. Provide 'Bearer <token>'"
    }), 401

@jwt.expired_token_loader
def expired_token_response(jwt_header, jwt_payload):
    return jsonify({
        "error": "token_expired",
        "message": "The token has expired. Renew it using /API/auth/refresh"
    }), 401

@jwt.invalid_token_loader
def invalid_token_response(callback):
    return jsonify({
        "error": "invalid_token",
        "message": "Token signature is invalid or malformed."
    }), 401


# RBAC Decorator for Admin Only Routes
def admin_required():
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            claims = get_jwt()
            role = str(claims.get("role", "")).lower().replace("-", "_").replace(" ", "_")
            if role not in ["admin", "super_admin"]:
                return jsonify({"error": "forbidden", "message": "Admin privileges required"}), 403
            return fn(*args, **kwargs)
        return wrapper
    return decorator


# Least-Privilege Decorator for Cache Management Routes (Admin JWT OR X-Cache-Clear-Key)
def admin_or_cache_key_required():
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            provided_key = request.headers.get("X-Cache-Clear-Key")
            if provided_key is not None:
                expected_key = (CACHE_CLEAR_API_KEY or "").strip()
                if expected_key and hmac.compare_digest(provided_key.strip(), expected_key):
                    return fn(*args, **kwargs)
                return jsonify({
                    "error": "invalid_cache_clear_key",
                    "message": "Invalid or unconfigured X-Cache-Clear-Key header."
                }), 401

            verify_jwt_in_request()
            claims = get_jwt()
            role = str(claims.get("role", "")).lower().replace("-", "_").replace(" ", "_")
            if role not in ["admin", "super_admin"]:
                return jsonify({"error": "forbidden", "message": "Admin privileges required"}), 403
            return fn(*args, **kwargs)
        return wrapper
    return decorator


# --- Configuration & Limits ---
MAX_SYNC_DATA_DAYS = int(os.getenv("MAX_SYNC_DATA_DAYS", 30))

# --- Data Limits & Variable Validation Decorator ---
METADATA_VARS_CACHE = {}


def is_cacheable_ok_response(resp) -> bool:
    """
    Flask-Caching response_filter callback.
    Returns True ONLY for HTTP 200 responses so errors (4xx/5xx) and async 202 jobs are never cached.
    """
    if isinstance(resp, tuple):
        return len(resp) >= 2 and resp[1] == 200
    return getattr(resp, "status_code", None) == 200


CACHED_ENDPOINTS = {
    "api_data",
    "api_metadata1",
    "api_metadata2",
    "api_nearby_stations",
    "api_health",
    "api_wms_layers_metadata",
}

COORD_QUERY_KEYS = {"lat", "lon", "minlat", "maxlat", "minlon", "maxlon"}


def _round_coord_value(raw_val: str, precision: int = MODEL_COORD_PRECISION) -> str:
    """
    Round a single float or comma-separated list of floats for cache-key normalization.
    Does NOT modify the actual request parameters forwarded to upstream.
    """
    if raw_val is None or raw_val == "":
        return raw_val
    parts = [p.strip() for p in str(raw_val).split(",")]
    rounded = []
    for p in parts:
        if not p:
            continue
        try:
            rounded.append(f"{round(float(p), precision):.{precision}f}")
        except ValueError:
            rounded.append(p)
    return ",".join(rounded)


def build_normalized_cache_key(path: str = None, args=None) -> str:
    """
    Build a deterministic internal Redis cache key:
    - Excludes auth query parameter 'token' (does NOT alter API endpoint or auth checks)
    - Sorts comma-separated 'var'/'variable' values alphabetically
    - Rounds spatial coordinates (lat/lon/bbox) to MODEL_COORD_PRECISION ONLY for datatype=model
    """
    req_path = path if path is not None else request.path
    req_args = args if args is not None else request.args
    datatype = (req_args.get("datatype") or "").strip().lower()

    norm_pairs = []
    for k, v in req_args.items(multi=True):
        k_lower = k.strip().lower()
        if k_lower == "token":
            continue
        val = v.strip()
        if k_lower in ("var", "variable") and val:
            sorted_vars = sorted({item.strip() for item in val.split(",") if item.strip()})
            val = ",".join(sorted_vars)
        elif datatype == "model" and k_lower in COORD_QUERY_KEYS and val:
            val = _round_coord_value(val, MODEL_COORD_PRECISION)
        norm_pairs.append((k_lower, val))

    norm_pairs.sort()
    raw = str(tuple(norm_pairs)).encode("utf-8")
    digest = hashlib.md5(raw).hexdigest()
    return f"norm:{req_path}:{digest}"


def _wants_html_response() -> bool:
    """Return True when the client explicitly prefers HTML (e.g. direct browser navigation)."""
    client_accept = (request.headers.get("Accept") or "").strip().lower()
    return "text/html" in client_accept and "application/json" not in client_accept


def make_normalized_cache_key(*args, **kwargs) -> str:
    """Flask-Caching make_cache_key adapter accepting arbitrary view args/kwargs."""
    base_key = build_normalized_cache_key(request.path, request.args)
    return f"{base_key}:html" if _wants_html_response() else base_key


def _parse_iso_datetime(val: str):
    if not val:
        return None
    s = str(val).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt_val = datetime.fromisoformat(s)
        if dt_val.tzinfo is not None:
            dt_val = dt_val.astimezone(timezone.utc).replace(tzinfo=None)
        return dt_val
    except ValueError:
        return None


def get_data_cache_ttl(args=None) -> int:
    """
    Compute dynamic TTL based on query time range and datatype:
    - Historical queries (endtime/time strictly > 6h in the past): DATA_CACHE_TTL_HISTORICAL (default 6h)
    - Model forecast queries: DATA_CACHE_TTL_MODEL (default 30 min)
    - Observation / Grid queries: DATA_CACHE_TTL_OBS / DATA_CACHE_TTL_GRID (default 5 min)
    """
    req_args = args if args is not None else request.args
    datatype = (req_args.get("datatype") or "").strip().lower()

    end_candidate = req_args.get("endtime") or req_args.get("enddate") or req_args.get("time")
    if end_candidate and "," not in str(end_candidate):
        end_dt = _parse_iso_datetime(end_candidate)
        if end_dt is not None:
            cutoff_utc = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=6)
            if end_dt < cutoff_utc:
                return DATA_CACHE_TTL_HISTORICAL

    if datatype == "model":
        return DATA_CACHE_TTL_MODEL
    if datatype == "obs":
        return DATA_CACHE_TTL_OBS
    if datatype == "grid":
        return DATA_CACHE_TTL_GRID
    return DATA_CACHE_TIMEOUT


def _is_null_cache() -> bool:
    cache_cfg = cache.config or {}
    cache_type = str(cache_cfg.get("CACHE_TYPE") or app.config.get("CACHE_TYPE") or "")
    return cache_type.lower() == "nullcache"


def get_valid_variables(datatype, dataname):
    if not datatype or not dataname:
        return None
    cache_key = f"{datatype}_{dataname}".lower()
    if cache_key in METADATA_VARS_CACHE:
        return METADATA_VARS_CACHE[cache_key]

    redis_key = f"meta_vars:{cache_key}"
    try:
        cached_vars = cache.get(redis_key)
        if isinstance(cached_vars, (list, set, tuple)) and len(cached_vars) > 0:
            vars_set = set(cached_vars)
            METADATA_VARS_CACHE[cache_key] = vars_set
            return vars_set
    except Exception:
        pass

    try:
        meta_resp = http_session.get(
            f"{DASHBOARD_SERVER_URL}/internal/metadata1",
            params={"datatype": datatype, "dataname": dataname},
            headers={"Accept": "application/json"},
            verify=False,
            timeout=META_TIMEOUT
        )
        if meta_resp.status_code == 200:
            meta_json = meta_resp.json()
            valid_vars = meta_json.get("variables")
            if isinstance(valid_vars, list):
                vars_set = set(valid_vars)
                METADATA_VARS_CACHE[cache_key] = vars_set
                try:
                    cache.set(redis_key, sorted(list(vars_set)), timeout=META_CACHE_TIMEOUT)
                except Exception:
                    pass
                return vars_set
    except Exception as e:
        logger.warning("metadata_vars_fetch_failed datatype=%s dataname=%s err=%s", datatype, dataname, e)
    return None

def enforce_data_limits():
    """
    Validation Decorator for Data Endpoints.
    Hak Akses & Batas Data (Time Range / Retention Limits) diserahkan 100% kepada wewenang Tim B.
    API Tim A berfungsi murni sebagai Data Provider tanpa membatasi data berdasarkan role.
    """
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            datatype = request.args.get("datatype", "")
            dataname = request.args.get("dataname", "").lower()
            requested_var_str = request.args.get("var") or request.args.get("variable")

            # Variable Validation against metadata if requested
            if requested_var_str and requested_var_str.lower() != "all":
                valid_vars = get_valid_variables(datatype, dataname)
                if valid_vars is not None and len(valid_vars) > 0:
                    req_vars = [v.strip() for v in requested_var_str.split(",") if v.strip()]
                    invalid_vars = [v for v in req_vars if v not in valid_vars and v.lower() != "all" and not v.upper().startswith("VAR_")]
                    if invalid_vars:
                        return jsonify({
                            "error": "invalid_variable",
                            "message": f"Variabel '{invalid_vars[0]}' tidak valid untuk dataset '{dataname}'. Silakan gunakan variabel yang tersedia.",
                            "invalid_variables": invalid_vars,
                            "available_variables": sorted(list(valid_vars))
                        }), 422

            return fn(*args, **kwargs)
        return wrapper
    return decorator


# --- 3. Cache & Server Config ---
DASHBOARD_SERVER_URL = os.getenv("DASHBOARD_SERVER_URL", "http://127.0.0.1:8450")
WMS_SERVER_URL = os.getenv("WMS_SERVER_URL", "http://127.0.0.1:8080").rstrip("/")
WMS_API_KEY = os.getenv("WMS_API_KEY", "")
CACHE_CLEAR_API_KEY = os.getenv("CACHE_CLEAR_API_KEY", "").strip()


def _get_upstream_headers():
    """
    Build upstream request headers for Dashboard Backend.
    Forwards explicit client Accept headers (e.g. 'text/html' from browsers)
    and defaults to 'application/json' when absent or wildcard ('*/*') so API
    clients receive clean JSON error responses instead of HTML pages.
    """
    client_accept = (request.headers.get("Accept") or "").strip()
    if not client_accept or client_accept == "*/*":
        accept = "application/json"
    else:
        accept = client_accept
    return {"Accept": accept}

cache = Cache(app, config={
    "CACHE_TYPE": os.getenv("CACHE_TYPE", "RedisCache"),
    "CACHE_REDIS_HOST": os.getenv("REDIS_HOST", "127.0.0.1"),
    "CACHE_REDIS_PORT": int(os.getenv("REDIS_PORT", 6379)),
    "CACHE_KEY_PREFIX": os.getenv("CACHE_KEY_PREFIX", "mandala_fe_"),
    "CACHE_DEFAULT_TIMEOUT": int(os.getenv("CACHE_DEFAULT_TIMEOUT", 300))
})

app.config['SWAGGER'] = {
    'title': 'Mandala MMS Web Dashboard API',
    'uiversion': 3,
    'description': 'MMS Web Dashboard API - Secured exclusively with Flask-JWT-Extended',
    'securityDefinitions': {
        'Bearer': {
            'type': 'apiKey',
            'name': 'Authorization',
            'in': 'header',
            'description': 'Enter JWT token with prefix "Bearer "'
        },
        'CacheClearKey': {
            'type': 'apiKey',
            'name': 'X-Cache-Clear-Key',
            'in': 'header',
            'description': 'Least-privilege static key for /API/admin/cache/* endpoints only'
        }
    },
    'security': [
        {'Bearer': []}
    ]
}
swagger = Swagger(app)


# --- 3.1. Request Observability, Gzip Compression & Cache Diagnostic Hooks ---
@app.before_request
def _track_request_start():
    g._req_start = time.perf_counter()
    g._cache_executed = False
    g._cache_status = None
    g._singleflight_status = None
    g._upstream_time_ms = None


@app.after_request
def _add_observability_headers(response):
    req_start = getattr(g, "_req_start", None)
    upstream_ms = getattr(g, "_upstream_time_ms", None)
    endpoint = request.endpoint

    cache_status = getattr(g, "_cache_status", None)
    if cache_status is None and endpoint in CACHED_ENDPOINTS:
        if response.status_code == 200:
            if getattr(g, "_cache_executed", False):
                cache_status = "MISS"
            else:
                cache_status = "HIT"
                upstream_ms = 0.0
        else:
            cache_status = "MISS" if getattr(g, "_cache_executed", False) else "BYPASS"

    if cache_status is not None:
        response.headers["X-Cache"] = cache_status

    sf_status = getattr(g, "_singleflight_status", None)
    if sf_status:
        response.headers["X-Singleflight"] = sf_status

    # Gzip compression for eligible non-streamed responses (applied AFTER cache so Redis stays raw)
    raw_bytes = None
    compressed = False
    if (
        GZIP_ENABLED
        and 200 <= response.status_code < 300
        and not response.direct_passthrough
        and not response.is_streamed
        and "Content-Encoding" not in response.headers
        and response.mimetype in GZIP_MIMETYPES
        and "gzip" in request.headers.get("Accept-Encoding", "").lower()
    ):
        body = response.get_data()
        raw_bytes = len(body)
        if raw_bytes >= GZIP_MIN_SIZE:
            gz_body = gzip.compress(body, compresslevel=GZIP_COMPRESS_LEVEL)
            if len(gz_body) < raw_bytes:
                response.set_data(gz_body)
                response.headers["Content-Encoding"] = "gzip"
                response.headers["Content-Length"] = str(len(gz_body))
                response.vary.add("Accept-Encoding")
                compressed = True

    total_ms = round((time.perf_counter() - req_start) * 1000.0, 2) if req_start is not None else None
    if upstream_ms is not None:
        response.headers["X-Upstream-Time"] = f"{upstream_ms:.1f}ms"
    if total_ms is not None:
        response.headers["X-Response-Time"] = f"{total_ms:.1f}ms"

    if request.path.startswith("/API/") and not request.path.startswith("/API/auth/"):
        dataname = request.args.get("dataname", "-")
        datatype = request.args.get("datatype", "-")
        wire_bytes = None if (response.is_streamed or response.direct_passthrough) else response.calculate_content_length()
        logger.info(
            "api_request method=%s path=%s status=%s cache=%s sf=%s gzip=%s upstream_ms=%s total_ms=%s datatype=%s dataname=%s bytes=%s raw_bytes=%s",
            request.method,
            request.path,
            response.status_code,
            cache_status or "NONE",
            sf_status or "-",
            "1" if compressed else "0",
            f"{upstream_ms:.1f}" if upstream_ms is not None else "-",
            f"{total_ms:.1f}" if total_ms is not None else "-",
            datatype,
            dataname,
            wire_bytes if wire_bytes is not None else "-",
            raw_bytes if raw_bytes is not None else (wire_bytes if wire_bytes is not None else "-"),
        )

    return response


# --- 4. Authentication Routes ---
@app.route("/API/auth/user-login", methods=["POST"])
def user_login():
    data = request.get_json(silent=True, force=True) or {}
    username = data.get("username")
    password = data.get("password")

    if not username or not password:
        return jsonify({"error": "Missing username or password"}), 400

    enc_username = encrypt_username(username)
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT password_hash, role, is_active FROM users WHERE username = ?", (enc_username,))
    row = cursor.fetchone()
    conn.close()

    if not row:
        return jsonify({"error": "Invalid username or password"}), 401

    dec_pwd_hash = decrypt_password_hash(row[0])
    if not check_password_hash(dec_pwd_hash, password):
        return jsonify({"error": "Invalid username or password"}), 401

    if not row[2]: # is_active
        return jsonify({"error": "Account is disabled"}), 403

    role = row[1]
    claims = {"role": role, "username": username}
    access_exp, refresh_exp = get_role_token_expires(role)

    access_token = create_access_token(
        identity=f"user_{username}",
        additional_claims=claims,
        expires_delta=access_exp
    )
    refresh_token = create_refresh_token(
        identity=f"user_{username}",
        additional_claims=claims,
        expires_delta=refresh_exp
    )

    return jsonify({
        "status": "success",
        "username": username,
        "role": role,
        "access_token": access_token,
        "refresh_token": refresh_token,
        "access_expires_in": int(access_exp.total_seconds()),
        "refresh_expires_in": int(refresh_exp.total_seconds()),
        "token_type": "Bearer"
    }), 200


@app.route("/API/auth/guest-login", methods=["POST"])
def guest_login():
    data = request.get_json(silent=True, force=True) or {}
    guest_id = data.get("client_id", f"guest_{os.urandom(4).hex()}")

    role = "guest"
    claims = {"role": role, "guest_id": guest_id}
    access_exp, refresh_exp = get_role_token_expires(role)

    access_token = create_access_token(
        identity=guest_id,
        additional_claims=claims,
        expires_delta=access_exp
    )
    refresh_token = create_refresh_token(
        identity=guest_id,
        additional_claims=claims,
        expires_delta=refresh_exp
    )

    return jsonify({
        "status": "success",
        "role": role,
        "access_token": access_token,
        "refresh_token": refresh_token,
        "access_expires_in": int(access_exp.total_seconds()),
        "refresh_expires_in": int(refresh_exp.total_seconds()),
        "token_type": "Bearer"
    }), 200


@app.route("/API/auth/refresh", methods=["POST"])
@jwt_required(refresh=True)
def refresh_token():
    identity = get_jwt_identity()
    claims = get_jwt()
    role = claims.get("role", "guest")

    if role == "guest":
        add_claims = {"role": "guest", "guest_id": claims.get("guest_id")}
    else:
        add_claims = {"role": role, "username": claims.get("username")}

    access_exp, refresh_exp = get_role_token_expires(role)

    new_access_token = create_access_token(identity=identity, additional_claims=add_claims, expires_delta=access_exp)
    new_refresh_token = create_refresh_token(identity=identity, additional_claims=add_claims, expires_delta=refresh_exp)

    return jsonify({
        "status": "success",
        "role": role,
        "access_token": new_access_token,
        "refresh_token": new_refresh_token,
        "access_expires_in": int(access_exp.total_seconds()),
        "refresh_expires_in": int(refresh_exp.total_seconds()),
        "token_type": "Bearer"
    }), 200


# --- 5. Admin Account Management Routes ---
@app.route("/API/admin/users", methods=["POST"])
@jwt_required()
@admin_required()
def admin_create_user():
    data = request.get_json(silent=True, force=True) or {}
    username = data.get("username")
    password = data.get("password")
    role = data.get("role", "user")

    if not username or not password:
        return jsonify({"error": "Username and password are required"}), 400

    enc_username = encrypt_username(username)
    enc_pwd_hash = encrypt_password_hash(generate_password_hash(password))

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
            (enc_username, enc_pwd_hash, role)
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({"error": f"User '{username}' already exists"}), 400

    conn.close()
    return jsonify({"status": "success", "message": f"User '{username}' created with role '{role}'"}), 201


@app.route("/API/admin/users", methods=["GET"])
@jwt_required()
@admin_required()
def admin_list_users():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT id, username, role, is_active, created_at FROM users")
    rows = cursor.fetchall()
    conn.close()

    users = [
        {"id": r[0], "username": decrypt_username(r[1]), "role": r[2], "is_active": bool(r[3]), "created_at": r[4]}
        for r in rows
    ]
    return jsonify({"status": "success", "users": users}), 200


@app.route("/API/admin/users/<string:username>", methods=["DELETE"])
@jwt_required()
@admin_required()
def admin_delete_user(username):
    protected_users = [
        DEFAULT_ADMIN_USERNAME, DEFAULT_SUPER_ADMIN_USERNAME,
        "admin", "super_admin"
    ]
    if username in protected_users:
        return jsonify({"error": "Cannot delete root admin account"}), 400

    enc_username = encrypt_username(username)

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM users WHERE username = ?", (enc_username,))
    changes = conn.total_changes
    conn.commit()
    conn.close()

    if changes == 0:
        return jsonify({"error": "User not found"}), 404

    return jsonify({"status": "success", "message": f"User '{username}' deleted successfully"}), 200


@app.route("/API/admin/cache/status", methods=["GET"])
@admin_or_cache_key_required()
def admin_cache_status():
    """
    Get Combined Cache Status (Mandala LTA FE Gateway & Dashboard Backend)
    ---
    tags:
      - Admin Management
    security:
      - Bearer: []
      - CacheClearKey: []
    responses:
      200:
        description: Combined cache status from FE gateway and Dashboard backend
      401:
        description: Missing or invalid JWT token
      403:
        description: Admin privileges required
      502:
        description: Dashboard backend is unreachable (FE gateway status still returned)
    """
    cache_cfg = cache.config or {}
    fe_status = {
        "cache_type": cache_cfg.get("CACHE_TYPE", app.config.get("CACHE_TYPE")),
        "key_prefix": cache_cfg.get("CACHE_KEY_PREFIX", "mandala_fe_"),
        "default_timeout": cache_cfg.get("CACHE_DEFAULT_TIMEOUT", 300),
        "redis_host": cache_cfg.get("CACHE_REDIS_HOST"),
        "redis_port": cache_cfg.get("CACHE_REDIS_PORT"),
        "metadata_vars_cache": {
            "entries_count": len(METADATA_VARS_CACHE),
            "keys": sorted(list(METADATA_VARS_CACHE.keys()))
        }
    }

    try:
        resp = http_session.get(
            f"{DASHBOARD_SERVER_URL}/internal/cache/status",
            params=request.args,
            headers={"Accept": "application/json"},
            verify=False,
            timeout=META_TIMEOUT
        )
        try:
            backend_payload = resp.json()
        except ValueError:
            backend_payload = {"raw": resp.text}

        if resp.status_code == 200:
            return jsonify({
                "status": "success",
                "fe_gateway": fe_status,
                "dashboard_backend": backend_payload
            }), 200

        return jsonify({
            "status": "partial",
            "fe_gateway": fe_status,
            "dashboard_backend": {
                "http_status": resp.status_code,
                "response": backend_payload
            }
        }), resp.status_code
    except requests.exceptions.RequestException as e:
        return jsonify({
            "status": "partial",
            "error": "Dashboard Server is unreachable",
            "fe_gateway": fe_status,
            "dashboard_backend": {"error": "Dashboard Server is unreachable", "details": str(e)}
        }), 502


@app.route("/API/admin/cache/clear", methods=["POST", "DELETE"])
@admin_or_cache_key_required()
def admin_clear_cache():
    """
    Clear Combined Application Caches (Mandala LTA FE Gateway & Dashboard Backend)
    ---
    tags:
      - Admin Management
    security:
      - Bearer: []
      - CacheClearKey: []
    parameters:
      - name: target
        in: query
        type: string
        required: false
        default: all
        description: >
          Comma-separated cache targets to clear. Default 'all' clears both FE Gateway and Dashboard Backend.
          FE targets: fe, fe_redis, fe_metadata_vars.
          Dashboard Backend targets: flask, s3, jobs.
      - name: include_running
        in: query
        type: boolean
        required: false
        default: false
        description: Forwarded to Dashboard Backend when clearing async jobs (include_running=true).
    responses:
      200:
        description: Requested caches cleared successfully
      400:
        description: Invalid cache target specified
      401:
        description: Missing or invalid JWT token
      403:
        description: Admin privileges required
      500:
        description: Failed to clear FE Redis cache
      502:
        description: Dashboard backend is unreachable or returned error
    """
    payload = request.get_json(silent=True) or {}
    raw_target = request.args.get("target")
    if raw_target is None:
        raw_target = payload.get("target", "all")

    if isinstance(raw_target, list):
        tokens = [str(t).strip().lower() for t in raw_target if str(t).strip()]
    else:
        tokens = [t.strip().lower() for t in str(raw_target).split(",") if t.strip()]

    if not tokens:
        tokens = ["all"]

    # Deduplicate preserving order
    targets = list(dict.fromkeys(tokens))
    valid_targets = {"all", "fe", "fe_redis", "fe_metadata_vars", "flask", "s3", "jobs"}
    invalid_targets = [t for t in targets if t not in valid_targets]
    if invalid_targets:
        return jsonify({
            "error": "invalid_target",
            "message": f"Invalid cache target(s): {', '.join(invalid_targets)}. Allowed: all, fe, fe_redis, fe_metadata_vars, flask, s3, jobs",
            "invalid_targets": invalid_targets
        }), 400

    clear_fe_redis = any(t in targets for t in ("all", "fe", "fe_redis"))
    clear_fe_meta = any(t in targets for t in ("all", "fe", "fe_metadata_vars"))

    if "all" in targets:
        backend_target_param = "all"
    else:
        backend_selected = [t for t in targets if t in ("flask", "s3", "jobs")]
        backend_target_param = ",".join(backend_selected) if backend_selected else None

    fe_result = {
        "called": bool(clear_fe_redis or clear_fe_meta),
        "cleared": [],
        "metadata_vars_entries_cleared": 0
    }
    fe_error = None

    if clear_fe_redis:
        try:
            cache.clear()
            fe_result["cleared"].append("fe_redis")
        except Exception as e:
            fe_error = str(e)
            fe_result["error"] = f"Failed to clear FE Redis cache: {fe_error}"

    if clear_fe_meta:
        fe_result["metadata_vars_entries_cleared"] = len(METADATA_VARS_CACHE)
        METADATA_VARS_CACHE.clear()
        fe_result["cleared"].append("fe_metadata_vars")

    backend_result = {"called": False}
    backend_error_status = None

    if backend_target_param:
        backend_result["called"] = True
        upstream_params = {"target": backend_target_param}

        include_running = request.args.get("include_running")
        if include_running is None and "include_running" in payload:
            val = payload.get("include_running")
            include_running = "true" if str(val).lower() == "true" or val is True else "false"
        if include_running is not None:
            upstream_params["include_running"] = str(include_running).lower()

        try:
            resp = http_session.request(
                request.method,
                f"{DASHBOARD_SERVER_URL}/internal/cache/clear",
                params=upstream_params,
                headers={"Accept": "application/json"},
                verify=False,
                timeout=META_TIMEOUT
            )
            try:
                backend_payload = resp.json()
            except ValueError:
                backend_payload = {"raw": resp.text}

            backend_result["http_status"] = resp.status_code
            backend_result["response"] = backend_payload
            if resp.status_code >= 400:
                backend_error_status = resp.status_code
        except requests.exceptions.RequestException as e:
            backend_error_status = 502
            backend_result["error"] = "Dashboard Server is unreachable"
            backend_result["details"] = str(e)

    if fe_error or backend_error_status:
        http_status = backend_error_status if backend_error_status else 500
        has_any_success = bool(fe_result["cleared"]) or (
            backend_result.get("called") and backend_error_status is None
        )
        return jsonify({
            "status": "partial" if has_any_success else "error",
            "error": "cache_clear_failed" if fe_error and not backend_error_status else backend_result.get("error", "cache_clear_failed"),
            "requested_targets": targets,
            "fe_gateway": fe_result,
            "dashboard_backend": backend_result
        }), http_status

    return jsonify({
        "status": "success",
        "message": "Requested caches cleared successfully.",
        "requested_targets": targets,
        "fe_gateway": fe_result,
        "dashboard_backend": backend_result
    }), 200


# --- 6. Protected Data Routes ---
@app.route("/API/data", methods=["GET"])
@jwt_required()
@enforce_data_limits()
def api_data():
    cache_key = make_normalized_cache_key()
    use_cache = not _is_null_cache()

    # 1. Fast path: check normalized Redis cache first
    if use_cache:
        try:
            cached = cache.get(cache_key)
            if isinstance(cached, dict) and "content" in cached:
                g._cache_status = "HIT"
                g._upstream_time_ms = 0.0
                return Response(
                    cached["content"],
                    mimetype=cached.get("mimetype", "application/json"),
                    status=cached.get("status", 200)
                )
        except Exception as e:
            logger.warning("cache_get_failed key=%s err=%s", cache_key, e)

    # 2. Singleflight protection: prevent cache stampede for identical cold queries
    lock_key = f"sf_lock:{cache_key}"
    lock_acquired = False
    if use_cache and SINGLEFLIGHT_ENABLED:
        try:
            lock_acquired = bool(cache.add(lock_key, "1", timeout=SINGLEFLIGHT_LOCK_TTL))
            if not lock_acquired:
                wait_start = time.perf_counter()
                while (time.perf_counter() - wait_start) < SINGLEFLIGHT_WAIT_TIMEOUT:
                    time.sleep(SINGLEFLIGHT_POLL_INTERVAL)
                    cached = cache.get(cache_key)
                    if isinstance(cached, dict) and "content" in cached:
                        g._cache_status = "HIT"
                        g._singleflight_status = "WAITED"
                        g._upstream_time_ms = 0.0
                        return Response(
                            cached["content"],
                            mimetype=cached.get("mimetype", "application/json"),
                            status=cached.get("status", 200)
                        )
                    if cache.get(lock_key) is None:
                        # Leader finished (possibly failed/non-200) and released lock
                        cached = cache.get(cache_key)
                        if isinstance(cached, dict) and "content" in cached:
                            g._cache_status = "HIT"
                            g._singleflight_status = "WAITED"
                            g._upstream_time_ms = 0.0
                            return Response(
                                cached["content"],
                                mimetype=cached.get("mimetype", "application/json"),
                                status=cached.get("status", 200)
                            )
                        lock_acquired = bool(cache.add(lock_key, "1", timeout=SINGLEFLIGHT_LOCK_TTL))
                        break
            if lock_acquired:
                g._singleflight_status = "LEADER"
        except Exception as e:
            logger.warning("singleflight_lock_failed key=%s err=%s", cache_key, e)

    # 3. Leader fetches upstream and populates cache on HTTP 200 OK only
    g._cache_executed = True
    g._cache_status = "MISS"
    t0 = time.perf_counter()
    try:
        resp = http_session.get(
            f"{DASHBOARD_SERVER_URL}/internal/data",
            params=request.args,
            headers=_get_upstream_headers(),
            verify=False,
            timeout=DATA_TIMEOUT
        )
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        mimetype = resp.headers.get('Content-Type', 'application/json')
        content = resp.content
        if b"/internal/data/jobs/" in content:
            content = content.replace(b"/internal/data/jobs/", b"/API/data/jobs/")

        if use_cache and resp.status_code == 200:
            ttl = get_data_cache_ttl(request.args)
            try:
                cache.set(
                    cache_key,
                    {"content": content, "mimetype": mimetype, "status": 200},
                    timeout=ttl
                )
            except Exception as e:
                logger.warning("cache_set_failed key=%s err=%s", cache_key, e)

        return Response(content, mimetype=mimetype, status=resp.status_code)
    except requests.exceptions.Timeout as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({
            "error": "upstream_timeout",
            "message": "Dashboard Server timed out",
            "details": str(e)
        }), 504
    except requests.exceptions.RequestException as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "Dashboard Server is unreachable", "details": str(e)}), 502
    finally:
        if lock_acquired:
            try:
                cache.delete(lock_key)
            except Exception:
                pass


@app.route("/API/data/jobs/<string:job_id>", methods=["GET"])
@app.route("/internal/data/jobs/<string:job_id>", methods=["GET"])
@jwt_required()
def api_job_status(job_id):
    """
    Check Asynchronous Data Query Job Status
    ---
    tags:
      - Background Jobs
    security:
      - Bearer: []
    parameters:
      - name: job_id
        in: path
        type: string
        required: true
        description: Unique ID of the background data job
    responses:
      200:
        description: Current job status (processing, completed, failed)
      401:
        description: Missing or invalid JWT token
      404:
        description: Job not found
      502:
        description: Dashboard backend is unreachable
    """
    clean_id = job_id.strip("/")
    max_retries = 3
    last_resp = None
    t0 = time.perf_counter()
    for attempt in range(max_retries):
        try:
            resp = http_session.get(
                f"{DASHBOARD_SERVER_URL}/internal/data/jobs/{clean_id}",
                params=request.args,
                headers=_get_upstream_headers(),
                verify=False,
                timeout=META_TIMEOUT
            )
            g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            last_resp = resp
            if resp.status_code == 200:
                mimetype = resp.headers.get('Content-Type', 'application/json')
                content = resp.content
                if b"/internal/data/jobs/" in content:
                    content = content.replace(b"/internal/data/jobs/", b"/API/data/jobs/")
                return Response(content, mimetype=mimetype, status=200)
            elif resp.status_code == 404 and attempt < max_retries - 1:
                # Upstream multi-worker retry to hit the worker holding the job in-memory
                time.sleep(0.3)
                continue
            else:
                mimetype = resp.headers.get('Content-Type', 'application/json')
                return Response(resp.content, mimetype=mimetype, status=resp.status_code)
        except requests.exceptions.Timeout as e:
            g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return jsonify({"error": "upstream_timeout", "message": "Dashboard Server timed out", "details": str(e)}), 504
        except requests.exceptions.RequestException as e:
            g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return jsonify({"error": "Dashboard Server is unreachable", "details": str(e)}), 502

    if last_resp is not None:
        return Response(last_resp.content, mimetype=last_resp.headers.get('Content-Type', 'application/json'), status=last_resp.status_code)
    return jsonify({"error": "Job not found"}), 404


@app.route("/API/data/jobs/<string:job_id>/result", methods=["GET"])
@app.route("/internal/data/jobs/<string:job_id>/result", methods=["GET"])
@jwt_required()
def api_job_result(job_id):
    """
    Retrieve Completed Asynchronous Data Query Job Result
    ---
    tags:
      - Background Jobs
    security:
      - Bearer: []
    parameters:
      - name: job_id
        in: path
        type: string
        required: true
        description: Unique ID of the completed background data job
    responses:
      200:
        description: Query result data retrieved successfully
      401:
        description: Missing or invalid JWT token
      404:
        description: Job not found or result expired
      502:
        description: Dashboard backend is unreachable
    """
    clean_id = job_id.strip("/")
    max_retries = 3
    last_resp = None
    t0 = time.perf_counter()
    for attempt in range(max_retries):
        try:
            resp = http_session.get(
                f"{DASHBOARD_SERVER_URL}/internal/data/jobs/{clean_id}/result",
                params=request.args,
                headers=_get_upstream_headers(),
                verify=False,
                timeout=DATA_TIMEOUT
            )
            g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            last_resp = resp
            if resp.status_code == 200:
                mimetype = resp.headers.get('Content-Type', 'application/json')
                return Response(resp.content, mimetype=mimetype, status=200)
            elif resp.status_code == 404 and attempt < max_retries - 1:
                time.sleep(0.3)
                continue
            else:
                mimetype = resp.headers.get('Content-Type', 'application/json')
                return Response(resp.content, mimetype=mimetype, status=resp.status_code)
        except requests.exceptions.Timeout as e:
            g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return jsonify({"error": "upstream_timeout", "message": "Dashboard Server timed out", "details": str(e)}), 504
        except requests.exceptions.RequestException as e:
            g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return jsonify({"error": "Dashboard Server is unreachable", "details": str(e)}), 502

    if last_resp is not None:
        return Response(last_resp.content, mimetype=last_resp.headers.get('Content-Type', 'application/json'), status=last_resp.status_code)
    return jsonify({"error": "Job result not found"}), 404



@app.route("/API/download", methods=["GET"])
@jwt_required()
@enforce_data_limits()
def api_download():
    t0 = time.perf_counter()
    try:
        resp = http_session.get(
            f"{DASHBOARD_SERVER_URL}/internal/download",
            params=request.args,
            headers=_get_upstream_headers(),
            stream=True,
            verify=False,
            timeout=DOWNLOAD_TIMEOUT
        )
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if resp.status_code != 200:
            return Response(resp.content, status=resp.status_code, mimetype=resp.headers.get('Content-Type', 'application/json'))

        headers = {}
        if 'Content-Disposition' in resp.headers:
            headers['Content-Disposition'] = resp.headers['Content-Disposition']

        return Response(
            stream_with_context(resp.iter_content(chunk_size=8192)),
            content_type=resp.headers.get('Content-Type', 'application/octet-stream'),
            headers=headers,
            status=resp.status_code
        )
    except requests.exceptions.Timeout as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "upstream_timeout", "message": "Dashboard Server timed out", "details": str(e)}), 504
    except requests.exceptions.RequestException as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "Dashboard Server is unreachable", "details": str(e)}), 502


@app.route("/API/metadata1", methods=["GET"])
@jwt_required()
@cache.cached(timeout=META_CACHE_TIMEOUT, make_cache_key=make_normalized_cache_key, response_filter=is_cacheable_ok_response)
def api_metadata1():
    g._cache_executed = True
    t0 = time.perf_counter()
    try:
        resp = http_session.get(
            f"{DASHBOARD_SERVER_URL}/internal/metadata1",
            params=request.args,
            headers=_get_upstream_headers(),
            verify=False,
            timeout=META_TIMEOUT
        )
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        mimetype = resp.headers.get('Content-Type', 'application/json')
        return Response(resp.content, mimetype=mimetype, status=resp.status_code)
    except requests.exceptions.Timeout as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "upstream_timeout", "message": "Dashboard Server timed out", "details": str(e)}), 504
    except requests.exceptions.RequestException as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "Dashboard Server is unreachable", "details": str(e)}), 502


@app.route("/API/metadata2", methods=["GET"])
@jwt_required()
@cache.cached(timeout=META_CACHE_TIMEOUT, make_cache_key=make_normalized_cache_key, response_filter=is_cacheable_ok_response)
def api_metadata2():
    g._cache_executed = True
    t0 = time.perf_counter()
    try:
        resp = http_session.get(
            f"{DASHBOARD_SERVER_URL}/internal/metadata2",
            params=request.args,
            headers=_get_upstream_headers(),
            verify=False,
            timeout=META_TIMEOUT
        )
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        mimetype = resp.headers.get('Content-Type', 'application/json')
        return Response(resp.content, mimetype=mimetype, status=resp.status_code)
    except requests.exceptions.Timeout as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "upstream_timeout", "message": "Dashboard Server timed out", "details": str(e)}), 504
    except requests.exceptions.RequestException as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "Dashboard Server is unreachable", "details": str(e)}), 502


@app.route("/API/nearby-stations", methods=["GET"])
@jwt_required()
@cache.cached(timeout=NEARBY_STATIONS_CACHE_TIMEOUT, make_cache_key=make_normalized_cache_key, response_filter=is_cacheable_ok_response)
def api_nearby_stations():
    """
    Search Nearby Observation Stations & HF Radar Grids by Radius
    ---
    tags:
      - Data & Metadata
    security:
      - Bearer: []
    parameters:
      - name: lat
        in: query
        type: number
        required: true
        description: Selected point latitude (-90 to 90)
      - name: lon
        in: query
        type: number
        required: true
        description: Selected point longitude (-180 to 180)
      - name: radius
        in: query
        type: number
        required: false
        default: 10
        description: Search radius in km (> 0; alias radius_km)
      - name: radius_km
        in: query
        type: number
        required: false
        description: Alias for radius in km (> 0)
      - name: types
        in: query
        type: string
        required: false
        default: obs,grid
        description: Comma-separated category filter (obs, grid)
      - name: stations
        in: query
        type: string
        required: false
        description: Comma-separated lowercase station/location filter (maws, vaws, svp, arvor_i, arvor_c, hf_radar, bada, sega)
      - name: max_age_days
        in: query
        type: number
        required: false
        description: For latest mode, only include stations with latest_time within the last N days
      - name: starttime
        in: query
        type: string
        required: false
        description: ISO-8601 start time for historical mode (must be paired with endtime)
      - name: endtime
        in: query
        type: string
        required: false
        description: ISO-8601 end time for historical mode (must be paired with starttime)
    responses:
      200:
        description: Nearby stations and HF Radar grids sorted by distance_km
      400:
        description: Invalid query parameters
      401:
        description: Missing or invalid Authorization Bearer token
      502:
        description: Dashboard backend is unreachable
      504:
        description: Dashboard backend timed out
    """
    g._cache_executed = True
    t0 = time.perf_counter()
    try:
        resp = http_session.get(
            f"{DASHBOARD_SERVER_URL}/internal/nearby-stations",
            params=request.args,
            headers=_get_upstream_headers(),
            verify=False,
            timeout=DATA_TIMEOUT
        )
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        mimetype = resp.headers.get('Content-Type', 'application/json')
        return Response(resp.content, mimetype=mimetype, status=resp.status_code)
    except requests.exceptions.Timeout as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "upstream_timeout", "message": "Dashboard Server timed out", "details": str(e)}), 504
    except requests.exceptions.RequestException as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "Dashboard Server is unreachable", "details": str(e)}), 502


# --- 7. System & Data Health Monitoring Routes ---
@app.route("/API/health", defaults={"subpath": None}, methods=["GET"])
@app.route("/API/health/<path:subpath>", methods=["GET"])
@jwt_required()
@cache.cached(timeout=HEALTH_CACHE_TIMEOUT, make_cache_key=make_normalized_cache_key, response_filter=is_cacheable_ok_response)
def api_health(subpath):
    """
    Get Data & System Health Monitoring
    ---
    tags:
      - Health & Monitoring
    security:
      - Bearer: []
    parameters:
      - name: subpath
        in: path
        type: string
        required: false
        default: summary
        description: Resource path (e.g. summary, obs/maws, radar/weather, model/forecast, satellite/himawari)
    responses:
      200:
        description: Health monitoring report retrieved successfully
      401:
        description: Missing or invalid Authorization Bearer token
      502:
        description: Dashboard backend is unreachable
    """
    g._cache_executed = True
    clean_subpath = subpath.strip("/") if subpath else "summary"
    target_path = f"/health/{clean_subpath}"
    t0 = time.perf_counter()
    try:
        resp = http_session.get(
            f"{DASHBOARD_SERVER_URL}{target_path}",
            params=request.args,
            headers=_get_upstream_headers(),
            verify=False,
            timeout=META_TIMEOUT
        )
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        mimetype = resp.headers.get('Content-Type', 'application/json')
        return Response(resp.content, mimetype=mimetype, status=resp.status_code)
    except requests.exceptions.Timeout as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "upstream_timeout", "message": "Dashboard Server timed out", "details": str(e)}), 504
    except requests.exceptions.RequestException as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "Dashboard Server is unreachable", "details": str(e)}), 502


# --- 8. TCFPS WMS Gateway Routes (Proxied to WMS_SERVER_URL with Static X-API-Key) ---
def _get_wms_upstream_params():
    """
    Extract query parameters for upstream WMS server while stripping out
    the gateway's JWT query token parameter ('token') so it does not leak upstream.
    """
    params = request.args.to_dict(flat=False)
    params.pop("token", None)
    return params


@app.route("/API/TCFPS/metadata/wms/layers", methods=["GET"])
@jwt_required()
@cache.cached(timeout=300, make_cache_key=make_normalized_cache_key, response_filter=is_cacheable_ok_response)
def api_wms_layers_metadata():
    """
    Get Available WMS Layers Metadata (Proxied via Gateway with Static X-API-Key)
    ---
    tags:
      - TCFPS WMS Service
    security:
      - Bearer: []
    responses:
      200:
        description: WMS layers metadata retrieved successfully
      401:
        description: Missing or invalid JWT token
      502:
        description: WMS Server is unreachable
    """
    g._cache_executed = True
    t0 = time.perf_counter()
    try:
        resp = http_session.get(
            f"{WMS_SERVER_URL}/metadata/wms/layers",
            params=_get_wms_upstream_params(),
            headers={"X-API-Key": WMS_API_KEY},
            verify=False,
            timeout=META_TIMEOUT
        )
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        mimetype = resp.headers.get("Content-Type", "application/json")
        return Response(resp.content, mimetype=mimetype, status=resp.status_code)
    except requests.exceptions.Timeout as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "upstream_timeout", "message": "WMS Server timed out", "details": str(e)}), 504
    except requests.exceptions.RequestException as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "WMS Server is unreachable", "details": str(e)}), 502


@app.route("/API/TCFPS/wms", methods=["GET"])
@jwt_required()
def api_wms_service():
    """
    OGC Web Map Service (WMS) Endpoint (GetMap, GetCapabilities, GetFeatureInfo)
    ---
    tags:
      - TCFPS WMS Service
    security:
      - Bearer: []
    parameters:
      - name: service
        in: query
        type: string
        required: false
        default: WMS
        description: OGC Service name (WMS)
      - name: request
        in: query
        type: string
        required: false
        default: GetMap
        description: WMS operation (GetMap, GetCapabilities, GetFeatureInfo)
      - name: layers
        in: query
        type: string
        required: false
        description: Comma-separated list of WMS layer names
      - name: bbox
        in: query
        type: string
        required: false
        description: Bounding box corners (minx,miny,maxx,maxy)
      - name: width
        in: query
        type: integer
        required: false
        description: Output map width in pixels
      - name: height
        in: query
        type: integer
        required: false
        description: Output map height in pixels
      - name: srs
        in: query
        type: string
        required: false
        description: Spatial Reference System (e.g. EPSG:4326, EPSG:3857)
      - name: format
        in: query
        type: string
        required: false
        default: image/png
        description: Output format (e.g. image/png, image/jpeg)
      - name: time
        in: query
        type: string
        required: false
        description: Time dimension parameter (ISO-8601)
    responses:
      200:
        description: WMS map tile image or XML/JSON capabilities response
      401:
        description: Missing or invalid JWT token
      502:
        description: WMS Server is unreachable
    """
    t0 = time.perf_counter()
    try:
        resp = http_session.get(
            f"{WMS_SERVER_URL}/wms",
            params=_get_wms_upstream_params(),
            headers={"X-API-Key": WMS_API_KEY},
            verify=False,
            timeout=WMS_SERVICE_TIMEOUT
        )
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        mimetype = resp.headers.get("Content-Type", "image/png")
        response_headers = {}
        if "Cache-Control" in resp.headers:
            response_headers["Cache-Control"] = resp.headers["Cache-Control"]
        if "Content-Disposition" in resp.headers:
            response_headers["Content-Disposition"] = resp.headers["Content-Disposition"]
        return Response(resp.content, mimetype=mimetype, headers=response_headers, status=resp.status_code)
    except requests.exceptions.Timeout as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "upstream_timeout", "message": "WMS Server timed out", "details": str(e)}), 504
    except requests.exceptions.RequestException as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "WMS Server is unreachable", "details": str(e)}), 502


@app.route("/API/TCFPS/wms/archive", methods=["GET"])
@jwt_required()
def api_wms_archive():
    """
    Archive WMS Endpoint for Historical Model Runs (GetMap)
    ---
    tags:
      - TCFPS WMS Service
    security:
      - Bearer: []
    parameters:
      - name: service
        in: query
        type: string
        required: false
        default: WMS
        description: OGC Service name (WMS)
      - name: request
        in: query
        type: string
        required: false
        default: GetMap
        description: WMS operation (GetMap)
      - name: layers
        in: query
        type: string
        required: false
        description: Comma-separated list of WMS layer names
      - name: bbox
        in: query
        type: string
        required: false
        description: Bounding box corners (minx,miny,maxx,maxy)
      - name: width
        in: query
        type: integer
        required: false
        description: Output map width in pixels
      - name: height
        in: query
        type: integer
        required: false
        description: Output map height in pixels
      - name: srs
        in: query
        type: string
        required: false
        description: Spatial Reference System (e.g. EPSG:4326, EPSG:3857)
      - name: format
        in: query
        type: string
        required: false
        default: image/png
        description: Output format (e.g. image/png, image/jpeg)
      - name: time
        in: query
        type: string
        required: false
        description: Time dimension parameter (ISO-8601)
    responses:
      200:
        description: Archive WMS map tile image response
      401:
        description: Missing or invalid JWT token
      502:
        description: WMS Server is unreachable
    """
    t0 = time.perf_counter()
    try:
        resp = http_session.get(
            f"{WMS_SERVER_URL}/wms/archive",
            params=_get_wms_upstream_params(),
            headers={"X-API-Key": WMS_API_KEY},
            verify=False,
            timeout=WMS_TIMEOUT
        )
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        mimetype = resp.headers.get("Content-Type", "image/png")
        response_headers = {}
        if "Cache-Control" in resp.headers:
            response_headers["Cache-Control"] = resp.headers["Cache-Control"]
        if "Content-Disposition" in resp.headers:
            response_headers["Content-Disposition"] = resp.headers["Content-Disposition"]
        return Response(resp.content, mimetype=mimetype, headers=response_headers, status=resp.status_code)
    except requests.exceptions.Timeout as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "upstream_timeout", "message": "WMS Server timed out", "details": str(e)}), 504
    except requests.exceptions.RequestException as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "WMS Server is unreachable", "details": str(e)}), 502


@app.route("/API/TCFPS/wms/cache/stats", methods=["GET"])
@jwt_required()
def api_wms_cache_stats():
    """
    Get WMS Tile and Disk Cache Statistics
    ---
    tags:
      - TCFPS WMS Service
    security:
      - Bearer: []
    responses:
      200:
        description: WMS cache statistics retrieved successfully
      401:
        description: Missing or invalid JWT token
      502:
        description: WMS Server is unreachable
    """
    t0 = time.perf_counter()
    try:
        resp = http_session.get(
            f"{WMS_SERVER_URL}/wms/cache/stats",
            params=_get_wms_upstream_params(),
            headers={"X-API-Key": WMS_API_KEY},
            verify=False,
            timeout=META_TIMEOUT
        )
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        mimetype = resp.headers.get("Content-Type", "application/json")
        return Response(resp.content, mimetype=mimetype, status=resp.status_code)
    except requests.exceptions.Timeout as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "upstream_timeout", "message": "WMS Server timed out", "details": str(e)}), 504
    except requests.exceptions.RequestException as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "WMS Server is unreachable", "details": str(e)}), 502


@app.route("/API/TCFPS/wms/cache/clear", methods=["POST"])
@jwt_required()
def api_wms_cache_clear():
    """
    Clear All WMS Tile and Disk Caches
    ---
    tags:
      - TCFPS WMS Service
    security:
      - Bearer: []
    responses:
      200:
        description: WMS caches cleared successfully
      401:
        description: Missing or invalid JWT token
      502:
        description: WMS Server is unreachable
    """
    t0 = time.perf_counter()
    try:
        resp = http_session.post(
            f"{WMS_SERVER_URL}/wms/cache/clear",
            params=_get_wms_upstream_params(),
            headers={"X-API-Key": WMS_API_KEY},
            verify=False,
            timeout=META_TIMEOUT
        )
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        mimetype = resp.headers.get("Content-Type", "application/json")
        return Response(resp.content, mimetype=mimetype, status=resp.status_code)
    except requests.exceptions.Timeout as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "upstream_timeout", "message": "WMS Server timed out", "details": str(e)}), 504
    except requests.exceptions.RequestException as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "WMS Server is unreachable", "details": str(e)}), 502


@app.route("/API/TCFPS/wms/health", methods=["GET"])
@jwt_required()
def api_wms_health():
    """
    Check TCFPS WMS Service Health (Layer Count and Cache Status)
    ---
    tags:
      - TCFPS WMS Service
    security:
      - Bearer: []
    responses:
      200:
        description: WMS health status retrieved successfully
      401:
        description: Missing or invalid JWT token
      502:
        description: WMS Server is unreachable
    """
    t0 = time.perf_counter()
    try:
        resp = http_session.get(
            f"{WMS_SERVER_URL}/wms/health",
            params=_get_wms_upstream_params(),
            headers={"X-API-Key": WMS_API_KEY},
            verify=False,
            timeout=META_TIMEOUT
        )
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        mimetype = resp.headers.get("Content-Type", "application/json")
        return Response(resp.content, mimetype=mimetype, status=resp.status_code)
    except requests.exceptions.Timeout as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "upstream_timeout", "message": "WMS Server timed out", "details": str(e)}), 504
    except requests.exceptions.RequestException as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "WMS Server is unreachable", "details": str(e)}), 502


# --- 9. TCFPS Lightning Gateway Routes (Proxied to WMS_SERVER_URL with WMS_API_KEY) ---
def _get_lightning_upstream_params(allowed_keys):
    """
    Build upstream query parameters for TCFPS Lightning endpoints.
    Forwards only allowed optional parameters, ignores gateway 'token' or
    client-supplied 'api_key', and always injects server-side WMS_API_KEY
    as the required 'api_key' parameter.
    """
    params = {}
    for key in allowed_keys:
        val = request.args.get(key)
        if val is not None and str(val).strip() != "":
            params[key] = str(val).strip()
    params["api_key"] = WMS_API_KEY
    return params


@app.route("/API/TCFPS/lightning", methods=["GET"])
@jwt_required()
def api_lightning():
    """
    List Lightning Strokes (Snapshot / Backfill via Gateway with Static WMS_API_KEY)
    ---
    tags:
      - TCFPS Lightning Service
    security:
      - Bearer: []
    parameters:
      - name: since_id
        in: query
        type: integer
        required: false
        description: Return strokes with id greater than this cursor (ascending)
      - name: start
        in: query
        type: string
        format: date-time
        required: false
        description: Only strokes at/after this time (UTC, ISO-8601)
      - name: end
        in: query
        type: string
        format: date-time
        required: false
        description: Only strokes at/before this time (UTC, ISO-8601)
      - name: bbox
        in: query
        type: string
        required: false
        description: Spatial filter 'minLon,minLat,maxLon,maxLat'
      - name: limit
        in: query
        type: integer
        required: false
        default: 1000
        description: Max strokes to return (1-10000)
      - name: offset
        in: query
        type: integer
        required: false
        default: 0
        description: Pagination offset (default 0)
      - name: format
        in: query
        type: string
        required: false
        description: Output format (e.g. geojson)
    responses:
      200:
        description: Lightning stroke records retrieved successfully
      400:
        description: Invalid request parameters
      401:
        description: Missing or invalid JWT token
      422:
        description: Validation error on upstream parameters
      502:
        description: WMS/Lightning Server is unreachable
      504:
        description: WMS/Lightning Server timed out
    """
    t0 = time.perf_counter()
    upstream_params = _get_lightning_upstream_params(
        ("since_id", "start", "end", "bbox", "limit", "offset", "format")
    )
    try:
        resp = http_session.get(
            f"{WMS_SERVER_URL}/lightning",
            params=upstream_params,
            headers={"X-API-Key": WMS_API_KEY, "Accept": "application/json"},
            verify=False,
            timeout=WMS_TIMEOUT
        )
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        mimetype = resp.headers.get("Content-Type", "application/json")
        return Response(resp.content, mimetype=mimetype, status=resp.status_code)
    except requests.exceptions.Timeout as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "upstream_timeout", "message": "WMS Server timed out", "details": str(e)}), 504
    except requests.exceptions.RequestException as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "WMS Server is unreachable", "details": str(e)}), 502


@app.route("/API/TCFPS/lightning/stream", methods=["GET"])
@app.route("/API/TCFPS/lightning/streams", methods=["GET"])
@jwt_required()
def api_lightning_stream():
    """
    Live Lightning Feed (Server-Sent Events via Gateway with Static WMS_API_KEY)
    ---
    tags:
      - TCFPS Lightning Service
    security:
      - Bearer: []
    parameters:
      - name: since_id
        in: query
        type: integer
        required: false
        description: Resume after this cursor id (default only new strokes)
      - name: backfill_minutes
        in: query
        type: integer
        required: false
        description: Prime the stream with the last N minutes of data (1-1440), then follow live
      - name: bbox
        in: query
        type: string
        required: false
        description: Spatial filter 'minLon,minLat,maxLon,maxLat'
      - name: token
        in: query
        type: string
        required: false
        description: Optional JWT access token for browser EventSource clients
    responses:
      200:
        description: Live SSE stream (text/event-stream)
      400:
        description: Invalid request parameters
      401:
        description: Missing or invalid JWT token
      422:
        description: Validation error on upstream parameters
      502:
        description: WMS/Lightning Server is unreachable
      504:
        description: WMS/Lightning Server connection timed out
    """
    t0 = time.perf_counter()
    upstream_params = _get_lightning_upstream_params(
        ("since_id", "backfill_minutes", "bbox")
    )
    try:
        resp = http_session.get(
            f"{WMS_SERVER_URL}/lightning/stream",
            params=upstream_params,
            headers={"X-API-Key": WMS_API_KEY, "Accept": "text/event-stream"},
            stream=True,
            verify=False,
            timeout=(UPSTREAM_CONNECT_TIMEOUT, None)
        )
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if resp.status_code != 200:
            body = resp.content
            mimetype = resp.headers.get("Content-Type", "application/json")
            resp.close()
            return Response(body, mimetype=mimetype, status=resp.status_code)

        def generate():
            try:
                for chunk in resp.iter_content(chunk_size=None):
                    if chunk:
                        yield chunk
            finally:
                resp.close()

        return Response(
            stream_with_context(generate()),
            content_type=resp.headers.get("Content-Type", "text/event-stream; charset=utf-8"),
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
            status=200
        )
    except requests.exceptions.Timeout as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "upstream_timeout", "message": "WMS Server timed out", "details": str(e)}), 504
    except requests.exceptions.RequestException as e:
        g._upstream_time_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return jsonify({"error": "WMS Server is unreachable", "details": str(e)}), 502


if __name__ == "__main__":
    cert_path = os.getenv("SSL_CERT", "")
    key_path = os.getenv("SSL_KEY", "")
    port = int(os.getenv("PORT", 2008))

    if cert_path and key_path and os.path.exists(cert_path) and os.path.exists(key_path):
        print(f"[*] Starting Flask API Server with HTTPS (SSL) using {cert_path} and {key_path}")
        app.run(host="0.0.0.0", debug=False, port=port, ssl_context=(cert_path, key_path))
    else:
        print(f"[*] Starting Flask API Server with HTTP on port {port}")
        app.run(host="0.0.0.0", debug=False, port=port)