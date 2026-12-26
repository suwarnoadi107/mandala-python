"""
Spatial Nearby Stations & HF Radar Discovery Engine.

Provides Haversine point-distance and bounding-box outer-edge distance search across:
- Observation stations (`obs`): maws, vaws, svp, arvor_i, arvor_c
  - Default mode (`latest`): latest valid position per station with timestamp sanitization
    (2000-01-01 <= t <= now_utc + 12h) and optional `max_age_days` filter.
  - Optional historical mode (`starttime` + `endtime`): scans matching year partitions for
    stations/platforms that entered the radius during the requested time window.
- HF Radar grids (`grid`, station=`hf_radar`): bada, sega (and any future configured radar grids),
  reporting central lon/lat while detecting intersection whenever the grid's outer boundary is
  within the selected radius.
"""

import concurrent.futures
import datetime as dt
import math
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np
import pandas as pd

from core.s3_utils import (
    WORKER_OBS,
    _open_latest_partition_dataset,
    config_s3,
    get_s3_bucket,
    open_zarr_dataset,
)

# Minimum valid observation timestamp: 2000-01-01T00:00:00Z in nanoseconds
MIN_VALID_TIME_NS = 946_684_800_000_000_000
FUTURE_TOLERANCE_HOURS = 12
OBS_COLLECTIONS = ("maws", "vaws", "svp", "arvor_i", "arvor_c")

# Configured HF Radar grids (matching core/s3_utils.py and Rust config/datasets.toml)
HF_RADAR_GRIDS: Dict[str, Dict[str, float]] = {
    "bada": {
        "minlat": -6.0045,
        "maxlat": -5.7151,
        "minlon": 105.7273,
        "maxlon": 105.9982,
    },
    "sega": {
        "minlat": -8.7734,
        "maxlat": -8.4389,
        "minlon": 115.4486,
        "maxlon": 115.7938,
    },
}

NEARBY_CATALOG_CACHE_KEY = "nearby_catalog:v1"

_catalog_lock = threading.Lock()
_catalog_mem_value: Optional[Dict[str, Any]] = None
_catalog_mem_ts: float = 0.0


def clear_nearby_catalog_cache() -> None:
    """Clears the in-process nearby station catalog cache."""
    global _catalog_mem_value, _catalog_mem_ts
    with _catalog_lock:
        _catalog_mem_value = None
        _catalog_mem_ts = 0.0


