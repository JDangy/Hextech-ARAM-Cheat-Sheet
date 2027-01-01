"""Local idle-time direct ranked data auto-updater (Route 2: zero GitHub dependency).

Responsibilities:
  - Lightweight 1-2 request remote version probe (QQ 101 Darius detail + OP.GG ranked overview)
    against installed game build and active local snapshot patch/date.
  - Shared single-pass 3-in-1 fetch:
      * Each champion's QQ 101 `champDetail_{id}.js` is fetched AT MOST ONCE and parsed in memory
        to feed Counters, Runes, Solo-Kill `ikillrate`, and Playtime Curves simultaneously.
      * Each active `(champion, lane)` on OP.GG is fetched once for details (Runes + Playtime Curve),
        once for `/counters`, and (for bottom/utility) once for `/synergies`.
      * CommunityDragon `items.json` / `perks.json` / `perkstyles.json` fetched once; comp tags
        reuse existing snapshot metadata and only query newly-released champions.
  - True incremental icon backfill: skips all locally bundled or already-cached PNGs and downloads
    ONLY missing perk IDs (normalized to 64x64 RGBA) and missing hero portraits into
    `PROBE / 'ranked-assets' / 'perks|hero'`.
  - Match-time zero disturbance: checks `pause_check()` around every champion/request; entering
    `champ_select`/`loading`/`in_game`/`death` immediately suspends sync, keeps resumable
    checkpoints in `PROBE / 'ranked-sync-cache'`, and resumes when idle.
  - Strict validation gate (`validate_ranked_bundle`) before atomic `os.replace()` commit into
    `PROBE / 'ranked-data'` and in-process cache invalidation for live hot-reload.

Self-contained in `src/` — NEVER imports from `cloud/`.
"""
from __future__ import annotations

import argparse
import contextlib
import errno
import hashlib
import io
import json
import os
import random
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from PIL import Image

import ranked_counter_data as rcd
import ranked_insights as ri
import ranked_runes as rr
from runtime_paths import HERE, PROBE, ROOT

QQ101_CHAMPION_LIST_URL = 'https://game.gtimg.cn/images/lol/act/img/js/heroList/hero_list.js'
QQ101_DETAIL_URL = 'https://lol.qq.com/act/lbp/common/guides/champDetail/champDetail_{id}.js'
QQ101_PROBE_CHAMPION_ID = 122  # Darius — always present in QQ 101 static CDN

OPGG_RANKED_URL = 'https://lol-api-champion.op.gg/api/{region}/champions/ranked'
OPGG_CHAMPION_LANE_URL = 'https://lol-api-champion.op.gg/api/{region}/champions/ranked/{id}/{position}'
OPGG_COUNTERS_URL = 'https://lol-api-champion.op.gg/api/{region}/champions/ranked/{id}/{position}/counters'
OPGG_SYNERGIES_URL = 'https://lol-api-champion.op.gg/api/{region}/champions/ranked/{id}/{position}/synergies'

CDRAGON_BASE = 'https://raw.communitydragon.org/latest/plugins/rcp-be-lol-game-data/global/default/'
CDRAGON_PERKS_URL = CDRAGON_BASE + 'v1/perks.json'
CDRAGON_PERKSTYLES_URL = CDRAGON_BASE + 'v1/perkstyles.json'
CDRAGON_ITEMS_URL = CDRAGON_BASE + 'v1/items.json'
CDRAGON_CHAMPION_URL = CDRAGON_BASE + 'v1/champions/{id}.json'
CDRAGON_CHAMPION_ICON_URL = CDRAGON_BASE + 'v1/champion-icons/{id}.png'
DDRAGON_VERSIONS_URL = 'https://ddragon.leagueoflegends.com/api/versions.json'
DDRAGON_CHAMPION_FULL_URL = 'https://ddragon.leagueoflegends.com/cdn/{version}/data/en_US/championFull.json'
DDRAGON_SPELL_ICON_URL = 'https://ddragon.leagueoflegends.com/cdn/{version}/img/spell/{file}'

STANDARD_SR_SPELL_FILES: dict[int, str] = {
    1: 'SummonerBoost.png',
    3: 'SummonerExhaust.png',
    4: 'SummonerFlash.png',
    6: 'SummonerHaste.png',
    7: 'SummonerHeal.png',
    11: 'SummonerSmite.png',
    12: 'SummonerTeleport.png',
    14: 'SummonerDot.png',
    21: 'SummonerBarrier.png',
}

USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) HextechCheatSheet-RankedUpdater/1.0'
PNG_MAGIC = b'\x89PNG\r\n\x1a\n'

AUTO_REFRESH_DAYS = 7
MIN_VALID_CHAMPIONS = 150
MIN_VALID_ITEM_PRICES = 300
DEFAULT_PERK_ICON_SIZE = 64
MAX_HISTORY_ENTRIES = 20
DEFAULT_WORKERS = 3
DEFAULT_DELAY = 0.14
DEFAULT_JITTER = 0.08
ACTIVE_MATCH_STATES = frozenset(('champ_select', 'loading', 'waiting', 'in_game', 'death'))

_PATCH_RE = re.compile(r'^(\d+)\.(\d+)')
_INITIAL_PROBE = PROBE
_CACHE_REVISION = 0


def cache_revision() -> int:
    """Monotonic counter incremented whenever `invalidate_ranked_caches()` runs."""
    return _CACHE_REVISION


def _active_probe_dir(probe_dir: Path | None = None) -> Path:
    if probe_dir is not None:
        return Path(probe_dir)
    if PROBE != _INITIAL_PROBE:
        return PROBE
    env_probe = os.environ.get('LOL_PROBE')
    return Path(env_probe) if env_probe else PROBE


def ranked_data_dir(probe_dir: Path | None = None) -> Path:
    return _active_probe_dir(probe_dir) / 'ranked-data'


def ranked_assets_dir(probe_dir: Path | None = None) -> Path:
    return _active_probe_dir(probe_dir) / 'ranked-assets'


def ranked_cache_dir(probe_dir: Path | None = None) -> Path:
    return _active_probe_dir(probe_dir) / 'ranked-sync-cache'


def sync_status_path(probe_dir: Path | None = None) -> Path:
    return ranked_data_dir(probe_dir) / 'sync-status.json'


def sync_command_path(probe_dir: Path | None = None) -> Path:
    return ranked_data_dir(probe_dir) / 'sync-command.json'


def sync_pause_flag_path(probe_dir: Path | None = None) -> Path:
    return ranked_data_dir(probe_dir) / 'sync-pause.flag'


def manifest_path(probe_dir: Path | None = None) -> Path:
    return ranked_data_dir(probe_dir) / 'manifest.json'


