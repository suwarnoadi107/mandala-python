"""
Application Factory Module.

Configures and instantiates the Mandala Data API Flask app, initializing Redis caching,
Swagger documentation UI, background file indexer threads, and registering blueprint routes.
"""

import os
from flask import Flask, request
from flask_caching import Cache
from flasgger import Swagger
from flask_cors import CORS
try:
    from flask_compress import Compress
    _compress_available = True
except ImportError:
    _compress_available = False
from core.error import error_bp
from core.history import init_request_tracker

try:
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.flask import FlaskInstrumentor
    from opentelemetry.instrumentation.system_metrics import SystemMetricsInstrumentor
    _otel_available = True
except ImportError:
    trace = None
    _otel_available = False

_otel_initialized = False

cache = Cache()


def init_telemetry(app):
    """
    Initializes OpenTelemetry TracerProvider and exports traces to Jaeger via OTLP.
    """
    global _otel_initialized
    if not _otel_available or _otel_initialized:
        return

    try:
        service_name = os.getenv("OTEL_SERVICE_NAME", "mandala-backend")
        endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
        if not endpoint:
            return
        insecure = os.getenv("OTEL_EXPORTER_OTLP_INSECURE", "true").lower() == "true"

        resource = Resource.create({"service.name": service_name})
        provider = TracerProvider(resource=resource)

        otlp_exporter = OTLPSpanExporter(endpoint=endpoint, insecure=insecure)
        provider.add_span_processor(BatchSpanProcessor(otlp_exporter))

        trace.set_tracer_provider(provider)

        FlaskInstrumentor().instrument_app(app)

        try:
            SystemMetricsInstrumentor().instrument()
        except Exception:
            pass

        _otel_initialized = True
    except Exception as e:
        app.logger.warning(f"Failed to initialize OpenTelemetry/Jaeger: {e}")


def create_app(start_indexer=False):
    """
    Application factory for initializing the Mandala Data API Flask application.

    Args:
        start_indexer (bool, optional): Unused legacy parameter. Defaults to False.

    Returns:
        Flask: The fully configured Flask application instance.
    """
    template_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'templates')
    app = Flask(__name__, template_folder=template_dir)

    # Initialize Jaeger & OpenTelemetry tracing
    init_telemetry(app)

    # Enable Cross-Origin Resource Sharing (CORS) for external frontend applications
    CORS(app)

    # Initialize HTTP response compression (Gzip / Brotli / Zstandard)
    if _compress_available:
        Compress(app)

    # Global OpenTelemetry Middleware to enrich active spans with network metadata
    @app.before_request
    def record_telemetry_attributes():
        if trace is None:
            return
        current_span = trace.get_current_span()
        if current_span and current_span.is_recording():
            x_forwarded_for = request.headers.get("X-Forwarded-For")
            client_ip = x_forwarded_for.split(",")[0].strip() if x_forwarded_for else (request.remote_addr or "unknown")
            user_agent = request.headers.get("User-Agent", "Unknown")

            current_span.set_attribute("client.address", client_ip)
            current_span.set_attribute("user_agent.original", user_agent)
            current_span.set_attribute("app.client_ip", client_ip)

    @app.route("/health", methods=["GET"])
    def health_check():
        return {"status": "healthy", "service": "mandala-backend"}, 200

    cache_type = os.getenv("CACHE_TYPE", "RedisCache")
    app.config.update(
        CACHE_TYPE=cache_type,
        CACHE_REDIS_HOST=os.getenv("CACHE_REDIS_HOST", "127.0.0.1"),
        CACHE_REDIS_PORT=int(os.getenv("CACHE_REDIS_PORT", "6379")),
        CACHE_DEFAULT_TIMEOUT=int(os.getenv("CACHE_DEFAULT_TIMEOUT", "300")),
        CACHE_KEY_PREFIX=os.getenv("CACHE_KEY_PREFIX", "mandala_be_"),
    )
    if cache_type == "RedisCache":
        app.config["CACHE_OPTIONS"] = {
            "socket_connect_timeout": float(os.getenv("CACHE_REDIS_TIMEOUT", "2")),
            "socket_timeout": float(os.getenv("CACHE_REDIS_TIMEOUT", "2")),
        }
    if os.getenv("CACHE_REDIS_PASSWORD"):
        app.config["CACHE_REDIS_PASSWORD"] = os.getenv("CACHE_REDIS_PASSWORD")

    cache.init_app(app)

    # Initialize request & conversion history tracker middleware
    init_request_tracker(app)

    app.config['SWAGGER'] = {
        'title': 'Mandala Data API',
        'uiversion': 3,
        'description': 'API for accessing long-term data: Model, Observation, and HF Radar. <br><br><a href="/history" style="display:inline-block; padding:8px 16px; background:#3b82f6; color:#ffffff; font-weight:600; border-radius:8px; text-decoration:none;">📜 View Request & Data Conversion History</a>'
    }
    Swagger(app)

    from api_routes.routes.data import data_bp
    from api_routes.routes.download import download_bp
    from api_routes.routes.metadata import metadata_bp
    from api_routes.routes.history import history_bp
    from api_routes.routes.custom_api import custom_api_bp
    from api_routes.routes.health import health_bp
    from api_routes.routes.cache import cache_bp

    app.register_blueprint(error_bp)
    app.register_blueprint(data_bp)
    app.register_blueprint(download_bp)
    app.register_blueprint(metadata_bp)
    app.register_blueprint(history_bp)
    app.register_blueprint(custom_api_bp)
    app.register_blueprint(health_bp)
    app.register_blueprint(cache_bp)

    return app