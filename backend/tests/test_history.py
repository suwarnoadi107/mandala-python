"""
Unit tests for in-memory request tracking and history dashboard page.
"""

import sys
import unittest
from pathlib import Path

# Add project root to python path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.app import create_app
from core.history import tracker


class TestHistoryTracker(unittest.TestCase):
    """
    Test suite for Request History Tracker and /history endpoints.
    """

    def setUp(self):
        """
        Sets up test client and clears history buffer before each test.
        """
        self.app = create_app(start_indexer=False)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        tracker.clear()

    def test_request_recording_middleware(self):
        """
        Verifies that requests to API routes are automatically recorded in memory.
        """
        # Perform test API requests
        self.client.get('/internal/metadata1?datatype=model&dataname=test')
        self.client.get('/internal/data?datatype=grid&dataname=radar')

        records = tracker.get_history()
        self.assertGreaterEqual(len(records), 2)
        
        endpoints = [r["endpoint"] for r in records]
        self.assertIn("/internal/metadata1", endpoints)
        self.assertIn("/internal/data", endpoints)

    def test_history_html_dashboard_page(self):
        """
        Verifies that /history renders HTML dashboard with navigation links.
        """
        # Trigger a request to seed history
        self.client.get('/internal/metadata1?datatype=model&dataname=test')

        response = self.client.get('/history', headers={'Accept': 'text/html'})
        self.assertEqual(response.status_code, 200)
        
        html_content = response.get_data(as_text=True)
        self.assertIn("Mandala Data API", html_content)
        self.assertIn("Request & Conversion History", html_content)
        self.assertIn("Swagger Docs", html_content)
        self.assertIn("Total Requests", html_content)

    def test_history_json_endpoint(self):
        """
        Verifies that /history?format=json returns structured JSON metrics and history records.
        """
        self.client.get('/internal/metadata1?datatype=obs&dataname=svp')

        response = self.client.get('/history?format=json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.is_json)

        data = response.get_json()
        self.assertEqual(data["status"], "success")
        self.assertIn("stats", data)
        self.assertIn("history", data)
        self.assertGreaterEqual(data["total_records"], 1)

    def test_clear_history_endpoint(self):
        """
        Verifies that POST /history/clear resets the history buffer.
        """
        self.client.get('/internal/metadata1?datatype=obs&dataname=svp')
        self.assertGreater(len(tracker.get_history()), 0)

        response = self.client.post('/history/clear')
        self.assertEqual(response.status_code, 200)

        self.assertEqual(len(tracker.get_history()), 0)


if __name__ == '__main__':
    unittest.main()
