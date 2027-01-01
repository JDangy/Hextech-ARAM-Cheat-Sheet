"""Offline ranked recommended rune data model, dual-source parsers, fusion, and local lookup.

Strictly 100% local read-only:
  - Never calls any LCU write API (no POST/PUT/PATCH `/lol-perks/v1/pages`).
  - No network calls at runtime; only reads local offline snapshots and local PNG assets.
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
    load_counter_snapshot,
    normalize_lane,
    normalize_rate,
    parse_qq101_js,
)
from runtime_paths import HERE, PROBE, ROOT

SCHEMA_VERSION = 1
DEFAULT_MAX_PAGES = 3
DEFAULT_STAT_SHARDS = (5008, 5008, 5001)

# Standard Summoner's Rift rune style IDs -> canonical rune IDs (from CommunityDragon perkstyles.json).
STYLE_PERKS: dict[int, tuple[int, ...]] = {
    8000: (8005, 8008, 8021, 8010, 9101, 9111, 8009, 9104, 9105, 9103, 8014, 8017, 8299),
    8100: (8112, 8128, 9923, 8126, 8139, 8143, 8137, 8140, 8141, 8135, 8105, 8106, 8136, 8120, 8138),
    8200: (8214, 8229, 8230, 8992, 8224, 8226, 8275, 8210, 8234, 8233, 8237, 8232, 8236),
    8300: (8351, 8360, 8369, 8306, 8304, 8321, 8313, 8352, 8345, 8347, 8410, 8316),
    8400: (8437, 8439, 8465, 8446, 8463, 8401, 8429, 8444, 8473, 8451, 8453, 8242),
}

STAT_SHARD_IDS: frozenset[int] = frozenset((5001, 5002, 5003, 5005, 5007, 5008, 5010, 5011, 5013))

PERK_TO_STYLE: dict[int, int] = {
    perk_id: style_id
    for style_id, perks in STYLE_PERKS.items()
    for perk_id in perks
}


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


def _int_list(values: Any) -> list[int]:
    if not isinstance(values, (list, tuple)):
        return []
    out: list[int] = []
    for item in values:
        pid = _positive_int(item)
        if pid is not None:
            out.append(pid)
    return out


def infer_style_id(rune_id: int | None, perk_to_style: dict[int, int] | None = None) -> int | None:
    if not rune_id:
        return None
    mapping = perk_to_style if perk_to_style is not None else PERK_TO_STYLE
    hit = mapping.get(int(rune_id))
    if hit is not None:
        return hit
    # Fallback by Riot ID range convention when a newly-released rune isn't in static table yet.
    if 8000 <= rune_id < 8100 or 9100 <= rune_id < 9200:
        return 8000
    if 8100 <= rune_id < 8200 or 9900 <= rune_id < 10000:
        return 8100
    if 8200 <= rune_id < 8300 or 8900 <= rune_id < 9000:
        return 8200
    if 8300 <= rune_id < 8400 or rune_id == 8410:
        return 8300
    if 8400 <= rune_id < 8500:
        return 8400
    return None


# ---------------------------------------------------------------------------
# OP.GG & QQ 101 Ranked Rune Parsers
# ---------------------------------------------------------------------------

def parse_opgg_runes(
    payload: dict[str, Any] | None,
    *,
    perk_to_style: dict[int, int] | None = None,
) -> list[dict[str, Any]]:
    """Extract normalized ranked rune pages from `/api/{region}/champions/ranked/{id}/{position}`."""
    if not isinstance(payload, dict):
        return []
    data = payload.get('data') if isinstance(payload.get('data'), dict) else payload
    raw_builds: list[dict[str, Any]] = []
    for row in data.get('runes') or ():
        if isinstance(row, dict):
            raw_builds.append(row)
    for group in data.get('rune_pages') or ():
        if not isinstance(group, dict):
            continue
        for build in group.get('builds') or ():
            if isinstance(build, dict):
                raw_builds.append(build)

    dedup: dict[tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]], dict[str, Any]] = {}
    for row in raw_builds:
        primary = _int_list(row.get('primary_rune_ids'))
        secondary = _int_list(row.get('secondary_rune_ids'))
        shards = _int_list(row.get('stat_mod_ids'))
        if len(primary) != 4 or len(secondary) != 2:
            continue
        p_style = _positive_int(row.get('primary_page_id')) or infer_style_id(primary[0], perk_to_style)
        s_style = _positive_int(row.get('secondary_page_id')) or infer_style_id(secondary[0], perk_to_style)
        if not p_style or not s_style:
            continue
        play = _nonneg_int(row.get('play'))
        win = _nonneg_int(row.get('win'))
        if play > 0 and win <= play:
            wr = round(win / play, 4)
        else:
            wr_raw = normalize_rate(row.get('win_rate'), scale_hint='auto')
            wr = round(wr_raw, 4) if wr_raw is not None else 0.5
        sig = (tuple(primary), tuple(sorted(secondary)), tuple(shards[:3]))
        prev = dedup.get(sig)
        if prev is None or play > prev['games']:
            dedup[sig] = {
                'primaryStyleId': p_style,
                'subStyleId': s_style,
                'primaryRunes': primary[:4],
                'secondaryRunes': secondary[:2],
                'statShards': shards[:3] if len(shards) >= 3 else [],
                'winRate': wr,
                'games': play,
                'source': 'opgg',
            }
    rows = list(dedup.values())
    rows.sort(key=lambda r: (r['games'], r['winRate']), reverse=True)
    return rows


def parse_qq101_runes(
    raw_js_or_dict: str | dict[str, Any],
    *,
    perk_to_style: dict[int, int] | None = None,
) -> dict[str, Any]:
    """Extract per-lane ranked rune pages from QQ 101 `champDetail_{id}.js`."""
    payload = parse_qq101_js(raw_js_or_dict) if isinstance(raw_js_or_dict, str) else raw_js_or_dict
    if not isinstance(payload, dict):
        return {'patch': '', 'lanes': {}}
    root = payload.get('list') if isinstance(payload.get('list'), dict) else payload
    lane_raw = root.get('championLane')
    patch = str(payload.get('version') or root.get('version') or '')
    lanes_out: dict[str, list[dict[str, Any]]] = {}

    if not isinstance(lane_raw, dict):
        return {'patch': patch, 'lanes': lanes_out}

    for lane_key, stats in lane_raw.items():
        lane = normalize_lane(lane_key)
        if not lane or not isinstance(stats, dict):
            continue
        if not patch and stats.get('gameversion'):
            patch = str(stats['gameversion'])
        raw_pd = stats.get('perkdetail')
        if not raw_pd:
            continue
        try:
            pd = json.loads(raw_pd) if isinstance(raw_pd, str) else raw_pd
        except (ValueError, TypeError):
            continue
        if not isinstance(pd, dict):
            continue

        dedup: dict[tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]], dict[str, Any]] = {}
        for group in pd.values():
            if not isinstance(group, dict):
                continue
            for item in group.values():
                if not isinstance(item, dict):
                    continue
                perk_str = item.get('perk')
                if not isinstance(perk_str, str) or '&' not in perk_str:
                    continue
                ids = _int_list(perk_str.split('&'))
                if len(ids) < 6:
                    continue
                primary = ids[0:4]
                secondary = ids[4:6]
                shards = ids[6:9] if len(ids) >= 9 else []
                p_style = infer_style_id(primary[0], perk_to_style)
                s_style = infer_style_id(secondary[0], perk_to_style)
                if not p_style or not s_style:
                    continue
                games = _nonneg_int(item.get('igamecnt'))
                wins = _nonneg_int(item.get('wincnt'))
                if games > 0 and wins <= games:
                    wr = round(wins / games, 4)
                else:
                    wr_raw = normalize_rate(item.get('winrate'), scale_hint='bp')
                    wr = round(wr_raw, 4) if wr_raw is not None else 0.5
                sig = (tuple(primary), tuple(sorted(secondary)), tuple(shards))
                prev = dedup.get(sig)
                if prev is None or games > prev['games']:
                    dedup[sig] = {
                        'primaryStyleId': p_style,
                        'subStyleId': s_style,
                        'primaryRunes': primary,
                        'secondaryRunes': secondary,
                        'statShards': shards,
                        'winRate': wr,
                        'games': games,
                        'source': 'qq101',
                    }
        if dedup:
            pages = sorted(dedup.values(), key=lambda r: (r['games'], r['winRate']), reverse=True)
            lanes_out[lane] = pages

    return {'patch': patch, 'lanes': lanes_out}


# ---------------------------------------------------------------------------
# Dual-Source Fusion & Stat Shard Backfill
# ---------------------------------------------------------------------------

def _best_complete_shards(
    pages: list[dict[str, Any]],
    fallback_shards: tuple[int, int, int] = DEFAULT_STAT_SHARDS,
) -> list[int]:
    """Return the 3 stat shards from the highest-games complete page in this lane."""
    best_games = -1
    best_shards: list[int] | None = None
    for row in pages:
        shards = row.get('statShards') or []
        if len(shards) == 3 and all(isinstance(x, int) and x > 0 for x in shards):
            g = _nonneg_int(row.get('games'))
            if g > best_games:
                best_games = g
                best_shards = list(shards)
    return best_shards if best_shards is not None else list(fallback_shards)


def _page_rank_score(page: dict[str, Any], max_games: int) -> float:
    """Balance mainstream pick popularity, dual-source consensus, and smoothed winrate."""
    games = max(1, _nonneg_int(page.get('games')))
    wr = float(page.get('winRate') or 0.5)
    # Volume-adaptive Bayesian shrinkage so small-sample WR spikes never outrank mainstream pages.
    prior = max(300.0, 0.15 * max_games)
    smoothed_wr = (wr * games + 0.5 * prior) / (games + prior)
    pop_ratio = math.log10(games + 10.0) / max(1.0, math.log10(max_games + 10.0))
    consensus_bonus = 0.05 if page.get('consensus') else 0.0
    return consensus_bonus + smoothed_wr + 0.14 * pop_ratio


def fuse_lane_rune_pages(
    qq_pages: list[dict[str, Any]],
    op_pages: list[dict[str, Any]],
    *,
    max_pages: int = DEFAULT_MAX_PAGES,
    fallback_shards: tuple[int, int, int] = DEFAULT_STAT_SHARDS,
) -> list[dict[str, Any]]:
    """Fuse QQ 101 and OP.GG rune pages for one `(champion, lane)`.

    Rules:
      1. Backfill any page missing 3 stat shards using the highest-games complete shards
         from the same `(champion, lane)` (or `fallback_shards` as last resort).
      2. Match pages across OP.GG and QQ 101 by 6-rune core `(primaryRunes, frozenset(secondaryRunes))`
         (exact 9-ID matches preferred first), marking dual-source confirmed setups `consensus=True`.
      3. Retain Top `max_pages` (2~3) high-quality mainstream pages, preferring distinct 6-rune
         cores for Page 2 / Page 3 before shard-only variants so clicking `1/2/3` offers real variety.
    """
    combined_raw = [*op_pages, *qq_pages]
    if not combined_raw:
        return []

    lane_default_shards = _best_complete_shards(combined_raw, fallback_shards=fallback_shards)

    def _normalize_row(row: dict[str, Any]) -> dict[str, Any] | None:
        primary = _int_list(row.get('primaryRunes'))
        secondary = _int_list(row.get('secondaryRunes'))
        if len(primary) != 4 or len(secondary) != 2:
            return None
        shards = _int_list(row.get('statShards'))
        if len(shards) != 3:
            shards = list(lane_default_shards)
        p_style = _positive_int(row.get('primaryStyleId')) or infer_style_id(primary[0])
        s_style = _positive_int(row.get('subStyleId')) or infer_style_id(secondary[0])
        if not p_style or not s_style:
            return None
        wr = float(row.get('winRate') if row.get('winRate') is not None else 0.5)
        wr = max(0.0, min(1.0, wr))
        return {
            'primaryStyleId': p_style,
            'subStyleId': s_style,
            'primaryRunes': primary[:4],
            'secondaryRunes': secondary[:2],
            'statShards': shards[:3],
            'winRate': round(wr, 4),
            'games': _nonneg_int(row.get('games')),
        }

    op_norm = [r for r in (_normalize_row(x) for x in op_pages) if r is not None]
    qq_norm = [r for r in (_normalize_row(x) for x in qq_pages) if r is not None]

    def _exact_key(row: dict[str, Any]) -> tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]]:
        return (tuple(row['primaryRunes']), tuple(sorted(row['secondaryRunes'])), tuple(row['statShards']))

    def _core_key(row: dict[str, Any]) -> tuple[tuple[int, ...], tuple[int, ...]]:
        return (tuple(row['primaryRunes']), tuple(sorted(row['secondaryRunes'])))

    # Index best QQ101 record per exact key and per 6-rune core.
    qq_by_exact: dict[tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]], dict[str, Any]] = {}
    qq_by_core: dict[tuple[tuple[int, ...], tuple[int, ...]], dict[str, Any]] = {}
    for q in qq_norm:
        ek = _exact_key(q)
        if ek not in qq_by_exact or q['games'] > qq_by_exact[ek]['games']:
            qq_by_exact[ek] = q
        ck = _core_key(q)
        if ck not in qq_by_core or q['games'] > qq_by_core[ck]['games']:
            qq_by_core[ck] = q

    used_qq_exact: set[tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]]] = set()
    used_qq_core: set[tuple[tuple[int, ...], tuple[int, ...]]] = set()
    candidates: list[dict[str, Any]] = []

    def _blend_wr(r1: dict[str, Any], r2: dict[str, Any]) -> float:
        g1 = max(1, r1['games'])
        g2 = max(1, r2['games'])
        w1 = math.log10(max(10, g1))
        w2 = math.log10(max(10, g2))
        return round((w1 * r1['winRate'] + w2 * r2['winRate']) / (w1 + w2), 4)

    for o in op_norm:
        ek = _exact_key(o)
        ck = _core_key(o)
        match = qq_by_exact.get(ek)
        if match is not None:
            used_qq_exact.add(ek)
            used_qq_core.add(ck)
            candidates.append({
                'primaryStyleId': o['primaryStyleId'],
                'subStyleId': o['subStyleId'],
                'primaryRunes': list(o['primaryRunes']),
                'secondaryRunes': list(o['secondaryRunes']),
                'statShards': list(o['statShards']),
                'winRate': _blend_wr(o, match),
                'games': o['games'] + match['games'],
                'consensus': True,
            })
        elif ck in qq_by_core:
            match = qq_by_core[ck]
            used_qq_core.add(ck)
            candidates.append({
                'primaryStyleId': o['primaryStyleId'],
                'subStyleId': o['subStyleId'],
                'primaryRunes': list(o['primaryRunes']),
                'secondaryRunes': list(o['secondaryRunes']),
                'statShards': list(o['statShards']),
                'winRate': _blend_wr(o, match),
                'games': o['games'] + match['games'],
                'consensus': True,
            })
        else:
            candidates.append({
                'primaryStyleId': o['primaryStyleId'],
                'subStyleId': o['subStyleId'],
                'primaryRunes': list(o['primaryRunes']),
                'secondaryRunes': list(o['secondaryRunes']),
                'statShards': list(o['statShards']),
                'winRate': o['winRate'],
                'games': o['games'],
                'consensus': False,
            })

    for q in qq_norm:
        ek = _exact_key(q)
        ck = _core_key(q)
        if ek in used_qq_exact:
            continue
        # If same 6-rune core was already merged with OP.GG, keep as lower-priority shard variant only if needed.
        if ck in used_qq_core:
            continue
        candidates.append({
            'primaryStyleId': q['primaryStyleId'],
            'subStyleId': q['subStyleId'],
            'primaryRunes': list(q['primaryRunes']),
            'secondaryRunes': list(q['secondaryRunes']),
            'statShards': list(q['statShards']),
            'winRate': q['winRate'],
            'games': q['games'],
            'consensus': False,
        })

    if not candidates:
        return []

    max_games = max((c['games'] for c in candidates), default=1)
    candidates.sort(
        key=lambda c: (
            _page_rank_score(c, max_games),
            1 if c['consensus'] else 0,
            c['games'],
            c['winRate'],
            tuple(c['primaryRunes']),
        ),
        reverse=True,
    )

    # Select Top `max_pages` with core-rune diversity first so slots 1/2/3 aren't near-duplicates.
    selected: list[dict[str, Any]] = []
    seen_cores: set[tuple[tuple[int, ...], tuple[int, ...]]] = set()
    seen_exact: set[tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]]] = set()

    for cand in candidates:
        ck = _core_key(cand)
        ek = _exact_key(cand)
        if ck in seen_cores or ek in seen_exact:
            continue
        selected.append(cand)
        seen_cores.add(ck)
        seen_exact.add(ek)
        if len(selected) >= max_pages:
            break

    # If fewer than max_pages distinct 6-rune cores exist, allow distinct stat-shard variants.
    if len(selected) < max_pages:
        for cand in candidates:
            ek = _exact_key(cand)
            if ek in seen_exact:
                continue
            selected.append(cand)
            seen_exact.add(ek)
            if len(selected) >= max_pages:
                break

    return selected


def build_dual_rune_snapshot(
    champions_lanes: dict[int, dict[str, list[dict[str, Any]]]],
    *,
    primary_lanes: dict[int, str] | None = None,
    patch: str = '',
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Assemble a schema-v1 compact ranked rune snapshot."""
    champions_out: dict[str, dict[str, Any]] = {}
    for cid in sorted(champions_lanes):
        lanes_map = champions_lanes[cid]
        ordered_lanes: dict[str, dict[str, Any]] = {}
        for lane in sorted(
            lanes_map,
            key=lambda x: CANONICAL_LANES.index(x) if x in CANONICAL_LANES else 99,
        ):
            pages = lanes_map[lane]
            if not pages:
                continue
            ordered_lanes[lane] = {'pages': pages}
        if not ordered_lanes:
            continue
        pref_lane = (primary_lanes or {}).get(cid)
        if pref_lane not in ordered_lanes:
            # Choose lane with largest total games across its pages.
            pref_lane = max(
                ordered_lanes,
                key=lambda ln: (
                    sum(_nonneg_int(p.get('games')) for p in ordered_lanes[ln]['pages']),
                    -CANONICAL_LANES.index(ln) if ln in CANONICAL_LANES else -99,
                ),
            )
        champions_out[str(cid)] = {
            'id': int(cid),
            'primaryLane': pref_lane,
            'lanes': ordered_lanes,
        }

    return {
        'schemaVersion': SCHEMA_VERSION,
        'source': 'dual',
        'patch': patch,
        'generatedAt': generated_at or datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
        'champions': champions_out,
    }


