"""Enemy jungler pathing & early gank preference analyzer (CN SGP SUMMARY + single-target DETAILS).

Design & safety contract:
  1. Single-target only: strictly identifies the single enemy jungler (authoritative `jungle`
     position first, Smite spell fallback) and fetches `DETAILS` ONLY for that 1 player.
  2. Restrained 3-wave slow progressive fetch up to 30 pure-ranked jungle games:
       - Layer 1 (instant, 0 DETAILS): summary challenges -> style / invade / objective bias.
       - Layer 2 (background single-worker, 280ms spacing, match_id LRU 256 cache):
           Wave 1 (1-8) -> Wave 2 (9-20) -> Wave 3 (21-30).
       - Circuit breaker: immediately halts on HTTP 429 or 3 consecutive 5xx/network errors,
         retaining all collected samples as `status='partial'`.
       - Cancellation: `cancel_event` immediately aborts background fetches on match reset.
  3. Autofill guard: <3 pure-ranked jungle games within 50 games -> `status='insufficient'`
     with ZERO `DETAILS` requests.
  4. Mandatory sample disclosure: every status (`loading_details`, `ready`, `partial`,
     `insufficient`) explicitly formats the exact reference game count in player-facing text.
  5. Zero secret/PII leakage: desensitized 1-line summary log never prints token, Authorization,
     PUUID, or summoner name.
"""
from __future__ import annotations

from collections import Counter, OrderedDict
import math
import threading
import time
from typing import Any, Callable

from ranked_counter import RANKED_QUEUES
from ranked_counter_data import normalize_lane
from ranked_sgp import (
    DEFAULT_SGP_COUNT,
    REMAKE_MIN_DURATION_SEC,
    _extract_match_id_int,
    _extract_sgp_lane,
    _extract_sgp_participant,
    _nonneg_int,
    _norm_puuid,
    _positive_int,
    _timestamp_ms,
    _valid_float,
    sgp_host_for_platform,
)
from ranked_stats import is_valid_puuid

MAX_SCOUT_GAMES = 30
MIN_JUNGLE_SAMPLES = 3
MIN_SAME_SIDE_SAMPLES = 5
MIN_SAME_CHAMP_SAMPLES = 5
WAVE_CHECKPOINTS: tuple[int, ...] = (8, 20, 30)
DEFAULT_DETAILS_INTERVAL_SEC = 0.28
DEFAULT_DETAILS_LRU_MAX = 256
MAX_CONSECUTIVE_ERRORS = 3

EARLY_GANK_START_MS = 95_000
EARLY_GANK_END_MS = 270_000

# Summoner's Rift reference coordinates (0..14870 x 0..14980).
BLUE_FOUNTAIN = (400.0, 400.0)
RED_FOUNTAIN = (14300.0, 14300.0)
FOUNTAIN_AFK_RADIUS = 1800.0

BLUE_RED_BUFF = (7772.0, 4028.0)   # Blue bottom half (y - x < 0)
BLUE_BLUE_BUFF = (3821.0, 7901.0)  # Blue top half (y - x > 0)
RED_BLUE_BUFF = (11031.0, 6990.0)  # Red bottom half (y - x < 0)
RED_RED_BUFF = (7066.0, 10837.0)   # Red top half (y - x > 0)

# River diagonal x + y ~= 14800 separates Blue half (<14800) from Red half (>14800).
RIVER_DIAGONAL_SUM = 14800.0
EARLY_INVADE_MARGIN = 1000.0

_GANK_LANE_SHORT_ZH: dict[str, str] = {
    'top': '上',
    'mid': '中',
    'bot': '下',
    'jungle_river': '野区河道',
}


def _has_smite(player: dict[str, Any] | None, live_row: dict[str, Any] | None = None) -> bool:
    """Return True if player carries Smite (spellId 11 or Smite/惩戒 in live summonerSpells)."""
    if isinstance(player, dict):
        for key in ('spell1Id', 'spell2Id'):
            if _positive_int(player.get(key)) == 11:
                return True
        spells = player.get('summonerSpells')
        if _live_spells_have_smite(spells):
            return True
    if isinstance(live_row, dict):
        if _live_spells_have_smite(live_row.get('summonerSpells')):
            return True
    return False


def _live_spells_have_smite(spells: Any) -> bool:
    if not isinstance(spells, dict):
        return False
    for slot in ('summonerSpellOne', 'summonerSpellTwo'):
        entry = spells.get(slot)
        if not isinstance(entry, dict):
            continue
        for field in ('rawDisplayName', 'displayName', 'rawDescription'):
            txt = str(entry.get(field) or '')
            if not txt:
                continue
            low = txt.lower()
            if 'smite' in low or '惩戒' in txt:
                return True
    return False


def _champion_display_name(champion_id: int | None) -> str:
    if type(champion_id) is not int or champion_id <= 0:
        return '打野'
    try:
        from ranked_matchup_overlay import _champion_name
        name = _champion_name(champion_id)
        if name and not name.startswith('#'):
            return name
    except Exception:
        pass
    return f'#{champion_id}'


def _resolve_sides(
    team_one: list[dict[str, Any]],
    team_two: list[dict[str, Any]],
    *,
    my_champion_id: int | None = None,
    my_team: str | None = None,
) -> tuple[str | None, list[dict[str, Any]]]:
    """Return `(enemy_team_side, enemy_players)` where `enemy_team_side` is `'blue'` or `'red'`."""
    t1 = [p for p in (team_one or ()) if isinstance(p, dict)]
    t2 = [p for p in (team_two or ()) if isinstance(p, dict)]
    if not t1 and not t2:
        return None, []

    my_side: str | None = None
    if isinstance(my_team, str) and my_team.strip():
        mt = my_team.strip().upper()
        if mt in ('TEAMONE', 'ORDER', 'BLUE', '100'):
            my_side = 'teamOne'
        elif mt in ('TEAMTWO', 'CHAOS', 'RED', '200'):
            my_side = 'teamTwo'

    if my_side is None:
        if any(p.get('isSelf') is True for p in t1):
            my_side = 'teamOne'
        elif any(p.get('isSelf') is True for p in t2):
            my_side = 'teamTwo'

    if my_side is None and type(my_champion_id) is int and my_champion_id > 0:
        in_t1 = any(p.get('championId') == my_champion_id for p in t1)
        in_t2 = any(p.get('championId') == my_champion_id for p in t2)
        if in_t1 and not in_t2:
            my_side = 'teamOne'
        elif in_t2 and not in_t1:
            my_side = 'teamTwo'

    if my_side == 'teamOne':
        return ('red', t2) if t2 else (None, [])
    if my_side == 'teamTwo':
        return ('blue', t1) if t1 else (None, [])
    return None, []


