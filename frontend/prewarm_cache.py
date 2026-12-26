#!/usr/bin/env python3
"""
Cache Pre-warmer for Mandala LTA FE API (Priority 2 - Point 7B)

Pre-warms Redis cache for default coordinates:
- Major Indonesian cities (41 cities across all provinces)
- Pusat Kecamatan se-Jabodetabek (185 kecamatan across DKI Jakarta, Bogor, Depok, Tangerang, Bekasi)

Features:
- Smart coordinate deduplication matching MODEL_COORD_PRECISION so adjacent points sharing the same
  rounded cache key are queried only once.
- Gentle concurrency & delay throttling to protect upstream (DASHBOARD_SERVER_URL) from overload.
- Automatic JWT guest token acquisition and renewal.
- Can run once (--once) or as a periodic background loop (--interval SECONDS).
"""

import argparse
import concurrent.futures
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logging.basicConfig(
    level=os.getenv("PREWARM_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] prewarm: %(message)s"
)
logger = logging.getLogger("prewarm")

DEFAULT_BASE_URL = os.getenv("PREWARM_BASE_URL", "http://127.0.0.1:2008").rstrip("/")
DEFAULT_LOCATIONS_FILE = str(Path(__file__).resolve().parent / "prewarm_locations.json")
MODEL_COORD_PRECISION = int(os.getenv("MODEL_COORD_PRECISION", 2))


def load_catalog(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def build_deduplicated_tasks(
    catalog: dict,
    group: str = "all",
    dataset_filter: list[str] | None = None,
    precision: int = MODEL_COORD_PRECISION,
    days_ahead: int = 1,
) -> tuple[list[dict], int]:
    """
    Build deduplicated prewarm request tasks.
    Returns (tasks, raw_location_count).
    """
    locations = []
    if group in ("all", "major_cities"):
        locations.extend(catalog.get("major_cities", []))
    if group in ("all", "jabodetabek"):
        locations.extend(catalog.get("jabodetabek_kecamatan", []))

    datasets = catalog.get("metadata", {}).get("default_datasets", [])
    if dataset_filter:
        allowed = {d.strip().lower() for d in dataset_filter if d.strip()}
        datasets = [ds for ds in datasets if ds["dataname"].lower() in allowed]

    # Use current UTC date window (today 00:00:00 -> today + days_ahead 23:00:00)
    today = datetime.now(timezone.utc).date()
    starttime = f"{today.isoformat()}T00:00:00"
    endtime = f"{(today + timedelta(days=days_ahead)).isoformat()}T23:00:00"

    tasks = []
    seen_buckets = set()
    for ds in datasets:
        scope = ds.get("scope", "all")
        for loc in locations:
            if scope == "coastal" and not loc.get("coastal", False):
                continue
            r_lat = f"{round(float(loc['lat']), precision):.{precision}f}"
            r_lon = f"{round(float(loc['lon']), precision):.{precision}f}"
            bucket = (ds["datatype"], ds["dataname"], r_lat, r_lon)
            if bucket in seen_buckets:
                continue
            seen_buckets.add(bucket)
            tasks.append({
                "label": f"{loc['name']} ({loc['region']})",
                "params": {
                    "datatype": ds["datatype"],
                    "dataname": ds["dataname"],
                    "starttime": starttime,
                    "endtime": endtime,
                    "lat": r_lat,
                    "lon": r_lon,
                    "var": ds["var"],
                }
            })

    return tasks, len(locations)


def obtain_token(session: requests.Session, base_url: str) -> str:
    resp = session.post(
        f"{base_url}/API/auth/guest-login",
        json={"client_id": "mandala_prewarmer"},
        verify=False,
        timeout=(5, 10),
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def run_prewarm_cycle(
    base_url: str,
    catalog_path: str,
    group: str = "all",
    datasets: list[str] | None = None,
    concurrency: int = 2,
    delay: float = 0.5,
    precision: int = MODEL_COORD_PRECISION,
    days_ahead: int = 1,
    limit: int | None = None,
    dry_run: bool = False,
) -> dict:
    catalog = load_catalog(catalog_path)
    tasks, raw_loc_count = build_deduplicated_tasks(
        catalog,
        group=group,
        dataset_filter=datasets,
        precision=precision,
        days_ahead=days_ahead,
    )
    if limit is not None and limit > 0:
        tasks = tasks[:limit]

    logger.info(
        "Prewarm plan: group=%s raw_locations=%d deduplicated_tasks=%d precision=%d concurrency=%d",
        group, raw_loc_count, len(tasks), precision, concurrency,
    )

    if dry_run:
        for i, t in enumerate(tasks[:15], 1):
            p = t["params"]
            logger.info("  [dry-run %d/%d] %s -> %s (%s, %s)", i, len(tasks), t["label"], p["dataname"], p["lat"], p["lon"])
        if len(tasks) > 15:
            logger.info("  ... and %d more tasks", len(tasks) - 15)
        return {"dry_run": True, "raw_locations": raw_loc_count, "tasks": len(tasks)}

    session = requests.Session()
    token = obtain_token(session, base_url)
    headers = {"Authorization": f"Bearer {token}", "Accept-Encoding": "gzip"}

    stats = {"total": len(tasks), "hit": 0, "warmed": 0, "failed": 0, "elapsed_s": 0.0}
    t_cycle = time.perf_counter()

    def _execute_one(task: dict):
        t0 = time.perf_counter()
        try:
            resp = session.get(
                f"{base_url}/API/data",
                params=task["params"],
                headers=headers,
                verify=False,
                timeout=(20, 55),
            )
            dt = round(time.perf_counter() - t0, 2)
            xcache = resp.headers.get("X-Cache", "UNKNOWN")
            if resp.status_code == 200:
                if xcache == "HIT":
                    return ("hit", task["label"], task["params"]["dataname"], dt, resp.status_code, xcache)
                if delay > 0:
                    time.sleep(delay)
                return ("warmed", task["label"], task["params"]["dataname"], dt, resp.status_code, xcache)
            return ("failed", task["label"], task["params"]["dataname"], dt, resp.status_code, xcache)
        except Exception as exc:
            dt = round(time.perf_counter() - t0, 2)
            return ("failed", task["label"], task["params"]["dataname"], dt, str(exc), "ERR")

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        for idx, result in enumerate(pool.map(_execute_one, tasks), 1):
            outcome, label, dataname, dt, status, xcache = result
            stats[outcome] += 1
            if outcome == "failed":
                logger.warning("[%d/%d] FAIL %s (%s) status=%s dt=%.2fs", idx, len(tasks), label, dataname, status, dt)
            elif idx % 20 == 0 or idx == len(tasks) or outcome == "warmed":
                logger.info("[%d/%d] %s %s (%s) cache=%s dt=%.2fs", idx, len(tasks), outcome.upper(), label, dataname, xcache, dt)

    stats["elapsed_s"] = round(time.perf_counter() - t_cycle, 2)
    logger.info(
        "Prewarm cycle done: total=%d hit=%d warmed=%d failed=%d elapsed=%.2fs",
        stats["total"], stats["hit"], stats["warmed"], stats["failed"], stats["elapsed_s"],
    )
    return stats


def main():
    parser = argparse.ArgumentParser(description="Mandala LTA FE Cache Pre-warmer")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="Base URL of mandala_lta_fe API")
    parser.add_argument("--locations", default=DEFAULT_LOCATIONS_FILE, help="Path to prewarm_locations.json")
    parser.add_argument("--group", choices=["all", "major_cities", "jabodetabek"], default="all")
    parser.add_argument("--datasets", default="", help="Comma-separated dataset names (default: all in catalog)")
    parser.add_argument("--concurrency", type=int, default=int(os.getenv("PREWARM_CONCURRENCY", 2)), help="Max parallel requests (keep gentle: 1-2)")
    parser.add_argument("--delay", type=float, default=float(os.getenv("PREWARM_DELAY_SEC", 0.5)), help="Delay (seconds) after each cold fetch")
    parser.add_argument("--precision", type=int, default=MODEL_COORD_PRECISION, help="Coordinate rounding precision")
    parser.add_argument("--days-ahead", type=int, default=1, help="Days ahead from today UTC for endtime")
    parser.add_argument("--limit", type=int, default=None, help="Optional cap on number of tasks (useful for smoke tests)")
    parser.add_argument("--dry-run", action="store_true", help="Print deduplicated prewarm plan without sending requests")
    parser.add_argument("--interval", type=int, default=0, help="If >0, repeat prewarm loop every N seconds (e.g. 1500 for 25 min)")
    args = parser.parse_args()

    ds_list = [d.strip() for d in args.datasets.split(",") if d.strip()] if args.datasets else None

    while True:
        run_prewarm_cycle(
            base_url=args.base_url,
            catalog_path=args.locations,
            group=args.group,
            datasets=ds_list,
            concurrency=args.concurrency,
            delay=args.delay,
            precision=args.precision,
            days_ahead=args.days_ahead,
            limit=args.limit,
            dry_run=args.dry_run,
        )
        if args.dry_run or args.interval <= 0:
            break
        logger.info("Sleeping %ds before next prewarm cycle...", args.interval)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