# ---------------------------------------------------------------------------
# Local Snapshot Validation, Asset Paths, & Runtime Lookup
# ---------------------------------------------------------------------------

def validate_rune_page(page: Any) -> dict[str, Any]:
    if not isinstance(page, dict):
        raise ValueError('Rune page must be an object')
    primary = page.get('primaryRunes')
    secondary = page.get('secondaryRunes')
    shards = page.get('statShards')
    if (not isinstance(primary, list) or len(primary) != 4
            or not all(isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in primary)):
        raise ValueError('Rune page primaryRunes must be 4 positive ints')
    if (not isinstance(secondary, list) or len(secondary) != 2
            or not all(isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in secondary)):
        raise ValueError('Rune page secondaryRunes must be 2 positive ints')
    if (not isinstance(shards, list) or len(shards) != 3
            or not all(isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in shards)):
        raise ValueError('Rune page statShards must be 3 positive ints')
    if not isinstance(page.get('primaryStyleId'), int) or not isinstance(page.get('subStyleId'), int):
        raise ValueError('Rune page missing primaryStyleId/subStyleId')
    return page


def validate_rune_snapshot(doc: Any) -> dict[str, Any]:
    if not isinstance(doc, dict):
        raise ValueError('Rune snapshot root must be an object')
    if doc.get('schemaVersion') != SCHEMA_VERSION:
        raise ValueError(f'Unsupported rune snapshot schemaVersion: {doc.get("schemaVersion")}')
    champs = doc.get('champions')
    if not isinstance(champs, dict):
        raise ValueError('Rune snapshot missing champions map')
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


