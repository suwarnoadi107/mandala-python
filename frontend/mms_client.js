/**
 * MMS Web Dashboard API Client (Browser JavaScript)
 * Supports Public Access (Guest Tokens), Registered User Login,
 * and Token Renewal via Flask-JWT-Extended with Automatic Protocol Fallback.
 */
class MMSDashboardClient {
    constructor(baseUrl = null) {
        if (!baseUrl) {
            const host = (typeof window !== "undefined" && window.location.hostname) ? window.location.hostname : "127.0.0.1";
            const protocol = (typeof window !== "undefined" && window.location.protocol === "https:") ? "https" : "http";
            const port = "2008";
            this.baseUrl = `${protocol}://${host}:${port}`;
        } else {
            this.baseUrl = baseUrl.replace(/\/$/, "");
        }
        this.accessToken = (typeof localStorage !== "undefined") ? localStorage.getItem("mms_access_token") : null;
        this.refreshToken = (typeof localStorage !== "undefined") ? localStorage.getItem("mms_refresh_token") : null;
        this.role = (typeof localStorage !== "undefined") ? localStorage.getItem("mms_role") : null;
        this.username = (typeof localStorage !== "undefined") ? localStorage.getItem("mms_username") : null;
        this.activeControllers = new Map();
    }

    /**
     * Cancel any pending API request
     */
    cancelPendingRequests() {
        for (const [key, controller] of this.activeControllers.entries()) {
            controller.abort();
        }
        this.activeControllers.clear();
    }

    /**
     * Helper to perform fetch with protocol fallback (HTTPS <-> HTTP)
     */
    async _fetchWithFallback(endpoint, options = {}) {
        let primaryUrl = `${this.baseUrl}${endpoint}`;
        try {
            return await fetch(primaryUrl, options);
        } catch (err) {
            if (err.name === 'AbortError') {
                throw err;
            }
            // Try protocol fallback if primary URL failed due to network / SSL / mixed content error
            let altUrl = null;
            if (this.baseUrl.startsWith("https://")) {
                altUrl = `${this.baseUrl.replace("https://", "http://")}${endpoint}`;
            } else if (this.baseUrl.startsWith("http://")) {
                altUrl = `${this.baseUrl.replace("http://", "https://")}${endpoint}`;
            }

            if (altUrl) {
                try {
                    const altResp = await fetch(altUrl, options);
                    this.baseUrl = this.baseUrl.startsWith("https://") 
                        ? this.baseUrl.replace("https://", "http://") 
                        : this.baseUrl.replace("http://", "https://");
                    return altResp;
                } catch (fallbackErr) {
                    if (fallbackErr.name === 'AbortError') throw fallbackErr;
                }
            }
            throw new Error(`Gagal terhubung ke API (${this.baseUrl}). Jika menggunakan HTTPS self-signed SSL, buka ${this.baseUrl}/apidocs/ di browser dan setujui sertifikat SSL.`);
        }
    }

