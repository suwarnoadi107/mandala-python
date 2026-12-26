#!/usr/bin/env python3
"""
4-Quadrant Zarr Chunk Pre-Warmer for Mandala Backend (`mandala_api_lta`).

Because INACAWO Zarr models divide Indonesia (-15..15 lat, 90..145 lon) into
4 spatial quadrants per variable per day, warming just 4 representative points
(SW, NW, SE, NE) populates the shared local disk chunk cache for ALL ~2.6M grid
points across Indonesia in ~1 minute.

Usage:
    python3 prewarm_quadrants.py
    python3 prewarm_quadrants.py --models inacawo_ocean_2d,inacawo_wrf_2d --days 3
    python3 prewarm_quadrants.py --clear-first --quadrants SW,SE
    python3 prewarm_quadrants.py --dry-run
"""

import os
import sys
import time
import ssl
import json
import argparse
import urllib.request
import urllib.parse
import concurrent.futures
from datetime import datetime, timedelta, timezone

DEFAULT_BASE_URL = os.getenv("MANDALA_BACKEND_URL", "http://127.0.0.1:18450")
ENV_FILE_PATH = os.getenv("MANDALA_ENV_FILE", "./.env")


def _load_env_file(env_path: str = ENV_FILE_PATH):
    """Loads key=value pairs from env_path into os.environ if not already set."""
    if not env_path or not os.path.exists(env_path):
        return
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k:
                    os.environ.setdefault(k, v)
    except Exception:
        pass

# 4 representative points covering all 4 spatial quadrants of Indonesia (-15..15, 90..145)
QUADRANT_POINTS = {
    "SW": (-6.20, 106.85),   # Java, S. Sumatra, W/S Kalimantan, Bali
    "NW": (2.50, 106.85),    # N. Sumatra, Riau, Natuna, W. Kalimantan
    "SE": (-6.20, 125.00),   # NTB, NTT, S. Sulawesi, Banda Sea, S. Papua
    "NE": (2.50, 125.00),    # N. Sulawesi, Maluku, N. Papua
}

# Core dashboard variables per model (fallback if metadata1 unavailable)
DEFAULT_MODEL_VARS = {
    "inacawo_ocean_2d": "sig_wave_height,mean_wave_dir,prim_swell_swht,prim_swell_dir,wind_sea_swht,wind_sea_dir,u_sur_eastward,v_sur_northward,net_salt_flux,salt_sur,temp_sur,ubar_eastward",
    "inacawo_ocean_3d": "temp,salt,u_eastward,v_northward",
    "inacawo_wrf_2d": "TEMP_AIR_2M,RELHUM_2M,ACCUM_PCP_TOT,U_EASTWARD_10M,V_NORTHWARD_10M,GUST_SPEED_10M",
    "inacawo_wrf_3d": "TEMP_AIR,RELHUM,RAIN_WT_FRAC,U_WIND,V_WIND",
}

DEFAULT_MODEL_LEVELS = {
    "inacawo_ocean_3d": "0",
    "inacawo_wrf_3d": "100000",
}


def _ssl_context():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _http_request(url: str, method: str = "GET", timeout: int = 120, headers: dict = None, json_body: dict = None):
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=req_headers)
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
        body = resp.read()
        elapsed = time.monotonic() - t0
        return resp.status, dict(resp.headers), body, elapsed


def clear_fe_cache(
    fe_url: str = None,
    cache_clear_key: str = None,
    admin_user: str = None,
    admin_pass: str = None,
    target: str = "fe",
) -> bool:
    """
    Clears optional frontend cache (target=fe) after backend pre-warming completes.
    Supports:
      - Mode B (preferred): X-Cache-Clear-Key via MANDALA_FE_CACHE_CLEAR_KEY
      - Mode A (fallback): Admin JWT login via MANDALA_FE_ADMIN_USER & MANDALA_FE_ADMIN_PASS
    """
    _load_env_file()
    url_base = (fe_url or os.getenv("MANDALA_FE_URL", "")).strip().rstrip("/")
    clear_key = (
        cache_clear_key
        or os.getenv("MANDALA_FE_CACHE_CLEAR_KEY", "")
        or os.getenv("CACHE_CLEAR_API_KEY", "")
    ).strip()
    user = (admin_user or os.getenv("MANDALA_FE_ADMIN_USER", "")).strip()
    passwd = (admin_pass or os.getenv("MANDALA_FE_ADMIN_PASS", "")).strip()

    if not url_base:
        print("[FE-CLEAR] Skip: MANDALA_FE_URL belum diset di environment atau .env")
        return False

    clear_url = f"{url_base}/API/admin/cache/clear?target={urllib.parse.quote(target)}"

    try:
        # Mode B: Dedicated X-Cache-Clear-Key header (1 request, least privilege)
        if clear_key:
            status, _, body, elapsed = _http_request(
                clear_url,
                method="POST",
                timeout=20,
                headers={"X-Cache-Clear-Key": clear_key},
            )
            print(
                f"[FE-CLEAR] Mode=X-Cache-Clear-Key HTTP={status} elapsed={elapsed:.2f}s "
                f"body={body.decode('utf-8', errors='ignore').strip()}"
            )
            return status == 200

        # Mode A fallback: Admin JWT login then clear cache
        if passwd:
            login_url = f"{url_base}/API/auth/user-login"
            l_status, _, l_body, _ = _http_request(
                login_url,
                method="POST",
                timeout=15,
                json_body={"username": user, "password": passwd},
            )
            token = json.loads(l_body.decode("utf-8")).get("access_token")
            if l_status != 200 or not token:
                print(f"[FE-CLEAR] Gagal login admin FE (HTTP {l_status})")
                return False

            status, _, body, elapsed = _http_request(
                clear_url,
                method="POST",
                timeout=20,
                headers={"Authorization": f"Bearer {token}"},
            )
            print(
                f"[FE-CLEAR] Mode=JWT HTTP={status} elapsed={elapsed:.2f}s "
                f"body={body.decode('utf-8', errors='ignore').strip()}"
            )
            return status == 200

        print("[FE-CLEAR] Skip: MANDALA_FE_CACHE_CLEAR_KEY maupun MANDALA_FE_ADMIN_PASS belum diset di .env")
        return False
    except Exception as exc:
        print(f"[FE-CLEAR] Gagal clear cache frontend (non-fatal): {exc}")
        return False


