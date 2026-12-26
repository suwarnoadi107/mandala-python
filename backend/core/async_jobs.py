"""
Async Job Manager Module (Solution 3B).

Provides background job execution, status tracking, and asynchronous query handling
for long timeframe data queries (VAR_2160, VAR_4320, 90-180 days).

Uses Redis when available so job status/results are shared across all Gunicorn workers,
with automatic fallback to local in-memory storage if Redis is unavailable or during testing.
"""

import os
import sys
import json
import uuid
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

try:
    import redis as _redis_lib
except ImportError:
    _redis_lib = None

from flask import has_app_context, current_app

JOB_TTL_SECONDS = int(os.getenv("ASYNC_JOB_TTL", "3600"))
JOB_META_PREFIX = "mandala_be_job_meta:"
JOB_RESULT_PREFIX = "mandala_be_job_res:"
JOB_INDEX_KEY = "mandala_be_job_ids"


class JobManager:
    """
    Multi-worker safe background job manager backed by Redis with in-memory fallback.
    """

    def __init__(self, max_workers=4):
        self.executor = ThreadPoolExecutor(max_workers=max_workers)
        self.jobs = {}
        self.lock = threading.Lock()
        self._redis_client = None
        self._redis_init_attempted = False

    def _get_redis(self):
        argv0 = sys.argv[0] if sys.argv else ""
        if "unittest" in argv0 or "pytest" in argv0:
            if not (has_app_context() and current_app.config.get("REDIS_JOBS_IN_TESTING")):
                return None
        if has_app_context() and current_app.config.get("TESTING") and not current_app.config.get("REDIS_JOBS_IN_TESTING"):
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

    def _save_meta_redis(self, job_id: str, meta: dict):
        client = self._get_redis()
        if client is None:
            return
        try:
            pipe = client.pipeline()
            pipe.setex(f"{JOB_META_PREFIX}{job_id}", JOB_TTL_SECONDS, json.dumps(meta))
            pipe.sadd(JOB_INDEX_KEY, job_id)
            pipe.expire(JOB_INDEX_KEY, JOB_TTL_SECONDS * 2)
            pipe.execute()
        except Exception:
            pass

    def _save_result_redis(self, job_id: str, result):
        client = self._get_redis()
        if client is None:
            return
        try:
            client.setex(f"{JOB_RESULT_PREFIX}{job_id}", JOB_TTL_SECONDS, json.dumps(result))
        except Exception:
            pass

    def submit_job(self, func, *args, **kwargs):
        """
        Submits a function for background execution and returns a unique job_id.
        """
        job_id = str(uuid.uuid4())
        now = time.time()
        created_at = datetime.utcnow().isoformat() + "Z"

        meta = {
            "job_id": job_id,
            "status": "processing",
            "progress": 0,
            "created_at": created_at,
            "updated_at": created_at,
            "start_time": now,
            "error": None,
        }

        with self.lock:
            self.jobs[job_id] = {**meta, "result": None}
        self._save_meta_redis(job_id, meta)

        # Capture redis handle before entering background thread (outside Flask app context)
        use_redis = self._get_redis() is not None

        def _worker():
            try:
                res = func(*args, **kwargs)
                finish_time = time.time()
                updated_meta = {
                    **meta,
                    "status": "completed",
                    "progress": 100,
                    "updated_at": datetime.utcnow().isoformat() + "Z",
                    "elapsed_seconds": round(finish_time - now, 2),
                }
                with self.lock:
                    if job_id in self.jobs:
                        self.jobs[job_id].update(updated_meta)
                        self.jobs[job_id]["result"] = res
                if use_redis:
                    self._save_result_redis(job_id, res)
                    self._save_meta_redis(job_id, updated_meta)
            except Exception as exc:
                finish_time = time.time()
                updated_meta = {
                    **meta,
                    "status": "failed",
                    "error": str(exc),
                    "updated_at": datetime.utcnow().isoformat() + "Z",
                    "elapsed_seconds": round(finish_time - now, 2),
                }
                with self.lock:
                    if job_id in self.jobs:
                        self.jobs[job_id].update(updated_meta)
                if use_redis:
                    self._save_meta_redis(job_id, updated_meta)

        self.executor.submit(_worker)
        return job_id

    def get_job(self, job_id):
        """
        Retrieves current status information for a given job_id (checks Redis first, then local memory).
        """
        client = self._get_redis()
        if client is not None:
            try:
                raw = client.get(f"{JOB_META_PREFIX}{job_id}")
                if raw:
                    job = json.loads(raw)
                    return {
                        "job_id": job["job_id"],
                        "status": job["status"],
                        "progress": job["progress"],
                        "created_at": job["created_at"],
                        "updated_at": job["updated_at"],
                        "elapsed_seconds": job.get("elapsed_seconds") or round(time.time() - job["start_time"], 2),
                        "error": job["error"],
                    }
            except Exception:
                pass

        with self.lock:
            job = self.jobs.get(job_id)
            if not job:
                return None
            return {
                "job_id": job["job_id"],
                "status": job["status"],
                "progress": job["progress"],
                "created_at": job["created_at"],
                "updated_at": job["updated_at"],
                "elapsed_seconds": job.get("elapsed_seconds") or round(time.time() - job["start_time"], 2),
                "error": job["error"],
            }

    def get_result(self, job_id):
        """
        Retrieves the completed result payload for a given job_id (shared across workers via Redis).
        """
        client = self._get_redis()
        if client is not None:
            try:
                raw_meta = client.get(f"{JOB_META_PREFIX}{job_id}")
                if raw_meta:
                    job = json.loads(raw_meta)
                    if job.get("status") == "completed":
                        raw_res = client.get(f"{JOB_RESULT_PREFIX}{job_id}")
                        job["result"] = json.loads(raw_res) if raw_res is not None else None
                    else:
                        job["result"] = None
                    return job
            except Exception:
                pass

        with self.lock:
            return self.jobs.get(job_id)

    def clear_jobs(self, include_running=False):
        """
        Clears cached async job results from Redis and local memory.
        """
        removed = 0
        client = self._get_redis()
        if client is not None:
            try:
                job_ids = list(client.smembers(JOB_INDEX_KEY) or [])
                for jid in job_ids:
                    raw = client.get(f"{JOB_META_PREFIX}{jid}")
                    if not raw:
                        client.srem(JOB_INDEX_KEY, jid)
                        continue
                    job = json.loads(raw)
                    if include_running or job.get("status") != "processing":
                        client.delete(f"{JOB_META_PREFIX}{jid}", f"{JOB_RESULT_PREFIX}{jid}")
                        client.srem(JOB_INDEX_KEY, jid)
                        removed += 1
            except Exception:
                pass

        with self.lock:
            if include_running:
                local_removed = len(self.jobs)
                self.jobs.clear()
                return max(removed, local_removed)
            to_delete = [jid for jid, job in self.jobs.items() if job.get("status") != "processing"]
            for jid in to_delete:
                del self.jobs[jid]
            return max(removed, len(to_delete))

    def get_stats(self):
        """
        Returns summary counts of jobs across workers (via Redis if active, else local memory).
        """
        client = self._get_redis()
        if client is not None:
            try:
                job_ids = list(client.smembers(JOB_INDEX_KEY) or [])
                processing = completed = failed = total = 0
                stale = []
                for jid in job_ids:
                    raw = client.get(f"{JOB_META_PREFIX}{jid}")
                    if not raw:
                        stale.append(jid)
                        continue
                    total += 1
                    st = json.loads(raw).get("status")
                    if st == "processing":
                        processing += 1
                    elif st == "completed":
                        completed += 1
                    elif st == "failed":
                        failed += 1
                if stale:
                    client.srem(JOB_INDEX_KEY, *stale)
                return {
                    "backend": "redis",
                    "total": total,
                    "processing": processing,
                    "completed": completed,
                    "failed": failed,
                }
            except Exception:
                pass

        with self.lock:
            total = len(self.jobs)
            processing = sum(1 for j in self.jobs.values() if j.get("status") == "processing")
            completed = sum(1 for j in self.jobs.values() if j.get("status") == "completed")
            failed = sum(1 for j in self.jobs.values() if j.get("status") == "failed")
            return {
                "backend": "memory",
                "total": total,
                "processing": processing,
                "completed": completed,
                "failed": failed,
            }


# Global singleton instance of JobManager
job_manager = JobManager(max_workers=8)