def rune_snapshot_search_paths() -> list[Path]:
    """Candidate paths for offline ranked rune snapshot, ordered by priority."""
    paths: list[Path] = []
    override = os.environ.get('LOL_RANKED_RUNES')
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
        probe / 'ranked-runes',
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
        paths.append(directory / 'ranked-runes-dual.json')
        paths.append(directory / 'ranked-runes.json')
    return paths


def perk_asset_search_dirs() -> list[Path]:
    """Candidate directories for local standard rune / stat-shard PNG icons."""
    dirs: list[Path] = []
    override = os.environ.get('LOL_PERK_ASSET_ROOT')
    if override:
        dirs.append(Path(override))
    probe = _active_probe_dir()
    dirs.append(probe / 'ranked-assets' / 'perks')
    asset_root = os.environ.get('LOL_ASSET_ROOT')
    if asset_root:
        dirs.append(Path(asset_root) / 'perks')
        dirs.append(Path(asset_root).parent.parent / 'mvp' / 'assets' / 'perks')
    candidates = [
        HERE.parent / 'assets' / 'perks',
        HERE.parent / 'mvp-src' / 'assets' / 'perks',
        ROOT / 'mvp' / 'assets' / 'perks',
        ROOT / 'mvp-src' / 'assets' / 'perks',
        ROOT / 'dist' / 'assets' / 'perks',
    ]
    seen: set[Path] = set()
    ordered: list[Path] = []
    for d in (*dirs, *candidates):
        if d in seen:
            continue
        seen.add(d)
        ordered.append(d)
    return ordered


