"""
Metadata Blueprint Module.

Defines REST endpoints `/internal/metadata1` and `/internal/metadata2` for retrieving dataset metadata,
spatial/temporal ranges, available station IDs, and raw `.zcollection` configuration descriptors.
"""

import os
import json
import math
import datetime
from flask import Blueprint, request, jsonify, current_app
from core.app import cache
from core.helpers import build_cache_key
from core.nearby import (
    get_or_build_station_catalog,
    parse_timestamp_ns,
    query_nearby_from_catalog,
    query_nearby_historical,
)
from core.s3_utils import get_metadata, config_s3, get_s3_bucket
from core.error import render_error_response

metadata_bp = Blueprint('metadata_bp', __name__)
METADATA_CACHE_TTL = int(os.getenv("METADATA_CACHE_TTL", "600"))


def _is_meta_cache_enabled() -> bool:
    if current_app.config.get("TESTING") and not current_app.config.get("CACHE_IN_TESTING"):
        return False
    return str(os.getenv("DISABLE_METADATA_CACHE", "false")).lower() not in ("true", "1", "yes")

@metadata_bp.route("/internal/metadata1", methods=["GET"])
def internal_api_metadata1():
    """
    Get metadata for a specific dataset.

    HTTP Query Parameters:
        datatype (str): Dataset category ('model', 'obs', 'grid').
        dataname (str): Collection name (e.g. 'inacawo_wrf_2d', 'inawaves', 'bada', 'svp').
        bmkgid (str, optional): BMKG station ID filter for observation data.

    Returns:
        Response: JSON response containing metadata (variables, spatial bounds, time coverage).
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
      - name : bmkgid
        in: query
        type: string
        example: 96017 (OPTIONAL, if you want to filter by BMKG station ID, only applicable for obs data)
    responses:
      200:
        description: Metadata successfully retrieved
      500:
        description: Error
    """
    datatype = request.args.get("datatype", type=str, default="").lower()
    dataname = request.args.get("dataname", type=str)
    bmkgid = request.args.get("bmkgid", type=str)

    if datatype in ['weather_radar']:
        return render_error_response(400, "Bad Request", message="Datatype 'weather_radar' from local drive is not supported or disabled.")

    use_cache = _is_meta_cache_enabled()
    cache_key = build_cache_key("meta1", {"datatype": datatype, "dataname": dataname, "bmkgid": bmkgid}) if use_cache else None

    if use_cache:
        try:
            cached = cache.get(cache_key)
            if cached is not None:
                resp = jsonify(cached)
                resp.headers["X-Cache"] = "HIT"
                return resp
        except Exception:
            pass

    try:
        result = get_metadata(datatype=datatype, dataname=dataname, bmkgid=bmkgid)
        if result is None:
            return jsonify({
                "error": "metadata_not_found",
                "message": f"Metadata tidak ditemukan untuk datatype='{datatype}', dataname='{dataname}'."
            }), 404
        if use_cache and cache_key:
            try:
                cache.set(cache_key, result, timeout=METADATA_CACHE_TTL)
            except Exception:
                pass
        resp = jsonify(result)
        resp.headers["X-Cache"] = "MISS" if use_cache else "BYPASS"
        return resp
    except ValueError as ve:
        return render_error_response(404, "Data Not Found", message=str(ve))
    except Exception as e:
        return render_error_response(500, "Internal Server Error", message=str(e))

