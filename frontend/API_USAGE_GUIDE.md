# Mandala MMS Web Dashboard API - Manual Usage Guide

This step-by-step guide explains how to authenticate, manage users, and request data using **cURL**, **Python**, **JavaScript**, or **Swagger UI**.

---

## 1. Overview & Setup

- **Base URL**: `http://127.0.0.1:2008` (Default port: `2008`)
- **Swagger Documentation**: `http://localhost:2008/apidocs/`
- **Security Mechanism**: Flask-JWT-Extended (Bearer Token Auth)
- **Default Pre-seeded Demo Accounts** *(change in `.env` for production)*:
  - **Admin**: Username `admin` | Password `demo-admin-pass`
  - **User**: Username `user` | Password `demo-user-pass`

### Starting the API Server

#### Option A: Via Docker Compose (Recommended for Production)
```bash
docker compose up --build -d
```

#### Option B: Direct Python Execution
```bash
python3 api.py
```

---

## 2. Step-by-Step Authentication

All protected endpoints require a valid **JWT Access Token** passed in the `Authorization` header:
`Authorization: Bearer <access_token>`

### Option A: Public Guest Login (Public Access)
For public web dashboard visitors who do not have a registered account.

**cURL Command**:
```bash
curl -X POST http://127.0.0.1:2008/API/auth/guest-login \
     -H "Content-Type: application/json" \
     -d '{"client_id": "public_browser_user"}'
```

**Response**:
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

### Option B: Registered User / Admin Login
For registered operators, analysts, or administrators.

**cURL Command**:
```bash
curl -X POST http://127.0.0.1:2008/API/auth/user-login \
     -H "Content-Type: application/json" \
     -d '{"username": "admin", "password": "demo-admin-pass"}'
```

**Response**:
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

## 3. Token Renewal (Refreshing Expired Tokens)

When your Access Token expires (`401 Unauthorized`), use your **Refresh Token** to obtain a new Access & Refresh Token pair without re-entering credentials.

**cURL Command**:
```bash
curl -X POST http://127.0.0.1:2008/API/auth/refresh \
     -H "Authorization: Bearer <YOUR_REFRESH_TOKEN>"
```

**Response**:
```json
{
  "status": "success",
  "role": "admin",
  "access_token": "eyJhbGciOiJIUzI1Ni... (NEW)",
  "refresh_token": "eyJhbGciOiJIUzI1Ni... (NEW)",
  "token_type": "Bearer"
}
```

---

## 4. Admin User Account Management

Administrators (`role: "admin"`) can manage accounts for registered users.

### A. Create a New User Account
```bash
curl -X POST http://127.0.0.1:2008/API/admin/users \
     -H "Authorization: Bearer <ADMIN_ACCESS_TOKEN>" \
     -H "Content-Type: application/json" \
     -d '{"username": "operator1", "password": "password123", "role": "operator"}'
```

### B. List All User Accounts
```bash
curl -X GET http://127.0.0.1:2008/API/admin/users \
     -H "Authorization: Bearer <ADMIN_ACCESS_TOKEN>"
```

### C. Delete / Deactivate User Account
```bash
curl -X DELETE http://127.0.0.1:2008/API/admin/users/operator1 \
     -H "Authorization: Bearer <ADMIN_ACCESS_TOKEN>"
```

---

## 5. Fetching API Data

Data endpoints are protected with `@jwt_required()` and return direct responses.

### Fetch Data Endpoint
```bash
curl -X GET "http://127.0.0.1:2008/API/data?datatype=model&dataname=inacawo_wrf_2d&var=TEMP" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"
```

---

## 5.1 System & Data Health Monitoring (`/API/health/*`)

Health endpoints provide availability status, record counts, and pipeline status for models, radars, satellites, and observations:

### A. Overall Health Summary
```bash
curl -X GET "http://127.0.0.1:2008/API/health/summary" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"
```

### B. Per Instrument / Category
```bash
# Weather & Ocean Numerical Models (INAFLOWS, INAWAVES, WRF)
curl -X GET "http://127.0.0.1:2008/API/health/model/forecast" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"

# Marine AWS (MAWS)
curl -X GET "http://127.0.0.1:2008/API/health/obs/maws" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"

# Weather Radar
curl -X GET "http://127.0.0.1:2008/API/health/radar/weather" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"

# Himawari-9 Satellite (also supports /health/satellite/hima)
curl -X GET "http://127.0.0.1:2008/API/health/satellite/himawari" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"
```

---

## 5.2 Asynchronous Background Jobs (`/API/data/jobs/*`)

When querying large date ranges (e.g. multi-month or multi-year datasets), the backend returns `HTTP 202 Accepted` with background job details:

```json
{
  "status": "processing",
  "job_id": "5a616c94-e4bc-4e70-95ff-c6f63175845a",
  "check_status_url": "/API/data/jobs/5a616c94-e4bc-4e70-95ff-c6f63175845a",
  "result_url": "/API/data/jobs/5a616c94-e4bc-4e70-95ff-c6f63175845a/result"
}
```

### A. Poll Job Status
```bash
curl -X GET "http://127.0.0.1:2008/API/data/jobs/5a616c94-e4bc-4e70-95ff-c6f63175845a" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"
```

### B. Fetch Completed Result
Once status transitions to `"completed"`, retrieve the dataset:
```bash
curl -X GET "http://127.0.0.1:2008/API/data/jobs/5a616c94-e4bc-4e70-95ff-c6f63175845a/result" \
     -H "Authorization: Bearer <ACCESS_TOKEN>"
```

---

## 6. Client Implementations

### Method 1: Using Python Client (`client.py`)
Run the built-in python client script directly:
```bash
python3 client.py
```

Or use in python:
```python
from client import MandalaAPIClient

client = MandalaAPIClient(base_url="http://127.0.0.1:2008")
client.login_user(username="admin", password="demo-admin-pass")

# Fetch data automatically
data = client.get_data(datatype="model", dataname="inacawo_wrf_2d")
print("Data:\n", data)
```

---

### Method 2: Using Web Browser (`mms_client.js`)
Include `mms_client.js` in your HTML/JavaScript web application:

```html
<script src="mms_client.js"></script>
<script>
  async function loadDashboardData() {
    const client = new MMSDashboardClient("http://127.0.0.1:2008");
    
    // Login as guest or user
    await client.loginGuest();
    
    // Fetch data
    const data = await client.getData({ datatype: "model", dataname: "inacawo_wrf_2d" });
    console.log("Data:", data);
  }

  loadDashboardData();
</script>
```

---

### Method 3: Interactive Swagger UI
1. Open `http://localhost:2008/apidocs/` in your browser.
2. Click **Authorize** (top right of Swagger UI).
3. Obtain a token from `/API/auth/user-login` or `/API/auth/guest-login`.
4. Enter `Bearer <YOUR_ACCESS_TOKEN>` in the Authorize modal.
5. Click **Try it out** on any endpoint to send manual requests!

---

## 7. Response Status Codes

| Status Code | Meaning | Solution |
|---|---|---|
| `200 OK` | Success | Response payload returned cleanly. |
| `201 Created` | User Created | Account created successfully. |
| `401 Unauthorized` | Token Missing / Expired | Provide valid Bearer token or renew via `/API/auth/refresh`. |
| `403 Forbidden` | Access Denied | Admin permissions required for this endpoint. |
| `502 Bad Gateway` | Downstream Server Error | Dashboard server unreachable. |