def perk_icon_path(perk_id: int, *, asset_dir: str | Path | None = None) -> Path | None:
    """Resolve local PNG path for a Summoner's Rift rune or stat shard ID."""
    if type(perk_id) is not int or perk_id <= 0:
        return None
    if asset_dir is not None:
        candidate = Path(asset_dir) / f'{perk_id}.png'
        return candidate if candidate.is_file() else None
    for directory in perk_asset_search_dirs():
        candidate = directory / f'{perk_id}.png'
        if candidate.is_file():
            return candidate
    return None


@lru_cache(maxsize=4)
def _load_rune_file(
    path_str: str,
    mtime_ns: int,
    size: int,
    ino: int = 0,
    manifest_sig: tuple[int, int, int] = (0, 0, 0),
) -> dict[str, Any]:
    doc = json.loads(Path(path_str).read_text(encoding='utf-8'))
    return validate_rune_snapshot(doc)


def clear_rune_snapshot_cache() -> None:
    _load_rune_file.cache_clear()


def load_rune_snapshot(path: str | Path | None = None) -> dict[str, Any]:
    """Load the local offline ranked rune snapshot, returning an empty shell if none exists."""
    candidates = [Path(path)] if path is not None else rune_snapshot_search_paths()
    for candidate in candidates:
        try:
            stat = candidate.stat()
        except OSError:
            continue
        try:
            return _load_rune_file(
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
        'champions': {},
    }


