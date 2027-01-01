"""Unified ranked counter snapshot schema, dual-source parsers, and fusion.

Supports:
  - qq101: Tencent CN 101 static CDN champDetail_{id}.js
  - opgg:  OP.GG ranked stats & matchup counters (default KR Emerald+)
  - dual:  Cross-validated fusion (qq101 x opgg KR Emerald+)

Pure data processing and local file loading only. No network calls here.
"""
from __future__ import annotations

import json
import math
import os
import re
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from runtime_paths import HERE, PROBE, ROOT

SCHEMA_VERSION = 1
DEFAULT_SOURCE = 'dual'
VALID_SOURCES = ('dual', 'qq101', 'opgg')
DEFAULT_OPGG_REGION = 'kr'
DEFAULT_OPGG_TIER = 'emerald_plus'
DEFAULT_MIN_GAMES = 100
DEFAULT_TOP_K = 15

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
LANE_TO_OPGG = {
    'top': 'top',
    'jungle': 'jungle',
    'middle': 'mid',
    'bottom': 'adc',
    'utility': 'support',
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

# Thresholds for dual-source directional divergence detection.
CONFLICT_POSITIVE_FLOOR = 0.005
CONFLICT_NEGATIVE_CEILING = -0.005


def normalize_lane(raw: Any) -> str | None:
    """Map LCU / qq101 / OP.GG lane tokens into the 5 canonical lanes."""
    if not isinstance(raw, str):
        return None
    token = raw.strip().lower()
    return _LANE_ALIASES.get(token)


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        return v if math.isfinite(v) else None
    if isinstance(value, str):
        text = value.strip().rstrip('%')
        if not text:
            return None
        try:
            v = float(text)
            return v if math.isfinite(v) else None
        except ValueError:
            return None
    return None


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float) and math.isfinite(value) and value > 0 and value.is_integer():
        return int(value)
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


def normalize_rate(value: Any, *, scale_hint: str = 'auto') -> float | None:
    """Convert basis points (万分比 0..10000), percentages (0..100), or ratios (0..1) into [0, 1]."""
    num = _finite_number(value)
    if num is None or num < 0:
        return None
    if scale_hint == 'bp':
        rate = num / 10000.0 if num > 1.0 else num
    elif scale_hint == 'pct':
        rate = num / 100.0 if num > 1.0 else num
    else:
        if num > 100.0:
            rate = num / 10000.0
        elif num > 1.0:
            rate = num / 100.0
        else:
            rate = num
    if not (0.0 <= rate <= 1.0):
        return None
    return rate


def net_counter_delta(
    counter_win_rate: float,
    target_base_wr: float | None = None,
    counter_base_wr: float | None = None,
) -> float:
    """Compute net counter Delta removing both champions' base win-rate bias.

    Expected winrate of C vs T from base winrates alone:
        E[W_{C vs T}] = 0.5 + (W_C - 0.5) - (W_T - 0.5) = 0.5 + W_C - W_T
    Therefore:
        delta = W_{C vs T} - (0.5 + W_C - W_T) = W_{C vs T} - W_C + W_T - 0.5
    """
    w_t = target_base_wr if (target_base_wr is not None and 0.0 <= target_base_wr <= 1.0) else 0.5
    w_c = counter_base_wr if (counter_base_wr is not None and 0.0 <= counter_base_wr <= 1.0) else 0.5
    return round(counter_win_rate - w_c + w_t - 0.5, 6)


def _normalize_role_distribution(raw_rates: dict[str, float]) -> dict[str, float]:
    positive = {lane: max(0.0, float(v)) for lane, v in raw_rates.items()
                if lane in CANONICAL_LANES and math.isfinite(v) and v > 0}
    total = sum(positive.values())
    if total <= 0:
        return {}
    return {lane: round(v / total, 6) for lane, v in positive.items()}


# ---------------------------------------------------------------------------
# QQ 101 Adapter (https://lol.qq.com/act/lbp/common/guides/champDetail/champDetail_{id}.js)
# ---------------------------------------------------------------------------

_QQ101_PREFIX = re.compile(r'^\s*(?:var\s+)?CHAMPION_DETAIL_\w+\s*=\s*', re.IGNORECASE)
_QQ101_BLOCK_COMMENT = re.compile(r'/\*.*?\*/', re.DOTALL)


