import json
from unittest.mock import patch, MagicMock
import pytest
from client import MandalaAPIClient

def test_client_init():
    client = MandalaAPIClient(base_url="http://localhost:2008")
    assert client.base_url == "http://localhost:2008"
    assert client.access_token is None

@patch("requests.post")
def test_client_login_user(mock_post):
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {
        "status": "success",
        "role": "admin",
        "username": "admin",
        "access_token": "fake_access_token",
        "refresh_token": "fake_refresh_token"
    }
    mock_post.return_value = mock_resp

    client = MandalaAPIClient()
    result = client.login_user("admin", "password123")

    assert result["role"] == "admin"
    assert client.access_token == "fake_access_token"
    assert client.refresh_token == "fake_refresh_token"
    assert client.role == "admin"

@patch("requests.post")
def test_client_login_guest(mock_post):
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {
        "status": "success",
        "role": "guest",
        "access_token": "guest_access_token",
        "refresh_token": "guest_refresh_token"
    }
    mock_post.return_value = mock_resp

    client = MandalaAPIClient()
    result = client.login_guest("guest_client_1")

    assert result["role"] == "guest"
    assert client.access_token == "guest_access_token"

@patch("requests.post")
def test_client_renew_tokens(mock_post):
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {
        "status": "success",
        "role": "user",
        "access_token": "new_access_token",
        "refresh_token": "new_refresh_token"
    }
    mock_post.return_value = mock_resp

    client = MandalaAPIClient()
    client.refresh_token = "old_refresh_token"
    client.role = "user"
    result = client.renew_tokens()

    assert result["access_token"] == "new_access_token"
    assert client.access_token == "new_access_token"

@patch("requests.request")
def test_client_admin_create_user(mock_request):
    mock_resp = MagicMock()
    mock_resp.status_code = 201
    mock_resp.json.return_value = {"status": "success", "message": "User created"}
    mock_request.return_value = mock_resp

    client = MandalaAPIClient()
    client.access_token = "valid_admin_token"
    res = client.admin_create_user("new_operator", "pass123", role="operator")

    assert res["status"] == "success"
    mock_request.assert_called_once()

@patch("requests.request")
def test_client_get_data(mock_request):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"data": [1, 2, 3]}
    mock_request.return_value = mock_resp

    client = MandalaAPIClient()
    client.access_token = "valid_token"
    
    res = client.get_data(datatype="model", dataname="inacawo_wrf_2d")
    assert res == {"data": [1, 2, 3]}

@patch("requests.request")
def test_client_get_health_summary(mock_request):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"status": "success", "resource": "summary", "total_records": 10}
    mock_request.return_value = mock_resp

    client = MandalaAPIClient()
    client.access_token = "valid_token"

    res = client.get_health("summary")
    assert res["status"] == "success"
    assert res["resource"] == "summary"
    mock_request.assert_called_once_with(
        "GET",
        "http://127.0.0.1:2008/API/health/summary",
        headers={"Authorization": "Bearer valid_token"},
        json=None,
        params={}
    )

@patch("requests.request")
def test_client_get_health_specific_resource(mock_request):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"status": "success", "resource": "maws"}
    mock_request.return_value = mock_resp

    client = MandalaAPIClient()
    client.access_token = "valid_token"

    res = client.get_health("obs/maws")
    assert res["status"] == "success"
    assert res["resource"] == "maws"
    mock_request.assert_called_once_with(
        "GET",
        "http://127.0.0.1:2008/API/health/obs/maws",
        headers={"Authorization": "Bearer valid_token"},
        json=None,
        params={}
    )

@patch("requests.request")
def test_client_get_job_status(mock_request):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"status": "completed", "job_id": "test-job-id"}
    mock_request.return_value = mock_resp

    client = MandalaAPIClient()
    client.access_token = "valid_token"

    res = client.get_job_status("test-job-id")
    assert res["status"] == "completed"
    assert res["job_id"] == "test-job-id"
    mock_request.assert_called_once_with(
        "GET",
        "http://127.0.0.1:2008/API/data/jobs/test-job-id",
        headers={"Authorization": "Bearer valid_token"},
        json=None,
        params=None
    )

@patch("requests.request")
def test_client_get_job_result(mock_request):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = [{"time": "2026-08-01", "sea_temperature": 301.09}]
    mock_request.return_value = mock_resp

    client = MandalaAPIClient()
    client.access_token = "valid_token"

    res = client.get_job_result("test-job-id")
    assert len(res) == 1
    assert res[0]["sea_temperature"] == 301.09
    mock_request.assert_called_once_with(
        "GET",
        "http://127.0.0.1:2008/API/data/jobs/test-job-id/result",
        headers={"Authorization": "Bearer valid_token"},
        json=None,
        params=None
    )


@patch("requests.request")
def test_client_get_nearby_stations(mock_request):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "query": {"lat": -5.85, "lon": 105.95, "radius_km": 10.0, "mode": "latest"},
        "count": 1,
        "stations": [{"type": "obs", "station": "vaws", "dataname": "vaws", "id": "MMS1_VAWS_26"}],
    }
    mock_request.return_value = mock_resp

    client = MandalaAPIClient()
    client.access_token = "valid_token"

    res = client.get_nearby_stations(
        lat=-5.85,
        lon=105.95,
        radius=10,
        types=["obs", "grid"],
        stations=["vaws", "bada"],
        max_age_days=7,
    )
    assert res["count"] == 1
    assert res["stations"][0]["id"] == "MMS1_VAWS_26"
    mock_request.assert_called_once_with(
        "GET",
        "http://127.0.0.1:2008/API/nearby-stations",
        headers={"Authorization": "Bearer valid_token"},
        json=None,
        params={
            "lat": -5.85,
            "lon": 105.95,
            "radius": 10,
            "types": "obs,grid",
            "stations": "vaws,bada",
            "max_age_days": 7,
        },
    )