def haversine_km(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """Great-circle Haversine distance in kilometers (R = 6371.0 km)."""
    r_km = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return r_km * c


def is_valid_geo_coord(lon: float, lat: float) -> bool:
    """Validates finite geographic coordinates inside [-180..180] x [-90..90] and excludes (0, 0)."""
    return (
        math.isfinite(lon)
        and math.isfinite(lat)
        and -180.0 <= lon <= 180.0
        and -90.0 <= lat <= 90.0
        and not (lon == 0.0 and lat == 0.0)
    )


def bbox_edge_distance_km(
    lon: float,
    lat: float,
    minlon: float,
    maxlon: float,
    minlat: float,
    maxlat: float,
) -> Tuple[float, bool]:
    """
    Returns `(distance_km, is_inside)` from point `(lon, lat)` to the outer boundary of
    axis-aligned bounding box `[minlon..maxlon] x [minlat..maxlat]`.
    """
    lo_x, hi_x = min(minlon, maxlon), max(minlon, maxlon)
    lo_y, hi_y = min(minlat, maxlat), max(minlat, maxlat)

    if lo_x <= lon <= hi_x and lo_y <= lat <= hi_y:
        return 0.0, True

    clamped_lon = min(max(lon, lo_x), hi_x)
    clamped_lat = min(max(lat, lo_y), hi_y)
    return haversine_km(lon, lat, clamped_lon, clamped_lat), False


def round3(val: float) -> float:
    r = round(float(val), 3)
    return 0.0 if r == 0.0 else r


def round4(val: float) -> float:
    r = round(float(val), 4)
    return 0.0 if r == 0.0 else r


def max_valid_time_ns(now_utc: Optional[dt.datetime] = None) -> int:
    now = now_utc or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    limit = now + dt.timedelta(hours=FUTURE_TOLERANCE_HOURS)
    return int(limit.timestamp() * 1_000_000_000)


def format_ns_utc_z(ns: Optional[int]) -> Optional[str]:
    if ns is None:
        return None
    try:
        ts = dt.datetime.fromtimestamp(ns / 1_000_000_000.0, tz=dt.timezone.utc)
        return ts.strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return None


def parse_timestamp_ns(raw: str) -> Optional[int]:
    if not raw or not str(raw).strip():
        return None
    try:
        ts = pd.to_datetime(str(raw).strip(), utc=True)
        if pd.isna(ts):
            return None
        return int(ts.value)
    except Exception:
        return None


def clean_opt_str(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, bytes):
        try:
            val = val.decode("utf-8", errors="ignore")
        except Exception:
            return None
    if isinstance(val, (float, np.floating)):
        if not math.isfinite(float(val)):
            return None
        if float(val).is_integer():
            s = str(int(val))
        else:
            s = str(val)
    else:
        s = str(val)
    s = s.strip().strip("\x00").strip()
    if not s or s.lower() in ("nan", "none", "<na>", "null"):
        return None
    return s


def title_case_radar_name(dataname: str) -> str:
    parts = [p.capitalize() for p in re.split(r"[_-]+", dataname.strip()) if p]
    return f"HF Radar {' '.join(parts)}"


def is_dynamic_obs(dataname: str) -> bool:
    return dataname.strip().lower() != "maws"


def _matches_station_filter(
    station_filters: Optional[Set[str]], station: str, dataname: str
) -> bool:
    if not station_filters:
        return True
    return station.lower() in station_filters or dataname.lower() in station_filters


def _sort_nearby_items(items: List[Dict[str, Any]]) -> None:
    items.sort(
        key=lambda x: (
            x["distance_km"],
            x["type"],
            x["station"],
            x["id"],
        )
    )


def _to_ns_array(raw_vals: np.ndarray) -> np.ndarray:
    """Converts a datetime64/object/numeric time array into int64 nanoseconds with INT64_MIN for NaT."""
    arr = np.asarray(raw_vals)
    if np.issubdtype(arr.dtype, np.datetime64):
        return arr.astype("datetime64[ns]").astype(np.int64)
    if np.issubdtype(arr.dtype, np.integer):
        return arr.astype(np.int64)
    ts = pd.to_datetime(arr, errors="coerce", utc=True)
    out = ts.asi8.astype(np.int64, copy=False)
    return out


def _detect_obs_columns(ds) -> Tuple[Optional[str], Optional[str]]:
    id_key = None
    for cand in ("bmkg_id", "station_name"):
        if cand in ds.variables or cand in ds.coords:
            id_key = cand
            break

    time_key = None
    for cand in ("dat", "cycle_time", "time"):
        if cand in ds.variables or cand in ds.coords:
            time_key = cand
            break

    return id_key, time_key


def _discover_obs_years(fs, dataname: str, max_valid_year: int) -> List[int]:
    prefix = f"{get_s3_bucket()}/datalake/obs/collections/{dataname}"
    years = []
    try:
        listing = fs.ls(prefix)
        for path_str in listing:
            folder = path_str.rstrip("/").split("/")[-1]
            if folder.startswith("year="):
                yr_str = folder.split("year=")[-1]
                if yr_str.isdigit():
                    yr_val = int(yr_str)
                    if 2000 <= yr_val <= max_valid_year:
                        years.append(yr_val)
    except Exception:
        pass
    years.sort(reverse=True)
    return years


def _read_optional_col_at_indices(ds, col_name: str, indices: List[int]) -> Dict[int, Optional[str]]:
    if not indices or (col_name not in ds.variables and col_name not in ds.coords):
        return {}
    try:
        da = ds[col_name]
        if da.ndim != 1:
            return {}
        dim = da.dims[0]
        size = int(da.sizes[dim])
        unique_indices = sorted({i for i in indices if 0 <= i < size})
        if not unique_indices:
            return {}
        subset = da.isel({dim: unique_indices}).values
        out: Dict[int, Optional[str]] = {}
        for pos, idx in enumerate(unique_indices):
            if pos < len(subset):
                out[idx] = clean_opt_str(subset[pos])
        return out
    except ValueError as ve:
        if "cannot reshape" in str(ve).lower():
            raise
        return {}
    except Exception:
        return {}


def _scan_obs_year_latest_once(
    dataname: str, year: int, max_valid_ns: int
) -> Dict[str, Dict[str, Any]]:
    root_path = f"s3://{get_s3_bucket()}/datalake/obs/collections/{dataname}/year={year}/"
    try:
        ds = open_zarr_dataset(root_path)
    except Exception:
        return {}

    id_key, time_key = _detect_obs_columns(ds)
    if not id_key or not time_key:
        return {}
    if ("lon" not in ds.variables and "lon" not in ds.coords) or (
        "lat" not in ds.variables and "lat" not in ds.coords
    ):
        return {}

    times_ns = _to_ns_array(ds[time_key].values)
    lons = np.asarray(ds["lon"].values, dtype=np.float64)
    lats = np.asarray(ds["lat"].values, dtype=np.float64)
    ids = np.asarray(ds[id_key].values)

    n = min(len(times_ns), len(lons), len(lats), len(ids))
    if n == 0:
        return {}
    times_ns = times_ns[:n]
    lons = lons[:n]
    lats = lats[:n]
    ids = ids[:n]

    valid_mask = (
        (times_ns >= MIN_VALID_TIME_NS)
        & (times_ns <= max_valid_ns)
        & np.isfinite(lons)
        & np.isfinite(lats)
        & (lons >= -180.0)
        & (lons <= 180.0)
        & (lats >= -90.0)
        & (lats <= 90.0)
        & ~((lons == 0.0) & (lats == 0.0))
    )
    valid_indices = np.flatnonzero(valid_mask)
    if len(valid_indices) == 0:
        return {}

    best_row: Dict[str, Tuple[int, int]] = {}
    for idx_np in valid_indices:
        idx = int(idx_np)
        st_id = clean_opt_str(ids[idx])
        if not st_id:
            continue
        t = int(times_ns[idx])
        prev = best_row.get(st_id)
        if prev is None or t > prev[0]:
            best_row[st_id] = (t, idx)

    if not best_row:
        return {}

    needed = [idx for _, idx in best_row.values()]
    station_ids = _read_optional_col_at_indices(ds, "station_id", needed)
    station_names = (
        _read_optional_col_at_indices(ds, "station_name", needed)
        if id_key != "station_name"
        else {}
    )

    dn = dataname.lower()
    dynamic = is_dynamic_obs(dn)
    out: Dict[str, Dict[str, Any]] = {}
    for st_id, (t, idx) in best_row.items():
        out[st_id] = {
            "dataname": dn,
            "bmkg_id": st_id,
            "station_id": station_ids.get(idx),
            "station_name": station_names.get(idx),
            "lon": float(lons[idx]),
            "lat": float(lats[idx]),
            "is_dynamic": dynamic,
            "latest_time_ns": t,
        }
    return out


def _scan_obs_collection_latest(
    dataname: str, max_valid_year: int, max_valid_ns: int
) -> List[Dict[str, Any]]:
    fs = config_s3()
    years = _discover_obs_years(fs, dataname, max_valid_year)
    if not years:
        return []

    def _run_year(yr: int) -> Dict[str, Dict[str, Any]]:
        for attempt in range(2):
            try:
                return _scan_obs_year_latest_once(dataname, yr, max_valid_ns)
            except ValueError as ve:
                if attempt == 0 and "cannot reshape" in str(ve).lower():
                    time.sleep(0.3)
                    continue
                return {}
            except Exception:
                return {}
        return {}

    merged: Dict[str, Dict[str, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, WORKER_OBS)) as ex:
        for yr_map in ex.map(_run_year, years):
            for st_id, entry in yr_map.items():
                existing = merged.get(st_id)
                if existing is None or entry["latest_time_ns"] > existing["latest_time_ns"]:
                    merged[st_id] = entry

    return list(merged.values())


def _fetch_grid_latest_time_ns(dataname: str, max_valid_ns: int) -> Optional[int]:
    now = dt.datetime.now(dt.timezone.utc)
    root_path = (
        f"s3://{get_s3_bucket()}/datalake/grid/collections/radar/{dataname}/"
        f"year={now.year}/month={now.month:02d}"
    )
    ds = None
    try:
        ds = open_zarr_dataset(root_path)
    except Exception:
        try:
            fs = config_s3()
            ds, _ = _open_latest_partition_dataset(fs, "grid", dataname, max_attempts=6)
        except Exception:
            ds = None

    if ds is None:
        return None

    time_key = "time" if ("time" in ds.variables or "time" in ds.coords) else (
        "TSTEP" if ("TSTEP" in ds.variables or "TSTEP" in ds.coords) else None
    )
    if not time_key:
        return None

    try:
        times_ns = _to_ns_array(ds[time_key].values)
        valid = times_ns[(times_ns >= MIN_VALID_TIME_NS) & (times_ns <= max_valid_ns)]
        if len(valid) > 0:
            return int(valid.max())
    except Exception:
        return None
    return None


def _build_grid_radar_catalog(max_valid_ns: int) -> List[Dict[str, Any]]:
    grid_items = sorted(HF_RADAR_GRIDS.items(), key=lambda kv: kv[0])

    def _build_one(item: Tuple[str, Dict[str, float]]) -> Dict[str, Any]:
        dn, bounds = item
        latest_ns = _fetch_grid_latest_time_ns(dn, max_valid_ns)
        return {
            "dataname": dn,
            "station_name": title_case_radar_name(dn),
            "center_lon": (bounds["minlon"] + bounds["maxlon"]) / 2.0,
            "center_lat": (bounds["minlat"] + bounds["maxlat"]) / 2.0,
            "bounds": dict(bounds),
            "latest_time_ns": latest_ns,
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, max(1, len(grid_items)))) as ex:
        return list(ex.map(_build_one, grid_items))


