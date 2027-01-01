"""Strictly read-only CN SGP (Service Gateway Proxy) pure-ranked match-history channel.

Design & safety redlines:
  1. HTTP GET only to built-in CN SGP `SUMMARY` endpoint (`.../player/{puuid}/SUMMARY`) and,
     exclusively for single-target enemy jungler scouting via `JunglerScoutService`, read-only
     `DETAILS` timeline (`.../products/lol/{match_id}/DETAILS`).
     Strictly forbids `replay`, `leagues-ledge`, or any write/mutation endpoint.
  2. Read-only local LCU discovery for region (`platformId`) and entitlements token (`accessToken`).
     Tokens and PUUIDs are kept strictly in memory (short ~120s TTL), NEVER written to disk,
     and NEVER emitted into logs or error messages.
  3. Direct connection (`ProxyHandler({})`) bypassing system proxy/Clash, with standard public CA
     TLS verification (`ssl.create_default_context()`, `tlsInsecure=False`), no redirects.
  4. Ultra-restrained rate limiting: max_workers=2, >=120ms spacing between requests, 6.0s SUMMARY
     timeout / 6.5s DETAILS timeout, 401 single retry after token refresh, and 429 exponential
     backoff with seamless LCU fallback.
"""
from __future__ import annotations

import base64
from collections import OrderedDict
import http.client
import inspect
import io
import json
import math
import random
import re
import select
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from ranked_counter import RANKED_FLEX_QUEUE, RANKED_QUEUES, RANKED_SOLO_QUEUE
from ranked_counter_data import normalize_lane

# Built-in CN region SGP endpoints (standard HTTPS public CA verified).
SGP_ENDPOINTS: dict[str, str] = {
    'HN1': 'https://hn1-k8s-sgp.lol.qq.com:21019',
    'HN10': 'https://hn10-k8s-sgp.lol.qq.com:21019',
    'NJ100': 'https://nj100-sgp.lol.qq.com:21019',
    'GZ100': 'https://gz100-sgp.lol.qq.com:21019',
    'CQ100': 'https://cq100-sgp.lol.qq.com:21019',
    'TJ100': 'https://tj100-sgp.lol.qq.com:21019',
    'TJ101': 'https://tj101-sgp.lol.qq.com:21019',
    'BGP2': 'https://bgp2-k8s-sgp.lol.qq.com:21019',
    'PBE': 'https://pbe-sgp.lol.qq.com:21019',
    'PREPBE': 'https://prepbe-sgp.lol.qq.com:21019',
}

_ALLOWED_SGP_NETLOCS: frozenset[str] = frozenset(
    urllib.parse.urlsplit(url).netloc.lower() for url in SGP_ENDPOINTS.values()
)
_ALLOWED_SGP_SUMMARY_RE = re.compile(
    r'^/match-history-query/v1/products/lol/player/[0-9A-Za-z._~%-]+/SUMMARY$'
)
_ALLOWED_SGP_DETAILS_RE = re.compile(
    r'^/match-history-query/v1/products/lol/[0-9A-Za-z_-]{3,64}/DETAILS$'
)
_VALID_MATCH_ID_RE = re.compile(r'^[0-9A-Za-z_-]{3,64}$')
_LOCAL_HOSTS = frozenset(('127.0.0.1', 'localhost'))
_ALLOWED_LCU_SGP_PATHS = frozenset((
    '/lol-chat/v1/me',
    '/lol-rso-auth/v1/authorization',
    '/lol-login/v1/session',
    '/entitlements/v1/token',
))

DEFAULT_SGP_MAX_WORKERS = 2
DEFAULT_SGP_MIN_INTERVAL = 0.12     # 120ms spacing between consecutive SGP requests
DEFAULT_SGP_TIMEOUT = 6.0
DEFAULT_SGP_DETAILS_TIMEOUT = 6.5
DEFAULT_SGP_TOKEN_TTL = 120.0
DEFAULT_SGP_SUMMARY_CACHE_TTL = 120.0
DEFAULT_SGP_SUMMARY_CACHE_MAX = 32
DEFAULT_SGP_LCU_TIMEOUT = 1.5
DEFAULT_SGP_BACKOFF_BASE = 2.0
DEFAULT_SGP_BACKOFF_MAX = 60.0
DEFAULT_SGP_COUNT = 25

REMAKE_MIN_DURATION_SEC = 240
PREMADE_REMAKE_MIN_DURATION_SEC = 300
_NON_STANDARD_TEAM_QUEUES = frozenset((1090, 1100, 1130, 1160, 1700, 1710))


_DEFAULT_USER_AGENT = f'Python-urllib/{sys.version_info.major}.{sys.version_info.minor}'

_SGP_SSL_CTX = ssl.create_default_context()
_LCU_SSL_CTX = ssl.create_default_context()
_LCU_SSL_CTX.check_hostname = False
_LCU_SSL_CTX.verify_mode = ssl.CERT_NONE

_KEEPALIVE_RETRY_ERRORS = (
    http.client.HTTPException,
    ConnectionError,
    ssl.SSLError,
    OSError,
)

_KEEPALIVE_FALLBACK_ERRORS = (
    http.client.HTTPException,
    ConnectionError,
    ssl.SSLError,
)


def _extract_urllib_headers(req: Any) -> tuple[str, str, dict[str, str]]:
    """Extract `(url, method, title_cased_headers)` matching `urllib.request.AbstractHTTPHandler.do_open`."""
    if isinstance(req, str):
        return req, 'GET', {}
    url = req.full_url
    method = req.get_method()
    merged: dict[str, str] = {}
    seen_lower: set[str] = set()
    # Match urllib precedence: unredirected_hdrs override headers on case-insensitive collision.
    for src in (getattr(req, 'unredirected_hdrs', None), getattr(req, 'headers', None)):
        if isinstance(src, dict):
            for k, v in src.items():
                lk = str(k).lower()
                if lk not in seen_lower:
                    seen_lower.add(lk)
                    merged[str(k).title()] = v
    if not merged and hasattr(req, 'header_items'):
        for k, v in req.header_items():
            lk = str(k).lower()
            if lk not in seen_lower:
                seen_lower.add(lk)
                merged[str(k).title()] = v
    return url, method, merged