def get_recommended_runes(
    champion_id: int | None,
    lane: str | None = None,
    *,
    snapshot: dict[str, Any] | None = None,
    limit: int = DEFAULT_MAX_PAGES,
) -> list[dict[str, Any]]:
    """Return validated complete 9-icon rune pages for `(champion_id, lane)`.

    Falls back to the champion's `primaryLane` (or first populated lane) if `lane` is
    unavailable or has no data.
    """
    cid = _positive_int(champion_id)
    if cid is None:
        return []
    snap = snapshot if snapshot is not None else load_rune_snapshot()
    entry = ((snap or {}).get('champions') or {}).get(str(cid))
    if not isinstance(entry, dict):
        return []
    lanes = entry.get('lanes') or {}
    if not isinstance(lanes, dict) or not lanes:
        return []

    norm_lane = normalize_lane(lane) if lane else None
    lane_obj = lanes.get(norm_lane) if norm_lane else None
    if not isinstance(lane_obj, dict) or not lane_obj.get('pages'):
        primary = entry.get('primaryLane')
        lane_obj = lanes.get(primary) if primary else None
    if not isinstance(lane_obj, dict) or not lane_obj.get('pages'):
        lane_obj = next(
            (obj for obj in lanes.values() if isinstance(obj, dict) and obj.get('pages')),
            None,
        )
    if not isinstance(lane_obj, dict):
        return []

    valid_pages: list[dict[str, Any]] = []
    for page in lane_obj.get('pages') or ():
        try:
            validate_rune_page(page)
        except ValueError:
            continue
        valid_pages.append(page)
        if len(valid_pages) >= limit:
            break
    return valid_pages


