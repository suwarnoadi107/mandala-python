"""
Unit tests for Mandala Backend REST API routes (data, download, metadata).
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
import numpy as np
import pandas as pd
import xarray as xr

# Add project root to python path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.app import create_app


class TestAPIRoutes(unittest.TestCase):
    """
    Test suite for /internal/data, /internal/download, /internal/metadata1, and /internal/metadata2 routes.
    """

    def setUp(self):
        self.app = create_app(start_indexer=False)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    @patch("api_routes.routes.data.get_data")
    def test_internal_api_data_json(self, mock_get_data):
        """
        Tests GET /internal/data returning JSON data payload.
        """
        mock_ds = xr.Dataset(
            data_vars={"wind_speed": (["lat", "lon"], np.array([[5.0, 6.0]]))},
            coords={"lat": [-6.0], "lon": [106.0, 107.0]}
        )
        mock_get_data.return_value = mock_ds

        res = self.client.get("/internal/data?datatype=model&dataname=inacawo_wrf_2d", headers={"Accept": "application/json"})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.is_json)

        data = res.get_json()
        self.assertIn("variables", data)
        self.assertIn("wind_speed", data["variables"])

    @patch("api_routes.routes.data.get_data")
    def test_internal_api_data_html_preview(self, mock_get_data):
        """
        Tests GET /internal/data returning HTML preview page for browser requests.
        """
        mock_ds = xr.Dataset(
            data_vars={"wind_speed": (["lat", "lon"], np.array([[5.0, 6.0]]))},
            coords={"lat": [-6.0], "lon": [106.0, 107.0]}
        )

        mock_get_data.return_value = mock_ds

        res = self.client.get("/internal/data?datatype=model&dataname=inacawo_wrf_2d", headers={"Accept": "text/html"})
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("Data Preview | Mandala Data API", html)
        self.assertIn("Conversion History", html)
        self.assertIn("wind_speed", html)

    @patch("api_routes.routes.download.get_data")
    def test_internal_api_download_csv(self, mock_get_data):
        """
        Tests GET /internal/download exporting CSV format with 4-decimal rounding for obs.
        """
        mock_ds = xr.Dataset(
            data_vars={"temp": ("time", [25.123456])},
            coords={"time": ["2026-07-23T00:00:00"]}
        )
        mock_get_data.return_value = mock_ds

        res = self.client.get("/internal/download?datatype=obs&dataname=svp&format=csv")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.mimetype, "text/csv")
        self.assertIn("attachment", res.headers.get("Content-Disposition", ""))
        self.assertIn("25.1235", res.get_data(as_text=True))

    @patch("api_routes.routes.download.get_data")
    def test_internal_api_download_netcdf_float32(self, mock_get_data):
        """
        Tests GET /internal/download exporting NetCDF format converts float64 data_vars to float32
        while keeping coordinates (lat/lon/level) and IDs (imei) as float64.
        """
        import io
        mock_ds = xr.Dataset(
            data_vars={
                "wind_speed": (["lat", "lon"], np.array([[5.5, 6.5]], dtype=np.float64)),
                "imei": (["lat"], np.array([300234065123450.0], dtype=np.float64)),
            },
            coords={
                "lat": np.array([-6.0], dtype=np.float64),
                "lon": np.array([106.0, 107.0], dtype=np.float64),
            }
        )
        mock_get_data.return_value = mock_ds

        res = self.client.get("/internal/download?datatype=model&dataname=inaflows&format=netcdf")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.mimetype, "application/x-netcdf")

        out_ds = xr.open_dataset(io.BytesIO(res.data))
        self.assertEqual(out_ds["wind_speed"].dtype, np.float32)
        self.assertEqual(out_ds["lat"].dtype, np.float64)
        self.assertEqual(out_ds["lon"].dtype, np.float64)
        self.assertEqual(out_ds["imei"].dtype, np.float64)
        self.assertTrue(out_ds["wind_speed"].encoding.get("zlib"))
        self.assertEqual(out_ds["wind_speed"].encoding.get("complevel"), 1)

    @patch("api_routes.routes.metadata.get_metadata")
    def test_internal_api_metadata1(self, mock_get_metadata):
        """
        Tests GET /internal/metadata1 for dataset metadata query.
        """
        mock_get_metadata.return_value = {
            "dataname": "inacawo_wrf_2d",
            "variables": ["temp", "precip"],
            "minlat": -15.0,
            "maxlat": 15.0,
        }

        res = self.client.get("/internal/metadata1?datatype=model&dataname=inacawo_wrf_2d")
        self.assertEqual(res.status_code, 200)
        json_data = res.get_json()
        self.assertEqual(json_data["dataname"], "inacawo_wrf_2d")
        self.assertIn("temp", json_data["variables"])

    def test_internal_api_metadata1_weather_radar_disabled(self):
        """
        Tests GET /internal/metadata1 for weather_radar returning 400 Bad Request since it is disabled.
        """
        res = self.client.get("/internal/metadata1?datatype=weather_radar&dataname=weather_radar")
        self.assertEqual(res.status_code, 400)

    def test_internal_api_metadata2_weather_radar_disabled(self):
        """
        Tests GET /internal/metadata2 for weather_radar returning 400 Bad Request since it is disabled.
        """
        res = self.client.get("/internal/metadata2?datatype=weather_radar")
        self.assertEqual(res.status_code, 400)

    @patch("api_routes.routes.data.get_data")
    def test_internal_api_data_async(self, mock_get_data):
        """
        Tests GET /internal/data with async=true returning 202 Accepted and job tracking info (Solution 3B).
        """
        mock_ds = xr.Dataset(
            data_vars={"wind_speed": (["lat", "lon"], np.array([[5.0, 6.0]]))},
            coords={"lat": [-6.0], "lon": [106.0, 107.0]}
        )
        mock_get_data.return_value = mock_ds

        res = self.client.get("/internal/data?datatype=model&dataname=inacawo_wrf_2d&async=true")
        self.assertEqual(res.status_code, 202)
        json_data = res.get_json()
        self.assertEqual(json_data["status"], "processing")
        self.assertIn("job_id", json_data)

        job_id = json_data["job_id"]
        
        # Test status endpoint
        res_status = self.client.get(f"/internal/data/jobs/{job_id}")
        self.assertIn(res_status.status_code, [200, 202])

    @patch("api_routes.routes.data.get_data")
    def test_internal_api_data_stream(self, mock_get_data):
        """
        Tests GET /internal/data with stream=true returning chunked streaming response (Solution 3D).
        """
        mock_ds = xr.Dataset(
            data_vars={"wind_speed": (["lat", "lon"], np.array([[5.0, 6.0]]))},
            coords={"lat": [-6.0], "lon": [106.0, 107.0]}
        )
        mock_get_data.return_value = mock_ds

    @patch("api_routes.routes.data.get_data")
    def test_internal_api_data_time_step(self, mock_get_data):
        """
        Tests GET /internal/data with time_step=3 parameter (kelipatan 3, 6, 12 jam).
        """
        mock_ds = xr.Dataset(
            data_vars={"wind_speed": (["time"], np.array([5.0, 6.0, 7.0]))},
            coords={"time": [pd.to_datetime("2026-08-13T00:00:00"), pd.to_datetime("2026-08-13T03:00:00"), pd.to_datetime("2026-08-13T06:00:00")]}
        )
        mock_get_data.return_value = mock_ds

        res = self.client.get("/internal/data?datatype=model&dataname=inacawo_wrf_2d&time_step=3")
        self.assertEqual(res.status_code, 200)
        mock_get_data.assert_called_with(
            datatype="model", dataname="inacawo_wrf_2d",
            minlat=None, maxlat=None, minlon=None, maxlon=None,
            lat="", lon="", var=None, level=None,
            time=None, starttime=None, endtime=None, time_step="3",
            bmkgid=None, mode=None
        )


    def test_health_check(self):
        """
        Tests GET /health endpoint for Docker container health checks.
        """
        res = self.client.get("/health")
        self.assertEqual(res.status_code, 200)
        json_data = res.get_json()
        self.assertEqual(json_data["status"], "healthy")

    def test_cache_status_and_clear(self):
        """
        Tests GET /internal/cache/status and POST /internal/cache/clear endpoints.
        """
        res_status = self.client.get("/internal/cache/status")
        self.assertEqual(res_status.status_code, 200)
        status_data = res_status.get_json()
        self.assertEqual(status_data["status"], "success")
        self.assertIn("flask_cache", status_data)
        self.assertIn("s3_client_cache", status_data)
        self.assertIn("async_jobs_cache", status_data)

        with patch("api_routes.routes.cache.cache.clear", return_value=True), \
             patch("api_routes.routes.cache.clear_chunk_cache", return_value=0) as mock_clear_chunks:
            res_clear = self.client.post("/internal/cache/clear")
            self.assertEqual(res_clear.status_code, 200)
            clear_data = res_clear.get_json()
            self.assertEqual(clear_data["status"], "success")
            self.assertTrue(clear_data["results"]["flask_cache"]["cleared"])
            self.assertTrue(clear_data["results"]["s3_client_cache"]["cleared"])
            self.assertTrue(clear_data["results"]["async_jobs_cache"]["cleared"])
            mock_clear_chunks.assert_called_once()

    @patch("api_routes.routes.data.get_data")
    def test_internal_api_data_caching_and_var_normalization(self, mock_get_data):
        """
        Tests /internal/data caching HIT/MISS, normalized variable ordering, and non-caching of errors.
        """
        from core.app import cache as app_cache

        self.app.config["CACHE_TYPE"] = "SimpleCache"
        self.app.config["CACHE_OPTIONS"] = {}
        self.app.config["CACHE_IN_TESTING"] = True
        app_cache.init_app(self.app)
        app_cache.clear()

        mock_ds = xr.Dataset(
            data_vars={
                "var_a": (["lat", "lon"], np.array([[1.0]])),
                "var_b": (["lat", "lon"], np.array([[2.0]])),
            },
            coords={"lat": [-6.0], "lon": [106.0]}
        )
        mock_get_data.return_value = mock_ds

        # 1st request: MISS
        res1 = self.client.get("/internal/data?datatype=model&dataname=inacawo_ocean_2d&var=var_b,var_a")
        self.assertEqual(res1.status_code, 200)
        self.assertEqual(res1.headers.get("X-Cache"), "MISS")
        self.assertEqual(mock_get_data.call_count, 1)

        # 2nd request with reordered var list: HIT
        res2 = self.client.get("/internal/data?datatype=model&dataname=inacawo_ocean_2d&var=var_a,var_b")
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.headers.get("X-Cache"), "HIT")
        self.assertEqual(mock_get_data.call_count, 1)

        # Errors must NOT be cached
        mock_get_data.side_effect = ValueError("No data")
        res_err1 = self.client.get("/internal/data?datatype=model&dataname=missing_model")
        self.assertEqual(res_err1.status_code, 404)
        res_err2 = self.client.get("/internal/data?datatype=model&dataname=missing_model")
        self.assertEqual(res_err2.status_code, 404)
        self.assertEqual(mock_get_data.call_count, 3)

    @patch("api_routes.routes.metadata.get_metadata")
    def test_internal_api_metadata1_caching(self, mock_get_metadata):
        """
        Tests /internal/metadata1 caching HIT/MISS.
        """
        from core.app import cache as app_cache

        self.app.config["CACHE_TYPE"] = "SimpleCache"
        self.app.config["CACHE_OPTIONS"] = {}
        self.app.config["CACHE_IN_TESTING"] = True
        app_cache.init_app(self.app)
        app_cache.clear()

        mock_get_metadata.return_value = {"dataname": "inacawo_ocean_2d", "variables": ["sig_wave_height"]}

        res1 = self.client.get("/internal/metadata1?datatype=model&dataname=inacawo_ocean_2d")
        self.assertEqual(res1.status_code, 200)
        self.assertEqual(res1.headers.get("X-Cache"), "MISS")
        self.assertEqual(mock_get_metadata.call_count, 1)

        res2 = self.client.get("/internal/metadata1?datatype=model&dataname=inacawo_ocean_2d")
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.headers.get("X-Cache"), "HIT")
        self.assertEqual(mock_get_metadata.call_count, 1)

    @patch("api_routes.routes.data.get_data")
    def test_internal_api_data_obs_empty_returns_empty_array(self, mock_get_data):
        """
        Tests GET /internal/data for known obs collections returning 200 [] when no data matches time range.
        """
        mock_get_data.side_effect = ValueError("No data found for the requested time range.")

        res = self.client.get("/internal/data?datatype=obs&dataname=arvor_c&starttime=2026-11-25T00:00:00&endtime=2026-11-25T23:00:00")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json(), [])

        # Unknown obs collection should still return 404
        res_unknown = self.client.get("/internal/data?datatype=obs&dataname=invalid_obs_name&starttime=2026-11-25T00:00:00&endtime=2026-11-25T23:00:00")
        self.assertEqual(res_unknown.status_code, 404)

    @patch("api_routes.routes.download.get_data")
    def test_internal_api_download_cleans_temp_file_on_success(self, mock_get_data):
        """
        Tests that temporary download files are removed after a successful download response.
        """
        import os
        import tempfile
        from api_routes.routes import download as dl_mod

        mock_ds = xr.Dataset(
            data_vars={"hs": (["lat", "lon"], np.array([[1.0, 2.0]], dtype=np.float32))},
            coords={"lat": [-6.0], "lon": [106.0, 107.0]},
        )
        mock_get_data.return_value = mock_ds

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(dl_mod, "DOWNLOAD_TEMP_DIR", tmpdir):
                res = self.client.get("/internal/download?datatype=model&dataname=inawaves&format=netcdf")
                self.assertEqual(res.status_code, 200)
                self.assertGreater(len(res.data), 0)
                res.close()
                self.assertEqual(os.listdir(tmpdir), [])

    @patch("api_routes.routes.download.get_data")
    def test_internal_api_download_cleans_temp_file_on_write_error(self, mock_get_data):
        """
        Tests that temporary download files are removed immediately if serialization fails.
        """
        import os
        import tempfile
        from api_routes.routes import download as dl_mod

        mock_ds = xr.Dataset(
            data_vars={"hs": (["lat", "lon"], np.array([[1.0, 2.0]], dtype=np.float32))},
            coords={"lat": [-6.0], "lon": [106.0, 107.0]},
        )
        mock_get_data.return_value = mock_ds

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(dl_mod, "DOWNLOAD_TEMP_DIR", tmpdir), \
                 patch.object(xr.Dataset, "to_netcdf", side_effect=PermissionError("disk full")):
                res = self.client.get("/internal/download?datatype=model&dataname=inawaves&format=netcdf")
                self.assertEqual(res.status_code, 500)
                self.assertEqual(os.listdir(tmpdir), [])

    def test_cleanup_stale_temp_files(self):
        """
        Tests that stale mandala_dl_* temp files are removed while fresh and unrelated files stay intact.
        """
        import os
        import time
        import tempfile
        from api_routes.routes import download as dl_mod

        with tempfile.TemporaryDirectory() as tmpdir:
            stale_file = os.path.join(tmpdir, f"{dl_mod.TEMP_FILE_PREFIX}stale.nc")
            fresh_file = os.path.join(tmpdir, f"{dl_mod.TEMP_FILE_PREFIX}fresh.nc")
            other_file = os.path.join(tmpdir, "unrelated.nc")

            for p in (stale_file, fresh_file, other_file):
                with open(p, "wb") as f:
                    f.write(b"x")

            old_ts = time.time() - 7200
            os.utime(stale_file, (old_ts, old_ts))
            os.utime(other_file, (old_ts, old_ts))

            with patch.object(dl_mod, "DOWNLOAD_TEMP_DIR", tmpdir), \
                 patch.object(dl_mod, "DOWNLOAD_TEMP_MAX_AGE_SEC", 1800):
                dl_mod._cleanup_stale_temp_files(force=True)

            self.assertFalse(os.path.exists(stale_file))
            self.assertTrue(os.path.exists(fresh_file))
            self.assertTrue(os.path.exists(other_file))

    def test_nearby_stations_validation(self):
        """Tests GET /internal/nearby-stations parameter validation (400 Bad Request)."""
        self.assertEqual(self.client.get("/internal/nearby-stations").status_code, 400)
        self.assertEqual(self.client.get("/internal/nearby-stations?lat=-6.0").status_code, 400)
        self.assertEqual(self.client.get("/internal/nearby-stations?lat=95&lon=106").status_code, 400)
        self.assertEqual(self.client.get("/internal/nearby-stations?lat=-6&lon=106&radius=0").status_code, 400)
        self.assertEqual(self.client.get("/internal/nearby-stations?lat=-6&lon=106&radius=-5").status_code, 400)
        self.assertEqual(self.client.get("/internal/nearby-stations?lat=-6&lon=106&types=model").status_code, 400)
        self.assertEqual(
            self.client.get("/internal/nearby-stations?lat=-6&lon=106&starttime=2026-12-01T00:00:00").status_code,
            400,
        )
        self.assertEqual(
            self.client.get(
                "/internal/nearby-stations?lat=-6&lon=106&starttime=2026-12-10T00:00:00&endtime=2026-12-01T00:00:00"
            ).status_code,
            400,
        )

    @patch("core.nearby.build_station_catalog")
    def test_nearby_stations_latest_and_catalog_caching(self, mock_build_catalog):
        """
        Tests /internal/nearby-stations latest mode, HF Radar outer-edge detection,
        max_age_days filtering, absence of parameters field, and catalog-level caching.
        """
        import datetime as dt
        from core.app import cache as app_cache
        from core.nearby import clear_nearby_catalog_cache

        self.app.config["CACHE_TYPE"] = "SimpleCache"
        self.app.config["CACHE_OPTIONS"] = {}
        self.app.config["CACHE_IN_TESTING"] = True
        app_cache.init_app(self.app)
        app_cache.clear()
        clear_nearby_catalog_cache()

        now_ns = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1_000_000_000)
        old_ns = int(dt.datetime(2024, 1, 1, tzinfo=dt.timezone.utc).timestamp() * 1_000_000_000)

        mock_build_catalog.return_value = {
            "generated_at_ns": now_ns,
            "obs_stations": [
                {
                    "dataname": "maws",
                    "bmkg_id": "MRK",
                    "station_id": "wigos:1",
                    "station_name": "MERAK",
                    "lon": 105.86,
                    "lat": -5.695,
                    "is_dynamic": False,
                    "latest_time_ns": now_ns,
                },
                {
                    "dataname": "svp",
                    "bmkg_id": "DRIFT1",
                    "station_id": None,
                    "station_name": None,
                    "lon": 105.86,
                    "lat": -5.68,
                    "is_dynamic": True,
                    "latest_time_ns": old_ns,
                },
            ],
            "grid_radars": [
                {
                    "dataname": "bada",
                    "station_name": "HF Radar Bada",
                    "center_lon": (105.7273 + 105.9982) / 2.0,
                    "center_lat": (-6.0045 + -5.7151) / 2.0,
                    "bounds": {
                        "minlon": 105.7273,
                        "maxlon": 105.9982,
                        "minlat": -6.0045,
                        "maxlat": -5.7151,
                    },
                    "latest_time_ns": now_ns,
                }
            ],
        }

        # 1st request: 1 km north of Bada outer edge -> only MRK, cache MISS
        res1 = self.client.get("/internal/nearby-stations?lat=-5.70&lon=105.86&radius=1")
        self.assertEqual(res1.status_code, 200)
        self.assertEqual(res1.headers.get("X-Cache"), "MISS")
        body1 = res1.get_json()
        self.assertEqual(body1["count"], 1)
        self.assertEqual(body1["stations"][0]["id"], "MRK")
        self.assertEqual(body1["stations"][0]["type"], "obs")
        self.assertEqual(body1["stations"][0]["station"], "maws")
        self.assertNotIn("parameters", body1["stations"][0])
        self.assertEqual(mock_build_catalog.call_count, 1)

        # 2nd request at different radius/point: catalog cache HIT without re-scanning S3!
        res2 = self.client.get("/internal/nearby-stations?lat=-5.70&lon=105.86&radius=5")
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.headers.get("X-Cache"), "HIT")
        body2 = res2.get_json()
        self.assertEqual(body2["count"], 3)
        self.assertEqual(mock_build_catalog.call_count, 1)

        bada = next(s for s in body2["stations"] if s["id"] == "bada")
        self.assertEqual(bada["type"], "grid")
        self.assertEqual(bada["station"], "hf_radar")
        self.assertFalse(bada["is_inside_grid"])
        self.assertAlmostEqual(bada["lon"], 105.8628, places=3)
        self.assertAlmostEqual(bada["lat"], -5.8598, places=3)
        self.assertGreater(bada["center_distance_km"], 15.0)
        self.assertNotIn("parameters", bada)

        # Point inside grid -> distance_km == 0.0, is_inside_grid == True
        res_in = self.client.get("/internal/nearby-stations?lat=-5.85&lon=105.85&radius=1&types=grid")
        self.assertEqual(res_in.status_code, 200)
        body_in = res_in.get_json()
        self.assertEqual(body_in["count"], 1)
        self.assertEqual(body_in["stations"][0]["distance_km"], 0.0)
        self.assertTrue(body_in["stations"][0]["is_inside_grid"])

        # max_age_days filters stale 2024 SVP drifter
        res_fresh = self.client.get("/internal/nearby-stations?lat=-5.70&lon=105.86&radius=5&max_age_days=30")
        self.assertEqual(res_fresh.status_code, 200)
        body_fresh = res_fresh.get_json()
        self.assertEqual(body_fresh["count"], 2)
        self.assertTrue(all(s["id"] != "DRIFT1" for s in body_fresh["stations"]))

    @patch("api_routes.routes.metadata.query_nearby_historical")
    def test_nearby_stations_historical_mode(self, mock_hist):
        """Tests /internal/nearby-stations historical mode when starttime & endtime are provided."""
        mock_hist.return_value = {
            "query": {
                "lat": -5.85,
                "lon": 105.85,
                "radius_km": 10.0,
                "mode": "historical",
                "max_age_days": None,
                "starttime": "2026-12-01T00:00:00",
                "endtime": "2026-12-05T23:59:59",
            },
            "count": 1,
            "stations": [
                {
                    "type": "obs",
                    "station": "vaws",
                    "dataname": "vaws",
                    "id": "MMS1_VAWS_1",
                    "bmkg_id": "MMS1_VAWS_1",
                    "station_id": None,
                    "station_name": None,
                    "lon": 105.86,
                    "lat": -5.85,
                    "distance_km": 1.106,
                    "is_dynamic": True,
                    "latest_time": "2026-12-03T12:00:00Z",
                    "matched_time": "2026-12-02T06:00:00Z",
                    "observation_count": 12,
                }
            ],
        }
        res = self.client.get(
            "/internal/nearby-stations?lat=-5.85&lon=105.85&radius=10&starttime=2026-12-01T00:00:00&endtime=2026-12-05T23:59:59"
        )
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["query"]["mode"], "historical")
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["stations"][0]["observation_count"], 12)
        mock_hist.assert_called_once()


if __name__ == '__main__':
    unittest.main()

