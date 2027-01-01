"""Offline dual-source ranked insights: lane solo-kill rates, playtime winrate curves,
champion comp tags, static item prices, BP comp health analysis, and 1v1 matchup builder.

Strictly 100% pure local read-only data processing. Zero network calls at runtime.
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


_STATS_BLOCK_RE = re.compile(r'<stats>(.*?)</stats>', re.IGNORECASE | re.DOTALL)
_ABILITY_HASTE_RE = re.compile(
    r'<attention>\s*(\d+(?:\.\d+)?)\s*</attention>\s*Ability\s+Haste\b',
    re.IGNORECASE,
)
_ULT_HASTE_RE = re.compile(
    r'(?:Gain\s+|grants?\s+)?(?:<[^>]+>\s*)*(\d+(?:\.\d+)?)\s*(?:</[^>]+>\s*)*Ultimate\s+(?:Ability\s+)?Haste\b',
    re.IGNORECASE,
)
_SUMM_HASTE_RE = re.compile(
    r'(?:Gain\s+|grants?\s+)?(?:<[^>]+>\s*)*(\d+(?:\.\d+)?)\s*(?:</[^>]+>\s*)*Summoner\s+Spell\s+Haste\b',
    re.IGNORECASE,
)


def extract_item_haste_tables(
    cdragon_items: Any,
) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    """Extract `(itemAbilityHaste, itemUltimateHaste, itemSummonerHaste)` from CommunityDragon `items.json`.

    - `itemAbilityHaste`: general Ability Haste from `<stats>` (excludes Basic-Ability-only passives like Shojin).
    - `itemUltimateHaste`: flat Ultimate (Ability) Haste from item passives (e.g. Malignance 3118 -> 20,
      Experimental Hexplate 3073 -> 30, Fiendhunter Bolts 2512 -> 30).
    - `itemSummonerHaste`: flat Summoner Spell Haste from item passives (e.g. Ionian Boots 3158 -> 10,
      Crimson Lucidity 3171 -> 20).
    """
    ability_haste: dict[str, int] = {}
    ultimate_haste: dict[str, int] = {}
    summoner_haste: dict[str, int] = {}
    if not isinstance(cdragon_items, list):
        return ability_haste, ultimate_haste, summoner_haste

    for item in cdragon_items:
        if not isinstance(item, dict):
            continue
        item_id = _positive_int(item.get('id'))
        if item_id is None:
            continue
        desc = item.get('description')
        if not isinstance(desc, str) or not desc:
            continue
        key = str(item_id)

        stats_match = _STATS_BLOCK_RE.search(desc)
        if stats_match:
            ah_vals = [int(round(float(m.group(1)))) for m in _ABILITY_HASTE_RE.finditer(stats_match.group(1))]
            ah = sum(v for v in ah_vals if v > 0)
            if ah > 0:
                ability_haste[key] = ah

        uh_vals = [int(round(float(m.group(1)))) for m in _ULT_HASTE_RE.finditer(desc)]
        uh = sum(v for v in uh_vals if v > 0)
        if uh > 0:
            ultimate_haste[key] = uh

        sh_vals = [int(round(float(m.group(1)))) for m in _SUMM_HASTE_RE.finditer(desc)]
        sh = sum(v for v in sh_vals if v > 0)
        if sh > 0:
            summoner_haste[key] = sh

    return (
        dict(sorted(ability_haste.items(), key=lambda kv: int(kv[0]))),
        dict(sorted(ultimate_haste.items(), key=lambda kv: int(kv[0]))),
        dict(sorted(summoner_haste.items(), key=lambda kv: int(kv[0]))),
    )


def _compact_cd_num(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    if not math.isfinite(f) or f < 0.0:
        return None
    rounded = round(f, 2)
    return int(round(rounded)) if abs(rounded - round(rounded)) < 1e-6 else rounded


# Explicit fallback base R cooldowns for champions where Riot DataDragon
# championFull.json reports [0, 0, 0] despite having a real long ultimate cooldown.
# (Excludes genuine fury/form-swap ults such as Shyvana 102.)
ULT_COOLDOWN_FALLBACKS: dict[int, tuple[int | float, ...]] = {
    223: (120, 100, 80),  # Tahm Kench (Devour R)
}


def apply_ult_cooldown_fallbacks(
    ult_cooldowns: dict[str, list[int | float]] | None,
) -> dict[str, list[int | float]]:
    """Patch known DDragon all-zero ultimate cooldown defects (e.g. Tahm Kench 223)."""
    out: dict[str, list[int | float]] = {}
    if isinstance(ult_cooldowns, dict):
        for k, vals in ult_cooldowns.items():
            cid = _positive_int(k)
            if cid is not None and isinstance(vals, list) and vals:
                out[str(cid)] = list(vals)
    for cid, fallback_cds in ULT_COOLDOWN_FALLBACKS.items():
        key = str(cid)
        cur = out.get(key)
        if not cur or all(
            (isinstance(v, (int, float)) and not isinstance(v, bool) and float(v) <= 0.0)
            for v in cur
        ):
            out[key] = list(fallback_cds)
    return dict(sorted(out.items(), key=lambda kv: int(kv[0])))


def extract_champion_ult_cooldowns(ddragon_champ_full: Any) -> dict[str, list[int | float]]:
    """Extract `{str(champId): [cd6, cd11, cd16]}` from DataDragon `championFull.json` (`spells[3].cooldown`)."""
    out: dict[str, list[int | float]] = {}
    if not isinstance(ddragon_champ_full, dict):
        return out
    data = ddragon_champ_full.get('data') if isinstance(ddragon_champ_full.get('data'), dict) else ddragon_champ_full
    if not isinstance(data, dict):
        return out
    for entry in data.values():
        if not isinstance(entry, dict):
            continue
        cid = _positive_int(entry.get('key') if 'key' in entry else entry.get('id'))
        if cid is None:
            continue
        spells = entry.get('spells')
        if not isinstance(spells, list) or len(spells) < 4 or not isinstance(spells[3], dict):
            continue
        raw_cds = spells[3].get('cooldown')
        if not isinstance(raw_cds, list) or not raw_cds:
            continue
        parsed = [v for v in (_compact_cd_num(x) for x in raw_cds[:3]) if v is not None]
        if not parsed:
            continue
        if len(parsed) == 1:
            out[str(cid)] = parsed
        else:
            while len(parsed) < 3:
                parsed.append(parsed[-1])
            out[str(cid)] = parsed[:3]
    if out:
        return apply_ult_cooldown_fallbacks(out)
    return {}


BOT_SYNERGY_MIN_GAMES = 30
ALLY_SYNERGY_MIN_GAMES = 30
SYNERGY_BAYESIAN_PRIOR_GAMES = 150.0
BOT_SYNERGY_POS_THRESHOLD = 0.020
BOT_SYNERGY_NEG_THRESHOLD = -0.020


def shrink_synergy_delta(
    raw_delta: float,
    games: int,
    *,
    prior_games: float = SYNERGY_BAYESIAN_PRIOR_GAMES,
) -> float:
    """Bayesian empirical-Bayes shrinkage toward 0 for small-sample synergy deltas."""
    g = max(0, int(games))
    if g <= 0:
        return 0.0
    p = max(0.0, float(prior_games))
    return round(float(raw_delta) * g / (g + p), 4)


def ally_synergy_key(
    champ_a: int | None,
    lane_a: str | None,
    champ_b: int | None,
    lane_b: str | None,
) -> str | None:
    """Return canonical symmetric key `'{cid1}:{lane1}|{cid2}:{lane2}'` for a cross-lane ally pair."""
    ca = _positive_int(champ_a)
    cb = _positive_int(champ_b)
    la = normalize_lane(lane_a)
    lb = normalize_lane(lane_b)
    if ca is None or cb is None or ca == cb:
        return None
    if la not in CANONICAL_LANES or lb not in CANONICAL_LANES or la == lb:
        return None
    ia = CANONICAL_LANES.index(la)
    ib = CANONICAL_LANES.index(lb)
    if (ia, ca) <= (ib, cb):
        return f'{ca}:{la}|{cb}:{lb}'
    return f'{cb}:{lb}|{ca}:{la}'


def parse_opgg_ally_synergies(
    champion_id: int,
    position: str,
    payload: dict[str, Any] | list[dict[str, Any]] | None,
    *,
    min_games: int = ALLY_SYNERGY_MIN_GAMES,
) -> list[dict[str, Any]]:
    """Parse OP.GG `/api/{region}/champions/ranked/{id}/{position}/synergies` across ALL 5 lanes.

    Ignores non-canonical/aggregate positions (e.g. `ALL`), same-lane rows, self pairs,
    and samples below `min_games`.
    """
    cid = _positive_int(champion_id)
    my_lane = normalize_lane(position)
    if cid is None or my_lane not in CANONICAL_LANES:
        return []

    rows: Any = payload
    if isinstance(payload, dict):
        data = payload.get('data')
        if isinstance(data, list):
            rows = data
        elif isinstance(data, dict) and isinstance(data.get('synergies'), list):
            rows = data['synergies']
        elif isinstance(payload.get('synergies'), list):
            rows = payload['synergies']
        else:
            rows = []
    if not isinstance(rows, list):
        return []

    floor = max(1, int(min_games))
    out: list[dict[str, Any]] = []
    my_idx = CANONICAL_LANES.index(my_lane)
    for row in rows:
        if not isinstance(row, dict):
            continue
        syn_lane = normalize_lane(row.get('synergy_position') or row.get('synergyPosition'))
        if syn_lane not in CANONICAL_LANES or syn_lane == my_lane:
            continue
        partner_id = _positive_int(
            row.get('synergy_champion_id') or row.get('synergyChampionId') or row.get('champion_id')
        )
        if partner_id is None or partner_id == cid:
            continue
        play = _nonneg_int(row.get('play') if 'play' in row else row.get('games'))
        if play < floor:
            continue
        win = _nonneg_int(row.get('win'))
        if 'win' in row and row.get('win') is not None and 0 <= win <= play:
            wr = win / play
        else:
            wr = normalize_rate(row.get('win_rate') if 'win_rate' in row else row.get('winRate'), scale_hint='auto')
            if wr is None:
                continue
        syn_idx = CANONICAL_LANES.index(syn_lane)
        if (my_idx, cid) <= (syn_idx, partner_id):
            ca, la, cb, lb = cid, my_lane, partner_id, syn_lane
        else:
            ca, la, cb, lb = partner_id, syn_lane, cid, my_lane
        out.append({
            'champA': ca,
            'laneA': la,
            'champB': cb,
            'laneB': lb,
            'winRate': round(float(wr), 4),
            'games': play,
        })
    return out


def merge_ally_synergies(
    rows: list[dict[str, Any]],
    lane_base_wrs: dict[tuple[int, str], float],
    *,
    champ_base_wrs: dict[int, float] | None = None,
    min_games: int = ALLY_SYNERGY_MIN_GAMES,
    prior_games: float = SYNERGY_BAYESIAN_PRIOR_GAMES,
) -> dict[str, dict[str, Any]]:
    """Deduplicate all 5-lane `(champA, laneA, champB, laneB)` synergy pairs symmetrically.

    For each unique unordered pair, keeps the observation with the largest sample size `games`
    and computes:
      - `expectedWr = clamp(W_a + W_b - 0.50, 0.05, 0.95)`
      - `rawDelta = winRate - expectedWr`
      - `shrunkDelta = rawDelta * games / (games + 150.0)`
    """
    best: dict[tuple[int, str, int, str], dict[str, Any]] = {}
    floor = max(1, int(min_games))
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        ca = _positive_int(row.get('champA'))
        cb = _positive_int(row.get('champB'))
        la = normalize_lane(row.get('laneA'))
        lb = normalize_lane(row.get('laneB'))
        if ca is None or cb is None or ca == cb:
            continue
        if la not in CANONICAL_LANES or lb not in CANONICAL_LANES or la == lb:
            continue
        games = _nonneg_int(row.get('games'))
        if games < floor:
            continue
        wr = normalize_rate(row.get('winRate'), scale_hint='auto')
        if wr is None:
            continue
        if (CANONICAL_LANES.index(la), ca) > (CANONICAL_LANES.index(lb), cb):
            ca, la, cb, lb = cb, lb, ca, la
        key = (ca, la, cb, lb)
        prev = best.get(key)
        if prev is None or games > prev['games']:
            best[key] = {'champA': ca, 'laneA': la, 'champB': cb, 'laneB': lb, 'winRate': float(wr), 'games': games}

    fb_map = champ_base_wrs or {}
    merged: dict[str, dict[str, Any]] = {}
    sorted_keys = sorted(
        best,
        key=lambda k: (CANONICAL_LANES.index(k[1]), k[0], CANONICAL_LANES.index(k[3]), k[2]),
    )
    for key in sorted_keys:
        ca, la, cb, lb = key
        item = best[key]
        raw_wa = lane_base_wrs.get((ca, la))
        if not isinstance(raw_wa, (int, float)) or not (0.0 < float(raw_wa) < 1.0):
            raw_wa = fb_map.get(ca)
        raw_wb = lane_base_wrs.get((cb, lb))
        if not isinstance(raw_wb, (int, float)) or not (0.0 < float(raw_wb) < 1.0):
            raw_wb = fb_map.get(cb)
        w_a = float(raw_wa) if isinstance(raw_wa, (int, float)) and 0.0 < float(raw_wa) < 1.0 else 0.5
        w_b = float(raw_wb) if isinstance(raw_wb, (int, float)) and 0.0 < float(raw_wb) < 1.0 else 0.5
        expected_wr = max(0.05, min(0.95, w_a + w_b - 0.5))
        raw_delta = item['winRate'] - expected_wr
        shrunk_delta = shrink_synergy_delta(raw_delta, item['games'], prior_games=prior_games)
        merged[f'{ca}:{la}|{cb}:{lb}'] = {
            'winRate': round(item['winRate'], 4),
            'rawDelta': round(raw_delta, 4),
            'shrunkDelta': shrunk_delta,
            'games': item['games'],
        }
    return merged


def parse_opgg_bot_synergies(
    champion_id: int,
    position: str,
    payload: dict[str, Any] | list[dict[str, Any]] | None,
    *,
    min_games: int = BOT_SYNERGY_MIN_GAMES,
) -> list[dict[str, Any]]:
    """Parse OP.GG `/api/{region}/champions/ranked/{id}/{adc|support}/synergies`.

    Keeps ONLY complementary bot-lane pairs:
      - `position == 'bottom'` (`adc`) -> `synergy_position == 'utility'` (`SUPPORT`)
      - `position == 'utility'` (`support`) -> `synergy_position == 'bottom'` (`ADC`)
    """
    cid = _positive_int(champion_id)
    my_lane = normalize_lane(position)
    if cid is None or my_lane not in ('bottom', 'utility'):
        return []
    want_partner_lane = 'utility' if my_lane == 'bottom' else 'bottom'

    rows: Any = payload
    if isinstance(payload, dict):
        data = payload.get('data')
        if isinstance(data, list):
            rows = data
        elif isinstance(data, dict) and isinstance(data.get('synergies'), list):
            rows = data['synergies']
        elif isinstance(payload.get('synergies'), list):
            rows = payload['synergies']
        else:
            rows = []
    if not isinstance(rows, list):
        return []

    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        syn_lane = normalize_lane(row.get('synergy_position') or row.get('synergyPosition'))
        if syn_lane != want_partner_lane:
            continue
        partner_id = _positive_int(
            row.get('synergy_champion_id') or row.get('synergyChampionId') or row.get('champion_id')
        )
        if partner_id is None or partner_id == cid:
            continue
        play = _nonneg_int(row.get('play') if 'play' in row else row.get('games'))
        if play < max(1, int(min_games)):
            continue
        win = _nonneg_int(row.get('win'))
        if 'win' in row and row.get('win') is not None and 0 <= win <= play:
            wr = win / play
        else:
            wr = normalize_rate(row.get('win_rate') if 'win_rate' in row else row.get('winRate'), scale_hint='auto')
            if wr is None:
                continue
        adc_id, sup_id = (cid, partner_id) if my_lane == 'bottom' else (partner_id, cid)
        out.append({
            'adcId': adc_id,
            'supportId': sup_id,
            'winRate': round(float(wr), 4),
            'games': play,
        })
    return out


def merge_bot_synergies(
    rows: list[dict[str, Any]],
    adc_base_wrs: dict[int, float],
    sup_base_wrs: dict[int, float],
    *,
    min_games: int = BOT_SYNERGY_MIN_GAMES,
    source: str = 'opgg',
) -> dict[str, dict[str, Any]]:
    """Deduplicate `(adcId, supportId)` pairs (keeping largest sample size) and compute net synergy delta.

    Expected duo winrate from single-champion base winrates in the same cohort:
        expectedWr   = clamp(W_adc + W_sup - 0.50, 0.05, 0.95)
        synergyDelta = winRate - expectedWr
    """
    best: dict[tuple[int, int], dict[str, Any]] = {}
    floor = max(1, int(min_games))
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        adc_id = _positive_int(row.get('adcId'))
        sup_id = _positive_int(row.get('supportId'))
        if adc_id is None or sup_id is None or adc_id == sup_id:
            continue
        games = _nonneg_int(row.get('games'))
        if games < floor:
            continue
        wr = normalize_rate(row.get('winRate'), scale_hint='auto')
        if wr is None:
            continue
        key = (adc_id, sup_id)
        prev = best.get(key)
        if prev is None or games > prev['games']:
            best[key] = {'adcId': adc_id, 'supportId': sup_id, 'winRate': float(wr), 'games': games}

    merged: dict[str, dict[str, Any]] = {}
    for adc_id, sup_id in sorted(best):
        item = best[(adc_id, sup_id)]
        adc_wr = adc_base_wrs.get(adc_id)
        sup_wr = sup_base_wrs.get(sup_id)
        w_a = float(adc_wr) if isinstance(adc_wr, (int, float)) and 0.0 < float(adc_wr) < 1.0 else 0.5
        w_s = float(sup_wr) if isinstance(sup_wr, (int, float)) and 0.0 < float(sup_wr) < 1.0 else 0.5
        expected_wr = max(0.05, min(0.95, w_a + w_s - 0.5))
        delta = item['winRate'] - expected_wr
        shrunk_delta = shrink_synergy_delta(delta, item['games'])
        merged[f'{adc_id}:{sup_id}'] = {
            'adcId': adc_id,
            'supportId': sup_id,
            'winRate': round(item['winRate'], 4),
            'adcBaseWr': round(w_a, 4),
            'supBaseWr': round(w_s, 4),
            'expectedWr': round(expected_wr, 4),
            'synergyDelta': round(delta, 4),
            'shrunkDelta': shrunk_delta,
            'games': item['games'],
            'source': source,
        }
    return merged


def build_insights_snapshot(
    champions: dict[int, dict[str, Any]],
    *,
    item_prices: dict[str, int] | None = None,
    bot_synergies: dict[str, dict[str, Any]] | None = None,
    ally_synergies: dict[str, dict[str, Any]] | None = None,
    ult_cooldowns: dict[str, list[int | float]] | None = None,
    item_ability_haste: dict[str, int] | None = None,
    item_ultimate_haste: dict[str, int] | None = None,
    item_summoner_haste: dict[str, int] | None = None,
    champion_names: dict[str, dict[str, Any]] | None = None,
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

    synergies_out: dict[str, dict[str, Any]] = {}
    if isinstance(bot_synergies, dict):
        def _syn_sort_key(kv: tuple[str, Any]) -> tuple[int, int]:
            parts = str(kv[0]).split(':')
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                return (int(parts[0]), int(parts[1]))
            return (0, 0)
        synergies_out = dict(sorted(bot_synergies.items(), key=_syn_sort_key))

    ally_syn_out: dict[str, dict[str, Any]] = {}
    if isinstance(ally_synergies, dict):
        ally_syn_out = dict(sorted(ally_synergies.items(), key=lambda kv: str(kv[0])))

    out: dict[str, Any] = {
        'schemaVersion': SCHEMA_VERSION,
        'source': 'dual',
        'patch': patch,
        'generatedAt': generated_at or datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
        'itemPrices': dict(sorted((item_prices or {}).items(), key=lambda kv: int(kv[0]))),
        'champions': champs_out,
    }
    if synergies_out or bot_synergies is not None:
        out['botSynergies'] = synergies_out
    if ally_syn_out or ally_synergies is not None:
        out['allySynergies'] = ally_syn_out
    if ult_cooldowns is not None:
        out['ultCooldowns'] = apply_ult_cooldown_fallbacks(ult_cooldowns) if ult_cooldowns else {}
    if item_ability_haste is not None:
        out['itemAbilityHaste'] = dict(sorted(item_ability_haste.items(), key=lambda kv: int(kv[0])))
    if item_ultimate_haste is not None:
        out['itemUltimateHaste'] = dict(sorted(item_ultimate_haste.items(), key=lambda kv: int(kv[0])))
    if item_summoner_haste is not None:
        out['itemSummonerHaste'] = dict(sorted(item_summoner_haste.items(), key=lambda kv: int(kv[0])))
    if champion_names:
        cleaned_names: dict[str, dict[str, str]] = {}
        for k, meta in champion_names.items():
            cid = _positive_int(k)
            if cid is None or not isinstance(meta, dict):
                continue
            entry: dict[str, str] = {}
            alias = str(meta.get('alias') or '').strip()
            zh = str(meta.get('zh') or '').strip()
            if alias:
                entry['alias'] = alias
            if zh:
                entry['zh'] = zh
            if entry:
                cleaned_names[str(cid)] = entry
        if cleaned_names:
            out['championNames'] = dict(sorted(cleaned_names.items(), key=lambda kv: int(kv[0])))
    return out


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


_INITIAL_PROBE = PROBE


def _active_probe_dir() -> Path:
    if PROBE != _INITIAL_PROBE:
        return PROBE
    env_probe = os.environ.get('LOL_PROBE')
    return Path(env_probe) if env_probe else PROBE


def _manifest_sig(directory: Path) -> tuple[int, int, int]:
    try:
        st = (directory / 'manifest.json').stat()
        return (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        return (0, 0, 0)


def insights_snapshot_search_paths() -> list[Path]:
    paths: list[Path] = []
    override = os.environ.get('LOL_RANKED_INSIGHTS')
    if override:
        paths.append(Path(override))
    probe = _active_probe_dir()
    dirs: list[Path] = []
    try:
        from ranked_counter_data import active_ranked_data_dir
        active_ver_dir = active_ranked_data_dir(probe)
        if active_ver_dir is not None:
            dirs.append(active_ver_dir)
    except Exception:
        pass
    dirs.extend([
        probe / 'ranked-data',
        probe / 'ranked-insights',
        HERE.parent / 'data',
        HERE.parent / 'mvp-src' / 'data',
        ROOT / 'mvp' / 'data',
        ROOT / 'mvp-src' / 'data',
        ROOT / 'data',
    ])
    seen: set[Path] = set()
    for directory in dirs:
        if directory in seen:
            continue
        seen.add(directory)
        paths.append(directory / 'ranked-insights-dual.json')
        paths.append(directory / 'ranked-insights.json')
    return paths


@lru_cache(maxsize=4)
def _load_insights_file(
    path_str: str,
    mtime_ns: int,
    size: int,
    ino: int = 0,
    manifest_sig: tuple[int, int, int] = (0, 0, 0),
) -> dict[str, Any]:
    doc = json.loads(Path(path_str).read_text(encoding='utf-8'))
    return validate_insights_snapshot(doc)


def clear_insights_snapshot_cache() -> None:
    _load_insights_file.cache_clear()


def load_insights_snapshot(path: str | Path | None = None) -> dict[str, Any]:
    candidates = [Path(path)] if path is not None else insights_snapshot_search_paths()
    for candidate in candidates:
        try:
            stat = candidate.stat()
        except OSError:
            continue
        try:
            return _load_insights_file(
                str(candidate),
                stat.st_mtime_ns,
                stat.st_size,
                stat.st_ino,
                _manifest_sig(candidate.parent),
            )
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


def _get_int_map(field: str, snapshot: dict[str, Any] | None = None) -> dict[int, int]:
    snap = snapshot if snapshot is not None else load_insights_snapshot()
    raw = (snap or {}).get(field) or {}
    out: dict[int, int] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            iid = _positive_int(k)
            val = _nonneg_int(v)
            if iid is not None and val > 0:
                out[iid] = val
    return out


def get_item_ability_haste(snapshot: dict[str, Any] | None = None) -> dict[int, int]:
    return _get_int_map('itemAbilityHaste', snapshot=snapshot)


def get_item_ultimate_haste(snapshot: dict[str, Any] | None = None) -> dict[int, int]:
    return _get_int_map('itemUltimateHaste', snapshot=snapshot)


def get_item_summoner_haste(snapshot: dict[str, Any] | None = None) -> dict[int, int]:
    return _get_int_map('itemSummonerHaste', snapshot=snapshot)


def get_ult_cooldowns(snapshot: dict[str, Any] | None = None) -> dict[int, tuple[float, ...]]:
    """Return O(1) int-keyed `{champId: (cd6, cd11, cd16)}` tuple dictionary."""
    snap = snapshot if snapshot is not None else load_insights_snapshot()
    raw = (snap or {}).get('ultCooldowns') or {}
    out: dict[int, tuple[float, ...]] = {}
    if isinstance(raw, dict):
        for k, vals in raw.items():
            cid = _positive_int(k)
            if cid is None or not isinstance(vals, list) or not vals:
                continue
            cleaned = tuple(float(v) for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0)
            if cleaned:
                out[cid] = cleaned
    for cid, fallback_cds in ULT_COOLDOWN_FALLBACKS.items():
        cur = out.get(cid)
        if cur is None or all(v <= 0.0 for v in cur):
            out[cid] = tuple(float(v) for v in fallback_cds)
    return out


def get_champion_name_table(snapshot: dict[str, Any] | None = None) -> dict[int, dict[str, str]]:
    """Return `{champId: {'alias': ..., 'zh': ...}}` from ranked-insights snapshot metadata."""
    snap = snapshot if snapshot is not None else load_insights_snapshot()
    if not isinstance(snap, dict):
        return {}
    out: dict[int, dict[str, str]] = {}
    raw_names = snap.get('championNames')
    if isinstance(raw_names, dict):
        for k, meta in raw_names.items():
            cid = _positive_int(k)
            if cid is None or not isinstance(meta, dict):
                continue
            alias = str(meta.get('alias') or meta.get('en') or '').strip()
            zh = str(meta.get('zh') or meta.get('name') or '').strip()
            if alias or zh:
                out[cid] = {'alias': alias, 'zh': zh}
    champs = snap.get('champions')
    if isinstance(champs, dict):
        for k, meta in champs.items():
            cid = _positive_int(k)
            if cid is None or not isinstance(meta, dict):
                continue
            alias = str(meta.get('alias') or meta.get('en') or '').strip()
            zh = str(meta.get('zh') or meta.get('name') or '').strip()
            if alias or zh:
                cur = out.setdefault(cid, {'alias': '', 'zh': ''})
                if alias and not cur['alias']:
                    cur['alias'] = alias
                if zh and not cur['zh']:
                    cur['zh'] = zh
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


def lookup_matchup_winrate(
    my_champion_id: int,
    enemy_champion_id: int,
    lane: str | None = None,
    *,
    counter_snapshot: dict[str, Any] | None = None,
) -> float | None:
    """Return dual-source matchup winrate from MY perspective in (0, 1), or None if absent."""
    snap = counter_snapshot if counter_snapshot is not None else load_counter_snapshot('dual')
    champs = (snap or {}).get('champions') or {}
    norm_lane = normalize_lane(lane) if lane else None

    def _find_wr(target_id: int, cand_id: int) -> float | None:
        entry = champs.get(str(target_id))
        if not isinstance(entry, dict):
            return None
        lanes = entry.get('lanes') or {}
        order = [norm_lane] if (norm_lane and norm_lane in lanes) else []
        order.extend(ln for ln in lanes if ln not in order)
        for ln in order:
            for row in (lanes.get(ln) or {}).get('counters') or ():
                if isinstance(row, dict) and _positive_int(row.get('championId')) == cand_id:
                    wr = normalize_rate(row.get('counterWinRate'), scale_hint='auto')
                    if wr is not None and 0.0 < wr < 1.0:
                        return round(float(wr), 4)
        return None

    # If I appear in enemy's counter list, counterWinRate is MY winrate vs enemy.
    my_wr = _find_wr(enemy_champion_id, my_champion_id)
    if my_wr is not None:
        return my_wr
    # If enemy appears in my counter list, counterWinRate is ENEMY's winrate vs me -> complement.
    enemy_wr = _find_wr(my_champion_id, enemy_champion_id)
    if enemy_wr is not None:
        return round(1.0 - enemy_wr, 4)
    return None


BOT_2V2_POS_THRESHOLD = 0.525
BOT_2V2_NEG_THRESHOLD = 0.475


def _extract_lane_matchup_wr(matchup: dict[str, Any] | None) -> float | None:
    """Extract lane matchup winrate W in (0, 1): prefer accurate matchupWinRate, fallback 0.5 + delta."""
    if not isinstance(matchup, dict):
        return None
    for key in ('matchupWinRate', 'winRate'):
        raw = matchup.get(key)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool) and math.isfinite(float(raw)):
            v = float(raw)
            if 0.0 < v < 1.0:
                return v
    raw_delta = matchup.get('matchupDelta')
    if isinstance(raw_delta, (int, float)) and not isinstance(raw_delta, bool) and math.isfinite(float(raw_delta)):
        return max(0.05, min(0.95, 0.5 + float(raw_delta)))
    return None


def _effective_synergy_delta(syn: dict[str, Any] | None) -> tuple[float, bool]:
    """Extract Bayesian-smoothed synergy delta (`shrunkDelta`) for 2v2 estimation."""
    if not isinstance(syn, dict):
        return 0.0, False
    raw_shrunk = syn.get('shrunkDelta')
    if isinstance(raw_shrunk, (int, float)) and not isinstance(raw_shrunk, bool) and math.isfinite(float(raw_shrunk)):
        return float(raw_shrunk), True
    raw_delta = syn.get('synergyDelta') if 'synergyDelta' in syn else syn.get('rawDelta')
    if isinstance(raw_delta, (int, float)) and not isinstance(raw_delta, bool) and math.isfinite(float(raw_delta)):
        games = _nonneg_int(syn.get('games'))
        if games > 0:
            return shrink_synergy_delta(float(raw_delta), games), True
        return float(raw_delta), True
    return 0.0, False


def estimate_bot_2v2_outlook(
    adc_matchup: dict[str, Any] | None,
    sup_matchup: dict[str, Any] | None,
    ally_syn: dict[str, Any] | None,
    enemy_syn: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Estimate bot-lane 2v2 comprehensive outlook via consistent additive fusion.

    Formula (using Bayesian-smoothed `shrunkDelta` to prevent small-sample inflation):
      - W_1 = ADC lane matchup winrate (preferring accurate matchupWinRate, fallback 0.5 + delta_adc)
      - W_2 = Support lane matchup winrate (preferring accurate matchupWinRate, fallback 0.5 + delta_sup)
      - lane_avg = (W_1 + W_2) / 2 when both present, else whichever lane is available
      - syn_shift = (ally_syn['shrunkDelta'] if present else 0.0)
                    - (enemy_syn['shrunkDelta'] if present else 0.0)
      - est_wr = clamp(lane_avg + syn_shift, 0.25, 0.75)

    Strictly an additive heuristic estimate (clearly marked `estimated=True` and `note='不含跨位克制'`);
    never subtracts global duo winrates against local lane matchups.
    """
    w1 = _extract_lane_matchup_wr(adc_matchup)
    w2 = _extract_lane_matchup_wr(sup_matchup)
    if w1 is None and w2 is None:
        return None
    if w1 is not None and w2 is not None:
        lane_avg = (w1 + w2) / 2.0
    else:
        lane_avg = w1 if w1 is not None else w2
    assert lane_avg is not None

    ally_delta, has_ally_syn = _effective_synergy_delta(ally_syn)
    enemy_delta, has_enemy_syn = _effective_synergy_delta(enemy_syn)

    syn_shift = ally_delta - enemy_delta
    est_wr = max(0.25, min(0.75, lane_avg + syn_shift))

    if est_wr >= BOT_2V2_POS_THRESHOLD:
        label, tone = '偏优', 'pos'
    elif est_wr <= BOT_2V2_NEG_THRESHOLD:
        label, tone = '偏劣', 'neg'
    else:
        label, tone = '均势', 'neutral'

    return {
        'winRate': round(est_wr, 4),
        'laneAvg': round(lane_avg, 4),
        'adcWinRate': round(w1, 4) if w1 is not None else None,
        'supportWinRate': round(w2, 4) if w2 is not None else None,
        'synergyShift': round(syn_shift, 4),
        'label': label,
        'tone': tone,
        'hasFullSynergy': has_ally_syn and has_enemy_syn,
        'estimated': True,
        'note': '不含跨位克制',
    }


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


