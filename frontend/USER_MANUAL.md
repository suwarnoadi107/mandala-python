# User Manual Sistem Mandala LTA FE
## (Mandala MMS Web Dashboard API Gateway)

| Informasi Dokumen | Detail |
| :--- | :--- |
| **Nama Sistem** | Mandala LTA FE — MMS Web Dashboard API Gateway |
| **Versi Dokumen** | 2.0 (Pembaruan Desember 2026) |
| **Base URL Lokal (Demo)** | `http://127.0.0.1:2008` |
| **Dokumentasi Interaktif** | `http://127.0.0.1:2008/apidocs/` (Swagger UI) |
| **Protokol & Keamanan** | HTTP / Optional HTTPS (TLS) + JWT (`Bearer` / `?token=`) & `X-Cache-Clear-Key` |

---

## 1. Pengenalan Sistem

**Mandala LTA FE** adalah layanan *API Gateway* dan *Proxy* terpusat yang menghubungkan aplikasi web dashboard, skrip analitik, dan pengguna eksternal/internal ke ekosistem data meteorologi, maritim, radar, satelit, WMS, dan petir.

### 1.1 Arsitektur Ringkas
```text
Client (Web Dashboard / Python / cURL / Swagger UI)
        │  HTTPS :2008 (JWT Auth)
        ▼
┌──────────────────────────────────────────────────────────┐
│                Mandala LTA FE Gateway                    │
│  • Autentikasi JWT & RBAC (SQLite terenkripsi: users.db) │
│  • Redis Cache + Singleflight + Gzip Compression         │
│  • Validasi Variabel & Routing Terpadu                   │
└───────────────┬──────────────────────────┬───────────────┘
                │                          │
                ▼                          ▼
   Mandala Backend Upstream         TCFPS WMS & Lightning
   (Data, Download, Metadata,       (GetMap, GetFeatureInfo,
    Async Jobs, Health)              Archive, Lightning SSE)
```

### 1.2 Fitur Utama
1. **Keamanan & RBAC Berbasis JWT**: Mendukung login tamu publik (*guest*), pengguna terdaftar (*user/operator/analyst/forecaster*), hingga *admin/super_admin* dengan perpanjangan token otomatis (*refresh token*).
2. **Akses Data & Unduhan Terpadu**: Menyediakan data model (INAFLOWS, INAWAVES, INACAWO WRF/Ocean), observasi (MAWS, VAWS, ARVOR, SVP, dll.), radar, dan satelit lengkap dengan validasi variabel serta dukungan *async job* untuk query rentang panjang.
3. **Gateway TCFPS WMS & Petir (Lightning)**: Proxy terautentikasi ke server WMS (dengan *static API key* di sisi server sehingga kredensial tidak terekspos ke client), mendukung `GetMap`, `GetCapabilities`, `GetFeatureInfo` (series hingga 120 detik), arsip WMS, snapshot petir, dan *live streaming* petir berbasis *Server-Sent Events* (SSE).
4. **Optimasi Performa**: Redis caching lintas-worker dengan TTL dinamis, *singleflight lock* pencegah beban ganda saat cache kosong, pembulatan koordinat model, dan kompresi Gzip otomatis.
5. **Sinkronisasi Cache Otomatis**: Dilengkapi *model update watcher* yang otomatis menyegarkan cache FE ketika run model prakiraan terbaru tersedia di backend.

---

## 2. Peran Pengguna (RBAC) dan Autentikasi

### 2.1 Tingkatan Peran & Masa Berlaku Token

| Peran (*Role*) | Cara Login | Masa Berlaku Access & Refresh Token | Hak Akses Utama |
| :--- | :--- | :--- | :--- |
| **`guest`** | `/API/auth/guest-login` | **3 Jam** (`10.800` detik) | Akses endpoint data, metadata, health, WMS, dan lightning |
| **`user` / `operator` / `analyst`** | `/API/auth/user-login` | **12 Jam** (`43.200` detik) | Akses penuh data, metadata, download, health, WMS, dan lightning |
| **`forecaster`** | `/API/auth/user-login` | **7 Hari** (`604.800` detik) | Akses operasional dengan masa berlaku token jangka panjang |
| **`admin` / `super_admin`** | `/API/auth/user-login` | **7 Hari** (`604.800` detik) | Seluruh akses data + Manajemen Pengguna (`/API/admin/users`) + Manajemen Cache (`/API/admin/cache/*`) |