def build_station_catalog() -> Dict[str, Any]:
    """Builds a fresh spatial catalog snapshot of all obs stations and HF Radar grids."""
    now = dt.datetime.now(dt.timezone.utc)
    max_valid_ns = max_valid_time_ns(now)
    max_valid_year = (now + dt.timedelta(hours=FUTURE_TOLERANCE_HOURS)).year

    obs_stations: List[Dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(OBS_COLLECTIONS)) as ex:
        futures = [
            ex.submit(_scan_obs_collection_latest, dn, max_valid_year, max_valid_ns)
            for dn in OBS_COLLECTIONS
        ]
        for fut in futures:
            try:
                obs_stations.extend(fut.result())
            except Exception:
                pass

    obs_stations.sort(key=lambda e: (e["dataname"], e["bmkg_id"]))
    grid_radars = _build_grid_radar_catalog(max_valid_ns)

    return {
        "generated_at_ns": int(now.timestamp() * 1_000_000_000),
        "obs_stations": obs_stations,
        "grid_radars": grid_radars,
    }


def get_or_build_station_catalog(
    flask_cache=None, use_cache: bool = True, ttl: int = 600
) -> Tuple[Dict[str, Any], str]:
    """
    Retrieves the station catalog snapshot from in-process memory -> Redis -> S3 build,
    with singleflight locking to prevent stampedes.
    Returns `(catalog_dict, cache_status)` where `cache_status` is 'HIT', 'MISS', or 'BYPASS'.
    """
    global _catalog_mem_value, _catalog_mem_ts

    if not use_cache:
        return build_station_catalog(), "BYPASS"

    now_mono = time.monotonic()
    if _catalog_mem_value is not None and (now_mono - _catalog_mem_ts) < ttl:
        return _catalog_mem_value, "HIT"

    if flask_cache is not None:
        try:
            cached = flask_cache.get(NEARBY_CATALOG_CACHE_KEY)
            if isinstance(cached, dict) and "obs_stations" in cached:
                with _catalog_lock:
                    _catalog_mem_value = cached
                    _catalog_mem_ts = time.monotonic()
                return cached, "HIT"
        except Exception:
            pass

    with _catalog_lock:
        now_mono = time.monotonic()
        if _catalog_mem_value is not None and (now_mono - _catalog_mem_ts) < ttl:
            return _catalog_mem_value, "HIT"

        if flask_cache is not None:
            try:
                cached = flask_cache.get(NEARBY_CATALOG_CACHE_KEY)
                if isinstance(cached, dict) and "obs_stations" in cached:
                    _catalog_mem_value = cached
                    _catalog_mem_ts = time.monotonic()
                    return cached, "HIT"
            except Exception:
                pass

        catalog = build_station_catalog()
        _catalog_mem_value = catalog
        _catalog_mem_ts = time.monotonic()
        if flask_cache is not None:
            try:
                flask_cache.set(NEARBY_CATALOG_CACHE_KEY, catalog, timeout=ttl)
            except Exception:
                pass
        return catalog, "MISS"


