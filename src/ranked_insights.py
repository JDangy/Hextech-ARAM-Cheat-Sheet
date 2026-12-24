"""Offline dual-source ranked insights: lane solo-kill rates, playtime winrate curves,
champion comp tags, static item prices, BP comp health analysis, and 1v1 matchup builder.

Strictly 100% pure local read-only data processing. Zero network calls at runtime.
"""
from __future__ import annotations

import json
import math
import os
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from ranked_counter_data import (
    CANONICAL_LANES,
    LANE_FULL_LABELS_ZH,
    LANE_LABELS_ZH,
    load_counter_snapshot,
    normalize_lane,
    normalize_rate,
    parse_qq101_js,
)
from runtime_paths import HERE, PROBE, ROOT

SCHEMA_VERSION = 1
CURVE_BUCKETS = ('early', 'mid', 'late')

# Thresholds for BP comp warnings and power-spike pills (ultra-restrained).
COMP_DAMAGE_MIN_LOCKED = 3
COMP_DAMAGE_THRESHOLD = 4
COMP_ROLE_MIN_LOCKED = 4
SPIKE_MIN_LOCKED_PER_TEAM = 3
SPIKE_DIFF_THRESHOLD = 0.012       # +1.2 percentage points
SPIKE_SLOPE_MARGIN = 0.004         # +0.4 pt clearer than opposite phase

# Curated overrides for champions whose CommunityDragon tactical/playstyle tags
# under- or over-report real Summoner's Rift comp roles (checked across all 173 champions).
_MIXED_DAMAGE_IDS = frozenset({
    10,   # Kayle (AP/AD on-hit)
    24,   # Jax (physical + heavy magic W/R)
    42,   # Corki (physical/true/magic)
    84,   # Akali
    96,   # Kog'Maw
    102,  # Shyvana
    106,  # Volibear
    110,  # Varus
    145,  # Kai'Sa
    777,  # Yone
    19,   # Warwick
    77,   # Udyr
    55,   # Katarina
    81,   # Ezreal
})
_FORCE_FRONTLINE_IDS = frozenset({
    3, 12, 14, 19, 27, 31, 32, 33, 36, 48, 50, 53, 54, 57, 58, 59, 62, 72, 75,
    77, 78, 79, 82, 86, 89, 98, 102, 106, 111, 113, 120, 122, 150, 154, 164,
    200, 201, 223, 240, 254, 266, 412, 420, 421, 497, 516, 526, 875, 887, 897,
    2, 6, 39, 104, 131, 245, 799, 950,
})
_FORCE_NO_FRONTLINE_IDS = frozenset({
    117, 16, 37, 40, 267, 350, 902, 147, 43, 25, 26, 143, 432, 888,  # Enchanters / ranged supports
    238, 222, 236, 103, 61, 112, 10, 17, 67, 51, 18, 21, 22, 29, 119, 202, 498, 523, 221, 901,
})
_FORCE_ENGAGE_IDS = frozenset({
    3,    # Galio
    12,   # Alistar
    14,   # Sion
    32,   # Amumu
    33,   # Rammus
    53,   # Blitzcrank
    54,   # Malphite
    56,   # Nocturne
    57,   # Maokai
    59,   # Jarvan IV
    62,   # Wukong
    72,   # Skarner
    79,   # Gragas
    85,   # Kennen
    89,   # Leona
    98,   # Shen
    111,  # Nautilus
    113,  # Sejuani
    120,  # Hecarim
    127,  # Lissandra
    131,  # Diana
    150,  # Gnar
    154,  # Zac
    164,  # Camille
    240,  # Kled
    254,  # Vi
    412,  # Thresh
    497,  # Rakan
    516,  # Ornn
    518,  # Neeko
    526,  # Rell
    777,  # Yone
    875,  # Sett
    897,  # K'Sante
    799,  # Ambessa
    133,  # Quinn (no, remove below)
}) - {133}
_FORCE_NO_ENGAGE_IDS = frozenset({
    122,  # Darius (juggernaut, no reliable long-range hard engage)
    36,   # Dr. Mundo
    75,   # Nasus
    86,   # Garen
    420,  # Illaoi
    82,   # Mordekaiser
    83,   # Yorick
    117,  # Lulu
    16,   # Soraka
    350,  # Yuumi
    238,  # Zed
    222,  # Jinx
    236,  # Lucian
    103,  # Ahri
    61,   # Orianna
    112,  # Viktor
    10,   # Kayle
    17,   # Teemo
})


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


# ---------------------------------------------------------------------------
# QQ 101 & OP.GG & CommunityDragon Parsers
# ---------------------------------------------------------------------------

def _bucket_for_minute(minute: float) -> str:
    if minute < 25.0:
        return 'early'
    if minute < 35.0:
        return 'mid'
    return 'late'


