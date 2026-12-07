"""Standalone app HTTP policy, independent of managed or administrator APIs."""
import json

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from backend.serving.apps.gate import AppGate, GateRoute, local_next
from backend.serving.apps.gate_access import AppGateAccess
from backend.serving.apps.gate_config import GateConfig, GateTarget

SESSION_COOKIE = "derate_app_cadam_session"
LOGIN_COOKIE = "derate_app_cadam_login"

pytestmark = pytest.mark.raw_http


class NeverProxy:
    async def http(self, *args, **kwargs):
        pytest.fail('refused or reserved request reached the protected upstream')

    async def websocket(self, *args, **kwargs):
        pytest.fail('refused socket reached the protected upstream')


@pytest.fixture
def gate(tmp_path):
    config = GateConfig.from_http("software.lan")
    access = AppGateAccess(config, tmp_path / 'app-auth.sqlite')
    spec = GateTarget(id='cadam', title='CADAM', ui_port=8123, ui_path='/cadam/')
    access.auth.set_password(spec.id, 'derate', 'fixture-password-123456')
    access.auth.set_password('bench', 'derate', 'other-fixture-password')
    folder = tmp_path / 'build'
    folder.mkdir()
    (folder / 'app-login.html').write_text('<!doctype html><title>App login build only</title>')
    routes = {'cadam': GateRoute('cadam', 'CADAM', '/cadam/', 'http://127.0.0.1:33444')}
    app = AppGate(config, access, routes.get, folder, NeverProxy(),
                  listener_app_id=spec.id, listener_port=spec.ui_port)
    client = TestClient(app, base_url=config.origin_for(spec.id, spec.ui_port), follow_redirects=False)
    yield client, access, routes
    client.close()
    access.close()


def login(client, password='fixture-password-123456', next_path='/cadam/editor/project'):
    state = client.get('/_derate/state').json()
    return client.post('/_derate/login', params={'next': next_path},
                       headers={'origin': str(client.base_url).rstrip('/')},
                       json={'username': 'derate', 'password': password, 'csrf': state['csrf']})


def test_deep_document_redirects_but_assets_and_api_are_not_anonymous(gate):
    client, _, _ = gate
    response = client.get('/cadam/editor/project', headers={'accept':'text/html'})
    assert response.status_code == 302
    assert response.headers['location'] == '/_derate/login?next=%2Fcadam%2Feditor%2Fproject'
    for path in ('/cadam/api/health', '/cadam/assets/editor.js', '/favicon.ico'):
        response = client.get(path)
        assert response.status_code == 401
        assert 'www-authenticate' not in response.headers
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect('/socket', headers={'origin': str(client.base_url).rstrip('/')}):
            pytest.fail('anonymous socket accepted')


def test_app_login_and_logout_use_distinct_http_app_cookie(gate):
    client, access, _ = gate
    response = login(client)
    assert response.status_code == 200
    assert response.json()['next'] == '/cadam/editor/project'
    cookie = response.headers['set-cookie']
    assert SESSION_COOKIE in cookie and 'Secure' not in cookie and 'HttpOnly' in cookie
    assert 'SameSite=strict' in cookie and 'Path=/' in cookie and 'Domain=' not in cookie
    token = client.cookies.get(SESSION_COOKIE)
    state = client.get('/_derate/state').json()
    assert state['authenticated'] and state['title'] == 'CADAM'
    assert access.auth.session('bench', token) is None
    response = client.post('/_derate/logout', headers={'origin': str(client.base_url).rstrip('/')}, json={'csrf':state['csrf']})
    assert response.status_code == 200 and access.auth.session('cadam',token) is None
    assert not client.get('/_derate/state').json()['authenticated']


def test_wrong_password_and_unknown_user_have_generic_refusal_without_popup(gate):
    client, _, _ = gate
    wrong = login(client, password='wrong-password')
    state = client.get('/_derate/state').json()
    unknown = client.post('/_derate/login', headers={'origin': str(client.base_url).rstrip('/')},
                          json={'username':'unknown','password':'wrong-password','csrf':state['csrf']})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    assert 'www-authenticate' not in wrong.headers


@pytest.mark.parametrize('origin', [None, 'null', 'https://foreign.invalid', 'https://bench.apps.example.com:8443'])
def test_missing_null_foreign_and_sibling_origins_cannot_write_or_open_socket(gate, origin):
    client, _, _ = gate
    headers = {'origin':origin} if origin is not None else {}
    state = client.get('/_derate/state').json()
    assert client.post('/_derate/login', headers=headers, json={'username':'derate','password':'fixture-password-123456','csrf':state['csrf']}).status_code == 403
    assert client.post('/cadam/api/projects',headers=headers).status_code == 403
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect('/socket',headers=headers):
            pytest.fail('foreign socket accepted')


