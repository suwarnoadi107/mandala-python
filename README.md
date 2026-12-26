# Mandala MetOcean Data Platform (Python Full-Stack)

[![CI](https://github.com/suwarnoadi107/mandala-python/actions/workflows/ci.yml/badge.svg)](https://github.com/suwarnoadi107/mandala-python/actions/workflows/ci.yml)
[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/suwarnoadi107/mandala-python)

A complete, self-contained **Python** geospatial & meteorological-oceanographic (**MetOcean**) platform combining:

1. **Frontend API Gateway (`frontend/`)** — Flask + Flask-JWT-Extended + AES-256-CBC encrypted SQLite RBAC (`users.db`) + Redis singleflight caching + Gzip compression + Python/JS SDKs + standalone Web Test App (`frontend/web_test_app/`).
2. **Backend Data Engine (`backend/`)** — Flask + Gunicorn + Xarray/Dask + Zarr v2 over S3-compatible storage + local disk chunk cache + multi-format export (NetCDF / CSV / Zarr Zip) + spatial extraction modes (`point`, `bbox`, `polygon`, `masking`, `trajectory`, `tracktime`).

> **Portfolio / Public Edition Notice:** All production credentials, private IP addresses, SSL private keys, user databases, and institutional infrastructure paths have been completely removed. This repository ships with a **one-command local demo stack (MinIO + synthetic Zarr v2 seeder + Redis + Backend + Frontend Gateway)** using safe demo defaults.

---

## Architecture

```mermaid
flowchart LR
    Client["Web Dashboard / Python SDK / Curl / Swagger UI"] --> FE["Frontend API Gateway (Flask + JWT + AES-256 RBAC :2008)"]
    FE -- "Cached Proxy + Singleflight + Var Validation" --> BE["Backend Data Engine (Flask + Xarray/Zarr :18450)"]
    FE -- "Response Cache (mandala_fe_*)" --> Redis["Redis 7"]
    BE -- "Response Cache / History / Async Jobs" --> Redis
    Seeder["demo-seeder (Python stdlib)"] -- "Seeds synthetic Zarr v2" --> MinIO["Local MinIO S3 (:19000 / :19001)"]
    BE -- "s3fs + Zarr v2 + Disk Chunk Cache" --> MinIO
    BE -- "Health CSVs" --> Health["backend/demo/sample_data_health/*.csv"]
```

---

## Repository Structure

```text
mandala-python/
├── backend/                # MetOcean Zarr/S3 Data Engine (Flask + Xarray + Dask)
│   ├── api.py
│   ├── api_routes/
│   ├── core/
│   ├── demo/               # Synthetic Zarr v2 seeder + sample health CSVs
│   ├── templates/
│   └── tests/
├── frontend/               # Authenticated API Gateway + SDKs + Demo Web App
│   ├── api.py              # Flask-JWT-Extended + AES-256-CBC SQLite + Redis Singleflight
│   ├── client.py           # Python SDK (MandalaAPIClient)
│   ├── mms_client.js       # Browser JS SDK + TypeScript definitions (mms_client.d.ts)
│   ├── web_test_app/       # Interactive RBAC Web UI (HTML/CSS/JS)
│   ├── prewarm_cache.py    # Coordinate-deduplicated Redis cache prewarmer
│   ├── watch_model_updates.py # Pull-based model runtime watcher for cache invalidation
│   └── tests/              # Pytest suite (API + Client SDK)
├── demo/
│   └── verify_fullstack.sh # End-to-end verification (Auth -> FE Gateway -> Backend -> MinIO)
├── docker-compose.yml      # Unified full-stack orchestration
├── .env.example            # Safe demo configuration template
└── README.md
```

---

## Quick Start (Full-Stack Local Demo)

No AWS credentials or TLS certificates required. One command launches MinIO, seeds synthetic Zarr v2 datasets for all 13 collections, starts Redis, boots the Backend Data Engine, and connects the Frontend API Gateway:

```bash
# Optional: customize ports, demo passwords, or external S3/WMS settings
cp .env.example .env

# Build and start the complete Python stack
docker compose up -d --build
```

Once healthy:
- **Frontend API Gateway**: `http://localhost:2008`
- **Frontend Swagger UI**: `http://localhost:2008/apidocs/`
- **Backend Data API (internal/direct)**: `http://localhost:18450` (`http://localhost:18450/apidocs/`)
- **MinIO Console**: `http://localhost:19001` (`minioadmin` / `minioadmin`, bucket `mandala-demo`)

*(Optional)* Enable Jaeger distributed tracing UI (`http://localhost:16687`):
```bash
docker compose --profile observability up -d
```

### Default Local Demo Accounts *(Change via `.env` before production!)*

| Username | Password | Role |
| :--- | :--- | :--- |
| `admin` | `demo-admin-pass` | `admin` |
| `super_admin` | `demo-superadmin-pass` | `super_admin` |
| `user` | `demo-user-pass` | `user` |

---

## End-to-End API Flow (cURL)

```bash
# 1. Obtain a Guest JWT token (or login via /API/auth/user-login)
TOKEN=$(curl -s -X POST http://localhost:2008/API/auth/guest-login \
  -H "Content-Type: application/json" \
  -d '{"client_id":"demo_cli"}' | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

# 2. Query Data Health Summary through the Gateway
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://localhost:2008/API/health/summary?format=json"

# 3. Inspect dataset metadata (Model & Observation)
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://localhost:2008/API/metadata1?datatype=model&dataname=inacawo_wrf_2d"

# 4. Query 2D model time series (cached in Redis + Zarr chunk cache)
D_M1=$(date -u -d "1 day ago" +%Y-%m-%d 2>/dev/null || date -u -v-1d +%Y-%m-%d)
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://localhost:2008/API/data?datatype=model&dataname=inacawo_wrf_2d&lat=-6.2&lon=106.85&var=TEMP_AIR_2M,RELHUM_2M&starttime=${D_M1}T00:00:00&endtime=${D_M1}T12:00:00"

# 5. Discover nearby stations & HF Radar around Sunda Strait
curl -s -H "Authorization: Bearer $TOKEN" \
  "http://localhost:2008/API/nearby-stations?lat=-5.90&lon=105.95&radius=50"

# 6. Download filtered slice as NetCDF
curl -s -H "Authorization: Bearer $TOKEN" -o sample_wave.nc \
  "http://localhost:2008/API/download?datatype=model&dataname=inawaves&lat=-6.2&lon=106.85&var=hs&starttime=${D_M1}T00:00:00&endtime=${D_M1}T06:00:00&format=netcdf"
```

### Interactive Demo Web App

```bash
python3 -m http.server 8080 --directory frontend/web_test_app
# Open http://localhost:8080 in your browser (connects automatically to http://localhost:2008)
```

---

## Verification & Automated Tests

```bash
# Run full-stack integration verification (Auth -> FE Gateway -> Backend -> MinIO)
bash demo/verify_fullstack.sh

# Run backend direct verification (25 checks)
bash backend/demo/verify_demo.sh

# Run backend unit tests
docker compose exec backend python -m unittest discover -s tests

# Run frontend gateway unit tests
docker compose exec frontend pytest
```

---

## Free Cloud Demo (GitHub Codespaces & GitHub Pages)

- **Run Full Stack in the Cloud (Free via GitHub Codespaces)**: Click the **Open in GitHub Codespaces** badge above, then run `docker compose up -d --build`. GitHub Codespaces automatically forwards ports `2008` (Frontend Swagger UI), `18450` (Backend), and `19001` (MinIO Console) to HTTPS preview URLs.
- **Automated CI (Free via GitHub Actions)**: Every push to `main` builds the Docker Compose stack, runs backend `unittest` + frontend `pytest`, and executes all end-to-end checks in `demo/verify_fullstack.sh`.
- **Static Web UI (Optional Free GitHub Pages)**: Trigger **Actions -> Deploy Web Test App to GitHub Pages** to publish `frontend/web_test_app/` on GitHub Pages.

---

## Documentation

- **Frontend Gateway**: [frontend/README.md](frontend/README.md) · [frontend/USER_MANUAL.md](frontend/USER_MANUAL.md) · [frontend/API_USAGE_GUIDE.md](frontend/API_USAGE_GUIDE.md)
- **Backend Engine**: [backend/README.md](backend/README.md) · [backend/USER_MANUAL.md](backend/USER_MANUAL.md)
- **Web Test App**: [frontend/web_test_app/README.md](frontend/web_test_app/README.md)
