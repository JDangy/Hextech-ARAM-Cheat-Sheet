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

METRIC_CONFIDENCE_WEIGHTS: dict[str, float] = {
    METRIC_TIMELINE_FRAMES_14: 1.00,
    METRIC_TIMELINE_DELTAS_14: 0.85,
    METRIC_FULL_GAME_FALLBACK: 0.45,
}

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


def normalize_participant_lane(participant: dict[str, Any] | None) -> str | None:
    """Normalize a match participant's position from individualPosition / teamPosition / timeline."""
    if not isinstance(participant, dict):
        return None
    for field in ('individualPosition', 'teamPosition', 'selectedPosition', 'assignedPosition'):
        lane = normalize_lane(participant.get(field))
        if lane in CANONICAL_LANES:
            return lane
    tl = participant.get('timeline') if isinstance(participant.get('timeline'), dict) else {}
    raw_lane = str(tl.get('lane') or participant.get('lane') or '').strip().upper()
    raw_role = str(tl.get('role') or participant.get('role') or '').strip().upper()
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
    if raw_role in ('SUPPORT', 'DUO_SUPPORT', 'UTILITY'):
        return 'utility'
    return None


def _find_my_participant(game: dict[str, Any], puuid: str) -> dict[str, Any] | None:
    participants = game.get('participants')
    if not isinstance(participants, list) or not participants:
        return None
    for p in participants:
        if isinstance(p, dict) and p.get('puuid') == puuid:
            return p
    identities = game.get('participantIdentities')
    target_pid = None
    if isinstance(identities, list):
        for ident in identities:
            if not isinstance(ident, dict):
                continue
            player = ident.get('player') if isinstance(ident.get('player'), dict) else {}
            if player.get('puuid') == puuid:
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
) -> dict[str, Any] | None:
    """Find the enemy participant on the opposite team sharing `my_lane`."""
    my_team = my_part.get('teamId')
    my_pid = my_part.get('participantId')
    candidates: list[dict[str, Any]] = []
    for p in participants:
        if not isinstance(p, dict):
            continue
        if p is my_part or (my_pid is not None and p.get('participantId') == my_pid):
            continue
        if my_team is not None and p.get('teamId') == my_team:
            continue
        if normalize_participant_lane(p) == my_lane:
            candidates.append(p)
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        # Prefer exact individualPosition/teamPosition match over coarse timeline lane.
        exact = [
            c for c in candidates
            if normalize_lane(c.get('individualPosition')) == my_lane
            or normalize_lane(c.get('teamPosition')) == my_lane
        ]
        if len(exact) == 1:
            return exact[0]
        return candidates[0]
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
    """L1: Extract exact 14:00 (turret plate drop) frame diffs & <= 840000ms kill events."""
    if not isinstance(timeline, dict) or my_pid is None or enemy_pid is None:
        return None
    frames = timeline.get('frames')
    if not isinstance(frames, list) or len(frames) < 2:
        return None

    target_frame = frames[min(14, len(frames) - 1)]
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
    my_stats = my_part.get('stats') if isinstance(my_part.get('stats'), dict) else {}
    en_stats = en_part.get('stats') if isinstance(en_part.get('stats'), dict) else {}
    my_gold = _finite_float(my_stats.get('goldEarned'))
    en_gold = _finite_float(en_stats.get('goldEarned'))
    if my_gold is None or en_gold is None:
        return None
    dur_min = max(1.0, float(game_duration) / 60.0)
    scale_14 = min(14.0, dur_min) / dur_min

    gold_diff = round((my_gold - en_gold) * scale_14, 1)
    my_cs = (_finite_float(my_stats.get('totalMinionsKilled')) or 0.0) + (_finite_float(my_stats.get('neutralMinionsKilled')) or 0.0)
    en_cs = (_finite_float(en_stats.get('totalMinionsKilled')) or 0.0) + (_finite_float(en_stats.get('neutralMinionsKilled')) or 0.0)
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


