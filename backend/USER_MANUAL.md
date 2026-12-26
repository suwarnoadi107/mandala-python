# User Manual — Mandala Data API (`mandala_backend`)

Panduan lengkap penggunaan **Mandala Data API** untuk mengakses, memfilter, mengunduh, dan memantau data jangka panjang (Model Numerik Cuaca/Laut, Observasi Stasiun/Instrumen, HF Radar, Radar Cuaca, dan Satelit Himawari).

---

## Daftar Isi

1. [Gambaran Umum](#1-gambaran-umum)
2. [Informasi Koneksi & Akses Cepat](#2-informasi-koneksi--akses-cepat)
3. [Katalog Dataset yang Didukung](#3-katalog-dataset-yang-didukung)
4. [Referensi Endpoint API](#4-referensi-endpoint-api)
   - [4.1 Pengambilan Data (`/internal/data`)](#41-pengambilan-data-internaldata)
   - [4.2 Asynchronous Jobs (`/internal/data/jobs/<job_id>`)](#42-asynchronous-jobs-internaldatajobsjob_id)
   - [4.3 Unduh Data (`/internal/download`)](#43-unduh-data-internaldownload)
   - [4.4 Metadata Dataset (`/internal/metadata1` & `/internal/metadata2`)](#44-metadata-dataset-internalmetadata1--internalmetadata2)
   - [4.5 Health Check & Data Health Monitoring (`/health/...`)](#45-health-check--data-health-monitoring-health)
   - [4.6 Manajemen Cache (`/internal/cache/...`)](#46-manajemen-cache-internalcache)
   - [4.7 Riwayat Permintaan (`/history` & `/internal/history`)](#47-riwayat-permintaan-history--internalhistory)
   - [4.8 Custom API Endpoint (`/api/backend-endpoint`)](#48-custom-api-endpoint-apibackend-endpoint)
5. [Mode Ekstraksi Spasial (`mode`)](#5-mode-ekstraksi-spasial-mode)
6. [Header Respons, Caching & Performa](#6-header-respons-caching--performa)
7. [Penanganan Error & Kode Status HTTP](#7-penanganan-error--kode-status-http)
8. [Contoh Penggunaan (`curl` & Python)](#8-contoh-penggunaan-curl--python)
9. [Panduan Operasional & Deployment (Admin)](#9-panduan-operasional--deployment-admin)

---

## 1. Gambaran Umum

**Mandala Data API** adalah layanan backend berbasis Python (Flask + Gunicorn) yang membaca dataset Zarr dari penyimpanan objek S3-compatible (dikonfigurasi via `S3_BUCKET`, default `mandala-demo`) menggunakan Xarray/Dask serta data kesehatan dataset dari file CSV lokal.

Fitur utama:
- **Query Data Fleksibel**: Filter waktu (titik waktu tunggal, daftar waktu, rentang waktu, *time step* kelipatan jam), variabel, level vertikal/kedalaman, stasiun BMKG, titik koordinat, *bounding box*, garis, poligon, *masking*, *trajectory*, hingga *tracktime*.
- **Ekspor Multi-Format**: JSON (termasuk *streaming* dan *async background job*), NetCDF (`.nc`), CSV (`.csv`), dan arsip Zarr (`.zarr.zip`).
- **Monitoring Kesehatan Data**: Endpoint status pembaruan data model, observasi, radar, dan satelit dalam format tabel teks bersih, HTML, maupun JSON.
- **Optimasi Performa**: Multi-layer caching (Redis Response Cache, Zarr Metadata TTL Cache, Shared Disk Zarr Chunk Cache), proteksi *cache stampede* (*singleflight*), kompresi HTTP (Gzip/Brotli/Zstd), serta observabilitas OpenTelemetry/Jaeger.

---

## 2. Informasi Koneksi & Akses Cepat

| Item | Nilai Default |
|---|---|
| **Base URL (HTTPS/Produksi)** | `https://<host>:8448` *(aktif otomatis jika sertifikat SSL tersedia)* |
| **Base URL (HTTP/Lokal)** | `http://127.0.0.1:8448` |
| **Swagger UI (Dokumentasi Interaktif)** | `GET /apidocs/` |
| **Dashboard Riwayat Request** | `GET /history` atau `GET /internal/history` |
| **Health Check Layanan** | `GET /health` |
| **CORS** | Aktif untuk seluruh origin (`flask-cors`) |
| **Autentikasi** | Tidak ada autentikasi di layer Flask backend (layanan bersifat internal; akses eksternal umumnya melalui API gateway/frontend). |

> **Catatan SSL Self-Signed:** Jika menggunakan `curl` ke endpoint HTTPS internal dengan sertifikat *self-signed*, tambahkan opsi `-k`.

---

## 3. Katalog Dataset yang Didukung

Parameter `datatype` dan `dataname` digunakan pada endpoint `/internal/data`, `/internal/download`, `/internal/metadata1`, dan `/internal/metadata2`.

### 3.1 `datatype=model` (Model Numerik Cuaca & Laut — Partisi Harian)

| `dataname` | Deskripsi | Rentang Lintang (`lat`) | Rentang Bujur (`lon`) | Level Vertikal (`level`) | Awal Data (`starttime`) |
|---|---|---|---|---|---|
| `inacawo_wrf_2d` | Atmosfer WRF 2D | `-15` s.d. `15` | `90` s.d. `145` | — | `2024-01-18T12:00:00` |
| `inacawo_wrf_3d` | Atmosfer WRF 3D | `-15` s.d. `15` | `90` s.d. `145` | 20 level tekanan (Pa): `100000` s.d. `5000` (interval `5000`) | `2024-01-18T12:00:00` |
| `inacawo_ocean_2d` | Laut 2D | `-15` s.d. `15` | `90` s.d. `145` | — | `2024-01-18T12:00:00` |
| `inacawo_ocean_3d` | Laut 3D | `-15` s.d. `15` | `90` s.d. `145` | 23 level kedalaman (m): `0, -5, -10, -15, -20, -30, -40, -50, -75, -100, -125, -150, -200, -250, -300, -400, -500, -600, -800, -1000, -1200, -1500, -2000` | `2024-01-18T12:00:00` |
| `inawaves` | Gelombang Laut | `-15` s.d. `15` | `90` s.d. `145` | — | `2024-10-17T12:00:00` |
| `inaflows` | Arus Laut | `-16` s.d. `20` | `80` s.d. `154.959961` | 6 level kedalaman (m): `0, 10, 25, 50, 100, 250` | `2024-10-18T12:00:00` |

### 3.2 `datatype=grid` (HF Radar Kelautan — Partisi Bulanan)

| `dataname` | Deskripsi | Rentang Lintang (`lat`) | Rentang Bujur (`lon`) |
|---|---|---|---|
| `bada` | HF Radar Bada | `-6.0045` s.d. `-5.7151` | `105.7273` s.d. `105.9982` |
| `sega` | HF Radar Sega | `-8.7734` s.d. `-8.4389` | `115.4486` s.d. `115.7938` |

### 3.3 `datatype=obs` (Observasi Stasiun / Instrumen — Partisi Tahunan)

| `dataname` | Deskripsi | Awal Data (`starttime`) | Logika Otomatis Kolom `status_data` |
|---|---|---|---|
| `svp` | Surface Velocity Program Drifter | `2022-02-22T08:00:00` | `"good speed"` (`spd > 0`), `"bad speed"`, atau `"no speed"` |
| `vaws` | Vessel Automatic Weather Station | `2000-01-01T01:00:00` | Evaluasi QC: `"good data"` (semua `1`), `"no data"` (semua `9`), `"bad data"` (ada selain `1`/`9`), atau `"missing data"` |
| `maws` | Marine Automatic Weather Station | `2022-04-25T09:40:00` | Sama seperti `vaws` berdasarkan 22 variabel QC MAWS |
| `arvor_i` | Argo Float Arvor-I | `2022-02-25T08:29:21` | `"good position"` (`lon_QC == 1` & `lat_QC == 1`), `"bad position"`, atau `"unknown position"` |
| `arvor_c` | Argo Float Arvor-C | `2022-02-24T00:00:00` | Sama seperti `arvor_i` |

> **Catatan Data `obs`:**
> - Nilai bertipe float otomatis dibulatkan ke **4 angka desimal** (kecuali kolom `imei` dan `seqnumber`).
> - Kolom `bmkg_id`, `lon`, `lat`, `time`, dan `status_data` otomatis dipertahankan saat parameter `var` digunakan.
> - Jika query `obs` pada koleksi yang dikenal tidak menemukan data pada rentang waktu/filter yang diminta, `/internal/data` mengembalikan array kosong `[]` dengan status HTTP `200`.

### 3.4 `datatype=weather_radar` (Dinonaktifkan)
Penggunaan `datatype=weather_radar` pada `/internal/data`, `/internal/download`, `/internal/metadata1`, dan `/internal/metadata2` telah **dinonaktifkan** dan akan mengembalikan HTTP `400 Bad Request`. Namun, status kesehatan Radar Cuaca tetap dapat dipantau melalui `GET /health/radar/weather`.

---

## 4. Referensi Endpoint API

### 4.1 Pengambilan Data (`GET /internal/data`)

Mengambil data `model`, `grid`, atau `obs` dalam format JSON (mendukung mode sinkron, *asynchronous job*, dan *chunked streaming*).

#### Query Parameters

| Parameter | Tipe | Wajib | Keterangan & Contoh |
|---|---|---|---|
| `datatype` | `string` | **Ya** | Kategori data: `model`, `grid`, atau `obs`. |
| `dataname` | `string` | **Ya** | Nama koleksi data (mis. `inacawo_wrf_2d`, `inaflows`, `bada`, `maws`, `svp`). |
| `time` | `string` | Kondisional* | Waktu tunggal (ISO 8601, mis. `2025-01-15T12:00:00`) atau daftar waktu terpisah koma (wajib berpasangan dengan `lat`/`lon` pada `mode=tracktime`). |
| `starttime` | `string` | Kondisional* | Waktu awal rentang (ISO 8601, mis. `2025-01-15T00:00:00`). Harus berpasangan dengan `endtime`. |
| `endtime` | `string` | Kondisional* | Waktu akhir rentang (ISO 8601, mis. `2025-01-15T23:00:00`). Harus berpasangan dengan `starttime`. |
| `time_step` | `string` | Tidak | Filter kelipatan jam (alias: `step_time`). Contoh: `3`, `6`, `12`, `3h`, `6h`, `12h`. Menyaring waktu di mana `hour % step == 0`. |
| `lat` | `string` | Tidak | Lintang tunggal (`-6.2`) atau daftar terpisah koma (`-6.2,-6.5,-6.8`). |
| `lon` | `string` | Tidak | Bujur tunggal (`106.85`) atau daftar terpisah koma (`106.8,107.0,107.2`). |
| `minlat`, `maxlat` | `float` | Tidak | Batas lintang *bounding box*. |
| `minlon`, `maxlon` | `float` | Tidak | Batas bujur *bounding box*. |
| `var` | `string` | Tidak | Daftar variabel yang diambil, dipisah koma (mis. `TEMP_AIR_2M,RELHUM_2M`). Jika kosong, mengambil semua variabel spasial. |
| `level` | `string` | Tidak | Filter level tekanan/kedalaman (dipisah koma, mis. `100000,85000` atau `0,-10`), menggunakan pencocokan *nearest*. |
| `bmkgid` | `string` | Tidak | ID stasiun/instrumen BMKG (khusus `datatype=obs`, mis. `96017`). |
| `mode` | `string` | Tidak | Mode ekstraksi spasial untuk `model`/`grid`: kosong/`static`, `masking`, `trajectory`, atau `tracktime`. Lihat [Bagian 5](#5-mode-ekstraksi-spasial-mode). |
| `async` | `string` | Tidak | Set `true` / `1` / `yes` untuk mengeksekusi query di background (mengembalikan HTTP `202`). Otomatis aktif jika rentang `endtime - starttime >= 30 hari`. |
| `stream` | `string` | Tidak | Set `true` / `1` / `yes` untuk mengirim respons JSON secara *chunked streaming* (per 4096 byte) guna mempercepat TTFB. |

> \* Salah satu dari `time` **atau** pasangan `starttime` + `endtime` harus diberikan agar partisi waktu di S3 dapat ditentukan.

#### Format Respons

1. **Untuk `datatype=model` atau `datatype=grid` (`200 OK`)**:
   ```json
   {
     "dimensions": {
       "time": ["2025-01-15T00:00:00", "2025-01-15T01:00:00"]
     },
     "coordinates": {
       "lat": "-6.2",
       "lon": "106.85"
     },
     "variables": {
       "TEMP_AIR_2M": {
         "dims": ["time"],
         "shape": [2],
         "data": [301.25, 300.98]
       }
     },
     "attributes": {
       "time_step": "1-hourly"
     }
   }
   ```
   *Catatan: Nilai `NaN`, `+Inf`, dan `-Inf` otomatis dikonversi menjadi `null` agar JSON selalu valid.*

2. **Untuk `datatype=obs` (`200 OK`)**:
   ```json
   [
     {
       "time": "2025-01-15T00:00:00",
       "bmkg_id": "96017",
       "lat": -6.1234,
       "lon": 106.7891,
       "temperature": 28.45,
       "status_data": "good data"
     }
   ]
   ```

3. **Content Negotiation (Browser vs API Client)**:
   - Jika header `Accept` mengandung `text/html`, server menampilkan halaman **HTML Data Preview** bertema gelap dengan JSON terformat rapi serta tautan ke Swagger UI dan History.
   - Jika `Accept: application/json` (atau default CLI/SDK), server mengembalikan `application/json`.

---

### 4.2 Asynchronous Jobs (`/internal/data/jobs/<job_id>`)

Digunakan saat query dijalankan secara asinkron (`async=true` pada `/internal/data`, atau otomatis ketika rentang `starttime`–`endtime` **>= 30 hari**). Hasil job disimpan di Redis (atau memori lokal sebagai fallback) dengan TTL default **3600 detik (1 jam)**.

#### 1. Respons Submit Job (`GET /internal/data?...&async=true`) — `202 Accepted`
```json
{
  "status": "processing",
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "message": "Data query is processing asynchronously in the background.",
  "check_status_url": "/internal/data/jobs/550e8400-e29b-41d4-a716-446655440000",
  "result_url": "/internal/data/jobs/550e8400-e29b-41d4-a716-446655440000/result"
}
```

#### 2. Cek Status Job (`GET /internal/data/jobs/<job_id>`) — `200 OK` / `404 Not Found`
```json
{
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "completed",
  "progress": 100,
  "created_at": "2025-01-15T06:00:00.123456Z",
  "updated_at": "2025-01-15T06:00:18.654321Z",
  "elapsed_seconds": 18.53,
  "error": null
}
```
Nilai `status`: `"processing"`, `"completed"`, atau `"failed"`.

#### 3. Ambil Hasil Job (`GET /internal/data/jobs/<job_id>/result`)
- **`200 OK`**: Mengembalikan payload JSON data yang sudah selesai (format sama seperti `/internal/data`).
- **`202 Accepted`**: Job masih berjalan (`status: "processing"`).
- **`500 Internal Server Error`**: Job gagal dieksekusi (`error: "Job Execution Failed"`).
- **`404 Not Found`**: `job_id` tidak ditemukan atau telah kedaluwarsa (TTL habis).

---

### 4.3 Unduh Data (`GET /internal/download`)

Mengekspor hasil query dataset langsung menjadi file unduhan (*attachment*).

#### Query Parameters
Mendukung seluruh parameter filter yang sama dengan `/internal/data` (`datatype`, `dataname`, `time`, `starttime`, `endtime`, `time_step`/`step_time`, `lat`, `lon`, `minlat`, `maxlat`, `minlon`, `maxlon`, `var`, `level`, `bmkgid`, `mode`), ditambah parameter:

| Parameter | Nilai | MIME Type | Keterangan |
|---|---|---|---|
| `format` | `netcdf` *(default untuk `model`/`grid`)* | `application/x-netcdf` | File `.nc` terkompresi (`zlib=True, complevel=1`). Variabel data `float64` otomatis dikonversi ke `float32` untuk efisiensi ukuran (koordinat `lat`, `lon`, `latitude`, `longitude`, `level`, `depth`, `distance` serta ID `imei`, `seqnumber` tetap `float64`). |
| `format` | `csv` *(default untuk `obs`)* | `text/csv` | File `.csv` UTF-8. Nilai float untuk `obs` dibulatkan 4 angka desimal (kecuali `imei`, `seqnumber`). |
| `format` | `zarr` | `application/zip` | Arsip Zarr terkompresi `.zarr.zip`. |

---

### 4.4 Metadata Dataset (`/internal/metadata1` & `/internal/metadata2`)

#### 1. `GET /internal/metadata1` — Metadata Ringkas & Cakupan Dataset
Mengembalikan variabel tersedia, batas spasial, daftar level vertikal, atau daftar ID stasiun BMKG dan waktu pembaruan terakhir.

| Parameter | Tipe | Wajib | Keterangan |
|---|---|---|---|
| `datatype` | `string` | **Ya** | `model`, `grid`, atau `obs`. |
| `dataname` | `string` | **Ya** | Nama koleksi data. |
| `bmkgid` | `string` | Tidak | Khusus `obs`: memfilter rentang `starttime` & `time_update` untuk satu ID stasiun tertentu (mengembalikan `404` jika ID tidak ditemukan). |

**Contoh Respons (`model`/`grid`):**
```json
{
  "dataname": "inacawo_wrf_3d",
  "starttime": "Thu, 18 Jan 2024 12:00:00 GMT",
  "variables": ["TEMP_AIR", "RELHUM", "U_WIND", "V_WIND"],
  "minlon": 90.0,
  "maxlon": 145.0,
  "minlat": -15.0,
  "maxlat": 15.0,
  "levels": [100000.0, 95000.0, 90000.0, "..."]
}
```

**Contoh Respons (`obs`):**
```json
{
  "dataname": "maws",
  "starttime": "Mon, 25 Apr 2022 09:40:00 GMT",
  "time_update": "Wed, 15 Jan 2025 06:00:00 GMT",
  "bmkgid_list": ["96017", "96019", "..."],
  "variables": ["temperature", "pressure", "wind_force", "status_data"]
}
```

#### 2. `GET /internal/metadata2` — Raw `.zcollection` Metadata
Membaca dan mengembalikan isi mentah file `.zcollection` langsung dari S3.

| Parameter | Tipe | Wajib | Keterangan |
|---|---|---|---|
| `datatype` | `string` | **Ya** | `model`, `grid`, atau `obs`. |
| `dataname` | `string` | **Ya** | Nama koleksi data. |

*Catatan: Untuk `obs` koleksi dikenal (`maws`, `vaws`, `svp`, `arvor_i`, `arvor_c`), definisi variabel virtual `status_data` otomatis ditambahkan ke daftar `dataset.variables` bila belum ada.*

#### 3. `GET /internal/nearby-stations` — Pencarian Stasiun Observasi & HF Radar Berdasarkan Radius
Mencari seluruh stasiun observasi (`maws`, `vaws`, `svp`, `arvor_i`, `arvor_c`) serta lokasi HF Radar (`bada`, `sega`) yang berada dalam radius tertentu (km) dari sembarang titik `(lat, lon)` di peta.

| Parameter | Tipe | Wajib | Default | Keterangan |
|---|---|---|---|---|
| `lat` | `float` | **Ya** | — | Lintang titik terpilih (`-90` s.d. `90`). |
| `lon` | `float` | **Ya** | — | Bujur titik terpilih (`-180` s.d. `180`). |
| `radius` | `float` | Tidak | `10` | Radius pencarian dalam kilometer (`> 0`, mis. `1`, `5`, `10`, atau angka custom; alias: `radius_km`). |
| `types` | `string` | Tidak | `obs,grid` | Filter kategori (`obs`, `grid`, dipisah koma). |
| `stations` | `string` | Tidak | semua | Filter sumber tertentu, dipisah koma (mis. `maws,vaws,hf_radar` atau `maws,svp,bada`). |
| `max_age_days` | `float` | Tidak | `null` | Opsional (mode `latest`): hanya menampilkan stasiun dengan `latest_time` dalam N hari terakhir. |
| `starttime` | `string` | Tidak | `null` | Opsional (ISO 8601, harus berpasangan dengan `endtime`): mengaktifkan mode `historical` untuk melacak wahana bergerak (`vaws`, `svp`, `arvor_i`, `arvor_c`) yang pernah melintas dalam radius. |
| `endtime` | `string` | Tidak | `null` | Opsional (ISO 8601, berpasangan dengan `starttime`). |

**Catatan Perilaku:**
- **HF Radar (`type: "grid"`, `station: "hf_radar"`)**: Koordinat `lon`/`lat` yang ditampilkan adalah titik tengah (*central*) grid, namun deteksi radius dihitung terhadap **sisi terluar domain grid** (`distance_km = 0.0` jika titik berada di dalam area grid; `center_distance_km` menampilkan jarak ke pusat grid).
- **Mode `latest` (default)**: Menggunakan posisi valid terbaru tiap stasiun (dengan sanitasi timestamp korup/masa depan) yang di-cache di katalog Redis/memori sehingga setiap klik titik baru di peta diproses sangat cepat.
- **Mode `historical` (`starttime` + `endtime`)**: Menyertakan `matched_time` (waktu titik pendekatan terdekat dalam radius) dan `observation_count` (jumlah rekaman dalam radius).

**Contoh Respons (`200 OK`):**
```json
{
  "query": {
    "lat": -5.7,
    "lon": 105.86,
    "radius_km": 5.0,
    "mode": "latest",
    "max_age_days": null,
    "starttime": null,
    "endtime": null
  },
  "count": 2,
  "stations": [
    {
      "type": "obs",
      "station": "maws",
      "dataname": "maws",
      "id": "MRK",
      "bmkg_id": "MRK",
      "station_id": "wigos_id:0-22000-0-...",
      "station_name": "MERAK",
      "lon": 105.86,
      "lat": -5.695,
      "distance_km": 0.556,
      "is_dynamic": false,
      "latest_time": "2026-12-16T04:30:00Z"
    },
    {
      "type": "grid",
      "station": "hf_radar",
      "dataname": "bada",
      "id": "bada",
      "station_id": null,
      "station_name": "HF Radar Bada",
      "lon": 105.8628,
      "lat": -5.8598,
      "distance_km": 1.679,
      "center_distance_km": 17.772,
      "is_inside_grid": false,
      "is_dynamic": false,
      "latest_time": "2026-12-15T21:00:00Z",
      "bounds": {
        "minlon": 105.7273,
        "maxlon": 105.9982,
        "minlat": -6.0045,
        "maxlat": -5.7151
      }
    }
  ]
}
```

---

### 4.5 Health Check & Data Health Monitoring (`/health/...`)

#### 1. Liveness Check Layanan
- **`GET /health`**
  - Respons `200 OK`:
    ```json
    {
      "status": "healthy",
      "service": "mandala-backend"
    }
    ```

#### 2. Monitoring Kesehatan Data (Sumber: `DATA_HEALTH_DIR`, default `./demo/sample_data_health`)

| Method & Endpoint | Sumber File CSV | Contoh Filter Query |
|---|---|---|
| `GET /health/summary` | Katalog seluruh file health | `?format=json` |
| `GET /health/model/forecast` | `health_model.csv` | `?model=inaflows` |
| `GET /health/obs/<obs_type>` | `health_<obs_type>.csv` (fallback `health_obs.csv`) | `obs_type`: `arvor_i`, `arvor_c`, `maws`, `vaws`, `svp`; filter mis. `?bmkg_id=96017` |
| `GET /health/radar/hf` | `health_radar_hf.csv` | `?location=bada` |
| `GET /health/radar/weather` | `health_radar_weather.csv` | `?location=Jakarta&variable=rain_rate` |
| `GET /health/satellite/himawari` *(alias: `/health/satellite/hima`)* | `health_satellite_hima.csv` atau `health_satellite_himawari.csv` | `?variable=B03` |

#### Filter Dinamis & Format Output Endpoint `/health/*`
- **Filter Kolom Dinamis**: Setiap nama kolom yang ada pada header CSV dapat langsung digunakan sebagai parameter query (*exact match*, tidak peka huruf besar/kecil). Contoh: `?location=Aceh&variable=rain_rate`.
- **Format Output**:
  1. **JSON** (`?format=json` atau header `Accept: application/json` tanpa `text/html`):
     Mengembalikan struktur lengkap `{ status, category, resource, source_file, total_records, columns, table, data }`.
  2. **HTML** (dibuka di browser dengan `Accept: text/html`, kecuali `?format=text|plain|raw`):
     Menampilkan tabel teks monospace bersih tanpa border.
  3. **Plain Text** (default untuk `curl`/CLI atau `?format=text`):
     Mengembalikan tabel teks borderless (`text/plain; charset=utf-8`).

---

### 4.6 Manajemen Cache (`/internal/cache/...`)

#### 1. Cek Status Cache
- **`GET /internal/cache/status`** *(alias: `GET /cache/status`)*
- Mengembalikan informasi koneksi & jumlah key Redis (`flask_cache`), statistik LRU `s3_client_cache`, `zarr_dataset_cache`, statistik disk `zarr_chunk_cache` (`files`, `size_mb`, `max_mb`, `ttl`, `worker_hits`, `worker_misses`, `worker_coalesced`, `worker_evictions`), serta statistik `async_jobs_cache`.

#### 2. Bersihkan Cache
- **`POST /internal/cache/clear`** atau **`DELETE /internal/cache/clear`** *(alias: `/cache/clear`)*

| Parameter Query | Tipe | Default | Keterangan |
|---|---|---|---|
| `target` | `string` | `all` | Target cache yang dibersihkan (bisa dipisah koma): `all`, `flask` (Redis), `s3` (S3 client + Zarr metadata + disk chunk cache), `jobs` (async job). |
| `include_running` | `string` | `false` | Jika `true`/`1`/`yes`, ikut menghapus async job yang sedang berstatus `processing`. |

---

### 4.7 Riwayat Permintaan (`/history` & `/internal/history`)

Aplikasi mencatat hingga **500 request terakhir** (disimpan di Redis lintas worker Gunicorn, dengan fallback memori lokal).

#### 1. Lihat Riwayat & Statistik
- **`GET /history`** *(alias: `GET /internal/history`)*

| Parameter Query | Tipe | Keterangan |
|---|---|---|
| `limit` | `integer` | Batas maksimum jumlah riwayat yang ditampilkan. |
| `datatype` | `string` | Filter riwayat berdasarkan `datatype` (mis. `model`, `obs`, `grid`). |
| `format` | `string` | Set `json` untuk memaksa respons JSON (jika dibuka di browser tanpa ini, akan merender dashboard HTML). |

**Struktur JSON (`?format=json`):**
```json
{
  "status": "success",
  "stats": {
    "total_requests": 42,
    "avg_duration_ms": 185.4,
    "status_counts": { "200": 40, "404": 2 },
    "datatype_counts": { "model": 35, "obs": 7 },
    "format_counts": { "json": 38, "netcdf": 4 },
    "top_datanames": [{ "name": "inacawo_wrf_2d", "count": 20 }]
  },
  "total_records": 42,
  "history": [ "... daftar record request ..." ]
}
```

#### 2. Hapus Riwayat
- **`POST /history/clear`** atau **`DELETE /history/clear`** *(alias: `/internal/history/clear`)*
- Mengosongkan seluruh catatan riwayat request.

---

### 4.8 Custom API Endpoint (`/api/backend-endpoint`)

- **`GET /api/backend-endpoint`** atau **`POST /api/backend-endpoint`**
- Endpoint utilitas/kustom yang memperkaya span OpenTelemetry/Jaeger dengan metadata klien (`client.address`, `user_agent.original`) serta atribut bisnis pada metode `POST`:
  ```json
  {
    "user_id": "user_123",
    "action": "calculate_data"
  }
  ```
- Respons `200 OK`:
  ```json
  {
    "status": "success",
    "message": "Proses backend selesai"
  }
  ```

---

## 5. Mode Ekstraksi Spasial (`mode`)

Berlaku pada dataset grid (`datatype=model` dan `datatype=grid`) di `/internal/data` dan `/internal/download`:

| Nilai `mode` | Input Koordinat & Waktu | Perilaku Ekstraksi | Dimensi Output Utama |
|---|---|---|---|
| *(kosong)* / `static` | **1 titik**: `lat=-6.2&lon=106.85` | Titik grid terdekat (*nearest neighbor*). | `time`, (`level`) |
| *(kosong)* / `static` | **2 titik**: `lat=-6.2,-6.5&lon=106.8,107.1` | Interpolasi linear sepanjang segmen garis lalu dirata-rata (*mean*). Koordinat output adalah *centroid* garis. | `time`, (`level`) |
| *(kosong)* / `static` | **>= 3 titik**: `lat=...&lon=...` | Clipping poligon + rata-rata terbobot kosinus lintang ($\cos(\text{lat})$). Koordinat output adalah *centroid* poligon. | `time`, (`level`) |
| *(kosong)* / `static` | **Bounding Box**: `minlat`, `maxlat`, `minlon`, `maxlon` | Pemotongan area kotak (*slice*) mempertahankan seluruh grid di dalamnya. | `time`, (`level`), `lat`, `lon` |
| `masking` | **>= 3 titik**: `lat=...&lon=...` | Clipping grid sesuai bentuk poligon **tanpa** merata-ratakan nilai (grid di luar poligon menjadi `null`/NaN). | `time`, (`level`), `lat`, `lon` |
| `trajectory` | **>= 2 titik**: `lat=...&lon=...` + `time` atau `starttime`/`endtime` | Cross-section interpolasi linear sepanjang polyline. Jarak akumulatif dihitung menggunakan rumus Haversine dalam satuan **km**. | `time`, (`level`), `distance` |
| `tracktime` | **List sama panjang**: `lat`, `lon`, dan `time` masing-masing terpisah koma dengan jumlah elemen **identik** (`len(time) == len(lat) == len(lon)`) | Pelacakan objek bergerak 1-ke-1 (interpolasi linear pada setiap pasangan `(time_i, lat_i, lon_i)`). | `trajectory`, (`level`) |

> **Perhatian:** Pada semua mode yang menerima daftar `lat` dan `lon`, jumlah elemen `lat` dan `lon` harus sama, jika tidak API mengembalikan error (`404` / `ValueError`).

---

## 6. Header Respons, Caching & Performa

### 6.1 Header Khusus pada Respons

| Header | Deskripsi |
|---|---|
| `X-Response-Time` | Waktu pemrosesan server dalam milidetik (mis. `42.50ms`). |
| `X-Cache` | Status cache respons Redis pada `/internal/data`, `/internal/metadata1`, `/internal/metadata2`: `HIT` (dari cache), `MISS` (baru diambil dari S3 dan disimpan ke cache), atau `BYPASS` (cache dinonaktifkan atau hasil `obs` kosong). |
| `X-Singleflight` | Muncul pada `/internal/data` saat cache aktif: `LEADER` (request pertama yang menarik data dari S3) atau `WAITED` (request paralel identik yang menunggu hasil `LEADER` agar tidak membebani S3). |

### 6.2 Arsitektur Multi-Layer Caching
1. **Redis Response Cache** *(opsional, dikontrol oleh `DISABLE_DATA_CACHE`)*:
   - Kunci cache dinormalisasi (urutan variabel diurutkan; koordinat titik tunggal `model` dibulatkan ke `MODEL_COORD_PRECISION`, default 2 desimal).
   - TTL adaptif: Historis (> 6 jam lalu) `DATA_CACHE_TTL_HISTORICAL` (default 21600s), Model `DATA_CACHE_TTL_MODEL` (default 1800s / 7200s di Docker), Observasi `DATA_CACHE_TTL_OBS` (default 300s), Metadata `METADATA_CACHE_TTL` (default 600s).
2. **Zarr Metadata TTL Cache (In-Memory per Worker)**: Cache struktur dataset Zarr selama `ZARR_METADATA_CACHE_TTL` (default 600s).
3. **Shared Disk Zarr Chunk Cache**: Menyimpan potongan (*chunk*) Zarr dari S3 pada disk lokal bersama (`ZARR_CHUNK_CACHE_DIR`, default `/var/cache/mandala_zarr_chunks`) dengan LRU eviction dan *per-chunk singleflight locking* lintas worker.
   - *Catatan:* Partisi yang sedang aktif bertambah data (*live-appending*), yaitu `obs` tahun berjalan dan `grid` bulan berjalan, otomatis dibaca langsung tanpa chunk cache untuk mencegah error *shape mismatch*.

---

## 7. Penanganan Error & Kode Status HTTP

Format respons error untuk klien API (`Accept: application/json`):
```json
{
  "error": "Data Not Found",
  "message": "Data is unavailable or parameter is not valid."
}
```
*(Field `"details"` hanya disertakan ketika aplikasi berjalan dalam mode `debug`. Jika diakses lewat browser dengan `Accept: text/html`, API merender halaman HTML error.)*

| Kode HTTP | Arti | Penyebab Umum & Solusi |
|---|---|---|
| `200 OK` | Berhasil | Permintaan berhasil diproses. |
| `202 Accepted` | Diproses di Background | Query dijalankan sebagai *async job*. Lakukan *polling* ke `check_status_url`, lalu ambil hasil di `result_url`. |
| `400 Bad Request` | Permintaan Tidak Valid | Menggunakan `datatype=weather_radar` yang dinonaktifkan atau parameter tidak sah. |
| `404 Not Found` | Data / Resource Tidak Ditemukan | Tidak ada data pada rentang waktu/spasial tersebut, `dataname`/`var`/`level`/`bmkgid` tidak valid, jumlah elemen `lat`/`lon`/`time` tidak cocok, `job_id` kedaluwarsa, atau file CSV health tidak ditemukan. |
| `405 Method Not Allowed` | Metode HTTP Salah | Misalnya mengirim `POST` ke endpoint yang hanya menerima `GET`. |
| `500 Internal Server Error` | Kesalahan Server | Gangguan koneksi S3, kesalahan internal pembacaan dataset, atau *async job* gagal dieksekusi. |

---

## 8. Contoh Penggunaan (`curl` & Python)

Asumsikan `BASE_URL="https://127.0.0.1:8448"` (gunakan `-k` pada `curl` bila SSL *self-signed*).

### 8.1 Cek Metadata Dataset
```bash
# Metadata model 3D (variabel, batas lat/lon, daftar level)
curl -k -s "$BASE_URL/internal/metadata1?datatype=model&dataname=inacawo_wrf_3d" | jq .

# Metadata observasi MAWS & daftar stasiun BMKG
curl -k -s "$BASE_URL/internal/metadata1?datatype=obs&dataname=maws" | jq .

# Metadata spesifik satu stasiun BMKG
curl -k -s "$BASE_URL/internal/metadata1?datatype=obs&dataname=maws&bmkgid=96017" | jq .
```

### 8.2 Query Data Model (Titik Tunggal, Bounding Box, dan Filter Time Step)
```bash
# 1. Titik tunggal (Jakarta) dengan kelipatan 3 jam
curl -k -s -H "Accept: application/json" \
  "$BASE_URL/internal/data?datatype=model&dataname=inacawo_wrf_2d&starttime=2025-01-15T00:00:00&endtime=2025-01-15T23:00:00&lat=-6.20&lon=106.85&var=TEMP_AIR_2M,RELHUM_2M&time_step=3h"

# 2. Bounding box pada waktu tertentu dan level tertentu (WRF 3D)
curl -k -s -H "Accept: application/json" \
  "$BASE_URL/internal/data?datatype=model&dataname=inacawo_wrf_3d&time=2025-01-15T12:00:00&minlat=-7.0&maxlat=-5.5&minlon=105.5&maxlon=108.0&var=TEMP_AIR&level=100000,85000"
```

### 8.3 Mode Spasial Lanjutan (`masking`, `trajectory`, `tracktime`)
```bash
# Polygon Masking (mempertahankan grid lat/lon di dalam poligon)
curl -k -s -H "Accept: application/json" \
  "$BASE_URL/internal/data?datatype=model&dataname=inawaves&time=2025-01-15T12:00:00&lat=-6.0,-6.0,-7.0,-7.0&lon=106.0,107.0,107.0,106.0&mode=masking"

# Trajectory Cross-Section (jarak dalam km sepanjang lintasan)
curl -k -s -H "Accept: application/json" \
  "$BASE_URL/internal/data?datatype=model&dataname=inacawo_ocean_3d&time=2025-01-15T12:00:00&lat=-6.0,-7.5&lon=105.5,108.0&var=temp&mode=trajectory"

# TrackTime (pelacakan kapal/objek bergerak 1-ke-1: len(time) == len(lat) == len(lon))
curl -k -s -H "Accept: application/json" \
  "$BASE_URL/internal/data?datatype=model&dataname=inacawo_ocean_2d&time=2025-01-15T00:00:00,2025-01-15T06:00:00,2025-01-15T12:00:00&lat=-6.1,-6.3,-6.5&lon=106.8,107.2,107.6&var=sig_wave_height&mode=tracktime"
```

### 8.4 Query Data Observasi (`obs`)
```bash
curl -k -s -H "Accept: application/json" \
  "$BASE_URL/internal/data?datatype=obs&dataname=maws&bmkgid=96017&starttime=2025-01-14T00:00:00&endtime=2025-01-15T00:00:00&var=temperature,pressure"
```

### 8.5 Unduh File (NetCDF, CSV, Zarr)
```bash
# Unduh NetCDF (.nc)
curl -k -L -o output.nc \
  "$BASE_URL/internal/download?datatype=model&dataname=inacawo_wrf_2d&starttime=2025-01-15T00:00:00&endtime=2025-01-15T12:00:00&minlat=-7&maxlat=-5&minlon=105&maxlon=108&var=TEMP_AIR_2M&format=netcdf"

# Unduh CSV (.csv)
curl -k -L -o obs_maws.csv \
  "$BASE_URL/internal/download?datatype=obs&dataname=maws&bmkgid=96017&starttime=2025-01-14T00:00:00&endtime=2025-01-15T00:00:00&format=csv"

# Unduh Zarr Zip (.zarr.zip)
curl -k -L -o output.zarr.zip \
  "$BASE_URL/internal/download?datatype=grid&dataname=bada&time=2025-01-15T12:00:00&format=zarr"
```

### 8.6 Monitoring Kesehatan Data (`/health/*`)
```bash
# Tabel teks bersih di terminal
curl -k -s "$BASE_URL/health/summary"
curl -k -s "$BASE_URL/health/model/forecast"
curl -k -s "$BASE_URL/health/radar/weather?location=Jakarta"

# Output JSON terstruktur
curl -k -s "$BASE_URL/health/obs/maws?format=json" | jq .
```

### 8.7 Contoh Python — Workflow Asynchronous Job (Rentang Waktu Panjang)
```python
import time
import requests

BASE_URL = "https://127.0.0.1:8448"

# 1. Submit query (otomatis async bila >= 30 hari, atau set async=true)
params = {
    "datatype": "model",
    "dataname": "inacawo_wrf_2d",
    "starttime": "2025-01-01T00:00:00",
    "endtime": "2025-02-15T00:00:00",
    "lat": "-6.20",
    "lon": "106.85",
    "var": "TEMP_AIR_2M",
    "async": "true",
}
resp = requests.get(f"{BASE_URL}/internal/data", params=params, verify=False)
resp.raise_for_status()
job = resp.json()
job_id = job["job_id"]
print("Job submitted:", job_id)

# 2. Polling status sampai selesai
while True:
    st_resp = requests.get(f"{BASE_URL}/internal/data/jobs/{job_id}", verify=False)
    st_resp.raise_for_status()
    info = st_resp.json()
    print(f"Status: {info['status']} ({info['elapsed_seconds']}s)")
    if info["status"] in ("completed", "failed"):
        break
    time.sleep(2)

# 3. Ambil hasil
if info["status"] == "completed":
    result = requests.get(f"{BASE_URL}/internal/data/jobs/{job_id}/result", verify=False).json()
    print("Variables:", list(result.get("variables", {}).keys()))
else:
    print("Job failed:", info.get("error"))
```

### 8.8 Manajemen Cache & Riwayat
```bash
# Cek status semua layer cache
curl -k -s "$BASE_URL/internal/cache/status" | jq .

# Bersihkan hanya cache Redis & S3/Zarr
curl -k -s -X POST "$BASE_URL/internal/cache/clear?target=flask,s3" | jq .

# Lihat 20 riwayat request terakhir dalam JSON
curl -k -s "$BASE_URL/internal/history?limit=20&format=json" | jq .

# Bersihkan riwayat request
curl -k -s -X DELETE "$BASE_URL/internal/history/clear" | jq .
```

---

## 9. Panduan Operasional & Deployment (Admin)

### 9.1 Menjalankan Layanan
- **Docker Compose (Rekomendasi Produksi)**:
  ```bash
  docker compose up -d --build
  ```
  Menjalankan 3 layanan: `flask-app` (`mandala_api_lta` di port `8448`), `redis` (`mandala_api_redis`), dan `jaeger` (`jaeger_tracing`, UI di port `16686`).
- **Mode Pengembangan Lokal**:
  ```bash
  python api.py
  ```
  Berjalan di `http://127.0.0.1:8448` dengan Flask debug mode aktif.

### 9.2 Variabel Lingkungan Penting

| Variabel | Default | Keterangan |
|---|---|---|
| `S3_KEY_API`, `S3_SECRET_API`, `S3_ENDPOINT`, `S3_REGION`, `S3_BUCKET` | *(dari `.env`)* | Kredensial, endpoint, & nama bucket S3-compatible (lokal MinIO atau AWS S3). |
| `S3_WORKER_MODEL`, `S3_WORKER_OBS`, `S3_MAX_POOL_CONNECTIONS` | `4`, `4`, `64` | Konkurensi pembacaan partisi S3 & connection pool. |
| `GUNICORN_WORKERS`, `GUNICORN_THREADS`, `GUNICORN_TIMEOUT` | `3`, `4` (`8` di Compose), `600` | Konfigurasi worker Gunicorn (`gthread`). |
| `CACHE_TYPE`, `CACHE_REDIS_HOST`, `CACHE_REDIS_PORT`, `CACHE_REDIS_PASSWORD` | `RedisCache`, `127.0.0.1`, `6379`, — | Konfigurasi backend Redis untuk cache, history, dan async jobs. |
| `DISABLE_DATA_CACHE`, `DISABLE_METADATA_CACHE` | `false` (`true` untuk data di Compose) | Nonaktifkan response cache Redis bila diinginkan. |
| `DATA_CACHE_TTL_HISTORICAL`, `DATA_CACHE_TTL_MODEL`, `DATA_CACHE_TTL_OBS`, `METADATA_CACHE_TTL` | `21600`, `1800`, `300`, `600` | TTL cache respons Redis (detik). |
| `ZARR_CHUNK_CACHE_ENABLED`, `ZARR_CHUNK_CACHE_DIR`, `ZARR_CHUNK_CACHE_MAX_MB`, `ZARR_CHUNK_CACHE_TTL` | `true`, `/var/cache/mandala_zarr_chunks`, `10240`, `10800` | Konfigurasi shared disk Zarr chunk cache. |
| `MODEL_COORD_PRECISION` | `2` | Pembulatan desimal lat/lon untuk kunci cache model titik tunggal (`-1` untuk menonaktifkan). |
| `ASYNC_JOB_TTL` | `3600` | Masa simpan status & hasil *async job* (detik). |
| `DATA_HEALTH_DIR` | `./demo/sample_data_health` | Direktori file `health_*.csv` untuk endpoint `/health/*`. |
| `OTEL_SERVICE_NAME`, `OTEL_EXPORTER_OTLP_ENDPOINT` | `mandala-backend`, `http://172.17.0.1:4317` | Konfigurasi tracing OpenTelemetry/Jaeger. |

### 9.3 Pre-Warming Zarr Chunk Cache (`prewarm_quadrants.py`)
Model INACAWO membagi wilayah Indonesia ke dalam 4 kuadran spasial (`SW`, `NW`, `SE`, `NE`). Admin dapat memanaskan chunk cache disk untuk seluruh grid Indonesia dengan cepat menggunakan skrip `prewarm_quadrants.py`:

```bash
# Simulasi (dry-run) tanpa mengirim request
python3 prewarm_quadrants.py --dry-run

# Pre-warm model default (H-3 s.d. H+1) di keempat kuadran
python3 prewarm_quadrants.py

# Pre-warm model tertentu dan bersihkan cache backend terlebih dahulu
python3 prewarm_quadrants.py --models inacawo_ocean_2d,inacawo_wrf_2d --days-back 3 --days-forward 1 --clear-first

# Pre-warm sekaligus bersihkan cache frontend setelah selesai
python3 prewarm_quadrants.py --clear-fe-after
```