def test_bootstrap_is_app_bound_expires_rotates_and_rejects_unicode(gate, monkeypatch):
    client, _, routes = gate
    first = client.get('/_derate/state').json()['csrf']
    response = login(client, password='wrong')
    assert response.status_code == 401 and client.cookies.get(LOGIN_COOKIE) != first
    headers = {'origin': str(client.base_url).rstrip('/')}
    for csrf in (first, 'é', '\ud800', 'forged'):
        response = client.post('/_derate/login',headers=headers,content=json.dumps({'username':'derate','password':'fixture-password-123456','csrf':csrf}))
        assert response.status_code == 403
    state = client.get('/_derate/state').json()
    routes['bench'] = GateRoute('bench','Bench','/','http://127.0.0.1:33445')
    # A bootstrap signed for another app cannot be replayed under our cookie name.
    bootstrap = client.app._bootstrap('bench')
    response = client.post('/_derate/login',
                           headers={**headers, 'cookie': f'{LOGIN_COOKIE}={bootstrap}'},
                           json={'username':'derate','password':'fixture-password-123456','csrf':bootstrap})
    assert response.status_code == 403
    state = client.get('/_derate/state').json()
    import backend.serving.apps.gate as module
    now = module.time.time()
    monkeypatch.setattr(module.time,'time',lambda:now+601)
    assert client.post('/_derate/login',headers=headers,json={'username':'derate','password':'fixture-password-123456','csrf':state['csrf']}).status_code == 403


def test_forged_and_other_app_sessions_are_not_admin_or_app_access(gate):
    client, access, _ = gate
    _, token = access.auth.login('bench','derate','other-fixture-password','127.0.0.1')
    for cookie in (f'{SESSION_COOKIE}=forged', f'{SESSION_COOKIE}={token}', 'derate_session=admin', '__Host-derate_session=admin'):
        assert client.get('/cadam/api/projects',headers={'cookie':cookie}).status_code == 401


def test_coordinator_ip_open_is_allowed_but_cross_site_subresources_are_not(gate):
    client, _, _ = gate
    response = client.get('/cadam/',headers={'sec-fetch-site':'cross-site','sec-fetch-mode':'navigate','sec-fetch-dest':'document','accept':'text/html'})
    assert response.status_code == 302
    assert client.get('/_derate/account',headers={'sec-fetch-site':'cross-site','sec-fetch-mode':'navigate','sec-fetch-dest':'document'}).status_code == 200
    assert client.get('/cadam/api/projects',headers={'sec-fetch-site':'cross-site'}).status_code == 403
    assert client.get('/_derate/state',headers={'origin':'https://bench.apps.example.com:8443','sec-fetch-site':'same-site'}).status_code == 403
    assert client.get('/_derate/state',headers={'origin':'https://bench.apps.example.com:8443',
                                              'sec-fetch-site':'same-site','sec-fetch-mode':'cors',
                                              'sec-fetch-dest':'empty','accept':'text/html'}).status_code == 403


def test_unknown_duplicate_and_forwarded_hosts_do_not_select_app(gate):
    client, _, _ = gate
    for host in ('other.apps.example.com:8443','cadam.apps.example.com:443','x#','coordinator.invalid'):
        assert client.get('/_derate/state',headers={'host':host,'x-forwarded-host':'cadam.apps.example.com:8443'}).status_code == 404
    request = client.build_request('GET','/_derate/state',headers=[('host','software.lan:8123'),('host','software.lan:8123')])
    assert client.send(request).status_code == 404


def test_reserved_assets_never_fall_back_to_coordinator_bundle_and_are_no_store(gate):
    client, _, _ = gate
    response = client.get('/_derate/login')
    assert response.status_code == 200 and 'App login build only' in response.text
    assert response.headers['cache-control'] == 'no-store'
    assert "frame-ancestors 'none'" in response.headers['content-security-policy']
    for path in ('/_derate/assets/missing.js','/_derate/api/auth/state','/_derate/assets/../../index.html'):
        assert client.get(path).status_code in (401,404)


@pytest.mark.parametrize('value', ['//foreign.invalid','https://foreign.invalid','/\\evil','/%2f%2fevil','/%252f%252fevil','/_derate/login','/a/../_derate/account','/%5cevil','/%0aevil','/\x00evil'])
def test_next_never_leaves_app_or_enters_gate(value):
    assert local_next(value,'/cadam/') == '/cadam/'


def test_invalid_ui_fallback_cannot_bypass_next_validation():
    assert local_next(None,'/%2f%2fevil') == '/'


def test_oversized_login_body_is_rejected_before_hashing(gate):
    client, _, _ = gate
    response = client.post('/_derate/login',headers={'origin':str(client.base_url).rstrip('/')},json={'username':'derate','password':'x'*8192,'csrf':'forged'})
    assert response.status_code == 400


@pytest.mark.parametrize("extra", ["NaN", "Infinity", "1e999", "[" * 1200 + "null" + "]" * 1200])
def test_invalid_json_values_are_refused_without_issuing_a_session(gate, extra):
    client, _, _ = gate
    state = client.get("/_derate/state").json()
    body = json.dumps({"username": "derate", "password": "fixture-password-123456", "csrf": state["csrf"]})
    body = body[:-1] + ',"extra":' + extra + "}"
    response = client.post("/_derate/login", content=body, headers={"origin": str(client.base_url).rstrip("/")})
    assert response.status_code == 400
    assert SESSION_COOKIE not in client.cookies
    assert login(client).status_code == 200
