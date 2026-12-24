"""Offline unit tests for Ranked BP minimalist icon-only recommended rune bar.

Covers:
  - OP.GG & QQ 101 rune parsing, stat-shard backfill, dual-source fusion & diversity
  - Bundled mvp-src/data/ranked-runes-dual.json full 173-champion coverage & schema integrity
  - Bundled mvp-src/assets/perks/{perkId}.png completeness & PNG magic / dimension checks
  - Minimalist bottom rune bar rendering, 1/2/3 switcher hotspots, bottom-edge & taskbar clamping
  - Runtime overlay integration: lock gating, manual lane dropdown linkage & index reset,
    non-activating page switch (WS_EX_NOACTIVATE / MA_NOACTIVATE / focus whitelist)
  - build_standalone.py whitelist & PNG magic validation (permits rune assets, rejects unknown)
  - 100% pure local read-only verification (zero LCU write calls / zero /lol-perks/v1/pages writes)
"""
from __future__ import annotations

import io
import json
import re
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.append(str(ROOT / 'src'))

import ranked_counter_data as rcd
import ranked_rune_overlay as rune_ui
import ranked_runes as rr


class RankedRuneParsersAndFusionTests(unittest.TestCase):
    def test_opgg_and_qq101_parsing_shard_backfill_and_dual_consensus(self):
        opgg_payload = {
            'data': {
                'runes': [
                    {
                        'primary_page_id': 8000,
                        'primary_rune_ids': [8008, 9101, 9104, 8299],
                        'secondary_page_id': 8400,
                        'secondary_rune_ids': [8444, 8451],
                        'stat_mod_ids': [5005, 5008, 5001],
                        'play': 4000,
                        'win': 2080,
                    },
                    {
                        'primary_page_id': 8400,
                        'primary_rune_ids': [8437, 8446, 8444, 8451],
                        'secondary_page_id': 8000,
                        'secondary_rune_ids': [9104, 8299],
                        'stat_mod_ids': [5005, 5008, 5011],
                        'play': 900,
                        'win': 468,
                    },
                ],
            },
        }
        # QQ 101 has matching 6-rune core (secondary order swapped) with MISSING stat shards
        # plus a complete 9-ID entry so shard backfill is exercised.
        qq_js = 'var CHAMPION_DETAIL_157 = ' + json.dumps({
            'version': '16.24',
            'list': {
                'championLane': {
                    'mid': {
                        'gameversion': '16.24',
                        'perkdetail': json.dumps({
                            '1': {
                                '1': {
                                    'perk': '8008&9101&9104&8299&8451&8444&5005&5008&5001',
                                    'igamecnt': 80000,
                                    'wincnt': 41600,
                                    'winrate': 5200,
                                },
                                '2': {
                                    # Only 6 IDs (missing shards) -> must backfill from lane's top complete shards!
                                    'perk': '8021&9111&9104&8299&8444&8451',
                                    'igamecnt': 5000,
                                    'wincnt': 2650,
                                    'winrate': 5300,
                                },
                            },
                        }),
                    },
                },
            },
        }) + '; /* |xGv00|test */'

        op_pages = rr.parse_opgg_runes(opgg_payload)
        self.assertEqual(len(op_pages), 2)
        self.assertEqual(op_pages[0]['primaryRunes'], [8008, 9101, 9104, 8299])
        self.assertEqual(op_pages[0]['statShards'], [5005, 5008, 5001])

        qq_parsed = rr.parse_qq101_runes(qq_js)
        self.assertEqual(qq_parsed['patch'], '16.24')
        qq_mid = qq_parsed['lanes']['middle']
        self.assertEqual(len(qq_mid), 2)
        # Entry with 6 IDs parsed with empty shards pending backfill.
        fleet_raw = next(p for p in qq_mid if p['primaryRunes'][0] == 8021)
        self.assertEqual(fleet_raw['statShards'], [])
        self.assertEqual(fleet_raw['primaryStyleId'], 8000)
        self.assertEqual(fleet_raw['subStyleId'], 8400)

        fused = rr.fuse_lane_rune_pages(qq_mid, op_pages, max_pages=3)
        self.assertEqual(len(fused), 3)
        # Dual-source confirmed page must be #1 with consensus=True and combined games.
        self.assertTrue(fused[0]['consensus'])
        self.assertEqual(fused[0]['primaryRunes'], [8008, 9101, 9104, 8299])
        self.assertEqual(fused[0]['games'], 84000)
        # Backfilled Fleet Footwork page must now carry complete 3 stat shards [5005, 5008, 5001].
        fleet_fused = next(p for p in fused if p['primaryRunes'][0] == 8021)
        self.assertEqual(fleet_fused['statShards'], [5005, 5008, 5001])
        # Every fused page has valid complete 4+2+3 structure.
        for page in fused:
            rr.validate_rune_page(page)

    def test_bundled_snapshot_full_173_champion_coverage_and_icon_integrity(self):
        counter_snap = rcd.load_counter_snapshot('dual')
        rune_snap = rr.load_rune_snapshot()
        self.assertEqual(rune_snap['schemaVersion'], 1)
        self.assertEqual(rune_snap['source'], 'dual')

        counter_ids = set(counter_snap['champions'].keys())
        rune_ids = set(rune_snap['champions'].keys())
        self.assertGreaterEqual(len(rune_ids), 173)
        self.assertTrue(
            counter_ids <= rune_ids,
            f'Missing champions in ranked-runes-dual.json: {sorted(counter_ids - rune_ids)}',
        )

        # Validate every single page across all champions and lanes.
        total_pages = 0
        for cid_str, entry in rune_snap['champions'].items():
            lanes = entry.get('lanes') or {}
            self.assertTrue(lanes, f'Champion {cid_str} has no lanes')
            self.assertIn(entry.get('primaryLane'), lanes)
            for lane, lobj in lanes.items():
                pages = lobj.get('pages') or []
                self.assertTrue(1 <= len(pages) <= 3, f'Champion {cid_str} {lane} pages={len(pages)}')
                for page in pages:
                    rr.validate_rune_page(page)
                    total_pages += 1
        self.assertGreater(total_pages, 300)

        # Verify Yasuo (157) middle & top lookup works cleanly.
        yasuo_mid = rr.get_recommended_runes(157, 'middle', snapshot=rune_snap)
        yasuo_top = rr.get_recommended_runes(157, 'top', snapshot=rune_snap)
        self.assertGreaterEqual(len(yasuo_mid), 2)
        self.assertGreaterEqual(len(yasuo_top), 1)
        # Unknown lane falls back to primaryLane cleanly.
        yasuo_fallback = rr.get_recommended_runes(157, 'nonexistent', snapshot=rune_snap)
        self.assertEqual(yasuo_fallback, yasuo_mid)

        # Verify EVERY referenced perkId has a valid local 64x64 PNG icon!
        needed_ids = rr.collect_referenced_perk_ids(rune_snap)
        self.assertGreaterEqual(len(needed_ids), 60)
        missing_icons = []
        for pid in sorted(needed_ids):
            path = rr.perk_icon_path(pid)
            if path is None:
                missing_icons.append(pid)
                continue
            raw = path.read_bytes()
            self.assertTrue(raw.startswith(b'\x89PNG\r\n\x1a\n'), f'Invalid PNG magic for {pid}')
            with Image.open(path) as img:
                self.assertEqual(img.size, (64, 64), f'Unexpected size for {pid}: {img.size}')
        self.assertEqual(missing_icons, [], f'Missing perk PNG icons: {missing_icons}')


