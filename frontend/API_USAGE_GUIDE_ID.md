# Panduan Penggunaan API Mandala MMS Web Dashboard (Versi Bahasa Indonesia)

Panduan ini berisi instruksi langkah demi langkah untuk melakukan autentikasi, manajemen pengguna, dan pemanggilan data menggunakan **cURL**, **Python**, **JavaScript**, atau **Swagger UI**.

---

## 1. Ringkasan & Konfigurasi Awal

- **URL Utama (Base URL)**: `http://127.0.0.1:2008` (Port default: `2008`)
- **Dokumentasi Swagger**: `http://localhost:2008/apidocs/`
- **Mekanisme Keamanan**: Flask-JWT-Extended (Bearer Token Auth)
- **Akun Demo Bawaan (Pre-seeded Accounts)** *(ubah di `.env` untuk produksi)*:
  - **Admin**: Username `admin` | Password `demo-admin-pass`
  - **User**: Username `user` | Password `demo-user-pass`

### Cara Menjalankan Server API

#### Opsi A: Menggunakan Docker Compose (Direkomendasikan)
```bash
docker compose up --build -d
```

#### Opsi B: Eksekusi Python Langsung
```bash
python3 api.py
```

---

## 2. Langkah-Langkah Autentikasi

Seluruh endpoint terproteksi membutuhkan **JWT Access Token** yang dikirimkan melalui header `Authorization`:
`Authorization: Bearer <access_token>`

### Opsi A: Login Tamu / Publik (Akses Publik)
Untuk pengunjung umum MMS Web Dashboard yang tidak memiliki akun terdaftar.

**Perintah cURL**:
```bash
curl -X POST http://127.0.0.1:2008/API/auth/guest-login \
     -H "Content-Type: application/json" \
     -d '{"client_id": "pengunjung_publik_browser"}'
```

**Respon**:
```json
{
  "status": "success",
  "role": "guest",
  "access_token": "eyJhbGciOiJIUzI1Ni...",
  "refresh_token": "eyJhbGciOiJIUzI1Ni...",
  "access_expires_in": 900,
  "refresh_expires_in": 86400,
  "token_type": "Bearer"
}
```

---

### Opsi B: Login Pengguna Terdaftar / Admin
Untuk operator, analis, atau administrator yang terdaftar.

**Perintah cURL**:
```bash
curl -X POST http://127.0.0.1:2008/API/auth/user-login \
     -H "Content-Type: application/json" \
     -d '{"username": "admin", "password": "demo-admin-pass"}'
```

**Respon**:
```json
{
  "status": "success",
  "username": "admin",
  "role": "admin",
  "access_token": "eyJhbGciOiJIUzI1Ni...",
  "refresh_token": "eyJhbGciOiJIUzI1Ni...",
  "access_expires_in": 3600,
  "refresh_expires_in": 604800,
  "token_type": "Bearer"
}
```

---

## 3. Pembaruan Token (Token Renewal / Refresh)

Jika Access Token kadaluarsa (`401 Unauthorized`), gunakan **Refresh Token** untuk mendapatkan pasangan Access Token & Refresh Token baru tanpa perlu memasukkan kredensial ulang.

**Perintah cURL**:
```bash
curl -X POST http://127.0.0.1:2008/API/auth/refresh \
     -H "Authorization: Bearer <REFRESH_TOKEN_ANDA>"
```

**Respon**:
```json
{
  "status": "success",
  "role": "admin",
  "access_token": "eyJhbGciOiJIUzI1Ni... (BARU)",
  "refresh_token": "eyJhbGciOiJIUzI1Ni... (BARU)",
  "token_type": "Bearer"
}
```

---

## 4. Manajemen Akun Pengguna oleh Admin

Administrator (`role: "admin"`) dapat mengelola akun pengguna terdaftar untuk dashboard MMS.

### A. Membuat Akun Pengguna Baru
```bash
curl -X POST http://127.0.0.1:2008/API/admin/users \
     -H "Authorization: Bearer <ACCESS_TOKEN_ADMIN>" \
     -H "Content-Type: application/json" \
     -d '{"username": "operator1", "password": "password123", "role": "operator"}'
```

### B. Menampilkan Daftar Seluruh Akun Pengguna
```bash
curl -X GET http://127.0.0.1:2008/API/admin/users \
     -H "Authorization: Bearer <ACCESS_TOKEN_ADMIN>"
```

### C. Menghapus / Menonaktifkan Akun Pengguna
```bash
curl -X DELETE http://127.0.0.1:2008/API/admin/users/operator1 \
     -H "Authorization: Bearer <ACCESS_TOKEN_ADMIN>"
```

---

## 5. Mengambil Data API

Endpoint data terproteksi oleh `@jwt_required()` dan mengembalikan respon langsung.