def parse_patch_tuple(raw: Any) -> tuple[int, int] | None:
    if not isinstance(raw, str):
        return None
    m = _PATCH_RE.match(raw.strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def normalize_patch_label(raw: Any) -> str:
    tup = parse_patch_tuple(raw)
    if tup is not None:
        return f'{tup[0]}.{tup[1]}'
    return str(raw).strip() if isinstance(raw, str) else ''


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _now_iso_utc(now_utc: datetime | None = None) -> str:
    dt = now_utc if isinstance(now_utc, datetime) else datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    max_attempts: int = 8,
    base_delay: float = 0.025,
    max_delay: float = 0.10,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    try:
        with tmp.open('wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        attempts = max(1, int(max_attempts))
        for attempt in range(attempts):
            try:
                os.replace(tmp, path)
                return
            except OSError as err:
                winerr = getattr(err, 'winerror', None)
                retryable = (
                    isinstance(err, PermissionError)
                    or winerr in (5, 32)
                    or err.errno in (errno.EACCES, errno.EPERM, errno.EBUSY)
                )
                if not retryable or attempt >= attempts - 1:
                    raise
                delay = min(float(max_delay), float(base_delay) * (1.5 ** attempt))
                sleep(delay)
    finally:
        with contextlib.suppress(OSError):
            if tmp.exists():
                tmp.unlink()


def atomic_write_json(path: Path, doc: Any, *, compact: bool = True) -> bytes:
    if compact:
        encoded = json.dumps(doc, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    else:
        encoded = json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8')
    atomic_write_bytes(path, encoded)
    return encoded


def read_json_safe(path: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
        return raw if isinstance(raw, dict) else None
    except (OSError, ValueError):
        return None


def invalidate_ranked_caches() -> None:
    """Invalidate in-process LRU caches so hot-updated snapshots & icons take effect immediately."""
    global _CACHE_REVISION
    _CACHE_REVISION += 1
    with contextlib.suppress(Exception):
        rcd.clear_snapshot_cache()
    with contextlib.suppress(Exception):
        rr.clear_rune_snapshot_cache()
    with contextlib.suppress(Exception):
        ri.clear_insights_snapshot_cache()
    with contextlib.suppress(Exception):
        import ranked_counter
        if hasattr(ranked_counter, 'clear_late_pick_cache'):
            ranked_counter.clear_late_pick_cache()
    with contextlib.suppress(Exception):
        import ranked_rune_overlay
        ranked_rune_overlay.clear_perk_icon_cache()
    with contextlib.suppress(Exception):
        import ranked_ui_style
        ranked_ui_style.clear_portrait_cache()
    with contextlib.suppress(Exception):
        import ranked_spell_stopwatch
        ranked_spell_stopwatch.clear_spell_icon_cache()


class SyncPausedError(Exception):
    """Raised cleanly when sync is paused due to match start or explicit user request."""

    def __init__(self, reason: str = 'paused'):
        super().__init__(reason)
        self.reason = reason


class PoliteFetcher:
    """Rate-limited HTTPS GET client with exponential backoff, resumable disk cache, and pause checks."""

    def __init__(
        self,
        *,
        delay: float = DEFAULT_DELAY,
        jitter: float = DEFAULT_JITTER,
        timeout: float = 12.0,
        max_retries: int = 3,
        cache_dir: Path | None = None,
        urlopen: Callable[..., Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        pause_check: Callable[[], str | bool | None] | None = None,
    ):
        self.delay = max(0.0, float(delay))
        self.jitter = max(0.0, float(jitter))
        self.timeout = float(timeout)
        self.max_retries = max(1, int(max_retries))
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self._urlopen = urlopen or urllib.request.urlopen
        self._sleep = sleep
        self._pause_check = pause_check
        self._rate_lock = threading.Lock()
        self._next_allowed = 0.0

    def check_paused(self) -> None:
        if self._pause_check is None:
            return
        res = self._pause_check()
        if res:
            reason = res if isinstance(res, str) else 'in_match'
            raise SyncPausedError(reason)

    def _sleep_interruptible(self, seconds: float) -> None:
        if seconds <= 0:
            return
        if self._sleep is not time.sleep:
            self.check_paused()
            self._sleep(seconds)
            self.check_paused()
            return
        deadline = time.monotonic() + seconds
        while True:
            self.check_paused()
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            self._sleep(min(0.15, rem))

    def _cache_path(self, cache_key: str) -> Path | None:
        if self.cache_dir is None:
            return None
        safe = ''.join(ch if ch.isalnum() or ch in ('-', '_', '.') else '_' for ch in cache_key)
        return self.cache_dir / safe

    def read_cache(self, cache_key: str) -> str | None:
        path = self._cache_path(cache_key)
        if path is None or not path.is_file():
            return None
        try:
            return path.read_text(encoding='utf-8')
        except OSError:
            return None

    def write_cache(self, cache_key: str, text: str) -> None:
        path = self._cache_path(cache_key)
        if path is None:
            return
        with contextlib.suppress(OSError):
            atomic_write_bytes(path, text.encode('utf-8'))

    def _wait_slot(self) -> None:
        self.check_paused()
        if self.delay <= 0 and self.jitter <= 0:
            return
        with self._rate_lock:
            now = time.monotonic()
            wait = max(0.0, self._next_allowed - now)
            step = self.delay + (random.uniform(0.0, self.jitter) if self.jitter > 0 else 0.0)
            self._next_allowed = max(now, self._next_allowed) + step
        if wait > 0:
            self._sleep_interruptible(wait)

    def get_text(self, url: str, *, cache_key: str | None = None, timeout: float | None = None) -> str | None:
        self.check_paused()
        if cache_key:
            cached = self.read_cache(cache_key)
            if cached is not None:
                return cached
        eff_timeout = float(timeout) if timeout is not None else self.timeout
        for attempt in range(self.max_retries):
            self._wait_slot()
            req = urllib.request.Request(
                url,
                headers={
                    'User-Agent': USER_AGENT,
                    'Accept': 'application/json, text/javascript, */*;q=0.8',
                },
                method='GET',
            )
            try:
                with self._urlopen(req, timeout=eff_timeout) as resp:
                    raw = resp.read()
                text = raw.decode('utf-8', errors='replace') if isinstance(raw, (bytes, bytearray)) else str(raw)
                if cache_key:
                    self.write_cache(cache_key, text)
                return text
            except SyncPausedError:
                raise
            except urllib.error.HTTPError as err:
                if err.code in (403, 404):
                    return None
                if err.code in (429, 500, 502, 503, 504) and attempt + 1 < self.max_retries:
                    backoff = (1.0 * (2 ** attempt)) + random.uniform(0.05, 0.25)
                    self._sleep_interruptible(backoff)
                    continue
                return None
            except (OSError, TimeoutError, ValueError):
                if attempt + 1 < self.max_retries:
                    backoff = (0.7 * (2 ** attempt)) + random.uniform(0.05, 0.2)
                    self._sleep_interruptible(backoff)
                    continue
                return None
        return None

    def get_bytes(self, url: str, *, timeout: float | None = None) -> bytes | None:
        self.check_paused()
        eff_timeout = float(timeout) if timeout is not None else self.timeout
        for attempt in range(self.max_retries):
            self._wait_slot()
            req = urllib.request.Request(
                url,
                headers={'User-Agent': USER_AGENT, 'Accept': 'image/png,*/*'},
                method='GET',
            )
            try:
                with self._urlopen(req, timeout=eff_timeout) as resp:
                    raw = resp.read()
                if isinstance(raw, (bytes, bytearray)):
                    return bytes(raw)
                return None
            except SyncPausedError:
                raise
            except urllib.error.HTTPError as err:
                if err.code in (403, 404):
                    return None
                if err.code in (429, 500, 502, 503, 504) and attempt + 1 < self.max_retries:
                    self._sleep_interruptible(0.8 * (2 ** attempt))
                    continue
                return None
            except (OSError, TimeoutError, ValueError):
                if attempt + 1 < self.max_retries:
                    self._sleep_interruptible(0.6 * (2 ** attempt))
                    continue
                return None
        return None


# ---------------------------------------------------------------------------
# Active Local Snapshot Inspection & Lightweight Remote Version Probe
# ---------------------------------------------------------------------------

def _extract_qq101_meta(payload: dict[str, Any]) -> tuple[str, str]:
    """Extract (patch, dtstatdate) from a parsed QQ 101 champDetail JSON object."""
    root = payload.get('list') if isinstance(payload.get('list'), dict) else payload
    patch = normalize_patch_label(
        payload.get('gameVer') or payload.get('version') or root.get('version') or ''
    )
    stat_date = str(
        payload.get('dtstatdate') or payload.get('date') or root.get('dtstatdate') or ''
    ).strip()
    lane_raw = root.get('championLane')
    if isinstance(lane_raw, dict):
        for stats in lane_raw.values():
            if not isinstance(stats, dict):
                continue
            if not patch and stats.get('gameversion'):
                patch = normalize_patch_label(str(stats['gameversion']))
            if not stat_date and stats.get('dtstatdate'):
                stat_date = str(stats['dtstatdate']).strip()
            if patch and stat_date:
                break
    return patch, stat_date


def inspect_local_ranked_meta(probe_dir: Path | None = None) -> dict[str, Any]:
    """Inspect currently active ranked snapshots (prioritizing `PROBE/ranked-data` over bundled data)."""
    probe = _active_probe_dir(probe_dir)
    data_dir = ranked_data_dir(probe)
    active_dir = rcd.active_ranked_data_dir(probe)
    hot_base = active_dir if active_dir is not None else data_dir
    mf = read_json_safe(hot_base / 'manifest.json') or read_json_safe(data_dir / 'manifest.json') or {}

    counter_snap = None
    runes_snap = None
    insights_snap = None
    using_hot = False

    hot_c = hot_base / 'ranked-counters-dual.json'
    hot_r = hot_base / 'ranked-runes-dual.json'
    hot_i = hot_base / 'ranked-insights-dual.json'
    if hot_c.is_file() and hot_r.is_file() and hot_i.is_file():
        with contextlib.suppress(OSError, ValueError):
            counter_snap = rcd.load_counter_snapshot('dual', path=hot_c)
            runes_snap = rr.load_rune_snapshot(path=hot_r)
            insights_snap = ri.load_insights_snapshot(path=hot_i)
            using_hot = True

    if counter_snap is None:
        counter_snap = rcd.load_counter_snapshot('dual')
    if runes_snap is None:
        runes_snap = rr.load_rune_snapshot()
    if insights_snap is None:
        insights_snap = ri.load_insights_snapshot()

    patches = [
        normalize_patch_label(s.get('patch'))
        for s in (counter_snap, runes_snap, insights_snap)
        if isinstance(s, dict) and s.get('patch')
    ]
    parsed_patches = [p for p in (parse_patch_tuple(x) for x in patches) if p is not None]
    if parsed_patches:
        oldest = min(parsed_patches)
        active_patch = f'{oldest[0]}.{oldest[1]}'
    else:
        active_patch = normalize_patch_label(mf.get('patch')) or (patches[0] if patches else '')

    gen_dates = [
        str(s.get('generatedAt') or '')
        for s in (counter_snap, runes_snap, insights_snap)
        if isinstance(s, dict) and s.get('generatedAt')
    ]
    if using_hot and mf.get('updatedAt'):
        generated_at = str(mf['updatedAt'])
    else:
        parsed_dts = [(dt, raw) for raw in gen_dates if (dt := _parse_iso_utc(raw)) is not None]
        generated_at = min(parsed_dts, key=lambda item: item[0])[1] if parsed_dts else ''

    degraded_source = None
    if using_hot:
        degraded_source = mf.get('degradedSource') or counter_snap.get('degradedSource')
    else:
        degraded_source = counter_snap.get('degradedSource')
    if not degraded_source and counter_snap.get('source') == 'qq101':
        degraded_source = 'qq101'

    has_valid_bundle = (
        len(counter_snap.get('champions') or {}) >= MIN_VALID_CHAMPIONS
        and len(runes_snap.get('champions') or {}) >= MIN_VALID_CHAMPIONS
        and len(insights_snap.get('champions') or {}) >= MIN_VALID_CHAMPIONS
    )

    return {
        'hasValidBundle': has_valid_bundle,
        'usingHotData': using_hot,
        'patch': active_patch,
        'generatedAt': generated_at,
        'qq101Date': str(mf.get('qq101Date') or '') if using_hot else '',
        'degradedSource': degraded_source,
        'sources': list(mf.get('sources') or []) if using_hot else (
            ['qq101'] if degraded_source == 'qq101' else ['qq101', 'opgg']
        ),
        'manifest': mf if using_hot else None,
        '_counterSnapshot': counter_snap,
        '_insightsSnapshot': insights_snap,
    }


def probe_remote_version(
    fetcher: PoliteFetcher | None = None,
    *,
    region: str = rcd.DEFAULT_OPGG_REGION,
    tier: str = rcd.DEFAULT_OPGG_TIER,
    installed_build: str | None = None,
    probe_dir: Path | None = None,
    local_meta: dict[str, Any] | None = None,
    now_utc: datetime | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Send 1-2 lightweight requests to check if remote ranked data is newer than local snapshot.

    Requests sent:
      1. QQ 101 `champDetail_122.js` (extracts `gameversion` + `dtstatdate`)
      2. OP.GG `/api/{region}/champions/ranked?tier={tier}` (extracts `meta.version` + roster)
    """
    http = fetcher or PoliteFetcher(delay=0.0, jitter=0.0, timeout=10.0, max_retries=2)
    local = local_meta if local_meta is not None else inspect_local_ranked_meta(probe_dir)

    if installed_build is None:
        try:
            import data_update
            installed_build = data_update.installed_game_build()
        except Exception:
            installed_build = None

    installed_tuple = parse_patch_tuple(installed_build)
    installed_patch = f'{installed_tuple[0]}.{installed_tuple[1]}' if installed_tuple else ''

    # Request 1: QQ 101 Darius detail
    qq_patch = ''
    qq_date = ''
    qq122_text = http.get_text(QQ101_DETAIL_URL.format(id=QQ101_PROBE_CHAMPION_ID))
    if qq122_text:
        with contextlib.suppress(ValueError, TypeError):
            qq_doc = rcd.parse_qq101_js(qq122_text)
            qq_patch, qq_date = _extract_qq101_meta(qq_doc)

    # Request 2: OP.GG ranked overview (single request; graceful failure if unreachable)
    opgg_patch = ''
    opgg_reachable = False
    opgg_overview_doc: dict[str, Any] | None = None
    opgg_champion_ids: list[int] = []
    query = f'?tier={urllib.parse.quote(tier)}' if tier else ''
    overview_url = OPGG_RANKED_URL.format(region=urllib.parse.quote(region)) + query
    overview_text = http.get_text(overview_url, timeout=min(http.timeout, 10.0))
    if overview_text:
        with contextlib.suppress(ValueError, TypeError):
            parsed_ov = json.loads(overview_text)
            if isinstance(parsed_ov, dict) and isinstance(parsed_ov.get('data'), list) and parsed_ov['data']:
                opgg_overview_doc = parsed_ov
                opgg_reachable = True
                opgg_patch = normalize_patch_label((parsed_ov.get('meta') or {}).get('version') or '')
                opgg_champion_ids = sorted({
                    int(item['id'])
                    for item in parsed_ov['data']
                    if isinstance(item, dict) and isinstance(item.get('id'), int) and item['id'] > 0
                })

    # Choose canonical remote patch (prefer higher of OP.GG / QQ 101)
    op_tuple = parse_patch_tuple(opgg_patch)
    qq_tuple = parse_patch_tuple(qq_patch)
    if op_tuple and qq_tuple:
        remote_tuple = max(op_tuple, qq_tuple)
        remote_patch = f'{remote_tuple[0]}.{remote_tuple[1]}'
    elif op_tuple:
        remote_tuple = op_tuple
        remote_patch = f'{op_tuple[0]}.{op_tuple[1]}'
    elif qq_tuple:
        remote_tuple = qq_tuple
        remote_patch = f'{qq_tuple[0]}.{qq_tuple[1]}'
    else:
        remote_tuple = None
        remote_patch = opgg_patch or qq_patch

    local_patch = str(local.get('patch') or '')
    local_tuple = parse_patch_tuple(local_patch)
    local_qq_date = str(local.get('qq101Date') or '')
    local_gen_dt = _parse_iso_utc(local.get('generatedAt'))
    now_dt = now_utc if isinstance(now_utc, datetime) else datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    age_days = max(0.0, (now_dt - local_gen_dt).total_seconds() / 86400.0) if local_gen_dt else None

    needs_update = False
    reason = 'up_to_date'
    message = '已是最新排位数据'

    if force:
        needs_update = True
        reason = 'manual'
        message = '开始检查排位数据更新'
    elif not local.get('hasValidBundle'):
        needs_update = True
        reason = 'missing_snapshot'
        message = '排位数据尚未就绪，准备后台更新'
    elif not qq122_text and not opgg_reachable:
        needs_update = False
        reason = 'remote_unreachable'
        message = '暂时无法连接数据源，继续使用现有数据'
    elif remote_tuple and local_tuple and remote_tuple > local_tuple:
        needs_update = True
        reason = 'new_patch'
        message = f'检测到新版本 {remote_patch}，准备更新排位数据'
    elif installed_tuple and local_tuple and installed_tuple > local_tuple:
        # Installed game upgraded; sync if remote has reached installed patch or updated stat date
        if (remote_tuple and remote_tuple >= installed_tuple) or (qq_date and qq_date != local_qq_date):
            needs_update = True
            reason = 'client_upgraded'
            message = f'游戏已更新至 {installed_patch}，正在更新排位数据'
        else:
            needs_update = False
            reason = 'waiting_remote_patch'
            message = f'游戏已更新至 {installed_patch}，新版排位数据整理中'
    elif age_days is not None and age_days >= AUTO_REFRESH_DAYS:
        if (qq_date and qq_date != local_qq_date) or not local_qq_date or opgg_reachable:
            needs_update = True
            reason = 'stale_7d'
            message = '正在刷新排位数据'
        else:
            needs_update = False
            reason = 'up_to_date'
            message = '已是最新排位数据'
    else:
        needs_update = False
        reason = 'up_to_date'
        message = '已是最新排位数据'

    return {
        'remotePatch': remote_patch,
        'qq101Patch': qq_patch,
        'qq101Date': qq_date,
        'opggPatch': opgg_patch,
        'opggReachable': opgg_reachable,
        'opggChampionIds': opgg_champion_ids,
        'installedPatch': installed_patch,
        'localPatch': local_patch,
        'localGeneratedAt': local.get('generatedAt') or '',
        'localQq101Date': local_qq_date,
        'localDegraded': local.get('degradedSource'),
        'ageDays': round(age_days, 2) if age_days is not None else None,
        'needsUpdate': needs_update,
        'reason': reason,
        'message': message,
        '_prefetchedQq122': qq122_text,
        '_prefetchedOpggOverview': opgg_overview_doc,
    }


# ---------------------------------------------------------------------------
# Strict Bundle Validation Gate
# ---------------------------------------------------------------------------

def validate_ranked_bundle(
    counters_doc: Any,
    runes_doc: Any,
    insights_doc: Any,
    *,
    min_champions: int = MIN_VALID_CHAMPIONS,
    min_item_prices: int = MIN_VALID_ITEM_PRICES,
) -> dict[str, Any]:
    """Strictly validate all 3 snapshots before atomic cutover. Raises ValueError on any violation."""
    for label, doc in (('counters', counters_doc), ('runes', runes_doc), ('insights', insights_doc)):
        if not isinstance(doc, dict):
            raise ValueError(f'{label} snapshot must be a JSON object')
        sv = doc.get('schemaVersion')
        if type(sv) is not int or sv < 1:
            raise ValueError(f'{label} snapshot invalid schemaVersion: {sv!r}')
        patch = str(doc.get('patch') or '').strip()
        if not patch:
            raise ValueError(f'{label} snapshot missing non-empty patch')

    rcd.validate_snapshot(counters_doc)
    c_champs = counters_doc.get('champions') or {}
    if len(c_champs) < min_champions:
        raise ValueError(f'counters champions count {len(c_champs)} < {min_champions}')

    rr.validate_rune_snapshot(runes_doc)
    r_champs = runes_doc.get('champions') or {}
    if len(r_champs) < min_champions:
        raise ValueError(f'runes champions count {len(r_champs)} < {min_champions}')
    total_rune_pages = 0
    for cid_key, c_entry in r_champs.items():
        if not isinstance(c_entry, dict):
            raise ValueError(f'runes champion {cid_key} invalid object')
        lanes = c_entry.get('lanes') or {}
        if not isinstance(lanes, dict) or not lanes:
            raise ValueError(f'runes champion {cid_key} has no lanes')
        for lane_key, lane_obj in lanes.items():
            if not isinstance(lane_obj, dict):
                raise ValueError(f'runes {cid_key}/{lane_key} invalid lane')
            pages = lane_obj.get('pages')
            if not isinstance(pages, list) or not pages:
                raise ValueError(f'runes {cid_key}/{lane_key} has no pages')
            for page in pages:
                rr.validate_rune_page(page)
                total_rune_pages += 1

    ri.validate_insights_snapshot(insights_doc)
    i_champs = insights_doc.get('champions') or {}
    if len(i_champs) < min_champions:
        raise ValueError(f'insights champions count {len(i_champs)} < {min_champions}')
    item_prices = insights_doc.get('itemPrices') or {}
    if not isinstance(item_prices, dict) or len(item_prices) < min_item_prices:
        raise ValueError(f'insights itemPrices count {len(item_prices) if isinstance(item_prices, dict) else 0} < {min_item_prices}')

    consensus_count = 0
    for c_entry in c_champs.values():
        if not isinstance(c_entry, dict):
            continue
        for l_entry in (c_entry.get('lanes') or {}).values():
            if not isinstance(l_entry, dict):
                continue
            for row in (l_entry.get('counters') or ()):
                if isinstance(row, dict) and row.get('consensus') is True:
                    consensus_count += 1

    solo_kills_count = 0
    for c_entry in i_champs.values():
        if not isinstance(c_entry, dict):
            continue
        for l_entry in (c_entry.get('lanes') or {}).values():
            if isinstance(l_entry, dict) and isinstance(l_entry.get('soloKills'), dict):
                solo_kills_count += len(l_entry['soloKills'])

    ally_synergies = insights_doc.get('allySynergies')
    if ally_synergies is not None:
        if not isinstance(ally_synergies, dict):
            raise ValueError('insights allySynergies must be a JSON object')
        for skey, srow in ally_synergies.items():
            if not isinstance(srow, dict):
                raise ValueError(f'insights allySynergies[{skey!r}] invalid object')
            wr = srow.get('winRate')
            sd = srow.get('shrunkDelta')
            if not isinstance(wr, (int, float)) or isinstance(wr, bool) or not (0.0 <= float(wr) <= 1.0):
                raise ValueError(f'insights allySynergies[{skey!r}] invalid winRate')
            if not isinstance(sd, (int, float)) or isinstance(sd, bool):
                raise ValueError(f'insights allySynergies[{skey!r}] invalid shrunkDelta')

    return {
        'counterChampions': len(c_champs),
        'counterConsensus': consensus_count,
        'runeChampions': len(r_champs),
        'runePages': total_rune_pages,
        'insightsChampions': len(i_champs),
        'soloKills': solo_kills_count,
        'itemPrices': len(item_prices),
        'botSynergies': len(insights_doc.get('botSynergies') or {}),
        'allySynergies': len(ally_synergies or {}),
    }


# ---------------------------------------------------------------------------
# CommunityDragon Metadata & True Incremental Icon Backfill
# ---------------------------------------------------------------------------

def _cdragon_icon_url(icon_path: str) -> str | None:
    if not isinstance(icon_path, str) or not icon_path.strip():
        return None
    marker = '/lol-game-data/assets/'
    lower = icon_path.lower()
    idx = lower.find(marker)
    rel = icon_path[idx + len(marker):].lstrip('/').lower() if idx >= 0 else icon_path.lstrip('/').lower()
    if not rel.endswith('.png'):
        return None
    return CDRAGON_BASE + rel


def resize_perk_png(raw_png: bytes, size: int = DEFAULT_PERK_ICON_SIZE) -> bytes:
    """Normalize downloaded perk PNG to compact 64x64 RGBA PNG."""
    with Image.open(io.BytesIO(raw_png)) as src:
        rgba = src.convert('RGBA')
        if rgba.size == (size, size):
            out_img = rgba
        elif rgba.width == rgba.height:
            out_img = rgba.resize((size, size), Image.Resampling.LANCZOS)
        else:
            canvas = Image.new('RGBA', (size, size), (0, 0, 0, 0))
            scale = min(size / max(1, rgba.width), size / max(1, rgba.height))
            nw = max(1, round(rgba.width * scale))
            nh = max(1, round(rgba.height * scale))
            resized = rgba.resize((nw, nh), Image.Resampling.LANCZOS)
            canvas.alpha_composite(resized, ((size - nw) // 2, (size - nh) // 2))
            out_img = canvas
    buf = io.BytesIO()
    out_img.save(buf, format='PNG', optimize=True)
    return buf.getvalue()


def _is_valid_png_file(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        with path.open('rb') as stream:
            return stream.read(8) == PNG_MAGIC
    except OSError:
        return False


def _existing_perk_icon_dirs(probe_dir: Path | None = None, extra_dirs: list[Path] | None = None) -> list[Path]:
    dirs: list[Path] = [ranked_assets_dir(probe_dir) / 'perks']
    if extra_dirs:
        dirs.extend(Path(d) for d in extra_dirs)
    dirs.extend(rr.perk_asset_search_dirs())
    seen: set[Path] = set()
    out: list[Path] = []
    for d in dirs:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


def _existing_hero_icon_dirs(probe_dir: Path | None = None, extra_dirs: list[Path] | None = None) -> list[Path]:
    dirs: list[Path] = [ranked_assets_dir(probe_dir) / 'hero']
    if extra_dirs:
        dirs.extend(Path(d) for d in extra_dirs)
    asset_root = os.environ.get('LOL_ASSET_ROOT')
    if asset_root:
        dirs.append(Path(asset_root) / 'hero')
    dirs.extend([
        ROOT / 'dist' / 'assets' / 'hero',
        HERE.parent / 'assets' / 'hero',
    ])
    seen: set[Path] = set()
    out: list[Path] = []
    for d in dirs:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


def _existing_spell_icon_dirs(probe_dir: Path | None = None, extra_dirs: list[Path] | None = None) -> list[Path]:
    dirs: list[Path] = [ranked_assets_dir(probe_dir) / 'spells']
    if extra_dirs:
        dirs.extend(Path(d) for d in extra_dirs)
    dirs.extend([
        HERE.parent / 'assets' / 'spells',
        HERE.parent / 'mvp-src' / 'assets' / 'spells',
        ROOT / 'mvp' / 'assets' / 'spells',
        ROOT / 'mvp-src' / 'assets' / 'spells',
    ])
    seen: set[Path] = set()
    out: list[Path] = []
    for d in dirs:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


def _fetch_ddragon_latest_version(fetcher: PoliteFetcher) -> str:
    raw = fetcher.get_text(DDRAGON_VERSIONS_URL, cache_key='ddragon_versions.json')
    if not raw:
        return ''
    with contextlib.suppress(ValueError, TypeError):
        vers = json.loads(raw)
        if isinstance(vers, list) and vers and isinstance(vers[0], str):
            return vers[0].strip()
    return ''


def _fetch_ddragon_ult_cooldowns(fetcher: PoliteFetcher, dd_version: str) -> dict[str, list[int | float]]:
    if not dd_version:
        return {}
    url = DDRAGON_CHAMPION_FULL_URL.format(version=urllib.parse.quote(dd_version))
    raw = fetcher.get_text(url, cache_key=f'ddragon_championFull_{dd_version}.json')
    if not raw:
        return {}
    with contextlib.suppress(ValueError, TypeError):
        return ri.apply_ult_cooldown_fallbacks(ri.extract_champion_ult_cooldowns(json.loads(raw)))
    return {}


def _fetch_ddragon_champion_names(fetcher: PoliteFetcher, dd_version: str) -> dict[str, dict[str, str]]:
    if not dd_version:
        return {}
    url = DDRAGON_CHAMPION_FULL_URL.format(version=urllib.parse.quote(dd_version))
    raw = fetcher.get_text(url, cache_key=f'ddragon_championFull_{dd_version}.json')
    if not raw:
        return {}
    out: dict[str, dict[str, str]] = {}
    with contextlib.suppress(ValueError, TypeError):
        doc = json.loads(raw)
        data = doc.get('data') if isinstance(doc, dict) and isinstance(doc.get('data'), dict) else {}
        for entry in data.values():
            if not isinstance(entry, dict):
                continue
            key_str = str(entry.get('key') or '').strip()
            alias = str(entry.get('id') or '').strip()
            if key_str.isdigit() and int(key_str) > 0 and alias:
                out[key_str] = {'alias': alias}
    return out


def sync_missing_spell_icons(
    fetcher: PoliteFetcher,
    *,
    dd_version: str = '',
    probe_dir: Path | None = None,
    existing_dirs: list[Path] | None = None,
    size: int = DEFAULT_PERK_ICON_SIZE,
) -> dict[str, Any]:
    """Download ONLY standard SR spell PNGs missing from both bundled assets and `PROBE/ranked-assets/spells`."""
    out_dir = ranked_assets_dir(probe_dir) / 'spells'
    search_dirs = _existing_spell_icon_dirs(probe_dir, existing_dirs)
    skipped = 0
    downloaded = 0
    failed: list[int] = []

    missing_ids = []
    for sid in sorted(STANDARD_SR_SPELL_FILES):
        fetcher.check_paused()
        if any(_is_valid_png_file(d / f'{sid}.png') for d in search_dirs):
            skipped += 1
        else:
            missing_ids.append(sid)

    if not missing_ids:
        return {'requested': len(STANDARD_SR_SPELL_FILES), 'downloaded': 0, 'skipped': skipped, 'failed': []}

    ver = dd_version or _fetch_ddragon_latest_version(fetcher)
    if not ver:
        return {'requested': len(STANDARD_SR_SPELL_FILES), 'downloaded': 0, 'skipped': skipped, 'failed': missing_ids}

    for sid in missing_ids:
        fetcher.check_paused()
        url = DDRAGON_SPELL_ICON_URL.format(version=urllib.parse.quote(ver), file=STANDARD_SR_SPELL_FILES[sid])
        raw = fetcher.get_bytes(url)
        if not raw or not raw.startswith(PNG_MAGIC):
            failed.append(sid)
            continue
        try:
            compact = resize_perk_png(raw, size=size)
            atomic_write_bytes(out_dir / f'{sid}.png', compact)
            downloaded += 1
        except Exception:
            failed.append(sid)

    return {
        'requested': len(STANDARD_SR_SPELL_FILES),
        'downloaded': downloaded,
        'skipped': skipped,
        'failed': failed,
    }


def sync_missing_perk_icons(
    perk_ids: set[int],
    icon_urls: dict[int, str],
    fetcher: PoliteFetcher,
    *,
    probe_dir: Path | None = None,
    existing_dirs: list[Path] | None = None,
    size: int = DEFAULT_PERK_ICON_SIZE,
) -> dict[str, Any]:
    """Download ONLY perk PNGs missing from both bundled assets and `PROBE/ranked-assets/perks`."""
    out_dir = ranked_assets_dir(probe_dir) / 'perks'
    search_dirs = _existing_perk_icon_dirs(probe_dir, existing_dirs)
    skipped = 0
    downloaded = 0
    missing_url: list[int] = []
    failed: list[int] = []

    for pid in sorted(perk_ids):
        fetcher.check_paused()
        if any(_is_valid_png_file(d / f'{pid}.png') for d in search_dirs):
            skipped += 1
            continue
        url = icon_urls.get(pid)
        if not url:
            missing_url.append(pid)
            continue
        raw = fetcher.get_bytes(url)
        if not raw or not raw.startswith(PNG_MAGIC):
            failed.append(pid)
            continue
        try:
            compact = resize_perk_png(raw, size=size)
            atomic_write_bytes(out_dir / f'{pid}.png', compact)
            downloaded += 1
        except Exception:
            failed.append(pid)

    return {
        'requested': len(perk_ids),
        'downloaded': downloaded,
        'skipped': skipped,
        'missingUrl': missing_url,
        'failed': failed,
    }


def sync_missing_hero_icons(
    champion_ids: set[int],
    fetcher: PoliteFetcher,
    *,
    probe_dir: Path | None = None,
    existing_dirs: list[Path] | None = None,
) -> dict[str, Any]:
    """Download ONLY hero portraits missing from both bundled hero assets and `PROBE/ranked-assets/hero`."""
    out_dir = ranked_assets_dir(probe_dir) / 'hero'
    search_dirs = _existing_hero_icon_dirs(probe_dir, existing_dirs)
    skipped = 0
    downloaded = 0
    failed: list[int] = []

    for cid in sorted(champion_ids):
        fetcher.check_paused()
        if any(_is_valid_png_file(d / f'{cid}.png') for d in search_dirs):
            skipped += 1
            continue
        raw = fetcher.get_bytes(CDRAGON_CHAMPION_ICON_URL.format(id=cid))
        if not raw or not raw.startswith(PNG_MAGIC):
            failed.append(cid)
            continue
        try:
            atomic_write_bytes(out_dir / f'{cid}.png', raw)
            downloaded += 1
        except Exception:
            failed.append(cid)

    return {
        'requested': len(champion_ids),
        'downloaded': downloaded,
        'skipped': skipped,
        'failed': failed,
    }


def _fetch_cdragon_perks_catalog(fetcher: PoliteFetcher) -> tuple[dict[int, str], dict[int, int], set[int]]:
    perks_raw = fetcher.get_text(CDRAGON_PERKS_URL, cache_key='cdragon_perks.json')
    styles_raw = fetcher.get_text(CDRAGON_PERKSTYLES_URL, cache_key='cdragon_perkstyles.json')
    icon_urls: dict[int, str] = {}
    perk_to_style: dict[int, int] = dict(rr.PERK_TO_STYLE)
    active_ids: set[int] = set()

    if perks_raw:
        with contextlib.suppress(ValueError, TypeError):
            for entry in json.loads(perks_raw):
                if not isinstance(entry, dict):
                    continue
                pid = entry.get('id')
                if isinstance(pid, int) and pid > 0:
                    url = _cdragon_icon_url(entry.get('iconPath') or '')
                    if url:
                        icon_urls[pid] = url

    if styles_raw:
        with contextlib.suppress(ValueError, TypeError):
            doc = json.loads(styles_raw)
            for style in (doc.get('styles') or ()):
                if not isinstance(style, dict):
                    continue
                sid = style.get('id')
                if isinstance(sid, int) and sid > 0:
                    s_url = _cdragon_icon_url(style.get('iconPath') or '')
                    if s_url and sid not in icon_urls:
                        icon_urls[sid] = s_url
                    for slot_idx, slot in enumerate(style.get('slots') or ()):
                        if not isinstance(slot, dict):
                            continue
                        for pid in (slot.get('perks') or ()):
                            if isinstance(pid, int) and pid > 0:
                                active_ids.add(pid)
                                if slot_idx < 4:
                                    perk_to_style[pid] = sid

    return icon_urls, perk_to_style, active_ids


def _fetch_qq101_champion_ids(fetcher: PoliteFetcher) -> list[int]:
    ids, _ = _fetch_qq101_champion_catalog(fetcher)
    return ids


def _fetch_qq101_champion_catalog(fetcher: PoliteFetcher) -> tuple[list[int], dict[str, dict[str, str]]]:
    text = fetcher.get_text(QQ101_CHAMPION_LIST_URL, cache_key='qq101_hero_list.json')
    if not text:
        return [], {}
    try:
        doc = json.loads(text)
    except ValueError:
        return [], {}
    heroes = doc.get('hero') if isinstance(doc, dict) else None
    if not isinstance(heroes, list):
        return [], {}
    ids: list[int] = []
    names: dict[str, dict[str, str]] = {}
    for item in heroes:
        if isinstance(item, dict) and str(item.get('heroId', '')).isdigit():
            cid = int(item['heroId'])
            if cid > 0:
                ids.append(cid)
                alias = str(item.get('alias') or '').strip()
                zh = str(item.get('title') or item.get('name') or '').strip()
                if alias or zh:
                    entry: dict[str, str] = {}
                    if alias:
                        entry['alias'] = alias
                    if zh:
                        entry['zh'] = zh
                    names[str(cid)] = entry
    return sorted(set(ids)), names


# ---------------------------------------------------------------------------
# Sync Status & Command File Helpers (WPF <-> Python coordination)
# ---------------------------------------------------------------------------

def read_sync_status(probe_dir: Path | None = None) -> dict[str, Any]:
    path = sync_status_path(probe_dir)
    doc = read_json_safe(path)
    if doc is not None:
        return doc
    mf = read_json_safe(manifest_path(probe_dir))
    if mf is not None:
        return {
            'state': 'up_to_date',
            'patch': str(mf.get('patch') or ''),
            'updatedAt': str(mf.get('updatedAt') or ''),
            'sources': list(mf.get('sources') or []),
            'degradedSource': mf.get('degradedSource'),
            'message': '已是最新排位数据',
        }
    return {
        'state': 'idle',
        'patch': '',
        'message': '',
    }


def write_sync_status(probe_dir: Path | None, payload: dict[str, Any]) -> None:
    with contextlib.suppress(OSError):
        atomic_write_json(sync_status_path(probe_dir), payload, compact=False)


def write_sync_command(action: str, *, force: bool = True, probe_dir: Path | None = None) -> None:
    if action not in ('start', 'pause'):
        raise ValueError(f'Unsupported sync command action: {action!r}')
    payload = {
        'action': action,
        'force': bool(force),
        'requestedAt': time.time(),
    }
    atomic_write_json(sync_command_path(probe_dir), payload, compact=True)
    flag = sync_pause_flag_path(probe_dir)
    if action == 'pause':
        atomic_write_bytes(flag, b'pause')
    else:
        with contextlib.suppress(OSError):
            if flag.exists():
                flag.unlink()


def consume_sync_command(probe_dir: Path | None = None) -> dict[str, Any] | None:
    path = sync_command_path(probe_dir)
    if not path.is_file():
        return None
    cmd = read_json_safe(path)
    with contextlib.suppress(OSError):
        path.unlink()
    return cmd


def _cleanup_cache_buckets(cache_root: Path, *, keep_bucket: str | None = None) -> None:
    if not cache_root.is_dir():
        return
    for entry in list(cache_root.iterdir()):
        if keep_bucket and entry.name == keep_bucket:
            continue
        with contextlib.suppress(OSError):
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink()


def _same_version_dual_protected(local_meta: dict[str, Any], target_patch: str, *, force: bool) -> bool:
    """Protect an active same-version dual-source bundle from being downgraded by a qq101-only run."""
    if force:
        return False
    if not local_meta.get('hasValidBundle'):
        return False
    if local_meta.get('degradedSource'):
        return False
    local_sources = set(local_meta.get('sources') or ())
    if not ({'qq101', 'opgg'} <= local_sources):
        return False
    local_t = parse_patch_tuple(local_meta.get('patch'))
    target_t = parse_patch_tuple(target_patch)
    if local_t is not None and target_t is not None and local_t >= target_t:
        return True
    return False


# ---------------------------------------------------------------------------
# Core Three-in-One Single-Pass Incremental Sync Engine
# ---------------------------------------------------------------------------

def sync_ranked_data(
    *,
    probe_dir: Path | None = None,
    region: str = rcd.DEFAULT_OPGG_REGION,
    tier: str = rcd.DEFAULT_OPGG_TIER,
    force: bool = False,
    workers: int = DEFAULT_WORKERS,
    delay: float = DEFAULT_DELAY,
    jitter: float = DEFAULT_JITTER,
    timeout: float = 12.0,
    min_games: int = rcd.DEFAULT_MIN_GAMES,
    top_k: int = rcd.DEFAULT_TOP_K,
    max_rune_pages: int = rr.DEFAULT_MAX_PAGES,
    min_solo_games: int = 10,
    min_synergy_games: int = ri.BOT_SYNERGY_MIN_GAMES,
    min_valid_champions: int = MIN_VALID_CHAMPIONS,
    min_valid_item_prices: int = MIN_VALID_ITEM_PRICES,
    champion_ids: list[int] | None = None,
    installed_build: str | None = None,
    now_utc: datetime | None = None,
    pause_check: Callable[[], str | bool | None] | None = None,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
    urlopen: Callable[..., Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    existing_perk_dirs: list[Path] | None = None,
    existing_hero_dirs: list[Path] | None = None,
) -> dict[str, Any]:
    """Run one complete (or resumable) idle-time 3-in-1 ranked data sync into `PROBE/ranked-data`.

    Returns a structured status dict with `state` in:
      - `'up_to_date'` (skipped cleanly with zero extra HTTP traffic)
      - `'updated'` (validated, atomically switched, hot-reloaded)
      - `'paused'` (interrupted safely by match start or user pause; checkpoints preserved)
      - `'skipped_degraded'` (OP.GG unreachable; preserved same-version dual-source snapshot)
      - `'error'` (validation or network error; previous snapshots untouched)
    """
    probe = _active_probe_dir(probe_dir)
    data_dir = ranked_data_dir(probe)
    cache_root = ranked_cache_dir(probe)
    data_dir.mkdir(parents=True, exist_ok=True)
    pause_flag = sync_pause_flag_path(probe)

    lock_stream = _acquire_process_lock(data_dir / 'sync.lock')
    if lock_stream is None:
        return read_sync_status(probe)

    try:
        return _sync_ranked_data_locked(
            probe=probe,
            data_dir=data_dir,
            cache_root=cache_root,
            pause_flag=pause_flag,
            region=region,
            tier=tier,
            force=force,
            workers=workers,
            delay=delay,
            jitter=jitter,
            timeout=timeout,
            min_games=min_games,
            top_k=top_k,
            max_rune_pages=max_rune_pages,
            min_solo_games=min_solo_games,
            min_synergy_games=min_synergy_games,
            min_valid_champions=min_valid_champions,
            min_valid_item_prices=min_valid_item_prices,
            champion_ids=champion_ids,
            installed_build=installed_build,
            now_utc=now_utc,
            pause_check=pause_check,
            progress_callback=progress_callback,
            urlopen=urlopen,
            sleep=sleep,
            existing_perk_dirs=existing_perk_dirs,
            existing_hero_dirs=existing_hero_dirs,
        )
    finally:
        with contextlib.suppress(OSError):
            lock_stream.close()


def _sync_ranked_data_locked(
    *,
    probe: Path,
    data_dir: Path,
    cache_root: Path,
    pause_flag: Path,
    region: str,
    tier: str,
    force: bool,
    workers: int,
    delay: float,
    jitter: float,
    timeout: float,
    min_games: int,
    top_k: int,
    max_rune_pages: int,
    min_solo_games: int,
    min_synergy_games: int,
    min_valid_champions: int,
    min_valid_item_prices: int,
    champion_ids: list[int] | None,
    installed_build: str | None,
    now_utc: datetime | None,
    pause_check: Callable[[], str | bool | None] | None,
    progress_callback: Callable[[dict[str, Any]], None] | None,
    urlopen: Callable[..., Any] | None,
    sleep: Callable[[float], None],
    existing_perk_dirs: list[Path] | None,
    existing_hero_dirs: list[Path] | None,
) -> dict[str, Any]:

    if force:
        with contextlib.suppress(OSError):
            if pause_flag.exists():
                pause_flag.unlink()

    def _effective_pause() -> str | None:
        if pause_flag.is_file():
            return 'user_paused'
        if pause_check is not None:
            res = pause_check()
            if res:
                return res if isinstance(res, str) else 'in_match'
        return None

    def _emit(status: dict[str, Any]) -> None:
        write_sync_status(probe, status)
        if progress_callback is not None:
            with contextlib.suppress(Exception):
                progress_callback(status)

    local_meta = inspect_local_ranked_meta(probe)
    existing_counter = local_meta.get('_counterSnapshot') or {}
    existing_insights = local_meta.get('_insightsSnapshot') or {}
    now_iso = _now_iso_utc(now_utc)

    probe_fetcher = PoliteFetcher(
        delay=0.0,
        jitter=0.0,
        timeout=min(timeout, 10.0),
        max_retries=2,
        urlopen=urlopen,
        sleep=sleep,
        pause_check=_effective_pause,
    )

    progress_state = {
        'state': 'checking',
        'patch': local_meta.get('patch') or '',
        'targetPatch': '',
        'completed': 0,
        'total': 0,
        'checkedAt': now_iso,
        'updatedAt': local_meta.get('generatedAt') or '',
        'sources': local_meta.get('sources') or [],
        'degradedSource': local_meta.get('degradedSource'),
        'message': '正在检查排位数据更新…',
    }
    _emit(progress_state)

    try:
        probe_fetcher.check_paused()
        probe_res = probe_remote_version(
            probe_fetcher,
            region=region,
            tier=tier,
            installed_build=installed_build,
            probe_dir=probe,
            local_meta=local_meta,
            now_utc=now_utc,
            force=force,
        )
    except SyncPausedError as paused:
        if paused.reason == 'user_paused':
            with contextlib.suppress(OSError):
                if pause_flag.exists():
                    pause_flag.unlink()
        res = dict(
            progress_state,
            state='paused',
            reason=paused.reason,
            message='更新已暂停，空闲时继续' if paused.reason == 'in_match' else '已暂停更新',
        )
        _emit(res)
        return res

    if not probe_res['needsUpdate']:
        res = {
            'state': 'up_to_date',
            'reason': probe_res['reason'],
            'patch': local_meta.get('patch') or probe_res.get('remotePatch') or '',
            'remotePatch': probe_res.get('remotePatch') or '',
            'installedPatch': probe_res.get('installedPatch') or '',
            'qq101Date': local_meta.get('qq101Date') or probe_res.get('qq101Date') or '',
            'checkedAt': now_iso,
            'updatedAt': local_meta.get('generatedAt') or '',
            'sources': local_meta.get('sources') or [],
            'degradedSource': local_meta.get('degradedSource'),
            'completed': 0,
            'total': 0,
            'message': probe_res['message'],
        }
        _emit(res)
        return res

    target_patch = probe_res.get('remotePatch') or probe_res.get('installedPatch') or local_meta.get('patch') or ''
    qq_date = probe_res.get('qq101Date') or ''
    opgg_reachable = bool(probe_res.get('opggReachable'))

    # Protect same-version dual-source snapshot before doing any bulk work when OP.GG is already unreachable.
    if not opgg_reachable and _same_version_dual_protected(local_meta, target_patch, force=force):
        res = {
            'state': 'skipped_degraded',
            'reason': 'preserve_dual_same_patch',
            'patch': local_meta.get('patch') or target_patch,
            'targetPatch': target_patch,
            'checkedAt': now_iso,
            'updatedAt': local_meta.get('generatedAt') or '',
            'sources': local_meta.get('sources') or ['qq101', 'opgg'],
            'degradedSource': None,
            'completed': 0,
            'total': 0,
            'message': '暂时无法连接数据源，继续使用现有数据',
        }
        _emit(res)
        return res

    # Prepare resumable version-scoped checkpoint directory.
    bucket_name = re.sub(r'[^A-Za-z0-9._-]', '_', f'{target_patch or "latest"}_{qq_date or "nodate"}')
    bucket_dir = cache_root / bucket_name
    bucket_dir.mkdir(parents=True, exist_ok=True)
    _cleanup_cache_buckets(cache_root, keep_bucket=bucket_name)

    fetcher = PoliteFetcher(
        delay=delay,
        jitter=jitter,
        timeout=timeout,
        max_retries=3,
        cache_dir=bucket_dir,
        urlopen=urlopen,
        sleep=sleep,
        pause_check=_effective_pause,
    )

    # Seed prefetched Darius champDetail_122.js so champion 122 is never fetched twice!
    if probe_res.get('_prefetchedQq122'):
        fetcher.write_cache(f'qq101_champ_{QQ101_PROBE_CHAMPION_ID}.js', probe_res['_prefetchedQq122'])

    opgg_overview_doc = probe_res.get('_prefetchedOpggOverview')
    opgg_overview: dict[int, dict[str, Any]] = {}
    if isinstance(opgg_overview_doc, dict):
        with contextlib.suppress(ValueError, TypeError):
            opgg_overview = rcd.parse_opgg_ranked_overview(opgg_overview_doc)

    completed_units = 0
    total_units = 100
    last_status_ts = 0.0

    def _report_progress(phase_msg: str, *, pct: int | None = None, force_emit: bool = False) -> None:
        nonlocal completed_units, last_status_ts
        if pct is not None:
            completed_units = max(completed_units, max(0, min(100, int(pct))))
        now_m = time.monotonic()
        if not force_emit and (now_m - last_status_ts) < 0.35:
            return
        last_status_ts = now_m
        _emit({
            'state': 'running',
            'patch': local_meta.get('patch') or '',
            'targetPatch': target_patch,
            'completed': completed_units,
            'total': total_units,
            'checkedAt': now_iso,
            'updatedAt': local_meta.get('generatedAt') or '',
            'sources': ['qq101', 'opgg'] if opgg_reachable else ['qq101'],
            'degradedSource': None if opgg_reachable else 'qq101',
            'message': phase_msg,
        })

    try:
        # 1. Fetch CommunityDragon perk catalog & items.json once (cached in bucket_dir).
        icon_urls, perk_to_style, active_perk_ids = _fetch_cdragon_perks_catalog(fetcher)
        items_text = fetcher.get_text(CDRAGON_ITEMS_URL, cache_key='cdragon_items.json')
        items_doc = json.loads(items_text) if items_text else []
        item_prices = ri.extract_item_prices(items_doc) if items_doc else {}
        item_ah, item_uh, item_sh = ri.extract_item_haste_tables(items_doc) if items_doc else ({}, {}, {})
        if len(item_prices) < min_valid_item_prices:
            prev_prices = existing_insights.get('itemPrices') or {}
            if isinstance(prev_prices, dict) and len(prev_prices) > len(item_prices):
                item_prices = {str(k): int(v) for k, v in prev_prices.items() if str(k).isdigit() and int(v) > 0}
        if not item_ah and isinstance(existing_insights.get('itemAbilityHaste'), dict):
            item_ah = dict(existing_insights['itemAbilityHaste'])
        if not item_uh and isinstance(existing_insights.get('itemUltimateHaste'), dict):
            item_uh = dict(existing_insights['itemUltimateHaste'])
        if not item_sh and isinstance(existing_insights.get('itemSummonerHaste'), dict):
            item_sh = dict(existing_insights['itemSummonerHaste'])

        dd_version = _fetch_ddragon_latest_version(fetcher)
        ult_cooldowns = _fetch_ddragon_ult_cooldowns(fetcher, dd_version)
        if not ult_cooldowns and isinstance(existing_insights.get('ultCooldowns'), dict):
            ult_cooldowns = ri.apply_ult_cooldown_fallbacks(dict(existing_insights['ultCooldowns']))

        # Collect champion alias/zh name metadata for Route 2 fallback lookups.
        champion_names: dict[str, dict[str, str]] = {}
        prev_names = existing_insights.get('championNames')
        if isinstance(prev_names, dict):
            for k, v in prev_names.items():
                if str(k).isdigit() and isinstance(v, dict):
                    champion_names[str(k)] = dict(v)
        for k, v in _fetch_ddragon_champion_names(fetcher, dd_version).items():
            champion_names.setdefault(k, {}).update(v)

        # 2. Discover full champion roster.
        qq_ids, qq_names = _fetch_qq101_champion_catalog(fetcher) if not champion_ids else ([], {})
        for k, v in qq_names.items():
            champion_names.setdefault(k, {}).update(v)
        if champion_ids:
            target_ids = sorted(set(int(c) for c in champion_ids if int(c) > 0))
        else:
            existing_ids = {
                int(k) for k in (existing_counter.get('champions') or {})
                if str(k).isdigit() and int(k) > 0
            }
            target_ids = sorted(set(opgg_overview) | set(qq_ids) | existing_ids)
        if not target_ids:
            raise ValueError('Unable to discover champion roster from any source')

        has_opgg_phase = bool(opgg_reachable and opgg_overview)
        qq_phase_end = 35 if has_opgg_phase else 85
        _report_progress('正在更新排位数据（0%）…', pct=0, force_emit=True)

        # 3. Single-pass QQ 101 fetch: AT MOST 1 request per champion -> feeds Counters + Runes + Insights!
        qq_counters_parsed: dict[int, dict[str, Any]] = {}
        qq_runes_parsed: dict[int, dict[str, list[dict[str, Any]]]] = {}
        qq_insights_parsed: dict[int, dict[str, Any]] = {}
        max_workers = max(1, min(int(workers), 4))

        def _fetch_one_qq(cid: int) -> tuple[int, dict[str, Any] | None]:
            fetcher.check_paused()
            text = fetcher.get_text(QQ101_DETAIL_URL.format(id=cid), cache_key=f'qq101_champ_{cid}.js')
            if not text:
                return cid, None
            try:
                doc = rcd.parse_qq101_js(text)
            except (ValueError, TypeError):
                return cid, None
            return cid, doc

        # Process in small batches so pausing stops immediately after current champion completes.
        qq_done = 0
        batch_size = max_workers
        for offset in range(0, len(target_ids), batch_size):
            fetcher.check_paused()
            batch = target_ids[offset:offset + batch_size]
            if max_workers == 1 or len(batch) == 1:
                results = [_fetch_one_qq(cid) for cid in batch]
            else:
                with ThreadPoolExecutor(max_workers=max_workers) as pool:
                    futs = [pool.submit(_fetch_one_qq, cid) for cid in batch]
                    results = [fut.result() for fut in as_completed(futs)]
            for cid, doc in results:
                if doc is not None:
                    if not target_patch or not qq_date:
                        p_str, d_str = _extract_qq101_meta(doc)
                        if not target_patch and p_str:
                            target_patch = p_str
                        if not qq_date and d_str:
                            qq_date = d_str
                    with contextlib.suppress(ValueError, KeyError, TypeError):
                        qq_counters_parsed[cid] = rcd.parse_qq101_champion(cid, doc)
                    with contextlib.suppress(ValueError, KeyError, TypeError):
                        qq_runes_parsed[cid] = rr.parse_qq101_runes(doc, perk_to_style=perk_to_style).get('lanes') or {}
                    with contextlib.suppress(ValueError, KeyError, TypeError):
                        qq_insights_parsed[cid] = ri.parse_qq101_insights(cid, doc, min_games=min_solo_games)
                qq_done += 1
                pct = round(qq_done * qq_phase_end / max(1, len(target_ids)))
                _report_progress(f'正在更新国服排位数据（{pct}%）…', pct=pct)
        _report_progress(f'正在更新国服排位数据（{qq_phase_end}%）…', pct=qq_phase_end, force_emit=True)

        # 4. Single-pass OP.GG fetch per active (cid, lane): detail (runes+curve) + counters + 5-lane synergies.
        op_counters_by_cl: dict[tuple[int, str], list[dict[str, Any]]] = {}
        op_runes_by_cl: dict[tuple[int, str], list[dict[str, Any]]] = {}
        op_curves_by_cl: dict[tuple[int, str], dict[str, float]] = {}
        raw_bot_synergy_rows: list[dict[str, Any]] = []
        raw_ally_synergy_rows: list[dict[str, Any]] = []
        opgg_used = False

        if opgg_reachable and opgg_overview:
            query = f'?tier={urllib.parse.quote(tier)}' if tier else ''
            op_tasks: list[tuple[int, str]] = []
            for cid in target_ids:
                ov_lanes = (opgg_overview.get(cid) or {}).get('lanes') or {}
                for lane in sorted(
                    ov_lanes,
                    key=lambda x: rcd.CANONICAL_LANES.index(x) if x in rcd.CANONICAL_LANES else 99,
                ):
                    if lane in rcd.LANE_TO_OPGG:
                        op_tasks.append((cid, lane))

            op_success = 0
            op_consec_fail = 0
            opgg_aborted = False

            def _fetch_one_opgg_lane(
                cid: int, lane: str
            ) -> tuple[int, str, list[dict[str, Any]], list[dict[str, Any]], dict[str, float] | None, list[dict[str, Any]], list[dict[str, Any]], bool]:
                fetcher.check_paused()
                op_pos = rcd.LANE_TO_OPGG[lane]
                any_ok = False
                # Detail (shared by Runes + Playtime Curve!)
                detail_url = OPGG_CHAMPION_LANE_URL.format(
                    region=urllib.parse.quote(region), id=cid, position=op_pos,
                ) + query
                detail_text = fetcher.get_text(detail_url, cache_key=f'opgg_{region}_{tier}_{cid}_{op_pos}_detail.json')
                runes_rows: list[dict[str, Any]] = []
                curve: dict[str, float] | None = None
                if detail_text:
                    with contextlib.suppress(ValueError, KeyError, TypeError):
                        detail_doc = json.loads(detail_text)
                        any_ok = True
                        runes_rows = rr.parse_opgg_runes(detail_doc, perk_to_style=perk_to_style)
                        curve = ri.parse_opgg_game_lengths(detail_doc)

                fetcher.check_paused()
                # Counters
                cnt_url = OPGG_COUNTERS_URL.format(
                    region=urllib.parse.quote(region), id=cid, position=op_pos,
                ) + query
                cnt_text = fetcher.get_text(cnt_url, cache_key=f'opgg_{region}_{tier}_{cid}_{op_pos}_counters.json')
                cnt_rows: list[dict[str, Any]] = []
                if cnt_text:
                    with contextlib.suppress(ValueError, KeyError, TypeError):
                        cnt_rows = rcd.parse_opgg_counters_response(cid, json.loads(cnt_text))
                        any_ok = True

                # Synergies across ALL 5 lanes (single fetch feeds both allySynergies & botSynergies)
                ally_syn_rows: list[dict[str, Any]] = []
                bot_syn_rows: list[dict[str, Any]] = []
                fetcher.check_paused()
                syn_url = OPGG_SYNERGIES_URL.format(
                    region=urllib.parse.quote(region), id=cid, position=op_pos,
                ) + query
                syn_text = fetcher.get_text(syn_url, cache_key=f'opgg_{region}_{tier}_{cid}_{op_pos}_synergies.json')
                if syn_text:
                    with contextlib.suppress(ValueError, KeyError, TypeError):
                        syn_doc = json.loads(syn_text)
                        ally_syn_rows = ri.parse_opgg_ally_synergies(cid, lane, syn_doc, min_games=min_synergy_games)
                        if lane in ('bottom', 'utility'):
                            bot_syn_rows = ri.parse_opgg_bot_synergies(cid, lane, syn_doc, min_games=min_synergy_games)
                        any_ok = True

                return cid, lane, cnt_rows, runes_rows, curve, ally_syn_rows, bot_syn_rows, any_ok

            op_done = 0
            if op_tasks:
                _report_progress('正在同步 OP.GG 分路数据（35%）…', pct=35, force_emit=True)
            for offset in range(0, len(op_tasks), batch_size):
                fetcher.check_paused()
                if opgg_aborted:
                    break
                batch = op_tasks[offset:offset + batch_size]
                if max_workers == 1 or len(batch) == 1:
                    batch_res = [_fetch_one_opgg_lane(cid, ln) for cid, ln in batch]
                else:
                    with ThreadPoolExecutor(max_workers=max_workers) as pool:
                        futs = [pool.submit(_fetch_one_opgg_lane, cid, ln) for cid, ln in batch]
                        batch_res = [fut.result() for fut in as_completed(futs)]
                for cid, lane, cnt_rows, runes_rows, curve, ally_syn_rows, bot_syn_rows, any_ok in batch_res:
                    if any_ok:
                        op_success += 1
                        op_consec_fail = 0
                    else:
                        op_consec_fail += 1
                    if cnt_rows:
                        op_counters_by_cl[(cid, lane)] = cnt_rows
                    if runes_rows:
                        op_runes_by_cl[(cid, lane)] = runes_rows
                    if curve:
                        op_curves_by_cl[(cid, lane)] = curve
                    if ally_syn_rows:
                        raw_ally_synergy_rows.extend(ally_syn_rows)
                    if bot_syn_rows:
                        raw_bot_synergy_rows.extend(bot_syn_rows)
                    op_done += 1
                    pct = 35 + round(op_done * 50 / max(1, len(op_tasks)))
                    _report_progress(f'正在同步 OP.GG 分路数据（{pct}%）…', pct=pct)
                if op_success == 0 and op_consec_fail >= 12:
                    opgg_aborted = True

            opgg_used = (op_success > 0) and not opgg_aborted
            _report_progress('正在整理排位数据（85%）…', pct=85, force_emit=True)

        # Re-check same-version dual-source protection if OP.GG failed mid-run.
        if not opgg_used and _same_version_dual_protected(local_meta, target_patch, force=force):
            res = {
                'state': 'skipped_degraded',
                'reason': 'preserve_dual_same_patch',
                'patch': local_meta.get('patch') or target_patch,
                'targetPatch': target_patch,
                'checkedAt': now_iso,
                'updatedAt': local_meta.get('generatedAt') or '',
                'sources': local_meta.get('sources') or ['qq101', 'opgg'],
                'degradedSource': None,
                'completed': completed_units,
                'total': total_units,
                'message': '暂时无法连接数据源，继续使用现有数据',
            }
            _emit(res)
            return res

        # 5. Comp tags: reuse existing snapshot tags; only query CDragon for newly-added champions.
        _report_progress('正在校验英雄与图标资产（85%）…', pct=85, force_emit=True)
        existing_ins_champs = existing_insights.get('champions') or {}
        tags_by_champ: dict[int, dict[str, Any]] = {}
        for idx_tag, cid in enumerate(target_ids, start=1):
            fetcher.check_paused()
            existing_tags = (existing_ins_champs.get(str(cid)) or {}).get('tags')
            if isinstance(existing_tags, dict) and 'damage' in existing_tags:
                tags_by_champ[cid] = dict(existing_tags)
                continue
            ctext = fetcher.get_text(CDRAGON_CHAMPION_URL.format(id=cid), cache_key=f'cdragon_champ_{cid}.json')
            cdoc = None
            if ctext:
                with contextlib.suppress(ValueError, TypeError):
                    cdoc = json.loads(ctext)
            tags_by_champ[cid] = ri.classify_champion_tags(cdoc, champion_id=cid)
            pct = 85 + round(idx_tag * 7 / max(1, len(target_ids)))
            _report_progress(f'正在校验英雄与图标资产（{pct}%）…', pct=pct)

        # 6. Assemble Counters, Runes, and Insights snapshots.
        gen_iso = _now_iso_utc(now_utc)
        degraded_source = None if opgg_used else 'qq101'
        sources_used = ['qq101', 'opgg'] if opgg_used else ['qq101']

        if opgg_used:
            qq_cnt_snap = rcd.build_qq101_snapshot(
                qq_counters_parsed, min_games=min_games, top_k=None, patch=target_patch, generated_at=gen_iso,
            )
            qq_cnt_pub = rcd.build_qq101_snapshot(
                qq_counters_parsed, min_games=min_games, top_k=top_k, patch=target_patch, generated_at=gen_iso,
            )
            filtered_ov = {cid: row for cid, row in opgg_overview.items() if cid in set(target_ids)}
            op_cnt_snap = rcd.build_opgg_snapshot(
                filtered_ov, op_counters_by_cl, region=region, tier=tier,
                min_games=min_games, top_k=None, patch=target_patch, generated_at=gen_iso,
            )
            op_cnt_pub = rcd.build_opgg_snapshot(
                filtered_ov, op_counters_by_cl, region=region, tier=tier,
                min_games=min_games, top_k=top_k, patch=target_patch, generated_at=gen_iso,
            )
            counters_doc = rcd.fuse_dual_snapshots(qq_cnt_snap, op_cnt_snap, top_k=top_k, generated_at=gen_iso)
            if not counters_doc.get('patch'):
                counters_doc['patch'] = target_patch
        else:
            qq_cnt_pub = rcd.build_qq101_snapshot(
                qq_counters_parsed, min_games=min_games, top_k=top_k, patch=target_patch, generated_at=gen_iso,
            )
            op_cnt_pub = None
            counters_doc = dict(qq_cnt_pub)
            counters_doc['degradedSource'] = 'qq101'

        # Primary lanes derived from fused counter snapshot + OP.GG overview
        primary_lanes: dict[int, str] = {}
        fused_c_champs = counters_doc.get('champions') or {}
        for cid in target_ids:
            role_scores: dict[str, float] = {}
            for src_lanes in (
                (fused_c_champs.get(str(cid)) or {}).get('lanes') or {},
                (opgg_overview.get(cid) or {}).get('lanes') or {},
            ):
                for ln, info in src_lanes.items():
                    if ln in rcd.CANONICAL_LANES and isinstance(info, dict):
                        role_scores[ln] = max(role_scores.get(ln, 0.0), float(info.get('roleRate') or 0.0))
            if role_scores:
                primary_lanes[cid] = max(
                    role_scores,
                    key=lambda ln: (role_scores[ln], -rcd.CANONICAL_LANES.index(ln)),
                )

        # Assemble Runes snapshot
        champions_runes: dict[int, dict[str, list[dict[str, Any]]]] = {}
        for cid in target_ids:
            q_lanes = qq_runes_parsed.get(cid) or {}
            o_lanes = {ln: pages for (c, ln), pages in op_runes_by_cl.items() if c == cid} if opgg_used else {}
            all_lanes = sorted(
                set(q_lanes) | set(o_lanes),
                key=lambda x: rcd.CANONICAL_LANES.index(x) if x in rcd.CANONICAL_LANES else 99,
            )
            champ_fb = rr.DEFAULT_STAT_SHARDS
            best_g = -1
            for pages in (*o_lanes.values(), *q_lanes.values()):
                for p in pages:
                    sh = p.get('statShards') or []
                    if len(sh) == 3 and int(p.get('games') or 0) > best_g:
                        best_g = int(p.get('games') or 0)
                        champ_fb = (int(sh[0]), int(sh[1]), int(sh[2]))
            fused_lanes: dict[str, list[dict[str, Any]]] = {}
            for ln in all_lanes:
                pages = rr.fuse_lane_rune_pages(
                    q_lanes.get(ln) or [],
                    o_lanes.get(ln) or [],
                    max_pages=max_rune_pages,
                    fallback_shards=champ_fb,
                )
                if pages:
                    fused_lanes[ln] = pages
            if fused_lanes:
                champions_runes[cid] = fused_lanes

        runes_doc = rr.build_dual_rune_snapshot(
            champions_runes, primary_lanes=primary_lanes, patch=target_patch, generated_at=gen_iso,
        )
        if degraded_source:
            runes_doc['source'] = degraded_source
            runes_doc['degradedSource'] = degraded_source

        # Assemble Insights snapshot (including botSynergies + full 5-lane allySynergies)
        if opgg_used:
            adc_base_wrs: dict[int, float] = {}
            sup_base_wrs: dict[int, float] = {}
            lane_base_wrs: dict[tuple[int, str], float] = {}
            champ_base_wrs: dict[int, float] = {}
            for cid, ov_entry in opgg_overview.items():
                ov_lanes = (ov_entry or {}).get('lanes') or {}
                base_wr = ov_entry.get('baseWinRate')
                if isinstance(base_wr, (int, float)):
                    champ_base_wrs[cid] = float(base_wr)
                for ln, info in ov_lanes.items():
                    if ln in rcd.CANONICAL_LANES and isinstance(info, dict):
                        l_wr = info.get('winRate')
                        if isinstance(l_wr, (int, float)):
                            lane_base_wrs[(cid, ln)] = float(l_wr)
                b_wr = (ov_lanes.get('bottom') or {}).get('winRate')
                u_wr = (ov_lanes.get('utility') or {}).get('winRate')
                if isinstance(b_wr, (int, float)):
                    adc_base_wrs[cid] = float(b_wr)
                elif isinstance(base_wr, (int, float)):
                    adc_base_wrs[cid] = float(base_wr)
                if isinstance(u_wr, (int, float)):
                    sup_base_wrs[cid] = float(u_wr)
                elif isinstance(base_wr, (int, float)):
                    sup_base_wrs[cid] = float(base_wr)
            bot_synergies = ri.merge_bot_synergies(
                raw_bot_synergy_rows, adc_base_wrs, sup_base_wrs,
                min_games=min_synergy_games, source='opgg',
            )
            ally_synergies = ri.merge_ally_synergies(
                raw_ally_synergy_rows, lane_base_wrs,
                champ_base_wrs=champ_base_wrs,
                min_games=min_synergy_games,
            )
        else:
            prev_syn = existing_insights.get('botSynergies')
            bot_synergies = dict(prev_syn) if isinstance(prev_syn, dict) else {}
            prev_ally = existing_insights.get('allySynergies')
            ally_synergies = dict(prev_ally) if isinstance(prev_ally, dict) else {}

        champions_insights: dict[int, dict[str, Any]] = {}
        for cid in target_ids:
            q_lanes = (qq_insights_parsed.get(cid) or {}).get('lanes') or {}
            o_lanes = {ln: c for (ch, ln), c in op_curves_by_cl.items() if ch == cid} if opgg_used else {}
            all_lanes = sorted(
                set(q_lanes) | set(o_lanes),
                key=lambda x: rcd.CANONICAL_LANES.index(x) if x in rcd.CANONICAL_LANES else 99,
            )
            lanes_out: dict[str, dict[str, Any]] = {}
            for ln in all_lanes:
                ql = q_lanes.get(ln) or {}
                fused_curve = ri.fuse_time_curves(ql.get('curve'), o_lanes.get(ln))
                solo_kills = ql.get('soloKills') or {}
                if fused_curve or solo_kills:
                    lane_obj: dict[str, Any] = {}
                    if fused_curve:
                        lane_obj['curve'] = fused_curve
                    if solo_kills:
                        lane_obj['soloKills'] = solo_kills
                    lanes_out[ln] = lane_obj
            pref_lane = primary_lanes.get(cid)
            if pref_lane not in lanes_out and lanes_out:
                pref_lane = next(iter(lanes_out))
            champions_insights[cid] = {
                'id': cid,
                'primaryLane': pref_lane,
                'tags': tags_by_champ.get(cid) or {'damage': 'ad', 'frontline': False, 'engage': False},
                'lanes': lanes_out,
            }

        insights_doc = ri.build_insights_snapshot(
            champions_insights,
            item_prices=item_prices,
            bot_synergies=bot_synergies,
            ally_synergies=ally_synergies,
            ult_cooldowns=ult_cooldowns or None,
            item_ability_haste=item_ah or None,
            item_ultimate_haste=item_uh or None,
            item_summoner_haste=item_sh or None,
            champion_names=champion_names or None,
            patch=target_patch,
            generated_at=gen_iso,
        )
        if degraded_source:
            insights_doc['source'] = degraded_source
            insights_doc['degradedSource'] = degraded_source

        # 7. Strict quality validation gate — abort cleanly without touching live snapshots on failure!
        _report_progress('正在校验排位数据包（94%）…', pct=94, force_emit=True)
        counts = validate_ranked_bundle(
            counters_doc,
            runes_doc,
            insights_doc,
            min_champions=min_valid_champions,
            min_item_prices=min_valid_item_prices,
        )

        # 8. True incremental icon backfill (ONLY download missing perk & hero PNGs).
        _report_progress('正在补齐增量图标（96%）…', pct=96, force_emit=True)
        needed_perks = rr.collect_referenced_perk_ids(runes_doc) | active_perk_ids
        perk_icon_stats = sync_missing_perk_icons(
            needed_perks, icon_urls, fetcher, probe_dir=probe, existing_dirs=existing_perk_dirs,
        )
        hero_ids_set = {int(k) for k in counters_doc['champions'] if str(k).isdigit()}
        hero_icon_stats = sync_missing_hero_icons(
            hero_ids_set, fetcher, probe_dir=probe, existing_dirs=existing_hero_dirs,
        )
        spell_icon_stats = sync_missing_spell_icons(
            fetcher, dd_version=dd_version, probe_dir=probe,
        )
        _report_progress('正在写入最新排位快照（99%）…', pct=99, force_emit=True)
        counts['addedPerkIcons'] = perk_icon_stats['downloaded']
        counts['skippedPerkIcons'] = perk_icon_stats['skipped']
        counts['addedHeroIcons'] = hero_icon_stats['downloaded']
        counts['skippedHeroIcons'] = hero_icon_stats['skipped']
        counts['addedSpellIcons'] = spell_icon_stats['downloaded']
        counts['skippedSpellIcons'] = spell_icon_stats['skipped']

        # 9. Atomic versioned commit into PROBE/ranked-data/versions/<ver>/ + single-pointer switch (active.json).
        # All files (dual + single-source qq101 + single-source opgg when present + runes + insights)
        # are written and SHA-256 verified inside the versioned directory BEFORE switching active.json,
        # guaranteeing readers never observe mixed-version snapshots if interrupted mid-write.
        versions_root = data_dir / 'versions'
        versions_root.mkdir(parents=True, exist_ok=True)
        prev_active_doc = read_json_safe(data_dir / 'active.json') or {}
        prev_active_ver = prev_active_doc.get('version') if isinstance(prev_active_doc.get('version'), str) else None

        bundle_payloads: dict[str, dict[str, Any]] = {
            'ranked-counters-dual.json': counters_doc,
            'ranked-counters-qq101.json': qq_cnt_pub,
            'ranked-runes-dual.json': runes_doc,
            'ranked-insights-dual.json': insights_doc,
        }
        if op_cnt_pub is not None:
            bundle_payloads['ranked-counters-opgg.json'] = op_cnt_pub

        stage_id = f'stage-{os.getpid()}-{int(time.time() * 1000)}-{threading.get_ident()}'
        stage_dir = versions_root / stage_id
        stage_dir.mkdir(parents=True, exist_ok=True)
        sha_map: dict[str, str] = {}
        try:
            for fname, doc_obj in bundle_payloads.items():
                raw_bytes = atomic_write_json(stage_dir / fname, doc_obj, compact=True)
                sha_map[fname] = hashlib.sha256(raw_bytes).hexdigest()

            # Compute deterministic content revision ID and verify every written file on disk.
            rev_seed = '|'.join(f'{k}:{sha_map[k]}' for k in sorted(sha_map)).encode('ascii')
            rev_hash = hashlib.sha256(rev_seed).hexdigest()[:16]
            patch_slug = re.sub(r'[^0-9A-Za-z._-]', '_', target_patch or 'unknown')
            version_id = f'{patch_slug}-{rev_hash}'
            final_ver_dir = versions_root / version_id

            for fname, expected_sha in sha_map.items():
                actual_bytes = (stage_dir / fname).read_bytes()
                if hashlib.sha256(actual_bytes).hexdigest() != expected_sha:
                    raise IOError(f'Staged file checksum mismatch: {fname}')

            prev_mf = read_json_safe(data_dir / 'manifest.json') or {}
            history = list(prev_mf.get('history') or []) if isinstance(prev_mf.get('history'), list) else []
            history.insert(0, {
                'updatedAt': gen_iso,
                'patch': target_patch,
                'qq101Date': qq_date,
                'sources': sources_used,
                'degradedSource': degraded_source,
                'reason': probe_res['reason'],
                'counts': counts,
                'version': version_id,
            })
            manifest_doc = {
                'schemaVersion': 2,
                'activeVersion': version_id,
                'updatedAt': gen_iso,
                'patch': target_patch,
                'qq101Date': qq_date,
                'sources': sources_used,
                'degradedSource': degraded_source,
                'counts': counts,
                'sha256': sha_map,
                'history': history[:MAX_HISTORY_ENTRIES],
            }
            atomic_write_json(stage_dir / 'manifest.json', manifest_doc, compact=False)

            if final_ver_dir.exists():
                if final_ver_dir != stage_dir:
                    # Same content revision already exists; verify its files before reusing.
                    all_ok = all(
                        (final_ver_dir / fn).is_file()
                        and hashlib.sha256((final_ver_dir / fn).read_bytes()).hexdigest() == sh
                        for fn, sh in sha_map.items()
                    )
                    if not all_ok:
                        shutil.rmtree(final_ver_dir, ignore_errors=True)
                        os.replace(stage_dir, final_ver_dir)
                    else:
                        atomic_write_json(final_ver_dir / 'manifest.json', manifest_doc, compact=False)
                        shutil.rmtree(stage_dir, ignore_errors=True)
            else:
                os.replace(stage_dir, final_ver_dir)

            # Single atomic pointer switch!
            active_pointer = {
                'schemaVersion': 1,
                'version': version_id,
                'previousVersion': prev_active_ver if prev_active_ver != version_id else prev_active_doc.get('previousVersion'),
                'patch': target_patch,
                'updatedAt': gen_iso,
                'sources': sources_used,
                'files': sha_map,
            }
            atomic_write_json(data_dir / 'active.json', active_pointer, compact=False)
            atomic_write_json(data_dir / 'manifest.json', manifest_doc, compact=False)

            # Prune old versioned snapshots, keeping current + previous 1 rollback version.
            keep_vers = {version_id}
            if active_pointer.get('previousVersion'):
                keep_vers.add(str(active_pointer['previousVersion']))
            for child in versions_root.iterdir():
                if child.is_dir() and child.name not in keep_vers:
                    with contextlib.suppress(OSError):
                        shutil.rmtree(child)
        except Exception:
            with contextlib.suppress(OSError):
                if stage_dir.exists():
                    shutil.rmtree(stage_dir)
            raise

        # Clean up finished checkpoint cache & hot-reload caches in-process.
        _cleanup_cache_buckets(cache_root, keep_bucket=None)
        invalidate_ranked_caches()

        final_status = {
            'state': 'updated',
            'reason': probe_res['reason'],
            'patch': target_patch,
            'targetPatch': target_patch,
            'qq101Date': qq_date,
            'checkedAt': now_iso,
            'updatedAt': gen_iso,
            'sources': sources_used,
            'degradedSource': degraded_source,
            'counts': counts,
            'completed': total_units,
            'total': total_units,
            'message': f'已更新至 {target_patch} 排位数据' if target_patch else '已更新至最新排位数据',
        }
        _emit(final_status)
        return final_status

    except SyncPausedError as paused:
        # Clean up one-shot user_paused flag so future scheduled cycles or version upgrades are never bricked.
        if paused.reason == 'user_paused':
            with contextlib.suppress(OSError):
                if pause_flag.exists():
                    pause_flag.unlink()
        # Preserve bucket_dir checkpoints intact for seamless resumption!
        msg = '更新已暂停，空闲时继续' if paused.reason == 'in_match' else '已暂停更新'
        res = {
            'state': 'paused',
            'reason': paused.reason,
            'patch': local_meta.get('patch') or '',
            'targetPatch': target_patch,
            'checkedAt': now_iso,
            'updatedAt': local_meta.get('generatedAt') or '',
            'sources': local_meta.get('sources') or [],
            'degradedSource': local_meta.get('degradedSource'),
            'completed': completed_units,
            'total': total_units,
            'message': msg,
        }
        _emit(res)
        return res

    except Exception as exc:
        err_text = str(exc)[:240]
        res = {
            'state': 'error',
            'reason': 'sync_failed',
            'patch': local_meta.get('patch') or '',
            'targetPatch': target_patch,
            'checkedAt': now_iso,
            'updatedAt': local_meta.get('generatedAt') or '',
            'sources': local_meta.get('sources') or [],
            'degradedSource': local_meta.get('degradedSource'),
            'completed': completed_units,
            'total': total_units,
            'error': err_text,
            'message': '暂时连不上服务器，继续使用当前数据',
        }
        _emit(res)
        return res


# ---------------------------------------------------------------------------
# Low-Disturbance Idle Background Scheduler (wired into overlay.py main loop)
# ---------------------------------------------------------------------------

class RankedAutoUpdateScheduler:
    """Non-blocking idle background scheduler for `src/overlay.py`.

    Guarantees:
      - Zero extra OS process (runs on a single lightweight daemon thread only while syncing).
      - Immediate pause signal (`_pause_event.set()`) the instant `state` enters
        `champ_select`/`loading`/`waiting`/`in_game`/`death` or `game_present` is True ->
        0 extra network, 0 extra CPU, 0 disk I/O during matches!
      - Initial check delayed 15s after startup; subsequent checks every 6 hours, or immediately
        when `installed_game_build()` upgrades or when returning to idle after a match pause.
      - Watches `PROBE/ranked-data/sync-command.json` so WPF "立即更新排位数据" / "暂停更新"
        buttons work cleanly without blocking the UI thread.
    """

    INITIAL_DELAY_SECONDS = 15.0
    CHECK_INTERVAL_SECONDS = 6 * 3600.0
    BUILD_CHECK_INTERVAL_SECONDS = 1800.0
    IDLE_RESUME_SETTLE_SECONDS = 5.0
    CMD_POLL_INTERVAL_SECONDS = 0.5

    def __init__(
        self,
        *,
        probe_dir: Path | None = None,
        log_fn: Callable[[str], None] | None = None,
        sync_fn: Callable[..., dict[str, Any]] | None = None,
        installed_build_fn: Callable[[], str | None] | None = None,
        start_time: float | None = None,
    ):
        self.probe_dir = _active_probe_dir(probe_dir)
        self._log = log_fn or (lambda _msg: None)
        self._sync_fn = sync_fn or sync_ranked_data
        self._installed_build_fn = installed_build_fn
        now = time.monotonic() if start_time is None else float(start_time)
        self._next_auto_check = now + self.INITIAL_DELAY_SECONDS
        self._next_cmd_poll = 0.0
        self._next_build_poll = now + self.INITIAL_DELAY_SECONDS
        self._last_known_build: str | None = None
        self._idle_since: float | None = now
        self._paused_by_match = False
        self._paused_by_match_force = False
        self._pause_reason: str | None = None
        self._pause_event = threading.Event()
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._last_result: dict[str, Any] | None = None

    @property
    def running(self) -> bool:
        t = self._thread
        return bool(t is not None and t.is_alive())

    @staticmethod
    def is_match_busy(state: dict[str, Any] | None, state_fresh: bool, game_present: bool) -> bool:
        if game_present:
            return True
        if state_fresh and isinstance(state, dict) and state.get('state') in ACTIVE_MATCH_STATES:
            return True
        return False

    def _current_pause_reason(self) -> str | None:
        if self._stop_event.is_set():
            return 'shutdown'
        if self._pause_event.is_set():
            return self._pause_reason or 'in_match'
        return None

    def _request_pause(self, reason: str) -> None:
        self._pause_reason = reason
        self._pause_event.set()

    def _start_worker(self, *, force: bool, now: float) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._pause_event.clear()
            self._pause_reason = None
            self._paused_by_match = False
            self._paused_by_match_force = False

            def _run() -> None:
                try:
                    result = self._sync_fn(
                        probe_dir=self.probe_dir,
                        force=force,
                        pause_check=self._current_pause_reason,
                    )
                    self._last_result = result
                    st = result.get('state')
                    if st == 'paused' and result.get('reason') == 'in_match':
                        self._paused_by_match = True
                        self._paused_by_match_force = force
                    elif st == 'paused' and result.get('reason') == 'user_paused':
                        self._next_auto_check = time.monotonic() + self.CHECK_INTERVAL_SECONDS
                        with contextlib.suppress(OSError):
                            pflag = sync_pause_flag_path(self.probe_dir)
                            if pflag.exists():
                                pflag.unlink()
                    elif st in ('updated', 'up_to_date', 'skipped_degraded'):
                        self._next_auto_check = time.monotonic() + self.CHECK_INTERVAL_SECONDS
                        if self._pause_reason == 'user_paused':
                            with contextlib.suppress(OSError):
                                pflag = sync_pause_flag_path(self.probe_dir)
                                if pflag.exists():
                                    pflag.unlink()
                        if st == 'updated':
                            self._log(f'排位数据后台热更新完成：{result.get("message", "")}')
                    elif st == 'error':
                        self._next_auto_check = time.monotonic() + 1800.0
                        self._log(f'排位数据后台更新未完成：{result.get("error", "")}')
                except Exception as exc:
                    self._log(f'排位数据后台更新异常：{exc}')
                    self._next_auto_check = time.monotonic() + 1800.0

            self._thread = threading.Thread(target=_run, name='ranked-data-updater', daemon=True)
            self._thread.start()
            return True

    def _read_installed_build(self) -> str | None:
        try:
            if self._installed_build_fn is not None:
                return self._installed_build_fn()
            import data_update
            return data_update.installed_game_build()
        except Exception:
            return None

    def tick(
        self,
        *,
        state: dict[str, Any] | None,
        state_fresh: bool,
        settings: Any,
        game_present: bool = False,
        now: float | None = None,
    ) -> None:
        ts = time.monotonic() if now is None else float(now)
        busy = self.is_match_busy(state, state_fresh, game_present)

        # Match-time zero disturbance: pause immediately and do ZERO disk/network polling!
        if busy:
            self._idle_since = None
            if self.running:
                self._request_pause('in_match')
            return

        if self._idle_since is None:
            self._idle_since = ts

        # 1. Poll WPF manual command file at low frequency (every 0.5s while idle).
        if ts >= self._next_cmd_poll:
            self._next_cmd_poll = ts + self.CMD_POLL_INTERVAL_SECONDS
            cmd = consume_sync_command(self.probe_dir)
            if isinstance(cmd, dict):
                action = cmd.get('action')
                if action == 'pause':
                    self._paused_by_match = False
                    self._next_auto_check = max(self._next_auto_check, ts + self.CHECK_INTERVAL_SECONDS)
                    if self.running:
                        self._request_pause('user_paused')
                    else:
                        with contextlib.suppress(OSError):
                            pflag = sync_pause_flag_path(self.probe_dir)
                            if pflag.exists():
                                pflag.unlink()
                        cur = read_sync_status(self.probe_dir)
                        if cur.get('state') == 'running':
                            write_sync_status(self.probe_dir, dict(cur, state='paused', reason='user_paused', message='已暂停更新'))
                elif action == 'start':
                    self._start_worker(force=bool(cmd.get('force', True)), now=ts)
                    return

        if self.running:
            return

        # 2. Auto-resume after returning to idle from a match interruption.
        auto_enabled = bool(getattr(settings, 'ranked_auto_update_enabled', True))
        if self._paused_by_match and (ts - self._idle_since) >= self.IDLE_RESUME_SETTLE_SECONDS:
            if auto_enabled or self._paused_by_match_force:
                self._start_worker(force=self._paused_by_match_force, now=ts)
                return

        if not auto_enabled:
            return

        # 3. Detect installed game version upgrade periodically while idle.
        if ts >= self._next_build_poll:
            self._next_build_poll = ts + self.BUILD_CHECK_INTERVAL_SECONDS
            current_build = self._read_installed_build()
            if current_build and self._last_known_build and current_build != self._last_known_build:
                self._last_known_build = current_build
                self._next_auto_check = ts
            elif current_build and not self._last_known_build:
                self._last_known_build = current_build

        # 4. Scheduled idle check (15s after start, then every 6h).
        if ts >= self._next_auto_check:
            self._next_auto_check = ts + self.CHECK_INTERVAL_SECONDS
            self._start_worker(force=False, now=ts)

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        self._pause_event.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)


def _acquire_process_lock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    stream = lock_path.open('a+b')
    try:
        stream.seek(0)
        stream.write(b'0')
        stream.flush()
        stream.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        return stream
    except OSError:
        stream.close()
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Local idle-time ranked data auto-updater (Route 2)')
    parser.add_argument('--probe', type=Path, default=None, help='Override LOL_PROBE runtime directory')
    parser.add_argument('--force', action='store_true', help='Force refresh even if current snapshot matches patch')
    parser.add_argument('--probe-only', action='store_true', help='Only check remote version without downloading full data')
    parser.add_argument('--region', default=rcd.DEFAULT_OPGG_REGION)
    parser.add_argument('--tier', default=rcd.DEFAULT_OPGG_TIER)
    args = parser.parse_args(argv)

    probe = _active_probe_dir(args.probe)
    if args.probe_only:
        res = probe_remote_version(region=args.region, tier=args.tier, probe_dir=probe, force=args.force)
        clean = {k: v for k, v in res.items() if not k.startswith('_')}
        print(json.dumps(clean, ensure_ascii=False))
        return 0

    import data_update
    result = sync_ranked_data(
        probe_dir=probe,
        region=args.region,
        tier=args.tier,
        force=args.force,
        pause_check=lambda: 'in_match' if data_update.game_busy() else None,
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get('state') in ('updated', 'up_to_date', 'paused', 'skipped_degraded') else 1


if __name__ == '__main__':
    raise SystemExit(main())
