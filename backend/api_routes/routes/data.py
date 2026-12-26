"""
Data Blueprint Module.

Defines HTTP REST endpoint `/internal/data` for querying atmospheric, oceanographic,
hydrologic models, observation station data, and live weather radar rasters in JSON format.

Includes:
- Solution 3B: Asynchronous Background Job Execution & Polling endpoints (`/internal/data/jobs/<job_id>`)
- Solution 3D: Chunked JSON Streaming Response for immediate TTFB (`stream=true`)
"""

import json
import logging
import os
import time as time_module
from datetime import datetime
from flask import Blueprint, request, jsonify, Response, stream_with_context, current_app

from core.app import cache
from core.helpers import ds_to_json, get_dynamic_timeout, get_data_cache_ttl, build_cache_key
from core.s3_utils import get_data
from core.error import render_error_response
from core.async_jobs import job_manager


data_bp = Blueprint('data_bp', __name__)
SINGLEFLIGHT_LOCK_TTL = int(os.getenv("SINGLEFLIGHT_LOCK_TTL", "60"))
SINGLEFLIGHT_MAX_WAIT = float(os.getenv("SINGLEFLIGHT_MAX_WAIT", "30.0"))
SINGLEFLIGHT_POLL_INTERVAL = float(os.getenv("SINGLEFLIGHT_POLL_INTERVAL", "0.2"))


def _is_cache_enabled() -> bool:
    if current_app.config.get("TESTING"):
        return bool(current_app.config.get("CACHE_IN_TESTING"))
    return str(os.getenv("DISABLE_DATA_CACHE", "false")).lower() not in ("true", "1", "yes")


def _safe_cache_get(key: str):
    try:
        return cache.get(key)
    except Exception:
        return None


def _safe_cache_set(key: str, value, timeout: int) -> bool:
    try:
        cache.set(key, value, timeout=int(timeout))
        return True
    except Exception:
        return False


def _safe_cache_add(key: str, value, timeout: int):
    try:
        return bool(cache.add(key, value, timeout=int(timeout)))
    except Exception:
        return None


def _safe_cache_delete(key: str):
    try:
        cache.delete(key)
    except Exception:
        pass


def _render_data_response(data, cache_status: str, sf_status: str = None, start_ts: float = None):
    if "text/html" in request.headers.get("Accept", ""):
        pretty_json = json.dumps(data, indent=2)
        resp = Response(f"""
            <!DOCTYPE html>
            <html>
            <head>
                <title>Data Preview | Mandala Data API</title>
                <style>
                    body {{ background-color: #0d1117; color: #c9d1d9; font-family: 'JetBrains Mono', monospace; padding: 20px; margin: 0; }}
                    .top-nav {{ display: flex; align-items: center; justify-content: space-between; background: #161b22; padding: 12px 24px; border-bottom: 1px solid #30363d; margin-bottom: 20px; font-family: sans-serif; }}
                    .brand {{ font-weight: bold; color: #58a6ff; text-decoration: none; font-size: 1.1rem; }}
                    .nav-links {{ display: flex; gap: 12px; }}
                    .nav-btn {{ background: #21262d; color: #c9d1d9; border: 1px solid #30363d; padding: 6px 14px; border-radius: 6px; text-decoration: none; font-size: 0.9rem; }}
                    .nav-btn-primary {{ background: #238636; color: #ffffff; border: none; }}
                    .nav-btn:hover {{ opacity: 0.9; }}
                    pre {{ padding: 0 24px; font-size: 0.9rem; line-height: 1.5; }}
                </style>
            </head>
            <body>
                <div class="top-nav">
                    <a href="/apidocs/" class="brand">Mandala Data API</a>
                    <div class="nav-links">
                        <a href="/history" class="nav-btn nav-btn-primary">📜 Request & Conversion History</a>
                        <a href="/apidocs/" class="nav-btn">Swagger Docs</a>
                    </div>
                </div>
                <pre>{pretty_json}</pre>
            </body>
            </html>
            """, mimetype="text/html")
    else:
        resp = jsonify(data)

    resp.headers["X-Cache"] = cache_status
    if sf_status:
        resp.headers["X-Singleflight"] = sf_status
    if start_ts is not None:
        resp.headers["X-Response-Time"] = f"{(time_module.perf_counter() - start_ts) * 1000:.1f}ms"
    return resp