def parse_qq101_playtime_curve(raw_field: Any) -> dict[str, float] | None:
    """Parse QQ 101 `winrate_flow_playtime` (JSON string, dict, or list) into early/mid/late winrates."""
    if not raw_field:
        return None
    parsed = raw_field
    if isinstance(raw_field, str):
        text = raw_field.strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except ValueError:
            return None

    buckets: dict[str, list[float]] = {'early': [], 'mid': [], 'late': []}

    def _add(minute_val: Any, wr_val: Any) -> None:
        rate = normalize_rate(wr_val, scale_hint='auto')
        if rate is None:
            return
        minute: float | None = None
        if isinstance(minute_val, (int, float)) and not isinstance(minute_val, bool):
            minute = float(minute_val)
            if minute > 180:
                minute /= 60.0
        elif isinstance(minute_val, str):
            tok = minute_val.strip().lower()
            if tok in ('early', '<25', '0-25', '0~25'):
                minute = 20.0
            elif tok in ('mid', '25-35', '25~35', '25-30', '30-35'):
                minute = 30.0
            elif tok in ('late', '35+', '35-40', '40+'):
                minute = 38.0
            else:
                digits = ''.join(ch for ch in tok.split('-')[0].split('~')[0] if ch.isdigit() or ch == '.')
                if digits:
                    try:
                        minute = float(digits)
                        if minute > 180:
                            minute /= 60.0
                    except ValueError:
                        minute = None
        if minute is not None:
            buckets[_bucket_for_minute(minute)].append(rate)

    if isinstance(parsed, dict):
        for k, v in parsed.items():
            if isinstance(v, dict):
                wr = v.get('winrate') or v.get('winRate') or v.get('rate')
                mt = v.get('playtime') or v.get('time') or v.get('minute') or k
                _add(mt, wr)
            else:
                _add(k, v)
    elif isinstance(parsed, list):
        for item in parsed:
            if not isinstance(item, dict):
                continue
            wr = item.get('winrate') or item.get('winRate') or item.get('rate')
            mt = item.get('playtime') or item.get('game_length') or item.get('time') or item.get('minute')
            _add(mt, wr)

    out = {k: round(sum(vals) / len(vals), 4) for k, vals in buckets.items() if vals}
    return out if out else None


def parse_qq101_insights(
    champion_id: int,
    raw_js_or_dict: str | dict[str, Any],
    *,
    min_games: int = 10,
) -> dict[str, Any]:
    """Extract per-lane solo-kill rates (`ikillrate`) and playtime winrate curves from QQ 101.

    Empirically verified direction on QQ 101 `championFight`:
      - Darius (122) vs Kayle (10): championid1=122, championid2=10 -> ikillrate=6275 (62.75%)
      - Kayle (10) vs Darius (122): championid1=10, championid2=122 -> ikillrate=3725 (37.25%)
      - Pantheon (80) vs Kassadin (38): championid1=80, championid2=38 -> ikillrate=6137 (61.37%)
    Therefore `ikillrate / 10000` strictly represents `championid1`'s lane solo-kill share vs `championid2`.
    """
    payload = parse_qq101_js(raw_js_or_dict) if isinstance(raw_js_or_dict, str) else raw_js_or_dict
    if not isinstance(payload, dict):
        raise ValueError('Invalid qq101 payload')
    root = payload.get('list') if isinstance(payload.get('list'), dict) else payload
    lane_raw = root.get('championLane')
    fight_raw = root.get('championFight')
    patch = str(payload.get('gameVer') or payload.get('version') or root.get('version') or '')

    valid_lanes: set[str] = set()
    curves: dict[str, dict[str, float]] = {}
    if isinstance(lane_raw, dict):
        for lane_key, stats in lane_raw.items():
            lane = normalize_lane(lane_key)
            if not lane or not isinstance(stats, dict):
                continue
            if not patch and stats.get('gameversion'):
                patch = str(stats['gameversion'])
            # Ignore placeholder lanes like {'hold3': ''}.
            if any(stats.get(f) not in (None, '') for f in ('lanewinrate', 'winrate', 'lanrate', 'igamecnt')):
                valid_lanes.add(lane)
            curve = parse_qq101_playtime_curve(stats.get('winrate_flow_playtime'))
            if curve:
                curves[lane] = curve

    solo_kills_by_lane: dict[str, dict[str, dict[str, Any]]] = {}
    if isinstance(fight_raw, dict):
        for lane_key, container in fight_raw.items():
            lane = normalize_lane(lane_key)
            if not lane:
                continue
            if valid_lanes and lane not in valid_lanes:
                continue
            matchups: dict[str, dict[str, Any]] = {}
            for row in _iter_qq101_fight_rows(container):
                cid1 = _positive_int(row.get('championid1'))
                cid2 = _positive_int(row.get('championid2'))
                raw_kill = normalize_rate(row.get('ikillrate'), scale_hint='bp')
                if raw_kill is None:
                    continue
                raw_wr = normalize_rate(row.get('winrate'), scale_hint='bp')
                if cid1 == champion_id and cid2 and cid2 != champion_id:
                    opp_id = cid2
                    my_kill = round(raw_kill, 4)
                    my_wr = round(raw_wr, 4) if raw_wr is not None else None
                elif cid2 == champion_id and cid1 and cid1 != champion_id:
                    opp_id = cid1
                    my_kill = round(1.0 - raw_kill, 4)
                    my_wr = round(1.0 - raw_wr, 4) if raw_wr is not None else None
                elif cid1 is None and cid2 and cid2 != champion_id:
                    opp_id = cid2
                    my_kill = round(raw_kill, 4)
                    my_wr = round(raw_wr, 4) if raw_wr is not None else None
                else:
                    continue
                games = 0
                for gfield in ('igamecnt', 'total', 'games', 'play'):
                    if row.get(gfield) is not None:
                        games = _nonneg_int(row.get(gfield))
                        if games > 0:
                            break
                if min_games > 0 and games > 0 and games < min_games:
                    continue
                opp_key = str(opp_id)
                prev = matchups.get(opp_key)
                if prev is None or games > prev.get('games', 0):
                    entry: dict[str, Any] = {'rate': my_kill, 'games': games}
                    if my_wr is not None:
                        entry['winRate'] = my_wr
                    matchups[opp_key] = entry
            if matchups:
                solo_kills_by_lane[lane] = matchups

    lanes_out: dict[str, dict[str, Any]] = {}
    for lane in sorted(set(curves) | set(solo_kills_by_lane),
                       key=lambda x: CANONICAL_LANES.index(x) if x in CANONICAL_LANES else 99):
        lane_obj: dict[str, Any] = {}
        if lane in curves:
            lane_obj['curve'] = curves[lane]
        if lane in solo_kills_by_lane:
            lane_obj['soloKills'] = solo_kills_by_lane[lane]
        if lane_obj:
            lanes_out[lane] = lane_obj

    return {'id': int(champion_id), 'patch': patch, 'lanes': lanes_out}


