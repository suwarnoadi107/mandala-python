"""
Error Handling Module.

Provides standard HTTP error response formatting (HTML vs JSON based on request Accept header)
and registers global application error handlers for HTTP 400, 404, 405, 500, and unhandled exceptions.
"""

import logging
from datetime import datetime
from flask import Blueprint, jsonify, request, render_template, current_app

error_bp = Blueprint("error", __name__)


def render_error_response(status_code, error, message=None, details=None):
    """
    Renders a formatted error response.

    Returns an HTML error page for browser requests (Accept: text/html or browser navigation)
    or a JSON response payload for API clients.

    Args:
        status_code (int): The HTTP status code (e.g. 400, 404, 500).
        error (str): Short error title or standard HTTP status description.
        message (str, optional): User-friendly error message. Defaults to `error`.
        details (str, optional): Additional diagnostic details (shown in debug mode).

    Returns:
        tuple[str|Response, int]: Rendered HTML template or JSON response tuple with HTTP status code.
    """
    if message is None:
        message = error

    accept_header = request.headers.get("Accept", "")
    wants_html = "text/html" in accept_header and "application/json" not in accept_header

    if wants_html:
        timestamp = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")
        try:
            return (
                render_template(
                    "error.html",
                    status_code=status_code,
                    error=error,
                    message=message,
                    details=details,
                    timestamp=timestamp,
                ),
                status_code,
            )
        except Exception as tpl_err:
            logging.error(f"Error rendering error.html template: {tpl_err}")

    payload = {"error": error}
    if message and message != error:
        payload["message"] = message
    if details and current_app.debug:
        payload["details"] = str(details)
    return jsonify(payload), status_code



# Global HTTP error handlers registered on error_bp
@error_bp.app_errorhandler(400)
def bad_request_error(e):
    """
    Error handler for HTTP 400 Bad Request.

    Args:
        e (Exception): The exception object.

    Returns:
        tuple: Error response payload and status code 400.
    """
    description = getattr(e, "description", "Bad Request")
    return render_error_response(400, "Bad Request", description)


@error_bp.app_errorhandler(404)
def not_found_error(e):
    """
    Error handler for HTTP 404 Not Found.

    Args:
        e (Exception): The exception object.

    Returns:
        tuple: Error response payload and status code 404.
    """
    description = getattr(e, "description", "Resource Not Found")
    return render_error_response(404, "Not Found", description)


@error_bp.app_errorhandler(405)
def method_not_allowed_error(e):
    """
    Error handler for HTTP 405 Method Not Allowed.

    Args:
        e (Exception): The exception object.

    Returns:
        tuple: Error response payload and status code 405.
    """
    description = getattr(e, "description", "Method Not Allowed")
    return render_error_response(405, "Method Not Allowed", description)


@error_bp.app_errorhandler(500)
def internal_server_error(e):
    """
    Error handler for HTTP 500 Internal Server Error.

    Args:
        e (Exception): The exception object.

    Returns:
        tuple: Error response payload and status code 500.
    """
    logging.error(f"Internal Server Error: {str(e)}", exc_info=True)
    description = getattr(e, "description", "Internal Server Error")
    return render_error_response(500, "Internal Server Error", description)


@error_bp.app_errorhandler(Exception)
def unhandled_exception_error(e):
    """
    Catch-all error handler for unexpected runtime exceptions.

    Args:
        e (Exception): The uncaught exception object.

    Returns:
        tuple: Error response payload and appropriate status code (404 for ValueError, 500 otherwise).
    """
    logging.error(f"Unhandled Exception: {str(e)}", exc_info=True)
    if isinstance(e, ValueError):
        return render_error_response(
            404, str(e), message="Data is unavailable or parameter is not valid"
        )
    return render_error_response(
        500,
        "Internal Server Error",
        message="An unexpected error occurred while processing your request.",
        details=str(e) if current_app.debug else None,
    )

