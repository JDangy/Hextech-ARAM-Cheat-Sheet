"""Ranked BP session parsing, flex-pick lane inference, and real-time Top 3 Counter selection.

Strictly pure read-only logic over LCU session dicts and offline counter snapshots.
"""
from __future__ import annotations

import itertools
import math
import re
from typing import Any

from ranked_counter_data import (
    CANONICAL_LANES,
    DEFAULT_SOURCE,
    LANE_FULL_LABELS_ZH,
    LANE_LABELS_ZH,
    load_counter_snapshot,
    normalize_lane,
)

RANKED_SOLO_QUEUE = 420
RANKED_FLEX_QUEUE = 440
RANKED_QUEUES = frozenset((RANKED_SOLO_QUEUE, RANKED_FLEX_QUEUE))
PRACTICE_TOOL_QUEUE = 3140
SUMMONERS_RIFT_MAP_ID = 11
HOWLING_ABYSS_MAP_ID = 12
_DISALLOWED_TEST_MODES = frozenset((
    'KIWI', 'ARAM', 'CHERRY', 'ARENA', 'TFT', 'ONEFORALL', 'URF', 'ULTBOOK', 'BRAWL', 'STRAWBERRY',
))

FLEX_SECOND_LANE_MIN_RATE = 0.15
LATE_PICK_MIN_TOTAL_LOCKED = 6
LATE_PICK_MIN_SIDE_LOCKED = 3
LATE_PICK_MIN_ROLE_RATE = 0.08
LATE_PICK_WEIGHT_MATCHUP = 0.58
LATE_PICK_WEIGHT_SYNERGY = 0.27
LATE_PICK_WEIGHT_COMP = 0.15
LATE_PICK_COMP_BONUS_CAP = 0.045
_EPSILON_PROB = 1e-4
_ZERO_PUUID = '00000000-0000-0000-0000-000000000000'
_VALID_PUUID_RE = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')

# Bounded identity-checked cache of pre-indexed candidate tables for <1ms late-pick scoring.
_LATE_PICK_INDEX_CACHE: list[tuple[dict[str, Any], int, dict[str, Any]]] = []


def _positive_int(value: Any) -> int | None:
    if type(value) is int and value > 0:
        return value
    return None


def is_valid_puuid(value: Any) -> bool:
    return (isinstance(value, str)
            and value.strip() != _ZERO_PUUID
            and bool(_VALID_PUUID_RE.fullmatch(value.strip())))


def is_champ_select_anonymous(
    session: dict[str, Any] | None,
    *,
    queue_id: int | None = None,
) -> bool:
    """Dynamically determine ChampSelect anonymity strictly from read-only session fields.

    Checks non-self teammates in `/lol-champ-select/v1/session` `myTeam`:
      - If ANY non-self teammate has `nameVisibilityType != 'HIDDEN'` AND a valid non-zero
        `puuid` or `summonerId > 0` (e.g. CN mid/low-elo Solo 420, Flex 440), returns False.
      - If ALL non-self teammates are `HIDDEN` or lack valid `puuid` and `summonerId > 0`
        (e.g. Global Solo 420, CN Master+ anonymous 420), returns True (zero teammate lookups).
      - If `session` is missing or has no non-self teammate entries, defaults conservatively
        to `queue_id == RANKED_SOLO_QUEUE`.
    """
    if not isinstance(session, dict):
        return queue_id == RANKED_SOLO_QUEUE
    my_team = session.get('myTeam')
    if not isinstance(my_team, list) or not my_team:
        return queue_id == RANKED_SOLO_QUEUE

    local_cell = session.get('localPlayerCellId')
    has_local = type(local_cell) is int and local_cell >= 0
    if not has_local:
        return queue_id == RANKED_SOLO_QUEUE
    teammates = [
        m for m in my_team
        if isinstance(m, dict)
        and not (type(m.get('cellId')) is int and m.get('cellId') == local_cell)
    ]
    if not teammates:
        return queue_id == RANKED_SOLO_QUEUE

    for member in teammates:
        vis = str(member.get('nameVisibilityType') or '').upper()
        if vis == 'HIDDEN':
            continue
        has_puuid = is_valid_puuid(member.get('puuid'))
        has_sid = _positive_int(member.get('summonerId')) is not None
        if has_puuid or has_sid:
            return False
    return True


def _int_or_none(value: Any) -> int | None:
    if type(value) is int:
        return value
    return None


def is_ranked_test_metadata(
    *,
    queue_id: int | None = None,
    game_mode: str | None = None,
    is_custom_game: bool | None = None,
    map_id: int | None = None,
) -> bool:
    """True strictly for Practice Tool or Summoner's Rift Custom Games (opt-in test gate).

    Strictly rejects Howling Abyss / Hextech ARAM (`KIWI`, `ARAM`, `CHERRY`, `mapId == 12`,
    or any non-SR `mapId != 11`) and all positive non-3140 queues (including Ranked 420/440,
    Normal 400/430/490, ARAM 450, Arena 1700/1710).
    """
    mode = str(game_mode or '').strip().upper()
    if mode in _DISALLOWED_TEST_MODES:
        return False
    if type(map_id) is int and map_id != SUMMONERS_RIFT_MAP_ID:
        return False
    if queue_id in RANKED_QUEUES or queue_id in (450, 1700, 1710):
        return False
    if type(queue_id) is int and queue_id > 0 and queue_id != PRACTICE_TOOL_QUEUE:
        return False
    # 1. Practice Tool (Summoner's Rift)
    if mode == 'PRACTICETOOL' or queue_id == PRACTICE_TOOL_QUEUE:
        return True
    # 2. Summoner's Rift Custom Game (5v5 draft/blind/1v1 with or without bots)
    if mode in ('CLASSIC', '') and (map_id is None or map_id == SUMMONERS_RIFT_MAP_ID):
        if is_custom_game is True:
            return queue_id in (None, 0, -1) or (type(queue_id) is int and queue_id <= 0)
        if is_custom_game is not False and queue_id in (0, -1) and (mode == 'CLASSIC' or map_id == SUMMONERS_RIFT_MAP_ID):
            return True
    return False


def is_ranked_test_event(ev: Any) -> bool:
    """Evaluate a state/draft event dict against the Summoner's Rift Custom / Practice Tool rule."""
    if not isinstance(ev, dict):
        return False
    draft = ev.get('draft') if isinstance(ev.get('draft'), dict) else {}
    bp = draft.get('bp') if isinstance(draft.get('bp'), dict) else {}

    # Strict early veto: if ANY nested layer declares a disallowed mode, non-SR map, or positive non-3140 queue, reject immediately.
    for container in (ev, draft, bp):
        mode = str(container.get('gameMode') or '').strip().upper()
        if mode in _DISALLOWED_TEST_MODES:
            return False
        mid = container.get('mapId')
        if type(mid) is int and mid != SUMMONERS_RIFT_MAP_ID:
            return False
        qid = container.get('queueId')
        if qid in RANKED_QUEUES or qid in (450, 1700, 1710):
            return False
        if type(qid) is int and qid > 0 and qid != PRACTICE_TOOL_QUEUE:
            return False

    queue_id = ev.get('queueId')
    if type(queue_id) is not int:
        queue_id = draft.get('queueId') if type(draft.get('queueId')) is int else bp.get('queueId')
    if type(queue_id) is not int:
        queue_id = None

    game_mode = ev.get('gameMode') or draft.get('gameMode') or bp.get('gameMode')
    map_id = ev.get('mapId')
    if type(map_id) is not int:
        map_id = draft.get('mapId') if type(draft.get('mapId')) is int else bp.get('mapId')
    if type(map_id) is not int:
        map_id = None

    is_custom = ev.get('isCustomGame')
    if not isinstance(is_custom, bool):
        is_custom = draft.get('isCustomGame') if isinstance(draft.get('isCustomGame'), bool) else bp.get('isCustomGame')
    if not isinstance(is_custom, bool):
        is_custom = None

    if ev.get('isRankedTest') is True or draft.get('isRankedTest') is True or bp.get('isRankedTest') is True:
        return True
    return is_ranked_test_metadata(
        queue_id=queue_id,
        game_mode=game_mode,
        is_custom_game=is_custom,
        map_id=map_id,
    )


