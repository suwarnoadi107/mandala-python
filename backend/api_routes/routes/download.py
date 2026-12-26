"""
Download Blueprint Module.

Defines HTTP REST endpoint `/internal/download` for exporting model, grid, observation,
and weather radar datasets into downloadable binary/text formats (NetCDF `.nc`, CSV `.csv`, or Zarr Zip `.zarr.zip`).
"""

import io
import logging
import os
import tempfile
import threading
import time as time_module
import numpy as np
import pandas as pd
from flask import Blueprint, request, jsonify, send_file, after_this_request

from core.s3_utils import get_data
from core.error import render_error_response


download_bp = Blueprint('download_bp', __name__)

TEMP_FILE_PREFIX = "mandala_dl_"
DOWNLOAD_TEMP_DIR = os.getenv("DOWNLOAD_TEMP_DIR") or None
DOWNLOAD_TEMP_MAX_AGE_SEC = int(os.getenv("DOWNLOAD_TEMP_MAX_AGE_SEC", "1800"))
_STALE_CLEANUP_INTERVAL_SEC = 300.0
_stale_cleanup_lock = threading.Lock()
_last_stale_cleanup_ts = 0.0


def _safe_remove(path: str):
    if not path:
        return
    try:
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass


def _cleanup_stale_temp_files(force: bool = False):
    """
    Removes orphaned download temp files (e.g. left behind after worker SIGKILL/OOM)
    older than DOWNLOAD_TEMP_MAX_AGE_SEC. Throttled to avoid unnecessary directory scans.
    """
    global _last_stale_cleanup_ts
    now = time_module.time()
    if not force:
        with _stale_cleanup_lock:
            if (now - _last_stale_cleanup_ts) < _STALE_CLEANUP_INTERVAL_SEC:
                return
            _last_stale_cleanup_ts = now

    temp_dir = DOWNLOAD_TEMP_DIR or tempfile.gettempdir()
    if not os.path.isdir(temp_dir):
        return

    try:
        with os.scandir(temp_dir) as it:
            for entry in it:
                if not entry.name.startswith(TEMP_FILE_PREFIX) or not entry.is_file():
                    continue
                try:
                    age = now - entry.stat().st_mtime
                    if age > DOWNLOAD_TEMP_MAX_AGE_SEC:
                        os.remove(entry.path)
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
    except Exception:
        pass


def _send_temp_file(temp_path: str, mimetype: str, download_name: str):
    resp = send_file(temp_path, mimetype=mimetype, as_attachment=True, download_name=download_name)

    @after_this_request
    def _cleanup_after_request(response):
        _safe_remove(temp_path)
        return response

    resp.call_on_close(lambda: _safe_remove(temp_path))
    return resp

