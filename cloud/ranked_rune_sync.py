"""Offline ranked recommended rune & standard perk icon sync builder.

Usage:
  python cloud/ranked_rune_sync.py --out mvp-src/data/ranked-runes-dual.json --sync-icons --icons-dir mvp-src/assets/perks

Features:
  - Dual-source extraction & fusion: OP.GG (KR Emerald+) x QQ 101 (CN)
  - Polite concurrency cap (1..4 workers), jittered pacing, exponential backoff on 429/5xx
  - Local resumable checkpoint cache (--cache-dir)
  - Official CommunityDragon standard rune & stat-shard PNG icon sync (--sync-icons),
    resized to crisp compact 64x64 RGBA PNGs.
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
from ranked_runes import (
    DEFAULT_MAX_PAGES,
    DEFAULT_STAT_SHARDS,
    PERK_TO_STYLE,
    build_dual_rune_snapshot,
    collect_referenced_perk_ids,
    fuse_lane_rune_pages,
    parse_opgg_runes,
    parse_qq101_runes,
)

OPGG_CHAMPION_LANE_URL = 'https://lol-api-champion.op.gg/api/{region}/champions/ranked/{id}/{position}'
CDRAGON_BASE = 'https://raw.communitydragon.org/latest/plugins/rcp-be-lol-game-data/global/default/'
CDRAGON_PERKS_URL = CDRAGON_BASE + 'v1/perks.json'
CDRAGON_PERKSTYLES_URL = CDRAGON_BASE + 'v1/perkstyles.json'

DEFAULT_ICON_SIZE = 64


def cdragon_icon_url(icon_path: str) -> str | None:
    if not isinstance(icon_path, str) or not icon_path.strip():
        return None
    marker = '/lol-game-data/assets/'
    lower = icon_path.lower()
    idx = lower.find(marker)
    if idx >= 0:
        rel = icon_path[idx + len(marker):].lstrip('/').lower()
    else:
        rel = icon_path.lstrip('/').lower()
    if not rel.endswith('.png'):
        return None
    return CDRAGON_BASE + rel


def fetch_cdragon_perk_catalog(fetcher: PoliteHttpFetcher) -> tuple[dict[int, str], dict[int, int], set[int]]:
    """Fetch CommunityDragon perks.json & perkstyles.json.

    Returns:
      - icon_urls: {perkId: full_https_png_url}
      - perk_to_style: {perkId: styleId}
      - active_perk_ids: set of all standard SR runes & stat shards in perkstyles.json
    """
    perks_raw = fetcher.get_text(CDRAGON_PERKS_URL, cache_key='cdragon_perks.json')
    styles_raw = fetcher.get_text(CDRAGON_PERKSTYLES_URL, cache_key='cdragon_perkstyles.json')
    icon_urls: dict[int, str] = {}
    perk_to_style: dict[int, int] = dict(PERK_TO_STYLE)
    active_ids: set[int] = set()

    if perks_raw:
        for entry in json.loads(perks_raw):
            if not isinstance(entry, dict):
                continue
            pid = entry.get('id')
            if isinstance(pid, int) and pid > 0:
                url = cdragon_icon_url(entry.get('iconPath') or '')
                if url:
                    icon_urls[pid] = url

    if styles_raw:
        doc = json.loads(styles_raw)
        for style in doc.get('styles') or ():
            if not isinstance(style, dict):
                continue
            sid = style.get('id')
            if isinstance(sid, int) and sid > 0:
                s_url = cdragon_icon_url(style.get('iconPath') or '')
                if s_url and sid not in icon_urls:
                    icon_urls[sid] = s_url
                for slot_idx, slot in enumerate(style.get('slots') or ()):
                    if not isinstance(slot, dict):
                        continue
                    for pid in slot.get('perks') or ():
                        if isinstance(pid, int) and pid > 0:
                            active_ids.add(pid)
                            # Slots 0..3 are Keystone + 3 minor rows; slots 4..6 are stat shards.
                            if slot_idx < 4:
                                perk_to_style[pid] = sid

    return icon_urls, perk_to_style, active_ids


def _fetch_bytes(fetcher: PoliteHttpFetcher, url: str) -> bytes | None:
    """Download binary bytes using fetcher's pacing and retry policy."""
    for attempt in range(fetcher.max_retries):
        fetcher._wait_slot()
        req = urllib.request.Request(
            url,
            headers={'User-Agent': 'Mozilla/5.0 HextechCheatSheet-RuneSync/1.0', 'Accept': 'image/png,*/*'},
            method='GET',
        )
        try:
            with fetcher._urlopen(req, timeout=fetcher.timeout) as resp:
                data = resp.read()
            if isinstance(data, (bytes, bytearray)) and data.startswith(b'\x89PNG\r\n\x1a\n'):
                return bytes(data)
            return None
        except Exception as err:
            if attempt + 1 < fetcher.max_retries:
                fetcher._sleep(0.8 * (2 ** attempt))
                continue
            print(f'[warn] icon download failed ({url}): {err}', file=sys.stderr)
            return None
    return None


