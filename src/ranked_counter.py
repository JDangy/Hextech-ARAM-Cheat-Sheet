"""Ranked BP session parsing, flex-pick lane inference, and real-time Top 3 Counter selection.

Strictly pure read-only logic over LCU session dicts and offline counter snapshots.
"""
from __future__ import annotations

import itertools
import math
from typing import Any

from ranked_counter_data import (
    CANONICAL_LANES,
    DEFAULT_SOURCE,
    LANE_LABELS_ZH,
    load_counter_snapshot,
    normalize_lane,
)

RANKED_SOLO_QUEUE = 420
RANKED_FLEX_QUEUE = 440
RANKED_QUEUES = frozenset((RANKED_SOLO_QUEUE, RANKED_FLEX_QUEUE))

FLEX_SECOND_LANE_MIN_RATE = 0.15
_EPSILON_PROB = 1e-4


def _positive_int(value: Any) -> int | None:
    if type(value) is int and value > 0:
        return value
    return None


def queue_metadata(gameflow_session: dict[str, Any] | None) -> dict[str, Any]:
    """Extract normalized queue/mode metadata from `/lol-gameflow/v1/session`."""
    if not isinstance(gameflow_session, dict):
        return {
            'queueId': None,
            'queueType': None,
            'gameMode': None,
            'isRanked': False,
            'isRankedSolo': False,
            'isRankedFlex': False,
            'anonymousChampSelect': False,
        }
    game_data = gameflow_session.get('gameData') or {}
    queue = game_data.get('queue') if isinstance(game_data.get('queue'), dict) else {}
    qid = _positive_int(queue.get('id'))
    qtype = queue.get('type') if isinstance(queue.get('type'), str) else None
    gmode = queue.get('gameMode') if isinstance(queue.get('gameMode'), str) else None
    is_solo = qid == RANKED_SOLO_QUEUE or qtype == 'RANKED_SOLO_5x5'
    is_flex = qid == RANKED_FLEX_QUEUE or qtype == 'RANKED_FLEX_SR'
    return {
        'queueId': qid,
        'queueType': qtype,
        'gameMode': gmode,
        'isRanked': is_solo or is_flex,
        'isRankedSolo': is_solo,
        'isRankedFlex': is_flex,
        'anonymousChampSelect': is_solo,
    }


def parse_bp_session(
    session: dict[str, Any] | None,
    *,
    queue_id: int | None = None,
) -> dict[str, Any] | None:
    """Parse `/lol-champ-select/v1/session` into a non-PII BP state for counter analysis.

    Determines locked champions strictly from completed pick actions (`completed: true`)
    or finalization/game-starting phase with `championId > 0`. Hovered/intent champions
    with `completed: false` are NOT marked as locked.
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
            if atype == 'ban' and done and cid:
                bans_set.add(cid)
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
        if not isinstance(members, list):
            return rows
        for idx, member in enumerate(members[:5]):
            if not isinstance(member, dict):
                continue
            cell = member.get('cellId')
            cell_id = cell if type(cell) is int else None
            member_cid = _positive_int(member.get('championId'))
            action_cid = completed_pick_by_cell.get(cell_id) if cell_id is not None else None
            if action_cid is not None:
                # If a champion swap occurred after lock, member.championId holds the swapped hero.
                cid = member_cid or action_cid
                locked = True
            elif final_phase and member_cid:
                cid = member_cid
                locked = True
            elif not actions and member_cid:
                # Session snapshot without action history (e.g. direct post-lock snapshot).
                cid = member_cid
                locked = True
            elif cell_id is not None and cell_id not in has_any_pick_action and member_cid and timer_phase not in ('PLANNING', 'BAN_PICK'):
                cid = member_cid
                locked = True
            else:
                cid = member_cid
                locked = False
            assigned = normalize_lane(member.get('assignedPosition'))
            rows.append({
                'slot': idx,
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

    return {
        'queueId': queue_id,
        'isRanked': is_ranked,
        'anonymous': queue_id == RANKED_SOLO_QUEUE,
        'timerPhase': timer_phase,
        'myTeam': my_team,
        'theirTeam': their_team,
        'bans': sorted(bans_set),
        'pickedIds': picked_ids,
    }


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


def infer_team_lanes(
    team_slots: list[dict[str, Any]],
    snapshot: dict[str, Any],
    *,
    trust_assigned: bool = False,
) -> dict[int, dict[str, Any]]:
    """Infer most likely lane for every locked champion in a team.

    - For allies (`trust_assigned=True`): honor LCU `assignedPosition` when present and
      supported by counter data (or not clearly a role swap); fall back to primary lane /
      joint inference otherwise.
    - For enemies (`trust_assigned=False`): solve exact maximum-log-likelihood injective
      assignment over the 5 canonical lanes using each champion's fused role rates.
    """
    locked = [slot for slot in team_slots if slot.get('locked') and slot.get('championId')]
    if not locked:
        return {}

    champions_map = (snapshot or {}).get('champions') or {}
    resolved: dict[int, dict[str, Any]] = {}
    taken_lanes: set[str] = set()
    to_infer: list[dict[str, Any]] = []

    for slot in locked:
        idx = int(slot['slot'])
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
            if not obvious_swap:
                resolved[idx] = {
                    'lane': assigned,
                    'source': 'assigned',
                    'isFlex': flex,
                    'showLaneBadge': False,
                }
                taken_lanes.add(assigned)
                continue
        to_infer.append(slot)

    if to_infer:
        # Exact optimal injective matching over remaining lanes (at most 5! = 120 permutations).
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
) -> dict[str, Any]:
    """Compute Top 3 counter recommendations for both sides of a Ranked BP session.

    Semantics on BOTH sides: "who counters this locked champion most".
    Excludes all banned champions and all locked champions across both teams,
    dynamically backfilling from the Top 10~15 offline list.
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

    my_lanes = infer_team_lanes(my_slots, snap, trust_assigned=True)
    their_lanes = infer_team_lanes(their_slots, snap, trust_assigned=False)

    def _build_side(slots: list[dict[str, Any]], lane_map: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for idx in range(5):
            slot = slots[idx] if idx < len(slots) else {'slot': idx, 'championId': None, 'locked': False}
            locked = bool(slot.get('locked') and _positive_int(slot.get('championId')))
            cid = int(slot['championId']) if locked else None
            lane_meta = lane_map.get(idx) or {}
            lane = lane_meta.get('lane')
            counters = (
                top_counters_for_champion(cid, lane, snap, excluded_ids=excluded, limit=limit)
                if locked and cid else []
            )
            out.append({
                'slot': idx,
                'championId': cid,
                'locked': locked,
                'isSelf': bool(slot.get('isSelf')),
                'lane': lane,
                'laneLabel': LANE_LABELS_ZH.get(lane, '') if lane else '',
                'isFlex': bool(lane_meta.get('isFlex')),
                'showLaneBadge': bool(lane_meta.get('showLaneBadge')),
                'counters': counters,
            })
        return out

    my_out = _build_side(my_slots, my_lanes)
    their_out = _build_side(their_slots, their_lanes)
    has_any_locked = any(s['locked'] for s in (*my_out, *their_out))
    return {
        'active': has_any_locked,
        'queueId': bp_state.get('queueId'),
        'source': snap.get('source', source),
        'excludedIds': sorted(excluded),
        'myTeam': my_out,
        'theirTeam': their_out,
    }