def collect_referenced_perk_ids(snapshot: dict[str, Any]) -> set[int]:
    """Collect every rune and stat shard ID referenced anywhere in a rune snapshot."""
    ids: set[int] = set()
    for champ in ((snapshot or {}).get('champions') or {}).values():
        if not isinstance(champ, dict):
            continue
        for lane_obj in (champ.get('lanes') or {}).values():
            if not isinstance(lane_obj, dict):
                continue
            for page in lane_obj.get('pages') or ():
                if not isinstance(page, dict):
                    continue
                for field in ('primaryRunes', 'secondaryRunes', 'statShards'):
                    for pid in page.get(field) or ():
                        if isinstance(pid, int) and pid > 0:
                            ids.add(pid)
    return ids


def get_champion_base_winrate(
    champion_id: int | None,
    lane: str | None = None,
    *,
    counter_snapshot: dict[str, Any] | None = None,
) -> float | None:
    """Return champion's baseline winrate for `(champion_id, lane)` from ranked-counters-dual.json.

    Checks lane-specific `winRate` first, falling back to overall `baseWinRate`.
    """
    cid = _positive_int(champion_id)
    if cid is None:
        return None
    snap = counter_snapshot if counter_snapshot is not None else load_counter_snapshot('dual')
    entry = ((snap or {}).get('champions') or {}).get(str(cid))
    if not isinstance(entry, dict):
        return None
    norm_lane = normalize_lane(lane) if lane else None
    lanes = entry.get('lanes') or {}
    if norm_lane and isinstance(lanes, dict):
        lane_obj = lanes.get(norm_lane)
        if isinstance(lane_obj, dict):
            wr = lane_obj.get('winRate')
            if isinstance(wr, (int, float)) and not isinstance(wr, bool) and math.isfinite(wr) and 0.0 <= wr <= 1.0:
                return float(wr)
    base_wr = entry.get('baseWinRate')
    if isinstance(base_wr, (int, float)) and not isinstance(base_wr, bool) and math.isfinite(base_wr) and 0.0 <= base_wr <= 1.0:
        return float(base_wr)
    return None


