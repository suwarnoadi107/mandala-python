"""
History Blueprint Module.

Defines HTTP REST endpoints `/history` and `/history/clear` for rendering the request & data conversion
history dashboard (HTML) and serving history data and aggregate usage statistics (JSON).
"""

from flask import Blueprint, request, jsonify, render_template
from core.history import tracker

history_bp = Blueprint('history_bp', __name__)


@history_bp.route("/history", methods=["GET"])
@history_bp.route("/internal/history", methods=["GET"])
def get_request_history():
    """
    Retrieves recorded request history and aggregate stats.

    Returns an HTML dashboard page for browser navigation (`Accept: text/html`)
    or JSON payload when requested via API client (`Accept: application/json` or `format=json`).

    HTTP Query Parameters:
        limit (int, optional): Maximum history records to return.
        datatype (str, optional): Filter history by datatype ('model', 'obs', 'grid', 'weather_radar').
        format (str, optional): Set to 'json' to force JSON response.

    Returns:
        Response: Rendered HTML dashboard or JSON response object.
    ---
    tags:
      - History
    parameters:
      - name: limit
        in: query
        type: integer
        required: false
      - name: datatype
        in: query
        type: string
        required: false
      - name: format
        in: query
        type: string
        required: false
    responses:
      200:
        description: Request history successfully retrieved
    """
    limit = request.args.get("limit", type=int)
    datatype = request.args.get("datatype", type=str)
    requested_format = request.args.get("format", type=str)

    history = tracker.get_history(limit=limit, datatype=datatype)
    stats = tracker.get_stats()

    accept_header = request.headers.get("Accept", "")
    wants_json = requested_format == "json" or ("application/json" in accept_header and "text/html" not in accept_header)

    if wants_json:
        return jsonify({
            "status": "success",
            "stats": stats,
            "total_records": len(history),
            "history": history,
        })

    return render_template("history.html", history=history, stats=stats)


@history_bp.route("/history/clear", methods=["POST", "DELETE"])
@history_bp.route("/internal/history/clear", methods=["POST", "DELETE"])
def clear_request_history():
    """
    Clears all stored request and conversion history records.

    Returns:
        Response: JSON status response.
    """
    tracker.clear()
    return jsonify({"status": "success", "message": "History successfully cleared"})