@download_bp.route("/internal/download", methods=["GET"])
def internal_api_download():
    """
    Download data model/grid/obs in NetCDF/CSV/Zarr format.

    Note: Data availability is constrained to the temporal resolution of available raw data.

    HTTP Query Parameters:

        datatype (str): Type of dataset ('model', 'obs', 'grid').
        dataname (str): Collection name (e.g. 'inacawo_wrf_2d', 'inawaves', 'bada').
        lat (str): Latitude coordinate(s).
        lon (str): Longitude coordinate(s).
        minlat (float): Minimum latitude boundary.
        maxlat (float): Maximum latitude boundary.
        minlon (float): Minimum longitude boundary.
        maxlon (float): Maximum longitude boundary.
        var (str): Comma-separated variable filter.
        level (str): Pressure/depth vertical level filter.
        time (str): Single timestamp query.
        starttime (str): Range start timestamp.
        endtime (str): Range end timestamp.
        bmkgid (str): BMKG station ID for observation data.
        mode (str): Spatial extraction mode ('static', 'vertical', 'trajectory').
        format (str): Output file format ('netcdf', 'csv', 'zarr'). Defaults to `.nc` (or `.csv` for obs).
        time_step (str): Time step interval.

    Returns:
        Response: Downloadable attachment file (NetCDF, CSV, or Zarr Zip archive).
    ---
    tags:
      - Data
    parameters:
      - name: datatype 
        in: query
        type: string
        required: true
        example: model, obs, grid
      - name: dataname
        in: query
        type: string
        required: true
        example: inacawo_wrf_2d, inawaves, bada, svp, vaws
      - name: lat
        in: query
        type: string
      - name: lon
        in: query
        type: string
      - name: minlat
        in: query
        type: number
      - name: maxlat
        in: query
        type: number
      - name: minlon
        in: query
        type: number
      - name: maxlon
        in: query
        type: number
      - name: var
        in: query
        type: string
      - name: level
        in: query
        type: string
      - name: time
        in: query
        type: string
      - name: starttime
        in: query
        type: string
      - name: endtime
        in: query
        type: string
      - name: bmkgid
        in: query
        type: string
      - name: mode
        in: query
        type: string
        required: false
      - name: format
        in: query
        type: string
        required: false
        example: netcdf, csv, zarr
      - name: time_step
        in: query
        type: string
        required: false
        example: 3, 6, 12, 3h, 6h, 12h
    responses:
      200:
        description: File downloaded successfully
      500:
        description: Error
    """
    temp_path = None
    cleanup_attached = False
    try:
        _cleanup_stale_temp_files()

        datatype = (request.args.get("datatype", type=str) or "").strip().lower()
        dataname = (request.args.get("dataname", type=str) or "").strip()
        lat = request.args.get("lat")
        lon = request.args.get("lon")
        minlat = request.args.get("minlat", type=float)
        maxlat = request.args.get("maxlat", type=float)
        minlon = request.args.get("minlon", type=float)
        maxlon = request.args.get("maxlon", type=float)
        var = request.args.get("var")
        level = request.args.get("level")
        time = request.args.get("time", type=str)
        starttime = request.args.get("starttime", type=str)
        endtime = request.args.get("endtime", type=str)
        bmkgid = request.args.get("bmkgid", type=str)
        mode = request.args.get("mode", type=str)
        data_format = (request.args.get("format", type=str) or "").lower()
        time_step = request.args.get("time_step") or request.args.get("step_time")

        if datatype in ['weather_radar']:
            return render_error_response(400, "Bad Request", message="Datatype 'weather_radar' from local drive is not supported or disabled.")
        
        ds = get_data(datatype=datatype, dataname=dataname, 
                      minlat=minlat, maxlat=maxlat, minlon=minlon, maxlon=maxlon, 
                      lat=lat, lon=lon, var=var, level=level, 
                      time=time, starttime=starttime, endtime=endtime, time_step=time_step,
                      bmkgid=bmkgid, mode=mode)
    
        file_name = f"datatype_{datatype}ANDdataname_{dataname}ANDtime_{time}ANDstarttime_{starttime}ANDendtime_{endtime}ANDlat_{lat}ANDlon_{lon}ANDminlat_{minlat}ANDmaxlat_{maxlat}ANDminlon_{minlon}ANDmaxlon_{maxlon}ANDvar_{var}ANDlevel_{level}"
    
        if data_format == 'zarr':
            import zarr
            temp_file = tempfile.NamedTemporaryFile(
                prefix=TEMP_FILE_PREFIX, suffix='.zarr.zip', dir=DOWNLOAD_TEMP_DIR, delete=False
            )
            temp_path = temp_file.name
            temp_file.close()

            zip_store_cls = getattr(zarr, "ZipStore", None) or zarr.storage.ZipStore
            store = zip_store_cls(temp_path, mode='w')
            try:
                ds.to_zarr(store, zarr_format=2) if hasattr(zarr, "storage") and hasattr(zarr.storage, "ZipStore") else ds.to_zarr(store)
            finally:
                store.close()

            resp = _send_temp_file(temp_path, "application/zip", f"{file_name}.zarr.zip")
            cleanup_attached = True
            return resp
            
        elif data_format == 'csv' or (data_format is None or not data_format and datatype == "obs"):
            df = ds.to_dataframe().reset_index()
            if datatype == "obs":
                exclude_round_cols = {'imei', 'seqnumber'}
                for col in df.select_dtypes(include=['float', 'float32', 'float64']).columns:
                    if col not in exclude_round_cols:
                        df[col] = df[col].astype(np.float64).round(4)
            temp_file = tempfile.NamedTemporaryFile(
                prefix=TEMP_FILE_PREFIX, suffix='.csv', dir=DOWNLOAD_TEMP_DIR,
                delete=False, mode='w', encoding='utf-8'
            )
            temp_path = temp_file.name
            try:
                df.to_csv(temp_file, index=False)
            finally:
                temp_file.close()

            obs_name = f"datatype_{datatype}ANDdataname_{dataname}ANDtime_{time}ANDstarttime_{starttime}ANDendtime_{endtime}ANDvar_{var}ANDlevel_{level}ANDbmkgid_{bmkgid}"
            resp = _send_temp_file(temp_path, "text/csv", f"{obs_name}.csv")
            cleanup_attached = True
            return resp

        else:
            exclude_float32_vars = {
                'lat', 'lon', 'latitude', 'longitude', 'level', 'depth', 'distance',
                'imei', 'seqnumber'
            }
            exclude_round_vars = {'imei', 'seqnumber'}
            for var_ in list(ds.data_vars):
                if datatype == "obs" and var_ not in exclude_round_vars and np.issubdtype(ds[var_].dtype, np.floating):
                    attrs_backup = dict(ds[var_].attrs)
                    ds[var_] = ds[var_].round(4)
                    ds[var_].attrs = attrs_backup
                if var_ not in exclude_float32_vars and ds[var_].dtype == np.float64:
                    ds[var_] = ds[var_].astype(np.float32, keep_attrs=True)

            for var_ in ds.variables:
                if '_FillValue' in ds[var_].attrs and pd.isna(ds[var_].attrs['_FillValue']):
                    del ds[var_].attrs['_FillValue']
                if '_FillValue' in ds[var_].encoding and pd.isna(ds[var_].encoding['_FillValue']):
                    del ds[var_].encoding['_FillValue']
                for zkey in ('compressor', 'filters', 'chunks', 'preferred_chunks'):
                    ds[var_].encoding.pop(zkey, None)

            nc_encoding = {
                var_: {'zlib': True, 'complevel': 1}
                for var_ in ds.data_vars
                if ds[var_].dtype.kind not in ('U', 'O')
            }

            temp_file = tempfile.NamedTemporaryFile(
                prefix=TEMP_FILE_PREFIX, suffix='.nc', dir=DOWNLOAD_TEMP_DIR, delete=False
            )
            temp_path = temp_file.name
            temp_file.close()

            ds.to_netcdf(temp_path, encoding=nc_encoding)

            resp = _send_temp_file(temp_path, "application/x-netcdf", f"{file_name}.nc")
            cleanup_attached = True
            return resp

    except ValueError as ve:
        return render_error_response(404, "Data Not Found", message="Data is unavailable or parameter is not valid.", details=str(ve))
    except Exception as e:
        logging.error(f"Internal Server Error in /internal/download: {e}", exc_info=True)
        return render_error_response(500, "Internal Server Error", message="An unexpected error occurred while processing your request.", details=str(e))
    finally:
        if temp_path and not cleanup_attached:
            _safe_remove(temp_path)