> **Catatan:** Kredensial akun terdaftar/admin tidak dicantumkan dalam dokumen ini demi keamanan. Hubungi Administrator sistem untuk memperoleh username dan password Anda.

### 2.2 Cara Mengirimkan Token
Hampir seluruh endpoint (selain `/apidocs/` dan `/API/auth/*`) memerlukan JWT Access Token yang dapat dikirim melalui salah satu dari dua metode berikut:

1. **HTTP Header (Direkomendasikan):**
   ```text
   Authorization: Bearer <ACCESS_TOKEN>
   ```
2. **Query Parameter (Khusus Browser `EventSource` SSE, Tag `<img>` WMS, atau Link Unduhan):**
   ```text
   ?token=<ACCESS_TOKEN>
   ```

> **Catatan SSL Self-Signed:** Jika menggunakan `curl` dari terminal internal dengan sertifikat *self-signed*, tambahkan opsi `-k` (`--insecure`).

### 2.3 Login Tamu (Guest Login)
Cocok untuk tampilan dashboard publik yang tidak memerlukan akun terdaftar.

```bash
curl -sk -X POST "http://127.0.0.1:2008/API/auth/guest-login" \
  -H "Content-Type: application/json" \
  -d '{"client_id": "web_dashboard_visitor"}'
```

Contoh respons:
```json
{
  "status": "success",
  "role": "guest",
  "access_token": "eyJhbGciOiJIUzI1Ni...",
  "refresh_token": "eyJhbGciOiJIUzI1Ni...",
  "access_expires_in": 10800,
  "refresh_expires_in": 10800,
  "token_type": "Bearer"
}
```

### 2.4 Login Pengguna Terdaftar / Admin
```bash
curl -sk -X POST "http://127.0.0.1:2008/API/auth/user-login" \
  -H "Content-Type: application/json" \
  -d '{"username": "<USERNAME_ANDA>", "password": "<PASSWORD_ANDA>"}'
```

### 2.5 Memperbarui Token (Refresh Token)
Apabila `access_token` kedaluwarsa (`HTTP 401`), tukarkan `refresh_token` untuk mendapatkan pasangan token baru tanpa login ulang:

```bash
curl -sk -X POST "http://127.0.0.1:2008/API/auth/refresh" \
  -H "Authorization: Bearer <REFRESH_TOKEN>"
```

---

## 3. Panduan Penggunaan Endpoint Data, Metadata, Download, & Health

### 3.1 Mengambil Data (`GET /API/data`)
Digunakan untuk menarik time-series, titik koordinat, profil, atau data observasi dalam format JSON.

```bash
curl -sk -G "http://127.0.0.1:2008/API/data" \
  -H "Authorization: Bearer <ACCESS_TOKEN>" \
  --data-urlencode "datatype=model" \
  --data-urlencode "dataname=inacawo_wrf_2d" \
  --data-urlencode "lat=-6.20" \
  --data-urlencode "lon=106.85" \
  --data-urlencode "var=T2,U10,V10" \
  --data-urlencode "starttime=2026-12-07T00:00:00" \
  --data-urlencode "endtime=2026-12-08T00:00:00"
```

**Header Diagnostik pada Respons:**
- `X-Cache`: `HIT` (dari Redis), `MISS` (diambil dari upstream), atau `BYPASS`.
- `X-Singleflight`: `LEADER` (penarik utama ke upstream) atau `FOLLOWER` (menunggu hasil leader agar tidak menduplikasi beban upstream).
- `X-Upstream-Time`: Waktu respons dari server upstream dalam milidetik (contoh: `354.2ms`).