class _BufferedHttpResponse:
    """In-memory buffered HTTP response compatible with `urllib.request` context-manager callers."""

    def __init__(self, status: int, body: bytes, headers: Any, url: str, reason: str = ''):
        self.status = int(status)
        self.code = int(status)
        self.reason = str(reason or '')
        self.msg = self.reason
        self.headers = headers
        self.url = url
        self._buf = io.BytesIO(body)

    def getcode(self) -> int:
        return self.status

    def geturl(self) -> str:
        return self.url

    def info(self) -> Any:
        return self.headers

    def read(self, amt: int = -1) -> bytes:
        return self._buf.read(amt)

    def close(self) -> None:
        self._buf.close()

    def __enter__(self) -> _BufferedHttpResponse:
        return self

    def __exit__(self, *args: Any) -> bool:
        self.close()
        return False


class _HttpsKeepAliveOpener:
    """Thread-safe direct HTTPS Keep-Alive connection pool (zero proxy, zero redirects, TLS verified).

    Drop-in `.open(req, timeout=...)` replacement for `urllib.request.OpenerDirector`:
      - Reuses up to `max_per_host` persistent `http.client.HTTPSConnection` sockets per `(host, port)`.
      - Completely bypasses OS/env HTTP proxies (connects directly to `(host, port)`).
      - Never follows HTTP 3xx redirects (raises `urllib.error.HTTPError` for status >= 300).
      - Wire-aligned with `urllib.request`: preserves default `User-Agent`, `.title()` header casing,
        and `unredirected_hdrs` precedence.
      - Fully reads response body before returning healthy sockets to pool, probes idle sockets before
        checkout, retries once on stale pooled socket errors, and optionally falls back transparently to
        stdlib `urllib.request` (`Connection: close`) on fresh keep-alive protocol/400 failures.
    """

    def __init__(
        self,
        ssl_context: ssl.SSLContext,
        *,
        max_per_host: int = 3,
        idle_timeout: float = 45.0,
        connection_factory: Callable[..., http.client.HTTPConnection] | None = None,
        fallback_opener: Any | None = None,
    ):
        self._ssl_context = ssl_context
        self._max_per_host = max(1, int(max_per_host))
        self._idle_timeout = max(1.0, float(idle_timeout))
        self._connection_factory = connection_factory
        self._fallback_opener = fallback_opener
        self._pool_lock = threading.Lock()
        self._pools: dict[tuple[str, int], list[tuple[http.client.HTTPConnection, float]]] = {}
        self.connections_created: int = 0
        self.connections_reused: int = 0
        self.reconnect_retries: int = 0
        self.fallback_recoveries: int = 0

    @staticmethod
    def _is_conn_alive(conn: http.client.HTTPConnection) -> bool:
        sock = getattr(conn, 'sock', None)
        if sock is None:
            return False
        state = getattr(conn, '_HTTPConnection__state', None)
        if state is not None and state != http.client._CS_IDLE:
            return False
        prev_resp = getattr(conn, '_HTTPConnection__response', None)
        if prev_resp is not None and not prev_resp.isclosed():
            return False
        try:
            if hasattr(sock, 'pending') and sock.pending() > 0:
                return False
            if hasattr(sock, 'fileno'):
                fd = sock.fileno()
                if isinstance(fd, int):
                    if fd < 0:
                        return False
                    readable, _, errored = select.select([fd], [], [fd], 0.0)
                    if readable or errored:
                        return False
        except (OSError, ValueError):
            return False
        return True

    def _checkout(self, host: str, port: int, timeout: float) -> tuple[http.client.HTTPConnection, bool, int]:
        key = (host, port)
        now = time.monotonic()
        stale: list[http.client.HTTPConnection] = []
        chosen: http.client.HTTPConnection | None = None
        with self._pool_lock:
            gen = getattr(self, '_pool_gen', 0)
            bucket = self._pools.get(key)
            while bucket:
                conn, last_used = bucket.pop()
                if (now - last_used) <= self._idle_timeout and self._is_conn_alive(conn):
                    chosen = conn
                    self.connections_reused += 1
                    break
                stale.append(conn)
            if chosen is None:
                self.connections_created += 1
        for old in stale:
            try:
                old.close()
            except Exception:
                pass
        if chosen is not None:
            chosen.timeout = timeout
            if chosen.sock is not None:
                try:
                    chosen.sock.settimeout(timeout)
                except OSError:
                    pass
            return chosen, True, gen
        if self._connection_factory is not None:
            return self._connection_factory(host, port, timeout=timeout, context=self._ssl_context), False, gen
        return http.client.HTTPSConnection(host, port, timeout=timeout, context=self._ssl_context), False, gen

    def _checkin(self, host: str, port: int, conn: http.client.HTTPConnection, checkout_gen: int | None = None) -> None:
        key = (host, port)
        now = time.monotonic()
        evicted: http.client.HTTPConnection | None = None
        reject = False
        with self._pool_lock:
            cur_gen = getattr(self, '_pool_gen', 0)
            if getattr(self, '_closed', False) or (checkout_gen is not None and checkout_gen != cur_gen):
                reject = True
            else:
                bucket = self._pools.setdefault(key, [])
                if len(bucket) >= self._max_per_host:
                    evicted = bucket.pop(0)[0]
                bucket.append((conn, now))
        if reject:
            try:
                conn.close()
            except Exception:
                pass
            return
        if evicted is not None:
            try:
                evicted.close()
            except Exception:
                pass

    def evict_other_ports(self, keep_port: int | None = None) -> int:
        """Close and remove cached loopback buckets for stale ports after LCU credential rotation."""
        stale: list[http.client.HTTPConnection] = []
        with self._pool_lock:
            self._pool_gen = getattr(self, '_pool_gen', 0) + 1
            for key in list(self._pools.keys()):
                if keep_port is None or key[1] != keep_port:
                    bucket = self._pools.pop(key, [])
                    stale.extend(c for c, _ in bucket)
        for conn in stale:
            try:
                conn.close()
            except Exception:
                pass
        return len(stale)

    def close(self) -> None:
        with self._pool_lock:
            self._closed = True
            self._pool_gen = getattr(self, '_pool_gen', 0) + 1
            all_conns = [c for bucket in self._pools.values() for c, _ in bucket]
            self._pools.clear()
        for conn in all_conns:
            try:
                conn.close()
            except Exception:
                pass

    def open(self, req: Any, timeout: float = 6.0) -> Any:
        url, method, headers = _extract_urllib_headers(req)

        parts = urllib.parse.urlsplit(url)
        scheme = parts.scheme.lower()
        if scheme != 'https' and self._connection_factory is None:
            raise ValueError(f'Refusing non-https url in keep-alive pool: {scheme}')
        host = parts.hostname or ''
        if not host:
            raise ValueError('Missing host in request URL')
        port = parts.port or (443 if scheme == 'https' else 80)
        target = parts.path or '/'
        if parts.query:
            target = f'{target}?{parts.query}'

        req_headers = dict(headers)
        lower_keys = {k.lower() for k in req_headers}
        if 'user-agent' not in lower_keys:
            req_headers['User-Agent'] = _DEFAULT_USER_AGENT
        if 'connection' not in lower_keys:
            req_headers['Connection'] = 'keep-alive'

        total_timeout = max(0.1, float(timeout))
        deadline = time.monotonic() + total_timeout

        for attempt in range(2):
            rem = deadline - time.monotonic()
            if attempt > 0 and rem <= 0.05:
                raise TimeoutError('Shared retry deadline exceeded')
            eff_timeout = max(0.05, rem)
            conn, reused, checkout_gen = self._checkout(host, port, eff_timeout)
            try:
                conn.request(method, target, headers=req_headers)
                resp = conn.getresponse()
                status = int(resp.status)
                reason = resp.reason or ''
                resp_headers = resp.headers
                will_close = bool(resp.will_close)
                body = resp.read()
            except _KEEPALIVE_RETRY_ERRORS as exc:
                try:
                    conn.close()
                except Exception:
                    pass
                if reused and attempt == 0:
                    if (deadline - time.monotonic()) <= 0.05:
                        raise
                    with self._pool_lock:
                        self.reconnect_retries += 1
                    continue
                if self._fallback_opener is not None and isinstance(exc, _KEEPALIVE_FALLBACK_ERRORS):
                    rem_fb = deadline - time.monotonic()
                    if rem_fb <= 0.05:
                        raise
                    fb_resp = self._fallback_opener.open(req, timeout=max(0.05, rem_fb))
                    with self._pool_lock:
                        self.fallback_recoveries += 1
                    return fb_resp
                raise
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass
                raise

            conn_hdr = str(resp_headers.get('Connection') or '').lower()
            if (
                not will_close
                and 'close' not in conn_hdr
                and getattr(conn, 'sock', None) is not None
                and resp.isclosed()
            ):
                self._checkin(host, port, conn, checkout_gen)
            else:
                try:
                    conn.close()
                except Exception:
                    pass

            if status == 400 and self._fallback_opener is not None and req_headers.get('Connection', '').lower() == 'keep-alive':
                rem_fb = deadline - time.monotonic()
                if rem_fb > 0.05:
                    fb_resp = self._fallback_opener.open(req, timeout=max(0.05, rem_fb))
                    with self._pool_lock:
                        self.fallback_recoveries += 1
                    return fb_resp
            if status >= 300:
                raise urllib.error.HTTPError(url, status, reason, resp_headers, io.BytesIO(body))
            return _BufferedHttpResponse(status=status, body=body, headers=resp_headers, url=url, reason=reason)

        raise http.client.RemoteDisconnected('Keep-alive connection closed')


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _build_sgp_urllib_opener() -> urllib.request.OpenerDirector:
    """Direct stdlib HTTPS opener (Connection: close, zero proxy, strict public CA TLS, no redirects)."""
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=_SGP_SSL_CTX),
        _NoRedirect(),
    )


