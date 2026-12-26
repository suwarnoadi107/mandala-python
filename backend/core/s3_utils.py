import s3fs
import os
import asyncio
import hashlib
import shutil
import numpy as np
import pandas as pd
import datetime as dt
import xarray as xr
import rioxarray
import concurrent.futures

import time
import threading

from functools import lru_cache
from shapely.geometry import Point, LineString, Polygon

try:
    import zarr.storage as _zarr_storage
    _HAS_ZARR3_WRAPPER = hasattr(_zarr_storage, "WrapperStore") and hasattr(_zarr_storage, "FsspecStore")
except Exception:
    _zarr_storage = None
    _HAS_ZARR3_WRAPPER = False

from core.helpers import parse_coords

def get_s3_bucket() -> str:
    """Returns configured S3 bucket name from S3_BUCKET env var (defaults to 'mandala-demo')."""
    return os.getenv("S3_BUCKET", "mandala-demo").strip() or "mandala-demo"

WORKER_MODEL = int(os.getenv("S3_WORKER_MODEL", "4"))
WORKER_OBS = int(os.getenv("S3_WORKER_OBS", "4"))
ZARR_CACHE_TTL = int(os.getenv("ZARR_METADATA_CACHE_TTL", "600"))
ZARR_CACHE_MAXSIZE = int(os.getenv("ZARR_METADATA_CACHE_MAXSIZE", "128"))

ZARR_CHUNK_CACHE_ENABLED = str(os.getenv("ZARR_CHUNK_CACHE_ENABLED", "true")).strip().lower() not in ("false", "0", "no")
ZARR_CHUNK_CACHE_DIR = os.getenv("ZARR_CHUNK_CACHE_DIR", "/var/cache/mandala_zarr_chunks")
ZARR_CHUNK_CACHE_MAX_MB = int(os.getenv("ZARR_CHUNK_CACHE_MAX_MB", "10240"))
ZARR_CHUNK_CACHE_TTL = int(os.getenv("ZARR_CHUNK_CACHE_TTL", "10800"))
ZARR_CHUNK_LOCK_WAIT_SEC = float(os.getenv("ZARR_CHUNK_LOCK_WAIT_SEC", "35.0"))
ZARR_CHUNK_LOCK_STALE_SEC = float(os.getenv("ZARR_CHUNK_LOCK_STALE_SEC", "90.0"))

_chunk_cache_lock = threading.Lock()
_chunk_cache_stats = {"hits": 0, "misses": 0, "coalesced": 0, "evictions": 0}


def _evict_chunk_cache_if_needed(cache_dir: str, max_bytes: int):
    """Evicts oldest-accessed files in cache_dir until total size <= max_bytes."""
    if max_bytes <= 0 or not os.path.isdir(cache_dir):
        return
    try:
        entries = []
        total_size = 0
        with os.scandir(cache_dir) as it:
            for entry in it:
                if entry.name.startswith(".tmp.") or entry.name.endswith(".lock") or ".tmp." in entry.name or not entry.is_file():
                    continue
                try:
                    st = entry.stat()
                    total_size += st.st_size
                    entries.append((st.st_mtime, st.st_size, entry.path))
                except FileNotFoundError:
                    continue
        if total_size <= max_bytes:
            return
        entries.sort(key=lambda x: x[0])
        target_bytes = int(max_bytes * 0.85)
        evicted = 0
        for _, fsize, fpath in entries:
            if total_size <= target_bytes:
                break
            try:
                os.remove(fpath)
                total_size -= fsize
                evicted += 1
            except FileNotFoundError:
                pass
        if evicted:
            with _chunk_cache_lock:
                _chunk_cache_stats["evictions"] += evicted
    except Exception:
        pass


def get_chunk_cache_stats() -> dict:
    """Returns shared disk Zarr chunk cache statistics across workers."""
    files = 0
    total_bytes = 0
    if os.path.isdir(ZARR_CHUNK_CACHE_DIR):
        try:
            with os.scandir(ZARR_CHUNK_CACHE_DIR) as it:
                for entry in it:
                    if entry.name.startswith(".tmp.") or entry.name.endswith(".lock") or ".tmp." in entry.name or not entry.is_file():
                        continue
                    try:
                        total_bytes += entry.stat().st_size
                        files += 1
                    except FileNotFoundError:
                        continue
        except Exception:
            pass
    with _chunk_cache_lock:
        hits = _chunk_cache_stats["hits"]
        misses = _chunk_cache_stats["misses"]
        coalesced = _chunk_cache_stats["coalesced"]
        evictions = _chunk_cache_stats["evictions"]
    return {
        "enabled": ZARR_CHUNK_CACHE_ENABLED and _HAS_ZARR3_WRAPPER,
        "cache_dir": ZARR_CHUNK_CACHE_DIR,
        "files": files,
        "size_mb": round(total_bytes / (1024 * 1024), 2),
        "max_mb": ZARR_CHUNK_CACHE_MAX_MB,
        "ttl": ZARR_CHUNK_CACHE_TTL,
        "worker_hits": hits,
        "worker_misses": misses,
        "worker_coalesced": coalesced,
        "worker_evictions": evictions,
    }


def clear_chunk_cache() -> int:
    """Clears all cached Zarr chunk files and stale locks from ZARR_CHUNK_CACHE_DIR."""
    removed = 0
    if os.path.isdir(ZARR_CHUNK_CACHE_DIR):
        try:
            with os.scandir(ZARR_CHUNK_CACHE_DIR) as it:
                for entry in it:
                    if entry.is_file():
                        try:
                            os.remove(entry.path)
                            removed += 1
                        except FileNotFoundError:
                            pass
        except Exception:
            pass
    with _chunk_cache_lock:
        _chunk_cache_stats["hits"] = 0
        _chunk_cache_stats["misses"] = 0
        _chunk_cache_stats["coalesced"] = 0
        _chunk_cache_stats["evictions"] = 0
    return removed


if _HAS_ZARR3_WRAPPER:
    class DiskChunkCacheStore(_zarr_storage.WrapperStore):
        """
        Cross-worker Zarr v3 WrapperStore caching S3 chunks on shared local disk
        with TTL expiration, bounded LRU eviction, and per-chunk singleflight locking.
        """

        def __init__(
            self,
            store,
            root_prefix: str = "",
            cache_dir: str = ZARR_CHUNK_CACHE_DIR,
            max_bytes: int = ZARR_CHUNK_CACHE_MAX_MB * 1024 * 1024,
            ttl: int = ZARR_CHUNK_CACHE_TTL,
        ):
            super().__init__(store)
            self._root_prefix = root_prefix.rstrip("/")
            self._cache_dir = cache_dir
            self._max_bytes = max_bytes
            self._ttl = ttl
            os.makedirs(self._cache_dir, exist_ok=True)

        def _with_store(self, store):
            return type(self)(
                store=store,
                root_prefix=self._root_prefix,
                cache_dir=self._cache_dir,
                max_bytes=self._max_bytes,
                ttl=self._ttl,
            )

        def _cache_path(self, key: str) -> str:
            full_key = f"{self._root_prefix}/{key}"
            digest = hashlib.sha256(full_key.encode("utf-8")).hexdigest()
            return os.path.join(self._cache_dir, digest)

        def _try_acquire_lock(self, lock_path: str) -> bool:
            for attempt in range(2):
                try:
                    fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                    try:
                        os.write(fd, f"{os.getpid()}:{threading.get_ident()}".encode("ascii"))
                    finally:
                        os.close(fd)
                    return True
                except FileExistsError:
                    if attempt == 0:
                        try:
                            st = os.stat(lock_path)
                            if (time.time() - st.st_mtime) > ZARR_CHUNK_LOCK_STALE_SEC:
                                os.remove(lock_path)
                                continue
                        except FileNotFoundError:
                            continue
                    return False
                except OSError:
                    return False
            return False

        def _release_lock(self, lock_path: str):
            try:
                os.remove(lock_path)
            except FileNotFoundError:
                pass
            except OSError:
                pass

        @staticmethod
        def _is_metadata_key(key: str) -> bool:
            base = key.rsplit("/", 1)[-1]
            return base in (".zmetadata", ".zarray", ".zgroup", ".zattrs", "zarr.json")

        def _read_cached(self, path: str, key: str = ""):
            try:
                st = os.stat(path)
                now = time.time()
                is_meta = self._is_metadata_key(key)
                effective_ttl = min(self._ttl, ZARR_CACHE_TTL) if (is_meta and self._ttl > 0 and ZARR_CACHE_TTL > 0) else self._ttl
                if effective_ttl > 0 and (now - st.st_mtime) > effective_ttl:
                    try:
                        os.remove(path)
                    except FileNotFoundError:
                        pass
                    return None
                with open(path, "rb") as f:
                    data = f.read()
                if not is_meta and (now - st.st_mtime) > 30:
                    try:
                        os.utime(path, (now, now))
                    except OSError:
                        pass
                return data
            except FileNotFoundError:
                return None
            except OSError:
                return None

        def _write_cached(self, path: str, data: bytes):
            if self._max_bytes > 0 and len(data) > self._max_bytes // 2:
                return
            tmp_path = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
            try:
                with open(tmp_path, "wb") as f:
                    f.write(data)
                os.replace(tmp_path, path)
                _evict_chunk_cache_if_needed(self._cache_dir, self._max_bytes)
            except OSError:
                try:
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)
                except OSError:
                    pass

        async def get(self, key: str, prototype, byte_range=None):
            if byte_range is not None:
                return await self._store.get(key, prototype, byte_range)

            cpath = self._cache_path(key)
            cached = await asyncio.to_thread(self._read_cached, cpath, key)
            if cached is not None:
                with _chunk_cache_lock:
                    _chunk_cache_stats["hits"] += 1
                return prototype.buffer.from_bytes(cached)

            lock_path = f"{cpath}.lock"
            acquired = await asyncio.to_thread(self._try_acquire_lock, lock_path)

            if not acquired:
                # Another thread/worker is already downloading this chunk from S3 — wait for it
                deadline = time.monotonic() + ZARR_CHUNK_LOCK_WAIT_SEC
                while time.monotonic() < deadline:
                    await asyncio.sleep(0.1)
                    cached = await asyncio.to_thread(self._read_cached, cpath, key)
                    if cached is not None:
                        with _chunk_cache_lock:
                            _chunk_cache_stats["hits"] += 1
                            _chunk_cache_stats["coalesced"] += 1
                        return prototype.buffer.from_bytes(cached)
                    if not os.path.exists(lock_path):
                        break
                acquired = await asyncio.to_thread(self._try_acquire_lock, lock_path)

            try:
                # Double-check after acquiring lock in case previous leader just wrote it
                cached = await asyncio.to_thread(self._read_cached, cpath, key)
                if cached is not None:
                    with _chunk_cache_lock:
                        _chunk_cache_stats["hits"] += 1
                        _chunk_cache_stats["coalesced"] += 1
                    return prototype.buffer.from_bytes(cached)

                with _chunk_cache_lock:
                    _chunk_cache_stats["misses"] += 1

                buf = await self._store.get(key, prototype, byte_range=None)
                if buf is not None:
                    raw_bytes = buf.to_bytes()
                    await asyncio.to_thread(self._write_cached, cpath, raw_bytes)
                return buf
            finally:
                if acquired:
                    await asyncio.to_thread(self._release_lock, lock_path)

        async def get_partial_values(self, prototype, key_ranges):
            return await asyncio.gather(
                *(self.get(k, prototype, br) for k, br in key_ranges)
            )
