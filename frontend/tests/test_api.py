import json
from unittest.mock import patch, MagicMock
import requests
import pytest

# --- 1. User Authentication Tests ---
def test_user_login_success(client):
    res = client.post('/API/auth/user-login', json={'username': 'admin', 'password': 'demo-admin-pass'})
    assert res.status_code == 200
    data = res.get_json()
    assert data['status'] == 'success'
    assert data['role'] == 'admin'
    assert 'access_token' in data
    assert 'refresh_token' in data
    assert data['token_type'] == 'Bearer'

def test_user_login_invalid_password(client):
    res = client.post('/API/auth/user-login', json={'username': 'admin', 'password': 'wrongpassword'})
    assert res.status_code == 401
    data = res.get_json()
    assert 'error' in data

def test_user_login_nonexistent_user(client):
    res = client.post('/API/auth/user-login', json={'username': 'nobody', 'password': 'password'})
    assert res.status_code == 401

def test_user_login_missing_credentials(client):
    res = client.post('/API/auth/user-login', json={})
    assert res.status_code == 400

# --- 2. Guest Authentication Tests ---
def test_guest_login_success(client):
    res = client.post('/API/auth/guest-login', json={'client_id': 'guest_test_browser'})
    assert res.status_code == 200
    data = res.get_json()
    assert data['status'] == 'success'
    assert data['role'] == 'guest'
    assert 'access_token' in data
    assert 'refresh_token' in data

# --- 3. Token Refresh / Renewal Tests ---
def test_token_refresh_success(client):
    login_res = client.post('/API/auth/user-login', json={'username': 'admin', 'password': 'demo-admin-pass'})
    refresh_token = login_res.get_json()['refresh_token']

    res = client.post('/API/auth/refresh', headers={'Authorization': f'Bearer {refresh_token}'})
    assert res.status_code == 200
    data = res.get_json()
    assert data['status'] == 'success'
    assert 'access_token' in data
    assert 'refresh_token' in data

def test_token_refresh_without_token(client):
    res = client.post('/API/auth/refresh')
    assert res.status_code == 401

def test_token_refresh_with_invalid_token(client):
    res = client.post('/API/auth/refresh', headers={'Authorization': 'Bearer invalid.token.string'})
    assert res.status_code == 401

# --- 4. Admin Management & RBAC Tests ---
def test_admin_create_user_success(client, admin_token):
    res = client.post('/API/admin/users',
                      headers={'Authorization': f'Bearer {admin_token}'},
                      json={'username': 'operator_1', 'password': 'password123', 'role': 'operator'})
    assert res.status_code == 201
    data = res.get_json()
    assert data['status'] == 'success'

def test_admin_create_duplicate_user(client, admin_token):
    res = client.post('/API/admin/users',
                      headers={'Authorization': f'Bearer {admin_token}'},
                      json={'username': 'admin', 'password': 'password123', 'role': 'admin'})
    assert res.status_code == 400

def test_admin_list_users(client, admin_token):
    res = client.get('/API/admin/users', headers={'Authorization': f'Bearer {admin_token}'})
    assert res.status_code == 200
    data = res.get_json()
    assert data['status'] == 'success'
    assert isinstance(data['users'], list)
    assert len(data['users']) >= 1

def test_admin_delete_user(client, admin_token):
    client.post('/API/admin/users',
                headers={'Authorization': f'Bearer {admin_token}'},
                json={'username': 'temp_user', 'password': 'password123', 'role': 'user'})

    res = client.delete('/API/admin/users/temp_user', headers={'Authorization': f'Bearer {admin_token}'})
    assert res.status_code == 200

def test_admin_cannot_delete_root_admin(client, admin_token):
    res = client.delete('/API/admin/users/admin', headers={'Authorization': f'Bearer {admin_token}'})
    assert res.status_code == 400

def test_non_admin_cannot_access_admin_routes(client, user_token, guest_token):
    res1 = client.get('/API/admin/users', headers={'Authorization': f'Bearer {user_token}'})
    assert res1.status_code == 403

    res2 = client.get('/API/admin/users', headers={'Authorization': f'Bearer {guest_token}'})
    assert res2.status_code == 403

# --- 5. Protected Data Endpoints Tests ---
def test_data_endpoint_unauthenticated(client):
    res = client.get('/API/data?datatype=model&dataname=inacawo_wrf_2d')
    assert res.status_code == 401
    assert res.get_json()['error'] == 'authorization_required'

