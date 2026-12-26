import os
import json
import requests

class MandalaAPIClient:
    """
    Mandala MMS Web Dashboard API Client.
    Supports Public/Guest access, Registered User login, Admin User Management,
    and automatic JWT Token Renewal via Flask-JWT-Extended.
    """
    def __init__(self, base_url="http://127.0.0.1:2008"):
        self.base_url = base_url.rstrip("/")
        self.access_token = None
        self.refresh_token = None
        self.role = None
        self.username = None

    def login_user(self, username="admin", password="demo-admin-pass"):
        """
        Authenticate as Registered User or Admin and store Access & Refresh Tokens.
        """
        url = f"{self.base_url}/API/auth/user-login"
        resp = requests.post(url, json={"username": username, "password": password})
        resp.raise_for_status()
        data = resp.json()
        
        self.access_token = data["access_token"]
        self.refresh_token = data["refresh_token"]
        self.role = data["role"]
        self.username = data.get("username", username)
        print(f"[+] Logged in as USER/ADMIN '{self.username}' (Role: {self.role}). Access token set.")
        return data

    def login_guest(self, client_id=None):
        """
        Authenticate as Public/Guest and store Guest Access & Refresh Tokens.
        """
        url = f"{self.base_url}/API/auth/guest-login"
        payload = {"client_id": client_id} if client_id else {}
        resp = requests.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()
        
        self.access_token = data["access_token"]
        self.refresh_token = data["refresh_token"]
        self.role = data["role"]
        self.username = "guest"
        print(f"[+] Logged in as PUBLIC GUEST. Access token set.")
        return data

    def renew_tokens(self):
        """
        Renew Access Token and Refresh Token using current Refresh Token.
        """
        if not self.refresh_token:
            raise ValueError("No refresh token available. Please login first.")
        
        url = f"{self.base_url}/API/auth/refresh"
        headers = {"Authorization": f"Bearer {self.refresh_token}"}
        resp = requests.post(url, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        
        self.access_token = data["access_token"]
        self.refresh_token = data["refresh_token"]
        print(f"[+] Successfully renewed tokens (Role: {self.role}).")
        return data

    def request(self, method, endpoint, json_payload=None, params=None, auto_retry_refresh=True):
        """
        Internal request wrapper with automatic token inclusion.
        """
        if not self.access_token:
            print("[!] No access token set. Initializing Public Guest session...")
            self.login_guest()

        url = f"{self.base_url}{endpoint}"
        headers = {"Authorization": f"Bearer {self.access_token}"}

        resp = requests.request(method, url, headers=headers, json=json_payload, params=params)

        if resp.status_code == 401 and auto_retry_refresh and self.refresh_token:
            print("[!] Access token expired (401). Renewing token...")
            self.renew_tokens()
            headers["Authorization"] = f"Bearer {self.access_token}"
            resp = requests.request(method, url, headers=headers, json=json_payload, params=params)

        resp.raise_for_status()

        try:
            return resp.json()
        except Exception:
            return resp.content

    # --- Admin User Management Methods ---
    def admin_create_user(self, username, password, role="user"):
        """
        [Admin Only] Create a new registered user account for the MMS Dashboard.
        """
        return self.request("POST", "/API/admin/users", json_payload={
            "username": username,
            "password": password,
            "role": role
        })

    def admin_list_users(self):
        """
        [Admin Only] List all registered user accounts.
        """
        return self.request("GET", "/API/admin/users")

    def admin_delete_user(self, username):
        """
        [Admin Only] Delete or deactivate a user account.
        """
        return self.request("DELETE", f"/API/admin/users/{username}")

    def admin_get_cache_status(self):
        """
        [Admin Only] Get combined cache status for FE Gateway and Dashboard Backend.
        """
        return self.request("GET", "/API/admin/cache/status")

    def admin_clear_cache(self, target="all", include_running=None, method="POST"):
        """
        [Admin Only] Clear FE Gateway and/or Dashboard Backend caches.
        Args:
            target: 'all' or comma-separated targets (fe, fe_redis, fe_metadata_vars, flask, s3, jobs)
            include_running: Optional bool forwarded to Dashboard Backend when clearing jobs
            method: HTTP method ('POST' or 'DELETE')
        """
        params = {"target": target}
        if include_running is not None:
            params["include_running"] = str(bool(include_running)).lower()
        return self.request(method.upper(), "/API/admin/cache/clear", params=params)

    # --- Protected Data Endpoint Methods ---
    def get_data(self, datatype, dataname, **kwargs):
        params = {"datatype": datatype, "dataname": dataname}
        params.update(kwargs)
        return self.request("GET", "/API/data", params=params)

    def get_metadata1(self, datatype, dataname, **kwargs):
        params = {"datatype": datatype, "dataname": dataname}
        params.update(kwargs)
        return self.request("GET", "/API/metadata1", params=params)

    def get_metadata2(self, datatype, dataname, **kwargs):
        params = {"datatype": datatype, "dataname": dataname}
        params.update(kwargs)
        return self.request("GET", "/API/metadata2", params=params)

    def get_nearby_stations(
        self,
        lat,
        lon,
        radius=None,
        types=None,
        stations=None,
        max_age_days=None,
        starttime=None,
        endtime=None,
        **kwargs,
    ):
        """
        Search nearby observation stations and HF Radar grids within a radius (km).
        """
        params = {"lat": lat, "lon": lon}
        if radius is not None:
            params["radius"] = radius
        if types is not None:
            params["types"] = ",".join(types) if isinstance(types, (list, tuple, set)) else types
        if stations is not None:
            params["stations"] = ",".join(stations) if isinstance(stations, (list, tuple, set)) else stations
        if max_age_days is not None:
            params["max_age_days"] = max_age_days
        if starttime is not None:
            params["starttime"] = starttime
        if endtime is not None:
            params["endtime"] = endtime
        params.update(kwargs)
        return self.request("GET", "/API/nearby-stations", params=params)

    def download_data(self, datatype, dataname, **kwargs):
        params = {"datatype": datatype, "dataname": dataname}
        params.update(kwargs)
        return self.request("GET", "/API/download", params=params)

    def get_health(self, resource="summary", **kwargs):
        """
        Get system & dataset health monitoring status.
        Args:
            resource: Resource path (e.g. 'summary', 'obs/maws', 'obs', 'model/forecast',
                      'radar/weather', 'radar/hf', 'satellite/himawari', 'satellite/hima')
        """
        subpath = resource.strip("/") if resource else "summary"
        return self.request("GET", f"/API/health/{subpath}", params=kwargs)

    # --- Asynchronous Background Job Methods ---
    def get_job_status(self, job_id):
        """
        [Background Jobs] Check the status of an asynchronous data query job.
        """
        clean_id = job_id.strip("/")
        return self.request("GET", f"/API/data/jobs/{clean_id}")

    def get_job_result(self, job_id):
        """
        [Background Jobs] Retrieve the completed result of an asynchronous data query job.
        """
        clean_id = job_id.strip("/")
        return self.request("GET", f"/API/data/jobs/{clean_id}/result")

    # --- TCFPS WMS Gateway Methods ---
    def get_wms_layers(self, **kwargs):
        """
        [TCFPS WMS Service] Retrieve available WMS layers metadata via gateway.
        """
        return self.request("GET", "/API/TCFPS/metadata/wms/layers", params=kwargs)

    def get_wms(self, **kwargs):
        """
        [TCFPS WMS Service] Query OGC WMS endpoint (GetMap, GetCapabilities, GetFeatureInfo) via gateway.
        """
        return self.request("GET", "/API/TCFPS/wms", params=kwargs)

    def get_wms_archive(self, **kwargs):
        """
        [TCFPS WMS Service] Query Archive WMS endpoint (GetMap) via gateway.
        """
        return self.request("GET", "/API/TCFPS/wms/archive", params=kwargs)

    def get_wms_cache_stats(self, **kwargs):
        """
        [TCFPS WMS Service] Retrieve WMS tile and disk cache statistics via gateway.
        """
        return self.request("GET", "/API/TCFPS/wms/cache/stats", params=kwargs)

    def clear_wms_cache(self, **kwargs):
        """
        [TCFPS WMS Service] Clear all WMS tile and disk caches via gateway.
        """
        return self.request("POST", "/API/TCFPS/wms/cache/clear", params=kwargs)

    def get_wms_health(self, **kwargs):
        """
        [TCFPS WMS Service] Check WMS service health via gateway.
        """
        return self.request("GET", "/API/TCFPS/wms/health", params=kwargs)

    # --- TCFPS Lightning Gateway Methods ---
    def get_lightning(self, since_id=None, start=None, end=None, bbox=None, limit=None, offset=None, fmt=None, **kwargs):
        """
        [TCFPS Lightning Service] Query lightning strokes snapshot/backfill via gateway.
        """
        params = dict(kwargs)
        for key, val in [
            ("since_id", since_id),
            ("start", start),
            ("end", end),
            ("bbox", bbox),
            ("limit", limit),
            ("offset", offset),
            ("format", fmt),
        ]:
            if val is not None:
                params[key] = val
        return self.request("GET", "/API/TCFPS/lightning", params=params)

    def stream_lightning(self, since_id=None, backfill_minutes=None, bbox=None, **kwargs):
        """
        [TCFPS Lightning Service] Open live SSE lightning stream via gateway.
        Returns a streaming requests.Response object (caller should close it).
        """
        if not self.access_token:
            self.login_guest()
        params = dict(kwargs)
        for key, val in [
            ("since_id", since_id),
            ("backfill_minutes", backfill_minutes),
            ("bbox", bbox),
        ]:
            if val is not None:
                params[key] = val
        url = f"{self.base_url}/API/TCFPS/lightning/stream"
        headers = {"Authorization": f"Bearer {self.access_token}", "Accept": "text/event-stream"}
        resp = requests.get(url, headers=headers, params=params, stream=True)
        resp.raise_for_status()
        return resp


# --- Example Demonstration ---
if __name__ == "__main__":
    print("=" * 65)
    print("Mandala MMS Web Dashboard API Client - JWT Extended Auth Test")
    print("=" * 65)

    client = MandalaAPIClient(base_url="http://127.0.0.1:2008")

    # 1. Login as Admin
    print("\n--- 1. Login as Admin ---")
    client.login_user(username="admin", password="demo-admin-pass")

    # 2. Admin creates a new registered user (Operator role)
    print("\n--- 2. Admin Creating Registered User (Operator) ---")
    try:
        new_user = client.admin_create_user(username="operator_mms", password="op_password_2026", role="operator")
        print("[+] User Creation Result:", new_user)
    except Exception as e:
        print(f"[-] Error creating user (might already exist): {e}")

    # 3. Admin lists all users
    print("\n--- 3. Admin Listing All Users ---")
    users = client.admin_list_users()
    print("[+] User List:", json.dumps(users, indent=2))

    # 4. Login as newly created Registered User
    print("\n--- 4. Logging in as Registered User (operator_mms) ---")
    client.login_user(username="operator_mms", password="op_password_2026")

    # 5. Access Data Endpoint as Registered User
    print("\n--- 5. Accessing /API/data as Registered User ---")
    try:
        data_res = client.get_data(datatype="model", dataname="inacawo_wrf_2d")
        print("[+] Data Response (First 100 chars):", str(data_res)[:100])
    except Exception as e:
        print("[-] Error fetching data:", e)

    # 6. Login as Public Guest
    print("\n--- 6. Logging in as Public Guest ---")
    client.login_guest()

    print("\n" + "=" * 65)