else:
    DiskChunkCacheStore = None

class SimpleTTLCache:
    def __init__(self, ttl, maxsize=128):
        self.ttl = ttl
        self.maxsize = maxsize
        self.cache = {}
        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0

    def __call__(self, func):
        def wrapper(*args, **kwargs):
            now = time.time()
            cache_key = (args, tuple(sorted(kwargs.items())))
            with self._lock:
                if cache_key in self.cache:
                    value, timestamp = self.cache[cache_key]
                    if now - timestamp < self.ttl:
                        self._hits += 1
                        return value
                self._misses += 1

            value = func(*args, **kwargs)

            with self._lock:
                self.cache[cache_key] = (value, time.time())
                if len(self.cache) > self.maxsize:
                    oldest_key = min(self.cache, key=lambda k: self.cache[k][1])
                    del self.cache[oldest_key]

            return value

        def cache_clear():
            with self._lock:
                self.cache.clear()
                self._hits = 0
                self._misses = 0

        def cache_info():
            with self._lock:
                return {
                    "hits": self._hits,
                    "misses": self._misses,
                    "currsize": len(self.cache),
                    "maxsize": self.maxsize,
                    "ttl": self.ttl,
                }

        wrapper.cache_clear = cache_clear
        wrapper.cache_info = cache_info
        return wrapper

def _list_sorted_partitions(fs, path, prefix):
    try:
        entries = fs.ls(path)
    except Exception:
        return []
    matched = []
    for entry in entries:
        name = entry.rstrip("/").split("/")[-1]
        if name.startswith(prefix):
            val_str = name[len(prefix):]
            try:
                sort_key = int(val_str)
            except ValueError:
                sort_key = val_str
            matched.append((sort_key, entry if entry.startswith("s3://") else f"s3://{entry}"))
    matched.sort(key=lambda x: x[0], reverse=True)
    return [p for _, p in matched]


def _open_latest_partition_dataset(fs, datatype, dataname, max_attempts=10):
    bucket = get_s3_bucket()
    if datatype == 'model':
        base_path = f's3://{bucket}/datalake/{datatype}/collections/{dataname}'
    elif datatype == 'grid':
        base_path = f's3://{bucket}/datalake/{datatype}/collections/radar/{dataname}'
    else:
        return None, None

    attempts = 0
    for year_path in _list_sorted_partitions(fs, base_path, "year="):
        for month_path in _list_sorted_partitions(fs, year_path, "month="):
            if datatype == 'grid':
                attempts += 1
                try:
                    return open_zarr_dataset(month_path), month_path
                except Exception as e:
                    print(f"Fallback failed for {month_path}: {e}")
                if attempts >= max_attempts:
                    return None, None
            elif datatype == 'model':
                for day_path in _list_sorted_partitions(fs, month_path, "day="):
                    attempts += 1
                    try:
                        return open_zarr_dataset(day_path), day_path
                    except Exception as e:
                        print(f"Fallback failed for {day_path}: {e}")
                    if attempts >= max_attempts:
                        return None, None
    return None, None
    
@lru_cache(maxsize=1)
def config_s3():
    verify_ssl = str(os.getenv("S3_VERIFY_SSL", "false")).strip().lower() in ("true", "1", "yes")
    fs = s3fs.S3FileSystem(
        key=os.getenv("S3_KEY_API", ""),
        secret=os.getenv("S3_SECRET_API", ""),
        client_kwargs={
            "region_name": os.getenv("S3_REGION", "us-east-1"),
            'endpoint_url': os.getenv("S3_ENDPOINT", "http://127.0.0.1:9000"),
            'verify': verify_ssl
        },
        config_kwargs={
            'connect_timeout': 300,
            'read_timeout': 300,
            'max_pool_connections': int(os.getenv("S3_MAX_POOL_CONNECTIONS", "64"))
        },
        use_listings_cache=False, 
        default_fill_cache=False,
        default_cache_type="none",
        skip_instance_cache=True, anon=False
    )
    return fs


@lru_cache(maxsize=1)
def config_s3_async():
    """Dedicated asynchronous S3FileSystem for Zarr v3 FsspecStore (avoids cross-loop socket conflicts)."""
    verify_ssl = str(os.getenv("S3_VERIFY_SSL", "false")).strip().lower() in ("true", "1", "yes")
    return s3fs.S3FileSystem(
        key=os.getenv("S3_KEY_API", ""),
        secret=os.getenv("S3_SECRET_API", ""),
        client_kwargs={
            "region_name": os.getenv("S3_REGION", "us-east-1"),
            'endpoint_url': os.getenv("S3_ENDPOINT", "http://127.0.0.1:9000"),
            'verify': verify_ssl
        },
        config_kwargs={
            'connect_timeout': 300,
            'read_timeout': 300,
            'max_pool_connections': int(os.getenv("S3_MAX_POOL_CONNECTIONS", "64"))
        },
        asynchronous=True,
        use_listings_cache=False,
        default_fill_cache=False,
        default_cache_type="none",
        skip_instance_cache=True,
        anon=False,
    )


def _is_mutable_zarr_partition(root_path: str) -> bool:
    """
    Returns True for live-appending Zarr partitions (current-year obs or current-month grid)
    where caching .zmetadata/chunks causes shape mismatch ('cannot reshape array') during appends.
    """
    path_lower = (root_path or "").lower()
    now_utc = dt.datetime.utcnow()
    if "/obs/" in path_lower and f"year={now_utc.year}" in path_lower:
        return True
    if "/grid/" in path_lower and f"year={now_utc.year}/month={now_utc.month:02d}" in path_lower:
        return True
    return False


def _open_zarr_dataset_uncached(root_path):
    fs = config_s3()
    store = s3fs.S3Map(root=root_path, s3=fs, check=False)
    return xr.open_dataset(
        store,
        engine="zarr",
        consolidated=True,
        chunks={}
    )