def resolve_model_vars(base_url: str, model: str) -> str:
    """Fetches valid variables from /internal/metadata1 and intersects with dashboard defaults."""
    url = f"{base_url.rstrip('/')}/internal/metadata1?datatype=model&dataname={urllib.parse.quote(model)}"
    try:
        status, _, body, _ = _http_request(url, timeout=30)
        if status == 200:
            meta = json.loads(body.decode("utf-8"))
            avail = set(meta.get("variables") or [])
            preferred = [v.strip() for v in DEFAULT_MODEL_VARS.get(model, "").split(",") if v.strip()]
            matched = [v for v in preferred if v in avail]
            if matched:
                return ",".join(matched)
            # Otherwise pick up to first 6 spatial variables
            fallback = [v for v in (meta.get("variables") or []) if v not in ("TFLAG", "RUNTIME")][:6]
            if fallback:
                return ",".join(fallback)
    except Exception as exc:
        sys.stderr.write(f"[WARN] Metadata lookup failed for {model}: {exc}\n")
    return DEFAULT_MODEL_VARS.get(model, "")


def clear_backend_cache(base_url: str):
    url = f"{base_url.rstrip('/')}/internal/cache/clear?target=all"
    status, _, body, elapsed = _http_request(url, method="POST", timeout=30)
    sys.stderr.write(f"[INFO] Cache clear -> HTTP {status} ({elapsed:.2f}s): {body.decode('utf-8', errors='ignore').strip()}\n")


def warm_task(task: dict, base_url: str, timeout: int):
    params = {
        "datatype": "model",
        "dataname": task["model"],
        "starttime": task["starttime"],
        "endtime": task["endtime"],
        "lat": f"{task['lat']:.2f}",
        "lon": f"{task['lon']:.2f}",
    }
    if task.get("var"):
        params["var"] = task["var"]
    if task.get("level"):
        params["level"] = task["level"]

    qs = urllib.parse.urlencode(params)
    url = f"{base_url.rstrip('/')}/internal/data?{qs}"
    try:
        status, headers, body, elapsed = _http_request(url, timeout=timeout)
        xcache = headers.get("X-Cache") or headers.get("x-cache") or "-"
        return {
            "ok": status == 200,
            "status": status,
            "model": task["model"],
            "day": task.get("day", ""),
            "quadrant": task["quadrant"],
            "cache": xcache,
            "bytes": len(body),
            "elapsed": elapsed,
        }
    except urllib.error.HTTPError as he:
        return {
            "ok": False,
            "status": he.code,
            "model": task["model"],
            "day": task.get("day", ""),
            "quadrant": task["quadrant"],
            "cache": "HTTP_ERR",
            "bytes": 0,
            "elapsed": 0.0,
            "error": f"HTTP {he.code}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": 0,
            "model": task["model"],
            "day": task.get("day", ""),
            "quadrant": task["quadrant"],
            "cache": "ERR",
            "bytes": 0,
            "elapsed": 0.0,
            "error": str(exc),
        }


def _build_prioritized_dates(today, days_back: int, days_forward: int):
    """
    Returns dates covering [today - (days_back - 1) .. today .. today + days_forward],
    ordered from today outward (H, H-1, H+1, H-2, H+2, ...) so hottest days warm first.
    """
    back_count = max(1, days_back) - 1
    fwd_count = max(0, days_forward)
    ordered = [today]
    for offset in range(1, max(back_count, fwd_count) + 1):
        if offset <= back_count:
            ordered.append(today - timedelta(days=offset))
        if offset <= fwd_count:
            ordered.append(today + timedelta(days=offset))
    return ordered


