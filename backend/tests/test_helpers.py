"""
Unit tests for core/helpers.py utility functions.
"""

import sys
import unittest
import numpy as np
import pandas as pd
import xarray as xr
from datetime import datetime, date
from pathlib import Path

# Add project root to python path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.helpers import (
    parse_coords,
    to_list,
    json_serializable,
    get_dynamic_timeout,
    ds_to_json,
    build_cache_key,
)
from core.app import create_app


class TestHelperUtilities(unittest.TestCase):
    """
    Test suite for coordinate parsing, numpy array serialization,
    dynamic cache timeout calculation, and Xarray dataset conversion.
    """

    def test_parse_coords(self):
        """
        Tests single float and comma-separated coordinate parsing.
        """
        self.assertIsNone(parse_coords(""))
        self.assertIsNone(parse_coords(None))
        self.assertIsNone(parse_coords("invalid,str"))
        self.assertEqual(parse_coords("-6.2"), -6.2)
        self.assertEqual(parse_coords(" -6.2 , 106.81 "), [-6.2, 106.81])

    def test_to_list(self):
        """
        Tests conversion of numpy arrays to lists with NaN/NaT replacement.
        """
        arr_numeric = np.array([1.0, np.nan, 3.5])
        result = to_list(arr_numeric)
        self.assertEqual(result, [1.0, None, 3.5])

        # Non-ndarray passthrough
        self.assertEqual(to_list(42), 42)

    def test_json_serializable(self):
        """
        Tests custom JSON serialization converter function.
        """
        dt_val = datetime(2026, 7, 23, 12, 0, 0)
        self.assertEqual(json_serializable(dt_val), "2026-07-23T12:00:00")

        arr_val = np.array([1, 2, 3])
        self.assertEqual(json_serializable(arr_val), [1, 2, 3])

        class CustomObj:
            def __str__(self):
                return "CustomString"

        self.assertEqual(json_serializable(CustomObj()), "CustomString")

    def test_get_dynamic_timeout(self):
        """
        Tests dynamic cache TTL calculation based on request arguments.
        """
        app = create_app(start_indexer=False)
        with app.test_request_context("/internal/data?time=2026-07-23"):
            self.assertEqual(get_dynamic_timeout(), 86400)

        with app.test_request_context("/internal/data?starttime=2026-01-01"):
            self.assertEqual(get_dynamic_timeout(), 86400)

        with app.test_request_context("/internal/data"):
            self.assertEqual(get_dynamic_timeout(), 300)

    def test_ds_to_json(self):
        """
        Tests Xarray Dataset conversion to JSON dictionary for model/grid and obs types.
        """
        ds = xr.Dataset(
            data_vars={"temp": (["lat", "lon"], np.array([[25.0, 26.0], [27.0, 28.0]]))},
            coords={"lat": [-6.0, -5.0], "lon": [106.0, 107.0]},
            attrs={"description": "Test Dataset"}
        )

        res_model = ds_to_json(ds, datatype="model")
        self.assertIn("dimensions", res_model)
        self.assertIn("coordinates", res_model)
        self.assertIn("variables", res_model)
        self.assertIn("temp", res_model["variables"])
        self.assertEqual(res_model["attributes"]["description"], "Test Dataset")

        # Obs dataset conversion (DataFrame reset_index)
        df_ds = xr.Dataset(
            data_vars={
                "obs_val": ("time", [10.1, np.nan]),
                "inf_val": ("time", [np.inf, 2.34567]),
                "int_val": ("time", np.array([1, 2], dtype=np.uint16)),
            },
            coords={"time": [pd.to_datetime("2026-07-23 00:00"), pd.to_datetime("2026-07-23 01:00")]}
        )
        res_obs = ds_to_json(df_ds, datatype="obs")
        self.setIsInstance(res_obs, list)
        self.assertEqual(len(res_obs), 2)
        self.assertEqual(res_obs[0]["obs_val"], 10.1)
        self.assertIsNone(res_obs[1]["obs_val"])
        self.assertIsNone(res_obs[0]["inf_val"])
        self.assertEqual(res_obs[1]["inf_val"], 2.3457)
        self.assertEqual(res_obs[0]["int_val"], 1)
        import json as _json
        # Must be strictly RFC-8259 compliant (no NaN / Infinity)
        encoded = _json.dumps(res_obs, allow_nan=False)
        self.assertNotIn("NaN", encoded)

    def setIsInstance(self, obj, cls):
        self.assertTrue(isinstance(obj, cls))

    def test_build_cache_key_model_coord_rounding(self):
        """
        Tests build_cache_key normalizes var order and rounds model single-point coords without affecting obs.
        """
        k1 = build_cache_key("data", {"datatype": "model", "dataname": "inacawo_ocean_2d", "lat": "-6.201", "lon": "106.849", "var": "b,a"})
        k2 = build_cache_key("data", {"datatype": "model", "dataname": "inacawo_ocean_2d", "lat": "-6.204", "lon": "106.851", "var": "a,b"})
        self.assertEqual(k1, k2)

        # Obs coordinates should NOT be rounded
        o1 = build_cache_key("data", {"datatype": "obs", "dataname": "maws", "lat": "-6.201", "lon": "106.849"})
        o2 = build_cache_key("data", {"datatype": "obs", "dataname": "maws", "lat": "-6.204", "lon": "106.851"})
        self.assertNotEqual(o1, o2)


if __name__ == '__main__':
    unittest.main()