@SimpleTTLCache(ttl=ZARR_CACHE_TTL, maxsize=ZARR_CACHE_MAXSIZE)
def _open_zarr_dataset_cached(root_path):
    if ZARR_CHUNK_CACHE_ENABLED and _HAS_ZARR3_WRAPPER and DiskChunkCacheStore is not None:
        fs_async = config_s3_async()
        clean_path = root_path.replace("s3://", "").rstrip("/")
        base_store = _zarr_storage.FsspecStore(fs=fs_async, read_only=True, path=clean_path)
        store = DiskChunkCacheStore(store=base_store, root_prefix=clean_path)
    else:
        fs = config_s3()
        store = s3fs.S3Map(root=root_path, s3=fs, check=False)
    return xr.open_dataset(
        store,
        engine="zarr",
        consolidated=True,
        chunks={} 
    )


def open_zarr_dataset(root_path):
    if _is_mutable_zarr_partition(root_path):
        return _open_zarr_dataset_uncached(root_path)
    return _open_zarr_dataset_cached(root_path).copy(deep=False)


open_zarr_dataset.cache_clear = _open_zarr_dataset_cached.cache_clear
open_zarr_dataset.cache_info = _open_zarr_dataset_cached.cache_info
   

def get_metadata(datatype=None, dataname=None, bmkgid=None):
    
    fs = config_s3()
    
    time_now = dt.datetime.now()
    date = dt.datetime.date(time_now)

    year = date.year
    month = date.month
    day = date.day
    hour = time_now.hour

    if datatype in ['model', 'grid']:
        bucket = get_s3_bucket()
        if datatype == 'model':
            root_path = f's3://{bucket}/datalake/{datatype}/collections/{dataname}/year={year}/month={month:02d}/day={day:02d}'
        elif datatype == 'grid':
            root_path = f's3://{bucket}/datalake/{datatype}/collections/radar/{dataname}/year={year}/month={month:02d}'

   
        try:
            ds = open_zarr_dataset(root_path)
        except Exception as e:
            print(f"Error opening dataset for {time_now} ({root_path}): {e}. Mencari partisi terbaru di S3...")
            ds, fallback_path = _open_latest_partition_dataset(fs, datatype, dataname)
            if ds is None:
                return None
            root_path = fallback_path

        if 'TSTEP' in ds.dims or 'TSTEP' in ds.coords:  
            ds = ds.rename({"TSTEP": "time"})
        
        if 'inacawo_wrf_2d' in root_path:
            lat_values = np.linspace(-15, 15, num=ds.sizes['ROW'])
            lon_values = np.linspace(90, 145, num=ds.sizes['COL'])

            ds = ds.assign_coords({ "ROW": lat_values,"COL": lon_values })
            if 'LAY' in ds.coords:
                ds = ds.rename({"LAY": "level"})
            starttime = pd.to_datetime("2024-01-18T12:00:00")

        elif 'inacawo_ocean_2d' in root_path:
            lat_values = np.linspace(-15, 15, num=ds.sizes['ROW'])
            lon_values = np.linspace(90, 145, num=ds.sizes['COL'])

            ds = ds.assign_coords({ "ROW": lat_values,"COL": lon_values })
            if 'LAY' in ds.coords:
                ds = ds.rename({"LAY": "level"})
            starttime = pd.to_datetime("2024-01-18T12:00:00")

        elif 'inacawo_wrf_3d' in root_path:
            lat_values = np.linspace(-15, 15, num=ds.sizes['ROW'])
            lon_values = np.linspace(90, 145, num=ds.sizes['COL'])
            lay_levels = np.array([100000.,  95000.,  90000.,  85000.,  80000.,  75000.,  70000.,  65000.,
                            60000.,  55000.,  50000.,  45000.,  40000.,  35000.,  30000.,  25000.,
                            20000.,  15000.,  10000.,   5000.])

            ds = ds.assign_coords({ "ROW": lat_values,"COL": lon_values , "LAY": lay_levels})
            starttime = pd.to_datetime("2024-01-18T12:00:00")

        elif 'inacawo_ocean_3d' in root_path:
            lat_values = np.linspace(-15, 15, num=ds.sizes['ROW'])
            lon_values = np.linspace(90, 145, num=ds.sizes['COL'])
            lay_levels = np.array([0., -5., -10., -15., -20., -30., -40., -50., -75.,
                            -100., -125., -150., -200., -250., -300., -400., -500., -600.,
                            -800., -1000., -1200., -1500., -2000.])

            ds = ds.assign_coords({ "ROW": lat_values,"COL": lon_values , "LAY": lay_levels})
            starttime = pd.to_datetime("2024-01-18T12:00:00")

        elif 'inawaves' in root_path:
            lat_values = np.linspace(-15, 15, num=ds.sizes['lat'])
            lon_values = np.linspace(90, 145, num=ds.sizes['lon'])

            ds = ds.assign_coords({ "lat": lat_values,"lon": lon_values })
            starttime = pd.to_datetime("2024-10-17T12:00:00")

        elif 'inaflows' in root_path:
            lat_values = np.linspace(-16, 20, num=ds.sizes['lat'])
            lon_values = np.linspace(80, 154.959961, num=ds.sizes['lon'])
            lay_levels = np.array([  0,  10,  25,  50, 100, 250])

            ds = ds.assign_coords({ "lat": lat_values,"lon": lon_values , "depth": lay_levels})
            starttime = pd.to_datetime("2024-10-18T12:00:00")
            ds = ds.rename({ "depth": "level"})
        
        elif 'bada' in root_path:
            lat_values = np.linspace(-6.0045, -5.7151, num=ds.sizes['lat'])
            lon_values = np.linspace(105.7273, 105.9982, num=ds.sizes['lon']) 

            ds = ds.assign_coords({ "lat": lat_values,"lon": lon_values })
            starttime = pd.to_datetime("1971-12-31T20:51:24")

        elif 'sega' in root_path:
            lat_values = np.linspace(-8.7734, -8.4389, num=ds.sizes['lat'])
            lon_values = np.linspace(115.4486, 115.7938, num=ds.sizes['lon'])

            ds = ds.assign_coords({ "lat": lat_values,"lon": lon_values })
            starttime = pd.to_datetime("1973-11-07T11:11:24")
            ds = ds.isel(lat=slice(None, None, -1))  # Membalikkan dimensi ROW jika diperlukan

        if 'ROW' in ds.dims or 'ROW' in ds.coords:
            ds = ds.rename({"ROW": "lat"})
        if 'COL' in ds.dims or 'COL' in ds.coords:
            ds = ds.rename({"COL": "lon"})

        if 'LAY' in ds.dims or 'LAY' in ds.coords:
            ds = ds.rename({"LAY": "level"})
        elif 'depth' in ds.dims or 'depth' in ds.coords:
            ds = ds.rename({"depth": "level"})

        if 'level' in ds.coords:
            levels = ds.level.values.tolist()
        else:
            levels = None
        
        vars = list(ds.data_vars)
        minlon = ds['lon'].min().item() if 'lon' in ds.coords else None
        maxlon = ds['lon'].max().item() if 'lon' in ds.coords else None
        minlat = ds['lat'].min().item() if 'lat' in ds.coords else None
        maxlat = ds['lat'].max().item() if 'lat' in ds.coords else None
        
        return {
            "dataname": dataname,
            "starttime": starttime,
            "variables": vars,
            "minlon": minlon,
            "maxlon": maxlon,
            "minlat": minlat,
            "maxlat": maxlat,
            "levels": levels if 'level' in ds.coords else None,
        }
        
    elif datatype == 'obs':
        bucket = get_s3_bucket()
        root_path = f's3://{bucket}/datalake/{datatype}/collections/{dataname}/year={year}/'
        
        if 'svp' in root_path:
            starttime = pd.to_datetime("2022-02-22T08:00:00")
        elif 'vaws' in root_path:
            starttime = pd.to_datetime("2000-01-01T01:00:00")
        elif 'maws' in root_path:
            starttime = pd.to_datetime("2022-04-25T09:40:00")
        elif 'arvor_i' in root_path:
            starttime = pd.to_datetime("2022-02-25T08:29:21")
        elif 'arvor_c' in root_path:
            starttime = pd.to_datetime("2022-02-24T00:00:00")
            
        startyear = starttime.year
        nowyear = time_now.year

        # Discover existing year partitions from S3 to avoid querying non-existent years
        available_years = []
        try:
            prefix = f'{bucket}/datalake/{datatype}/collections/{dataname}'
            listing = fs.ls(prefix)
            for path_str in listing:
                folder_name = path_str.rstrip('/').split('/')[-1]
                if folder_name.startswith('year='):
                    yr_str = folder_name.split('year=')[-1]
                    if yr_str.isdigit():
                        available_years.append(int(yr_str))
            available_years = sorted(available_years)
        except Exception:
            pass

        if not available_years:
            available_years = list(range(startyear, nowyear + 1))

        def process_obs_meta_year(yr):
            try:
                loop_root_path = f's3://{bucket}/datalake/{datatype}/collections/{dataname}/year={yr}/'
                ds_yr = open_zarr_dataset(loop_root_path)
            except Exception as e:
                return None

            has_dat = 'dat' in getattr(ds_yr, 'variables', {}) or 'dat' in getattr(ds_yr, 'coords', {})
            has_cyc = 'cycle_time' in getattr(ds_yr, 'variables', {}) or 'cycle_time' in getattr(ds_yr, 'coords', {})
            
            if has_dat:
                ds_yr = ds_yr.rename({'dat': 'time'})
                if 'dat' in ds_yr.dims and 'time' not in ds_yr.dims:
                    ds_yr = ds_yr.swap_dims({'dat': 'time'})
                elif 'cycle_time' in ds_yr.dims and 'time' not in ds_yr.dims:
                    ds_yr = ds_yr.swap_dims({'cycle_time': 'time'})
            elif has_cyc:
                ds_yr = ds_yr.rename({'cycle_time': 'time'})
                if 'cycle_time' in ds_yr.dims and 'time' not in ds_yr.dims:
                    ds_yr = ds_yr.swap_dims({'cycle_time': 'time'})
            else:
                if 'dat' in ds_yr.dims and 'time' not in ds_yr.dims:
                    ds_yr = ds_yr.rename({'dat': 'time'})
                elif 'cycle_time' in ds_yr.dims and 'time' not in ds_yr.dims:
                    ds_yr = ds_yr.rename({'cycle_time': 'time'})
            
            valid_k = 'ID'
            if 'bmkg_id' in ds_yr.dims or 'bmkg_id' in getattr(ds_yr, 'variables', {}) or 'bmkg_id' in getattr(ds_yr, 'coords', {}) or 'bmkg_id' in ds_yr:
                ds_yr = ds_yr.rename({'bmkg_id': valid_k})
            else:
                ds_yr = ds_yr.rename({'station_name': valid_k})

            return ds_yr

        with concurrent.futures.ThreadPoolExecutor(max_workers=WORKER_OBS) as executor:
            results = executor.map(process_obs_meta_year, available_years)
            ds_list = [r for r in results if r is not None]
        
        if not ds_list:
            raise ValueError(f"No valid datasets found for {dataname}")
            
        valid_key = 'ID'
        # Extract variables from the most recent dataset
        last_ds = ds_list[-1]
        vars = [v for v in last_ds.data_vars if v not in ['time', 'ID', 'bmkg_id', 'station_name']]
        dn = (dataname or "").lower()
        if dn in ['maws', 'vaws', 'svp', 'arvor_i', 'arvor_c']:
            if 'status_data' not in vars:
                vars.append('status_data')
        bmkgid_list = []
        if valid_key:
            unique_sets = []
            for ds in ds_list:
                try:
                    if valid_key in ds.variables or valid_key in ds.coords or valid_key in ds.dims:
                        vals_str = ds[valid_key].values.astype(str)
                        unique_sets.append(np.unique(vals_str))
                except Exception as e:
                    print(f"Error reading values for {valid_key}: {e}")
                    
            if unique_sets:
                unique_vals = np.unique(np.concatenate(unique_sets))
                
                # filter out nans and 'nan' strings
                clean_vals = [
                    x for x in unique_vals 
                    if x is not None and str(x).strip().lower() not in ('nan', 'none', '<na>', '')
                ]
                
                bmkgid_list = [str(x) for x in clean_vals]
                
        # Get maximum time across all datasets
        max_times = []; min_times = []
        for ds in ds_list:
            if bmkgid:               
                mask = (ds[valid_key] == bmkgid).compute()
                if not mask.any():
                    continue
                
                if 'time' in ds.variables or 'time' in ds.coords:
                    filtered_time = ds['time'].where(mask, drop=True)
                    if len(filtered_time.values) > 0:
                        max_times.append(filtered_time.values.max())
                        min_times.append(filtered_time.values.min())
            else:
                if 'time' in ds.coords or 'time' in ds.variables:
                    time_vals = ds['time'].values
                    if len(time_vals) > 0:
                        max_times.append(time_vals.max())
                        min_times.append(time_vals.min())
                
        if max_times:
            time_update = pd.to_datetime(max(max_times))
        else:
            time_update = None
        
        if min_times:
            starttime = pd.to_datetime(min(min_times))
        
        if bmkgid is not None:
            if bmkgid in bmkgid_list:
                bmkgid_list = [bmkgid]
            else:
                raise ValueError(f"The BMKG ID: '{bmkgid}' is not found")

        return {
            "dataname": dataname,
            "starttime": starttime,
            "time_update": time_update,
            "bmkgid_list": bmkgid_list,
            "variables": vars
        }