### Pemanggilan Endpoint Data
```bash
curl -X GET "http://127.0.0.1:2008/API/data?datatype=model&dataname=inacawo_wrf_2d&var=TEMP" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"
```

---

## 5.1 Mengambil Status & Health Monitoring (`/API/health/*`)

Endpoint health memonitor ketersediaan data, jumlah records, dan status pipeline data cuaca/laut:

### A. Ringkasan Status Keseluruhan (Summary)
```bash
curl -X GET "http://127.0.0.1:2008/API/health/summary" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"
```

### B. Status Per Instrumen / Kategori
```bash
# Model Prediksi (INAFLOWS, INAWAVES, WRF)
curl -X GET "http://127.0.0.1:2008/API/health/model/forecast" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"

# Marine AWS (MAWS)
curl -X GET "http://127.0.0.1:2008/API/health/obs/maws" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"

# Radar Cuaca
curl -X GET "http://127.0.0.1:2008/API/health/radar/weather" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"

# Satelit Himawari-9 (Bisa juga menggunakan alias /satellite/hima)
curl -X GET "http://127.0.0.1:2008/API/health/satellite/himawari" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"
```

---

## 5.2 Mengakses Pekerjaan Asinkronus / Background Jobs (`/API/data/jobs/*`)

Jika query data meminta rentang waktu yang sangat panjang (misal > 30 hari atau multi-tahun), backend akan mengembalikan respons `HTTP 202 Accepted` berisi `job_id`:

```json
{
  "status": "processing",
  "job_id": "5a616c94-e4bc-4e70-95ff-c6f63175845a",
  "check_status_url": "/API/data/jobs/5a616c94-e4bc-4e70-95ff-c6f63175845a",
  "result_url": "/API/data/jobs/5a616c94-e4bc-4e70-95ff-c6f63175845a/result"
}
```

### A. Memeriksa Status Pengerjaan (Job Status)
```bash
curl -X GET "http://127.0.0.1:2008/API/data/jobs/5a616c94-e4bc-4e70-95ff-c6f63175845a" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"
```
*Status yang mungkin muncul:* `"processing"`, `"completed"`, atau `"failed"`.

### B. Mengambil Hasil Akhir (Job Result)
Jika status sudah `"completed"`, ambil hasil data melalui URL hasil:
```bash
curl -X GET "http://127.0.0.1:2008/API/data/jobs/5a616c94-e4bc-4e70-95ff-c6f63175845a/result" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"
```

---

## 6. Implementasi Client

### Metode 1: Menggunakan Python Client (`client.py`)
Jalankan skrip client Python yang telah disediakan:
```bash
python3 client.py
```

Atau gunakan dalam kode Python:
```python
from client import MandalaAPIClient

client = MandalaAPIClient(base_url="http://127.0.0.1:2008")
client.login_user(username="admin", password="demo-admin-pass")

# Mengambil data langsung
data = client.get_data(datatype="model", dataname="inacawo_wrf_2d")
print("Data Respon:\n", data)
```

---

### Metode 2: Menggunakan Web Browser (`mms_client.js`)
Gunakan `mms_client.js` pada aplikasi web (HTML/JavaScript) Anda:

```html
<script src="mms_client.js"></script>
<script>
  async function loadDashboardData() {
    const client = new MMSDashboardClient("http://127.0.0.1:2008");
    
    // Login sebagai tamu atau pengguna terdaftar
    await client.loginGuest();
    
    // Ambil data
    const data = await client.getData({ datatype: "model", dataname: "inacawo_wrf_2d" });
    console.log("Data Respon:", data);
  }

  loadDashboardData();
</script>
```

---

### Metode 3: Melalui Swagger UI Interaktif
1. Buka `http://localhost:2008/apidocs/` di browser Anda.
2. Klik tombol **Authorize** di pojok kanan atas Swagger UI.
3. Dapatkan token dari endpoint `/API/auth/user-login` atau `/API/auth/guest-login`.
4. Masukkan `Bearer <ACCESS_TOKEN_ANDA>` pada kolom Authorize.
5. Klik **Try it out** pada endpoint mana saja untuk mengirimkan permintaan manual!

---

## 7. Kode Status HTTP

| Kode Status | Arti | Solusi / Penjelasan |
|---|---|---|
| `200 OK` | Berhasil | Respon data dikembalikan langsung. |
| `201 Created` | Pengguna Dibuat | Akun baru berhasil didaftarkan. |
| `401 Unauthorized` | Token Tidak Ada / Kadaluarsa | Sertakan token Bearer yang valid atau perbarui via `/API/auth/refresh`. |
| `403 Forbidden` | Akses Ditolak | Hak akses Admin diperlukan untuk endpoint ini. |
| `502 Bad Gateway` | Server Utama Bermasalah | Server Dashboard internal tidak terjangkau. |
