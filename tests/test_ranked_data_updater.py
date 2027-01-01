"""Offline unit tests for Route 2 local incremental ranked data auto-updater (`src/ranked_data_updater.py`).

Covers:
  - Lightweight 1-2 request remote version probe & zero-extra-traffic skip when up to date
  - Three-in-one shared single-pass fetch (champDetail fetched at most once per champion)
  - True incremental perk & hero icon backfill (skips existing PNGs, downloads only missing IDs)
  - Mid-match instant pause & idle resume using resumable checkpoint cache
  - Strict validation gate (`validate_ranked_bundle`) rejecting <150 champs / bad runes / <300 items
  - Hot-reload cache invalidation without restarting process
  - OP.GG unreachable graceful degradation to QQ 101 + same-version dual-source protection
  - `RankedAutoUpdateScheduler` match-pause & WPF command coordination
  - `build_standalone.py` whitelist & zero `cloud/` runtime import check
"""
from __future__ import annotations

import ast
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.append(str(ROOT / 'src'))
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))

import build_standalone
import ranked_counter_data as rcd
import ranked_data_updater as rdu
import ranked_insights as ri
import ranked_runes as rr


def _make_png_bytes(size: tuple[int, int] = (96, 96), color=(180, 140, 60, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new('RGBA', size, color).save(buf, format='PNG')
    return buf.getvalue()


class _FakeResponse:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _sample_qq101_js(cid: int, *, patch: str = '16.25', stat_date: str = '20260420', lane: str = 'top') -> str:
    opp = 10 if cid != 10 else 122
    obj = {
        'gameVer': patch,
        'dtstatdate': stat_date,
        'list': {
            'championLane': {
                lane: {
                    'gameversion': patch,
                    'dtstatdate': stat_date,
                    'lanewinrate': '5080',
                    'lanrate': '9000',
                    'lanshowrate': '500',
                    'winrate_flow_playtime': json.dumps({'0-25': '5200', '25-35': '5050', '35+': '4900'}),
                    'perkdetail': json.dumps({
                        'g1': {
                            'p1': {
                                'perk': '8010&9111&9104&8299&8444&8451&5005&5008&5001',
                                'igamecnt': '1500',
                                'wincnt': '780',
                            }
                        }
                    }),
                }
            },
            'championFight': {
                lane: {
                    'hard': [
                        {
                            'championid1': str(cid),
                            'championid2': str(opp),
                            'winrate': '4820',
                            'ikillrate': '5650',
                            'igamecnt': '420',
                        }
                    ]
                }
            },
        },
    }
    return f'var CHAMPION_DETAIL_{cid} = {json.dumps(obj)}; /* |xGv00|test */'


def _build_mock_universe(
    champ_ids: list[int],
    *,
    patch: str = '16.25',
    stat_date: str = '20260420',
    opgg_ok: bool = True,
    new_perk_id: int = 8999,
    item_count: int = 320,
) -> tuple[dict[str, bytes], list[str], callable]:
    """Construct a complete deterministic mock HTTP universe for QQ 101 + OP.GG + CommunityDragon."""
    routes: dict[str, bytes] = {}
    calls: list[str] = []
    lock = threading.Lock()

    # Hero list
    routes[rdu.QQ101_CHAMPION_LIST_URL] = json.dumps({
        'hero': [{'heroId': str(cid), 'name': f'Hero{cid}'} for cid in champ_ids],
    }).encode('utf-8')

    # QQ 101 per-champion JS
    for cid in champ_ids:
        lane = 'bottom' if cid == 222 else ('utility' if cid == 201 else 'top')
        routes[rdu.QQ101_DETAIL_URL.format(id=cid)] = _sample_qq101_js(
            cid, patch=patch, stat_date=stat_date, lane=lane,
        ).encode('utf-8')

    # OP.GG overview + per-(cid, lane) detail + counters + bot synergies
    if opgg_ok:
        ov_data = []
        for cid in champ_ids:
            pos_name = 'ADC' if cid == 222 else ('SUPPORT' if cid == 201 else 'TOP')
            ov_data.append({
                'id': cid,
                'average_stats': {'win_rate': 0.505},
                'positions': [{
                    'name': pos_name,
                    'stats': {'win_rate': 0.508, 'role_rate': 0.92, 'pick_rate': 0.05, 'play': 3000},
                }],
            })
        ov_url = rdu.OPGG_RANKED_URL.format(region='kr') + '?tier=emerald_plus'
        routes[ov_url] = json.dumps({'meta': {'version': patch}, 'data': ov_data}).encode('utf-8')

        for cid in champ_ids:
            op_pos = 'adc' if cid == 222 else ('support' if cid == 201 else 'top')
            opp = 10 if cid != 10 else 122
            detail_url = rdu.OPGG_CHAMPION_LANE_URL.format(region='kr', id=cid, position=op_pos) + '?tier=emerald_plus'
            routes[detail_url] = json.dumps({
                'data': {
                    'runes': [{
                        'primary_page_id': 8000,
                        'secondary_page_id': 8400,
                        'primary_rune_ids': [8010, 9111, 9104, 8299],
                        'secondary_rune_ids': [8444, new_perk_id],
                        'stat_mod_ids': [5005, 5008, 5001],
                        'play': 2000,
                        'win': 1040,
                    }],
                    'game_lengths': [
                        {'game_length': 20, 'rate': 0.515},
                        {'game_length': 30, 'rate': 0.502},
                        {'game_length': 38, 'rate': 0.491},
                    ],
                }
            }).encode('utf-8')
            cnt_url = rdu.OPGG_COUNTERS_URL.format(region='kr', id=cid, position=op_pos) + '?tier=emerald_plus'
            routes[cnt_url] = json.dumps({
                'data': [{'champion_id': opp, 'play': 400, 'win': 190}],
            }).encode('utf-8')
            syn_url = rdu.OPGG_SYNERGIES_URL.format(region='kr', id=cid, position=op_pos) + '?tier=emerald_plus'
            if op_pos in ('adc', 'support'):
                partner = 201 if op_pos == 'adc' else 222
                partner_pos = 'SUPPORT' if op_pos == 'adc' else 'ADC'
            else:
                partner = 222
                partner_pos = 'ADC'
            routes[syn_url] = json.dumps({
                'data': [
                    {
                        'champion_id': cid,
                        'position': op_pos.upper(),
                        'synergy_champion_id': partner,
                        'synergy_position': partner_pos,
                        'play': 120,
                        'win': 70,
                    },
                    {
                        'champion_id': cid,
                        'position': op_pos.upper(),
                        'synergy_champion_id': 99,
                        'synergy_position': 'ALL',
                        'play': 500,
                        'win': 260,
                    },
                ],
            }).encode('utf-8')

    # CommunityDragon static items, perks, perkstyles, champion tags, icons
    routes[rdu.CDRAGON_ITEMS_URL] = json.dumps([
        {'id': 1000 + i, 'priceTotal': 300 + (i % 10) * 100} for i in range(1, item_count + 1)
    ]).encode('utf-8')
    perk_png = _make_png_bytes((128, 128), (60, 190, 180, 255))
    hero_png = _make_png_bytes((64, 64), (200, 155, 60, 255))
    perk_entries = [
        {'id': pid, 'iconPath': f'/lol-game-data/assets/v1/perk-images/{pid}.png'}
        for pid in (8010, 9111, 9104, 8299, 8444, 8451, new_perk_id, 5005, 5008, 5001)
    ]
    routes[rdu.CDRAGON_PERKS_URL] = json.dumps(perk_entries).encode('utf-8')
    routes[rdu.CDRAGON_PERKSTYLES_URL] = json.dumps({
        'styles': [{'id': 8400, 'slots': [{'perks': [8444, 8451, new_perk_id]}]}]
    }).encode('utf-8')
    for entry in perk_entries:
        url = rdu._cdragon_icon_url(entry['iconPath'])
        assert url
        routes[url] = perk_png
    for cid in champ_ids:
        routes[rdu.CDRAGON_CHAMPION_URL.format(id=cid)] = json.dumps({
            'id': cid,
            'roles': ['fighter'],
            'tacticalInfo': {'damageType': 'kPhysical', 'attackType': 'melee'},
            'playstyleInfo': {'durability': 2, 'crowdControl': 1},
            'championTagInfo': {},
        }).encode('utf-8')
        routes[rdu.CDRAGON_CHAMPION_ICON_URL.format(id=cid)] = hero_png

    def _urlopen(req, timeout=10.0):
        url = req.full_url if hasattr(req, 'full_url') else str(req)
        with lock:
            calls.append(url)
        if not opgg_ok and 'op.gg' in url:
            raise TimeoutError('OP.GG timed out')
        if url not in routes:
            raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
        return _FakeResponse(routes[url])

    return routes, calls, _urlopen


def _write_existing_hot_bundle(
    probe: Path,
    *,
    patch: str = '16.24',
    generated_at: str = '2026-04-18T10:00:00Z',
    qq101_date: str = '20260418',
    champ_count: int = 155,
    degraded_source: str | None = None,
) -> None:
    data_dir = probe / 'ranked-data'
    data_dir.mkdir(parents=True, exist_ok=True)
    active_ptr = data_dir / 'active.json'
    if active_ptr.exists():
        active_ptr.unlink()
    ids = list(range(1, champ_count + 1))
    counters = {
        'schemaVersion': 1,
        'source': 'qq101' if degraded_source else 'dual',
        'patch': patch,
        'generatedAt': generated_at,
        'champions': {
            str(cid): {
                'id': cid,
                'baseWinRate': 0.5,
                'lanes': {'top': {'roleRate': 1.0, 'winRate': 0.5, 'counters': []}},
            }
            for cid in ids
        },
    }
    if degraded_source:
        counters['degradedSource'] = degraded_source
    runes = {
        'schemaVersion': 1,
        'source': 'qq101' if degraded_source else 'dual',
        'patch': patch,
        'generatedAt': generated_at,
        'champions': {
            str(cid): {
                'id': cid,
                'primaryLane': 'top',
                'lanes': {'top': {'pages': [{
                    'primaryStyleId': 8000, 'subStyleId': 8400,
                    'primaryRunes': [8010, 9111, 9104, 8299],
                    'secondaryRunes': [8444, 8451],
                    'statShards': [5005, 5008, 5001],
                    'winRate': 0.51, 'games': 1000, 'consensus': not degraded_source,
                }]}},
            }
            for cid in ids
        },
    }
    insights = {
        'schemaVersion': 1,
        'source': 'qq101' if degraded_source else 'dual',
        'patch': patch,
        'generatedAt': generated_at,
        'itemPrices': {str(1000 + i): 300 for i in range(1, 310)},
        'botSynergies': {'222:201': {'adcId': 222, 'supportId': 201, 'winRate': 0.58, 'synergyDelta': 0.05, 'games': 90}},
        'champions': {
            str(cid): {
                'id': cid,
                'primaryLane': 'top',
                'tags': {'damage': 'ad', 'frontline': True, 'engage': False},
                'lanes': {'top': {'curve': {'early': 0.51, 'mid': 0.50, 'late': 0.49}}},
            }
            for cid in ids
        },
    }
    rdu.atomic_write_json(data_dir / 'ranked-counters-dual.json', counters)
    rdu.atomic_write_json(data_dir / 'ranked-runes-dual.json', runes)
    rdu.atomic_write_json(data_dir / 'ranked-insights-dual.json', insights)
    rdu.atomic_write_json(data_dir / 'manifest.json', {
        'schemaVersion': 1,
        'updatedAt': generated_at,
        'patch': patch,
        'qq101Date': qq101_date,
        'sources': ['qq101'] if degraded_source else ['qq101', 'opgg'],
        'degradedSource': degraded_source,
        'counts': {'counterChampions': champ_count},
        'history': [],
    }, compact=False)


class RankedDataUpdaterTests(unittest.TestCase):
    def tearDown(self):
        rdu.invalidate_ranked_caches()

    def test_lightweight_probe_skips_with_zero_extra_requests_when_up_to_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp)
            _write_existing_hot_bundle(
                probe, patch='16.24', generated_at='2026-04-18T10:00:00Z', qq101_date='20260418',
            )
            _, calls, fake_urlopen = _build_mock_universe(
                [10, 122, 201, 222], patch='16.24', stat_date='20260418',
            )
            res = rdu.sync_ranked_data(
                probe_dir=probe,
                force=False,
                delay=0.0,
                jitter=0.0,
                installed_build='16.24.711.1234',
                now_utc=datetime(2026, 4, 20, 12, 0, tzinfo=timezone.utc),
                urlopen=fake_urlopen,
                sleep=lambda _: None,
            )
            self.assertEqual(res['state'], 'up_to_date')
            self.assertEqual(res['reason'], 'up_to_date')
            self.assertIn('已是最新', res['message'])
            # Strictly ONLY the 2 lightweight probe requests (champDetail_122.js + OP.GG overview)!
            self.assertEqual(len(calls), 2)
            self.assertTrue(any('champDetail_122.js' in u for u in calls))
            self.assertTrue(any('champions/ranked?tier=emerald_plus' in u for u in calls))

    def test_three_in_one_single_pass_fetch_and_incremental_icons(self):
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp)
            bundled_perks = probe / 'mock-bundled-perks'
            bundled_heroes = probe / 'mock-bundled-heroes'
            bundled_perks.mkdir()
            bundled_heroes.mkdir()
            # Pre-populate ALL existing perk icons EXCEPT the brand-new 8999!
            existing_png = _make_png_bytes((64, 64))
            for pid in (8010, 9111, 9104, 8299, 8444, 8451, 5005, 5008, 5001):
                (bundled_perks / f'{pid}.png').write_bytes(existing_png)
            # Pre-populate existing hero icons EXCEPT brand-new champion 999!
            champ_ids = [10, 122, 201, 222, 999]
            for cid in (10, 122, 201, 222):
                (bundled_heroes / f'{cid}.png').write_bytes(existing_png)

            _, calls, fake_urlopen = _build_mock_universe(
                champ_ids, patch='16.25', stat_date='20260425', opgg_ok=True, new_perk_id=8999,
            )
            with patch.object(rr, 'perk_asset_search_dirs', return_value=[bundled_perks]):
                res = rdu.sync_ranked_data(
                    probe_dir=probe,
                    force=True,
                    workers=3,
                    delay=0.0,
                    jitter=0.0,
                    min_valid_champions=len(champ_ids),
                    min_valid_item_prices=300,
                    champion_ids=champ_ids,
                    installed_build='16.25.100.1',
                    now_utc=datetime(2026, 4, 25, 8, 0, tzinfo=timezone.utc),
                    urlopen=fake_urlopen,
                    sleep=lambda _: None,
                    existing_perk_dirs=[bundled_perks],
                    existing_hero_dirs=[bundled_heroes],
                )

            self.assertEqual(res['state'], 'updated', res)
            self.assertEqual(res['patch'], '16.25')
            self.assertEqual(res['sources'], ['qq101', 'opgg'])
            self.assertIsNone(res['degradedSource'])

            # Single-pass invariant: every champion's champDetail_{id}.js requested EXACTLY ONCE (including 122)!
            for cid in champ_ids:
                url = rdu.QQ101_DETAIL_URL.format(id=cid)
                self.assertEqual(calls.count(url), 1, f'champDetail_{cid}.js fetched {calls.count(url)} times!')

            # OP.GG detail URL requested EXACTLY ONCE per (cid, lane) and fed both runes + curves!
            for cid in champ_ids:
                op_pos = 'adc' if cid == 222 else ('support' if cid == 201 else 'top')
                d_url = rdu.OPGG_CHAMPION_LANE_URL.format(region='kr', id=cid, position=op_pos) + '?tier=emerald_plus'
                self.assertEqual(calls.count(d_url), 1)

            # True incremental icon backfill: ONLY missing perk 8999 & missing hero 999 downloaded!
            perk_dl_urls = [u for u in calls if 'perk-images' in u]
            self.assertEqual(len(perk_dl_urls), 1)
            self.assertIn('8999.png', perk_dl_urls[0])
            new_perk_file = probe / 'ranked-assets' / 'perks' / '8999.png'
            self.assertTrue(new_perk_file.is_file())
            with Image.open(new_perk_file) as im:
                self.assertEqual(im.size, (64, 64))
                self.assertEqual(im.mode, 'RGBA')

            hero_dl_urls = [u for u in calls if 'champion-icons' in u]
            self.assertEqual(len(hero_dl_urls), 1)
            self.assertIn('999.png', hero_dl_urls[0])
            self.assertTrue((probe / 'ranked-assets' / 'hero' / '999.png').is_file())

            # All 5 snapshots (dual + single-source qq101 + single-source opgg + runes + insights)
            # committed atomically via versioned dir + single active.json pointer!
            data_dir = probe / 'ranked-data'
            mf = json.loads((data_dir / 'manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(mf['patch'], '16.25')
            self.assertEqual(len(mf['sha256']), 5)
            self.assertIn('ranked-counters-qq101.json', mf['sha256'])
            self.assertIn('ranked-counters-opgg.json', mf['sha256'])
            self.assertEqual(len(mf['history']), 1)
            self.assertEqual(mf['counts']['addedPerkIcons'], 1)
            self.assertEqual(mf['counts']['addedHeroIcons'], 1)
            self.assertEqual(list((probe / 'ranked-sync-cache').iterdir()), [])
            active_dir = rcd.active_ranked_data_dir(probe)
            self.assertIsNotNone(active_dir)

            # Insights snapshot contains botSynergies (with shrunkDelta) + full 5-lane allySynergies + itemPrices + curves + soloKills
            ins = json.loads((active_dir / 'ranked-insights-dual.json').read_text(encoding='utf-8'))
            self.assertIn('222:201', ins['botSynergies'])
            self.assertIn('shrunkDelta', ins['botSynergies']['222:201'])
            self.assertIn('allySynergies', ins)
            self.assertIn('122:top|222:bottom', ins['allySynergies'])
            self.assertIn('shrunkDelta', ins['allySynergies']['122:top|222:bottom'])
            self.assertGreaterEqual(mf['counts']['allySynergies'], 2)
            self.assertGreaterEqual(len(ins['itemPrices']), 300)
            self.assertIn('curve', ins['champions']['122']['lanes']['top'])
            self.assertIn('soloKills', ins['champions']['122']['lanes']['top'])

    def test_mid_match_pause_preserves_checkpoints_and_idle_resume_reuses_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp)
            _write_existing_hot_bundle(probe, patch='16.24', generated_at='2026-04-10T00:00:00Z')
            champ_ids = [10, 122, 201, 222, 236, 412]
            _, calls, fake_urlopen = _build_mock_universe(champ_ids, patch='16.25', stat_date='20260425')

            # Simulate entering `in_game` after 3 QQ101 champion fetches!
            in_match = {'active': False}

            def _pausing_urlopen(req, timeout=10.0):
                url = req.full_url if hasattr(req, 'full_url') else str(req)
                res = fake_urlopen(req, timeout=timeout)
                qq_done = sum(1 for u in calls if 'champDetail_' in u)
                if qq_done >= 3:
                    in_match['active'] = True
                return res

            first = rdu.sync_ranked_data(
                probe_dir=probe,
                force=False,
                workers=1,
                delay=0.0,
                jitter=0.0,
                min_valid_champions=len(champ_ids),
                champion_ids=champ_ids,
                installed_build='16.25.100.1',
                pause_check=lambda: 'in_match' if in_match['active'] else None,
                urlopen=_pausing_urlopen,
                sleep=lambda _: None,
            )
            self.assertEqual(first['state'], 'paused')
            self.assertEqual(first['reason'], 'in_match')
            # Live snapshot must still be untouched 16.24!
            live_c = json.loads((probe / 'ranked-data' / 'ranked-counters-dual.json').read_text(encoding='utf-8'))
            self.assertEqual(live_c['patch'], '16.24')
            # Checkpoints preserved in ranked-sync-cache!
            cached_files = list((probe / 'ranked-sync-cache').rglob('qq101_champ_*.js'))
            self.assertGreaterEqual(len(cached_files), 3)

            # Now return to idle and resume: already-cached champions MUST NOT be fetched again!
            calls_before_resume = list(calls)
            cached_cids = {int(p.stem.split('_')[-1]) for p in cached_files}
            in_match['active'] = False
            second = rdu.sync_ranked_data(
                probe_dir=probe,
                force=False,
                workers=1,
                delay=0.0,
                jitter=0.0,
                min_valid_champions=len(champ_ids),
                champion_ids=champ_ids,
                installed_build='16.25.100.1',
                pause_check=lambda: None,
                urlopen=fake_urlopen,
                sleep=lambda _: None,
            )
            self.assertEqual(second['state'], 'updated', second)
            resumed_calls = calls[len(calls_before_resume):]
            # Excluding the 1 lightweight probe request for 122, no cached non-122 champDetail should be re-fetched!
            for cid in cached_cids - {122}:
                self.assertNotIn(rdu.QQ101_DETAIL_URL.format(id=cid), resumed_calls)
            active_after = rcd.active_ranked_data_dir(probe)
            self.assertIsNotNone(active_after)
            live_c_after = json.loads((active_after / 'ranked-counters-dual.json').read_text(encoding='utf-8'))
            self.assertEqual(live_c_after['patch'], '16.25')

    def test_strict_validation_gate_rejects_bad_bundles_and_preserves_old_snapshots(self):
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp)
            _write_existing_hot_bundle(probe, patch='16.24', champ_count=155)
            old_counters = (probe / 'ranked-data' / 'ranked-counters-dual.json').read_bytes()

            # Direct unit checks of validate_ranked_bundle
            good_c = json.loads(old_counters.decode('utf-8'))
            good_r = json.loads((probe / 'ranked-data' / 'ranked-runes-dual.json').read_text(encoding='utf-8'))
            good_i = json.loads((probe / 'ranked-data' / 'ranked-insights-dual.json').read_text(encoding='utf-8'))
            counts = rdu.validate_ranked_bundle(good_c, good_r, good_i)
            self.assertEqual(counts['counterChampions'], 155)

            # 1) Too few champions (<150)
            bad_c = dict(good_c, champions={'1': good_c['champions']['1']})
            with self.assertRaises(ValueError):
                rdu.validate_ranked_bundle(bad_c, good_r, good_i)

            # 2) Missing patch
            bad_patch = dict(good_c, patch='')
            with self.assertRaises(ValueError):
                rdu.validate_ranked_bundle(bad_patch, good_r, good_i)

            # 3) Incomplete rune page (only 2 stat shards)
            bad_r = json.loads(json.dumps(good_r))
            bad_r['champions']['1']['lanes']['top']['pages'][0]['statShards'] = [5005, 5008]
            with self.assertRaises(ValueError):
                rdu.validate_ranked_bundle(good_c, bad_r, good_i)

            # 4) Too few itemPrices (<300)
            bad_i = dict(good_i, itemPrices={'1001': 300})
            with self.assertRaises(ValueError):
                rdu.validate_ranked_bundle(good_c, good_r, bad_i)

            # End-to-end sync with only 4 champions against default 150 gate -> fails & keeps old snapshot untouched!
            _, _, fake_urlopen = _build_mock_universe([10, 122, 201, 222], patch='16.25')
            res = rdu.sync_ranked_data(
                probe_dir=probe,
                force=True,
                workers=2,
                delay=0.0,
                jitter=0.0,
                champion_ids=[10, 122, 201, 222],
                min_valid_champions=150,
                urlopen=fake_urlopen,
                sleep=lambda _: None,
            )
            self.assertEqual(res['state'], 'error')
            self.assertEqual((probe / 'ranked-data' / 'ranked-counters-dual.json').read_bytes(), old_counters)

    def test_hot_reload_invalidates_caches_without_process_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp)
            _write_existing_hot_bundle(probe, patch='16.24', champ_count=155)
            with patch.dict(os.environ, {'LOL_PROBE': str(probe)}):
                rdu.invalidate_ranked_caches()
                self.assertEqual(rcd.load_counter_snapshot('dual')['patch'], '16.24')
                self.assertEqual(rr.load_rune_snapshot()['patch'], '16.24')
                self.assertEqual(ri.load_insights_snapshot()['patch'], '16.24')

                # Atomically commit new 16.25 bundle & manifest in same process -> hot-reloads immediately!
                _write_existing_hot_bundle(probe, patch='16.25', generated_at='2026-04-26T00:00:00Z', champ_count=156)
                self.assertEqual(rcd.load_counter_snapshot('dual')['patch'], '16.25')
                self.assertEqual(rr.load_rune_snapshot()['patch'], '16.25')
                self.assertEqual(ri.load_insights_snapshot()['patch'], '16.25')

                # Hot-updated perk icon in PROBE/ranked-assets/perks resolves immediately
                hot_perk = probe / 'ranked-assets' / 'perks' / '8999.png'
                rdu.atomic_write_bytes(hot_perk, _make_png_bytes((64, 64)))
                self.assertEqual(rr.perk_icon_path(8999), hot_perk)

                # Hot-updated hero icon in PROBE/ranked-assets/hero renders via circle_portrait immediately
                import ranked_ui_style as hx
                hot_hero = probe / 'ranked-assets' / 'hero' / '9999.png'
                rdu.atomic_write_bytes(hot_hero, _make_png_bytes((64, 64), (210, 160, 70, 255)))
                portrait = hx.circle_portrait(9999, 32)
                self.assertIsNotNone(portrait)
                self.assertEqual(portrait.size, (32, 32))

                # desktop_backend.ranked_data_status reads hot-updated PROBE/ranked-data & sync status
                import desktop_backend
                st = desktop_backend.ranked_data_status(db_path=probe / 'empty.db', probe_dir=probe)
                self.assertTrue(st['ready'])
                self.assertTrue(st['usingHotData'])
                self.assertEqual(st['counter']['patch'], '16.25')
                self.assertEqual(st['sync']['patch'], '16.25')

    def test_opgg_unreachable_degrades_to_qq101_and_protects_same_version_dual(self):
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp)
            champ_ids = [10, 122, 201, 222]

            # Case 1: Active bundle is older (16.24), OP.GG unreachable, QQ 101 has 16.25 -> degrades cleanly to qq101!
            _write_existing_hot_bundle(probe, patch='16.24', generated_at='2026-04-10T00:00:00Z')
            _, _, fake_no_opgg = _build_mock_universe(champ_ids, patch='16.25', stat_date='20260425', opgg_ok=False)
            res_deg = rdu.sync_ranked_data(
                probe_dir=probe,
                force=False,
                workers=2,
                delay=0.0,
                jitter=0.0,
                min_valid_champions=len(champ_ids),
                champion_ids=champ_ids,
                installed_build='16.25.100.1',
                urlopen=fake_no_opgg,
                sleep=lambda _: None,
            )
            self.assertEqual(res_deg['state'], 'updated', res_deg)
            self.assertEqual(res_deg['degradedSource'], 'qq101')
            self.assertEqual(res_deg['sources'], ['qq101'])
            mf = json.loads((probe / 'ranked-data' / 'manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(mf['degradedSource'], 'qq101')

            # Case 2: Active bundle is ALREADY 16.25 DUAL-SOURCE (stale by 8 days), OP.GG unreachable ->
            # MUST NOT overwrite same-version dual-source bundle with degraded qq101 single-source!
            _write_existing_hot_bundle(
                probe, patch='16.25', generated_at='2026-04-10T00:00:00Z',
                qq101_date='20260410', degraded_source=None,
            )
            dual_before = (probe / 'ranked-data' / 'ranked-counters-dual.json').read_bytes()
            res_prot = rdu.sync_ranked_data(
                probe_dir=probe,
                force=False,
                workers=2,
                delay=0.0,
                jitter=0.0,
                min_valid_champions=len(champ_ids),
                champion_ids=champ_ids,
                installed_build='16.25.100.1',
                now_utc=datetime(2026, 4, 25, 0, 0, tzinfo=timezone.utc),
                urlopen=fake_no_opgg,
                sleep=lambda _: None,
            )
            self.assertEqual(res_prot['state'], 'skipped_degraded')
            self.assertEqual((probe / 'ranked-data' / 'ranked-counters-dual.json').read_bytes(), dual_before)

    def test_scheduler_pauses_immediately_on_match_and_handles_manual_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp)
            started = threading.Event()
            paused_seen = threading.Event()

            def _fake_sync(*, probe_dir, force, pause_check):
                started.set()
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    reason = pause_check()
                    if reason:
                        paused_seen.set()
                        return {'state': 'paused', 'reason': reason}
                    time.sleep(0.01)
                return {'state': 'updated'}

            sched = rdu.RankedAutoUpdateScheduler(probe_dir=probe, sync_fn=_fake_sync, start_time=100.0)
            settings = type('S', (), {'ranked_auto_update_enabled': False})()

            # Write manual start command while idle -> starts worker even though auto-update is off
            rdu.write_sync_command('start', force=True, probe_dir=probe)
            sched.tick(state={'state': 'offline'}, state_fresh=True, settings=settings, game_present=False, now=101.0)
            self.assertTrue(started.wait(1.5), 'Expected manual command to start worker')

            # Entering in_game immediately triggers pause signal!
            sched.tick(state={'state': 'in_game'}, state_fresh=True, settings=settings, game_present=True, now=101.5)
            self.assertTrue(paused_seen.wait(1.5), 'Expected in_game tick to pause worker immediately')
            sched.stop()

    def test_build_whitelist_and_zero_cloud_runtime_imports(self):
        self.assertIn('mvp/vision/ranked_data_updater.py', build_standalone.RANKED_ADDITIONS)
        buf = io.BytesIO()
        manifest = {'files': [{'path': 'mvp/vision/overlay.py', 'bytes': 1, 'sha256': '0' * 64}]}
        with zipfile.ZipFile(buf, 'w') as zf:
            zf.writestr('manifest.json', json.dumps(manifest))
            zf.writestr('mvp/vision/overlay.py', b'x')
        buf.seek(0)
        with zipfile.ZipFile(buf, 'r') as zf:
            replacements = {
                'mvp/vision/overlay.py': Path('src/overlay.py'),
                'mvp/vision/ranked_data_updater.py': Path('src/ranked_data_updater.py'),
            }
            _, additions = build_standalone.check_paths(zf, replacements, 'f' * 64)
            self.assertIn('mvp/vision/ranked_data_updater.py', additions)

        # Strictly self-contained in src/: zero `import cloud` or `from cloud...`
        src_text = (ROOT / 'src' / 'ranked_data_updater.py').read_text(encoding='utf-8')
        tree = ast.parse(src_text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name == 'cloud' or alias.name.startswith('cloud.'))
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ''
                self.assertFalse(mod == 'cloud' or mod.startswith('cloud.'))


if __name__ == '__main__':
    unittest.main()
