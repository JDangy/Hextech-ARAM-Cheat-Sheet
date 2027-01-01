"""Pure-local Ranked first-14-minute laning ledger (SQLite) & personal nemesis queries.

Design & Anti-Ban / Zero-In-Game-Overhead Redlines:
  1. 100% pure-local read-only LCU GET only (never POST/PUT/PATCH/DELETE, never breaks Solo/Duo anonymity).
  2. Strict zero in-game disk I/O & scan law:
       - SQLite writes and LCU match-history / timeline fetches are ONLY permitted when
         `phase in ('None', 'Lobby', 'EndOfGame', 'PreEndOfGame')`.
       - Cold-start backfill runs ONLY in idle lobby (`None` / `Lobby`), throttled.
       - Single-match ingest runs ONLY once upon `EndOfGame` / `PreEndOfGame`.
       - During `InProgress` / `GameStart`, ALL write/backfill requests are strictly rejected.
  3. Disentangled 14-minute laning score (`lane_score_14`):
       - Computed strictly from pre-14m gold/CS/XP/early-death differentials against the
         same-lane enemy opponent; NEVER mixes full-game win/loss into laning performance.
  4. Sliding match-count window (default recent 100 ranked games, NO 30-day hard cutoff)
     with gentle exponential recency decay + strict `min_games = 3` noise floor.
"""
from __future__ import annotations

import contextlib
import itertools
import json
import math
import os
import random
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

from runtime_paths import HERE, PROBE, ROOT

# Self-contained constants & validators (kept strictly in sync with ranked_counter / ranked_stats)
# so desktop_backend --ranked-ledger-dashboard never pulls in urllib/http/concurrent/ranked_stats.
RANKED_QUEUES: frozenset[int] = frozenset((420, 440))
REMAKE_MIN_DURATION_SEC = 240
ROLE_ALGO_VERSION = 3
SMITE_SPELL_ID = 11
DEFAULT_SYNC_FLUSH_BATCH = 5
MAX_CONSECUTIVE_TRANSPORT_ERRORS = 3
# World Atlas quest line (3865-3877) + classic Relic Shield / Shoulderguards / Spellthief / Sickle lines (3850-3864).
SUPPORT_ITEM_IDS: frozenset[int] = frozenset(range(3850, 3878))
_BLUE_FOUNTAIN = (400.0, 400.0)
_RED_FOUNTAIN = (14300.0, 14300.0)
_FOUNTAIN_AFK_RADIUS = 1800.0
_COORD_WINDOW_START_MS = 2 * 60 * 1000   # 2:00 (skip fountain/early invade noise)
_COORD_WINDOW_END_MS = 12 * 60 * 1000    # 12:00 (before mid-game ARAM grouping)
_ZERO_PUUID = '00000000-0000-0000-0000-000000000000'
_VALID_PUUID_RE = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')

CANONICAL_LANES = ('top', 'jungle', 'middle', 'bottom', 'utility')
LANE_LABELS_ZH = {
    'top': '上',
    'jungle': '野',
    'middle': '中',
    'bottom': '下',
    'utility': '辅',
}
LANE_FULL_LABELS_ZH = {
    'top': '上单',
    'jungle': '打野',
    'middle': '中单',
    'bottom': '下路',
    'utility': '辅助',
}
_LANE_ALIASES = {
    'top': 'top',
    'toplane': 'top',
    'jungle': 'jungle',
    'jug': 'jungle',
    'jng': 'jungle',
    'mid': 'middle',
    'middle': 'middle',
    'bot': 'bottom',
    'bottom': 'bottom',
    'adc': 'bottom',
    'carry': 'bottom',
    'sup': 'utility',
    'supp': 'utility',
    'support': 'utility',
    'utility': 'utility',
}


