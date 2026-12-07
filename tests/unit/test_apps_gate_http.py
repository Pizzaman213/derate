"""Standalone listener Host/Origin, app cookies and real socket admission."""
import pytest
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse
from starlette.websockets import WebSocketDisconnect

from backend.serving.apps.gate import AppGate, GateRoute
from backend.serving.apps.gate_access import AppGateAccess
from backend.serving.apps.gate_config import GateConfig, HTTP_WARNING
from backend.serving.apps.gate_headers import request_headers, response_headers

pytestmark = pytest.mark.raw_http


class EchoProxy:
    async def http(self, request, endpoint, origin, **kwargs):
        return JSONResponse({'origin': origin, 'body': (await request.body()).decode()})

    async def websocket(self, conn, endpoint, origin, **kwargs):
        await conn.accept(subprotocol='app.echo')
        await conn.send_bytes(await conn.receive_bytes())
        await conn.close()


@pytest.fixture
def clients(tmp_path):
    config = GateConfig.from_http('software.lan')
    access = AppGateAccess(config, tmp_path / 'app-auth.sqlite')
    result = {}
    for app_id, port in [('cadam', 3094), ('bench', 3095)]:
        access.auth.set_password(app_id, 'derate', 'fixture-only-app-password')
        route = GateRoute(app_id, app_id.upper(), '/', 'http://127.0.0.1:33444')
        application = AppGate(config, access, {app_id: route}.get, tmp_path, EchoProxy(),
                              listener_app_id=app_id, listener_port=port)
        result[app_id] = TestClient(application, base_url=config.origin_for(app_id, port), follow_redirects=False)
    yield result, access
    for client in result.values():
        client.close()
    access.close()


def sign_in(client):
    state = client.get('/_derate/state').json()
    return client.post('/_derate/login', json={'username': 'derate', 'password': 'fixture-only-app-password',
                                             'csrf': state['csrf']},
                       headers={'origin': str(client.base_url).rstrip('/')})


def test_http_login_warning_and_cross_app_cookie_replay(clients):
    clients, access = clients
    cadam, bench = clients['cadam'], clients['bench']
    state = cadam.get('/_derate/state')
    assert state.json()['transport'] == 'http' and state.json()['warning'] == HTTP_WARNING
    assert sign_in(cadam).status_code == 200
    token = cadam.cookies.get('derate_app_cadam_session')
    assert cadam.get('/private').status_code == 200
    assert bench.get('/private', headers={'cookie': f'derate_app_cadam_session={token}'}).status_code == 401
    assert bench.get('/private', headers={'cookie': f'derate_app_bench_session={token}'}).status_code == 401


@pytest.mark.parametrize('host', ['software.lan:3095', 'software.lan:03094', 'other:3094',
                                  'software.lan', 'software.lan:3094/x'])
def test_http_listener_cannot_select_another_app_by_host(clients, host):
    clients, _ = clients
    assert clients['cadam'].get('/_derate/state', headers={'host': host}).status_code == 404


def test_http_origin_and_websocket_boundaries(clients):
    clients, _ = clients
    client = clients['cadam']
    assert sign_in(client).status_code == 200
    origin = 'http://software.lan:3094'
    for foreign in (None, 'null', 'http://software.lan:3095', 'https://software.lan:3094', 'http://attacker'):
        headers = {} if foreign is None else {'origin': foreign}
        assert client.post('/upload', content=b'bytes', headers=headers).status_code == 403
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect('ws://software.lan:3094/socket', headers=headers):
                pytest.fail('foreign socket accepted')
    assert client.post('/upload', content=b'bytes', headers={'origin': origin}).json() == {'origin': origin, 'body': 'bytes'}
    with client.websocket_connect('ws://software.lan:3094/socket', headers={'origin': origin},
                                  subprotocols=['app.echo']) as connection:
        assert connection.accepted_subprotocol == 'app.echo'
        connection.send_bytes(b'payload')
        assert connection.receive_bytes() == b'payload'


def test_http_filters_gate_admin_cookies_and_rewrites_public_origin():
    endpoint, origin = 'http://127.0.0.1:33444', 'http://software.lan:3094'
    headers = dict(request_headers([(b'cookie', b'derate_session=admin; derate_app_cadam_session=a; derate_app_bench_login=b; app=ok')], endpoint))
    assert headers[b'cookie'] == b'app=ok'
    headers = response_headers([(b'set-cookie', b'app=yes; Secure; Domain=127.0.0.1; HttpOnly'),
                                (b'set-cookie', b'derate_app_bench_session=overwrite'),
                                (b'location', b'http://127.0.0.1:33444/editor')], endpoint, origin)
    assert (b'set-cookie', b'app=yes; httponly') in headers
    assert (b'location', b'http://software.lan:3094/editor') in headers
    assert len([name for name, _ in headers if name == b'set-cookie']) == 1


@pytest.mark.parametrize('same_site', [b'None', b'none', b'nOnE'])
def test_http_samesite_none_cookie_is_browser_compatible(same_site):
    headers = response_headers([(b'set-cookie', b'app_session=yes; Secure; HttpOnly; SameSite=' + same_site)],
                               'http://127.0.0.1:33444', 'http://software.lan:3094')
    assert dict(headers)[b'set-cookie'] == b'app_session=yes; httponly; samesite=Lax'