    /**
     * Authenticate as Registered User / Admin
     */
    async loginUser(username, password) {
        const response = await this._fetchWithFallback(`/API/auth/user-login`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ username, password })
        });
        const data = await response.json();
        if (!response.ok) {
            throw new Error(data.error || data.message || `Login gagal (${response.status})`);
        }
        this._setSession(data);
        return data;
    }

    /**
     * Authenticate as Public / Guest user
     */
    async loginGuest(clientId = null) {
        const response = await this._fetchWithFallback(`/API/auth/guest-login`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ client_id: clientId })
        });
        const data = await response.json();
        if (!response.ok) {
            throw new Error(data.error || data.message || `Guest login gagal (${response.status})`);
        }
        this._setSession(data);
        return data;
    }

    /**
     * Renew Access Token using Refresh Token
     */
    async renewTokens() {
        if (!this.refreshToken) throw new Error("Tidak ada refresh token tersimpan.");
        const response = await this._fetchWithFallback(`/API/auth/refresh`, {
            method: "POST",
            headers: { 
                "Authorization": `Bearer ${this.refreshToken}`,
                "Content-Type": "application/json"
            }
        });
        const data = await response.json();
        if (!response.ok) {
            this.logout();
            throw new Error(data.error || data.message || `Sesi kadaluarsa, silakan login ulang.`);
        }
        this._setSession(data);
        return data;
    }

    logout() {
        this.accessToken = null;
        this.refreshToken = null;
        this.role = null;
        this.username = null;
        if (typeof localStorage !== "undefined") {
            localStorage.removeItem("mms_access_token");
            localStorage.removeItem("mms_refresh_token");
            localStorage.removeItem("mms_role");
            localStorage.removeItem("mms_username");
        }
    }

    _setSession(data) {
        this.accessToken = data.access_token;
        this.refreshToken = data.refresh_token;
        this.role = data.role;
        this.username = data.username || (data.role === 'guest' ? 'Tamu Publik' : 'User');
        if (typeof localStorage !== "undefined") {
            localStorage.setItem("mms_access_token", data.access_token);
            localStorage.setItem("mms_refresh_token", data.refresh_token);
            localStorage.setItem("mms_role", data.role);
            localStorage.setItem("mms_username", this.username);
        }
    }

    /**
     * Authenticated API Fetch wrapper with auto-renewal
     */
    async request(endpoint, options = {}) {
        if (!this.accessToken) {
            await this.loginGuest();
        }

        const headers = options.headers || {};
        headers["Authorization"] = `Bearer ${this.accessToken}`;

        let response = await this._fetchWithFallback(endpoint, { ...options, headers });

        if (response.status === 401) {
            try {
                if (this.refreshToken) {
                    await this.renewTokens();
                } else {
                    await this.loginGuest();
                }
            } catch (err) {
                await this.loginGuest();
            }
            headers["Authorization"] = `Bearer ${this.accessToken}`;
            response = await this._fetchWithFallback(endpoint, { ...options, headers });
        }

        const contentType = response.headers.get("content-type") || "";
        let resData;
        if (contentType.includes("application/json")) {
            resData = await response.json();
        } else {
            resData = await response.text();
        }

        if (!response.ok) {
            const errStr = typeof resData === "object" ? (resData.error || resData.message || `Error ${response.status}`) : resData;
            throw new Error(errStr);
        }

        return resData;
    }

    // Convenience API Methods
    async getData(params = {}, options = {}) {
        const query = new URLSearchParams(params).toString();
        return await this.request(`/API/data?${query}`, options);
    }

    /**
     * Fetch data with automatic time-chunking for long date ranges (>14 days)
     */
    async getDataChunked(params = {}, chunkSizeDays = 14, onProgress = null, options = {}) {
        const startDateStr = params.startdate;
        const endDateStr = params.enddate;

        if (!startDateStr || !endDateStr) {
            return await this.getData(params, options);
        }

        const sDate = new Date(startDateStr);
        const eDate = new Date(endDateStr);
        if (isNaN(sDate.getTime()) || isNaN(eDate.getTime()) || eDate < sDate) {
            return await this.getData(params, options);
        }

        const diffTime = Math.abs(eDate - sDate);
        const diffDays = Math.ceil(diffTime / (1000 * 60 * 60 * 24)) + 1;

        if (diffDays <= chunkSizeDays) {
            return await this.getData(params, options);
        }

        // Calculate Chunks
        const chunks = [];
        let curStart = new Date(sDate);
        while (curStart <= eDate) {
            let curEnd = new Date(curStart);
            curEnd.setDate(curEnd.getDate() + chunkSizeDays - 1);
            if (curEnd > eDate) curEnd = new Date(eDate);

            chunks.push({
                start: curStart.toISOString().split("T")[0],
                end: curEnd.toISOString().split("T")[0]
            });

            curStart = new Date(curEnd);
            curStart.setDate(curStart.getDate() + 1);
        }

        const results = [];
        for (let i = 0; i < chunks.length; i++) {
            const chunk = chunks[i];
            if (onProgress) {
                onProgress({
                    currentChunk: i + 1,
                    totalChunks: chunks.length,
                    percent: Math.round(((i + 1) / chunks.length) * 100),
                    startDate: chunk.start,
                    endDate: chunk.end
                });
            }

            const chunkParams = {
                ...params,
                startdate: chunk.start,
                enddate: chunk.end,
                bypass_limit: "true"
            };

            const chunkRes = await this.getData(chunkParams, options);
            results.push(chunkRes);
        }

        return {
            status: "success",
            is_chunked: true,
            total_chunks: chunks.length,
            requested_days: diffDays,
            chunks_data: results
        };
    }

    async getMetadata1(params = {}, options = {}) {
        const query = new URLSearchParams(params).toString();
        return await this.request(`/API/metadata1?${query}`, options);
    }

    async getMetadata2(params = {}, options = {}) {
        const query = new URLSearchParams(params).toString();
        return await this.request(`/API/metadata2?${query}`, options);
    }

    /**
     * @typedef {Object} NearbyStationsParams
     * @property {number} lat - Selected point latitude (-90 to 90)
     * @property {number} lon - Selected point longitude (-180 to 180)
     * @property {number} [radius] - Search radius in km (> 0, default 10)
     * @property {number} [radius_km] - Alias for radius in km (> 0)
     * @property {string|string[]} [types] - Category filter: "obs,grid"
     * @property {string|string[]} [stations] - Station/location filter (lowercase)
     * @property {number} [max_age_days] - Filter latest_time within N days (latest mode)
     * @property {string} [starttime] - ISO-8601 start time (historical mode, paired with endtime)
     * @property {string} [endtime] - ISO-8601 end time (historical mode, paired with starttime)
     */

    /**
     * @typedef {Object} NearbyStationBounds
     * @property {number} minlon
     * @property {number} maxlon
     * @property {number} minlat
     * @property {number} maxlat
     */

    /**
     * @typedef {Object} NearbyStationItem
     * @property {"obs"|"grid"} type
     * @property {string} station
     * @property {string} dataname
     * @property {string} id
     * @property {string} [bmkg_id]
     * @property {string|null} station_id
     * @property {string|null} station_name
     * @property {number} lon
     * @property {number} lat
     * @property {number} distance_km
     * @property {number} [center_distance_km]
     * @property {boolean} [is_inside_grid]
     * @property {boolean} is_dynamic
     * @property {string|null} latest_time
     * @property {string} [matched_time]
     * @property {number} [observation_count]
     * @property {NearbyStationBounds} [bounds]
     */

    /**
     * @typedef {Object} NearbyStationsResponse
     * @property {Object} query
     * @property {number} count
     * @property {NearbyStationItem[]} stations
     */

    /**
     * Search nearby observation stations & HF Radar grids by radius.
     * @param {NearbyStationsParams} params
     * @param {RequestInit} [options]
     * @returns {Promise<NearbyStationsResponse>}
     */
    async getNearbyStations(params = {}, options = {}) {
        const cleanParams = {};
        for (const [key, val] of Object.entries(params || {})) {
            if (val === undefined || val === null || val === "") continue;
            cleanParams[key] = Array.isArray(val) ? val.join(",") : String(val);
        }
        const query = new URLSearchParams(cleanParams).toString();
        const endpoint = query ? `/API/nearby-stations?${query}` : `/API/nearby-stations`;
        return await this.request(endpoint, options);
    }

    async downloadData(params = {}, options = {}) {
        const query = new URLSearchParams(params).toString();
        return await this.request(`/API/download?${query}`, options);
    }

    async getHealth(resource = "summary", params = {}, options = {}) {
        const cleanResource = resource ? resource.replace(/^\/+|\/+$/g, "") : "summary";
        const query = new URLSearchParams(params).toString();
        const endpoint = query ? `/API/health/${cleanResource}?${query}` : `/API/health/${cleanResource}`;
        return await this.request(endpoint, options);
    }

    // Asynchronous Background Job Methods
    async getJobStatus(jobId, options = {}) {
        const cleanId = String(jobId).replace(/^\/+|\/+$/g, "");
        return await this.request(`/API/data/jobs/${cleanId}`, options);
    }

    async getJobResult(jobId, options = {}) {
        const cleanId = String(jobId).replace(/^\/+|\/+$/g, "");
        return await this.request(`/API/data/jobs/${cleanId}/result`, options);
    }

    // TCFPS WMS Service Gateway Methods
    async getWmsLayers(params = {}, options = {}) {
        const query = new URLSearchParams(params).toString();
        const endpoint = query ? `/API/TCFPS/metadata/wms/layers?${query}` : `/API/TCFPS/metadata/wms/layers`;
        return await this.request(endpoint, options);
    }

    getWmsEndpointUrl(params = {}) {
        const allParams = { ...params };
        if (this.accessToken) {
            allParams.token = this.accessToken;
        }
        const query = new URLSearchParams(allParams).toString();
        return query ? `${this.baseUrl}/API/TCFPS/wms?${query}` : `${this.baseUrl}/API/TCFPS/wms`;
    }

    getWmsArchiveEndpointUrl(params = {}) {
        const allParams = { ...params };
        if (this.accessToken) {
            allParams.token = this.accessToken;
        }
        const query = new URLSearchParams(allParams).toString();
        return query ? `${this.baseUrl}/API/TCFPS/wms/archive?${query}` : `${this.baseUrl}/API/TCFPS/wms/archive`;
    }

    async getWmsCacheStats(params = {}, options = {}) {
        const query = new URLSearchParams(params).toString();
        const endpoint = query ? `/API/TCFPS/wms/cache/stats?${query}` : `/API/TCFPS/wms/cache/stats`;
        return await this.request(endpoint, options);
    }

    async clearWmsCache(params = {}, options = {}) {
        const query = new URLSearchParams(params).toString();
        const endpoint = query ? `/API/TCFPS/wms/cache/clear?${query}` : `/API/TCFPS/wms/cache/clear`;
        return await this.request(endpoint, { method: "POST", ...options });
    }

    async getWmsHealth(params = {}, options = {}) {
        const query = new URLSearchParams(params).toString();
        const endpoint = query ? `/API/TCFPS/wms/health?${query}` : `/API/TCFPS/wms/health`;
        return await this.request(endpoint, options);
    }

    // TCFPS Lightning Service Gateway Methods
    async getLightning(params = {}, options = {}) {
        const query = new URLSearchParams(params).toString();
        const endpoint = query ? `/API/TCFPS/lightning?${query}` : `/API/TCFPS/lightning`;
        return await this.request(endpoint, options);
    }

    getLightningStreamUrl(params = {}) {
        const allParams = { ...params };
        if (this.accessToken) {
            allParams.token = this.accessToken;
        }
        const query = new URLSearchParams(allParams).toString();
        return query ? `${this.baseUrl}/API/TCFPS/lightning/stream?${query}` : `${this.baseUrl}/API/TCFPS/lightning/stream`;
    }


    // Admin Account Management Methods
    async adminCreateUser(username, password, role = "user") {
        return await this.request("/API/admin/users", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ username, password, role })
        });
    }

    async adminListUsers() {
        return await this.request("/API/admin/users", { method: "GET" });
    }

    async adminDeleteUser(username) {
        return await this.request(`/API/admin/users/${username}`, { method: "DELETE" });
    }

    async adminGetCacheStatus() {
        return await this.request("/API/admin/cache/status", { method: "GET" });
    }

    async adminClearCache(target = "all", includeRunning = null, method = "POST") {
        const params = { target };
        if (includeRunning !== null && includeRunning !== undefined) {
            params.include_running = String(Boolean(includeRunning));
        }
        const query = new URLSearchParams(params).toString();
        return await this.request(`/API/admin/cache/clear?${query}`, { method: method.toUpperCase() });
    }
}