**Validasi Variabel Otomatis (`HTTP 422`):**
Jika parameter `var` berisi nama variabel yang tidak dikenal pada dataset tersebut, sistem akan langsung mengembalikan `HTTP 422` beserta daftar `available_variables` yang valid.

### 3.2 Menangani Query Rentang Panjang (Async Background Jobs)
Untuk permintaan data berukuran sangat besar (misalnya rentang multi-bulan/multi-tahun), sistem dapat mengembalikan `HTTP 202 Accepted` berisi `job_id`:

```json
{
  "status": "processing",
  "job_id": "5a616c94-e4bc-4e70-95ff-c6f63175845a",
  "check_status_url": "/API/data/jobs/5a616c94-e4bc-4e70-95ff-c6f63175845a",
  "result_url": "/API/data/jobs/5a616c94-e4bc-4e70-95ff-c6f63175845a/result"
}
```

1. **Cek Status Job** (lakukan polling berkala sampai `status` menjadi `"completed"` atau `"failed"`):
   ```bash
   curl -sk "http://127.0.0.1:2008/API/data/jobs/<JOB_ID>" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"
   ```
2. **Ambil Hasil Akhir** (setelah status `"completed"`):
   ```bash
   curl -sk "http://127.0.0.1:2008/API/data/jobs/<JOB_ID>/result" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"
   ```

### 3.3 Mengunduh Dataset (`GET /API/download`)
Mengunduh data secara *streaming* ke file lokal (timeout upstream: `120` detik):

```bash
curl -sk -OJ "http://127.0.0.1:2008/API/download?datatype=model&dataname=inawaves&var=hs&lat=-6.1&lon=106.8&starttime=2026-12-07T00:00:00&endtime=2026-12-08T00:00:00&format=csv" \
  -H "Authorization: Bearer <ACCESS_TOKEN>"
```

### 3.4 Inspeksi Metadata (`GET /API/metadata1` & `/API/metadata2`)
Digunakan untuk melihat daftar variabel, rentang waktu tersedia, dimensi, dan atribut dataset sebelum melakukan query data:

```bash
# Metadata ringkas (variabel & waktu tersedia)
curl -sk "http://127.0.0.1:2008/API/metadata1?datatype=model&dataname=inacawo_ocean_2d" \
  -H "Authorization: Bearer <ACCESS_TOKEN>"

# Metadata detail
curl -sk "http://127.0.0.1:2008/API/metadata2?datatype=obs&dataname=maws" \
  -H "Authorization: Bearer <ACCESS_TOKEN>"
```

### 3.5 Monitoring Kesehatan Data (`GET /API/health/*`)
Memantau status ketersediaan dan kesegaran data di backend (di-cache 60 detik):

```bash
# Ringkasan seluruh pipeline
curl -sk "http://127.0.0.1:2008/API/health/summary" -H "Authorization: Bearer <ACCESS_TOKEN>"

# Status spesifik per kategori
curl -sk "http://127.0.0.1:2008/API/health/model/forecast" -H "Authorization: Bearer <ACCESS_TOKEN>"
curl -sk "http://127.0.0.1:2008/API/health/obs/maws" -H "Authorization: Bearer <ACCESS_TOKEN>"
curl -sk "http://127.0.0.1:2008/API/health/radar/weather" -H "Authorization: Bearer <ACCESS_TOKEN>"
curl -sk "http://127.0.0.1:2008/API/health/satellite/himawari" -H "Authorization: Bearer <ACCESS_TOKEN>"
```

---

## 4. Panduan Layanan TCFPS WMS & Petir (Lightning)

Seluruh endpoint di bawah prefix `/API/TCFPS/*` secara otomatis meneruskan permintaan ke server WMS/Lightning internal dengan autentikasi `X-API-Key` di sisi server. Client cukup menyertakan **JWT Access Token**.

### 4.1 Daftar Layer WMS (`GET /API/TCFPS/metadata/wms/layers`)
```bash
curl -sk "http://127.0.0.1:2008/API/TCFPS/metadata/wms/layers" \
  -H "Authorization: Bearer <ACCESS_TOKEN>"
```