def extract_laning_14m_record(
    game: dict[str, Any] | None,
    puuid: str,
    timeline: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Extract one normalized first-14-minute ranked lane-matchup record from LCU game + timeline."""
    if not isinstance(game, dict) or not is_valid_puuid(puuid):
        return None
    game_id = _positive_int(game.get('gameId'))
    queue_id = _positive_int(game.get('queueId'))
    if not game_id or queue_id not in RANKED_QUEUES:
        return None
    duration = _positive_int(game.get('gameDuration'))
    if not duration or duration < REMAKE_MIN_DURATION_SEC:
        return None

    my_part = _find_my_participant(game, puuid)
    if not isinstance(my_part, dict):
        return None
    my_stats = my_part.get('stats') if isinstance(my_part.get('stats'), dict) else {}
    if my_stats.get('gameEndedInEarlySurrender') is True:
        return None
    win = my_stats.get('win')
    if not isinstance(win, bool):
        return None

    my_champ_id = _positive_int(my_part.get('championId'))
    my_lane = normalize_participant_lane(my_part)
    if not my_champ_id or not my_lane:
        return None

    participants = [p for p in (game.get('participants') or ()) if isinstance(p, dict)]
    enemy_part = _pair_enemy_opponent(participants, my_part, my_lane)
    if not isinstance(enemy_part, dict):
        return None
    enemy_champ_id = _positive_int(enemy_part.get('championId'))
    if not enemy_champ_id:
        return None

    my_pid = _positive_int(my_part.get('participantId'))
    en_pid = _positive_int(enemy_part.get('participantId'))

    metrics = (
        _extract_l1_timeline_frames(timeline, my_pid, en_pid)
        or _extract_l2_timeline_deltas(my_part, enemy_part)
        or _extract_l3_full_game_fallback(my_part, enemy_part, duration)
    )
    if metrics is None:
        return None

    raw_creation = game.get('gameCreation')
    game_creation = int(raw_creation) if isinstance(raw_creation, (int, float)) and raw_creation > 0 else 0

    return {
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
    }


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
    def _migrate_composite_pk(conn: sqlite3.Connection) -> None:
        """Losslessly upgrade legacy single-PK `ranked_matchups(game_id)` to `PRIMARY KEY (game_id, puuid)`."""
        cols = conn.execute('PRAGMA table_info(ranked_matchups)').fetchall()
        if not cols:
            return
        pk_cols = [row[1] for row in sorted((r for r in cols if r[5] > 0), key=lambda r: r[5])]
        if pk_cols == ['game_id', 'puuid']:
            return
        if pk_cols != ['game_id']:
            return
        conn.execute('BEGIN IMMEDIATE')
        try:
            conn.execute('DROP TABLE IF EXISTS ranked_matchups_v2')
            conn.execute(
                _SCHEMA_TABLE_SQL.replace(
                    'CREATE TABLE IF NOT EXISTS ranked_matchups',
                    'CREATE TABLE ranked_matchups_v2',
                    1,
                )
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO ranked_matchups_v2 (
                    game_id, puuid, queue_id, game_creation, game_duration, patch,
                    my_champion_id, my_lane, enemy_champion_id, win,
                    gold_diff_14, cs_diff_14, xp_diff_14,
                    kills_14, deaths_14, assists_14, enemy_deaths_14,
                    lane_score_14, metric_source, created_at
                )
                SELECT
                    game_id, puuid, queue_id, game_creation, game_duration, patch,
                    my_champion_id, my_lane, enemy_champion_id, win,
                    gold_diff_14, cs_diff_14, xp_diff_14,
                    kills_14, deaths_14, assists_14, enemy_deaths_14,
                    lane_score_14, metric_source, created_at
                FROM ranked_matchups
                """
            )
            conn.execute('DROP TABLE ranked_matchups')
            conn.execute('ALTER TABLE ranked_matchups_v2 RENAME TO ranked_matchups')
            for stmt in _SCHEMA_INDEX_STMTS:
                conn.execute(stmt)
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def _connect(self, *, allow_migrate: bool = False) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA busy_timeout=5000')
        conn.execute('PRAGMA synchronous=NORMAL')
        if not self._initialized:
            conn.executescript(_SCHEMA_SQL)
            self._initialized = True
        if allow_migrate and not self._migrated:
            self._migrate_composite_pk(conn)
            self._migrated = True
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
                conn.execute(
                    'INSERT OR REPLACE INTO ledger_meta (key, value) VALUES (?, ?)',
                    (str(key), str(value)),
                )
                conn.commit()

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

    def upsert_record(self, record: dict[str, Any], *, phase: str | None = None, enforce_phase: bool = False) -> bool:
        """Insert a single record with `(game_id, puuid)` composite PRIMARY KEY deduplication.

        Returns True if newly inserted, False if duplicate or phase-rejected.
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
        """Batch-insert records with `INSERT OR IGNORE` deduplication on `(game_id, puuid)`."""
        if enforce_phase and not is_write_phase_allowed(phase):
            return 0
        if not records:
            return 0
        now_ms = int(time.time() * 1000)
        inserted = 0
        with self._lock:
            with contextlib.closing(self._connect(allow_migrate=True)) as conn:
                conn.execute('BEGIN IMMEDIATE')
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
                        cur = conn.execute(
                            """
                            INSERT OR IGNORE INTO ranked_matchups (
                                game_id, puuid, queue_id, game_creation, game_duration, patch,
                                my_champion_id, my_lane, enemy_champion_id, win,
                                gold_diff_14, cs_diff_14, xp_diff_14,
                                kills_14, deaths_14, assists_14, enemy_deaths_14,
                                lane_score_14, metric_source, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                cur = conn.execute(
                    """
                    SELECT game_id, puuid, queue_id, game_creation, game_duration, patch,
                           my_champion_id, my_lane, enemy_champion_id, win,
                           gold_diff_14, cs_diff_14, xp_diff_14,
                           kills_14, deaths_14, assists_14, enemy_deaths_14,
                           lane_score_14, metric_source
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

    def _lcu_client(self) -> Any:
        if self._client is None:
            from ranked_stats import LocalRankedClient
            self._client = LocalRankedClient()
        return self._client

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
        with self._lock:
            if self._local_puuid != puuid:
                self._local_puuid = puuid
                self._cache_loaded = False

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
        """Non-blocking read-only probe for local player's PUUID when not yet known (never during InProgress)."""
        with self._lock:
            if is_valid_puuid(self._local_puuid):
                return self._local_puuid
            if self._current_phase in ('InProgress', 'GameStart'):
                return None
            if not self.store.db_path.is_file():
                # No local ledger rows exist yet; cold-start backfill in Lobby/None will populate DB & PUUID.
                return None
            now = self._clock()
            if self._in_flight or now - self._puuid_probed_at < min_interval:
                return None
            self._in_flight = True
            self._puuid_probed_at = now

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
                if puuid:
                    self._local_puuid = puuid
                    self._cache_loaded = False

        self._get_executor().submit(_probe)
        return None

    def _load_cursor(self, puuid: str) -> dict[str, Any]:
        raw = self.store.get_meta(f'backfill_cursor:{puuid}', '')
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return {
                        'nextBegIndex': max(0, int(parsed.get('nextBegIndex') or 0)),
                        'rankedScanned': max(0, int(parsed.get('rankedScanned') or 0)),
                        'completed': bool(parsed.get('completed')),
                    }
            except (ValueError, TypeError):
                pass
        return {'nextBegIndex': 0, 'rankedScanned': 0, 'completed': False}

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

    def _fetch_detail_safe(self, client: Any, gid: int) -> tuple[str, dict[str, Any] | None]:
        """Returns ('ok', dict), ('not_found', None), or ('abort', None) on 429/transport error."""
        if _client_in_backoff(client):
            return 'abort', None
        if _has_real_attr(client, 'fetch_game_detail_with_status'):
            status, detail = client.fetch_game_detail_with_status(gid)
            if status == 200 and isinstance(detail, dict):
                return 'ok', detail
            if status in (429, 0) or _client_in_backoff(client):
                return 'abort', None
            return 'not_found', None
        detail = client.fetch_game_detail(gid)
        if _client_in_backoff(client):
            return 'abort', None
        return ('ok', detail) if isinstance(detail, dict) else ('not_found', None)

    def _fetch_timeline_safe(self, client: Any, gid: int) -> tuple[str, dict[str, Any] | None]:
        """Returns ('ok', dict), ('not_found', None) for explicit 404, or ('abort', None) on 429/transport error."""
        if _client_in_backoff(client):
            return 'abort', None
        if _has_real_attr(client, 'fetch_game_timeline_with_status'):
            status, tl = client.fetch_game_timeline_with_status(gid)
            if status == 200 and isinstance(tl, dict):
                return 'ok', tl
            if status == 404:
                return 'not_found', None
            if status in (429, 0) or _client_in_backoff(client):
                return 'abort', None
            return 'not_found', None
        tl = client.fetch_game_timeline(gid)
        if _client_in_backoff(client):
            return 'abort', None
        return ('ok', tl) if isinstance(tl, dict) else ('not_found', None)

    def _sync_worker(self, *, mode: str, max_games: int) -> int:
        """Background sync worker; re-verifies phase, backoff, and cleared_at_ms before EVERY LCU call & SQLite write."""
        inserted = 0
        try:
            with self._lock:
                phase_now = self._current_phase
            if mode == 'backfill' and not is_backfill_phase_allowed(phase_now):
                return 0
            if mode == 'endgame' and not is_endgame_phase(phase_now):
                return 0
            if not is_write_phase_allowed(phase_now):
                return 0

            client = self._lcu_client()
            if _client_in_backoff(client):
                return 0

            puuid = self.local_puuid()
            if not is_valid_puuid(puuid):
                summ = client.fetch_current_summoner()
                if isinstance(summ, dict) and is_valid_puuid(summ.get('puuid')):
                    puuid = str(summ['puuid']).strip()
                    with self._lock:
                        self._local_puuid = puuid
            if not is_valid_puuid(puuid):
                return 0

            if not is_write_phase_allowed(self.current_phase()) or _client_in_backoff(client):
                return 0

            cleared_at_ms = self.store.get_cleared_at_ms()
            existing = self.store.existing_game_ids(puuid)
            new_records: list[dict[str, Any]] = []

            if mode == 'endgame':
                raw_hist = client.fetch_match_history_raw(puuid, beg_index=0, end_index=max(0, max_games - 1))
                games_list = self._extract_games_page(raw_hist)
                for raw_game in games_list:
                    if not is_write_phase_allowed(self.current_phase()) or _client_in_backoff(client):
                        break
                    gid = _positive_int(raw_game.get('gameId'))
                    qid = _positive_int(raw_game.get('queueId'))
                    dur = _positive_int(raw_game.get('gameDuration'))
                    gc = int(raw_game.get('gameCreation') or 0)
                    if cleared_at_ms > 0 and gc <= cleared_at_ms:
                        break
                    if not gid or gid in existing or qid not in RANKED_QUEUES or not dur or dur < REMAKE_MIN_DURATION_SEC:
                        continue

                    game_obj = raw_game
                    parts = game_obj.get('participants')
                    if not isinstance(parts, list) or len(parts) < 2:
                        d_state, detail = self._fetch_detail_safe(client, gid)
                        if d_state == 'abort':
                            break
                        if d_state == 'ok' and detail is not None:
                            game_obj = detail

                    if not is_write_phase_allowed(self.current_phase()) or _client_in_backoff(client):
                        break
                    t_state, timeline = self._fetch_timeline_safe(client, gid)
                    if t_state == 'abort':
                        break
                    rec = extract_laning_14m_record(game_obj, puuid, timeline=timeline)
                    if rec is not None:
                        new_records.append(rec)
                        existing.add(gid)
                        break
            else:
                # Progressive paginated idle-lobby backfill (up to 80 ranked games, <= 10 new games/round).
                cursor = self._load_cursor(puuid)
                target_ranked = max(1, int(max_games))
                batch_limit = max(1, int(self.backfill_batch_size))
                beg_index = 0 if cursor['completed'] else int(cursor['nextBegIndex'])
                ranked_scanned = 0 if cursor['completed'] else int(cursor['rankedScanned'])
                refresh_only = bool(cursor['completed'])
                max_pages = 1 if refresh_only else 12
                ingested_this_round = 0
                aborted = False
                reached_end = False

                for _page in range(max_pages):
                    if not is_write_phase_allowed(self.current_phase()) or _client_in_backoff(client):
                        aborted = True
                        break
                    if not refresh_only and ranked_scanned >= target_ranked:
                        reached_end = True
                        break
                    if ingested_this_round >= batch_limit:
                        break

                    end_idx = beg_index + DEFAULT_PAGE_SIZE - 1
                    raw_hist = client.fetch_match_history_raw(puuid, beg_index=beg_index, end_index=end_idx)
                    if _client_in_backoff(client):
                        aborted = True
                        break
                    games_list = self._extract_games_page(raw_hist)
                    if not games_list:
                        reached_end = True
                        break

                    page_finished = True
                    hit_cleared_cutoff = False
                    consumed_in_page = 0
                    for idx_in_page, raw_game in enumerate(games_list):
                        if not is_write_phase_allowed(self.current_phase()) or _client_in_backoff(client):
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

                        if gid not in existing and ingested_this_round >= batch_limit:
                            page_finished = False
                            break

                        ranked_idx = ranked_scanned
                        ranked_scanned += 1
                        if not refresh_only and ranked_idx >= target_ranked:
                            reached_end = True
                            consumed_in_page = idx_in_page + 1
                            break
                        if gid in existing:
                            consumed_in_page = idx_in_page + 1
                            continue

                        # Polite spacing between LCU game detail/timeline fetches.
                        if ingested_this_round > 0 and self.polite_delay_range[1] > 0:
                            lo, hi = self.polite_delay_range
                            self._sleep(random.uniform(lo, hi) if hi > lo else lo)
                            if not is_write_phase_allowed(self.current_phase()) or _client_in_backoff(client):
                                aborted = True
                                page_finished = False
                                ranked_scanned -= 1
                                break

                        game_obj = raw_game
                        parts = game_obj.get('participants')
                        if not isinstance(parts, list) or len(parts) < 2:
                            d_state, detail = self._fetch_detail_safe(client, gid)
                            if d_state == 'abort':
                                aborted = True
                                page_finished = False
                                ranked_scanned -= 1
                                break
                            if d_state == 'ok' and detail is not None:
                                game_obj = detail

                        # Tiered Timeline strategy: recent 30 ranked games fetch L1 timeline; 31..80 use L2 deltas directly.
                        need_timeline = refresh_only or (ranked_idx < self.timeline_recent_limit)
                        timeline = None
                        if need_timeline:
                            if not is_write_phase_allowed(self.current_phase()) or _client_in_backoff(client):
                                aborted = True
                                page_finished = False
                                ranked_scanned -= 1
                                break
                            t_state, timeline = self._fetch_timeline_safe(client, gid)
                            if t_state == 'abort':
                                aborted = True
                                page_finished = False
                                ranked_scanned -= 1
                                break

                        rec = extract_laning_14m_record(game_obj, puuid, timeline=timeline)
                        consumed_in_page = idx_in_page + 1
                        if rec is not None:
                            new_records.append(rec)
                            existing.add(gid)
                            ingested_this_round += 1

                    if aborted:
                        break
                    beg_index += consumed_in_page
                    if hit_cleared_cutoff or reached_end or (page_finished and len(games_list) < DEFAULT_PAGE_SIZE):
                        reached_end = True
                        break
                    if not page_finished:
                        break

                # Final strict phase gate right before touching SQLite on disk!
                final_phase = self.current_phase()
                if new_records and is_write_phase_allowed(final_phase):
                    inserted = self.store.upsert_records(new_records, phase=final_phase, enforce_phase=True)
                    with self._lock:
                        self._reload_cache_locked(puuid)

                if not refresh_only and not aborted and is_write_phase_allowed(self.current_phase()):
                    completed_now = reached_end or (ranked_scanned >= target_ranked)
                    cursor = {
                        'nextBegIndex': 0 if completed_now else beg_index,
                        'rankedScanned': min(target_ranked, ranked_scanned),
                        'completed': completed_now,
                    }
                    if new_records or self.store.db_path.is_file():
                        self._save_cursor(puuid, cursor)
                return inserted

            # Final strict phase gate right before touching SQLite on disk! (endgame branch)
            final_phase = self.current_phase()
            if new_records and is_write_phase_allowed(final_phase):
                inserted = self.store.upsert_records(new_records, phase=final_phase, enforce_phase=True)
                with self._lock:
                    self._reload_cache_locked(puuid)
            return inserted
        finally:
            with self._lock:
                self._in_flight = False
                if mode == 'endgame':
                    self._endgame_last_at = self._clock()
                    if inserted > 0 or self._endgame_attempts >= self.endgame_max_attempts:
                        self._endgame_synced = True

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
            if puuid:
                cur = conn.execute(
                    """
                    SELECT game_id, puuid, queue_id, game_creation, game_duration, patch,
                           my_champion_id, my_lane, enemy_champion_id, win,
                           gold_diff_14, cs_diff_14, xp_diff_14,
                           kills_14, deaths_14, assists_14, enemy_deaths_14,
                           lane_score_14, metric_source
                    FROM ranked_matchups
                    WHERE puuid = ?
                    ORDER BY game_creation DESC, game_id DESC
                    """,
                    (str(puuid).strip(),),
                )
            else:
                cur = conn.execute(
                    """
                    SELECT game_id, puuid, queue_id, game_creation, game_duration, patch,
                           my_champion_id, my_lane, enemy_champion_id, win,
                           gold_diff_14, cs_diff_14, xp_diff_14,
                           kills_14, deaths_14, assists_14, enemy_deaths_14,
                           lane_score_14, metric_source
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

    # Enemy matchup aggregation for Nemesis Top 5 & Prey Top 5
    by_enemy: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        eid = int(r['enemy_champion_id'])
        by_enemy.setdefault(eid, []).append(r)

    enemy_summaries: list[dict[str, Any]] = []
    for eid, erows in by_enemy.items():
        g = len(erows)
        w = sum(1 for r in erows if int(r.get('win') or 0) == 1)
        lane_counts: dict[str, int] = {}
        for r in erows:
            ln = normalize_lane(r.get('my_lane')) or str(r.get('my_lane') or '')
            if ln:
                lane_counts[ln] = lane_counts.get(ln, 0) + 1
        top_lane = max(lane_counts.items(), key=lambda kv: (kv[1], kv[0]))[0] if lane_counts else ''
        egold = int(round(sum(float(r.get('gold_diff_14') or 0.0) for r in erows) / g))
        ecs = round(sum(float(r.get('cs_diff_14') or 0.0) for r in erows) / g, 1)
        escore = round(sum(float(r.get('lane_score_14') or 0.0) for r in erows) / g, 2)
        enemy_summaries.append({
            'championId': eid,
            'championName': _cname(eid),
            'lane': top_lane,
            'laneLabel': LANE_FULL_LABELS_ZH.get(top_lane, top_lane),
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
    'RankedLedgerService',
    'RankedLedgerStore',
    'compute_lane_score_14',
    'default_ledger_db_path',
    'extract_laning_14m_record',
    'is_backfill_phase_allowed',
    'is_endgame_phase',
    'is_write_phase_allowed',
    'normalize_participant_lane',
    'summarize_ledger_dashboard',
]
