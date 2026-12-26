export type NearbyStationCategory = "obs" | "grid";

export type NearbyStationMode = "latest" | "historical";

export interface NearbyStationsParams {
    lat: number;
    lon: number;
    radius?: number;
    radius_km?: number;
    types?: string | NearbyStationCategory[];
    stations?: string | string[];
    max_age_days?: number;
    starttime?: string;
    endtime?: string;
}

export interface NearbyStationBounds {
    minlon: number;
    maxlon: number;
    minlat: number;
    maxlat: number;
}

export interface NearbyStationsQuery {
    lat: number;
    lon: number;
    radius_km: number;
    mode: NearbyStationMode;
    max_age_days: number | null;
    starttime: string | null;
    endtime: string | null;
}

export interface NearbyStationItem {
    type: NearbyStationCategory;
    station: string;
    dataname: string;
    id: string;
    bmkg_id?: string;
    station_id: string | null;
    station_name: string | null;
    lon: number;
    lat: number;
    distance_km: number;
    center_distance_km?: number;
    is_inside_grid?: boolean;
    is_dynamic: boolean;
    latest_time: string | null;
    matched_time?: string;
    observation_count?: number;
    bounds?: NearbyStationBounds;
}

export interface NearbyStationsResponse {
    query: NearbyStationsQuery;
    count: number;
    stations: NearbyStationItem[];
}

export declare class MMSDashboardClient {
    baseUrl: string;
    accessToken: string | null;
    refreshToken: string | null;
    role: string | null;
    username: string | null;
    activeControllers: Map<string, AbortController>;

    constructor(baseUrl?: string | null);
    cancelPendingRequests(): void;
    loginUser(username: string, password: string): Promise<Record<string, unknown>>;
    loginGuest(clientId?: string | null): Promise<Record<string, unknown>>;
    renewTokens(): Promise<Record<string, unknown>>;
    logout(): void;
    request<T = unknown>(endpoint: string, options?: RequestInit): Promise<T>;
    getData(params?: Record<string, string | number | boolean>, options?: RequestInit): Promise<unknown>;
    getDataChunked(
        params?: Record<string, string | number | boolean>,
        chunkSizeDays?: number,
        onProgress?: ((progress: {
            currentChunk: number;
            totalChunks: number;
            percent: number;
            startDate: string;
            endDate: string;
        }) => void) | null,
        options?: RequestInit
    ): Promise<unknown>;
    getMetadata1(params?: Record<string, string | number | boolean>, options?: RequestInit): Promise<unknown>;
    getMetadata2(params?: Record<string, string | number | boolean>, options?: RequestInit): Promise<unknown>;
    getNearbyStations(params: NearbyStationsParams, options?: RequestInit): Promise<NearbyStationsResponse>;
    downloadData(params?: Record<string, string | number | boolean>, options?: RequestInit): Promise<unknown>;
    getHealth(resource?: string, params?: Record<string, string | number | boolean>, options?: RequestInit): Promise<unknown>;
    getJobStatus(jobId: string, options?: RequestInit): Promise<unknown>;
    getJobResult(jobId: string, options?: RequestInit): Promise<unknown>;
}