def queue_metadata(
    gameflow_session: dict[str, Any] | None,
    *,
    champ_select_session: dict[str, Any] | None = None,
    lobby_session: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract normalized queue/mode metadata from `/lol-gameflow/v1/session` (+ optional `/lol-lobby/v2/lobby`)."""
    gf = gameflow_session if isinstance(gameflow_session, dict) else {}
    lb = lobby_session if isinstance(lobby_session, dict) else {}
    if not gf and not lb:
        return {
            'queueId': None,
            'queueType': None,
            'gameMode': None,
            'mapId': None,
            'isCustomGame': None,
            'isRanked': False,
            'isRankedSolo': False,
            'isRankedFlex': False,
            'isPracticeTool': False,
            'isRankedTest': False,
            'anonymousChampSelect': False,
        }
    game_data = gf.get('gameData') if isinstance(gf.get('gameData'), dict) else {}
    queue = game_data.get('queue') if isinstance(game_data.get('queue'), dict) else {}
    map_obj = gf.get('map') if isinstance(gf.get('map'), dict) else {}
    lobby_cfg = lb.get('gameConfig') if isinstance(lb.get('gameConfig'), dict) else {}

    gf_qid_raw = _int_or_none(queue.get('id'))
    gf_qid = gf_qid_raw if (gf_qid_raw is not None and gf_qid_raw >= -1) else None
    lb_qid_raw = _int_or_none(lobby_cfg.get('queueId'))
    lb_qid = lb_qid_raw if (lb_qid_raw is not None and lb_qid_raw >= -1) else None
    if gf_qid is not None and gf_qid > 0:
        qid = gf_qid
    elif lb_qid is not None and lb_qid > 0:
        qid = lb_qid
    elif gf_qid is not None:
        qid = gf_qid
    else:
        qid = lb_qid

    qtype = queue.get('type') if isinstance(queue.get('type'), str) and queue.get('type').strip() else None
    if qtype is None and isinstance(lobby_cfg.get('queueType'), str) and lobby_cfg.get('queueType').strip():
        qtype = lobby_cfg['queueType'].strip()

    gf_mode = None
    for cand in (queue.get('gameMode'), map_obj.get('gameMode'), game_data.get('gameMode')):
        if isinstance(cand, str) and cand.strip():
            gf_mode = cand.strip()
            break
    lb_mode = lobby_cfg.get('gameMode').strip() if isinstance(lobby_cfg.get('gameMode'), str) and lobby_cfg.get('gameMode').strip() else None
    if lb_mode and lb_mode.upper() == 'PRACTICETOOL' and (gf_mode is None or gf_mode.upper() == 'CLASSIC'):
        gmode = 'PRACTICETOOL'
    else:
        gmode = gf_mode or lb_mode

    map_id = (
        _positive_int(map_obj.get('id'))
        or _positive_int(queue.get('mapId'))
        or _positive_int(game_data.get('mapId'))
        or _positive_int(lobby_cfg.get('mapId'))
    )

    gf_custom = game_data.get('isCustomGame') if isinstance(game_data.get('isCustomGame'), bool) else None
    lb_custom = (
        lobby_cfg.get('isCustom') if isinstance(lobby_cfg.get('isCustom'), bool)
        else (lobby_cfg.get('isCustomGame') if isinstance(lobby_cfg.get('isCustomGame'), bool) else None)
    )
    if gf_custom is True or lb_custom is True:
        is_custom: bool | None = True
    elif gf_custom is False:
        is_custom = False
    else:
        is_custom = lb_custom

    is_solo = qid == RANKED_SOLO_QUEUE or qtype == 'RANKED_SOLO_5x5'
    is_flex = qid == RANKED_FLEX_QUEUE or qtype == 'RANKED_FLEX_SR'
    if qid is None or qid <= 0:
        if is_solo:
            qid = RANKED_SOLO_QUEUE
        elif is_flex:
            qid = RANKED_FLEX_QUEUE
    is_practice = (
        (str(gmode or '').upper() == 'PRACTICETOOL' or qid == PRACTICE_TOOL_QUEUE)
        and (map_id is None or map_id == SUMMONERS_RIFT_MAP_ID)
    )
    is_test = is_ranked_test_metadata(
        queue_id=qid,
        game_mode=gmode,
        is_custom_game=is_custom,
        map_id=map_id,
    )
    anon = (
        is_champ_select_anonymous(champ_select_session, queue_id=qid)
        if champ_select_session is not None else False
    )
    return {
        'queueId': qid,
        'queueType': qtype,
        'gameMode': gmode,
        'mapId': map_id,
        'isCustomGame': is_custom,
        'isRanked': is_solo or is_flex,
        'isRankedSolo': is_solo,
        'isRankedFlex': is_flex,
        'isPracticeTool': is_practice,
        'isRankedTest': is_test,
        'anonymousChampSelect': anon,
    }


def order_bp_team_members(
    members: Any,
    actions: Any = None,
) -> list[tuple[int, dict[str, Any]]]:
    """Order up to 5 BP team members by real client visual 1-5 pick order.

    Supports both Riot LCU pick-order swap semantics:
      - Mode A (`pickOrderSwaps`): `myTeam`/`theirTeam` array order stays unchanged while
        `actions` (`type == 'pick'`) swap `actorCellId` across pick turns.
      - Mode B (reordered team array / early phase without pick actions): falls back to
        the team array's own order when pick actions are absent for those cells.

    Always preserves each member's original `cellId`; returns `[(visual_slot_idx, member), ...]`.
    """
    if not isinstance(members, list):
        return []
    indexed: list[tuple[int, dict[str, Any]]] = [
        (orig_idx, member)
        for orig_idx, member in enumerate(members[:5])
        if isinstance(member, dict)
    ]
    if not indexed:
        return []

    member_cells = {
        m.get('cellId')
        for _, m in indexed
        if type(m.get('cellId')) is int
    }

    pick_rank_by_cell: dict[int, tuple[int, int, int]] = {}
    if member_cells and isinstance(actions, list):
        for group_idx, group in enumerate(actions):
            if not isinstance(group, list):
                continue
            for act_idx, action in enumerate(group):
                if not isinstance(action, dict) or action.get('type') != 'pick':
                    continue
                actor = action.get('actorCellId')
                if type(actor) is not int or actor not in member_cells:
                    continue
                if actor in pick_rank_by_cell:
                    continue
                raw_turn = action.get('pickTurn')
                turn_key = raw_turn if type(raw_turn) is int else 0
                pick_rank_by_cell[actor] = (group_idx, turn_key, act_idx)

    if pick_rank_by_cell:
        indexed.sort(
            key=lambda pair: (
                0 if pair[1].get('cellId') in pick_rank_by_cell else 1,
                pick_rank_by_cell.get(pair[1].get('cellId'), (9999, 9999, 9999)),
                pair[0],
            )
        )

    return [(visual_idx, member) for visual_idx, (_, member) in enumerate(indexed)]


def parse_bp_session(
    session: dict[str, Any] | None,
    *,
    queue_id: int | None = None,
    is_ranked_test: bool = False,
    game_mode: str | None = None,
    is_custom_game: bool | None = None,
    map_id: int | None = None,
) -> dict[str, Any] | None:
    """Parse `/lol-champ-select/v1/session` into a non-PII BP state for counter analysis.

    Determines locked champions strictly from completed pick actions (`completed: true`)
    or finalization/game-starting phase with `championId > 0`. Hovered/intent champions
    with `completed: false` are NOT marked as locked.
    Orders both teams by real client visual 1-5 pick order (`actions` pick turns -> team array fallback).
    """
    if not isinstance(session, dict):
        return None

    local_cell = session.get('localPlayerCellId')
    has_local = type(local_cell) is int and local_cell >= 0

    timer = session.get('timer') if isinstance(session.get('timer'), dict) else {}
    timer_phase = str(timer.get('phase') or '').upper()
    actions = session.get('actions') if isinstance(session.get('actions'), list) else []

    completed_pick_by_cell: dict[int, int] = {}
    has_any_pick_action: set[int] = set()
    bans_set: set[int] = set()
    has_pending_bans = timer_phase == 'PLANNING'
    saw_ban_action = False

    for group in actions:
        if not isinstance(group, list):
            continue
        for action in group:
            if not isinstance(action, dict):
                continue
            atype = action.get('type')
            cid = _positive_int(action.get('championId'))
            actor = action.get('actorCellId')
            done = action.get('completed') is True
            if atype == 'ban':
                saw_ban_action = True
                if done and cid:
                    bans_set.add(cid)
                elif not done:
                    has_pending_bans = True
            elif atype == 'pick' and type(actor) is int:
                has_any_pick_action.add(actor)
                if done and cid:
                    completed_pick_by_cell[actor] = cid

    bans_obj = session.get('bans') if isinstance(session.get('bans'), dict) else {}
    for key in ('myTeamBans', 'theirTeamBans'):
        for raw_cid in bans_obj.get(key) or ():
            cid = _positive_int(raw_cid)
            if cid:
                bans_set.add(cid)

    final_phase = timer_phase in ('FINALIZATION', 'GAME_STARTING')

    def _parse_team(members: Any, *, allow_self: bool) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for idx, member in order_bp_team_members(members, actions):
            cell = member.get('cellId')
            cell_id = cell if type(cell) is int else None
            member_cid = _positive_int(member.get('championId'))
            action_cid = completed_pick_by_cell.get(cell_id) if cell_id is not None else None
            explicit_locked = (
                member.get('locked') is True
                or member.get('isLocked') is True
                or member.get('completed') is True
            )
            if action_cid is not None:
                # If a champion swap occurred after lock, member.championId holds the swapped hero.
                cid = member_cid or action_cid
                locked = True
            elif final_phase and member_cid:
                cid = member_cid
                locked = True
            elif explicit_locked and member_cid:
                cid = member_cid
                locked = True
            elif not actions and member_cid:
                # During PLANNING/BAN_PICK with empty actions, a positive championId is a hover (not locked).
                cid = member_cid
                locked = timer_phase not in ('PLANNING', 'BAN_PICK')
            elif cell_id is not None and cell_id not in has_any_pick_action and member_cid and timer_phase not in ('PLANNING', 'BAN_PICK'):
                cid = member_cid
                locked = True
            else:
                cid = member_cid
                locked = False
            assigned = normalize_lane(member.get('assignedPosition'))
            rows.append({
                'slot': idx,
                'pickOrder': idx,
                'cellId': cell_id,
                'championId': cid,
                'locked': locked,
                'assignedPosition': assigned,
                'isSelf': bool(allow_self and has_local and cell_id == local_cell),
            })
        return rows

    my_team = _parse_team(session.get('myTeam'), allow_self=True)
    their_team = _parse_team(session.get('theirTeam'), allow_self=False)
    picked_ids = sorted({
        slot['championId']
        for slot in (*my_team, *their_team)
        if slot['locked'] and slot['championId']
    })
    is_ranked = queue_id in RANKED_QUEUES
    effective_test = bool(is_ranked_test) and not is_ranked

    out = {
        'queueId': queue_id,
        'isRanked': is_ranked,
        'isRankedTest': effective_test,
        'anonymous': is_champ_select_anonymous(session, queue_id=queue_id),
        'timerPhase': timer_phase,
        'hasPendingBans': bool(has_pending_bans) if (saw_ban_action or timer_phase == 'PLANNING') else (
            timer_phase not in ('FINALIZATION', 'GAME_STARTING') and not picked_ids and len(bans_set) < 10
        ),
        'myTeam': my_team,
        'theirTeam': their_team,
        'bans': sorted(bans_set),
        'pickedIds': picked_ids,
    }
    if game_mode:
        out['gameMode'] = game_mode
    if isinstance(is_custom_game, bool):
        out['isCustomGame'] = is_custom_game
    if type(map_id) is int and map_id > 0:
        out['mapId'] = map_id
    return out


def champion_lane_rates(champion_id: int, snapshot: dict[str, Any]) -> dict[str, float]:
    """Return normalized role rates {lane: share} for a champion from the counter snapshot."""
    entry = ((snapshot or {}).get('champions') or {}).get(str(champion_id))
    if not isinstance(entry, dict):
        return {}
    lanes = entry.get('lanes') or {}
    rates: dict[str, float] = {}
    for lane, info in lanes.items():
        if lane not in CANONICAL_LANES or not isinstance(info, dict):
            continue
        val = info.get('roleRate')
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val) and val > 0:
            rates[lane] = float(val)
    total = sum(rates.values())
    if total <= 0:
        # Fall back to any lane that at least has counter rows.
        present = [lane for lane, info in lanes.items() if lane in CANONICAL_LANES and (info.get('counters') or ())]
        if not present:
            return {}
        share = 1.0 / len(present)
        return {lane: share for lane in present}
    return {lane: val / total for lane, val in rates.items()}


def is_flex_champion(champion_id: int, snapshot: dict[str, Any]) -> bool:
    """True if champion has >= 2 viable lanes with role rate >= 15%."""
    rates = champion_lane_rates(champion_id, snapshot)
    viable = sorted(rates.values(), reverse=True)
    return len(viable) >= 2 and viable[1] >= FLEX_SECOND_LANE_MIN_RATE


def primary_lane(champion_id: int, snapshot: dict[str, Any]) -> str | None:
    rates = champion_lane_rates(champion_id, snapshot)
    if not rates:
        return None
    return max(rates.items(), key=lambda item: (item[1], -CANONICAL_LANES.index(item[0])))[0]


def champion_available_lanes(champion_id: int, snapshot: dict[str, Any]) -> list[str]:
    """Return canonical lanes that have non-empty counter rows for `champion_id`."""
    entry = ((snapshot or {}).get('champions') or {}).get(str(champion_id))
    if not isinstance(entry, dict):
        return []
    lanes = entry.get('lanes') or {}
    return [
        lane for lane in CANONICAL_LANES
        if isinstance(lanes.get(lane), dict) and bool(lanes[lane].get('counters'))
    ]


def _normalize_side_name(side: Any) -> str | None:
    if side in ('myTeam', 'left', 'ally', 'allies'):
        return 'myTeam'
    if side in ('theirTeam', 'right', 'enemy', 'enemies'):
        return 'theirTeam'
    return None


def _unpack_manual_entry(value: Any) -> tuple[int | None, str | None, int | None, str | None]:
    """Accept `(champion_id, lane)`, `{'championId', 'lane', 'cellId', 'baseAssignedPosition'}`, or bare lane string."""
    if isinstance(value, str):
        return None, normalize_lane(value), None, None
    if isinstance(value, (tuple, list)) and len(value) >= 2:
        cid = _positive_int(value[0])
        lane = normalize_lane(value[1])
        cell_id = value[2] if len(value) >= 3 and type(value[2]) is int else None
        base_pos = normalize_lane(value[3]) if len(value) >= 4 else None
        return cid, lane, cell_id, base_pos
    if isinstance(value, dict):
        cid = _positive_int(value.get('championId'))
        lane = normalize_lane(value.get('lane'))
        raw_cell = value.get('cellId')
        cell_id = raw_cell if type(raw_cell) is int else None
        base_pos = normalize_lane(value.get('baseAssignedPosition'))
        return cid, lane, cell_id, base_pos
    return None, None, None, None


def prune_manual_lanes(
    manual_lanes: dict[Any, Any] | None,
    bp_state: dict[str, Any] | None,
) -> dict[tuple[str, int], dict[str, Any]]:
    """Keep only valid manual lane overrides matching currently locked slots & championIds.

    Tracks players across pick-order swaps by `cellId` (or unique `championId`) FIRST before
    falling back to `slot`, automatically migrating the override to the player's new slot.
    Automatically drops overrides when a slot unlocks, swaps to a different championId,
    belongs to a different cellId/lobby, or receives a genuinely new `assignedPosition`
    (e.g. via `positionSwaps`).
    """
    if not isinstance(manual_lanes, dict) or not isinstance(bp_state, dict):
        return {}
    by_side_slot: dict[tuple[str, int], dict[str, Any]] = {}
    by_side_cell: dict[tuple[str, int], dict[str, Any]] = {}
    by_side_champ: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for side in ('myTeam', 'theirTeam'):
        for idx, slot in enumerate((bp_state.get(side) or [])[:5]):
            if not isinstance(slot, dict):
                continue
            slot_idx = int(slot.get('slot', idx))
            by_side_slot[(side, slot_idx)] = slot
            cid_cell = slot.get('cellId')
            if type(cid_cell) is int:
                by_side_cell[(side, cid_cell)] = slot
            cur_c = _positive_int(slot.get('championId'))
            if cur_c is not None:
                by_side_champ.setdefault((side, cur_c), []).append(slot)

    cleaned: dict[tuple[str, int], dict[str, Any]] = {}
    for raw_key, raw_val in manual_lanes.items():
        if not isinstance(raw_key, (tuple, list)) or len(raw_key) != 2:
            continue
        side = _normalize_side_name(raw_key[0])
        if side is None or type(raw_key[1]) is not int:
            continue
        slot_ref = raw_key[1]
        saved_cid, lane, saved_cell, saved_base_pos = _unpack_manual_entry(raw_val)
        if lane not in CANONICAL_LANES:
            continue
        slot = None
        if saved_cell is not None:
            # Identity-first lookup: follows the player cleanly when pick order swaps!
            slot = by_side_cell.get((side, saved_cell))
        else:
            slot = by_side_slot.get((side, slot_ref))
            if slot is None and (side, slot_ref) in by_side_cell:
                slot = by_side_cell[(side, slot_ref)]
            # If slot_ref now holds a different champion (pick-order swap without saved_cell),
            # try locating the same locked champion uniquely on that side.
            if (
                saved_cid is not None
                and (slot is None or _positive_int(slot.get('championId')) != saved_cid)
            ):
                champ_matches = by_side_champ.get((side, saved_cid)) or ()
                if len(champ_matches) == 1:
                    slot = champ_matches[0]
        if slot is None or not slot.get('locked'):
            continue
        cur_cid = _positive_int(slot.get('championId'))
        if not cur_cid:
            continue
        if saved_cid is not None and saved_cid != cur_cid:
            continue
        cur_cell = slot.get('cellId') if type(slot.get('cellId')) is int else None
        if saved_cell is not None and cur_cell is not None and saved_cell != cur_cell:
            continue
        cur_assigned = normalize_lane(slot.get('assignedPosition'))
        if (
            side == 'myTeam'
            and saved_base_pos is not None
            and cur_assigned is not None
            and cur_assigned != saved_base_pos
        ):
            # Official assignedPosition changed via positionSwaps: clear stale manual override.
            continue
        slot_idx = int(slot.get('slot', slot_ref))
        entry_out: dict[str, Any] = {
            'championId': cur_cid,
            'lane': lane,
            'cellId': cur_cell,
        }
        if cur_assigned is not None:
            entry_out['baseAssignedPosition'] = cur_assigned
        cleaned[(side, slot_idx)] = entry_out
    return cleaned


def _extract_side_manual_lanes(
    team_slots: list[dict[str, Any]],
    manual_lanes: dict[Any, Any] | None,
) -> dict[int, str]:
    """Resolve slot-indexed manual lanes `{slot_idx: lane}` for one team."""
    if not isinstance(manual_lanes, dict) or not manual_lanes:
        return {}
    by_slot: dict[int, dict[str, Any]] = {}
    by_cell: dict[int, dict[str, Any]] = {}
    by_champ: dict[int, list[dict[str, Any]]] = {}
    for idx, slot in enumerate(team_slots[:5]):
        if not isinstance(slot, dict):
            continue
        s_idx = int(slot.get('slot', idx))
        by_slot[s_idx] = slot
        cell = slot.get('cellId')
        if type(cell) is int:
            by_cell[cell] = slot
        cur_c = _positive_int(slot.get('championId'))
        if cur_c is not None:
            by_champ.setdefault(cur_c, []).append(slot)

    resolved: dict[int, str] = {}
    for raw_key, raw_val in manual_lanes.items():
        if type(raw_key) is not int:
            continue
        saved_cid, lane, saved_cell, saved_base_pos = _unpack_manual_entry(raw_val)
        if lane not in CANONICAL_LANES:
            continue
        slot = by_cell.get(saved_cell) if saved_cell is not None else (by_slot.get(raw_key) or by_cell.get(raw_key))
        if (
            saved_cell is None
            and saved_cid is not None
            and (slot is None or _positive_int(slot.get('championId')) != saved_cid)
        ):
            champ_matches = by_champ.get(saved_cid) or ()
            if len(champ_matches) == 1:
                slot = champ_matches[0]
        if not slot or not slot.get('locked'):
            continue
        cur_cid = _positive_int(slot.get('championId'))
        if not cur_cid or (saved_cid is not None and saved_cid != cur_cid):
            continue
        cur_cell = slot.get('cellId') if type(slot.get('cellId')) is int else None
        if saved_cell is not None and cur_cell is not None and saved_cell != cur_cell:
            continue
        cur_assigned = normalize_lane(slot.get('assignedPosition'))
        if saved_base_pos is not None and cur_assigned is not None and cur_assigned != saved_base_pos:
            continue
        resolved[int(slot.get('slot', raw_key))] = lane
    return resolved


def infer_team_lanes(
    team_slots: list[dict[str, Any]],
    snapshot: dict[str, Any],
    *,
    trust_assigned: bool = False,
    manual_lanes: dict[Any, Any] | None = None,
) -> dict[int, dict[str, Any]]:
    """Infer most likely lane for every locked champion in a team.

    Priority order:
      1. Manual user overrides (`manual_lanes`) ALWAYS win (even if two slots intentionally
         share the same lane). Manually pinned lanes are marked occupied (`taken_lanes`) so
         remaining non-manual slots automatically re-solve without colliding.
      2. For allies (`trust_assigned=True`): honor LCU `assignedPosition` when present,
         unoccupied (or not clearly swappable), and supported by counter data; fall back to
         primary lane / joint inference otherwise.
      3. For remaining slots (including all non-manual enemies): solve exact maximum-log-
         likelihood injective assignment over the unoccupied canonical lanes.
    """
    locked = [slot for slot in team_slots if slot.get('locked') and slot.get('championId')]
    if not locked:
        return {}

    champions_map = (snapshot or {}).get('champions') or {}
    manual_map = _extract_side_manual_lanes(team_slots, manual_lanes)
    resolved: dict[int, dict[str, Any]] = {}
    taken_lanes: set[str] = set()
    to_infer: list[dict[str, Any]] = []

    # Pass 1: Lock in all user manual overrides first so their lanes propagate as occupied.
    for slot in locked:
        idx = int(slot['slot'])
        cid = int(slot['championId'])
        if idx in manual_map:
            m_lane = manual_map[idx]
            flex = is_flex_champion(cid, snapshot)
            resolved[idx] = {
                'lane': m_lane,
                'source': 'manual',
                'isFlex': flex,
                'isManual': True,
                'showLaneBadge': True,
            }
            taken_lanes.add(m_lane)

    # Pass 2: Resolve non-manual slots (assigned positions for allies, or queue for joint inference).
    for slot in locked:
        idx = int(slot['slot'])
        if idx in resolved:
            continue
        cid = int(slot['championId'])
        assigned = normalize_lane(slot.get('assignedPosition')) if trust_assigned else None
        rates = champion_lane_rates(cid, snapshot)
        flex = is_flex_champion(cid, snapshot)
        champ_lanes = (champions_map.get(str(cid)) or {}).get('lanes') or {}

        if assigned:
            assigned_rate = rates.get(assigned, 0.0)
            has_assigned_counters = bool((champ_lanes.get(assigned) or {}).get('counters'))
            top_lane = primary_lane(cid, snapshot)
            top_rate = rates.get(top_lane, 0.0) if top_lane else 0.0
            # Detect obvious role swap: assigned lane has 0% presence and no counter data,
            # while champion overwhelmingly belongs to another lane (>= 70%).
            obvious_swap = (not has_assigned_counters and assigned_rate < 0.03 and top_lane is not None and top_rate >= 0.70)
            # If another ally was manually placed in this lane, defer to joint inference when
            # this champion has another viable lane so role swaps propagate smoothly.
            other_viable = any(
                lane != assigned and lane not in taken_lanes and rate >= FLEX_SECOND_LANE_MIN_RATE
                for lane, rate in rates.items()
            )
            taken_conflict = assigned in taken_lanes and (other_viable or assigned_rate < 0.70)
            if not obvious_swap and not taken_conflict:
                resolved[idx] = {
                    'lane': assigned,
                    'source': 'assigned',
                    'isFlex': flex,
                    'isManual': False,
                    'showLaneBadge': False,
                }
                taken_lanes.add(assigned)
                continue
        to_infer.append(slot)

    if to_infer:
        # Exact optimal injective matching over unoccupied lanes (at most 5! = 120 permutations).
        available_lanes = [lane for lane in CANONICAL_LANES if lane not in taken_lanes]
        if len(to_infer) > len(available_lanes):
            available_lanes = list(CANONICAL_LANES)

        prob_tables: list[dict[str, float]] = [
            champion_lane_rates(int(slot['championId']), snapshot)
            for slot in to_infer
        ]

        best_score = float('-inf')
        best_perm: tuple[str, ...] | None = None
        for perm in itertools.permutations(available_lanes, len(to_infer)):
            score = 0.0
            for rates, lane in zip(prob_tables, perm):
                p = rates.get(lane, 0.0) if rates else 0.2
                score += math.log(max(p, _EPSILON_PROB))
            if score > best_score:
                best_score = score
                best_perm = perm

        if best_perm is None:
            best_perm = tuple(available_lanes[:len(to_infer)])

        for slot, lane in zip(to_infer, best_perm):
            idx = int(slot['slot'])
            cid = int(slot['championId'])
            flex = is_flex_champion(cid, snapshot)
            champ_lanes = (champions_map.get(str(cid)) or {}).get('lanes') or {}
            chosen_lane = lane
            # If the assigned/inferred lane has zero counter rows, fall back to champion's primary lane with data.
            if not (champ_lanes.get(chosen_lane) or {}).get('counters'):
                fallback = primary_lane(cid, snapshot)
                if fallback and (champ_lanes.get(fallback) or {}).get('counters'):
                    chosen_lane = fallback
            was_swapped = bool(trust_assigned and slot.get('assignedPosition'))
            resolved[idx] = {
                'lane': chosen_lane,
                'source': 'swap-fallback' if was_swapped else 'inferred',
                'isFlex': flex,
                'isManual': False,
                'showLaneBadge': bool(flex or was_swapped),
            }

    return resolved


def top_counters_for_champion(
    champion_id: int,
    lane: str | None,
    snapshot: dict[str, Any],
    *,
    excluded_ids: set[int] | frozenset[int] = frozenset(),
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Return up to `limit` available counter champions after filtering bans & picks."""
    entry = ((snapshot or {}).get('champions') or {}).get(str(champion_id))
    if not isinstance(entry, dict):
        return []
    lanes = entry.get('lanes') or {}
    lane_info = lanes.get(lane) if lane else None
    if not lane_info or not lane_info.get('counters'):
        fallback = primary_lane(champion_id, snapshot)
        lane_info = lanes.get(fallback) if fallback else None
    if not isinstance(lane_info, dict):
        return []

    blocked = set(excluded_ids) | {int(champion_id)}
    result: list[dict[str, Any]] = []
    for row in lane_info.get('counters') or ():
        if not isinstance(row, dict):
            continue
        cid = _positive_int(row.get('championId'))
        if not cid or cid in blocked:
            continue
        result.append({
            'championId': cid,
            'counterWinRate': float(row.get('counterWinRate') or 0.5),
            'delta': float(row.get('delta') or 0.0),
            'games': int(row.get('games') or 0),
            'consensus': bool(row.get('consensus')),
            'confidence': str(row.get('confidence') or 'single_source'),
        })
        if len(result) >= limit:
            break
    return result


def compute_bp_counters(
    bp_state: dict[str, Any] | None,
    snapshot: dict[str, Any] | None = None,
    *,
    source: str = DEFAULT_SOURCE,
    limit: int = 3,
    manual_lanes: dict[Any, Any] | None = None,
) -> dict[str, Any]:
    """Compute Top 3 counter recommendations for both sides of a Ranked BP session.

    Semantics on BOTH sides: "who counters this locked champion most".
    Excludes all banned champions and all locked champions across both teams,
    dynamically backfilling from the Top 10~15 offline list.
    Supports per-slot `manual_lanes` overrides with automatic stale pruning and
    constraint propagation for remaining non-manual slots.
    """
    if not isinstance(bp_state, dict):
        return {'active': False, 'myTeam': [], 'theirTeam': [], 'excludedIds': []}

    snap = snapshot if snapshot is not None else load_counter_snapshot(source)
    my_slots = bp_state.get('myTeam') or []
    their_slots = bp_state.get('theirTeam') or []

    bans = {int(c) for c in (bp_state.get('bans') or ()) if _positive_int(c)}
    picked = {
        int(slot['championId'])
        for slot in (*my_slots, *their_slots)
        if slot.get('locked') and _positive_int(slot.get('championId'))
    }
    excluded = bans | picked

    pruned_manual = prune_manual_lanes(manual_lanes, bp_state)
    my_manual = {slot_idx: entry for (side, slot_idx), entry in pruned_manual.items() if side == 'myTeam'}
    their_manual = {slot_idx: entry for (side, slot_idx), entry in pruned_manual.items() if side == 'theirTeam'}

    my_lanes = infer_team_lanes(my_slots, snap, trust_assigned=True, manual_lanes=my_manual)
    their_lanes = infer_team_lanes(their_slots, snap, trust_assigned=False, manual_lanes=their_manual)

    def _auto_lane_for(
        slots: list[dict[str, Any]],
        side_manual: dict[int, dict[str, Any]],
        idx: int,
        lane_meta: dict[str, Any],
        *,
        trust_assigned: bool,
    ) -> str | None:
        if not lane_meta.get('isManual'):
            return lane_meta.get('lane')
        # Compute exact lane this slot would revert to if switched back to 'auto'
        # while keeping other manual pins intact.
        without_self = {k: v for k, v in side_manual.items() if k != idx}
        reverted = infer_team_lanes(slots, snap, trust_assigned=trust_assigned, manual_lanes=without_self)
        return (reverted.get(idx) or {}).get('lane')

    def _build_side(
        side_name: str,
        slots: list[dict[str, Any]],
        lane_map: dict[int, dict[str, Any]],
        side_manual: dict[int, dict[str, Any]],
        *,
        trust_assigned: bool,
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for idx in range(5):
            slot = slots[idx] if idx < len(slots) else {'slot': idx, 'championId': None, 'locked': False}
            locked = bool(slot.get('locked') and _positive_int(slot.get('championId')))
            cid = int(slot['championId']) if locked else None
            lane_meta = lane_map.get(idx) or {}
            lane = lane_meta.get('lane')
            is_manual = bool(lane_meta.get('isManual'))
            is_flex = bool(lane_meta.get('isFlex'))
            auto_lane = (
                _auto_lane_for(slots, side_manual, idx, lane_meta, trust_assigned=trust_assigned)
                if locked and cid else None
            )
            avail_lanes = champion_available_lanes(cid, snap) if locked and cid else []
            counters = (
                top_counters_for_champion(cid, lane, snap, excluded_ids=excluded, limit=limit)
                if locked and cid else []
            )
            out.append({
                'slot': idx,
                'pickOrder': slot.get('pickOrder', idx),
                'cellId': slot.get('cellId'),
                'championId': cid,
                'locked': locked,
                'isSelf': bool(slot.get('isSelf')),
                'assignedPosition': slot.get('assignedPosition'),
                'lane': lane,
                'laneLabel': LANE_LABELS_ZH.get(lane, '') if lane else '',
                'laneFullLabel': LANE_FULL_LABELS_ZH.get(lane, '') if lane else '',
                'autoLane': auto_lane,
                'autoLaneLabel': LANE_LABELS_ZH.get(auto_lane, '') if auto_lane else '',
                'laneSource': lane_meta.get('source'),
                'isManualLane': is_manual,
                'isFlex': is_flex,
                'isFlexUnpinned': bool(side_name == 'theirTeam' and is_flex and not is_manual),
                'availableLanes': avail_lanes,
                'showLaneBadge': bool(lane_meta.get('showLaneBadge')),
                'counters': counters,
            })
        return out

    my_out = _build_side('myTeam', my_slots, my_lanes, my_manual, trust_assigned=True)
    their_out = _build_side('theirTeam', their_slots, their_lanes, their_manual, trust_assigned=False)
    has_any_locked = any(s['locked'] for s in (*my_out, *their_out))
    return {
        'active': has_any_locked,
        'queueId': bp_state.get('queueId'),
        'source': snap.get('source', source),
        'excludedIds': sorted(excluded),
        'myTeam': my_out,
        'theirTeam': their_out,
    }


def clear_late_pick_cache() -> None:
    """Clear pre-indexed late-pick candidate tables (called on ranked snapshot hot-reload)."""
    _LATE_PICK_INDEX_CACHE.clear()


def _get_late_pick_index(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Return cached per-lane candidate list & O(1) counter-delta lookup table for `snapshot`."""
    champs = (snapshot or {}).get('champions')
    champs_map = champs if isinstance(champs, dict) else {}
    n_champs = len(champs_map)
    for cached_snap, cached_len, cached_idx in _LATE_PICK_INDEX_CACHE:
        if cached_snap is snapshot and cached_len == n_champs:
            return cached_idx

    lane_candidates: dict[str, list[tuple[int, float, float]]] = {ln: [] for ln in CANONICAL_LANES}
    direct_counters: dict[tuple[int, str], dict[int, float]] = {}

    for raw_cid, entry in champs_map.items():
        if not isinstance(entry, dict):
            continue
        cid = _positive_int(entry.get('id'))
        if cid is None and isinstance(raw_cid, str) and raw_cid.isdigit():
            cid = int(raw_cid)
        if not cid:
            continue
        lanes = entry.get('lanes')
        if not isinstance(lanes, dict) or not lanes:
            continue

        base_wr_raw = entry.get('baseWinRate')
        base_wr = (
            float(base_wr_raw)
            if isinstance(base_wr_raw, (int, float)) and not isinstance(base_wr_raw, bool) and 0.0 < float(base_wr_raw) < 1.0
            else 0.5
        )

        # Normalize role rates across valid canonical lanes for candidate eligibility.
        raw_rates: dict[str, float] = {}
        for ln, info in lanes.items():
            if ln in CANONICAL_LANES and isinstance(info, dict):
                rr = info.get('roleRate')
                if isinstance(rr, (int, float)) and not isinstance(rr, bool) and math.isfinite(rr) and rr > 0:
                    raw_rates[ln] = float(rr)
        rate_sum = sum(raw_rates.values())
        top_lane = (
            max(raw_rates.items(), key=lambda kv: (kv[1], -CANONICAL_LANES.index(kv[0])))[0]
            if raw_rates else None
        )

        for ln, info in lanes.items():
            if ln not in CANONICAL_LANES or not isinstance(info, dict):
                continue
            norm_rr = (raw_rates[ln] / rate_sum) if (rate_sum > 0 and ln in raw_rates) else (1.0 / max(1, len(lanes)))
            lwr_raw = info.get('winRate')
            lwr = (
                float(lwr_raw)
                if isinstance(lwr_raw, (int, float)) and not isinstance(lwr_raw, bool) and 0.0 < float(lwr_raw) < 1.0
                else base_wr
            )
            if norm_rr >= LATE_PICK_MIN_ROLE_RATE or ln == top_lane or not raw_rates:
                lane_candidates[ln].append((cid, lwr, norm_rr))

            cmap: dict[int, tuple[float, bool]] = {}
            for row in info.get('counters') or ():
                if not isinstance(row, dict):
                    continue
                cnt_id = _positive_int(row.get('championId'))
                d = row.get('delta')
                if cnt_id and isinstance(d, (int, float)) and not isinstance(d, bool) and math.isfinite(float(d)):
                    cmap[cnt_id] = (float(d), bool(row.get('consensus')))
            if cmap:
                direct_counters[(cid, ln)] = cmap

    index = {
        'laneCandidates': lane_candidates,
        'directCounters': direct_counters,
    }
    _LATE_PICK_INDEX_CACHE.append((snapshot, n_champs, index))
    if len(_LATE_PICK_INDEX_CACHE) > 4:
        _LATE_PICK_INDEX_CACHE.pop(0)
    return index


def _inactive_late_pick(
    *,
    lane: str | None = None,
    my_locked: int = 0,
    their_locked: int = 0,
    reason: str = '',
) -> dict[str, Any]:
    return {
        'active': False,
        'reason': reason,
        'lane': lane,
        'laneLabel': LANE_LABELS_ZH.get(lane or '', ''),
        'laneFullLabel': LANE_FULL_LABELS_ZH.get(lane or '', ''),
        'enemyLaneChampionId': None,
        'myLockedCount': my_locked,
        'theirLockedCount': their_locked,
        'totalLockedCount': my_locked + their_locked,
        'compNeeds': [],
        'recommendations': [],
    }


def compute_bp_late_pick_recommendations(
    bp_state: dict[str, Any] | None,
    *,
    counter_snapshot: dict[str, Any] | None = None,
    insights_snapshot: dict[str, Any] | None = None,
    source: str = DEFAULT_SOURCE,
    manual_lanes: dict[Any, Any] | None = None,
    precomputed_counters: dict[str, Any] | None = None,
    limit: int = 3,
    allow_test: bool = False,
) -> dict[str, Any]:
    """Compute conservative late-pick Top 3 champion recommendations for the local player (<1ms).

    Strict trigger gate (never fires during early blind-pick or after local player locks):
      - Ranked queue (`420`/`440`, `isRanked=True`) in active pick phase
      - Local player NOT yet locked and has a known canonical lane
      - Late-pick threshold: `total_locked >= 6` OR (`my_locked >= 3` and `their_locked >= 3`)

    Conservative weighted formula (pure in-memory lookup, zero network):
      - 58% Same-lane hard matchup (dual-source counter delta vs locked enemy laner;
        smoothly falls back to lane meta base strength when enemy laner isn't locked yet)
      - 27% Full-team real ally synergy (mean OP.GG 5-lane Bayesian-smoothed `shrunkDelta`
        across currently locked teammates)
      - 15% Ally comp structural need (strictly capped bonus only when locked allies have
        clear imbalance: 3+ pure AD / 3+ pure AP / 0 frontline / 0 engage)
    """
    if not isinstance(bp_state, dict):
        return _inactive_late_pick(reason='no_session')
    if not (
        bp_state.get('isRanked')
        or bp_state.get('queueId') in RANKED_QUEUES
        or (allow_test and bp_state.get('isRankedTest'))
    ):
        return _inactive_late_pick(reason='not_ranked')
    if str(bp_state.get('timerPhase') or '').upper() in ('FINALIZATION', 'GAME_STARTING'):
        return _inactive_late_pick(reason='finalization')

    my_raw = bp_state.get('myTeam') or []
    their_raw = bp_state.get('theirTeam') or []
    self_raw = next((s for s in my_raw if isinstance(s, dict) and s.get('isSelf')), None)
    if self_raw is None:
        return _inactive_late_pick(reason='no_self')
    if self_raw.get('locked') and _positive_int(self_raw.get('championId')):
        return _inactive_late_pick(reason='self_locked')

    my_lane = normalize_lane(self_raw.get('assignedPosition'))
    if my_lane not in CANONICAL_LANES:
        return _inactive_late_pick(reason='unknown_lane')

    my_locked_raw = [s for s in my_raw if isinstance(s, dict) and s.get('locked') and _positive_int(s.get('championId'))]
    their_locked_raw = [s for s in their_raw if isinstance(s, dict) and s.get('locked') and _positive_int(s.get('championId'))]
    my_locked_cnt = len(my_locked_raw)
    their_locked_cnt = len(their_locked_raw)
    total_locked_cnt = my_locked_cnt + their_locked_cnt

    if not (
        total_locked_cnt >= LATE_PICK_MIN_TOTAL_LOCKED
        or (my_locked_cnt >= LATE_PICK_MIN_SIDE_LOCKED and their_locked_cnt >= LATE_PICK_MIN_SIDE_LOCKED)
    ):
        return _inactive_late_pick(
            lane=my_lane,
            my_locked=my_locked_cnt,
            their_locked=their_locked_cnt,
            reason='early_pick',
        )

    from ranked_insights import get_champion_tags, load_insights_snapshot, lookup_ally_synergy

    c_snap = counter_snapshot if counter_snapshot is not None else load_counter_snapshot(source)
    i_snap = insights_snapshot if insights_snapshot is not None else load_insights_snapshot()
    index = _get_late_pick_index(c_snap)
    candidates = index['laneCandidates'].get(my_lane) or []
    if not candidates:
        return _inactive_late_pick(
            lane=my_lane,
            my_locked=my_locked_cnt,
            their_locked=their_locked_cnt,
            reason='no_candidates',
        )

    # Resolve locked teammates' and enemies' lanes (reusing precomputed counters when supplied).
    if isinstance(precomputed_counters, dict) and precomputed_counters.get('myTeam') is not None:
        my_resolved = precomputed_counters.get('myTeam') or []
        their_resolved = precomputed_counters.get('theirTeam') or []
    else:
        pruned_manual = prune_manual_lanes(manual_lanes, bp_state)
        my_manual = {slot_idx: entry for (side, slot_idx), entry in pruned_manual.items() if side == 'myTeam'}
        their_manual = {slot_idx: entry for (side, slot_idx), entry in pruned_manual.items() if side == 'theirTeam'}
        my_lmap = infer_team_lanes(my_raw, c_snap, trust_assigned=True, manual_lanes=my_manual)
        their_lmap = infer_team_lanes(their_raw, c_snap, trust_assigned=False, manual_lanes=their_manual)
        my_resolved = [
            {
                'slot': int(s.get('slot', i)),
                'championId': _positive_int(s.get('championId')),
                'locked': bool(s.get('locked') and _positive_int(s.get('championId'))),
                'isSelf': bool(s.get('isSelf')),
                'lane': (my_lmap.get(int(s.get('slot', i))) or {}).get('lane'),
            }
            for i, s in enumerate(my_raw[:5]) if isinstance(s, dict)
        ]
        their_resolved = [
            {
                'slot': int(s.get('slot', i)),
                'championId': _positive_int(s.get('championId')),
                'locked': bool(s.get('locked') and _positive_int(s.get('championId'))),
                'lane': (their_lmap.get(int(s.get('slot', i))) or {}).get('lane'),
            }
            for i, s in enumerate(their_raw[:5]) if isinstance(s, dict)
        ]

    bans = {int(c) for c in (bp_state.get('bans') or ()) if _positive_int(c)}
    picked = {
        int(s['championId'])
        for s in (*my_locked_raw, *their_locked_raw)
        if _positive_int(s.get('championId'))
    }
    excluded = bans | picked

    # Find locked enemy in my_lane (if any) and locked allies with their lanes.
    enemy_lane_cid: int | None = None
    for eslot in their_resolved:
        if eslot.get('locked') and _positive_int(eslot.get('championId')) and eslot.get('lane') == my_lane:
            enemy_lane_cid = int(eslot['championId'])
            break

    locked_allies: list[tuple[int, str]] = []
    ad_cnt = 0
    ap_cnt = 0
    frontline_cnt = 0
    engage_cnt = 0
    tagged_allies = 0
    for aslot in my_resolved:
        if aslot.get('isSelf') or not aslot.get('locked'):
            continue
        acid = _positive_int(aslot.get('championId'))
        alane = normalize_lane(aslot.get('lane'))
        if acid is None:
            continue
        if alane in CANONICAL_LANES and alane != my_lane:
            locked_allies.append((acid, alane))
        tags = get_champion_tags(acid, snapshot=i_snap)
        if tags:
            tagged_allies += 1
            dmg = tags.get('damage')
            if dmg == 'ad':
                ad_cnt += 1
            elif dmg == 'ap':
                ap_cnt += 1
            if tags.get('frontline'):
                frontline_cnt += 1
            if tags.get('engage'):
                engage_cnt += 1

    need_ap = ad_cnt >= 3 and ap_cnt == 0
    need_ad = ap_cnt >= 3 and ad_cnt == 0
    need_frontline = tagged_allies >= 3 and frontline_cnt == 0
    need_engage = tagged_allies >= 3 and engage_cnt == 0

    comp_needs: list[str] = []
    if need_ap:
        comp_needs.append('补AP')
    elif need_ad:
        comp_needs.append('补AD')
    if need_frontline:
        comp_needs.append('补前排')
    if need_engage:
        comp_needs.append('补开团')

    direct_counters = index['directCounters']
    enemy_counters_map = direct_counters.get((enemy_lane_cid, my_lane), {}) if enemy_lane_cid else {}

    scored: list[dict[str, Any]] = []
    for cid, lane_wr, _role_rate in candidates:
        if cid in excluded:
            continue

        # 1. Same-lane hard matchup (58%); single-source non-consensus outliers are gently damped (0.70x)
        if enemy_lane_cid is not None:
            if cid in enemy_counters_map:
                raw_m, is_cons = enemy_counters_map[cid]
                m_delta = raw_m if is_cons else (raw_m * 0.70)
                m_src = 'direct'
            else:
                rev = direct_counters.get((cid, my_lane))
                if rev and enemy_lane_cid in rev:
                    raw_m, is_cons = rev[enemy_lane_cid]
                    m_delta = -(raw_m if is_cons else (raw_m * 0.70))
                    m_src = 'direct'
                else:
                    m_delta = 0.35 * (lane_wr - 0.5)
                    m_src = 'base_fallback'
        else:
            m_delta = max(-0.04, min(0.04, lane_wr - 0.5))
            m_src = 'meta_base'
        m_delta = max(-0.08, min(0.08, m_delta))

        # 2. Full-team real ally synergy (27%, Bayesian-smoothed mean)
        syn_sum = 0.0
        syn_matched = 0
        for ally_cid, ally_lane in locked_allies:
            syn = lookup_ally_synergy(i_snap, cid, my_lane, ally_cid, ally_lane)
            if syn is not None:
                syn_sum += float(syn['shrunkDelta'])
                syn_matched += 1
        s_delta = max(-0.06, min(0.06, syn_sum / syn_matched)) if syn_matched > 0 else 0.0

        # 3. Ally comp structural need (15%, strictly capped)
        comp_bonus = 0.0
        comp_tags: list[str] = []
        if need_ap or need_ad or need_frontline or need_engage:
            ctags = get_champion_tags(cid, snapshot=i_snap)
            if ctags:
                dmg = ctags.get('damage')
                if need_ap:
                    if dmg == 'ap':
                        comp_bonus += 0.030
                        comp_tags.append('补AP')
                    elif dmg == 'mixed':
                        comp_bonus += 0.015
                        comp_tags.append('补混伤')
                elif need_ad:
                    if dmg == 'ad':
                        comp_bonus += 0.030
                        comp_tags.append('补AD')
                    elif dmg == 'mixed':
                        comp_bonus += 0.015
                        comp_tags.append('补混伤')
                if need_frontline and ctags.get('frontline'):
                    comp_bonus += 0.024
                    comp_tags.append('补前排')
                if need_engage and ctags.get('engage'):
                    comp_bonus += 0.020
                    comp_tags.append('补开团')
        comp_bonus = min(comp_bonus, LATE_PICK_COMP_BONUS_CAP)

        weighted = (
            LATE_PICK_WEIGHT_MATCHUP * m_delta
            + LATE_PICK_WEIGHT_SYNERGY * s_delta
            + LATE_PICK_WEIGHT_COMP * comp_bonus
        )

        scored.append({
            'championId': cid,
            'lane': my_lane,
            'weightedDelta': round(weighted, 4),
            'score': round(50.0 + weighted * 100.0, 1),
            'scoreLabel': f'{weighted * 100.0:+.1f}%',
            'matchupDelta': round(m_delta, 4),
            'matchupSource': m_src,
            'synergyDelta': round(s_delta, 4),
            'synergyMatchedAllies': syn_matched,
            'compBonus': round(comp_bonus, 4),
            'compTags': comp_tags[:2],
            'laneWinRate': round(lane_wr, 4),
        })

    scored.sort(
        key=lambda r: (
            r['weightedDelta'],
            r['matchupDelta'],
            r['synergyDelta'],
            r['laneWinRate'],
            -r['championId'],
        ),
        reverse=True,
    )
    top_recs = scored[:max(1, int(limit))]
    return {
        'active': bool(top_recs),
        'reason': 'ok' if top_recs else 'no_available_candidates',
        'lane': my_lane,
        'laneLabel': LANE_LABELS_ZH.get(my_lane, ''),
        'laneFullLabel': LANE_FULL_LABELS_ZH.get(my_lane, ''),
        'enemyLaneChampionId': enemy_lane_cid,
        'myLockedCount': my_locked_cnt,
        'theirLockedCount': their_locked_cnt,
        'totalLockedCount': total_locked_cnt,
        'compNeeds': comp_needs,
        'recommendations': top_recs,
    }
