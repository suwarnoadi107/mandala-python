# Mandala Data API (Python / Flask)

A high-throughput geospatial & meteorological-oceanographic (**MetOcean**) data API built with **Python, Flask, Xarray/Dask, Zarr, and S3-compatible object storage**. It serves chunked multidimensional climate/ocean model outputs, HF Radar surface current grids, and marine observation time series with spatial extraction modes, multi-format export, multi-layer caching, and OpenAPI/Swagger documentation.

> **Portfolio / Public Edition Notice:** All production credentials, private endpoints, and institutional infrastructure paths have been removed. This repository ships with a **self-contained local demo stack (MinIO + synthetic Zarr v2 seeder + sample health CSVs)** so you can run and test every endpoint locally in one command without external AWS credentials.

---

## Architecture

```mermaid
flowchart LR
    Client["Client / Curl / Swagger UI"] --> API["Flask + Gunicorn API (:18450)"]
    Seeder["demo-seeder (Python stdlib)"] -- "Seeds synthetic Zarr v2 + .zcollection" --> MinIO["Local MinIO S3 (:19000 / :19001)"]
    API -- "s3fs + Zarr v2 + Disk Chunk Cache" --> MinIO
    API -- "Response Cache / Singleflight / History / Async Jobs" --> Redis["Redis 7"]
    API -- "Health CSVs" --> Health["demo/sample_data_health/*.csv"]
```

## Key Features

- **Flexible Multidimensional Querying (`/internal/data`)**:
  - **Models (`model`)**: 2D/3D atmospheric & ocean forecast models (`inacawo_wrf_2d`, `inacawo_wrf_3d`, `inacawo_ocean_2d`, `inacawo_ocean_3d`, `inawaves`, `inaflows`).
  - **HF Radar Grids (`grid`)**: High-frequency ocean current radar grids (`bada`, `sega`).
  - **Observations (`obs`)**: Maritime automatic weather stations, vessel stations, drifter buoys, and profiling floats (`maws`, `vaws`, `svp`, `arvor_i`, `arvor_c`) with automated QC-based `status_data` evaluation.
- **Spatial Extraction Modes**: Single point (nearest), bounding box (`minlat`/`maxlat`/`minlon`/`maxlon`), line transect averaging, cosine-weighted polygon averaging, `mode=masking` (polygon clip), `mode=trajectory` (cross-section with Haversine cumulative distance), and `mode=tracktime` (4D moving-object interpolation).
- **Multi-Format Data Export (`/internal/download`)**: Export filtered slices directly to **NetCDF (`.nc`)**, **CSV (`.csv`)**, or **Zarr archive (`.zarr.zip`)**.
- **Spatial Nearby Discovery (`/internal/nearby-stations`)**: Haversine point & radar bounding-box edge-distance search (latest catalog and historical trajectory modes).
- **Performance & Reliability**:
  - Cross-worker local disk Zarr chunk cache with TTL, bounded LRU eviction, and per-chunk singleflight locking.
  - Redis response caching with singleflight stampede protection, chunked JSON streaming (`stream=true`), and asynchronous background jobs (`async=true`).
  - Built-in Swagger UI (`/apidocs/`), request history dashboard (`/history`), data health endpoints (`/health/*`), HTTP compression, and optional OpenTelemetry/Jaeger tracing.

---

## Quick Start (Local Demo with Dummy Data)

No AWS account or external credentials required. Docker Compose automatically launches **MinIO (local S3)**, seeds **synthetic Zarr v2 datasets** for all 13 collections, starts **Redis**, and boots the API:

```bash
# Optional: copy .env.example to .env if you want to customize ports or S3 settings
cp .env.example .env

# Build and start the full local demo stack
docker compose up -d --build
```

Once healthy (usually ~15–20 seconds after build):
- **API Base URL**: `http://localhost:18450`
- **Swagger UI**: `http://localhost:18450/apidocs/`
- **Request History Dashboard**: `http://localhost:18450/history`
- **MinIO Console**: `http://localhost:19001` (`minioadmin` / `minioadmin`, bucket `mandala-demo`)

*(Optional)* Enable Jaeger distributed tracing UI (`http://localhost:16687`):
```bash
docker compose --profile observability up -d
```

---

## Example API Requests

```bash
# 1. Service liveness & Data Health summary
curl -s http://localhost:18450/health
curl -s "http://localhost:18450/health/summary?format=json"

# 2. Dataset metadata (Zarr inspection & .zcollection descriptor)
curl -s "http://localhost:18450/internal/metadata1?datatype=model&dataname=inacawo_wrf_2d"
curl -s "http://localhost:18450/internal/metadata2?datatype=obs&dataname=maws"

# 3. Nearby stations & HF Radar around Sunda Strait (50 km radius)
curl -s "http://localhost:18450/internal/nearby-stations?lat=-5.90&lon=105.95&radius=50"

# 4. Query 2D model time series at a coordinate (yesterday)
D_M1=$(date -u -d "1 day ago" +%Y-%m-%d 2>/dev/null || date -u -v-1d +%Y-%m-%d)
curl -s "http://localhost:18450/internal/data?datatype=model&dataname=inacawo_wrf_2d&lat=-6.2&lon=106.85&var=TEMP_AIR_2M,RELHUM_2M&starttime=${D_M1}T00:00:00&endtime=${D_M1}T12:00:00"

# 5. Query 3D model at a specific pressure level (100000 Pa)
curl -s "http://localhost:18450/internal/data?datatype=model&dataname=inacawo_wrf_3d&lat=-6.2&lon=106.85&var=TEMP_AIR&level=100000&starttime=${D_M1}T00:00:00&endtime=${D_M1}T12:00:00"

# 6. Query maritime observation records (with auto-computed status_data)
curl -s "http://localhost:18450/internal/data?datatype=obs&dataname=maws&starttime=${D_M1}T00:00:00&endtime=${D_M1}T06:00:00"

# 7. Download filtered slice as NetCDF / CSV / Zarr Zip
curl -s -o sample_wave.nc "http://localhost:18450/internal/download?datatype=model&dataname=inawaves&lat=-6.2&lon=106.85&var=hs&starttime=${D_M1}T00:00:00&endtime=${D_M1}T06:00:00&format=netcdf"
curl -s -o sample_maws.csv "http://localhost:18450/internal/download?datatype=obs&dataname=maws&starttime=${D_M1}T00:00:00&endtime=${D_M1}T06:00:00&format=csv"
```

---

## Verification & Testing

```bash
# Run end-to-end verification against the local demo stack (25 checks)
bash demo/verify_demo.sh

# Run Python unit test suite inside the API container
docker compose exec flask-app python -m unittest discover -s tests
```

---

## Connecting to Your Own AWS S3 / S3-Compatible Storage

To connect to your own S3 datalake instead of the local MinIO demo:
1. Copy `.env.example` to `.env` (`.env` is gitignored).
2. Configure `S3_ENDPOINT`, `S3_BUCKET`, `S3_REGION`, `S3_KEY_API`, and `S3_SECRET_API` with your private credentials.
3. Optionally mount TLS certificates and set `TLS_CERT_PATH` and `TLS_KEY_PATH` to enable HTTPS automatically.

See [USER_MANUAL.md](USER_MANUAL.md) for full API reference documentation.