def lookup_ally_synergy(
    insights: dict[str, Any] | None,
    champ_a: int | None,
    lane_a: str | None,
    champ_b: int | None,
    lane_b: str | None,
) -> dict[str, Any] | None:
    """Lookup cross-lane teammate synergy across all 5 lanes with Bayesian-smoothed `shrunkDelta`.

    Falls back to `botSynergies` when looking up a `(bottom, utility)` pair in legacy snapshots.
    """
    key = ally_synergy_key(champ_a, lane_a, champ_b, lane_b)
    if key is None:
        return None
    snap = insights if insights is not None else load_insights_snapshot()
    raw = ((snap or {}).get('allySynergies') or {}).get(key)
    if isinstance(raw, dict):
        wr = normalize_rate(raw.get('winRate'), scale_hint='auto')
        if wr is None:
            return None
        games = _nonneg_int(raw.get('games'))
        raw_d = raw.get('rawDelta') if 'rawDelta' in raw else raw.get('synergyDelta')
        raw_delta = (
            round(float(raw_d), 4)
            if isinstance(raw_d, (int, float)) and not isinstance(raw_d, bool) and math.isfinite(float(raw_d))
            else round(wr - 0.5, 4)
        )
        shrunk_raw = raw.get('shrunkDelta')
        if isinstance(shrunk_raw, (int, float)) and not isinstance(shrunk_raw, bool) and math.isfinite(float(shrunk_raw)):
            shrunk_delta = round(float(shrunk_raw), 4)
        elif games > 0:
            shrunk_delta = shrink_synergy_delta(raw_delta, games)
        else:
            shrunk_delta = raw_delta
        return {
            'winRate': round(wr, 4),
            'rawDelta': raw_delta,
            'shrunkDelta': shrunk_delta,
            'games': games,
        }

    # Graceful fallback to botSynergies when allySynergies is absent for bottom+utility
    la = normalize_lane(lane_a)
    lb = normalize_lane(lane_b)
    if {la, lb} == {'bottom', 'utility'}:
        adc_id = champ_a if la == 'bottom' else champ_b
        sup_id = champ_b if la == 'bottom' else champ_a
        bot = lookup_bot_synergy(snap, adc_id, sup_id)
        if bot is not None:
            return {
                'winRate': bot['winRate'],
                'rawDelta': bot['rawDelta'],
                'shrunkDelta': bot['shrunkDelta'],
                'games': bot['games'],
            }
    return None


