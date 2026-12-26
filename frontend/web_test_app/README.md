# MMS Web Dashboard Application & RBAC System (Aplikasi Web Standalone)

Aplikasi web modern ini memanfaatkan **API Mandala MMS Web Dashboard** ([api.py](../api.py)) untuk menampilkan data cuaca/model/grid/observasi, inspeksi metadata, serta menerapkan kebijakan **RBAC (Role-Based Access Control)** berbasis **Flask-JWT-Extended**.

---

## 📁 Lokasi Berkas Aplikasi
Aplikasi ini berada di direktori:
`frontend/web_test_app/`

### Berkas Aplikasi:
- **`index.html`**: Antarmuka web utama dengan navigasi tab terproteksi RBAC & modal autentikasi.
- **`styles.css`**: Desain visual modern berkonsep *Dark Glassmorphism* dengan indikator status dinamis.
- **`app.js`**: Logika aplikasi frontend, manajemen UI berdasarkan peran (role), dan kontrol aksi.
- **`mms_client.js`**: Client browser JavaScript yang menangani autentikasi JWT dan perpanjangan token otomatis.

---

## 🔒 Kebijakan RBAC (Role-Based Access Control)

Aplikasi ini membagi hak akses ke dalam 3 tingkatan peran:

1. **Tamu Publik (Public Guest)**:
   - Akses instan menggunakan Guest Token.
   - Dapat melihat **Data Viewer** dan **Metadata Inspector**.
   - **Dibatasi**: Tidak dapat mengunduh dataset atau mengakses Panel Admin.

2. **Pengguna Terdaftar (Registered User / Operator / Analyst)**:
   - Login menggunakan akun terdaftar (`user` / `demo-user-pass` atau akun operator ciptaan Admin).
   - Dapat melihat data, inspeksi metadata, dan **Mengunduh Dataset (Download Data)**.
   - **Dibatasi**: Tidak dapat mengakses Panel Admin.

3. **Administrator (`role: "admin"`)**:
   - Login menggunakan akun Admin (`admin` / `demo-admin-pass`).
   - Memiliki hak akses penuh ke seluruh fitur.
   - **Panel Admin**: Dapat membuat akun pengguna terdaftar baru dengan custom role (`operator`, `analyst`, `user`, `admin`), melihat daftar seluruh pengguna dari database SQLite, serta menghapus/menonaktifkan akun.

---

## 🚀 Cara Menjalankan & Membuka Aplikasi Web

1. **Pastikan Server API Berjalan**:
   ```bash
   # Menggunakan Docker Compose (Direkomendasikan)
   docker compose up -d

   # Atau eksekusi langsung via Python:
   python3 api.py
   ```

2. **Membuka Aplikasi Web di Browser**:
   Buka file `index.html` langsung di peramban web Anda atau jalankan HTTP server lokal:
   ```bash
   python3 -m http.server 8080 --directory frontend/web_test_app
   ```
   Buka URL: `http://localhost:8080` pada peramban web Anda.