def rune_page_diff_slots(
    pages: list[dict[str, Any]],
    active_index: int,
) -> dict[str, tuple[bool, ...]]:
    """Compare `pages[active_index]` against `pages[0]` slot-by-slot across all 9 rune slots.

    Returns `{ 'primary': (bool x 4), 'secondary': (bool x 2), 'shards': (bool x 3) }`.
    When `active_index <= 0` or fewer than 2 pages exist, all 9 flags are False.
    Secondary runes compare by membership against `pages[0]['secondaryRunes']` so
    pure order swaps in secondary runes never trigger false-positive diff highlights.
    """
    none_diff = {
        'primary': (False, False, False, False),
        'secondary': (False, False),
        'shards': (False, False, False),
    }
    if not pages or active_index <= 0 or active_index >= len(pages):
        return none_diff
    base = pages[0]
    cur = pages[active_index]
    b_prim = list(base.get('primaryRunes') or ())[:4]
    c_prim = list(cur.get('primaryRunes') or ())[:4]
    b_sec = list(base.get('secondaryRunes') or ())[:2]
    c_sec = list(cur.get('secondaryRunes') or ())[:2]
    b_shd = list(base.get('statShards') or ())[:3]
    c_shd = list(cur.get('statShards') or ())[:3]
    if (len(b_prim) != 4 or len(c_prim) != 4
            or len(b_sec) != 2 or len(c_sec) != 2
            or len(b_shd) != 3 or len(c_shd) != 3):
        return none_diff
    b_sec_set = set(b_sec)
    return {
        'primary': tuple(c_prim[i] != b_prim[i] for i in range(4)),
        'secondary': tuple(c_sec[i] not in b_sec_set for i in range(2)),
        'shards': tuple(c_shd[i] != b_shd[i] for i in range(3)),
    }