@patch('api.http_session.get')
def test_data_endpoint_authenticated(mock_get, client, user_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'{"data": [1, 2, 3]}'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    res = client.get('/API/data?datatype=model&dataname=inacawo_wrf_2d',
                     headers={'Authorization': f'Bearer {user_token}'})
    assert res.status_code == 200
    data = res.get_json()
    assert data == {'data': [1, 2, 3]}

@patch('api.http_session.get')
def test_download_endpoint_authenticated(mock_get, client, user_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'binary file content'
    mock_resp.iter_content.return_value = [b'binary file content']
    mock_resp.headers = {'Content-Type': 'application/octet-stream'}
    mock_get.return_value = mock_resp

    res = client.get('/API/download?datatype=model&dataname=inacawo_wrf_2d',
                     headers={'Authorization': f'Bearer {user_token}'})
    assert res.status_code == 200
    assert res.data == b'binary file content'

@patch('api.http_session.get')
def test_metadata1_endpoint_authenticated(mock_get, client, user_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'{"meta": "data1"}'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    res = client.get('/API/metadata1?datatype=model&dataname=inacawo_wrf_2d',
                     headers={'Authorization': f'Bearer {user_token}'})
    assert res.status_code == 200
    data = res.get_json()
    assert data == {"meta": "data1"}

@patch('api.http_session.get')
def test_metadata2_endpoint_authenticated(mock_get, client, user_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'{"meta": "data2"}'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    res = client.get('/API/metadata2?datatype=model&dataname=inacawo_wrf_2d',
                     headers={'Authorization': f'Bearer {user_token}'})
    assert res.status_code == 200
    data = res.get_json()
    assert data == {"meta": "data2"}

@patch('api.http_session.get')
def test_data_endpoint_downstream_error(mock_get, client, user_token):
    mock_get.side_effect = requests.exceptions.RequestException("Dashboard server connection timeout")

    res = client.get('/API/data?datatype=model&dataname=inacawo_wrf_2d',
                     headers={'Authorization': f'Bearer {user_token}'})
    assert res.status_code == 502
    data = res.get_json()
    assert data['error'] == "Dashboard Server is unreachable"


# --- 6. Data Limits & Variable Enforcement Unit Tests ---
@patch('api.http_session.get')
def test_enforce_data_limits_delegated_to_tim_b(mock_get, client, guest_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'{"status": "ok"}'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    # API Tim A does not cap date ranges; authority is delegated to Tim B
    res = client.get('/API/data?datatype=radar&dataname=weather_radar&starttime=2026-07-01&endtime=2026-07-15',
                     headers={'Authorization': f'Bearer {guest_token}'})
    assert res.status_code == 200


@patch('api.http_session.get')
def test_enforce_data_limits_radar_guest_valid(mock_get, client, guest_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'{"status": "ok"}'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    res = client.get('/API/data?datatype=radar&dataname=weather_radar&starttime=2026-07-28&endtime=2026-07-30',
                     headers={'Authorization': f'Bearer {guest_token}'})
    assert res.status_code == 200


@patch('api.http_session.get')
def test_enforce_data_limits_point_slice_allowance(mock_get, client, guest_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'{"status": "ok"}'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    # Radar point slice extends guest limit from 3 days to 30 days
    res = client.get('/API/data?datatype=radar&dataname=weather_radar&starttime=2026-07-01&endtime=2026-07-20&lat=-6.2&lon=106.8',
                     headers={'Authorization': f'Bearer {guest_token}'})
    assert res.status_code == 200


@patch('api.http_session.get')
def test_enforce_data_limits_invalid_variable(mock_get, client, guest_token):
    mock_meta_resp = MagicMock()
    mock_meta_resp.status_code = 200
    mock_meta_resp.json.return_value = {"variables": ["TEMP", "RAIN", "RH"]}
    mock_get.return_value = mock_meta_resp

    res = client.get('/API/data?datatype=model&dataname=inacawo_wrf_2d&var=INVALID_VAR',
                     headers={'Authorization': f'Bearer {guest_token}'})
    assert res.status_code == 422
    data = res.get_json()
    assert data['error'] == 'invalid_variable'
    assert 'available_variables' in data


@patch('api.http_session.get')
def test_enforce_data_limits_admin_unlimited(mock_get, client, admin_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'{"status": "admin_ok"}'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    # Admin is not restricted by 3 days limit on weather_radar
    res = client.get('/API/data?datatype=radar&dataname=weather_radar&starttime=2025-01-01&endtime=2026-07-01',
                     headers={'Authorization': f'Bearer {admin_token}'})
    assert res.status_code == 200


# --- 7. Health & Monitoring Endpoints Tests ---
def test_health_endpoint_unauthenticated(client):
    res = client.get('/API/health')
    assert res.status_code == 401
    assert res.get_json()['error'] == 'authorization_required'


@patch('api.http_session.get')
def test_health_default_summary_authenticated(mock_get, client, guest_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'{"status": "success", "resource": "summary"}'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    res = client.get('/API/health', headers={'Authorization': f'Bearer {guest_token}'})
    assert res.status_code == 200
    data = res.get_json()
    assert data['resource'] == 'summary'
    assert mock_get.call_args[0][0].endswith('/health/summary')


@patch('api.http_session.get')
def test_health_specific_resource_authenticated(mock_get, client, user_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'{"status": "success", "resource": "maws"}'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    res = client.get('/API/health/obs/maws', headers={'Authorization': f'Bearer {user_token}'})
    assert res.status_code == 200
    data = res.get_json()
    assert data['resource'] == 'maws'
    assert mock_get.call_args[0][0].endswith('/health/obs/maws')


@patch('api.http_session.get')
def test_health_satellite_alias_authenticated(mock_get, client, admin_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'{"status": "success", "resource": "himawari"}'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    res = client.get('/API/health/satellite/hima', headers={'Authorization': f'Bearer {admin_token}'})
    assert res.status_code == 200
    assert mock_get.call_args[0][0].endswith('/health/satellite/hima')


@patch('api.http_session.get')
def test_health_endpoint_downstream_error(mock_get, client, guest_token):
    mock_get.side_effect = requests.exceptions.RequestException("Backend connection failed")

    res = client.get('/API/health/summary', headers={'Authorization': f'Bearer {guest_token}'})
    assert res.status_code == 502
    assert res.get_json()['error'] == "Dashboard Server is unreachable"
    assert 'timeout' in mock_get.call_args[1]


# --- 8. Asynchronous Background Jobs Tests ---
@patch('api.http_session.get')
def test_data_async_job_url_rewriting(mock_get, client, guest_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 202
    mock_resp.content = b'{"status":"processing","job_id":"job-123","check_status_url":"/internal/data/jobs/job-123","result_url":"/internal/data/jobs/job-123/result"}'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    res = client.get('/API/data?datatype=obs&dataname=svp', headers={'Authorization': f'Bearer {guest_token}'})
    assert res.status_code == 202
    data = res.get_json()
    assert data['status'] == 'processing'
    assert data['check_status_url'] == '/API/data/jobs/job-123'
    assert data['result_url'] == '/API/data/jobs/job-123/result'


def test_job_status_unauthenticated(client):
    res = client.get('/API/data/jobs/job-123')
    assert res.status_code == 401


@patch('api.http_session.get')
def test_job_status_authenticated(mock_get, client, guest_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'{"status":"completed","job_id":"job-123","progress":100}'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    res = client.get('/API/data/jobs/job-123', headers={'Authorization': f'Bearer {guest_token}'})
    assert res.status_code == 200
    data = res.get_json()
    assert data['status'] == 'completed'
    assert data['progress'] == 100
    assert mock_get.call_args[0][0].endswith('/internal/data/jobs/job-123')


@patch('api.http_session.get')
def test_job_result_authenticated(mock_get, client, user_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'[{"time":"2026-08-01","sea_temperature":301.09}]'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    res = client.get('/API/data/jobs/job-123/result', headers={'Authorization': f'Bearer {user_token}'})
    assert res.status_code == 200
    data = res.get_json()
    assert len(data) == 1
    assert data[0]['sea_temperature'] == 301.09
    assert mock_get.call_args[0][0].endswith('/internal/data/jobs/job-123/result')


@patch('api.http_session.get')
def test_job_status_downstream_error(mock_get, client, guest_token):
    mock_get.side_effect = requests.exceptions.RequestException("Backend failed")
    res = client.get('/API/data/jobs/job-123', headers={'Authorization': f'Bearer {guest_token}'})
    assert res.status_code == 502
    assert res.get_json()['error'] == "Dashboard Server is unreachable"


# --- 9. TCFPS WMS Gateway Endpoints Tests ---
def test_wms_endpoints_unauthenticated(client):
    for path in [
        '/API/TCFPS/metadata/wms/layers',
        '/API/TCFPS/wms?service=WMS&request=GetMap',
        '/API/TCFPS/wms/archive?service=WMS&request=GetMap',
        '/API/TCFPS/wms/cache/stats',
        '/API/TCFPS/wms/health'
    ]:
        res = client.get(path)
        assert res.status_code == 401
        assert res.get_json()['error'] == 'authorization_required'

    res_clear = client.post('/API/TCFPS/wms/cache/clear')
    assert res_clear.status_code == 401
    assert res_clear.get_json()['error'] == 'authorization_required'


@patch('api.http_session.get')
def test_wms_layers_metadata_authenticated(mock_get, client, guest_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'{"layers":["radar_cmax","himawari_ir"]}'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    res = client.get('/API/TCFPS/metadata/wms/layers', headers={'Authorization': f'Bearer {guest_token}'})
    assert res.status_code == 200
    assert res.get_json() == {"layers": ["radar_cmax", "himawari_ir"]}

    called_url = mock_get.call_args[0][0]
    called_headers = mock_get.call_args[1].get('headers', {})
    assert called_url.endswith('/metadata/wms/layers')
    assert 'X-API-Key' in called_headers
    assert len(called_headers['X-API-Key']) > 0


@patch('api.http_session.get')
def test_wms_service_authenticated_header_and_query_token(mock_get, client, user_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'\x89PNG\r\n\x1a\nfake_png_tile'
    mock_resp.headers = {'Content-Type': 'image/png', 'Cache-Control': 'max-age=300'}
    mock_get.return_value = mock_resp

    # Test with query token (e.g. Leaflet L.tileLayer.wms) and verify 'token' is stripped from upstream params
    res = client.get(f'/API/TCFPS/wms?service=WMS&request=GetMap&layers=radar_cmax&token={user_token}')
    assert res.status_code == 200
    assert res.data == b'\x89PNG\r\n\x1a\nfake_png_tile'
    assert res.headers['Content-Type'] == 'image/png'

    called_url = mock_get.call_args[0][0]
    called_params = mock_get.call_args[1].get('params', {})
    called_headers = mock_get.call_args[1].get('headers', {})
    assert called_url.endswith('/wms')
    assert 'token' not in called_params
    assert called_params.get('layers') == ['radar_cmax']
    assert 'X-API-Key' in called_headers


@patch('api.http_session.get')
def test_wms_archive_authenticated(mock_get, client, user_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'\x89PNG\r\n\x1a\nfake_archive_png_tile'
    mock_resp.headers = {'Content-Type': 'image/png'}
    mock_get.return_value = mock_resp

    res = client.get(f'/API/TCFPS/wms/archive?service=WMS&request=GetMap&layers=GFS_Globe_0.25__2T__2-HTGL&token={user_token}')
    assert res.status_code == 200
    assert res.data == b'\x89PNG\r\n\x1a\nfake_archive_png_tile'
    assert mock_get.call_args[0][0].endswith('/wms/archive')
    assert 'token' not in mock_get.call_args[1].get('params', {})
    assert 'X-API-Key' in mock_get.call_args[1].get('headers', {})


@patch('api.http_session.get')
def test_wms_cache_stats_and_health_authenticated(mock_get, client, guest_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'{"status":"ok","layer_count":377}'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    res_stats = client.get('/API/TCFPS/wms/cache/stats', headers={'Authorization': f'Bearer {guest_token}'})
    assert res_stats.status_code == 200
    assert mock_get.call_args[0][0].endswith('/wms/cache/stats')

    res_health = client.get('/API/TCFPS/wms/health', headers={'Authorization': f'Bearer {guest_token}'})
    assert res_health.status_code == 200
    assert mock_get.call_args[0][0].endswith('/wms/health')


@patch('api.http_session.post')
def test_wms_cache_clear_authenticated(mock_post, client, user_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'{"message":"Cache cleared"}'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_post.return_value = mock_resp

    res = client.post('/API/TCFPS/wms/cache/clear', headers={'Authorization': f'Bearer {user_token}'})
    assert res.status_code == 200
    assert res.get_json() == {"message": "Cache cleared"}
    assert mock_post.call_args[0][0].endswith('/wms/cache/clear')
    assert 'X-API-Key' in mock_post.call_args[1].get('headers', {})


@patch('api.http_session.get')
def test_wms_downstream_error(mock_get, client, guest_token):
    mock_get.side_effect = requests.exceptions.RequestException("WMS server unreachable")
    res = client.get('/API/TCFPS/wms?service=WMS&request=GetCapabilities', headers={'Authorization': f'Bearer {guest_token}'})
    assert res.status_code == 502
    assert res.get_json()['error'] == "WMS Server is unreachable"


# --- 10. Admin Cache Management (FE Gateway + Dashboard Backend) Tests ---
def test_admin_cache_endpoints_rbac(client, user_token, guest_token):
    # Unauthenticated -> 401
    assert client.get('/API/admin/cache/status').status_code == 401
    assert client.post('/API/admin/cache/clear').status_code == 401
    assert client.delete('/API/admin/cache/clear').status_code == 401

    # Non-admin -> 403
    for tok in (user_token, guest_token):
        headers = {'Authorization': f'Bearer {tok}'}
        assert client.get('/API/admin/cache/status', headers=headers).status_code == 403
        assert client.post('/API/admin/cache/clear', headers=headers).status_code == 403
        assert client.delete('/API/admin/cache/clear', headers=headers).status_code == 403


@patch('api.http_session.get')
def test_admin_cache_status_combined(mock_get, client, admin_token):
    import api as api_module

    api_module.METADATA_VARS_CACHE["model_wrf"] = {"TEMP", "RH"}
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "flask_cache": {"type": "RedisCache"},
        "config_s3_lru": {"hits": 10, "misses": 2},
        "async_jobs_count": 3
    }
    mock_get.return_value = mock_resp

    res = client.get('/API/admin/cache/status', headers={'Authorization': f'Bearer {admin_token}'})
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "success"
    assert "fe_gateway" in data
    assert data["fe_gateway"]["metadata_vars_cache"]["entries_count"] >= 1
    assert "model_wrf" in data["fe_gateway"]["metadata_vars_cache"]["keys"]
    assert data["dashboard_backend"]["async_jobs_count"] == 3
    assert mock_get.call_args[0][0].endswith('/internal/cache/status')


@patch('api.http_session.get')
def test_admin_cache_status_backend_unreachable(mock_get, client, admin_token):
    mock_get.side_effect = requests.exceptions.RequestException("Connection refused")

    res = client.get('/API/admin/cache/status', headers={'Authorization': f'Bearer {admin_token}'})
    assert res.status_code == 502
    data = res.get_json()
    assert data["status"] == "partial"
    assert "fe_gateway" in data
    assert data["dashboard_backend"]["error"] == "Dashboard Server is unreachable"


@patch('api.http_session.request')
def test_admin_clear_cache_all_combined(mock_req, client, admin_token):
    import api as api_module

    api_module.METADATA_VARS_CACHE["obs_aws"] = {"TEMP"}
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"cleared": ["flask", "s3", "jobs"]}
    mock_req.return_value = mock_resp

    with patch.object(api_module.cache, "clear") as mock_fe_clear:
        res = client.post('/API/admin/cache/clear', headers={'Authorization': f'Bearer {admin_token}'})
        assert res.status_code == 200
        data = res.get_json()
        assert data["status"] == "success"
        assert set(data["fe_gateway"]["cleared"]) == {"fe_redis", "fe_metadata_vars"}
        assert data["fe_gateway"]["metadata_vars_entries_cleared"] >= 1
        assert len(api_module.METADATA_VARS_CACHE) == 0
        mock_fe_clear.assert_called_once()

        assert data["dashboard_backend"]["called"] is True
        assert data["dashboard_backend"]["response"] == {"cleared": ["flask", "s3", "jobs"]}
        assert mock_req.call_args[0][0] == "POST"
        assert mock_req.call_args[0][1].endswith('/internal/cache/clear')
        assert mock_req.call_args[1]["params"] == {"target": "all"}


@patch('api.http_session.request')
def test_admin_clear_cache_selective_targets_and_delete(mock_req, client, admin_token):
    import api as api_module

    # 1. FE-only target (should not call Dashboard backend)
    api_module.METADATA_VARS_CACHE["radar_test"] = {"DBZ"}
    with patch.object(api_module.cache, "clear") as mock_fe_clear:
        res = client.post('/API/admin/cache/clear?target=fe_metadata_vars',
                          headers={'Authorization': f'Bearer {admin_token}'})
        assert res.status_code == 200
        data = res.get_json()
        assert data["fe_gateway"]["cleared"] == ["fe_metadata_vars"]
        assert data["dashboard_backend"]["called"] is False
        assert len(api_module.METADATA_VARS_CACHE) == 0
        mock_fe_clear.assert_not_called()
        mock_req.assert_not_called()

    # 2. Backend-only targets via DELETE with include_running=true (should not clear FE caches)
    api_module.METADATA_VARS_CACHE["keep_me"] = {"WIND"}
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"cleared": ["s3", "jobs"], "include_running": True}
    mock_req.return_value = mock_resp

    with patch.object(api_module.cache, "clear") as mock_fe_clear:
        res = client.delete('/API/admin/cache/clear?target=s3,jobs&include_running=true',
                            headers={'Authorization': f'Bearer {admin_token}'})
        assert res.status_code == 200
        data = res.get_json()
        assert data["fe_gateway"]["called"] is False
        assert "keep_me" in api_module.METADATA_VARS_CACHE
        mock_fe_clear.assert_not_called()
        assert mock_req.call_args[0][0] == "DELETE"
        assert mock_req.call_args[1]["params"] == {"target": "s3,jobs", "include_running": "true"}

    # 3. Invalid target
    res_invalid = client.post('/API/admin/cache/clear?target=fe,invalid_one',
                              headers={'Authorization': f'Bearer {admin_token}'})
    assert res_invalid.status_code == 400
    assert res_invalid.get_json()["error"] == "invalid_target"


@patch('api.http_session.request')
def test_admin_clear_cache_partial_failure_backend_down(mock_req, client, admin_token):
    import api as api_module

    mock_req.side_effect = requests.exceptions.RequestException("Backend connection refused")
    with patch.object(api_module.cache, "clear") as mock_fe_clear:
        res = client.post('/API/admin/cache/clear?target=all',
                          headers={'Authorization': f'Bearer {admin_token}'})
        assert res.status_code == 502
        data = res.get_json()
        assert data["status"] == "partial"
        assert "fe_redis" in data["fe_gateway"]["cleared"]
        assert data["dashboard_backend"]["error"] == "Dashboard Server is unreachable"
        assert "timeout" in mock_req.call_args[1]
        mock_fe_clear.assert_called_once()


# --- 11. Priority 1 Performance, Caching, Timeout & Observability Tests ---
@patch('api.http_session.get')
def test_data_cache_response_filter_caches_only_200_and_sets_headers(mock_get, client, user_token):
    import api as api_module

    # Temporarily switch cache to SimpleCache to verify real caching behavior
    api_module.cache.init_app(api_module.app, config={"CACHE_TYPE": "SimpleCache"})
    try:
        # 1. Upstream returns 500 -> should NOT be cached
        err_resp = MagicMock()
        err_resp.status_code = 500
        err_resp.content = b'{"error":"upstream fail"}'
        err_resp.headers = {'Content-Type': 'application/json'}
        mock_get.return_value = err_resp

        r1 = client.get('/API/data?datatype=model&dataname=inacawo_ocean_2d&cache_test=err',
                        headers={'Authorization': f'Bearer {user_token}'})
        assert r1.status_code == 500
        assert r1.headers.get('X-Cache') == 'MISS'

        # 2. Upstream recovers with 200 -> must NOT serve stale 500, should cache 200
        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.content = b'{"ok": true}'
        ok_resp.headers = {'Content-Type': 'application/json'}
        mock_get.return_value = ok_resp

        r2 = client.get('/API/data?datatype=model&dataname=inacawo_ocean_2d&cache_test=err',
                        headers={'Authorization': f'Bearer {user_token}'})
        assert r2.status_code == 200
        assert r2.get_json() == {"ok": True}
        assert r2.headers.get('X-Cache') == 'MISS'
        assert 'X-Upstream-Time' in r2.headers
        assert 'X-Response-Time' in r2.headers
        assert mock_get.call_count == 2

        # 3. Identical request again -> MUST hit cache (mock_get not called again)
        r3 = client.get('/API/data?datatype=model&dataname=inacawo_ocean_2d&cache_test=err',
                        headers={'Authorization': f'Bearer {user_token}'})
        assert r3.status_code == 200
        assert r3.get_json() == {"ok": True}
        assert r3.headers.get('X-Cache') == 'HIT'
        assert r3.headers.get('X-Upstream-Time') == '0.0ms'
        assert mock_get.call_count == 2

        # 4. Async 202 response -> should NOT be cached
        job_resp = MagicMock()
        job_resp.status_code = 202
        job_resp.content = b'{"status":"processing","job_id":"j1"}'
        job_resp.headers = {'Content-Type': 'application/json'}
        mock_get.return_value = job_resp

        r4 = client.get('/API/data?datatype=model&dataname=inacawo_ocean_2d&cache_test=job',
                        headers={'Authorization': f'Bearer {user_token}'})
        r5 = client.get('/API/data?datatype=model&dataname=inacawo_ocean_2d&cache_test=job',
                        headers={'Authorization': f'Bearer {user_token}'})
        assert r4.status_code == 202 and r5.status_code == 202
        assert mock_get.call_count == 4
    finally:
        api_module.cache.init_app(api_module.app, config={"CACHE_TYPE": "NullCache"})


@patch('api.http_session.get')
def test_data_endpoint_upstream_timeout_returns_504(mock_get, client, user_token):
    mock_get.side_effect = requests.exceptions.ReadTimeout("Read timed out")

    res = client.get('/API/data?datatype=model&dataname=inacawo_ocean_2d',
                     headers={'Authorization': f'Bearer {user_token}'})
    assert res.status_code == 504
    data = res.get_json()
    assert data['error'] == 'upstream_timeout'
    assert 'timeout' in mock_get.call_args[1]


# --- 12. Priority 2 Tests: Cache Key Normalization, Model Coord Rounding, Singleflight, Gzip, Prewarm ---
@patch('api.http_session.get')
def test_priority2_cache_key_strips_token_sorts_var_and_rounds_model_coords(mock_get, client, user_token, guest_token):
    import api as api_module

    api_module.cache.init_app(api_module.app, config={"CACHE_TYPE": "SimpleCache"})
    try:
        # 1. Model query: different JWT tokens, different var order, nearby lat/lon (same 2-decimal bucket)
        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.content = b'{"model": "ocean", "val": 1.25}'
        ok_resp.headers = {'Content-Type': 'application/json'}
        mock_get.return_value = ok_resp

        # Mock metadata validation for var check
        api_module.METADATA_VARS_CACHE["model_inacawo_ocean_2d"] = {"salt_sur", "temp_sur"}

        r1 = client.get(
            f'/API/data?datatype=model&dataname=inacawo_ocean_2d&lat=-1.4966444&lon=115.879558&var=temp_sur,salt_sur&token={user_token}'
        )
        assert r1.status_code == 200
        assert r1.headers.get('X-Cache') == 'MISS'
        assert mock_get.call_count == 1

        # Second request with DIFFERENT guest token, reversed var order, slightly shifted lat/lon -> same rounded (-1.50, 115.88)
        r2 = client.get(
            f'/API/data?datatype=model&dataname=inacawo_ocean_2d&lat=-1.5021111&lon=115.884111&var=salt_sur,temp_sur&token={guest_token}'
        )
        assert r2.status_code == 200
        assert r2.headers.get('X-Cache') == 'HIT'
        assert mock_get.call_count == 1  # Still only 1 upstream call!

        # 2. Obs query: lat/lon must NOT be rounded (different coords -> different cache keys)
        obs_resp = MagicMock()
        obs_resp.status_code = 200
        obs_resp.content = b'[{"station": "A"}]'
        obs_resp.headers = {'Content-Type': 'application/json'}
        mock_get.return_value = obs_resp

        r_obs1 = client.get(
            '/API/data?datatype=obs&dataname=maws&lat=-6.1011&lon=106.8011',
            headers={'Authorization': f'Bearer {user_token}'}
        )
        r_obs2 = client.get(
            '/API/data?datatype=obs&dataname=maws&lat=-6.1044&lon=106.8044',
            headers={'Authorization': f'Bearer {user_token}'}
        )
        assert r_obs1.headers.get('X-Cache') == 'MISS'
        assert r_obs2.headers.get('X-Cache') == 'MISS'
        assert mock_get.call_count == 3
    finally:
        api_module.cache.init_app(api_module.app, config={"CACHE_TYPE": "NullCache"})


@patch('api.http_session.get')
def test_priority2_singleflight_prevents_cache_stampede(mock_get, client, user_token):
    import time as _time
    import concurrent.futures
    import api as api_module

    api_module.cache.init_app(api_module.app, config={"CACHE_TYPE": "SimpleCache"})
    try:
        def slow_upstream(*args, **kwargs):
            _time.sleep(0.4)
            resp = MagicMock()
            resp.status_code = 200
            resp.content = b'{"stampede_protected": true}'
            resp.headers = {'Content-Type': 'application/json'}
            return resp

        mock_get.side_effect = slow_upstream

        def call_api(_):
            with api_module.app.test_client() as c:
                r = c.get(
                    '/API/data?datatype=model&dataname=inacawo_wrf_2d&lat=-6.1751&lon=106.8650&sf_test=1',
                    headers={'Authorization': f'Bearer {user_token}'}
                )
                return r.status_code, r.headers.get('X-Cache'), r.headers.get('X-Singleflight'), r.get_json()

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
            results = list(ex.map(call_api, range(5)))

        assert all(st == 200 and body == {"stampede_protected": True} for st, _, _, body in results)
        # Only 1 thread should have hit upstream!
        assert mock_get.call_count == 1
        caches = [xc for _, xc, _, _ in results]
        sfs = [sf for _, _, sf, _ in results]
        assert caches.count('MISS') == 1
        assert caches.count('HIT') == 4
        assert 'LEADER' in sfs
        assert 'WAITED' in sfs
    finally:
        api_module.cache.init_app(api_module.app, config={"CACHE_TYPE": "NullCache"})


@patch('api.http_session.get')
def test_priority2_gzip_compression_and_dynamic_ttl(mock_get, client, user_token):
    import gzip as _gzip
    import api as api_module

    # Dynamic TTL verification
    assert api_module.get_data_cache_ttl({"datatype": "model", "endtime": "2024-01-01T00:00:00"}) == api_module.DATA_CACHE_TTL_HISTORICAL
    assert api_module.get_data_cache_ttl({"datatype": "model"}) == api_module.DATA_CACHE_TTL_MODEL
    assert api_module.get_data_cache_ttl({"datatype": "obs"}) == api_module.DATA_CACHE_TTL_OBS

    # Large JSON payload (>1KB) compressed when client sends Accept-Encoding: gzip
    big_payload = json.dumps({"series": [{"t": i, "temp": 29.5 + (i % 5) * 0.1} for i in range(200)]}).encode("utf-8")
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = big_payload
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    res_gz = client.get(
        '/API/data?datatype=obs&dataname=vaws&gz=1',
        headers={'Authorization': f'Bearer {user_token}', 'Accept-Encoding': 'gzip'}
    )
    assert res_gz.status_code == 200
    assert res_gz.headers.get('Content-Encoding') == 'gzip'
    assert 'Accept-Encoding' in res_gz.headers.get('Vary', '')
    assert len(res_gz.data) < len(big_payload) / 3
    assert _gzip.decompress(res_gz.data) == big_payload

    # Non-gzip client receives raw uncompressed JSON
    res_raw = client.get(
        '/API/data?datatype=obs&dataname=vaws&gz=1',
        headers={'Authorization': f'Bearer {user_token}', 'Accept-Encoding': 'identity'}
    )
    assert res_raw.status_code == 200
    assert res_raw.headers.get('Content-Encoding') is None
    assert res_raw.data == big_payload


def test_priority2_prewarm_catalog_and_deduplication():
    import prewarm_cache
    catalog = prewarm_cache.load_catalog(prewarm_cache.DEFAULT_LOCATIONS_FILE)
    assert len(catalog["major_cities"]) >= 38
    assert len(catalog["jabodetabek_kecamatan"]) >= 180
    tasks, raw_count = prewarm_cache.build_deduplicated_tasks(catalog, group="all", precision=2)
    assert raw_count >= 220
    assert len(tasks) > 0
    # Verify coordinates are rounded to 2 decimals
    sample = tasks[0]["params"]
    assert len(sample["lat"].split(".")[1]) == 2
    assert len(sample["lon"].split(".")[1]) == 2


@patch('api.http_session.get')
def test_upstream_accept_header_negotiation(mock_get, client, user_token):
    mock_resp = MagicMock()
    mock_resp.status_code = 404
    mock_resp.content = b'{"error":"Data Not Found"}'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    # 1. No Accept header -> defaults to application/json
    client.get('/API/data?datatype=obs&dataname=maws',
               headers={'Authorization': f'Bearer {user_token}'})
    assert mock_get.call_args[1]['headers']['Accept'] == 'application/json'

    # 2. Wildcard */* Accept header (e.g. curl/requests default) -> defaults to application/json
    client.get('/API/data?datatype=obs&dataname=maws',
               headers={'Authorization': f'Bearer {user_token}', 'Accept': '*/*'})
    assert mock_get.call_args[1]['headers']['Accept'] == 'application/json'

    # 3. Explicit browser Accept header (text/html) -> forwarded as-is
    browser_accept = 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8'
    client.get('/API/data?datatype=obs&dataname=maws',
               headers={'Authorization': f'Bearer {user_token}', 'Accept': browser_accept})
    assert mock_get.call_args[1]['headers']['Accept'] == browser_accept

    # 4. Explicit API client Accept header -> forwarded as-is
    api_accept = 'application/json, text/plain, */*'
    client.get('/API/metadata1?datatype=obs&dataname=maws',
               headers={'Authorization': f'Bearer {user_token}', 'Accept': api_accept})
    assert mock_get.call_args[1]['headers']['Accept'] == api_accept

    # 5. Cache key segregation: browser HTML response must never poison JSON API cache
    import api as api_module
    api_module.cache.init_app(api_module.app, config={"CACHE_TYPE": "SimpleCache"})
    try:
        html_resp = MagicMock()
        html_resp.status_code = 200
        html_resp.content = b'<html><body>Data Preview</body></html>'
        html_resp.headers = {'Content-Type': 'text/html; charset=utf-8'}
        mock_get.return_value = html_resp

        r_browser = client.get('/API/data?datatype=obs&dataname=maws&accept_seg=1',
                               headers={'Authorization': f'Bearer {user_token}', 'Accept': browser_accept})
        assert r_browser.status_code == 200
        assert b'Data Preview' in r_browser.data

        json_resp = MagicMock()
        json_resp.status_code = 200
        json_resp.content = b'[{"bmkg_id":"MRK"}]'
        json_resp.headers = {'Content-Type': 'application/json'}
        mock_get.return_value = json_resp

        r_api = client.get('/API/data?datatype=obs&dataname=maws&accept_seg=1',
                           headers={'Authorization': f'Bearer {user_token}', 'Accept': 'application/json'})
        assert r_api.status_code == 200
        assert r_api.get_json() == [{"bmkg_id": "MRK"}]
    finally:
        api_module.cache.init_app(api_module.app, config={"CACHE_TYPE": "NullCache"})


@patch('api.http_session.get')
def test_admin_cache_clear_key_auth_and_least_privilege(mock_get, client, monkeypatch):
    import api as api_module

    test_key = "test-secret-cache-clear-key-2026"
    monkeypatch.setattr(api_module, "CACHE_CLEAR_API_KEY", test_key)

    # 1. Invalid X-Cache-Clear-Key -> 401
    res_bad = client.post('/API/admin/cache/clear?target=fe', headers={'X-Cache-Clear-Key': 'wrong-key'})
    assert res_bad.status_code == 401
    assert res_bad.get_json()['error'] == 'invalid_cache_clear_key'

    # 2. Valid X-Cache-Clear-Key clears FE cache without JWT (1-request webhook)
    api_module.METADATA_VARS_CACHE["model_inacawo"] = {"TEMP"}
    with patch.object(api_module.cache, "clear") as mock_fe_clear:
        res_ok = client.post('/API/admin/cache/clear?target=fe', headers={'X-Cache-Clear-Key': test_key})
        assert res_ok.status_code == 200
        data = res_ok.get_json()
        assert data["status"] == "success"
        assert set(data["fe_gateway"]["cleared"]) == {"fe_redis", "fe_metadata_vars"}
        assert data["dashboard_backend"]["called"] is False
        assert len(api_module.METADATA_VARS_CACHE) == 0
        mock_fe_clear.assert_called_once()

    # 3. Valid X-Cache-Clear-Key can also check /API/admin/cache/status
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"flask_cache": {"type": "RedisCache"}}
    mock_get.return_value = mock_resp
    res_status = client.get('/API/admin/cache/status', headers={'X-Cache-Clear-Key': test_key})
    assert res_status.status_code == 200
    assert res_status.get_json()["status"] == "success"

    # 4. Least privilege: X-Cache-Clear-Key must NOT grant access to /API/admin/users
    res_users = client.get('/API/admin/users', headers={'X-Cache-Clear-Key': test_key})
    assert res_users.status_code == 401

    # 5. Unconfigured (empty) CACHE_CLEAR_API_KEY rejects even empty header
    monkeypatch.setattr(api_module, "CACHE_CLEAR_API_KEY", "")
    res_empty = client.post('/API/admin/cache/clear?target=fe', headers={'X-Cache-Clear-Key': ''})
    assert res_empty.status_code == 401


# --- 12. TCFPS Lightning Gateway Endpoints Tests ---
def test_lightning_endpoints_unauthenticated(client):
    for path in (
        '/API/TCFPS/lightning',
        '/API/TCFPS/lightning/stream',
        '/API/TCFPS/lightning/streams',
    ):
        res = client.get(path)
        assert res.status_code == 401
        assert res.get_json()['error'] == 'authorization_required'


@patch('api.http_session.get')
def test_lightning_list_authenticated_params_and_api_key_injection(mock_get, client, user_token):
    import api as api_module

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b'{"data":[{"id":101,"intensity":12.5}],"meta":{"total":1,"limit":50,"offset":0}}'
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    res = client.get(
        '/API/TCFPS/lightning?since_id=100&start=2026-12-01T00:00:00Z&end=2026-12-01T03:00:00Z'
        '&bbox=95,-11,141,6&limit=50&offset=0&format=geojson&api_key=spoofed&ignored=1',
        headers={'Authorization': f'Bearer {user_token}'}
    )
    assert res.status_code == 200
    assert res.get_json()['data'][0]['id'] == 101

    called_url = mock_get.call_args[0][0]
    called_params = mock_get.call_args[1]['params']
    called_headers = mock_get.call_args[1]['headers']
    assert called_url.endswith('/lightning')
    assert called_params == {
        'since_id': '100',
        'start': '2026-12-01T00:00:00Z',
        'end': '2026-12-01T03:00:00Z',
        'bbox': '95,-11,141,6',
        'limit': '50',
        'offset': '0',
        'format': 'geojson',
        'api_key': api_module.WMS_API_KEY,
    }
    assert 'ignored' not in called_params
    assert called_headers['X-API-Key'] == api_module.WMS_API_KEY


@patch('api.http_session.get')
def test_lightning_stream_and_alias_sse_with_query_token(mock_get, client, guest_token):
    import api as api_module

    for route_path in ('/API/TCFPS/lightning/stream', '/API/TCFPS/lightning/streams'):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {'Content-Type': 'text/event-stream; charset=utf-8'}
        mock_resp.iter_content.return_value = iter([
            b'data: {"type":"FeatureCollection","features":[]}\n\n'
        ])
        mock_get.return_value = mock_resp

        res = client.get(
            f'{route_path}?since_id=500&backfill_minutes=10&bbox=100,-8,115,-4&token={guest_token}'
        )
        assert res.status_code == 200
        assert 'text/event-stream' in res.headers['Content-Type']
        assert res.headers.get('Cache-Control') == 'no-cache'
        assert res.headers.get('X-Accel-Buffering') == 'no'
        assert b'FeatureCollection' in res.data
        mock_resp.close.assert_called_once()

        called_url = mock_get.call_args[0][0]
        called_params = mock_get.call_args[1]['params']
        called_headers = mock_get.call_args[1]['headers']
        assert called_url.endswith('/lightning/stream')
        assert mock_get.call_args[1]['stream'] is True
        assert called_params == {
            'since_id': '500',
            'backfill_minutes': '10',
            'bbox': '100,-8,115,-4',
            'api_key': api_module.WMS_API_KEY,
        }
        assert 'token' not in called_params
        assert called_headers['X-API-Key'] == api_module.WMS_API_KEY


@patch('api.http_session.get')
def test_lightning_stream_upstream_error_and_unreachable(mock_get, client, user_token):
    # Upstream 422 validation error forwarded cleanly
    err_resp = MagicMock()
    err_resp.status_code = 422
    err_resp.content = b'{"detail":"Invalid bbox"}'
    err_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = err_resp

    res_422 = client.get('/API/TCFPS/lightning/stream?bbox=bad', headers={'Authorization': f'Bearer {user_token}'})
    assert res_422.status_code == 422
    assert res_422.get_json() == {"detail": "Invalid bbox"}
    err_resp.close.assert_called_once()

    # Upstream unreachable -> 502
    mock_get.side_effect = requests.exceptions.RequestException("Connection refused")
    res_502 = client.get('/API/TCFPS/lightning', headers={'Authorization': f'Bearer {user_token}'})
    assert res_502.status_code == 502
    assert res_502.get_json()['error'] == "WMS Server is unreachable"


# --- Nearby Stations Endpoint Tests ---
def test_nearby_stations_unauthenticated(client):
    res = client.get('/API/nearby-stations?lat=-5.85&lon=105.95')
    assert res.status_code == 401
    assert res.get_json()['error'] == 'authorization_required'


@patch('api.http_session.get')
def test_nearby_stations_latest_and_historical_forwarding(mock_get, client, user_token):
    payload = {
        "query": {
            "lat": -5.85,
            "lon": 105.95,
            "radius_km": 10.0,
            "mode": "latest",
            "max_age_days": 7,
            "starttime": None,
            "endtime": None,
        },
        "count": 2,
        "stations": [
            {
                "type": "grid",
                "station": "hf_radar",
                "dataname": "bada",
                "id": "bada",
                "station_id": None,
                "station_name": "HF Radar Bada",
                "lon": 105.8628,
                "lat": -5.8598,
                "distance_km": 0.0,
                "center_distance_km": 9.712,
                "is_inside_grid": True,
                "is_dynamic": False,
                "latest_time": "2026-12-15T21:00:00Z",
                "bounds": {
                    "minlon": 105.7273,
                    "maxlon": 105.9982,
                    "minlat": -6.0045,
                    "maxlat": -5.7151,
                },
            },
            {
                "type": "obs",
                "station": "vaws",
                "dataname": "vaws",
                "id": "MMS1_VAWS_26",
                "bmkg_id": "MMS1_VAWS_26",
                "station_id": "wigos_id:0-22000-0-SVRR63K",
                "station_name": None,
                "lon": 105.92,
                "lat": -5.9,
                "distance_km": 6.475,
                "is_dynamic": True,
                "latest_time": "2026-12-12T23:45:00Z",
            },
        ],
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = json.dumps(payload).encode('utf-8')
    mock_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = mock_resp

    res = client.get(
        '/API/nearby-stations?lat=-5.85&lon=105.95&radius=10&types=obs,grid&stations=vaws,bada&max_age_days=7',
        headers={'Authorization': f'Bearer {user_token}'},
    )
    assert res.status_code == 200
    data = res.get_json()
    assert data['count'] == 2
    assert data['stations'][0]['type'] == 'grid'
    assert data['stations'][1]['bmkg_id'] == 'MMS1_VAWS_26'

    called_url = mock_get.call_args[0][0]
    called_params = mock_get.call_args[1]['params']
    assert called_url.endswith('/internal/nearby-stations')
    assert called_params.get('lat') == '-5.85'
    assert called_params.get('lon') == '105.95'
    assert called_params.get('radius') == '10'
    assert called_params.get('types') == 'obs,grid'
    assert called_params.get('stations') == 'vaws,bada'
    assert called_params.get('max_age_days') == '7'


@patch('api.http_session.get')
def test_nearby_stations_validation_error_and_upstream_failures(mock_get, client, guest_token):
    # Upstream 400 Bad Request forwarded cleanly
    err_resp = MagicMock()
    err_resp.status_code = 400
    err_resp.content = b'{"error":"starttime and endtime must be provided together"}'
    err_resp.headers = {'Content-Type': 'application/json'}
    mock_get.return_value = err_resp

    res_400 = client.get(
        '/API/nearby-stations?lat=-5.85&lon=105.95&starttime=2026-12-10T00:00:00Z',
        headers={'Authorization': f'Bearer {guest_token}'},
    )
    assert res_400.status_code == 400
    assert 'starttime' in res_400.get_json()['error']

    # Upstream timeout -> 504
    mock_get.side_effect = requests.exceptions.Timeout("Read timed out")
    res_504 = client.get(
        '/API/nearby-stations?lat=-5.85&lon=105.95',
        headers={'Authorization': f'Bearer {guest_token}'},
    )
    assert res_504.status_code == 504
    assert res_504.get_json()['error'] == 'upstream_timeout'

    # Upstream unreachable -> 502
    mock_get.side_effect = requests.exceptions.RequestException("Connection refused")
    res_502 = client.get(
        '/API/nearby-stations?lat=-5.85&lon=105.95',
        headers={'Authorization': f'Bearer {guest_token}'},
    )
    assert res_502.status_code == 502
    assert res_502.get_json()['error'] == 'Dashboard Server is unreachable'