def identify_enemy_jungler(
    team_one: list[dict[str, Any]],
    team_two: list[dict[str, Any]],
    *,
    my_champion_id: int | None = None,
    my_team: str | None = None,
    live_playerlist: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Identify the single enemy jungler (authoritative `jungle` first, Smite fallback).

    Returns a target descriptor dict or `None` when absent, bot, 1v0, or missing valid PUUID.
    """
    enemy_side, enemy_players = _resolve_sides(
        team_one, team_two, my_champion_id=my_champion_id, my_team=my_team,
    )
    if enemy_side is None or not enemy_players:
        return None

    enemy_live_team = 'ORDER' if enemy_side == 'blue' else 'CHAOS'
    live_by_champ: dict[int, dict[str, Any]] = {}
    if isinstance(live_playerlist, list):
        try:
            from game_states import _champion_key
        except Exception:
            _champion_key = None
        for lp in live_playerlist:
            if not isinstance(lp, dict):
                continue
            if str(lp.get('team') or '').upper() != enemy_live_team:
                continue
            lcid = lp.get('championId') if type(lp.get('championId')) is int and lp['championId'] > 0 else None
            if lcid is None and _champion_key is not None:
                lcid = _champion_key(lp)[2]
            if type(lcid) is int and lcid > 0:
                live_by_champ[lcid] = lp

    # Priority 1: authoritative position == 'jungle'
    chosen: dict[str, Any] | None = None
    for p in enemy_players:
        if normalize_lane(p.get('position')) == 'jungle':
            chosen = p
            break

    # Priority 2: Smite summoner spell
    if chosen is None:
        for p in enemy_players:
            cid = p.get('championId')
            lrow = live_by_champ.get(cid) if type(cid) is int else None
            if _has_smite(p, lrow):
                chosen = p
                break

    if chosen is None:
        return None
    if chosen.get('isBot') is True or chosen.get('status') == 'bot':
        return None

    puuid = chosen.get('puuid')
    if not is_valid_puuid(puuid):
        return None

    champ_id = _positive_int(chosen.get('championId'))
    return {
        'puuid': str(puuid).strip(),
        'summonerId': _positive_int(chosen.get('summonerId')),
        'championId': champ_id,
        'championName': _champion_display_name(champ_id),
        'enemyTeamSide': enemy_side,
        'enemyTeamId': 100 if enemy_side == 'blue' else 200,
    }


def extract_ranked_jungle_games(
    raw_summary: Any,
    puuid: str,
    *,
    summoner_id: int | None = None,
    platform_hint: str | None = None,
    ranked_queues: frozenset[int] = RANKED_QUEUES,
) -> tuple[list[dict[str, Any]], int]:
    """Filter raw SGP `SUMMARY` response to valid pure-ranked jungle games.

    Returns `(filtered_jungle_games, raw_games_count)`.
    """
    games_raw: list[dict[str, Any]] = []
    if isinstance(raw_summary, dict):
        g = raw_summary.get('games')
        if isinstance(g, list):
            games_raw = [item for item in g if isinstance(item, dict)]
    elif isinstance(raw_summary, list):
        games_raw = [item for item in raw_summary if isinstance(item, dict)]

    out: list[dict[str, Any]] = []
    for entry in games_raw:
        meta = entry.get('metadata') if isinstance(entry.get('metadata'), dict) else {}
        body = entry.get('json') if isinstance(entry.get('json'), dict) else entry
        if not isinstance(body, dict):
            continue

        qid_raw = body.get('queueId')
        if type(qid_raw) is int:
            qid = qid_raw
        elif isinstance(qid_raw, str) and qid_raw.strip().isdigit():
            qid = int(qid_raw.strip())
        else:
            continue
        if qid not in ranked_queues:
            continue

        dur = body.get('gameDuration')
        dur_f = float(dur) if isinstance(dur, (int, float)) and not isinstance(dur, bool) else None
        if dur_f is None or dur_f < REMAKE_MIN_DURATION_SEC:
            continue

        participants = body.get('participants')
        if not isinstance(participants, list) or not participants:
            continue
        meta_parts = meta.get('participants') if isinstance(meta.get('participants'), list) else None
        part = _extract_sgp_participant(participants, meta_parts, puuid, summoner_id=summoner_id)
        if not isinstance(part, dict):
            continue
        if part.get('gameEndedInEarlySurrender') is True:
            continue
        if _extract_sgp_lane(part) != 'jungle':
            continue

        gid = _extract_match_id_int(body, meta)
        match_id_raw = meta.get('match_id') or meta.get('matchId') or body.get('matchId')
        match_id: str | None = None
        if isinstance(match_id_raw, str) and match_id_raw.strip():
            match_id = match_id_raw.strip()
        elif gid is not None:
            plat = str(body.get('platformId') or platform_hint or '').strip().upper()
            if plat.startswith('TENCENT_'):
                plat = plat[len('TENCENT_'):]
            if plat:
                match_id = f'{plat}_{gid}'

        creation_ms = _timestamp_ms(body.get('gameCreation')) or 0
        end_ms = _timestamp_ms(body.get('gameEndTimestamp'))
        sort_primary = end_ms if end_ms is not None else creation_ms
        tid = _positive_int(part.get('teamId'))
        cid = _positive_int(part.get('championId'))
        challenges = part.get('challenges') if isinstance(part.get('challenges'), dict) else {}

        out.append({
            'matchId': match_id,
            'gameId': gid,
            'queueId': qid,
            'teamId': tid if tid in (100, 200) else None,
            'championId': cid,
            'gameDuration': dur_f,
            'sortKey': (sort_primary, creation_ms),
            'challenges': dict(challenges),
        })

    out.sort(key=lambda g: g['sortKey'], reverse=True)
    return out, len(games_raw)


def merge_ranked_jungle_games(
    *pages: list[dict[str, Any]],
    limit: int = MAX_SCOUT_GAMES,
) -> list[dict[str, Any]]:
    """Deduplicate by `matchId`/`gameId`, sort newest-first, and cap at `limit` (30)."""
    seen: set[str] = set()
    merged: list[dict[str, Any]] = []
    for page in pages:
        for g in page or ():
            if not isinstance(g, dict):
                continue
            dedup_key = g.get('matchId') or (f'gid:{g["gameId"]}' if g.get('gameId') else None)
            if dedup_key is not None:
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
            merged.append(g)
    merged.sort(key=lambda g: g.get('sortKey') or (0, 0), reverse=True)
    return merged[:max(0, int(limit))]


def analyze_summary_layer(jungle_games: list[dict[str, Any]]) -> dict[str, Any]:
    """Layer 1 instant analysis purely from SGP `SUMMARY.challenges` (0 DETAILS calls).

    Degrades gracefully when challenge subfields are missing.
    """
    early_kills: list[float] = []
    jcs_10m: list[float] = []
    invade_valid = 0
    invade_hits = 0
    dragons: list[float] = []
    void_scores: list[float] = []

    for game in jungle_games or ():
        ch = game.get('challenges') if isinstance(game, dict) and isinstance(game.get('challenges'), dict) else {}
        if not ch:
            continue

        ek = _valid_float(ch.get('killsOnLanersEarlyJungleAsJungler'), lo=0.0)
        if ek is not None:
            early_kills.append(ek)
        jcs = _valid_float(ch.get('jungleCsBefore10Minutes'), lo=0.0)
        if jcs is not None:
            jcs_10m.append(jcs)

        init_buff = _valid_float(ch.get('initialBuffCount'), lo=0.0)
        stolen = _valid_float(ch.get('buffsStolen'), lo=0.0)
        early_jg_kills = _valid_float(ch.get('junglerKillsEarlyJungle'), lo=0.0)
        enemy_jg_cs = _valid_float(ch.get('enemyJungleMonsterKills'), lo=0.0)
        if any(v is not None for v in (init_buff, stolen, early_jg_kills, enemy_jg_cs)):
            invade_valid += 1
            if (
                (init_buff is not None and init_buff >= 2.0)
                or (stolen is not None and stolen >= 1.0)
                or (early_jg_kills is not None and early_jg_kills >= 1.0)
                or (enemy_jg_cs is not None and enemy_jg_cs >= 8.0)
            ):
                invade_hits += 1

        drg = _valid_float(ch.get('dragonTakedowns'), lo=0.0)
        v_kill = _valid_float(ch.get('voidMonsterKill'), lo=0.0)
        herald = _valid_float(ch.get('riftHeraldTakedowns'), lo=0.0)
        if drg is not None:
            dragons.append(drg)
        if v_kill is not None or herald is not None:
            void_scores.append(0.5 * (v_kill or 0.0) + 1.0 * (herald or 0.0))

    avg_ek = (sum(early_kills) / len(early_kills)) if early_kills else None
    avg_jcs = (sum(jcs_10m) / len(jcs_10m)) if jcs_10m else None

    style_tag = ''
    if avg_ek is not None or avg_jcs is not None:
        if (avg_ek is not None and avg_ek >= 1.5) or (
            avg_ek is not None and avg_ek >= 1.2 and (avg_jcs is None or avg_jcs < 58.0)
        ):
            style_tag = '偏前期抓人'
        elif avg_jcs is not None and avg_jcs >= 62.0 and (avg_ek is None or avg_ek <= 1.0):
            style_tag = '偏刷野发育'
        else:
            style_tag = '节奏均衡'

    invade_pct: int | None = None
    invade_tag = ''
    if invade_valid > 0:
        ratio = invade_hits / float(invade_valid)
        invade_pct = int(round(ratio * 100.0))
        if ratio >= 0.35 and invade_hits >= 3:
            invade_tag = f'爱反野{invade_pct}%'

    objective_tag = ''
    if dragons and void_scores:
        avg_drg = sum(dragons) / len(dragons)
        avg_void = sum(void_scores) / len(void_scores)
        if avg_drg >= 1.5 and avg_drg >= avg_void * 1.25:
            objective_tag = '偏控小龙'
        elif avg_void >= 1.5 and avg_void >= avg_drg * 1.25:
            objective_tag = '偏控巢虫'
    elif dragons and (sum(dragons) / len(dragons)) >= 2.2:
        objective_tag = '偏控小龙'
    elif void_scores and (sum(void_scores) / len(void_scores)) >= 2.2:
        objective_tag = '偏控巢虫'

    return {
        'styleTag': style_tag,
        'invadeTag': invade_tag,
        'invadePct': invade_pct,
        'invadeCount': invade_hits,
        'invadeValidGames': invade_valid,
        'objectiveTag': objective_tag,
        'avgEarlyLanerKills': round(avg_ek, 2) if avg_ek is not None else None,
        'avgJungleCs10m': round(avg_jcs, 1) if avg_jcs is not None else None,
    }


def classify_sr_gank_lane(x: float, y: float) -> str:
    """Classify a Summoner's Rift coordinate `(x, y)` into `'top'`, `'mid'`, `'bot'`, or `'jungle_river'`."""
    # Top lane L-corridor (upper-left)
    if (x <= 4200.0 and y >= 9200.0) or (x <= 3200.0 and y >= 5200.0) or (y >= 11600.0 and x <= 9800.0):
        return 'top'
    # Bot lane L-corridor (lower-right)
    if (x >= 10600.0 and y <= 5600.0) or (x >= 11600.0 and y <= 9600.0) or (y <= 3200.0 and x >= 5000.0):
        return 'bot'
    # Mid lane diagonal band around x ~= y
    if abs(x - y) <= 1700.0 and 3800.0 <= x <= 11000.0 and 3800.0 <= y <= 11000.0:
        return 'mid'
    return 'jungle_river'


def _resolve_timeline_participant_id(raw: dict[str, Any], body: dict[str, Any], puuid: str) -> int | None:
    target = _norm_puuid(puuid)
    if not target:
        return None
    for container in (body, raw):
        parts = container.get('participants')
        if isinstance(parts, list):
            for idx, item in enumerate(parts):
                if isinstance(item, dict) and _norm_puuid(item.get('puuid')) == target:
                    pid = _positive_int(item.get('participantId'))
                    return pid if pid is not None else (idx + 1)
                if isinstance(item, str) and _norm_puuid(item) == target:
                    return idx + 1
    meta = raw.get('metadata')
    if isinstance(meta, dict) and isinstance(meta.get('participants'), list):
        for idx, mp in enumerate(meta['participants']):
            if isinstance(mp, str) and _norm_puuid(mp) == target:
                return idx + 1
            if isinstance(mp, dict) and _norm_puuid(mp.get('puuid')) == target:
                pid = _positive_int(mp.get('participantId'))
                return pid if pid is not None else (idx + 1)
    return None


def _pick_timeline_frame(frames: list[Any], target_ms: int, fallback_idx: int) -> dict[str, Any] | None:
    best: dict[str, Any] | None = None
    best_dist = 25_001
    for fr in frames:
        if not isinstance(fr, dict):
            continue
        ts = fr.get('timestamp')
        if isinstance(ts, (int, float)) and not isinstance(ts, bool):
            dist = abs(int(round(ts)) - target_ms)
            if dist < best_dist:
                best_dist = dist
                best = fr
    if best is not None:
        return best
    if 0 <= fallback_idx < len(frames) and isinstance(frames[fallback_idx], dict):
        return frames[fallback_idx]
    return None


def _extract_pframe(frame: dict[str, Any] | None, pid: int) -> dict[str, Any] | None:
    if not isinstance(frame, dict):
        return None
    pframes = frame.get('participantFrames')
    if not isinstance(pframes, dict):
        return None
    entry = pframes.get(str(pid))
    if not isinstance(entry, dict):
        entry = pframes.get(pid)
    return entry if isinstance(entry, dict) else None


def _extract_xy(pframe: dict[str, Any] | None) -> tuple[float, float] | None:
    if not isinstance(pframe, dict):
        return None
    pos = pframe.get('position')
    if not isinstance(pos, dict):
        return None
    x = pos.get('x')
    y = pos.get('y')
    if isinstance(x, bool) or isinstance(y, bool) or not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
        return None
    fx, fy = float(x), float(y)
    if not (math.isfinite(fx) and math.isfinite(fy)):
        return None
    return fx, fy


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _in_own_fountain(xy: tuple[float, float], team_id: int) -> bool:
    fountain = BLUE_FOUNTAIN if team_id == 100 else RED_FOUNTAIN
    return _dist(xy, fountain) <= FOUNTAIN_AFK_RADIUS


def parse_game_details_timeline(
    raw_details: Any,
    puuid: str,
    *,
    team_id: int | None = None,
    champion_id: int | None = None,
    match_id: str | None = None,
) -> dict[str, Any] | None:
    """Parse one SGP `DETAILS` timeline for the target enemy jungler.

    Compatible with both `raw['json']['frames']` and `raw['frames']`.
    Filters out fountain-AFK games and Frame-3 zero jungle-CS anomalies.
    Returns structured dict (`startSide`, `startBuff`, `clearDir`, `earlyInvade2m`,
    `firstGankLane`, `firstGankTs`, `teamId`, `championId`) or `None` when invalid/AFK.
    """
    if not isinstance(raw_details, dict):
        return None
    body = raw_details.get('json') if isinstance(raw_details.get('json'), dict) else raw_details
    frames = body.get('frames')
    if not isinstance(frames, list) or len(frames) < 3:
        return None

    pid = _resolve_timeline_participant_id(raw_details, body, puuid)
    if pid is None:
        return None

    eff_team = team_id if team_id in (100, 200) else (100 if 1 <= pid <= 5 else 200)

    f1 = _pick_timeline_frame(frames, 60_000, 1)
    f2 = _pick_timeline_frame(frames, 120_000, 2)
    f3 = _pick_timeline_frame(frames, 180_000, 3)

    pf1 = _extract_pframe(f1, pid)
    pf2 = _extract_pframe(f2, pid)
    pf3 = _extract_pframe(f3, pid)

    xy2 = _extract_xy(pf2)
    if xy2 is None:
        return None
    # Exclude fountain-AFK at 2:00
    if _in_own_fountain(xy2, eff_team):
        return None
    # Exclude Frame 3 zero jungle-monster CS anomalies (e.g. DC/troll/lane-swap non-jungler)
    if isinstance(pf3, dict) and 'jungleMinionsKilled' in pf3:
        jcs3 = pf3.get('jungleMinionsKilled')
        if not isinstance(jcs3, bool) and isinstance(jcs3, (int, float)) and jcs3 <= 0:
            return None

    xy1 = _extract_xy(pf1)
    xy3 = _extract_xy(pf3)

    # Early 2-minute invade detection (deep inside opponent's half past river diagonal x + y = 14800)
    if eff_team == 100:
        early_invade_2m = (xy2[0] + xy2[1]) > (RIVER_DIAGONAL_SUM + EARLY_INVADE_MARGIN)
    else:
        early_invade_2m = (xy2[0] + xy2[1]) < (RIVER_DIAGONAL_SUM - EARLY_INVADE_MARGIN)

    # Start side: bottom half (y - x < 0) vs top half (y - x > 0)
    d2 = xy2[1] - xy2[0]
    if abs(d2) >= 700.0:
        start_side = 'bot' if d2 < 0.0 else 'top'
    elif xy1 is not None and not _in_own_fountain(xy1, eff_team) and abs(xy1[1] - xy1[0]) >= 700.0:
        start_side = 'bot' if (xy1[1] - xy1[0]) < 0.0 else 'top'
    else:
        start_side = 'bot' if d2 < 0.0 else 'top'

    # Start buff (strictly mirrors Blue vs Red halves; also handles enemy-quadrant 2:00 invades)
    if not early_invade_2m:
        if eff_team == 100:
            # Blue: Red Buff (7772, 4028) is bottom half; Blue Buff (3821, 7901) is top half.
            start_buff = 'red' if start_side == 'bot' else 'blue'
        else:
            # Red: Blue Buff (11031, 6990) is bottom half; Red Buff (7066, 10837) is top half.
            start_buff = 'blue' if start_side == 'bot' else 'red'
    else:
        if eff_team == 100:
            # Invading Red jungle: Red's Blue is bottom (11031, 6990), Red's Red is top (7066, 10837).
            start_buff = 'blue' if _dist(xy2, RED_BLUE_BUFF) <= _dist(xy2, RED_RED_BUFF) else 'red'
        else:
            # Invading Blue jungle: Blue's Red is bottom (7772, 4028), Blue's Blue is top (3821, 7901).
            start_buff = 'red' if _dist(xy2, BLUE_RED_BUFF) <= _dist(xy2, BLUE_BLUE_BUFF) else 'blue'

    # Clear direction: combine Frame 2 -> Frame 3 movement along y - x diagonal with startSide
    if xy3 is not None and not _in_own_fountain(xy3, eff_team):
        d3 = xy3[1] - xy3[0]
        if d3 - d2 >= 2200.0:
            clear_dir = 'bot_to_top'
        elif d2 - d3 >= 2200.0:
            clear_dir = 'top_to_bot'
        else:
            clear_dir = 'bot_to_top' if start_side == 'bot' else 'top_to_bot'
    else:
        clear_dir = 'bot_to_top' if start_side == 'bot' else 'top_to_bot'

    # First early gank participation in [95000ms, 270000ms] (1:35 ~ 4:30)
    first_gank_lane: str | None = None
    first_gank_ts: int | None = None
    kill_events: list[tuple[int, dict[str, Any]]] = []
    for fr in frames:
        if not isinstance(fr, dict):
            continue
        events = fr.get('events')
        if not isinstance(events, list):
            continue
        for ev in events:
            if not isinstance(ev, dict) or ev.get('type') != 'CHAMPION_KILL':
                continue
            ts = ev.get('timestamp')
            if isinstance(ts, bool) or not isinstance(ts, (int, float)):
                continue
            ts_i = int(round(ts))
            if not (EARLY_GANK_START_MS <= ts_i <= EARLY_GANK_END_MS):
                continue
            killer_id = _positive_int(ev.get('killerId'))
            assists = ev.get('assistingParticipantIds')
            assisted = isinstance(assists, list) and any(_positive_int(a) == pid for a in assists)
            if killer_id == pid or assisted:
                kill_events.append((ts_i, ev))

    if kill_events:
        kill_events.sort(key=lambda pair: pair[0])
        ts_i, first_ev = kill_events[0]
        pos = first_ev.get('position')
        if isinstance(pos, dict):
            gx, gy = pos.get('x'), pos.get('y')
            if (
                not isinstance(gx, bool) and not isinstance(gy, bool)
                and isinstance(gx, (int, float)) and isinstance(gy, (int, float))
                and math.isfinite(float(gx)) and math.isfinite(float(gy))
            ):
                first_gank_lane = classify_sr_gank_lane(float(gx), float(gy))
                first_gank_ts = ts_i

    return {
        'matchId': match_id,
        'teamId': eff_team,
        'championId': champion_id,
        'startSide': start_side,
        'startBuff': start_buff,
        'clearDir': clear_dir,
        'earlyInvade2m': early_invade_2m,
        'firstGankLane': first_gank_lane,
        'firstGankTs': first_gank_ts,
    }


def build_jungler_scout_snapshot(
    *,
    enemy_champion_id: int | None,
    enemy_champion_name: str | None = None,
    enemy_team_side: str,
    summary_games: list[dict[str, Any]],
    parsed_details: list[dict[str, Any]],
    status: str,
    version: int = 1,
    wave: int = 0,
    total_target: int | None = None,
    truncated_reason: str | None = None,
) -> dict[str, Any]:
    """Assemble the complete UI-ready enemy jungler scout snapshot with mandatory sample-count labels."""
    champ_name = (enemy_champion_name or '').strip() or _champion_display_name(enemy_champion_id)
    side_norm = 'blue' if str(enemy_team_side).lower() == 'blue' else 'red'
    enemy_team_id = 100 if side_norm == 'blue' else 200
    side_zh = '蓝方' if side_norm == 'blue' else '红方'

    summary_n = len(summary_games or ())
    details_k = len(parsed_details or ())
    target_n = summary_n if total_target is None else max(summary_n, int(total_target))

    if status == 'insufficient':
        sample_label = f'仅 {summary_n} 局打野样本'
        headline = f'仅 {summary_n} 局打野样本，暂无开野偏好'
        return {
            'status': 'insufficient',
            'version': version,
            'wave': 0,
            'enemyChampionId': enemy_champion_id,
            'enemyChampionName': champ_name,
            'enemyTeamSide': side_norm,
            'enemyTeamId': enemy_team_id,
            'summarySampleCount': summary_n,
            'detailsSampleCount': 0,
            'totalTargetCount': summary_n,
            'sameSideCount': 0,
            'sameChampCount': 0,
            'openingText': headline,
            'sameChampText': '',
            'gankText': '',
            'styleTag': '',
            'invadeTag': '',
            'objectiveTag': '',
            'traitText': '',
            'sampleLabel': sample_label,
            'fullLine': f'敌方打野 · {champ_name} ｜ {headline}',
            'truncatedReason': None,
        }

    layer1 = analyze_summary_layer(summary_games)
    style_tag = str(layer1.get('styleTag') or '')
    invade_tag = str(layer1.get('invadeTag') or '')
    objective_tag = str(layer1.get('objectiveTag') or '')

    # Supplement invade signal with 2m timeline invade count if summary challenges lacked it.
    if not invade_tag and details_k > 0:
        tl_invades = sum(1 for d in parsed_details if d.get('earlyInvade2m') is True)
        tl_ratio = tl_invades / float(details_k)
        if tl_ratio >= 0.35 and tl_invades >= 3:
            invade_tag = f'爱反野{int(round(tl_ratio * 100.0))}%'

    # Side-specific opening & clear direction (same-side >= 5 priority, else all-sides clearDir fallback)
    same_side = [d for d in parsed_details if d.get('teamId') == enemy_team_id]
    same_side_n = len(same_side)
    opening_text = ''
    use_side_scope = False

    if same_side_n >= MIN_SAME_SIDE_SAMPLES:
        use_side_scope = True
        dir_counts = Counter(d.get('clearDir') for d in same_side if d.get('clearDir') in ('bot_to_top', 'top_to_bot'))
        buff_counts = Counter(d.get('startBuff') for d in same_side if d.get('startBuff') in ('red', 'blue'))
        if dir_counts:
            top_dir, dir_c = dir_counts.most_common(1)[0]
            dir_pct = int(round(dir_c * 100.0 / same_side_n))
            dir_zh = '下往上刷' if top_dir == 'bot_to_top' else '上往下刷'
            buff_suffix = ''
            if buff_counts:
                top_buff, _ = buff_counts.most_common(1)[0]
                buff_suffix = '(红开)' if top_buff == 'red' else '(蓝开)'
            opening_text = f'{side_zh} {dir_pct}% {dir_zh}{buff_suffix}'
    elif details_k > 0:
        dir_counts = Counter(d.get('clearDir') for d in parsed_details if d.get('clearDir') in ('bot_to_top', 'top_to_bot'))
        if dir_counts:
            top_dir, dir_c = dir_counts.most_common(1)[0]
            dir_pct = int(round(dir_c * 100.0 / details_k))
            dir_zh = '下往上刷' if top_dir == 'bot_to_top' else '上往下刷'
            opening_text = f'{dir_pct}% {dir_zh}'

    # Same-champion priority annotation (>= 5 valid timeline games on current champion)
    same_champ = [
        d for d in parsed_details
        if enemy_champion_id is not None and d.get('championId') == enemy_champion_id
    ]
    same_champ_n = len(same_champ)
    same_champ_text = ''
    if same_champ_n >= MIN_SAME_CHAMP_SAMPLES:
        c_buffs = Counter(d.get('startBuff') for d in same_champ if d.get('startBuff') in ('red', 'blue'))
        if c_buffs:
            top_cb, cb_cnt = c_buffs.most_common(1)[0]
            cb_pct = int(round(cb_cnt * 100.0 / same_champ_n))
            cb_zh = '红开' if top_cb == 'red' else '蓝开'
            same_champ_text = f'{champ_name}{same_champ_n}局 {cb_pct}%{cb_zh}'

    # First 4.5m gank lane preference
    gank_lanes = [d.get('firstGankLane') for d in parsed_details if d.get('firstGankLane') in _GANK_LANE_SHORT_ZH]
    gank_text = ''
    if details_k > 0:
        gank_n = len(gank_lanes)
        gank_rate = gank_n / float(details_k)
        if details_k >= 3 and (gank_n == 0 or gank_rate < 0.25):
            gank_text = '前4.5m少抓(偏刷)'
        elif gank_n >= 2:
            top_lane, lane_c = Counter(gank_lanes).most_common(1)[0]
            lane_pct = int(round(lane_c * 100.0 / gank_n))
            if top_lane == 'jungle_river':
                gank_text = f'前4.5m偏野区碰撞 {lane_pct}%'
            else:
                gank_text = f'前4.5m偏抓{_GANK_LANE_SHORT_ZH[top_lane]} {lane_pct}%'
        elif gank_n == 1:
            only_lane = gank_lanes[0]
            if only_lane == 'jungle_river':
                gank_text = '前4.5m偏野区碰撞'
            else:
                gank_text = f'前4.5m偏抓{_GANK_LANE_SHORT_ZH[only_lane]}'

    # Trait tags (style + invade + objective)
    traits = [t for t in (style_tag, invade_tag, objective_tag) if t]
    trait_text = ' · '.join(traits)

    # Mandatory reference sample count label across ALL statuses!
    if status == 'loading_details':
        if details_k <= 0:
            sample_label = f'汇总参考 {summary_n} 局 · 正在补齐开野...'
        else:
            sample_label = f'参考 {details_k}/{target_n} 局 · 补拉中'
    elif status == 'partial':
        if details_k > 0 and use_side_scope:
            sample_label = f'参考 {details_k} 局 · {side_zh} {same_side_n} 局'
        elif details_k > 0:
            sample_label = f'参考 {details_k} 局'
        else:
            sample_label = f'汇总参考 {summary_n} 局'
    else:  # 'ready'
        if details_k > 0 and use_side_scope:
            sample_label = f'参考 {details_k} 局 · {side_zh} {same_side_n} 局'
        elif details_k > 0:
            sample_label = f'参考 {details_k} 局'
        else:
            sample_label = f'汇总参考 {summary_n} 局'

    # Build unified single-line intelligence summary
    parts: list[str] = [f'敌方打野 · {champ_name}']
    if opening_text:
        open_seg = f'{opening_text} · {same_champ_text}' if same_champ_text else opening_text
        parts.append(open_seg)
    if gank_text:
        parts.append(gank_text)
    if trait_text:
        parts.append(trait_text)
    parts.append(sample_label)

    return {
        'status': status,
        'version': version,
        'wave': wave,
        'enemyChampionId': enemy_champion_id,
        'enemyChampionName': champ_name,
        'enemyTeamSide': side_norm,
        'enemyTeamId': enemy_team_id,
        'summarySampleCount': summary_n,
        'detailsSampleCount': details_k,
        'totalTargetCount': target_n,
        'sameSideCount': same_side_n,
        'sameChampCount': same_champ_n,
        'openingText': opening_text,
        'sameChampText': same_champ_text,
        'gankText': gank_text,
        'styleTag': style_tag,
        'invadeTag': invade_tag,
        'objectiveTag': objective_tag,
        'traitText': trait_text,
        'sampleLabel': sample_label,
        'fullLine': ' ｜ '.join(parts),
        'truncatedReason': truncated_reason,
    }


class JunglerScoutService:
    """Single-concurrency background enemy-jungler scout with 3-wave progressive DETAILS fetching."""

    def __init__(
        self,
        sgp_client_fn: Callable[[], Any | None] | Any,
        *,
        enabled_fn: Callable[[], bool] | bool = True,
        details_interval: float = DEFAULT_DETAILS_INTERVAL_SEC,
        lru_maxsize: int = DEFAULT_DETAILS_LRU_MAX,
        wave_checkpoints: tuple[int, ...] = WAVE_CHECKPOINTS,
        retry_delays: tuple[float, ...] = (4.0, 10.0, 20.0),
        neg_cache_ttl: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
        log_fn: Callable[[str], None] | None = None,
    ):
        self._sgp_client_fn = sgp_client_fn if callable(sgp_client_fn) else (lambda: sgp_client_fn)
        self._enabled_fn = enabled_fn if callable(enabled_fn) else (lambda: bool(enabled_fn))
        self.details_interval = max(0.0, float(details_interval))
        self.lru_maxsize = max(16, int(lru_maxsize))
        self.wave_checkpoints = tuple(sorted({max(1, int(w)) for w in wave_checkpoints}))
        self._retry_delays = tuple(max(0.0, float(d)) for d in retry_delays)
        self._neg_cache_ttl = max(1.0, float(neg_cache_ttl))
        self._clock = clock
        self.log_fn = log_fn

        self._lock = threading.Lock()
        self._active_key: Any = None
        self._snapshot: dict[str, Any] | None = None
        self._version: int = 0
        self._generation: int = 0
        self._cancel_event: threading.Event | None = None
        self._worker: threading.Thread | None = None
        self._retry_key: Any = None
        self._retry_count: int = 0
        self._next_retry_at: float = 0.0
        # (match_id, puuid_norm) -> (expires_at_or_none, parsed_dict_or_None) (LRU 256)
        self._details_lru: OrderedDict[tuple[str, str], tuple[float | None, dict[str, Any] | None]] = OrderedDict()

    def _is_enabled(self) -> bool:
        try:
            return bool(self._enabled_fn())
        except Exception:
            return False

    def _get_sgp_client(self) -> Any | None:
        try:
            return self._sgp_client_fn()
        except Exception:
            return None

    def _lru_get(self, match_id: str, puuid_norm: str) -> tuple[bool, dict[str, Any] | None]:
        key = (match_id, puuid_norm)
        now = self._clock()
        with self._lock:
            if key not in self._details_lru:
                return False, None
            entry = self._details_lru[key]
            if isinstance(entry, tuple) and len(entry) == 2:
                exp, val = entry
                if exp is not None and exp <= now:
                    self._details_lru.pop(key, None)
                    return False, None
            else:
                val = entry
            self._details_lru.move_to_end(key)
            return True, val

    def _lru_put(
        self,
        match_id: str,
        puuid_norm: str,
        value: dict[str, Any] | None,
        *,
        ttl: float | None = None,
    ) -> None:
        key = (match_id, puuid_norm)
        exp = (self._clock() + float(ttl)) if ttl is not None else None
        with self._lock:
            self._details_lru[key] = (exp, value)
            self._details_lru.move_to_end(key)
            while len(self._details_lru) > self.lru_maxsize:
                self._details_lru.popitem(last=False)

    def current(self) -> dict[str, Any] | None:
        with self._lock:
            return self._snapshot

    def reset(self) -> None:
        """Immediately cancel any running background scout worker and clear active match state."""
        with self._lock:
            self._generation += 1
            if self._cancel_event is not None:
                self._cancel_event.set()
            self._cancel_event = None
            self._active_key = None
            self._snapshot = None
            self._worker = None
            self._retry_key = None
            self._retry_count = 0
            self._next_retry_at = 0.0

    def close(self) -> None:
        self.reset()

    def wait_for_idle(self, timeout: float = 5.0) -> bool:
        """Test helper: wait for the active background worker thread (if any) to terminate."""
        with self._lock:
            worker = self._worker
        if worker is None:
            return True
        worker.join(timeout=max(0.0, float(timeout)))
        return not worker.is_alive()

    def _publish(self, gen: int, snap_kwargs: dict[str, Any]) -> bool:
        with self._lock:
            if gen != self._generation:
                return False
            self._version += 1
            snap_kwargs['version'] = self._version
            self._snapshot = build_jungler_scout_snapshot(**snap_kwargs)
            return True

    def _emit_summary_log(
        self,
        *,
        status: str,
        details_ok: int,
        target_total: int,
        cache_hits: int,
        errors: int,
        side: str,
        reason: str | None = None,
    ) -> None:
        if not self.log_fn:
            return
        suffix = f' reason={reason}' if reason else ''
        line = (
            f'敌方打野偏好汇总：status={status} details={details_ok}/{target_total} '
            f'cache={cache_hits} err={errors} side={side}{suffix}'
        )
        try:
            self.log_fn(line)
        except Exception:
            pass

    def request_scout(
        self,
        match_sig: Any,
        *,
        team_one: list[dict[str, Any]],
        team_two: list[dict[str, Any]],
        queue_id: int | None = None,
        my_champion_id: int | None = None,
        my_team: str | None = None,
        live_playerlist: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        """Ensure background scouting is running for the current match's enemy jungler.

        Returns the latest available snapshot (or `None` when disabled/unsupported/no enemy jungler).
        """
        if not self._is_enabled():
            if self._active_key is not None or self._snapshot is not None:
                self.reset()
            return None

        target = identify_enemy_jungler(
            team_one,
            team_two,
            my_champion_id=my_champion_id,
            my_team=my_team,
            live_playerlist=live_playerlist,
        )
        if target is None:
            return None

        sgp_cli = self._get_sgp_client()
        if sgp_cli is None:
            return None

        puuid = target['puuid']
        key = (match_sig, _norm_puuid(puuid), target['championId'], target['enemyTeamSide'], queue_id)
        now = self._clock()
        sgp_in_backoff = bool(getattr(sgp_cli, 'in_backoff', lambda: False)())

        with self._lock:
            if self._active_key == key:
                return self._snapshot
            if self._retry_key == key:
                if self._retry_count > len(self._retry_delays):
                    return self._snapshot
                if now < self._next_retry_at or sgp_in_backoff:
                    return self._snapshot
            else:
                self._retry_key = key
                self._retry_count = 0
                self._next_retry_at = 0.0
            # Cancel any previous worker before starting the new target
            self._generation += 1
            gen = self._generation
            if self._cancel_event is not None:
                self._cancel_event.set()
            cancel_ev = threading.Event()
            self._cancel_event = cancel_ev
            self._active_key = key
            self._snapshot = None

            worker = threading.Thread(
                target=self._run_scout_worker,
                args=(gen, cancel_ev, sgp_cli, target, queue_id, key),
                name='ranked-jungler-scout',
                daemon=True,
            )
            self._worker = worker
            worker.start()
            return self._snapshot

    def _schedule_first_round_retry(self, gen: int, key: Any, reason: str, enemy_side: str) -> None:
        """Release _active_key after a transient first-round failure so bounded retries can recover."""
        now = self._clock()
        with self._lock:
            if gen != self._generation:
                return
            attempt = self._retry_count
            if attempt < len(self._retry_delays):
                delay = self._retry_delays[attempt]
                self._retry_key = key
                self._retry_count = attempt + 1
                self._next_retry_at = now + delay
                self._active_key = None
            else:
                self._retry_count = len(self._retry_delays) + 1
        self._emit_summary_log(
            status='retry_pending' if attempt < len(self._retry_delays) else 'unavailable',
            details_ok=0, target_total=0, cache_hits=0, errors=1, side=enemy_side, reason=reason,
        )

    def _run_scout_worker(
        self,
        gen: int,
        cancel_ev: threading.Event,
        sgp_cli: Any,
        target: dict[str, Any],
        queue_id: int | None,
        key: Any = None,
    ) -> None:
        puuid = target['puuid']
        puuid_norm = _norm_puuid(puuid)
        summoner_id = target.get('summonerId')
        champ_id = target.get('championId')
        champ_name = target.get('championName')
        enemy_side = target['enemyTeamSide']

        try:
            if cancel_ev.is_set() or not self._is_enabled():
                return

            # Platform gate: silently skip unsupported regions, but allow bounded retry on transient probe failure.
            platform = None
            discover_fn = getattr(sgp_cli, 'discover_platform', None)
            if callable(discover_fn):
                platform = discover_fn()
                if not platform or not sgp_host_for_platform(platform):
                    was_transient_fn = getattr(sgp_cli, 'platform_probe_was_transient', None)
                    if callable(was_transient_fn) and was_transient_fn():
                        self._schedule_first_round_retry(gen, key, 'platform_transient', enemy_side)
                    return

            # Step 1: Collect up to 30 valid pure-ranked jungle games (reusing page-0 cache first!).
            page1_raw = None
            get_cached = getattr(sgp_cli, 'get_cached_ranked_summary', None)
            if callable(get_cached):
                page1_raw = get_cached(puuid, queue_id=queue_id, count=DEFAULT_SGP_COUNT, start_index=0)
            if page1_raw is None:
                if cancel_ev.is_set() or not self._is_enabled():
                    return
                st1, page1_raw = sgp_cli.fetch_ranked_summary(
                    puuid, queue_id=queue_id, count=DEFAULT_SGP_COUNT, start_index=0,
                )
                if st1 != 200 or not isinstance(page1_raw, dict):
                    if st1 in (0, 429) or st1 >= 500:
                        self._schedule_first_round_retry(gen, key, f'summary_http_{st1}', enemy_side)
                    elif st1 in (401, 403):
                        self._emit_summary_log(
                            status='auth_error', details_ok=0, target_total=0,
                            cache_hits=0, errors=1, side=enemy_side, reason=f'summary_http_{st1}',
                        )
                    return

            jg_page1, raw_count1 = extract_ranked_jungle_games(
                page1_raw, puuid, summoner_id=summoner_id, platform_hint=platform,
            )

            jg_page2: list[dict[str, Any]] = []
            if len(jg_page1) < MAX_SCOUT_GAMES and raw_count1 >= DEFAULT_SGP_COUNT:
                if not cancel_ev.is_set() and self._is_enabled():
                    st2, page2_raw = sgp_cli.fetch_ranked_summary(
                        puuid, queue_id=queue_id, count=DEFAULT_SGP_COUNT, start_index=DEFAULT_SGP_COUNT,
                    )
                    if st2 == 200 and isinstance(page2_raw, dict):
                        jg_page2, _ = extract_ranked_jungle_games(
                            page2_raw, puuid, summoner_id=summoner_id, platform_hint=platform,
                        )

            jungle_games = merge_ranked_jungle_games(jg_page1, jg_page2, limit=MAX_SCOUT_GAMES)
            if cancel_ev.is_set() or not self._is_enabled():
                return

            # Autofill / insufficient sample guard: <3 pure-ranked jungle games -> ZERO DETAILS calls!
            if len(jungle_games) < MIN_JUNGLE_SAMPLES:
                self._publish(gen, {
                    'enemy_champion_id': champ_id,
                    'enemy_champion_name': champ_name,
                    'enemy_team_side': enemy_side,
                    'summary_games': jungle_games,
                    'parsed_details': [],
                    'status': 'insufficient',
                    'wave': 0,
                    'total_target': len(jungle_games),
                })
                self._emit_summary_log(
                    status='insufficient', details_ok=0, target_total=len(jungle_games),
                    cache_hits=0, errors=0, side=enemy_side,
                )
                return

            # Layer 1 instant publish (0 DETAILS calls!)
            fetch_candidates = [g for g in jungle_games if isinstance(g.get('matchId'), str) and g['matchId']]
            target_total = len(jungle_games)
            if not self._publish(gen, {
                'enemy_champion_id': champ_id,
                'enemy_champion_name': champ_name,
                'enemy_team_side': enemy_side,
                'summary_games': jungle_games,
                'parsed_details': [],
                'status': 'loading_details',
                'wave': 0,
                'total_target': target_total,
            }):
                return

            if not fetch_candidates:
                self._publish(gen, {
                    'enemy_champion_id': champ_id,
                    'enemy_champion_name': champ_name,
                    'enemy_team_side': enemy_side,
                    'summary_games': jungle_games,
                    'parsed_details': [],
                    'status': 'ready',
                    'wave': 3,
                    'total_target': target_total,
                })
                self._emit_summary_log(
                    status='ready', details_ok=0, target_total=target_total,
                    cache_hits=0, errors=0, side=enemy_side, reason='no_match_ids',
                )
                return

            # Layer 2: Slow 3-wave progressive DETAILS fetch (1-8 / 9-20 / 21-30)
            parsed_list: list[dict[str, Any]] = []
            cache_hits = 0
            total_errors = 0
            consecutive_errors = 0
            truncated_reason: str | None = None
            network_calls = 0

            # Build wave boundaries clipped to available fetch_candidates
            n_cand = len(fetch_candidates)
            wave_ends: list[tuple[int, int]] = []
            prev_end = 0
            for wave_idx, cp in enumerate(self.wave_checkpoints, start=1):
                end_i = min(n_cand, cp)
                if end_i > prev_end:
                    wave_ends.append((wave_idx, end_i))
                    prev_end = end_i
            if prev_end < n_cand:
                wave_ends.append((len(wave_ends) + 1, n_cand))

            cur_idx = 0
            last_req_start: float | None = None
            for wave_pos, (wave_num, end_i) in enumerate(wave_ends):
                is_last_wave = (wave_pos == len(wave_ends) - 1)
                while cur_idx < end_i:
                    if cancel_ev.is_set() or not self._is_enabled():
                        return
                    game = fetch_candidates[cur_idx]
                    cur_idx += 1
                    mid = str(game['matchId'])

                    hit, cached_val = self._lru_get(mid, puuid_norm)
                    if hit:
                        cache_hits += 1
                        if cached_val is not None:
                            parsed_list.append(cached_val)
                        continue

                    if last_req_start is not None and self.details_interval > 0:
                        rem_wait = (last_req_start + self.details_interval) - time.monotonic()
                        if rem_wait > 0:
                            if cancel_ev.wait(rem_wait):
                                return
                            if not self._is_enabled():
                                return

                    network_calls += 1
                    last_req_start = time.monotonic()
                    st, raw_det = sgp_cli.fetch_game_details(mid)
                    if cancel_ev.is_set() or not self._is_enabled():
                        return

                    if st == 429:
                        total_errors += 1
                        truncated_reason = 'http_429'
                        break
                    if st in (401, 403):
                        # Auth/permission failure: abort the whole DETAILS batch immediately;
                        # never treat 403 as missing per-match timeline or poison negative cache.
                        total_errors += 1
                        truncated_reason = f'http_{st}'
                        break
                    if st == 200 and isinstance(raw_det, dict):
                        consecutive_errors = 0
                        parsed = parse_game_details_timeline(
                            raw_det,
                            puuid,
                            team_id=game.get('teamId'),
                            champion_id=game.get('championId'),
                            match_id=mid,
                        )
                        self._lru_put(mid, puuid_norm, parsed)
                        if parsed is not None:
                            parsed_list.append(parsed)
                    elif st == 0 or st >= 500:
                        total_errors += 1
                        consecutive_errors += 1
                        if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                            truncated_reason = f'net_err_{consecutive_errors}'
                            break
                    elif st == 404:
                        # Explicit single-match 404: bounded short negative cache so we don't re-fetch immediately.
                        total_errors += 1
                        consecutive_errors = 0
                        self._lru_put(mid, puuid_norm, None, ttl=self._neg_cache_ttl)
                    else:
                        total_errors += 1
                        consecutive_errors += 1
                        if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                            truncated_reason = f'http_{st}'
                            break

                if truncated_reason is not None:
                    self._publish(gen, {
                        'enemy_champion_id': champ_id,
                        'enemy_champion_name': champ_name,
                        'enemy_team_side': enemy_side,
                        'summary_games': jungle_games,
                        'parsed_details': list(parsed_list),
                        'status': 'partial',
                        'wave': wave_num,
                        'total_target': target_total,
                        'truncated_reason': truncated_reason,
                    })
                    self._emit_summary_log(
                        status='partial', details_ok=len(parsed_list), target_total=target_total,
                        cache_hits=cache_hits, errors=total_errors, side=enemy_side,
                        reason=truncated_reason,
                    )
                    return

                # Publish wave checkpoint (or final 'ready' on last wave)
                wave_status = 'ready' if is_last_wave else 'loading_details'
                if not self._publish(gen, {
                    'enemy_champion_id': champ_id,
                    'enemy_champion_name': champ_name,
                    'enemy_team_side': enemy_side,
                    'summary_games': jungle_games,
                    'parsed_details': list(parsed_list),
                    'status': wave_status,
                    'wave': wave_num,
                    'total_target': target_total,
                }):
                    return

            self._emit_summary_log(
                status='ready', details_ok=len(parsed_list), target_total=target_total,
                cache_hits=cache_hits, errors=total_errors, side=enemy_side,
            )
        except Exception:
            # Never crash background thread; retain any already published Layer 1 / Wave snapshot.
            return


__all__ = [
    'BLUE_BLUE_BUFF',
    'BLUE_RED_BUFF',
    'DEFAULT_DETAILS_INTERVAL_SEC',
    'DEFAULT_DETAILS_LRU_MAX',
    'EARLY_GANK_END_MS',
    'EARLY_GANK_START_MS',
    'JunglerScoutService',
    'MAX_CONSECUTIVE_ERRORS',
    'MAX_SCOUT_GAMES',
    'MIN_JUNGLE_SAMPLES',
    'MIN_SAME_CHAMP_SAMPLES',
    'MIN_SAME_SIDE_SAMPLES',
    'RED_BLUE_BUFF',
    'RED_RED_BUFF',
    'WAVE_CHECKPOINTS',
    'analyze_summary_layer',
    'build_jungler_scout_snapshot',
    'classify_sr_gank_lane',
    'extract_ranked_jungle_games',
    'identify_enemy_jungler',
    'merge_ranked_jungle_games',
    'parse_game_details_timeline',
]