def parse_opgg_game_lengths(payload: dict[str, Any] | None) -> dict[str, float] | None:
    """Parse OP.GG `data.game_lengths` into normalized `early` (<25m), `mid` (25-35m), `late` (35m+)."""
    if not isinstance(payload, dict):
        return None
    data = payload.get('data') if isinstance(payload.get('data'), dict) else payload
    rows = data.get('game_lengths')
    if not isinstance(rows, list) or not rows:
        return None
    buckets: dict[str, list[float]] = {'early': [], 'mid': [], 'late': []}
    for row in rows:
        if not isinstance(row, dict):
            continue
        gl = row.get('game_length')
        if not isinstance(gl, (int, float)) or isinstance(gl, bool):
            continue
        rate = normalize_rate(row.get('rate'), scale_hint='auto')
        if rate is None or rate <= 0.0:
            continue
        buckets[_bucket_for_minute(float(gl))].append(rate)
    out = {k: round(sum(vals) / len(vals), 4) for k, vals in buckets.items() if vals}
    return out if out else None


def fuse_time_curves(
    qq_curve: dict[str, float] | None,
    op_curve: dict[str, float] | None,
) -> dict[str, float] | None:
    """Fuse QQ 101 and OP.GG playtime winrate curves into unified `early`/`mid`/`late` (0..1)."""
    out: dict[str, float] = {}
    for key in CURVE_BUCKETS:
        vals = []
        for src in (qq_curve, op_curve):
            if isinstance(src, dict):
                v = src.get(key)
                if isinstance(v, (int, float)) and not isinstance(v, bool) and 0.0 < float(v) < 1.0:
                    vals.append(float(v))
        if vals:
            out[key] = round(sum(vals) / len(vals), 4)
    return out if out else None


def classify_champion_tags(
    cdragon_champ: dict[str, Any] | None,
    *,
    champion_id: int | None = None,
) -> dict[str, Any]:
    """Generate compact comp tags (`damage`, `frontline`, `engage`) from CommunityDragon champion data."""
    cid = _positive_int(champion_id or (cdragon_champ or {}).get('id'))
    roles = {str(r).strip().lower() for r in ((cdragon_champ or {}).get('roles') or ())}
    tactical = (cdragon_champ or {}).get('tacticalInfo') or {}
    playstyle = (cdragon_champ or {}).get('playstyleInfo') or {}
    tag_info = (cdragon_champ or {}).get('championTagInfo') or {}

    dmg_type = str(tactical.get('damageType') or '').strip()
    attack_type = str(tactical.get('attackType') or '').strip().lower()
    durability = _nonneg_int(playstyle.get('durability'))
    crowd_control = _nonneg_int(playstyle.get('crowdControl'))
    tag_labels = {
        str(tag_info.get('championTagPrimary') or '').strip().lower(),
        str(tag_info.get('championTagSecondary') or '').strip().lower(),
    } - {''}

    if cid in _MIXED_DAMAGE_IDS or dmg_type == 'kMixed':
        damage = 'mixed'
    elif dmg_type == 'kMagic':
        damage = 'ap'
    elif dmg_type == 'kPhysical':
        damage = 'ad'
    elif 'mage' in roles and 'marksman' not in roles and 'fighter' not in roles:
        damage = 'ap'
    else:
        damage = 'ad'

    if cid in _FORCE_NO_FRONTLINE_IDS:
        frontline = False
    elif cid in _FORCE_FRONTLINE_IDS:
        frontline = True
    else:
        frontline = bool(
            'tank' in roles
            or durability >= 3
            or ('fighter' in roles and durability >= 2 and attack_type == 'melee')
        )

    if cid in _FORCE_NO_ENGAGE_IDS:
        engage = False
    elif cid in _FORCE_ENGAGE_IDS:
        engage = True
    else:
        engage = bool(
            'initiator' in tag_labels
            or ('tank' in roles and crowd_control >= 3)
            or ('dive' in tag_labels and crowd_control >= 2)
        )

    return {
        'damage': damage,
        'frontline': frontline,
        'engage': engage,
    }


def extract_item_prices(cdragon_items: Any) -> dict[str, int]:
    """Extract compact `{str(itemId): totalGold}` mapping for all positive-price items."""
    prices: dict[str, int] = {}
    if not isinstance(cdragon_items, list):
        return prices
    for item in cdragon_items:
        if not isinstance(item, dict):
            continue
        item_id = _positive_int(item.get('id'))
        if item_id is None:
            continue
        price_total = _nonneg_int(item.get('priceTotal'))
        if price_total <= 0:
            price_total = _nonneg_int(item.get('price'))
        if price_total > 0:
            prices[str(item_id)] = int(price_total)
    return dict(sorted(prices.items(), key=lambda kv: int(kv[0])))


