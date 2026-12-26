"""
General Helper Utilities Module.

Provides data transformation routines, coordinate string parsing, JSON serialization
converters, dynamic cache timeout calculation, and Xarray dataset-to-JSON serialization.
"""

import os
import json
import hashlib
from datetime import datetime, timedelta
import numpy as np
import pandas as pd
from flask import request


def get_dynamic_timeout():
    """
    Calculates dynamic cache TTL based on request query parameters.

    If the request queries specific historical timestamps (`starttime` or `time`),
    cache TTL is set to 24 hours (86400 seconds) to reduce S3 load.
    Otherwise, default TTL is set to 300 seconds.

    Returns:
        int: Cache time-to-live (TTL) in seconds.
    """
    if request.args.get("starttime") or request.args.get("time"):
        return 86400 
    return 300


def get_data_cache_ttl(datatype=None, starttime=None, endtime=None, time_param=None) -> int:
    """
    Returns an integer cache TTL (in seconds) tailored to dataset type and recency.
    - Historical queries (endtime/time > 6h ago): DATA_CACHE_TTL_HISTORICAL (default 21600s / 6h)
    - Model forecast queries: DATA_CACHE_TTL_MODEL (default 1800s / 30m)
    - Observation / Grid queries: DATA_CACHE_TTL_OBS (default 300s / 5m)
    """
    ttl_historical = int(os.getenv("DATA_CACHE_TTL_HISTORICAL", "21600"))
    ttl_model = int(os.getenv("DATA_CACHE_TTL_MODEL", "1800"))
    ttl_obs = int(os.getenv("DATA_CACHE_TTL_OBS", "300"))

    ref_time_str = endtime or time_param
    if ref_time_str:
        try:
            ref_str = str(ref_time_str).split(",")[-1].strip().replace("Z", "")
            ref_dt = datetime.fromisoformat(ref_str)
            if datetime.utcnow() - ref_dt > timedelta(hours=6):
                return ttl_historical
        except Exception:
            pass

    if (datatype or "").strip().lower() == "model":
        return ttl_model
    return ttl_obs


def build_cache_key(prefix: str, params: dict) -> str:
    """
    Builds a deterministic, normalized cache key for Redis caching.
    Sorts parameter keys alphabetically, normalizes comma-separated variable lists,
    and optionally rounds single-point model lat/lon coordinates to MODEL_COORD_PRECISION.
    """
    datatype = str(params.get("datatype") or "").strip().lower()
    try:
        coord_precision = int(os.getenv("MODEL_COORD_PRECISION", "2"))
    except ValueError:
        coord_precision = -1

    normalized = []
    for k in sorted(params.keys()):
        v = params[k]
        if v is None:
            continue
        v_str = str(v).strip()
        if not v_str:
            continue
        k_lower = str(k).strip().lower()
        if k_lower in ("var", "variable"):
            parts = sorted({p.strip() for p in v_str.split(",") if p.strip()})
            v_str = ",".join(parts)
        elif datatype == "model" and coord_precision >= 0 and k_lower in ("lat", "lon") and "," not in v_str:
            try:
                v_str = f"{round(float(v_str), coord_precision):.{coord_precision}f}"
            except ValueError:
                pass
        normalized.append((k_lower, v_str))

    raw_key = json.dumps(normalized, separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
    return f"{prefix}:{digest}"


def parse_coords(coords_str):
    """
    Parses coordinate inputs (string, float, int, list, tuple) into float or list of floats.

    Args:
        coords_str (Any): Comma-separated coordinate values, float/int, or list/tuple.

    Returns:
        float | list[float] | None: Parsed coordinate(s), or None if invalid/empty.
    """
    if coords_str is None:
        return None
    if isinstance(coords_str, (int, float)):
        return float(coords_str)
    if isinstance(coords_str, (list, tuple)):
        return [float(x) for x in coords_str]
    if isinstance(coords_str, str):
        if not coords_str.strip():
            return None
        try:
            parts = [x.strip() for x in coords_str.split(",") if x.strip()]
            if len(parts) == 1:
                return float(parts[0])
            return [float(x) for x in parts]
        except ValueError:
            return None
    return None
    

def to_list(x):
    """
    Converts numpy arrays to Python lists, replacing NaN/Inf values with None.

    Args:
        x (Any): Input value or numpy array.

    Returns:
        Any: Converted list with NaNs/Infs replaced by None, or original value if not ndarray.
    """
    if isinstance(x, np.ndarray):
        if np.issubdtype(x.dtype, np.floating):
            return np.where(~np.isfinite(x), None, x).tolist()
        return x.tolist()
    return x


def json_serializable(obj):
    """
    JSON serializer callback for non-standard data types (datetime, numpy arrays).

    Args:
        obj (Any): Object to be serialized.

    Returns:
        str | list: ISO string representation or list conversion.
    """
    if hasattr(obj, 'isoformat'):
        return obj.isoformat()
    if hasattr(obj, 'tolist'): # For numpy array/series

        return obj.tolist()
    return str(obj)


def ds_to_json(ds, datatype=None):
    """
    Serializes an Xarray Dataset or DataFrame into a JSON-compatible dictionary.

    Formats output differently depending on `datatype`:
    - 'model' or 'grid': Returns dimensions, coordinates, variables (dims, shape, data), and attributes.
    - 'obs': Converts Dataset to DataFrame and exports list of record dictionaries.

    Args:
        ds (xr.Dataset): Xarray dataset to serialize.
        datatype (str, optional): Type of dataset ('model', 'grid', or 'obs').

    Returns:
        dict | list[dict]: JSON-serializable dictionary representation of the dataset.
    """
    if datatype in ['model', 'grid']:
        dims = {
            dim: ds[dim].values.tolist()
            for dim in ds.dims
            if dim in ds.coords
        }

        coords = {}
        for c in ds.coords:
            if c not in ds.dims:
                val = ds[c].values
                if np.isscalar(val):
                    coords[c] = str(val)
                else:
                    coords[c] = to_list(val)

        variables = {}
        for var in ds.data_vars:
            da = ds[var]
            variables[var] = {
                "dims": da.dims,
                "shape": da.shape,
                "data": to_list(da.values)
            }

        attrs = {k: str(v) for k, v in ds.attrs.items()}

        json_array = {
            "dimensions": dims,
            "coordinates": coords,
            "variables": variables,
            "attributes": attrs
        }
    
    elif datatype == 'obs':
        df = ds.to_dataframe().reset_index()
        exclude_round_cols = {'imei', 'seqnumber'}
        for col in df.select_dtypes(include=['float', 'float32', 'float64']).columns:
            if col not in exclude_round_cols:
                df[col] = df[col].astype(np.float64).round(4)
        for col in df.select_dtypes(include=['datetime64', 'datetimetz']).columns:
            df[col] = df[col].dt.strftime('%Y-%m-%dT%H:%M:%S')
        # Replace NaN, NaT, and +/-Inf with None so JSON output is strictly valid (null, never NaN)
        df = df.replace([np.inf, -np.inf], np.nan)
        df = df.astype(object).where(pd.notna(df), None)
        json_array = df.to_dict(orient="records")

    return json_array