def parse_qq101_js(raw_text: str) -> dict[str, Any]:
    """Strip QQ 101 JS assignment wrapper and trailing /* |xGv00|... */ comment, return JSON dict."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise ValueError('Empty qq101 payload')
    cleaned = _QQ101_BLOCK_COMMENT.sub('', raw_text).strip()
    cleaned = _QQ101_PREFIX.sub('', cleaned, count=1).strip()
    if cleaned.endswith(';'):
        cleaned = cleaned[:-1].strip()
    start = cleaned.find('{')
    end = cleaned.rfind('}')
    if start < 0 or end <= start:
        raise ValueError('Unable to locate JSON object in qq101 payload')
    payload = json.loads(cleaned[start:end + 1])
    if not isinstance(payload, dict):
        raise ValueError('Unexpected qq101 JSON root type')
    return payload


def _iter_qq101_fight_rows(container: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if isinstance(container, list):
        for item in container:
            if isinstance(item, dict):
                rows.append(item)
    elif isinstance(container, dict):
        for value in container.values():
            rows.extend(_iter_qq101_fight_rows(value))
    return rows


def parse_qq101_champion(
    champion_id: int,
    raw_js_or_dict: str | dict[str, Any],
) -> dict[str, Any]:
    """Parse one champion's qq101 detail into intermediate lane stats and raw matchup list.

    Note: In qq101 `championFight`, `winrate` is in basis points (万分比) representing
    `championid1` winrate vs `championid2`. Therefore counter winrate = `1 - winrate/10000`
    when `championid1 == champion_id`.
    """
    payload = parse_qq101_js(raw_js_or_dict) if isinstance(raw_js_or_dict, str) else raw_js_or_dict
    if not isinstance(payload, dict):
        raise ValueError('Invalid qq101 champion data')
    root = payload.get('list') if isinstance(payload.get('list'), dict) else payload
    lane_raw = root.get('championLane')
    fight_raw = root.get('championFight')

    lanes: dict[str, dict[str, Any]] = {}
    raw_role_rates: dict[str, float] = {}
    detected_version = str(payload.get('version') or root.get('version') or '')
    if isinstance(lane_raw, dict):
        for lane_key, stats in lane_raw.items():
            lane = normalize_lane(lane_key)
            if not lane or not isinstance(stats, dict):
                continue
            if not detected_version and stats.get('gameversion'):
                detected_version = str(stats['gameversion'])
            wr = None
            for wfield in ('lanewinrate', 'winrate', 'winRate'):
                if stats.get(wfield) is not None:
                    wr = normalize_rate(stats.get(wfield), scale_hint='bp')
                    if wr is not None:
                        break
            # qq101 uses `lanrate` (Tencent spelling without 'e'), or `lanerate` / `role_rate`.
            role_val = None
            for field in ('lanrate', 'lanerate', 'role_rate', 'roleRate', 'lanshowrate', 'showrate'):
                if stats.get(field) is not None:
                    role_val = normalize_rate(stats.get(field), scale_hint='bp')
                    if role_val is not None and role_val > 0:
                        break
            pick_val = None
            for pfield in ('lanshowrate', 'showrate', 'pickRate'):
                if stats.get(pfield) is not None:
                    pick_val = normalize_rate(stats.get(pfield), scale_hint='bp')
                    if pick_val is not None:
                        break
            # Skip empty placeholder lanes like `{'hold3': ''}` emitted by qq101 for unplayed roles.
            if wr is None and role_val is None and pick_val is None:
                continue
            if role_val is not None and role_val > 0:
                raw_role_rates[lane] = role_val
            lanes[lane] = {
                'roleRate': role_val or 0.0,
                'winRate': wr,
                'pickRate': pick_val,
                'matchups': [],
            }

    norm_roles = _normalize_role_distribution(raw_role_rates)
    for lane, share in norm_roles.items():
        if lane in lanes:
            lanes[lane]['roleRate'] = share

    has_valid_lane_info = bool(lanes)
    if isinstance(fight_raw, dict):
        for lane_key, container in fight_raw.items():
            lane = normalize_lane(lane_key)
            if not lane:
                continue
            # M3: Do not resurrect ghost lanes that were empty placeholders ({'hold3': ''})
            # in championLane; only fall back to championFight lanes when championLane was empty.
            if has_valid_lane_info and lane not in lanes:
                continue
            lane_entry = lanes.setdefault(lane, {
                'roleRate': 0.0,
                'winRate': None,
                'pickRate': None,
                'matchups': [],
            })
            seen: dict[int, dict[str, Any]] = {}
            for row in _iter_qq101_fight_rows(container):
                cid1 = _positive_int(row.get('championid1'))
                cid2 = _positive_int(row.get('championid2'))
                raw_wr = normalize_rate(row.get('winrate'), scale_hint='bp')
                if raw_wr is None:
                    continue
                if cid1 == champion_id and cid2 and cid2 != champion_id:
                    opp_id = cid2
                    counter_wr = round(1.0 - raw_wr, 6)
                elif cid2 == champion_id and cid1 and cid1 != champion_id:
                    opp_id = cid1
                    counter_wr = round(raw_wr, 6)
                elif cid2 and cid2 != champion_id and cid1 is None:
                    opp_id = cid2
                    counter_wr = round(1.0 - raw_wr, 6)
                else:
                    continue
                games = 0
                for gfield in ('igamecnt', 'total', 'games', 'play', 'matchcnt'):
                    if row.get(gfield) is not None:
                        games = _nonneg_int(row.get(gfield))
                        if games > 0:
                            break
                prev = seen.get(opp_id)
                if prev is None or games > prev['games']:
                    seen[opp_id] = {
                        'championId': opp_id,
                        'counterWinRate': counter_wr,
                        'games': games,
                    }
            lane_entry['matchups'] = list(seen.values())

    # If championLane lacked roleRate, distribute evenly across lanes that have matchups.
    if lanes and not any(v['roleRate'] > 0 for v in lanes.values()):
        equal = round(1.0 / len(lanes), 6)
        for v in lanes.values():
            v['roleRate'] = equal

    # Weighted overall base winrate across lanes.
    weighted_num = 0.0
    weighted_den = 0.0
    for info in lanes.values():
        wr = info.get('winRate')
        if wr is not None:
            w = info.get('roleRate') or 1.0
            weighted_num += wr * w
            weighted_den += w
    base_wr = round(weighted_num / weighted_den, 6) if weighted_den > 0 else None

    return {
        'id': int(champion_id),
        'baseWinRate': base_wr,
        'patch': detected_version,
        'lanes': lanes,
    }


def build_qq101_snapshot(
    parsed_champions: dict[int, dict[str, Any]],
    *,
    min_games: int = DEFAULT_MIN_GAMES,
    top_k: int | None = DEFAULT_TOP_K,
    patch: str = '',
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Assemble a schema-v1 snapshot from parsed qq101 champion records."""
    # Index base winrates by (champion_id, lane) and overall for bias removal.
    lane_wr_index: dict[tuple[int, str], float] = {}
    base_wr_index: dict[int, float] = {}
    detected_patch = patch
    for cid, entry in parsed_champions.items():
        if not detected_patch and entry.get('patch'):
            detected_patch = str(entry['patch'])
        if entry.get('baseWinRate') is not None:
            base_wr_index[cid] = entry['baseWinRate']
        for lane, info in (entry.get('lanes') or {}).items():
            if info.get('winRate') is not None:
                lane_wr_index[(cid, lane)] = info['winRate']

    champions_out: dict[str, dict[str, Any]] = {}
    for cid in sorted(parsed_champions):
        entry = parsed_champions[cid]
        lanes_out: dict[str, dict[str, Any]] = {}
        for lane, info in (entry.get('lanes') or {}).items():
            t_wr = info.get('winRate') if info.get('winRate') is not None else base_wr_index.get(cid, 0.5)
            counters: list[dict[str, Any]] = []
            for row in info.get('matchups') or ():
                opp_id = row['championId']
                games = _nonneg_int(row.get('games'))
                # Apply minimum sample threshold whenever qq101 reports game counts.
                if min_games > 0 and games > 0 and games < min_games:
                    continue
                c_wr = lane_wr_index.get((opp_id, lane), base_wr_index.get(opp_id, 0.5))
                delta = net_counter_delta(row['counterWinRate'], t_wr, c_wr)
                counters.append({
                    'championId': opp_id,
                    'counterWinRate': round(row['counterWinRate'], 6),
                    'delta': delta,
                    'games': games,
                    'consensus': False,
                    'confidence': 'single_source',
                    'sources': {
                        'qq101': {
                            'counterWinRate': round(row['counterWinRate'], 6),
                            'delta': delta,
                            'games': games,
                        }
                    },
                })
            counters.sort(key=lambda r: (r['delta'], r['counterWinRate'], r['games'], -r['championId']), reverse=True)
            lanes_out[lane] = {
                'roleRate': round(info.get('roleRate') or 0.0, 6),
                'winRate': round(t_wr, 6) if t_wr is not None else None,
                'pickRate': round(info['pickRate'], 6) if info.get('pickRate') is not None else None,
                'counters': counters if top_k is None else counters[:top_k],
            }
        champions_out[str(cid)] = {
            'id': cid,
            'baseWinRate': entry.get('baseWinRate'),
            'lanes': lanes_out,
        }

    return {
        'schemaVersion': SCHEMA_VERSION,
        'source': 'qq101',
        'region': 'cn',
        'tier': 'all',
        'patch': detected_patch,
        'generatedAt': generated_at or datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
        'minGames': min_games,
        'maxCountersPerLane': top_k,
        'champions': champions_out,
    }