def query_nearby_from_catalog(
    catalog: Dict[str, Any],
    lat: float,
    lon: float,
    radius_km: float = 10.0,
    include_obs: bool = True,
    include_grid: bool = True,
    station_filters: Optional[Set[str]] = None,
    max_age_days: Optional[float] = None,
    now_utc: Optional[dt.datetime] = None,
) -> Dict[str, Any]:
    """Pure in-memory radius query against a cached station catalog snapshot."""
    now = now_utc or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)

    cutoff_ns: Optional[int] = None
    if max_age_days is not None:
        cutoff_dt = now - dt.timedelta(seconds=round(max_age_days * 86400.0))
        cutoff_ns = int(cutoff_dt.timestamp() * 1_000_000_000)

    stations: List[Dict[str, Any]] = []

    if include_obs:
        for entry in catalog.get("obs_stations", []):
            dn = str(entry["dataname"]).lower()
            if not _matches_station_filter(station_filters, dn, dn):
                continue
            latest_ns = entry.get("latest_time_ns")
            if cutoff_ns is not None and (latest_ns is None or latest_ns < cutoff_ns):
                continue

            dist = haversine_km(lon, lat, float(entry["lon"]), float(entry["lat"]))
            if dist <= radius_km:
                bmkg_id = str(entry["bmkg_id"])
                stations.append(
                    {
                        "type": "obs",
                        "station": dn,
                        "dataname": dn,
                        "id": bmkg_id,
                        "bmkg_id": bmkg_id,
                        "station_id": entry.get("station_id"),
                        "station_name": entry.get("station_name"),
                        "lon": round4(entry["lon"]),
                        "lat": round4(entry["lat"]),
                        "distance_km": round3(dist),
                        "is_dynamic": bool(entry.get("is_dynamic", is_dynamic_obs(dn))),
                        "latest_time": format_ns_utc_z(latest_ns),
                    }
                )

    if include_grid:
        for radar in catalog.get("grid_radars", []):
            dn = str(radar["dataname"]).lower()
            if not _matches_station_filter(station_filters, "hf_radar", dn):
                continue
            latest_ns = radar.get("latest_time_ns")
            if cutoff_ns is not None and latest_ns is not None and latest_ns < cutoff_ns:
                continue

            bounds = radar["bounds"]
            edge_dist, is_inside = bbox_edge_distance_km(
                lon,
                lat,
                float(bounds["minlon"]),
                float(bounds["maxlon"]),
                float(bounds["minlat"]),
                float(bounds["maxlat"]),
            )
            if edge_dist <= radius_km:
                center_lon = float(radar["center_lon"])
                center_lat = float(radar["center_lat"])
                center_dist = haversine_km(lon, lat, center_lon, center_lat)
                stations.append(
                    {
                        "type": "grid",
                        "station": "hf_radar",
                        "dataname": dn,
                        "id": dn,
                        "station_id": None,
                        "station_name": radar.get("station_name") or title_case_radar_name(dn),
                        "lon": round4(center_lon),
                        "lat": round4(center_lat),
                        "distance_km": round3(edge_dist),
                        "center_distance_km": round3(center_dist),
                        "is_inside_grid": is_inside,
                        "is_dynamic": False,
                        "latest_time": format_ns_utc_z(latest_ns),
                        "bounds": {
                            "minlon": round4(bounds["minlon"]),
                            "maxlon": round4(bounds["maxlon"]),
                            "minlat": round4(bounds["minlat"]),
                            "maxlat": round4(bounds["maxlat"]),
                        },
                    }
                )

    _sort_nearby_items(stations)
    return {
        "query": {
            "lat": lat,
            "lon": lon,
            "radius_km": radius_km,
            "mode": "latest",
            "max_age_days": max_age_days,
            "starttime": None,
            "endtime": None,
        },
        "count": len(stations),
        "stations": stations,
    }