def resize_perk_png(raw_png: bytes, size: int = DEFAULT_ICON_SIZE) -> bytes:
    """Normalize a perk PNG to compact crisp `size x size` RGBA PNG."""
    with Image.open(io.BytesIO(raw_png)) as src:
        rgba = src.convert('RGBA')
        if rgba.size == (size, size):
            out_img = rgba
        elif rgba.width == rgba.height:
            out_img = rgba.resize((size, size), Image.Resampling.LANCZOS)
        else:
            canvas = Image.new('RGBA', (size, size), (0, 0, 0, 0))
            scale = min(size / max(1, rgba.width), size / max(1, rgba.height))
            nw = max(1, round(rgba.width * scale))
            nh = max(1, round(rgba.height * scale))
            resized = rgba.resize((nw, nh), Image.Resampling.LANCZOS)
            canvas.alpha_composite(resized, ((size - nw) // 2, (size - nh) // 2))
            out_img = canvas
    buf = io.BytesIO()
    out_img.save(buf, format='PNG', optimize=True)
    return buf.getvalue()


def sync_perk_icons(
    perk_ids: set[int],
    icon_urls: dict[int, str],
    out_dir: Path,
    fetcher: PoliteHttpFetcher,
    *,
    size: int = DEFAULT_ICON_SIZE,
    workers: int = 4,
    force: bool = False,
) -> dict[str, Any]:
    """Download and optimize PNG icons for all requested perk IDs into `out_dir/{perkId}.png`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    to_fetch: list[tuple[int, str, Path]] = []
    skipped = 0
    missing_url: list[int] = []

    for pid in sorted(perk_ids):
        target = out_dir / f'{pid}.png'
        if not force and target.is_file():
            try:
                head = target.read_bytes()[:8]
                if head == b'\x89PNG\r\n\x1a\n':
                    skipped += 1
                    continue
            except OSError:
                pass
        url = icon_urls.get(pid)
        if not url:
            missing_url.append(pid)
            continue
        to_fetch.append((pid, url, target))

    downloaded = 0
    failed: list[int] = []
    max_workers = max(1, min(workers, 4))

    def _one(item: tuple[int, str, Path]) -> tuple[int, bool]:
        pid, url, target = item
        raw = _fetch_bytes(fetcher, url)
        if not raw:
            return pid, False
        try:
            compact = resize_perk_png(raw, size=size)
            tmp = target.with_suffix('.png.part')
            tmp.write_bytes(compact)
            tmp.replace(target)
            return pid, True
        except Exception:
            return pid, False

    if to_fetch:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = [pool.submit(_one, item) for item in to_fetch]
            for fut in as_completed(futures):
                pid, ok = fut.result()
                if ok:
                    downloaded += 1
                else:
                    failed.append(pid)

    total_bytes = sum(p.stat().st_size for p in out_dir.glob('*.png') if p.is_file())
    return {
        'requested': len(perk_ids),
        'downloaded': downloaded,
        'skipped': skipped,
        'missingUrl': sorted(missing_url),
        'failed': sorted(failed),
        'totalFiles': len(list(out_dir.glob('*.png'))),
        'totalBytes': total_bytes,
    }


def sync_ranked_runes(
    *,
    region: str = DEFAULT_OPGG_REGION,
    tier: str = DEFAULT_OPGG_TIER,
    champion_ids: list[int] | None = None,
    max_pages: int = DEFAULT_MAX_PAGES,
    workers: int = 4,
    delay: float = 0.12,
    cache_dir: Path | None = None,
    fetcher: PoliteHttpFetcher | None = None,
    perk_to_style: dict[int, int] | None = None,
) -> dict[str, Any]:
    """Sync dual-source (OP.GG x QQ 101) recommended ranked runes for all 173 champions."""
    http = fetcher or PoliteHttpFetcher(delay=delay, cache_dir=cache_dir)
    max_workers = max(1, min(workers, 4))
    query = f'?tier={urllib.parse.quote(tier)}' if tier else ''

    # 1. Fetch OP.GG ranked overview to know active lanes & patch.
    overview_url = OPGG_RANKED_URL.format(region=urllib.parse.quote(region)) + query
    overview_text = http.get_text(overview_url, cache_key=f'opgg_{region}_{tier}_overview.json')
    overview: dict[int, dict[str, Any]] = {}
    patch = ''
    if overview_text:
        overview_doc = json.loads(overview_text)
        patch = str((overview_doc.get('meta') or {}).get('version') or '')
        overview = parse_opgg_ranked_overview(overview_doc)

    # 2. Collect full champion roster (counter snapshot + OP.GG + QQ 101).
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
        raise RuntimeError('No champion IDs available for ranked rune sync')

    # 3. Fetch QQ 101 champDetail_{id}.js concurrently (1 request per champion).
    qq_by_champ: dict[int, dict[str, list[dict[str, Any]]]] = {}

    def _one_qq(cid: int) -> tuple[int, dict[str, Any]]:
        url = QQ101_DETAIL_URL.format(id=cid)
        text = http.get_text(url, cache_key=f'qq101_champ_{cid}.js')
        if not text:
            return cid, {'patch': '', 'lanes': {}}
        try:
            return cid, parse_qq101_runes(text, perk_to_style=perk_to_style)
        except (ValueError, KeyError, TypeError):
            return cid, {'patch': '', 'lanes': {}}

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for fut in as_completed([pool.submit(_one_qq, cid) for cid in target_ids]):
            cid, parsed = fut.result()
            if not patch and parsed.get('patch'):
                patch = str(parsed['patch'])
            qq_by_champ[cid] = parsed.get('lanes') or {}

    # 4. Determine all valid (championId, lane) pairs to query on OP.GG.
    op_tasks: list[tuple[int, str]] = []
    seen_tasks: set[tuple[int, str]] = set()
    primary_lanes: dict[int, str] = {}

    for cid in target_ids:
        ov_lanes = (overview.get(cid) or {}).get('lanes') or {}
        cnt_lanes = (counter_champs.get(str(cid)) or {}).get('lanes') or {}
        qq_lanes = qq_by_champ.get(cid) or {}

        # Pick primary lane from counter snapshot / OP.GG role rates.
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

    # 5. Fetch OP.GG per-(champion, lane) rune builds concurrently.
    op_by_champ_lane: dict[tuple[int, str], list[dict[str, Any]]] = {}

    def _one_opgg(cid: int, lane: str) -> tuple[tuple[int, str], list[dict[str, Any]]]:
        op_pos = LANE_TO_OPGG[lane]
        url = OPGG_CHAMPION_LANE_URL.format(
            region=urllib.parse.quote(region),
            id=cid,
            position=op_pos,
        ) + query
        text = http.get_text(url, cache_key=f'opgg_{region}_{tier}_{cid}_{op_pos}_runes.json')
        if not text:
            return (cid, lane), []
        try:
            return (cid, lane), parse_opgg_runes(json.loads(text), perk_to_style=perk_to_style)
        except (ValueError, KeyError, TypeError):
            return (cid, lane), []

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for fut in as_completed([pool.submit(_one_opgg, cid, lane) for cid, lane in op_tasks]):
            key, pages = fut.result()
            if pages:
                op_by_champ_lane[key] = pages

    # 6. Fuse per-(champion, lane) across OP.GG and QQ 101.
    champions_fused: dict[int, dict[str, list[dict[str, Any]]]] = {}
    for cid in target_ids:
        qq_lanes = qq_by_champ.get(cid) or {}
        op_lanes_for_champ = {lane: pages for (c, lane), pages in op_by_champ_lane.items() if c == cid}
        all_lanes = sorted(
            set(qq_lanes) | set(op_lanes_for_champ),
            key=lambda x: CANONICAL_LANES.index(x) if x in CANONICAL_LANES else 99,
        )
        # Champion-level fallback shards from highest-play complete page across all lanes.
        champ_fallback = DEFAULT_STAT_SHARDS
        best_g = -1
        for pages in (*op_lanes_for_champ.values(), *qq_lanes.values()):
            for p in pages:
                sh = p.get('statShards') or []
                if len(sh) == 3 and p.get('games', 0) > best_g:
                    best_g = int(p.get('games', 0))
                    champ_fallback = (int(sh[0]), int(sh[1]), int(sh[2]))

        fused_lanes: dict[str, list[dict[str, Any]]] = {}
        for lane in all_lanes:
            pages = fuse_lane_rune_pages(
                qq_lanes.get(lane) or [],
                op_lanes_for_champ.get(lane) or [],
                max_pages=max_pages,
                fallback_shards=champ_fallback,
            )
            if pages:
                fused_lanes[lane] = pages
        if fused_lanes:
            champions_fused[cid] = fused_lanes

    return build_dual_rune_snapshot(
        champions_fused,
        primary_lanes=primary_lanes,
        patch=patch or str(counter_snap.get('patch') or ''),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Sync offline ranked recommended runes and standard perk icons')
    parser.add_argument('--region', default=DEFAULT_OPGG_REGION, help='OP.GG region (default: kr)')
    parser.add_argument('--tier', default=DEFAULT_OPGG_TIER, help='OP.GG tier (default: emerald_plus)')
    parser.add_argument('--max-pages', type=int, default=DEFAULT_MAX_PAGES, help='Max rune pages per (champ, lane)')
    parser.add_argument('--workers', type=int, default=4, help='Polite concurrency cap (1..4)')
    parser.add_argument('--delay', type=float, default=0.10, help='Polite delay between HTTP requests')
    parser.add_argument('--cache-dir', type=Path, default=None, help='Resumable checkpoint cache directory')
    parser.add_argument('--champions', default='', help='Optional comma-separated champion ID subset')
    parser.add_argument('--out', type=Path, default=ROOT / 'mvp-src/data/ranked-runes-dual.json',
                        help='Output compact JSON path')
    parser.add_argument('--sync-icons', action='store_true',
                        help='Also download standard rune & stat-shard PNG icons from CommunityDragon')
    parser.add_argument('--icons-dir', type=Path, default=ROOT / 'mvp-src/assets/perks',
                        help='Output directory for perk PNG icons')
    parser.add_argument('--icon-size', type=int, default=DEFAULT_ICON_SIZE,
                        help='Target square PNG dimension (default: 64)')
    parser.add_argument('--icons-only', action='store_true',
                        help='Skip rune JSON sync and only sync icons from existing --out snapshot')
    args = parser.parse_args(argv)

    fetcher = PoliteHttpFetcher(delay=args.delay, cache_dir=args.cache_dir)
    icon_urls, perk_to_style, active_ids = fetch_cdragon_perk_catalog(fetcher)

    if args.icons_only:
        snapshot = json.loads(args.out.read_text(encoding='utf-8'))
    else:
        champ_ids = [int(p.strip()) for p in args.champions.split(',') if p.strip().isdigit()] or None
        snapshot = sync_ranked_runes(
            region=args.region,
            tier=args.tier,
            champion_ids=champ_ids,
            max_pages=args.max_pages,
            workers=args.workers,
            delay=args.delay,
            cache_dir=args.cache_dir,
            fetcher=fetcher,
            perk_to_style=perk_to_style,
        )
        write_snapshot_atomic(args.out, snapshot)
        lane_total = sum(len(c.get('lanes') or {}) for c in snapshot['champions'].values())
        page_total = sum(
            len(l.get('pages') or [])
            for c in snapshot['champions'].values()
            for l in (c.get('lanes') or {}).values()
        )
        print(
            f"Wrote ranked rune snapshot: {len(snapshot['champions'])} champions, "
            f"{lane_total} (champ,lane) pairs, {page_total} pages, "
            f"{args.out.stat().st_size / 1024:.1f} KB -> {args.out}",
            flush=True,
        )

    if args.sync_icons or args.icons_only:
        needed_ids = collect_referenced_perk_ids(snapshot) | active_ids
        stats = sync_perk_icons(
            needed_ids,
            icon_urls,
            args.icons_dir,
            fetcher,
            size=args.icon_size,
            workers=args.workers,
        )
        print(
            f"Synced perk icons: {stats['totalFiles']} PNGs "
            f"({stats['totalBytes'] / 1024:.1f} KB), downloaded={stats['downloaded']}, "
            f"skipped={stats['skipped']}, missingUrl={stats['missingUrl']}, failed={stats['failed']}",
            flush=True,
        )
        if stats['failed']:
            return 1

    return 0


if __name__ == '__main__':
    raise SystemExit(main())