def build_insights_snapshot(
    champions: dict[int, dict[str, Any]],
    *,
    item_prices: dict[str, int] | None = None,
    patch: str = '',
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Assemble schema-v1 compact dual-source ranked insights snapshot."""
    champs_out: dict[str, dict[str, Any]] = {}
    for cid in sorted(champions):
        entry = champions[cid]
        lanes_out: dict[str, dict[str, Any]] = {}
        raw_lanes = entry.get('lanes') or {}
        for lane in sorted(
            raw_lanes,
            key=lambda x: CANONICAL_LANES.index(x) if x in CANONICAL_LANES else 99,
        ):
            l_obj = raw_lanes[lane]
            if not isinstance(l_obj, dict):
                continue
            compact_lane: dict[str, Any] = {}
            if l_obj.get('curve'):
                compact_lane['curve'] = l_obj['curve']
            if l_obj.get('soloKills'):
                compact_lane['soloKills'] = dict(
                    sorted(l_obj['soloKills'].items(), key=lambda kv: int(kv[0]))
                )
            if compact_lane:
                lanes_out[lane] = compact_lane
        row_out: dict[str, Any] = {
            'id': int(cid),
            'tags': entry.get('tags') or {'damage': 'ad', 'frontline': False, 'engage': False},
            'lanes': lanes_out,
        }
        if entry.get('primaryLane'):
            row_out['primaryLane'] = entry['primaryLane']
        champs_out[str(cid)] = row_out

    return {
        'schemaVersion': SCHEMA_VERSION,
        'source': 'dual',
        'patch': patch,
        'generatedAt': generated_at or datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
        'itemPrices': dict(sorted((item_prices or {}).items(), key=lambda kv: int(kv[0]))),
        'champions': champs_out,
    }


# ---------------------------------------------------------------------------
# Local Snapshot Loading & Fast O(1) Accessors
# ---------------------------------------------------------------------------

def validate_insights_snapshot(doc: Any) -> dict[str, Any]:
    if not isinstance(doc, dict):
        raise ValueError('Insights snapshot root must be an object')
    if doc.get('schemaVersion') != SCHEMA_VERSION:
        raise ValueError(f'Unsupported insights snapshot schemaVersion: {doc.get("schemaVersion")}')
    if not isinstance(doc.get('champions'), dict):
        raise ValueError('Insights snapshot missing champions map')
    return doc


def insights_snapshot_search_paths() -> list[Path]:
    paths: list[Path] = []
    override = os.environ.get('LOL_RANKED_INSIGHTS')
    if override:
        paths.append(Path(override))
    dirs = [
        PROBE / 'ranked-insights',
        HERE.parent / 'data',
        HERE.parent / 'mvp-src' / 'data',
        ROOT / 'mvp' / 'data',
        ROOT / 'mvp-src' / 'data',
        ROOT / 'data',
    ]
    seen: set[Path] = set()
    for directory in dirs:
        if directory in seen:
            continue
        seen.add(directory)
        paths.append(directory / 'ranked-insights-dual.json')
        paths.append(directory / 'ranked-insights.json')
    return paths


@lru_cache(maxsize=4)
def _load_insights_file(path_str: str, mtime_ns: int, size: int) -> dict[str, Any]:
    doc = json.loads(Path(path_str).read_text(encoding='utf-8'))
    return validate_insights_snapshot(doc)


def load_insights_snapshot(path: str | Path | None = None) -> dict[str, Any]:
    candidates = [Path(path)] if path is not None else insights_snapshot_search_paths()
    for candidate in candidates:
        try:
            stat = candidate.stat()
        except OSError:
            continue
        try:
            return _load_insights_file(str(candidate), stat.st_mtime_ns, stat.st_size)
        except (OSError, ValueError, TypeError):
            continue
    return {
        'schemaVersion': SCHEMA_VERSION,
        'source': 'dual',
        'itemPrices': {},
        'champions': {},
    }


def get_item_prices(snapshot: dict[str, Any] | None = None) -> dict[int, int]:
    """Return O(1) int-keyed `{itemId: totalGold}` dictionary."""
    snap = snapshot if snapshot is not None else load_insights_snapshot()
    raw = (snap or {}).get('itemPrices') or {}
    out: dict[int, int] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            iid = _positive_int(k)
            price = _nonneg_int(v)
            if iid is not None and price > 0:
                out[iid] = price
    return out


def get_champion_tags(
    champion_id: int | None,
    *,
    snapshot: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    cid = _positive_int(champion_id)
    if cid is None:
        return None
    snap = snapshot if snapshot is not None else load_insights_snapshot()
    entry = ((snap or {}).get('champions') or {}).get(str(cid))
    if not isinstance(entry, dict):
        return None
    tags = entry.get('tags')
    return dict(tags) if isinstance(tags, dict) else None


def get_champion_curve(
    champion_id: int | None,
    lane: str | None = None,
    *,
    snapshot: dict[str, Any] | None = None,
) -> dict[str, float] | None:
    cid = _positive_int(champion_id)
    if cid is None:
        return None
    snap = snapshot if snapshot is not None else load_insights_snapshot()
    entry = ((snap or {}).get('champions') or {}).get(str(cid))
    if not isinstance(entry, dict):
        return None
    lanes = entry.get('lanes') or {}
    if not isinstance(lanes, dict) or not lanes:
        return None
    norm_lane = normalize_lane(lane) if lane else None
    lane_obj = lanes.get(norm_lane) if norm_lane else None
    if not isinstance(lane_obj, dict) or not lane_obj.get('curve'):
        primary = entry.get('primaryLane')
        lane_obj = lanes.get(primary) if primary else None
    if not isinstance(lane_obj, dict) or not lane_obj.get('curve'):
        lane_obj = next((obj for obj in lanes.values() if isinstance(obj, dict) and obj.get('curve')), None)
    if not isinstance(lane_obj, dict):
        return None
    curve = lane_obj.get('curve')
    if not isinstance(curve, dict):
        return None
    out = {k: float(curve[k]) for k in CURVE_BUCKETS if isinstance(curve.get(k), (int, float))}
    return out if out else None


def get_solo_kill_insight(
    my_champion_id: int | None,
    enemy_champion_id: int | None,
    lane: str | None = None,
    *,
    snapshot: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Lookup lane solo-kill share for `my_champion_id` against `enemy_champion_id`.

    Falls back to the exact symmetric complement `1 - enemy_rate` if only the opponent's
    table recorded this matchup.
    """
    my_id = _positive_int(my_champion_id)
    en_id = _positive_int(enemy_champion_id)
    if my_id is None or en_id is None or my_id == en_id:
        return None
    snap = snapshot if snapshot is not None else load_insights_snapshot()
    champs = (snap or {}).get('champions') or {}
    norm_lane = normalize_lane(lane) if lane else None

    def _probe(src_id: int, dst_id: int, invert: bool) -> dict[str, Any] | None:
        entry = champs.get(str(src_id))
        if not isinstance(entry, dict):
            return None
        lanes = entry.get('lanes') or {}
        search_lanes: list[str] = []
        if norm_lane and norm_lane in lanes:
            search_lanes.append(norm_lane)
        primary = entry.get('primaryLane')
        if primary and primary in lanes and primary not in search_lanes:
            search_lanes.append(primary)
        for ln in lanes:
            if ln not in search_lanes:
                search_lanes.append(ln)
        for ln in search_lanes:
            sk = (lanes.get(ln) or {}).get('soloKills') or {}
            row = sk.get(str(dst_id))
            if not isinstance(row, dict):
                continue
            rate = row.get('rate')
            if not isinstance(rate, (int, float)) or isinstance(rate, bool):
                continue
            final_rate = round(1.0 - float(rate), 4) if invert else round(float(rate), 4)
            wr = row.get('winRate')
            final_wr = (
                round(1.0 - float(wr), 4) if (invert and isinstance(wr, (int, float)))
                else (round(float(wr), 4) if isinstance(wr, (int, float)) else None)
            )
            return {
                'rate': final_rate,
                'games': _nonneg_int(row.get('games')),
                'winRate': final_wr,
                'lane': ln,
                'inverted': invert,
            }
        return None

    direct = _probe(my_id, en_id, invert=False)
    if direct is not None:
        return direct
    return _probe(en_id, my_id, invert=True)


# ---------------------------------------------------------------------------
# Task 3: BP Comp Health & Team Power-Spike Analysis
# ---------------------------------------------------------------------------

def _team_average_curve(
    slots: list[dict[str, Any]],
    snapshot: dict[str, Any],
) -> tuple[dict[str, float] | None, int]:
    sums = {k: 0.0 for k in CURVE_BUCKETS}
    counts = {k: 0 for k in CURVE_BUCKETS}
    matched_champs = 0
    for slot in slots:
        if not isinstance(slot, dict) or not slot.get('locked'):
            continue
        cid = _positive_int(slot.get('championId'))
        if not cid:
            continue
        curve = get_champion_curve(cid, slot.get('lane'), snapshot=snapshot)
        if not curve:
            continue
        matched_champs += 1
        for k in CURVE_BUCKETS:
            if k in curve:
                sums[k] += curve[k]
                counts[k] += 1
    if matched_champs == 0 or any(counts[k] == 0 for k in CURVE_BUCKETS):
        return None, matched_champs
    return {k: round(sums[k] / counts[k], 4) for k in CURVE_BUCKETS}, matched_champs


def analyze_bp_comp(
    my_slots: list[dict[str, Any]],
    their_slots: list[dict[str, Any]],
    *,
    insights: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate ally comp hard-flaw warnings and ally-vs-enemy playtime power-spike pill.

    Ultra-restrained trigger rules:
      - Ally comp warnings require >= 3 locked allies for full AD/AP (>=4 pure AD or >=4 pure AP)
        and >= 4 locked allies for missing frontline (`frontline == 0`) or missing engage (`engage == 0`).
      - Power-spike comparison requires >= 3 locked champions with curve data on BOTH teams;
        uses each slot's effective `lane` (honoring manual BP lane overrides!).
      - Balanced curves emit no spike pill so the bar stays quiet and unobtrusive.
      - Returns at most 3 pills total.
    """
    snap = insights if insights is not None else load_insights_snapshot()
    my_locked = [s for s in (my_slots or ()) if isinstance(s, dict) and s.get('locked') and _positive_int(s.get('championId'))]
    their_locked = [s for s in (their_slots or ()) if isinstance(s, dict) and s.get('locked') and _positive_int(s.get('championId'))]

    ad_count = 0
    ap_count = 0
    mixed_count = 0
    frontline_count = 0
    engage_count = 0
    tagged_allies = 0

    for slot in my_locked:
        tags = get_champion_tags(slot.get('championId'), snapshot=snap)
        if not tags:
            continue
        tagged_allies += 1
        dmg = tags.get('damage')
        if dmg == 'ad':
            ad_count += 1
        elif dmg == 'ap':
            ap_count += 1
        elif dmg == 'mixed':
            mixed_count += 1
        if tags.get('frontline'):
            frontline_count += 1
        if tags.get('engage'):
            engage_count += 1

    warnings: list[dict[str, Any]] = []
    if len(my_locked) >= COMP_DAMAGE_MIN_LOCKED and tagged_allies >= COMP_DAMAGE_MIN_LOCKED:
        if ad_count >= COMP_DAMAGE_THRESHOLD:
            warnings.append({'kind': 'damage', 'tone': 'warn', 'text': f'⚠ 全物理({ad_count}AD)'})
        elif ap_count >= COMP_DAMAGE_THRESHOLD:
            warnings.append({'kind': 'damage', 'tone': 'warn', 'text': f'⚠ 全魔法({ap_count}AP)'})

    if len(my_locked) >= COMP_ROLE_MIN_LOCKED and tagged_allies >= COMP_ROLE_MIN_LOCKED:
        if frontline_count == 0:
            warnings.append({'kind': 'frontline', 'tone': 'warn', 'text': '⚠ 缺前排'})
        if engage_count == 0:
            warnings.append({'kind': 'engage', 'tone': 'warn', 'text': '⚠ 缺开团'})

    spike: dict[str, Any] | None = None
    curve_diff: dict[str, float] | None = None
    my_curve, my_curve_n = _team_average_curve(my_locked, snap)
    their_curve, their_curve_n = _team_average_curve(their_locked, snap)

    if (len(my_locked) >= SPIKE_MIN_LOCKED_PER_TEAM
            and len(their_locked) >= SPIKE_MIN_LOCKED_PER_TEAM
            and my_curve_n >= SPIKE_MIN_LOCKED_PER_TEAM
            and their_curve_n >= SPIKE_MIN_LOCKED_PER_TEAM
            and my_curve is not None and their_curve is not None):
        diff_e = round(my_curve['early'] - their_curve['early'], 4)
        diff_m = round(my_curve['mid'] - their_curve['mid'], 4)
        diff_l = round(my_curve['late'] - their_curve['late'], 4)
        curve_diff = {'early': diff_e, 'mid': diff_m, 'late': diff_l}

        if diff_e >= SPIKE_DIFF_THRESHOLD and diff_e >= diff_l + SPIKE_SLOPE_MARGIN:
            spike = {'kind': 'spike', 'tone': 'early', 'text': '前25m强势'}
        elif diff_l >= SPIKE_DIFF_THRESHOLD and diff_l >= diff_e + SPIKE_SLOPE_MARGIN:
            spike = {'kind': 'spike', 'tone': 'late', 'text': '35m+发力'}
        elif diff_m >= SPIKE_DIFF_THRESHOLD and diff_m >= diff_e + SPIKE_SLOPE_MARGIN and diff_m >= diff_l + SPIKE_SLOPE_MARGIN:
            spike = {'kind': 'spike', 'tone': 'mid', 'text': '中期发力'}

    # Cap at 3 micro-pills total; prioritize spike + up to 2 warnings when spike is present.
    pills: list[dict[str, Any]] = []
    if spike is not None:
        pills.extend(warnings[:2])
        pills.append(spike)
    else:
        pills.extend(warnings[:3])

    return {
        'active': bool(pills),
        'pills': pills,
        'warnings': warnings,
        'spike': spike,
        'summary': {
            'allyLocked': len(my_locked),
            'enemyLocked': len(their_locked),
            'ad': ad_count,
            'ap': ap_count,
            'mixed': mixed_count,
            'frontline': frontline_count,
            'engage': engage_count,
        },
        'myCurve': my_curve,
        'theirCurve': their_curve,
        'curveDiff': curve_diff,
    }


# ---------------------------------------------------------------------------
# Task 4: In-Game `~` 1v1 Lane Matchup Solo-Kill & Power-Spike Card Data
# ---------------------------------------------------------------------------

def lookup_matchup_delta(
    my_champion_id: int,
    enemy_champion_id: int,
    lane: str | None = None,
    *,
    counter_snapshot: dict[str, Any] | None = None,
) -> float | None:
    """Return net matchup delta from MY perspective (`+` means I counter enemy, `-` means enemy counters me)."""
    snap = counter_snapshot if counter_snapshot is not None else load_counter_snapshot('dual')
    champs = (snap or {}).get('champions') or {}
    norm_lane = normalize_lane(lane) if lane else None

    def _find_in(target_id: int, cand_id: int) -> float | None:
        entry = champs.get(str(target_id))
        if not isinstance(entry, dict):
            return None
        lanes = entry.get('lanes') or {}
        order = [norm_lane] if (norm_lane and norm_lane in lanes) else []
        order.extend(ln for ln in lanes if ln not in order)
        for ln in order:
            for row in (lanes.get(ln) or {}).get('counters') or ():
                if isinstance(row, dict) and _positive_int(row.get('championId')) == cand_id:
                    d = row.get('delta')
                    if isinstance(d, (int, float)) and not isinstance(d, bool):
                        return round(float(d), 4)
        return None

    # If I appear in enemy's counter list, positive delta means I counter enemy.
    my_advantage = _find_in(enemy_champion_id, my_champion_id)
    if my_advantage is not None:
        return my_advantage
    # If enemy appears in my counter list, enemy's positive delta is my negative delta.
    enemy_advantage = _find_in(my_champion_id, enemy_champion_id)
    if enemy_advantage is not None:
        return round(-enemy_advantage, 4)
    return None


def _matchup_conclusion(
    solo_rate: float | None,
    delta: float | None,
    my_curve: dict[str, float] | None,
    enemy_curve: dict[str, float] | None,
) -> tuple[str, str]:
    """Return concise (conclusion_text, tone) summarizing laning pressure & scaling trend."""
    lane_part = ''
    if solo_rate is not None:
        if solo_rate >= 0.55:
            lane_part = '对线强压'
        elif solo_rate >= 0.515:
            lane_part = '对线小优'
        elif solo_rate <= 0.45:
            lane_part = '对线承压'
        elif solo_rate <= 0.485:
            lane_part = '对线偏弱'
        else:
            lane_part = '对线均势'

    scale_part = ''
    if my_curve and enemy_curve:
        early_diff = my_curve.get('early', 0.5) - enemy_curve.get('early', 0.5)
        late_diff = my_curve.get('late', 0.5) - enemy_curve.get('late', 0.5)
        if late_diff >= 0.015 and late_diff > early_diff + 0.01:
            scale_part = '35m+反超' if (solo_rate is not None and solo_rate < 0.49) else '后期发力'
        elif early_diff >= 0.015 and early_diff > late_diff + 0.01:
            scale_part = '早推滚雪球' if (solo_rate is not None and solo_rate >= 0.51) else '前25m抓节奏'
        elif late_diff <= -0.015 and early_diff > late_diff + 0.01:
            scale_part = '后期易被反超'
        elif delta is not None and delta >= 0.015:
            scale_part = '整体克制'
        elif delta is not None and delta <= -0.015:
            scale_part = '防被滚雪球'
    elif delta is not None:
        if delta >= 0.015:
            scale_part = '整体占优'
        elif delta <= -0.015:
            scale_part = '整体劣势'

    if lane_part and scale_part:
        text = f'{lane_part} · {scale_part}'
    elif lane_part:
        text = f'{lane_part} · 看对线细节'
    elif scale_part:
        text = scale_part
    else:
        text = '均势对局 · 看操作细节'

    if (delta is not None and delta >= 0.015) or (solo_rate is not None and solo_rate >= 0.54):
        tone = 'pos'
    elif (delta is not None and delta <= -0.015) or (solo_rate is not None and solo_rate <= 0.46):
        tone = 'neg'
    else:
        tone = 'neutral'
    return text, tone


def resolve_ingame_lane_opponent(
    my_champion_id: int | None,
    *,
    live_playerlist: list[dict[str, Any]] | None = None,
    bp_lanes: dict[str, Any] | None = None,
    match_snapshot: dict[str, Any] | None = None,
    insights: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Identify local player's lane and opposing lane champion from BP state + 2999 playerlist.

    Priority:
      1. Exact lane from BP manual/final lanes (`bp_lanes`) + `liveclientdata/playerlist` `position`.
      2. Match enemy with same lane (`position` or BP inferred lane).
      3. Graceful fallback: match enemy with highest solo-kill/counter overlap in my lane,
         or return `matched=False` with my hero & curve intact.
    """
    my_id = _positive_int(my_champion_id)
    if my_id is None:
        return {'matched': False, 'myChampionId': None, 'enemyChampionId': None, 'lane': None}

    snap = insights if insights is not None else load_insights_snapshot()
    my_lane: str | None = None
    enemies: list[tuple[int, str | None]] = []

    # 1. Extract from liveclientdata/playerlist if provided.
    if isinstance(live_playerlist, list) and live_playerlist:
        from game_states import _champion_key
        my_team: str | None = None
        parsed_rows: list[tuple[int, str | None, str | None]] = []
        for row in live_playerlist:
            if not isinstance(row, dict):
                continue
            cid = _positive_int(row.get('championId')) or _champion_key(row)[2]
            if not cid:
                continue
            team = row.get('team')
            pos = normalize_lane(row.get('position'))
            parsed_rows.append((cid, team, pos))
            if cid == my_id and my_team is None:
                my_team = team
                if pos:
                    my_lane = pos
        if my_team is not None:
            for cid, team, pos in parsed_rows:
                if team and team != my_team:
                    enemies.append((cid, pos))

    # 2. Merge BP final/manual lanes (manual BP override takes priority when present).
    bp_enemy_lanes: dict[int, str] = {}
    if isinstance(bp_lanes, dict):
        if bp_lanes.get('myLane'):
            my_lane = normalize_lane(bp_lanes['myLane']) or my_lane
        for raw_cid, raw_lane in (bp_lanes.get('enemyLanes') or {}).items():
            ecid = _positive_int(raw_cid)
            elane = normalize_lane(raw_lane)
            if ecid and elane:
                bp_enemy_lanes[ecid] = elane

    # 3. Supplement enemy list from match_snapshot if live_playerlist wasn't available.
    if not enemies and isinstance(match_snapshot, dict):
        t1 = match_snapshot.get('teamOne') or []
        t2 = match_snapshot.get('teamTwo') or []
        in_t1 = any(_positive_int(p.get('championId')) == my_id for p in t1 if isinstance(p, dict))
        in_t2 = any(_positive_int(p.get('championId')) == my_id for p in t2 if isinstance(p, dict))
        ally_side, enemy_side = (t1, t2) if in_t1 else ((t2, t1) if in_t2 else ([], []))
        for p in ally_side:
            if isinstance(p, dict) and _positive_int(p.get('championId')) == my_id and not my_lane:
                my_lane = normalize_lane(p.get('position'))
        for p in enemy_side:
            if isinstance(p, dict):
                ecid = _positive_int(p.get('championId'))
                if ecid:
                    enemies.append((ecid, normalize_lane(p.get('position'))))

    if not enemies and bp_enemy_lanes:
        enemies = [(ecid, elane) for ecid, elane in bp_enemy_lanes.items()]

    # Apply BP manual/final enemy lane overrides over live API empty/missing positions.
    merged_enemies: list[tuple[int, str | None]] = []
    for ecid, live_pos in enemies:
        merged_enemies.append((ecid, bp_enemy_lanes.get(ecid) or live_pos))

    if not my_lane:
        entry = ((snap or {}).get('champions') or {}).get(str(my_id)) or {}
        my_lane = normalize_lane(entry.get('primaryLane'))

    # Direct same-lane match.
    if my_lane:
        for ecid, epos in merged_enemies:
            if epos == my_lane:
                return {'matched': True, 'myChampionId': my_id, 'enemyChampionId': ecid, 'lane': my_lane}

    # Fallback: pick enemy with strongest direct solo-kill matchup sample in my_lane.
    best_enemy: int | None = None
    best_score = -1
    for ecid, _ in merged_enemies:
        sk = get_solo_kill_insight(my_id, ecid, my_lane, snapshot=snap)
        if sk is not None:
            score = sk.get('games', 0) + (500 if sk.get('lane') == my_lane else 0)
            if score > best_score:
                best_score = score
                best_enemy = ecid
    if best_enemy is not None:
        return {'matched': True, 'myChampionId': my_id, 'enemyChampionId': best_enemy, 'lane': my_lane}

    # Final fallback: if enemies exist, pick enemy whose primaryLane matches my_lane.
    if my_lane:
        champs = (snap or {}).get('champions') or {}
        for ecid, _ in merged_enemies:
            if (champs.get(str(ecid)) or {}).get('primaryLane') == my_lane:
                return {'matched': True, 'myChampionId': my_id, 'enemyChampionId': ecid, 'lane': my_lane}

    return {'matched': False, 'myChampionId': my_id, 'enemyChampionId': None, 'lane': my_lane}


def build_matchup_card_data(
    my_champion_id: int | None,
    enemy_champion_id: int | None,
    lane: str | None = None,
    *,
    insights: dict[str, Any] | None = None,
    counter_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Assemble complete data payload for the in-game `~` 1v1 matchup & spike quick-reference card."""
    my_id = _positive_int(my_champion_id)
    if my_id is None:
        return None
    snap = insights if insights is not None else load_insights_snapshot()
    norm_lane = normalize_lane(lane) if lane else None
    if not norm_lane:
        norm_lane = normalize_lane((((snap or {}).get('champions') or {}).get(str(my_id)) or {}).get('primaryLane'))

    en_id = _positive_int(enemy_champion_id)
    my_curve = get_champion_curve(my_id, norm_lane, snapshot=snap)
    enemy_curve = get_champion_curve(en_id, norm_lane, snapshot=snap) if en_id else None
    solo = get_solo_kill_insight(my_id, en_id, norm_lane, snapshot=snap) if en_id else None
    delta = lookup_matchup_delta(my_id, en_id, norm_lane, counter_snapshot=counter_snapshot) if en_id else None

    if delta is None and solo is not None and solo.get('winRate') is not None:
        # Smooth fallback to raw matchup WR centered at 50% when pair isn't in top-15 counter list.
        delta = round(float(solo['winRate']) - 0.5, 4)

    solo_rate = solo['rate'] if solo else None
    solo_games = solo['games'] if solo else 0
    conclusion, tone = _matchup_conclusion(solo_rate, delta, my_curve, enemy_curve)

    return {
        'matched': en_id is not None,
        'myChampionId': my_id,
        'enemyChampionId': en_id,
        'lane': norm_lane,
        'laneLabel': LANE_FULL_LABELS_ZH.get(norm_lane or '', '') or LANE_LABELS_ZH.get(norm_lane or '', ''),
        'soloKillRate': solo_rate,
        'soloKillGames': solo_games,
        'matchupDelta': delta,
        'myCurve': my_curve,
        'enemyCurve': enemy_curve,
        'conclusion': conclusion if en_id else '未匹配同路对位英雄',
        'tone': tone if en_id else 'neutral',
    }


# ---------------------------------------------------------------------------
# Task 5: Live Tab Visible Equipment Gold Helpers
# ---------------------------------------------------------------------------

def compute_player_item_gold(
    items: Any,
    item_prices: dict[int, int] | None = None,
) -> int:
    """Compute total gold value of currently visible equipped items from `liveclientdata/playerlist`.

    Handles stacked consumables/components (`count`), unknown item IDs (0g), and malformed rows safely.
    """
    if not isinstance(items, list) or not items:
        return 0
    prices = item_prices if item_prices is not None else get_item_prices()
    total = 0
    for row in items:
        if not isinstance(row, dict):
            continue
        iid = _positive_int(row.get('itemID') if 'itemID' in row else row.get('itemId'))
        if iid is None:
            continue
        raw_count = row.get('count', 1)
        count = raw_count if (type(raw_count) is int and 1 <= raw_count <= 99) else (1 if raw_count is None else 0)
        if count <= 0:
            continue
        unit_price = prices.get(iid, 0)
        if unit_price > 0:
            total += unit_price * count
    return total


def format_gold_compact(gold: int | float | None) -> str:
    """Format visible equipment gold compactly (half-up): `6250 -> '6.3k'`, `950 -> '950'`."""
    if gold is None or isinstance(gold, bool):
        return '—'
    val = max(0, int(round(float(gold))))
    if val >= 1000:
        tenths = (val + 50) // 100
        return f'{tenths / 10.0:.1f}k'
    return str(val)


def compute_live_teams_item_gold(
    live_playerlist: Any,
    item_prices: dict[int, int] | None = None,
) -> dict[str, Any]:
    """Extract per-champion and per-team visible equipment gold from `liveclientdata/playerlist`."""
    if not isinstance(live_playerlist, list) or not live_playerlist:
        return {'byChampionId': {}, 'byTeam': {}, 'orderTotal': 0, 'chaosTotal': 0}

    from game_states import _champion_key

    prices = item_prices if item_prices is not None else get_item_prices()
    by_champ: dict[int, int] = {}
    by_team_champ: dict[tuple[str, int], int] = {}
    team_totals = {'ORDER': 0, 'CHAOS': 0}

    for player in live_playerlist:
        if not isinstance(player, dict):
            continue
        gold = compute_player_item_gold(player.get('items'), prices)
        team = str(player.get('team') or '').upper()
        if team in team_totals:
            team_totals[team] += gold
        cid = _positive_int(player.get('championId')) or _champion_key(player)[2]
        if cid:
            by_champ[cid] = gold
            if team in team_totals:
                by_team_champ[(team, cid)] = gold

    return {
        'byChampionId': by_champ,
        'byTeamChampion': by_team_champ,
        'byTeam': team_totals,
        'orderTotal': team_totals['ORDER'],
        'chaosTotal': team_totals['CHAOS'],
    }
