"""
Health Monitoring API Blueprint Module.

Provides REST API endpoints for monitoring data health across datasets:
- Model Forecast: /health/model/forecast
- Observations: /health/obs/<obs_type> (e.g. arvor_i, arvor_c, maws, vaws, svp)
- Radar: /health/radar/hf, /health/radar/weather
- Satellite: /health/satellite/himawari
- Summary: /health/summary

Data sources: DATA_HEALTH_DIR/health_*.csv (default: ./demo/sample_data_health)
Output: JSON containing structured data and a clean borderless text table representation.
"""

import os
import csv
import json
from typing import Dict, List, Tuple, Optional
from flask import Blueprint, request, jsonify, Response, current_app

try:
    from opentelemetry import trace
except ImportError:
    trace = None

health_bp = Blueprint('health_bp', __name__, url_prefix='/health')

DATA_HEALTH_DIR = os.getenv("DATA_HEALTH_DIR", "./demo/sample_data_health")


def format_borderless_table(headers: List[str], rows: List[Dict[str, str]], col_spacing: int = 4) -> str:
    """
    Menyusun baris dan kolom data ke dalam format teks tabel tanpa garis pembatas (borderless).
    Kolom diratakan dengan spasi yang rapih sehingga pembagian baris dan kolom terlihat jelas.
    """
    if not rows:
        return "No data available."

    # Hitung panjang karakter maksimum untuk tiap kolom
    col_widths = {h: len(str(h)) for h in headers}
    for r in rows:
        for h in headers:
            val_str = str(r.get(h, ""))
            if len(val_str) > col_widths[h]:
                col_widths[h] = len(val_str)

    spacing = " " * col_spacing
    header_line = spacing.join(h.ljust(col_widths[h]) for h in headers).rstrip()
    data_lines = [
        spacing.join(str(r.get(h, "")).ljust(col_widths[h]) for h in headers).rstrip()
        for r in rows
    ]

    return "\n".join([header_line] + data_lines)


