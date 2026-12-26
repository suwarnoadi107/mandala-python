# Mandala MMS Web Dashboard API - Technical Documentation

Dokumentasi resmi untuk **Mandala MMS Web Dashboard API**. API ini dibangun menggunakan **Flask** dan diamankan menggunakan **Flask-JWT-Extended** (Bearer Token) serta Enkripsi Tingkat Tinggi **AES-256-CBC** pada Database at Rest.

---

## 🏛️ Arsitektur Sistem & Keamanan (Decoupled Auth & AES-256 Encryption)

API ini dirancang dengan pendekatan **Independent & Decoupled Architecture**:

1. **Management User Mandiri (Tim A)**: API mengelola autentikasi dan otorisasi menggunakan database SQLite internal (`users.db`).
2. **Enkripsi Kredensial Database (Data-at-Rest)**: 
   - Username dan Password Hash pada `users.db` di-enkripsi menggunakan algoritma **AES-256-CBC** dengan kunci `DB_ENCRYPTION_KEY`.
   - **Username (`ENC:U:...`)**: Di-enkripsi secara deterministik menggunakan IV yang diturunkan via HMAC-SHA256 untuk memungkinkan query `WHERE username = ?` tanpa menyimpan plaintext username di database.
   - **Password Hash (`ENC:P:...`)**: Di-enkripsi menggunakan AES-256-CBC dengan random IV.
   - **Auto Migration**: `init_db()` melakukan migrasi dan enkripsi otomatis pada database eksisting saat server berjalan.
3. **Isolasi Konfigurasi Lingkungan (`.env`)**: Seluruh kredensial awal, rahasia JWT, dan kunci enkripsi disimpan terpisah pada file `.env` dan diisolasi dari kontrol versi git.
4. **Kewenangan Otorisasi & Batas Data pada Tim B**: Hak Akses tampilan Dashboard & Batas Data (Query Date Range / Retention Limits) diserahkan **100% kepada kewenangan Tim B (Web Dashboard)**. API Tim A bertindak murni sebagai *Data Provider & Processing Engine*.
5. **Keamanan Jaringan (Data-in-Transit)**: Seluruh komunikasi dikawal oleh **HTTPS (TLS/SSL)** untuk menjamin kerahasiaan data dalam jaringan.

---

## ⚙️ Konfigurasi File `.env`

Buat file `.env` di root direktori dengan struktur berikut:

```env
# Database Configuration & Encryption Key
USER_DB_PATH=users.db
DB_ENCRYPTION_KEY=change-me-local-demo-db-encryption-key

# JWT Authentication Secret Key
JWT_SECRET_KEY=change-me-local-demo-jwt-secret-key-32bytes

# Seed User Credentials (change in production!)
ADMIN_USERNAME=admin
ADMIN_PASSWORD=demo-admin-pass

SUPER_ADMIN_USERNAME=super_admin
SUPER_ADMIN_PASSWORD=demo-superadmin-pass

USER_USERNAME=user
USER_PASSWORD=demo-user-pass

# Server URL Configuration
DASHBOARD_SERVER_URL=http://127.0.0.1:18450
```

---

## 🔑 Akun Default (Pre-seeded Accounts)

Saat database pertama kali diinisialisasi, sistem secara otomatis menyediakan akun bawaan (yang langsung di-enkripsi di database):

| Username | Password | Role | Keterangan |
| :--- | :--- | :--- | :--- |
| **`super_admin`** | `demo-superadmin-pass` | `super_admin` | Akun Root Super Admin (Dilindungi dari penghapusan) |
| **`admin`** | `demo-admin-pass` | `admin` | Akun Root Administrator (Dilindungi dari penghapusan) |
| **`user`** | `demo-user-pass` | `user` | Akun Pengguna Terdaftar Standar |

---

## ⏱️ Durasi Masa Berlaku Token (Role-based Expiry)

- **`admin` / `super_admin` / `forecaster`**: Access Token (7 Hari) & Refresh Token (7 Hari)
- **`user` / `operator` / Custom Roles**: Access Token (12 Jam) & Refresh Token (12 Jam)
- **`guest`**: Access Token (3 Jam) & Refresh Token (3 Jam)

---

## 🚀 Ringkasan Endpoint API

