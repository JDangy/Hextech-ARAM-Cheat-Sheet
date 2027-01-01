"""Real-socket & TLS protocol-level regression tests for ranked LCU/SGP HTTP openers (v0.1.118).

Exercises real `urllib.request.Request`, real loopback `ThreadingHTTPServer`, real raw sockets,
and real self-signed TLS (when available) — never relying solely on mocked `.open()`.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import datetime
import http.client
import http.server
import ipaddress
import json
import os
import shutil
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.insert(0, str(ROOT / 'src'))

import ranked_sgp as sgp
import ranked_stats as rs


def _plain_http_factory(host, port, timeout=2.0, context=None):
    return http.client.HTTPConnection(host, port, timeout=timeout)


def _plain_urllib_opener():
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPHandler(),
        rs._NoRedirect(),
    )


def _try_generate_self_signed_cert(directory: str) -> tuple[str, str] | None:
    """Generate a temporary 127.0.0.1 self-signed cert/key pair if `cryptography` is installed."""
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
    except Exception:
        return None
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, '127.0.0.1')])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1))
        .not_valid_after(datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.IPv4Address('127.0.0.1'))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = os.path.join(directory, 'cert.pem')
    key_path = os.path.join(directory, 'key.pem')
    with open(cert_path, 'wb') as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key_path, 'wb') as f:
        f.write(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL,
                serialization.NoEncryption(),
            )
        )
    return cert_path, key_path


class TestDefaultOpenerSafetyArchitecture(unittest.TestCase):
    def test_local_lcu_and_sgp_default_to_hardened_keepalive_with_urllib_fallback(self):
        self.assertIsInstance(rs._LOCAL_OPENER, rs._LocalHttpsKeepAliveOpener)
        self.assertIsInstance(rs._LOCAL_OPENER._fallback_opener, urllib.request.OpenerDirector)
        cli = rs.LocalRankedClient(jitter_range=(0.0, 0.0), sgp_enabled=False)
        try:
            self.assertIsInstance(cli._opener, rs._LocalHttpsKeepAliveOpener)
            self.assertIsInstance(cli._opener._fallback_opener, urllib.request.OpenerDirector)
        finally:
            cli.close()

        sgp_cli = sgp.SgpClient(min_interval=0.0)
        try:
            self.assertIsInstance(sgp_cli._lcu_opener, sgp._HttpsKeepAliveOpener)
            self.assertIsInstance(sgp_cli._lcu_opener._fallback_opener, urllib.request.OpenerDirector)
            self.assertIsInstance(sgp_cli._sgp_opener, sgp._HttpsKeepAliveOpener)
            self.assertIsInstance(sgp_cli._sgp_opener._fallback_opener, urllib.request.OpenerDirector)
        finally:
            sgp_cli.close()


class TestKeepAliveOpenerWireProtocol(unittest.TestCase):
    def setUp(self):
        self.captured: list[dict] = []
        self.lock = threading.Lock()
        self.mode_flags = {'drop_next': False, 'reject_keepalive_400': False}
        parent = self

        class _ProtocolHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def do_GET(self):
                with parent.lock:
                    parent.captured.append({
                        'path': self.path,
                        'headers': {k: v for k, v in self.headers.items()},
                        'raw_header_keys': list(self.headers.keys()),
                        'conn_id': id(self.connection),
                    })
                    drop = parent.mode_flags['drop_next']
                    if drop:
                        parent.mode_flags['drop_next'] = False
                    reject_ka = parent.mode_flags['reject_keepalive_400']

                if drop:
                    self.close_connection = True
                    return

                if reject_ka and str(self.headers.get('Connection') or '').lower() == 'keep-alive':
                    body = b'{"error":"keepalive_rejected"}'
                    self.send_response(400)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    self.wfile.write(body)
                    self.close_connection = True
                    return

                if self.path.startswith('/status/'):
                    code = int(self.path.split('/status/', 1)[1].split('?', 1)[0])
                    body = json.dumps({'status': code}).encode('utf-8')
                    self.send_response(code)
                    if 300 <= code < 400:
                        self.send_header('Location', 'https://evil.example.com/steal')
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if self.path.startswith('/close'):
                    body = json.dumps({'closed': True}).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    self.wfile.write(body)
                    self.close_connection = True
                    return

                if self.path.startswith('/chunked'):
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Transfer-Encoding', 'chunked')
                    self.end_headers()
                    chunk = json.dumps({'chunked': True, 'path': self.path}).encode('utf-8')
                    self.wfile.write(f'{len(chunk):x}\r\n'.encode('ascii') + chunk + b'\r\n0\r\n\r\n')
                    return

                body = json.dumps({
                    'ok': True,
                    'path': self.path,
                    'auth': self.headers.get('Authorization'),
                    'ua': self.headers.get('User-Agent'),
                    'accept': self.headers.get('Accept'),
                    'xCustom': self.headers.get('X-Custom-Token'),
                }).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _ProtocolHandler)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def _both_openers(self):
        return (
            rs._LocalHttpsKeepAliveOpener(
                rs._SSL_CTX,
                max_per_host=3,
                connection_factory=_plain_http_factory,
                fallback_opener=_plain_urllib_opener(),
            ),
            sgp._HttpsKeepAliveOpener(
                sgp._SGP_SSL_CTX,
                max_per_host=3,
                connection_factory=_plain_http_factory,
                fallback_opener=_plain_urllib_opener(),
            ),
        )

    def test_headers_unredirected_precedence_user_agent_and_query_string(self):
        for opener in self._both_openers():
            try:
                self.captured.clear()
                url = f'http://127.0.0.1:{self.port}/match-history-query/v1/products/lol/player/abc/SUMMARY?startIndex=0&count=25&tag=q_420'
                req = urllib.request.Request(
                    url,
                    headers={
                        'Authorization': 'Bearer from-headers',
                        'Accept': 'application/json',
                        'X-Custom-Token': 'abc-123',
                    },
                    method='GET',
                )
                with opener.open(req, timeout=2.0) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.getcode(), 200)
                    self.assertEqual(resp.geturl(), url)
                    self.assertIsNotNone(resp.info())
                    data = json.load(resp)
                self.assertEqual(data['path'], '/match-history-query/v1/products/lol/player/abc/SUMMARY?startIndex=0&count=25&tag=q_420')
                self.assertEqual(data['auth'], 'Bearer from-headers')
                self.assertEqual(data['accept'], 'application/json')
                self.assertEqual(data['xCustom'], 'abc-123')
                self.assertTrue(str(data['ua']).startswith('Python-urllib/'))
                # Title-cased wire headers match urllib.request.AbstractHTTPHandler.do_open
                self.assertIn('User-Agent', self.captured[-1]['raw_header_keys'])
                self.assertIn('X-Custom-Token', self.captured[-1]['raw_header_keys'])

                # unredirected_hdrs must override headers on Authorization (matching urllib.request)
                req2 = urllib.request.Request(
                    url,
                    headers={'Authorization': 'Basic old-header'},
                    method='GET',
                )
                req2.add_unredirected_header('Authorization', 'Basic from-unredirected')
                with opener.open(req2, timeout=2.0) as resp2:
                    data2 = json.load(resp2)
                self.assertEqual(data2['auth'], 'Basic from-unredirected')
            finally:
                opener.close()

    def test_status_codes_302_401_403_404_429_500_raise_http_error(self):
        for opener in self._both_openers():
            try:
                for code in (301, 302, 401, 403, 404, 429, 500):
                    req = urllib.request.Request(
                        f'http://127.0.0.1:{self.port}/status/{code}',
                        headers={'Authorization': 'Basic dGVzdA=='},
                        method='GET',
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        opener.open(req, timeout=2.0)
                    try:
                        self.assertEqual(ctx.exception.code, code)
                        err_body = json.loads(ctx.exception.read().decode('utf-8'))
                        self.assertEqual(err_body['status'], code)
                    finally:
                        ctx.exception.close()
            finally:
                opener.close()

    def test_connection_close_partial_body_read_chunked_and_multithreaded_reuse(self):
        for opener in self._both_openers():
            try:
                # 1. Partial/unread response body never breaks subsequent reused socket (ResponseNotReady)
                req_ok = urllib.request.Request(f'http://127.0.0.1:{self.port}/ok', headers={'Authorization': 'Basic x'})
                with opener.open(req_ok, timeout=2.0) as r1:
                    self.assertEqual(r1.status, 200)
                    _ = r1.read(4)  # Deliberately leave rest of _BufferedHttpResponse unread
                with opener.open(req_ok, timeout=2.0) as r2:
                    self.assertTrue(json.load(r2)['ok'])
                self.assertGreaterEqual(opener.connections_reused, 1)

                # 2. Chunked transfer encoding
                with opener.open(urllib.request.Request(f'http://127.0.0.1:{self.port}/chunked?q=1'), timeout=2.0) as rc:
                    self.assertTrue(json.load(rc)['chunked'])

                # 3. Server Connection: close closes socket instead of returning it to pool
                created_before = opener.connections_created
                with opener.open(urllib.request.Request(f'http://127.0.0.1:{self.port}/close'), timeout=2.0) as rclose:
                    self.assertTrue(json.load(rclose)['closed'])
                with opener.open(req_ok, timeout=2.0) as rafter:
                    self.assertTrue(json.load(rafter)['ok'])
                self.assertGreater(opener.connections_created, created_before)

                # 4. Concurrent multi-threaded reuse under load
                def _worker(i: int) -> bool:
                    req = urllib.request.Request(
                        f'http://127.0.0.1:{self.port}/worker?i={i}',
                        headers={'Authorization': f'Bearer tok-{i}'},
                    )
                    with opener.open(req, timeout=2.0) as r:
                        d = json.load(r)
                        return d['ok'] is True and d['auth'] == f'Bearer tok-{i}'

                with ThreadPoolExecutor(max_workers=4) as pool:
                    results = list(pool.map(_worker, range(16)))
                self.assertTrue(all(results))
            finally:
                opener.close()

    def test_keepalive_400_rejection_falls_back_transparently_to_urllib(self):
        self.mode_flags['reject_keepalive_400'] = True
        for opener in self._both_openers():
            try:
                req = urllib.request.Request(
                    f'http://127.0.0.1:{self.port}/ok?fb=1',
                    headers={'Authorization': 'Bearer tok'},
                    method='GET',
                )
                with opener.open(req, timeout=2.0) as resp:
                    self.assertEqual(resp.status, 200)
                    data = json.load(resp)
                self.assertTrue(data['ok'])
                self.assertEqual(data['auth'], 'Bearer tok')
                self.assertEqual(opener.fallback_recoveries, 1)
            finally:
                opener.close()

    def test_fresh_protocol_error_falls_back_while_401_403_404_429_500_never_duplicate(self):
        class _BrokenProtocolConn:
            sock = None

            def request(self, *args, **kwargs):
                raise http.client.BadStatusLine('malformed-keepalive')

            def close(self):
                pass

        for cls, ctx in (
            (rs._LocalHttpsKeepAliveOpener, rs._SSL_CTX),
            (sgp._HttpsKeepAliveOpener, sgp._LCU_SSL_CTX),
        ):
            opener_broken = cls(
                ctx,
                max_per_host=2,
                connection_factory=lambda *a, **kw: _BrokenProtocolConn(),
                fallback_opener=_plain_urllib_opener(),
            )
            try:
                req = urllib.request.Request(
                    f'http://127.0.0.1:{self.port}/ok?proto=1',
                    headers={'Authorization': 'Basic dGVzdA=='},
                )
                with opener_broken.open(req, timeout=2.0) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertTrue(json.load(resp)['ok'])
                self.assertEqual(opener_broken.fallback_recoveries, 1)
            finally:
                opener_broken.close()

            # Verify 401/403/404/429/500 hit the server strictly ONCE (0 fallback duplicates!)
            opener_normal = cls(
                ctx,
                max_per_host=2,
                connection_factory=_plain_http_factory,
                fallback_opener=_plain_urllib_opener(),
            )
            try:
                for code in (401, 403, 404, 429, 500):
                    self.captured.clear()
                    req = urllib.request.Request(f'http://127.0.0.1:{self.port}/status/{code}')
                    with self.assertRaises(urllib.error.HTTPError) as err_ctx:
                        opener_normal.open(req, timeout=2.0)
                    try:
                        self.assertEqual(err_ctx.exception.code, code)
                    finally:
                        err_ctx.exception.close()
                    self.assertEqual(len(self.captured), 1, msg=f'HTTP {code} must never duplicate request')
                self.assertEqual(opener_normal.fallback_recoveries, 0)
            finally:
                opener_normal.close()

    def test_idle_server_close_detected_before_checkout_and_mid_request_drop_retried(self):
        # Raw socket server that closes immediately after response without sending Connection: close
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.bind(('127.0.0.1', 0))
        srv_sock.listen(8)
        raw_port = srv_sock.getsockname()[1]
        stop = threading.Event()
        served = [0]

        def _serve():
            srv_sock.settimeout(0.2)
            while not stop.is_set():
                try:
                    c, _ = srv_sock.accept()
                except TimeoutError:
                    continue
                try:
                    c.recv(4096)
                    served[0] += 1
                    body = json.dumps({'seq': served[0]}).encode('utf-8')
                    c.sendall(
                        b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: '
                        + str(len(body)).encode('ascii')
                        + b'\r\n\r\n'
                        + body
                    )
                finally:
                    c.close()

        t = threading.Thread(target=_serve, daemon=True)
        t.start()
        try:
            opener = sgp._HttpsKeepAliveOpener(
                sgp._LCU_SSL_CTX,
                max_per_host=2,
                connection_factory=_plain_http_factory,
                fallback_opener=_plain_urllib_opener(),
            )
            try:
                url = f'http://127.0.0.1:{raw_port}/ping'
                with opener.open(urllib.request.Request(url), timeout=2.0) as r1:
                    self.assertEqual(json.load(r1)['seq'], 1)
                time.sleep(0.05)  # Give FIN time to arrive while socket sits in pool
                with opener.open(urllib.request.Request(url), timeout=2.0) as r2:
                    self.assertEqual(json.load(r2)['seq'], 2)
                self.assertEqual(served[0], 2)
            finally:
                opener.close()
        finally:
            stop.set()
            t.join(2.0)
            srv_sock.close()


class TestEndToEndRealTlsAndRankedMatchProtocol(unittest.TestCase):
    def test_real_socket_local_client_and_sgp_client_end_to_end_10_players(self):
        """Runs in every runtime (including minimal bundled Python 3.14 without cryptography)."""
        puuids = [f'{i:08x}-aaaa-bbbb-cccc-ddddeeee0000' for i in range(1, 11)]
        seen_paths: list[str] = []
        seen_uas: list[str] = []
        lock = threading.Lock()

        class _RealLcuAndSgpHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def do_GET(self):
                with lock:
                    seen_paths.append(self.path)
                    seen_uas.append(str(self.headers.get('User-Agent') or ''))
                auth = self.headers.get('Authorization', '')
                if self.path.startswith('/match-history-query/'):
                    if auth != 'Bearer sgp-secret-tok':
                        body = b'{"error":"bad_bearer"}'
                        self.send_response(401)
                        self.send_header('Content-Length', str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    pid = self.path.split('/player/', 1)[1].split('/SUMMARY', 1)[0]
                    payload = {
                        'games': [{
                            'metadata': {'match_id': 'HN1_1001', 'participants': [pid]},
                            'json': {
                                'gameId': 1001, 'queueId': 420, 'gameDuration': 1800,
                                'gameCreation': 1760000000000,
                                'participants': [{
                                    'puuid': pid, 'teamId': 100, 'championId': 266,
                                    'teamPosition': 'TOP', 'win': True,
                                    'kills': 6, 'deaths': 2, 'assists': 7,
                                    'gameEndedInEarlySurrender': False,
                                }],
                            },
                        }]
                    }
                    code = 200
                else:
                    if auth != 'Basic cmlvdDpsY3UtdG9r':
                        body = b'{"error":"bad_basic"}'
                        self.send_response(401)
                        self.send_header('Content-Length', str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if self.path == '/lol-gameflow/v1/session':
                        lanes = ('TOP', 'JUNGLE', 'MIDDLE', 'BOTTOM', 'UTILITY')
                        payload = {
                            'gameData': {
                                'queue': {'id': 420},
                                'teamOne': [{'puuid': puuids[i], 'championId': 10 + i, 'selectedPosition': lanes[i]} for i in range(5)],
                                'teamTwo': [{'puuid': puuids[5 + i], 'championId': 20 + i, 'selectedPosition': lanes[i]} for i in range(5)],
                            }
                        }
                        code = 200
                    elif self.path == '/lol-chat/v1/me':
                        payload, code = {'platformId': 'HN1'}, 200
                    elif self.path == '/entitlements/v1/token':
                        payload, code = {'accessToken': 'sgp-secret-tok'}, 200
                    elif self.path.startswith('/lol-ranked/v1/ranked-stats/'):
                        pid = self.path.rsplit('/', 1)[-1]
                        if pid == puuids[9]:
                            payload, code = {'error': 'private'}, 403
                        else:
                            payload = {
                                'queueMap': {
                                    'RANKED_SOLO_5x5': {
                                        'tier': 'DIAMOND', 'division': 'IV',
                                        'leaguePoints': 44, 'wins': 40, 'losses': 30,
                                    }
                                }
                            }
                            code = 200
                    elif self.path.startswith('/lol-match-history/v1/products/lol/'):
                        payload, code = {'games': {'games': []}}, 200
                    else:
                        payload, code = {}, 404

                raw = json.dumps(payload).encode('utf-8')
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _RealLcuAndSgpHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            lcu_opener = rs._LocalHttpsKeepAliveOpener(
                rs._SSL_CTX,
                max_per_host=3,
                connection_factory=_plain_http_factory,
                fallback_opener=_plain_urllib_opener(),
            )
            sgp_opener = sgp._HttpsKeepAliveOpener(
                sgp._SGP_SSL_CTX,
                max_per_host=2,
                connection_factory=_plain_http_factory,
                fallback_opener=_plain_urllib_opener(),
            )

            # Route SGP_ENDPOINTS['HN1'] over real loopback server via connection_factory
            orig_validate = sgp.validate_sgp_remote_url
            orig_host = sgp.SGP_ENDPOINTS['HN1']
            sgp.SGP_ENDPOINTS['HN1'] = f'http://127.0.0.1:{port}'
            sgp.validate_sgp_remote_url = lambda url, method='GET': url
            try:
                sgp_cli = sgp.SgpClient(
                    port_token_fn=lambda: (str(port), 'lcu-tok'),
                    lcu_opener=lcu_opener,
                    sgp_opener=sgp_opener,
                    min_interval=0.0,
                )
                cli = rs.LocalRankedClient(
                    port_token_fn=lambda: (str(port), 'lcu-tok'),
                    opener=lcu_opener,
                    jitter_range=(0.0, 0.0),
                    sgp_client=sgp_cli,
                    sgp_enabled=True,
                )
                try:
                    snap = cli.query_match(live_playerlist=[])
                    rows = snap['teamOne'] + snap['teamTwo']
                    self.assertEqual(len(rows), 10)
                    ok_rows = [r for r in rows if r.get('status') == 'ok']
                    hidden_rows = [r for r in rows if r.get('status') == 'hidden']
                    self.assertEqual(len(ok_rows), 9)
                    self.assertEqual(len(hidden_rows), 1)
                    self.assertEqual(hidden_rows[0]['puuid'], puuids[9])
                    self.assertTrue(all(r.get('dataSource') == 'sgp' for r in ok_rows))
                    self.assertTrue(all(ua.startswith('Python-urllib/') for ua in seen_uas))
                    self.assertGreater(sgp_opener.connections_reused, 0)
                finally:
                    cli.close()
                    lcu_opener.close()
                    sgp_opener.close()
            finally:
                sgp.SGP_ENDPOINTS['HN1'] = orig_host
                sgp.validate_sgp_remote_url = orig_validate
        finally:
            srv.shutdown()
            srv.server_close()

    def test_real_self_signed_tls_local_ranked_client_10_players_never_all_hidden(self):
        tmp = tempfile.mkdtemp(prefix='hx-tls-test-')
        try:
            pair = _try_generate_self_signed_cert(tmp)
            if pair is None:
                self.skipTest('cryptography not installed in this runtime')
            cert_path, key_path = pair
            puuids = [f'{i:08x}-1111-2222-3333-444455556666' for i in range(1, 11)]
            seen_uas: set[str] = set()
            seen_conns: set[str] = set()
            hdr_lock = threading.Lock()

            class _MockLcuTlsHandler(http.server.BaseHTTPRequestHandler):
                protocol_version = 'HTTP/1.1'

                def log_message(self, *args):
                    pass

                def do_GET(self):
                    with hdr_lock:
                        seen_uas.add(str(self.headers.get('User-Agent') or ''))
                        seen_conns.add(str(self.headers.get('Connection') or '').lower())
                    if self.headers.get('Authorization') != 'Basic cmlvdDpsb2NhbC10b2stOTk=':
                        body = b'{"error":"unauthorized"}'
                        self.send_response(401)
                        self.send_header('Content-Length', str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return

                    if self.path == '/lol-gameflow/v1/session':
                        lanes = ('TOP', 'JUNGLE', 'MIDDLE', 'BOTTOM', 'UTILITY')
                        payload = {
                            'gameData': {
                                'queue': {'id': 420},
                                'teamOne': [{'puuid': puuids[i], 'championId': 10 + i, 'selectedPosition': lanes[i]} for i in range(5)],
                                'teamTwo': [{'puuid': puuids[5 + i], 'championId': 20 + i, 'selectedPosition': lanes[i]} for i in range(5)],
                            }
                        }
                        code = 200
                    elif self.path.startswith('/lol-ranked/v1/ranked-stats/'):
                        pid = self.path.rsplit('/', 1)[-1]
                        if pid == puuids[9]:
                            # One genuinely hidden player (403)
                            payload, code = {'error': 'private'}, 403
                        else:
                            payload = {
                                'queueMap': {
                                    'RANKED_SOLO_5x5': {
                                        'tier': 'EMERALD', 'division': 'II',
                                        'leaguePoints': 62, 'wins': 32, 'losses': 24,
                                    }
                                }
                            }
                            code = 200
                    elif self.path.startswith('/lol-match-history/v1/products/lol/'):
                        # Even if match-history returns 500 for player 8, ranked tier must STILL show status='ok'!
                        if puuids[8] in self.path:
                            payload, code = {'error': 'upstream'}, 500
                        else:
                            payload, code = {'games': {'games': []}}, 200
                    else:
                        payload, code = {}, 404

                    raw = json.dumps(payload).encode('utf-8')
                    self.send_response(code)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

            srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _MockLcuTlsHandler)
            sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            sctx.load_cert_chain(cert_path, key_path)
            srv.socket = sctx.wrap_socket(srv.socket, server_side=True)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                logs: list[str] = []
                # Production default opener (hardened _LocalHttpsKeepAliveOpener with urllib fallback) over real self-signed TLS!
                reused_before = rs._LOCAL_OPENER.connections_reused
                cli = rs.LocalRankedClient(
                    port_token_fn=lambda: (str(port), 'local-tok-99'),
                    jitter_range=(0.0, 0.0),
                    sgp_enabled=False,
                    log_fn=logs.append,
                )
                try:
                    snap = cli.query_match(live_playerlist=[])
                    rows = snap['teamOne'] + snap['teamTwo']
                    self.assertEqual(len(rows), 10)
                    ok_rows = [r for r in rows if r.get('status') == 'ok']
                    hidden_rows = [r for r in rows if r.get('status') == 'hidden']
                    # 9 healthy players (including player 8 whose match-history 500'd!) + 1 genuine 403 hidden
                    self.assertEqual(len(ok_rows), 9)
                    self.assertEqual(len(hidden_rows), 1)
                    self.assertEqual(hidden_rows[0]['puuid'], puuids[9])
                    self.assertTrue(any(ua.startswith('Python-urllib/') for ua in seen_uas))
                    self.assertIn('keep-alive', seen_conns)
                    self.assertGreater(rs._LOCAL_OPENER.connections_reused, reused_before)
                    self.assertTrue(any('ranked200=9/10' in line for line in logs))
                finally:
                    cli.close()

                # Also verify stdlib urllib fallback opener over the SAME real self-signed TLS server!
                urllib_opener = rs._build_local_urllib_opener()
                cli_fb = rs.LocalRankedClient(
                    port_token_fn=lambda: (str(port), 'local-tok-99'),
                    opener=urllib_opener,
                    jitter_range=(0.0, 0.0),
                    sgp_enabled=False,
                )
                try:
                    snap_fb = cli_fb.query_match(live_playerlist=[])
                    rows_fb = snap_fb['teamOne'] + snap_fb['teamTwo']
                    self.assertEqual(sum(1 for r in rows_fb if r.get('status') == 'ok'), 9)
                finally:
                    cli_fb.close()
            finally:
                srv.shutdown()
                srv.server_close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