def _scan_obs_year_historical_once(
    dataname: str,
    year: int,
    lat: float,
    lon: float,
    radius_km: float,
    start_ns: int,
    end_ns: int,
    max_valid_ns: int,
) -> Dict[str, Dict[str, Any]]:
    root_path = f"s3://{get_s3_bucket()}/datalake/obs/collections/{dataname}/year={year}/"
    try:
        ds = open_zarr_dataset(root_path)
    except Exception:
        return {}

    id_key, time_key = _detect_obs_columns(ds)
    if not id_key or not time_key:
        return {}
    if ("lon" not in ds.variables and "lon" not in ds.coords) or (
        "lat" not in ds.variables and "lat" not in ds.coords
    ):
        return {}

    times_ns = _to_ns_array(ds[time_key].values)
    time_mask = (
        (times_ns >= MIN_VALID_TIME_NS)
        & (times_ns <= max_valid_ns)
        & (times_ns >= start_ns)
        & (times_ns <= end_ns)
    )
    time_indices = np.flatnonzero(time_mask)
    if len(time_indices) == 0:
        return {}

    min_i = int(time_indices[0])
    max_i = int(time_indices[-1]) + 1
    dim = ds[time_key].dims[0]

    lons = np.asarray(ds["lon"].isel({dim: slice(min_i, max_i)}).values, dtype=np.float64)
    lats = np.asarray(ds["lat"].isel({dim: slice(min_i, max_i)}).values, dtype=np.float64)
    ids = np.asarray(ds[id_key].isel({dim: slice(min_i, max_i)}).values)

    dlat = (radius_km / 110.5) + 0.05
    cos_lat = max(0.05, abs(math.cos(math.radians(lat))))
    dlon = (radius_km / (110.5 * cos_lat)) + 0.05

    matched: Dict[str, Tuple[Dict[str, Any], int]] = {}
    for abs_i_np in time_indices:
        abs_i = int(abs_i_np)
        rel = abs_i - min_i
        if rel >= len(lons) or rel >= len(lats) or rel >= len(ids):
            continue
        p_lon = float(lons[rel])
        p_lat = float(lats[rel])
        if not is_valid_geo_coord(p_lon, p_lat):
            continue
        if abs(p_lat - lat) > dlat:
            continue
        if dlon < 180.0 and abs(p_lon - lon) > dlon:
            continue
        dist = haversine_km(lon, lat, p_lon, p_lat)
        if dist > radius_km:
            continue
        st_id = clean_opt_str(ids[rel])
        if not st_id:
            continue
        t = int(times_ns[abs_i])
        prev = matched.get(st_id)
        if prev is None:
            matched[st_id] = (
                {
                    "closest_dist_km": dist,
                    "closest_lon": p_lon,
                    "closest_lat": p_lat,
                    "closest_time_ns": t,
                    "latest_matched_ns": t,
                    "observation_count": 1,
                    "station_id": None,
                    "station_name": None,
                },
                abs_i,
            )
        else:
            acc, best_idx = prev
            acc["observation_count"] += 1
            if t > acc["latest_matched_ns"]:
                acc["latest_matched_ns"] = t
            is_closer = dist < acc["closest_dist_km"] or (
                abs(dist - acc["closest_dist_km"]) < 1e-9 and t > acc["closest_time_ns"]
            )
            if is_closer:
                acc["closest_dist_km"] = dist
                acc["closest_lon"] = p_lon
                acc["closest_lat"] = p_lat
                acc["closest_time_ns"] = t
                matched[st_id] = (acc, abs_i)

    if not matched:
        return {}

    needed = [idx for _, idx in matched.values()]
    station_ids = _read_optional_col_at_indices(ds, "station_id", needed)
    station_names = (
        _read_optional_col_at_indices(ds, "station_name", needed)
        if id_key != "station_name"
        else {}
    )

    out: Dict[str, Dict[str, Any]] = {}
    for st_id, (acc, best_idx) in matched.items():
        acc["station_id"] = station_ids.get(best_idx)
        acc["station_name"] = station_names.get(best_idx)
        out[st_id] = acc
    return out


