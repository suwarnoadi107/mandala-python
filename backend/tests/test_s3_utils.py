"""
Unit tests for core/s3_utils.py S3 storage caching, metadata, and dataset query functions.
"""

import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
import numpy as np
import pandas as pd
import xarray as xr

# Add project root to python path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.s3_utils import SimpleTTLCache, config_s3, open_zarr_dataset, get_metadata, get_data


class TestS3Utils(unittest.TestCase):
    """
    Test suite for S3 utilities and Zarr dataset loaders.
    """

    def test_simple_ttl_cache(self):
        """
        Tests SimpleTTLCache TTL expiration and eviction logic.
        """
        call_count = 0

        @SimpleTTLCache(ttl=1, maxsize=2)
        def dummy_fn(x):
            nonlocal call_count
            call_count += 1
            return x * 2

        # First call: computes value
        res1 = dummy_fn(5)
        self.assertEqual(res1, 10)
        self.assertEqual(call_count, 1)

        # Second call with same arg: cache hit
        res2 = dummy_fn(5)
        self.assertEqual(res2, 10)
        self.assertEqual(call_count, 1)

        # Wait for TTL expiration
        time.sleep(1.1)

        # Call after expiration: recomputes
        res3 = dummy_fn(5)
        self.assertEqual(res3, 10)
        self.assertEqual(call_count, 2)

    @patch.dict("os.environ", {
        "S3_KEY_API": "mock_key",
        "S3_SECRET_API": "mock_secret",
        "S3_REGION": "mock_region",
        "S3_ENDPOINT": "http://localhost:9000"
    })
    def test_config_s3(self):
        """
        Tests S3FileSystem instance configuration from environment variables.
        """
        config_s3.cache_clear()
        fs = config_s3()
        self.assertIsNotNone(fs)

    @patch("core.s3_utils.open_zarr_dataset")
    def test_get_metadata_model(self, mock_open_zarr):
        """
        Tests get_metadata function for 'model' datatype using mocked Zarr dataset.
        """
        mock_ds = xr.Dataset(
            data_vars={"TEMP": (["ROW", "COL"], np.zeros((10, 10)))},
            coords={"ROW": np.linspace(-15, 15, 10), "COL": np.linspace(90, 145, 10)}
        )
        mock_open_zarr.return_value = mock_ds

        metadata = get_metadata(datatype="model", dataname="inacawo_wrf_2d")
        self.assertIsNotNone(metadata)
        self.assertEqual(metadata["dataname"], "inacawo_wrf_2d")
        self.assertIn("TEMP", metadata["variables"])
        self.assertEqual(metadata["minlat"], -15.0)
        self.assertEqual(metadata["maxlat"], 15.0)

    @patch("core.s3_utils.open_zarr_dataset")
    def test_get_metadata_obs(self, mock_open_zarr):
        """
        Tests get_metadata function for 'obs' datatype using mocked Zarr dataset.
        """
        mock_ds = xr.Dataset(
            data_vars={
                "temperature": ("time", [25.0, 26.0]),
                "bmkg_id": ("time", ["96017", "96017"]),
                "lon": ("time", [106.8, 106.8]),
                "lat": ("time", [-6.2, -6.2]),
            },
            coords={"time": [pd.to_datetime("2026-01-01"), pd.to_datetime("2026-01-02")]}
        )
        mock_open_zarr.return_value = mock_ds

        metadata = get_metadata(datatype="obs", dataname="svp")
        self.assertIsNotNone(metadata)
        self.assertEqual(metadata["dataname"], "svp")
        self.assertIn("temperature", metadata["variables"])
        self.assertIn("status_data", metadata["variables"])
        self.assertIn("96017", metadata["bmkgid_list"])

    def test_slice_spatial_nearest(self):
        """
        Tests slice_spatial_nearest function when exact lon/lat match is not present.
        """
        from core.s3_utils import slice_spatial_nearest

        # Dataset with lat from 10 down to -10 (decreasing) and lon 100 to 110
        ds = xr.Dataset(
            data_vars={"temp": (["lat", "lon"], np.random.rand(5, 5))},
            coords={
                "lat": [10.0, 5.0, 0.0, -5.0, -10.0],
                "lon": [100.0, 102.5, 105.0, 107.5, 110.0]
            }
        )

        # 1. Point nearest slicing (-6.2 is not in lat, nearest is -5.0; 106.8 is not in lon, nearest is 107.5)
        res_point = slice_spatial_nearest(ds, lat=-6.2, lon=106.8)
        self.assertIsNotNone(res_point)
        self.assertEqual(float(res_point.lat.values), -5.0)
        self.assertEqual(float(res_point.lon.values), 107.5)

        # 2. Range nearest slicing where minlat/maxlat fall between points or coords were decreasing
        res_range = slice_spatial_nearest(ds, minlat=-6.2, maxlat=-1.0, minlon=101.0, maxlon=106.0)
        self.assertIsNotNone(res_range)
        self.assertTrue(len(res_range.lat) > 0)
        self.assertTrue(len(res_range.lon) > 0)

        # 3. Nearest non-NaN fallback when closest coordinate point is NaN
        data_with_nan = np.full((5, 5), np.nan)
        data_with_nan[1, 1] = 15.5  # Only (5.0, 102.5) has valid data
        ds_nan = xr.Dataset(
            data_vars={"sig_wave_height": (["lat", "lon"], data_with_nan)},
            coords={
                "lat": [10.0, 5.0, 0.0, -5.0, -10.0],
                "lon": [100.0, 102.5, 105.0, 107.5, 110.0]
            }
        )
        # Query nearest point to (-4.6, 107.975) which is NaN at (-5.0, 107.5)
        res_nan = slice_spatial_nearest(ds_nan, lat=-4.6, lon=107.975)
        self.assertIsNotNone(res_nan)
        self.assertFalse(np.all(np.isnan(res_nan.sig_wave_height.values)))
        self.assertEqual(float(res_nan.sig_wave_height.values), 15.5)

    def test_disk_chunk_cache_store_hit_miss_and_eviction(self):
        """
        Tests DiskChunkCacheStore caching hits, misses, and bounded LRU eviction.
        """
        import asyncio
        import tempfile
        import shutil
        from core.s3_utils import DiskChunkCacheStore

        if DiskChunkCacheStore is None:
            self.skipTest("Zarr v3 WrapperStore not available")

        import zarr.storage
        from zarr.core.buffer import default_buffer_prototype

        tmp_dir = tempfile.mkdtemp(prefix="test_zarr_chunk_cache_")
        try:
            mem_store = zarr.storage.MemoryStore()
            proto = default_buffer_prototype()
            payload_a = b"A" * 1024
            payload_b = b"B" * 1024
            asyncio.run(mem_store.set("var/0.0", proto.buffer.from_bytes(payload_a)))
            asyncio.run(mem_store.set("var/0.1", proto.buffer.from_bytes(payload_b)))

            call_count = {"n": 0}
            orig_get = mem_store.get

            async def counting_get(key, prototype, byte_range=None):
                call_count["n"] += 1
                return await orig_get(key, prototype, byte_range)

            mem_store.get = counting_get

            # Max bytes = 2500 (fits 2 chunks of 1024B)
            cached_store = DiskChunkCacheStore(
                store=mem_store,
                root_prefix="test_dataset",
                cache_dir=tmp_dir,
                max_bytes=2500,
                ttl=60,
            )

            # 1st get: MISS -> hits underlying store
            r1 = asyncio.run(cached_store.get("var/0.0", proto))
            self.assertEqual(r1.to_bytes(), payload_a)
            self.assertEqual(call_count["n"], 1)

            # 2nd get: HIT -> does NOT hit underlying store
            r2 = asyncio.run(cached_store.get("var/0.0", proto))
            self.assertEqual(r2.to_bytes(), payload_a)
            self.assertEqual(call_count["n"], 1)

            # Eviction check with tight max_bytes (1500B -> writing 2nd 1024B chunk evicts oldest)
            tight_store = DiskChunkCacheStore(
                store=mem_store,
                root_prefix="test_dataset",
                cache_dir=tmp_dir,
                max_bytes=1500,
                ttl=60,
            )
            r3 = asyncio.run(tight_store.get("var/0.1", proto))
            self.assertEqual(r3.to_bytes(), payload_b)
            remaining_files = [
                f for f in os.listdir(tmp_dir)
                if not f.startswith(".tmp.") and not f.endswith(".lock") and ".tmp." not in f
            ]
            self.assertEqual(len(remaining_files), 1)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def test_disk_chunk_cache_store_per_chunk_singleflight(self):
        """
        Tests that concurrent cold reads of the same chunk coalesce into a single underlying S3 fetch.
        """
        import asyncio
        import tempfile
        import shutil
        from core.s3_utils import DiskChunkCacheStore

        if DiskChunkCacheStore is None:
            self.skipTest("Zarr v3 WrapperStore not available")

        import zarr.storage
        from zarr.core.buffer import default_buffer_prototype

        tmp_dir = tempfile.mkdtemp(prefix="test_zarr_sf_")
        try:
            mem_store = zarr.storage.MemoryStore()
            proto = default_buffer_prototype()
            payload = b"Z" * 2048
            asyncio.run(mem_store.set("var/0.0", proto.buffer.from_bytes(payload)))

            call_count = {"n": 0}
            orig_get = mem_store.get

            async def slow_counting_get(key, prototype, byte_range=None):
                call_count["n"] += 1
                await asyncio.sleep(0.25)
                return await orig_get(key, prototype, byte_range)

            mem_store.get = slow_counting_get

            cached_store = DiskChunkCacheStore(
                store=mem_store,
                root_prefix="sf_dataset",
                cache_dir=tmp_dir,
                max_bytes=1024 * 1024,
                ttl=60,
            )

            async def run_concurrent():
                return await asyncio.gather(
                    cached_store.get("var/0.0", proto),
                    cached_store.get("var/0.0", proto),
                    cached_store.get("var/0.0", proto),
                    cached_store.get("var/0.0", proto),
                )

            results = asyncio.run(run_concurrent())
            self.assertEqual(len(results), 4)
            for r in results:
                self.assertEqual(r.to_bytes(), payload)
            self.assertEqual(call_count["n"], 1)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
