"""Real-screen Win32 layered preview controller for Ranked Mode overlays.

Allows users to inspect true native resolution & DPI placement of all Ranked overlays
directly on their real monitor WITHOUT entering a match or Practice Tool:
  - `bp`: 4-sided outer BP preview (Top 3 Counter strips, interactive lane dropdown,
    bottom minimalist rune bar + hover tooltip, top personal nemesis Ban / comp plaque).
    Attaches to a live `LeagueClientUx` window if open; otherwise uses a centered
    1280x720 virtual client frame on the primary monitor.
  - `loading`: 10-player frameless loading screen stats rows at the primary monitor's
    real resolution.
  - `ingame`: Tab ranked stats + visible item gold banner AND `~` 1v1 lane matchup card
    simultaneously at the primary monitor's real resolution.

Safety & anti-ban contract:
  - 100% offline local snapshots + Win32 layered windows (`over_game=False`, zero LCU writes,
    zero screen capture, zero OCR).
  - Strictly mutually exclusive with any live match or real ChampSelect: entering a real
    game/loading/BP immediately hides all preview windows and deletes `ranked_preview.json`.
  - Automatically closes on `Esc`, explicit `收起预览`, or 60-second TTL expiration.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from ranked_counter import compute_bp_counters, prune_manual_lanes
from ranked_counter_data import CANONICAL_LANES
from runtime_paths import PROBE

PREVIEW_FILENAME = 'ranked_preview.json'
DEFAULT_TTL_SECONDS = 60
MAX_TTL_SECONDS = 300
VALID_SCENES: frozenset[str] = frozenset(('bp', 'loading', 'ingame'))
LIVE_BLOCKING_STATES: frozenset[str] = frozenset(('champ_select', 'loading', 'waiting', 'in_game', 'death'))


def preview_state_path(probe_dir: Path | str | None = None) -> Path:
    base = Path(probe_dir) if probe_dir is not None else PROBE
    return base / PREVIEW_FILENAME


def clear_preview_request(path: Path | str | None = None) -> bool:
    """Safely remove `ranked_preview.json` if present."""
    target = Path(path) if path is not None else preview_state_path()
    try:
        target.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def write_preview_request(
    scene: str,
    *,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    path: Path | str | None = None,
    now: float | None = None,
    token: str | None = None,
) -> Path:
    """Atomically write or clear a preview request file."""
    target = Path(path) if path is not None else preview_state_path()
    norm = str(scene or '').strip().lower()
    if norm in ('', 'none', 'stop', 'off'):
        clear_preview_request(target)
        return target
    if norm not in VALID_SCENES:
        raise ValueError(f'Unsupported ranked preview scene: {scene!r}')
    ts = time.time() if now is None else float(now)
    ttl = max(5, min(int(ttl_seconds), MAX_TTL_SECONDS))
    payload = {
        'scene': norm,
        'createdAt': ts,
        'expiresAt': ts + ttl,
        'ttlSeconds': ttl,
        'token': token or uuid.uuid4().hex[:12],
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f'.{target.name}.{uuid.uuid4().hex[:8]}.tmp')
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return target


def read_preview_request(
    path: Path | str | None = None,
    *,
    now: float | None = None,
    cleanup_expired: bool = True,
) -> dict[str, Any] | None:
    """Read and validate `ranked_preview.json`; returns None when absent, stopped, or expired."""
    target = Path(path) if path is not None else preview_state_path()
    try:
        raw_text = target.read_text(encoding='utf-8-sig')
    except OSError:
        return None
    try:
        data = json.loads(raw_text)
    except ValueError:
        if cleanup_expired:
            clear_preview_request(target)
        return None
    if not isinstance(data, dict):
        if cleanup_expired:
            clear_preview_request(target)
        return None

    scene = str(data.get('scene') or '').strip().lower()
    if scene in ('', 'none', 'stop', 'off'):
        if cleanup_expired:
            clear_preview_request(target)
        return None
    if scene not in VALID_SCENES:
        if cleanup_expired:
            clear_preview_request(target)
        return None

    ts = time.time() if now is None else float(now)
    created_raw = data.get('createdAt')
    expires_raw = data.get('expiresAt')
    ttl_raw = data.get('ttlSeconds')

    created = float(created_raw) if isinstance(created_raw, (int, float)) and not isinstance(created_raw, bool) else None
    ttl = (
        max(5, min(int(ttl_raw), MAX_TTL_SECONDS))
        if isinstance(ttl_raw, (int, float)) and not isinstance(ttl_raw, bool)
        else DEFAULT_TTL_SECONDS
    )
    if isinstance(expires_raw, (int, float)) and not isinstance(expires_raw, bool):
        expires = float(expires_raw)
    elif created is not None:
        expires = created + ttl
    else:
        if cleanup_expired:
            clear_preview_request(target)
        return None

    # Cap stale/future timestamps defensively.
    if created is not None:
        expires = min(expires, created + MAX_TTL_SECONDS)
    if expires <= ts or (created is not None and created > ts + 30.0):
        if cleanup_expired:
            clear_preview_request(target)
        return None

    return {
        'scene': scene,
        'createdAt': created if created is not None else (expires - ttl),
        'expiresAt': expires,
        'ttlSeconds': ttl,
        'token': str(data.get('token') or ''),
    }


def is_live_match_blocking_preview(
    state: dict[str, Any] | None,
    fresh: bool,
    *,
    game_present: bool = False,
) -> bool:
    """True when a real match/loading/BP session is active and must preempt any preview."""
    if game_present:
        return True
    if not fresh or not isinstance(state, dict):
        return False
    return str(state.get('state') or '') in LIVE_BLOCKING_STATES


def virtual_bp_rect(
    mon: dict[str, int],
    *,
    work_area: dict[str, int] | None = None,
) -> tuple[int, int, int, int]:
    """Compute a centered 1280x720 virtual LeagueClient frame on `mon` with outer-strip clearance."""
    area = work_area or mon
    al = int(area.get('left', mon['left']))
    at = int(area.get('top', mon['top']))
    aw = int(area.get('width', mon['width']))
    ah = int(area.get('height', mon['height']))

    # Leave room for left/right ~176px strips + top/bottom ~56px bars on smaller screens.
    max_w = max(640, aw - 360)
    max_h = max(360, ah - 140)
    scale = min(1.0, max_w / 1280.0, max_h / 720.0)
    vw = max(640, round(1280 * scale))
    vh = max(360, round(720 * scale))
    if vw > aw - 20:
        vw = max(480, aw - 20)
        vh = round(vw * 9 / 16)
    if vh > ah - 20:
        vh = max(300, ah - 20)
        vw = round(vh * 16 / 9)

    left = al + (aw - vw) // 2
    top = at + (ah - vh) // 2
    return (left, top, left + vw, top + vh)


def build_preview_bp_payload() -> dict[str, Any]:
    """Build realistic 10-champion Ranked BP fixture backed by real 16.24 snapshots."""
    bp = {
        'queueId': 440,
        'isRanked': True,
        'anonymous': False,
        'hasPendingBans': True,
        'timerPhase': 'BAN_PICK',
        'bans': [266, 84, 555, 238, 117, 154],
        'myTeam': [
            {'slot': 0, 'cellId': 0, 'championId': 122, 'locked': True, 'assignedPosition': 'top', 'isSelf': True},
            {'slot': 1, 'cellId': 1, 'championId': 64, 'locked': True, 'assignedPosition': 'jungle', 'isSelf': False},
            {'slot': 2, 'cellId': 2, 'championId': 103, 'locked': True, 'assignedPosition': 'middle', 'isSelf': False},
            {'slot': 3, 'cellId': 3, 'championId': 222, 'locked': True, 'assignedPosition': 'bottom', 'isSelf': False},
            {'slot': 4, 'cellId': 4, 'championId': 412, 'locked': True, 'assignedPosition': 'utility', 'isSelf': False},
        ],
        'theirTeam': [
            {'slot': 0, 'cellId': 5, 'championId': 114, 'locked': True, 'assignedPosition': '', 'isSelf': False},
            {'slot': 1, 'cellId': 6, 'championId': 234, 'locked': True, 'assignedPosition': '', 'isSelf': False},
            {'slot': 2, 'cellId': 7, 'championId': 3, 'locked': True, 'assignedPosition': '', 'isSelf': False},
            {'slot': 3, 'cellId': 8, 'championId': 51, 'locked': True, 'assignedPosition': '', 'isSelf': False},
            {'slot': 4, 'cellId': 9, 'championId': 111, 'locked': True, 'assignedPosition': '', 'isSelf': False},
        ],
    }
    allies_stats = [
        {
            'championId': 122, 'status': 'ok', 'isSelf': True, 'position': 'top',
            'tierLabel': '翡翠I 64LP', 'recentWinRate': 0.62, 'kda': 3.4, 'streakTag': '4连胜',
            'primaryRank': {'tier': 'EMERALD', 'division': 'I', 'lp': 64, 'games': 86, 'winRate': 0.58},
        },
        {
            'championId': 64, 'status': 'ok', 'isSelf': False, 'position': 'jungle',
            'tierLabel': '钻石IV 22LP', 'recentWinRate': 0.55, 'kda': 3.1, 'streakTag': '',
            'primaryRank': {'tier': 'DIAMOND', 'division': 'IV', 'lp': 22, 'games': 112, 'winRate': 0.54},
        },
        {
            'championId': 103, 'status': 'ok', 'isSelf': False, 'position': 'middle',
            'tierLabel': '翡翠II 48LP', 'recentWinRate': 0.50, 'kda': 2.8, 'streakTag': '',
            'primaryRank': {'tier': 'EMERALD', 'division': 'II', 'lp': 48, 'games': 64, 'winRate': 0.51},
        },
        {
            'championId': 222, 'status': 'ok', 'isSelf': False, 'position': 'bottom',
            'tierLabel': '铂金I 82LP', 'recentWinRate': 0.42, 'kda': 2.1, 'streakTag': '3连败',
            'primaryRank': {'tier': 'PLATINUM', 'division': 'I', 'lp': 82, 'games': 48, 'winRate': 0.46},
        },
        {
            'championId': 412, 'status': 'hidden', 'isSelf': False, 'position': 'utility',
            'tierLabel': '隐藏/暂无',
        },
    ]
    personal_bans = [
        {'championId': 114, 'lane': 'top', 'avgGoldDiff14': -580, 'goldLabel': '-580g', 'games': 6, 'wins': 1, 'losses': 5},
        {'championId': 24, 'lane': 'top', 'avgGoldDiff14': -420, 'goldLabel': '-420g', 'games': 5, 'wins': 1, 'losses': 4},
        {'championId': 67, 'lane': 'top', 'avgGoldDiff14': -360, 'goldLabel': '-360g', 'games': 4, 'wins': 1, 'losses': 3},
    ]
    personal_matchup = {
        'championId': 114,
        'lane': 'top',
        'tone': 'disadvantage',
        'tag': '你14m -580g · 1-5',
        'avgGoldDiff14': -580,
        'games': 6,
    }
    return {
        'bp': bp,
        'alliesStats': allies_stats,
        'personalBans': personal_bans,
        'personalMatchup': personal_matchup,
    }


def build_preview_loading_snapshot() -> dict[str, Any]:
    """Build realistic 10-player Ranked loading & Tab snapshot (with premade groups & archetype micro-tags)."""
    team_one = [
        {
            'championId': 122, 'position': 'top', 'status': 'ok', 'isSelf': True,
            'tierLabel': '翡翠I 62LP', 'recentWinRate': 0.59, 'kda': 3.4, 'streakTag': '4连胜',
            'champGames': 18, 'champWinRate': 0.67,
            'premadeGroupId': 1, 'premadeLabel': '双排', 'premadeSize': 2,
            'archetypeTag': '绝活',
            'primaryRank': {'tier': 'EMERALD', 'division': 'I', 'lp': 62, 'games': 74, 'winRate': 0.59},
        },
        {
            'championId': 64, 'position': 'jungle', 'status': 'ok', 'isSelf': False,
            'tierLabel': '钻石IV 28LP', 'recentWinRate': 0.56, 'recentGames': 25, 'kda': 3.1, 'streakTag': '',
            'champGames': 22, 'champWinRate': 0.59,
            'premadeGroupId': 1, 'premadeLabel': '双排', 'premadeSize': 2,
            'archetypeTag': None, 'dataSource': 'sgp',
            'primaryRank': {'tier': 'DIAMOND', 'division': 'IV', 'lp': 28, 'games': 0, 'winRate': None, 'lossesKnown': False},
        },
        {
            'championId': 103, 'position': 'middle', 'status': 'ok', 'isSelf': False,
            'tierLabel': '翡翠II 48LP', 'recentWinRate': 0.52, 'kda': 2.9, 'streakTag': '',
            'champGames': 0, 'champWinRate': None,
            'premadeGroupId': 2, 'premadeLabel': '双排', 'premadeSize': 2,
            'archetypeTag': '首秀',
            'primaryRank': {'tier': 'EMERALD', 'division': 'II', 'lp': 48, 'games': 64, 'winRate': 0.52},
        },
        {
            'championId': 222, 'position': 'bottom', 'status': 'ok', 'isSelf': False,
            'tierLabel': '铂金I 82LP', 'recentWinRate': 0.44, 'kda': 2.1, 'streakTag': '3连败',
            'champGames': 0, 'champWinRate': None,
            'premadeGroupId': 2, 'premadeLabel': '双排', 'premadeSize': 2,
            'archetypeTag': '补(辅)', 'tiltTag': '', 'coreTag': '',
            'primaryRank': {'tier': 'PLATINUM', 'division': 'I', 'lp': 82, 'games': 48, 'winRate': 0.44},
        },
        {
            'championId': 412, 'position': 'utility', 'status': 'hidden', 'isSelf': False,
            'tierLabel': '隐藏/暂无',
            'premadeGroupId': None, 'premadeLabel': '', 'premadeSize': 0,
            'archetypeTag': None, 'tiltTag': '', 'coreTag': '',
        },
    ]
    team_two = [
        {
            'championId': 10, 'position': 'top', 'status': 'ok', 'isSelf': False,
            'tierLabel': '大师 145LP', 'recentWinRate': 0.59, 'kda': 3.6, 'streakTag': '5连胜',
            'champGames': 26, 'champWinRate': 0.62,
            'premadeGroupId': None, 'premadeLabel': '', 'premadeSize': 0,
            'archetypeTag': '绝活', 'tiltTag': '', 'coreTag': '核心',
            'level': 11, 'spell1Id': 4, 'spell2Id': 12, 'items': [{'itemID': 3158}, {'itemID': 3118}],
            'primaryRank': {'tier': 'MASTER', 'division': '', 'lp': 145, 'games': 140, 'winRate': 0.59},
        },
        {
            'championId': 234, 'position': 'jungle', 'status': 'ok', 'isSelf': False,
            'tierLabel': '钻石III 51LP', 'recentWinRate': 0.53, 'kda': 3.0, 'streakTag': '',
            'champGames': 0, 'champWinRate': None,
            'premadeGroupId': None, 'premadeLabel': '', 'premadeSize': 0,
            'archetypeTag': '首秀', 'tiltTag': '', 'coreTag': '',
            'level': 10, 'spell1Id': 4, 'spell2Id': 11, 'items': [{'itemID': 3071}],
            'primaryRank': {'tier': 'DIAMOND', 'division': 'III', 'lp': 51, 'games': 95, 'winRate': 0.53},
        },
        {
            'championId': 126, 'position': 'middle', 'status': 'ok', 'isSelf': False,
            'tierLabel': '翡翠I 18LP', 'recentWinRate': 0.45, 'kda': 1.9, 'streakTag': '3连败',
            'champGames': 0, 'champWinRate': None,
            'premadeGroupId': None, 'premadeLabel': '', 'premadeSize': 0,
            'archetypeTag': '补位', 'tiltTag': '红温', 'coreTag': '',
            'level': 11, 'spell1Id': 4, 'spell2Id': 14, 'items': [],
            'primaryRank': {'tier': 'EMERALD', 'division': 'I', 'lp': 18, 'games': 72, 'winRate': 0.45},
        },
        {
            'championId': 51, 'position': 'bottom', 'status': 'ok', 'isSelf': False,
            'tierLabel': '翡翠III 77LP', 'recentWinRate': 0.56, 'kda': 3.3, 'streakTag': '',
            'champGames': 20, 'champWinRate': 0.60,
            'premadeGroupId': 1, 'premadeLabel': '双排', 'premadeSize': 2,
            'archetypeTag': '绝活',
            'level': 9, 'spell1Id': 4, 'spell2Id': 21, 'items': [],
            'primaryRank': {'tier': 'EMERALD', 'division': 'III', 'lp': 77, 'games': 58, 'winRate': 0.56},
        },
        {
            'championId': 111, 'position': 'utility', 'status': 'ok', 'isSelf': False,
            'tierLabel': '黄金I 90LP', 'recentWinRate': 0.51, 'kda': 2.7, 'streakTag': '',
            'champGames': 16, 'champWinRate': 0.50,
            'premadeGroupId': 1, 'premadeLabel': '双排', 'premadeSize': 2,
            'archetypeTag': None,
            'level': 5, 'spell1Id': 4, 'spell2Id': 3, 'items': [],
            'primaryRank': {'tier': 'GOLD', 'division': 'I', 'lp': 90, 'games': 60, 'winRate': 0.51},
        },
    ]
    item_gold = {
        'orderTotal': 22900,
        'chaosTotal': 19800,
        'byTeamChampion': {
            ('ORDER', 122): 5200, ('ORDER', 64): 4500, ('ORDER', 103): 4600, ('ORDER', 222): 5400, ('ORDER', 412): 3200,
            ('CHAOS', 10): 4000, ('CHAOS', 234): 4900, ('CHAOS', 126): 4600, ('CHAOS', 51): 3800, ('CHAOS', 111): 2500,
        },
        'byChampionId': {
            122: 5200, 64: 4500, 103: 4600, 222: 5400, 412: 3200,
            10: 4000, 234: 4900, 126: 4600, 51: 3800, 111: 2500,
        },
    }
    jungler_scout = {
        'status': 'ready',
        'version': 3,
        'wave': 3,
        'enemyChampionId': 234,
        'enemyChampionName': '佛耶戈',
        'enemyTeamSide': 'red',
        'enemyTeamId': 200,
        'summarySampleCount': 30,
        'detailsSampleCount': 28,
        'totalTargetCount': 30,
        'sameSideCount': 14,
        'sameChampCount': 7,
        'openingText': '红方 79% 下往上刷(蓝开)',
        'sameChampText': '佛耶戈7局 86%蓝开',
        'gankText': '前4.5m偏抓上 58%',
        'styleTag': '偏前期抓人',
        'invadeTag': '爱反野42%',
        'objectiveTag': '偏控巢虫',
        'traitText': '偏前期抓人 · 爱反野42% · 偏控巢虫',
        'sampleLabel': '参考 28 局 · 红方 14 局',
        'fullLine': '敌方打野 · 佛耶戈 ｜ 红方 79% 下往上刷(蓝开) · 佛耶戈7局 86%蓝开 ｜ 前4.5m偏抓上 58% ｜ 偏前期抓人 · 爱反野42% ｜ 参考 28 局 · 红方 14 局',
        'truncatedReason': None,
    }
    return {
        'queueId': 420,
        'teamOne': team_one,
        'teamTwo': team_two,
        'cardRows': [
            [p['championId'] for p in team_one],
            [p['championId'] for p in team_two],
        ],
        'itemGold': item_gold,
        'myChampionId': 122,
        'enemyChampionId': 10,
        'lane': 'top',
        'gameTime': 1080.0,
        'junglerScout': jungler_scout,
    }


def build_preview_corner_stopwatch_entries() -> list[dict[str, Any]]:
    """Build deterministic enemy cooldown entries showcasing D+F+R (3-spell), single-summoner, and single-R orbs."""
    from ranked_spell_stopwatch import (
        RankedSpellStopwatch,
        build_enemy_stopwatch_rows,
        collect_corner_stopwatch_entries,
    )

    snap = build_preview_loading_snapshot()
    rows = build_enemy_stopwatch_rows(snap['teamTwo'], None, enemy_live_team='CHAOS', game_time=900.0)
    sw = RankedSpellStopwatch()
    # Full 3-spell orb (D+F+R): Caitlyn Flash (14s, <20s warm-gold) + Barrier (112s, 3-digit) + R (42s)
    sw.set_timer_for_preview(3, 'D', 14.0, 300.0, game_time=900.0, mono=100.0)
    sw.set_timer_for_preview(3, 'F', 112.0, 180.0, game_time=900.0, mono=100.0)
    sw.set_timer_for_preview(3, 'R', 42.0, 90.0, game_time=900.0, mono=100.0)
    # Single-summoner orb: Jayce Ignite (48s)
    sw.set_timer_for_preview(2, 'F', 48.0, 180.0, game_time=900.0, mono=100.0)
    # Single-ultimate orb: Viego R (86s)
    sw.set_timer_for_preview(1, 'R', 86.0, 100.0, game_time=900.0, mono=100.0)
    enriched = sw.apply_to_rows(rows, game_time=900.0, mono=100.0)
    return collect_corner_stopwatch_entries(enriched)


def _monitor_for_rect(mons: list[dict[str, int]], rect: tuple[int, int, int, int], fallback: int = 0) -> dict[str, int]:
    cx = (rect[0] + rect[2]) // 2
    cy = (rect[1] + rect[3]) // 2
    for m in mons:
        if m['left'] <= cx < m['left'] + m['width'] and m['top'] <= cy < m['top'] + m['height']:
            return m
    return mons[fallback] if 0 <= fallback < len(mons) else mons[0]


class RankedPreviewController:
    """Owns isolated `over_game=False` Win32 layered preview windows for all 3 preview scenes."""

    PANEL_ATTRS = (
        'bp_left', 'bp_right', 'bp_dropdown', 'bp_runes', 'bp_rune_tip', 'bp_top',
        'loading_top', 'loading_bot', 'loading_scout',
        'ingame_tab', 'ingame_tab_timers', 'ingame_matchup',
    )

    def __init__(
        self,
        mons: list[dict[str, int]],
        *,
        primary: int = 0,
        log_path: str | None = None,
        log: Callable[[str], None] | None = None,
        panel_factory: Callable[..., Any] | None = None,
        path: Path | str | None = None,
    ):
        self.mons = mons
        self.primary = primary
        self.log_path = log_path
        self._log = log or (lambda _msg: None)
        self._panel_factory = panel_factory
        self._path = Path(path) if path is not None else preview_state_path()

        self.bp_left = self.bp_right = self.bp_dropdown = None
        self.bp_runes = self.bp_rune_tip = self.bp_top = None
        self.loading_top = self.loading_bot = self.loading_scout = None
        self.ingame_tab = self.ingame_tab_timers = self.ingame_matchup = None

        self.active_scene: str | None = None
        self.active_token: str | None = None
        self._render_key: Any = None
        self._ingame_timers_key: Any = None
        self._ingame_timers_hover: str | None = None
        self._ingame_timers_meta: dict[str, Any] | None = None
        self._ingame_stopwatch: Any = None
        self._dropdown_key: Any = None
        self._rune_key: Any = None
        self._rune_tip_key: Any = None
        self._manual_lanes: dict[tuple[str, int], dict[str, Any]] = {}
        self._open_menu: dict[str, Any] | None = None
        self._hover_item: str | None = None
        self._hover_btn: tuple[str, int] | None = None
        self._strip_meta: dict[str, Any] = {}
        self._dropdown_meta: dict[str, Any] | None = None
        self._rune_index: int = 0
        self._rune_hover: Any = None
        self._rune_bar_meta: dict[str, Any] | None = None
        self._prev_keys = (False, False, False)
        self._live_cleared: bool = False

    @property
    def active(self) -> bool:
        return self.active_scene is not None

    def _make_panel(self, mon: dict[str, int], *, decorative: bool = False, interactive: bool = False):
        if self._panel_factory is not None:
            try:
                return self._panel_factory(
                    mon, log_path=self.log_path, over_game=False,
                    decorative=decorative, interactive=interactive,
                )
            except TypeError:
                return self._panel_factory(
                    mon, log_path=self.log_path, over_game=False, decorative=decorative,
                )
        from win_overlay import Panel
        return Panel(mon, log_path=self.log_path, over_game=False, decorative=decorative, interactive=interactive)

    def _hide_panels(self, attrs: tuple[str, ...] | None = None) -> None:
        for attr in (attrs or self.PANEL_ATTRS):
            win = getattr(self, attr, None)
            if win is not None and getattr(win, 'desired', False):
                win.hide()

    def _reset_bp_interaction(self) -> None:
        self._manual_lanes.clear()
        self._open_menu = None
        self._hover_item = None
        self._hover_btn = None
        self._strip_meta = {}
        self._dropdown_meta = None
        self._dropdown_key = None
        self._rune_index = 0
        self._rune_hover = None
        self._rune_bar_meta = None
        self._rune_key = None
        self._rune_tip_key = None

    def hide(self, *, clear_file: bool = False) -> None:
        had = self.active_scene is not None
        self._hide_panels()
        self._reset_bp_interaction()
        self.active_scene = None
        self.active_token = None
        self._render_key = None
        self._ingame_timers_key = None
        self._ingame_timers_hover = None
        self._ingame_timers_meta = None
        self._ingame_stopwatch = None
        if clear_file:
            clear_preview_request(self._path)
        if had:
            self._log('排位实屏预览已收起')

    def close(self) -> None:
        self.hide(clear_file=False)
        for attr in self.PANEL_ATTRS:
            win = getattr(self, attr, None)
            if win is not None:
                win.close()
                setattr(self, attr, None)

    def _close_bp_dropdown(self) -> None:
        if self.bp_dropdown is not None and getattr(self.bp_dropdown, 'desired', False):
            self.bp_dropdown.hide()
        self._open_menu = None
        self._hover_item = None
        self._dropdown_key = None
        self._dropdown_meta = None
        self._render_key = None

    def _hide_bp_rune_tip(self) -> None:
        if self.bp_rune_tip is not None and getattr(self.bp_rune_tip, 'desired', False):
            self.bp_rune_tip.hide()
        self._rune_tip_key = None

    def _keep_popups_above(self) -> None:
        if self.bp_dropdown is not None and getattr(self.bp_dropdown, 'visible', False) and getattr(self.bp_dropdown, 'hwnd', None):
            for peer in (self.bp_left, self.bp_right):
                if peer is not None and getattr(peer, 'visible', False) and getattr(peer, 'hwnd', None):
                    self.bp_dropdown.keep_above(peer.hwnd)
        if (self.bp_rune_tip is not None and getattr(self.bp_rune_tip, 'visible', False)
                and self.bp_runes is not None and getattr(self.bp_runes, 'visible', False)
                and getattr(self.bp_runes, 'hwnd', None)):
            self.bp_rune_tip.keep_above(self.bp_runes.hwnd)

    def _consume_bp_actions(self) -> bool:
        changed = False
        if self.bp_dropdown is not None and getattr(self.bp_dropdown, 'visible', False):
            for action in self.bp_dropdown.take_actions():
                if not isinstance(action, str) or not action.startswith('lane-select:'):
                    continue
                choice = action.removeprefix('lane-select:')
                if isinstance(self._open_menu, dict):
                    key = (self._open_menu['side'], int(self._open_menu['slot']))
                    if choice == 'auto':
                        self._manual_lanes.pop(key, None)
                    elif choice in CANONICAL_LANES:
                        self._manual_lanes[key] = {
                            'championId': int(self._open_menu['championId']),
                            'lane': choice,
                            'cellId': self._open_menu.get('cellId'),
                        }
                self._close_bp_dropdown()
                changed = True

        for panel in (self.bp_left, self.bp_right):
            if panel is None or not getattr(panel, 'visible', False):
                continue
            for action in panel.take_actions():
                if not isinstance(action, str) or not action.startswith('lane-btn:'):
                    continue
                parts = action.split(':')
                if len(parts) != 3 or not parts[2].isdigit():
                    continue
                side_name, slot_idx = parts[1], int(parts[2])
                if self._open_menu and self._open_menu.get('side') == side_name and self._open_menu.get('slot') == slot_idx:
                    self._close_bp_dropdown()
                    changed = True
                    continue
                slots = (self._strip_meta.get(side_name) or {}).get('slots') or ()
                slot = slots[slot_idx] if 0 <= slot_idx < len(slots) else None
                if slot and slot.get('locked') and slot.get('championId'):
                    self._open_menu = {
                        'side': side_name,
                        'slot': slot_idx,
                        'championId': int(slot['championId']),
                        'cellId': slot.get('cellId'),
                    }
                    self._hover_item = None
                    self._dropdown_key = None
                    self._render_key = None
                    changed = True

        if self.bp_runes is not None and getattr(self.bp_runes, 'visible', False):
            for action in self.bp_runes.take_actions():
                if not isinstance(action, str) or not action.startswith('rune-page:'):
                    continue
                raw_idx = action.removeprefix('rune-page:')
                if raw_idx.isdigit():
                    new_idx = int(raw_idx)
                    if new_idx != self._rune_index:
                        self._rune_index = new_idx
                        self._rune_key = None
                        changed = True
        return changed

    def _poll_bp_input(self, key_state: Callable[[int], int], cursor_pos: tuple[int, int] | None) -> tuple[bool, bool]:
        """Returns (dismiss_preview, state_changed)."""
        from ranked_bp_overlay import hit_test_dropdown_row

        l_down = bool(key_state(0x01) & 0x8000)
        r_down = bool(key_state(0x02) & 0x8000)
        esc_down = bool(key_state(0x1B) & 0x8000)
        prev_l, prev_r, prev_esc = self._prev_keys
        self._prev_keys = (l_down, r_down, esc_down)
        l_edge = l_down and not prev_l
        r_edge = r_down and not prev_r
        esc_edge = esc_down and not prev_esc

        if esc_edge:
            return True, False

        if self.active_scene != 'bp':
            return False, False

        changed = False

        def _cursor_in_trigger(pos):
            if pos is None:
                return None
            cx, cy = pos
            for sname, sinfo in self._strip_meta.items():
                geo = sinfo.get('geo')
                if not geo:
                    continue
                sx, sy = geo['x'], geo['y']
                for act, (bl, bt, br, bb) in (sinfo.get('hotspots') or {}).items():
                    if sx + bl <= cx < sx + br and sy + bt <= cy < sy + bb:
                        parts = act.split(':')
                        if len(parts) == 3 and parts[2].isdigit():
                            return (sname, int(parts[2]))
            return None

        if self._open_menu is not None:
            dd_meta = self._dropdown_meta
            inside_dd = False
            new_hover = None
            if dd_meta and cursor_pos is not None:
                dgeo = dd_meta['geo']
                lx = cursor_pos[0] - dgeo['x']
                ly = cursor_pos[1] - dgeo['y']
                if 0 <= lx < dgeo['width'] and 0 <= ly < dgeo['height']:
                    inside_dd = True
                    new_hover = hit_test_dropdown_row(dd_meta.get('rows'), lx, ly)
            if new_hover != self._hover_item:
                self._hover_item = new_hover
                changed = True
            if not inside_dd:
                if r_edge or (l_edge and _cursor_in_trigger(cursor_pos) is None):
                    self._close_bp_dropdown()
                    changed = True

        hovered_btn = _cursor_in_trigger(cursor_pos)
        if hovered_btn != self._hover_btn:
            self._hover_btn = hovered_btn
            changed = True

        new_rune_hover = None
        if isinstance(self._rune_bar_meta, dict) and cursor_pos is not None and self.bp_runes is not None and getattr(self.bp_runes, 'visible', False):
            rgeo = self._rune_bar_meta.get('geo')
            if isinstance(rgeo, dict):
                rx = cursor_pos[0] - int(rgeo['x'])
                ry = cursor_pos[1] - int(rgeo['y'])
                if 0 <= rx < int(rgeo['width']) and 0 <= ry < int(rgeo['height']):
                    new_rune_hover = 'bar'
                    for act, (hl, ht, hr, hb) in (self._rune_bar_meta.get('hotspots') or {}).items():
                        if act.startswith('rune-page:') and hl <= rx < hr and ht <= ry < hb:
                            raw_i = act.removeprefix('rune-page:')
                            if raw_i.isdigit():
                                new_rune_hover = int(raw_i)
                                break
        if new_rune_hover != self._rune_hover:
            self._rune_hover = new_rune_hover
            if new_rune_hover is None:
                self._hide_bp_rune_tip()
            changed = True
        return False, changed

    def _render_bp(
        self,
        settings: Any,
        client_target: tuple[Any, tuple[int, int, int, int], str] | None,
        *,
        force: bool = False,
    ) -> None:
        from ranked_ban_overlay import compute_ban_bar_geometry, render_personal_ban_bar
        from ranked_bp_overlay import (
            compute_dropdown_geometry,
            compute_strip_geometry,
            dropdown_dimensions,
            render_bp_counter_strip,
            render_lane_dropdown,
        )
        from ranked_comp_overlay import compute_comp_bar_geometry, monitor_work_area, render_bp_comp_pills
        from ranked_insights import analyze_bp_comp
        from ranked_rune_overlay import (
            compute_rune_bar_geometry,
            compute_rune_tooltip_geometry,
            render_rune_bar,
            render_rune_hover_tooltip,
        )
        from ranked_runes import get_champion_base_winrate, get_recommended_runes

        self._hide_panels(('loading_top', 'loading_bot', 'loading_scout', 'ingame_tab', 'ingame_tab_timers', 'ingame_matchup'))

        primary_mon = self.mons[self.primary] if 0 <= self.primary < len(self.mons) else self.mons[0]
        if client_target and client_target[2] == 'client' and client_target[1]:
            hwnd, rect, kind = client_target
            mon = _monitor_for_rect(self.mons, rect, self.primary)
            work_area = monitor_work_area(mon)
        else:
            mon = primary_mon
            work_area = monitor_work_area(mon)
            hwnd, rect, kind = None, virtual_bp_rect(mon, work_area=work_area), 'client'

        payload = build_preview_bp_payload()
        bp = payload['bp']
        allies_stats = payload['alliesStats']
        source = getattr(settings, 'ranked_counter_source', 'dual')
        self._manual_lanes = prune_manual_lanes(self._manual_lanes, bp)
        counters = compute_bp_counters(bp, source=source, manual_lanes=self._manual_lanes)
        my_slots = counters.get('myTeam') or []
        their_slots = counters.get('theirTeam') or []

        # Attach realistic personal 14m micro-tag onto enemy top slot (Fiora 114).
        pm = payload['personalMatchup']
        for eslot in their_slots:
            if isinstance(eslot, dict) and eslot.get('championId') == pm['championId']:
                eslot['personalMatchup'] = pm
                break

        mon_rect = (mon['left'], mon['top'], mon['width'], mon['height'])
        work_rect = (work_area['left'], work_area['top'], work_area['width'], work_area['height'])
        manual_sig = tuple(sorted(
            (side, idx, entry['championId'], entry['lane'])
            for (side, idx), entry in self._manual_lanes.items()
        ))
        open_sig = (self._open_menu['side'], self._open_menu['slot']) if isinstance(self._open_menu, dict) else None
        key = ('bp', hwnd, rect, mon_rect, work_rect, source, manual_sig, open_sig, self._hover_btn)

        if force or key != self._render_key:
            left_geo = compute_strip_geometry(mon, rect, 'left', has_stats_header=True)
            right_geo = compute_strip_geometry(mon, rect, 'right', has_stats_header=False)
            left_active = self._open_menu['slot'] if (self._open_menu and self._open_menu['side'] == 'myTeam') else None
            right_active = self._open_menu['slot'] if (self._open_menu and self._open_menu['side'] == 'theirTeam') else None
            left_hover = self._hover_btn[1] if (self._hover_btn and self._hover_btn[0] == 'myTeam') else None
            right_hover = self._hover_btn[1] if (self._hover_btn and self._hover_btn[0] == 'theirTeam') else None

            left_res = render_bp_counter_strip(
                my_slots, left_geo, teammate_stats=allies_stats,
                active_slot=left_active, hover_slot=left_hover, return_hotspots=True,
            )
            right_res = render_bp_counter_strip(
                their_slots, right_geo,
                active_slot=right_active, hover_slot=right_hover, return_hotspots=True,
            )
            left_img, left_spots = left_res if left_res is not None else (None, {})
            right_img, right_spots = right_res if right_res is not None else (None, {})
            self._strip_meta = {
                'myTeam': {'geo': left_geo, 'hotspots': left_spots, 'slots': my_slots},
                'theirTeam': {'geo': right_geo, 'hotspots': right_spots, 'slots': their_slots},
            }

            for attr, view_name, img, spots, geo in (
                ('bp_left', 'ranked-bp-left', left_img, left_spots, left_geo),
                ('bp_right', 'ranked-bp-right', right_img, right_spots, right_geo),
            ):
                panel = getattr(self, attr, None)
                if img is None:
                    if panel is not None and getattr(panel, 'desired', False):
                        panel.hide()
                    continue
                if panel is None:
                    panel = self._make_panel(mon, decorative=False)
                    setattr(self, attr, panel)
                panel.mon = mon
                panel.target_hwnd, panel.target_rect, panel.target_kind = hwnd, rect, kind
                panel.view_kind = view_name
                panel.inline_anchor = geo['anchor']
                panel.show_image(img, persistent=True, hotspots=spots or None)

            # Top outside bar: show personal nemesis Ban plaque (or comp pills if ledger disabled).
            cl, ct, cr, cb = rect
            scale = max(0.45, min((cb - ct) / 720.0, 2.5))
            if getattr(settings, 'ranked_ledger_enabled', True):
                top_img = render_personal_ban_bar(payload['personalBans'], 'top', scale=scale)
                top_geo = compute_ban_bar_geometry(mon, rect, top_img.size, work_area=work_area) if top_img else None
                top_kind = 'ranked-bp-bans'
            else:
                analysis = analyze_bp_comp(my_slots, their_slots)
                top_img = render_bp_comp_pills(analysis, scale=scale)
                top_geo = compute_comp_bar_geometry(mon, rect, top_img.size, work_area=work_area) if top_img else None
                top_kind = 'ranked-bp-comp'

            if top_img is not None and top_geo is not None:
                if self.bp_top is None:
                    self.bp_top = self._make_panel(mon, decorative=True)
                self.bp_top.mon = mon
                self.bp_top.target_hwnd, self.bp_top.target_rect, self.bp_top.target_kind = hwnd, rect, kind
                self.bp_top.view_kind = top_kind
                self.bp_top.inline_anchor = top_geo['anchor']
                self.bp_top.show_decoration(top_img)
            elif self.bp_top is not None and getattr(self.bp_top, 'desired', False):
                self.bp_top.hide()

            self._render_key = key

        # Interactive lane dropdown popup
        if isinstance(self._open_menu, dict):
            side_name = self._open_menu['side']
            slot_idx = int(self._open_menu['slot'])
            side_info = self._strip_meta.get(side_name) or {}
            slots = side_info.get('slots') or ()
            strip_geo = side_info.get('geo')
            btn_rect = (side_info.get('hotspots') or {}).get(f'lane-btn:{side_name}:{slot_idx}')
            slot = slots[slot_idx] if 0 <= slot_idx < len(slots) else None
            if slot and strip_geo and btn_rect:
                d_scale = float(strip_geo['scale'])
                dd_size = dropdown_dimensions(d_scale)
                dd_geo = compute_dropdown_geometry(mon, strip_geo, btn_rect, dd_size, client_rect=rect)
                dd_key = (
                    hwnd, rect, mon_rect, side_name, slot_idx, slot.get('lane'),
                    slot.get('autoLane'), bool(slot.get('isManualLane')), self._hover_item, dd_geo['x'], dd_geo['y'],
                )
                if force or dd_key != self._dropdown_key or self.bp_dropdown is None or not getattr(self.bp_dropdown, 'visible', False):
                    dd_img, dd_spots, dd_rows = render_lane_dropdown(slot, d_scale, hover_key=self._hover_item)
                    if self.bp_dropdown is None:
                        self.bp_dropdown = self._make_panel(mon, decorative=False)
                    self.bp_dropdown.mon = mon
                    self.bp_dropdown.target_hwnd, self.bp_dropdown.target_rect, self.bp_dropdown.target_kind = hwnd, rect, kind
                    self.bp_dropdown.view_kind = 'ranked-bp-dropdown'
                    self.bp_dropdown.inline_anchor = dd_geo['anchor']
                    self.bp_dropdown.show_image(dd_img, persistent=True, hotspots=dd_spots)
                    self._dropdown_key = dd_key
                    self._dropdown_meta = {'geo': dd_geo, 'hotspots': dd_spots, 'rows': dd_rows}
            else:
                self._close_bp_dropdown()
        elif self.bp_dropdown is not None and getattr(self.bp_dropdown, 'desired', False):
            self.bp_dropdown.hide()

        # Bottom minimalist pure-icon rune bar + hover winrate delta tooltip
        pages = get_recommended_runes(122, 'top')
        if pages:
            idx = self._rune_index if 0 <= self._rune_index < len(pages) else 0
            self._rune_index = idx
            cl, ct, cr, cb = rect
            r_scale = max(0.45, min((cb - ct) / 720.0, 2.5))
            hover_dot = self._rune_hover if isinstance(self._rune_hover, int) else None
            r_key = (hwnd, rect, mon_rect, work_rect, idx, len(pages), hover_dot)
            if force or r_key != self._rune_key or self.bp_runes is None or not getattr(self.bp_runes, 'visible', False):
                rendered = render_rune_bar(pages, active_index=idx, scale=r_scale, hover_index=hover_dot)
                if rendered is not None:
                    r_img, r_spots = rendered
                    r_geo = compute_rune_bar_geometry(mon, rect, r_img.size, work_area=work_area)
                    if self.bp_runes is None:
                        self.bp_runes = self._make_panel(mon, decorative=False)
                    self.bp_runes.mon = mon
                    self.bp_runes.target_hwnd, self.bp_runes.target_rect, self.bp_runes.target_kind = hwnd, rect, kind
                    self.bp_runes.view_kind = 'ranked-bp-runes'
                    self.bp_runes.inline_anchor = r_geo['anchor']
                    self.bp_runes.show_image(r_img, persistent=True, hotspots=r_spots or None)
                    self._rune_key = r_key
                    self._rune_bar_meta = {'geo': r_geo, 'hotspots': r_spots, 'pages': pages, 'champ_id': 122, 'lane': 'top'}

            if self._rune_hover is not None and isinstance(self._rune_bar_meta, dict):
                tip_idx = hover_dot if hover_dot is not None else idx
                base_wr = get_champion_base_winrate(122, 'top')
                bgeo = self._rune_bar_meta['geo']
                tip_key = (hwnd, rect, mon_rect, work_rect, tip_idx, base_wr, bgeo['x'], bgeo['y'])
                if force or tip_key != self._rune_tip_key or self.bp_rune_tip is None or not getattr(self.bp_rune_tip, 'visible', False):
                    tip_img = render_rune_hover_tooltip(pages, tip_idx, base_winrate=base_wr, scale=float(bgeo.get('scale', r_scale)))
                    if tip_img is not None:
                        tip_geo = compute_rune_tooltip_geometry(mon, bgeo, tip_img.size, rect, work_area=work_area)
                        if self.bp_rune_tip is None:
                            self.bp_rune_tip = self._make_panel(mon, decorative=True)
                        self.bp_rune_tip.mon = mon
                        self.bp_rune_tip.target_hwnd, self.bp_rune_tip.target_rect, self.bp_rune_tip.target_kind = hwnd, rect, kind
                        self.bp_rune_tip.view_kind = 'ranked-bp-rune-tip'
                        self.bp_rune_tip.inline_anchor = tip_geo['anchor']
                        self.bp_rune_tip.show_decoration(tip_img)
                        self._rune_tip_key = tip_key
            else:
                self._hide_bp_rune_tip()

        self._keep_popups_above()

    def _render_loading(self, *, force: bool = False) -> None:
        from ranked_stats_views import (
            LOADING_LAYOUT_VERSION,
            render_loading_jungler_scout_bar,
            render_loading_ranked_row,
        )

        self._hide_panels(('bp_left', 'bp_right', 'bp_dropdown', 'bp_runes', 'bp_rune_tip', 'bp_top',
                           'ingame_tab', 'ingame_tab_timers', 'ingame_matchup'))
        mon = self.mons[self.primary] if 0 <= self.primary < len(self.mons) else self.mons[0]
        rect = (mon['left'], mon['top'], mon['left'] + mon['width'], mon['top'] + mon['height'])
        key = ('loading', LOADING_LAYOUT_VERSION, rect)
        if not force and key == self._render_key and self.loading_top is not None and getattr(self.loading_top, 'visible', False):
            return

        snap = build_preview_loading_snapshot()
        width, height = mon['width'], mon['height']
        for idx, (attr, team, row_ids) in enumerate((
            ('loading_top', snap['teamOne'], snap['cardRows'][0]),
            ('loading_bot', snap['teamTwo'], snap['cardRows'][1]),
        )):
            rendered = render_loading_ranked_row(team, width, height, idx, card_row=row_ids)
            panel = getattr(self, attr, None)
            if rendered is None:
                if panel is not None and getattr(panel, 'desired', False):
                    panel.hide()
                continue
            img, anchor = rendered
            if panel is None:
                panel = self._make_panel(mon, decorative=True)
                setattr(self, attr, panel)
            panel.mon = mon
            panel.target_hwnd, panel.target_rect, panel.target_kind = None, rect, 'game'
            panel.view_kind = 'ranked-loading'
            panel.inline_anchor = anchor
            panel.show_decoration(img)

        scout_rendered = render_loading_jungler_scout_bar(snap.get('junglerScout'), width, height)
        if scout_rendered is None:
            if self.loading_scout is not None and getattr(self.loading_scout, 'desired', False):
                self.loading_scout.hide()
        else:
            s_img, s_anchor = scout_rendered
            if self.loading_scout is None:
                self.loading_scout = self._make_panel(mon, decorative=True)
            self.loading_scout.mon = mon
            self.loading_scout.target_hwnd, self.loading_scout.target_rect, self.loading_scout.target_kind = None, rect, 'game'
            self.loading_scout.view_kind = 'ranked-loading-scout'
            self.loading_scout.inline_anchor = s_anchor
            self.loading_scout.show_decoration(s_img)

        self._render_key = key

    def _render_ingame(self, settings: Any = None, *, force: bool = False, cursor_pos: tuple[int, int] | None = None) -> None:
        from ranked_insights import build_matchup_card_data
        from ranked_matchup_overlay import render_matchup_card
        from ranked_spell_stopwatch import (
            RankedSpellStopwatch,
            SLOTS,
            build_enemy_stopwatch_rows,
            resolve_enemy_side,
        )
        from ranked_stats_views import (
            order_team_players_by_lane,
            render_tab_ranked_board,
            render_tab_stopwatch_strip,
        )

        self._hide_panels(('bp_left', 'bp_right', 'bp_dropdown', 'bp_runes', 'bp_rune_tip', 'bp_top',
                           'loading_top', 'loading_bot', 'loading_scout'))
        mon = self.mons[self.primary] if 0 <= self.primary < len(self.mons) else self.mons[0]
        rect = (mon['left'], mon['top'], mon['left'] + mon['width'], mon['top'] + mon['height'])
        stopwatch_on = bool(getattr(settings, 'ranked_spell_stopwatch_enabled', False))
        key = ('ingame', rect, stopwatch_on)
        snap = build_preview_loading_snapshot()
        team_one = order_team_players_by_lane(snap['teamOne'])
        team_two = order_team_players_by_lane(snap['teamTwo'])
        width, height = mon['width'], mon['height']

        if force or key != self._render_key or self.ingame_tab is None or not getattr(self.ingame_tab, 'visible', False):
            tab_bottom = 0
            tab_rendered = render_tab_ranked_board(
                team_one, team_two, width, height,
                queue_id=snap['queueId'], item_gold=snap['itemGold'],
                with_stopwatch=stopwatch_on,
            )
            if tab_rendered is not None:
                img, anchor = tab_rendered
                tab_bottom = anchor[1] + img.height
                if stopwatch_on:
                    from ranked_stats_views import tab_ranked_board_geometry
                    geo = tab_ranked_board_geometry(width, height, with_stopwatch=True)
                    if geo is not None:
                        tab_bottom += int(geo['dockGap']) + int(geo['dockHeight'])
                if self.ingame_tab is None:
                    self.ingame_tab = self._make_panel(mon, decorative=True)
                self.ingame_tab.mon = mon
                self.ingame_tab.target_hwnd, self.ingame_tab.target_rect, self.ingame_tab.target_kind = None, rect, 'game'
                self.ingame_tab.view_kind = 'ranked-tab'
                self.ingame_tab.inline_anchor = anchor
                self.ingame_tab.show_decoration(img)

            card_data = build_matchup_card_data(snap['myChampionId'], snap['enemyChampionId'], snap['lane'])
            scout_for_preview = snap.get('junglerScout') if getattr(settings, 'ranked_jungler_scout_enabled', True) else None
            matchup_rendered = render_matchup_card(
                card_data,
                width,
                height,
                jungler_scout=scout_for_preview,
                live_game_time=snap.get('gameTime', 1080.0),
                live_item_gold=snap.get('itemGold'),
                my_team='teamOne',
            )
            if matchup_rendered is not None:
                img, anchor = matchup_rendered
                # When previewing Tab and ~ card simultaneously, place the centered ~ card cleanly below Tab.
                preview_y = max(anchor[1], tab_bottom + max(12, round(height * 0.015)))
                preview_y = min(preview_y, max(12, height - img.height - 16))
                if self.ingame_matchup is None:
                    self.ingame_matchup = self._make_panel(mon, decorative=True)
                self.ingame_matchup.mon = mon
                self.ingame_matchup.target_hwnd, self.ingame_matchup.target_rect, self.ingame_matchup.target_kind = None, rect, 'game'
                self.ingame_matchup.view_kind = 'ranked-matchup-card'
                self.ingame_matchup.inline_anchor = (anchor[0], preview_y)
                self.ingame_matchup.show_decoration(img)

            self._render_key = key

        # Companion manual enemy stopwatch strip in preview when opted in via settings.
        if not getattr(settings, 'ranked_spell_stopwatch_enabled', False):
            if self.ingame_tab_timers is not None and getattr(self.ingame_tab_timers, 'desired', False):
                self.ingame_tab_timers.hide()
            self._ingame_timers_key = None
            return

        now_mono = time.monotonic()
        if self._ingame_stopwatch is None:
            sw = self._ingame_stopwatch = RankedSpellStopwatch()
            sw.set_timer_for_preview(0, 'D', 248.0, 273.0, game_time=900.0, mono=now_mono)
            sw.set_timer_for_preview(1, 'R', 86.0, 100.0, game_time=900.0, mono=now_mono)
            sw.set_timer_for_preview(3, 'D', 18.0, 300.0, game_time=900.0, mono=now_mono)
        sw = self._ingame_stopwatch
        enemy_key, enemy_live_team, dock_side = resolve_enemy_side(
            team_one, team_two, my_champion_id=snap['myChampionId'],
        )
        enemy_team = team_two if enemy_key == 'teamTwo' else team_one
        rows = build_enemy_stopwatch_rows(enemy_team, None, enemy_live_team=enemy_live_team, game_time=900.0)

        clicked = False
        if self.ingame_tab_timers is not None and getattr(self.ingame_tab_timers, 'visible', False):
            take_clicks = getattr(self.ingame_tab_timers, 'take_click_events', None)
            events = take_clicks() if callable(take_clicks) else [
                ('left', act) for act in self.ingame_tab_timers.take_actions()
            ]
            for btn, action in events:
                if not isinstance(action, str) or not action.startswith('timer:'):
                    continue
                parts = action.split(':')
                if len(parts) == 3 and parts[1].isdigit() and parts[2] in SLOTS:
                    r_idx, s_name = int(parts[1]), parts[2]
                    if 0 <= r_idx < len(rows):
                        spec = (rows[r_idx].get('slots') or {}).get(s_name) or {}
                        if spec.get('clickable'):
                            if sw.handle_click(r_idx, s_name, btn, spec.get('effectiveCd'), mono=now_mono):
                                clicked = True

        hover_action = None
        if (self.ingame_tab_timers is not None and getattr(self.ingame_tab_timers, 'visible', False)
                and isinstance(self._ingame_timers_meta, dict) and cursor_pos is not None):
            pos = getattr(self.ingame_tab_timers, 'pos', None)
            if pos is not None:
                lx, ly = cursor_pos[0] - pos[0], cursor_pos[1] - pos[1]
                for act, (hl, ht, hr, hb) in (self._ingame_timers_meta.get('hotspots') or {}).items():
                    if hl <= lx < hr and ht <= ly < hb:
                        hover_action = act
                        break

        tick_sig = sw.render_tick_signature(mono=now_mono)
        t_key = (rect, dock_side, tick_sig, hover_action)
        if not force and not clicked and t_key == self._ingame_timers_key and self.ingame_tab_timers is not None and getattr(self.ingame_tab_timers, 'visible', False):
            return

        enriched = sw.apply_to_rows(rows, mono=now_mono)
        t_rendered = render_tab_stopwatch_strip(enriched, width, height, dock_side=dock_side, hover_action=hover_action)
        if t_rendered is None:
            return
        t_img, t_anchor, t_spots = t_rendered
        if self.ingame_tab_timers is None:
            self.ingame_tab_timers = self._make_panel(mon, decorative=False, interactive=True)
        self.ingame_tab_timers.mon = mon
        self.ingame_tab_timers.target_hwnd, self.ingame_tab_timers.target_rect, self.ingame_tab_timers.target_kind = None, rect, 'game'
        self.ingame_tab_timers.view_kind = 'ranked-tab-timers'
        self.ingame_tab_timers.inline_anchor = t_anchor
        self.ingame_tab_timers.show_image(t_img, persistent=True, hotspots=t_spots or None)
        if self.ingame_tab is not None and getattr(self.ingame_tab, 'hwnd', None):
            self.ingame_tab_timers.keep_above(self.ingame_tab.hwnd)
        self._ingame_timers_key = t_key
        self._ingame_timers_hover = hover_action
        self._ingame_timers_meta = {'anchor': t_anchor, 'hotspots': t_spots}

    def tick(
        self,
        *,
        settings: Any,
        state: dict[str, Any] | None,
        state_fresh: bool,
        game_present: bool = False,
        client_target: tuple[Any, tuple[int, int, int, int], str] | None = None,
        now: float | None = None,
        key_state: Callable[[int], int] | None = None,
        cursor_pos: tuple[int, int] | None = None,
    ) -> bool:
        """Advance preview state once per overlay tick. Returns True while preview is active."""
        ts = time.time() if now is None else float(now)

        # Hard mutual exclusion: real match/loading/champ_select immediately preempts preview
        # with zero steady-state disk I/O during live gameplay.
        if is_live_match_blocking_preview(state, state_fresh, game_present=game_present):
            if self.active or not self._live_cleared:
                self.hide(clear_file=True)
                self._live_cleared = True
            return False
        self._live_cleared = False

        req = read_preview_request(self._path, now=ts, cleanup_expired=True)
        if req is None:
            if self.active:
                self.hide(clear_file=False)
            return False

        scene = req['scene']
        token = req['token']
        switching = (scene != self.active_scene) or (token != self.active_token)
        if switching:
            self._reset_bp_interaction()
            self.active_scene = scene
            self.active_token = token
            self._render_key = None
            # Pre-open enemy flex/top lane dropdown on fresh BP preview so dropdown is immediately inspectable.
            if scene == 'bp':
                self._open_menu = {'side': 'theirTeam', 'slot': 0, 'championId': 114, 'cellId': 5}
            self._log(f'排位实屏预览已开启 -> {scene}')

        for attr in self.PANEL_ATTRS:
            win = getattr(self, attr, None)
            if win is not None and getattr(win, 'desired', False):
                win.tick(allow_background=False)

        ks = key_state if key_state is not None else ctypes.windll.user32.GetAsyncKeyState
        cpos = cursor_pos
        if cpos is None and scene in ('bp', 'ingame'):
            pt = ctypes.wintypes.POINT()
            if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
                cpos = (pt.x, pt.y)

        dismiss, input_changed = self._poll_bp_input(ks, cpos)
        if dismiss:
            self.hide(clear_file=True)
            return False

        action_changed = self._consume_bp_actions() if scene == 'bp' else False
        force = switching or input_changed or action_changed

        if scene == 'bp':
            self._render_bp(settings, client_target, force=force)
        elif scene == 'loading':
            self._render_loading(force=force)
        elif scene == 'ingame':
            self._render_ingame(settings, force=force, cursor_pos=cpos)
        return True


__all__ = [
    'DEFAULT_TTL_SECONDS',
    'LIVE_BLOCKING_STATES',
    'PREVIEW_FILENAME',
    'RankedPreviewController',
    'VALID_SCENES',
    'build_preview_bp_payload',
    'build_preview_corner_stopwatch_entries',
    'build_preview_loading_snapshot',
    'clear_preview_request',
    'is_live_match_blocking_preview',
    'preview_state_path',
    'read_preview_request',
    'virtual_bp_rect',
    'write_preview_request',
]