### 4.2 Layanan OGC WMS (`GET /API/TCFPS/wms`)
Mendukung operasi standar OGC WMS: `GetMap`, `GetCapabilities`, dan `GetFeatureInfo` (termasuk pengambilan *time-series* `GetFeatureInfo` dengan batas timeout **120 detik**).

```bash
# Contoh GetMap (simpan sebagai PNG)
curl -sk "http://127.0.0.1:2008/API/TCFPS/wms?service=WMS&request=GetMap&layers=<NAMA_LAYER>&bbox=95,-11,141,6&width=512&height=512&srs=EPSG:4326&format=image/png" \
  -H "Authorization: Bearer <ACCESS_TOKEN>" \
  -o tile.png

# Contoh GetFeatureInfo (series)
curl -sk "http://127.0.0.1:2008/API/TCFPS/wms?service=WMS&request=GetFeatureInfo&layers=<NAMA_LAYER>&query_layers=<NAMA_LAYER>&bbox=95,-11,141,6&width=512&height=512&i=256&j=256&srs=EPSG:4326&info_format=application/json" \
  -H "Authorization: Bearer <ACCESS_TOKEN>"
```

### 4.3 Arsip WMS Historis (`GET /API/TCFPS/wms/archive`)
Mengambil peta *GetMap* untuk run model historis (timeout: `30` detik):

```bash
curl -sk "http://127.0.0.1:2008/API/TCFPS/wms/archive?service=WMS&request=GetMap&layers=<NAMA_LAYER>&time=2026-12-01T00:00:00Z&bbox=95,-11,141,6&width=512&height=512&srs=EPSG:4326&format=image/png" \
  -H "Authorization: Bearer <ACCESS_TOKEN>" \
  -o archive_tile.png
```

### 4.4 Health & Cache WMS
- Cek kesehatan WMS: `GET /API/TCFPS/wms/health`
- Statistik cache tile/disk WMS: `GET /API/TCFPS/wms/cache/stats`
- Bersihkan cache WMS: `POST /API/TCFPS/wms/cache/clear`

### 4.5 Data Petir Snapshot / Backfill (`GET /API/TCFPS/lightning`)
Parameter query yang tersedia:
- `since_id` *(integer)*: Ambil sambaran dengan ID lebih besar dari cursor ini.
- `start` / `end` *(ISO-8601 UTC)*: Rentang waktu sambaran.
- `bbox` *(string)*: Filter area spasial `minLon,minLat,maxLon,maxLat`.
- `limit` *(1–10000, default 1000)* & `offset` *(default 0)*: Paginasi.
- `format`: Format keluaran (misalnya `geojson`).

```bash
curl -sk "http://127.0.0.1:2008/API/TCFPS/lightning?bbox=105,-8,110,-5&limit=500&format=geojson" \
  -H "Authorization: Bearer <ACCESS_TOKEN>"
```

### 4.6 Live Stream Petir Real-Time via SSE (`GET /API/TCFPS/lightning/stream`)
Menyediakan aliran data petir secara *real-time* (`text/event-stream`). Alias `/API/TCFPS/lightning/streams` juga didukung.

Parameter query:
- `backfill_minutes` *(1–1440)*: Kirim data N menit terakhir terlebih dahulu, lalu lanjut *live*.
- `since_id` *(integer)*: Lanjutkan stream setelah ID tertentu.
- `bbox`: Filter spasial `minLon,minLat,maxLon,maxLat`.
- `token`: JWT Access Token (khusus untuk `EventSource` di browser yang tidak bisa mengirim header `Authorization`).

**Contoh cURL:**
```bash
curl -skN "http://127.0.0.1:2008/API/TCFPS/lightning/stream?backfill_minutes=15&bbox=95,-11,141,6" \
  -H "Authorization: Bearer <ACCESS_TOKEN>"
```