@metadata_bp.route("/internal/metadata2", methods=["GET"])
def internal_api_metadata2():
    """
    Get raw .zcollection metadata for a specific dataset.

    HTTP Query Parameters:
        datatype (str): Dataset category ('model', 'obs', 'grid').
        dataname (str): Collection dataset name (e.g. 'inacawo_wrf_2d', 'inawaves', 'bada').

    Returns:
        Response: JSON response containing .zcollection contents.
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
    responses:
      200:
        description: Metadata successfully retrieved

      500:
        description: Error
    """
    datatype = (request.args.get("datatype", type=str) or "").strip().lower()
    dataname = (request.args.get("dataname", type=str) or "").strip()

    if datatype in ['weather_radar']:
        return render_error_response(400, "Bad Request", message="Datatype 'weather_radar' from local drive is not supported or disabled.")

    use_cache = _is_meta_cache_enabled()
    cache_key = build_cache_key("meta2", {"datatype": datatype, "dataname": dataname}) if use_cache else None

    if use_cache:
        try:
            cached = cache.get(cache_key)
            if cached is not None:
                resp = jsonify(cached)
                resp.headers["X-Cache"] = "HIT"
                return resp
        except Exception:
            pass

    try:  
        fs = config_s3()
        bucket = get_s3_bucket()
        if datatype in ['model', 'obs']:
            root_path = f"{bucket}/datalake/{datatype}/collections/{dataname}/.zcollection"
        elif datatype == 'grid':
            root_path = f"{bucket}/datalake/{datatype}/collections/radar/{dataname}/.zcollection"
          
        metadata = json.loads(fs.cat(root_path))
        if datatype == 'obs' and dataname.lower() in ['maws', 'vaws', 'svp', 'arvor_i', 'arvor_c']:
            dataset_obj = metadata.get('dataset', {})
            if isinstance(dataset_obj, dict) and 'variables' in dataset_obj:
                existing_vars = [v.get('name') for v in dataset_obj['variables'] if isinstance(v, dict)]
                if 'status_data' not in existing_vars:
                    dataset_obj['variables'].append({
                        "name": "status_data",
                        "dimensions": ["dat"],
                        "dtype": "<U15",
                        "comment": "Calculated status data"
                    })
        if use_cache and cache_key:
            try:
                cache.set(cache_key, metadata, timeout=METADATA_CACHE_TTL)
            except Exception:
                pass
        resp = jsonify(metadata)
        resp.headers["X-Cache"] = "MISS" if use_cache else "BYPASS"
        return resp
    except Exception as e:
        return render_error_response(500, "Internal Server Error", message=str(e))


def _parse_nearby_params(args):
    lat_raw = (args.get("lat") or "").strip()
    lon_raw = (args.get("lon") or "").strip()
    if not lat_raw:
        return None, "Parameter 'lat' is required."
    if not lon_raw:
        return None, "Parameter 'lon' is required."

    try:
        lat = float(lat_raw)
    except ValueError:
        return None, f"Invalid 'lat' value: '{lat_raw}'"
    try:
        lon = float(lon_raw)
    except ValueError:
        return None, f"Invalid 'lon' value: '{lon_raw}'"

    if not math.isfinite(lat) or not (-90.0 <= lat <= 90.0):
        return None, "Parameter 'lat' must be between -90 and 90."
    if not math.isfinite(lon) or not (-180.0 <= lon <= 180.0):
        return None, "Parameter 'lon' must be between -180 and 180."

    radius_raw = (args.get("radius") or args.get("radius_km") or "").strip()
    if radius_raw:
        try:
            radius_km = float(radius_raw)
        except ValueError:
            return None, f"Invalid 'radius' value: '{radius_raw}'"
    else:
        radius_km = 10.0

    if not math.isfinite(radius_km) or radius_km <= 0.0:
        return None, "Parameter 'radius' must be a positive number (in km)."

    types_raw = (args.get("types") or "").strip()
    if not types_raw:
        include_obs, include_grid = True, True
    else:
        include_obs, include_grid = False, False
        for tok in (p.strip().lower() for p in types_raw.split(",")):
            if not tok:
                continue
            if tok == "obs":
                include_obs = True
            elif tok == "grid":
                include_grid = True
            else:
                return None, f"Invalid type '{tok}' in 'types'. Allowed values: obs, grid."
        if not include_obs and not include_grid:
            return None, "Parameter 'types' must include at least 'obs' or 'grid'."

    stations_raw = (args.get("stations") or "").strip()
    station_filters = (
        {p.strip().lower() for p in stations_raw.split(",") if p.strip()}
        if stations_raw
        else None
    )
    if station_filters is not None and not station_filters:
        station_filters = None

    max_age_raw = (args.get("max_age_days") or "").strip()
    if max_age_raw:
        try:
            max_age_days = float(max_age_raw)
        except ValueError:
            return None, f"Invalid 'max_age_days' value: '{max_age_raw}'"
        if not math.isfinite(max_age_days) or max_age_days < 0.0:
            return None, "Parameter 'max_age_days' must be a non-negative number."
    else:
        max_age_days = None

    starttime = (args.get("starttime") or "").strip() or None
    endtime = (args.get("endtime") or "").strip() or None
    start_ns, end_ns = None, None
    if starttime or endtime:
        if not (starttime and endtime):
            return None, "Parameters 'starttime' and 'endtime' must both be provided together."
        start_ns = parse_timestamp_ns(starttime)
        if start_ns is None:
            return None, f"Invalid 'starttime' format: '{starttime}'"
        end_ns = parse_timestamp_ns(endtime)
        if end_ns is None:
            return None, f"Invalid 'endtime' format: '{endtime}'"
        if start_ns > end_ns:
            return None, "Parameter 'starttime' must be earlier than or equal to 'endtime'."

    return {
        "lat": lat,
        "lon": lon,
        "radius_km": radius_km,
        "include_obs": include_obs,
        "include_grid": include_grid,
        "station_filters": station_filters,
        "max_age_days": max_age_days,
        "starttime": starttime,
        "endtime": endtime,
        "start_ns": start_ns,
        "end_ns": end_ns,
    }, None