def lookup_bot_synergy(
    insights: dict[str, Any] | None,
    adc_id: int | None,
    sup_id: int | None,
) -> dict[str, Any] | None:
    """Lookup bot-lane ADC + Support duo winrate vs single-champion baseline & Bayesian-smoothed synergy.

    Bayesian smoothing prevents small samples from overpowering large samples:
        shrunkDelta = rawDelta * games / (games + 150.0)

    Plain-language assessment (strictly based on `shrunkDelta`):
      - `shrunkDelta >= +0.020` (+2.0pt): `强搭档` (`tone='pos'`)
      - `shrunkDelta <= -0.020` (-2.0pt): `胜率偏低` (`tone='neg'`)
      - otherwise:                        `常规`   (`tone='neutral'`)
    """
    a_id = _positive_int(adc_id)
    s_id = _positive_int(sup_id)
    if a_id is None or s_id is None or a_id == s_id:
        return None
    snap = insights if insights is not None else load_insights_snapshot()
    raw = ((snap or {}).get('botSynergies') or {}).get(f'{a_id}:{s_id}')
    if not isinstance(raw, dict):
        return None
    win_rate = normalize_rate(raw.get('winRate'), scale_hint='auto')
    if win_rate is None:
        return None
    adc_wr = normalize_rate(raw.get('adcBaseWr'), scale_hint='auto')
    sup_wr = normalize_rate(raw.get('supBaseWr'), scale_hint='auto')
    exp_wr = normalize_rate(raw.get('expectedWr'), scale_hint='auto')
    if exp_wr is None and adc_wr is not None and sup_wr is not None:
        exp_wr = max(0.05, min(0.95, adc_wr + sup_wr - 0.5))
    delta_raw = raw.get('synergyDelta')
    if isinstance(delta_raw, (int, float)) and not isinstance(delta_raw, bool) and math.isfinite(float(delta_raw)):
        raw_delta = round(float(delta_raw), 4)
    elif exp_wr is not None:
        raw_delta = round(win_rate - exp_wr, 4)
    else:
        raw_delta = 0.0

    games = _nonneg_int(raw.get('games'))
    shrunk_raw = raw.get('shrunkDelta')
    if isinstance(shrunk_raw, (int, float)) and not isinstance(shrunk_raw, bool) and math.isfinite(float(shrunk_raw)):
        shrunk_delta = round(float(shrunk_raw), 4)
    elif games > 0:
        shrunk_delta = shrink_synergy_delta(raw_delta, games)
    else:
        shrunk_delta = raw_delta

    if shrunk_delta >= BOT_SYNERGY_POS_THRESHOLD:
        label, tone = '强搭档', 'pos'
    elif shrunk_delta <= BOT_SYNERGY_NEG_THRESHOLD:
        label, tone = '胜率偏低', 'neg'
    else:
        label, tone = '常规', 'neutral'

    return {
        'adcId': a_id,
        'supportId': s_id,
        'winRate': round(win_rate, 4),
        'adcBaseWr': round(adc_wr, 4) if adc_wr is not None else None,
        'supBaseWr': round(sup_wr, 4) if sup_wr is not None else None,
        'expectedWr': round(exp_wr, 4) if exp_wr is not None else None,
        'synergyDelta': raw_delta,
        'rawDelta': raw_delta,
        'shrunkDelta': shrunk_delta,
        'games': games,
        'source': str(raw.get('source') or 'opgg'),
        'label': label,
        'tone': tone,
    }