**Contoh Browser JavaScript (`EventSource`):**
```javascript
const url = `http://127.0.0.1:2008/API/TCFPS/lightning/stream?backfill_minutes=15&token=${encodeURIComponent(accessToken)}`;
const es = new EventSource(url);
es.onmessage = (event) => {
  console.log("Sambaran baru:", JSON.parse(event.data));
};
es.onerror = (err) => {
  console.error("Koneksi SSE terganggu:", err);
};
```

---

## 5. Panduan Fitur Administrator

Endpoint pada bagian ini hanya dapat diakses oleh peran **`admin`** atau **`super_admin`** (menggunakan JWT Admin). Khusus endpoint manajemen cache, tersedia pula akses *least-privilege* menggunakan header `X-Cache-Clear-Key`.

### 5.1 Manajemen Akun Pengguna (`/API/admin/users`)
Seluruh username dan hash password disimpan terenkripsi di database lokal `users.db`.

1. **Tambah Pengguna Baru (`POST /API/admin/users`):**
   ```bash
   curl -sk -X POST "http://127.0.0.1:2008/API/admin/users" \
     -H "Authorization: Bearer <ADMIN_ACCESS_TOKEN>" \
     -H "Content-Type: application/json" \
     -d '{"username": "operator_baru", "password": "<PASSWORD_KUAT>", "role": "operator"}'
   ```
   *(Role yang umum digunakan: `user`, `operator`, `analyst`, `forecaster`, `admin`.)*

2. **Lihat Daftar Pengguna (`GET /API/admin/users`):**
   ```bash
   curl -sk "http://127.0.0.1:2008/API/admin/users" \
     -H "Authorization: Bearer <ADMIN_ACCESS_TOKEN>"
   ```

3. **Hapus Pengguna (`DELETE /API/admin/users/<username>`):**
   ```bash
   curl -sk -X DELETE "http://127.0.0.1:2008/API/admin/users/operator_baru" \
     -H "Authorization: Bearer <ADMIN_ACCESS_TOKEN>"
   ```

### 5.2 Manajemen Cache Terpadu (`/API/admin/cache/*`)

1. **Cek Status Cache FE & Backend (`GET /API/admin/cache/status`):**
   ```bash
   curl -sk "http://127.0.0.1:2008/API/admin/cache/status" \
     -H "Authorization: Bearer <ADMIN_ACCESS_TOKEN>"
   ```

2. **Bersihkan Cache (`POST` atau `DELETE /API/admin/cache/clear`):**
   Target yang tersedia pada parameter `target` (bisa digabung dengan koma):
   - `all` *(default)*: Bersihkan seluruh cache FE dan Backend.
   - `fe`: Bersihkan seluruh cache FE (`fe_redis` + `fe_metadata_vars`).
   - `fe_redis`: Hanya cache respons Redis milik FE (prefix `mandala_fe_`).
   - `fe_metadata_vars`: Hanya cache daftar variabel metadata di memori worker.
   - `flask` / `s3` / `jobs`: Cache di sisi Dashboard Backend (tambahkan `&include_running=true` jika ingin membatalkan job yang sedang berjalan).

   ```bash
   # Contoh: Bersihkan hanya cache FE menggunakan JWT Admin
   curl -sk -X POST "http://127.0.0.1:2008/API/admin/cache/clear?target=fe" \
     -H "Authorization: Bearer <ADMIN_ACCESS_TOKEN>"

   # Contoh: Bersihkan cache FE menggunakan X-Cache-Clear-Key (untuk skrip otomasi)
   curl -sk -X POST "http://127.0.0.1:2008/API/admin/cache/clear?target=fe" \
     -H "X-Cache-Clear-Key: <CACHE_CLEAR_API_KEY>"
   ```

---

## 6. Menggunakan Antarmuka & SDK Klien

### 6.1 Swagger UI Interaktif
Cara tercepat mencoba seluruh endpoint tanpa menulis kode:
1. Buka `http://127.0.0.1:2008/apidocs/` di browser (terima peringatan sertifikat jika menggunakan *self-signed SSL*).
2. Jalankan endpoint `POST /API/auth/guest-login` atau `POST /API/auth/user-login`, lalu salin nilai `access_token`.
3. Klik tombol **Authorize** di kanan atas, masukkan `Bearer <access_token>`, lalu klik **Authorize** dan **Close**.
4. Pilih endpoint mana pun, klik **Try it out**, isi parameter, lalu klik **Execute**.

### 6.2 Aplikasi Web Uji (`web_test_app`)
Tersedia aplikasi web standalone di direktori `frontend/web_test_app/` untuk menguji login RBAC, tampilan data, inspeksi metadata, unduh dataset, dan panel admin:
```bash
python3 -m http.server 8080 --directory frontend/web_test_app
```
Buka `http://localhost:8080` di browser Anda.

### 6.3 Python SDK (`client.py`)
Modul [client.py](./client.py) menyediakan kelas `MandalaAPIClient` dengan auto-refresh token:

```python
from client import MandalaAPIClient

client = MandalaAPIClient(base_url="http://127.0.0.1:2008")

# Login (pilih guest atau user)
client.login_guest()
# atau: client.login_user(username="<USERNAME>", password="<PASSWORD>")

# Ambil data & metadata
data = client.get_data(datatype="model", dataname="inacawo_wrf_2d", lat=-6.2, lon=106.8)
meta = client.get_metadata1(datatype="model", dataname="inacawo_wrf_2d")

# Akses TCFPS WMS & Lightning
layers = client.get_wms_layers()
strokes = client.get_lightning(bbox="105,-8,110,-5", limit=100)
```

### 6.4 JavaScript SDK (`mms_client.js`)
Modul [mms_client.js](./mms_client.js) menyediakan kelas `MMSDashboardClient` untuk aplikasi web, termasuk fitur `getDataChunked()` untuk memecah permintaan rentang tanggal panjang menjadi potongan otomatis (default per 14 hari):

```html
<script src="mms_client.js"></script>
<script>
  async function main() {
    const client = new MMSDashboardClient("http://127.0.0.1:2008");
    await client.loginGuest();

    // Query standar
    const data = await client.getData({
      datatype: "model",
      dataname: "inacawo_wrf_2d",
      lat: -6.2,
      lon: 106.8
    });
    console.log(data);

    // Query rentang panjang otomatis dipecah per 14 hari
    const longData = await client.getDataChunked(
      {
        datatype: "obs",
        dataname: "maws",
        bmkgid: "MMS1_MAWS_21",
        starttime: "2026-10-01T00:00:00",
        endtime: "2026-12-01T00:00:00"
      },
      14,
      (done, total) => console.log(`Progress: ${done}/${total}`)
    );
  }
  main();
</script>
```

---

## 7. Referensi Caching, Timeout, & Otomasi

### 7.1 Kebijakan TTL Cache Dinamis (Redis)
| Jenis Permintaan | Durasi Cache (Default) | Keterangan |
| :--- | :--- | :--- |
| Query Data Historical (`endtime` > 6 jam lalu) | **6 Jam** (`21.600s`) | Data historis bersifat final |
| Query Data Model Prakiraan | **30 Menit** (`1.800s`) | Otomatis dibersihkan lebih awal saat model baru masuk |
| Query Data Observasi & Radar/Grid | **5 Menit** (`300s`) | Data mendekati *near-realtime* |
| Metadata (`/API/metadata1`, `/metadata2`) | **10 Menit** (`600s`) | Struktur variabel & dimensi |
| WMS Layers (`/API/TCFPS/metadata/wms/layers`) | **5 Menit** (`300s`) | Daftar layer WMS |
| Health (`/API/health/*`) | **1 Menit** (`60s`) | Status pipeline |

> **Optimasi Koordinat Model:** Koordinat `lat`/`lon` pada query model dibulatkan ke 2 angka di belakang koma (`MODEL_COORD_PRECISION=2`, ~1,1 km) sebagai kunci cache agar permintaan di titik berdekatan dapat langsung memanfaatkan hasil cache yang sama.

### 7.2 Batas Timeout per Endpoint
| Kategori Endpoint | Connect Timeout | Read Timeout |
| :--- | :---: | :---: |
| Metadata, Health, Admin Cache, WMS Health/Layers | `20s` | `10s` |
| WMS Archive (`/API/TCFPS/wms/archive`) & Lightning Snapshot | `20s` | `30s` |
| Data (`/API/data`) | `20s` | `45s` |
| **WMS Service (`/API/TCFPS/wms`, termasuk `GetFeatureInfo`)** | **`20s`** | **`120s`** |
| Download (`/API/download`) | `20s` | `120s` |
| Lightning Live Stream SSE (`/API/TCFPS/lightning/stream`) | `20s` | *Unlimited* (`None`) |

### 7.3 Skrip Otomasi Pendukung (Untuk Operator)
- **Model Update Watcher (`watch_model_updates.py`):** Berjalan otomatis lewat cron setiap 15 menit (menit ke-5, 20, 35, 50). Memeriksa pembaruan runtime model di backend dan otomatis membersihkan cache FE ketika model baru tersedia. Log tersimpan di `model_watcher.log`.
- **Cache Pre-warmer (`prewarm_cache.py`):** Skrip opsional untuk mengisi cache Redis lebih dulu bagi lokasi default (41 kota besar Indonesia & 185 kecamatan Jabodetabek di `prewarm_locations.json`):
  ```bash
  python3 prewarm_cache.py --once
  ```

---

## 8. Daftar Kode Status HTTP & Pemecahan Masalah

| Kode HTTP | Arti | Penyebab Umum & Solusi |
| :---: | :--- | :--- |
| `200 OK` | Berhasil | Data/gambar/metadata berhasil dikembalikan. |
| `201 Created` | Akun Dibuat | Akun pengguna baru berhasil ditambahkan oleh Admin. |
| `202 Accepted` | Diproses di Latar | Query terlalu besar untuk sinkron; gunakan `job_id` untuk polling di `/API/data/jobs/<job_id>`. |
| `400 Bad Request` | Parameter Salah | Periksa format parameter query atau JSON body (misal `target` cache tidak valid). |
| `401 Unauthorized` | Token Tidak Valid/Expired | Pastikan header `Authorization: Bearer <token>` terpasang, atau perbarui token lewat `/API/auth/refresh`. |
| `403 Forbidden` | Akses Ditolak | Endpoint khusus `admin`/`super_admin` atau `X-Cache-Clear-Key` salah. |
| `404 Not Found` | Tidak Ditemukan | URL endpoint salah, `job_id` tidak ada, atau data tidak tersedia di S3/backend. |
| `422 Unprocessable Entity` | Variabel Tidak Valid | Nama variabel di `var=` tidak tersedia pada dataset; gunakan nilai dari `available_variables` di body respons. |
| `500 Internal Server Error` | Kesalahan Server | Umumnya diteruskan dari server upstream (Backend/WMS) saat pemrosesan data gagal. Cek parameter rentang waktu/dataset atau laporkan ke tim operasional dengan menyertakan parameter & waktu kejadian. |
| `502 Bad Gateway` | Upstream Tidak Terjangkau | Server Backend atau WMS sedang tidak aktif/terputus jaringan. Coba beberapa saat lagi atau hubungi tim operasional. |
| `504 Gateway Timeout` | Upstream Timeout | Permintaan melebihi batas timeout (lihat Tabel 7.2). Perkecil rentang waktu (`starttime`–`endtime`), kurangi jumlah variabel, atau gunakan `getDataChunked()`. |

---

## 9. Referensi Dokumen Terkait
- Panduan penggunaan API (EN / ID): [API_USAGE_GUIDE.md](./API_USAGE_GUIDE.md), [API_USAGE_GUIDE_ID.md](./API_USAGE_GUIDE_ID.md)
- Dokumentasi klien web uji coba: [web_test_app/README.md](./web_test_app/README.md)