@metadata_bp.route("/internal/nearby-stations", methods=["GET"])
def internal_api_nearby_stations():
    """
    Find nearby observation stations (MAWS, VAWS, SVP, Arvor I, Arvor C) and HF Radar grids
    within a given radius (in km) of a map coordinate point.
    ---
    tags:
      - Data
    parameters:
      - name: lat
        in: query
        type: number
        required: true
        description: Target latitude (-90 to 90)
        example: -5.85
      - name: lon
        in: query
        type: number
        required: true
        description: Target longitude (-180 to 180)
        example: 105.95
      - name: radius
        in: query
        type: number
        required: false
        default: 10
        description: Search radius in km (e.g. 1, 5, 10, or custom positive number; alias radius_km)
      - name: types
        in: query
        type: string
        required: false
        default: obs,grid
        description: Comma-separated types to include ('obs', 'grid')
      - name: stations
        in: query
        type: string
        required: false
        description: Optional comma-separated filter (e.g. maws,vaws,svp,arvor_i,arvor_c,hf_radar,bada,sega)
      - name: max_age_days
        in: query
        type: number
        required: false
        description: Optional max age in days for latest mode
      - name: starttime
        in: query
        type: string
        required: false
        description: Optional ISO-8601 start time (paired with endtime) for historical trajectory radius search
      - name: endtime
        in: query
        type: string
        required: false
        description: Optional ISO-8601 end time (paired with starttime) for historical trajectory radius search
    responses:
      200:
        description: Nearby stations and HF Radar grids within radius
      400:
        description: Invalid query parameters
      500:
        description: Error
    """
    params, err_msg = _parse_nearby_params(request.args)
    if err_msg is not None:
        return render_error_response(400, "Bad Request", message=err_msg)

    use_cache = _is_meta_cache_enabled()

    try:
        # Historical / trajectory mode when starttime & endtime are provided
        if params["start_ns"] is not None and params["end_ns"] is not None:
            hist_cache_key = None
            if use_cache:
                hist_cache_key = build_cache_key(
                    "nearby_hist",
                    {
                        "lat": f"{params['lat']:.4f}",
                        "lon": f"{params['lon']:.4f}",
                        "radius": f"{params['radius_km']:.3f}",
                        "types": f"{params['include_obs']},{params['include_grid']}",
                        "stations": (
                            ",".join(sorted(params["station_filters"]))
                            if params["station_filters"]
                            else None
                        ),
                        "starttime": params["starttime"],
                        "endtime": params["endtime"],
                    },
                )
                try:
                    cached = cache.get(hist_cache_key)
                    if cached is not None:
                        resp = jsonify(cached)
                        resp.headers["X-Cache"] = "HIT"
                        return resp
                except Exception:
                    pass

            result = query_nearby_historical(
                lat=params["lat"],
                lon=params["lon"],
                radius_km=params["radius_km"],
                starttime=params["starttime"],
                endtime=params["endtime"],
                start_ns=params["start_ns"],
                end_ns=params["end_ns"],
                include_obs=params["include_obs"],
                include_grid=params["include_grid"],
                station_filters=params["station_filters"],
            )
            if use_cache and hist_cache_key:
                try:
                    cache.set(hist_cache_key, result, timeout=METADATA_CACHE_TTL)
                except Exception:
                    pass
            resp = jsonify(result)
            resp.headers["X-Cache"] = "MISS" if use_cache else "BYPASS"
            return resp

        # Default mode: latest valid position from cached station catalog
        catalog, cache_status = get_or_build_station_catalog(
            flask_cache=cache if use_cache else None,
            use_cache=use_cache,
            ttl=METADATA_CACHE_TTL,
        )
        result = query_nearby_from_catalog(
            catalog=catalog,
            lat=params["lat"],
            lon=params["lon"],
            radius_km=params["radius_km"],
            include_obs=params["include_obs"],
            include_grid=params["include_grid"],
            station_filters=params["station_filters"],
            max_age_days=params["max_age_days"],
        )
        resp = jsonify(result)
        resp.headers["X-Cache"] = cache_status
        return resp
    except Exception as e:
        return render_error_response(500, "Internal Server Error", message=str(e))

 