### 1. Autentikasi (`/API/auth`)
* `POST /API/auth/user-login`: Autentikasi user terdaftar / admin untuk mendapatkan Access & Refresh Token.
* `POST /API/auth/guest-login`: Autentikasi anonim/guest.
* `POST /API/auth/refresh`: Memperbarui Access Token & Refresh Token baru menggunakan Refresh Token yang valid.

### 2. Manajemen User Admin (`/API/admin/users`) *(Wajib Role Admin)*
* `POST /API/admin/users`: Membuat akun pengguna baru (username & password di-enkripsi otomatis di DB).
* `GET /API/admin/users`: Melihat daftar seluruh akun pengguna terdaftar (username di-dekripsi untuk admin).
* `DELETE /API/admin/users/<username>`: Menghapus akun pengguna tertentu (Root admin dilindungi).

### 3. Data & Metadata (`/API/*`) *(Wajib Header `Authorization: Bearer <token>`)*
* `GET /API/data`: Mengambil data observasi, model cuaca (WRF), radar, satelit, dll.
* `GET /API/download`: Mendownload berkas data hasil olahan (streaming download).
* `GET /API/metadata1`: Mengambil metadata variabel & ketersediaan dataset.
* `GET /API/metadata2`: Mengambil metadata tambahan / struktur spasial-temporal.

### 4. Health & Status Monitoring (`/API/health/*`) *(Wajib Header `Authorization: Bearer <token>`)*
* `GET /API/health` / `GET /API/health/summary`: Ringkasan status ketersediaan & jumlah baris seluruh data.
* `GET /API/health/model/forecast`: Model cuaca & laut numerik (INAFLOWS, INAWAVES, WRF, dll).
* `GET /API/health/obs`: Gabungan seluruh instrumen observasi.
* `GET /API/health/obs/maws`: Marine Automatic Weather Station (MAWS).
* `GET /API/health/obs/vaws`: Vessel Automatic Weather Station (VAWS).
* `GET /API/health/obs/svp`: Surface Velocity Profiler (Drifter Buoy).
* `GET /API/health/obs/arvor_i`: Profiling float Arvor I.
* `GET /API/health/obs/arvor_c`: Profiling float Arvor C.
* `GET /API/health/radar/hf`: High-Frequency Radar (Bada & Sega).
* `GET /API/health/radar/weather`: Radar Cuaca (seluruh lokasi & parameter).
* `GET /API/health/satellite/himawari`: Citra Satelit Himawari-9 (Band B01-B16 & Produk RGB, alias `/health/satellite/hima`).

### 5. Pekerjaan Latar Belakang / Background Jobs (`/API/data/jobs/*`) *(Wajib Header `Authorization: Bearer <token>`)*
* `GET /API/data/jobs/<job_id>`: Memeriksa status & progres pengerjaan query asinkronus (`processing`, `completed`, `failed`).
* `GET /API/data/jobs/<job_id>/result`: Mengambil dataset lengkap hasil akhir query setelah pekerjaan berstatus `completed`.

---

## 💻 Penggunaan SDK Python (`client.py`)

Gunakan kelas `MandalaAPIClient` untuk kemudahan integrasi di Python:

```python
from client import MandalaAPIClient

# Inisialisasi Client
client = MandalaAPIClient(base_url="http://127.0.0.1:2008")

# 1. Login Akun Admin
client.login_user(username="admin", password="demo-admin-pass")

# 2. Tambah User Baru
client.admin_create_user(username="forecaster1", password="password123", role="forecaster")

# 3. Ambil Data Sinkronus
data = client.get_data(datatype="model", dataname="inacawo_wrf_2d", var="TEMP")
print("Response Data:", data)

# 4. Ambil Monitoring Health Sistem
health = client.get_health("summary")
print("Health Summary:", health)

# 5. Cek Status & Hasil Job Asinkronus (untuk query rentang panjang)
job_status = client.get_job_status("5a616c94-e4bc-4e70-95ff-c6f63175845a")
print("Job Status:", job_status)
if job_status.get("status") == "completed":
    result_data = client.get_job_result("5a616c94-e4bc-4e70-95ff-c6f63175845a")
    print("Result Data Count:", len(result_data))
```

---

## 🧪 Pengujian Otomatis (Unit Testing)

Jalankan pengujian unit test menggunakan `pytest`:

```bash
pytest
```

Seluruh 47 unit test terverifikasi **100% PASSED**.


