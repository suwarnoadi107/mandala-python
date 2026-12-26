"""
Cache Management Blueprint Module.

Defines HTTP REST endpoints `/internal/cache/clear` (alias `/cache/clear`) and
`/internal/cache/status` (alias `/cache/status`) for inspecting and clearing
Flask-Caching/Redis cache, S3 client LRU cache, and completed async job payloads.
"""

import os
from flask import Blueprint, request, jsonify, current_app

from core.app import cache
from core.nearby import clear_nearby_catalog_cache
from core.s3_utils import config_s3, config_s3_async, open_zarr_dataset, get_chunk_cache_stats, clear_chunk_cache
from core.async_jobs import job_manager

cache_bp = Blueprint("cache_bp", __name__)


def _check_redis_status():
    cache_type = current_app.config.get("CACHE_TYPE")
    info = {
        "type": cache_type,
        "default_timeout": current_app.config.get("CACHE_DEFAULT_TIMEOUT"),
        "host": current_app.config.get("CACHE_REDIS_HOST"),
        "port": current_app.config.get("CACHE_REDIS_PORT"),
        "data_response_cache_enabled": str(os.getenv("DISABLE_DATA_CACHE", "false")).lower() not in ("true", "1", "yes"),
    }
    if cache_type == "RedisCache":
        try:
            backend = getattr(cache, "cache", None)
            client = getattr(backend, "_write_client", None) or getattr(backend, "_read_client", None)
            if client is not None:
                info["connected"] = bool(client.ping())
                info["dbsize"] = int(client.dbsize())
            else:
                info["connected"] = False
        except Exception as exc:
            info["connected"] = False
            info["error"] = str(exc)
    return info


@cache_bp.route("/internal/cache/status", methods=["GET"])
@cache_bp.route("/cache/status", methods=["GET"])
def get_cache_status():
    """
    Get current cache configuration and in-memory cache statistics.
    ---
    tags:
      - Cache
    responses:
      200:
        description: Cache status retrieved successfully
    """
    s3_info = config_s3.cache_info()
    zarr_info = open_zarr_dataset.cache_info() if hasattr(open_zarr_dataset, "cache_info") else {}
    return jsonify({
        "status": "success",
        "flask_cache": _check_redis_status(),
        "s3_client_cache": {
            "hits": s3_info.hits,
            "misses": s3_info.misses,
            "currsize": s3_info.currsize,
            "maxsize": s3_info.maxsize,
        },
        "zarr_dataset_cache": zarr_info,
        "zarr_chunk_cache": get_chunk_cache_stats(),
        "async_jobs_cache": job_manager.get_stats(),
    }), 200


@cache_bp.route("/internal/cache/clear", methods=["POST", "DELETE"])
@cache_bp.route("/cache/clear", methods=["POST", "DELETE"])
def clear_cache():
    """
    Clear application caches (Flask-Caching/Redis, S3 client cache, and async job results).

    HTTP Query Parameters:
        target (str, optional): Comma-separated cache targets to clear: 'all' (default),
            'flask', 's3', 'jobs'.
        include_running (str, optional): If 'true', also clears running async jobs from memory.
    ---
    tags:
      - Cache
    parameters:
      - name: target
        in: query
        type: string
        required: false
        default: all
        description: Cache target(s) to clear ('all', 'flask', 's3', 'jobs')
      - name: include_running
        in: query
        type: string
        required: false
        default: "false"
        description: Whether to also remove in-progress async jobs ('true' or 'false')
    responses:
      200:
        description: Cache cleared successfully
    """
    raw_target = (request.args.get("target") or "all").strip().lower()
    targets = {t.strip() for t in raw_target.split(",") if t.strip()}
    clear_all = "all" in targets or not targets
    include_running = str(request.args.get("include_running", "false")).strip().lower() in ("true", "1", "yes")

    results = {}

    if clear_all or "flask" in targets:
        try:
            cleared = cache.clear()
            clear_nearby_catalog_cache()
            results["flask_cache"] = {
                "cleared": bool(cleared) if cleared is not None else True,
                "type": current_app.config.get("CACHE_TYPE"),
            }
        except Exception as exc:
            results["flask_cache"] = {
                "cleared": False,
                "type": current_app.config.get("CACHE_TYPE"),
                "error": str(exc),
            }

    if clear_all or "s3" in targets:
        try:
            prev_size = config_s3.cache_info().currsize
            config_s3.cache_clear()
            config_s3_async.cache_clear()
            zarr_removed = 0
            if hasattr(open_zarr_dataset, "cache_info"):
                zarr_removed = open_zarr_dataset.cache_info().get("currsize", 0)
            if hasattr(open_zarr_dataset, "cache_clear"):
                open_zarr_dataset.cache_clear()
            chunks_removed = clear_chunk_cache()
            results["s3_client_cache"] = {
                "cleared": True,
                "entries_removed": prev_size,
                "zarr_entries_removed": zarr_removed,
                "zarr_chunks_removed": chunks_removed,
            }
        except Exception as exc:
            results["s3_client_cache"] = {
                "cleared": False,
                "error": str(exc),
            }

    if clear_all or "jobs" in targets:
        try:
            removed = job_manager.clear_jobs(include_running=include_running)
            results["async_jobs_cache"] = {
                "cleared": True,
                "entries_removed": removed,
            }
        except Exception as exc:
            results["async_jobs_cache"] = {
                "cleared": False,
                "error": str(exc),
            }

    return jsonify({
        "status": "success",
        "message": "Cache clear operation completed",
        "results": results,
    }), 200
