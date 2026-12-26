"""
Custom API Blueprint Module.

Provides custom API endpoints enriched with OpenTelemetry / Jaeger span attributes.
"""

from flask import Blueprint, request, jsonify

try:
    from opentelemetry import trace
except ImportError:
    trace = None

custom_api_bp = Blueprint('custom_api_bp', __name__)


@custom_api_bp.route("/api/backend-endpoint", methods=["GET", "POST"])
def process_data():
    """
    Custom backend processing endpoint.

    Captures client network metadata and business parameters into OpenTelemetry / Jaeger traces.
    ---
    tags:
      - Custom API
    parameters:
      - in: body
        name: body
        required: false
        schema:
          type: object
          properties:
            user_id:
              type: string
              example: user_123
            action:
              type: string
              example: calculate_data
    responses:
      200:
        description: Process executed successfully
    """
    if trace is not None:
        current_span = trace.get_current_span()
        if current_span and current_span.is_recording():
            # 1. Capture Client IP safely (accounting for proxy chains in X-Forwarded-For)
            x_forwarded_for = request.headers.get("X-Forwarded-For")
            if x_forwarded_for:
                client_ip = x_forwarded_for.split(",")[0].strip()
            else:
                client_ip = request.remote_addr or "unknown"

            user_agent = request.headers.get("User-Agent", "Unknown")

            # Set OpenTelemetry standard semantic conventions and custom attributes
            current_span.set_attribute("client.address", client_ip)
            current_span.set_attribute("user_agent.original", user_agent)
            current_span.set_attribute("app.client_ip", client_ip)

            # 2. Extract JSON payload safely if request method is POST
            if request.method == "POST":
                payload = request.get_json(silent=True) or {}
                user_id = payload.get("user_id", "guest")
                action = payload.get("action", "unknown_action")

                # Enrich trace span with business context
                current_span.set_attribute("app.user.id", str(user_id))
                current_span.set_attribute("app.action", str(action))

    # --- Core Business Logic ---
    return jsonify({
        "status": "success",
        "message": "Proses backend selesai"
    })