def main():
    parser = argparse.ArgumentParser(description="Pre-warm Mandala Backend Zarr chunk cache across 4 Indonesian quadrants.")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help=f"Backend base URL (default: {DEFAULT_BASE_URL})")
    parser.add_argument("--models", default="inacawo_ocean_2d,inacawo_ocean_3d,inacawo_wrf_2d,inacawo_wrf_3d", help="Comma-separated model names")
    parser.add_argument("--quadrants", default="SW,NW,SE,NE", help="Comma-separated quadrants to warm (SW,NW,SE,NE)")
    parser.add_argument("--days", type=int, default=None, help="(Legacy alias for --days-back) Number of past days including today")
    parser.add_argument("--days-back", type=int, default=4, help="Past days including today to warm (default: 4 -> H-3..H)")
    parser.add_argument("--days-forward", type=int, default=1, help="Future forecast days ahead of today to warm (default: 1 -> H+1)")
    parser.add_argument("--concurrency", type=int, default=2, help="Concurrent warm requests (default: 2)")
    parser.add_argument("--timeout", type=int, default=120, help="Per-request timeout in seconds (default: 120)")
    parser.add_argument("--clear-first", action="store_true", help="Clear backend cache before warming")
    parser.add_argument("--clear-fe-after", action="store_true", help="Trigger POST /API/admin/cache/clear?target=fe on frontend after prewarm finishes")
    parser.add_argument("--fe-url", default=None, help="Override MANDALA_FE_URL for --clear-fe-after")
    parser.add_argument("--dry-run", action="store_true", help="Print planned warm tasks without executing")
    args = parser.parse_args()

    days_back = args.days if args.days is not None else args.days_back
    now_utc = datetime.now(timezone.utc)
    today = now_utc.date()
    target_dates = _build_prioritized_dates(today, days_back=days_back, days_forward=args.days_forward)

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    quads = [q.strip().upper() for q in args.quadrants.split(",") if q.strip().upper() in QUADRANT_POINTS]

    if args.clear_first and not args.dry_run:
        clear_backend_cache(args.base_url)

    model_vars = {
        model: (DEFAULT_MODEL_VARS.get(model, "") if args.dry_run else resolve_model_vars(args.base_url, model))
        for model in models
    }

    # Build per-day tasks prioritized from today outward so each request stays small & resilient
    tasks = []
    for d in target_dates:
        day_str = d.isoformat()
        starttime = f"{day_str}T00:00:00"
        endtime = f"{day_str}T23:00:00"
        for model in models:
            var_str = model_vars[model]
            for q in quads:
                lat, lon = QUADRANT_POINTS[q]
                t = {
                    "model": model,
                    "day": day_str,
                    "quadrant": q,
                    "lat": lat,
                    "lon": lon,
                    "starttime": starttime,
                    "endtime": endtime,
                    "var": var_str,
                }
                if model in DEFAULT_MODEL_LEVELS:
                    t["level"] = DEFAULT_MODEL_LEVELS[model]
                tasks.append(t)

    if args.dry_run:
        date_span = f"{min(target_dates).isoformat()} .. {max(target_dates).isoformat()}"
        print(f"[DRY-RUN] {len(tasks)} per-day tasks for {date_span} ({len(target_dates)} days: -{days_back-1}..+{args.days_forward}):")
        for t in tasks:
            lvl_str = f" level={t['level']}" if t.get("level") else ""
            print(f"  - {t['day']} {t['model']} [{t['quadrant']}] ({t['lat']}, {t['lon']}){lvl_str} vars={t['var']}")
        return

    t_start = time.monotonic()
    ok_count = 0
    skipped_404 = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as ex:
        futs = [ex.submit(warm_task, t, args.base_url, args.timeout) for t in tasks]
        for fut in concurrent.futures.as_completed(futs):
            res = fut.result()
            if res["ok"]:
                ok_count += 1
            elif res["status"] == 404:
                skipped_404 += 1
            err_msg = f" err={res.get('error')}" if res.get("error") else ""
            print(
                f"[PREWARM] day={res['day']} model={res['model']} quad={res['quadrant']} status={res['status']} "
                f"cache={res['cache']} bytes={res['bytes']} elapsed={res['elapsed']:.2f}s{err_msg}"
            )

    total_elapsed = time.monotonic() - t_start
    print(f"[DONE] Warmed {ok_count}/{len(tasks)} tasks (404 skipped: {skipped_404}) in {total_elapsed:.2f}s")

    if args.clear_fe_after:
        clear_fe_cache(fe_url=args.fe_url, target="fe")


if __name__ == "__main__":
    main()
