"""
Unit tests for core/error.py error rendering and HTTP error handlers.
"""

import sys
import unittest
from pathlib import Path
from werkzeug.exceptions import BadRequest, NotFound, MethodNotAllowed, InternalServerError

# Add project root to python path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.app import create_app
from core.error import render_error_response, error_bp


class TestErrorHandling(unittest.TestCase):
    """
    Test suite for HTTP error response generation and Blueprint error handlers.
    """

    def setUp(self):
        self.app = create_app(start_indexer=False)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def test_render_error_response_html(self):
        """
        Verifies that render_error_response returns rendered HTML template for browser requests.
        """
        with self.app.test_request_context("/", headers={"Accept": "text/html"}):
            response, status = render_error_response(404, "Not Found", message="Page does not exist")
            self.assertEqual(status, 404)
            self.assertIn("Mandala Data API", response)
            self.assertIn("Page does not exist", response)

    def test_render_error_response_json(self):
        """
        Verifies that render_error_response returns JSON payload for API requests.
        """
        with self.app.test_request_context("/", headers={"Accept": "application/json"}):
            response, status = render_error_response(400, "Bad Request", message="Invalid parameter", details="Missing param X")
            self.assertEqual(status, 400)
            json_data = response.get_json()
            self.assertEqual(json_data["error"], "Bad Request")
            self.assertEqual(json_data["message"], "Invalid parameter")

    def test_render_error_response_wildcard_accept_returns_json(self):
        """
        Verifies that API clients sending Accept: */* (e.g. requests/curl) receive JSON, not HTML.
        """
        with self.app.test_request_context("/", headers={"Accept": "*/*"}):
            response, status = render_error_response(404, "Data Not Found", message="No data found")
            self.assertEqual(status, 404)
            json_data = response.get_json()
            self.assertEqual(json_data["error"], "Data Not Found")
            self.assertEqual(json_data["message"], "No data found")

    def test_400_bad_request_handler(self):
        """
        Tests 400 error handler.
        """
        @self.app.route("/test-400")
        def trigger_400():
            raise BadRequest("Custom Bad Request")

        res = self.client.get("/test-400", headers={"Accept": "application/json"})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.get_json()["error"], "Bad Request")

    def test_404_not_found_handler(self):
        """
        Tests 404 error handler for unknown endpoints.
        """
        res = self.client.get("/route-that-does-not-exist", headers={"Accept": "application/json"})
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.get_json()["error"], "Not Found")

    def test_405_method_not_allowed_handler(self):
        """
        Tests 405 Method Not Allowed handler.
        """
        res = self.client.post("/internal/data", headers={"Accept": "application/json"})
        self.assertEqual(res.status_code, 405)
        self.assertEqual(res.get_json()["error"], "Method Not Allowed")

    def test_value_error_exception_mapping(self):
        """
        Tests unhandled ValueError mapping to 404 Not Found error response.
        """
        @self.app.route("/test-value-error")
        def trigger_val_err():
            raise ValueError("Dataset not found in storage")

        res = self.client.get("/test-value-error", headers={"Accept": "application/json"})
        self.assertEqual(res.status_code, 404)
        json_data = res.get_json()
        self.assertIn("Dataset not found", json_data["error"])


if __name__ == '__main__':
    unittest.main()
