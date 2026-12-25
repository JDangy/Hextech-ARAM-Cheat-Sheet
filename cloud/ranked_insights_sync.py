"""Offline dual-source ranked insights & static item prices snapshot builder.

Usage:
  python cloud/ranked_insights_sync.py --out mvp-src/data/ranked-insights-dual.json --cache-dir build/cache-insights

Data sources (100% offline build-time only; runtime is purely local read-only):
  - QQ 101 `champDetail_{id}.js`: lane solo-kill share (`ikillrate`, empirically verified as
    championid1's solo-kill share vs championid2) + `winrate_flow_playtime` (when populated)
  - OP.GG `/api/{region}/champions/ranked/{id}/{position}`: `game_lengths` winrate curve
  - CommunityDragon `v1/champions/{id}.json` + `v1/items.json`: 173-champion comp tags
    (`damage`, `frontline`, `engage`) + static `{itemId: totalGold}` price table

Features:
  - Polite concurrency limit (1..4 workers), jittered pacing, exponential backoff on 429/5xx
  - Local resumable checkpoint cache (`--cache-dir`)
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path if p) and str(ROOT / 'src') not in sys.path:
    sys.path.append(str(ROOT / 'src'))
if str(ROOT / 'cloud') not in sys.path:
    sys.path.append(str(ROOT / 'cloud'))

from ranked_counter_data import (
    CANONICAL_LANES,
    DEFAULT_OPGG_REGION,
    DEFAULT_OPGG_TIER,
    LANE_TO_OPGG,
    load_counter_snapshot,
    parse_opgg_ranked_overview,
)
from ranked_counter_sync import (
    OPGG_RANKED_URL,
    QQ101_DETAIL_URL,
    PoliteHttpFetcher,
    fetch_qq101_champion_ids,
    write_snapshot_atomic,
)
from ranked_insights import (
    ALLY_SYNERGY_MIN_GAMES,
    BOT_SYNERGY_MIN_GAMES,
    apply_ult_cooldown_fallbacks,
    build_insights_snapshot,
    classify_champion_tags,
    extract_champion_ult_cooldowns,
    extract_item_haste_tables,
    extract_item_prices,
    fuse_time_curves,
    merge_ally_synergies,
    merge_bot_synergies,
    parse_opgg_ally_synergies,
    parse_opgg_bot_synergies,
    parse_opgg_game_lengths,
    parse_qq101_insights,
)

OPGG_CHAMPION_LANE_URL = 'https://lol-api-champion.op.gg/api/{region}/champions/ranked/{id}/{position}'
OPGG_CHAMPION_SYNERGIES_URL = 'https://lol-api-champion.op.gg/api/{region}/champions/ranked/{id}/{position}/synergies'
CDRAGON_BASE = 'https://raw.communitydragon.org/latest/plugins/rcp-be-lol-game-data/global/default/'
CDRAGON_CHAMPION_URL = CDRAGON_BASE + 'v1/champions/{id}.json'
CDRAGON_ITEMS_URL = CDRAGON_BASE + 'v1/items.json'
DDRAGON_VERSIONS_URL = 'https://ddragon.leagueoflegends.com/api/versions.json'
DDRAGON_CHAMPION_FULL_URL = 'https://ddragon.leagueoflegends.com/cdn/{version}/data/en_US/championFull.json'
DDRAGON_SPELL_ICON_URL = 'https://ddragon.leagueoflegends.com/cdn/{version}/img/spell/{file}'

STANDARD_SR_SPELL_FILES: dict[int, str] = {
    1: 'SummonerBoost.png',     # Cleanse / 净化
    3: 'SummonerExhaust.png',   # Exhaust / 虚弱
    4: 'SummonerFlash.png',     # Flash / 闪现
    6: 'SummonerHaste.png',     # Ghost / 疾跑
    7: 'SummonerHeal.png',      # Heal / 治疗
    11: 'SummonerSmite.png',    # Smite / 惩戒
    12: 'SummonerTeleport.png', # Teleport / 传送
    14: 'SummonerDot.png',      # Ignite / 点燃
    21: 'SummonerBarrier.png',  # Barrier / 屏障
}
SPELL_ICON_SIZE = 64
PNG_MAGIC = b'\x89PNG\r\n\x1a\n'


def _fetch_ddragon_latest_version(http: PoliteHttpFetcher) -> str:
    raw = http.get_text(DDRAGON_VERSIONS_URL, cache_key='ddragon_versions.json')
    if not raw:
        return ''
    try:
        vers = json.loads(raw)
        if isinstance(vers, list) and vers and isinstance(vers[0], str):
            return vers[0].strip()
    except ValueError:
        pass
    return ''


def _fetch_ult_cooldowns(http: PoliteHttpFetcher, dd_version: str) -> dict[str, list[int | float]]:
    if not dd_version:
        return {}
    url = DDRAGON_CHAMPION_FULL_URL.format(version=urllib.parse.quote(dd_version))
    raw = http.get_text(url, cache_key=f'ddragon_championFull_{dd_version}.json')
    if not raw:
        return {}
    try:
        return apply_ult_cooldown_fallbacks(extract_champion_ult_cooldowns(json.loads(raw)))
    except (ValueError, TypeError):
        return {}


def sync_standard_spell_icons(
    out_dir: Path,
    *,
    dd_version: str = '',
    http: PoliteHttpFetcher | None = None,
    size: int = SPELL_ICON_SIZE,
    force: bool = False,
) -> dict[str, int]:
    """Download and normalize the 9 standard Summoner's Rift spell icons to 64x64 RGBA PNGs."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    fetcher = http or PoliteHttpFetcher(delay=0.04)
    ver = dd_version or _fetch_ddragon_latest_version(fetcher)
    if not ver:
        return {'downloaded': 0, 'skipped': 0, 'failed': len(STANDARD_SR_SPELL_FILES)}

    downloaded = 0
    skipped = 0
    failed = 0
    for spell_id, filename in sorted(STANDARD_SR_SPELL_FILES.items()):
        dest = out_dir / f'{spell_id}.png'
        if not force and dest.is_file():
            try:
                if dest.read_bytes()[:8] == PNG_MAGIC:
                    skipped += 1
                    continue
            except OSError:
                pass
        url = DDRAGON_SPELL_ICON_URL.format(version=urllib.parse.quote(ver), file=filename)
        try:
            req = urllib.request.Request(
                url,
                headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) HextechAssistant/1.0'},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read()
            if not raw or not raw.startswith(PNG_MAGIC):
                failed += 1
                continue
            with Image.open(io.BytesIO(raw)) as src:
                rgba = src.convert('RGBA')
                if rgba.size != (size, size):
                    rgba = rgba.resize((size, size), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                rgba.save(buf, format='PNG', optimize=True)
            tmp = dest.with_suffix('.tmp')
            tmp.write_bytes(buf.getvalue())
            tmp.replace(dest)
            downloaded += 1
        except Exception:
            failed += 1
    return {'downloaded': downloaded, 'skipped': skipped, 'failed': failed}


def sync_ranked_insights(
    *,
    region: str = DEFAULT_OPGG_REGION,
    tier: str = DEFAULT_OPGG_TIER,
    champion_ids: list[int] | None = None,
    min_solo_games: int = 10,
    min_synergy_games: int = BOT_SYNERGY_MIN_GAMES,
    workers: int = 4,
    delay: float = 0.08,
    cache_dir: Path | None = None,
    fetcher: PoliteHttpFetcher | None = None,
) -> dict[str, Any]:
    """Sync dual-source ranked insights (soloKills, playtime curves, comp tags, itemPrices, botSynergies)."""
    http = fetcher or PoliteHttpFetcher(delay=delay, cache_dir=cache_dir)
    max_workers = max(1, min(workers, 4))
    query = f'?tier={urllib.parse.quote(tier)}' if tier else ''

    # 1. Fetch OP.GG ranked overview & static CommunityDragon items.json.
    overview_url = OPGG_RANKED_URL.format(region=urllib.parse.quote(region)) + query
    overview_text = http.get_text(overview_url, cache_key=f'opgg_{region}_{tier}_overview.json')
    overview: dict[int, dict[str, Any]] = {}
    patch = ''
    if overview_text:
        overview_doc = json.loads(overview_text)
        patch = str((overview_doc.get('meta') or {}).get('version') or '')
        overview = parse_opgg_ranked_overview(overview_doc)

    items_text = http.get_text(CDRAGON_ITEMS_URL, cache_key='cdragon_items.json')
    items_doc = json.loads(items_text) if items_text else []
    item_prices = extract_item_prices(items_doc) if items_doc else {}
    item_ah, item_uh, item_sh = extract_item_haste_tables(items_doc) if items_doc else ({}, {}, {})
    dd_ver = _fetch_ddragon_latest_version(http)
    ult_cooldowns = _fetch_ult_cooldowns(http, dd_ver)

    # 2. Collect full 173-champion roster.
    counter_snap = load_counter_snapshot('dual')
    counter_champs = counter_snap.get('champions') or {}
    if champion_ids:
        target_ids = sorted(set(champion_ids))
    else:
        qq_ids = fetch_qq101_champion_ids(http)
        target_ids = sorted(
            set(overview)
            | {int(k) for k in counter_champs if str(k).isdigit()}
            | set(qq_ids)
        )
    if not target_ids:
        raise RuntimeError('No champion IDs available for ranked insights sync')

    # 3. Fetch QQ 101 champDetail_{id}.js concurrently.
    qq_by_champ: dict[int, dict[str, Any]] = {}

    def _one_qq(cid: int) -> tuple[int, dict[str, Any]]:
        url = QQ101_DETAIL_URL.format(id=cid)
        text = http.get_text(url, cache_key=f'qq101_champ_{cid}.js')
        if not text:
            return cid, {'id': cid, 'patch': '', 'lanes': {}}
        try:
            return cid, parse_qq101_insights(cid, text, min_games=min_solo_games)
        except (ValueError, KeyError, TypeError):
            return cid, {'id': cid, 'patch': '', 'lanes': {}}

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for fut in as_completed([pool.submit(_one_qq, cid) for cid in target_ids]):
            cid, parsed = fut.result()
            if not patch and parsed.get('patch'):
                patch = str(parsed['patch'])
            qq_by_champ[cid] = parsed

    # 4. Fetch CommunityDragon v1/champions/{id}.json concurrently for comp tags.
    tags_by_champ: dict[int, dict[str, Any]] = {}

    def _one_cdragon(cid: int) -> tuple[int, dict[str, Any]]:
        url = CDRAGON_CHAMPION_URL.format(id=cid)
        text = http.get_text(url, cache_key=f'cdragon_champ_{cid}.json')
        doc = json.loads(text) if text else None
        return cid, classify_champion_tags(doc, champion_id=cid)

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for fut in as_completed([pool.submit(_one_cdragon, cid) for cid in target_ids]):
            cid, tags = fut.result()
            tags_by_champ[cid] = tags

    # 5. Determine (championId, lane) pairs to query on OP.GG for game_lengths curves.
    op_tasks: list[tuple[int, str]] = []
    seen_tasks: set[tuple[int, str]] = set()
    primary_lanes: dict[int, str] = {}

    for cid in target_ids:
        ov_lanes = (overview.get(cid) or {}).get('lanes') or {}
        cnt_lanes = (counter_champs.get(str(cid)) or {}).get('lanes') or {}
        qq_lanes = (qq_by_champ.get(cid) or {}).get('lanes') or {}

        role_scores: dict[str, float] = {}
        for ln, info in cnt_lanes.items():
            if ln in CANONICAL_LANES and isinstance(info, dict):
                role_scores[ln] = max(role_scores.get(ln, 0.0), float(info.get('roleRate') or 0.0))
        for ln, info in ov_lanes.items():
            if ln in CANONICAL_LANES and isinstance(info, dict):
                role_scores[ln] = max(role_scores.get(ln, 0.0), float(info.get('roleRate') or 0.0))
        if role_scores:
            primary_lanes[cid] = max(
                role_scores,
                key=lambda ln: (role_scores[ln], -CANONICAL_LANES.index(ln)),
            )

        candidate_lanes = set(ov_lanes) | set(cnt_lanes)
        if not candidate_lanes:
            candidate_lanes = set(qq_lanes) or {'middle'}
        for lane in sorted(candidate_lanes, key=lambda x: CANONICAL_LANES.index(x) if x in CANONICAL_LANES else 99):
            if lane in LANE_TO_OPGG and (cid, lane) not in seen_tasks:
                seen_tasks.add((cid, lane))
                op_tasks.append((cid, lane))

    op_curves: dict[tuple[int, str], dict[str, float]] = {}

    def _one_opgg(cid: int, lane: str) -> tuple[tuple[int, str], dict[str, float] | None]:
        op_pos = LANE_TO_OPGG[lane]
        url = OPGG_CHAMPION_LANE_URL.format(
            region=urllib.parse.quote(region),
            id=cid,
            position=op_pos,
        ) + query
        text = http.get_text(url, cache_key=f'opgg_{region}_{tier}_{cid}_{op_pos}_runes.json')
        if not text:
            return (cid, lane), None
        try:
            return (cid, lane), parse_opgg_game_lengths(json.loads(text))
        except (ValueError, KeyError, TypeError):
            return (cid, lane), None

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for fut in as_completed([pool.submit(_one_opgg, cid, lane) for cid, lane in op_tasks]):
            key, curve = fut.result()
            if curve:
                op_curves[key] = curve

    # 6. Fetch OP.GG all 5-lane synergies (TOP/JUNGLE/MID/ADC/SUPPORT) in a single pass.
    #    Extracts BOTH full 5-lane `allySynergies` AND bot-lane `botSynergies` with Bayesian shrinkage.
    adc_base_wrs: dict[int, float] = {}
    sup_base_wrs: dict[int, float] = {}
    lane_base_wrs: dict[tuple[int, str], float] = {}
    champ_base_wrs: dict[int, float] = {}
    synergy_tasks: list[tuple[int, str]] = []
    seen_syn_tasks: set[tuple[int, str]] = set()

    for cid, ov_entry in overview.items():
        ov_lanes = (ov_entry or {}).get('lanes') or {}
        base_wr = ov_entry.get('baseWinRate')
        if isinstance(base_wr, (int, float)):
            champ_base_wrs[cid] = float(base_wr)
        for ln, info in ov_lanes.items():
            if ln in CANONICAL_LANES and isinstance(info, dict):
                l_wr = info.get('winRate')
                if isinstance(l_wr, (int, float)):
                    lane_base_wrs[(cid, ln)] = float(l_wr)
        b_wr = (ov_lanes.get('bottom') or {}).get('winRate')
        u_wr = (ov_lanes.get('utility') or {}).get('winRate')
        if isinstance(b_wr, (int, float)):
            adc_base_wrs[cid] = float(b_wr)
        elif isinstance(base_wr, (int, float)):
            adc_base_wrs[cid] = float(base_wr)
        if isinstance(u_wr, (int, float)):
            sup_base_wrs[cid] = float(u_wr)
        elif isinstance(base_wr, (int, float)):
            sup_base_wrs[cid] = float(base_wr)

    for cid in target_ids:
        ov_lanes = (overview.get(cid) or {}).get('lanes') or {}
        cnt_lanes = (counter_champs.get(str(cid)) or {}).get('lanes') or {}
        for lane in CANONICAL_LANES:
            if (lane in ov_lanes or (not ov_lanes and lane in cnt_lanes)) and (cid, lane) not in seen_syn_tasks:
                seen_syn_tasks.add((cid, lane))
                synergy_tasks.append((cid, lane))

    raw_bot_synergy_rows: list[dict[str, Any]] = []
    raw_ally_synergy_rows: list[dict[str, Any]] = []

    def _one_synergy(cid: int, lane: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        op_pos = LANE_TO_OPGG[lane]
        url = OPGG_CHAMPION_SYNERGIES_URL.format(
            region=urllib.parse.quote(region),
            id=cid,
            position=op_pos,
        ) + query
        text = http.get_text(url, cache_key=f'opgg_{region}_{tier}_{cid}_{op_pos}_synergies.json')
        if not text:
            return [], []
        try:
            doc = json.loads(text)
            ally_rows = parse_opgg_ally_synergies(cid, lane, doc, min_games=min_synergy_games)
            bot_rows = (
                parse_opgg_bot_synergies(cid, lane, doc, min_games=min_synergy_games)
                if lane in ('bottom', 'utility') else []
            )
            return ally_rows, bot_rows
        except (ValueError, KeyError, TypeError):
            return [], []

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for fut in as_completed([pool.submit(_one_synergy, cid, lane) for cid, lane in synergy_tasks]):
            a_rows, b_rows = fut.result()
            raw_ally_synergy_rows.extend(a_rows)
            raw_bot_synergy_rows.extend(b_rows)

    bot_synergies = merge_bot_synergies(
        raw_bot_synergy_rows,
        adc_base_wrs,
        sup_base_wrs,
        min_games=min_synergy_games,
        source='opgg',
    )
    ally_synergies = merge_ally_synergies(
        raw_ally_synergy_rows,
        lane_base_wrs,
        champ_base_wrs=champ_base_wrs,
        min_games=min_synergy_games,
    )

    # 7. Merge QQ 101 + OP.GG curves + soloKills + CDragon comp tags for every champion.
    champions_merged: dict[int, dict[str, Any]] = {}
    for cid in target_ids:
        qq_lanes = (qq_by_champ.get(cid) or {}).get('lanes') or {}
        op_lanes_for_champ = {lane: curve for (c, lane), curve in op_curves.items() if c == cid}
        all_lanes = sorted(
            set(qq_lanes) | set(op_lanes_for_champ),
            key=lambda x: CANONICAL_LANES.index(x) if x in CANONICAL_LANES else 99,
        )
        lanes_out: dict[str, dict[str, Any]] = {}
        for lane in all_lanes:
            ql = qq_lanes.get(lane) or {}
            fused_curve = fuse_time_curves(ql.get('curve'), op_lanes_for_champ.get(lane))
            solo_kills = ql.get('soloKills') or {}
            if fused_curve or solo_kills:
                lane_obj: dict[str, Any] = {}
                if fused_curve:
                    lane_obj['curve'] = fused_curve
                if solo_kills:
                    lane_obj['soloKills'] = solo_kills
                lanes_out[lane] = lane_obj

        pref_lane = primary_lanes.get(cid)
        if pref_lane not in lanes_out and lanes_out:
            pref_lane = next(iter(lanes_out))
        champions_merged[cid] = {
            'id': cid,
            'primaryLane': pref_lane,
            'tags': tags_by_champ.get(cid) or {'damage': 'ad', 'frontline': False, 'engage': False},
            'lanes': lanes_out,
        }

    return build_insights_snapshot(
        champions_merged,
        item_prices=item_prices,
        bot_synergies=bot_synergies,
        ally_synergies=ally_synergies,
        ult_cooldowns=ult_cooldowns,
        item_ability_haste=item_ah,
        item_ultimate_haste=item_uh,
        item_summoner_haste=item_sh,
        patch=patch or str(counter_snap.get('patch') or ''),
    )


def refresh_stopwatch_tables_in_snapshot(
    snapshot_path: Path,
    *,
    spells_dir: Path | None = None,
    cache_dir: Path | None = None,
    force_icons: bool = False,
) -> tuple[dict[str, Any], dict[str, int]]:
    """Refresh `ultCooldowns`, item haste tables, itemPrices, and the 9 spell PNGs in an existing snapshot."""
    http = PoliteHttpFetcher(delay=0.04, cache_dir=cache_dir)
    doc = json.loads(Path(snapshot_path).read_text(encoding='utf-8'))
    items_text = http.get_text(CDRAGON_ITEMS_URL, cache_key='cdragon_items.json')
    items_doc = json.loads(items_text) if items_text else []
    if items_doc:
        prices = extract_item_prices(items_doc)
        if prices:
            doc['itemPrices'] = prices
        item_ah, item_uh, item_sh = extract_item_haste_tables(items_doc)
        doc['itemAbilityHaste'] = item_ah
        doc['itemUltimateHaste'] = item_uh
        doc['itemSummonerHaste'] = item_sh
    dd_ver = _fetch_ddragon_latest_version(http)
    ult_cds = _fetch_ult_cooldowns(http, dd_ver)
    if ult_cds:
        doc['ultCooldowns'] = apply_ult_cooldown_fallbacks(ult_cds)
    elif isinstance(doc.get('ultCooldowns'), dict):
        doc['ultCooldowns'] = apply_ult_cooldown_fallbacks(doc['ultCooldowns'])
    icon_stats = (
        sync_standard_spell_icons(spells_dir, dd_version=dd_ver, http=http, force=force_icons)
        if spells_dir is not None else {'downloaded': 0, 'skipped': 0, 'failed': 0}
    )
    return doc, icon_stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Sync offline dual-source ranked insights & item prices')
    parser.add_argument('--region', default=DEFAULT_OPGG_REGION, help='OP.GG region (default: kr)')
    parser.add_argument('--tier', default=DEFAULT_OPGG_TIER, help='OP.GG tier (default: emerald_plus)')
    parser.add_argument('--min-solo-games', type=int, default=10, help='Minimum matchup games for solo-kill rate')
    parser.add_argument('--min-synergy-games', type=int, default=BOT_SYNERGY_MIN_GAMES,
                        help='Minimum games for bot duo synergy pair (default: 30)')
    parser.add_argument('--workers', type=int, default=4, help='Polite concurrency cap (1..4)')
    parser.add_argument('--delay', type=float, default=0.06, help='Polite delay between HTTP requests')
    parser.add_argument('--cache-dir', type=Path, default=None, help='Resumable checkpoint cache directory')
    parser.add_argument('--champions', default='', help='Optional comma-separated champion ID subset')
    parser.add_argument('--out', type=Path, default=ROOT / 'mvp-src/data/ranked-insights-dual.json',
                        help='Output compact JSON path')
    parser.add_argument('--spells-dir', type=Path, default=ROOT / 'mvp-src/assets/spells',
                        help='Output directory for the 9 standard SR summoner spell 64x64 RGBA PNGs')
    parser.add_argument('--stopwatch-only', action='store_true',
                        help='Only refresh ultCooldowns, item haste tables, itemPrices, and 9 spell icons in-place')
    parser.add_argument('--force-icons', action='store_true', help='Re-download all 9 spell icons even if present')
    args = parser.parse_args(argv)

    if args.stopwatch_only and args.out.is_file():
        snapshot, icon_stats = refresh_stopwatch_tables_in_snapshot(
            args.out,
            spells_dir=args.spells_dir,
            cache_dir=args.cache_dir,
            force_icons=args.force_icons,
        )
        write_snapshot_atomic(args.out, snapshot)
        print(
            f"Refreshed stopwatch tables in {args.out}: "
            f"{len(snapshot.get('ultCooldowns') or {})} ultCooldowns, "
            f"{len(snapshot.get('itemAbilityHaste') or {})} AH items, "
            f"{len(snapshot.get('itemUltimateHaste') or {})} UH items, "
            f"{len(snapshot.get('itemSummonerHaste') or {})} SH items, "
            f"icons={icon_stats}, {args.out.stat().st_size / 1024:.1f} KB",
            flush=True,
        )
        return 0

    champ_ids = [int(p.strip()) for p in args.champions.split(',') if p.strip().isdigit()] or None
    snapshot = sync_ranked_insights(
        region=args.region,
        tier=args.tier,
        champion_ids=champ_ids,
        min_solo_games=args.min_solo_games,
        min_synergy_games=args.min_synergy_games,
        workers=args.workers,
        delay=args.delay,
        cache_dir=args.cache_dir,
    )
    write_snapshot_atomic(args.out, snapshot)
    icon_stats = sync_standard_spell_icons(args.spells_dir, force=args.force_icons)
    champs = snapshot['champions']
    curve_lanes = sum(
        1 for c in champs.values() for l in (c.get('lanes') or {}).values() if l.get('curve')
    )
    solo_pairs = sum(
        len(l.get('soloKills') or {}) for c in champs.values() for l in (c.get('lanes') or {}).values()
    )
    bot_syn_count = len(snapshot.get('botSynergies') or {})
    ally_syn_count = len(snapshot.get('allySynergies') or {})
    print(
        f"Wrote ranked insights snapshot: {len(champs)} champions, {curve_lanes} curves, "
        f"{solo_pairs} soloKill pairs, {bot_syn_count} botSynergies, {ally_syn_count} allySynergies, "
        f"{len(snapshot.get('itemPrices') or {})} item prices, "
        f"{len(snapshot.get('ultCooldowns') or {})} ultCooldowns, "
        f"spellIcons={icon_stats}, "
        f"{args.out.stat().st_size / 1024:.1f} KB -> {args.out}",
        flush=True,
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