def _scan_obs_collection_historical(
    dataname: str,
    lat: float,
    lon: float,
    radius_km: float,
    start_year: int,
    end_year: int,
    start_ns: int,
    end_ns: int,
    max_valid_ns: int,
) -> List[Dict[str, Any]]:
    years = list(range(start_year, end_year + 1))

    def _run_year(yr: int) -> Dict[str, Dict[str, Any]]:
        for attempt in range(2):
            try:
                return _scan_obs_year_historical_once(
                    dataname, yr, lat, lon, radius_km, start_ns, end_ns, max_valid_ns
                )
            except ValueError as ve:
                if attempt == 0 and "cannot reshape" in str(ve).lower():
                    time.sleep(0.3)
                    continue
                return {}
            except Exception:
                return {}
        return {}

    merged: Dict[str, Dict[str, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, WORKER_OBS)) as ex:
        for yr_map in ex.map(_run_year, years):
            for st_id, acc in yr_map.items():
                existing = merged.get(st_id)
                if existing is None:
                    merged[st_id] = acc
                else:
                    existing["observation_count"] += acc["observation_count"]
                    if acc["latest_matched_ns"] > existing["latest_matched_ns"]:
                        existing["latest_matched_ns"] = acc["latest_matched_ns"]
                    is_closer = acc["closest_dist_km"] < existing["closest_dist_km"] or (
                        abs(acc["closest_dist_km"] - existing["closest_dist_km"]) < 1e-9
                        and acc["closest_time_ns"] > existing["closest_time_ns"]
                    )
                    if is_closer:
                        existing["closest_dist_km"] = acc["closest_dist_km"]
                        existing["closest_lon"] = acc["closest_lon"]
                        existing["closest_lat"] = acc["closest_lat"]
                        existing["closest_time_ns"] = acc["closest_time_ns"]
                        if acc.get("station_id") is not None:
                            existing["station_id"] = acc["station_id"]
                        if acc.get("station_name") is not None:
                            existing["station_name"] = acc["station_name"]

    dn = dataname.lower()
    dynamic = is_dynamic_obs(dn)
    items: List[Dict[str, Any]] = []
    for st_id, acc in merged.items():
        items.append(
            {
                "type": "obs",
                "station": dn,
                "dataname": dn,
                "id": st_id,
                "bmkg_id": st_id,
                "station_id": acc.get("station_id"),
                "station_name": acc.get("station_name"),
                "lon": round4(acc["closest_lon"]),
                "lat": round4(acc["closest_lat"]),
                "distance_km": round3(acc["closest_dist_km"]),
                "is_dynamic": dynamic,
                "latest_time": format_ns_utc_z(acc["latest_matched_ns"]),
                "matched_time": format_ns_utc_z(acc["closest_time_ns"]),
                "observation_count": int(acc["observation_count"]),
            }
        )
    return items


