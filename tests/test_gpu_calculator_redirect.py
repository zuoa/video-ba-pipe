"""Issue #11：/admin/gpu-calculator 历史入口重定向与 /gpu-calculator 可信前端转发测试。"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from types import SimpleNamespace
import urllib.error

import peewee as pw
import pytest

import app.setup_database as setup_database


@pytest.fixture
def webapp_mod(tmp_path, monkeypatch):
    monkeypatch.setattr(setup_database, 'verify_database_schema', lambda: None)
    import app.web.webapp as webapp_module

    test_db = pw.SqliteDatabase(str(tmp_path / 'gpu_calculator_redirect.db'))
    monkeypatch.setattr(webapp_module, 'db', test_db)
    try:
        yield webapp_module
    finally:
        if not test_db.is_closed():
            test_db.close()


@pytest.fixture
def client(webapp_mod, monkeypatch):
    for env_name in (
        'FRONTEND_INTERNAL_URL',
        'FRONTEND_PUBLIC_URL',
        'FRONTEND_BASE_URL',
        'FRONTEND_PORT',
        'HTTP_PORT',
    ):
        monkeypatch.delenv(env_name, raising=False)
    monkeypatch.setattr(
        webapp_mod,
        'get_public_media_config',
        lambda: SimpleNamespace(public_base_url=''),
    )
    webapp_mod.app.config['TESTING'] = True
    with webapp_mod.app.test_client() as test_client:
        yield test_client


def test_admin_gpu_calculator_redirects_to_frontend_route(client):
    response = client.get('/admin/gpu-calculator')
    assert response.status_code == 302
    assert response.headers['Location'].endswith('/gpu-calculator')
    assert response.headers['Location'].startswith('http://localhost:8080/')


def test_redirect_preserves_query_string(client):
    response = client.get('/admin/gpu-calculator?from=legacy&streams=32')
    assert response.status_code == 302
    assert response.headers['Location'].endswith('/gpu-calculator?from=legacy&streams=32')


def test_frontend_public_url_env_takes_priority(client, monkeypatch):
    monkeypatch.setenv('FRONTEND_PUBLIC_URL', 'https://ui.example.com/')
    response = client.get(
        '/admin/gpu-calculator',
        headers={
            'Host': 'evil.example.com',
            'X-Forwarded-Proto': 'http',
            'X-Forwarded-Host': 'edge.example.com',
        },
        environ_base={'REMOTE_ADDR': '10.10.1.25'},
    )
    assert response.status_code == 302
    assert response.headers['Location'] == 'https://ui.example.com/gpu-calculator'


def test_invalid_frontend_public_url_is_ignored(client, monkeypatch):
    monkeypatch.setenv('FRONTEND_PUBLIC_URL', 'javascript:alert(1)')
    response = client.get('/admin/gpu-calculator')
    assert response.status_code == 302
    assert response.headers['Location'] == 'http://localhost:8080/gpu-calculator'


def test_public_media_config_base_url_is_used(client, webapp_mod, monkeypatch):
    monkeypatch.setattr(
        webapp_mod,
        'get_public_media_config',
        lambda: SimpleNamespace(public_base_url='https://media.example.com'),
    )
    response = client.get(
        '/admin/gpu-calculator',
        headers={
            'Host': 'evil.example.com',
            'X-Forwarded-Proto': 'http',
            'X-Forwarded-Host': 'edge.example.com',
        },
        environ_base={'REMOTE_ADDR': '10.10.1.25'},
    )
    assert response.status_code == 302
    assert response.headers['Location'] == 'https://media.example.com/gpu-calculator'


@pytest.mark.parametrize('remote_addr', ['127.0.0.1', '::1', '::ffff:127.0.0.1'])
def test_untrusted_headers_ignored_on_loopback_request(client, remote_addr):
    response = client.get(
        '/admin/gpu-calculator?from=legacy',
        headers={
            'Host': 'evil.example.com',
            'X-Forwarded-Proto': 'https',
            'X-Forwarded-Host': 'edge.example.com',
        },
        environ_base={'REMOTE_ADDR': remote_addr},
    )
    assert response.status_code == 302
    location = response.headers['Location']
    assert 'edge.example.com' not in location
    assert 'evil.example.com' not in location
    assert location == 'http://localhost:8080/gpu-calculator?from=legacy'


def test_untrusted_headers_ignored_on_non_loopback_request(client):
    response = client.get(
        '/admin/gpu-calculator',
        headers={
            'Host': 'evil.example.com',
            'X-Forwarded-Proto': 'https',
            'X-Forwarded-Host': 'edge.example.com',
        },
        environ_base={'REMOTE_ADDR': '10.10.1.25'},
    )
    assert response.status_code == 302
    location = response.headers['Location']
    assert 'edge.example.com' not in location
    assert 'evil.example.com' not in location
    assert location == '/gpu-calculator'

    response_with_query = client.get(
        '/admin/gpu-calculator?from=legacy&streams=32',
        headers={
            'Host': 'evil.example.com',
            'X-Forwarded-Proto': 'https',
            'X-Forwarded-Host': 'edge.example.com',
        },
        environ_base={'REMOTE_ADDR': '10.10.1.25'},
    )
    assert response_with_query.status_code == 302
    location_with_query = response_with_query.headers['Location']
    assert 'edge.example.com' not in location_with_query
    assert 'evil.example.com' not in location_with_query
    assert location_with_query == '/gpu-calculator?from=legacy&streams=32'


def test_frontend_port_env_overrides_default(client, monkeypatch):
    monkeypatch.setenv('FRONTEND_PORT', '9000')
    response = client.get('/admin/gpu-calculator')
    assert response.status_code == 302
    assert response.headers['Location'] == 'http://localhost:9000/gpu-calculator'

    monkeypatch.setenv('FRONTEND_PORT', '80')
    response_port_80 = client.get('/admin/gpu-calculator')
    assert response_port_80.status_code == 302
    assert response_port_80.headers['Location'] == 'http://localhost/gpu-calculator'


def test_http_port_env_fallback_and_frontend_port_precedence(client, monkeypatch):
    monkeypatch.setenv('HTTP_PORT', '18080')
    response = client.get('/admin/gpu-calculator')
    assert response.status_code == 302
    assert response.headers['Location'] == 'http://localhost:18080/gpu-calculator'

    monkeypatch.setenv('FRONTEND_PORT', '9000')
    response_with_frontend_port = client.get('/admin/gpu-calculator')
    assert response_with_frontend_port.status_code == 302
    assert response_with_frontend_port.headers['Location'] == 'http://localhost:9000/gpu-calculator'


def test_malicious_host_header_cannot_inject_external_domain(client):
    loopback_response = client.get(
        '/admin/gpu-calculator',
        headers={
            'Host': 'evil.example.com',
            'X-Forwarded-Host': 'evil.example.com/path?x=1',
        },
    )
    assert loopback_response.status_code == 302
    assert 'evil.example.com' not in loopback_response.headers['Location']
    assert loopback_response.headers['Location'] == 'http://localhost:8080/gpu-calculator'

    external_response = client.get(
        '/admin/gpu-calculator',
        headers={
            'Host': 'evil.example.com',
            'X-Forwarded-Host': 'evil.example.com/path?x=1',
        },
        environ_base={'REMOTE_ADDR': '10.10.1.25'},
    )
    assert external_response.status_code == 302
    assert 'evil.example.com' not in external_response.headers['Location']
    assert external_response.headers['Location'] == '/gpu-calculator'


def test_encoded_crlf_in_query_string_cannot_inject_headers(client):
    response = client.get('/admin/gpu-calculator?a=1%0d%0aSet-Cookie:%20x=1')
    assert response.status_code == 302
    location = response.headers['Location']
    # 换行必须保持百分号编码，不得出现真实 CR/LF，也不得注入响应头
    assert '\r' not in location and '\n' not in location
    assert 'Set-Cookie' not in response.headers
    assert location.endswith('/gpu-calculator?a=1%0d%0aSet-Cookie:%20x=1')


def test_legacy_template_is_no_longer_rendered(client):
    response = client.get('/admin/gpu-calculator')
    assert response.status_code == 302
    assert b'gpu_benchmark' not in response.data


def test_default_port_follow_redirect_proxies_to_local_8080(client, webapp_mod, monkeypatch):
    captured = []

    def fake_fetch(target_url, method='GET', timeout=5.0):
        captured.append((target_url, method))
        return (
            200,
            b'<!DOCTYPE html><html><body><div id="root">GPU Calculator</div><script src="/umi.js"></script></body></html>',
            {
                'Content-Type': 'text/html; charset=utf-8',
                'Cache-Control': 'no-cache',
                'Transfer-Encoding': 'chunked',
                'Connection': 'keep-alive',
                'Content-Encoding': 'gzip',
            },
        )

    monkeypatch.setattr(webapp_mod, '_fetch_internal_frontend_resource', fake_fetch)

    response = client.get(
        '/admin/gpu-calculator?from=legacy&streams=32',
        headers={
            'Host': 'evil.example.com',
            'X-Forwarded-Proto': 'https',
            'X-Forwarded-Host': 'edge.example.com',
        },
        environ_base={'REMOTE_ADDR': '10.10.1.25'},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert captured == [('http://127.0.0.1:8080/gpu-calculator?from=legacy&streams=32', 'GET')]
    assert b'GPU Calculator' in response.data
    assert b'evil.example.com' not in response.data
    assert b'edge.example.com' not in response.data
    assert response.headers['Content-Type'] == 'text/html; charset=utf-8'
    assert response.headers['Cache-Control'] == 'no-cache'
    assert 'Transfer-Encoding' not in response.headers
    assert 'Connection' not in response.headers
    assert 'Content-Encoding' not in response.headers


@pytest.fixture
def mock_frontend_server():
    recorded_requests = []

    class MockFrontendHandler(BaseHTTPRequestHandler):
        def _handle(self, send_body):
            recorded_requests.append({
                'method': self.command,
                'path': self.path,
                'host': self.headers.get('Host', ''),
                'x_forwarded_host': self.headers.get('X-Forwarded-Host'),
                'accept_encoding': self.headers.get('Accept-Encoding', ''),
            })
            path_only = self.path.split('?', 1)[0]

            if path_only == '/redirect-evil.async.js':
                self.send_response(302)
                self.send_header('Location', 'https://evil.example.com/pwn.js')
                self.end_headers()
                return

            routes = {
                '/gpu-calculator': (
                    'text/html; charset=utf-8',
                    'no-cache',
                    b'<!DOCTYPE html><html><head><link rel="stylesheet" href="/umi.css"></head>'
                    b'<body><div id="root">GPU Calculator Frontend</div><script src="/umi.js"></script></body></html>',
                ),
                '/umi.js': (
                    'application/javascript; charset=utf-8',
                    'public, max-age=3600',
                    b'console.log("umi bundle");',
                ),
                '/umi.css': (
                    'text/css; charset=utf-8',
                    'public, max-age=3600',
                    b'body{color:#14202b;}',
                ),
                '/preload_helper.js': (
                    'application/javascript; charset=utf-8',
                    'public, max-age=3600',
                    b'window.__preload = true;',
                ),
                '/favicon.ico': (
                    'image/x-icon',
                    'public, max-age=3600',
                    b'\x00\x00\x01\x00',
                ),
                '/p__gpu-calculator__index.async.js': (
                    'application/javascript; charset=utf-8',
                    'public, max-age=3600',
                    b'export const page = "gpu-calculator";',
                ),
                '/p__gpu-calculator__index.chunk.css': (
                    'text/css; charset=utf-8',
                    'public, max-age=3600',
                    b'.gpu-calculator{display:block;}',
                ),
            }

            if path_only in routes:
                content_type, cache_control, payload = routes[path_only]
            else:
                # 模拟 Nginx try_files $uri /index.html 的 SPA fallback
                content_type = 'text/html; charset=utf-8'
                cache_control = 'no-cache'
                payload = b'<!DOCTYPE html><html><body>SPA Fallback</body></html>'

            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.send_header('Cache-Control', cache_control)
            self.send_header('Content-Length', str(len(payload)))
            self.send_header('X-Internal-Debug', 'should-be-stripped')
            self.end_headers()
            if send_body:
                self.wfile.write(payload)

        def do_GET(self):
            self._handle(send_body=True)

        def do_HEAD(self):
            self._handle(send_body=False)

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(('127.0.0.1', 0), MockFrontendHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield port, recorded_requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize('port_env_name', ['FRONTEND_PORT', 'HTTP_PORT'])
def test_custom_port_real_http_end_to_end_proxy(
    client,
    monkeypatch,
    mock_frontend_server,
    port_env_name,
):
    port, recorded_requests = mock_frontend_server
    monkeypatch.setenv(port_env_name, str(port))

    page_response = client.get(
        '/admin/gpu-calculator?from=legacy&streams=32',
        headers={
            'Host': 'evil.example.com',
            'X-Forwarded-Proto': 'https',
            'X-Forwarded-Host': 'edge.example.com',
        },
        environ_base={'REMOTE_ADDR': '10.10.1.25'},
        follow_redirects=True,
    )
    assert page_response.status_code == 200
    assert b'GPU Calculator Frontend' in page_response.data
    assert b'evil.example.com' not in page_response.data
    assert b'edge.example.com' not in page_response.data
    assert page_response.headers['Content-Type'] == 'text/html; charset=utf-8'
    assert 'X-Internal-Debug' not in page_response.headers

    assert len(recorded_requests) == 1
    assert recorded_requests[0]['path'] == '/gpu-calculator?from=legacy&streams=32'
    assert recorded_requests[0]['host'] == f'127.0.0.1:{port}'
    assert recorded_requests[0]['x_forwarded_host'] is None
    assert recorded_requests[0]['accept_encoding'] == 'identity'

    umi_js = client.get('/umi.js', environ_base={'REMOTE_ADDR': '10.10.1.25'})
    assert umi_js.status_code == 200
    assert b'umi bundle' in umi_js.data
    assert 'javascript' in umi_js.headers['Content-Type']
    assert umi_js.headers['Cache-Control'] == 'public, max-age=3600'

    async_js = client.get(
        '/p__gpu-calculator__index.async.js',
        environ_base={'REMOTE_ADDR': '10.10.1.25'},
    )
    assert async_js.status_code == 200
    assert b'gpu-calculator' in async_js.data
    assert 'javascript' in async_js.headers['Content-Type']

    chunk_css = client.get(
        '/p__gpu-calculator__index.chunk.css',
        environ_base={'REMOTE_ADDR': '10.10.1.25'},
    )
    assert chunk_css.status_code == 200
    assert b'.gpu-calculator' in chunk_css.data
    assert 'text/css' in chunk_css.headers['Content-Type']

    head_resp = client.head('/gpu-calculator', environ_base={'REMOTE_ADDR': '10.10.1.25'})
    assert head_resp.status_code == 200
    assert head_resp.data == b''

    # SPA fallback 对不存在的 JS/CSS 返回 text/html 时，后端应返回 404 而非 HTML
    missing_js = client.get('/nonexistent.async.js', environ_base={'REMOTE_ADDR': '10.10.1.25'})
    assert missing_js.status_code == 404

    # 非法文件名拒绝且不发往上游
    before_bad_count = len(recorded_requests)
    bad_asset = client.get('/bad..chunk.async.js', environ_base={'REMOTE_ADDR': '10.10.1.25'})
    assert bad_asset.status_code == 404
    assert len(recorded_requests) == before_bad_count

    # 上游返回跨域 302 重定向时不跟随并返回 502，且不泄露 Location
    redirect_asset = client.get('/redirect-evil.async.js', environ_base={'REMOTE_ADDR': '10.10.1.25'})
    assert redirect_asset.status_code == 502
    assert 'Location' not in redirect_asset.headers
    assert b'evil.example.com' not in redirect_asset.data


def test_compose_frontend_internal_url_follow_redirect(client, webapp_mod, monkeypatch):
    captured = []
    monkeypatch.setenv('FRONTEND_INTERNAL_URL', 'http://frontend:80')

    def fake_fetch(target_url, method='GET', timeout=5.0):
        captured.append((target_url, method))
        return (
            200,
            b'<!DOCTYPE html><html><body>Compose GPU Calculator</body></html>',
            {'Content-Type': 'text/html; charset=utf-8'},
        )

    monkeypatch.setattr(webapp_mod, '_fetch_internal_frontend_resource', fake_fetch)

    response = client.get(
        '/admin/gpu-calculator',
        headers={
            'Host': 'evil.example.com',
            'X-Forwarded-Host': 'edge.example.com',
        },
        environ_base={'REMOTE_ADDR': '10.10.1.25'},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert captured == [('http://frontend:80/gpu-calculator', 'GET')]
    assert b'Compose GPU Calculator' in response.data
    assert b'evil.example.com' not in response.data


def test_frontend_proxy_returns_502_when_upstream_unreachable(client, webapp_mod, monkeypatch):
    def fake_fetch(_target_url, method='GET', timeout=5.0):
        raise urllib.error.URLError('Connection refused')

    monkeypatch.setattr(webapp_mod, '_fetch_internal_frontend_resource', fake_fetch)

    response = client.get('/gpu-calculator', environ_base={'REMOTE_ADDR': '10.10.1.25'})
    assert response.status_code == 502