def _build_sgp_opener() -> _HttpsKeepAliveOpener:
    """Direct HTTPS Keep-Alive opener with urllib-aligned headers and transparent Connection: close fallback."""
    return _HttpsKeepAliveOpener(
        _SGP_SSL_CTX,
        max_per_host=3,
        fallback_opener=_build_sgp_urllib_opener(),
    )


def _build_local_lcu_urllib_opener() -> urllib.request.OpenerDirector:
    """Loopback-only stdlib opener for local LCU self-signed certificate (Connection: close fallback)."""
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=_LCU_SSL_CTX),
        _NoRedirect(),
    )


def _build_local_lcu_opener() -> _HttpsKeepAliveOpener:
    """Hardened loopback HTTPS Keep-Alive opener for local LCU with transparent stdlib urllib fallback."""
    return _HttpsKeepAliveOpener(
        _LCU_SSL_CTX,
        max_per_host=2,
        fallback_opener=_build_local_lcu_urllib_opener(),
    )


_DEFAULT_SGP_OPENER = _build_sgp_opener()
_DEFAULT_LCU_OPENER = _build_local_lcu_opener()


def normalize_sgp_platform(platform_id: Any) -> str | None:
    """Normalize raw LCU platformId (e.g. 'TENCENT_HN1', 'hn1', 'BGP2') to canonical SGP key."""
    if not isinstance(platform_id, str):
        return None
    cleaned = platform_id.strip().upper()
    if not cleaned:
        return None
    if cleaned.startswith('TENCENT_'):
        cleaned = cleaned[len('TENCENT_'):].strip()
    return cleaned if cleaned in SGP_ENDPOINTS else None


def sgp_host_for_platform(platform_id: Any) -> str | None:
    """Return built-in SGP base URL for a normalized CN region, or None if unsupported."""
    norm = normalize_sgp_platform(platform_id)
    return SGP_ENDPOINTS.get(norm) if norm else None


def sgp_tag_for_queue(queue_id: int | None) -> str:
    """Map queueId to pure-ranked SGP query tag (`q_440` for Flex, `q_420` for Solo/Practice/Test)."""
    if queue_id == RANKED_FLEX_QUEUE:
        return 'q_440'
    return 'q_420'


