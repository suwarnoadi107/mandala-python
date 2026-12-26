import os
import tempfile
import sqlite3
import pytest
from werkzeug.security import generate_password_hash
import api

@pytest.fixture(scope="session")
def app():
    # Setup temporary database
    db_fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(db_fd)
    
    api.DB_PATH = db_path
    api.app.config["TESTING"] = True
    api.app.config["JWT_SECRET_KEY"] = "test-jwt-secret-key-32bytes-long!"
    
    # Configure NullCache for isolated unit testing (no Redis dependency)
    api.cache.init_app(api.app, config={"CACHE_TYPE": "NullCache"})
    
    # Initialize DB schema and seed default admin & user accounts
    api.init_db()

    yield api.app

    # Teardown
    if os.path.exists(db_path):
        os.remove(db_path)

@pytest.fixture
def client(app):
    return app.test_client()

@pytest.fixture
def app_context(app):
    with app.app_context():
        yield

@pytest.fixture
def admin_token(client):
    res = client.post('/API/auth/user-login', json={'username': 'admin', 'password': 'demo-admin-pass'})
    return res.get_json()['access_token']

@pytest.fixture
def user_token(client):
    res = client.post('/API/auth/user-login', json={'username': 'user', 'password': 'demo-user-pass'})
    return res.get_json()['access_token']

@pytest.fixture
def guest_token(client):
    res = client.post('/API/auth/guest-login', json={'client_id': 'pytest_guest'})
    return res.get_json()['access_token']