KNOWN_OBS_COLLECTIONS = {"svp", "vaws", "maws", "arvor_i", "arvor_c"}


def _is_empty_obs_error(datatype: str, dataname: str, exc: ValueError) -> bool:
    if (datatype or "").strip().lower() != "obs":
        return False
    if (dataname or "").strip().lower() not in KNOWN_OBS_COLLECTIONS:
        return False
    msg = str(exc).lower()
    return "no data found" in msg or "no station data found" in msg


def _fetch_and_convert_data(query_kwargs):
    """
    Helper function to execute get_data and convert to JSON dictionary payload.
    Used for both sync, async, and streaming execution.
    """
    try:
        ds = get_data(**query_kwargs)
        return ds_to_json(ds, datatype=query_kwargs.get("datatype"))
    except ValueError as ve:
        if _is_empty_obs_error(query_kwargs.get("datatype"), query_kwargs.get("dataname"), ve):
            return []
        raise


def _should_use_async(is_async_param, starttime_str, endtime_str):
    """
    Determines if request should run asynchronously based on explicit flag or date range (>30 days).
    """
    if is_async_param and str(is_async_param).lower() in ['true', '1', 'yes']:
        return True
    
    if starttime_str and endtime_str:
        try:
            # Parse ISO date strings to check day span
            st = datetime.fromisoformat(starttime_str.replace("Z", ""))
            et = datetime.fromisoformat(endtime_str.replace("Z", ""))
            if (et - st).days >= 30:
                return True
        except Exception:
            pass
    return False