def validate_sgp_lcu_url(url: str, method: str = 'GET') -> str:
    """Enforce loopback-only, HTTPS-only, GET-only, and strict 4-path allowlist for LCU metadata/token."""
    if str(method).upper() != 'GET':
        raise ValueError(f'Refusing non-GET LCU request: {method}')
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() != 'https':
        raise ValueError(f'Refusing non-https LCU url: {parts.scheme}')
    if parts.username or parts.password:
        raise ValueError('Refusing LCU url with userinfo')
    if (parts.hostname or '').lower() not in _LOCAL_HOSTS:
        raise ValueError(f'Refusing non-local LCU host: {parts.hostname}')
    path = parts.path or ''
    unquoted = urllib.parse.unquote(path)
    if '..' in path or '..' in unquoted or unquoted not in _ALLOWED_LCU_SGP_PATHS:
        raise ValueError(f'Refusing non-allowlisted SGP LCU path: {path}')
    return url


def validate_sgp_remote_url(url: str, method: str = 'GET') -> str:
    """Enforce strict GET-only CN SGP `SUMMARY` endpoint allowlist (forbids DETAILS/replay/leagues-ledge)."""
    if str(method).upper() != 'GET':
        raise ValueError(f'Refusing non-GET SGP request: {method}')
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() != 'https':
        raise ValueError(f'Refusing non-https SGP url: {parts.scheme}')
    if parts.username or parts.password:
        raise ValueError('Refusing SGP url with userinfo')
    if parts.netloc.lower() not in _ALLOWED_SGP_NETLOCS:
        raise ValueError(f'Refusing non-allowlisted SGP host: {parts.netloc}')
    path = parts.path or ''
    unquoted = urllib.parse.unquote(path)
    double_unquoted = urllib.parse.unquote(unquoted)
    if (
        '..' in path or '..' in unquoted or '..' in double_unquoted
        or '\\' in unquoted or '\\' in double_unquoted
        or '%2f' in path.lower() or '%5c' in path.lower()
    ):
        raise ValueError('Refusing unsafe SGP path')
    lower_path = unquoted.lower()
    for forbidden in ('/details', '/replay', 'leagues-ledge'):
        if forbidden in lower_path:
            raise ValueError('Refusing forbidden SGP endpoint')
    if not _ALLOWED_SGP_SUMMARY_RE.fullmatch(path):
        raise ValueError('Refusing non-SUMMARY SGP endpoint')
    return url


def validate_sgp_details_url(url: str, method: str = 'GET') -> str:
    """Enforce strict GET-only CN SGP `DETAILS` endpoint allowlist (exclusively for enemy jungler scout).

    Strictly forbids `replay`, `leagues-ledge`, `/player/`, traversal, or non-allowlisted hosts.
    """
    if str(method).upper() != 'GET':
        raise ValueError(f'Refusing non-GET SGP details request: {method}')
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() != 'https':
        raise ValueError(f'Refusing non-https SGP details url: {parts.scheme}')
    if parts.username or parts.password:
        raise ValueError('Refusing SGP details url with userinfo')
    if parts.netloc.lower() not in _ALLOWED_SGP_NETLOCS:
        raise ValueError(f'Refusing non-allowlisted SGP details host: {parts.netloc}')
    path = parts.path or ''
    unquoted = urllib.parse.unquote(path)
    double_unquoted = urllib.parse.unquote(unquoted)
    if (
        '..' in path or '..' in unquoted or '..' in double_unquoted
        or '\\' in unquoted or '\\' in double_unquoted
        or '%2f' in path.lower() or '%5c' in path.lower()
    ):
        raise ValueError('Refusing unsafe SGP details path')
    lower_path = unquoted.lower()
    for forbidden in ('/replay', 'leagues-ledge', '/player/'):
        if forbidden in lower_path:
            raise ValueError('Refusing forbidden SGP details endpoint')
    if not _ALLOWED_SGP_DETAILS_RE.fullmatch(path):
        raise ValueError('Refusing non-DETAILS SGP endpoint')
    return url


def _positive_int(value: Any) -> int | None:
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
        return parsed if parsed > 0 else None
    return None


def _nonneg_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float) and math.isfinite(value) and value >= 0:
        return int(round(value))
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


def _valid_float(value: Any, *, lo: float = 0.0, hi: float | None = None) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    if not math.isfinite(f) or f < lo:
        return None
    if hi is not None and f > hi:
        return None
    return f


def _timestamp_ms(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float) and math.isfinite(value) and value > 0:
        return int(round(value))
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
        return parsed if parsed > 0 else None
    return None


def _norm_puuid(value: Any) -> str:
    return value.strip().casefold() if isinstance(value, str) else ''


def _extract_match_id_int(body: dict[str, Any], meta: dict[str, Any]) -> int | None:
    gid = _positive_int(body.get('gameId'))
    if gid is not None:
        return gid
    match_id = meta.get('match_id') or meta.get('matchId')
    if isinstance(match_id, str) and '_' in match_id:
        tail = match_id.rsplit('_', 1)[-1].strip()
        if tail.isdigit():
            parsed = int(tail)
            if parsed > 0:
                return parsed
    return None


def _extract_sgp_participant(
    participants: list[Any],
    meta_participants: list[Any] | None,
    puuid: str,
    *,
    summoner_id: int | None = None,
) -> dict[str, Any] | None:
    target_puuid = _norm_puuid(puuid)
    target_sid = _positive_int(summoner_id)

    if target_puuid:
        for p in participants:
            if isinstance(p, dict) and _norm_puuid(p.get('puuid')) == target_puuid:
                return p
        if isinstance(meta_participants, list) and len(meta_participants) == len(participants):
            for idx, mp in enumerate(meta_participants):
                if _norm_puuid(mp) == target_puuid and isinstance(participants[idx], dict):
                    return participants[idx]
    if target_sid is not None:
        for p in participants:
            if isinstance(p, dict) and _positive_int(p.get('summonerId')) == target_sid:
                return p
    if len(participants) == 1 and isinstance(participants[0], dict):
        return participants[0]
    return None


def _extract_sgp_lane(part: dict[str, Any]) -> str | None:
    for field in ('teamPosition', 'individualPosition', 'position', 'lane'):
        norm = normalize_lane(part.get(field))
        if norm is not None:
            return norm
    role_u = str(part.get('role') or '').strip().upper()
    if role_u in ('DUO_SUPPORT', 'SUPPORT', 'UTILITY'):
        return 'utility'
    if role_u in ('DUO_CARRY', 'CARRY'):
        return 'bottom'
    return None