def _apply_time_step_filter(ds, time_step):
    """
    Filters Xarray dataset along time dimension based on hourly step multiples (e.g. 3, 6, 12).
    """
    if time_step is None or ds is None:
        return ds

    if "time" not in ds.coords and "time" not in ds.dims:
        return ds

    try:
        step_val = int(str(time_step).lower().replace("h", "").strip())
        if step_val > 0 and ds.time.size > 0:
            dt_series = pd.to_datetime(ds.time.values)
            if hasattr(dt_series, "hour"):
                hours = dt_series.hour
            else:
                hours = np.array([t.hour for t in dt_series])
            mask = (hours % step_val == 0)
            if np.any(mask):
                ds = ds.isel(time=mask)
            ds.attrs['time_step'] = f"{step_val}-hourly"
            ds.attrs['time_step_filter'] = f"Filtered by hour multiple of {step_val} (kelipatan {step_val} jam)"
    except Exception as e:
        print(f"Error applying time_step filter '{time_step}': {e}")
    return ds


def get_data(datatype=None, dataname=None, 
             time=None, starttime=None, endtime=None, time_step=None, step_time=None,
             lat=None, lon=None, 
             minlat=None, maxlat=None, minlon=None, maxlon=None,
             var=None, level=None,
             bmkgid = None, mode=None):
    """
    Ekstrak dataset xarray dari S3 (Model, Grid, Observasi) berdasarkan kriteria spasial, waktu, dan mode ekstraksi.

    Parameters:
    -----------
    datatype : str
        Kategori data: 'model', 'grid', atau 'obs'.
    dataname : str
        Nama koleksi data (misal: 'inacawo_wrf_2d', 'inacawo_wrf_3d', 'inawaves', 'bada', 'sega', 'vaws', 'maws', 'svp', dll).
    time : str atau list
        Waktu spesifik (ISO string atau list waktu terpisah koma).
    starttime, endtime : str
        Batas rentang waktu awal dan akhir.
    lat, lon : float, list, atau str
        Koordinat spasial. Bisa berupa float tunggal, list float, atau string terpisah koma (misal: "-5.0,5.0").
    minlat, maxlat, minlon, maxlon : float
        Batas spasial Bounding Box.
    var : str
        Variabel yang ingin diekstrak (terpisah koma, misal: "TEMP_AIR,AIR_PRES_2M").
    level : str
        Level / kedalaman yang diekstrak (terpisah koma, misal: "100000,85000").
    bmkgid : str
        ID Stasiun BMKG (khusus datatype 'obs').
    mode : str, optional
        Mode ekstraksi data:
        - 'static' / None: Titik tunggal, rata-rata segmen garis, rata-rata poligon area, atau bounding box.
        - 'masking': Masking wilayah poligon (>=3 poin lon/lat) tanpa menghitung rata-rata (mempertahankan grid lat/lon).
        - 'trajectory': Cross-section sepanjang lintasan garis (polyline) berdimensi ('distance', 'time', 'level'). Waktu independen.
        - 'tracktime': Pelacakan objek bergerak 1-ke-1 berdimensi ('trajectory', 'level') di mana len(time) == len(lon) == len(lat).

    Returns:
    --------
    xr.Dataset
        Dataset xarray hasil filtering dan interpolasi.
    """
    
    fs = config_s3()
    
    lon = parse_coords(lon) if lon else None
    lat = parse_coords(lat) if lat else None
    
    if time is not None:
        if "," in str(time):
            time_list = [pd.to_datetime(t.strip()) for t in str(time).split(",")]
            start_date = min(time_list).date()
            end_date = max(time_list).date()
            date_range = pd.date_range(start=start_date, end=end_date, freq='D')
            if len(date_range) == 0: date_range = pd.DatetimeIndex([start_date])
            month_range = pd.date_range(start=start_date.replace(day=1), end=end_date.replace(day=1), freq='MS')
            year_range = list(set([t.year for t in time_list]))
            time = time_list
        else:
            time = pd.to_datetime(time)
            date = time.date()
            date_range = pd.date_range(start=date, end=date, freq='D')
            month_range = pd.date_range(start=date.replace(day=1), end=date.replace(day=1), freq='MS')
            year_range = [date.year]

    if starttime is not None and endtime is not None:
        starttime = pd.to_datetime(starttime)
        endtime = pd.to_datetime(endtime)
        start_date = starttime.date()
        end_date = endtime.date()
        date_range = pd.date_range(start=start_date, end=end_date, freq='D')
        if len(date_range) == 0: date_range = pd.DatetimeIndex([start_date])
        month_range = pd.date_range(start=start_date.replace(day=1), end=end_date.replace(day=1), freq='MS')
        year_range = list(set([d.year for d in date_range]))
    

    if datatype in ['model', 'grid']:
        ds_list = [] 

        if datatype == 'model':
            my_time_range = date_range
        elif datatype == 'grid':
            my_time_range = month_range
        
        def process_model_slice(slice_time):
                year = slice_time.year
                month = slice_time.month
                day = slice_time.day
                if time is not None and not isinstance(time, list):
                    hour = time.hour

                bucket = get_s3_bucket()
                if datatype == 'model':
                    root_path = f's3://{bucket}/datalake/{datatype}/collections/{dataname}/year={year}/month={month:02d}/day={day:02d}'
                elif datatype == 'grid':
                    root_path = f's3://{bucket}/datalake/{datatype}/collections/radar/{dataname}/year={year}/month={month:02d}'
            
                try:
                    ds = open_zarr_dataset(root_path)
                except Exception as e:
                    print(f"Error opening dataset for {slice_time}: {e}")
                    return None

                if 'TSTEP' in ds.dims or 'TSTEP' in ds.coords:
                    ds = ds.rename({"TSTEP": "time"})
            
                if 'inacawo_wrf_2d' in root_path:
                    lat_values = np.linspace(-15, 15, num=ds.sizes['ROW'])
                    lon_values = np.linspace(90, 145, num=ds.sizes['COL'])

                    ds = ds.assign_coords({ "ROW": lat_values,"COL": lon_values })

                elif 'inacawo_ocean_2d' in root_path:
                    lat_values = np.linspace(-15, 15, num=ds.sizes['ROW'])
                    lon_values = np.linspace(90, 145, num=ds.sizes['COL'])

                    ds = ds.assign_coords({ "ROW": lat_values,"COL": lon_values })

                elif 'inacawo_wrf_3d' in root_path:
                    lat_values = np.linspace(-15, 15, num=ds.sizes['ROW'])
                    lon_values = np.linspace(90, 145, num=ds.sizes['COL'])
                    lay_levels = np.array([100000.,  95000.,  90000.,  85000.,  80000.,  75000.,  70000.,  65000.,
                                    60000.,  55000.,  50000.,  45000.,  40000.,  35000.,  30000.,  25000.,
                                    20000.,  15000.,  10000.,   5000.])

                    ds = ds.assign_coords({ "ROW": lat_values,"COL": lon_values , "LAY": lay_levels})

                elif 'inacawo_ocean_3d' in root_path:
                    lat_values = np.linspace(-15, 15, num=ds.sizes['ROW'])
                    lon_values = np.linspace(90, 145, num=ds.sizes['COL'])
                    lay_levels = np.array([0., -5., -10., -15., -20., -30., -40., -50., -75.,
                                    -100., -125., -150., -200., -250., -300., -400., -500., -600.,
                                    -800., -1000., -1200., -1500., -2000.])

                    ds = ds.assign_coords({ "ROW": lat_values,"COL": lon_values , "LAY": lay_levels})

                elif 'inawaves' in root_path:
                    lat_values = np.linspace(-15, 15, num=ds.sizes['lat'])
                    lon_values = np.linspace(90, 145, num=ds.sizes['lon'])

                    ds = ds.assign_coords({ "lat": lat_values,"lon": lon_values })
            
                elif 'inaflows' in root_path:
                    lat_values = np.linspace(-16, 20, num=ds.sizes['lat'])
                    lon_values = np.linspace(80, 154.959961, num=ds.sizes['lon'])
                    lay_levels = np.array([  0,  10,  25,  50, 100, 250])

                    ds = ds.assign_coords({ "lat": lat_values,"lon": lon_values , "depth": lay_levels})
                    ds = ds.rename({ "depth": "level"})
            
                elif 'bada' in root_path:
                    lat_values = np.linspace(-6.0045, -5.7151, num=ds.sizes['lat'])
                    lon_values = np.linspace(105.7273, 105.9982, num=ds.sizes['lon'])

                    ds = ds.assign_coords({ "lat": lat_values,"lon": lon_values })
            
                elif 'sega' in root_path:
                    lat_values = np.linspace(-8.7734, -8.4389, num=ds.sizes['lat'])
                    lon_values = np.linspace(115.4486, 115.7938, num=ds.sizes['lon'])

                    ds = ds.assign_coords({ "lat": lat_values,"lon": lon_values })
                    ds = ds.isel(lat=slice(None, None, -1))  # Membalikkan dimensi ROW jika diperlukan

                if 'ROW' in ds.dims or 'ROW' in ds.coords:
                    ds = ds.rename({"ROW": "lat"})
                if 'COL' in ds.dims or 'COL' in ds.coords:
                    ds = ds.rename({"COL": "lon"})


                # FILTER VARIABLES
                if var:
                    var_list = [v.strip() for v in var.split(",") if v.strip() in ds.data_vars]
                    if not var_list:
                        raise ValueError("No valid variables found")
                    ds = ds[var_list]

                if 'LAY' in ds.dims or 'LAY' in ds.coords:
                    ds = ds.rename({"LAY": "level"})
                elif 'depth' in ds.dims or 'depth' in ds.coords:
                    ds = ds.rename({"depth": "level"})
            
                if level is not None:
                    level_list = [float(l.strip()) for l in level.split(",") if l.strip()]
                    if "level" in ds.coords:
                        ds = ds.sel(level=level_list, method="nearest")
                    else:
                        raise ValueError("level coordinate not found in dataset")

                # Detect dimension names
                lat_name = "lat" if "lat" in ds.dims or "lat" in ds.coords else "latitude"
                lon_name = "lon" if "lon" in ds.dims or "lon" in ds.coords else "longitude"
                
                # Filter out non-spatial variables (like TFLAG, RUNTIME) that cause rioxarray to crash
                spatial_vars = [v for v in ds.data_vars if lat_name in ds[v].dims and lon_name in ds[v].dims]
                if spatial_vars:
                    ds = ds[spatial_vars]
                
                ideal_order = ['time', 'level', 'lat', 'lon']
                existing_dims = list(ds.dims) 
                new_order = [dim for dim in ideal_order if dim in existing_dims]

                remaining_dims = [dim for dim in existing_dims if dim not in ideal_order]
                final_order = new_order + remaining_dims

                ds = ds.transpose(*final_order)

                # Conditional sortby: skip costly Dask re-indexing when coords are already sorted ascending
                if "lat" in ds.dims and "lat" in ds.indexes and not ds.indexes["lat"].is_monotonic_increasing:
                    ds = ds.sortby("lat", ascending=True)
                if "lon" in ds.dims and "lon" in ds.indexes and not ds.indexes["lon"].is_monotonic_increasing:
                    ds = ds.sortby("lon", ascending=True)
    
                if mode in ["trajectory", "tracktime"]:
                    if isinstance(lat, list) and isinstance(lon, list):
                        minx, maxx = min(lon), max(lon)
                        miny, maxy = min(lat), max(lat)
                        try:
                            minx_p, maxx_p = minx - 0.1, maxx + 0.1
                            miny_p, maxy_p = miny - 0.1, maxy + 0.1
                            lat_slice = slice(miny_p, maxy_p) if float(ds[lat_name][0]) < float(ds[lat_name][-1]) else slice(maxy_p, miny_p)
                            ds = ds.sel({lon_name: slice(minx_p, maxx_p), lat_name: lat_slice})
                        except Exception:
                            pass
                else:
                    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
                        ds = ds.sel({lat_name: lat, lon_name: lon}, method="nearest")
                    elif isinstance(lat, (int, float)):
                        ds = ds.sel({lat_name: lat}, method="nearest")
                    elif isinstance(lon, (int, float)):
                        ds = ds.sel({lon_name: lon}, method="nearest")
                                        
                    if isinstance(lat, list) and isinstance(lon, list):
                        if len(lat) != len(lon):
                            raise ValueError(f"Latitude and Longitude lists must have the same length. Got {len(lat)} lats and {len(lon)} lons.")
                        
                        if len(lat) == 2 and len(lon) == 2:
                            line = LineString(zip(lon, lat))
                            centroid_x = line.centroid.x
                            centroid_y = line.centroid.y
                        
                            # Determine num_samples value
                            res_lon = float(ds.lon.diff("lon").median())
                            res_lat = float(ds.lat.diff("lat").median())
                            avg_res = (abs(res_lon) + abs(res_lat)) / 2
                        
                            line_length = line.length; factor_res = 4
                            num_samples = int(np.ceil(line_length / avg_res) * factor_res)
                            num_samples = max(num_samples, 2)
                        
                            points = [line.interpolate(d) for d in np.linspace(0, line_length, num_samples)]
                        
                            x = xr.DataArray([p.x for p in points], dims="samples")
                            y = xr.DataArray([p.y for p in points], dims="samples")
                            combined = ds.interp(lon=x, lat=y, method="linear")
                        
                            result = combined.mean(dim="samples", skipna=True)
                            mode_str = "Line"
                        
                        if len(lat) > 2 and len(lon) > 2:
                            poly = Polygon(zip(lon, lat))
                            centroid_x = poly.centroid.x
                            centroid_y = poly.centroid.y
                        
                            minx, miny, maxx, maxy = poly.bounds
                            try:
                                lat_slice = slice(miny, maxy) if float(ds[lat_name][0]) < float(ds[lat_name][-1]) else slice(maxy, miny)
                                ds_sub = ds.sel({lon_name: slice(minx, maxx), lat_name: lat_slice})
                            except Exception:
                                ds_sub = ds
                        
                            ds_sub = ds_sub.rio.write_crs("EPSG:4326")
                            ds_sub = ds_sub.rio.set_spatial_dims(x_dim=lon_name, y_dim=lat_name)
                            
                            if mode == "masking":
                                try:
                                    clipped = ds_sub.rio.clip([poly], ds_sub.rio.crs, drop=True)
                                    ds = clipped.copy()
                                    mode_str = "Polygon Masking"
                                except Exception:
                                    ds = ds_sub.copy()
                                    mode_str = "Polygon Masking Fallback"

                                ds.attrs['title'] = "Masked Sub-data"
                                ds.attrs['extraction_mode'] = mode_str
                                ds.attrs['description'] = "Spatially masked polygon region from original NetCDF"
                            else:
                                try:
                                    clipped = ds_sub.rio.clip([poly], ds_sub.rio.crs, drop=True)
                        
                                    weights = np.cos(np.deg2rad(clipped.lat))
                                    weights_grid = (xr.ones_like(clipped) * weights).where(~np.isnan(clipped))
                                
                                    weighted_sum = (clipped * weights_grid).sum(dim=['lat', 'lon'], skipna=True)
                                    total_weight = weights_grid.sum(dim=['lat', 'lon'], skipna=True)
                                
                                    result = weighted_sum / total_weight
                                    mode_str = "Polygon"
                                except Exception:
                                    result = ds.sel({lon_name: centroid_x, lat_name: centroid_y}, method="nearest")
                                    mode_str = "Polygon Centroid Fallback"
                                              
                        if mode != "masking":
                            ds = result.copy()
                            ds = ds.assign_coords(lon=centroid_x, lat=centroid_y)
                            ds.attrs['title'] = "Extracted Sub-data"
                            ds.attrs['extraction_mode'] = mode_str
                            ds.attrs['lonlat'] = "Centroid value"
                            ds.attrs['description'] = f"Spatially averaged {mode_str} from original NetCDF"
        
                if minlat is not None or maxlat is not None:
                    min_y = min(minlat, maxlat) if minlat is not None and maxlat is not None else minlat
                    max_y = max(minlat, maxlat) if minlat is not None and maxlat is not None else maxlat
                    ds = ds.sel({lat_name: slice(min_y, max_y)})
                
                if minlon is not None or maxlon is not None:
                    min_x = min(minlon, maxlon) if minlon is not None and maxlon is not None else minlon
                    max_x = max(minlon, maxlon) if minlon is not None and maxlon is not None else maxlon
                    ds = ds.sel({lon_name: slice(min_x, max_x)})

                # Early per-slice time filtering before concat to avoid carrying unneeded time steps
                if starttime is not None and endtime is not None and mode != "tracktime" and "time" in ds.coords:
                    try:
                        t_vals = ds["time"].values
                        valid_mask = ~pd.isnull(t_vals)
                        if valid_mask.any():
                            t_dt = pd.to_datetime(t_vals[valid_mask])
                            in_range = (t_dt >= starttime) & (t_dt <= endtime)
                            valid_indices = np.flatnonzero(valid_mask)[in_range]
                            if len(valid_indices) > 0:
                                ds = ds.isel(time=valid_indices)
                    except Exception:
                        pass
                        
                return ds
        
        with concurrent.futures.ThreadPoolExecutor(max_workers=WORKER_MODEL) as executor:

        
            results = executor.map(process_model_slice, my_time_range)

        
            ds_list = [r for r in results if r is not None]
            
        if not ds_list:
            raise ValueError("No data found for the requested time range.")
             
        ds = xr.concat(ds_list, dim="time", coords="minimal", compat="override") if len(ds_list) > 1 else ds_list[0]
        
       # Bersihkan dimensi time dari NaT dan duplikasi agar ds.sel tidak KeyError
        if "time" in ds.coords:
            valid_time = ~pd.isnull(ds.time.values)
            ds = ds.isel(time=valid_time)
            
            _, index = np.unique(ds['time'], return_index=True)
            ds = ds.isel(time=index)
        if mode == "trajectory":
            lat_name = "lat" if "lat" in ds.dims or "lat" in ds.coords else "latitude"
            lon_name = "lon" if "lon" in ds.dims or "lon" in ds.coords else "longitude"
            
            if isinstance(lat, list) and isinstance(lon, list) and len(lat) >= 2 and len(lon) >= 2:
                if len(lat) != len(lon):
                    raise ValueError(f"Latitude and Longitude lists must have the same length. Got {len(lat)} lats and {len(lon)} lons.")

                # 1. Perhitungan resolusi spasial
                if lon_name in ds.dims or lon_name in ds.coords:
                    res_lon = float(abs(ds[lon_name].diff(lon_name).median())) if ds[lon_name].size > 1 else 0.05
                else:
                    res_lon = 0.05

                if lat_name in ds.dims or lat_name in ds.coords:
                    res_lat = float(abs(ds[lat_name].diff(lat_name).median())) if ds[lat_name].size > 1 else 0.05
                else:
                    res_lat = 0.05

                res_spatial = (res_lon + res_lat) / 2.0
                if res_spatial <= 0 or np.isnan(res_spatial):
                    res_spatial = 0.05

                line = LineString(zip(lon, lat))
                line_len_deg = line.length

                if line_len_deg == 0:
                    num_samples = 1
                else:
                    num_samples = int(np.round(line_len_deg / res_spatial)) + 1
                    num_samples = max(num_samples, 2)

                d_deg = np.linspace(0, line_len_deg, num_samples)
                points = [line.interpolate(d) for d in d_deg]
                lons = [p.x for p in points]
                lats = [p.y for p in points]

                # Perhitungan distance akumulatif (dalam km)
                def haversine_distance(p_lon1, p_lat1, p_lon2, p_lat2):
                    R = 6371.0  # Earth's mean radius in km
                    phi1, phi2 = np.radians(p_lat1), np.radians(p_lat2)
                    dphi = np.radians(p_lat2 - p_lat1)
                    dlambda = np.radians(p_lon2 - p_lon1)
                    a = np.sin(dphi / 2.0)**2 + np.cos(phi1) * np.cos(phi2) * np.sin(dlambda / 2.0)**2
                    c = 2 * np.arctan2(np.sqrt(a), np.sqrt(1.0 - a))
                    return R * c

                distances = [0.0]
                cum_dist = 0.0
                for i in range(1, len(points)):
                    d_km = haversine_distance(lons[i-1], lats[i-1], lons[i], lats[i])
                    cum_dist += float(d_km)
                    distances.append(cum_dist)

                # 2. Ekstrak data sepanjang line dengan indeks distance
                da_lon = xr.DataArray(lons, dims="distance", coords={"distance": distances})
                da_lat = xr.DataArray(lats, dims="distance", coords={"distance": distances})

                interp_kwargs = {lon_name: da_lon, lat_name: da_lat}
                ds = ds.interp(**interp_kwargs, method="linear")

                ds.distance.attrs["units"] = "km"
                ds.distance.attrs["long_name"] = "Distance along trajectory line"
                ds.attrs['extraction_mode'] = "Trajectory Line"
                ds.attrs['spatial_resolution_deg'] = res_spatial

                # Menjaga urutan dimensi: time, level, distance
                ideal_order = ['time', 'level', 'distance']
                existing_dims = list(ds.dims)
                new_order = [dim for dim in ideal_order if dim in existing_dims]
                remaining_dims = [dim for dim in existing_dims if dim not in ideal_order]
                ds = ds.transpose(*(new_order + remaining_dims))

                if starttime is not None and endtime is not None:
                    ds = ds.sel(time=slice(starttime, endtime))
                elif time is not None:
                    if isinstance(time, list):
                        available_times = [t for t in time if t in ds.time]
                        if available_times:
                            ds = ds.sel(time=available_times)
                    else:
                        ds = ds.sel(time=pd.to_datetime(time), method="nearest")

        elif mode == "tracktime":
            lat_name = "lat" if "lat" in ds.dims or "lat" in ds.coords else "latitude"
            lon_name = "lon" if "lon" in ds.dims or "lon" in ds.coords else "longitude"

            if isinstance(lat, list) and isinstance(lon, list) and isinstance(time, list):
                if not (len(lat) == len(lon) == len(time)):
                    raise ValueError("For tracktime mode, lat, lon, and time lists must be provided and have the exact same number of elements.")

                time_dt = [pd.to_datetime(t) for t in time]
                t = xr.DataArray(time_dt, dims="trajectory")
                x = xr.DataArray(lon, dims="trajectory")
                y = xr.DataArray(lat, dims="trajectory")

                interp_kwargs = {"time": t, lon_name: x, lat_name: y}
                ds = ds.interp(**interp_kwargs, method="linear")
                ds.attrs['extraction_mode'] = "TrackTime"
            else:
                raise ValueError("For tracktime mode, lat, lon, and time lists must be provided and have the exact same number of elements.")
        else:
            if time is not None:
                if isinstance(time, list):
                    ds = ds.sel(time=time[0], method="nearest")
                else:
                    ds = ds.sel(time=pd.to_datetime(time), method="nearest")
            
            if starttime is not None and endtime is not None:
                ds = ds.sel(time=slice(starttime, endtime))

 
    elif datatype == 'obs':
        def _filter_obs_by_mask(ds_obj, mask_da):
            mask_vals = np.asarray(mask_da.compute().values if hasattr(mask_da, "compute") else mask_da.values, dtype=bool)
            idx = np.flatnonzero(mask_vals)
            dim_name = mask_da.dims[0] if getattr(mask_da, "dims", None) else "time"
            return ds_obj.isel({dim_name: idx})

        def _process_obs_year_once(year):
                bucket = get_s3_bucket()
                root_path = f's3://{bucket}/datalake/{datatype}/collections/{dataname}/year={year}/'
            
                try:
                    ds_ = open_zarr_dataset(root_path)
                except Exception as e:
                    print(f"Error opening dataset for {year}: {e}")
                    return None

                has_dat = 'dat' in getattr(ds_, 'variables', {}) or 'dat' in getattr(ds_, 'coords', {})
                has_cyc = 'cycle_time' in getattr(ds_, 'variables', {}) or 'cycle_time' in getattr(ds_, 'coords', {})

                if has_dat:
                    ds_ = ds_.rename({'dat': 'time'})
                    if 'dat' in ds_.dims and 'time' not in ds_.dims:
                        ds_ = ds_.swap_dims({'dat': 'time'})
                    elif 'cycle_time' in ds_.dims and 'time' not in ds_.dims:
                        ds_ = ds_.swap_dims({'cycle_time': 'time'})
                elif has_cyc:
                    ds_ = ds_.rename({'cycle_time': 'time'})
                    if 'cycle_time' in ds_.dims and 'time' not in ds_.dims:
                        ds_ = ds_.swap_dims({'cycle_time': 'time'})
                else:
                    if 'dat' in ds_.dims and 'time' not in ds_.dims:
                        ds_ = ds_.rename({'dat': 'time'})
                    elif 'cycle_time' in ds_.dims and 'time' not in ds_.dims:
                        ds_ = ds_.rename({'cycle_time': 'time'})

                # Early time-range & station filtering via fast index slicing (avoids float64 upcast of 200+ int vars)
                if starttime is not None and endtime is not None and 'time' in ds_.variables:
                    start_dt = pd.to_datetime(starttime)
                    end_dt = pd.to_datetime(endtime)
                    time_mask = ((ds_['time'] >= start_dt) & (ds_['time'] <= end_dt)).compute()
                    if not bool(time_mask.any()):
                        return None
                    ds_ = _filter_obs_by_mask(ds_, time_mask)

                if bmkgid is not None:
                    valid_key = next((k for k in ['bmkg_id', 'station_name'] if k in ds_.data_vars), None)
                    if valid_key:
                        st_mask = (ds_[valid_key] == bmkgid).compute()
                        if not bool(st_mask.any()):
                            return None
                        ds_ = _filter_obs_by_mask(ds_, st_mask)

                dn = (dataname or "").lower()
                if dn in ['maws', 'vaws']:
                    if dn == 'vaws':
                        qc_vars = [
                            "temperature_QC", "relative_humidity_alti_QC", 
                            "pressure_QC", "sea_temperature_QC", "rws_QC", "sog10_QC"
                        ]
                    elif dn == 'maws':
                        qc_vars = [
                            "avg_relative_humidity_QC", "battery_level_QC", "dew_point_temperature_QC", 
                            "maximum_temperature_QC", "minimum_temperature_QC", "ph_sea_QC", "pressure_QC", 
                            "rr10_QC", "rr_QC", "sea_surface_salinity_QC",  "sea_temperature_QC", 
                            "ssr_sea_QC", "ssr_sea_max_QC", "sunshine_total_QC", "temperature_QC", 
                            "tt_logger_QC", "water_sea_level_QC", "wind_direction_QC", "wind_force_QC", 
                            "wind_max_1h_QC", "wind_max_1h_direction_QC", "wl_radar_QC"
                        ]

                    qc_vars = [v for v in qc_vars if v in ds_.variables]
                    if qc_vars:
                        da_qc = ds_[qc_vars].to_array(dim="qc_var")
                        is_all_1 = (da_qc == 1).all(dim="qc_var")
                        is_all_9 = (da_qc == 9).all(dim="qc_var")
                        has_bad_values = (~da_qc.isin([1, 9])).any(dim="qc_var")

                        conditions = [has_bad_values, is_all_1, is_all_9]
                        choices = ["bad data", "good data", "no data"]

                        status_array = np.select(conditions, choices, default="missing data")
                        ds_["status_data"] = (["time"], status_array)
                    else:
                        ds_["status_data"] = (["time"], np.full(ds_.sizes.get("time", 0), "no data"))
                
                elif dn == 'svp':
                    if "spd" in ds_:
                        ds_["status_data"] = (["time"], np.where(ds_["spd"] > 0, "good speed", "bad speed"))
                    else:
                        ds_["status_data"] = (["time"], np.full(ds_.sizes.get("time", 0), "no speed"))
                
                elif dn in ['arvor_i', 'arvor_c']:
                    if 'lon_QC' in ds_ and 'lat_QC' in ds_:
                        is_good_position = (ds_['lon_QC'] == 1) & (ds_['lat_QC'] == 1)
                        ds_["status_data"] = (["time"], np.where(is_good_position, "good position", "bad position"))
                    else:
                        ds_["status_data"] = (["time"], np.full(ds_.sizes.get("time", 0), "unknown position"))
            
                if var:
                    var_sep = [v.strip() for v in var.split(",") if v.strip() in ds_.data_vars]
                    keep_vars = list(set(var_sep + ['bmkg_id', 'lon', 'lat', 'dat', 'time', 'cycle_time', 'status_data']).intersection(ds_.variables))
                    ds_ = ds_[keep_vars]
                                
                kolom_koordinat = [v for v in ['lon', 'lat'] if v in ds_.variables or v in ds_.coords]
                if kolom_koordinat:
                    coord_mask = None
                    for ck in kolom_koordinat:
                        c_valid = ~xr.ufuncs.isnan(ds_[ck]) if hasattr(xr, "ufuncs") else ~np.isnan(ds_[ck])
                        coord_mask = c_valid if coord_mask is None else (coord_mask & c_valid)
                    coord_mask = coord_mask.compute()
                    if not bool(coord_mask.any()):
                        return None
                    ds_ = _filter_obs_by_mask(ds_, coord_mask)

                if 'bmkg_id' in ds_:
                    bmkg_vals = ds_['bmkg_id'].compute()
                    mask_not_empty = (bmkg_vals.astype(str) != '') & (bmkg_vals.astype(str) != 'nan')
                    if not bool(mask_not_empty.any()):
                        return None
                    ds_ = _filter_obs_by_mask(ds_, mask_not_empty)
            
                if bmkgid is not None:
                    valid_key = next((k for k in ['bmkg_id', 'station_name'] if k in ds_.data_vars), None)
                    if valid_key:
                        mask = (ds_[valid_key] == bmkgid).compute()
                        if not bool(mask.any()):
                            return None
                        ds_ = _filter_obs_by_mask(ds_, mask)
            
                if hasattr(ds_, 'compute'):
                    ds_ = ds_.compute()

                return ds_

        def process_obs_year(year):
            import time as _time_mod
            for attempt in range(2):
                try:
                    return _process_obs_year_once(year)
                except ValueError as ve:
                    if attempt == 0 and "cannot reshape" in str(ve).lower():
                        print(f"Detected concurrent Zarr append reshape mismatch on obs/{dataname}/year={year}, retrying fresh read: {ve}")
                        _time_mod.sleep(0.3)
                        continue
                    raise

        with concurrent.futures.ThreadPoolExecutor(max_workers=WORKER_OBS) as executor:

            results = executor.map(process_obs_year, year_range)

            ds_list = [r for r in results if r is not None and "time" in r.variables]
            
        if len(ds_list) > 1:
            # Drop the index on the concat dimension to avoid alignment explosion with duplicate times
            ds_list = [d.drop_indexes("time") if "time" in d.indexes else d for d in ds_list]
            ds = xr.concat(ds_list, dim="time", coords="minimal", compat="override")
        elif ds_list:
            ds = ds_list[0]
        else:
            raise ValueError("No data found for the requested time range.")
                                
        if ds is not None and ('time' in ds.dims) and ds.sizes['time'] == 0:
            raise ValueError("No station data found matching the requested spatial bounds.")
                     
        if ds is not None and time is not None:
            target_time = pd.to_datetime(time)
            time_vals = ds['time'].compute().values
            if len(time_vals) == 0:
                raise ValueError("No data found for the requested time range after spatial filtering.")
            diffs = np.abs(time_vals - target_time.to_datetime64())
            nearest_time = time_vals[np.argmin(diffs)]
            mask = (ds['time'] == nearest_time).compute()
            ds = _filter_obs_by_mask(ds, mask)
            
        if ds is not None and starttime is not None and endtime is not None:
            start_dt = pd.to_datetime(starttime)
            end_dt = pd.to_datetime(endtime)
            mask = ((ds['time'] >= start_dt) & (ds['time'] <= end_dt)).compute()
            ds = _filter_obs_by_mask(ds, mask)

    if datatype == 'obs':
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
            if 'lat' in ds.dims and 'lon' in ds.dims:
                ds = ds.sel(lat=lat, lon=lon, method="nearest")
            elif 'lat' in ds and 'lon' in ds:
                dist = (ds['lat'] - lat)**2 + (ds['lon'] - lon)**2
                if dist.dims:
                    ds = ds.isel({dist.dims[0]: dist.argmin()})
        elif isinstance(lat, (int, float)):
            if 'lat' in ds.dims:
                ds = ds.sel(lat=lat, method="nearest")
            elif 'lat' in ds:
                dist = np.abs(ds['lat'] - lat)
                if dist.dims:
                    ds = ds.isel({dist.dims[0]: dist.argmin()})
        elif isinstance(lon, (int, float)):
            if 'lon' in ds.dims:
                ds = ds.sel(lon=lon, method="nearest")
            elif 'lon' in ds:
                dist = np.abs(ds['lon'] - lon)
                if dist.dims:
                    ds = ds.isel({dist.dims[0]: dist.argmin()})

        if minlat is not None or maxlat is not None:
            if 'lat' in ds.dims:
                min_y = min(minlat, maxlat) if minlat is not None and maxlat is not None else minlat
                max_y = max(minlat, maxlat) if minlat is not None and maxlat is not None else maxlat
                ds = ds.sel(lat=slice(min_y, max_y))
            elif 'lat' in ds:
                if minlat is not None and maxlat is not None:
                    min_y, max_y = min(minlat, maxlat), max(minlat, maxlat)
                    ds = _filter_obs_by_mask(ds, (ds['lat'] >= min_y) & (ds['lat'] <= max_y))
                elif minlat is not None:
                    ds = _filter_obs_by_mask(ds, ds['lat'] >= minlat)
                elif maxlat is not None:
                    ds = _filter_obs_by_mask(ds, ds['lat'] <= maxlat)

        if minlon is not None or maxlon is not None:
            if 'lon' in ds.dims:
                min_x = min(minlon, maxlon) if minlon is not None and maxlon is not None else minlon
                max_x = max(minlon, maxlon) if minlon is not None and maxlon is not None else maxlon
                ds = ds.sel(lon=slice(min_x, max_x))
            elif 'lon' in ds:
                if minlon is not None and maxlon is not None:
                    min_x, max_x = min(minlon, maxlon), max(minlon, maxlon)
                    ds = _filter_obs_by_mask(ds, (ds['lon'] >= min_x) & (ds['lon'] <= max_x))
                elif minlon is not None:
                    ds = _filter_obs_by_mask(ds, ds['lon'] >= minlon)
                elif maxlon is not None:
                    ds = _filter_obs_by_mask(ds, ds['lon'] <= maxlon)

    ds = _apply_time_step_filter(ds, time_step or step_time)

    # [OPTIMASI 3]: Men-trigger komputasi / unduh S3 hanya SETELAH semua filter waktu, spasial, dan step selesai.
    # Ini memastikan kita hanya menarik "potongan" spesifik yang diminta user ke memori.
    if hasattr(ds, 'compute'):
        ds = ds.compute()

    if datatype == 'obs' and ds is not None:
        exclude_round_vars = {'imei', 'seqnumber'}
        for var_ in list(ds.data_vars):
            if var_ not in exclude_round_vars and np.issubdtype(ds[var_].dtype, np.floating):
                attrs_backup = dict(ds[var_].attrs)
                ds[var_] = ds[var_].round(4)
                ds[var_].attrs = attrs_backup

    return ds


