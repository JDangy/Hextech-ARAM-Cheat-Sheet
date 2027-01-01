"""Strictly read-only local LCU & Live Client Data API ranked stats lookup.

Anti-ban redlines enforced by construction:
  1. HTTP GET only to local loopback (https://127.0.0.1 / https://localhost).
     No POST/PUT/PATCH/DELETE, no redirects, no system proxy.
  2. Strict endpoint path allowlist; XMPP, RiotClient private deanonymization,
     chat, ready-check, and champ-select mutation endpoints are rejected.
  3. Ranked Solo/Duo (queue 420) ChampSelect anonymity is strictly respected:
     zero teammate lookups are attempted in queue 420 ChampSelect.
  4. Bounded concurrency (2..4 workers), per-PUUID TTL cache (positive + negative),
     slight jitter, 429 backoff, and silent degradation to '隐藏/暂无' on 403/404/429.
"""
from __future__ import annotations

import base64
from collections import OrderedDict
import errno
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
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from ranked_counter import (
    RANKED_FLEX_QUEUE,
    RANKED_QUEUES,
    RANKED_SOLO_QUEUE,
    is_champ_select_anonymous,
    order_bp_team_members,
    queue_metadata,
)
from ranked_counter_data import CANONICAL_LANES, normalize_lane

LIVE_PLAYERLIST_URL = 'https://127.0.0.1:2999/liveclientdata/playerlist'
_LOCAL_HOSTS = frozenset(('127.0.0.1', 'localhost'))

# Read-only allowlist of local LCU & Live Client API paths.
_ALLOWED_EXACT_PATHS = frozenset((
    '/lol-gameflow/v1/session',
    '/lol-champ-select/v1/session',
    '/lol-summoner/v1/current-summoner',
    '/liveclientdata/playerlist',
))
_ALLOWED_PREFIX_PATHS = (
    '/lol-ranked/v1/ranked-stats/',
    '/lol-match-history/v1/products/lol/',
    '/lol-summoner/v1/summoners/',
)
# Strict numeric-gameId read-only GET patterns for local match detail & timeline inspection.
_ALLOWED_REGEX_PATHS = (
    re.compile(r'^/lol-match-history/v1/game-timelines/[0-9]+$'),
    re.compile(r'^/lol-match-history/v1/games/[0-9]+$'),
)

# Zero/placeholder PUUIDs emitted for anonymous or bot slots.
_ZERO_PUUID = '00000000-0000-0000-0000-000000000000'
_VALID_PUUID_RE = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')

REMAKE_MIN_DURATION_SEC = 240
PREMADE_REMAKE_MIN_DURATION_SEC = 300
_NON_STANDARD_TEAM_QUEUES = frozenset((1090, 1100, 1130, 1160, 1700, 1710))
DEFAULT_MAX_WORKERS = 3
DEFAULT_TIMEOUT = 1.5
DEFAULT_MATCH_HISTORY_TIMEOUT = 4.5
DEFAULT_SUCCESS_TTL = 600.0
DEFAULT_NEGATIVE_TTL = 300.0
DEFAULT_HISTORY_DENIED_TTL = 120.0
DEFAULT_RATE_LIMIT_TTL = 30.0
DEFAULT_TRANSPORT_FAIL_TTL = 0.0
DEFAULT_BACKOFF_BASE = 2.0
DEFAULT_BACKOFF_MAX = 60.0
DEFAULT_MATCH_RETRY_DELAYS: tuple[float, ...] = (8.0, 20.0)
DEFAULT_BP_RETRY_DELAYS: tuple[float, ...] = (8.0, 20.0)
DEFAULT_PUUID_CACHE_MAX = 256
DEFAULT_SID_CACHE_MAX = 512

_ROLE_SHORT_ZH: dict[str, str] = {
    'top': '上',
    'jungle': '野',
    'middle': '中',
    'bottom': '下',
    'utility': '辅',
}
TILT_RECENCY_MAX_MS = 10_800_000     # 3 hours since most recent game ended
TILT_INTERGAME_MAX_MS = 1_800_000    # 30 minutes max gap between consecutive tilt losses
TILT_FUTURE_SKEW_MS = 300_000        # 5 minutes tolerance for minor clock skew
CORE_MIN_RECENT_GAMES = 10
CORE_MIN_WIN_RATE = 0.56
CORE_MIN_TEAM_SHARE_GAMES = 6
CORE_MAX_PER_TEAM = 2

TIER_LABELS_ZH = {
    'IRON': '黑铁',
    'BRONZE': '青铜',
    'SILVER': '白银',
    'GOLD': '黄金',
    'PLATINUM': '铂金',
    'EMERALD': '翡翠',
    'DIAMOND': '钻石',
    'MASTER': '大师',
    'GRANDMASTER': '宗师',
    'CHALLENGER': '王者',
    'NONE': '未定级',
    '': '未定级',
}
APEX_TIERS = frozenset(('MASTER', 'GRANDMASTER', 'CHALLENGER'))

_SSL_CTX = ssl.create_default_context()
_SSL_CTX.check_hostname = False
_SSL_CTX.verify_mode = ssl.CERT_NONE


_DEFAULT_USER_AGENT = f'Python-urllib/{sys.version_info.major}.{sys.version_info.minor}'

_LOCAL_KEEPALIVE_RETRY_ERRORS = (
    http.client.HTTPException,
    ConnectionError,
    ssl.SSLError,
    OSError,
)

_LOCAL_KEEPALIVE_FALLBACK_ERRORS = (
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


class _LocalBufferedResponse:
    """In-memory buffered local HTTPS response compatible with `urllib.request` callers."""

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

    def __enter__(self) -> _LocalBufferedResponse:
        return self

    def __exit__(self, *args: Any) -> bool:
        self.close()
        return False


class _LocalHttpsKeepAliveOpener:
    """Thread-safe loopback-only HTTPS Keep-Alive pool (zero proxy, zero redirects, urllib-aligned)."""

    def __init__(
        self,
        ssl_context: ssl.SSLContext,
        *,
        max_per_host: int = 4,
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

    def open(self, req: Any, timeout: float = 1.5) -> Any:
        url, method, headers = _extract_urllib_headers(req)

        parts = urllib.parse.urlsplit(url)
        scheme = parts.scheme.lower()
        if scheme != 'https' and self._connection_factory is None:
            raise ValueError(f'Refusing non-https local url: {scheme}')
        host = (parts.hostname or '').lower()
        if host not in _LOCAL_HOSTS:
            raise ValueError(f'Refusing non-local host: {host}')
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
                raise TimeoutError('Shared local retry deadline exceeded')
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
            except _LOCAL_KEEPALIVE_RETRY_ERRORS as exc:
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
                if self._fallback_opener is not None and isinstance(exc, _LOCAL_KEEPALIVE_FALLBACK_ERRORS):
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
            return _LocalBufferedResponse(status=status, body=body, headers=resp_headers, url=url, reason=reason)

        raise http.client.RemoteDisconnected('Local keep-alive connection closed')


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _build_local_urllib_opener() -> urllib.request.OpenerDirector:
    """Standard-library loopback HTTPS opener (Connection: close, zero proxy, zero redirects)."""
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=_SSL_CTX),
        _NoRedirect(),
    )


def _build_local_keepalive_opener() -> _LocalHttpsKeepAliveOpener:
    """Hardened loopback HTTPS Keep-Alive opener with urllib-aligned wire headers and automatic fallback."""
    return _LocalHttpsKeepAliveOpener(
        _SSL_CTX,
        max_per_host=4,
        fallback_opener=_build_local_urllib_opener(),
    )


# Default local LCU & Live Client opener uses hardened Keep-Alive pooling (v0.1.119)
# with transparent fallback to stdlib urllib.request on fresh keep-alive protocol/400 failures.
_LOCAL_OPENER = _build_local_keepalive_opener()