def parse_sgp_summary_response(
    raw: Any,
    puuid: str,
    *,
    champion_id: int | None = None,
    summoner_id: int | None = None,
    ranked_queues: frozenset[int] = RANKED_QUEUES,
    max_recent: int = DEFAULT_SGP_COUNT,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Parse real CN SGP `SUMMARY` response (`{"games": [{"metadata": ..., "json": ...}]}`).

    Extracts pure-ranked records with damage share, kill participation, vision/min, relative
    damage-to-gold efficiency, timestamps, and behavioral flags (explicitly ignoring all pings).
    """
    from ranked_stats import summarize_ranked_records

    games_raw: list[dict[str, Any]] = []
    if isinstance(raw, dict):
        g = raw.get('games')
        if isinstance(g, list):
            games_raw = [item for item in g if isinstance(item, dict)]
    elif isinstance(raw, list):
        games_raw = [item for item in raw if isinstance(item, dict)]

    # Normalize & sort strictly newest-first by gameEndTimestamp / gameCreation.
    prepared: list[tuple[int, int, dict[str, Any], dict[str, Any]]] = []
    for entry in games_raw:
        meta = entry.get('metadata') if isinstance(entry.get('metadata'), dict) else {}
        body = entry.get('json') if isinstance(entry.get('json'), dict) else entry
        if not isinstance(body, dict):
            continue
        creation_ms = _timestamp_ms(body.get('gameCreation'))
        end_ms = _timestamp_ms(body.get('gameEndTimestamp'))
        sort_primary = end_ms if end_ms is not None else (creation_ms or 0)
        sort_secondary = creation_ms or 0
        prepared.append((sort_primary, sort_secondary, meta, body))

    prepared.sort(key=lambda item: (item[0], item[1]), reverse=True)

    ranked_records: list[dict[str, Any]] = []
    same_team_games: list[tuple[int, int]] = []
    seen_same_team_gids: set[int] = set()

    for _, _, meta, body in prepared:
        qid_raw = body.get('queueId')
        if type(qid_raw) is int:
            qid: Any = qid_raw
        elif isinstance(qid_raw, str) and qid_raw.strip().isdigit():
            qid = int(qid_raw.strip())
        else:
            qid = qid_raw

        participants = body.get('participants')
        if not isinstance(participants, list) or not participants:
            continue
        meta_participants = meta.get('participants') if isinstance(meta.get('participants'), list) else None
        part = _extract_sgp_participant(participants, meta_participants, puuid, summoner_id=summoner_id)
        if not isinstance(part, dict):
            continue

        duration = body.get('gameDuration')
        duration_f = float(duration) if isinstance(duration, (int, float)) and not isinstance(duration, bool) else None
        early_surrender = part.get('gameEndedInEarlySurrender') is True
        gid = _extract_match_id_int(body, meta)
        tid = _positive_int(part.get('teamId'))

        # Collect non-remake (gameId, teamId) pairs for in-memory premade detection.
        if (
            len(same_team_games) < max_recent
            and qid not in _NON_STANDARD_TEAM_QUEUES
            and not early_surrender
            and not (duration_f is not None and duration_f < PREMADE_REMAKE_MIN_DURATION_SEC)
            and gid is not None
            and tid is not None
            and gid not in seen_same_team_gids
        ):
            seen_same_team_gids.add(gid)
            same_team_games.append((gid, tid))

        if len(ranked_records) >= max_recent:
            continue
        if qid not in ranked_queues:
            continue
        if duration_f is not None and duration_f < REMAKE_MIN_DURATION_SEC:
            continue
        if early_surrender:
            continue
        win = part.get('win')
        if not isinstance(win, bool):
            continue

        kills = _nonneg_int(part.get('kills'))
        deaths = _nonneg_int(part.get('deaths'))
        assists = _nonneg_int(part.get('assists'))
        cid = _positive_int(part.get('championId'))
        lane = _extract_sgp_lane(part)
        gold_earned = _nonneg_int(part.get('goldEarned'))
        vision_score = _nonneg_int(part.get('visionScore'))
        dmg_to_champs = _nonneg_int(part.get('totalDamageDealtToChampions'))

        creation_ms = _timestamp_ms(body.get('gameCreation'))
        end_ms = _timestamp_ms(body.get('gameEndTimestamp'))
        if end_ms is None and creation_ms is not None and duration_f is not None and duration_f > 0:
            end_ms = int(round(creation_ms + duration_f * 1000.0))

        # Compute same-team totals for fallback share calculations and teammate PUUID list.
        same_team_parts = [
            tp for tp in participants
            if isinstance(tp, dict) and tid is not None and _positive_int(tp.get('teamId')) == tid
        ]
        team_dmg = sum(_nonneg_int(tp.get('totalDamageDealtToChampions')) for tp in same_team_parts)
        team_kills = sum(_nonneg_int(tp.get('kills')) for tp in same_team_parts)
        team_gold = sum(_nonneg_int(tp.get('goldEarned')) for tp in same_team_parts)
        same_team_puuids = tuple(
            tp['puuid'].strip()
            for tp in same_team_parts
            if isinstance(tp.get('puuid'), str) and tp['puuid'].strip()
        )

        challenges = part.get('challenges') if isinstance(part.get('challenges'), dict) else {}

        dmg_share = _valid_float(challenges.get('teamDamagePercentage'), lo=0.0, hi=1.0)
        if dmg_share is None and team_dmg > 0 and 'totalDamageDealtToChampions' in part:
            dmg_share = min(1.0, dmg_to_champs / float(team_dmg))

        kp = _valid_float(challenges.get('killParticipation'), lo=0.0, hi=1.0)
        if kp is None and team_kills > 0:
            kp = min(1.0, (kills + assists) / float(team_kills))

        vpm = _valid_float(challenges.get('visionScorePerMinute'), lo=0.0)
        if vpm is None and duration_f is not None and duration_f > 0 and part.get('visionScore') is not None:
            vpm = vision_score / (duration_f / 60.0)

        gold_share: float | None = None
        if team_gold > 0 and gold_earned > 0:
            gold_share = min(1.0, gold_earned / float(team_gold))

        dmg_per_gold: float | None = None
        if dmg_share is not None and gold_share is not None and gold_share > 1e-6:
            dmg_per_gold = round(dmg_share / gold_share, 4)

        ranked_records.append({
            'win': win,
            'kills': kills,
            'deaths': deaths,
            'assists': assists,
            'championId': cid,
            'queueId': qid,
            'gameId': gid,
            'teamId': tid,
            'gameDuration': duration_f,
            'gameCreation': creation_ms,
            'gameEndTimestamp': end_ms,
            'lane': lane,
            'goldEarned': gold_earned,
            'visionScore': vision_score,
            'totalDamageDealtToChampions': dmg_to_champs,
            'teamDamagePercentage': round(dmg_share, 4) if dmg_share is not None else None,
            'killParticipation': round(kp, 4) if kp is not None else None,
            'visionScorePerMinute': round(vpm, 4) if vpm is not None else None,
            'teamGoldPercentage': round(gold_share, 4) if gold_share is not None else None,
            'dmgPerGold': dmg_per_gold,
            'wasSevereTransgressor': part.get('wasSevereTransgressor') is True,
            'wasAfk': part.get('wasAfk') is True,
            'sameTeamPuuids': same_team_puuids,
        })

    return summarize_ranked_records(
        ranked_records,
        champion_id=champion_id,
        same_team_games=tuple(same_team_games),
        now_ms=now_ms,
    )


class SgpClient:
    """Restrained read-only CN SGP `SUMMARY` client with in-memory token/platform caching."""

    def __init__(
        self,
        *,
        port_token_fn: Callable[[], tuple[str, str] | None] | None = None,
        lcu_opener: Any | None = None,
        sgp_opener: Any | None = None,
        max_workers: int = DEFAULT_SGP_MAX_WORKERS,
        min_interval: float = DEFAULT_SGP_MIN_INTERVAL,
        timeout: float = DEFAULT_SGP_TIMEOUT,
        details_timeout: float = DEFAULT_SGP_DETAILS_TIMEOUT,
        lcu_timeout: float = DEFAULT_SGP_LCU_TIMEOUT,
        token_ttl: float = DEFAULT_SGP_TOKEN_TTL,
        backoff_base: float = DEFAULT_SGP_BACKOFF_BASE,
        backoff_max: float = DEFAULT_SGP_BACKOFF_MAX,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        log_fn: Callable[[str], None] | None = None,
    ):
        self._port_token_fn = port_token_fn
        self._owns_lcu_opener = lcu_opener is None
        self._owns_sgp_opener = sgp_opener is None
        self._lcu_opener = lcu_opener if lcu_opener is not None else _build_local_lcu_opener()
        self._sgp_opener = sgp_opener if sgp_opener is not None else _build_sgp_opener()
        # Concurrency strictly capped at [1, 2].
        self.max_workers = max(1, min(2, int(max_workers)))
        self.min_interval = max(0.0, float(min_interval))
        self.timeout = max(0.5, float(timeout))
        self.details_timeout = max(0.5, float(details_timeout))
        self.lcu_timeout = max(0.2, float(lcu_timeout))
        self.token_ttl = max(5.0, float(token_ttl))
        self.backoff_base = float(backoff_base)
        self.backoff_max = float(backoff_max)
        self._clock = clock
        self._sleep = sleep
        self.log_fn = log_fn

        self._lock = threading.Lock()
        self._rate_lock = threading.Lock()
        self._platform_probe_lock = threading.Lock()
        self._semaphore = threading.Semaphore(self.max_workers)
        self._last_request_at: float = float('-inf')
        self._backoff_until: float = 0.0
        self._consecutive_429: int = 0

        # Strictly in-memory caches tied to LCU credentials (invalidated on client restart).
        self._cached_creds: tuple[str, str] | None = None
        self._cached_platform: str | None = None
        self._platform_checked: bool = False
        self._platform_retry_at: float = 0.0
        self._platform_failures: int = 0
        self._platform_last_transient: bool = False
        self._cached_token: str | None = None
        self._token_expires_at: float = 0.0
        # Short in-memory raw SUMMARY cache so JunglerScoutService reuses page-0 without duplicate requests.
        self._summary_cache: OrderedDict[tuple[str, str, int, int], tuple[float, dict[str, Any]]] = OrderedDict()

    def _get_lcu_credentials(self) -> tuple[str, str] | None:
        if self._port_token_fn is not None:
            try:
                sig = inspect.signature(self._port_token_fn)
                if 'force' in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    return self._port_token_fn(force=False)
            except (TypeError, ValueError):
                pass
            return self._port_token_fn()
        import game_states
        return game_states.lcu_port_token(force=False)

    def _sync_credentials_locked(self, creds: tuple[str, str] | None) -> None:
        if creds != self._cached_creds:
            old_creds = self._cached_creds
            self._cached_creds = creds
            self._cached_platform = None
            self._platform_checked = False
            self._platform_retry_at = 0.0
            self._platform_failures = 0
            self._platform_last_transient = False
            self._cached_token = None
            self._token_expires_at = 0.0
            self._summary_cache.clear()
            if old_creds is not None and hasattr(self._lcu_opener, 'evict_other_ports'):
                keep_port = int(creds[0]) if (creds and str(creds[0]).isdigit()) else None
                try:
                    self._lcu_opener.evict_other_ports(keep_port=keep_port)
                except Exception:
                    pass

    def invalidate_token(self) -> None:
        with self._lock:
            self._cached_token = None
            self._token_expires_at = 0.0

    def reset(self) -> None:
        with self._lock:
            self._cached_creds = None
            self._cached_platform = None
            self._platform_checked = False
            self._platform_retry_at = 0.0
            self._platform_failures = 0
            self._platform_last_transient = False
            self._cached_token = None
            self._token_expires_at = 0.0
            self._backoff_until = 0.0
            self._consecutive_429 = 0
            self._summary_cache.clear()

    def close(self) -> None:
        if self._owns_sgp_opener and hasattr(self._sgp_opener, 'close'):
            self._sgp_opener.close()
        if self._owns_lcu_opener and hasattr(self._lcu_opener, 'close'):
            self._lcu_opener.close()

    def in_backoff(self) -> bool:
        with self._lock:
            return self._clock() < self._backoff_until

    def _note_429(self) -> None:
        with self._lock:
            self._consecutive_429 += 1
            delay = min(self.backoff_max, self.backoff_base * (2 ** (self._consecutive_429 - 1)))
            jitter = random.uniform(0.0, 0.25 * delay) if self.min_interval > 0 else 0.0
            self._backoff_until = max(self._backoff_until, self._clock() + delay + jitter)

    def _note_success(self) -> None:
        with self._lock:
            self._consecutive_429 = 0

    def _lcu_get_json(self, path: str, creds: tuple[str, str]) -> tuple[int, Any]:
        port, token = creds
        url = f'https://127.0.0.1:{port}{path}'
        validate_sgp_lcu_url(url, method='GET')
        auth = base64.b64encode(f'riot:{token}'.encode('utf-8')).decode('ascii')
        req = urllib.request.Request(url, headers={'Authorization': 'Basic ' + auth}, method='GET')
        try:
            with self._lcu_opener.open(req, timeout=self.lcu_timeout) as resp:
                status = int(getattr(resp, 'status', 200) or 200)
                raw_bytes = resp.read()
                data = json.loads(raw_bytes.decode('utf-8')) if raw_bytes else None
            return status, data
        except urllib.error.HTTPError as err:
            return int(getattr(err, 'code', 0) or 0), None
        except (OSError, http.client.HTTPException, ValueError, TypeError):
            return 0, None

    def platform_probe_was_transient(self) -> bool:
        with self._lock:
            return bool(self._platform_last_transient)

    def discover_platform(self, creds: tuple[str, str] | None = None) -> str | None:
        """Read-only LCU region lookup (`/lol-chat/v1/me` -> `/lol-rso-auth/v1/authorization` -> `/lol-login/v1/session`).

        Only permanently caches valid supported region mappings. Transient timeouts/errors
        use short bounded backoff and never poison the session; explicitly unknown regions
        re-check after a bounded TTL; concurrent probes coalesce and late failures never
        overwrite a valid cached mapping.
        """
        c = creds if creds is not None else self._get_lcu_credentials()
        if not c:
            return None
        now = self._clock()
        with self._lock:
            self._sync_credentials_locked(c)
            if self._platform_checked and self._cached_platform is not None:
                return self._cached_platform
            if now < self._platform_retry_at:
                return self._cached_platform

        with self._platform_probe_lock:
            now = self._clock()
            with self._lock:
                self._sync_credentials_locked(c)
                if self._platform_checked and self._cached_platform is not None:
                    return self._cached_platform
                if now < self._platform_retry_at:
                    return self._cached_platform

            discovered: str | None = None
            saw_transient = False
            saw_explicit_unknown = False
            for path, field in (
                ('/lol-chat/v1/me', 'platformId'),
                ('/lol-rso-auth/v1/authorization', 'currentPlatformId'),
                ('/lol-login/v1/session', 'rsoPlatformId'),
            ):
                status, payload = self._lcu_get_json(path, c)
                if status == 200 and isinstance(payload, dict):
                    raw_val = payload.get(field)
                    norm = normalize_sgp_platform(raw_val)
                    if norm is not None:
                        discovered = norm
                        break
                    if isinstance(raw_val, str) and raw_val.strip():
                        saw_explicit_unknown = True
                elif status == 0 or status == 429 or status >= 500:
                    saw_transient = True

            done_now = self._clock()
            with self._lock:
                if self._cached_creds == c:
                    if discovered is not None:
                        self._cached_platform = discovered
                        self._platform_checked = True
                        self._platform_retry_at = float('inf')
                        self._platform_failures = 0
                        self._platform_last_transient = False
                    elif self._cached_platform is not None:
                        return self._cached_platform
                    elif saw_explicit_unknown and not saw_transient:
                        self._cached_platform = None
                        self._platform_checked = False
                        self._platform_failures = 0
                        self._platform_last_transient = False
                        self._platform_retry_at = done_now + 300.0
                    else:
                        self._cached_platform = None
                        self._platform_checked = False
                        self._platform_failures += 1
                        self._platform_last_transient = True
                        backoff = min(30.0, 2.0 * (2 ** min(4, self._platform_failures - 1)))
                        self._platform_retry_at = done_now + backoff
                return self._cached_platform

    def get_access_token(
        self,
        creds: tuple[str, str] | None = None,
        *,
        force_refresh: bool = False,
    ) -> str | None:
        """Read-only in-memory entitlements accessToken lookup (~120s TTL; never logged or persisted)."""
        c = creds if creds is not None else self._get_lcu_credentials()
        if not c:
            return None
        now = self._clock()
        with self._lock:
            self._sync_credentials_locked(c)
            if not force_refresh and self._cached_token and self._token_expires_at > now:
                return self._cached_token

        status, payload = self._lcu_get_json('/entitlements/v1/token', c)
        tok = payload.get('accessToken') if status == 200 and isinstance(payload, dict) else None
        tok_str = tok.strip() if isinstance(tok, str) and tok.strip() else None

        with self._lock:
            if self._cached_creds == c:
                if tok_str:
                    self._cached_token = tok_str
                    self._token_expires_at = self._clock() + self.token_ttl
                else:
                    self._cached_token = None
                    self._token_expires_at = 0.0
        return tok_str

    def _pace_request(self, cancel_event: threading.Event | None = None) -> bool:
        """Enforce >= min_interval (120ms) spacing between consecutive SGP HTTP requests.
        Returns False if cancelled while waiting.
        """
        if self.min_interval <= 0:
            return not (cancel_event is not None and cancel_event.is_set())
        with self._rate_lock:
            now = self._clock()
            target = max(now, self._last_request_at + self.min_interval)
            wait = target - now
            self._last_request_at = target
        if wait > 0:
            if cancel_event is not None:
                if cancel_event.wait(wait):
                    return False
            else:
                self._sleep(wait)
        return not (cancel_event is not None and cancel_event.is_set())

    def get_cached_ranked_summary(
        self,
        puuid: str,
        *,
        queue_id: int | None = None,
        count: int = DEFAULT_SGP_COUNT,
        start_index: int = 0,
    ) -> dict[str, Any] | None:
        """Return a fresh in-memory cached raw SUMMARY response if available (zero network I/O)."""
        norm_p = _norm_puuid(puuid)
        if not norm_p:
            return None
        tag = sgp_tag_for_queue(queue_id)
        cnt = max(1, min(DEFAULT_SGP_COUNT, int(count)))
        start_idx = max(0, min(50, int(start_index)))
        cache_key = (norm_p, tag, start_idx, cnt)
        now = self._clock()
        with self._lock:
            entry = self._summary_cache.get(cache_key)
            if entry is None:
                return None
            exp, payload = entry
            if exp <= now:
                self._summary_cache.pop(cache_key, None)
                return None
            self._summary_cache.move_to_end(cache_key)
            return payload

    def _put_cached_summary(
        self,
        puuid: str,
        tag: str,
        start_idx: int,
        cnt: int,
        payload: dict[str, Any],
    ) -> None:
        norm_p = _norm_puuid(puuid)
        if not norm_p:
            return
        cache_key = (norm_p, tag, start_idx, cnt)
        with self._lock:
            self._summary_cache[cache_key] = (self._clock() + DEFAULT_SGP_SUMMARY_CACHE_TTL, payload)
            self._summary_cache.move_to_end(cache_key)
            while len(self._summary_cache) > DEFAULT_SGP_SUMMARY_CACHE_MAX:
                self._summary_cache.popitem(last=False)

    def _sgp_get_json_with_auth(
        self,
        url: str,
        creds: tuple[str, str],
        *,
        timeout: float,
        cancel_event: threading.Event | None = None,
    ) -> tuple[int, dict[str, Any] | None]:
        """Execute one authenticated read-only SGP GET with 401 single refresh retry and 429 backoff.

        Acquires concurrency permit BEFORE checking backoff/cancellation and computing pacing
        dispatch time so queued threads never bypass a newly-triggered 429 backoff window.
        """
        for attempt in range(2):
            if cancel_event is not None and cancel_event.is_set():
                return 0, None
            if self.in_backoff():
                return 429, None
            access_token = self.get_access_token(creds, force_refresh=(attempt == 1))
            if not access_token:
                return 0, None

            req = urllib.request.Request(
                url,
                headers={
                    'Authorization': 'Bearer ' + access_token,
                    'Accept': 'application/json',
                },
                method='GET',
            )
            with self._semaphore:
                if cancel_event is not None and cancel_event.is_set():
                    return 0, None
                if self.in_backoff():
                    return 429, None
                if not self._pace_request(cancel_event):
                    return 0, None
                if self.in_backoff():
                    return 429, None
                try:
                    with self._sgp_opener.open(req, timeout=timeout) as resp:
                        status = int(getattr(resp, 'status', 200) or 200)
                        raw_bytes = resp.read()
                        data = json.loads(raw_bytes.decode('utf-8')) if raw_bytes else None
                    if status == 200 and isinstance(data, dict):
                        self._note_success()
                        return 200, data
                    return status, None
                except urllib.error.HTTPError as err:
                    code = int(getattr(err, 'code', 0) or 0)
                    if code == 401 and attempt == 0:
                        self.invalidate_token()
                        continue
                    if code == 429:
                        self._note_429()
                        return 429, None
                    return code, None
                except (OSError, http.client.HTTPException, ValueError, TypeError):
                    return 0, None
        return 401, None

    def fetch_ranked_summary(
        self,
        puuid: str,
        *,
        queue_id: int | None = None,
        count: int = DEFAULT_SGP_COUNT,
        start_index: int = 0,
        cancel_event: threading.Event | None = None,
    ) -> tuple[int, dict[str, Any] | None]:
        """Query CN SGP pure-ranked `SUMMARY` (up to 25 games per page, startIndex in [0, 50]).

        Returns `(http_status, parsed_json_or_none)`:
          - `200`: success with decoded JSON dict
          - `429`: rate limited (or currently in backoff window)
          - `0`: unsupported platform, missing token, timeout, or transport/parse error
          - other HTTP status (`401`/`403`/`404`/`5xx`): non-200 response for immediate LCU fallback
        """
        if not isinstance(puuid, str) or not puuid.strip():
            return 0, None
        if cancel_event is not None and cancel_event.is_set():
            return 0, None
        if self.in_backoff():
            return 429, None

        creds = self._get_lcu_credentials()
        if not creds:
            return 0, None
        platform = self.discover_platform(creds)
        sgp_host = sgp_host_for_platform(platform) if platform else None
        if not sgp_host:
            return 0, None

        tag = sgp_tag_for_queue(queue_id)
        cnt = max(1, min(DEFAULT_SGP_COUNT, int(count)))
        start_idx = max(0, min(50, int(start_index)))
        quoted_puuid = urllib.parse.quote(puuid.strip(), safe='-')
        url = (
            f'{sgp_host}/match-history-query/v1/products/lol/player/{quoted_puuid}/SUMMARY'
            f'?startIndex={start_idx}&count={cnt}&tag={tag}'
        )
        validate_sgp_remote_url(url, method='GET')

        status, data = self._sgp_get_json_with_auth(
            url, creds, timeout=self.timeout, cancel_event=cancel_event,
        )
        if status == 200 and isinstance(data, dict):
            self._put_cached_summary(puuid, tag, start_idx, cnt, data)
        return status, data

    def fetch_game_details(
        self,
        match_id: str,
        *,
        timeout: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[int, dict[str, Any] | None]:
        """Strictly read-only CN SGP `DETAILS` timeline fetch for single-target enemy jungler scout.

        Calls `GET {sgp_host}/match-history-query/v1/products/lol/{match_id}/DETAILS` with
        independent 6.5s timeout, cached entitlements token, 401 single refresh, standard public CA
        TLS, direct proxy bypass, and 429 backoff. Strictly forbids `replay` and never logs secrets.
        """
        if not isinstance(match_id, str):
            return 0, None
        cleaned_mid = match_id.strip()
        if not cleaned_mid or not _VALID_MATCH_ID_RE.fullmatch(cleaned_mid):
            return 0, None
        if cancel_event is not None and cancel_event.is_set():
            return 0, None
        if self.in_backoff():
            return 429, None

        creds = self._get_lcu_credentials()
        if not creds:
            return 0, None
        platform = self.discover_platform(creds)
        sgp_host = sgp_host_for_platform(platform) if platform else None
        if not sgp_host:
            return 0, None

        url = f'{sgp_host}/match-history-query/v1/products/lol/{cleaned_mid}/DETAILS'
        validate_sgp_details_url(url, method='GET')
        req_timeout = self.details_timeout if timeout is None else max(0.5, float(timeout))
        return self._sgp_get_json_with_auth(url, creds, timeout=req_timeout, cancel_event=cancel_event)