def normalize_lane(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    return _LANE_ALIASES.get(raw.strip().lower())


def is_valid_puuid(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    return stripped != _ZERO_PUUID and bool(_VALID_PUUID_RE.fullmatch(stripped))

# Strict phase allowlists enforcing zero in-game SQLite writes / LCU history scans.
ALLOWED_WRITE_PHASES: frozenset[str] = frozenset(('None', 'Lobby', 'EndOfGame', 'PreEndOfGame'))
IDLE_BACKFILL_PHASES: frozenset[str] = frozenset(('None', 'Lobby'))
ENDGAME_SYNC_PHASES: frozenset[str] = frozenset(('EndOfGame', 'PreEndOfGame'))

METRIC_TIMELINE_FRAMES_14 = 'timeline_frames_14'
METRIC_TIMELINE_DELTAS_14 = 'timeline_deltas_14'
METRIC_FULL_GAME_FALLBACK = 'full_game_fallback'

METRIC_QUALITY_RANK: dict[str, int] = {
    METRIC_FULL_GAME_FALLBACK: 1,
    METRIC_TIMELINE_DELTAS_14: 2,
    METRIC_TIMELINE_FRAMES_14: 3,
}

METRIC_CONFIDENCE_WEIGHTS: dict[str, float] = {
    METRIC_TIMELINE_FRAMES_14: 1.00,
    METRIC_TIMELINE_DELTAS_14: 0.85,
    METRIC_FULL_GAME_FALLBACK: 0.45,
}

MIN_ROLE_SOLVER_MARGIN = 1.5
TIMELINE_14M_TOLERANCE_MS = 90_000  # +/- 90s around 840,000 ms (12:30 .. 15:30)

DEFAULT_WINDOW_GAMES = 100
DEFAULT_MIN_GAMES = 3
DEFAULT_DECAY_RATE = 0.0075  # rank 0 -> 1.00, rank 79 -> ~0.553, rank 99 -> ~0.476
CROSS_PATCH_WEIGHT = 0.85
PLATE_CUTOFF_MS = 14 * 60 * 1000  # 840,000 ms (14:00 turret plate drop)

_PATCH_RE = re.compile(r'^(\d+\.\d+)')

_SCHEMA_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS ranked_matchups (
    game_id           INTEGER NOT NULL,
    puuid             TEXT    NOT NULL,
    queue_id          INTEGER NOT NULL,
    game_creation     INTEGER NOT NULL,
    game_duration     INTEGER NOT NULL,
    patch             TEXT    NOT NULL DEFAULT '',
    my_champion_id    INTEGER NOT NULL,
    my_lane           TEXT    NOT NULL,
    enemy_champion_id INTEGER NOT NULL,
    win               INTEGER NOT NULL,
    gold_diff_14      REAL    NOT NULL,
    cs_diff_14        REAL    NOT NULL,
    xp_diff_14        REAL    NOT NULL,
    kills_14          INTEGER NOT NULL DEFAULT 0,
    deaths_14         INTEGER NOT NULL DEFAULT 0,
    assists_14        INTEGER NOT NULL DEFAULT 0,
    enemy_deaths_14   INTEGER NOT NULL DEFAULT 0,
    lane_score_14     REAL    NOT NULL,
    metric_source     TEXT    NOT NULL,
    role_algo_version INTEGER NOT NULL DEFAULT 1,
    created_at        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (game_id, puuid)
)
"""

_SCHEMA_META_SQL = """
CREATE TABLE IF NOT EXISTS ledger_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
)
"""

_SCHEMA_INDEX_STMTS = (
    """
    CREATE INDEX IF NOT EXISTS idx_rm_puuid_creation
        ON ranked_matchups (puuid, game_creation DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_rm_puuid_lane_creation
        ON ranked_matchups (puuid, my_lane, game_creation DESC)
    """,
)

_SCHEMA_SQL = (
    _SCHEMA_TABLE_SQL + ';\n'
    + _SCHEMA_META_SQL + ';\n'
    + ';\n'.join(stmt.strip() for stmt in _SCHEMA_INDEX_STMTS) + ';\n'
)

DEFAULT_BACKFILL_TARGET_GAMES = 80
DEFAULT_BACKFILL_BATCH_SIZE = 10
DEFAULT_TIMELINE_RECENT_LIMIT = 30
DEFAULT_PAGE_SIZE = 20
DEFAULT_POLITE_DELAY_RANGE = (0.20, 0.35)
DEFAULT_DB_STAT_TTL = 2.0


def default_ledger_db_path() -> Path:
    """Return default local SQLite path under runtime directory, supporting env override."""
    override = os.environ.get('LOL_RANKED_LEDGER_DB')
    if override and override.strip():
        return Path(override.strip())
    return PROBE / 'ranked_ledger.db'


def is_write_phase_allowed(phase: str | None) -> bool:
    """True strictly in idle / post-game phases; False during InProgress / GameStart / BP."""
    return isinstance(phase, str) and phase in ALLOWED_WRITE_PHASES


def is_backfill_phase_allowed(phase: str | None) -> bool:
    """True strictly in idle client lobby phases (`None` / `Lobby`)."""
    return isinstance(phase, str) and phase in IDLE_BACKFILL_PHASES


def is_endgame_phase(phase: str | None) -> bool:
    """True strictly in post-game settlement phases (`EndOfGame` / `PreEndOfGame`)."""
    return isinstance(phase, str) and phase in ENDGAME_SYNC_PHASES


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
        return parsed if parsed > 0 else None
    return None


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        return v if math.isfinite(v) else None
    if isinstance(value, str):
        try:
            v = float(value.strip())
            return v if math.isfinite(v) else None
        except ValueError:
            return None
    return None


def _extract_patch(game: dict[str, Any]) -> str:
    raw = str(game.get('gameVersion') or game.get('patch') or '').strip()
    m = _PATCH_RE.match(raw)
    return m.group(1) if m else raw[:12]


def _participant_stats(participant: dict[str, Any] | None) -> dict[str, Any]:
    """Return nested LCU Match-V4 `stats` dict or flat SGP Match-V5 participant dict."""
    if not isinstance(participant, dict):
        return {}
    nested = participant.get('stats')
    return nested if isinstance(nested, dict) else participant


def _timeline_frames(timeline: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Extract frame list from either LCU (`timeline['frames']`) or SGP DETAILS (`timeline['json']['frames']`)."""
    if not isinstance(timeline, dict):
        return []
    frames = timeline.get('frames')
    if not isinstance(frames, list):
        nested = timeline.get('json')
        if isinstance(nested, dict):
            frames = nested.get('frames')
    if not isinstance(frames, list):
        return []
    return [f for f in frames if isinstance(f, dict)]


def _participant_smite(participant: dict[str, Any] | None) -> bool:
    if not isinstance(participant, dict):
        return False
    for key in ('spell1Id', 'spell2Id', 'summoner1Id', 'summoner2Id'):
        if _positive_int(participant.get(key)) == SMITE_SPELL_ID:
            return True
    return False


def _participant_support_item_static(participant: dict[str, Any] | None) -> bool:
    if not isinstance(participant, dict):
        return False
    stats = _participant_stats(participant)
    for src in (stats, participant):
        for slot in range(7):
            iid = _positive_int(src.get(f'item{slot}'))
            if iid in SUPPORT_ITEM_IDS:
                return True
    return False


def _authoritative_participant_lane(participant: dict[str, Any] | None) -> str | None:
    """Extract authoritative Match-V5 position (`teamPosition` / `individualPosition` / `selectedPosition`)."""
    if not isinstance(participant, dict):
        return None
    for field in ('teamPosition', 'individualPosition', 'selectedPosition', 'assignedPosition'):
        lane = normalize_lane(participant.get(field))
        if lane in CANONICAL_LANES:
            return lane
    return None


def _weak_timeline_lane_role(participant: dict[str, Any] | None) -> tuple[str, str]:
    if not isinstance(participant, dict):
        return '', ''
    tl = participant.get('timeline') if isinstance(participant.get('timeline'), dict) else {}
    raw_lane = str(tl.get('lane') or participant.get('lane') or '').strip().upper()
    raw_role = str(tl.get('role') or participant.get('role') or '').strip().upper()
    return raw_lane, raw_role


def normalize_participant_lane(participant: dict[str, Any] | None) -> str | None:
    """Normalize a single participant's position from authoritative fields or explicit timeline lane.

    NOTE: Deliberately ignores Riot Match-V4's notorious garbage fallback (`lane='NONE', role='DUO_SUPPORT'`)
    unless authoritative fields or explicit lane/support item signals exist.
    """
    if not isinstance(participant, dict):
        return None
    auth = _authoritative_participant_lane(participant)
    if auth is not None:
        return auth
    raw_lane, raw_role = _weak_timeline_lane_role(participant)
    if raw_lane == 'TOP':
        return 'top'
    if raw_lane == 'JUNGLE':
        return 'jungle'
    if raw_lane in ('MID', 'MIDDLE'):
        return 'middle'
    if raw_lane in ('BOT', 'BOTTOM'):
        if raw_role in ('SUPPORT', 'DUO_SUPPORT', 'UTILITY'):
            return 'utility'
        if raw_role in ('CARRY', 'DUO_CARRY', 'BOTTOM', 'ADC', 'DUO', 'SOLO', 'NONE', ''):
            return 'bottom'
        return 'bottom'
    if raw_role in ('SUPPORT', 'DUO_SUPPORT', 'UTILITY') and _participant_support_item_static(participant):
        return 'utility'
    return None


def _classify_sr_lane_coord(x: float, y: float) -> str:
    """Classify a Summoner's Rift coordinate `(x, y)` into `'top'`, `'middle'`, `'bottom'`, or `'jungle'`."""
    # Top lane L-corridor (upper-left)
    if (x <= 4200.0 and y >= 9200.0) or (x <= 3200.0 and y >= 5000.0) or (y >= 11600.0 and x <= 9800.0):
        return 'top'
    # Bot lane L-corridor (lower-right)
    if (x >= 10600.0 and y <= 5600.0) or (x >= 11600.0 and y <= 9800.0) or (y <= 3200.0 and x >= 5000.0):
        return 'bottom'
    # Mid lane diagonal corridor
    if abs(x - y) <= 1750.0 and 3600.0 <= x <= 11200.0 and 3600.0 <= y <= 11200.0:
        return 'middle'
    return 'jungle'


def _extract_timeline_role_signals(
    timeline: dict[str, Any] | None,
    team_by_pid: dict[int, int] | None = None,
) -> tuple[dict[int, tuple[float, float]], dict[int, dict[str, float]], set[int], set[int]]:
    """Extract 14m CS, 2-12m map zone heat fractions, early support item buys, and fountain-AFK PIDs."""
    frames = _timeline_frames(timeline)
    if not frames:
        return {}, {}, set(), set()

    bought_support_pids: set[int] = set()
    coord_counts: dict[int, dict[str, int]] = {}
    total_pos_frames: dict[int, int] = {}
    non_fountain_frames: dict[int, int] = {}

    for idx, frame in enumerate(frames):
        ts = _finite_float(frame.get('timestamp'))
        for ev in frame.get('events') or ():
            if not isinstance(ev, dict):
                continue
            ev_ts = _finite_float(ev.get('timestamp'))
            if ev_ts is not None and ev_ts > PLATE_CUTOFF_MS:
                continue
            if ev.get('type') == 'ITEM_PURCHASED':
                iid = _positive_int(ev.get('itemId'))
                pid = _positive_int(ev.get('participantId'))
                if pid is not None and iid in SUPPORT_ITEM_IDS:
                    bought_support_pids.add(pid)

        in_window = (
            (_COORD_WINDOW_START_MS <= ts <= _COORD_WINDOW_END_MS)
            if ts is not None
            else (2 <= idx <= 12)
        )
        if not in_window:
            continue

        pframes = frame.get('participantFrames')
        if not isinstance(pframes, dict):
            continue
        for raw_pid, pf in pframes.items():
            if not isinstance(pf, dict):
                continue
            pid = _positive_int(pf.get('participantId')) or _positive_int(raw_pid)
            if pid is None:
                continue
            pos = pf.get('position')
            if not isinstance(pos, dict):
                continue
            x = _finite_float(pos.get('x'))
            y = _finite_float(pos.get('y'))
            if x is None or y is None:
                continue
            total_pos_frames[pid] = total_pos_frames.get(pid, 0) + 1
            tid = (team_by_pid or {}).get(pid)
            if tid not in (100, 200):
                tid = 100 if pid <= 5 else 200
            fountain = _BLUE_FOUNTAIN if tid == 100 else _RED_FOUNTAIN
            if math.hypot(x - fountain[0], y - fountain[1]) <= _FOUNTAIN_AFK_RADIUS:
                continue
            non_fountain_frames[pid] = non_fountain_frames.get(pid, 0) + 1
            zone = _classify_sr_lane_coord(x, y)
            bucket = coord_counts.setdefault(pid, {'top': 0, 'middle': 0, 'bottom': 0, 'jungle': 0})
            bucket[zone] += 1

    coord_fracs: dict[int, dict[str, float]] = {}
    for pid, bucket in coord_counts.items():
        n = non_fountain_frames.get(pid, 0)
        if n >= 3:
            coord_fracs[pid] = {k: bucket[k] / float(n) for k in ('top', 'middle', 'bottom', 'jungle')}

    afk_pids: set[int] = {
        pid for pid, tot in total_pos_frames.items()
        if tot >= 4 and non_fountain_frames.get(pid, 0) <= 1
    }

    cs14_by_pid: dict[int, tuple[float, float]] = {}
    target_frame = _select_14m_timeline_frame(frames)
    pframes_14 = target_frame.get('participantFrames') if isinstance(target_frame, dict) else None
    if isinstance(pframes_14, dict):
        for raw_pid, pf in pframes_14.items():
            if not isinstance(pf, dict):
                continue
            pid = _positive_int(pf.get('participantId')) or _positive_int(raw_pid)
            if pid is None:
                continue
            lane_cs = _finite_float(pf.get('minionsKilled'))
            jg_cs = _finite_float(pf.get('jungleMinionsKilled'))
            if lane_cs is not None or jg_cs is not None:
                cs14_by_pid[pid] = (lane_cs or 0.0, jg_cs or 0.0)

    return cs14_by_pid, coord_fracs, bought_support_pids, afk_pids


def _select_14m_timeline_frame(
    frames: list[dict[str, Any]],
    *,
    target_ms: int = PLATE_CUTOFF_MS,
    tolerance_ms: int = TIMELINE_14M_TOLERANCE_MS,
    required_pids: tuple[int, ...] = (),
) -> dict[str, Any] | None:
    """Select the timeline frame closest to `target_ms` (840,000 ms = 14:00) within `tolerance_ms`.

    Rejects truncated or short timelines that never reach `target_ms - tolerance_ms` instead of
    blindly indexing `frames[min(14, len(frames) - 1)]`, and validates that every PID in
    `required_pids` exists in `participantFrames` with numeric `totalGold`.
    """
    if not isinstance(frames, list) or not frames:
        return None
    best_frame: dict[str, Any] | None = None
    best_dist: float = float('inf')
    req = tuple(int(p) for p in required_pids if _positive_int(p) is not None)
    for frame in frames:
        if not isinstance(frame, dict):
            continue
        ts = _finite_float(frame.get('timestamp'))
        if ts is None or ts < 0.0:
            continue
        dist = abs(ts - float(target_ms))
        if dist > float(tolerance_ms):
            continue
        pframes = frame.get('participantFrames')
        if not isinstance(pframes, dict) or not pframes:
            continue
        if req:
            ok_pids = True
            for pid in req:
                pf = pframes.get(str(pid)) or pframes.get(pid)
                if not isinstance(pf, dict) or _finite_float(pf.get('totalGold')) is None:
                    ok_pids = False
                    break
            if not ok_pids:
                continue
        if dist < best_dist:
            best_dist = dist
            best_frame = frame
    return best_frame


def _extract_neutral_minions(stats: dict[str, Any]) -> float | None:
    """Extract total neutral/jungle monster kills across Match-V4 and Match-V5/SGP schemas."""
    raw_jg = _finite_float(stats.get('neutralMinionsKilled'))
    if raw_jg is not None:
        return raw_jg
    ally_jg = _finite_float(stats.get('totalAllyJungleMinionsKilled'))
    enemy_jg = _finite_float(stats.get('totalEnemyJungleMinionsKilled'))
    if ally_jg is not None or enemy_jg is not None:
        return (ally_jg or 0.0) + (enemy_jg or 0.0)
    return None


def _estimate_14m_cs(
    participant: dict[str, Any],
    pid: int | None,
    cs14_by_pid: dict[int, tuple[float, float]],
    game_duration: int,
) -> tuple[float | None, float | None]:
    """Return `(lane_cs_14, jg_cs_14)` from L1 timeline frame, L2 deltas, or scaled full-game stats."""
    if pid is not None and pid in cs14_by_pid:
        return cs14_by_pid[pid]
    dur_min = max(1.0, float(game_duration) / 60.0) if game_duration > 0 else 25.0
    scale_14 = min(14.0, dur_min) / dur_min
    stats = _participant_stats(participant)
    tl = participant.get('timeline') if isinstance(participant.get('timeline'), dict) else {}

    lane_cs = _weighted_14m_delta(tl.get('creepsPerMinDeltas'))
    if lane_cs is None:
        raw_lane = _finite_float(stats.get('totalMinionsKilled'))
        if raw_lane is not None:
            lane_cs = raw_lane * scale_14

    raw_jg = _extract_neutral_minions(stats)
    jg_cs = (raw_jg * scale_14) if raw_jg is not None else None
    return lane_cs, jg_cs


def _resolve_participant_ids(
    game: dict[str, Any],
    participants: list[dict[str, Any]],
    timeline: dict[str, Any] | None = None,
) -> dict[int, int]:
    """Map participant index -> canonical timeline participantId (1..10).

    Prefers explicit `{participantId, puuid}` entries in `timeline['json']['participants']`
    (matching `ranked_jungler_scout`), then falls back to `timeline['metadata']['participants']`.
    """
    tl_puuid_to_pid: dict[str, int] = {}
    if isinstance(timeline, dict):
        body = timeline.get('json') if isinstance(timeline.get('json'), dict) else timeline
        for container in (body, timeline):
            parts = container.get('participants')
            if isinstance(parts, list):
                for idx, item in enumerate(parts):
                    if isinstance(item, dict) and isinstance(item.get('puuid'), str) and item['puuid'].strip():
                        pid = _positive_int(item.get('participantId')) or (idx + 1)
                        tl_puuid_to_pid.setdefault(item['puuid'].strip().casefold(), pid)
                    elif isinstance(item, str) and item.strip():
                        tl_puuid_to_pid.setdefault(item.strip().casefold(), idx + 1)
        meta = timeline.get('metadata') if isinstance(timeline.get('metadata'), dict) else {}
        mp = meta.get('participants')
        if isinstance(mp, list):
            for idx, item in enumerate(mp):
                if isinstance(item, dict) and isinstance(item.get('puuid'), str) and item['puuid'].strip():
                    pid = _positive_int(item.get('participantId')) or (idx + 1)
                    tl_puuid_to_pid.setdefault(item['puuid'].strip().casefold(), pid)
                elif isinstance(item, str) and item.strip():
                    tl_puuid_to_pid.setdefault(item.strip().casefold(), idx + 1)

    pid_map: dict[int, int] = {}
    meta_game_puuids = game.get('_metaParticipants')
    for idx, p in enumerate(participants):
        p_puuid = p.get('puuid')
        if (not isinstance(p_puuid, str) or not p_puuid.strip()) and isinstance(meta_game_puuids, list) and idx < len(meta_game_puuids):
            if isinstance(meta_game_puuids[idx], str):
                p_puuid = meta_game_puuids[idx]
        if isinstance(p_puuid, str) and p_puuid.strip().casefold() in tl_puuid_to_pid:
            pid_map[idx] = tl_puuid_to_pid[p_puuid.strip().casefold()]
            continue
        pid = _positive_int(p.get('participantId'))
        pid_map[idx] = pid if pid is not None else (idx + 1)
    return pid_map


def solve_team_roles(
    team_entries: list[tuple[int, dict[str, Any]]],
    *,
    cs14_by_pid: dict[int, tuple[float, float]] | None = None,
    coord_fracs: dict[int, dict[str, float]] | None = None,
    bought_support_pids: set[int] | None = None,
    afk_pids: set[int] | None = None,
    game_duration: int = 1800,
) -> dict[int, str] | None:
    """Assign canonical roles (`top/jungle/middle/bottom/utility`) strictly 1-to-1 for a team.

    Priority:
      1. Authoritative Match-V5 `teamPosition` / `individualPosition` (validated 5 distinct + sane).
      2. Team-level 5-player global optimal multi-signal solver (Smite -> Support item + CS@14 ->
         2-12m map coordinates `(x, y)` -> weak explicit `timeline.lane`/`role` tie-breaker).
      3. Returns `None` on abnormal/low-confidence games (double Smite, fountain AFK, incomplete
         multi-player team without authoritative roles, or pure `NONE/DUO_SUPPORT` ambiguity).
    """
    if not team_entries:
        return None
    cs14_map = cs14_by_pid or {}
    coord_map = coord_fracs or {}
    supp_buys = bought_support_pids or set()
    afk_set = afk_pids or set()

    n = len(team_entries)
    pids = [pid for pid, _ in team_entries]
    parts = [p for _, p in team_entries]

    # Single-player synthetic test fixtures (1v1 unit tests)
    if n == 1:
        pid, part = pids[0], parts[0]
        lane = normalize_participant_lane(part)
        if lane is not None:
            return {pid: lane}
        if _participant_smite(part):
            return {pid: 'jungle'}
        return None

    smite_flags = [_participant_smite(p) for p in parts]
    smite_count = sum(1 for f in smite_flags if f)
    cs_est = [_estimate_14m_cs(parts[i], pids[i], cs14_map, game_duration) for i in range(n)]
    supp_flags = [
        (pids[i] in supp_buys) or _participant_support_item_static(parts[i])
        for i in range(n)
    ]
    supp_count = sum(1 for f in supp_flags if f)
    any_supp_item = supp_count > 0
    coords_list = [coord_map.get(pids[i]) for i in range(n)]
    weak_lr = [_weak_timeline_lane_role(p) for p in parts]

    # Reject double-Smite abnormal teams (two active junglers break 1-to-1 lane pairing).
    if smite_count >= 2:
        return None
    if any(pid in afk_set for pid in pids):
        return None

    # Priority 1: Authoritative Match-V5 teamPosition / individualPosition
    # Cross-verified against Smite, support item ownership, and 2-12m coordinates.
    auth_lanes = [_authoritative_participant_lane(p) for p in parts]
    if all(ln in CANONICAL_LANES for ln in auth_lanes) and len(set(auth_lanes)) == n:
        contradiction = False
        if n == 5:
            # 1) Jungler contradiction: unique Smite holder has real jungle CS but wasn't labeled jungle
            if smite_count == 1:
                smite_idx = smite_flags.index(True)
                jg_idx = auth_lanes.index('jungle')
                if smite_idx != jg_idx:
                    smite_jg_cs = cs_est[smite_idx][1] or 0.0
                    assigned_jg_cs = cs_est[jg_idx][1] or 0.0
                    if smite_jg_cs >= 10.0 or (smite_jg_cs > assigned_jg_cs + 8.0):
                        contradiction = True
            # 2) Support item contradiction: unique support-item holder wasn't labeled utility
            if not contradiction and supp_count == 1:
                supp_idx = supp_flags.index(True)
                util_idx = auth_lanes.index('utility')
                if supp_idx != util_idx and not supp_flags[util_idx]:
                    contradiction = True
            # 3) Coordinate contradiction: lane label strongly disagrees with 2-12m map heat
            if not contradiction:
                for i in range(5):
                    cf = coords_list[i]
                    if cf is None:
                        continue
                    ln = auth_lanes[i]
                    if ln == 'utility' and not supp_flags[i]:
                        if (cf['top'] >= 0.45 or cf['middle'] >= 0.45) and cf['bottom'] < 0.20:
                            contradiction = True
                            break
                    elif ln == 'top' and cf['bottom'] >= 0.50 and cf['top'] < 0.15:
                        contradiction = True
                        break
                    elif ln == 'bottom' and cf['top'] >= 0.50 and cf['bottom'] < 0.15:
                        contradiction = True
                        break
        if not contradiction:
            return {pids[i]: str(auth_lanes[i]) for i in range(n)}

    # Incomplete team (e.g. 4v5 missing participant data without authoritative roles) -> low confidence.
    if n != 5:
        return None

    has_any_strong_or_coord = (
        smite_count == 1
        or any_supp_item
        or any(c is not None for c in coords_list)
        or any((lc is not None and lc > 0) or (jc is not None and jc > 0) for lc, jc in cs_est)
    )

    scores: list[dict[str, float]] = [{role: 0.0 for role in CANONICAL_LANES} for _ in range(5)]

    # Identify non-jungler candidates for relative CS comparison
    likely_jg_indices = {
        i for i in range(5)
        if smite_flags[i] or ((cs_est[i][1] or 0.0) >= 25.0 and (cs_est[i][1] or 0.0) > (cs_est[i][0] or 0.0))
    }

    for i in range(5):
        lane_cs, jg_cs = cs_est[i]
        cf = coords_list[i]
        raw_lane, raw_role = weak_lr[i]

        # Signal 1: Smite strong lock for JUNGLE
        if smite_count == 1:
            if smite_flags[i]:
                scores[i]['jungle'] += 65.0
                for other in ('top', 'middle', 'bottom', 'utility'):
                    scores[i][other] -= 35.0
            else:
                scores[i]['jungle'] -= 35.0

        # Signal 1b: Jungle CS confirmation
        if jg_cs is not None:
            if jg_cs >= 25.0 and (lane_cs is None or jg_cs >= lane_cs * 0.6):
                scores[i]['jungle'] += 35.0
                for other in ('top', 'middle', 'bottom', 'utility'):
                    scores[i][other] -= 15.0
            elif jg_cs >= 12.0 and lane_cs is not None and jg_cs > lane_cs:
                scores[i]['jungle'] += 24.0
                for other in ('top', 'middle', 'bottom', 'utility'):
                    scores[i][other] -= 10.0
            elif jg_cs <= 4.0 and (lane_cs or 0.0) >= 35.0:
                scores[i]['jungle'] -= 15.0

        # Signal 2: Support item strong lock for UTILITY
        if supp_flags[i]:
            scores[i]['utility'] += 55.0
            scores[i]['bottom'] -= 28.0
            scores[i]['top'] -= 22.0
            scores[i]['middle'] -= 22.0
            scores[i]['jungle'] -= 25.0
        elif any_supp_item:
            scores[i]['utility'] -= 22.0

        # Signal 3: 2-12m Summoner's Rift map coordinate heat
        if cf is not None:
            ft, fm, fb, fj = cf['top'], cf['middle'], cf['bottom'], cf['jungle']
            scores[i]['top'] += 42.0 * ft - 10.0 * (fb + fm)
            scores[i]['middle'] += 42.0 * fm - 10.0 * (ft + fb)
            scores[i]['bottom'] += 40.0 * fb - 12.0 * (ft + fm)
            scores[i]['utility'] += 36.0 * fb + 8.0 * fj - 14.0 * ft - 10.0 * fm
            scores[i]['jungle'] += 38.0 * fj - 12.0 * (ft + fm + fb)

        # Signal 2b: Absolute 14m lane CS (never override explicit TOP/MID/JUNGLE into utility without support item/coords)
        explicit_non_bot_no_coord = (
            cf is None and not supp_flags[i] and raw_lane in ('TOP', 'MIDDLE', 'MID', 'JUNGLE')
        )
        if lane_cs is not None:
            if lane_cs >= 55.0:
                scores[i]['utility'] -= 24.0
                scores[i]['bottom'] += 6.0
                scores[i]['top'] += 4.0
                scores[i]['middle'] += 4.0
            elif lane_cs <= 32.0 and i not in likely_jg_indices and not explicit_non_bot_no_coord:
                scores[i]['utility'] += 18.0
                scores[i]['bottom'] -= 10.0

        # Signal 4: Weak Match-V4 timeline.lane/role (NEVER trust lane=NONE + role=DUO_SUPPORT!)
        if raw_lane in ('TOP', 'JUNGLE', 'MID', 'MIDDLE', 'BOT', 'BOTTOM'):
            has_c = cf is not None
            if raw_lane == 'TOP':
                scores[i]['top'] += 6.0 if has_c else 14.0
            elif raw_lane == 'JUNGLE':
                scores[i]['jungle'] += 6.0 if (has_c or smite_count == 1) else 14.0
            elif raw_lane in ('MID', 'MIDDLE'):
                scores[i]['middle'] += 6.0 if has_c else 14.0
            elif raw_lane in ('BOT', 'BOTTOM'):
                if raw_role in ('CARRY', 'DUO_CARRY'):
                    scores[i]['bottom'] += 6.0 if has_c else 14.0
                elif raw_role in ('SUPPORT', 'DUO_SUPPORT', 'UTILITY'):
                    scores[i]['utility'] += 6.0 if has_c else 12.0
                else:
                    scores[i]['bottom'] += 4.0 if has_c else 8.0
                    scores[i]['utility'] += 3.0 if has_c else 6.0

    # Relative CS split for bot-lane duo (separates ADC from Support cleanly even without support item)
    bot_pair = [i for i in range(5) if coords_list[i] is not None and coords_list[i]['bottom'] >= 0.35 and i not in likely_jg_indices]
    if len(bot_pair) == 2:
        a, b = bot_pair[0], bot_pair[1]
        cs_a, cs_b = cs_est[a][0], cs_est[b][0]
        if cs_a is not None and cs_b is not None:
            hi, lo = (a, b) if cs_a >= cs_b else (b, a)
            cs_hi, cs_lo = max(cs_a, cs_b), min(cs_a, cs_b)
            if (cs_hi - cs_lo >= 15.0) or (cs_hi > 0 and cs_lo <= 0.65 * cs_hi):
                scores[lo]['utility'] += 22.0
                scores[lo]['bottom'] -= 16.0
                scores[hi]['bottom'] += 22.0
                scores[hi]['utility'] -= 18.0
    else:
        non_jg_cs = [
            (i, cs_est[i][0]) for i in range(5)
            if i not in likely_jg_indices
            and cs_est[i][0] is not None
            and not (coords_list[i] is None and not supp_flags[i] and weak_lr[i][0] in ('TOP', 'MIDDLE', 'MID', 'JUNGLE'))
        ]
        if len(non_jg_cs) >= 3:
            non_jg_cs.sort(key=lambda pair: pair[1])
            lo_idx, lo_val = non_jg_cs[0]
            second_lo_val = non_jg_cs[1][1]
            med_val = non_jg_cs[len(non_jg_cs) // 2][1]
            # Tied lowest CS (e.g. 20 vs 20) MUST NOT award +18 to whichever player came first in input order!
            is_strictly_unique_lowest = (second_lo_val - lo_val) > 1e-6
            if is_strictly_unique_lowest and lo_val <= 35.0 and (med_val - lo_val) >= 20.0:
                scores[lo_idx]['utility'] += 18.0
                scores[lo_idx]['bottom'] -= 10.0

    # Exact global optimal 1-to-1 assignment over all 5! = 120 role permutations.
    # Require a strict margin between best and second-best permutations so symmetric / near-tied
    # games never break ties by input order.
    best_score = float('-inf')
    second_best_score = float('-inf')
    best_perm: tuple[str, ...] | None = None
    for perm in itertools.permutations(CANONICAL_LANES):
        tot = sum(scores[i][perm[i]] for i in range(5))
        if tot > best_score:
            second_best_score = best_score
            best_score = tot
            best_perm = perm
        elif tot > second_best_score:
            second_best_score = tot

    if best_perm is None or best_score <= 0.0 or (best_score - second_best_score) < MIN_ROLE_SOLVER_MARGIN:
        return None

    # Confidence & anti-hallucination verification
    if not has_any_strong_or_coord:
        positive_roles = sum(1 for i in range(5) if scores[i][best_perm[i]] > 0.0)
        if positive_roles < 4:
            return None

    for i in range(5):
        assigned = best_perm[i]
        if assigned == 'jungle' and smite_count == 1 and not smite_flags[i]:
            return None
        if assigned == 'utility' and not supp_flags[i]:
            cf = coords_list[i]
            raw_lane = weak_lr[i][0]
            if cf is not None and cf['bottom'] < 0.20:
                return None
            if cf is None and raw_lane in ('TOP', 'MIDDLE', 'MID', 'JUNGLE'):
                return None

    return {pids[i]: best_perm[i] for i in range(5)}


def solve_match_roles(
    game: dict[str, Any],
    timeline: dict[str, Any] | None = None,
) -> tuple[dict[int, str], dict[int, int]] | None:
    """Solve canonical roles for both teams in a match.

    Returns `(role_by_pid, pid_by_index)` or `None` if roles cannot be reliably determined.
    """
    participants = [p for p in (game.get('participants') or ()) if isinstance(p, dict)]
    if len(participants) < 2:
        return None
    pid_by_index = _resolve_participant_ids(game, participants, timeline)
    team_by_pid: dict[int, int] = {}
    teams: dict[int, list[tuple[int, dict[str, Any]]]] = {}
    for idx, p in enumerate(participants):
        pid = pid_by_index[idx]
        tid = _positive_int(p.get('teamId'))
        if tid not in (100, 200):
            tid = 100 if pid <= 5 else 200
        team_by_pid[pid] = tid
        teams.setdefault(tid, []).append((pid, p))

    if len(teams) != 2:
        return None

    duration = _positive_int(game.get('gameDuration')) or 1800
    cs14_by_pid, coord_fracs, bought_support_pids, afk_pids = _extract_timeline_role_signals(
        timeline, team_by_pid=team_by_pid,
    )

    role_by_pid: dict[int, str] = {}
    for tid, entries in teams.items():
        solved = solve_team_roles(
            entries,
            cs14_by_pid=cs14_by_pid,
            coord_fracs=coord_fracs,
            bought_support_pids=bought_support_pids,
            afk_pids=afk_pids,
            game_duration=duration,
        )
        if not solved:
            return None
        role_by_pid.update(solved)
    return role_by_pid, pid_by_index


def _find_my_participant(game: dict[str, Any], puuid: str) -> dict[str, Any] | None:
    participants = game.get('participants')
    if not isinstance(participants, list) or not participants:
        return None
    target_norm = puuid.strip().casefold()
    for p in participants:
        if isinstance(p, dict) and isinstance(p.get('puuid'), str) and p['puuid'].strip().casefold() == target_norm:
            return p
    meta_puuids = game.get('_metaParticipants')
    if isinstance(meta_puuids, list) and len(meta_puuids) == len(participants):
        for idx, mp in enumerate(meta_puuids):
            if isinstance(mp, str) and mp.strip().casefold() == target_norm and isinstance(participants[idx], dict):
                return participants[idx]
    identities = game.get('participantIdentities')
    target_pid = None
    if isinstance(identities, list):
        for ident in identities:
            if not isinstance(ident, dict):
                continue
            player = ident.get('player') if isinstance(ident.get('player'), dict) else {}
            p_val = player.get('puuid')
            if isinstance(p_val, str) and p_val.strip().casefold() == target_norm:
                target_pid = ident.get('participantId')
                break
    if target_pid is not None:
        for p in participants:
            if isinstance(p, dict) and p.get('participantId') == target_pid:
                return p
    return None


def _pair_enemy_opponent(
    participants: list[dict[str, Any]],
    my_part: dict[str, Any],
    my_lane: str,
    *,
    role_by_pid: dict[int, str] | None = None,
    pid_by_index: dict[int, int] | None = None,
) -> dict[str, Any] | None:
    """Find the enemy participant on the opposite team sharing `my_lane`."""
    my_team = my_part.get('teamId')
    my_pid = my_part.get('participantId')
    candidates: list[dict[str, Any]] = []
    for idx, p in enumerate(participants):
        if not isinstance(p, dict):
            continue
        if p is my_part or (my_pid is not None and p.get('participantId') == my_pid):
            continue
        if my_team is not None and p.get('teamId') == my_team:
            continue
        if role_by_pid is not None and pid_by_index is not None:
            p_lane = role_by_pid.get(pid_by_index.get(idx, -1))
        else:
            p_lane = normalize_participant_lane(p)
        if p_lane == my_lane:
            candidates.append(p)
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1 and role_by_pid is None:
        exact = [
            c for c in candidates
            if normalize_lane(c.get('teamPosition')) == my_lane
            or normalize_lane(c.get('individualPosition')) == my_lane
        ]
        if len(exact) == 1:
            return exact[0]
    return None


def compute_lane_score_14(
    gold_diff_14: float,
    cs_diff_14: float,
    xp_diff_14: float = 0.0,
    *,
    deaths_14: int = 0,
    enemy_deaths_14: int = 0,
    has_14m_events: bool = False,
) -> float:
    """Pure first-14-minute laning dominance score.

    CRITICAL INVARIANT: Full-game win/loss is intentionally NOT an input!
    Winning lane (+1200g, +22 CS at 14m) yields a strongly positive score even if
    the overall match was lost due to other lanes collapsing.
    """
    score = (
        (float(gold_diff_14) / 100.0) * 1.8
        + (float(cs_diff_14) / 10.0) * 2.5
        + (float(xp_diff_14) / 500.0) * 2.0
    )
    if has_14m_events:
        score += (int(enemy_deaths_14) - int(deaths_14)) * 3.5
    return round(score, 2)


def _extract_l1_timeline_frames(
    timeline: dict[str, Any] | None,
    my_pid: int | None,
    enemy_pid: int | None,
) -> dict[str, Any] | None:
    """L1: Extract exact 14:00 (turret plate drop) frame diffs & <= 840000ms kill events.

    Uses timestamp-targeted frame selection near 840,000 ms (with +/-90s tolerance and
    both-PID validation) so truncated/short timelines are never mislabeled `timeline_frames_14`.
    """
    if not isinstance(timeline, dict) or my_pid is None or enemy_pid is None:
        return None
    frames = _timeline_frames(timeline)
    if len(frames) < 2:
        return None

    target_frame = _select_14m_timeline_frame(
        frames,
        target_ms=PLATE_CUTOFF_MS,
        tolerance_ms=TIMELINE_14M_TOLERANCE_MS,
        required_pids=(my_pid, enemy_pid),
    )
    if not isinstance(target_frame, dict):
        return None
    pframes = target_frame.get('participantFrames')
    if not isinstance(pframes, dict):
        return None
    my_pf = pframes.get(str(my_pid)) or pframes.get(my_pid)
    en_pf = pframes.get(str(enemy_pid)) or pframes.get(enemy_pid)
    if not isinstance(my_pf, dict) or not isinstance(en_pf, dict):
        return None

    my_gold = _finite_float(my_pf.get('totalGold'))
    en_gold = _finite_float(en_pf.get('totalGold'))
    if my_gold is None or en_gold is None:
        return None

    my_cs = (_finite_float(my_pf.get('minionsKilled')) or 0.0) + (_finite_float(my_pf.get('jungleMinionsKilled')) or 0.0)
    en_cs = (_finite_float(en_pf.get('minionsKilled')) or 0.0) + (_finite_float(en_pf.get('jungleMinionsKilled')) or 0.0)
    my_xp = _finite_float(my_pf.get('xp')) or 0.0
    en_xp = _finite_float(en_pf.get('xp')) or 0.0

    kills_14 = 0
    deaths_14 = 0
    assists_14 = 0
    enemy_deaths_14 = 0
    for frame in frames:
        if not isinstance(frame, dict):
            continue
        for ev in frame.get('events') or ():
            if not isinstance(ev, dict):
                continue
            if ev.get('type') != 'CHAMPION_KILL':
                continue
            ts = _finite_float(ev.get('timestamp'))
            if ts is None or ts > PLATE_CUTOFF_MS:
                continue
            killer = ev.get('killerId')
            victim = ev.get('victimId')
            assists = ev.get('assistingParticipantIds') or ()
            if killer == my_pid:
                kills_14 += 1
            if victim == my_pid:
                deaths_14 += 1
            if victim == enemy_pid:
                enemy_deaths_14 += 1
            if isinstance(assists, (list, tuple)) and my_pid in assists:
                assists_14 += 1

    gold_diff = round(my_gold - en_gold, 1)
    cs_diff = round(my_cs - en_cs, 1)
    xp_diff = round(my_xp - en_xp, 1)
    return {
        'gold_diff_14': gold_diff,
        'cs_diff_14': cs_diff,
        'xp_diff_14': xp_diff,
        'kills_14': kills_14,
        'deaths_14': deaths_14,
        'assists_14': assists_14,
        'enemy_deaths_14': enemy_deaths_14,
        'lane_score_14': compute_lane_score_14(
            gold_diff, cs_diff, xp_diff,
            deaths_14=deaths_14, enemy_deaths_14=enemy_deaths_14, has_14m_events=True,
        ),
        'metric_source': METRIC_TIMELINE_FRAMES_14,
    }


def _weighted_14m_delta(deltas: Any) -> float | None:
    """Compute exact 14-minute weighted sum `10 * d('0-10') + 4 * d('10-20')`."""
    if not isinstance(deltas, dict):
        return None
    d0 = _finite_float(deltas.get('0-10'))
    d1 = _finite_float(deltas.get('10-20'))
    if d0 is None or d1 is None:
        return None
    return 10.0 * d0 + 4.0 * d1


def _extract_l2_timeline_deltas(
    my_part: dict[str, Any],
    en_part: dict[str, Any],
) -> dict[str, Any] | None:
    """L2: Synthesize exact first-14m metrics via `10 * d('0-10') + 4 * d('10-20')`."""
    my_tl = my_part.get('timeline') if isinstance(my_part.get('timeline'), dict) else {}
    en_tl = en_part.get('timeline') if isinstance(en_part.get('timeline'), dict) else {}
    if not my_tl:
        return None

    my_gold_14 = _weighted_14m_delta(my_tl.get('goldPerMinDeltas'))
    en_gold_14 = _weighted_14m_delta(en_tl.get('goldPerMinDeltas'))
    if my_gold_14 is None or en_gold_14 is None:
        return None
    gold_diff = round(my_gold_14 - en_gold_14, 1)

    cs_diff_raw = _weighted_14m_delta(my_tl.get('csDiffPerMinDeltas'))
    if cs_diff_raw is None:
        my_cs_14 = _weighted_14m_delta(my_tl.get('creepsPerMinDeltas'))
        en_cs_14 = _weighted_14m_delta(en_tl.get('creepsPerMinDeltas'))
        cs_diff_raw = (my_cs_14 - en_cs_14) if (my_cs_14 is not None and en_cs_14 is not None) else 0.0
    cs_diff = round(cs_diff_raw, 1)

    xp_diff_raw = _weighted_14m_delta(my_tl.get('xpDiffPerMinDeltas'))
    if xp_diff_raw is None:
        my_xp_14 = _weighted_14m_delta(my_tl.get('xpPerMinDeltas'))
        en_xp_14 = _weighted_14m_delta(en_tl.get('xpPerMinDeltas'))
        xp_diff_raw = (my_xp_14 - en_xp_14) if (my_xp_14 is not None and en_xp_14 is not None) else 0.0
    xp_diff = round(xp_diff_raw, 1)

    return {
        'gold_diff_14': gold_diff,
        'cs_diff_14': cs_diff,
        'xp_diff_14': xp_diff,
        'kills_14': 0,
        'deaths_14': 0,
        'assists_14': 0,
        'enemy_deaths_14': 0,
        'lane_score_14': compute_lane_score_14(gold_diff, cs_diff, xp_diff, has_14m_events=False),
        'metric_source': METRIC_TIMELINE_DELTAS_14,
    }


def _extract_l3_full_game_fallback(
    my_part: dict[str, Any],
    en_part: dict[str, Any],
    game_duration: int,
) -> dict[str, Any] | None:
    """L3: Fallback scaling full-game per-minute gold/CS differentials to 14 minutes."""
    my_stats = _participant_stats(my_part)
    en_stats = _participant_stats(en_part)
    my_gold = _finite_float(my_stats.get('goldEarned'))
    en_gold = _finite_float(en_stats.get('goldEarned'))
    if my_gold is None or en_gold is None:
        return None
    dur_min = max(1.0, float(game_duration) / 60.0)
    scale_14 = min(14.0, dur_min) / dur_min

    gold_diff = round((my_gold - en_gold) * scale_14, 1)
    my_cs = (_finite_float(my_stats.get('totalMinionsKilled')) or 0.0) + (_extract_neutral_minions(my_stats) or 0.0)
    en_cs = (_finite_float(en_stats.get('totalMinionsKilled')) or 0.0) + (_extract_neutral_minions(en_stats) or 0.0)
    cs_diff = round((my_cs - en_cs) * scale_14, 1)

    my_xp = _finite_float(my_stats.get('champExperience'))
    en_xp = _finite_float(en_stats.get('champExperience'))
    xp_diff = round((my_xp - en_xp) * scale_14, 1) if (my_xp is not None and en_xp is not None) else 0.0

    return {
        'gold_diff_14': gold_diff,
        'cs_diff_14': cs_diff,
        'xp_diff_14': xp_diff,
        'kills_14': 0,
        'deaths_14': 0,
        'assists_14': 0,
        'enemy_deaths_14': 0,
        'lane_score_14': compute_lane_score_14(gold_diff, cs_diff, xp_diff, has_14m_events=False),
        'metric_source': METRIC_FULL_GAME_FALLBACK,
    }


def extract_laning_14m_record_detailed(
    game: dict[str, Any] | None,
    puuid: str,
    timeline: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Structured extraction returning `(status, record_or_none)`:

      - `'ok'`: valid 14m lane-matchup record extracted
      - `'insufficient_evidence'`: incomplete participant list / missing identity (MUST NOT delete legacy rows)
      - `'definitively_invalid'`: full match data confirms non-ranked / remake / early surrender / unsolvable abnormal team
    """
    if not isinstance(game, dict) or not is_valid_puuid(puuid):
        return 'insufficient_evidence', None
    game_id = _positive_int(game.get('gameId'))
    queue_id = _positive_int(game.get('queueId'))
    if not game_id:
        return 'insufficient_evidence', None
    if queue_id is not None and queue_id not in RANKED_QUEUES:
        return 'definitively_invalid', None
    if queue_id is None:
        return 'insufficient_evidence', None
    duration = _positive_int(game.get('gameDuration'))
    if duration is None:
        return 'insufficient_evidence', None
    if duration < REMAKE_MIN_DURATION_SEC:
        return 'definitively_invalid', None

    participants = [p for p in (game.get('participants') or ()) if isinstance(p, dict)]
    if len(participants) < 2:
        return 'insufficient_evidence', None

    my_part = _find_my_participant(game, puuid)
    if not isinstance(my_part, dict):
        return 'insufficient_evidence', None
    my_stats = _participant_stats(my_part)
    if my_stats.get('gameEndedInEarlySurrender') is True or my_part.get('gameEndedInEarlySurrender') is True:
        return 'definitively_invalid', None
    win = my_stats.get('win')
    if not isinstance(win, bool):
        return 'insufficient_evidence', None

    my_champ_id = _positive_int(my_part.get('championId'))
    if not my_champ_id:
        return 'insufficient_evidence', None

    solved = solve_match_roles(game, timeline=timeline)
    if solved is None:
        return 'definitively_invalid', None
    role_by_pid, pid_by_index = solved

    my_idx = next((idx for idx, p in enumerate(participants) if p is my_part), None)
    if my_idx is None:
        return 'insufficient_evidence', None
    my_pid = pid_by_index.get(my_idx)
    my_lane = role_by_pid.get(my_pid) if my_pid is not None else None
    if my_lane not in CANONICAL_LANES:
        return 'definitively_invalid', None

    enemy_part = _pair_enemy_opponent(
        participants, my_part, my_lane,
        role_by_pid=role_by_pid, pid_by_index=pid_by_index,
    )
    if not isinstance(enemy_part, dict):
        return 'definitively_invalid', None
    enemy_champ_id = _positive_int(enemy_part.get('championId'))
    if not enemy_champ_id:
        return 'definitively_invalid', None

    en_idx = next((idx for idx, p in enumerate(participants) if p is enemy_part), None)
    en_pid = pid_by_index.get(en_idx) if en_idx is not None else _positive_int(enemy_part.get('participantId'))

    metrics = (
        _extract_l1_timeline_frames(timeline, my_pid, en_pid)
        or _extract_l2_timeline_deltas(my_part, enemy_part)
        or _extract_l3_full_game_fallback(my_part, enemy_part, duration)
    )
    if metrics is None:
        return 'insufficient_evidence', None

    raw_creation = game.get('gameCreation')
    game_creation = int(raw_creation) if isinstance(raw_creation, (int, float)) and raw_creation > 0 else 0

    return 'ok', {
        'game_id': game_id,
        'puuid': puuid.strip(),
        'queue_id': queue_id,
        'game_creation': game_creation,
        'game_duration': duration,
        'patch': _extract_patch(game),
        'my_champion_id': my_champ_id,
        'my_lane': my_lane,
        'enemy_champion_id': enemy_champ_id,
        'win': 1 if win else 0,
        'gold_diff_14': float(metrics['gold_diff_14']),
        'cs_diff_14': float(metrics['cs_diff_14']),
        'xp_diff_14': float(metrics['xp_diff_14']),
        'kills_14': int(metrics['kills_14']),
        'deaths_14': int(metrics['deaths_14']),
        'assists_14': int(metrics['assists_14']),
        'enemy_deaths_14': int(metrics['enemy_deaths_14']),
        'lane_score_14': float(metrics['lane_score_14']),
        'metric_source': str(metrics['metric_source']),
        'role_algo_version': ROLE_ALGO_VERSION,
    }


def extract_laning_14m_record(
    game: dict[str, Any] | None,
    puuid: str,
    timeline: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Extract one normalized first-14-minute ranked lane-matchup record from LCU/SGP game + timeline."""
    status, rec = extract_laning_14m_record_detailed(game, puuid, timeline=timeline)
    return rec if status == 'ok' else None


def _row_weight(
    recency_rank: int,
    metric_source: str,
    row_patch: str,
    *,
    current_patch: str | None = None,
    decay_rate: float = DEFAULT_DECAY_RATE,
) -> float:
    """Gentle exponential recency decay x metric-source confidence x mild cross-patch factor."""
    w_recency = math.exp(-float(decay_rate) * max(0, int(recency_rank)))
    w_source = METRIC_CONFIDENCE_WEIGHTS.get(metric_source, 0.5)
    w_patch = 1.0
    if current_patch and row_patch and row_patch != current_patch:
        w_patch = CROSS_PATCH_WEIGHT
    return w_recency * w_source * w_patch


def _aggregate_matchup_rows(
    weighted_rows: list[tuple[dict[str, Any], float]],
) -> dict[str, Any]:
    games = len(weighted_rows)
    wins = sum(1 for row, _ in weighted_rows if int(row.get('win') or 0) == 1)
    losses = games - wins
    w_sum = sum(w for _, w in weighted_rows) or 1.0
    w_gold = sum(float(row['gold_diff_14']) * w for row, w in weighted_rows) / w_sum
    w_cs = sum(float(row['cs_diff_14']) * w for row, w in weighted_rows) / w_sum
    w_xp = sum(float(row['xp_diff_14']) * w for row, w in weighted_rows) / w_sum
    w_score = sum(float(row['lane_score_14']) * w for row, w in weighted_rows) / w_sum
    return {
        'games': games,
        'wins': wins,
        'losses': losses,
        'winRate': round(wins / games, 4) if games > 0 else 0.0,
        'avgGoldDiff14': int(round(w_gold)),
        'avgCsDiff14': round(w_cs, 1),
        'avgXpDiff14': int(round(w_xp)),
        'laneScore14': round(w_score, 2),
        'goldLabel': f'{int(round(w_gold)):+d}g',
    }


class RankedLedgerStore:
    """Thread-safe local SQLite store for personal first-14m ranked laning records."""

    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path) if db_path is not None else default_ledger_db_path()
        self._lock = threading.RLock()
        self._initialized = False
        self._migrated = False

    @staticmethod
    def _begin_immediate_with_retry(conn: sqlite3.Connection, *, max_attempts: int = 8) -> None:
        for attempt in range(max(1, int(max_attempts))):
            try:
                conn.execute('BEGIN IMMEDIATE')
                return
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if ('locked' in msg or 'busy' in msg) and attempt < max_attempts - 1:
                    time.sleep(min(0.25, 0.04 * (attempt + 1)))
                    continue
                raise

    @classmethod
    def _migrate_schema_in_tx(cls, conn: sqlite3.Connection) -> None:
        """Atomically inspect and migrate legacy schema INSIDE a single `BEGIN IMMEDIATE` write lock.

        Prevents cross-process races between `overlay.py` and `desktop_backend.py` from inspecting
        stale column lists before acquiring the SQLite write lock (eliminating double table rebuilds,
        version-constant clobbering, and duplicate `ADD COLUMN` failures).
        """
        cls._begin_immediate_with_retry(conn)
        try:
            conn.execute(_SCHEMA_TABLE_SQL)
            conn.execute(_SCHEMA_META_SQL)
            for stmt in _SCHEMA_INDEX_STMTS:
                conn.execute(stmt)

            cols = conn.execute('PRAGMA table_info(ranked_matchups)').fetchall()
            if cols:
                col_names = {row[1] for row in cols}
                pk_cols = [row[1] for row in sorted((r for r in cols if r[5] > 0), key=lambda r: r[5])]
                if pk_cols == ['game_id']:
                    algo_select = 'role_algo_version' if 'role_algo_version' in col_names else '1'
                    conn.execute('DROP TABLE IF EXISTS ranked_matchups_v2')
                    conn.execute(
                        _SCHEMA_TABLE_SQL.replace(
                            'CREATE TABLE IF NOT EXISTS ranked_matchups',
                            'CREATE TABLE ranked_matchups_v2',
                            1,
                        )
                    )
                    conn.execute(
                        f"""
                        INSERT OR IGNORE INTO ranked_matchups_v2 (
                            game_id, puuid, queue_id, game_creation, game_duration, patch,
                            my_champion_id, my_lane, enemy_champion_id, win,
                            gold_diff_14, cs_diff_14, xp_diff_14,
                            kills_14, deaths_14, assists_14, enemy_deaths_14,
                            lane_score_14, metric_source, role_algo_version, created_at
                        )
                        SELECT
                            game_id, puuid, queue_id, game_creation, game_duration, patch,
                            my_champion_id, my_lane, enemy_champion_id, win,
                            gold_diff_14, cs_diff_14, xp_diff_14,
                            kills_14, deaths_14, assists_14, enemy_deaths_14,
                            lane_score_14, metric_source, {algo_select}, created_at
                        FROM ranked_matchups
                        """
                    )
                    conn.execute('DROP TABLE ranked_matchups')
                    conn.execute('ALTER TABLE ranked_matchups_v2 RENAME TO ranked_matchups')
                    for stmt in _SCHEMA_INDEX_STMTS:
                        conn.execute(stmt)
                elif 'role_algo_version' not in col_names:
                    conn.execute('ALTER TABLE ranked_matchups ADD COLUMN role_algo_version INTEGER NOT NULL DEFAULT 1')
            conn.commit()
        except Exception:
            with contextlib.suppress(sqlite3.Error):
                conn.rollback()
            raise

    def _connect(self, *, allow_migrate: bool = False) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA busy_timeout=5000')
        try:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA synchronous=NORMAL')
        except sqlite3.OperationalError:
            pass
        if allow_migrate and not self._migrated:
            self._migrate_schema_in_tx(conn)
            self._initialized = True
            self._migrated = True
        elif not self._initialized:
            self._begin_immediate_with_retry(conn)
            try:
                conn.execute(_SCHEMA_TABLE_SQL)
                conn.execute(_SCHEMA_META_SQL)
                for stmt in _SCHEMA_INDEX_STMTS:
                    conn.execute(stmt)
                conn.commit()
            except Exception:
                with contextlib.suppress(sqlite3.Error):
                    conn.rollback()
                raise
            self._initialized = True
        return conn

    def get_meta(self, key: str, default: str = '') -> str:
        if not self.db_path.is_file():
            return default
        with self._lock:
            try:
                with contextlib.closing(self._connect(allow_migrate=False)) as conn:
                    row = conn.execute('SELECT value FROM ledger_meta WHERE key = ?', (str(key),)).fetchone()
                    return str(row[0]) if row is not None else default
            except sqlite3.Error:
                return default

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            with contextlib.closing(self._connect(allow_migrate=False)) as conn:
                self._begin_immediate_with_retry(conn)
                try:
                    conn.execute(
                        'INSERT OR REPLACE INTO ledger_meta (key, value) VALUES (?, ?)',
                        (str(key), str(value)),
                    )
                    conn.commit()
                except Exception:
                    with contextlib.suppress(sqlite3.Error):
                        conn.rollback()
                    raise

    def get_cleared_at_ms(self) -> int:
        raw = self.get_meta('cleared_at_ms', '0')
        try:
            val = int(raw)
            return val if val > 0 else 0
        except (TypeError, ValueError):
            return 0

    def ensure_schema(self) -> None:
        with self._lock:
            with contextlib.closing(self._connect(allow_migrate=True)) as conn:
                conn.commit()

    def existing_game_ids(self, puuid: str | None = None) -> set[int]:
        if not self.db_path.is_file():
            return set()
        with self._lock:
            with contextlib.closing(self._connect(allow_migrate=False)) as conn:
                if puuid:
                    cur = conn.execute('SELECT game_id FROM ranked_matchups WHERE puuid = ?', (puuid,))
                else:
                    cur = conn.execute('SELECT game_id FROM ranked_matchups')
                return {int(row[0]) for row in cur.fetchall()}

    def existing_game_states(self, puuid: str | None = None) -> dict[int, tuple[int, str]]:
        """Return `{game_id: (role_algo_version, metric_source)}` for monotonic quality upgrades."""
        if not self.db_path.is_file():
            return {}
        with self._lock:
            with contextlib.closing(self._connect(allow_migrate=False)) as conn:
                cols = {r[1] for r in conn.execute('PRAGMA table_info(ranked_matchups)').fetchall()}
                has_ver = 'role_algo_version' in cols
                sel = 'game_id, role_algo_version, metric_source' if has_ver else 'game_id, 1, metric_source'
                if puuid:
                    cur = conn.execute(f'SELECT {sel} FROM ranked_matchups WHERE puuid = ?', (puuid,))
                else:
                    cur = conn.execute(f'SELECT {sel} FROM ranked_matchups')
                return {int(row[0]): (int(row[1] or 1), str(row[2] or '')) for row in cur.fetchall()}

    def existing_game_algo_versions(self, puuid: str | None = None) -> dict[int, int]:
        """Return `{game_id: role_algo_version}` for existing rows (unmigrated DB rows default to 1)."""
        return {gid: ver for gid, (ver, _) in self.existing_game_states(puuid).items()}

    def upsert_record(self, record: dict[str, Any], *, phase: str | None = None, enforce_phase: bool = False) -> bool:
        """Insert a single record with `(game_id, puuid)` composite PRIMARY KEY deduplication
        and automatic overwrite when `role_algo_version` increases.

        Returns True if newly inserted or upgraded, False if duplicate or phase-rejected.
        """
        if enforce_phase and not is_write_phase_allowed(phase):
            return False
        return self.upsert_records([record], phase=phase, enforce_phase=enforce_phase) > 0

    def upsert_records(
        self,
        records: list[dict[str, Any]],
        *,
        phase: str | None = None,
        enforce_phase: bool = False,
    ) -> int:
        """Batch-insert records on `(game_id, puuid)`, upgrading rows with older `role_algo_version`."""
        if enforce_phase and not is_write_phase_allowed(phase):
            return 0
        if not records:
            return 0
        now_ms = int(time.time() * 1000)
        inserted = 0
        with self._lock:
            with contextlib.closing(self._connect(allow_migrate=True)) as conn:
                self._begin_immediate_with_retry(conn)
                try:
                    row = conn.execute("SELECT value FROM ledger_meta WHERE key = 'cleared_at_ms'").fetchone()
                    cleared_at_ms = int(row[0]) if (row is not None and str(row[0]).isdigit()) else 0
                    for rec in records:
                        rec_qid = _positive_int(rec.get('queue_id'))
                        if rec_qid not in RANKED_QUEUES:
                            continue
                        gc = int(rec.get('game_creation') or 0)
                        if cleared_at_ms > 0 and gc <= cleared_at_ms:
                            continue
                        algo_ver = int(rec.get('role_algo_version') or ROLE_ALGO_VERSION)
                        cur = conn.execute(
                            """
                            INSERT INTO ranked_matchups (
                                game_id, puuid, queue_id, game_creation, game_duration, patch,
                                my_champion_id, my_lane, enemy_champion_id, win,
                                gold_diff_14, cs_diff_14, xp_diff_14,
                                kills_14, deaths_14, assists_14, enemy_deaths_14,
                                lane_score_14, metric_source, role_algo_version, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(game_id, puuid) DO UPDATE SET
                                queue_id = excluded.queue_id,
                                game_creation = excluded.game_creation,
                                game_duration = excluded.game_duration,
                                patch = excluded.patch,
                                my_champion_id = excluded.my_champion_id,
                                my_lane = excluded.my_lane,
                                enemy_champion_id = excluded.enemy_champion_id,
                                win = excluded.win,
                                gold_diff_14 = excluded.gold_diff_14,
                                cs_diff_14 = excluded.cs_diff_14,
                                xp_diff_14 = excluded.xp_diff_14,
                                kills_14 = excluded.kills_14,
                                deaths_14 = excluded.deaths_14,
                                assists_14 = excluded.assists_14,
                                enemy_deaths_14 = excluded.enemy_deaths_14,
                                lane_score_14 = excluded.lane_score_14,
                                metric_source = excluded.metric_source,
                                role_algo_version = excluded.role_algo_version,
                                created_at = excluded.created_at
                            WHERE excluded.role_algo_version > ranked_matchups.role_algo_version
                               OR (
                                   excluded.role_algo_version = ranked_matchups.role_algo_version
                                   AND (CASE excluded.metric_source
                                            WHEN 'timeline_frames_14' THEN 3
                                            WHEN 'timeline_deltas_14' THEN 2
                                            ELSE 1 END)
                                     > (CASE ranked_matchups.metric_source
                                            WHEN 'timeline_frames_14' THEN 3
                                            WHEN 'timeline_deltas_14' THEN 2
                                            ELSE 1 END)
                               )
                            """,
                            (
                                int(rec['game_id']),
                                str(rec['puuid']),
                                int(rec['queue_id']),
                                gc,
                                int(rec.get('game_duration') or 0),
                                str(rec.get('patch') or ''),
                                int(rec['my_champion_id']),
                                str(rec['my_lane']),
                                int(rec['enemy_champion_id']),
                                1 if int(rec.get('win') or 0) else 0,
                                float(rec['gold_diff_14']),
                                float(rec['cs_diff_14']),
                                float(rec.get('xp_diff_14') or 0.0),
                                int(rec.get('kills_14') or 0),
                                int(rec.get('deaths_14') or 0),
                                int(rec.get('assists_14') or 0),
                                int(rec.get('enemy_deaths_14') or 0),
                                float(rec['lane_score_14']),
                                str(rec.get('metric_source') or METRIC_FULL_GAME_FALLBACK),
                                algo_ver,
                                now_ms,
                            ),
                        )
                        if cur.rowcount and cur.rowcount > 0:
                            inserted += 1
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
        return inserted

    def delete_stale_records(
        self,
        game_ids: list[int] | set[int] | tuple[int, ...],
        puuid: str,
        *,
        max_algo_version: int = ROLE_ALGO_VERSION,
        phase: str | None = None,
        enforce_phase: bool = False,
    ) -> int:
        """Delete re-evaluated legacy rows (`role_algo_version < max_algo_version`) rejected by the new solver."""
        if enforce_phase and not is_write_phase_allowed(phase):
            return 0
        if not game_ids or not puuid or not self.db_path.is_file():
            return 0
        clean_ids = sorted({int(g) for g in game_ids if _positive_int(g) is not None})
        if not clean_ids:
            return 0
        deleted = 0
        with self._lock:
            with contextlib.closing(self._connect(allow_migrate=True)) as conn:
                self._begin_immediate_with_retry(conn)
                try:
                    for gid in clean_ids:
                        cur = conn.execute(
                            'DELETE FROM ranked_matchups WHERE game_id = ? AND puuid = ? AND role_algo_version < ?',
                            (gid, str(puuid).strip(), int(max_algo_version)),
                        )
                        if cur.rowcount and cur.rowcount > 0:
                            deleted += int(cur.rowcount)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
        return deleted

    def recent_records(
        self,
        puuid: str,
        *,
        window_games: int = DEFAULT_WINDOW_GAMES,
    ) -> list[dict[str, Any]]:
        """Read the latest `window_games` ranked records for `puuid` (sliding count window, no 30-day cutoff)."""
        if not puuid or not self.db_path.is_file():
            return []
        limit = max(1, int(window_games))
        with self._lock:
            with contextlib.closing(self._connect()) as conn:
                cols = {r[1] for r in conn.execute('PRAGMA table_info(ranked_matchups)').fetchall()}
                ver_col = 'role_algo_version' if 'role_algo_version' in cols else '1 AS role_algo_version'
                cur = conn.execute(
                    f"""
                    SELECT game_id, puuid, queue_id, game_creation, game_duration, patch,
                           my_champion_id, my_lane, enemy_champion_id, win,
                           gold_diff_14, cs_diff_14, xp_diff_14,
                           kills_14, deaths_14, assists_14, enemy_deaths_14,
                           lane_score_14, metric_source, {ver_col}
                    FROM ranked_matchups
                    WHERE puuid = ?
                    ORDER BY game_creation DESC, game_id DESC
                    LIMIT ?
                    """,
                    (puuid, limit),
                )
                return [dict(row) for row in cur.fetchall()]

    def total_games(self) -> int:
        """Count total recorded ranked matchup rows across all accounts (read-only; returns 0 if DB absent)."""
        if not self.db_path.is_file():
            return 0
        with self._lock:
            try:
                with contextlib.closing(self._connect()) as conn:
                    row = conn.execute('SELECT COUNT(*) FROM ranked_matchups').fetchone()
                    return int(row[0]) if row else 0
            except sqlite3.Error:
                return 0

    def clear_all(self, *, now_ms: int | None = None) -> int:
        """Safely delete all rows in `ranked_matchups`, reset backfill cursors, and record `cleared_at_ms`."""
        if not self.db_path.is_file():
            return 0
        stamp_ms = int(now_ms) if now_ms is not None else int(time.time() * 1000)
        with self._lock:
            with contextlib.closing(self._connect()) as conn:
                conn.execute('BEGIN IMMEDIATE')
                try:
                    cur = conn.execute('DELETE FROM ranked_matchups')
                    cleared = int(cur.rowcount or 0) if cur.rowcount is not None and cur.rowcount >= 0 else 0
                    conn.execute("DELETE FROM ledger_meta WHERE key LIKE 'backfill_cursor:%'")
                    conn.execute(
                        "INSERT OR REPLACE INTO ledger_meta (key, value) VALUES ('cleared_at_ms', ?)",
                        (str(stamp_ms),),
                    )
                    conn.commit()
                    try:
                        conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                    except sqlite3.Error:
                        pass
                    return cleared
                except Exception:
                    conn.rollback()
                    raise

    def query_personal_bans(
        self,
        puuid: str,
        lane: str | None,
        banned_ids: set[int] | list[int] | tuple[int, ...] | frozenset[int] = (),
        *,
        limit: int = 3,
        min_games: int = DEFAULT_MIN_GAMES,
        window_games: int = DEFAULT_WINDOW_GAMES,
        current_patch: str | None = None,
        rows: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Return Top 2~3 personal nemesis bans in `lane` from the sliding recent-games window.

        Strictly requires `games >= min_games` (default 3) AND negative 14m laning performance
        (`laneScore14 < 0` or `avgGoldDiff14 < -150`). Excludes already `banned_ids`.
        """
        norm_lane = normalize_lane(lane) if lane else None
        if not puuid or not norm_lane:
            return []
        window_rows = rows if rows is not None else self.recent_records(puuid, window_games=window_games)
        if not window_rows:
            return []

        eff_patch = current_patch
        if eff_patch is None and window_rows:
            eff_patch = str(window_rows[0].get('patch') or '') or None

        banned_set = {int(cid) for cid in (banned_ids or ()) if isinstance(cid, int) and cid > 0}
        grouped: dict[int, list[tuple[dict[str, Any], float]]] = {}
        for rank_idx, row in enumerate(window_rows):
            if int(row.get('role_algo_version') or ROLE_ALGO_VERSION) < ROLE_ALGO_VERSION:
                continue
            if row.get('my_lane') != norm_lane:
                continue
            eid = int(row['enemy_champion_id'])
            if eid in banned_set:
                continue
            w = _row_weight(rank_idx, str(row.get('metric_source') or ''), str(row.get('patch') or ''), current_patch=eff_patch)
            grouped.setdefault(eid, []).append((row, w))

        candidates: list[dict[str, Any]] = []
        min_g = max(1, int(min_games))
        for eid, items in grouped.items():
            if len(items) < min_g:
                continue
            agg = _aggregate_matchup_rows(items)
            if agg['laneScore14'] < 0.0 or agg['avgGoldDiff14'] < -150:
                candidates.append({
                    'championId': eid,
                    'lane': norm_lane,
                    **agg,
                })

        candidates.sort(key=lambda c: (c['laneScore14'], c['avgGoldDiff14'], -c['games'], c['championId']))
        return candidates[:max(1, int(limit))]

    def query_personal_matchup(
        self,
        puuid: str,
        lane: str | None,
        enemy_champ_id: int | None,
        *,
        my_champ_id: int | None = None,
        min_games: int = DEFAULT_MIN_GAMES,
        window_games: int = DEFAULT_WINDOW_GAMES,
        current_patch: str | None = None,
        rows: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        """Query personal 14m matchup history against `enemy_champ_id` in `lane`.

        Prefers exact `(my_champ_id vs enemy_champ_id)` if `>= min_games`;
        otherwise falls back to all matches in `lane` against `enemy_champ_id` if `>= min_games`.
        Returns `None` if fewer than `min_games` games exist.
        """
        norm_lane = normalize_lane(lane) if lane else None
        eid = _positive_int(enemy_champ_id)
        if not puuid or not norm_lane or eid is None:
            return None
        window_rows = rows if rows is not None else self.recent_records(puuid, window_games=window_games)
        if not window_rows:
            return None

        eff_patch = current_patch
        if eff_patch is None and window_rows:
            eff_patch = str(window_rows[0].get('patch') or '') or None

        min_g = max(1, int(min_games))
        exact_items: list[tuple[dict[str, Any], float]] = []
        lane_items: list[tuple[dict[str, Any], float]] = []
        my_cid = _positive_int(my_champ_id)

        for rank_idx, row in enumerate(window_rows):
            if int(row.get('role_algo_version') or ROLE_ALGO_VERSION) < ROLE_ALGO_VERSION:
                continue
            if row.get('my_lane') != norm_lane or int(row['enemy_champion_id']) != eid:
                continue
            w = _row_weight(rank_idx, str(row.get('metric_source') or ''), str(row.get('patch') or ''), current_patch=eff_patch)
            lane_items.append((row, w))
            if my_cid is not None and int(row['my_champion_id']) == my_cid:
                exact_items.append((row, w))

        if len(exact_items) >= min_g:
            chosen, scope = exact_items, 'champion'
        elif len(lane_items) >= min_g:
            chosen, scope = lane_items, 'lane'
        else:
            return None

        agg = _aggregate_matchup_rows(chosen)
        if agg['laneScore14'] <= -4.0 or agg['avgGoldDiff14'] <= -200:
            tone = 'disadvantage'
        elif agg['laneScore14'] >= 4.0 or agg['avgGoldDiff14'] >= 200:
            tone = 'advantage'
        else:
            tone = 'even'

        tag = f"你14m {agg['goldLabel']} · {agg['wins']}-{agg['losses']}"
        return {
            'championId': eid,
            'myChampionId': my_cid if scope == 'champion' else None,
            'lane': norm_lane,
            'scope': scope,
            'tone': tone,
            'tag': tag,
            **agg,
        }


def _has_real_attr(obj: Any, name: str) -> bool:
    """True when `name` is defined on `type(obj)` or explicitly configured on a Mock instance."""
    if callable(getattr(type(obj), name, None)):
        return True
    d = getattr(obj, '__dict__', None)
    if isinstance(d, dict):
        if name in d:
            return True
        children = d.get('_mock_children')
        if isinstance(children, dict) and name in children:
            return True
    return False


def _client_in_backoff(client: Any) -> bool:
    if not _has_real_attr(client, 'in_backoff'):
        return False
    res = client.in_backoff()
    return res if isinstance(res, bool) else False


class RankedLedgerService:
    """Background phase-gated sync & zero-disk-I/O BP query service for the local ledger.

    Enforces:
      - Zero SQLite writes and zero LCU history/timeline requests during `InProgress` / `GameStart`.
      - Progressive paginated cold-start backfill ONLY in idle lobby (`None` / `Lobby`), throttled:
        up to 80 ranked games depth, max 10 new games per idle round, 200-350ms polite spacing,
        L1 full Timeline for the most recent 30 ranked games and L2 deltas for games 31-80.
      - Single-match ingest ONLY once per `EndOfGame` / `PreEndOfGame` transition.
      - In-memory window cache with throttled stat checks for sub-millisecond read-only BP queries.
    """

    def __init__(
        self,
        *,
        store: RankedLedgerStore | None = None,
        client: Any | None = None,
        sgp_client: Any | None = None,
        backfill_interval: float = 180.0,
        backfill_max_games: int | None = None,
        backfill_target_games: int = DEFAULT_BACKFILL_TARGET_GAMES,
        backfill_batch_size: int = DEFAULT_BACKFILL_BATCH_SIZE,
        timeline_recent_limit: int = DEFAULT_TIMELINE_RECENT_LIMIT,
        polite_delay_range: tuple[float, float] = DEFAULT_POLITE_DELAY_RANGE,
        window_games: int = DEFAULT_WINDOW_GAMES,
        endgame_retry_interval: float = 6.0,
        endgame_max_attempts: int = 3,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ):
        self.store = store or RankedLedgerStore()
        self._client = client
        self._sgp_client = sgp_client
        self.backfill_interval = float(backfill_interval)
        if backfill_max_games is not None:
            self.backfill_max_games = max(1, int(backfill_max_games))
            self.backfill_target_games = self.backfill_max_games
            self.backfill_batch_size = min(max(1, int(backfill_batch_size)), self.backfill_max_games)
        else:
            self.backfill_target_games = max(1, int(backfill_target_games))
            self.backfill_batch_size = max(1, int(backfill_batch_size))
            self.backfill_max_games = self.backfill_target_games
        self.timeline_recent_limit = max(0, int(timeline_recent_limit))
        self.polite_delay_range = (max(0.0, float(polite_delay_range[0])), max(0.0, float(polite_delay_range[1])))
        self.window_games = max(10, int(window_games))
        self.endgame_retry_interval = max(0.0, float(endgame_retry_interval))
        self.endgame_max_attempts = max(1, int(endgame_max_attempts))
        self._clock = clock
        self._sleep = sleep_fn

        self._lock = threading.RLock()
        self._executor: Any = None
        self._current_phase: str | None = None
        self._local_puuid: str | None = None
        self._cached_puuid: str | None = None
        self._cached_rows: list[dict[str, Any]] = []
        self._cache_loaded: bool = False
        self._cached_db_sig: tuple[int, int] | None = None
        self._db_sig_checked_at: float = float('-inf')
        self._in_flight: bool = False
        self._last_backfill_at: float = float('-inf')
        self._endgame_synced: bool = False
        self._endgame_attempts: int = 0
        self._endgame_last_phase: str | None = None
        self._endgame_last_at: float = float('-inf')
        self._puuid_probed_at: float = float('-inf')
        self._identity_gen: int = 0
        self._identity_stale: bool = False
        self._last_sync_stats: dict[str, Any] = {
            'updated': 0,
            'deleted': 0,
            'partialTimeout': False,
            'aborted': False,
            'backoff': False,
            'pageError': False,
            'dbLocked': False,
            'noIdentity': False,
            'inMatchAborted': False,
            'budgetExhausted': False,
            'errorCode': '',
        }

    def mark_identity_stale(self) -> None:
        """Mark cached account PUUID stale on match exit / client generation change so next lobby re-verifies."""
        with self._lock:
            self._identity_stale = True
            self._puuid_probed_at = float('-inf')

    def invalidate_account_identity(self) -> None:
        """Revoke in-flight cache/publish ownership and clear cached account rows on account switch."""
        with self._lock:
            self._identity_gen += 1
            self._identity_stale = False
            self._local_puuid = None
            self._cached_puuid = None
            self._cached_rows = []
            self._cache_loaded = False
            self._puuid_probed_at = float('-inf')

    def _lcu_client(self) -> Any:
        if self._client is None:
            from ranked_stats import LocalRankedClient
            self._client = LocalRankedClient(max_workers=1, sgp_enabled=True)
        return self._client

    def _resolve_sgp_client(self, client: Any) -> Any | None:
        if self._sgp_client is not None:
            return self._sgp_client
        if _has_real_attr(client, '_get_sgp_client'):
            try:
                return client._get_sgp_client()
            except Exception:
                return None
        return None

    def _get_executor(self) -> Any:
        with self._lock:
            if self._executor is None:
                from concurrent.futures import ThreadPoolExecutor
                self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='ranked-ledger-bg')
            return self._executor

    def close(self) -> None:
        with self._lock:
            ex = self._executor
            self._executor = None
        if ex is not None:
            ex.shutdown(wait=False, cancel_futures=True)

    def current_phase(self) -> str | None:
        with self._lock:
            return self._current_phase

    def local_puuid(self) -> str | None:
        with self._lock:
            return self._local_puuid

    def set_local_puuid(self, puuid: str | None) -> None:
        if not is_valid_puuid(puuid):
            return
        cleaned = str(puuid).strip()
        with self._lock:
            if self._local_puuid != cleaned:
                self._identity_gen += 1
                self._local_puuid = cleaned
                self._cached_puuid = None
                self._cached_rows = []
                self._cache_loaded = False
            self._identity_stale = False

    def _db_signature(self, *, force: bool = False) -> tuple[Any, ...] | None:
        now = self._clock()
        if not force and now - self._db_sig_checked_at < DEFAULT_DB_STAT_TTL:
            return self._cached_db_sig
        self._db_sig_checked_at = now
        try:
            st = self.store.db_path.stat()
            change_counter = b''
            try:
                with open(self.store.db_path, 'rb') as fp:
                    hdr = fp.read(28)
                    if len(hdr) >= 28:
                        change_counter = hdr[24:28]
            except OSError:
                change_counter = b''
            wal_sig: tuple[int, int] | None = None
            wal_path = Path(str(self.store.db_path) + '-wal')
            try:
                wst = wal_path.stat()
                wal_sig = (wst.st_mtime_ns, wst.st_size)
            except OSError:
                wal_sig = None
            return (st.st_mtime_ns, st.st_size, change_counter, wal_sig)
        except OSError:
            return None

    def cache_version(self) -> tuple[str | None, tuple[Any, ...] | None]:
        """Lightweight 2s-throttled cache key for 60Hz overlay rendering loops."""
        with self._lock:
            sig = self._cached_db_sig
            if self._current_phase not in ('InProgress', 'GameStart'):
                sig = self._db_signature()
                if self._cache_loaded and sig != self._cached_db_sig:
                    self._cache_loaded = False
            return (self._local_puuid, sig)

    def _reload_cache_locked(self, puuid: str) -> list[dict[str, Any]]:
        rows = self.store.recent_records(puuid, window_games=self.window_games)
        self._cached_puuid = puuid
        self._cached_rows = rows
        self._cache_loaded = True
        self._cached_db_sig = self._db_signature(force=True)
        return rows

    def cached_window_rows(self, puuid: str | None = None) -> list[dict[str, Any]]:
        """Read cached sliding window rows (loads from SQLite once on demand, zero writes)."""
        with self._lock:
            target = puuid or self._local_puuid
            if not is_valid_puuid(target):
                return []
            if self._cache_loaded and self._cached_puuid == target:
                if self._current_phase not in ('InProgress', 'GameStart'):
                    sig = self._db_signature(force=True)
                    if sig != self._cached_db_sig:
                        return list(self._reload_cache_locked(target))
                return list(self._cached_rows)
            return list(self._reload_cache_locked(target))

    def query_personal_bans(
        self,
        lane: str | None,
        banned_ids: set[int] | list[int] | tuple[int, ...] | frozenset[int] = (),
        *,
        puuid: str | None = None,
        limit: int = 3,
        min_games: int = DEFAULT_MIN_GAMES,
    ) -> list[dict[str, Any]]:
        target = puuid or self.local_puuid()
        if not is_valid_puuid(target) or not lane:
            return []
        rows = self.cached_window_rows(target)
        return self.store.query_personal_bans(
            target, lane, banned_ids, limit=limit, min_games=min_games, rows=rows,
        )

    def query_personal_matchup(
        self,
        lane: str | None,
        enemy_champ_id: int | None,
        *,
        my_champ_id: int | None = None,
        puuid: str | None = None,
        min_games: int = DEFAULT_MIN_GAMES,
    ) -> dict[str, Any] | None:
        target = puuid or self.local_puuid()
        if not is_valid_puuid(target) or not lane or not enemy_champ_id:
            return None
        rows = self.cached_window_rows(target)
        return self.store.query_personal_matchup(
            target, lane, enemy_champ_id, my_champ_id=my_champ_id, min_games=min_games, rows=rows,
        )

    def ensure_local_puuid_async(self, *, min_interval: float = 10.0) -> str | None:
        """Non-blocking read-only probe for local player's PUUID (re-verifies when marked stale in lobby)."""
        with self._lock:
            if is_valid_puuid(self._local_puuid) and not self._identity_stale:
                return self._local_puuid
            if self._current_phase in ('InProgress', 'GameStart'):
                return self._local_puuid
            if not self.store.db_path.is_file() and not is_valid_puuid(self._local_puuid):
                # No local ledger rows exist yet; cold-start backfill in Lobby/None will populate DB & PUUID.
                return None
            now = self._clock()
            if self._in_flight or now - self._puuid_probed_at < min_interval:
                return self._local_puuid if not self._identity_stale else None
            self._in_flight = True
            self._puuid_probed_at = now
            captured_gen = self._identity_gen

        def _probe() -> None:
            puuid = None
            try:
                cur = self._lcu_client().fetch_current_summoner()
                if isinstance(cur, dict) and is_valid_puuid(cur.get('puuid')):
                    puuid = str(cur['puuid']).strip()
            except Exception:
                puuid = None
            with self._lock:
                self._in_flight = False
                if captured_gen != self._identity_gen:
                    return
                if puuid:
                    if self._local_puuid != puuid:
                        self._identity_gen += 1
                        self._local_puuid = puuid
                        self._cached_puuid = None
                        self._cached_rows = []
                        self._cache_loaded = False
                    self._identity_stale = False

        self._get_executor().submit(_probe)
        return None

    def _load_cursor(self, puuid: str) -> dict[str, Any]:
        raw = self.store.get_meta(f'backfill_cursor:{puuid}', '')
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    queues_raw = parsed.get('queues') if isinstance(parsed.get('queues'), dict) else {}
                    return {
                        'nextBegIndex': max(0, int(parsed.get('nextBegIndex') or 0)),
                        'rankedScanned': max(0, int(parsed.get('rankedScanned') or 0)),
                        'completed': bool(parsed.get('completed')),
                        'queues': dict(queues_raw),
                    }
            except (ValueError, TypeError):
                pass
        return {'nextBegIndex': 0, 'rankedScanned': 0, 'completed': False, 'queues': {}}

    def _save_cursor(self, puuid: str, cursor: dict[str, Any]) -> None:
        if not self.store.db_path.is_file() and not cursor.get('rankedScanned') and not cursor.get('nextBegIndex'):
            return
        self.store.set_meta(f'backfill_cursor:{puuid}', json.dumps(cursor, separators=(',', ':')))

    @staticmethod
    def _extract_games_page(raw_hist: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_hist, dict):
            return []
        outer = raw_hist.get('games')
        if isinstance(outer, dict) and isinstance(outer.get('games'), list):
            return [g for g in outer['games'] if isinstance(g, dict)]
        if isinstance(outer, list):
            return [g for g in outer if isinstance(g, dict)]
        return []

    def _fetch_history_page_safe(
        self,
        client: Any,
        puuid: str,
        *,
        beg_index: int,
        end_index: int,
    ) -> tuple[str, list[dict[str, Any]] | None, str]:
        """Return `(status, games_list_or_none, error_code)` preserving HTTP/transport failures.

        status in ('ok', 'abort', 'transient_error', 'error').
        NEVER treats None / 5xx / timeout as an empty valid final page!
        """
        if _client_in_backoff(client):
            return 'abort', None, 'http_429'
        if _has_real_attr(client, 'fetch_match_history_with_status'):
            try:
                status, raw_hist = client.fetch_match_history_with_status(
                    puuid, beg_index=beg_index, end_index=end_index,
                )
            except Exception:
                return 'transient_error', None, 'history_exception'
            if status == 429 or _client_in_backoff(client):
                return 'abort', None, 'http_429'
            if status == 200 and isinstance(raw_hist, dict):
                return 'ok', self._extract_games_page(raw_hist), ''
            if status == 0 or (isinstance(status, int) and status >= 500):
                return 'transient_error', None, (f'http_{status}' if status else 'history_timeout')
            return 'error', None, (f'http_{status}' if status else 'history_error')
        try:
            raw_hist = client.fetch_match_history_raw(puuid, beg_index=beg_index, end_index=end_index)
        except Exception:
            return 'transient_error', None, 'history_exception'
        if _client_in_backoff(client):
            return 'abort', None, 'http_429'
        if not isinstance(raw_hist, dict):
            return 'transient_error', None, 'history_unavailable'
        return 'ok', self._extract_games_page(raw_hist), ''

    def _fetch_detail_safe(self, client: Any, gid: int) -> tuple[str, dict[str, Any] | None]:
        """Returns ('ok', dict), ('insufficient_evidence', None), ('transient_error', None), or ('abort', None)."""
        if _client_in_backoff(client):
            return 'abort', None
        if _has_real_attr(client, 'fetch_game_detail_with_status'):
            status, detail = client.fetch_game_detail_with_status(gid)
            if status == 200 and isinstance(detail, dict):
                return 'ok', detail
            if status == 429 or _client_in_backoff(client):
                return 'abort', None
            if status == 0 or (isinstance(status, int) and status >= 500):
                return 'transient_error', None
            return 'insufficient_evidence', None
        detail = client.fetch_game_detail(gid)
        if _client_in_backoff(client):
            return 'abort', None
        return ('ok', detail) if isinstance(detail, dict) else ('insufficient_evidence', None)

    def _fetch_timeline_safe(
        self,
        client: Any,
        gid: int,
        *,
        sgp_client: Any | None = None,
        match_id: str | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        """Returns ('ok', dict), ('insufficient_evidence', None), ('transient_error', None), or ('abort', None).

        On LCU timeout (`status == 0`), `404`, or `5xx`, attempts CN SGP `DETAILS` fallback when
        `sgp_client` and `match_id` are available, and preserves transient error status if EITHER
        LCU or SGP encountered `0`/`5xx` without succeeding.
        """
        if _client_in_backoff(client):
            return 'abort', None
        any_transient = False
        if _has_real_attr(client, 'fetch_game_timeline_with_status'):
            status, tl = client.fetch_game_timeline_with_status(gid)
            if status == 200 and isinstance(tl, dict):
                return 'ok', tl
            if status == 429 or _client_in_backoff(client):
                return 'abort', None
            if status == 0 or (isinstance(status, int) and status >= 500):
                any_transient = True
        else:
            tl = client.fetch_game_timeline(gid)
            if _client_in_backoff(client):
                return 'abort', None
            if isinstance(tl, dict):
                return 'ok', tl

        if sgp_client is not None and match_id and _has_real_attr(sgp_client, 'fetch_game_details'):
            if _client_in_backoff(sgp_client):
                any_transient = True
            else:
                try:
                    s_status, s_tl = sgp_client.fetch_game_details(match_id)
                    if s_status == 200 and isinstance(s_tl, dict):
                        return 'ok', s_tl
                    if s_status == 429:
                        return 'abort', None
                    if s_status == 0 or (isinstance(s_status, int) and s_status >= 500):
                        any_transient = True
                except Exception:
                    any_transient = True
        if any_transient:
            return 'transient_error', None
        return 'insufficient_evidence', None

    @staticmethod
    def _extract_sgp_summary_games(
        raw_summary: Any,
        *,
        platform_hint: str | None = None,
    ) -> list[tuple[dict[str, Any], str | None]]:
        """Normalize raw CN SGP `SUMMARY` response into `(match_v5_game_dict, match_id)` pairs."""
        if not isinstance(raw_summary, dict):
            return []
        raw_games = raw_summary.get('games')
        if not isinstance(raw_games, list):
            return []
        out: list[tuple[dict[str, Any], str | None]] = []
        for entry in raw_games:
            if not isinstance(entry, dict):
                continue
            meta = entry.get('metadata') if isinstance(entry.get('metadata'), dict) else {}
            body = entry.get('json') if isinstance(entry.get('json'), dict) else entry
            if not isinstance(body, dict):
                continue
            gid = _positive_int(body.get('gameId'))
            match_id_raw = meta.get('match_id') or meta.get('matchId') or body.get('matchId')
            match_id = str(match_id_raw).strip() if isinstance(match_id_raw, str) and match_id_raw.strip() else None
            if gid is None and match_id and '_' in match_id:
                tail = match_id.rsplit('_', 1)[-1].strip()
                if tail.isdigit():
                    gid = _positive_int(int(tail))
            if gid is None:
                continue
            if match_id is None and platform_hint:
                match_id = f'{platform_hint}_{gid}'
            game_copy = dict(body)
            game_copy['gameId'] = gid
            if isinstance(meta.get('participants'), list) and '_metaParticipants' not in game_copy:
                game_copy['_metaParticipants'] = list(meta['participants'])
            out.append((game_copy, match_id))
        return out

    def _fetch_sgp_ranked_candidates(
        self,
        sgp_client: Any,
        puuid: str,
        *,
        max_games: int = 40,
        return_meta: bool = False,
        phase_check_fn: Callable[[], bool] | None = None,
    ) -> Any:
        """Fetch recent pure-ranked games (Solo/Duo `q_420` + Flex `q_440`) via CN SGP `SUMMARY`.

        Tracks per-queue (`420` / `440`) fetch health and confirmed exhaustion boundaries so
        callers know whether SGP hit its window cap or failed on one queue and should continue
        into LCU pagination for the remainder.
        """
        queue_meta: dict[str, dict[str, Any]] = {
            '420': {'ok': False, 'fetched': 0, 'exhausted': False, 'nextStartIndex': 0},
            '440': {'ok': False, 'fetched': 0, 'exhausted': False, 'nextStartIndex': 0},
        }
        if sgp_client is None or not _has_real_attr(sgp_client, 'fetch_ranked_summary'):
            return ([], queue_meta) if return_meta else []
        if _client_in_backoff(sgp_client):
            return ([], queue_meta) if return_meta else []
        platform_hint: str | None = None
        if _has_real_attr(sgp_client, 'discover_platform'):
            try:
                plat = sgp_client.discover_platform()
                if isinstance(plat, str) and plat.strip():
                    platform_hint = plat.strip().upper()
            except Exception:
                platform_hint = None

        target = max(1, min(80, int(max_games)))
        by_gid: dict[int, tuple[dict[str, Any], str | None]] = {}
        # SGP supports startIndex in [0, 50] with count <= 25 (up to 75 per queue).
        per_queue_starts = (0, 25, 50) if target > 50 else ((0, 25) if target > 25 else (0,))

        for qid in (420, 440):
            qkey = str(qid)
            q_info = queue_meta[qkey]
            q_remaining = target
            for start_idx in per_queue_starts:
                if q_remaining <= 0:
                    break
                if phase_check_fn is not None and not phase_check_fn():
                    break
                if not is_write_phase_allowed(self.current_phase()) or _client_in_backoff(sgp_client):
                    break
                cnt = min(25, q_remaining)
                try:
                    status, payload = sgp_client.fetch_ranked_summary(
                        puuid, queue_id=qid, count=cnt, start_index=start_idx,
                    )
                except Exception:
                    break
                if status != 200 or not isinstance(payload, dict):
                    break
                q_info['ok'] = True
                entries = self._extract_sgp_summary_games(payload, platform_hint=platform_hint)
                q_info['fetched'] += len(entries)
                q_info['nextStartIndex'] = start_idx + len(entries)
                q_remaining -= len(entries)
                for gobj, mid in entries:
                    gid = _positive_int(gobj.get('gameId'))
                    if gid is not None and gid not in by_gid:
                        by_gid[gid] = (gobj, mid)
                if len(entries) < cnt:
                    q_info['exhausted'] = True
                    break

        merged = list(by_gid.values())
        merged.sort(key=lambda pair: (int(pair[0].get('gameCreation') or 0), int(pair[0].get('gameId') or 0)), reverse=True)
        out = merged[:target]
        return (out, queue_meta) if return_meta else out

    def _sync_worker(
        self,
        *,
        mode: str,
        max_games: int,
        deadline: float | None = None,
        refresh_phase_fn: Callable[[], str | None] | None = None,
    ) -> int:
        """Background sync worker; re-verifies phase, backoff, identity generation, budget, and cleared_at_ms."""
        total_updated = 0
        total_deleted = 0
        partial_timeout = False
        aborted = False
        backoff_hit = False
        page_error = False
        db_locked = False
        no_identity = False
        in_match_aborted = False
        budget_exhausted = False
        error_code = ''
        last_phase_check_at = float('-inf')

        def _budget_ok() -> bool:
            nonlocal budget_exhausted, partial_timeout
            if deadline is not None and self._clock() >= deadline:
                budget_exhausted = True
                partial_timeout = True
                return False
            return True

        def _phase_still_allowed(*, force: bool = False) -> bool:
            nonlocal last_phase_check_at, in_match_aborted
            if not is_write_phase_allowed(self.current_phase()):
                in_match_aborted = True
                return False
            if refresh_phase_fn is not None:
                now_ts = self._clock()
                if force or (now_ts - last_phase_check_at) >= 0.5:
                    last_phase_check_at = now_ts
                    fresh_phase = refresh_phase_fn()
                    with self._lock:
                        self._current_phase = fresh_phase
                    if not is_write_phase_allowed(fresh_phase):
                        in_match_aborted = True
                        return False
            return True

        try:
            with self._lock:
                phase_now = self._current_phase
                captured_identity_gen = self._identity_gen
            if mode == 'backfill' and not is_backfill_phase_allowed(phase_now):
                return 0
            if mode == 'endgame' and not is_endgame_phase(phase_now):
                return 0
            if not _phase_still_allowed(force=True):
                return 0

            client = self._lcu_client()
            if _client_in_backoff(client):
                backoff_hit = True
                error_code = 'http_429'
                return 0

            puuid = self.local_puuid()
            with self._lock:
                need_probe_puuid = (not is_valid_puuid(puuid)) or self._identity_stale
            if need_probe_puuid:
                summ = client.fetch_current_summoner()
                if isinstance(summ, dict) and is_valid_puuid(summ.get('puuid')):
                    new_p = str(summ['puuid']).strip()
                    with self._lock:
                        if self._local_puuid != new_p:
                            self._identity_gen += 1
                            captured_identity_gen = self._identity_gen
                            self._local_puuid = new_p
                            self._cached_puuid = None
                            self._cached_rows = []
                            self._cache_loaded = False
                        self._identity_stale = False
                    puuid = new_p
                elif not is_valid_puuid(puuid):
                    no_identity = True
                    error_code = 'no_identity'
                    return 0
            if not is_valid_puuid(puuid):
                no_identity = True
                error_code = 'no_identity'
                return 0

            if not _phase_still_allowed() or not _budget_ok():
                return 0
            if _client_in_backoff(client):
                backoff_hit = True
                error_code = 'http_429'
                return 0

            cleared_at_ms = self.store.get_cleared_at_ms()
            existing_states = self.store.existing_game_states(puuid)
            existing_versions = {gid: ver for gid, (ver, _) in existing_states.items()}
            has_legacy_rows = any(v < ROLE_ALGO_VERSION for v in existing_versions.values())
            sgp_client = self._resolve_sgp_client(client)
            platform_hint: str | None = None
            if sgp_client is not None and _has_real_attr(sgp_client, 'discover_platform'):
                try:
                    plat = sgp_client.discover_platform()
                    if isinstance(plat, str) and plat.strip():
                        platform_hint = plat.strip().upper()
                except Exception:
                    platform_hint = None

            pending_upserts: list[dict[str, Any]] = []
            pending_deletes: list[int] = []
            consecutive_transport_errors = 0

            def _identity_still_valid() -> bool:
                with self._lock:
                    return self._identity_gen == captured_identity_gen

            def _flush_pending() -> bool:
                nonlocal total_updated, total_deleted, db_locked, error_code
                if not pending_upserts and not pending_deletes:
                    return True
                phase_chk = self.current_phase()
                if not is_write_phase_allowed(phase_chk) or not _identity_still_valid():
                    pending_upserts.clear()
                    pending_deletes.clear()
                    return False
                try:
                    if pending_upserts:
                        total_updated += self.store.upsert_records(
                            pending_upserts, phase=phase_chk, enforce_phase=True,
                        )
                        pending_upserts.clear()
                    if pending_deletes:
                        total_deleted += self.store.delete_stale_records(
                            pending_deletes, puuid,
                            max_algo_version=ROLE_ALGO_VERSION,
                            phase=phase_chk, enforce_phase=True,
                        )
                        pending_deletes.clear()
                    return True
                except sqlite3.OperationalError as exc:
                    msg = str(exc).lower()
                    if 'locked' in msg or 'busy' in msg:
                        db_locked = True
                        error_code = 'database_locked'
                        pending_upserts.clear()
                        pending_deletes.clear()
                        return False
                    raise

            def _evaluate_and_queue_game(
                raw_game: dict[str, Any],
                match_id: str | None,
                *,
                gid: int,
                prev_ver: int,
                prev_source: str,
                need_timeline: bool,
                stop_on_first_upsert: bool = False,
            ) -> str:
                """Fetch missing detail/timeline and extract record.

                Returns one of: 'upserted', 'deleted', 'skipped', 'transient', 'abort', 'stop_budget', 'stop_phase'.
                """
                nonlocal partial_timeout, consecutive_transport_errors, backoff_hit, error_code
                if not _budget_ok():
                    return 'stop_budget'
                if not _phase_still_allowed():
                    return 'stop_phase'
                if _client_in_backoff(client):
                    backoff_hit = True
                    error_code = 'http_429'
                    return 'abort'

                game_obj = raw_game
                parts = game_obj.get('participants')
                detail_ok = isinstance(parts, list) and len(parts) >= 2
                if not detail_ok:
                    d_state, detail = self._fetch_detail_safe(client, gid)
                    if d_state == 'abort':
                        backoff_hit = True
                        error_code = 'http_429'
                        return 'abort'
                    if d_state == 'transient_error':
                        partial_timeout = True
                        if not error_code:
                            error_code = 'detail_transient_error'
                        consecutive_transport_errors += 1
                        return 'transient'
                    if d_state == 'ok' and detail is not None:
                        consecutive_transport_errors = 0
                        game_obj = detail
                        detail_ok = True
                    else:
                        # Insufficient evidence (e.g. 404/empty detail): NEVER delete existing legacy rows!
                        consecutive_transport_errors = 0
                        return 'skipped'

                timeline = None
                t_state = 'skipped'
                if need_timeline:
                    if not _budget_ok():
                        return 'stop_budget'
                    if not _phase_still_allowed():
                        return 'stop_phase'
                    if _client_in_backoff(client):
                        backoff_hit = True
                        error_code = 'http_429'
                        return 'abort'
                    t_state, timeline = self._fetch_timeline_safe(
                        client, gid, sgp_client=sgp_client, match_id=match_id,
                    )
                    if t_state == 'abort':
                        backoff_hit = True
                        error_code = 'http_429'
                        return 'abort'
                    if t_state == 'transient_error':
                        partial_timeout = True
                        if not error_code:
                            error_code = 'timeline_transient_error'
                        consecutive_transport_errors += 1
                        return 'transient'
                    consecutive_transport_errors = 0

                ext_status, rec = extract_laning_14m_record_detailed(game_obj, puuid, timeline=timeline)
                if ext_status == 'ok' and rec is not None:
                    new_source = str(rec.get('metric_source') or '')
                    # Avoid redundant writes if same version and metric quality did not improve.
                    if prev_ver >= ROLE_ALGO_VERSION and METRIC_QUALITY_RANK.get(new_source, 0) <= METRIC_QUALITY_RANK.get(prev_source, 0):
                        return 'skipped'
                    pending_upserts.append(rec)
                    existing_versions[gid] = ROLE_ALGO_VERSION
                    existing_states[gid] = (ROLE_ALGO_VERSION, new_source)
                    return 'upserted'
                # C1 strict deletion guard: ONLY delete legacy v1/v2 rows when we had full detail
                # evidence, no transient errors, AND solver/validator definitively rejected the match.
                if (
                    0 < prev_ver < ROLE_ALGO_VERSION
                    and detail_ok
                    and t_state not in ('transient_error', 'abort')
                    and ext_status == 'definitively_invalid'
                ):
                    pending_deletes.append(gid)
                    existing_versions.pop(gid, None)
                    existing_states.pop(gid, None)
                    return 'deleted'
                return 'skipped'

            if mode == 'endgame':
                candidates: list[tuple[dict[str, Any], str | None]] = []
                if sgp_client is not None:
                    candidates = self._fetch_sgp_ranked_candidates(
                        sgp_client, puuid, max_games=max(5, int(max_games)),
                        phase_check_fn=lambda: _phase_still_allowed() and _budget_ok(),
                    )
                if not candidates:
                    p_st, page_games, p_err = self._fetch_history_page_safe(
                        client, puuid, beg_index=0, end_index=max(0, max_games - 1),
                    )
                    if p_st == 'abort':
                        backoff_hit = True
                        error_code = p_err or 'http_429'
                        return 0
                    if p_st != 'ok':
                        page_error = True
                        error_code = p_err
                        return 0
                    candidates = [
                        (g, (f'{platform_hint}_{_positive_int(g.get("gameId"))}' if (platform_hint and _positive_int(g.get('gameId'))) else None))
                        for g in (page_games or ())
                    ]
                for raw_game, match_id in candidates:
                    gid = _positive_int(raw_game.get('gameId'))
                    qid = _positive_int(raw_game.get('queueId'))
                    dur = _positive_int(raw_game.get('gameDuration'))
                    gc = int(raw_game.get('gameCreation') or 0)
                    if cleared_at_ms > 0 and gc <= cleared_at_ms:
                        break
                    if not gid or qid not in RANKED_QUEUES or not dur or dur < REMAKE_MIN_DURATION_SEC:
                        continue
                    prev_ver, prev_src = existing_states.get(gid, (0, ''))
                    if prev_ver >= ROLE_ALGO_VERSION and prev_src == METRIC_TIMELINE_FRAMES_14:
                        continue
                    res_code = _evaluate_and_queue_game(
                        raw_game, match_id, gid=gid, prev_ver=prev_ver, prev_source=prev_src,
                        need_timeline=True, stop_on_first_upsert=True,
                    )
                    if res_code in ('abort', 'stop_budget', 'stop_phase'):
                        aborted = True
                        break
                    if res_code == 'transient':
                        if consecutive_transport_errors >= MAX_CONSECUTIVE_TRANSPORT_ERRORS:
                            aborted = True
                            break
                        continue
                    if res_code == 'upserted':
                        break

                _flush_pending()
                if (total_updated > 0 or total_deleted > 0) and _identity_still_valid():
                    with self._lock:
                        self._reload_cache_locked(puuid)
                return total_updated
            else:
                # Backfill or manual refresh:
                # 1) Prefer CN SGP pure-ranked SUMMARY (q_420 + q_440) tracking per-queue boundaries.
                # 2) Deduplicate by gameId and CONTINUE into paginated LCU history whenever SGP did not
                #    fill target_ranked or either queue failed (C3), and separately re-verify out-of-window
                #    legacy rows (role_algo_version < ROLE_ALGO_VERSION).
                is_manual_refresh = (mode == 'refresh')
                target_ranked = max(1, int(max_games))
                batch_limit = target_ranked if is_manual_refresh else max(1, int(self.backfill_batch_size))
                ingested_this_round = 0
                seen_gids: set[int] = set()
                sgp_queue_meta: dict[str, dict[str, Any]] = {}
                sgp_candidates: list[tuple[dict[str, Any], str | None]] = []

                if sgp_client is not None:
                    sgp_candidates, sgp_queue_meta = self._fetch_sgp_ranked_candidates(
                        sgp_client, puuid, max_games=target_ranked, return_meta=True,
                        phase_check_fn=lambda: _phase_still_allowed() and _budget_ok(),
                    )

                sgp_all_exhausted = bool(
                    sgp_queue_meta
                    and all(m.get('ok') and m.get('exhausted') for m in sgp_queue_meta.values())
                )

                if sgp_candidates:
                    for ranked_idx, (game_obj, match_id) in enumerate(sgp_candidates):
                        if ingested_this_round >= batch_limit:
                            break
                        gid = _positive_int(game_obj.get('gameId'))
                        qid = _positive_int(game_obj.get('queueId'))
                        dur = _positive_int(game_obj.get('gameDuration'))
                        gc = int(game_obj.get('gameCreation') or 0)
                        if cleared_at_ms > 0 and gc <= cleared_at_ms:
                            break
                        if not gid or qid not in RANKED_QUEUES or not dur or dur < REMAKE_MIN_DURATION_SEC:
                            continue
                        seen_gids.add(gid)
                        prev_ver, prev_src = existing_states.get(gid, (0, ''))
                        needs_upgrade = (
                            prev_ver < ROLE_ALGO_VERSION
                            or (is_manual_refresh and prev_ver == ROLE_ALGO_VERSION and prev_src != METRIC_TIMELINE_FRAMES_14)
                        )
                        if not needs_upgrade:
                            continue

                        if ingested_this_round > 0 and self.polite_delay_range[1] > 0:
                            lo, hi = self.polite_delay_range
                            self._sleep(random.uniform(lo, hi) if hi > lo else lo)
                            if not _phase_still_allowed() or not _budget_ok() or _client_in_backoff(client):
                                aborted = True
                                break

                        need_timeline = (
                            is_manual_refresh
                            or (0 < prev_ver < ROLE_ALGO_VERSION)
                            or (prev_ver == ROLE_ALGO_VERSION and prev_src != METRIC_TIMELINE_FRAMES_14)
                            or (ranked_idx < self.timeline_recent_limit)
                        )
                        res_code = _evaluate_and_queue_game(
                            game_obj, match_id, gid=gid, prev_ver=prev_ver, prev_source=prev_src,
                            need_timeline=need_timeline,
                        )
                        if res_code in ('abort', 'stop_budget', 'stop_phase'):
                            aborted = True
                            break
                        if res_code == 'transient':
                            if consecutive_transport_errors >= MAX_CONSECUTIVE_TRANSPORT_ERRORS:
                                aborted = True
                                break
                            continue
                        if res_code in ('upserted', 'deleted'):
                            ingested_this_round += 1

                        if len(pending_upserts) + len(pending_deletes) >= DEFAULT_SYNC_FLUSH_BATCH:
                            if not _flush_pending():
                                aborted = True
                                break

                    if not _flush_pending():
                        aborted = True

                # Decide whether LCU paginated history is still needed:
                # - Always when SGP returned nothing;
                # - Also when SGP returned fewer than target_ranked AND wasn't exhausted on both 420 & 440
                #   (e.g. SGP capped at 40/25 or 440 failed while target is 80) and we still have batch capacity!
                need_lcu_paging = (
                    not aborted
                    and not budget_exhausted
                    and ingested_this_round < batch_limit
                    and (
                        not sgp_candidates
                        or (not sgp_all_exhausted and len(seen_gids) < target_ranked)
                    )
                )
                # Guard: if caller injected a mock client that has neither fetch_match_history_with_status
                # nor fetch_match_history_raw (e.g. SGP-only test client), skip LCU paging cleanly.
                has_lcu_history_api = (
                    _has_real_attr(client, 'fetch_match_history_with_status')
                    or _has_real_attr(client, 'fetch_match_history_raw')
                )

                cursor = self._load_cursor(puuid)
                if sgp_queue_meta:
                    cursor['queues'] = sgp_queue_meta

                if need_lcu_paging and has_lcu_history_api:
                    refresh_only = is_manual_refresh or bool(cursor['completed'])
                    beg_index = 0 if (refresh_only or has_legacy_rows) else int(cursor['nextBegIndex'])
                    ranked_scanned = len(seen_gids) if (refresh_only or has_legacy_rows) else max(len(seen_gids), int(cursor['rankedScanned']))
                    max_pages = 4 if (is_manual_refresh or has_legacy_rows) else (3 if refresh_only else 12)
                    reached_end = False

                    for _page in range(max_pages):
                        if not _phase_still_allowed(force=True) or not _budget_ok():
                            aborted = True
                            break
                        if _client_in_backoff(client):
                            backoff_hit = True
                            error_code = 'http_429'
                            aborted = True
                            break
                        if not refresh_only and ranked_scanned >= target_ranked:
                            reached_end = True
                            break
                        if ingested_this_round >= batch_limit:
                            break

                        end_idx = beg_index + DEFAULT_PAGE_SIZE - 1
                        p_st, games_list, p_err = self._fetch_history_page_safe(
                            client, puuid, beg_index=beg_index, end_index=end_idx,
                        )
                        if p_st == 'abort':
                            backoff_hit = True
                            error_code = p_err or 'http_429'
                            aborted = True
                            break
                        if p_st != 'ok' or games_list is None:
                            # C2: Failed page fetch MUST NOT mark cursor completed!
                            page_error = True
                            if p_st == 'transient_error':
                                partial_timeout = True
                            if not error_code:
                                error_code = p_err or 'history_fetch_failed'
                            aborted = True
                            break
                        if not games_list:
                            # Confirmed valid HTTP 200 empty final page!
                            reached_end = True
                            break

                        page_finished = True
                        hit_cleared_cutoff = False
                        consumed_in_page = 0
                        consecutive_v_hits = 0
                        for idx_in_page, raw_game in enumerate(games_list):
                            if not _phase_still_allowed() or not _budget_ok():
                                aborted = True
                                page_finished = False
                                break
                            if _client_in_backoff(client):
                                backoff_hit = True
                                error_code = 'http_429'
                                aborted = True
                                page_finished = False
                                break
                            gid = _positive_int(raw_game.get('gameId'))
                            qid = _positive_int(raw_game.get('queueId'))
                            dur = _positive_int(raw_game.get('gameDuration'))
                            gc = int(raw_game.get('gameCreation') or 0)
                            if cleared_at_ms > 0 and gc <= cleared_at_ms:
                                hit_cleared_cutoff = True
                                reached_end = True
                                consumed_in_page = idx_in_page + 1
                                break
                            if not gid or qid not in RANKED_QUEUES or not dur or dur < REMAKE_MIN_DURATION_SEC:
                                consumed_in_page = idx_in_page + 1
                                continue
                            if gid in seen_gids:
                                consumed_in_page = idx_in_page + 1
                                continue
                            seen_gids.add(gid)

                            prev_ver, prev_src = existing_states.get(gid, (0, ''))
                            needs_work = (
                                prev_ver < ROLE_ALGO_VERSION
                                or (is_manual_refresh and prev_ver == ROLE_ALGO_VERSION and prev_src != METRIC_TIMELINE_FRAMES_14)
                            )
                            if needs_work and ingested_this_round >= batch_limit:
                                page_finished = False
                                break

                            ranked_idx = ranked_scanned
                            ranked_scanned += 1
                            if not refresh_only and ranked_idx >= target_ranked:
                                reached_end = True
                                consumed_in_page = idx_in_page + 1
                                break
                            if not needs_work:
                                consumed_in_page = idx_in_page + 1
                                consecutive_v_hits += 1
                                continue
                            consecutive_v_hits = 0

                            if ingested_this_round > 0 and self.polite_delay_range[1] > 0:
                                lo, hi = self.polite_delay_range
                                self._sleep(random.uniform(lo, hi) if hi > lo else lo)
                                if not _phase_still_allowed() or not _budget_ok() or _client_in_backoff(client):
                                    aborted = True
                                    page_finished = False
                                    ranked_scanned -= 1
                                    break

                            need_timeline = (
                                refresh_only
                                or (0 < prev_ver < ROLE_ALGO_VERSION)
                                or (prev_ver == ROLE_ALGO_VERSION and prev_src != METRIC_TIMELINE_FRAMES_14)
                                or (ranked_idx < self.timeline_recent_limit)
                            )
                            lcu_match_id = f'{platform_hint}_{gid}' if platform_hint else None
                            res_code = _evaluate_and_queue_game(
                                raw_game, lcu_match_id, gid=gid, prev_ver=prev_ver, prev_source=prev_src,
                                need_timeline=need_timeline,
                            )
                            if res_code in ('abort', 'stop_budget', 'stop_phase'):
                                aborted = True
                                page_finished = False
                                ranked_scanned -= 1
                                break
                            consumed_in_page = idx_in_page + 1
                            if res_code == 'transient':
                                if consecutive_transport_errors >= MAX_CONSECUTIVE_TRANSPORT_ERRORS:
                                    aborted = True
                                    page_finished = False
                                    break
                                continue
                            if res_code in ('upserted', 'deleted'):
                                ingested_this_round += 1

                            if len(pending_upserts) + len(pending_deletes) >= DEFAULT_SYNC_FLUSH_BATCH:
                                if not _flush_pending():
                                    aborted = True
                                    page_finished = False
                                    break

                        if aborted:
                            break
                        beg_index += consumed_in_page
                        if hit_cleared_cutoff or reached_end or (page_finished and len(games_list) < DEFAULT_PAGE_SIZE):
                            reached_end = True
                            break
                        if refresh_only and not has_legacy_rows and consecutive_v_hits >= 5 and ingested_this_round == 0:
                            break
                        if not page_finished:
                            break

                    if not _flush_pending():
                        aborted = True

                    if (
                        not refresh_only
                        and not has_legacy_rows
                        and not aborted
                        and not partial_timeout
                        and not page_error
                        and not backoff_hit
                        and not db_locked
                        and is_write_phase_allowed(self.current_phase())
                    ):
                        completed_now = reached_end or (ranked_scanned >= target_ranked)
                        cursor = {
                            'nextBegIndex': 0 if completed_now else beg_index,
                            'rankedScanned': min(target_ranked, ranked_scanned),
                            'completed': completed_now,
                            'queues': sgp_queue_meta or cursor.get('queues') or {},
                        }
                        if total_updated > 0 or self.store.db_path.is_file():
                            self._save_cursor(puuid, cursor)

                # C3: Separately queue unverified out-of-window legacy rows (`role_algo_version < ROLE_ALGO_VERSION`)
                # for bounded re-verification so they can upgrade to v3 or be pruned only on definitive evidence.
                has_detail_api = (
                    _has_real_attr(client, 'fetch_game_detail_with_status')
                    or _has_real_attr(client, 'fetch_game_detail')
                )
                if has_detail_api and not aborted and not budget_exhausted and ingested_this_round < batch_limit:
                    legacy_queue = [
                        gid for gid, (ver, _) in sorted(existing_states.items(), reverse=True)
                        if 0 < ver < ROLE_ALGO_VERSION and gid not in seen_gids
                    ]
                    for lgid in legacy_queue:
                        if ingested_this_round >= batch_limit:
                            break
                        if not _phase_still_allowed() or not _budget_ok() or _client_in_backoff(client):
                            aborted = True
                            break
                        prev_ver, prev_src = existing_states.get(lgid, (0, ''))
                        if not (0 < prev_ver < ROLE_ALGO_VERSION):
                            continue
                        lcu_match_id = f'{platform_hint}_{lgid}' if platform_hint else None
                        res_code = _evaluate_and_queue_game(
                            {'gameId': lgid, 'queueId': 420, 'gameDuration': 1800},
                            lcu_match_id,
                            gid=lgid,
                            prev_ver=prev_ver,
                            prev_source=prev_src,
                            need_timeline=True,
                        )
                        if res_code in ('abort', 'stop_budget', 'stop_phase'):
                            aborted = True
                            break
                        if res_code == 'transient':
                            if consecutive_transport_errors >= MAX_CONSECUTIVE_TRANSPORT_ERRORS:
                                aborted = True
                                break
                            continue
                        if res_code in ('upserted', 'deleted'):
                            ingested_this_round += 1
                    _flush_pending()

                if (total_updated > 0 or total_deleted > 0) and _identity_still_valid():
                    with self._lock:
                        self._reload_cache_locked(puuid)
                return total_updated
        finally:
            with self._lock:
                self._last_sync_stats = {
                    'updated': int(total_updated),
                    'deleted': int(total_deleted),
                    'partialTimeout': bool(partial_timeout),
                    'aborted': bool(aborted),
                    'backoff': bool(backoff_hit),
                    'pageError': bool(page_error),
                    'dbLocked': bool(db_locked),
                    'noIdentity': bool(no_identity),
                    'inMatchAborted': bool(in_match_aborted),
                    'budgetExhausted': bool(budget_exhausted),
                    'errorCode': str(error_code or ''),
                }
                self._in_flight = False
                if mode == 'endgame':
                    self._endgame_last_at = self._clock()
                    if total_updated > 0 or self._endgame_attempts >= self.endgame_max_attempts:
                        self._endgame_synced = True

    def sync_recent_now(
        self,
        *,
        max_games: int = 35,
        phase: str | None = None,
        budget_s: float | None = 45.0,
    ) -> dict[str, Any]:
        """Run one bounded, phase-gated immediate catch-up sync (used by desktop Refresh button).

        Strictly obeys zero-in-game-I/O: requires a valid LCU gameflow session phase (never treats
        missing session + readable summoner as idle), re-checks fresh LCU gameflow phase before
        every page/costly fetch, and honors an internal `budget_s` (< desktop 60s hard timeout).
        """
        client = self._lcu_client()

        def _probe_live_phase() -> str | None:
            if not _has_real_attr(client, 'fetch_gameflow_session'):
                return None
            try:
                sess = client.fetch_gameflow_session()
                if isinstance(sess, dict) and isinstance(sess.get('phase'), str) and sess['phase'].strip():
                    return sess['phase'].strip()
            except Exception:
                return None
            return None

        eff_phase = phase
        refresh_phase_fn: Callable[[], str | None] | None = None
        if eff_phase is None:
            eff_phase = _probe_live_phase()
            if not eff_phase:
                return {
                    'synced': False,
                    'reason': 'client_unavailable',
                    'errorCode': 'gameflow_unavailable',
                    'updated': 0,
                    'deleted': 0,
                }
            refresh_phase_fn = _probe_live_phase
        elif _has_real_attr(client, 'fetch_gameflow_session'):
            refresh_phase_fn = _probe_live_phase

        if not is_write_phase_allowed(eff_phase):
            return {'synced': False, 'reason': 'in_match', 'updated': 0, 'deleted': 0}

        with self._lock:
            if self._in_flight:
                return {'synced': False, 'reason': 'busy', 'updated': 0, 'deleted': 0}
            self._current_phase = eff_phase
            self._in_flight = True

        deadline = (self._clock() + float(budget_s)) if (budget_s is not None and float(budget_s) > 0) else None
        self._sync_worker(
            mode='refresh',
            max_games=max(1, int(max_games)),
            deadline=deadline,
            refresh_phase_fn=refresh_phase_fn,
        )
        with self._lock:
            stats = dict(self._last_sync_stats)
        upd = int(stats.get('updated') or 0)
        dlt = int(stats.get('deleted') or 0)
        err_code = str(stats.get('errorCode') or '')
        if stats.get('dbLocked'):
            return {'synced': False, 'reason': 'db_locked', 'errorCode': err_code or 'database_locked', 'updated': upd, 'deleted': dlt}
        if stats.get('noIdentity'):
            return {'synced': False, 'reason': 'client_unavailable', 'errorCode': 'no_identity', 'updated': upd, 'deleted': dlt}
        if stats.get('inMatchAborted'):
            return {'synced': False, 'reason': 'in_match', 'updated': upd, 'deleted': dlt}
        if stats.get('backoff'):
            return {'synced': False, 'reason': 'rate_limited', 'errorCode': err_code or 'http_429', 'updated': upd, 'deleted': dlt}
        if stats.get('pageError'):
            return {'synced': False, 'reason': 'partial_error', 'errorCode': err_code or 'history_fetch_failed', 'updated': upd, 'deleted': dlt}
        if stats.get('partialTimeout') or stats.get('budgetExhausted'):
            out_res: dict[str, Any] = {
                'synced': (upd > 0 or dlt > 0),
                'reason': 'partial_timeout',
                'updated': upd,
                'deleted': dlt,
            }
            if err_code:
                out_res['errorCode'] = err_code
            return out_res
        if stats.get('aborted'):
            return {'synced': False, 'reason': 'partial_error', 'errorCode': err_code or 'aborted', 'updated': upd, 'deleted': dlt}
        return {
            'synced': True,
            'reason': 'ok',
            'updated': upd,
            'deleted': dlt,
        }

    def on_phase_update(
        self,
        phase: str | None,
        *,
        enabled: bool = True,
        wait: bool = False,
        queue_id: int | None = None,
        game_mode: str | None = None,
        is_custom_game: bool | None = None,
    ) -> str:
        """React to LCU gameflow phase transitions with strict zero-in-game-I/O guarantees.

        Returns action taken: `'skipped_disabled'`, `'skipped_non_ranked'`, `'rejected_in_game'`,
        `'busy'`, `'throttled'`, `'endgame_sync'`, `'backfill_sync'`, or `'noop'`.
        """
        with self._lock:
            self._current_phase = phase
            if not is_endgame_phase(phase):
                self._endgame_synced = False
                self._endgame_attempts = 0
                self._endgame_last_phase = None
                self._endgame_last_at = float('-inf')
            if not enabled:
                return 'skipped_disabled'
            if not is_write_phase_allowed(phase):
                return 'rejected_in_game'
            mode_u = str(game_mode or '').strip().upper()
            is_non_ranked_session = (
                is_custom_game is True
                or mode_u == 'PRACTICETOOL'
                or (queue_id is not None and queue_id not in RANKED_QUEUES)
            )
            if is_endgame_phase(phase) and is_non_ranked_session:
                return 'skipped_non_ranked'
            if self._in_flight:
                return 'busy'

            now = self._clock()
            if is_endgame_phase(phase):
                if self._endgame_synced or self._endgame_attempts >= self.endgame_max_attempts:
                    return 'noop'
                # Allow immediate retry when transitioning PreEndOfGame -> EndOfGame after 0 inserts,
                # or retry after cooldown (6s) within endgame up to endgame_max_attempts.
                phase_escalated = (
                    self._endgame_attempts > 0
                    and self._endgame_last_phase == 'PreEndOfGame'
                    and phase == 'EndOfGame'
                )
                cooldown_elapsed = (
                    self._endgame_attempts == 0
                    or (now - self._endgame_last_at) >= self.endgame_retry_interval
                )
                if not phase_escalated and not cooldown_elapsed:
                    return 'noop'
                self._endgame_attempts += 1
                self._endgame_last_phase = phase
                self._endgame_last_at = now
                self._in_flight = True
                mode = 'endgame'
                max_games = 5
            elif is_backfill_phase_allowed(phase):
                if now - self._last_backfill_at < self.backfill_interval:
                    return 'throttled'
                self._last_backfill_at = now
                self._in_flight = True
                mode = 'backfill'
                max_games = self.backfill_target_games
            else:
                return 'noop'

        fut = self._get_executor().submit(self._sync_worker, mode=mode, max_games=max_games)
        if wait:
            fut.result(timeout=10.0)
        return f'{mode}_sync'


_LEDGER_CHAMPION_NAMES_CACHE: dict[int, str] | None = None


def _ledger_champion_names() -> dict[int, str]:
    """Load local champion ID -> Chinese name mapping (100% offline, cached)."""
    global _LEDGER_CHAMPION_NAMES_CACHE
    if _LEDGER_CHAMPION_NAMES_CACHE:
        return _LEDGER_CHAMPION_NAMES_CACHE
    mapping: dict[int, str] = {}
    candidates: list[Path] = [
        HERE.parent / 'data' / 'champion-names.json',
        ROOT / 'mvp' / 'data' / 'champion-names.json',
        ROOT / 'mvp-src' / 'data' / 'champion-names.json',
    ]
    asset_root = os.environ.get('LOL_ASSET_ROOT')
    if asset_root:
        candidates.append(Path(asset_root).parent.parent / 'mvp' / 'data' / 'champion-names.json')
    for path in candidates:
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if isinstance(raw, dict):
            for meta in raw.values():
                if not isinstance(meta, dict):
                    continue
                cid = _positive_int(meta.get('id'))
                zh = str(meta.get('zh') or '').strip()
                if cid is not None and zh:
                    mapping[cid] = zh
        if mapping:
            _LEDGER_CHAMPION_NAMES_CACHE = mapping
            return mapping
    return mapping


def _empty_ledger_dashboard() -> dict[str, Any]:
    lane_breakdown = [
        {
            'lane': lane,
            'laneLabel': LANE_FULL_LABELS_ZH.get(lane, lane),
            'shortLabel': LANE_LABELS_ZH.get(lane, lane),
            'games': 0,
            'wins': 0,
            'losses': 0,
            'winRate': 0.0,
            'avgGoldDiff14': 0,
            'avgCsDiff14': 0.0,
            'laneScore14': 0.0,
        }
        for lane in CANONICAL_LANES
    ]
    return {
        'ready': True,
        'empty': True,
        'overview': {
            'totalGames': 0,
            'wins': 0,
            'losses': 0,
            'winRate': 0.0,
            'avgGoldDiff14': 0,
            'avgCsDiff14': 0.0,
            'avgKills14': 0.0,
            'avgDeaths14': 0.0,
            'avgEnemyDeaths14': 0.0,
            'totalKills14': 0,
            'totalDeaths14': 0,
            'timelineGames': 0,
        },
        'recentMatches': [],
        'nemesisTop5': [],
        'preyTop5': [],
        'laneBreakdown': lane_breakdown,
    }


def summarize_ledger_dashboard(
    db_path: str | Path | None = None,
    *,
    limit_recent: int = 20,
    puuid: str | None = None,
) -> dict[str, Any]:
    """Read-only local aggregation of the 14m ranked ledger for the desktop review dashboard.

    Strictly read-only (opens SQLite in `mode=ro` URI mode, never creates files, 0 network calls).
    Returns an empty dashboard gracefully when the database does not exist or has no rows.
    """
    target_db = Path(db_path) if db_path is not None else default_ledger_db_path()
    if not target_db.is_file():
        return _empty_ledger_dashboard()

    try:
        uri = f'file:{target_db.resolve().as_posix()}?mode=ro'
        conn = sqlite3.connect(uri, uri=True, timeout=3.0)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error:
        return _empty_ledger_dashboard()

    try:
        with contextlib.closing(conn):
            cols = {r[1] for r in conn.execute('PRAGMA table_info(ranked_matchups)').fetchall()}
            ver_col = 'role_algo_version' if 'role_algo_version' in cols else '1 AS role_algo_version'
            if puuid:
                cur = conn.execute(
                    f"""
                    SELECT game_id, puuid, queue_id, game_creation, game_duration, patch,
                           my_champion_id, my_lane, enemy_champion_id, win,
                           gold_diff_14, cs_diff_14, xp_diff_14,
                           kills_14, deaths_14, assists_14, enemy_deaths_14,
                           lane_score_14, metric_source, {ver_col}
                    FROM ranked_matchups
                    WHERE puuid = ?
                    ORDER BY game_creation DESC, game_id DESC
                    """,
                    (str(puuid).strip(),),
                )
            else:
                cur = conn.execute(
                    f"""
                    SELECT game_id, puuid, queue_id, game_creation, game_duration, patch,
                           my_champion_id, my_lane, enemy_champion_id, win,
                           gold_diff_14, cs_diff_14, xp_diff_14,
                           kills_14, deaths_14, assists_14, enemy_deaths_14,
                           lane_score_14, metric_source, {ver_col}
                    FROM ranked_matchups
                    ORDER BY game_creation DESC, game_id DESC
                    """
                )
            rows = [dict(r) for r in cur.fetchall()]
    except sqlite3.Error:
        return _empty_ledger_dashboard()

    if not rows:
        return _empty_ledger_dashboard()

    names = _ledger_champion_names()

    def _cname(cid: int) -> str:
        return names.get(int(cid)) or f'英雄 #{int(cid)}'

    total_games = len(rows)
    wins = sum(1 for r in rows if int(r.get('win') or 0) == 1)
    losses = total_games - wins
    avg_gold_14 = int(round(sum(float(r.get('gold_diff_14') or 0.0) for r in rows) / total_games))
    avg_cs_14 = round(sum(float(r.get('cs_diff_14') or 0.0) for r in rows) / total_games, 1)

    tl_rows = [r for r in rows if str(r.get('metric_source') or '') == METRIC_TIMELINE_FRAMES_14]
    kd_pool = tl_rows if tl_rows else rows
    kd_denom = max(1, len(kd_pool))
    total_kills_14 = sum(int(r.get('kills_14') or 0) for r in kd_pool)
    total_deaths_14 = sum(int(r.get('deaths_14') or 0) for r in kd_pool)
    total_enemy_deaths_14 = sum(int(r.get('enemy_deaths_14') or 0) for r in kd_pool)

    rec_limit = max(1, int(limit_recent))
    recent_matches: list[dict[str, Any]] = []
    for r in rows[:rec_limit]:
        lane = normalize_lane(r.get('my_lane')) or str(r.get('my_lane') or '')
        my_cid = int(r['my_champion_id'])
        en_cid = int(r['enemy_champion_id'])
        recent_matches.append({
            'gameId': int(r['game_id']),
            'win': int(r.get('win') or 0) == 1,
            'myChampionId': my_cid,
            'myChampionName': _cname(my_cid),
            'enemyChampionId': en_cid,
            'enemyChampionName': _cname(en_cid),
            'lane': lane,
            'laneLabel': LANE_FULL_LABELS_ZH.get(lane, lane),
            'goldDiff14': int(round(float(r.get('gold_diff_14') or 0.0))),
            'csDiff14': round(float(r.get('cs_diff_14') or 0.0), 1),
            'kills14': int(r.get('kills_14') or 0),
            'deaths14': int(r.get('deaths_14') or 0),
            'enemyDeaths14': int(r.get('enemy_deaths_14') or 0),
            'laneScore14': round(float(r.get('lane_score_14') or 0.0), 2),
            'gameCreation': int(r.get('game_creation') or 0),
        })

    # Enemy matchup aggregation for Nemesis Top 5 & Prey Top 5:
    # Strictly group by (enemy_champion_id, my_lane) and exclude unverified legacy rows
    # (`role_algo_version < ROLE_ALGO_VERSION`) from strong nemesis/prey prompts.
    by_enemy_lane: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for r in rows:
        if int(r.get('role_algo_version') or ROLE_ALGO_VERSION) < ROLE_ALGO_VERSION:
            continue
        eid = int(r['enemy_champion_id'])
        ln = normalize_lane(r.get('my_lane')) or str(r.get('my_lane') or '')
        by_enemy_lane.setdefault((eid, ln), []).append(r)

    enemy_summaries: list[dict[str, Any]] = []
    for (eid, lane_key), erows in by_enemy_lane.items():
        g = len(erows)
        w = sum(1 for r in erows if int(r.get('win') or 0) == 1)
        egold = int(round(sum(float(r.get('gold_diff_14') or 0.0) for r in erows) / g))
        ecs = round(sum(float(r.get('cs_diff_14') or 0.0) for r in erows) / g, 1)
        escore = round(sum(float(r.get('lane_score_14') or 0.0) for r in erows) / g, 2)
        enemy_summaries.append({
            'championId': eid,
            'championName': _cname(eid),
            'lane': lane_key,
            'laneLabel': LANE_FULL_LABELS_ZH.get(lane_key, lane_key),
            'games': g,
            'wins': w,
            'losses': g - w,
            'winRate': round(w / g, 4),
            'avgGoldDiff14': egold,
            'avgCsDiff14': ecs,
            'laneScore14': escore,
        })

    nemesis_pool = [
        item for item in enemy_summaries
        if item['avgGoldDiff14'] < 0 or (item['avgGoldDiff14'] == 0 and item['laneScore14'] < 0.0)
    ]
    nemesis_pool.sort(key=lambda x: (x['avgGoldDiff14'], x['laneScore14'], -x['games'], x['championId']))
    nemesis_top5 = nemesis_pool[:5]

    prey_pool = [
        item for item in enemy_summaries
        if item['avgGoldDiff14'] > 0 or (item['avgGoldDiff14'] == 0 and item['laneScore14'] > 0.0)
    ]
    prey_pool.sort(key=lambda x: (-x['avgGoldDiff14'], -x['laneScore14'], -x['games'], x['championId']))
    prey_top5 = prey_pool[:5]

    # 5-lane breakdown (top / jungle / middle / bottom / utility)
    by_lane: dict[str, list[dict[str, Any]]] = {lane: [] for lane in CANONICAL_LANES}
    for r in rows:
        ln = normalize_lane(r.get('my_lane'))
        if ln in by_lane:
            by_lane[ln].append(r)

    lane_breakdown: list[dict[str, Any]] = []
    for lane in CANONICAL_LANES:
        lrows = by_lane[lane]
        lg = len(lrows)
        if lg == 0:
            lane_breakdown.append({
                'lane': lane,
                'laneLabel': LANE_FULL_LABELS_ZH.get(lane, lane),
                'shortLabel': LANE_LABELS_ZH.get(lane, lane),
                'games': 0,
                'wins': 0,
                'losses': 0,
                'winRate': 0.0,
                'avgGoldDiff14': 0,
                'avgCsDiff14': 0.0,
                'laneScore14': 0.0,
            })
            continue
        lw = sum(1 for r in lrows if int(r.get('win') or 0) == 1)
        lgold = int(round(sum(float(r.get('gold_diff_14') or 0.0) for r in lrows) / lg))
        lcs = round(sum(float(r.get('cs_diff_14') or 0.0) for r in lrows) / lg, 1)
        lscore = round(sum(float(r.get('lane_score_14') or 0.0) for r in lrows) / lg, 2)
        lane_breakdown.append({
            'lane': lane,
            'laneLabel': LANE_FULL_LABELS_ZH.get(lane, lane),
            'shortLabel': LANE_LABELS_ZH.get(lane, lane),
            'games': lg,
            'wins': lw,
            'losses': lg - lw,
            'winRate': round(lw / lg, 4),
            'avgGoldDiff14': lgold,
            'avgCsDiff14': lcs,
            'laneScore14': lscore,
        })

    return {
        'ready': True,
        'empty': False,
        'overview': {
            'totalGames': total_games,
            'wins': wins,
            'losses': losses,
            'winRate': round(wins / total_games, 4),
            'avgGoldDiff14': avg_gold_14,
            'avgCsDiff14': avg_cs_14,
            'avgKills14': round(total_kills_14 / kd_denom, 1),
            'avgDeaths14': round(total_deaths_14 / kd_denom, 1),
            'avgEnemyDeaths14': round(total_enemy_deaths_14 / kd_denom, 1),
            'totalKills14': total_kills_14,
            'totalDeaths14': total_deaths_14,
            'timelineGames': len(tl_rows),
            'hasTimelineKd': len(tl_rows) > 0,
        },
        'recentMatches': recent_matches,
        'nemesisTop5': nemesis_top5,
        'preyTop5': prey_top5,
        'laneBreakdown': lane_breakdown,
    }


__all__ = [
    'ALLOWED_WRITE_PHASES',
    'DEFAULT_MIN_GAMES',
    'DEFAULT_WINDOW_GAMES',
    'ENDGAME_SYNC_PHASES',
    'IDLE_BACKFILL_PHASES',
    'METRIC_FULL_GAME_FALLBACK',
    'METRIC_TIMELINE_DELTAS_14',
    'METRIC_TIMELINE_FRAMES_14',
    'ROLE_ALGO_VERSION',
    'SMITE_SPELL_ID',
    'SUPPORT_ITEM_IDS',
    'RankedLedgerService',
    'RankedLedgerStore',
    'compute_lane_score_14',
    'default_ledger_db_path',
    'extract_laning_14m_record',
    'is_backfill_phase_allowed',
    'is_endgame_phase',
    'is_write_phase_allowed',
    'normalize_participant_lane',
    'solve_match_roles',
    'solve_team_roles',
    'summarize_ledger_dashboard',
]