def is_valid_puuid(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    return stripped != _ZERO_PUUID and bool(_VALID_PUUID_RE.fullmatch(stripped))


def validate_local_readonly_url(url: str, method: str = 'GET') -> str:
    """Enforce loopback-only, HTTPS-only, GET-only, and allowlisted LCU paths."""
    if str(method).upper() != 'GET':
        raise ValueError(f'Refusing non-GET request method: {method}')
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() != 'https':
        raise ValueError(f'Refusing non-https local url: {parts.scheme}')
    if parts.username or parts.password:
        raise ValueError('Refusing url with userinfo')
    if (parts.hostname or '').lower() not in _LOCAL_HOSTS:
        raise ValueError(f'Refusing non-local host: {parts.hostname}')
    path = parts.path or ''
    unquoted = urllib.parse.unquote(path)
    double_unquoted = urllib.parse.unquote(unquoted)
    if (
        '..' in path or '..' in unquoted or '..' in double_unquoted
        or '\\' in unquoted or '\\' in double_unquoted
        or '%2f' in path.lower() or '%5c' in path.lower()
    ):
        raise ValueError(f'Refusing unsafe local endpoint path: {path}')
    if (
        unquoted not in _ALLOWED_EXACT_PATHS
        and not any(unquoted.startswith(prefix) and len(unquoted) > len(prefix) for prefix in _ALLOWED_PREFIX_PATHS)
        and not any(pat.fullmatch(unquoted) for pat in _ALLOWED_REGEX_PATHS)
    ):
        raise ValueError(f'Refusing non-allowlisted local endpoint path: {path}')
    return url


def format_tier_short(tier_info: dict[str, Any] | None) -> str:
    if not isinstance(tier_info, dict):
        return '未定级'
    tier = str(tier_info.get('tier') or 'NONE').upper()
    if tier in ('', 'NONE', 'UNRANKED'):
        return '未定级'
    zh = TIER_LABELS_ZH.get(tier, tier)
    div = str(tier_info.get('division') or '').upper()
    lp = tier_info.get('lp')
    lp_text = f' {int(lp)}LP' if isinstance(lp, int) and lp >= 0 else ''
    if tier in APEX_TIERS or div in ('', 'NA', 'NONE'):
        return f'{zh}{lp_text}'
    return f'{zh}{div}{lp_text}'


def parse_ranked_stats_response(raw: Any) -> dict[str, dict[str, Any]]:
    """Parse `/lol-ranked/v1/ranked-stats/{puuid}` into solo & flex summaries."""
    result: dict[str, dict[str, Any]] = {}
    if not isinstance(raw, dict):
        return result

    queues_by_type: dict[str, dict[str, Any]] = {}
    qmap = raw.get('queueMap')
    if isinstance(qmap, dict):
        for qtype, entry in qmap.items():
            if isinstance(entry, dict):
                queues_by_type[str(qtype)] = entry
    qlist = raw.get('queues')
    if isinstance(qlist, list):
        for entry in qlist:
            if isinstance(entry, dict) and entry.get('queueType'):
                queues_by_type.setdefault(str(entry['queueType']), entry)

    for key, qtype in (('solo', 'RANKED_SOLO_5x5'), ('flex', 'RANKED_FLEX_SR')):
        entry = queues_by_type.get(qtype)
        if not isinstance(entry, dict):
            continue
        tier = str(entry.get('tier') or 'NONE').upper()
        division = str(entry.get('division') or '').upper()
        lp = entry.get('leaguePoints')
        wins = entry.get('wins')
        losses = entry.get('losses')
        wins_i = int(wins) if type(wins) is int and wins >= 0 else 0
        if type(losses) is int and losses >= 0:
            losses_i: int | None = int(losses)
            losses_known = True
            games = wins_i + losses_i
            wr = round(wins_i / games, 4) if games > 0 else None
        else:
            losses_i = None
            losses_known = False
            games = 0
            wr = None
        info = {
            'queueType': qtype,
            'tier': tier if tier and tier != 'UNRANKED' else 'NONE',
            'division': '' if tier in APEX_TIERS or division in ('NA', 'NONE') else division,
            'lp': int(lp) if type(lp) is int and lp >= 0 else 0,
            'wins': wins_i,
            'losses': losses_i,
            'lossesKnown': losses_known,
            'games': games,
            'winRate': wr,
        }
        info['label'] = format_tier_short(info)
        result[key] = info
    return result


_QUEUE_TYPE_TO_ID = {
    'RANKED_SOLO_5x5': RANKED_SOLO_QUEUE,
    'RANKED_FLEX_SR': RANKED_FLEX_QUEUE,
}


def _sanitize_season_rank(
    entry: dict[str, Any] | None,
    *,
    is_self: bool,
    records: list[dict[str, Any]],
    queue_id: int | None = None,
) -> dict[str, Any] | None:
    """Shallow-copy a season rank entry and scrub Riot-stripped/unreliable losses (prevents fake 100%)."""
    if not isinstance(entry, dict):
        return None
    out = dict(entry)
    losses = out.get('losses')
    wins = out.get('wins')
    wins_i = int(wins) if type(wins) is int and wins >= 0 else 0
    losses_known = out.get('lossesKnown', losses is not None)
    unreliable = False
    if losses is None or losses_known is False:
        unreliable = True
    elif type(losses) is int and losses == 0 and wins_i > 0:
        if not is_self:
            unreliable = True
        else:
            qtype = str(out.get('queueType') or '')
            target_qid = _QUEUE_TYPE_TO_ID.get(qtype, queue_id)
            if any(
                isinstance(r, dict)
                and r.get('win') is False
                and (target_qid is None or r.get('queueId') == target_qid)
                for r in (records or ())
            ):
                unreliable = True
    if unreliable:
        out['winRate'] = None
        out['games'] = 0
        out['lossesKnown'] = False
    else:
        out.setdefault('lossesKnown', True)
    return out


def resolve_display_winrate(player: dict[str, Any] | None) -> tuple[float | None, int, bool]:
    """Single source of truth for displayable winrate: returns `(win_rate, games_count, is_recent)`.

    Prefers verified season stats (`lossesKnown` not False, `games > 0`, `winRate` present);
    otherwise falls back to recent ranked history (`recentGames > 0`);
    returns `(None, 0, False)` when neither is available (never fabricating 100%).
    """
    if not isinstance(player, dict) or player.get('status') != 'ok':
        return None, 0, False
    primary = player.get('primaryRank')
    if isinstance(primary, dict):
        p_wr = primary.get('winRate')
        p_games = primary.get('games')
        p_losses = primary.get('losses')
        losses_known = primary.get('lossesKnown', True)
        if (
            isinstance(p_wr, (int, float))
            and not isinstance(p_wr, bool)
            and isinstance(p_games, int)
            and not isinstance(p_games, bool)
            and p_games > 0
            and losses_known is not False
            and not (p_losses is None and 'losses' in primary)
            and not (
                p_losses == 0
                and type(primary.get('wins')) is int
                and primary['wins'] > 0
                and player.get('isSelf') is False
            )
        ):
            return float(p_wr), int(p_games), False
    r_wr = player.get('recentWinRate')
    r_games = player.get('recentGames')
    if (
        isinstance(r_wr, (int, float))
        and not isinstance(r_wr, bool)
        and isinstance(r_games, int)
        and not isinstance(r_games, bool)
        and r_games > 0
    ):
        return float(r_wr), int(r_games), True
    return None, 0, False


def _norm_puuid(value: Any) -> str:
    return value.strip().casefold() if isinstance(value, str) else ''


def _extract_participant(
    game: dict[str, Any],
    puuid: str,
    *,
    summoner_id: int | None = None,
) -> dict[str, Any] | None:
    participants = game.get('participants')
    if not isinstance(participants, list) or not participants:
        return None
    target_puuid = _norm_puuid(puuid)
    target_sid = _positive_int(summoner_id)
    # M2: First check direct participant puuid match (present in modern LCU payloads).
    if target_puuid:
        for p in participants:
            if isinstance(p, dict) and _norm_puuid(p.get('puuid')) == target_puuid:
                return p
    identities = game.get('participantIdentities')
    target_pid = None
    sid_fallback_pid = None
    if isinstance(identities, list):
        for ident in identities:
            if not isinstance(ident, dict):
                continue
            player = ident.get('player') if isinstance(ident.get('player'), dict) else {}
            if target_puuid and _norm_puuid(player.get('puuid')) == target_puuid:
                target_pid = ident.get('participantId')
                break
            if sid_fallback_pid is None and target_sid is not None:
                if _positive_int(player.get('summonerId')) == target_sid:
                    sid_fallback_pid = ident.get('participantId')
    match_pid = target_pid if target_pid is not None else sid_fallback_pid
    if match_pid is not None:
        for p in participants:
            if isinstance(p, dict) and p.get('participantId') == match_pid:
                return p
    if target_sid is not None:
        for p in participants:
            if isinstance(p, dict) and _positive_int(p.get('summonerId')) == target_sid:
                return p
    # Only single-participant LCU per-PUUID history records may fall back to participants[0].
    if len(participants) == 1 and isinstance(participants[0], dict):
        return participants[0]
    return None


def _positive_int(value: Any) -> int | None:
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
        return parsed if parsed > 0 else None
    return None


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


def _valid_float(value: Any, *, lo: float = 0.0, hi: float | None = None) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    if not math.isfinite(f) or f < lo:
        return None
    if hi is not None and f > hi:
        return None
    return f


def _extract_participant_team_id(game: dict[str, Any], part: dict[str, Any]) -> int | None:
    tid = _positive_int(part.get('teamId'))
    if tid is not None:
        return tid
    return _positive_int(game.get('teamId'))


def _extract_lane_from_pair(lane_raw: Any, role_raw: Any) -> str | None:
    lane_u = str(lane_raw or '').strip().upper()
    role_u = str(role_raw or '').strip().upper()
    if role_u in ('DUO_SUPPORT', 'SUPPORT', 'UTILITY'):
        return 'utility'
    if role_u in ('DUO_CARRY', 'CARRY'):
        return 'bottom'
    if lane_u in ('TOP', 'JUNGLE', 'MID', 'MIDDLE', 'UTILITY', 'SUPPORT'):
        return normalize_lane(lane_u)
    if lane_u == 'BOTTOM' and role_u == 'SOLO':
        return 'bottom'
    return None


def _extract_participant_lane(part: dict[str, Any]) -> str | None:
    """Extract canonical lane (`top`/`jungle`/`middle`/`bottom`/`utility`) from LCU participant payload."""
    for field in ('teamPosition', 'individualPosition', 'position'):
        norm = normalize_lane(part.get(field))
        if norm is not None:
            return norm
    timeline = part.get('timeline')
    if isinstance(timeline, dict):
        tl_lane = _extract_lane_from_pair(timeline.get('lane'), timeline.get('role'))
        if tl_lane is not None:
            return tl_lane
    return _extract_lane_from_pair(part.get('lane'), part.get('role'))


def _normalize_same_team_games(raw: Any) -> tuple[tuple[int, int], ...]:
    pairs: list[tuple[int, int]] = []
    seen_gids: set[int] = set()
    if isinstance(raw, dict):
        items = raw.items()
    elif isinstance(raw, (list, tuple, set, frozenset)):
        items = raw
    else:
        return ()
    for item in items:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        gid = _positive_int(item[0])
        tid = _positive_int(item[1])
        if gid is not None and tid is not None and gid not in seen_gids:
            seen_gids.add(gid)
            pairs.append((gid, tid))
    return tuple(pairs)


def parse_match_history_response(
    raw: Any,
    puuid: str,
    *,
    champion_id: int | None = None,
    summoner_id: int | None = None,
    ranked_queues: frozenset[int] = RANKED_QUEUES,
    max_recent: int = 20,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Filter local match history to recent ranked games and compute WR, champ WR, KDA, streak, and social metadata."""
    games_list: list[dict[str, Any]] = []
    if isinstance(raw, dict):
        outer = raw.get('games')
        if isinstance(outer, dict) and isinstance(outer.get('games'), list):
            games_list = [g for g in outer['games'] if isinstance(g, dict)]
        elif isinstance(outer, list):
            games_list = [g for g in outer if isinstance(g, dict)]
    elif isinstance(raw, list):
        games_list = [g for g in raw if isinstance(g, dict)]

    # Sort newest first by explicit gameEndTimestamp (if present) or gameCreation.
    def _sort_key(g: dict[str, Any]) -> tuple[int, int]:
        c_ms = _timestamp_ms(g.get('gameCreation')) or 0
        e_ms = _timestamp_ms(g.get('gameEndTimestamp'))
        return (e_ms if e_ms is not None else c_ms, c_ms)

    games_list.sort(key=_sort_key, reverse=True)

    ranked_records: list[dict[str, Any]] = []
    same_team_games: list[tuple[int, int]] = []
    seen_same_team_gids: set[int] = set()

    for game in games_list:
        qid_raw = game.get('queueId')
        if type(qid_raw) is int:
            qid: Any = qid_raw
        elif isinstance(qid_raw, str) and qid_raw.strip().isdigit():
            qid = int(qid_raw.strip())
        else:
            qid = qid_raw
        duration = game.get('gameDuration')
        part = _extract_participant(game, puuid, summoner_id=summoner_id)
        if not part:
            continue
        stats = part.get('stats') if isinstance(part.get('stats'), dict) else {}
        early_surrender = (
            stats.get('gameEndedInEarlySurrender') is True
            or part.get('gameEndedInEarlySurrender') is True
        )
        gid = _positive_int(game.get('gameId'))
        tid = _extract_participant_team_id(game, part)

        # Collect valid non-remake (gameId, teamId) pairs for in-memory premade detection (zero extra requests).
        if (
            len(same_team_games) < max_recent
            and qid not in _NON_STANDARD_TEAM_QUEUES
            and not early_surrender
            and not (isinstance(duration, (int, float)) and duration < PREMADE_REMAKE_MIN_DURATION_SEC)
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
        if isinstance(duration, (int, float)) and duration < REMAKE_MIN_DURATION_SEC:
            continue
        if early_surrender:
            continue
        win = stats.get('win')
        if not isinstance(win, bool):
            continue
        kills = int(stats.get('kills') or 0)
        deaths = int(stats.get('deaths') or 0)
        assists = int(stats.get('assists') or 0)
        cid = _positive_int(part.get('championId'))
        lane = _extract_participant_lane(part)

        creation_ms = _timestamp_ms(game.get('gameCreation'))
        end_ms = _timestamp_ms(game.get('gameEndTimestamp'))
        dur_f = float(duration) if isinstance(duration, (int, float)) and not isinstance(duration, bool) else None
        if end_ms is None and creation_ms is not None and dur_f is not None and dur_f > 0:
            end_ms = int(round(creation_ms + dur_f * 1000.0))

        gold_earned = max(0, int(stats.get('goldEarned') or 0))
        vision_score = max(0, int(stats.get('visionScore') or 0))
        dmg_to_champs = max(0, int(stats.get('totalDamageDealtToChampions') or 0))

        # Compute team share ratios only when multi-participant same-team stats are present.
        all_parts = game.get('participants') if isinstance(game.get('participants'), list) else []
        same_team_parts = [
            tp for tp in all_parts
            if isinstance(tp, dict) and tid is not None and _extract_participant_team_id(game, tp) == tid
        ]
        dmg_share: float | None = None
        kp: float | None = None
        gold_share: float | None = None
        dmg_per_gold: float | None = None
        vpm: float | None = None
        if len(same_team_parts) >= 2:
            team_dmg = sum(
                max(0, int((tp.get('stats') or {}).get('totalDamageDealtToChampions') or 0))
                for tp in same_team_parts
            )
            team_kills = sum(
                max(0, int((tp.get('stats') or {}).get('kills') or 0))
                for tp in same_team_parts
            )
            team_gold = sum(
                max(0, int((tp.get('stats') or {}).get('goldEarned') or 0))
                for tp in same_team_parts
            )
            if team_dmg > 0 and 'totalDamageDealtToChampions' in stats:
                dmg_share = round(min(1.0, dmg_to_champs / float(team_dmg)), 4)
            if team_kills > 0:
                kp = round(min(1.0, (max(0, kills) + max(0, assists)) / float(team_kills)), 4)
            if team_gold > 0 and gold_earned > 0:
                gold_share = round(min(1.0, gold_earned / float(team_gold)), 4)
            if dmg_share is not None and gold_share is not None and gold_share > 1e-6:
                dmg_per_gold = round(dmg_share / gold_share, 4)
        if dur_f is not None and dur_f > 0 and 'visionScore' in stats:
            vpm = round(vision_score / (dur_f / 60.0), 4)

        ranked_records.append({
            'win': win,
            'kills': max(0, kills),
            'deaths': max(0, deaths),
            'assists': max(0, assists),
            'championId': cid,
            'queueId': qid,
            'gameId': gid,
            'teamId': tid,
            'gameDuration': dur_f,
            'gameCreation': creation_ms,
            'gameEndTimestamp': end_ms,
            'lane': lane,
            'goldEarned': gold_earned,
            'visionScore': vision_score,
            'totalDamageDealtToChampions': dmg_to_champs,
            'teamDamagePercentage': dmg_share,
            'killParticipation': kp,
            'visionScorePerMinute': vpm,
            'teamGoldPercentage': gold_share,
            'dmgPerGold': dmg_per_gold,
            'wasSevereTransgressor': (
                stats.get('wasSevereTransgressor') is True or part.get('wasSevereTransgressor') is True
            ),
            'wasAfk': (stats.get('wasAfk') is True or part.get('wasAfk') is True),
        })

    return summarize_ranked_records(
        ranked_records,
        champion_id=champion_id,
        same_team_games=tuple(same_team_games),
        now_ms=now_ms,
    )


def _record_timestamps_ms(rec: dict[str, Any]) -> tuple[int | None, int | None, int | None]:
    """Return `(start_ms, end_ms, duration_ms)` derived safely from one ranked record."""
    start_ms = _timestamp_ms(rec.get('gameCreation'))
    end_ms = _timestamp_ms(rec.get('gameEndTimestamp'))
    dur = rec.get('gameDuration')
    dur_ms = (
        int(round(float(dur) * 1000.0))
        if isinstance(dur, (int, float)) and not isinstance(dur, bool) and dur > 0
        else None
    )
    if end_ms is None and start_ms is not None and dur_ms is not None:
        end_ms = start_ms + dur_ms
    if start_ms is None and end_ms is not None and dur_ms is not None:
        start_ms = max(0, end_ms - dur_ms)
    return start_ms, end_ms, dur_ms


def classify_player_tilt(
    records: list[dict[str, Any]] | None,
    *,
    now_ms: int | None = None,
    status: str = 'ok',
    is_bot: bool = False,
) -> str:
    """Strictly 3-layer tilt detector (`红温` or ''). Zero dependency on pings!

    Triggers ONLY when ALL 3 layers pass:
      1. Current consecutive loss streak >= 3 (strictly newest-first).
      2. Active rage-queueing right now: latest loss ended <= 3h ago AND gaps between the
         3 consecutive losses are each <= 30m (missing timestamps conservatively return '').
      3. At least 1 in-game breakdown signal across the 3 losses:
         - avg deaths >= 8.0 AND (>= 1.35 * overall avg deaths when sample >= 6, else >= 9.0);
         - OR 3-game KDA < 1.3 AND avg deaths >= 6.0;
         - OR any of the 3 games flagged `wasSevereTransgressor` or `wasAfk`.
    """
    if status in ('hidden', 'bot') or is_bot or not isinstance(records, list) or len(records) < 3:
        return ''

    valid_rows = [r for r in records if isinstance(r, dict) and isinstance(r.get('win'), bool)]
    if len(valid_rows) < 3:
        return ''

    # Sort newest-first when timestamps are present; preserve input order when absent.
    if any(_timestamp_ms(r.get('gameEndTimestamp')) is not None or _timestamp_ms(r.get('gameCreation')) is not None for r in valid_rows):
        indexed = list(enumerate(valid_rows))
        indexed.sort(
            key=lambda pair: (
                _timestamp_ms(pair[1].get('gameEndTimestamp')) or _timestamp_ms(pair[1].get('gameCreation')) or 0,
                _timestamp_ms(pair[1].get('gameCreation')) or 0,
                -pair[0],
            ),
            reverse=True,
        )
        ordered = [r for _, r in indexed]
    else:
        ordered = valid_rows

    # Layer 1: Current loss streak >= 3.
    loss_streak = 0
    for r in ordered:
        if r['win'] is False:
            loss_streak += 1
        else:
            break
    if loss_streak < 3:
        return ''

    recent3 = ordered[:3]

    # Layer 2: Actively tilt-queueing right now (strict timestamp requirements).
    ref_now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    times = [_record_timestamps_ms(r) for r in recent3]
    end0 = times[0][1]
    if end0 is None:
        return ''
    age_ms = ref_now_ms - end0
    if age_ms > TILT_RECENCY_MAX_MS or age_ms < -TILT_FUTURE_SKEW_MS:
        return ''

    for i in range(2):
        newer_start, _, _ = times[i]
        older_start, older_end, older_dur = times[i + 1]
        if newer_start is not None and older_end is not None:
            gap_ms = newer_start - older_end
        elif newer_start is not None and older_start is not None and older_dur is not None:
            gap_ms = (newer_start - older_start) - older_dur
        else:
            return ''
        if gap_ms > TILT_INTERGAME_MAX_MS or gap_ms < -600_000:
            return ''

    # Layer 3: In-game breakdown (at least 1).
    sum_k = sum(max(0, int(r.get('kills') or 0)) for r in recent3)
    sum_d = sum(max(0, int(r.get('deaths') or 0)) for r in recent3)
    sum_a = sum(max(0, int(r.get('assists') or 0)) for r in recent3)
    avg_d3 = sum_d / 3.0
    kda3 = (sum_k + sum_a) / float(max(1, sum_d))

    total_n = len(ordered)
    all_avg_d = sum(max(0, int(r.get('deaths') or 0)) for r in ordered) / float(total_n)

    death_spike = (
        avg_d3 >= 8.0
        and ((avg_d3 >= 1.35 * all_avg_d) if total_n >= 6 else (avg_d3 >= 9.0))
    )
    kda_collapse = kda3 < 1.3 and avg_d3 >= 6.0
    behavioral_flag = any(
        r.get('wasSevereTransgressor') is True or r.get('wasAfk') is True
        for r in recent3
    )
    if death_spike or kda_collapse or behavioral_flag:
        return '红温'
    return ''


def _mean_valid(values: list[float], *, ndigits: int = 4) -> float | None:
    if not values:
        return None
    return round(sum(values) / float(len(values)), ndigits)


def summarize_ranked_records(
    records: list[dict[str, Any]],
    *,
    champion_id: int | None = None,
    same_team_games: tuple[tuple[int, int], ...] | list[tuple[int, int]] | dict[int, int] | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Compute recent ranked WR, current-champion WR, avg KDA, streak, team-share analytics, tilt, and metadata."""
    if same_team_games is not None:
        norm_same_team = _normalize_same_team_games(same_team_games)
    else:
        derived_pairs: list[tuple[int, int]] = []
        for r in records:
            dur = r.get('gameDuration')
            if isinstance(dur, (int, float)) and dur < PREMADE_REMAKE_MIN_DURATION_SEC:
                continue
            gid = _positive_int(r.get('gameId'))
            tid = _positive_int(r.get('teamId'))
            if gid is not None and tid is not None:
                derived_pairs.append((gid, tid))
        norm_same_team = _normalize_same_team_games(derived_pairs)

    n = len(records)
    if n == 0:
        return {
            'recentGames': 0,
            'recentWins': 0,
            'recentWinRate': None,
            'avgKills': None,
            'avgDeaths': None,
            'avgAssists': None,
            'kda': None,
            'champGames': 0,
            'champWins': 0,
            'champWinRate': None,
            'streakKind': None,
            'streakCount': 0,
            'streakTag': '',
            'tiltTag': '',
            'teamShareGames': 0,
            'avgTeamDamageShare': None,
            'avgKillParticipation': None,
            'avgVisionPerMin': None,
            'avgTeamGoldShare': None,
            'avgDmgPerGold': None,
            'recentSameTeamGames': norm_same_team,
            'recentRoleCounts': {},
            'recentChampCounts': {},
            'records': [],
        }

    wins = sum(1 for r in records if r['win'])
    kills = sum(r['kills'] for r in records)
    deaths = sum(r['deaths'] for r in records)
    assists = sum(r['assists'] for r in records)
    kda = round((kills + assists) / max(1, deaths), 2)

    role_counts: dict[str, int] = {}
    champ_counts: dict[int, int] = {}
    dmg_shares: list[float] = []
    kps: list[float] = []
    vpms: list[float] = []
    gold_shares: list[float] = []
    dmg_per_golds: list[float] = []
    team_share_games = 0
    for r in records:
        lane = normalize_lane(r.get('lane'))
        if lane is not None:
            role_counts[lane] = role_counts.get(lane, 0) + 1
        rcid = r.get('championId')
        if type(rcid) is int and rcid > 0:
            champ_counts[rcid] = champ_counts.get(rcid, 0) + 1
        ds = _valid_float(r.get('teamDamagePercentage'), lo=0.0, hi=1.0)
        kp_v = _valid_float(r.get('killParticipation'), lo=0.0, hi=1.0)
        vpm_v = _valid_float(r.get('visionScorePerMinute'), lo=0.0)
        gs = _valid_float(r.get('teamGoldPercentage'), lo=0.0, hi=1.0)
        dpg = _valid_float(r.get('dmgPerGold'), lo=0.0)
        if dpg is None and ds is not None and gs is not None and gs > 1e-6:
            dpg = round(ds / gs, 4)
        if ds is not None:
            dmg_shares.append(ds)
        if kp_v is not None:
            kps.append(kp_v)
        if vpm_v is not None:
            vpms.append(vpm_v)
        if gs is not None:
            gold_shares.append(gs)
        if dpg is not None:
            dmg_per_golds.append(dpg)
        if ds is not None or kp_v is not None:
            team_share_games += 1

    champ_games = 0
    champ_wins = 0
    if type(champion_id) is int and champion_id > 0:
        champ_rows = [r for r in records if r.get('championId') == champion_id]
        champ_games = len(champ_rows)
        champ_wins = sum(1 for r in champ_rows if r['win'])

    first_win = records[0]['win']
    streak_count = 0
    for r in records:
        if r['win'] == first_win:
            streak_count += 1
        else:
            break
    streak_kind = 'win' if first_win else 'loss'
    streak_tag = ''
    if streak_count >= 3:
        streak_tag = f'{streak_count}连胜' if first_win else f'{streak_count}连败'

    tilt_tag = classify_player_tilt(records, now_ms=now_ms)

    return {
        'recentGames': n,
        'recentWins': wins,
        'recentWinRate': round(wins / n, 4),
        'avgKills': round(kills / n, 1),
        'avgDeaths': round(deaths / n, 1),
        'avgAssists': round(assists / n, 1),
        'kda': kda,
        'champGames': champ_games,
        'champWins': champ_wins,
        'champWinRate': round(champ_wins / champ_games, 4) if champ_games > 0 else None,
        'streakKind': streak_kind,
        'streakCount': streak_count,
        'streakTag': streak_tag,
        'tiltTag': tilt_tag,
        'teamShareGames': team_share_games,
        'avgTeamDamageShare': _mean_valid(dmg_shares, ndigits=4),
        'avgKillParticipation': _mean_valid(kps, ndigits=4),
        'avgVisionPerMin': _mean_valid(vpms, ndigits=3),
        'avgTeamGoldShare': _mean_valid(gold_shares, ndigits=4),
        'avgDmgPerGold': _mean_valid(dmg_per_golds, ndigits=4),
        'recentSameTeamGames': norm_same_team,
        'recentRoleCounts': role_counts,
        'recentChampCounts': champ_counts,
        'records': records,
    }


def _player_is_apex_tier(player: dict[str, Any] | None) -> bool:
    if not isinstance(player, dict):
        return False
    for key in ('primaryRank', 'solo', 'flex'):
        entry = player.get(key)
        if isinstance(entry, dict):
            tier = str(entry.get('tier') or '').upper()
            if tier in APEX_TIERS:
                return True
    tier_direct = str(player.get('tier') or '').upper()
    return tier_direct in APEX_TIERS


def _premade_label_for_size(size: int, *, queue_id: int | None = None) -> str:
    if size < 2:
        return ''
    if queue_id == RANKED_SOLO_QUEUE or size == 2:
        return '双排'
    if size == 3:
        return '3黑'
    if size == 4:
        return '车队'
    return '5黑'


def detect_team_premades(
    team_players: list[dict[str, Any]],
    *,
    queue_id: int | None = None,
) -> dict[int, dict[str, Any]]:
    """Pure in-memory team premade/duo detector using already-fetched `(gameId, teamId)` pairs.

    Anti-false-positive rules:
      - Only same-team players with `status != 'hidden'` and matching `(gameId, teamId)` are compared.
        Opposite-team encounters (`teamId` differs) and remakes (`< 300s`) are never counted.
      - Threshold: `>= 2` shared same-team games below Master; `>= 3` if either player is Master+.
      - Queue 420 (Solo/Duo): strictly caps parties at 2 via greedy highest-overlap disjoint matching.
      - Queue 440 (Flex) / other: connected components map to `双排` (2), `3黑` (3), `车队` (4), `5黑` (5).
      - Distinct groups within the same team get deterministic `groupId` (`1`, `2`, ...) ordered by lowest slot index.
    """
    if not isinstance(team_players, list) or len(team_players) < 2:
        return {}

    game_sets: dict[int, set[tuple[int, int]]] = {}
    apex_flags: dict[int, bool] = {}
    for idx, player in enumerate(team_players):
        if not isinstance(player, dict) or player.get('status') in ('hidden', 'bot') or player.get('isBot'):
            continue
        raw_games = player.get('recentSameTeamGames')
        if raw_games is None:
            raw_games = player.get('recent_same_team_games')
        pairs = _normalize_same_team_games(raw_games)
        if not pairs:
            continue
        game_sets[idx] = set(pairs)
        apex_flags[idx] = _player_is_apex_tier(player)

    valid_indices = sorted(game_sets.keys())
    if len(valid_indices) < 2:
        return {}

    adj: dict[int, set[int]] = {i: set() for i in valid_indices}
    edge_weights: dict[tuple[int, int], int] = {}
    for pos_a, i in enumerate(valid_indices):
        set_i = game_sets[i]
        apex_i = apex_flags[i]
        for j in valid_indices[pos_a + 1:]:
            shared = len(set_i & game_sets[j])
            threshold = 3 if (apex_i or apex_flags[j]) else 2
            if shared >= threshold:
                adj[i].add(j)
                adj[j].add(i)
                edge_weights[(i, j)] = shared

    if not edge_weights:
        return {}

    # Connected components with size >= 2
    visited: set[int] = set()
    components: list[list[int]] = []
    for node in valid_indices:
        if node in visited or not adj[node]:
            continue
        stack = [node]
        comp: list[int] = []
        visited.add(node)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for nb in adj[cur]:
                if nb not in visited:
                    visited.add(nb)
                    stack.append(nb)
        if len(comp) >= 2:
            components.append(sorted(comp))

    groups: list[tuple[list[int], int]] = []
    for comp in components:
        if queue_id == RANKED_SOLO_QUEUE and len(comp) > 2:
            # Solo/Duo hard cap: greedily match highest-overlap disjoint pairs.
            comp_set = set(comp)
            cand_edges = [
                (w, u, v)
                for (u, v), w in edge_weights.items()
                if u in comp_set and v in comp_set
            ]
            cand_edges.sort(key=lambda item: (-item[0], item[1], item[2]))
            used: set[int] = set()
            for w, u, v in cand_edges:
                if u in used or v in used:
                    continue
                used.add(u)
                used.add(v)
                groups.append(([u, v], w))
        else:
            comp_set = set(comp)
            max_shared = max(
                (w for (u, v), w in edge_weights.items() if u in comp_set and v in comp_set),
                default=2,
            )
            groups.append((comp, max_shared))

    groups.sort(key=lambda item: item[0][0])
    result: dict[int, dict[str, Any]] = {}
    for gid, (members, shared_cnt) in enumerate(groups, start=1):
        size = len(members)
        label = _premade_label_for_size(size, queue_id=queue_id)
        for member_idx in members:
            result[member_idx] = {
                'groupId': gid,
                'label': label,
                'size': size,
                'sharedGames': shared_cnt,
            }
    return result


def classify_player_archetype(
    player: dict[str, Any] | None = None,
    *,
    recent_ranked_games: int | None = None,
    current_champion_id: int | None = None,
    current_champ_games: int | None = None,
    current_champ_wr: float | None = None,
    current_lane: str | None = None,
    recent_role_counts: dict[str, int] | None = None,
) -> str | None:
    """Classify a single 2-character tactical archetype tag (`绝活` / `补位` / `首秀` / None).

    Strict priority: `绝活` > `补位` > `首秀`. Privacy-hidden or low-sample (< 8 games) accounts return None.
    """
    p = player if isinstance(player, dict) else {}
    if p.get('status') in ('hidden', 'bot') or p.get('isBot'):
        return None

    rg_raw = recent_ranked_games
    if rg_raw is None:
        rg_raw = p.get('recentGames') if p.get('recentGames') is not None else p.get('recent_ranked_games')
    rg = int(rg_raw) if isinstance(rg_raw, int) and not isinstance(rg_raw, bool) and rg_raw > 0 else 0
    if rg < 8:
        return None

    cid = _positive_int(current_champion_id if current_champion_id is not None else p.get('championId'))
    champ_counts = p.get('recentChampCounts') if isinstance(p.get('recentChampCounts'), dict) else {}
    if current_champ_games is not None:
        cg = max(0, int(current_champ_games))
        has_champ_context = True
    elif p.get('champGames') is not None:
        cg = max(0, int(p.get('champGames') or 0))
        has_champ_context = cid is not None or cg > 0
    elif cid is not None and champ_counts:
        cg = max(0, int(champ_counts.get(cid, 0) or 0))
        has_champ_context = True
    else:
        cg = 0
        has_champ_context = cid is not None

    cwr = current_champ_wr if current_champ_wr is not None else p.get('champWinRate')
    if not isinstance(cwr, (int, float)) or isinstance(cwr, bool):
        cwr = None

    # Priority 1: `绝活` (One-trick / main with solid recent winrate)
    if has_champ_context and cg > 0 and cwr is not None:
        share = cg / float(rg)
        if (
            (cg >= 5 and share >= 0.40 and cwr >= 0.50)
            or (cg >= 8 and cwr >= 0.50)
            or (cg >= 10 and share >= 0.60 and cwr >= 0.48)
        ):
            return '绝活'

    # Priority 2: `补(主玩位)` / `补位` (Autofill / off-role with authoritative lane known and >= 8 role-tagged games)
    lane = normalize_lane(current_lane if current_lane is not None else p.get('position'))
    raw_roles = recent_role_counts
    if raw_roles is None:
        raw_roles = p.get('recentRoleCounts')
        if not isinstance(raw_roles, dict):
            raw_roles = p.get('recent_role_counts')
    if lane is not None and isinstance(raw_roles, dict) and raw_roles:
        norm_roles: dict[str, int] = {}
        for k, v in raw_roles.items():
            lk = normalize_lane(k)
            if lk is not None and isinstance(v, int) and not isinstance(v, bool) and v > 0:
                norm_roles[lk] = norm_roles.get(lk, 0) + v
        role_total = sum(norm_roles.values())
        if role_total >= 8:
            lane_games = norm_roles.get(lane, 0)
            if lane_games == 0 or (rg >= 15 and lane_games <= 1 and cg == 0):
                other_roles = [
                    (cnt, r)
                    for r, cnt in norm_roles.items()
                    if r != lane and cnt > 0
                ]
                if other_roles:
                    other_roles.sort(
                        key=lambda item: (
                            -item[0],
                            CANONICAL_LANES.index(item[1]) if item[1] in CANONICAL_LANES else 99,
                        )
                    )
                    main_count, main_role = other_roles[0]
                    if (
                        main_count >= 4
                        and (main_count / float(role_total)) >= 0.35
                        and main_role in _ROLE_SHORT_ZH
                    ):
                        return f'补({_ROLE_SHORT_ZH[main_role]})'
                return '补位'

    # Priority 3: `首秀` (On-role or unknown-role player picking a champion with 0 recent ranked games)
    if has_champ_context and cg == 0:
        return '首秀'

    return None


def _player_effective_core_lane(player: dict[str, Any]) -> str | None:
    lane = normalize_lane(player.get('position'))
    if lane is not None:
        return lane
    raw_roles = player.get('recentRoleCounts')
    if not isinstance(raw_roles, dict):
        raw_roles = player.get('recent_role_counts')
    if isinstance(raw_roles, dict) and raw_roles:
        norm_roles: dict[str, int] = {}
        for k, v in raw_roles.items():
            lk = normalize_lane(k)
            if lk is not None and isinstance(v, int) and not isinstance(v, bool) and v > 0:
                norm_roles[lk] = norm_roles.get(lk, 0) + v
        if norm_roles:
            best = sorted(
                norm_roles.items(),
                key=lambda kv: (-kv[1], CANONICAL_LANES.index(kv[0]) if kv[0] in CANONICAL_LANES else 99),
            )[0][0]
            return best
    return None


def score_player_core(player: dict[str, Any] | None) -> float | None:
    """Role-calibrated carry/core evaluator (`核心`). Returns composite score if qualified, else None.

    Hard preconditions:
      - status == 'ok', not bot, and mutually exclusive with `tiltTag` (`红温`);
      - recentGames >= 10, recentWinRate >= 0.56, teamShareGames >= 6.
    Role-calibrated thresholds:
      - top / middle / bottom: kda >= 3.0 and (avg_dmg_share >= 0.26 or (avg_dmg_per_gold >= 1.15 and avg_kp >= 0.52))
      - jungle: kda >= 3.2 and avg_kp >= 0.62 and avg_dmg_share >= 0.20
      - utility: kda >= 3.5 and avg_kp >= 0.65 and avg_vision_per_min >= 1.8
    """
    if not isinstance(player, dict):
        return None
    if player.get('status') in ('hidden', 'bot') or player.get('status') != 'ok' or player.get('isBot'):
        return None
    if str(player.get('tiltTag') or '').strip():
        return None

    rg = player.get('recentGames')
    rwr = player.get('recentWinRate')
    tsg = player.get('teamShareGames')
    kda = player.get('kda')
    if not (isinstance(rg, int) and not isinstance(rg, bool) and rg >= CORE_MIN_RECENT_GAMES):
        return None
    if not (isinstance(rwr, (int, float)) and not isinstance(rwr, bool) and float(rwr) >= CORE_MIN_WIN_RATE):
        return None
    if not (isinstance(tsg, int) and not isinstance(tsg, bool) and tsg >= CORE_MIN_TEAM_SHARE_GAMES):
        return None
    if not (isinstance(kda, (int, float)) and not isinstance(kda, bool)):
        return None

    lane = _player_effective_core_lane(player)
    if lane is None:
        return None

    kda_f = float(kda)
    rwr_f = float(rwr)
    avg_dmg = _valid_float(player.get('avgTeamDamageShare'), lo=0.0, hi=1.0)
    avg_kp = _valid_float(player.get('avgKillParticipation'), lo=0.0, hi=1.0)
    avg_vpm = _valid_float(player.get('avgVisionPerMin'), lo=0.0)
    avg_dpg = _valid_float(player.get('avgDmgPerGold'), lo=0.0)

    qualified = False
    impact = 0.0
    if lane in ('top', 'middle', 'bottom'):
        high_dmg = avg_dmg is not None and avg_dmg >= 0.26
        efficient_carry = (
            avg_dpg is not None and avg_dpg >= 1.15
            and avg_kp is not None and avg_kp >= 0.52
        )
        if kda_f >= 3.0 and (high_dmg or efficient_carry):
            qualified = True
            impact = (avg_dmg or 0.0) * 4.0 + max(0.0, (avg_dpg or 1.0) - 1.0) * 1.5 + (avg_kp or 0.0)
    elif lane == 'jungle':
        if (
            kda_f >= 3.2
            and avg_kp is not None and avg_kp >= 0.62
            and avg_dmg is not None and avg_dmg >= 0.20
        ):
            qualified = True
            impact = avg_kp * 2.5 + avg_dmg * 3.0
    elif lane == 'utility':
        if (
            kda_f >= 3.5
            and avg_kp is not None and avg_kp >= 0.65
            and avg_vpm is not None and avg_vpm >= 1.8
        ):
            qualified = True
            impact = avg_kp * 2.5 + min(avg_vpm, 4.0) * 0.45

    if not qualified:
        return None
    return round((rwr_f - 0.50) * 10.0 + min(kda_f, 8.0) * 0.35 + impact, 4)


def assign_team_core_tags(team_players: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Assign `coreTag='核心'` to at most `CORE_MAX_PER_TEAM` (2) top-scoring players on a team."""
    if not team_players:
        return []
    scored: list[tuple[float, int]] = []
    for idx, player in enumerate(team_players):
        if not isinstance(player, dict):
            continue
        sc = score_player_core(player)
        if sc is not None:
            scored.append((sc, idx))
    scored.sort(key=lambda item: (-item[0], item[1]))
    winners = {idx for _, idx in scored[:CORE_MAX_PER_TEAM]}
    out: list[dict[str, Any]] = []
    for idx, player in enumerate(team_players):
        if not isinstance(player, dict):
            continue
        out.append({
            **player,
            'coreTag': '核心' if idx in winners else '',
        })
    return out


def annotate_team_social_and_archetype(
    team_players: list[dict[str, Any]],
    *,
    queue_id: int | None = None,
) -> list[dict[str, Any]]:
    """Return shallow copies of team players annotated with premade group, archetype, tilt, and team-capped core tags."""
    if not team_players:
        return []
    premades = detect_team_premades(team_players, queue_id=queue_id)
    out: list[dict[str, Any]] = []
    for idx, player in enumerate(team_players):
        if not isinstance(player, dict):
            continue
        pm = premades.get(idx)
        is_ok = player.get('status') == 'ok' and not player.get('isBot')
        arch = classify_player_archetype(player) if is_ok else None
        tilt = str(player.get('tiltTag') or '').strip() if is_ok else ''
        out.append({
            **player,
            'premadeGroupId': pm['groupId'] if pm else None,
            'premadeLabel': pm['label'] if pm else '',
            'premadeSize': pm['size'] if pm else 0,
            'archetypeTag': arch,
            'tiltTag': tilt,
        })
    return assign_team_core_tags(out)


def is_bot_player(
    member: dict[str, Any] | None,
    *,
    live_match: dict[str, Any] | None = None,
    allow_zero_id_heuristic: bool = False,
) -> bool:
    """Detect AI bot slots from LCU session / Live Client 2999 fields so zero LCU requests are ever sent for bots."""
    if isinstance(live_match, dict) and live_match.get('isBot') is True:
        return True
    if not isinstance(member, dict):
        return False
    if member.get('isBot') is True:
        return True
    if str(member.get('playerType') or '').strip().upper() == 'BOT':
        return True
    bot_diff = str(member.get('botDifficulty') or '').strip().upper()
    if bot_diff and bot_diff != 'NONE':
        return True
    has_valid_puuid = is_valid_puuid(member.get('puuid'))
    if member.get('botSkillLevel') is not None and not has_valid_puuid:
        return True
    if allow_zero_id_heuristic and not has_valid_puuid:
        raw_puuid = member.get('puuid')
        raw_sid = member.get('summonerId')
        has_pos_sid = type(raw_sid) is int and raw_sid > 0
        if not has_pos_sid and (raw_puuid in (None, '', _ZERO_PUUID) or raw_sid == 0):
            return True
    return False


def bot_player_stats(
    *,
    champion_id: int | None = None,
    slot: int | None = None,
    side: str | None = None,
    position: str | None = None,
) -> dict[str, Any]:
    """Clean placeholder record for AI bot players (zero LCU requests, zero social/archetype tags)."""
    out: dict[str, Any] = {
        'status': 'bot',
        'reason': 'bot',
        'isBot': True,
        'displayStatus': '人机',
        'puuid': None,
        'championId': champion_id,
        'slot': slot,
        'side': side,
        'isSelf': False,
        'primaryRank': None,
        'tierLabel': '人机',
        'solo': None,
        'flex': None,
        'recentGames': 0,
        'recentWins': 0,
        'recentWinRate': None,
        'kda': None,
        'avgKills': None,
        'avgDeaths': None,
        'avgAssists': None,
        'champGames': 0,
        'champWins': 0,
        'champWinRate': None,
        'streakKind': None,
        'streakCount': 0,
        'streakTag': '',
        'recentSameTeamGames': (),
        'recentRoleCounts': {},
        'recentChampCounts': {},
        'premadeGroupId': None,
        'premadeLabel': '',
        'premadeSize': 0,
        'archetypeTag': None,
        'tiltTag': '',
        'coreTag': '',
        'dataSource': 'none',
        'teamShareGames': 0,
        'avgTeamDamageShare': None,
        'avgKillParticipation': None,
        'avgVisionPerMin': None,
        'avgDmgPerGold': None,
        'historyPending': False,
        'historyStatus': None,
    }
    if position:
        out['position'] = position
    return out


def hidden_player_stats(
    *,
    puuid: str | None = None,
    champion_id: int | None = None,
    slot: int | None = None,
    side: str | None = None,
    is_self: bool = False,
    reason: str = 'hidden',
    position: str | None = None,
    history_pending: bool = False,
    history_status: int | None = None,
    data_source: str = 'none',
) -> dict[str, Any]:
    """Graceful degraded stats record when profile is private, 403/404/429, or empty."""
    out: dict[str, Any] = {
        'status': 'hidden',
        'reason': reason,
        'displayStatus': '隐藏/暂无',
        'puuid': puuid,
        'championId': champion_id,
        'slot': slot,
        'side': side,
        'isSelf': is_self,
        'primaryRank': None,
        'tierLabel': '隐藏/暂无',
        'solo': None,
        'flex': None,
        'recentGames': 0,
        'recentWins': 0,
        'recentWinRate': None,
        'kda': None,
        'avgKills': None,
        'avgDeaths': None,
        'avgAssists': None,
        'champGames': 0,
        'champWins': 0,
        'champWinRate': None,
        'streakKind': None,
        'streakCount': 0,
        'streakTag': '',
        'recentSameTeamGames': (),
        'recentRoleCounts': {},
        'recentChampCounts': {},
        'premadeGroupId': None,
        'premadeLabel': '',
        'premadeSize': 0,
        'archetypeTag': None,
        'tiltTag': '',
        'coreTag': '',
        'dataSource': data_source,
        'teamShareGames': 0,
        'avgTeamDamageShare': None,
        'avgKillParticipation': None,
        'avgVisionPerMin': None,
        'avgDmgPerGold': None,
        'historyPending': bool(history_pending),
        'historyStatus': history_status,
    }
    if position:
        out['position'] = position
    return out


def attach_live_item_gold(
    team_one: list[dict[str, Any]],
    team_two: list[dict[str, Any]],
    *,
    live_playerlist: list[dict[str, Any]] | None = None,
    item_gold: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
    """Attach live 2999 visible equipment gold onto every player record regardless of ranked status.

    Never skips or zeroes out `hidden`, `unavailable`, `error`, `loading`, or `bot` players.
    Returns shallow copies `(new_team_one, new_team_two, gold_summary)`.
    """
    summary = item_gold if isinstance(item_gold, dict) else None
    if summary is None and isinstance(live_playerlist, list) and live_playerlist:
        from ranked_insights import compute_live_teams_item_gold
        summary = compute_live_teams_item_gold(live_playerlist)
    if not isinstance(summary, dict):
        return list(team_one or ()), list(team_two or ()), None

    by_tc = summary.get('byTeamChampion') if isinstance(summary.get('byTeamChampion'), dict) else {}
    by_c = summary.get('byChampionId') if isinstance(summary.get('byChampionId'), dict) else {}
    by_tp = summary.get('byTeamPosition') if isinstance(summary.get('byTeamPosition'), dict) else {}
    cnt_tc = summary.get('itemCountByTeamChampion') if isinstance(summary.get('itemCountByTeamChampion'), dict) else {}
    cnt_c = summary.get('itemCountByChampionId') if isinstance(summary.get('itemCountByChampionId'), dict) else {}

    def _enrich_side(rows: list[dict[str, Any]], team_key: str) -> list[dict[str, Any]]:
        out_rows: list[dict[str, Any]] = []
        for row in rows or ():
            if row is None:
                out_rows.append(None)  # Preserve explicit 5-slot alignment placeholders
                continue
            if not isinstance(row, dict):
                continue
            cid = _positive_int(row.get('championId'))
            gold: int | None = None
            item_cnt: int | None = None
            if cid is not None:
                if (team_key, cid) in by_tc:
                    gold = int(by_tc[(team_key, cid)])
                elif cid in by_c:
                    gold = int(by_c[cid])
                if (team_key, cid) in cnt_tc:
                    item_cnt = int(cnt_tc[(team_key, cid)])
                elif cid in cnt_c:
                    item_cnt = int(cnt_c[cid])
            if gold is None:
                pos = normalize_lane(row.get('position'))
                if pos and (team_key, pos) in by_tp:
                    gold = int(by_tp[(team_key, pos)])
            if gold is not None or item_cnt is not None:
                updated = dict(row)
                if gold is not None:
                    updated['itemGold'] = gold
                if item_cnt is not None:
                    updated['itemCount'] = item_cnt
                out_rows.append(updated)
            else:
                out_rows.append(row)
        return out_rows

    return _enrich_side(team_one, 'ORDER'), _enrich_side(team_two, 'CHAOS'), summary


def extract_champ_select_teammates(
    session: dict[str, Any] | None,
    *,
    queue_id: int | None = None,
) -> dict[str, Any]:
    """Extract public non-anonymous teammate identifiers from `/lol-champ-select/v1/session`.

    Orders teammates by real client visual 1-5 pick order (`order_bp_team_members`) so
    left-wing stats always align 1:1 with `parse_bp_session()['myTeam']` after pick-order swaps.
    Dynamically respects ChampSelect anonymity based solely on read-only LCU fields:
    when all non-self teammates are `HIDDEN` or lack valid `puuid` and `summonerId`,
    returns `anonymous=True, players=[]` (zero lookups). For partially hidden lobbies,
    hidden non-self slots have their identifiers cleared so they trigger zero lookups.
    """
    if is_champ_select_anonymous(session, queue_id=queue_id):
        return {'anonymous': True, 'queueId': queue_id, 'players': []}
    if not isinstance(session, dict):
        return {'anonymous': False, 'queueId': queue_id, 'players': []}

    local_cell = session.get('localPlayerCellId')
    actions = session.get('actions') if isinstance(session.get('actions'), list) else None
    players: list[dict[str, Any]] = []
    for idx, member in order_bp_team_members(session.get('myTeam'), actions):
        cell_id = member.get('cellId') if type(member.get('cellId')) is int else None
        is_self = type(local_cell) is int and cell_id == local_cell
        is_hidden = not is_self and str(member.get('nameVisibilityType') or '').upper() == 'HIDDEN'
        is_bot = (not is_self) and is_bot_player(member, allow_zero_id_heuristic=not is_hidden and queue_id not in RANKED_QUEUES)
        puuid = None if (is_hidden or is_bot) else (member.get('puuid') if is_valid_puuid(member.get('puuid')) else None)
        sid = member.get('summonerId')
        summoner_id = None if (is_hidden or is_bot) else (sid if type(sid) is int and sid > 0 else None)
        cid = member.get('championId')
        champ_id = cid if type(cid) is int and cid > 0 else None
        assigned = normalize_lane(member.get('assignedPosition'))
        row: dict[str, Any] = {
            'slot': idx,
            'side': 'allies',
            'cellId': cell_id,
            'puuid': puuid,
            'summonerId': summoner_id,
            'championId': champ_id,
            'isSelf': is_self,
            'isBot': is_bot,
        }
        if assigned is not None:
            row['position'] = assigned
        players.append(row)
    return {'anonymous': False, 'queueId': queue_id, 'players': players}


def _live_row_champion_id(lp: dict[str, Any], champion_key_fn: Any = None) -> int | None:
    lcid = lp.get('championId') if type(lp.get('championId')) is int and lp['championId'] > 0 else None
    if lcid is None and champion_key_fn is not None:
        lcid = champion_key_fn(lp)[2]
    return lcid if type(lcid) is int and lcid > 0 else None


def extract_gameflow_players(
    session: dict[str, Any] | None,
    *,
    live_playerlist: list[dict[str, Any]] | None = None,
    self_puuid: str | None = None,
    self_champion_id: int | None = None,
) -> dict[str, Any]:
    """Extract all 10 players from `/lol-gameflow/v1/session` (+ optional 2999 playerlist).

    Authoritative lane priority per player:
      1. Live 2999 `playerlist[].position` (matched by riotId/summonerName or (team, championId) or (team, position))
      2. Gameflow `selectedPosition` / `assignedPosition`

    Always supplements any player omitted by `gameflow/session` (e.g. streamer mode / privacy /
    Practice Tool / Custom / WeGame LCU delay) from `live_playerlist` using `(team, championId)`
    and `(team, position)` — NEVER deduplicating on empty/None `puuid`.
    """
    meta = queue_metadata(session)
    game_data = session.get('gameData') if isinstance(session, dict) and isinstance(session.get('gameData'), dict) else {}

    # Index LCU gameData.playerChampionSelections by puuid -> unique summonerInternalName -> unique summonerName -> unique championId
    # Cross-checking known championId prevents duplicate-name players from stealing another champion's summoner spells.
    sel_by_puuid: dict[str, dict[str, Any]] = {}
    sel_by_internal_raw: dict[str, list[dict[str, Any]]] = {}
    sel_by_name_raw: dict[str, list[dict[str, Any]]] = {}
    sel_by_cid_raw: dict[int, list[dict[str, Any]]] = {}
    raw_selections = game_data.get('playerChampionSelections')
    if isinstance(raw_selections, list):
        for sel in raw_selections:
            if not isinstance(sel, dict):
                continue
            sp = sel.get('puuid')
            if is_valid_puuid(sp):
                sel_by_puuid[sp.strip().lower()] = sel
            ival = sel.get('summonerInternalName')
            if isinstance(ival, str) and ival.strip():
                sel_by_internal_raw.setdefault(ival.strip().lower(), []).append(sel)
            nval = sel.get('summonerName')
            if isinstance(nval, str) and nval.strip():
                sel_by_name_raw.setdefault(nval.strip().lower(), []).append(sel)
            scid = _positive_int(sel.get('championId'))
            if scid is not None:
                sel_by_cid_raw.setdefault(scid, []).append(sel)
    sel_by_unique_internal: dict[str, dict[str, Any]] = {
        k: items[0] for k, items in sel_by_internal_raw.items() if len(items) == 1
    }
    sel_by_unique_name: dict[str, dict[str, Any]] = {
        k: items[0] for k, items in sel_by_name_raw.items() if len(items) == 1
    }
    sel_by_unique_cid: dict[int, dict[str, Any]] = {
        cid_k: items[0] for cid_k, items in sel_by_cid_raw.items() if len(items) == 1
    }

    def _sel_champ_compatible(sel: dict[str, Any] | None, member_cid: int | None) -> bool:
        if not isinstance(sel, dict):
            return False
        scid = _positive_int(sel.get('championId'))
        if member_cid is not None and scid is not None and scid != member_cid:
            return False
        return True

    # Index liveclientdata/playerlist by unique riotId/summonerName, (team, championId), and (team, position).
    live_entries: list[dict[str, Any]] = []
    live_by_riot_raw: dict[str, list[int]] = {}
    live_by_team_champ: dict[tuple[str, int], int] = {}
    live_by_team_pos_raw: dict[tuple[str, str], list[int]] = {}
    live_champ_counts: dict[int, int] = {}
    live_by_champ: dict[int, int] = {}
    try:
        from game_states import _champion_key
    except Exception:
        _champion_key = None
    if isinstance(live_playerlist, list):
        for p in live_playerlist:
            if not isinstance(p, dict):
                continue
            l_idx = len(live_entries)
            live_entries.append(p)
            seen_keys: set[str] = set()
            for key in ('riotId', 'summonerName'):
                val = p.get(key)
                if isinstance(val, str) and val.strip():
                    k_norm = val.strip().casefold()
                    if k_norm not in seen_keys:
                        seen_keys.add(k_norm)
                        live_by_riot_raw.setdefault(k_norm, []).append(l_idx)
            gn, tl = p.get('riotIdGameName'), p.get('riotIdTagLine')
            if isinstance(gn, str) and isinstance(tl, str) and gn.strip() and tl.strip():
                k_norm = f'{gn.strip()}#{tl.strip()}'.casefold()
                if k_norm not in seen_keys:
                    seen_keys.add(k_norm)
                    live_by_riot_raw.setdefault(k_norm, []).append(l_idx)
            cid_live = _live_row_champion_id(p, _champion_key)
            team_u = str(p.get('team') or '').upper()
            if cid_live is not None:
                if team_u in ('ORDER', 'CHAOS'):
                    live_by_team_champ[(team_u, cid_live)] = l_idx
                live_champ_counts[cid_live] = live_champ_counts.get(cid_live, 0) + 1
                live_by_champ[cid_live] = l_idx
            pos_live = normalize_lane(p.get('position'))
            if team_u in ('ORDER', 'CHAOS') and pos_live:
                live_by_team_pos_raw.setdefault((team_u, pos_live), []).append(l_idx)
    live_by_riot: dict[str, int] = {k: idxs[0] for k, idxs in live_by_riot_raw.items() if len(idxs) == 1}
    live_by_team_pos = {k: idxs[0] for k, idxs in live_by_team_pos_raw.items() if len(idxs) == 1}

    if not isinstance(session, dict) and not live_entries:
        return {'queueId': None, 'isRanked': False, 'teamOne': [], 'teamTwo': [], 'players': []}

    matched_live_indices: set[int] = set()

    def _parse_side(raw_team: Any, side_name: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        if not isinstance(raw_team, list):
            return rows
        expected_live_team = 'ORDER' if side_name == 'teamOne' else 'CHAOS'
        allow_bot_heuristic = not meta['isRanked']
        for idx, member in enumerate(raw_team[:5]):
            if not isinstance(member, dict):
                continue
            cid = member.get('championId')
            champ_id = cid if type(cid) is int and cid > 0 else None
            gf_pos = normalize_lane(member.get('selectedPosition') or member.get('assignedPosition'))
            riot_candidates = []
            for key in ('riotId', 'summonerName'):
                val = member.get(key)
                if isinstance(val, str) and val.strip():
                    riot_candidates.append(val.strip().casefold())
            gn, tl = member.get('riotIdGameName'), member.get('riotIdTagLine')
            if isinstance(gn, str) and isinstance(tl, str) and gn.strip() and tl.strip():
                riot_candidates.append(f'{gn.strip()}#{tl.strip()}'.casefold())
            live_idx = None
            for rk in riot_candidates:
                cand_idx = live_by_riot.get(rk)
                if cand_idx is None or cand_idx in matched_live_indices:
                    continue
                cand_row = live_entries[cand_idx]
                cand_cid = _live_row_champion_id(cand_row, _champion_key)
                cand_team = str(cand_row.get('team') or '').upper()
                if champ_id is not None and cand_cid is not None and cand_cid != champ_id:
                    continue
                if cand_team in ('ORDER', 'CHAOS') and cand_team != expected_live_team:
                    continue
                live_idx = cand_idx
                break
            if live_idx is None and champ_id is not None:
                cand_idx = live_by_team_champ.get((expected_live_team, champ_id))
                if cand_idx is not None and cand_idx not in matched_live_indices:
                    live_idx = cand_idx
            if live_idx is None and champ_id is not None and live_champ_counts.get(champ_id) == 1:
                cand_idx = live_by_champ.get(champ_id)
                if cand_idx is not None and cand_idx not in matched_live_indices:
                    live_idx = cand_idx
            if live_idx is None and gf_pos is not None:
                cand_idx = live_by_team_pos.get((expected_live_team, gf_pos))
                if cand_idx is not None and cand_idx not in matched_live_indices:
                    cand_cid = _live_row_champion_id(live_entries[cand_idx], _champion_key)
                    if champ_id is None or cand_cid is None or cand_cid == champ_id:
                        live_idx = cand_idx
            live_match = live_entries[live_idx] if live_idx is not None else None
            if live_idx is not None:
                matched_live_indices.add(live_idx)
            if champ_id is None and isinstance(live_match, dict):
                champ_id = _live_row_champion_id(live_match, _champion_key)
            is_bot = is_bot_player(
                member,
                live_match=live_match,
                allow_zero_id_heuristic=allow_bot_heuristic,
            )
            puuid = None if is_bot else (member.get('puuid') if is_valid_puuid(member.get('puuid')) else None)
            sid = member.get('summonerId')
            summoner_id = None if is_bot else (sid if type(sid) is int and sid > 0 else None)
            is_self = (not is_bot) and bool(
                (self_puuid and puuid == self_puuid)
                or (self_champion_id and champ_id == self_champion_id and not self_puuid)
            )
            live_pos = normalize_lane(live_match.get('position')) if isinstance(live_match, dict) else None
            position = live_pos or gf_pos
            s1 = _positive_int(member.get('spell1Id'))
            s2 = _positive_int(member.get('spell2Id'))
            if s1 is None or s2 is None:
                sel_match: dict[str, Any] | None = None
                if puuid and puuid.strip().lower() in sel_by_puuid:
                    cand_sel = sel_by_puuid[puuid.strip().lower()]
                    if _sel_champ_compatible(cand_sel, champ_id):
                        sel_match = cand_sel
                if sel_match is None:
                    ival = member.get('summonerInternalName')
                    if isinstance(ival, str) and ival.strip():
                        cand_sel = sel_by_unique_internal.get(ival.strip().lower())
                        if _sel_champ_compatible(cand_sel, champ_id):
                            sel_match = cand_sel
                if sel_match is None:
                    nval = member.get('summonerName')
                    if isinstance(nval, str) and nval.strip():
                        cand_sel = sel_by_unique_name.get(nval.strip().lower())
                        if _sel_champ_compatible(cand_sel, champ_id):
                            sel_match = cand_sel
                if sel_match is None and champ_id is not None:
                    sel_match = sel_by_unique_cid.get(champ_id)
                if isinstance(sel_match, dict):
                    # Fill only missing slots from THIS single matched selection; never splice across players.
                    if s1 is None:
                        s1 = _positive_int(sel_match.get('spell1Id'))
                    if s2 is None:
                        s2 = _positive_int(sel_match.get('spell2Id'))
            live_spells = live_match.get('summonerSpells') if isinstance(live_match, dict) and isinstance(live_match.get('summonerSpells'), dict) else None
            row_entry: dict[str, Any] = {
                'slot': idx,
                'side': side_name,
                'puuid': puuid,
                'summonerId': summoner_id,
                'championId': champ_id,
                'position': position,
                'positionSource': 'live_2999' if live_pos else ('gameflow' if gf_pos else None),
                'isSelf': is_self,
                'isBot': is_bot,
                'liveMatched': live_match is not None,
            }
            if s1 is not None:
                row_entry['spell1Id'] = s1
            if s2 is not None:
                row_entry['spell2Id'] = s2
            if live_spells is not None:
                row_entry['summonerSpells'] = live_spells
            rows.append(row_entry)
        return rows

    team_one = _parse_side(game_data.get('teamOne'), 'teamOne')
    team_two = _parse_side(game_data.get('teamTwo'), 'teamTwo')

    # Always supplement any missing players (streamer mode / omitted by gameflow / Practice / Custom)
    # from 2999 live_playerlist by (team, championId) / (team, position). Never dedupe on empty puuid!
    if live_entries:
        human_count = sum(1 for lp in live_entries if lp.get('isBot') is not True)
        for side_name, live_team, target_rows in (('teamOne', 'ORDER', team_one), ('teamTwo', 'CHAOS', team_two)):
            existing_cids = {r.get('championId') for r in target_rows if _positive_int(r.get('championId'))}
            for l_idx, lp in enumerate(live_entries):
                if len(target_rows) >= 5:
                    break
                if l_idx in matched_live_indices:
                    continue
                if str(lp.get('team') or '').upper() != live_team:
                    continue
                lcid = _live_row_champion_id(lp, _champion_key)
                if not lcid or lcid in existing_cids:
                    continue
                existing_cids.add(lcid)
                matched_live_indices.add(l_idx)
                l_is_bot = bool(lp.get('isBot') is True)
                l_pos = normalize_lane(lp.get('position'))
                l_is_self = (not l_is_bot) and bool(
                    (self_champion_id and lcid == self_champion_id)
                    or (self_champion_id is None and human_count == 1 and not any(r.get('isSelf') for r in target_rows))
                )
                l_spells = lp.get('summonerSpells') if isinstance(lp.get('summonerSpells'), dict) else None
                sup_row: dict[str, Any] = {
                    'slot': len(target_rows),
                    'side': side_name,
                    'puuid': None,
                    'summonerId': None,
                    'championId': lcid,
                    'position': l_pos,
                    'positionSource': 'live_2999' if l_pos else None,
                    'isSelf': l_is_self,
                    'isBot': l_is_bot,
                    'liveMatched': True,
                }
                if l_spells is not None:
                    sup_row['summonerSpells'] = l_spells
                sel_sup = sel_by_unique_cid.get(lcid)
                if isinstance(sel_sup, dict):
                    sup_s1 = _positive_int(sel_sup.get('spell1Id'))
                    sup_s2 = _positive_int(sel_sup.get('spell2Id'))
                    if sup_s1 is not None:
                        sup_row['spell1Id'] = sup_s1
                    if sup_s2 is not None:
                        sup_row['spell2Id'] = sup_s2
                target_rows.append(sup_row)

    return {
        'queueId': meta['queueId'],
        'isRanked': meta['isRanked'],
        'isCustomGame': meta['isCustomGame'],
        'mapId': meta['mapId'],
        'gameMode': meta['gameMode'],
        'teamOne': team_one,
        'teamTwo': team_two,
        'players': team_one + team_two,
    }


def supplement_teams_from_live_playerlist(
    team_one: list[dict[str, Any]],
    team_two: list[dict[str, Any]],
    live_playerlist: list[dict[str, Any]] | None,
    *,
    self_champion_id: int | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Merge any 2999 live players missing from cached `team_one`/`team_two` (e.g. streamer mode omitted in gameflow).

    Creates complete `hidden_player_stats` (or `bot_player_stats`) placeholders carrying authentic
    `championId`, `position`, and `summonerSpells`. Never deduplicates by empty/None `puuid`.
    """
    t1 = [dict(r) for r in (team_one or ()) if isinstance(r, dict)]
    t2 = [dict(r) for r in (team_two or ()) if isinstance(r, dict)]
    if not isinstance(live_playerlist, list) or not live_playerlist:
        return t1, t2

    try:
        from game_states import _champion_key
    except Exception:
        _champion_key = None

    for side_name, live_team, target_rows in (('teamOne', 'ORDER', t1), ('teamTwo', 'CHAOS', t2)):
        existing_cids = {
            _positive_int(r.get('championId'))
            for r in target_rows
            if _positive_int(r.get('championId')) is not None
        }
        # Also fill championId/position onto any placeholder row whose championId was None.
        for lp in live_playerlist:
            if not isinstance(lp, dict):
                continue
            if str(lp.get('team') or '').upper() != live_team:
                continue
            lcid = _live_row_champion_id(lp, _champion_key)
            if lcid is None or lcid in existing_cids:
                continue
            l_pos = normalize_lane(lp.get('position'))
            l_spells = lp.get('summonerSpells') if isinstance(lp.get('summonerSpells'), dict) else None
            patched_existing = False
            for r in target_rows:
                if _positive_int(r.get('championId')) is None:
                    r_pos = normalize_lane(r.get('position'))
                    if r_pos is None or l_pos is None or r_pos == l_pos:
                        r['championId'] = lcid
                        if l_pos:
                            r['position'] = l_pos
                            r['positionSource'] = 'live_2999'
                        if l_spells is not None and 'summonerSpells' not in r:
                            r['summonerSpells'] = l_spells
                        existing_cids.add(lcid)
                        patched_existing = True
                        break
            if patched_existing or len(target_rows) >= 5:
                continue
            existing_cids.add(lcid)
            l_is_bot = bool(lp.get('isBot') is True)
            if l_is_bot:
                row = bot_player_stats(
                    champion_id=lcid,
                    slot=len(target_rows),
                    side=side_name,
                    position=l_pos,
                )
            else:
                row = hidden_player_stats(
                    puuid=None,
                    champion_id=lcid,
                    slot=len(target_rows),
                    side=side_name,
                    is_self=bool(self_champion_id and lcid == self_champion_id),
                    reason='live_supplement',
                    position=l_pos,
                )
            if l_pos:
                row['positionSource'] = 'live_2999'
            if l_spells is not None:
                row['summonerSpells'] = l_spells
            target_rows.append(row)

    return t1, t2


def supplement_teams_from_loading_roster(
    team_one: list[dict[str, Any]],
    team_two: list[dict[str, Any]],
    loading_roster: dict[str, Any] | None,
    *,
    my_team: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Supplement missing players on loading screen from `loadingRoster` (`allies`/`enemies` + lanes)."""
    t1 = [dict(r) for r in (team_one or ()) if isinstance(r, dict)]
    t2 = [dict(r) for r in (team_two or ()) if isinstance(r, dict)]
    if not isinstance(loading_roster, dict):
        return t1, t2

    sides_spec: list[tuple[str, list[dict[str, Any]], list[Any], dict[Any, Any]]] = []
    if my_team in ('teamOne', 'ORDER'):
        sides_spec = [
            ('teamOne', t1, list(loading_roster.get('allies') or ()), loading_roster.get('allyLanes') or {}),
            ('teamTwo', t2, list(loading_roster.get('enemies') or ()), loading_roster.get('enemyLanes') or {}),
        ]
    elif my_team in ('teamTwo', 'CHAOS'):
        sides_spec = [
            ('teamOne', t1, list(loading_roster.get('enemies') or ()), loading_roster.get('enemyLanes') or {}),
            ('teamTwo', t2, list(loading_roster.get('allies') or ()), loading_roster.get('allyLanes') or {}),
        ]
    else:
        card_rows = loading_roster.get('cardRows')
        if isinstance(card_rows, list) and len(card_rows) == 2:
            sides_spec = [
                ('teamOne', t1, list(card_rows[0] or ()), {}),
                ('teamTwo', t2, list(card_rows[1] or ()), {}),
            ]

    for side_name, target_rows, cids, lane_map in sides_spec:
        if not cids:
            continue
        existing_cids = {
            _positive_int(r.get('championId'))
            for r in target_rows
            if _positive_int(r.get('championId')) is not None
        }
        norm_lmap: dict[int, str] = {}
        if isinstance(lane_map, dict):
            for k, v in lane_map.items():
                ck = _positive_int(k)
                lv = normalize_lane(v)
                if ck is not None and lv is not None:
                    norm_lmap[ck] = lv
        for idx, raw_cid in enumerate(cids[:5]):
            cid = _positive_int(raw_cid)
            if cid is None or cid in existing_cids or len(target_rows) >= 5:
                continue
            existing_cids.add(cid)
            pos = norm_lmap.get(cid)
            target_rows.append(
                hidden_player_stats(
                    puuid=None,
                    champion_id=cid,
                    slot=idx,
                    side=side_name,
                    reason='roster_supplement',
                    position=pos,
                )
            )

    return t1, t2


class LocalRankedClient:
    """Throttled, cached, strictly read-only local LCU + Live Client ranked stats client."""

    def __init__(
        self,
        *,
        port_token_fn: Callable[[], tuple[str, str] | None] | None = None,
        opener: Any | None = None,
        max_workers: int = DEFAULT_MAX_WORKERS,
        success_ttl: float = DEFAULT_SUCCESS_TTL,
        negative_ttl: float = DEFAULT_NEGATIVE_TTL,
        history_denied_ttl: float = DEFAULT_HISTORY_DENIED_TTL,
        jitter_range: tuple[float, float] = (0.02, 0.06),
        backoff_base: float = DEFAULT_BACKOFF_BASE,
        backoff_max: float = DEFAULT_BACKOFF_MAX,
        timeout: float = DEFAULT_TIMEOUT,
        match_history_timeout: float = DEFAULT_MATCH_HISTORY_TIMEOUT,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        log_fn: Callable[[str], None] | None = None,
        sgp_client: Any | None = None,
        sgp_enabled: bool | Callable[[], bool] | None = None,
        wall_clock_ms: Callable[[], int] | None = None,
    ):
        self._port_token_fn = port_token_fn
        self._owns_opener = False
        self._opener = opener if opener is not None else _LOCAL_OPENER
        # Enforce concurrency cap strictly within [1, 4] (default 3; 1 for background ledger isolation).
        self.max_workers = max(1, min(4, int(max_workers)))
        self.success_ttl = float(success_ttl)
        self.negative_ttl = float(negative_ttl)
        self.history_denied_ttl = float(history_denied_ttl)
        self.jitter_range = (max(0.0, float(jitter_range[0])), max(0.0, float(jitter_range[1])))
        self.backoff_base = float(backoff_base)
        self.backoff_max = float(backoff_max)
        self.timeout = float(timeout)
        self.match_history_timeout = max(self.timeout, float(match_history_timeout))
        self._clock = clock
        self._sleep = sleep
        self.log_fn = log_fn
        self._wall_clock_ms = wall_clock_ms
        self._sgp_client = sgp_client
        if sgp_client is not None:
            self._sgp_enabled: bool | Callable[[], bool] = True if sgp_enabled is None else sgp_enabled
        elif sgp_enabled is not None:
            self._sgp_enabled = sgp_enabled
        else:
            self._sgp_enabled = False

        self._lock = threading.Lock()
        self._cred_lock = threading.RLock()
        self._last_rediscover: float = float('-inf')
        self.rediscover_interval: float = 5.0
        self._semaphore = threading.Semaphore(self.max_workers)
        # Account-level rank cache (puuid -> ...) plus queue-partitioned history cache
        # keyed by (platform, puuid, source, queue_tag) so 420 and 440 recent match records never bleed.
        self._history_cache: OrderedDict[tuple[str, str, str, str], tuple[Any, ...]] = OrderedDict()
        self._history_cache_max: int = DEFAULT_PUUID_CACHE_MAX * 2
        history_ref = self._history_cache

        class _SyncedPuuidCache(OrderedDict):
            def clear(self_inner) -> None:
                super().clear()
                history_ref.clear()

        self._puuid_cache: OrderedDict[str, tuple[Any, ...]] = _SyncedPuuidCache()
        self._puuid_cache_max: int = DEFAULT_PUUID_CACHE_MAX
        # Transient rank-only store for players whose match-history failed transiently (never poisons _puuid_cache).
        # puuid -> (ranked_dict, summoner_id)
        self._partial_ranked: dict[str, tuple[dict[str, dict[str, Any]], int | None]] = {}
        # summonerId -> (expires_at, puuid_or_none)
        self._sid_cache: OrderedDict[int, tuple[float, str | None]] = OrderedDict()
        self._sid_cache_max: int = DEFAULT_SID_CACHE_MAX
        self._batch_pool: ThreadPoolExecutor | None = None
        self._closed: bool = False
        self._backoff_until: float = 0.0
        self._consecutive_429: int = 0
        self._consecutive_timeouts: int = 0
        self._last_live_playerlist: list[dict[str, Any]] | None = None
        self._last_creds: tuple[str, str] | None = None

    def _get_batch_pool(self) -> ThreadPoolExecutor:
        with self._lock:
            if self._batch_pool is None:
                self._batch_pool = ThreadPoolExecutor(
                    max_workers=self.max_workers,
                    thread_name_prefix='ranked-stats',
                )
            return self._batch_pool

    def _put_puuid_cache(self, puuid: str, entry: tuple[Any, ...]) -> None:
        now = self._clock()
        with self._lock:
            expired = [k for k, v in self._puuid_cache.items() if v[0] <= now]
            for k in expired:
                self._puuid_cache.pop(k, None)
            self._puuid_cache[puuid] = entry
            self._puuid_cache.move_to_end(puuid)
            while len(self._puuid_cache) > self._puuid_cache_max:
                self._puuid_cache.popitem(last=False)

    def _history_queue_tag(self, queue_id: int | None) -> str:
        return 'q_440' if queue_id == RANKED_FLEX_QUEUE else 'q_420'

    def _current_sgp_platform_key(self) -> str:
        sgp_cli = self._sgp_client
        if sgp_cli is not None:
            plat = getattr(sgp_cli, '_cached_platform', None)
            if isinstance(plat, str) and plat.strip():
                return plat.strip().upper()
        return 'local'

    def _put_history_cache(
        self,
        platform_key: str,
        puuid: str,
        source: str,
        queue_tag: str,
        entry: tuple[Any, ...],
    ) -> None:
        now = self._clock()
        hkey = (platform_key, puuid, source, queue_tag)
        with self._lock:
            expired = [k for k, v in self._history_cache.items() if v[0] <= now]
            for k in expired:
                self._history_cache.pop(k, None)
            self._history_cache[hkey] = entry
            self._history_cache.move_to_end(hkey)
            while len(self._history_cache) > self._history_cache_max:
                self._history_cache.popitem(last=False)

    def _lookup_history_cache(
        self,
        puuid: str,
        queue_id: int | None,
    ) -> tuple[int | None, list[dict[str, Any]], tuple[tuple[int, int], ...], str] | None:
        qtag = self._history_queue_tag(queue_id)
        now = self._clock()
        sgp_on = self._is_sgp_enabled()
        plat_key = self._current_sgp_platform_key()
        candidate_keys: list[tuple[str, str, str, str]] = []
        if sgp_on:
            candidate_keys.append((plat_key, puuid, 'sgp', qtag))
        candidate_keys.append(('local', puuid, 'lcu', qtag))
        candidate_keys.append(('local', puuid, 'none', qtag))
        with self._lock:
            for hk in candidate_keys:
                ent = self._history_cache.get(hk)
                if ent and ent[0] > now:
                    self._history_cache.move_to_end(hk)
                    return ent[1], ent[2], ent[3], ent[4]
        return None

    def _put_sid_cache(self, summoner_id: int, entry: tuple[float, str | None]) -> None:
        now = self._clock()
        with self._lock:
            expired = [k for k, v in self._sid_cache.items() if v[0] <= now]
            for k in expired:
                self._sid_cache.pop(k, None)
            self._sid_cache[summoner_id] = entry
            self._sid_cache.move_to_end(summoner_id)
            while len(self._sid_cache) > self._sid_cache_max:
                self._sid_cache.popitem(last=False)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            pool = self._batch_pool
            self._batch_pool = None
            sgp_cli = self._sgp_client
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
        if self._owns_opener and hasattr(self._opener, 'close'):
            self._opener.close()
        if sgp_cli is not None and hasattr(sgp_cli, 'close'):
            try:
                sgp_cli.close()
            except Exception:
                pass

    def _is_sgp_enabled(self) -> bool:
        flag = self._sgp_enabled
        if callable(flag):
            try:
                return bool(flag())
            except Exception:
                return False
        return bool(flag)

    def _get_sgp_client(self) -> Any | None:
        if not self._is_sgp_enabled():
            return None
        with self._lock:
            if self._sgp_client is not None:
                return self._sgp_client
            from ranked_sgp import SgpClient
            self._sgp_client = SgpClient(
                port_token_fn=self._credentials,
                lcu_opener=self._opener,
                clock=self._clock,
                sleep=self._sleep,
                log_fn=self.log_fn,
            )
            return self._sgp_client

    def _now_ms(self) -> int:
        if self._wall_clock_ms is not None:
            return int(self._wall_clock_ms())
        return int(time.time() * 1000)

    def _credentials(self, *, force: bool = False) -> tuple[str, str] | None:
        # I4: Serialize credential discovery so worker threads never spawn concurrent PowerShell probes.
        with self._cred_lock:
            creds: tuple[str, str] | None = None
            if self._port_token_fn is not None:
                try:
                    sig = inspect.signature(self._port_token_fn)
                    if 'force' in sig.parameters or any(
                        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                    ):
                        creds = self._port_token_fn(force=force)
                    else:
                        creds = self._port_token_fn()
                except (TypeError, ValueError):
                    creds = self._port_token_fn()
            else:
                import game_states
                creds = game_states.lcu_port_token(force=force)
            if creds and creds != self._last_creds:
                old_creds = self._last_creds
                self._last_creds = creds
                if old_creds is not None and hasattr(self._opener, 'evict_other_ports'):
                    keep_port = int(creds[0]) if str(creds[0]).isdigit() else None
                    try:
                        self._opener.evict_other_ports(keep_port=keep_port)
                    except Exception:
                        pass
            return creds

    def _rediscover_credentials(self, failed_creds: tuple[str, str] | None) -> tuple[str, str] | None:
        """Throttled force-rediscovery after connection refused or HTTP 401 (client restart)."""
        with self._cred_lock:
            now = self._clock()
            if now - self._last_rediscover < self.rediscover_interval:
                return None
            self._last_rediscover = now
            fresh = self._credentials(force=True)
            return fresh if (fresh and fresh != failed_creds) else None

    @staticmethod
    def _is_connection_refused(err: Exception) -> bool:
        reason = getattr(err, 'reason', err)
        if isinstance(reason, ConnectionRefusedError):
            return True
        if isinstance(reason, OSError):
            return (getattr(reason, 'errno', None) in (errno.ECONNREFUSED, 10061)
                    or getattr(reason, 'winerror', None) == 10061)
        return False

    @staticmethod
    def _is_timeout_error(err: Exception) -> bool:
        reason = getattr(err, 'reason', err)
        return isinstance(reason, TimeoutError)

    def _note_rate_limit(self) -> None:
        with self._lock:
            self._consecutive_429 += 1
            delay = min(self.backoff_max, self.backoff_base * (2 ** (self._consecutive_429 - 1)))
            jitter = random.uniform(0.0, 0.35 * delay) if self.jitter_range[1] > 0 else 0.0
            self._backoff_until = max(self._backoff_until, self._clock() + delay + jitter)

    def _note_success(self) -> None:
        with self._lock:
            self._consecutive_429 = 0
            self._consecutive_timeouts = 0

    def _in_backoff(self) -> bool:
        with self._lock:
            return self._clock() < self._backoff_until

    def in_backoff(self) -> bool:
        """Public read-only check whether local client is currently in 429 rate-limit backoff."""
        return self._in_backoff()

    def _negative_cache_ttl(self, status: int) -> float:
        """Differentiate explicit business hide (403/404), rate limit (429), and transient failure (0/5xx)."""
        if status in (403, 404):
            return self.negative_ttl
        if status == 429:
            return min(self.negative_ttl, DEFAULT_RATE_LIMIT_TTL)
        return DEFAULT_TRANSPORT_FAIL_TTL

    def _local_get_json(
        self,
        path_and_query: str,
        *,
        live_api: bool = False,
        timeout: float | None = None,
    ) -> tuple[int, Any]:
        """Execute one strictly read-only local GET request. Returns (http_status, json_or_none)."""
        if self._in_backoff() and not live_api:
            return 429, None

        req_timeout = self.timeout if timeout is None else max(0.1, float(timeout))
        creds: tuple[str, str] | None = None
        for attempt in range(2):
            if live_api:
                url = LIVE_PLAYERLIST_URL
                headers: dict[str, str] = {}
            else:
                if attempt == 0:
                    creds = self._credentials(force=False)
                if not creds:
                    return 0, None
                port, token = creds
                url = f'https://127.0.0.1:{port}{path_and_query}'
                auth = base64.b64encode(f'riot:{token}'.encode('utf-8')).decode('ascii')
                headers = {'Authorization': 'Basic ' + auth}

            validate_local_readonly_url(url, method='GET')
            req = urllib.request.Request(url, headers=headers, method='GET')

            lo, hi = self.jitter_range
            if hi > 0 and not live_api:
                self._sleep(random.uniform(lo, hi))

            # Local 2999 Live Client API is game-engine loopback (never LCU-rate-limited);
            # avoid waiting behind slow/timing-out LCU stats workers on self._semaphore.
            if not live_api:
                self._semaphore.acquire()
            try:
                try:
                    with self._opener.open(req, timeout=req_timeout) as resp:
                        status = getattr(resp, 'status', 200) or 200
                        data = json.load(resp)
                    self._note_success()
                    return int(status), data
                except urllib.error.HTTPError as err:
                    code = int(getattr(err, 'code', 0) or 0)
                    if code == 429:
                        self._note_rate_limit()
                        return code, None
                    if code == 401 and not live_api and attempt == 0:
                        refreshed = self._rediscover_credentials(creds)
                        if refreshed:
                            creds = refreshed
                            continue
                    return code, None
                except (OSError, http.client.HTTPException, ValueError, TypeError) as err:
                    if not live_api and attempt == 0:
                        if self._is_connection_refused(err):
                            refreshed = self._rediscover_credentials(creds)
                            if refreshed:
                                creds = refreshed
                                continue
                        elif self._is_timeout_error(err):
                            with self._lock:
                                self._consecutive_timeouts += 1
                                hit_threshold = self._consecutive_timeouts >= 2
                            if hit_threshold:
                                refreshed = self._rediscover_credentials(creds)
                                if refreshed:
                                    with self._lock:
                                        self._consecutive_timeouts = 0
                                    creds = refreshed
                                    continue
                    return 0, None
            finally:
                if not live_api:
                    self._semaphore.release()
        return 0, None

    def fetch_live_playerlist(self) -> list[dict[str, Any]] | None:
        status, data = self._local_get_json('/liveclientdata/playerlist', live_api=True)
        if status == 200 and isinstance(data, list):
            return [row for row in data if isinstance(row, dict)]
        return None

    def fetch_gameflow_session(self) -> dict[str, Any] | None:
        status, data = self._local_get_json('/lol-gameflow/v1/session')
        return data if status == 200 and isinstance(data, dict) else None

    def fetch_champ_select_session(self) -> dict[str, Any] | None:
        status, data = self._local_get_json('/lol-champ-select/v1/session')
        return data if status == 200 and isinstance(data, dict) else None

    def fetch_current_summoner(self) -> dict[str, Any] | None:
        status, data = self._local_get_json('/lol-summoner/v1/current-summoner')
        return data if status == 200 and isinstance(data, dict) else None

    def fetch_match_history_with_status(
        self,
        puuid: str,
        *,
        beg_index: int = 0,
        end_index: int = 19,
    ) -> tuple[int, dict[str, Any] | None]:
        if not is_valid_puuid(puuid):
            return 400, None
        b = max(0, int(beg_index))
        e = max(b, int(end_index))
        quoted = urllib.parse.quote(puuid.strip(), safe='-')
        status, data = self._local_get_json(
            f'/lol-match-history/v1/products/lol/{quoted}/matches?begIndex={b}&endIndex={e}',
            timeout=self.match_history_timeout,
        )
        return status, (data if status == 200 and isinstance(data, dict) else None)

    def fetch_match_history_raw(
        self,
        puuid: str,
        *,
        beg_index: int = 0,
        end_index: int = 19,
    ) -> dict[str, Any] | None:
        _, data = self.fetch_match_history_with_status(
            puuid, beg_index=beg_index, end_index=end_index,
        )
        return data

    def fetch_game_detail_with_status(self, game_id: int) -> tuple[int, dict[str, Any] | None]:
        if type(game_id) is not int or game_id <= 0:
            return 400, None
        status, data = self._local_get_json(
            f'/lol-match-history/v1/games/{game_id}',
            timeout=self.match_history_timeout,
        )
        return status, (data if status == 200 and isinstance(data, dict) else None)

    def fetch_game_detail(self, game_id: int) -> dict[str, Any] | None:
        _, data = self.fetch_game_detail_with_status(game_id)
        return data

    def fetch_game_timeline_with_status(self, game_id: int) -> tuple[int, dict[str, Any] | None]:
        if type(game_id) is not int or game_id <= 0:
            return 400, None
        status, data = self._local_get_json(
            f'/lol-match-history/v1/game-timelines/{game_id}',
            timeout=self.match_history_timeout,
        )
        return status, (data if status == 200 and isinstance(data, dict) else None)

    def fetch_game_timeline(self, game_id: int) -> dict[str, Any] | None:
        _, data = self.fetch_game_timeline_with_status(game_id)
        return data

    def resolve_summoner_puuid(self, summoner_id: int) -> str | None:
        if type(summoner_id) is not int or summoner_id <= 0:
            return None
        now = self._clock()
        with self._lock:
            cached = self._sid_cache.get(summoner_id)
            if cached and cached[0] > now:
                return cached[1]
        status, data = self._local_get_json(f'/lol-summoner/v1/summoners/{summoner_id}')
        puuid = data.get('puuid') if status == 200 and isinstance(data, dict) else None
        if not is_valid_puuid(puuid):
            puuid = None
        if puuid:
            ttl = self.success_ttl
        elif status == 200:
            ttl = self.negative_ttl
        else:
            ttl = self._negative_cache_ttl(status)
        if ttl > 0:
            self._put_sid_cache(summoner_id, (self._clock() + ttl, puuid))
        return puuid

    def _assemble_player_stats(
        self,
        *,
        puuid: str,
        status: str,
        ranked: dict[str, dict[str, Any]],
        records: list[dict[str, Any]],
        same_team_games: tuple[tuple[int, int], ...] = (),
        champion_id: int | None,
        queue_id: int | None,
        slot: int | None,
        side: str | None,
        is_self: bool,
        position: str | None = None,
        history_pending: bool = False,
        history_status: int | None = None,
        data_source: str = 'none',
    ) -> dict[str, Any]:
        if status != 'ok':
            return hidden_player_stats(
                puuid=puuid, champion_id=champion_id, slot=slot,
                side=side, is_self=is_self, reason=status, position=position,
                history_pending=history_pending, history_status=history_status,
                data_source=data_source,
            )
        solo = _sanitize_season_rank(
            ranked.get('solo'),
            is_self=is_self,
            records=records,
            queue_id=RANKED_SOLO_QUEUE,
        )
        flex = _sanitize_season_rank(
            ranked.get('flex'),
            is_self=is_self,
            records=records,
            queue_id=RANKED_FLEX_QUEUE,
        )
        # Pick primary display queue matching current mode, falling back to the other ranked queue.
        if queue_id == RANKED_FLEX_QUEUE:
            primary = flex if (flex and flex.get('tier') != 'NONE') else (solo or flex)
        else:
            primary = solo if (solo and solo.get('tier') != 'NONE') else (flex or solo)
        summary = summarize_ranked_records(
            records,
            champion_id=champion_id,
            same_team_games=same_team_games if same_team_games else None,
            now_ms=self._now_ms(),
        )
        tier_label = format_tier_short(primary) if primary else '未定级'
        has_any_data = bool(
            (primary and (primary.get('tier') != 'NONE' or primary.get('games', 0) > 0 or primary.get('wins', 0) > 0))
            or summary['recentGames'] > 0
        )
        if not has_any_data:
            return hidden_player_stats(
                puuid=puuid, champion_id=champion_id, slot=slot,
                side=side, is_self=is_self, reason='empty', position=position,
                history_pending=history_pending, history_status=history_status,
                data_source=data_source,
            )
        out = {
            'status': 'ok',
            'reason': 'ok',
            'displayStatus': '',
            'puuid': puuid,
            'championId': champion_id,
            'slot': slot,
            'side': side,
            'isSelf': is_self,
            'primaryRank': primary,
            'tierLabel': tier_label,
            'solo': solo,
            'flex': flex,
            'recentGames': summary['recentGames'],
            'recentWins': summary['recentWins'],
            'recentWinRate': summary['recentWinRate'],
            'kda': summary['kda'],
            'avgKills': summary['avgKills'],
            'avgDeaths': summary['avgDeaths'],
            'avgAssists': summary['avgAssists'],
            'champGames': summary['champGames'],
            'champWins': summary['champWins'],
            'champWinRate': summary['champWinRate'],
            'streakKind': summary['streakKind'],
            'streakCount': summary['streakCount'],
            'streakTag': summary['streakTag'],
            'tiltTag': summary['tiltTag'],
            'coreTag': '',
            'dataSource': data_source,
            'teamShareGames': summary['teamShareGames'],
            'avgTeamDamageShare': summary['avgTeamDamageShare'],
            'avgKillParticipation': summary['avgKillParticipation'],
            'avgVisionPerMin': summary['avgVisionPerMin'],
            'avgDmgPerGold': summary['avgDmgPerGold'],
            'recentSameTeamGames': summary['recentSameTeamGames'],
            'recentRoleCounts': summary['recentRoleCounts'],
            'recentChampCounts': summary['recentChampCounts'],
            'premadeGroupId': None,
            'premadeLabel': '',
            'premadeSize': 0,
            'historyPending': bool(history_pending),
            'historyStatus': history_status,
        }
        if position:
            out['position'] = position
        out['archetypeTag'] = classify_player_archetype(out)
        if score_player_core(out) is not None:
            out['coreTag'] = '核心'
        return out

    def _remember_partial_ranked(
        self,
        puuid: str,
        ranked: dict[str, dict[str, Any]],
        summoner_id: int | None,
    ) -> None:
        with self._lock:
            if len(self._partial_ranked) >= 64 and puuid not in self._partial_ranked:
                try:
                    self._partial_ranked.pop(next(iter(self._partial_ranked)))
                except StopIteration:
                    pass
            self._partial_ranked[puuid] = (ranked, summoner_id)

    def _emit_batch_summary(
        self,
        phase_label: str,
        players: list[dict[str, Any]],
        diags: list[dict[str, Any]],
    ) -> None:
        if not self.log_fn:
            return
        total = len(players)
        ranked200 = 0
        history200 = 0
        timeouts = 0
        h403 = 0
        errs: dict[int, int] = {}
        max_ms = 0
        for d in diags:
            if not isinstance(d, dict):
                continue
            r_st = d.get('ranked_status')
            h_st = d.get('history_status')
            if r_st == 200:
                ranked200 += 1
            if h_st == 200:
                history200 += 1
            if r_st == 0 or h_st == 0:
                timeouts += 1
            if r_st == 403 or h_st == 403:
                h403 += 1
            for st in (r_st, h_st):
                if isinstance(st, int) and st not in (200, 0, 403):
                    errs[st] = errs.get(st, 0) + 1
            ms = int(d.get('max_ms') or 0)
            if ms > max_ms:
                max_ms = ms
        pending = sum(1 for p in players if isinstance(p, dict) and p.get('historyPending') is True)
        sgp_cnt = sum(1 for p in players if isinstance(p, dict) and p.get('dataSource') == 'sgp')
        lcu_cnt = sum(1 for p in players if isinstance(p, dict) and p.get('dataSource') == 'lcu')
        err_text = '{' + ', '.join(f'{k}:{v}' for k, v in sorted(errs.items())) + '}' if errs else '{}'
        line = (
            f'排位战绩汇总：{phase_label} {total}人 | '
            f'ranked200={ranked200}/{total} history200={history200}/{total} '
            f'sgp={sgp_cnt} lcu={lcu_cnt} '
            f'timeout={timeouts} h403={h403} err={err_text} max_ms={max_ms} pending={pending}'
        )
        try:
            self.log_fn(line)
        except Exception:
            pass

    def query_player(
        self,
        *,
        puuid: str | None = None,
        summoner_id: int | None = None,
        champion_id: int | None = None,
        queue_id: int | None = None,
        slot: int | None = None,
        side: str | None = None,
        is_self: bool = False,
        is_bot: bool = False,
        position: str | None = None,
        _diag: dict[str, Any] | None = None,
        _reuse_ranked: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Query one player's ranked stats with TTL caching and silent degradation.

        AI bots short-circuit immediately with zero LCU requests, zero retries, and zero cache pollution.
        Transient match-history failures (timeout / 429 / 5xx) NEVER write into the 600s `_puuid_cache`;
        instead they preserve ranked tier/LP and mark `historyPending=True` for bounded retry.
        """
        if is_bot:
            if _diag is not None:
                _diag.update(skipped=True, cached=False, max_ms=0)
            return bot_player_stats(
                champion_id=champion_id, slot=slot, side=side, position=position,
            )
        resolved_puuid = puuid if is_valid_puuid(puuid) else None
        if not resolved_puuid and summoner_id:
            resolved_puuid = self.resolve_summoner_puuid(summoner_id)
        if not resolved_puuid:
            if _diag is not None:
                _diag.update(skipped=True, cached=False, max_ms=0)
            return hidden_player_stats(
                puuid=None, champion_id=champion_id, slot=slot,
                side=side, is_self=is_self, reason='no_puuid', position=position,
            )

        now = self._clock()
        qtag = self._history_queue_tag(queue_id)
        cached_rank_entry = None
        with self._lock:
            cand = self._puuid_cache.get(resolved_puuid)
            if cand and cand[0] > now:
                cached_rank_entry = cand

        cached_hist = self._lookup_history_cache(resolved_puuid, queue_id)

        if cached_rank_entry is not None:
            c_status = cached_rank_entry[1]
            c_ranked = cached_rank_entry[2]
            c_h_tag = cached_rank_entry[7] if len(cached_rank_entry) >= 8 else None
            # Confirmed account-level hidden/403/404 or short-TTL 429 rate-limit -> return cached directly.
            if c_status != 'ok':
                if _diag is not None:
                    r_cached_st: int | None = None
                    if c_status.startswith('http_') and c_status[5:].isdigit():
                        r_cached_st = int(c_status[5:])
                    _diag.update(cached=True, ranked_status=r_cached_st, history_status=None, data_source='none', max_ms=0)
                return self._assemble_player_stats(
                    puuid=resolved_puuid, status=c_status, ranked={}, records=[],
                    same_team_games=(),
                    champion_id=champion_id, queue_id=queue_id, slot=slot, side=side,
                    is_self=is_self, position=position,
                    history_pending=(c_status == 'http_429'), history_status=(429 if c_status == 'http_429' else None),
                    data_source='none',
                )
            # Full cache hit: account rank + queue-specific history both valid!
            if cached_hist is not None:
                c_h_status, c_records, c_same_team, c_source = cached_hist
                if _diag is not None:
                    _diag.update(cached=True, ranked_status=200, history_status=c_h_status, data_source=c_source, max_ms=0)
                return self._assemble_player_stats(
                    puuid=resolved_puuid, status='ok', ranked=c_ranked, records=c_records,
                    same_team_games=c_same_team,
                    champion_id=champion_id, queue_id=queue_id, slot=slot, side=side,
                    is_self=is_self, position=position,
                    history_pending=False, history_status=c_h_status, data_source=c_source,
                )
            # Legacy synthetic cache entry injected directly into _puuid_cache (no queue tag recorded).
            if c_h_tag is None and len(cached_rank_entry) >= 5 and (len(cached_rank_entry) < 8):
                c_records = cached_rank_entry[3]
                c_same_team = cached_rank_entry[4]
                c_h_status = cached_rank_entry[5] if len(cached_rank_entry) >= 6 else 200
                c_source = cached_rank_entry[6] if len(cached_rank_entry) >= 7 else ('lcu' if c_h_status == 200 else 'none')
                if _diag is not None:
                    _diag.update(cached=True, ranked_status=200, history_status=c_h_status, data_source=c_source, max_ms=0)
                return self._assemble_player_stats(
                    puuid=resolved_puuid, status='ok', ranked=c_ranked, records=c_records,
                    same_team_games=c_same_team,
                    champion_id=champion_id, queue_id=queue_id, slot=slot, side=side,
                    is_self=is_self, position=position,
                    history_pending=False, history_status=c_h_status, data_source=c_source,
                )
            # Account rank is already cached (e.g. from 420), reuse it while fetching missing queue (440) history!
            if _reuse_ranked is None:
                _reuse_ranked = c_ranked

        quoted = urllib.parse.quote(resolved_puuid, safe='-')
        max_ms = 0
        if _reuse_ranked is not None:
            r_status = 200
            ranked = _reuse_ranked
        else:
            t0 = time.monotonic()
            r_status, r_data = self._local_get_json(f'/lol-ranked/v1/ranked-stats/{quoted}')
            max_ms = max(max_ms, int(round((time.monotonic() - t0) * 1000.0)))
            if r_status in (403, 404):
                reason = f'http_{r_status}'
                ttl = self._negative_cache_ttl(r_status)
                if ttl > 0:
                    self._put_puuid_cache(resolved_puuid, (self._clock() + ttl, reason, {}, [], (), None, 'none', qtag))
                if _diag is not None:
                    _diag.update(cached=False, ranked_status=r_status, history_status=None, data_source='none', max_ms=max_ms)
                return hidden_player_stats(
                    puuid=resolved_puuid, champion_id=champion_id, slot=slot,
                    side=side, is_self=is_self, reason=reason, position=position,
                    history_pending=False, history_status=None, data_source='none',
                )
            if r_status == 429:
                # Transient rate limit: short 30s rate-limit cache + historyPending=True so bounded retry recovers!
                ttl = self._negative_cache_ttl(429)
                if ttl > 0:
                    self._put_puuid_cache(resolved_puuid, (self._clock() + ttl, 'http_429', {}, [], (), 429, 'none', qtag))
                if _diag is not None:
                    _diag.update(cached=False, ranked_status=429, history_status=None, data_source='none', max_ms=max_ms)
                return hidden_player_stats(
                    puuid=resolved_puuid, champion_id=champion_id, slot=slot,
                    side=side, is_self=is_self, reason='http_429', position=position,
                    history_pending=True, history_status=429, data_source='none',
                )
            ranked = parse_ranked_stats_response(r_data) if r_status == 200 else {}

        # Match-history channel: try CN SGP pure-ranked SUMMARY first when enabled, else/on-error fallback to local LCU.
        data_source = 'none'
        summary: dict[str, Any] = {'records': [], 'recentSameTeamGames': ()}
        m_status = 0
        used_sgp = False
        sgp_empty_flex = False
        now_ms = self._now_ms()

        sgp_cli = self._get_sgp_client()
        if sgp_cli is not None:
            t_sgp = time.monotonic()
            try:
                sgp_status, sgp_data = sgp_cli.fetch_ranked_summary(
                    resolved_puuid, queue_id=queue_id, count=25,
                )
            except Exception:
                sgp_status, sgp_data = 0, None
            max_ms = max(max_ms, int(round((time.monotonic() - t_sgp) * 1000.0)))
            if sgp_status == 200 and isinstance(sgp_data, dict):
                from ranked_sgp import parse_sgp_summary_response
                sgp_summary = parse_sgp_summary_response(
                    sgp_data,
                    resolved_puuid,
                    champion_id=champion_id,
                    summoner_id=summoner_id,
                    max_recent=25,
                    now_ms=now_ms,
                )
                if queue_id == RANKED_FLEX_QUEUE and not sgp_summary.get('records'):
                    sgp_empty_flex = True
                else:
                    m_status = 200
                    summary = sgp_summary
                    data_source = 'sgp'
                    used_sgp = True

        if not used_sgp:
            t1 = time.monotonic()
            m_status, m_data = self._local_get_json(
                f'/lol-match-history/v1/products/lol/{quoted}/matches?begIndex=0&endIndex=19',
                timeout=self.match_history_timeout,
            )
            max_ms = max(max_ms, int(round((time.monotonic() - t1) * 1000.0)))
            if m_status == 200:
                summary = parse_match_history_response(
                    m_data,
                    resolved_puuid,
                    champion_id=champion_id,
                    summoner_id=summoner_id,
                    now_ms=now_ms,
                )
                data_source = 'lcu'
            elif sgp_empty_flex:
                # SGP 440 legitimately succeeded with 0 flex games and LCU fallback was unavailable.
                m_status = 200
                summary = {'records': [], 'recentSameTeamGames': ()}
                data_source = 'sgp'

        if _diag is not None:
            _diag.update(
                cached=False,
                ranked_status=r_status,
                history_status=m_status,
                data_source=data_source,
                max_ms=max_ms,
            )

        if r_status != 200 and m_status != 200:
            eff_code = m_status if m_status in (403, 404, 429) else r_status
            reason = f'http_{eff_code}' if eff_code in (403, 404, 429) else 'unavailable'
            if eff_code in (403, 404):
                ttl = self._negative_cache_ttl(eff_code)
                if ttl > 0:
                    self._put_puuid_cache(resolved_puuid, (self._clock() + ttl, reason, {}, [], (), m_status, 'none', qtag))
            transient_both = eff_code not in (403, 404)
            return hidden_player_stats(
                puuid=resolved_puuid, champion_id=champion_id, slot=slot,
                side=side, is_self=is_self, reason=reason, position=position,
                history_pending=transient_both, history_status=m_status, data_source='none',
            )

        records = summary.get('records') or []
        same_team_games = summary.get('recentSameTeamGames') or ()

        if not ranked and not records and m_status in (403, 404, 429):
            reason = f'http_{m_status}'
            if m_status in (403, 404):
                ttl = self._negative_cache_ttl(m_status)
                if ttl > 0:
                    self._put_puuid_cache(resolved_puuid, (self._clock() + ttl, reason, {}, [], (), m_status, 'none', qtag))
            return hidden_player_stats(
                puuid=resolved_puuid, champion_id=champion_id, slot=slot,
                side=side, is_self=is_self, reason=reason, position=position,
                history_pending=(m_status == 429), history_status=m_status, data_source='none',
            )

        # Case 1: Full success (r_status == 200 and m_status == 200) -> 600s positive cache.
        if r_status == 200 and m_status == 200:
            exp_ts = self._clock() + self.success_ttl
            plat_key = self._current_sgp_platform_key() if data_source == 'sgp' else 'local'
            self._put_puuid_cache(
                resolved_puuid,
                (exp_ts, 'ok', ranked, records, same_team_games, 200, data_source, qtag),
            )
            self._put_history_cache(
                plat_key, resolved_puuid, data_source, qtag,
                (exp_ts, 200, records, same_team_games, data_source),
            )
            with self._lock:
                self._partial_ranked.pop(resolved_puuid, None)
            return self._assemble_player_stats(
                puuid=resolved_puuid, status='ok', ranked=ranked, records=records,
                same_team_games=same_team_games,
                champion_id=champion_id, queue_id=queue_id, slot=slot, side=side,
                is_self=is_self, position=position,
                history_pending=False, history_status=200, data_source=data_source,
            )

        # Case 2: Confirmed denied/hidden match-history (403/404) with valid ranked stats -> shorter TTL, no retry loop.
        if r_status == 200 and m_status in (403, 404):
            denied_ttl = min(self.success_ttl, self.history_denied_ttl)
            if denied_ttl > 0:
                exp_ts = self._clock() + denied_ttl
                self._put_puuid_cache(
                    resolved_puuid,
                    (exp_ts, 'ok', ranked, [], (), m_status, 'none', qtag),
                )
                self._put_history_cache(
                    'local', resolved_puuid, 'none', qtag,
                    (exp_ts, m_status, [], (), 'none'),
                )
                with self._lock:
                    self._partial_ranked.pop(resolved_puuid, None)
            return self._assemble_player_stats(
                puuid=resolved_puuid, status='ok', ranked=ranked, records=[],
                same_team_games=(),
                champion_id=champion_id, queue_id=queue_id, slot=slot, side=side,
                is_self=is_self, position=position,
                history_pending=False, history_status=m_status, data_source='none',
            )

        # Case 3: Transient match-history failure (timeout=0 / 429 / 5xx) while ranked-stats succeeded ->
        # NEVER poison _puuid_cache! Keep ranked tier/LP for immediate render and mark historyPending=True.
        if r_status == 200:
            self._remember_partial_ranked(resolved_puuid, ranked, summoner_id)
            return self._assemble_player_stats(
                puuid=resolved_puuid, status='ok', ranked=ranked, records=[],
                same_team_games=(),
                champion_id=champion_id, queue_id=queue_id, slot=slot, side=side,
                is_self=is_self, position=position,
                history_pending=True, history_status=m_status, data_source='none',
            )

        # Case 4: Ranked transiently failed while match-history succeeded -> do not 600s-cache empty ranked.
        return self._assemble_player_stats(
            puuid=resolved_puuid, status='ok', ranked=ranked, records=records,
            same_team_games=same_team_games,
            champion_id=champion_id, queue_id=queue_id, slot=slot, side=side,
            is_self=is_self, position=position,
            history_pending=False, history_status=m_status, data_source=data_source,
        )

    def query_players_batch(
        self,
        players: list[dict[str, Any]],
        *,
        queue_id: int | None = None,
        _diags_out: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Query up to 10 players concurrently with strict worker cap (1..4)."""
        if not players:
            return []
        results: list[dict[str, Any] | None] = [None] * len(players)
        diags: list[dict[str, Any]] = [{} for _ in players]
        pool = self._get_batch_pool()
        futures = {
            pool.submit(
                self.query_player,
                puuid=p.get('puuid'),
                summoner_id=p.get('summonerId'),
                champion_id=p.get('championId'),
                queue_id=queue_id,
                slot=p.get('slot'),
                side=p.get('side'),
                is_self=bool(p.get('isSelf')),
                is_bot=bool(p.get('isBot')),
                position=p.get('position'),
                _diag=diags[idx],
            ): idx
            for idx, p in enumerate(players)
        }
        for fut, idx in futures.items():
            p = players[idx]
            try:
                item = fut.result()
            except Exception:
                item = hidden_player_stats(
                    puuid=p.get('puuid'),
                    champion_id=p.get('championId'),
                    slot=p.get('slot'),
                    side=p.get('side'),
                    is_self=bool(p.get('isSelf')),
                    reason='error',
                )
            if p.get('cellId') is not None and 'cellId' not in item:
                item['cellId'] = p['cellId']
            if p.get('position') and 'position' not in item:
                item['position'] = p['position']
                if item.get('status') == 'ok':
                    item['archetypeTag'] = classify_player_archetype(item)
            if p.get('positionSource') and 'positionSource' not in item:
                item['positionSource'] = p['positionSource']
            for spell_key in ('spell1Id', 'spell2Id', 'summonerSpells'):
                if p.get(spell_key) is not None and spell_key not in item:
                    item[spell_key] = p[spell_key]
            results[idx] = item
        if _diags_out is not None:
            _diags_out.extend(diags)
        return [r for r in results if r is not None]

    def _retry_pending_rows(
        self,
        rows: list[dict[str, Any]],
        *,
        queue_id: int | None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Re-query ONLY rows marked `historyPending=True`, reusing preserved ranked stats when present."""
        out: list[dict[str, Any]] = [dict(r) if isinstance(r, dict) else r for r in rows]
        diags: list[dict[str, Any]] = []
        pending_indices: list[int] = []
        for idx, row in enumerate(out):
            if not isinstance(row, dict):
                diags.append({'skipped': True, 'max_ms': 0})
                continue
            if row.get('historyPending') is True and is_valid_puuid(row.get('puuid')):
                pending_indices.append(idx)
                diags.append({})
            else:
                r_st = 200 if row.get('status') == 'ok' else None
                reason = str(row.get('reason') or '')
                if r_st is None and reason.startswith('http_') and reason[5:].isdigit():
                    r_st = int(reason[5:])
                diags.append({
                    'cached': True,
                    'ranked_status': r_st,
                    'history_status': row.get('historyStatus'),
                    'max_ms': 0,
                })

        if not pending_indices:
            return out, diags

        def _retry_one(idx: int) -> dict[str, Any]:
            row = out[idx]
            p_puuid = row.get('puuid')
            with self._lock:
                partial = self._partial_ranked.get(p_puuid) if isinstance(p_puuid, str) else None
            reuse_ranked = partial[0] if partial is not None else None
            saved_sid = partial[1] if partial is not None else None
            refreshed = self.query_player(
                puuid=p_puuid,
                summoner_id=saved_sid,
                champion_id=row.get('championId'),
                queue_id=queue_id,
                slot=row.get('slot'),
                side=row.get('side'),
                is_self=bool(row.get('isSelf')),
                is_bot=bool(row.get('isBot')),
                position=row.get('position'),
                _diag=diags[idx],
                _reuse_ranked=reuse_ranked,
            )
            if row.get('cellId') is not None and 'cellId' not in refreshed:
                refreshed['cellId'] = row['cellId']
            if row.get('position') and 'position' not in refreshed:
                refreshed['position'] = row['position']
                if refreshed.get('status') == 'ok':
                    refreshed['archetypeTag'] = classify_player_archetype(refreshed)
            if row.get('positionSource') and 'positionSource' not in refreshed:
                refreshed['positionSource'] = row['positionSource']
            if 'itemGold' in row and 'itemGold' not in refreshed:
                refreshed['itemGold'] = row['itemGold']
            if 'itemCount' in row and 'itemCount' not in refreshed:
                refreshed['itemCount'] = row['itemCount']
            for spell_key in ('spell1Id', 'spell2Id', 'summonerSpells'):
                if row.get(spell_key) is not None and spell_key not in refreshed:
                    refreshed[spell_key] = row[spell_key]
            return refreshed

        pool = self._get_batch_pool()
        futures = {pool.submit(_retry_one, idx): idx for idx in pending_indices}
        for fut, idx in futures.items():
            try:
                out[idx] = fut.result()
            except Exception:
                pass
        return out, diags

    def reorder_cached_champ_select(
        self,
        snapshot: dict[str, Any],
        bp_team: list[dict[str, Any]],
        *,
        queue_id: int | None = None,
    ) -> dict[str, Any] | None:
        """Reorder & refresh an existing champ_select snapshot in-memory with ZERO network requests.

        Used when teammates swap pick order, assigned lanes, or champions within the same lobby:
        matches every slot by `cellId` and re-derives per-champion/per-lane stats directly from
        `_puuid_cache` when available. Returns `None` if `bp_team` belongs to a different lobby.
        """
        if not isinstance(snapshot, dict) or snapshot.get('phase') != 'champ_select' or snapshot.get('anonymous'):
            return None
        old_allies = snapshot.get('allies')
        if not isinstance(old_allies, list) or not old_allies or not isinstance(bp_team, list) or not bp_team:
            return None
        by_cell: dict[int, dict[str, Any]] = {}
        for row in old_allies:
            if isinstance(row, dict) and type(row.get('cellId')) is int:
                by_cell[row['cellId']] = row
        bp_cells = [s.get('cellId') for s in bp_team if isinstance(s, dict) and type(s.get('cellId')) is int]
        if not bp_cells or not by_cell:
            return None
        if not all(cid in by_cell for cid in bp_cells):
            return None

        eff_qid = queue_id if queue_id is not None else snapshot.get('queueId')
        now = self._clock()
        reordered: list[dict[str, Any]] = []
        for idx, bp_slot in enumerate(bp_team[:5]):
            if not isinstance(bp_slot, dict):
                continue
            cell_id = bp_slot.get('cellId')
            if type(cell_id) is not int or cell_id not in by_cell:
                return None
            old = by_cell[cell_id]
            new_cid = _positive_int(bp_slot.get('championId'))
            new_pos = normalize_lane(bp_slot.get('assignedPosition')) or normalize_lane(old.get('position'))
            is_self = bool(bp_slot.get('isSelf'))
            puuid = old.get('puuid')

            cached_entry = None
            cached_hist = None
            if is_valid_puuid(puuid):
                with self._lock:
                    cand = self._puuid_cache.get(puuid)
                    if cand and cand[0] > now:
                        cached_entry = cand
                cached_hist = self._lookup_history_cache(puuid, eff_qid)

            if cached_entry is not None and (new_cid != old.get('championId') or new_pos != old.get('position')):
                st = cached_entry[1]
                ranked = cached_entry[2]
                if cached_hist is not None:
                    c_h_status, records, same_team_games, c_source = cached_hist
                elif len(cached_entry) < 8 or cached_entry[7] == self._history_queue_tag(eff_qid):
                    records = cached_entry[3]
                    same_team_games = cached_entry[4]
                    c_h_status = cached_entry[5] if len(cached_entry) >= 6 else (200 if st == 'ok' else None)
                    c_source = cached_entry[6] if len(cached_entry) >= 7 else ('lcu' if st == 'ok' else 'none')
                else:
                    records = []
                    same_team_games = ()
                    c_h_status = old.get('historyStatus')
                    c_source = old.get('dataSource') or 'none'
                updated = self._assemble_player_stats(
                    puuid=puuid,
                    status=st,
                    ranked=ranked,
                    records=records,
                    same_team_games=same_team_games,
                    champion_id=new_cid,
                    queue_id=eff_qid,
                    slot=idx,
                    side='allies',
                    is_self=is_self,
                    position=new_pos,
                    history_pending=bool(old.get('historyPending')),
                    history_status=c_h_status,
                    data_source=c_source,
                )
                updated['cellId'] = cell_id
            else:
                updated = dict(old)
                updated['slot'] = idx
                updated['cellId'] = cell_id
                updated['isSelf'] = is_self
                if new_cid is not None or bp_slot.get('championId') is None:
                    updated['championId'] = new_cid
                if new_pos is not None:
                    updated['position'] = new_pos
                if updated.get('status') == 'ok' and not updated.get('isBot'):
                    if new_cid is not None and isinstance(updated.get('recentChampCounts'), dict):
                        cg = int(updated['recentChampCounts'].get(new_cid, 0) or 0)
                        if new_cid != old.get('championId'):
                            updated['champGames'] = cg
                            if cg == 0:
                                updated['champWins'] = 0
                                updated['champWinRate'] = None
                    updated['archetypeTag'] = classify_player_archetype(updated)
            reordered.append(updated)

        annotated = annotate_team_social_and_archetype(reordered, queue_id=eff_qid)
        return {
            'phase': 'champ_select',
            'queueId': eff_qid,
            'anonymous': False,
            'allies': annotated,
        }

    def query_champ_select(
        self,
        *,
        session: dict[str, Any] | None = None,
        queue_id: int | None = None,
    ) -> dict[str, Any]:
        """Query teammates during ChampSelect only when LCU exposes non-anonymous teammate fields."""
        raw = session if session is not None else self.fetch_champ_select_session()
        extracted = extract_champ_select_teammates(raw, queue_id=queue_id)
        if extracted['anonymous']:
            return {'phase': 'champ_select', 'queueId': queue_id, 'anonymous': True, 'allies': []}
        diags: list[dict[str, Any]] = []
        allies = self.query_players_batch(extracted['players'], queue_id=queue_id, _diags_out=diags)
        allies = annotate_team_social_and_archetype(allies, queue_id=queue_id)
        self._emit_batch_summary('champ_select', allies, diags)
        return {
            'phase': 'champ_select',
            'queueId': queue_id,
            'anonymous': False,
            'allies': allies,
        }

    def retry_pending_champ_select(
        self,
        snapshot: dict[str, Any],
        *,
        attempt: int = 1,
    ) -> dict[str, Any]:
        """Bounded retry for only `historyPending=True` teammates in a ChampSelect snapshot."""
        qid = snapshot.get('queueId')
        allies_in = list(snapshot.get('allies') or ())
        refreshed, diags = self._retry_pending_rows(allies_in, queue_id=qid)
        allies = annotate_team_social_and_archetype(refreshed, queue_id=qid)
        self._emit_batch_summary(f'champ_select(补拉{attempt})', allies, diags)
        return {
            'phase': 'champ_select',
            'queueId': qid,
            'anonymous': False,
            'allies': allies,
        }

    def query_match(
        self,
        *,
        gameflow_session: dict[str, Any] | None = None,
        live_playerlist: list[dict[str, Any]] | None = None,
        self_puuid: str | None = None,
        self_champion_id: int | None = None,
    ) -> dict[str, Any]:
        """Query all 10 players during Loading / InProgress (including Solo/Duo 420)."""
        session = gameflow_session if gameflow_session is not None else self.fetch_gameflow_session()
        live = live_playerlist if live_playerlist is not None else self.fetch_live_playerlist()
        if isinstance(live, list) and live:
            self._last_live_playerlist = list(live)
        extracted = extract_gameflow_players(
            session,
            live_playerlist=live,
            self_puuid=self_puuid,
            self_champion_id=self_champion_id,
        )
        qid = extracted['queueId']
        diags: list[dict[str, Any]] = []
        batch = self.query_players_batch(extracted['players'], queue_id=qid, _diags_out=diags)
        team_one = annotate_team_social_and_archetype(
            [row for row in batch if row.get('side') == 'teamOne'],
            queue_id=qid,
        )
        team_two = annotate_team_social_and_archetype(
            [row for row in batch if row.get('side') == 'teamTwo'],
            queue_id=qid,
        )
        gold_summary: dict[str, Any] | None = None
        if isinstance(live, list) and live:
            try:
                team_one, team_two, gold_summary = attach_live_item_gold(
                    team_one, team_two, live_playerlist=live,
                )
            except Exception:
                gold_summary = None
        all_rows = team_one + team_two
        self._emit_batch_summary('match', all_rows, diags)
        game_data_s = session.get('gameData') if isinstance(session, dict) and isinstance(session.get('gameData'), dict) else {}
        gameflow_ready = bool(
            (isinstance(game_data_s.get('teamOne'), list) and game_data_s['teamOne'])
            or (isinstance(game_data_s.get('teamTwo'), list) and game_data_s['teamTwo'])
        )
        snapshot: dict[str, Any] = {
            'phase': 'match',
            'queueId': qid,
            'isRanked': extracted['isRanked'],
            'gameflowReady': gameflow_ready,
            'teamOne': team_one,
            'teamTwo': team_two,
            'byChampionId': {
                int(row['championId']): row
                for row in all_rows
                if type(row.get('championId')) is int and row['championId'] > 0
            },
        }
        if isinstance(gold_summary, dict):
            snapshot['itemGold'] = gold_summary
        return snapshot

    def retry_pending_match(
        self,
        snapshot: dict[str, Any],
        *,
        attempt: int = 1,
    ) -> dict[str, Any]:
        """Bounded retry for only `historyPending=True` players in a match snapshot."""
        qid = snapshot.get('queueId')
        t1_in = list(snapshot.get('teamOne') or ())
        t2_in = list(snapshot.get('teamTwo') or ())
        combined_in = t1_in + t2_in
        refreshed_all, diags = self._retry_pending_rows(combined_in, queue_id=qid)
        split = len(t1_in)
        team_one = annotate_team_social_and_archetype(refreshed_all[:split], queue_id=qid)
        team_two = annotate_team_social_and_archetype(refreshed_all[split:], queue_id=qid)
        all_rows = team_one + team_two
        self._emit_batch_summary(f'match(补拉{attempt})', all_rows, diags)
        merged: dict[str, Any] = {
            'phase': 'match',
            'queueId': qid,
            'isRanked': snapshot.get('isRanked'),
            'gameflowReady': snapshot.get('gameflowReady', True),
            'teamOne': team_one,
            'teamTwo': team_two,
            'byChampionId': {
                int(row['championId']): row
                for row in all_rows
                if type(row.get('championId')) is int and row['championId'] > 0
            },
        }
        if isinstance(snapshot.get('itemGold'), dict):
            merged['itemGold'] = snapshot['itemGold']
        return merged


def _snapshot_pending_count(snapshot: dict[str, Any] | None) -> int:
    if not isinstance(snapshot, dict):
        return 0
    phase = snapshot.get('phase')
    if phase == 'match':
        rows = list(snapshot.get('teamOne') or ()) + list(snapshot.get('teamTwo') or ())
    elif phase == 'champ_select':
        rows = list(snapshot.get('allies') or ())
    else:
        return 0
    return sum(1 for r in rows if isinstance(r, dict) and r.get('historyPending') is True)


def _snapshot_needs_roster_refresh(snapshot: dict[str, Any] | None) -> bool:
    """True when a match snapshot was captured with incomplete 2999 placeholder rows or missing gameflow/PUUIDs.

    Never requires 10 players in Custom / Practice Tool or partial gameflow tests, and ignores bots
    or confirmed 403/404 hidden rows.
    """
    if not isinstance(snapshot, dict) or snapshot.get('phase') != 'match':
        return False
    if snapshot.get('gameflowReady') is False:
        return True
    rows = [
        r for r in (list(snapshot.get('teamOne') or ()) + list(snapshot.get('teamTwo') or ()))
        if isinstance(r, dict)
    ]
    for r in rows:
        if r.get('isBot') is True:
            continue
        if r.get('reason') == 'no_puuid' and not is_valid_puuid(r.get('puuid')):
            return True
    return False


LIVE_ITEM_GOLD_STALE_S = 30.0


class RankedStatsService:
    """Non-blocking background wrapper for the overlay main loop."""

    def __init__(
        self,
        client: LocalRankedClient | None = None,
        *,
        retry_delays: tuple[float, ...] = DEFAULT_MATCH_RETRY_DELAYS,
        bp_retry_delays: tuple[float, ...] = DEFAULT_BP_RETRY_DELAYS,
        live_stale_ttl: float = LIVE_ITEM_GOLD_STALE_S,
        clock: Callable[[], float] = time.monotonic,
        log_fn: Callable[[str], None] | None = None,
        sgp_enabled: bool | Callable[[], bool] | None = None,
    ):
        self.client = client or LocalRankedClient(
            log_fn=log_fn,
            sgp_enabled=(True if sgp_enabled is None else sgp_enabled),
        )
        if log_fn is not None and getattr(self.client, 'log_fn', None) is None:
            try:
                self.client.log_fn = log_fn
            except Exception:
                pass
        self._retry_delays = tuple(max(0.0, float(d)) for d in retry_delays)
        self._bp_retry_delays = tuple(max(0.0, float(d)) for d in bp_retry_delays)
        self._live_stale_ttl = max(5.0, float(live_stale_ttl))
        self._clock = clock
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='ranked-stats-bg')
        self._live_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='ranked-live-bg')
        self._active_key: Any = None
        self._snapshot: dict[str, Any] | None = None
        self._in_flight: bool = False
        self._last_requested_at: float = 0.0
        self._retry_count: int = 0
        self._next_retry_at: float = 0.0
        self._roster_retry_count: int = 0
        self._next_roster_retry_at: float = 0.0
        self._live_in_flight: bool = False
        self._live_fetched_at: float = 0.0
        self._live_success_at: float = 0.0
        self._live_playerlist: list[dict[str, Any]] | None = None
        self._live_item_gold: dict[str, Any] | None = None
        self._generation: int = 0

    def reset(self) -> None:
        with self._lock:
            self._generation += 1
            self._active_key = None
            self._snapshot = None
            self._in_flight = False
            self._last_requested_at = 0.0
            self._retry_count = 0
            self._next_retry_at = 0.0
            self._roster_retry_count = 0
            self._next_roster_retry_at = 0.0
            self._live_in_flight = False
            self._live_playerlist = None
            self._live_item_gold = None
            self._live_fetched_at = 0.0
            self._live_success_at = 0.0
        if hasattr(self.client, '_last_live_playerlist'):
            self.client._last_live_playerlist = None

    def notify_lcu_recovered(self) -> None:
        """Allow an immediate bounded roster re-read when LCU credentials recover mid-match."""
        with self._lock:
            if _snapshot_needs_roster_refresh(self._snapshot):
                self._next_roster_retry_at = 0.0
                if self._roster_retry_count >= len(self._retry_delays):
                    self._roster_retry_count = max(0, len(self._retry_delays) - 1)

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
        self._live_executor.shutdown(wait=False, cancel_futures=True)
        if hasattr(self.client, 'close'):
            try:
                self.client.close()
            except Exception:
                pass

    def current_live_playerlist(self) -> list[dict[str, Any]] | None:
        with self._lock:
            return self._live_playerlist

    def current_item_gold(self) -> dict[str, Any] | None:
        now = self._clock()
        with self._lock:
            if (
                self._live_item_gold is not None
                and self._live_success_at > 0.0
                and (now - self._live_success_at) > self._live_stale_ttl
            ):
                self._live_item_gold = None
            return self._live_item_gold

    def request_live_item_gold(self, *, min_interval: float = 1.5) -> dict[str, Any] | None:
        """Throttled non-blocking poll of local 2999 `liveclientdata/playerlist` for visible item gold.

        Separates `last_attempt_ts` (`_live_fetched_at`) from `last_success_ts` (`_live_success_at`)
        so prolonged 2999 disconnects expire stale item gold to `None` instead of showing frozen diffs.
        """
        now = self._clock()
        with self._lock:
            if (
                self._live_item_gold is not None
                and self._live_success_at > 0.0
                and (now - self._live_success_at) > self._live_stale_ttl
            ):
                self._live_item_gold = None
            if self._live_in_flight or (now - self._live_fetched_at < min_interval):
                return self._live_item_gold
            self._live_in_flight = True
            self._live_fetched_at = now
            gen = self._generation

        def _work() -> None:
            playerlist = None
            gold_summary = None
            try:
                playerlist = self.client.fetch_live_playerlist()
            except Exception:
                playerlist = None
            if playerlist:
                try:
                    from ranked_insights import compute_live_teams_item_gold
                    gold_summary = compute_live_teams_item_gold(playerlist)
                except Exception:
                    gold_summary = None
            done_ts = self._clock()
            with self._lock:
                if gen != self._generation:
                    return
                self._live_in_flight = False
                if playerlist is not None:
                    self._live_playerlist = playerlist
                    self._live_success_at = done_ts
                if gold_summary is not None:
                    self._live_item_gold = gold_summary
                    self._live_success_at = done_ts
                elif (
                    self._live_item_gold is not None
                    and self._live_success_at > 0.0
                    and (done_ts - self._live_success_at) > self._live_stale_ttl
                ):
                    self._live_item_gold = None

        self._live_executor.submit(_work)
        return self.current_item_gold()

    def current(self) -> dict[str, Any] | None:
        with self._lock:
            return self._snapshot

    def _client_in_backoff(self) -> bool:
        fn = getattr(self.client, 'in_backoff', None)
        if callable(fn):
            try:
                return bool(fn())
            except Exception:
                return False
        return False

    def request_champ_select(
        self,
        queue_id: int | None,
        signature: Any,
        *,
        anonymous: bool | None = None,
        min_interval: float = 2.5,
        bp_team: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        key = ('champ_select', queue_id, signature)
        now = self._clock()
        is_retry = False
        attempt = 0
        prev_snapshot: dict[str, Any] | None = None
        with self._lock:
            # Entering or staying in champ_select invalidates any previous match's 2999 live caches.
            if self._live_playerlist is not None or self._live_item_gold is not None:
                self._live_playerlist = None
                self._live_item_gold = None
                self._live_fetched_at = 0.0
                if hasattr(self.client, '_last_live_playerlist'):
                    self.client._last_live_playerlist = None
            if anonymous is True:
                self._active_key = key
                self._snapshot = {'phase': 'champ_select', 'queueId': queue_id, 'anonymous': True, 'allies': []}
                self._retry_count = 0
                self._next_retry_at = 0.0
                return self._snapshot
            if (
                self._active_key != key
                and self._snapshot is not None
                and self._snapshot.get('phase') == 'champ_select'
                and self._snapshot.get('queueId') == queue_id
                and not self._snapshot.get('anonymous')
                and isinstance(bp_team, list)
                and bp_team
                and hasattr(self.client, 'reorder_cached_champ_select')
            ):
                reordered = self.client.reorder_cached_champ_select(
                    self._snapshot, bp_team, queue_id=queue_id,
                )
                if reordered is not None:
                    self._active_key = key
                    self._snapshot = reordered
            if self._active_key == key and self._snapshot is not None:
                current_snap = self._snapshot
                pending = _snapshot_pending_count(current_snap)
                if (
                    pending > 0
                    and not self._in_flight
                    and self._retry_count < len(self._bp_retry_delays)
                    and now >= self._next_retry_at
                    and not self._client_in_backoff()
                ):
                    is_retry = True
                    attempt = self._retry_count + 1
                    self._retry_count = attempt
                    self._in_flight = True
                    self._last_requested_at = now
                    prev_snapshot = current_snap
                    gen = self._generation
                else:
                    return current_snap
            else:
                if self._in_flight or now - self._last_requested_at < min_interval:
                    return None
                self._in_flight = True
                self._last_requested_at = now
                gen = self._generation

        def _work() -> None:
            try:
                if is_retry and prev_snapshot is not None and hasattr(self.client, 'retry_pending_champ_select'):
                    data = self.client.retry_pending_champ_select(prev_snapshot, attempt=attempt)
                else:
                    data = self.client.query_champ_select(queue_id=queue_id)
            except Exception:
                data = None
            done_at = self._clock()
            with self._lock:
                if gen != self._generation:
                    return
                self._in_flight = False
                # B3: Only lock _active_key when we obtained a valid non-empty roster (or explicit anonymity).
                # Empty allies / transient LCU failure remains retryable after min_interval.
                if data is not None and (data.get('anonymous') is True or bool(data.get('allies'))):
                    if not is_retry:
                        self._retry_count = 0
                    self._active_key = key
                    self._snapshot = data
                    if _snapshot_pending_count(data) > 0 and self._retry_count < len(self._bp_retry_delays):
                        self._next_retry_at = done_at + self._bp_retry_delays[self._retry_count]
                    else:
                        self._next_retry_at = 0.0
                elif is_retry and self._retry_count < len(self._bp_retry_delays):
                    self._next_retry_at = done_at + self._bp_retry_delays[self._retry_count]

        self._executor.submit(_work)
        with self._lock:
            return self._snapshot if self._active_key == key else None

    def request_match(self, signature: Any, *, self_champion_id: int | None = None, min_interval: float = 4.0) -> dict[str, Any] | None:
        key = ('match', signature)
        now = self._clock()
        is_retry = False
        is_roster_retry = False
        attempt = 0
        prev_snapshot: dict[str, Any] | None = None
        with self._lock:
            if self._active_key == key and self._snapshot is not None:
                current_snap = self._snapshot
                needs_roster = _snapshot_needs_roster_refresh(current_snap)
                pending = _snapshot_pending_count(current_snap)
                if (
                    needs_roster
                    and not self._in_flight
                    and self._roster_retry_count < len(self._retry_delays)
                    and now >= self._next_roster_retry_at
                    and not self._client_in_backoff()
                ):
                    is_roster_retry = True
                    attempt = self._roster_retry_count + 1
                    self._roster_retry_count = attempt
                    self._in_flight = True
                    self._last_requested_at = now
                    prev_snapshot = current_snap
                    gen = self._generation
                elif (
                    pending > 0
                    and not self._in_flight
                    and self._retry_count < len(self._retry_delays)
                    and now >= self._next_retry_at
                    and not self._client_in_backoff()
                ):
                    is_retry = True
                    attempt = self._retry_count + 1
                    self._retry_count = attempt
                    self._in_flight = True
                    self._last_requested_at = now
                    prev_snapshot = current_snap
                    gen = self._generation
                else:
                    return current_snap
            else:
                if self._in_flight or now - self._last_requested_at < min_interval:
                    return None
                self._in_flight = True
                self._last_requested_at = now
                gen = self._generation

        def _work() -> None:
            try:
                if is_retry and prev_snapshot is not None and hasattr(self.client, 'retry_pending_match'):
                    data = self.client.retry_pending_match(prev_snapshot, attempt=attempt)
                else:
                    data = self.client.query_match(self_champion_id=self_champion_id)
            except Exception:
                data = None
            done_at = self._clock()
            with self._lock:
                if gen != self._generation:
                    return
                self._in_flight = False
                # B3: Only lock _active_key when we obtained at least one non-empty team.
                # Empty rosters during GameStart transitions retry cleanly after min_interval.
                if data is not None and (bool(data.get('teamOne')) or bool(data.get('teamTwo'))):
                    if not is_retry and not is_roster_retry:
                        self._retry_count = 0
                        self._roster_retry_count = 0
                    self._active_key = key
                    self._snapshot = data
                    live_from_match = getattr(self.client, '_last_live_playerlist', None)
                    if (
                        not is_retry
                        and isinstance(live_from_match, list)
                        and live_from_match
                        and (self._live_playerlist is None or self._live_fetched_at == 0.0)
                    ):
                        self._live_playerlist = list(live_from_match)
                        self._live_success_at = done_at
                    if self._live_item_gold is None and isinstance(data.get('itemGold'), dict):
                        self._live_item_gold = data['itemGold']
                        self._live_success_at = done_at
                    if _snapshot_pending_count(data) > 0 and self._retry_count < len(self._retry_delays):
                        self._next_retry_at = done_at + self._retry_delays[self._retry_count]
                    else:
                        self._next_retry_at = 0.0
                    if _snapshot_needs_roster_refresh(data) and self._roster_retry_count < len(self._retry_delays):
                        self._next_roster_retry_at = done_at + self._retry_delays[self._roster_retry_count]
                    else:
                        self._next_roster_retry_at = 0.0
                elif is_retry and self._retry_count < len(self._retry_delays):
                    self._next_retry_at = done_at + self._retry_delays[self._retry_count]
                elif is_roster_retry and self._roster_retry_count < len(self._retry_delays):
                    self._next_roster_retry_at = done_at + self._retry_delays[self._roster_retry_count]

        self._executor.submit(_work)
        with self._lock:
            return self._snapshot if self._active_key == key else None