# ---------------------------------------------------------------------------
# OP.GG Adapter (https://lol-api-champion.op.gg/api/{region}/champions/ranked)
# ---------------------------------------------------------------------------

def parse_opgg_ranked_overview(payload: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """Parse `/api/{region}/champions/ranked` into champion base winrates & lane role rates."""
    if not isinstance(payload, dict):
        raise ValueError('Invalid OP.GG ranked overview payload')
    rows = payload.get('data')
    if not isinstance(rows, list):
        raise ValueError('Missing data list in OP.GG ranked overview')
    patch = str((payload.get('meta') or {}).get('version') or '')

    result: dict[int, dict[str, Any]] = {}
    for item in rows:
        if not isinstance(item, dict):
            continue
        cid = _positive_int(item.get('id'))
        if not cid:
            continue
        lanes: dict[str, dict[str, Any]] = {}
        raw_roles: dict[str, float] = {}
        for pos in item.get('positions') or ():
            if not isinstance(pos, dict):
                continue
            lane = normalize_lane(pos.get('name'))
            if not lane:
                continue
            stats = pos.get('stats') if isinstance(pos.get('stats'), dict) else {}
            wr = normalize_rate(stats.get('win_rate'), scale_hint='auto')
            if wr is None:
                play = _nonneg_int(stats.get('play'))
                win = _nonneg_int(stats.get('win'))
                if play > 0 and 0 <= win <= play:
                    wr = win / play
            role_rate = normalize_rate(stats.get('role_rate'), scale_hint='auto')
            pick_rate = normalize_rate(stats.get('pick_rate'), scale_hint='auto')
            if role_rate is not None and role_rate > 0:
                raw_roles[lane] = role_rate
            elif pick_rate is not None and pick_rate > 0:
                raw_roles[lane] = pick_rate
            lanes[lane] = {
                'roleRate': role_rate or 0.0,
                'winRate': round(wr, 6) if wr is not None else None,
                'pickRate': round(pick_rate, 6) if pick_rate is not None else None,
                'play': _nonneg_int(stats.get('play')),
            }
        norm_roles = _normalize_role_distribution(raw_roles)
        for lane, share in norm_roles.items():
            if lane in lanes:
                lanes[lane]['roleRate'] = share
        avg_stats = item.get('average_stats') if isinstance(item.get('average_stats'), dict) else {}
        base_wr = normalize_rate(avg_stats.get('win_rate'), scale_hint='auto')
        if base_wr is None and lanes:
            num = sum((v['winRate'] * (v['roleRate'] or 1.0)) for v in lanes.values() if v.get('winRate') is not None)
            den = sum((v['roleRate'] or 1.0) for v in lanes.values() if v.get('winRate') is not None)
            base_wr = round(num / den, 6) if den > 0 else None
        result[cid] = {
            'id': cid,
            'baseWinRate': round(base_wr, 6) if base_wr is not None else None,
            'patch': patch,
            'lanes': lanes,
        }
    return result


def parse_opgg_counters_response(
    target_champion_id: int,
    payload: dict[str, Any] | list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Parse `/api/{region}/champions/ranked/{id}/{position}/counters`.

    IMPORTANT DIRECTION:
      In OP.GG's counter endpoint, `win` is the number of wins of the TARGET champion `{id}`
      against the candidate `champion_id` out of `play` total games.
      Therefore:
          target_win_rate  = win / play
          counter_win_rate = (play - win) / play = 1.0 - (win / play)
    """
    rows: Any = payload
    if isinstance(payload, dict):
        data = payload.get('data')
        if isinstance(data, list):
            rows = data
        elif isinstance(data, dict) and isinstance(data.get('counters'), list):
            rows = data['counters']
        elif isinstance(payload.get('counters'), list):
            rows = payload['counters']
        else:
            rows = []
    if not isinstance(rows, list):
        return []

    parsed: list[dict[str, Any]] = []
    seen: dict[int, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        opp_id = _positive_int(row.get('champion_id') or row.get('championId'))
        if not opp_id or opp_id == target_champion_id:
            continue
        play = _nonneg_int(row.get('play'))
        win = _nonneg_int(row.get('win'))
        if play <= 0 or win > play:
            continue
        counter_wr = round((play - win) / play, 6)
        entry = {
            'championId': opp_id,
            'counterWinRate': counter_wr,
            'games': play,
        }
        prev = seen.get(opp_id)
        if prev is None or play > prev['games']:
            seen[opp_id] = entry
    parsed.extend(seen.values())
    return parsed


def build_opgg_snapshot(
    overview: dict[int, dict[str, Any]],
    counters_by_champ_lane: dict[tuple[int, str], list[dict[str, Any]]],
    *,
    region: str = DEFAULT_OPGG_REGION,
    tier: str = DEFAULT_OPGG_TIER,
    min_games: int = DEFAULT_MIN_GAMES,
    top_k: int | None = DEFAULT_TOP_K,
    patch: str = '',
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Assemble a schema-v1 snapshot from parsed OP.GG overview and counter payloads."""
    lane_wr_index: dict[tuple[int, str], float] = {}
    base_wr_index: dict[int, float] = {}
    detected_patch = patch
    for cid, entry in overview.items():
        if not detected_patch and entry.get('patch'):
            detected_patch = str(entry['patch'])
        if entry.get('baseWinRate') is not None:
            base_wr_index[cid] = entry['baseWinRate']
        for lane, info in (entry.get('lanes') or {}).items():
            if info.get('winRate') is not None:
                lane_wr_index[(cid, lane)] = info['winRate']

    champions_out: dict[str, dict[str, Any]] = {}
    all_cids = sorted(set(overview) | {cid for cid, _ in counters_by_champ_lane})
    for cid in all_cids:
        entry = overview.get(cid) or {'id': cid, 'baseWinRate': None, 'lanes': {}}
        lanes_out: dict[str, dict[str, Any]] = {}
        lane_names = list(entry.get('lanes') or ())
        for k_cid, k_lane in counters_by_champ_lane:
            if k_cid == cid and k_lane not in lane_names:
                lane_names.append(k_lane)
        for lane in lane_names:
            info = (entry.get('lanes') or {}).get(lane) or {}
            t_wr = info.get('winRate') if info.get('winRate') is not None else base_wr_index.get(cid, 0.5)
            raw_rows = counters_by_champ_lane.get((cid, lane)) or ()
            counters: list[dict[str, Any]] = []
            for row in raw_rows:
                games = _nonneg_int(row.get('games'))
                if games < min_games:
                    continue
                opp_id = row['championId']
                c_wr = lane_wr_index.get((opp_id, lane), base_wr_index.get(opp_id, 0.5))
                delta = net_counter_delta(row['counterWinRate'], t_wr, c_wr)
                counters.append({
                    'championId': opp_id,
                    'counterWinRate': round(row['counterWinRate'], 6),
                    'delta': delta,
                    'games': games,
                    'consensus': False,
                    'confidence': 'single_source',
                    'sources': {
                        'opgg': {
                            'counterWinRate': round(row['counterWinRate'], 6),
                            'delta': delta,
                            'games': games,
                        }
                    },
                })
            counters.sort(key=lambda r: (r['delta'], r['counterWinRate'], r['games'], -r['championId']), reverse=True)
            lanes_out[lane] = {
                'roleRate': round(info.get('roleRate') or 0.0, 6),
                'winRate': round(t_wr, 6) if t_wr is not None else None,
                'pickRate': round(info['pickRate'], 6) if info.get('pickRate') is not None else None,
                'counters': counters if top_k is None else counters[:top_k],
            }
        champions_out[str(cid)] = {
            'id': cid,
            'baseWinRate': entry.get('baseWinRate'),
            'lanes': lanes_out,
        }

    return {
        'schemaVersion': SCHEMA_VERSION,
        'source': 'opgg',
        'region': region,
        'tier': tier,
        'patch': detected_patch,
        'generatedAt': generated_at or datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
        'minGames': min_games,
        'maxCountersPerLane': top_k,
        'champions': champions_out,
    }


# ---------------------------------------------------------------------------
# Dual-Source Cross-Validation Fusion (qq101 x opgg KR Emerald+)
# ---------------------------------------------------------------------------

def _source_weight(games: int, peer_games: int) -> float:
    """Log-sample weight; falls back to symmetric 1.0/1.0 when either source lacks game counts."""
    if games > 0 and peer_games > 0:
        return math.log10(max(10, games))
    return 1.0


def fuse_role_rates(
    qq_lanes: dict[str, dict[str, Any]],
    op_lanes: dict[str, dict[str, Any]],
) -> dict[str, float]:
    """Normalize each source's role rates and fuse 50/50 for flex-pick inference."""
    qq_dist = _normalize_role_distribution({
        lane: info.get('roleRate') or 0.0 for lane, info in qq_lanes.items()
    })
    op_dist = _normalize_role_distribution({
        lane: info.get('roleRate') or 0.0 for lane, info in op_lanes.items()
    })
    if qq_dist and op_dist:
        combined: dict[str, float] = {}
        for lane in set(qq_dist) | set(op_dist):
            combined[lane] = 0.5 * qq_dist.get(lane, 0.0) + 0.5 * op_dist.get(lane, 0.0)
        return _normalize_role_distribution(combined)
    return qq_dist or op_dist


def fuse_lane_counters(
    qq_counters: list[dict[str, Any]],
    op_counters: list[dict[str, Any]],
    *,
    top_k: int = DEFAULT_TOP_K,
) -> list[dict[str, Any]]:
    """Cross-validate and rank counter candidates from qq101 and opgg.

    Ranking tiers:
      Tier 2 (consensus): Both sources present and both net deltas > 0.
      Tier 1 (single_source): Only one source has valid data for this matchup;
                              smooth fallback so niche picks never stay blank.
      Tier 0 (conflict / dual_negative): Directional divergence (one positive,
                              one significantly negative) or both negative.
    """
    qq_map = {row['championId']: row for row in qq_counters if isinstance(row, dict) and row.get('championId')}
    op_map = {row['championId']: row for row in op_counters if isinstance(row, dict) and row.get('championId')}
    candidate_ids = set(qq_map) | set(op_map)

    fused_rows: list[tuple[tuple[int, float, float, float, int, int], dict[str, Any]]] = []
    for cid in candidate_ids:
        q = qq_map.get(cid)
        o = op_map.get(cid)
        if q is not None and o is not None:
            q_games = _nonneg_int(q.get('games'))
            o_games = _nonneg_int(o.get('games'))
            wq = _source_weight(q_games, o_games)
            wo = _source_weight(o_games, q_games)
            denom = wq + wo
            d_q, d_o = float(q['delta']), float(o['delta'])
            wr_q, wr_o = float(q['counterWinRate']), float(o['counterWinRate'])
            fused_delta = round((wq * d_q + wo * d_o) / denom, 6)
            fused_wr = round((wq * wr_q + wo * wr_o) / denom, 6)
            total_games = q_games + o_games
            sources_meta = {
                'qq101': {'counterWinRate': round(wr_q, 6), 'delta': round(d_q, 6), 'games': q_games},
                'opgg': {'counterWinRate': round(wr_o, 6), 'delta': round(d_o, 6), 'games': o_games},
            }
            if d_q > 0.0 and d_o > 0.0:
                consensus = True
                confidence = 'consensus'
                priority = 2
                rank_score = fused_delta
            elif ((d_q > CONFLICT_POSITIVE_FLOOR and d_o < CONFLICT_NEGATIVE_CEILING)
                  or (d_o > CONFLICT_POSITIVE_FLOOR and d_q < CONFLICT_NEGATIVE_CEILING)):
                consensus = False
                confidence = 'conflict'
                priority = 0
                # Strongly penalize directional disagreement between sources.
                rank_score = fused_delta * 0.4 - 0.03
            elif d_q <= 0.0 and d_o <= 0.0:
                consensus = False
                confidence = 'dual_negative'
                priority = 0
                rank_score = fused_delta
            else:
                # Near-zero boundary disagreement (e.g. +0.002 vs -0.001): non-consensus low confidence.
                consensus = False
                confidence = 'weak_mixed'
                priority = 0
                rank_score = fused_delta * 0.6 - 0.01
            entry = {
                'championId': cid,
                'counterWinRate': fused_wr,
                'delta': fused_delta,
                'games': total_games,
                'consensus': consensus,
                'confidence': confidence,
                'sources': sources_meta,
            }
        else:
            src_name = 'qq101' if q is not None else 'opgg'
            row = q if q is not None else o
            assert row is not None
            d_s = round(float(row['delta']), 6)
            wr_s = round(float(row['counterWinRate']), 6)
            g_s = _nonneg_int(row.get('games'))
            priority = 1 if d_s > 0.0 else 0
            rank_score = d_s
            entry = {
                'championId': cid,
                'counterWinRate': wr_s,
                'delta': d_s,
                'games': g_s,
                'consensus': False,
                'confidence': 'single_source',
                'sources': {
                    src_name: {'counterWinRate': wr_s, 'delta': d_s, 'games': g_s},
                },
            }
        sort_key = (priority, rank_score, entry['delta'], entry['counterWinRate'], entry['games'], -cid)
        fused_rows.append((sort_key, entry))

    fused_rows.sort(key=lambda pair: pair[0], reverse=True)
    return [entry for _, entry in fused_rows[:top_k]]


def fuse_dual_snapshots(
    qq101_snapshot: dict[str, Any],
    opgg_snapshot: dict[str, Any],
    *,
    top_k: int = DEFAULT_TOP_K,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Fuse qq101 (CN) and opgg (KR Emerald+) snapshots into a dual cross-validated snapshot."""
    qq_champs = (qq101_snapshot or {}).get('champions') or {}
    op_champs = (opgg_snapshot or {}).get('champions') or {}
    all_keys = sorted(set(qq_champs) | set(op_champs), key=lambda k: int(k))

    champions_out: dict[str, dict[str, Any]] = {}
    for key in all_keys:
        q_champ = qq_champs.get(key) or {}
        o_champ = op_champs.get(key) or {}
        q_lanes = q_champ.get('lanes') or {}
        o_lanes = o_champ.get('lanes') or {}
        fused_roles = fuse_role_rates(q_lanes, o_lanes)

        lanes_out: dict[str, dict[str, Any]] = {}
        for lane in sorted(set(q_lanes) | set(o_lanes), key=lambda x: CANONICAL_LANES.index(x) if x in CANONICAL_LANES else 99):
            ql = q_lanes.get(lane) or {}
            ol = o_lanes.get(lane) or {}
            wrs = [v for v in (ql.get('winRate'), ol.get('winRate')) if v is not None]
            picks = [v for v in (ql.get('pickRate'), ol.get('pickRate')) if v is not None]
            counters = fuse_lane_counters(
                ql.get('counters') or [],
                ol.get('counters') or [],
                top_k=top_k,
            )
            lanes_out[lane] = {
                'roleRate': fused_roles.get(lane, 0.0),
                'winRate': round(sum(wrs) / len(wrs), 6) if wrs else None,
                'pickRate': round(sum(picks) / len(picks), 6) if picks else None,
                'sourceRoleRates': {
                    k: round(v['roleRate'], 6)
                    for k, v in (('qq101', ql), ('opgg', ol))
                    if v and v.get('roleRate') is not None
                },
                'counters': counters,
            }

        base_wrs = [v for v in (q_champ.get('baseWinRate'), o_champ.get('baseWinRate')) if v is not None]
        champions_out[key] = {
            'id': int(key),
            'baseWinRate': round(sum(base_wrs) / len(base_wrs), 6) if base_wrs else None,
            'lanes': lanes_out,
        }

    return {
        'schemaVersion': SCHEMA_VERSION,
        'source': 'dual',
        'sources': {
            'qq101': {
                'region': (qq101_snapshot or {}).get('region', 'cn'),
                'tier': (qq101_snapshot or {}).get('tier', 'all'),
                'patch': (qq101_snapshot or {}).get('patch', ''),
            },
            'opgg': {
                'region': (opgg_snapshot or {}).get('region', DEFAULT_OPGG_REGION),
                'tier': (opgg_snapshot or {}).get('tier', DEFAULT_OPGG_TIER),
                'patch': (opgg_snapshot or {}).get('patch', ''),
            },
        },
        'region': 'cn+kr',
        'tier': f"all+{ (opgg_snapshot or {}).get('tier', DEFAULT_OPGG_TIER) }",
        'patch': (opgg_snapshot or {}).get('patch') or (qq101_snapshot or {}).get('patch') or '',
        'generatedAt': generated_at or datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
        'minGames': max(
            _nonneg_int((qq101_snapshot or {}).get('minGames')),
            _nonneg_int((opgg_snapshot or {}).get('minGames')),
        ) or DEFAULT_MIN_GAMES,
        'maxCountersPerLane': top_k,
        'champions': champions_out,
    }


# ---------------------------------------------------------------------------
# Local Snapshot Validation & Loading
# ---------------------------------------------------------------------------

def validate_snapshot(doc: Any) -> dict[str, Any]:
    if not isinstance(doc, dict):
        raise ValueError('Counter snapshot root must be an object')
    if doc.get('schemaVersion') != SCHEMA_VERSION:
        raise ValueError(f'Unsupported counter snapshot schemaVersion: {doc.get("schemaVersion")}')
    if doc.get('source') not in VALID_SOURCES:
        raise ValueError(f'Unsupported counter snapshot source: {doc.get("source")}')
    champs = doc.get('champions')
    if not isinstance(champs, dict):
        raise ValueError('Counter snapshot missing champions map')
    return doc


_INITIAL_PROBE = PROBE


def _active_probe_dir() -> Path:
    if PROBE != _INITIAL_PROBE:
        return PROBE
    env_probe = os.environ.get('LOL_PROBE')
    return Path(env_probe) if env_probe else PROBE


def active_ranked_data_dir(probe_dir: Path | None = None) -> Path | None:
    """Resolve the atomically published active versioned ranked-data directory, if valid.

    Reads `PROBE/ranked-data/active.json` (single pointer) and verifies that the referenced
    versioned directory exists and contains all required files before readers use it.
    """
    probe = Path(probe_dir) if probe_dir is not None else _active_probe_dir()
    base = probe / 'ranked-data'
    pointer_path = base / 'active.json'
    try:
        if not pointer_path.is_file():
            return None
        doc = json.loads(pointer_path.read_text(encoding='utf-8'))
        if not isinstance(doc, dict):
            return None
        ver = doc.get('version')
        if not isinstance(ver, str) or not ver.strip():
            return None
        ver = ver.strip()
        if '/' in ver or '\\' in ver or '..' in ver or ver in ('.', '..'):
            return None
        target = base / 'versions' / ver
        if not target.is_dir():
            return None
        files_meta = doc.get('files')
        if isinstance(files_meta, dict) and files_meta:
            for fname in files_meta:
                if not isinstance(fname, str) or '/' in fname or '\\' in fname or '..' in fname:
                    return None
                if not (target / fname).is_file():
                    return None
        else:
            for req in ('ranked-counters-dual.json', 'ranked-runes-dual.json', 'ranked-insights-dual.json'):
                if not (target / req).is_file():
                    return None
        return target
    except (OSError, ValueError, TypeError):
        return None


def _manifest_sig(directory: Path) -> tuple[int, int, int]:
    for name in ('manifest.json', 'active.json'):
        try:
            st = (directory / name).stat()
            return (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            continue
    return (0, 0, 0)


def snapshot_search_paths(source: str = DEFAULT_SOURCE) -> list[Path]:
    """Candidate paths for offline ranked counter snapshots, ordered by exact source first across all dirs.

    Searches the exact requested source (`qq101`/`opgg`/`dual`) across every candidate directory
    before falling back to other sources, preventing a hot-updated `dual` file from shadowing
    a real single-source file.
    """
    preferred = source if source in VALID_SOURCES else DEFAULT_SOURCE
    fallbacks = [s for s in VALID_SOURCES if s != preferred]
    ordered_sources = [preferred, *fallbacks]
    paths: list[Path] = []
    override = os.environ.get('LOL_RANKED_COUNTERS')
    if override:
        paths.append(Path(override))
    probe = _active_probe_dir()
    active_ver_dir = active_ranked_data_dir(probe)
    raw_dirs: list[Path] = []
    if active_ver_dir is not None:
        raw_dirs.append(active_ver_dir)
    raw_dirs.extend([
        probe / 'ranked-data',
        probe / 'ranked-counters',
        HERE.parent / 'data',
        HERE.parent / 'mvp-src' / 'data',
        ROOT / 'mvp' / 'data',
        ROOT / 'mvp-src' / 'data',
        ROOT / 'data',
    ])
    unique_dirs: list[Path] = []
    seen_dirs: set[Path] = set()
    for directory in raw_dirs:
        if directory in seen_dirs:
            continue
        seen_dirs.add(directory)
        unique_dirs.append(directory)

    for src in ordered_sources:
        for directory in unique_dirs:
            paths.append(directory / f'ranked-counters-{src}.json')
    for directory in unique_dirs:
        paths.append(directory / 'ranked-counters.json')
    return paths


@lru_cache(maxsize=8)
def _load_file(
    path_str: str,
    mtime_ns: int,
    size: int,
    ino: int = 0,
    manifest_sig: tuple[int, int, int] = (0, 0, 0),
) -> dict[str, Any]:
    data = json.loads(Path(path_str).read_text(encoding='utf-8'))
    return validate_snapshot(data)


def clear_snapshot_cache() -> None:
    _load_file.cache_clear()


def load_counter_snapshot(source: str = DEFAULT_SOURCE, path: str | Path | None = None) -> dict[str, Any]:
    """Load the best matching local offline counter snapshot, returning an empty shell if none exists.

    Honestly annotates `requestedSource` and `sourceFallback` if the requested single source
    is unavailable on disk and fell back to another snapshot (never fabricates winrate numbers).
    """
    preferred = source if source in VALID_SOURCES else DEFAULT_SOURCE
    candidates = [Path(path)] if path is not None else snapshot_search_paths(preferred)
    for candidate in candidates:
        try:
            stat = candidate.stat()
        except OSError:
            continue
        try:
            snap = _load_file(
                str(candidate),
                stat.st_mtime_ns,
                stat.st_size,
                stat.st_ino,
                _manifest_sig(candidate.parent),
            )
            actual = str(snap.get('source') or preferred)
            if actual != preferred:
                out = dict(snap)
                out['requestedSource'] = preferred
                out['sourceFallback'] = True
                return out
            return snap
        except (OSError, ValueError, TypeError):
            continue
    return {
        'schemaVersion': SCHEMA_VERSION,
        'source': preferred,
        'requestedSource': preferred,
        'sourceFallback': False,
        'champions': {},
    }