def query_nearby_historical(
    lat: float,
    lon: float,
    radius_km: float,
    starttime: str,
    endtime: str,
    start_ns: int,
    end_ns: int,
    include_obs: bool = True,
    include_grid: bool = True,
    station_filters: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """Historical/trajectory radius search for moving & static platforms within [starttime, endtime]."""
    start_year = dt.datetime.fromtimestamp(start_ns / 1_000_000_000.0, tz=dt.timezone.utc).year
    end_year = dt.datetime.fromtimestamp(end_ns / 1_000_000_000.0, tz=dt.timezone.utc).year
    max_valid_ns = max_valid_time_ns()

    stations: List[Dict[str, Any]] = []

    if include_obs:
        target_obs = [
            dn for dn in OBS_COLLECTIONS if _matches_station_filter(station_filters, dn, dn)
        ]
        if target_obs:
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(target_obs)) as ex:
                futures = [
                    ex.submit(
                        _scan_obs_collection_historical,
                        dn,
                        lat,
                        lon,
                        radius_km,
                        start_year,
                        end_year,
                        start_ns,
                        end_ns,
                        max_valid_ns,
                    )
                    for dn in target_obs
                ]
                for fut in futures:
                    try:
                        stations.extend(fut.result())
                    except Exception:
                        pass

    if include_grid:
        radars = _build_grid_radar_catalog(max_valid_ns)
        for radar in radars:
            dn = str(radar["dataname"]).lower()
            if not _matches_station_filter(station_filters, "hf_radar", dn):
                continue
            bounds = radar["bounds"]
            edge_dist, is_inside = bbox_edge_distance_km(
                lon,
                lat,
                float(bounds["minlon"]),
                float(bounds["maxlon"]),
                float(bounds["minlat"]),
                float(bounds["maxlat"]),
            )
            if edge_dist <= radius_km:
                center_lon = float(radar["center_lon"])
                center_lat = float(radar["center_lat"])
                center_dist = haversine_km(lon, lat, center_lon, center_lat)
                stations.append(
                    {
                        "type": "grid",
                        "station": "hf_radar",
                        "dataname": dn,
                        "id": dn,
                        "station_id": None,
                        "station_name": radar.get("station_name") or title_case_radar_name(dn),
                        "lon": round4(center_lon),
                        "lat": round4(center_lat),
                        "distance_km": round3(edge_dist),
                        "center_distance_km": round3(center_dist),
                        "is_inside_grid": is_inside,
                        "is_dynamic": False,
                        "latest_time": format_ns_utc_z(radar.get("latest_time_ns")),
                        "bounds": {
                            "minlon": round4(bounds["minlon"]),
                            "maxlon": round4(bounds["maxlon"]),
                            "minlat": round4(bounds["minlat"]),
                            "maxlat": round4(bounds["maxlat"]),
                        },
                    }
                )

    _sort_nearby_items(stations)
    return {
        "query": {
            "lat": lat,
            "lon": lon,
            "radius_km": radius_km,
            "mode": "historical",
            "max_age_days": None,
            "starttime": starttime,
            "endtime": endtime,
        },
        "count": len(stations),
        "stations": stations,
    }