def load_health_csv(filename: str) -> Tuple[List[str], List[Dict[str, str]]]:
    """
    Membaca file CSV dari DATA_HEALTH_DIR dan mengembalikan (headers, rows).
    """
    filepath = os.path.join(DATA_HEALTH_DIR, filename)
    if not os.path.exists(filepath):
        # Coba juga jika tanpa ekstensi .csv
        alt_path = os.path.join(DATA_HEALTH_DIR, filename.replace(".csv", ""))
        if os.path.exists(alt_path):
            filepath = alt_path
        else:
            raise FileNotFoundError(f"File health data tidak ditemukan: {filepath}")

    with open(filepath, mode="r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        headers = reader.fieldnames or []
        rows = list(reader)

    return headers, rows


def create_health_response(
    category: str,
    resource: str,
    filename: str,
    headers: List[str],
    rows: List[Dict[str, str]]
):
    """
    Helper untuk membuat respon API:
    - Default (Browser / Terminal): Output TAMPILAN TABEL BERSIH (table only) tanpa pembungkus JSON.
    - Jika dibuka di browser (Accept: text/html): Ditampilkan sebagai halaman bersih dengan <pre> monospace elegan.
    - Jika via curl/terminal: Ditampilkan sebagai plain text table murni (text/plain).
    - Jika ?format=json atau Accept: application/json: Mengembalikan struktur JSON lengkap.
    """
    # Optional filtering via query parameters
    filtered_rows = rows
    for key, val in request.args.items():
        if key in headers and val:
            filtered_rows = [r for r in filtered_rows if str(r.get(key, "")).lower() == val.lower()]

    table_text = format_borderless_table(headers, filtered_rows)

    req_format = request.args.get("format", "").lower()
    accept_header = request.headers.get("Accept", "")

    # 1. Jika eksplisit meminta JSON (?format=json atau Accept: application/json tanpa text/html)
    if req_format == "json" or ("application/json" in accept_header and "text/html" not in accept_header):
        response_payload = {
            "status": "success",
            "category": category,
            "resource": resource,
            "source_file": filename,
            "total_records": len(filtered_rows),
            "columns": headers,
            "table": table_text,
            "data": filtered_rows
        }
        json_str = json.dumps(response_payload, indent=2, ensure_ascii=False)
        return Response(json_str, mimetype="application/json; charset=utf-8")

    # 2. Jika dibuka di Web Browser (Accept: text/html)
    if "text/html" in accept_header and req_format not in ["text", "plain", "raw"]:
        html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Health {category.title()} - {resource}</title>
<style>
  :root {{
    --bg-color: #0d1117;
    --text-color: #e6edf3;
  }}
  @media (prefers-color-scheme: light) {{
    :root {{
      --bg-color: #ffffff;
      --text-color: #1f2328;
    }}
  }}
  body {{
    background-color: var(--bg-color);
    color: var(--text-color);
    margin: 0;
    padding: 24px;
    font-family: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace;
    font-size: 14px;
    line-height: 1.5;
  }}
  pre {{
    margin: 0;
    white-space: pre;
    font-family: inherit;
  }}
</style>
</head>
<body>
<pre>{table_text}</pre>
</body>
</html>"""
        return Response(html_content, mimetype="text/html; charset=utf-8")

    # 3. Default (curl, CLI, text/plain)
    return Response(table_text, mimetype="text/plain; charset=utf-8")


# -------------------------------------------------------------------------
# 1. MODEL FORECAST HEALTH ENDPOINT
# -------------------------------------------------------------------------
@health_bp.route("/model/forecast", methods=["GET"])
def health_model_forecast():
    """
    Health check untuk Model Forecast (INAFLOWS, INAWAVES, INACAWO, dsb.)
    ---
    tags:
      - Data Health
    summary: Status pengamatan terbaru model numerik cuaca dan laut
    parameters:
      - in: query
        name: format
        type: string
        description: Format output ('json' atau 'text')
      - in: query
        name: model
        type: string
        description: Filter berdasarkan nama model (contoh 'inaflows', 'inawaves')
    responses:
      200:
        description: Berhasil memuat status health model forecast
      404:
        description: File health_model.csv tidak ditemukan
    """
    try:
        headers, rows = load_health_csv("health_model.csv")
        return create_health_response(
            category="model",
            resource="forecast",
            filename="health_model.csv",
            headers=headers,
            rows=rows
        )
    except FileNotFoundError as e:
        return jsonify({"status": "error", "message": str(e)}), 404


# -------------------------------------------------------------------------
# 2. OBSERVATION HEALTH ENDPOINTS (arvor_i, arvor_c, maws, vaws, svp, obs)
# -------------------------------------------------------------------------
@health_bp.route("/obs/<obs_type>", methods=["GET"])
def health_obs_specific(obs_type: str):
    """
    Health check untuk stasiun observasi spesifik (arvor_i, arvor_c, maws, vaws, svp).
    ---
    tags:
      - Data Health
    summary: Status pengamatan terbaru instrumen observasi spesifik
    parameters:
      - in: path
        name: obs_type
        type: string
        required: true
        description: Jenis observasi (arvor_i, arvor_c, maws, vaws, svp)
      - in: query
        name: format
        type: string
        description: Format output ('json' atau 'text')
      - in: query
        name: bmkg_id
        type: string
        description: Filter berdasarkan ID stasiun BMKG
    responses:
      200:
        description: Berhasil memuat status health observasi
      404:
        description: File jenis observasi tidak ditemukan
    """
    clean_obs = obs_type.lower().strip()
    filename = f"health_{clean_obs}.csv"
    try:
        headers, rows = load_health_csv(filename)
        return create_health_response(
            category="observation",
            resource=clean_obs,
            filename=filename,
            headers=headers,
            rows=rows
        )
    except FileNotFoundError:
        # Fallback: cari di health_obs.csv jika ada filter obs
        try:
            headers, all_rows = load_health_csv("health_obs.csv")
            filtered = [r for r in all_rows if str(r.get("obs", "")).lower() == clean_obs]
            if filtered:
                return create_health_response(
                    category="observation",
                    resource=clean_obs,
                    filename="health_obs.csv",
                    headers=headers,
                    rows=filtered
                )
        except Exception:
            pass
        return jsonify({
            "status": "error",
            "message": f"Data observasi '{obs_type}' tidak ditemukan di {DATA_HEALTH_DIR}"
        }), 404



# -------------------------------------------------------------------------
# 3. RADAR HEALTH ENDPOINTS (HF Radar & Weather Radar)
# -------------------------------------------------------------------------
@health_bp.route("/radar/hf", methods=["GET"])
def health_radar_hf():
    """
    Health check untuk HF Radar (High-Frequency Radar Arus Laut - Bada, Sega).
    ---
    tags:
      - Data Health
    summary: Status pengamatan terbaru HF Radar kelautan
    parameters:
      - in: query
        name: format
        type: string
        description: Format output ('json' atau 'text')
      - in: query
        name: location
        type: string
        description: Filter lokasi (contoh 'bada', 'sega')
    responses:
      200:
        description: Berhasil memuat status HF Radar
    """
    try:
        headers, rows = load_health_csv("health_radar_hf.csv")
        return create_health_response(
            category="radar",
            resource="hf",
            filename="health_radar_hf.csv",
            headers=headers,
            rows=rows
        )
    except FileNotFoundError as e:
        return jsonify({"status": "error", "message": str(e)}), 404


@health_bp.route("/radar/weather", methods=["GET"])
def health_radar_weather():
    """
    Health check untuk Radar Cuaca BMKG seluruh lokasi & parameter.
    ---
    tags:
      - Data Health
    summary: Status pengamatan terbaru Radar Cuaca BMKG
    parameters:
      - in: query
        name: format
        type: string
        description: Format output ('json' atau 'text')
      - in: query
        name: location
        type: string
        description: Filter nama lokasi radar (contoh 'Aceh', 'Jakarta', 'Surabaya')
      - in: query
        name: variable
        type: string
        description: Filter nama parameter/variabel (contoh 'rain_rate', 'precipitation_amount_24h')
    responses:
      200:
        description: Berhasil memuat status Weather Radar
    """
    try:
        headers, rows = load_health_csv("health_radar_weather.csv")
        return create_health_response(
            category="radar",
            resource="weather",
            filename="health_radar_weather.csv",
            headers=headers,
            rows=rows
        )
    except FileNotFoundError as e:
        return jsonify({"status": "error", "message": str(e)}), 404


# -------------------------------------------------------------------------
# 4. SATELLITE HEALTH ENDPOINT (Himawari)
# -------------------------------------------------------------------------
@health_bp.route("/satellite/himawari", methods=["GET"])
@health_bp.route("/satellite/hima", methods=["GET"])
def health_satellite_himawari():
    """
    Health check untuk Citra Satelit Himawari-9 seluruh kanal Band & Produk RGB.
    ---
    tags:
      - Data Health
    summary: Status pengamatan terbaru citra satelit Himawari
    parameters:
      - in: query
        name: format
        type: string
        description: Format output ('json' atau 'text')
      - in: query
        name: variable
        type: string
        description: Filter variabel (contoh 'B03', 'convection', 'natural_color')
    responses:
      200:
        description: Berhasil memuat status satelit Himawari
    """
    try:
        # Coba file health_satellite_hima.csv atau health_satellite_himawari.csv
        try:
            headers, rows = load_health_csv("health_satellite_hima.csv")
            source_file = "health_satellite_hima.csv"
        except FileNotFoundError:
            headers, rows = load_health_csv("health_satellite_himawari.csv")
            source_file = "health_satellite_himawari.csv"

        return create_health_response(
            category="satellite",
            resource="himawari",
            filename=source_file,
            headers=headers,
            rows=rows
        )
    except FileNotFoundError as e:
        return jsonify({"status": "error", "message": str(e)}), 404


# -------------------------------------------------------------------------
# 5. SUMMARY HEALTH ENDPOINT (Catalog of all health data)
# -------------------------------------------------------------------------
@health_bp.route("/summary", methods=["GET"])
def health_summary():
    """
    Rangkuman ketersediaan seluruh file dan layanan data health.
    ---
    tags:
      - Data Health
    summary: Daftar ketersediaan seluruh data health
    responses:
      200:
        description: Berhasil memuat ringkasan data health
    """
    datasets = [
        ("model", "forecast", "health_model.csv", "/health/model/forecast"),
        ("radar", "hf", "health_radar_hf.csv", "/health/radar/hf"),
        ("radar", "weather", "health_radar_weather.csv", "/health/radar/weather"),
        ("satellite", "himawari", "health_satellite_hima.csv", "/health/satellite/himawari"),
        ("observation", "maws", "health_maws.csv", "/health/obs/maws"),
        ("observation", "vaws", "health_vaws.csv", "/health/obs/vaws"),
        ("observation", "svp", "health_svp.csv", "/health/obs/svp"),
        ("observation", "arvor_i", "health_arvor_i.csv", "/health/obs/arvor_i"),
        ("observation", "arvor_c", "health_arvor_c.csv", "/health/obs/arvor_c")
    ]

    summary_rows = []
    headers = ["category", "resource", "file_status", "total_records", "endpoint"]

    for cat, res, fn, ep in datasets:
        fp = os.path.join(DATA_HEALTH_DIR, fn)
        if os.path.exists(fp):
            try:
                with open(fp, "r", encoding="utf-8") as f:
                    rdr = csv.reader(f)
                    row_count = max(0, sum(1 for _ in rdr) - 1)
                status_str = "AVAILABLE"
            except Exception:
                row_count = 0
                status_str = "ERROR"
        else:
            status_str = "MISSING"
            row_count = 0

        summary_rows.append({
            "category": cat,
            "resource": res,
            "file_status": status_str,
            "total_records": str(row_count),
            "endpoint": ep
        })

    return create_health_response(
        category="system",
        resource="summary",
        filename="catalog",
        headers=headers,
        rows=summary_rows
    )