class RankedRuneOverlayGeometryAndRenderingTests(unittest.TestCase):
    def test_bottom_bar_rendering_height_hotspots_and_clamping(self):
        pages = [
            {
                'primaryStyleId': 8000, 'subStyleId': 8400,
                'primaryRunes': [8008, 9101, 9104, 8299],
                'secondaryRunes': [8444, 8451],
                'statShards': [5005, 5008, 5001],
                'winRate': 0.51, 'games': 10000, 'consensus': True,
            },
            {
                'primaryStyleId': 8400, 'subStyleId': 8000,
                'primaryRunes': [8437, 8446, 8444, 8451],
                'secondaryRunes': [9104, 8299],
                'statShards': [5005, 5008, 5011],
                'winRate': 0.50, 'games': 2000, 'consensus': False,
            },
        ]
        # At 1280x720 (scale=1.0), bar height is strictly within 44..50px.
        img0, spots0 = rune_ui.render_rune_bar(pages, active_index=0, scale=1.0)
        self.assertTrue(44 <= img0.height <= 50)
        self.assertEqual(set(spots0.keys()), {'rune-page:0', 'rune-page:1'})
        for l, t, r, b in spots0.values():
            self.assertGreaterEqual(l, 0)
            self.assertLessEqual(r, img0.width)
            self.assertGreaterEqual(t, 0)
            self.assertLessEqual(b, img0.height)

        # Switching active page changes pixels visibly.
        img1, spots1 = rune_ui.render_rune_bar(pages, active_index=1, scale=1.0)
        self.assertEqual(img0.size, img1.size)
        self.assertNotEqual(img0.tobytes(), img1.tobytes())
        self.assertEqual(set(spots1.keys()), {'rune-page:0', 'rune-page:1'})

        # Single-page bar has NO switcher dots and is narrower.
        img_single, spots_single = rune_ui.render_rune_bar(pages[:1], active_index=0, scale=1.0)
        self.assertEqual(spots_single, {})
        self.assertLess(img_single.width, img0.width)

        # Centered 1280x720 client on 1920x1080 monitor (taskbar 40px -> work_area height 1040).
        mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
        work = {'left': 0, 'top': 0, 'width': 1920, 'height': 1040}
        client = (320, 160, 1600, 880)
        geo = rune_ui.compute_rune_bar_geometry(mon, client, img0.size, work_area=work)
        self.assertEqual(geo['mode'], 'outer-bottom')
        self.assertEqual(geo['y'], client[3] + rune_ui.OUTER_BOTTOM_GAP)
        self.assertAlmostEqual(geo['x'] + geo['width'] / 2.0, (client[0] + client[2]) / 2.0, delta=1.0)
        self.assertLessEqual(geo['y'] + geo['height'], work['height'])

        # Client flush against taskbar (bottom = 1040) -> smoothly clamps upward without covering taskbar!
        low_client = (320, 320, 1600, 1040)
        low_geo = rune_ui.compute_rune_bar_geometry(mon, low_client, img0.size, work_area=work)
        self.assertEqual(low_geo['mode'], 'clamped-bottom')
        self.assertLessEqual(low_geo['y'] + low_geo['height'], work['height'] - rune_ui.SCREEN_MARGIN)
        self.assertGreaterEqual(low_geo['y'], work['top'])

        # Negative-coordinate secondary monitor edge clamping.
        neg_mon = {'left': -1920, 'top': 0, 'width': 1920, 'height': 1080}
        neg_work = {'left': -1920, 'top': 0, 'width': 1920, 'height': 1040}
        edge_client = (-1920, 320, -640, 1040)
        neg_geo = rune_ui.compute_rune_bar_geometry(neg_mon, edge_client, img0.size, work_area=neg_work)
        self.assertGreaterEqual(neg_geo['x'], neg_work['left'])
        self.assertLessEqual(neg_geo['x'] + neg_geo['width'], neg_work['left'] + neg_work['width'])
        self.assertGreaterEqual(neg_geo['y'], neg_work['top'])
        self.assertLessEqual(neg_geo['y'] + neg_geo['height'], neg_work['top'] + neg_work['height'])

    def test_diff_slot_cyan_rings_and_hover_winrate_delta_tooltip(self):
        pages = [
            {
                'primaryStyleId': 8000, 'subStyleId': 8400,
                'primaryRunes': [8008, 9101, 9104, 8299],
                'secondaryRunes': [8444, 8451],
                'statShards': [5005, 5008, 5001],
                'winRate': 0.512, 'games': 3000, 'consensus': True,
            },
            {
                'primaryStyleId': 8000, 'subStyleId': 8400,
                # Changed: keystone (8021), 2nd minor (9111), 2nd secondary (8473; 8444 reordered -> NOT diff!), 3rd shard (5011)
                'primaryRunes': [8021, 9111, 9104, 8299],
                'secondaryRunes': [8473, 8444],
                'statShards': [5005, 5008, 5011],
                'winRate': 0.534, 'games': 1420, 'consensus': False,
            },
        ]
        # Page 1 (index 0): ZERO diff flags, ZERO cyan-teal diff ring pixels!
        d0 = rr.rune_page_diff_slots(pages, 0)
        self.assertEqual(d0['primary'], (False, False, False, False))
        self.assertEqual(d0['secondary'], (False, False))
        self.assertEqual(d0['shards'], (False, False, False))
        img0, _ = rune_ui.render_rune_bar(pages, active_index=0, scale=1.0)
        self.assertNotIn(rune_ui.HEX_DIFF_RING, list(img0.getdata()))

        # Page 2 (index 1): exact differing slots flagged (8444 reordered is NOT flagged!).
        d1 = rr.rune_page_diff_slots(pages, 1)
        self.assertEqual(d1['primary'], (True, True, False, False))
        self.assertEqual(d1['secondary'], (True, False))
        self.assertEqual(d1['shards'], (False, False, True))
        img1, _ = rune_ui.render_rune_bar(pages, active_index=1, scale=1.0)
        self.assertIn(rune_ui.HEX_DIFF_RING, list(img1.getdata()))

        # Base winrate lookup from counter snapshot & hover summary (+pt vs base WR, pick share, games).
        fake_counter_snap = {
            'schemaVersion': 1, 'source': 'dual',
            'champions': {
                '157': {'id': 157, 'baseWinRate': 0.500, 'lanes': {'middle': {'winRate': 0.516}}},
            },
        }
        base_wr = rr.get_champion_base_winrate(157, 'middle', counter_snapshot=fake_counter_snap)
        self.assertAlmostEqual(base_wr, 0.516, places=4)
        summary = rr.build_rune_hover_summary(pages, 1, base_winrate=base_wr)
        self.assertAlmostEqual(summary['winRateDeltaPt'], 1.8, places=1)
        self.assertIn('方案2', summary['text'])
        self.assertIn('53.4%', summary['text'])
        self.assertIn('(+1.8pt)', summary['text'])
        self.assertIn('32%选', summary['text'])
        self.assertIn('1,420场', summary['text'])

        tip_img = rune_ui.render_rune_hover_tooltip(pages, 1, base_winrate=base_wr, scale=1.0)
        self.assertIsNotNone(tip_img)
        self.assertTrue(20 <= tip_img.height <= 30)
        mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
        client = (320, 160, 1600, 880)
        bar_geo = rune_ui.compute_rune_bar_geometry(mon, client, img1.size)
        tip_geo = rune_ui.compute_rune_tooltip_geometry(mon, bar_geo, tip_img.size, client)
        self.assertLess(tip_geo['y'] + tip_geo['height'], bar_geo['y'])
        self.assertAlmostEqual(
            tip_geo['x'] + tip_geo['width'] / 2.0,
            bar_geo['x'] + bar_geo['width'] / 2.0,
            delta=1.0,
        )

    def test_overlay_runtime_linkage_lane_switch_page_click_and_focus_whitelist(self):
        import win_overlay as wo

        # 1. win_overlay accepts 'ranked-bp-runes' in RANKED_BP_VIEWS, place(), and WS_EX_NOACTIVATE / MA_NOACTIVATE.
        self.assertIn('ranked-bp-runes', wo.RANKED_BP_VIEWS)
        created_ex = []
        fake_hwnds = iter([5001, 6001, 6002])
        with (patch.object(wo.u32, 'RegisterClassW', return_value=1),
              patch.object(wo.u32, 'CreateWindowExW', side_effect=lambda ex, *a: (created_ex.append(ex), next(fake_hwnds))[1]),
              patch.object(wo.u32, 'SetLayeredWindowAttributes', return_value=1),
              patch.object(wo.u32, 'SetWindowPos', return_value=1),
              patch.object(wo.u32, 'DestroyWindow', return_value=1),
              patch.object(wo.u32, 'ShowWindow', return_value=1)):
            panel = wo.Panel({'left': 0, 'top': 0, 'width': 1920, 'height': 1080})
            try:
                panel.size = (360, 46)
                panel.visible = True
                panel.game = 777
                panel.target_hwnd = 777
                panel.target_kind = 'client'
                panel.view_kind = 'ranked-bp-runes'
                panel.target_rect = (320, 160, 1600, 880)
                panel.inline_anchor = (460, 726)
                self.assertEqual(panel.place(360, 46), (780, 886))
                panel._set_controls({'rune-page:0': (300, 4, 320, 42), 'rune-page:1': (324, 4, 344, 42)})
                for ex in created_ex:
                    self.assertTrue(ex & wo.WS_EX_NOACTIVATE)
                self.assertEqual(panel._wndproc(panel.hwnd, wo.WM_MOUSEACTIVATE, 0, 0), wo.MA_NOACTIVATE)
                for ctrl_hwnd in panel._controls:
                    self.assertEqual(panel._wndproc(ctrl_hwnd, wo.WM_MOUSEACTIVATE, 0, 0), wo.MA_NOACTIVATE)
                    self.assertTrue(panel._focus_matches_game(ctrl_hwnd))
            finally:
                panel.close()

        # 2. Full overlay runtime integration: lock gating, manual lane switch -> rune bar refresh & reset to 0,
        #    clicking 'rune-page:1' switches page without losing focus, disabling setting hides bar.
        stubs = {}
        for mod in ('cv2', 'mss', 'mss.exception', 'match_headliner'):
            if mod not in sys.modules:
                m = types.ModuleType(mod)
                if mod == 'cv2':
                    m.setNumThreads = lambda *a: None
                    m.error = RuntimeError
                elif mod == 'mss.exception':
                    m.ScreenShotError = type('ScreenShotError', (Exception,), {})
                elif mod == 'match_headliner':
                    m.label = lambda *a, **kw: None
                stubs[mod] = m

        with patch.dict(sys.modules, stubs):
            import overlay
            from playbook_overlay import GamePreferences, read_game_settings

            # Preference default & JSON parsing
            self.assertTrue(GamePreferences().ranked_bp_runes_enabled)
            with tempfile.TemporaryDirectory() as tmp:
                sp = Path(tmp) / 'settings.json'
                sp.write_text(json.dumps({'ranked_bp_runes_enabled': False}), encoding='utf-8')
                self.assertFalse(read_game_settings(sp).ranked_bp_runes_enabled)

            class _FakePanel:
                def __init__(self, hwnd, ctrl_hwnds=()):
                    self.hwnd = hwnd
                    self._controls = {h: ('act', (0, 0, 10, 10)) for h in ctrl_hwnds}
                    self.visible = False
                    self.desired = False
                    self.actions = []
                    self.hotspots = {}
                    self.last_img = None

                def show_image(self, img, persistent=False, *, hotspots=None):
                    self.visible = self.desired = True
                    self.hotspots = dict(hotspots or {})
                    self.last_img = img
                    return True

                def show_decoration(self, img):
                    self.visible = self.desired = True
                    self.hotspots = {}
                    self.last_img = img
                    return True

                def keep_above(self, other):
                    pass

                def take_actions(self):
                    out, self.actions = self.actions, []
                    return out

                def hide(self):
                    self.visible = self.desired = False
                    self.actions.clear()

            sh = object.__new__(overlay.Shower)
            sh.settings = GamePreferences(ranked_bp_counter_enabled=True, ranked_bp_runes_enabled=True, ranked_stats_enabled=False)
            mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
            sh.panel = Mock(desired=False, mon=mon)
            sh.draft_right = sh.draft_panel = None
            sh.ranked_bp_left = _FakePanel(3001, (3101,))
            sh.ranked_bp_right = _FakePanel(3002, (3102,))
            sh.ranked_bp_dropdown = _FakePanel(3003, (3103,))
            sh.ranked_bp_runes = _FakePanel(3004, (3104, 3105))
            sh.ranked_bp_rune_tip = _FakePanel(3005)
            sh.ranked_bp_comp = _FakePanel(3006)
            sh.ranked_bp_bans = _FakePanel(3007)
            sh.ranked_bp_manual_lanes = {}
            sh.ranked_bp_open_menu = None
            sh.ranked_bp_hover_item = None
            sh.ranked_bp_hover_btn = None
            sh.ranked_bp_strip_meta = {}
            sh.ranked_bp_dropdown_meta = None
            sh.ranked_bp_key = None
            sh.ranked_bp_dropdown_key = None
            sh.ranked_bp_runes_key = None
            sh.ranked_bp_rune_tip_key = None
            sh.ranked_bp_comp_key = None
            sh.ranked_bp_bans_key = None
            sh.ranked_bp_rune_index = 0
            sh.ranked_bp_rune_context = None
            sh.ranked_bp_rune_bar_meta = None
            sh.ranked_bp_rune_hover = None
            sh.ranked_bp_session_sig = None
            sh._bp_prev_keys = (False, False, False)
            sh.visit = (777, None, 'champ_select', 1)

            target = (777, (320, 160, 1600, 880), 'client')
            # Focus whitelist includes rune bar + its switcher dot control hwnds!
            self.assertIn(3004, sh.ranked_bp_hwnds())
            self.assertIn(3104, sh.ranked_bp_hwnds())
            self.assertTrue(sh.is_ranked_bp_focused(target, fg=3004))
            self.assertTrue(sh.is_ranked_bp_focused(target, fg=3105))

            # 1) Local player NOT locked -> rune bar stays hidden!
            bp_unlocked = {'draft': {'bp': {
                'queueId': 420, 'isRanked': True, 'anonymous': True, 'bans': [],
                'myTeam': [{'slot': 0, 'cellId': 0, 'championId': 157, 'locked': False, 'assignedPosition': 'middle', 'isSelf': True}],
                'theirTeam': [],
            }}}
            sh.refresh_ranked_bp(target, bp_unlocked, True)
            self.assertFalse(sh.ranked_bp_runes.visible)

            # 2) Local player locks Yasuo (157) mid -> rune bar appears with 1/2/3 switcher hotspots!
            bp_locked = {'draft': {'bp': {
                'queueId': 420, 'isRanked': True, 'anonymous': True, 'bans': [],
                'myTeam': [{'slot': 0, 'cellId': 0, 'championId': 157, 'locked': True, 'assignedPosition': 'middle', 'isSelf': True}],
                'theirTeam': [],
            }}}
            sh.refresh_ranked_bp(target, bp_locked, True)
            self.assertTrue(sh.ranked_bp_runes.visible)
            self.assertEqual(sh.ranked_bp_rune_context, (157, 'middle'))
            self.assertEqual(sh.ranked_bp_rune_index, 0)
            self.assertIn('rune-page:1', sh.ranked_bp_runes.hotspots)
            mid_page0_bytes = sh.ranked_bp_runes.last_img.tobytes()

            # 3) Click page 2 ('rune-page:1') -> updates active page index to 1 and repaints!
            self.assertFalse(sh.ranked_bp_rune_tip.visible)
            sh.ranked_bp_runes.actions.append('rune-page:1')
            self.assertTrue(sh.consume_ranked_bp_actions())
            sh.refresh_ranked_bp(target, bp_locked, True, force=True)
            self.assertEqual(sh.ranked_bp_rune_index, 1)
            self.assertNotEqual(sh.ranked_bp_runes.last_img.tobytes(), mid_page0_bytes)
            # Hovering the rune capsule shows the hover micro-tooltip; leaving immediately hides it!
            rgeo = sh.ranked_bp_rune_bar_meta['geo']
            self.assertTrue(sh.poll_ranked_bp_dropdown(
                True, key_state=lambda vk: 0, cursor_pos=(rgeo['x'] + 20, rgeo['y'] + 20),
            ))
            self.assertEqual(sh.ranked_bp_rune_hover, 'bar')
            sh.refresh_ranked_bp(target, bp_locked, True, force=True)
            self.assertTrue(sh.ranked_bp_rune_tip.visible)
            self.assertTrue(sh.poll_ranked_bp_dropdown(
                True, key_state=lambda vk: 0, cursor_pos=(10, 10),
            ))
            self.assertIsNone(sh.ranked_bp_rune_hover)
            self.assertFalse(sh.ranked_bp_rune_tip.visible)

            # 4) Manual lane dropdown switches self slot from 'middle' to 'top' ->
            #    rune bar immediately switches to (157, 'top') and resets page index to 0!
            sh.ranked_bp_left.actions.append('lane-btn:myTeam:0')
            self.assertTrue(sh.consume_ranked_bp_actions())
            sh.refresh_ranked_bp(target, bp_locked, True, force=True)
            sh.ranked_bp_dropdown.actions.append('lane-select:top')
            self.assertTrue(sh.consume_ranked_bp_actions())
            sh.refresh_ranked_bp(target, bp_locked, True, force=True)
            self.assertEqual(sh.ranked_bp_rune_context, (157, 'top'))
            self.assertEqual(sh.ranked_bp_rune_index, 0)

            # 5) Toggling ranked_bp_runes_enabled=False immediately hides bottom rune bar!
            sh.settings = GamePreferences(ranked_bp_counter_enabled=True, ranked_bp_runes_enabled=False, ranked_stats_enabled=False)
            sh.refresh_ranked_bp(target, bp_locked, True)
            self.assertFalse(sh.ranked_bp_runes.visible)

            # 6) Re-enabling shows it again; leaving BP (hide_draft) hides and resets selection!
            sh.settings = GamePreferences(ranked_bp_counter_enabled=True, ranked_bp_runes_enabled=True, ranked_stats_enabled=False)
            sh.refresh_ranked_bp(target, bp_locked, True)
            self.assertTrue(sh.ranked_bp_runes.visible)
            sh.mode = 'draft'
            sh.hide_draft()
            self.assertFalse(sh.ranked_bp_runes.visible)
            self.assertIsNone(sh.ranked_bp_rune_context)
            self.assertEqual(sh.ranked_bp_rune_index, 0)