@data_bp.route("/internal/data", methods=["GET"])
def internal_api_data():      
    """
    Access data model/grid/obs in JSON format (with optional filtering).

    Supports:
    - Synchronous JSON response
    - Solution 3B: Asynchronous Job Processing (`async=true` or timeframe >= 30 days)
    - Solution 3D: Chunked JSON Streaming (`stream=true`)
    """
    try:
        req_start_ts = time_module.perf_counter()
        datatype = (request.args.get("datatype", type=str) or "").strip().lower()
        dataname = (request.args.get("dataname", type=str) or "").strip()
        lat = request.args.get("lat", "")
        lon = request.args.get("lon", "")
        minlat = request.args.get("minlat", type=float)
        maxlat = request.args.get("maxlat", type=float)
        minlon = request.args.get("minlon", type=float)
        maxlon = request.args.get("maxlon", type=float)
        var = request.args.get("var")
        level = request.args.get("level")
        time = request.args.get("time", type=str)
        starttime = request.args.get("starttime", type=str)
        endtime = request.args.get("endtime", type=str)
        time_step = request.args.get("time_step") or request.args.get("step_time")
        bmkgid = request.args.get("bmkgid", type=str)
        mode = request.args.get("mode", type=str)
        
        # Additional control flags for Solution 3B & 3D
        is_async = request.args.get("async", type=str)
        is_stream = request.args.get("stream", type=str)

        if datatype in ['weather_radar']:
            return render_error_response(400, "Bad Request", message="Datatype 'weather_radar' from local drive is not supported or disabled.")
        
        query_kwargs = {
            "datatype": datatype, "dataname": dataname,
            "minlat": minlat, "maxlat": maxlat, "minlon": minlon, "maxlon": maxlon,
            "lat": lat, "lon": lon,
            "var": var, "level": level,
            "time": time, "starttime": starttime, "endtime": endtime,
            "time_step": time_step,
            "bmkgid": bmkgid, "mode": mode
        }

        # 3B: Asynchronous Task Submission for large timeframes or explicit async requests
        if _should_use_async(is_async, starttime, endtime):
            job_id = job_manager.submit_job(_fetch_and_convert_data, query_kwargs)
            return jsonify({
                "status": "processing",
                "job_id": job_id,
                "message": "Data query is processing asynchronously in the background.",
                "check_status_url": f"/internal/data/jobs/{job_id}",
                "result_url": f"/internal/data/jobs/{job_id}/result"
            }), 202

        # 3D: Solution 3D - Chunked JSON Streaming Response for immediate TTFB
        if is_stream and str(is_stream).lower() in ['true', '1', 'yes']:
            def generate_chunks():
                data = _fetch_and_convert_data(query_kwargs)
                encoded = json.dumps(data)
                chunk_size = 4096
                for i in range(0, len(encoded), chunk_size):
                    yield encoded[i:i + chunk_size]

            return Response(stream_with_context(generate_chunks()), mimetype="application/json")

        # Synchronous execution with Redis cache & singleflight stampede protection
        use_cache = _is_cache_enabled()
        cache_key = build_cache_key("data", query_kwargs) if use_cache else None
        lock_key = f"sf_lock:{cache_key}" if cache_key else None

        if use_cache:
            cached_data = _safe_cache_get(cache_key)
            if cached_data is not None:
                return _render_data_response(cached_data, cache_status="HIT", start_ts=req_start_ts)

            # Acquire singleflight lock so concurrent cold identical requests hit S3 only once
            acquired = _safe_cache_add(lock_key, "1", timeout=SINGLEFLIGHT_LOCK_TTL)
            if acquired is False:
                deadline = time_module.monotonic() + SINGLEFLIGHT_MAX_WAIT
                while time_module.monotonic() < deadline:
                    time_module.sleep(SINGLEFLIGHT_POLL_INTERVAL)
                    cached_data = _safe_cache_get(cache_key)
                    if cached_data is not None:
                        return _render_data_response(cached_data, cache_status="HIT", sf_status="WAITED", start_ts=req_start_ts)
                    if _safe_cache_get(lock_key) is None:
                        break
                # Leader finished without caching (e.g. error) or timed out; compute directly
                acquired = _safe_cache_add(lock_key, "1", timeout=SINGLEFLIGHT_LOCK_TTL)
            sf_status = "LEADER" if acquired is True else None
        else:
            acquired = None
            sf_status = None

        is_empty_obs = False
        try:
            try:
                ds = get_data(**query_kwargs)
                data = ds_to_json(ds, datatype=datatype)
            except ValueError as ve:
                if _is_empty_obs_error(datatype, dataname, ve):
                    data = []
                    is_empty_obs = True
                else:
                    raise

            if datatype == "obs" and isinstance(data, list) and len(data) == 0:
                is_empty_obs = True

            if use_cache and cache_key and not is_empty_obs:
                ttl = get_data_cache_ttl(
                    datatype=datatype,
                    starttime=starttime,
                    endtime=endtime,
                    time_param=time,
                )
                _safe_cache_set(cache_key, data, timeout=ttl)
        finally:
            if acquired is True and lock_key:
                _safe_cache_delete(lock_key)

        return _render_data_response(
            data,
            cache_status="MISS" if (use_cache and not is_empty_obs) else "BYPASS",
            sf_status=sf_status,
            start_ts=req_start_ts,
        )

    except ValueError as ve:
        return render_error_response(404, "Data Not Found", message="Data is unavailable or parameter is not valid.", details=str(ve))
    except Exception as e:
        logging.error(f"Internal Server Error in /internal/data: {e}", exc_info=True)
        return render_error_response(500, "Internal Server Error", message="An unexpected error occurred while processing your request.", details=str(e))


@data_bp.route("/internal/data/jobs/<job_id>", methods=["GET"])
def get_async_job_status(job_id):
    """
    Solution 3B: Endpoint to check status and progress of an asynchronous job.
    """
    job_info = job_manager.get_job(job_id)
    if not job_info:
        return render_error_response(404, "Job Not Found", message=f"No background job found with ID {job_id}")
    
    return jsonify(job_info)


@data_bp.route("/internal/data/jobs/<job_id>/result", methods=["GET"])
def get_async_job_result(job_id):
    """
    Solution 3B: Endpoint to retrieve completed payload result of an asynchronous job.
    """
    job_data = job_manager.get_result(job_id)
    if not job_data:
        return render_error_response(404, "Job Not Found", message=f"No background job found with ID {job_id}")
    
    if job_data["status"] == "processing":
        return jsonify({
            "status": "processing",
            "message": "Job is still processing. Please try again later.",
            "check_status_url": f"/internal/data/jobs/{job_id}"
        }), 202

    if job_data["status"] == "failed":
        return render_error_response(500, "Job Execution Failed", message=job_data.get("error", "Unknown background error"))

    return jsonify(job_data["result"])