def build_rune_hover_summary(
    pages: list[dict[str, Any]],
    page_index: int,
    *,
    base_winrate: float | None = None,
) -> dict[str, Any] | None:
    """Build single-line hover tooltip stats for one recommended rune page."""
    if not pages or not (0 <= page_index < len(pages)):
        return None
    page = pages[page_index]
    raw_wr = page.get('winRate')
    wr = float(raw_wr) if isinstance(raw_wr, (int, float)) and not isinstance(raw_wr, bool) and math.isfinite(raw_wr) else None
    games = _nonneg_int(page.get('games'))
    total_games = sum(_nonneg_int(p.get('games')) for p in pages)
    pick_share = (games / total_games) if (games > 0 and total_games > 0) else None

    delta_pt: float | None = None
    if wr is not None and base_winrate is not None and math.isfinite(base_winrate):
        delta_pt = round((wr - float(base_winrate)) * 100.0, 1)
        if delta_pt == 0.0:
            delta_pt = 0.0

    parts = [f'方案{page_index + 1}']
    wr_text = f'{wr * 100.0:.1f}%' if wr is not None else ''
    delta_text = ''
    if delta_pt is not None:
        sign = '+' if delta_pt >= 0 else ''
        delta_text = f'({sign}{delta_pt:.1f}pt)'
    if wr_text and delta_text:
        parts.append(f'{wr_text} {delta_text}')
    elif wr_text:
        parts.append(wr_text)
    if pick_share is not None and len(pages) > 1:
        parts.append(f'{round(pick_share * 100)}%选')
    if games > 0:
        parts.append(f'{games:,}场')

    return {
        'pageIndex': page_index,
        'pageNumber': page_index + 1,
        'winRate': wr,
        'baseWinRate': float(base_winrate) if base_winrate is not None else None,
        'winRateDeltaPt': delta_pt,
        'games': games,
        'totalGames': total_games,
        'pickShare': round(pick_share, 4) if pick_share is not None else None,
        'wrText': wr_text,
        'deltaText': delta_text,
        'text': ' · '.join(parts),
    }
