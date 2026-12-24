"""Offline ranked counter snapshot builder supporting qq101, opgg, and dual cross-validation.

Usage:
  python cloud/ranked_counter_sync.py --source dual --out data/ranked-counters-dual.json
  python cloud/ranked_counter_sync.py --source qq101 --out data/ranked-counters-qq101.json
  python cloud/ranked_counter_sync.py --source opgg --region kr --tier emerald_plus --out data/ranked-counters-opgg.json

Features:
  - Polite concurrency limit (--workers, default 4) and jittered delay (--delay)
  - Exponential backoff on HTTP 429 / 5xx
  - Local resumable checkpoint cache (--cache-dir) so interrupted full syncs resume cleanly
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path if p) and str(ROOT / 'src') not in sys.path:
    sys.path.append(str(ROOT / 'src'))

from ranked_counter_data import (
    DEFAULT_MIN_GAMES,
    DEFAULT_OPGG_REGION,
    DEFAULT_OPGG_TIER,
    DEFAULT_SOURCE,
    DEFAULT_TOP_K,
    LANE_TO_OPGG,
    VALID_SOURCES,
    build_opgg_snapshot,
    build_qq101_snapshot,
    fuse_dual_snapshots,
    parse_opgg_counters_response,
    parse_opgg_ranked_overview,
    parse_qq101_champion,
)

QQ101_CHAMPION_LIST_URL = 'https://game.gtimg.cn/images/lol/act/img/js/heroList/hero_list.js'
QQ101_DETAIL_URL = 'https://lol.qq.com/act/lbp/common/guides/champDetail/champDetail_{id}.js'
OPGG_RANKED_URL = 'https://lol-api-champion.op.gg/api/{region}/champions/ranked'
OPGG_COUNTERS_URL = 'https://lol-api-champion.op.gg/api/{region}/champions/ranked/{id}/{position}/counters'

USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) HextechCheatSheet-CounterSync/1.0'


class PoliteHttpFetcher:
    """Rate-limited HTTPS GET fetcher with exponential backoff and local checkpoint cache."""

    def __init__(
        self,
        *,
        delay: float = 0.15,
        jitter: float = 0.08,
        timeout: float = 15.0,
        max_retries: int = 3,
        cache_dir: Path | None = None,
        cache_ttl: float = 12 * 3600,
        urlopen: Callable[..., Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.delay = max(0.0, float(delay))
        self.jitter = max(0.0, float(jitter))
        self.timeout = float(timeout)
        self.max_retries = max(1, int(max_retries))
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.cache_ttl = float(cache_ttl)
        self._urlopen = urlopen or urllib.request.urlopen
        self._sleep = sleep
        self._rate_lock = threading.Lock()
        self._next_allowed = 0.0

    def _cache_path(self, cache_key: str) -> Path | None:
        if self.cache_dir is None:
            return None
        safe = ''.join(ch if ch.isalnum() or ch in ('-', '_', '.') else '_' for ch in cache_key)
        return self.cache_dir / safe

    def _read_cache(self, cache_key: str) -> str | None:
        path = self._cache_path(cache_key)
        if path is None or not path.is_file():
            return None
        try:
            age = time.time() - path.stat().st_mtime
            if self.cache_ttl > 0 and age > self.cache_ttl:
                return None
            return path.read_text(encoding='utf-8')
        except OSError:
            return None

    def _write_cache(self, cache_key: str, text: str) -> None:
        path = self._cache_path(cache_key)
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + '.part')
            tmp.write_text(text, encoding='utf-8')
            tmp.replace(path)
        except OSError:
            pass

    def _wait_slot(self) -> None:
        if self.delay <= 0 and self.jitter <= 0:
            return
        with self._rate_lock:
            now = time.monotonic()
            wait = max(0.0, self._next_allowed - now)
            step = self.delay + (random.uniform(0.0, self.jitter) if self.jitter > 0 else 0.0)
            self._next_allowed = max(now, self._next_allowed) + step
        if wait > 0:
            self._sleep(wait)

    def get_text(self, url: str, *, cache_key: str | None = None) -> str | None:
        if cache_key:
            cached = self._read_cache(cache_key)
            if cached is not None:
                return cached
        last_error: Exception | None = None
        for attempt in range(self.max_retries):
            self._wait_slot()
            req = urllib.request.Request(
                url,
                headers={
                    'User-Agent': USER_AGENT,
                    'Accept': 'application/json, text/javascript, */*;q=0.8',
                },
                method='GET',
            )
            try:
                with self._urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read()
                text = raw.decode('utf-8', errors='replace') if isinstance(raw, (bytes, bytearray)) else str(raw)
                if cache_key:
                    self._write_cache(cache_key, text)
                return text
            except urllib.error.HTTPError as err:
                last_error = err
                if err.code in (403, 404):
                    return None
                if err.code in (429, 500, 502, 503, 504) and attempt + 1 < self.max_retries:
                    backoff = (1.2 * (2 ** attempt)) + random.uniform(0.05, 0.35)
                    self._sleep(backoff)
                    continue
                break
            except (OSError, TimeoutError, ValueError) as err:
                last_error = err
                if attempt + 1 < self.max_retries:
                    backoff = (0.8 * (2 ** attempt)) + random.uniform(0.05, 0.25)
                    self._sleep(backoff)
                    continue
                break
        if last_error is not None:
            print(f'[warn] fetch failed ({url}): {last_error}', file=sys.stderr)
        return None


def fetch_qq101_champion_ids(fetcher: PoliteHttpFetcher) -> list[int]:
    text = fetcher.get_text(QQ101_CHAMPION_LIST_URL, cache_key='qq101_hero_list.json')
    if not text:
        return []
    doc = json.loads(text)
    heroes = doc.get('hero') if isinstance(doc, dict) else None
    if not isinstance(heroes, list):
        return []
    ids: list[int] = []
    for item in heroes:
        if isinstance(item, dict) and str(item.get('heroId', '')).isdigit():
            cid = int(item['heroId'])
            if cid > 0:
                ids.append(cid)
    return sorted(set(ids))


def sync_qq101(
    fetcher: PoliteHttpFetcher,
    *,
    champion_ids: list[int] | None = None,
    min_games: int = DEFAULT_MIN_GAMES,
    top_k: int | None = DEFAULT_TOP_K,
    workers: int = 4,
) -> dict[str, Any]:
    ids = sorted(set(champion_ids)) if champion_ids else fetch_qq101_champion_ids(fetcher)
    if not ids:
        raise RuntimeError('No champion IDs available for qq101 sync')

    parsed: dict[int, dict[str, Any]] = {}
    max_workers = max(1, min(workers, 4))

    def _one(cid: int) -> tuple[int, dict[str, Any] | None]:
        url = QQ101_DETAIL_URL.format(id=cid)
        text = fetcher.get_text(url, cache_key=f'qq101_champ_{cid}.js')
        if not text:
            return cid, None
        try:
            return cid, parse_qq101_champion(cid, text)
        except (ValueError, KeyError, TypeError):
            return cid, None

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(_one, cid) for cid in ids]
        for fut in as_completed(futures):
            cid, data = fut.result()
            if data is not None:
                parsed[cid] = data

    return build_qq101_snapshot(parsed, min_games=min_games, top_k=top_k)


def sync_opgg(
    fetcher: PoliteHttpFetcher,
    *,
    region: str = DEFAULT_OPGG_REGION,
    tier: str = DEFAULT_OPGG_TIER,
    champion_ids: list[int] | None = None,
    min_games: int = DEFAULT_MIN_GAMES,
    top_k: int | None = DEFAULT_TOP_K,
    workers: int = 4,
) -> dict[str, Any]:
    query = f'?tier={urllib.parse.quote(tier)}' if tier else ''
    overview_url = OPGG_RANKED_URL.format(region=urllib.parse.quote(region)) + query
    overview_text = fetcher.get_text(overview_url, cache_key=f'opgg_{region}_{tier}_overview.json')
    if not overview_text:
        raise RuntimeError(f'Failed to fetch OP.GG ranked overview ({overview_url})')
    overview = parse_opgg_ranked_overview(json.loads(overview_text))

    target_ids = sorted(set(champion_ids)) if champion_ids else sorted(overview)
    tasks: list[tuple[int, str]] = []
    for cid in target_ids:
        entry = overview.get(cid)
        if not entry:
            continue
        for lane in entry.get('lanes') or ():
            if lane in LANE_TO_OPGG:
                tasks.append((cid, lane))

    counters_by_champ_lane: dict[tuple[int, str], list[dict[str, Any]]] = {}
    max_workers = max(1, min(workers, 4))

    def _one(cid: int, lane: str) -> tuple[tuple[int, str], list[dict[str, Any]]]:
        op_pos = LANE_TO_OPGG[lane]
        url = OPGG_COUNTERS_URL.format(
            region=urllib.parse.quote(region),
            id=cid,
            position=op_pos,
        ) + query
        text = fetcher.get_text(url, cache_key=f'opgg_{region}_{tier}_{cid}_{op_pos}_counters.json')
        if not text:
            return (cid, lane), []
        try:
            return (cid, lane), parse_opgg_counters_response(cid, json.loads(text))
        except (ValueError, KeyError, TypeError):
            return (cid, lane), []

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(_one, cid, lane) for cid, lane in tasks]
        for fut in as_completed(futures):
            key, rows = fut.result()
            if rows:
                counters_by_champ_lane[key] = rows

    # Filter overview to target_ids if a subset was explicitly requested.
    if champion_ids:
        subset_set = set(target_ids)
        filtered_overview = {cid: row for cid, row in overview.items() if cid in subset_set}
    else:
        filtered_overview = overview

    return build_opgg_snapshot(
        filtered_overview,
        counters_by_champ_lane,
        region=region,
        tier=tier,
        min_games=min_games,
        top_k=top_k,
    )


def sync_snapshot(
    source: str = DEFAULT_SOURCE,
    *,
    region: str = DEFAULT_OPGG_REGION,
    tier: str = DEFAULT_OPGG_TIER,
    champion_ids: list[int] | None = None,
    min_games: int = DEFAULT_MIN_GAMES,
    top_k: int = DEFAULT_TOP_K,
    workers: int = 4,
    delay: float = 0.15,
    cache_dir: Path | None = None,
    fetcher: PoliteHttpFetcher | None = None,
) -> dict[str, Any]:
    if source not in VALID_SOURCES:
        raise ValueError(f'Unsupported --source: {source!r} (expected one of {VALID_SOURCES})')
    http = fetcher or PoliteHttpFetcher(delay=delay, cache_dir=cache_dir)
    if source == 'qq101':
        return sync_qq101(http, champion_ids=champion_ids, min_games=min_games, top_k=top_k, workers=workers)
    if source == 'opgg':
        return sync_opgg(http, region=region, tier=tier, champion_ids=champion_ids,
                         min_games=min_games, top_k=top_k, workers=workers)
    # Dual cross-validation: qq101 (CN) x opgg (KR Emerald+).
    # B4: Keep full un-truncated matchup lists per source before fusion so directional
    # conflicts (positive in one source, negative in the other) are never dropped prematurely.
    opgg_snap = sync_opgg(http, region=region, tier=tier, champion_ids=champion_ids,
                          min_games=min_games, top_k=None, workers=workers)
    ids = champion_ids
    if not ids:
        ids = sorted({int(k) for k in opgg_snap.get('champions') or ()} | set(fetch_qq101_champion_ids(http)))
    qq_snap = sync_qq101(http, champion_ids=ids, min_games=min_games, top_k=None, workers=workers)
    return fuse_dual_snapshots(qq_snap, opgg_snap, top_k=top_k)


def write_snapshot_atomic(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.part')
    tmp.write_text(json.dumps(doc, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    tmp.replace(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Sync offline ranked counter snapshot (dual / qq101 / opgg)')
    parser.add_argument('--source', choices=VALID_SOURCES, default=DEFAULT_SOURCE,
                        help='Data source adapter (default: dual = qq101 x opgg KR Emerald+)')
    parser.add_argument('--region', default=DEFAULT_OPGG_REGION, help='OP.GG region (default: kr)')
    parser.add_argument('--tier', default=DEFAULT_OPGG_TIER, help='OP.GG tier (default: emerald_plus)')
    parser.add_argument('--min-games', type=int, default=DEFAULT_MIN_GAMES, help='Minimum matchup games threshold')
    parser.add_argument('--top-k', type=int, default=DEFAULT_TOP_K, help='Max counters retained per (champion, lane)')
    parser.add_argument('--workers', type=int, default=4, help='Concurrent HTTP worker limit (1..4)')
    parser.add_argument('--delay', type=float, default=0.15, help='Polite delay between requests in seconds')
    parser.add_argument('--cache-dir', type=Path, default=None, help='Optional checkpoint cache directory')
    parser.add_argument('--champions', default='', help='Comma-separated champion IDs subset (for quick testing)')
    parser.add_argument('--out', type=Path, required=True, help='Output JSON path')
    args = parser.parse_args(argv)

    champ_ids = [int(part.strip()) for part in args.champions.split(',') if part.strip().isdigit()] or None
    snapshot = sync_snapshot(
        source=args.source,
        region=args.region,
        tier=args.tier,
        champion_ids=champ_ids,
        min_games=args.min_games,
        top_k=args.top_k,
        workers=args.workers,
        delay=args.delay,
        cache_dir=args.cache_dir,
    )
    write_snapshot_atomic(args.out, snapshot)
    print(f"Wrote {args.source} counter snapshot: {len(snapshot['champions'])} champions -> {args.out}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