def _row_identities(row: dict[str, Any]) -> set[str]:
    ids: set[str] = set()
    for key in ('puuid', 'riotId', 'summonerName'):
        val = row.get(key)
        if isinstance(val, str) and val.strip():
            ids.add(val.strip().casefold())
    gn, tl = row.get('riotIdGameName'), row.get('riotIdTagLine')
    if isinstance(gn, str) and isinstance(tl, str) and gn.strip() and tl.strip():
        ids.add(f'{gn.strip()}#{tl.strip()}'.casefold())
    return ids


def resolve_authoritative_match_lanes(
    my_champion_id: int | None,
    *,
    live_playerlist: list[dict[str, Any]] | None = None,
    gameflow_session: dict[str, Any] | None = None,
    match_snapshot: dict[str, Any] | None = None,
    loading_roster: dict[str, Any] | None = None,
    bp_lanes: dict[str, Any] | None = None,
    self_puuid: str | None = None,
    my_team: str | None = None,
    insights: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Re-confirm all 10 players' canonical lanes from official Loading/In-Game sources.

    Strict authority hierarchy (official loading/in-game positions ALWAYS override BP guesses):
      1. Live Client 2999 `playerlist[].position` (`TOP`/`JUNGLE`/`MIDDLE`/`BOTTOM`/`UTILITY`)
      2. Official Gameflow `/lol-gameflow/v1/session` `selectedPosition`/`assignedPosition`,
         `match_snapshot` official `position`, and `loading_roster` official `allyLanes`/`enemyLanes`
      3. BP lane cache (`bp_lanes`) ONLY for players/lanes missing from official sources
      4. `loading_roster['cardRows']` 5-column fallback when still unresolved
    """
    my_id = _positive_int(my_champion_id)
    snap = insights if insights is not None else load_insights_snapshot()
    norm_self_puuid = self_puuid.strip().casefold() if isinstance(self_puuid, str) and self_puuid.strip() else None
    raw_mt = str(my_team or '').strip().upper()
    explicit_live_team: str | None = (
        'ORDER' if raw_mt in ('ORDER', 'TEAMONE', 'BLUE')
        else ('CHAOS' if raw_mt in ('CHAOS', 'TEAMTWO', 'RED') else None)
    )

    try:
        from game_states import _champion_key
    except Exception:
        _champion_key = None

    def _cid_of(row: dict[str, Any]) -> int | None:
        cid = _positive_int(row.get('championId'))
        if cid is not None:
            return cid
        if _champion_key is not None:
            return _positive_int(_champion_key(row)[2])
        return None

    # 1. Parse Live Client 2999 playerlist (highest authority).
    live_rows: list[dict[str, Any]] = []
    live_my_team: str | None = explicit_live_team
    live_cid_teams: dict[int, set[str]] = {}
    if isinstance(live_playerlist, list):
        for row in live_playerlist:
            if not isinstance(row, dict):
                continue
            cid = _cid_of(row)
            if cid is None:
                continue
            team = str(row.get('team') or '').upper()
            if team not in ('ORDER', 'CHAOS'):
                team = ''
            pos = normalize_lane(row.get('position'))
            idents = _row_identities(row)
            is_bot_row = row.get('isBot') is True
            live_rows.append({'cid': cid, 'team': team, 'pos': pos, 'idents': idents, 'isBot': is_bot_row})
            if team and not is_bot_row:
                live_cid_teams.setdefault(cid, set()).add(team)
            if live_my_team is None and team and not is_bot_row:
                if norm_self_puuid and norm_self_puuid in idents:
                    live_my_team = team
        # Only fall back to championId-based side detection when that champion is NOT mirrored across both teams.
        if live_my_team is None and my_id is not None:
            teams_for_my_id = live_cid_teams.get(my_id)
            if teams_for_my_id and len(teams_for_my_id) == 1:
                live_my_team = next(iter(teams_for_my_id))

    # 2. Parse Gameflow session teamOne/teamTwo (official loading/gameflow authority).
    gf_sides: dict[str, list[dict[str, Any]]] = {'teamOne': [], 'teamTwo': []}
    gf_ally_side: str | None = None
    if isinstance(gameflow_session, dict):
        gd = gameflow_session.get('gameData') if isinstance(gameflow_session.get('gameData'), dict) else {}
        for side_name in ('teamOne', 'teamTwo'):
            for row in (gd.get(side_name) or ())[:5]:
                if not isinstance(row, dict):
                    continue
                cid = _cid_of(row)
                if cid is None:
                    continue
                pos = normalize_lane(row.get('selectedPosition') or row.get('assignedPosition'))
                idents = _row_identities(row)
                is_self = bool(
                    (norm_self_puuid and norm_self_puuid in idents)
                    or (row.get('isSelf') is True)
                )
                gf_sides[side_name].append({'cid': cid, 'pos': pos, 'idents': idents, 'isSelf': is_self})
                if is_self:
                    gf_ally_side = side_name
        if gf_ally_side is None and my_id is not None:
            in_1 = any(r['cid'] == my_id for r in gf_sides['teamOne'])
            in_2 = any(r['cid'] == my_id for r in gf_sides['teamTwo'])
            if in_1 and not in_2:
                gf_ally_side = 'teamOne'
            elif in_2 and not in_1:
                gf_ally_side = 'teamTwo'

    # 3. Parse match_snapshot teamOne/teamTwo (populated by RankedStatsService from gameflow + 2999).
    snap_sides: dict[str, list[dict[str, Any]]] = {'teamOne': [], 'teamTwo': []}
    snap_ally_side: str | None = None
    if isinstance(match_snapshot, dict):
        for side_name in ('teamOne', 'teamTwo'):
            for row in (match_snapshot.get(side_name) or ())[:5]:
                if not isinstance(row, dict):
                    continue
                cid = _cid_of(row)
                if cid is None:
                    continue
                pos = normalize_lane(row.get('position'))
                idents = _row_identities(row)
                is_self = bool(
                    row.get('isSelf') is True
                    or (norm_self_puuid and norm_self_puuid in idents)
                )
                snap_sides[side_name].append({
                    'cid': cid,
                    'pos': pos,
                    'idents': idents,
                    'isSelf': is_self,
                    'positionSource': row.get('positionSource'),
                })
                if is_self:
                    snap_ally_side = side_name
        if snap_ally_side is None and my_id is not None:
            in_1 = any(r['cid'] == my_id for r in snap_sides['teamOne'])
            in_2 = any(r['cid'] == my_id for r in snap_sides['teamTwo'])
            if in_1 and not in_2:
                snap_ally_side = 'teamOne'
            elif in_2 and not in_1:
                snap_ally_side = 'teamTwo'

    # Map ORDER <-> teamOne, CHAOS <-> teamTwo consistently.
    ally_team_key: str | None = None
    if live_my_team == 'ORDER':
        ally_team_key = 'teamOne'
    elif live_my_team == 'CHAOS':
        ally_team_key = 'teamTwo'
    elif gf_ally_side in ('teamOne', 'teamTwo'):
        ally_team_key = gf_ally_side
    elif snap_ally_side in ('teamOne', 'teamTwo'):
        ally_team_key = snap_ally_side
    enemy_team_key = ('teamTwo' if ally_team_key == 'teamOne' else 'teamOne') if ally_team_key else None

    ally_champs: list[int] = []
    enemy_champs: list[int] = []

    def _add_unique(target: list[int], cid: int) -> None:
        if cid not in target:
            target.append(cid)

    # Collect authoritative lane assignments per side: cid -> lane
    official_ally: dict[int, str] = {}
    official_enemy: dict[int, str] = {}
    team_one_official: dict[int, str] = {}
    team_two_official: dict[int, str] = {}
    used_live = False
    used_gameflow = False

    # Priority 2a: Gameflow session positions
    for side_name, rows in gf_sides.items():
        side_map = team_one_official if side_name == 'teamOne' else team_two_official
        is_ally = (side_name == ally_team_key) if ally_team_key else None
        for r in rows:
            cid, pos = r['cid'], r['pos']
            if is_ally is True:
                _add_unique(ally_champs, cid)
            elif is_ally is False:
                _add_unique(enemy_champs, cid)
            if pos:
                side_map[cid] = pos
                used_gameflow = True
                if is_ally is True:
                    official_ally[cid] = pos
                elif is_ally is False:
                    official_enemy[cid] = pos

    # Priority 2b: match_snapshot positions (complements gameflow; respects live_2999 if present)
    for side_name, rows in snap_sides.items():
        side_map = team_one_official if side_name == 'teamOne' else team_two_official
        is_ally = (side_name == ally_team_key) if ally_team_key else None
        for r in rows:
            cid, pos = r['cid'], r['pos']
            if is_ally is True:
                _add_unique(ally_champs, cid)
            elif is_ally is False:
                _add_unique(enemy_champs, cid)
            if pos:
                if r.get('positionSource') == 'live_2999' or cid not in side_map:
                    side_map[cid] = pos
                    if r.get('positionSource') == 'live_2999':
                        used_live = True
                    else:
                        used_gameflow = True
                    if is_ally is True:
                        official_ally[cid] = pos
                    elif is_ally is False:
                        official_enemy[cid] = pos

    # Priority 2c: loading_roster explicit official allyLanes / enemyLanes
    if isinstance(loading_roster, dict):
        for raw_cid in loading_roster.get('allies') or ():
            cid = _positive_int(raw_cid)
            if cid:
                _add_unique(ally_champs, cid)
        for raw_cid in loading_roster.get('enemies') or ():
            cid = _positive_int(raw_cid)
            if cid:
                _add_unique(enemy_champs, cid)
        r_src = str(loading_roster.get('laneSource') or '')
        for raw_cid, raw_lane in (loading_roster.get('allyLanes') or {}).items():
            cid = _positive_int(raw_cid)
            lane = normalize_lane(raw_lane)
            if cid and lane:
                _add_unique(ally_champs, cid)
                if cid not in official_ally or r_src == 'live_2999':
                    official_ally[cid] = lane
                    if ally_team_key == 'teamOne':
                        team_one_official[cid] = lane
                    elif ally_team_key == 'teamTwo':
                        team_two_official[cid] = lane
                    if r_src == 'live_2999':
                        used_live = True
                    else:
                        used_gameflow = True
        for raw_cid, raw_lane in (loading_roster.get('enemyLanes') or {}).items():
            cid = _positive_int(raw_cid)
            lane = normalize_lane(raw_lane)
            if cid and lane:
                _add_unique(enemy_champs, cid)
                if cid not in official_enemy or r_src == 'live_2999':
                    official_enemy[cid] = lane
                    if enemy_team_key == 'teamOne':
                        team_one_official[cid] = lane
                    elif enemy_team_key == 'teamTwo':
                        team_two_official[cid] = lane
                    if r_src == 'live_2999':
                        used_live = True
                    else:
                        used_gameflow = True

    # Priority 1: Live Client 2999 playerlist `position` (AUTHORITATIVE OVERRIDE over gameflow/loading/BP).
    live_my_lane: str | None = None
    for r in live_rows:
        cid, team, pos = r['cid'], r['team'], r['pos']
        if team == 'ORDER' and pos:
            team_one_official[cid] = pos
            used_live = True
        elif team == 'CHAOS' and pos:
            team_two_official[cid] = pos
            used_live = True
        if live_my_team and team:
            if team == live_my_team:
                _add_unique(ally_champs, cid)
                if pos:
                    official_ally[cid] = pos
                    used_live = True
                if (norm_self_puuid and norm_self_puuid in r['idents']) or (my_id is not None and cid == my_id):
                    if pos:
                        live_my_lane = pos
            else:
                _add_unique(enemy_champs, cid)
                if pos:
                    official_enemy[cid] = pos
                    used_live = True

    # Ensure my_id is always tracked in ally_champs.
    if my_id is not None:
        _add_unique(ally_champs, my_id)

    # Start final maps from authoritative official lanes.
    ally_by_champ: dict[int, str] = dict(official_ally)
    enemy_by_champ: dict[int, str] = dict(official_enemy)
    team_one_by_champ: dict[int, str] = dict(team_one_official)
    team_two_by_champ: dict[int, str] = dict(team_two_official)

    def _claimed_lanes(mapping: dict[int, str]) -> set[str]:
        return set(mapping.values())

    used_bp = False

    # Priority 3: Graceful fallback to BP lanes ONLY when official lane is missing for a champion
    # AND that lane was not already claimed by another official player on the same team!
    if isinstance(bp_lanes, dict):
        bp_my_cid = _positive_int(bp_lanes.get('myChampionId'))
        bp_my_lane = normalize_lane(bp_lanes.get('myLane'))
        if my_id is not None and my_id not in ally_by_champ and bp_my_lane:
            if bp_my_cid in (None, my_id) and bp_my_lane not in _claimed_lanes(ally_by_champ):
                ally_by_champ[my_id] = bp_my_lane
                used_bp = True
        for raw_cid, raw_lane in (bp_lanes.get('allyLanes') or {}).items():
            cid = _positive_int(raw_cid)
            lane = normalize_lane(raw_lane)
            if cid and lane and cid not in ally_by_champ and lane not in _claimed_lanes(ally_by_champ):
                _add_unique(ally_champs, cid)
                ally_by_champ[cid] = lane
                used_bp = True
        for raw_cid, raw_lane in (bp_lanes.get('enemyLanes') or {}).items():
            cid = _positive_int(raw_cid)
            lane = normalize_lane(raw_lane)
            if cid and lane and cid not in enemy_by_champ and lane not in _claimed_lanes(enemy_by_champ):
                _add_unique(enemy_champs, cid)
                enemy_by_champ[cid] = lane
                used_bp = True

    # Priority 4: loading_roster['cardRows'] 5-column canonical order fallback (when official & BP lacked lanes).
    if isinstance(loading_roster, dict) and 'localCardRow' not in loading_roster:
        card_rows = loading_roster.get('cardRows')
        if isinstance(card_rows, list) and len(card_rows) == 2:
            parsed_rows = [
                [_positive_int(c) for c in row] if isinstance(row, list) and len(row) == 5 else []
                for row in card_rows
            ]
            if all(len(r) == 5 and all(c is not None for c in r) and len(set(r)) == 5 for r in parsed_rows):
                r0, r1 = parsed_rows[0], parsed_rows[1]
                # Determine which cardRow corresponds to allies vs enemies.
                ally_row_idx: int | None = None
                if ally_team_key == 'teamOne':
                    ally_row_idx = 0
                elif ally_team_key == 'teamTwo':
                    ally_row_idx = 1
                elif my_id is not None:
                    if my_id in r0 and my_id not in r1:
                        ally_row_idx = 0
                    elif my_id in r1 and my_id not in r0:
                        ally_row_idx = 1
                if ally_row_idx is not None:
                    a_row = parsed_rows[ally_row_idx]
                    e_row = parsed_rows[1 - ally_row_idx]
                    for idx, cid in enumerate(a_row):
                        lane = CANONICAL_LANES[idx]
                        _add_unique(ally_champs, cid)
                        if cid not in ally_by_champ and lane not in _claimed_lanes(ally_by_champ):
                            ally_by_champ[cid] = lane
                    for idx, cid in enumerate(e_row):
                        lane = CANONICAL_LANES[idx]
                        _add_unique(enemy_champs, cid)
                        if cid not in enemy_by_champ and lane not in _claimed_lanes(enemy_by_champ):
                            enemy_by_champ[cid] = lane

    # Sync teamOne/teamTwo maps with resolved ally/enemy maps so Tab panel gets complete lanes too.
    if ally_team_key == 'teamOne':
        for cid, ln in ally_by_champ.items():
            team_one_by_champ.setdefault(cid, ln)
        for cid, ln in enemy_by_champ.items():
            team_two_by_champ.setdefault(cid, ln)
    elif ally_team_key == 'teamTwo':
        for cid, ln in ally_by_champ.items():
            team_two_by_champ.setdefault(cid, ln)
        for cid, ln in enemy_by_champ.items():
            team_one_by_champ.setdefault(cid, ln)

    # Resolve local player's final lane.
    my_lane = live_my_lane or (ally_by_champ.get(my_id) if my_id is not None else None)
    if not my_lane and my_id is not None:
        entry = ((snap or {}).get('champions') or {}).get(str(my_id)) or {}
        my_lane = normalize_lane(entry.get('primaryLane'))
        if my_lane and my_id not in ally_by_champ and my_lane not in _claimed_lanes(ally_by_champ):
            ally_by_champ[my_id] = my_lane

    # Build lane -> championId maps (prioritizing official assignments on any duplicate lane).
    def _invert_by_lane(by_champ: dict[int, str], official: dict[int, str]) -> dict[str, int]:
        out_map: dict[str, int] = {}
        for cid, ln in official.items():
            if ln in CANONICAL_LANES and ln not in out_map:
                out_map[ln] = cid
        for cid, ln in by_champ.items():
            if ln in CANONICAL_LANES and ln not in out_map:
                out_map[ln] = cid
        return out_map

    allies_by_lane = _invert_by_lane(ally_by_champ, official_ally)
    enemies_by_lane = _invert_by_lane(enemy_by_champ, official_enemy)
    # Guarantee my_id sits in allies_by_lane[my_lane] when my_lane is known.
    if my_id is not None and my_lane in CANONICAL_LANES:
        allies_by_lane[my_lane] = my_id

    enemy_id = enemies_by_lane.get(my_lane) if my_lane else None

    # Practice Tool / 1v1 Custom fallback: when there is exactly 1 enemy without an official lane,
    # automatically pair that sole enemy as the local player's 1v1 lane opponent.
    if enemy_id is None and len(enemy_champs) == 1 and my_lane in CANONICAL_LANES:
        sole_enemy = enemy_champs[0]
        if sole_enemy not in official_enemy:
            enemy_id = sole_enemy
            enemies_by_lane[my_lane] = sole_enemy
            enemy_by_champ[sole_enemy] = my_lane
            if enemy_team_key == 'teamOne':
                team_one_by_champ.setdefault(sole_enemy, my_lane)
            elif enemy_team_key == 'teamTwo':
                team_two_by_champ.setdefault(sole_enemy, my_lane)

    if used_live:
        source = 'live_2999'
    elif used_gameflow:
        source = 'gameflow'
    elif used_bp:
        source = 'bp_fallback'
    else:
        source = 'none'

    return {
        'source': source,
        'authoritative': bool(used_live or used_gameflow),
        'myChampionId': my_id,
        'myLane': my_lane,
        'myTeam': ally_team_key,
        'alliesByLane': allies_by_lane,
        'enemiesByLane': enemies_by_lane,
        'allyLanesByChamp': ally_by_champ,
        'enemyLanesByChamp': enemy_by_champ,
        'teamOneLanesByChamp': team_one_by_champ,
        'teamTwoLanesByChamp': team_two_by_champ,
        'allyChampions': ally_champs,
        'enemyChampions': enemy_champs,
        'enemyChampionId': enemy_id,
        'matched': enemy_id is not None,
    }


def apply_authoritative_lanes_to_teams(
    team_one: list[dict[str, Any]],
    team_two: list[dict[str, Any]],
    resolved: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return shallow copies of teamOne/teamTwo with each player's `position` updated to authoritative lanes.

    When a player's lane changes and role-history metadata is present, recomputes `archetypeTag` (`补(X)` / `补位` / ...)
    and team-level role-calibrated `coreTag` (`核心`, max 2 per team) in memory so BP-guessed lanes never leave stale tags.
    """
    if not isinstance(resolved, dict):
        return list(team_one or ()), list(team_two or ())
    t1_map = resolved.get('teamOneLanesByChamp') or {}
    t2_map = resolved.get('teamTwoLanesByChamp') or {}
    from ranked_stats import assign_team_core_tags, classify_player_archetype

    def _patch(rows: list[dict[str, Any]], lmap: dict[int, str]) -> list[dict[str, Any]]:
        patched: list[dict[str, Any]] = []
        any_lane_changed = False
        for row in rows or ():
            if row is None:
                patched.append(None)
                continue
            if not isinstance(row, dict):
                continue
            cid = _positive_int(row.get('championId'))
            lane = lmap.get(cid) if cid is not None else None
            if lane and row.get('position') != lane:
                any_lane_changed = True
                updated = {**row, 'position': lane}
                if (
                    updated.get('status') == 'ok'
                    and ('recentRoleCounts' in updated or 'recent_role_counts' in updated or 'recentChampCounts' in updated)
                ):
                    updated['archetypeTag'] = classify_player_archetype(updated)
                patched.append(updated)
            else:
                patched.append(row)
        if any_lane_changed and any(
            isinstance(r, dict) and (r.get('teamShareGames') or 0) > 0
            for r in patched
        ):
            patched = assign_team_core_tags(patched)
        return patched

    return _patch(team_one, t1_map), _patch(team_two, t2_map)


def resolve_ingame_lane_opponent(
    my_champion_id: int | None,
    *,
    live_playerlist: list[dict[str, Any]] | None = None,
    gameflow_session: dict[str, Any] | None = None,
    bp_lanes: dict[str, Any] | None = None,
    match_snapshot: dict[str, Any] | None = None,
    loading_roster: dict[str, Any] | None = None,
    self_puuid: str | None = None,
    insights: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Identify local player's lane and opposing lane champion.

    Priority:
      1. Authoritative official lanes from 2999 `liveclientdata/playerlist` & gameflow `selectedPosition`
         (strictly overrides BP lane guesses!).
      2. BP lane cache (`bp_lanes`) ONLY when official lanes are missing.
      3. Graceful fallback: match enemy with strongest solo-kill sample or matching `primaryLane`.
    """
    my_id = _positive_int(my_champion_id)
    if my_id is None:
        return {'matched': False, 'myChampionId': None, 'enemyChampionId': None, 'lane': None}

    snap = insights if insights is not None else load_insights_snapshot()
    resolved = resolve_authoritative_match_lanes(
        my_id,
        live_playerlist=live_playerlist,
        gameflow_session=gameflow_session,
        match_snapshot=match_snapshot,
        loading_roster=loading_roster,
        bp_lanes=bp_lanes,
        self_puuid=self_puuid,
        insights=snap,
    )
    my_lane = resolved.get('myLane')
    enemy_id = resolved.get('enemyChampionId')
    if enemy_id is not None:
        return {
            'matched': True,
            'myChampionId': my_id,
            'enemyChampionId': enemy_id,
            'lane': my_lane,
            'source': resolved.get('source'),
            'authoritative': resolved.get('authoritative'),
            'alliesByLane': resolved.get('alliesByLane'),
            'enemiesByLane': resolved.get('enemiesByLane'),
        }

    enemies = list(resolved.get('enemyChampions') or ())

    # Fallback: pick enemy with strongest direct solo-kill matchup sample in my_lane.
    best_enemy: int | None = None
    best_score = -1
    for ecid in enemies:
        sk = get_solo_kill_insight(my_id, ecid, my_lane, snapshot=snap)
        if sk is not None:
            score = sk.get('games', 0) + (500 if sk.get('lane') == my_lane else 0)
            if score > best_score:
                best_score = score
                best_enemy = ecid
    if best_enemy is not None:
        return {
            'matched': True,
            'myChampionId': my_id,
            'enemyChampionId': best_enemy,
            'lane': my_lane,
            'source': resolved.get('source'),
            'authoritative': resolved.get('authoritative'),
            'alliesByLane': resolved.get('alliesByLane'),
            'enemiesByLane': resolved.get('enemiesByLane'),
        }

    # Final fallback: if enemies exist, pick enemy whose primaryLane matches my_lane.
    if my_lane:
        champs = (snap or {}).get('champions') or {}
        for ecid in enemies:
            if (champs.get(str(ecid)) or {}).get('primaryLane') == my_lane:
                return {
                    'matched': True,
                    'myChampionId': my_id,
                    'enemyChampionId': ecid,
                    'lane': my_lane,
                    'source': resolved.get('source'),
                    'authoritative': resolved.get('authoritative'),
                    'alliesByLane': resolved.get('alliesByLane'),
                    'enemiesByLane': resolved.get('enemiesByLane'),
                }

    return {
        'matched': False,
        'myChampionId': my_id,
        'enemyChampionId': None,
        'lane': my_lane,
        'source': resolved.get('source'),
        'authoritative': resolved.get('authoritative'),
        'alliesByLane': resolved.get('alliesByLane'),
        'enemiesByLane': resolved.get('enemiesByLane'),
    }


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
    matchup_wr = lookup_matchup_winrate(my_id, en_id, norm_lane, counter_snapshot=counter_snapshot) if en_id else None

    if delta is None and solo is not None and solo.get('winRate') is not None:
        # Smooth fallback to raw matchup WR centered at 50% when pair isn't in top-15 counter list.
        delta = round(float(solo['winRate']) - 0.5, 4)
    if matchup_wr is None:
        if solo is not None and solo.get('winRate') is not None:
            matchup_wr = round(float(solo['winRate']), 4)
        elif delta is not None:
            matchup_wr = round(max(0.05, min(0.95, 0.5 + float(delta))), 4)

    solo_rate = solo['rate'] if solo else None
    my_solo_rate = round(float(solo_rate), 4) if isinstance(solo_rate, (int, float)) else None
    enemy_solo_rate = round(1.0 - my_solo_rate, 4) if my_solo_rate is not None else None
    solo_games = solo['games'] if solo else 0
    conclusion, tone = _matchup_conclusion(solo_rate, delta, my_curve, enemy_curve)

    return {
        'kind': 'solo',
        'matched': en_id is not None,
        'myChampionId': my_id,
        'enemyChampionId': en_id,
        'lane': norm_lane,
        'laneLabel': LANE_FULL_LABELS_ZH.get(norm_lane or '', '') or LANE_LABELS_ZH.get(norm_lane or '', ''),
        'soloKillRate': solo_rate,
        'mySoloKillRate': my_solo_rate,
        'enemySoloKillRate': enemy_solo_rate,
        'soloKillGames': solo_games,
        'matchupDelta': delta,
        'matchupWinRate': matchup_wr,
        'myCurve': my_curve,
        'enemyCurve': enemy_curve,
        'conclusion': conclusion if en_id else '未匹配同路对位英雄',
        'tone': tone if en_id else 'neutral',
    }


def build_ranked_matchup_card(
    my_champion_id: int | None,
    *,
    resolved_lanes: dict[str, Any] | None = None,
    live_playerlist: list[dict[str, Any]] | None = None,
    gameflow_session: dict[str, Any] | None = None,
    match_snapshot: dict[str, Any] | None = None,
    loading_roster: dict[str, Any] | None = None,
    bp_lanes: dict[str, Any] | None = None,
    self_puuid: str | None = None,
    insights: dict[str, Any] | None = None,
    counter_snapshot: dict[str, Any] | None = None,
    practice_test: bool = False,
    practice_mode_label: str = '训练模式',
) -> dict[str, Any] | None:
    """Build the authoritative in-game `~` matchup card payload.

    - When `practice_test=True` (opt-in Practice Tool / SR Custom ONLY; NEVER real Ranked 420/440)
      and `enemyChampions` is empty (1v0), returns a dedicated compact `practice_no_enemy` hint card
      so the player gets immediate visual confirmation that `~` / `Alt+~` works.
    - When local player's confirmed lane is `bottom` or `utility`, builds `kind='bot_duo'`
      containing BOTH `adcMatchup` (bottom vs bottom) AND `supportMatchup` (utility vs utility),
      plus `allySynergy` and `enemySynergy` (or `None` when no duo sample exists).
    - When local player's confirmed lane is `top`, `jungle`, or `middle`, preserves `kind='solo'`
      compact 1v1 matchup card with zero regression.
    """
    my_id = _positive_int(my_champion_id)
    if my_id is None:
        return None
    snap = insights if insights is not None else load_insights_snapshot()
    resolved = (
        resolved_lanes
        if isinstance(resolved_lanes, dict)
        else resolve_authoritative_match_lanes(
            my_id,
            live_playerlist=live_playerlist,
            gameflow_session=gameflow_session,
            match_snapshot=match_snapshot,
            loading_roster=loading_roster,
            bp_lanes=bp_lanes,
            self_puuid=self_puuid,
            insights=snap,
        )
    )
    my_lane = normalize_lane(resolved.get('myLane'))
    allies_by_lane = resolved.get('alliesByLane') or {}
    enemies_by_lane = resolved.get('enemiesByLane') or {}

    if practice_test and len(resolved.get('enemyChampions') or ()) == 0:
        is_custom_label = '自定义' in str(practice_mode_label or '')
        hint_text = (
            '当前自定义房间无敌方英雄 · 请添加敌方英雄或电脑后查看 1v1 对线速查卡'
            if is_custom_label
            else '当前训练模式无敌方英雄 · 请在房间点「+ 添加电脑」后查看 1v1 对线速查卡'
        )
        return {
            'kind': 'practice_no_enemy',
            'matched': False,
            'myChampionId': my_id,
            'enemyChampionId': None,
            'myLane': my_lane,
            'lane': my_lane,
            'laneLabel': str(practice_mode_label or '训练模式'),
            'myCurve': get_champion_curve(my_id, my_lane, snapshot=snap),
            'title': '对线速查卡已就绪 · 当前无敌方英雄',
            'hint': hint_text,
            'laneSource': resolved.get('source'),
            'authoritativeLanes': False,
        }

    is_1v1_practice = (
        len(resolved.get('allyChampions') or ()) <= 1
        and len(resolved.get('enemyChampions') or ()) <= 1
        and not resolved.get('authoritative')
    )
    if my_lane in ('bottom', 'utility') and not is_1v1_practice:
        ally_adc = _positive_int(allies_by_lane.get('bottom')) or (my_id if my_lane == 'bottom' else None)
        ally_sup = _positive_int(allies_by_lane.get('utility')) or (my_id if my_lane == 'utility' else None)
        enemy_adc = _positive_int(enemies_by_lane.get('bottom'))
        enemy_sup = _positive_int(enemies_by_lane.get('utility'))

        adc_matchup = (
            build_matchup_card_data(ally_adc, enemy_adc, 'bottom', insights=snap, counter_snapshot=counter_snapshot)
            if ally_adc is not None else None
        )
        sup_matchup = (
            build_matchup_card_data(ally_sup, enemy_sup, 'utility', insights=snap, counter_snapshot=counter_snapshot)
            if ally_sup is not None else None
        )
        ally_synergy = lookup_bot_synergy(snap, ally_adc, ally_sup) if (ally_adc and ally_sup) else None
        enemy_synergy = lookup_bot_synergy(snap, enemy_adc, enemy_sup) if (enemy_adc and enemy_sup) else None
        outlook_2v2 = estimate_bot_2v2_outlook(adc_matchup, sup_matchup, ally_synergy, enemy_synergy)

        return {
            'kind': 'bot_duo',
            'myChampionId': my_id,
            'myLane': my_lane,
            'lane': my_lane,
            'laneLabel': '下路双人路对位',
            'laneSource': resolved.get('source'),
            'authoritativeLanes': bool(resolved.get('authoritative')),
            'allyAdcId': ally_adc,
            'allySupportId': ally_sup,
            'enemyAdcId': enemy_adc,
            'enemySupportId': enemy_sup,
            'adcMatchup': adc_matchup,
            'supportMatchup': sup_matchup,
            'allySynergy': ally_synergy,
            'enemySynergy': enemy_synergy,
            'outlook2v2': outlook_2v2,
            'enemyChampionId': enemy_adc if my_lane == 'bottom' else enemy_sup,
            'matched': bool(
                (adc_matchup and adc_matchup.get('matched'))
                or (sup_matchup and sup_matchup.get('matched'))
            ),
        }

    # Solo lanes (`top` / `jungle` / `middle` / fallback): preserve original compact 1v1 card!
    enemy_id = _positive_int(resolved.get('enemyChampionId'))
    if enemy_id is None:
        fallback = resolve_ingame_lane_opponent(
            my_id,
            live_playerlist=live_playerlist,
            gameflow_session=gameflow_session,
            match_snapshot=match_snapshot,
            loading_roster=loading_roster,
            bp_lanes=bp_lanes,
            self_puuid=self_puuid,
            insights=snap,
        )
        enemy_id = _positive_int(fallback.get('enemyChampionId'))
        my_lane = normalize_lane(fallback.get('lane')) or my_lane
    card = build_matchup_card_data(my_id, enemy_id, my_lane, insights=snap, counter_snapshot=counter_snapshot)
    if card is not None:
        card['laneSource'] = resolved.get('source')
        card['authoritativeLanes'] = bool(resolved.get('authoritative'))
    return card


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
        return {
            'byChampionId': {},
            'byTeamChampion': {},
            'byTeamPosition': {},
            'itemCountByChampionId': {},
            'itemCountByTeamChampion': {},
            'byTeam': {},
            'orderTotal': 0,
            'chaosTotal': 0,
        }

    from game_states import _champion_key

    prices = item_prices if item_prices is not None else get_item_prices()
    by_champ: dict[int, int] = {}
    by_team_champ: dict[tuple[str, int], int] = {}
    by_team_pos_raw: dict[tuple[str, str], list[int]] = {}
    count_by_champ: dict[int, int] = {}
    count_by_team_champ: dict[tuple[str, int], int] = {}
    team_totals = {'ORDER': 0, 'CHAOS': 0}

    for player in live_playerlist:
        if not isinstance(player, dict):
            continue
        raw_items = player.get('items')
        gold = compute_player_item_gold(raw_items, prices)
        item_count = 0
        if isinstance(raw_items, list):
            for row in raw_items:
                if not isinstance(row, dict):
                    continue
                iid = _positive_int(row.get('itemID') if 'itemID' in row else row.get('itemId'))
                if iid is None:
                    continue
                raw_cnt = row.get('count', 1)
                cnt = raw_cnt if (type(raw_cnt) is int and 1 <= raw_cnt <= 99) else (1 if raw_cnt is None else 0)
                if cnt > 0:
                    item_count += cnt
        team = str(player.get('team') or '').upper()
        if team in team_totals:
            team_totals[team] += gold
        cid = _positive_int(player.get('championId')) or _champion_key(player)[2]
        if cid:
            by_champ[cid] = gold
            count_by_champ[cid] = item_count
            if team in team_totals:
                by_team_champ[(team, cid)] = gold
                count_by_team_champ[(team, cid)] = item_count
        pos = normalize_lane(player.get('position'))
        if team in team_totals and pos:
            by_team_pos_raw.setdefault((team, pos), []).append(gold)

    by_team_pos = {
        k: vals[0]
        for k, vals in by_team_pos_raw.items()
        if len(vals) == 1
    }

    return {
        'byChampionId': by_champ,
        'byTeamChampion': by_team_champ,
        'byTeamPosition': by_team_pos,
        'itemCountByChampionId': count_by_champ,
        'itemCountByTeamChampion': count_by_team_champ,
        'byTeam': team_totals,
        'orderTotal': team_totals['ORDER'],
        'chaosTotal': team_totals['CHAOS'],
    }
