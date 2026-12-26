#!/usr/bin/env python3
"""
Pull-based Model Update Watcher for Mandala LTA FE Cache Synchronization.

Polls the upstream Mandala Backend forecast health endpoint:
    GET {DASHBOARD_SERVER_URL}/health/model/forecast?format=json

When any model's `latest_runtime` or `latest_time` changes compared to the
saved local snapshot (.model_runtime_state.json), triggers a local FE cache
clear via:
    POST {FE_BASE_URL}/API/admin/cache/clear?target=fe
using the least-privilege `X-Cache-Clear-Key` header loaded from `.env`.

Uses only the Python standard library so it runs reliably from cron without
requiring a virtualenv.
"""

import argparse
import fcntl
import json
import logging
import os
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_ENV_FILE = BASE_DIR / ".env"
DEFAULT_STATE_FILE = BASE_DIR / ".model_runtime_state.json"
DEFAULT_LOCK_FILE = BASE_DIR / ".model_watcher.lock"

logging.basicConfig(
    level=os.getenv("WATCHER_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] model_watcher: %(message)s",
)
logger = logging.getLogger("model_watcher")


def load_env_file(env_path: Path) -> dict[str, str]:
    """Parse KEY=VALUE pairs from a .env file without external dependencies."""
    parsed: dict[str, str] = {}
    if not env_path.exists():
        return parsed
    with env_path.open("r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if not key:
                continue
            # Strip inline comments for unquoted values
            if val and val[0] in ("'", '"') and val[-1] == val[0] and len(val) >= 2:
                val = val[1:-1]
            else:
                if " #" in val:
                    val = val.split(" #", 1)[0].strip()
            parsed[key] = val
    return parsed


def get_config(env_path: Path) -> dict[str, str]:
    file_env = load_env_file(env_path)

    def _get(name: str, default: str = "") -> str:
        return (os.getenv(name) or file_env.get(name) or default).strip()

    return {
        "dashboard_url": _get("DASHBOARD_SERVER_URL", "http://127.0.0.1:8450").rstrip("/"),
        "fe_url": _get("FE_BASE_URL", "http://127.0.0.1:2008").rstrip("/"),
        "clear_key": _get("CACHE_CLEAR_API_KEY", ""),
    }


def fetch_model_runtimes(dashboard_url: str, timeout: int = 15) -> dict[str, dict[str, str | None]]:
    url = f"{dashboard_url}/health/model/forecast?format=json"
    ctx = ssl._create_unverified_context()
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    rows = payload.get("data", []) if isinstance(payload, dict) else []
    snapshot: dict[str, dict[str, str | None]] = {}
    for row in rows:
        model_name = row.get("model")
        if model_name:
            snapshot[str(model_name)] = {
                "latest_runtime": row.get("latest_runtime"),
                "latest_time": row.get("latest_time"),
            }
    return snapshot


def load_state(state_path: Path) -> dict:
    if not state_path.exists():
        return {}
    try:
        with state_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception as e:
        logger.warning("Failed to read state file %s (%s); treating as empty.", state_path, e)
        return {}


def save_state_atomic(state_path: Path, state: dict) -> None:
    tmp_path = state_path.with_suffix(state_path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp_path, state_path)


def diff_snapshots(prev: dict, curr: dict) -> dict[str, tuple]:
    changes = {}
    all_models = sorted(set(prev.keys()) | set(curr.keys()))
    for model in all_models:
        if prev.get(model) != curr.get(model):
            changes[model] = (prev.get(model), curr.get(model))
    return changes


def trigger_fe_cache_clear(fe_url: str, clear_key: str, timeout: int = 15) -> dict:
    if not clear_key:
        raise RuntimeError("CACHE_CLEAR_API_KEY is empty or not configured in .env")
    url = f"{fe_url}/API/admin/cache/clear?target=fe"
    ctx = ssl._create_unverified_context()
    req = urllib.request.Request(
        url,
        method="POST",
        headers={
            "X-Cache-Clear-Key": clear_key,
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        body = resp.read().decode("utf-8")
        if resp.status != 200:
            raise RuntimeError(f"Unexpected HTTP status {resp.status}: {body}")
        return json.loads(body)


def run_prewarm() -> None:
    prewarm_script = BASE_DIR / "prewarm_cache.py"
    if not prewarm_script.exists():
        logger.warning("prewarm_cache.py not found at %s; skipping prewarm.", prewarm_script)
        return
    logger.info("Triggering FE prewarm: %s --once", prewarm_script)
    result = subprocess.run(
        [sys.executable, str(prewarm_script), "--once"],
        cwd=str(BASE_DIR),
        check=False,
    )
    if result.returncode != 0:
        logger.warning("prewarm_cache.py exited with status %s", result.returncode)


def run_once(
    env_path: Path = DEFAULT_ENV_FILE,
    state_path: Path = DEFAULT_STATE_FILE,
    dry_run: bool = False,
    force_clear: bool = False,
    prewarm: bool = False,
    timeout: int = 15,
) -> int:
    cfg = get_config(env_path)
    try:
        curr = fetch_model_runtimes(cfg["dashboard_url"], timeout=timeout)
    except Exception as e:
        logger.error("Failed to fetch backend model health (%s): %s", cfg["dashboard_url"], e)
        return 1

    if not curr:
        logger.warning("Backend returned empty model runtime data; keeping existing state untouched.")
        return 1

    prev = load_state(state_path)
    if not prev and not force_clear:
        if dry_run:
            logger.info("[DRY-RUN] Would save initial snapshot for %d models.", len(curr))
        else:
            save_state_atomic(state_path, curr)
            logger.info("Initialized model runtime state (%d models) at %s.", len(curr), state_path)
        return 0

    changes = diff_snapshots(prev, curr)
    if not changes and not force_clear:
        logger.info("No model runtime changes detected (%d models checked).", len(curr))
        return 0

    if changes:
        for model, (old_val, new_val) in changes.items():
            logger.info("Model updated: %s | %s -> %s", model, old_val, new_val)
    else:
        logger.info("Force clear requested with no runtime diff.")

    if dry_run:
        logger.info("[DRY-RUN] Would call POST %s/API/admin/cache/clear?target=fe", cfg["fe_url"])
        return 0

    try:
        res = trigger_fe_cache_clear(cfg["fe_url"], cfg["clear_key"], timeout=timeout)
        logger.info("FE cache cleared successfully: %s", json.dumps(res))
    except Exception as e:
        logger.error("Failed to clear FE cache (state NOT updated so next cycle will retry): %s", e)
        return 1

    save_state_atomic(state_path, curr)
    logger.info("Updated model runtime state saved to %s.", state_path)

    if prewarm:
        run_prewarm()

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Watch upstream model forecast runtimes and clear Mandala LTA FE cache on updates."
    )
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE, help="Path to .env file")
    parser.add_argument("--state-file", type=Path, default=DEFAULT_STATE_FILE, help="Path to JSON state file")
    parser.add_argument("--lock-file", type=Path, default=DEFAULT_LOCK_FILE, help="Path to flock file")
    parser.add_argument("--timeout", type=int, default=15, help="HTTP timeout in seconds (default: 15)")
    parser.add_argument("--dry-run", action="store_true", help="Detect changes without clearing cache or writing state")
    parser.add_argument("--force-clear", action="store_true", help="Clear FE cache even if runtimes did not change")
    parser.add_argument("--prewarm", action="store_true", help="Run prewarm_cache.py --once after clearing FE cache")
    args = parser.parse_args()

    with args.lock_file.open("w", encoding="utf-8") as lock_fp:
        try:
            fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logger.info("Another model_watcher instance is already running; skipping.")
            return 0
        return run_once(
            env_path=args.env_file,
            state_path=args.state_file,
            dry_run=args.dry_run,
            force_clear=args.force_clear,
            prewarm=args.prewarm,
            timeout=args.timeout,
        )


if __name__ == "__main__":
    sys.exit(main())
