#!/usr/bin/env bash
set -u

BASE="${BASE_URL:-http://127.0.0.1:18450}"
CONTAINER_NAME="${CONTAINER_NAME:-mandala_demo_python}"
TODAY=$(date -u +%Y-%m-%d)
D_MINUS_3=$(date -u -d "3 days ago" +%Y-%m-%d 2>/dev/null || date -u -v-3d +%Y-%m-%d)
D_MINUS_1=$(date -u -d "1 day ago" +%Y-%m-%d 2>/dev/null || date -u -v-1d +%Y-%m-%d)

echo "============================================================"
echo "  MANDALA BACKEND END-TO-END VERIFICATION ($TODAY UTC)"
echo "============================================================"

echo -e "\n[1] Health & Cache Status (Opsi B: data_response_cache_enabled=false, zarr_chunk_cache=true)"
curl -sS -k "$BASE/health" | jq .
curl -sS -k "$BASE/internal/cache/status" | jq '{flask_cache, zarr_chunk_cache, zarr_dataset_cache}'

echo -e "\n[2] Model 4 Hari inacawo_ocean_2d ($D_MINUS_3 .. $TODAY) — Cek X-Cache: BYPASS & Disk Chunk Cache Speed"
URL_OCEAN="$BASE/internal/data?datatype=model&dataname=inacawo_ocean_2d&lat=-5.266007882805498&lon=112.060546875&var=sig_wave_height,mean_wave_dir,prim_swell_swht,prim_swell_dir,wind_sea_swht,wind_sea_dir,salt_sur,temp_sur,u_sur_eastward,v_sur_northward&starttime=${D_MINUS_3}T00:00:00&endtime=${TODAY}T23:00:00"
echo "  Run #1:"
curl -sS -k -D - -o /dev/null -w "  http_code=%{http_code} size=%{size_download}B total_time=%{time_total}s\n" "$URL_OCEAN" | grep -iE "HTTP/|X-Cache|X-Response-Time|total_time"
echo "  Run #2 (koordinat baru kuadran SW — harus cepat dari Disk Chunk Cache):"
URL_OCEAN_2="$BASE/internal/data?datatype=model&dataname=inacawo_ocean_2d&lat=-6.91&lon=107.61&var=sig_wave_height,mean_wave_dir,prim_swell_swht,prim_swell_dir,wind_sea_swht,wind_sea_dir,salt_sur,temp_sur,u_sur_eastward,v_sur_northward&starttime=${D_MINUS_3}T00:00:00&endtime=${TODAY}T23:00:00"
curl -sS -k -D - -o /dev/null -w "  http_code=%{http_code} size=%{size_download}B total_time=%{time_total}s\n" "$URL_OCEAN_2" | grep -iE "HTTP/|X-Cache|X-Response-Time|total_time"

echo -e "\n[3] Model inacawo_wrf_2d & inacawo_wrf_3d (level=100000)"
curl -sS -k -D - -o /dev/null -w "  wrf_2d: http_code=%{http_code} size=%{size_download}B total_time=%{time_total}s\n" \
  "$BASE/internal/data?datatype=model&dataname=inacawo_wrf_2d&lat=-5.266&lon=112.060&var=TEMP_AIR_2M,RELHUM_2M,ACCUM_PCP_TOT,U_EASTWARD_10M,V_NORTHWARD_10M,GUST_SPEED_10M&starttime=${D_MINUS_1}T00:00:00&endtime=${D_MINUS_1}T23:00:00" \
  | grep -iE "wrf_2d:|X-Response-Time"
curl -sS -k -D - -o /dev/null -w "  wrf_3d: http_code=%{http_code} size=%{size_download}B total_time=%{time_total}s\n" \
  "$BASE/internal/data?datatype=model&dataname=inacawo_wrf_3d&lat=-5.266&lon=112.060&var=TEMP_AIR,RELHUM,RAIN_WT_FRAC,U_WIND,V_WIND&level=100000&starttime=${D_MINUS_1}T00:00:00&endtime=${D_MINUS_1}T23:00:00" \
  | grep -iE "wrf_3d:|X-Response-Time"

echo -e "\n[4] Obs Live-Append (maws) — Bebas error 'cannot reshape' & valid JSON"
MAWS_OUT=$(curl -sS -k -w "\n%{http_code} %{time_total}" "$BASE/internal/data?datatype=obs&dataname=maws&starttime=${D_MINUS_1}T00:00:00&endtime=${D_MINUS_1}T03:00:00")
MAWS_META=$(echo "$MAWS_OUT" | tail -n 1)
MAWS_BODY=$(echo "$MAWS_OUT" | sed '$d')
echo "  HTTP & Time: $MAWS_META | Valid JSON & count: $(echo "$MAWS_BODY" | jq 'length' 2>&1)"

echo -e "\n[5] Obs arvor_i (Strict JSON: tidak boleh ada NaN) & arvor_c (kosong -> 200 [])"
ARVOR_I_OUT=$(curl -sS -k -w "\n%{http_code} %{time_total}" "$BASE/internal/data?datatype=obs&dataname=arvor_i&starttime=${D_MINUS_3}T00:00:00&endtime=${TODAY}T23:00:00")
ARVOR_I_META=$(echo "$ARVOR_I_OUT" | tail -n 1)
ARVOR_I_BODY=$(echo "$ARVOR_I_OUT" | sed '$d')
echo "  arvor_i HTTP & Time: $ARVOR_I_META | Valid JSON count: $(echo "$ARVOR_I_BODY" | jq 'length' 2>&1)"

ARVOR_C_EMPTY=$(curl -sS -k -w " | HTTP=%{http_code} TIME=%{time_total}s" "$BASE/internal/data?datatype=obs&dataname=arvor_c&starttime=2026-12-31T00:00:00&endtime=2026-12-31T23:00:00")
echo "  arvor_c empty date: $ARVOR_C_EMPTY"

echo -e "\n[6] Error 404 dengan Accept: */* — Harus JSON (~86B), bukan HTML 8.8KB"
curl -sS -k -D - -w "\n  HTTP=%{http_code} SIZE=%{size_download}B\n" \
  "$BASE/internal/data?datatype=model&dataname=inacawo_ocean_2d&starttime=2099-01-01T00:00:00&endtime=2099-01-01T23:00:00" \
  | grep -iE "HTTP/|Content-Type:|\"error\"|SIZE="

echo -e "\n[7] Endpoint Health Model Forecast"
curl -sS -k "$BASE/health/model/forecast?format=json" | jq '{status, total_records, data}'

echo -e "\n[8] Unit Test Suite di dalam Container"
docker exec "$CONTAINER_NAME" python -m unittest discover -s tests

echo -e "\n[9] Disk Usage Chunk Cache & Prewarm Log"
du -sh /var/cache/mandala_zarr_chunks 2>/dev/null || true
tail -n 5 /var/log/mandala_prewarm.log 2>/dev/null || echo "  (belum ada log prewarm)"