def slice_spatial_nearest(ds, lat=None, lon=None, minlat=None, maxlat=None, minlon=None, maxlon=None):
    """
    Slices dataset to spatial bounds or nearest coordinate point, with fallback for NaN values.
    """
    if ds is None:
        return None

    lat = parse_coords(lat) if lat else None
    lon = parse_coords(lon) if lon else None

    lat_name = "lat" if "lat" in ds.dims or "lat" in ds.coords else ("latitude" if "latitude" in ds.dims or "latitude" in ds.coords else None)
    lon_name = "lon" if "lon" in ds.dims or "lon" in ds.coords else ("longitude" if "longitude" in ds.dims or "longitude" in ds.coords else None)

    if not lat_name or not lon_name:
        return ds

    if minlat is not None or maxlat is not None:
        if lat_name in ds.coords:
            min_y = min(minlat, maxlat) if minlat is not None and maxlat is not None else minlat
            max_y = max(minlat, maxlat) if minlat is not None and maxlat is not None else maxlat
            lat_vals = ds[lat_name].values
            if len(lat_vals) > 1 and lat_vals[0] > lat_vals[-1]:
                ds = ds.sel({lat_name: slice(max_y, min_y)})
            else:
                ds = ds.sel({lat_name: slice(min_y, max_y)})

    if minlon is not None or maxlon is not None:
        if lon_name in ds.coords:
            min_x = min(minlon, maxlon) if minlon is not None and maxlon is not None else minlon
            max_x = max(minlon, maxlon) if minlon is not None and maxlon is not None else maxlon
            lon_vals = ds[lon_name].values
            if len(lon_vals) > 1 and lon_vals[0] > lon_vals[-1]:
                ds = ds.sel({lon_name: slice(max_x, min_x)})
            else:
                ds = ds.sel({lon_name: slice(min_x, max_x)})

    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        try:
            ds_sliced = ds.sel({lat_name: lat, lon_name: lon}, method="nearest")
        except Exception:
            ds_sliced = ds

        data_vars = list(ds_sliced.data_vars)
        if data_vars:
            all_nan = True
            for v in data_vars:
                vals = ds_sliced[v].values
                if not np.all(np.isnan(vals)):
                    all_nan = False
                    break

            if all_nan and lat_name in ds.coords and lon_name in ds.coords:
                try:
                    lat_grid, lon_grid = np.meshgrid(ds[lat_name].values, ds[lon_name].values, indexing='ij')
                    dist = (lat_grid - lat)**2 + (lon_grid - lon)**2
                    flat_indices = np.argsort(dist.ravel())

                    for idx in flat_indices:
                        i, j = np.unravel_index(idx, dist.shape)
                        candidate_lat = ds[lat_name].values[i]
                        candidate_lon = ds[lon_name].values[j]
                        candidate_ds = ds.sel({lat_name: candidate_lat, lon_name: candidate_lon})

                        candidate_all_nan = True
                        for v in data_vars:
                            c_vals = candidate_ds[v].values
                            if not np.all(np.isnan(c_vals)):
                                candidate_all_nan = False
                                break

                        if not candidate_all_nan:
                            return candidate_ds
                except Exception:
                    pass

        return ds_sliced

    return ds