class BuildPackagingAndPureReadonlyTests(unittest.TestCase):
    def test_build_standalone_allows_rune_assets_validates_png_and_rejects_unknown(self):
        sys.path.insert(0, str(ROOT))
        import build_standalone as bs

        replacements = bs.sources()
        for expected in (
            'mvp/vision/ranked_runes.py',
            'mvp/vision/ranked_rune_overlay.py',
            'mvp/data/ranked-runes-dual.json',
            'mvp/assets/perks/8008.png',
            'mvp/assets/perks/5008.png',
        ):
            self.assertIn(expected, replacements)

        # Simulate a seed archive without ANY ranked additions or perk PNGs.
        base_files = [name for name in replacements if not bs.is_ranked_addition(name)]
        buf = io.BytesIO()
        manifest = {'files': [{'path': name, 'bytes': 1, 'sha256': '0' * 64} for name in base_files]}
        with zipfile.ZipFile(buf, 'w') as zf:
            zf.writestr('manifest.json', json.dumps(manifest))
            for name in base_files:
                zf.writestr(name, b'x')
        buf.seek(0)
        with zipfile.ZipFile(buf, 'r') as zf:
            _, additions = bs.check_paths(zf, replacements, seed_sha256='0' * 64)
            self.assertIn('mvp/vision/ranked_runes.py', additions)
            self.assertIn('mvp/vision/ranked_rune_overlay.py', additions)
            self.assertIn('mvp/data/ranked-runes-dual.json', additions)
            self.assertIn('mvp/assets/perks/8008.png', additions)

            # Unknown files, non-numeric perk PNG names, or executable scripts under perks MUST be rejected!
            for bad_name in (
                'mvp/vision/unknown_module.py',
                'mvp/assets/perks/not_a_number.png',
                'mvp/assets/perks/8008.py',
                'mvp/data/unknown.json',
            ):
                bad_replacements = dict(replacements, **{bad_name: Path(__file__)})
                with self.assertRaises(ValueError, msg=bad_name):
                    bs.check_paths(zf, bad_replacements, seed_sha256='0' * 64)

        # Verify every packaged perk PNG passes the PNG magic check.
        for name, path in replacements.items():
            if name.startswith('mvp/assets/perks/'):
                self.assertTrue(path.read_bytes().startswith(bs.PNG_MAGIC), name)

    def test_strict_pure_readonly_no_lcu_rune_writes(self):
        """Zero calls to /lol-perks/v1/pages or any LCU write method in ranked rune modules."""
        forbidden_patterns = (
            re.compile(r'/lol-perks/v1/pages', re.IGNORECASE),
            re.compile(r"method\s*=\s*['\"](?:POST|PUT|PATCH|DELETE)['\"]", re.IGNORECASE),
        )
        for rel in (
            'src/ranked_runes.py',
            'src/ranked_rune_overlay.py',
            'src/ranked_bp_overlay.py',
            'src/ranked_counter.py',
            'src/ranked_counter_data.py',
            'src/ranked_stats.py',
        ):
            text = (ROOT / rel).read_text(encoding='utf-8')
            # Strip docstrings / comments that mention prohibited endpoints as policy statements.
            code_lines = [
                line for line in text.splitlines()
                if not line.lstrip().startswith('#') and 'Never calls' not in line and 'no POST/PUT/PATCH' not in line
            ]
            code = '\n'.join(code_lines)
            for pat in forbidden_patterns:
                self.assertIsNone(pat.search(code), f'Forbidden LCU write pattern {pat.pattern} found in {rel}')

    def test_i3_hover_winrate_delta_eliminates_negative_zero_across_all_2268_pages(self):
        """I3: (-0.0005, 0) formats as (+0.0pt) without negative zero across all bundled rune pages."""
        import math

        # Direct synthetic negative-zero boundary cases in (-0.0005, 0)
        for wr, base in ((0.5123, 0.5126), (0.4996, 0.5000), (0.5000, 0.50004)):
            pages = [{
                'primaryStyleId': 8000, 'subStyleId': 8400,
                'primaryRunes': [8008, 9101, 9104, 8299],
                'secondaryRunes': [8444, 8451],
                'statShards': [5005, 5008, 5001],
                'winRate': wr, 'games': 500, 'consensus': True,
            }]
            summary = rr.build_rune_hover_summary(pages, 0, base_winrate=base)
            self.assertEqual(summary['winRateDeltaPt'], 0.0)
            self.assertEqual(math.copysign(1.0, summary['winRateDeltaPt']), 1.0)
            self.assertEqual(summary['deltaText'], '(+0.0pt)')
            self.assertNotIn('+-', summary['text'])
            self.assertNotIn('-0.0', summary['text'])

        # Full-corpus sweep over all 2,268 real bundled rune pages paired with ranked-counters-dual.json
        rune_snap = rr.load_rune_snapshot()
        counter_snap = rcd.load_counter_snapshot('dual')
        total_pages = 0
        bad = []
        for cid_str, entry in rune_snap['champions'].items():
            cid = int(cid_str)
            for lane, lobj in (entry.get('lanes') or {}).items():
                pages = lobj.get('pages') or []
                base_wr = rr.get_champion_base_winrate(cid, lane, counter_snapshot=counter_snap)
                for idx in range(len(pages)):
                    total_pages += 1
                    summary = rr.build_rune_hover_summary(pages, idx, base_winrate=base_wr)
                    self.assertIsNotNone(summary)
                    if '+-' in summary['text'] or '+-' in summary['deltaText'] or '-0.0pt' in summary['deltaText']:
                        bad.append((cid, lane, idx, summary['text']))
                    dpt = summary['winRateDeltaPt']
                    if dpt == 0.0:
                        self.assertEqual(math.copysign(1.0, dpt), 1.0, f'Negative zero on {cid}/{lane}#{idx}')
        self.assertGreaterEqual(total_pages, 2268)
        self.assertEqual(bad, [], f'Malformed +-0.0pt tooltips found: {bad[:5]}')


if __name__ == '__main__':
    unittest.main()
