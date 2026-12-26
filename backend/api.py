"""
Mandala Backend API Entry Point.

This module serves as the primary entry point for launching the Mandala Data API Flask application.
It initializes the application using `create_app` with background indexing enabled and starts
the Flask development server when executed directly.

Module Attributes:
    app (Flask): The initialized Flask application instance.
"""

from core.app import create_app

app = create_app(start_indexer=True)

if __name__ == "__main__":
    app.run(debug=True, port=8448)