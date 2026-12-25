"""Comprehensive offline unit tests for Rhythm B Phase 1:
  - Task 1: Ranked (420/440) zero-screenshot / zero-OCR hard guarantee in loading & in_game
  - Task 2: ikillrate direction, playtime curve parsing/fusion, comp tags, item prices, build whitelist
  - Task 3: BP top-edge comp health & power-spike pills + manual lane linkage + top clamping
  - Task 4: In-game `~` 1v1 matchup card + mutual exclusion with ARAM KIWI playbook manual
  - Task 5: Tab visible equipment gold calculation, stacking/unknown robustness, & rendering
  - Task 6: New ranked preferences sync
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.append(str(ROOT / 'src'))
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))

import build_standalone
import ranked_comp_overlay as comp_ui
import ranked_insights as ri
import ranked_matchup_overlay as matchup_ui
import ranked_stats_views as stats_ui
from playbook_interaction import GuideInput
from ranked_counter import compute_bp_counters


def _overlay_stubs():
    """Minimal module stubs so src/overlay.py & playbook_overlay.py import cleanly without cv2/mss."""
    stubs = {}
    for mod in (
        'cv2', 'mss', 'mss.exception', 'winocr', 'ocr_runtime', 'match_headliner',
        'data_snapshot', 'panel_compact', 'panel_render', 'panel_design',
        'panel_phase_views', 'choice_square_light', 'choice_glow_hud',
        'choice_hover', 'choice_results', 'game_status_badge',
    ):
        if mod in sys.modules:
            continue
        m = types.ModuleType(mod)
        if mod == 'cv2':
            m.error = type('error', (Exception,), {})
            m.INTER_LINEAR = 1
            m.setNumThreads = lambda *a: None
        elif mod == 'panel_design':
            m.POPUP_HEIGHT = 342
            m.HEIGHT = 342
            m.STRATEGY_HEIGHT = 500
            m.ASSETS = str(ROOT / 'dist' / 'assets')
            m.icon_path = lambda kind, ident, fallback: fallback
        elif mod == 'panel_phase_views':
            m.draft_page_count = lambda d: 1
        elif mod == 'choice_square_light':
            m.DEFAULT_STYLE = 'clip'
        elif mod == 'choice_glow_hud':
            m.ChoiceLights = lambda log=None: Mock(slots=(), detection_pause_at=None)
            m.PRESENT_FRAME_SECONDS = 0.03
            m.PRESENT_IDLE_SECONDS = 0.05
            m.recommendations = lambda *a, **kw: ()
            m.same_confirmed_layout_hand = lambda *a, **kw: False
        elif mod == 'choice_hover':
            m.ChoiceHover = lambda log=None: Mock(transitioning=False)
            m.game_cursor = lambda *a, **kw: None
            m.hovered_card = lambda *a, **kw: None
        elif mod == 'choice_results':
            m.current_offer = lambda *a, **kw: {'slots': []}
        elif mod == 'game_status_badge':
            m.GameStatusBadge = lambda: Mock()
        elif mod == 'mss':
            m.mss = Mock(side_effect=AssertionError('mss.mss must not be called in Ranked'))
            m.MSS = Mock(side_effect=AssertionError('mss.MSS must not be called in Ranked'))
            m.exception = types.SimpleNamespace(ScreenShotError=type('ScreenShotError', (Exception,), {}))
        elif mod == 'mss.exception':
            m.ScreenShotError = type('ScreenShotError', (Exception,), {})
        elif mod == 'match_headliner':
            m.label = lambda *a, **kw: None
        elif mod == 'data_snapshot':
            m.revision = lambda: 'test'
            m.period_revision = lambda p=None: 'test'
            m.resolve = lambda: (None, None, None, {'patch': '16.8'})
            m.build_patch = lambda b=None: '16.8'
        stubs[mod] = m
    return stubs


class RankedZeroCaptureHardGuaranteeTests(unittest.TestCase):
    def test_ranked_420_and_440_loading_and_ingame_ticks_trigger_zero_capture_and_ocr(self):
        """Task 1: Multi-tick simulation in Ranked 420/440 loading & in_game must make 0 mss/OCR calls."""
        grab_calls = []
        ocr_calls = []

        class _BoomCapture:
            def grab(self, *args, **kwargs):
                grab_calls.append((args, kwargs))
                raise AssertionError('capture.grab called in Ranked!')

            def close(self):
                pass

        def _fail_capture():
            grab_calls.append(('open',))
            return _BoomCapture()

        with patch.dict(sys.modules, _overlay_stubs()):
            import overlay
            from loading_card_readings import LoadingReadings
            from playbook_overlay import GamePreferences, PlaybookHUD, guide_scene

            for queue_id in (420, 440):
                sh = object.__new__(overlay.Shower)
                sh.mons = [{'left': 0, 'top': 0, 'width': 1920, 'height': 1080, 'is_primary': True}]
                sh.primary = 0
                sh.force = None
                sh.last_idx = 0
                sh.settings = GamePreferences(
                    ranked_stats_enabled=True,
                    loading_stats_enabled=True,
                    tab_strip_enabled=True,
                    shop_panel_enabled=True,
                )
                mon = sh.mons[0]
                target = (999, (0, 0, 1920, 1080), 'game')
                sh.frame_target = target
                sh.panel = Mock(
                    mon=mon, target_hwnd=999, target_rect=(0, 0, 1920, 1080),
                    target_kind='game', desired=False, visible=False,
                    take_actions=Mock(return_value=[]),
                )
                sh.mode = None
                sh.choice_probe = {'frames': [(100, 100, 200, 300)] * 3}
                sh.choice_probe_at = 0
                sh.choice_probe_misses = 0
                sh.choice_suspended = False
                sh.choice_redraw = False
                sh.choice_detail_lane = None
                sh.comparison_panel = None
                sh._choice_capture = None
                sh._choice_probe_worker = sh._pending_choice_probe = None
                sh._exit_worker = sh._exit_job = None
                sh._card_button_down = False
                sh.choice_layout_key = None
                sh.measured_choice = None
                sh.choice_glow = Mock()
                sh.choice_hover = Mock()
                sh.choice_glow_input = None
                sh.guide_probe_key = None
                sh.guide_probe_at = 0
                sh.guide_frames = None
                sh.loading_event = None
                sh.loading_hero_table = None
                sh.loading_readings = LoadingReadings()
                sh.draft_event = sh.draft_panel = sh.draft_frames = None
                sh.draft_right = None
                sh.ranked_stats = Mock()
                sh.ranked_stats.request_match.return_value = None
                sh.ranked_stats.request_live_item_gold.return_value = None
                sh.ranked_loading_windows = [None, None]
                sh.ranked_loading_key = None
                sh.ranked_tab_panel = None
                sh.ranked_tab_key = None
                sh.ranked_matchup_panel = None
                sh.ranked_matchup_key = None
                sh.capture_dormant = False
                sh.visit = (999, 122, 'loading', 1)
                sh.dismissed_views = {}
                sh.choice_capture = _fail_capture

                # Phase 1: Ranked Loading (multiple ticks)
                loading_ev = {
                    'state': 'loading',
                    'queueId': queue_id,
                    'gameMode': 'CLASSIC',
                    'heroId': 122,
                    'loadingRoster': {'cardRows': [[122, 64, 103, 222, 111], [10, 59, 61, 236, 412]]},
                }
                self.assertTrue(sh.sync_capture_dormancy(loading_ev))
                self.assertTrue(sh.show_loading(loading_ev))
                for _ in range(5):
                    sh.tick(focused=True)
                # Direct LoadingReadings.refresh call in Ranked must also exit with 0 grabs!
                sh.loading_readings.refresh(sh.panel, loading_ev, _fail_capture, Mock, 100.0, force=True)

                # Phase 2: Ranked In-Game (multiple ticks, even if stale choice_probe or show() is called)
                ingame_ev = {
                    'state': 'in_game',
                    'queueId': queue_id,
                    'gameMode': 'CLASSIC',
                    'heroId': 122,
                    'level': 7,
                    't': 420.0,
                }
                self.assertTrue(sh.sync_capture_dormancy(ingame_ev))
                sh.mode = 'pick'
                sh.choice_probe = {'frames': [(100, 100, 200, 300)] * 3}
                self.assertFalse(sh.show(ingame_ev))
                self.assertIsNone(sh.guide_choice_frames(sh.panel, 3, 1))
                self.assertIsNone(sh.reroll_layout(('offer', 999, (0, 0, 1920, 1080), 3), (0, 0, 1920, 1080), (60, 60, 60)))
                for _ in range(5):
                    sh.tick(focused=True)
                    sh.tick_choice_press(target, lambda vk: 0x8000 if vk == 0x01 else 0, 100.0)
                    sh.tick_choice_visibility()

                # Guide scene & shop probe must stay strictly off in Ranked
                self.assertIsNone(guide_scene('pick', True, ingame_ev, True, True, False))
                hud = PlaybookHUD(lambda *a: None)
                self.assertFalse(hud.detect_shop(sh.panel, ingame_ev, _fail_capture, 100.0))

            # Panel._check_visible must skip ALL ranked-* view kinds (zero mss.grab).
            import win_overlay
            for view_kind in ('ranked-bp-left', 'ranked-bp-right', 'ranked-bp-dropdown',
                              'ranked-bp-runes', 'ranked-bp-comp', 'ranked-loading',
                              'ranked-tab', 'ranked-matchup-card'):
                p = object.__new__(win_overlay.Panel)
                p.view_kind = view_kind
                p.over_game = True
                p.disabled = False
                p.last_check = 0.0
                p._sct = None
                p._check_visible(999.0)
                self.assertIsNone(p._sct, f'_check_visible must not open mss for {view_kind}')

            # KIWI must NOT be hibernated
            kiwi_ev = {'state': 'in_game', 'gameMode': 'KIWI', 'heroId': 119}
            self.assertFalse(overlay._is_non_kiwi_match_event(kiwi_ev))

        self.assertEqual(grab_calls, [], 'Ranked mode triggered unexpected screen captures')
        self.assertEqual(ocr_calls, [], 'Ranked mode triggered unexpected OCR calls')

    def test_watch_slots_hibernate_predicate_blocks_ranked_and_preserves_kiwi(self):
        # Parse helper cleanly without executing watch_slots top-level mss loop.
        src = (ROOT / 'src' / 'watch_slots.py').read_text(encoding='utf-8')
        self.assertIn('def should_hibernate_watch(', src)
        ns: dict = {}
        start = src.index('def should_hibernate_watch(')
        end = src.index('\n\ndef live():', start)
        exec(src[start:end], ns)
        fn = ns['should_hibernate_watch']
        self.assertTrue(fn({'gameMode': 'CLASSIC', 'gt': 300, 'lv': 7}))
        self.assertTrue(fn({'gameMode': 'ARAM', 'gt': 300, 'lv': 7}))
        self.assertTrue(fn(None))
        self.assertFalse(fn({'gameMode': 'KIWI', 'gt': 300, 'lv': 7}))


class InsightsParsingFusionAndWhitelistTests(unittest.TestCase):
    def test_ikillrate_direction_and_symmetric_complement(self):
        """Task 2: Empirically verified ikillrate direction (championid1's solo-kill share vs championid2)."""
        darius_js = '''var CHAMPION_DETAIL_122 = {
            "gameVer": "16.8",
            "list": {
                "championLane": {
                    "top": {"lanewinrate": "5020", "lanrate": "9500", "winrate_flow_playtime": ""}
                },
                "championFight": {
                    "top": {
                        "hard": [
                            {"championid1": "122", "championid2": "10", "winrate": "4596", "ikillrate": "6275", "igamecnt": "198"},
                            {"championid1": "122", "championid2": "17", "winrate": "4635", "ikillrate": "5453", "igamecnt": "356"}
                        ]
                    }
                }
            }
        }; /* |xGv00|test */'''
        parsed = ri.parse_qq101_insights(122, darius_js)
        sk = parsed['lanes']['top']['soloKills']
        self.assertAlmostEqual(sk['10']['rate'], 0.6275, places=4)
        self.assertEqual(sk['10']['games'], 198)
        self.assertAlmostEqual(sk['10']['winRate'], 0.4596, places=4)
        self.assertAlmostEqual(sk['17']['rate'], 0.5453, places=4)

        # Build snapshot with only Darius (122) recorded -> Kayle (10) lookup uses exact complement 1 - 0.6275!
        snap = ri.build_insights_snapshot({
            122: {'id': 122, 'primaryLane': 'top', 'tags': {'damage': 'ad', 'frontline': True, 'engage': False},
                  'lanes': parsed['lanes']},
        })
        from_darius = ri.get_solo_kill_insight(122, 10, 'top', snapshot=snap)
        from_kayle = ri.get_solo_kill_insight(10, 122, 'top', snapshot=snap)
        self.assertAlmostEqual(from_darius['rate'], 0.6275, places=4)
        self.assertAlmostEqual(from_kayle['rate'], 0.3725, places=4)
        self.assertTrue(from_kayle['inverted'])

    def test_playtime_curve_parsing_and_dual_fusion(self):
        op_payload = {
            'data': {
                'game_lengths': [
                    {'game_length': 0, 'rate': 0.5200},
                    {'game_length': 25, 'rate': 0.5050},
                    {'game_length': 30, 'rate': 0.4950},
                    {'game_length': 35, 'rate': 0.4800},
                    {'game_length': 40, 'rate': 0.4700},
                ]
            }
        }
        op_curve = ri.parse_opgg_game_lengths(op_payload)
        self.assertEqual(op_curve, {'early': 0.52, 'mid': 0.5, 'late': 0.475})

        qq_curve = ri.parse_qq101_playtime_curve(json.dumps({
            '0-25': '5400', '25-35': '5100', '35+': '4650',
        }))
        self.assertEqual(qq_curve, {'early': 0.54, 'mid': 0.51, 'late': 0.465})

        fused = ri.fuse_time_curves(qq_curve, op_curve)
        self.assertEqual(fused, {'early': 0.53, 'mid': 0.505, 'late': 0.47})
        # Empty qq101 curve cleanly falls back to OP.GG curve
        self.assertEqual(ri.fuse_time_curves(None, op_curve), op_curve)

    def test_comp_tag_classification_and_item_prices(self):
        ornn = ri.classify_champion_tags({
            'id': 516, 'roles': ['tank'],
            'tacticalInfo': {'damageType': 'kMagic', 'attackType': 'melee'},
            'playstyleInfo': {'durability': 3, 'crowdControl': 3},
            'championTagInfo': {'championTagPrimary': 'Initiator', 'championTagSecondary': 'Crowd Control'},
        })
        self.assertEqual(ornn, {'damage': 'ap', 'frontline': True, 'engage': True})

        jinx = ri.classify_champion_tags({
            'id': 222, 'roles': ['marksman'],
            'tacticalInfo': {'damageType': 'kPhysical', 'attackType': 'ranged'},
            'playstyleInfo': {'durability': 1, 'crowdControl': 2},
            'championTagInfo': {'championTagPrimary': 'Auto-attack', 'championTagSecondary': 'Hypercarry'},
        })
        self.assertEqual(jinx, {'damage': 'ad', 'frontline': False, 'engage': False})

        viktor = ri.classify_champion_tags({
            'id': 112, 'roles': ['mage'],
            'tacticalInfo': {'damageType': 'kMagic', 'attackType': 'ranged'},
            'playstyleInfo': {'durability': 1, 'crowdControl': 2},
            'championTagInfo': {'championTagPrimary': 'Sustained Damage', 'championTagSecondary': 'AoE'},
        })
        self.assertEqual(viktor, {'damage': 'ap', 'frontline': False, 'engage': False})

        prices = ri.extract_item_prices([
            {'id': 3031, 'priceTotal': 3500},
            {'id': 1001, 'priceTotal': 300},
            {'id': 3340, 'priceTotal': 0, 'price': 0},  # free ward excluded
        ])
        self.assertEqual(prices, {'1001': 300, '3031': 3500})

    def test_build_standalone_whitelist_accepts_phase1_modules_and_snapshot(self):
        buf = io.BytesIO()
        manifest = {'files': [{'path': 'mvp/vision/overlay.py', 'bytes': 1, 'sha256': '0' * 64}]}
        with zipfile.ZipFile(buf, 'w') as zf:
            zf.writestr('manifest.json', json.dumps(manifest))
            zf.writestr('mvp/vision/overlay.py', b'x')
        buf.seek(0)
        with zipfile.ZipFile(buf, 'r') as zf:
            replacements = {
                'mvp/vision/overlay.py': Path('src/overlay.py'),
                'mvp/vision/ranked_insights.py': Path('src/ranked_insights.py'),
                'mvp/vision/ranked_comp_overlay.py': Path('src/ranked_comp_overlay.py'),
                'mvp/vision/ranked_matchup_overlay.py': Path('src/ranked_matchup_overlay.py'),
                'mvp/data/ranked-insights-dual.json': Path('mvp-src/data/ranked-insights-dual.json'),
            }
            _, additions = build_standalone.check_paths(zf, replacements, 'f' * 64)
            self.assertIn('mvp/vision/ranked_insights.py', additions)
            self.assertIn('mvp/vision/ranked_comp_overlay.py', additions)
            self.assertIn('mvp/vision/ranked_matchup_overlay.py', additions)
            self.assertIn('mvp/data/ranked-insights-dual.json', additions)

            bad = dict(replacements, **{'mvp/vision/not_allowed.py': Path('x.py')})
            with self.assertRaises(ValueError):
                build_standalone.check_paths(zf, bad, 'f' * 64)


class BpCompHealthAndManualLaneLinkageTests(unittest.TestCase):
    def _sample_insights(self):
        return ri.build_insights_snapshot({
            # AD squishy early champs
            238: {'id': 238, 'primaryLane': 'middle', 'tags': {'damage': 'ad', 'frontline': False, 'engage': False},
                  'lanes': {'middle': {'curve': {'early': 0.535, 'mid': 0.505, 'late': 0.475}}}},
            222: {'id': 222, 'primaryLane': 'bottom', 'tags': {'damage': 'ad', 'frontline': False, 'engage': False},
                  'lanes': {'bottom': {'curve': {'early': 0.480, 'mid': 0.505, 'late': 0.540}}}},
            236: {'id': 236, 'primaryLane': 'bottom', 'tags': {'damage': 'ad', 'frontline': False, 'engage': False},
                  'lanes': {'bottom': {'curve': {'early': 0.530, 'mid': 0.500, 'late': 0.470}}}},
            64:  {'id': 64, 'primaryLane': 'jungle', 'tags': {'damage': 'ad', 'frontline': False, 'engage': False},
                  'lanes': {'jungle': {'curve': {'early': 0.535, 'mid': 0.500, 'late': 0.465}}}},
            # Flex Pantheon (80): early monster in top, weaker early / different curve in utility
            80:  {'id': 80, 'primaryLane': 'top', 'tags': {'damage': 'ad', 'frontline': True, 'engage': True},
                  'lanes': {
                      'top': {'curve': {'early': 0.555, 'mid': 0.500, 'late': 0.455}},
                      'utility': {'curve': {'early': 0.485, 'mid': 0.500, 'late': 0.525}},
                  }},
            # Late scaling AP / Tank enemies
            10:  {'id': 10, 'primaryLane': 'top', 'tags': {'damage': 'ap', 'frontline': False, 'engage': False},
                  'lanes': {'top': {'curve': {'early': 0.460, 'mid': 0.500, 'late': 0.560}}}},
            38:  {'id': 38, 'primaryLane': 'middle', 'tags': {'damage': 'ap', 'frontline': False, 'engage': False},
                  'lanes': {'middle': {'curve': {'early': 0.465, 'mid': 0.505, 'late': 0.555}}}},
            516: {'id': 516, 'primaryLane': 'top', 'tags': {'damage': 'ap', 'frontline': True, 'engage': True},
                  'lanes': {'top': {'curve': {'early': 0.480, 'mid': 0.505, 'late': 0.535}}}},
            112: {'id': 112, 'primaryLane': 'middle', 'tags': {'damage': 'ap', 'frontline': False, 'engage': False},
                  'lanes': {'middle': {'curve': {'early': 0.485, 'mid': 0.505, 'late': 0.535}}}},
            117: {'id': 117, 'primaryLane': 'utility', 'tags': {'damage': 'ap', 'frontline': False, 'engage': False},
                  'lanes': {'utility': {'curve': {'early': 0.490, 'mid': 0.505, 'late': 0.525}}}},
        })

    def test_bp_comp_warning_boundaries_and_spike_triggers(self):
        snap = self._sample_insights()

        # Only 3 AD squishy allies -> below 4-AD / 4-role threshold -> NO warnings, NO spike (<3 enemies)
        my3 = [
            {'slot': 0, 'championId': 238, 'locked': True, 'lane': 'middle'},
            {'slot': 1, 'championId': 236, 'locked': True, 'lane': 'bottom'},
            {'slot': 2, 'championId': 64, 'locked': True, 'lane': 'jungle'},
        ]
        res3 = ri.analyze_bp_comp(my3, [], insights=snap)
        self.assertFalse(res3['active'])
        self.assertEqual(res3['pills'], [])

        # 4 AD squishy allies + 3 late-scaling enemies -> full AD + no frontline + early spike (capped at 3 pills)
        my4 = my3 + [{'slot': 3, 'championId': 222, 'locked': True, 'lane': 'bottom'}]
        en3 = [
            {'slot': 0, 'championId': 10, 'locked': True, 'lane': 'top'},
            {'slot': 1, 'championId': 38, 'locked': True, 'lane': 'middle'},
            {'slot': 2, 'championId': 516, 'locked': True, 'lane': 'top'},
        ]
        res4 = ri.analyze_bp_comp(my4, en3, insights=snap)
        self.assertTrue(res4['active'])
        texts = [p['text'] for p in res4['pills']]
        self.assertLessEqual(len(texts), 3)
        self.assertTrue(any('全物理(4AD)' in t for t in texts))
        self.assertTrue(any('缺前排' in t for t in texts))
        self.assertIn('前25m强势', texts)

        # Reverse sides (late-scaling allies vs early enemies) -> '35m+发力'
        res_late = ri.analyze_bp_comp(en3, my3, insights=snap)
        self.assertEqual([p['text'] for p in res_late['pills']], ['35m+发力'])

        # Balanced mirror curves -> no spike pill!
        res_even = ri.analyze_bp_comp(my3, my3, insights=snap)
        self.assertIsNone(res_even['spike'])
        self.assertFalse(res_even['active'])

    def test_manual_bp_lane_override_updates_power_spike_curve(self):
        """Manual lane switch in BP dynamically changes team power-spike calculation."""
        insights = self._sample_insights()
        counter_snap = {
            'schemaVersion': 1, 'source': 'dual',
            'champions': {
                '80': {'id': 80, 'lanes': {
                    'utility': {'roleRate': 0.60, 'counters': [{'championId': 117, 'delta': 0.03}]},
                    'top': {'roleRate': 0.40, 'counters': [{'championId': 516, 'delta': 0.03}]},
                }},
                '238': {'id': 238, 'lanes': {'middle': {'roleRate': 1.0, 'counters': []}}},
                '64': {'id': 64, 'lanes': {'jungle': {'roleRate': 1.0, 'counters': []}}},
                '10': {'id': 10, 'lanes': {'top': {'roleRate': 1.0, 'counters': []}}},
                '38': {'id': 38, 'lanes': {'middle': {'roleRate': 1.0, 'counters': []}}},
                '112': {'id': 112, 'lanes': {'middle': {'roleRate': 1.0, 'counters': []}}},
            },
        }
        bp_state = {
            'queueId': 420, 'isRanked': True, 'bans': [],
            'myTeam': [
                {'slot': 0, 'cellId': 0, 'championId': 80, 'locked': True, 'assignedPosition': 'utility'},
                {'slot': 1, 'cellId': 1, 'championId': 238, 'locked': True, 'assignedPosition': 'middle'},
                {'slot': 2, 'cellId': 2, 'championId': 64, 'locked': True, 'assignedPosition': 'jungle'},
            ],
            'theirTeam': [
                {'slot': 0, 'cellId': 5, 'championId': 10, 'locked': True},
                {'slot': 1, 'cellId': 6, 'championId': 38, 'locked': True},
                {'slot': 2, 'cellId': 7, 'championId': 112, 'locked': True},
            ],
        }
        auto_c = compute_bp_counters(bp_state, counter_snap)
        manual_c = compute_bp_counters(
            bp_state, counter_snap,
            manual_lanes={('myTeam', 0): {'championId': 80, 'lane': 'top', 'cellId': 0}},
        )
        auto_comp = ri.analyze_bp_comp(auto_c['myTeam'], auto_c['theirTeam'], insights=insights)
        manual_comp = ri.analyze_bp_comp(manual_c['myTeam'], manual_c['theirTeam'], insights=insights)
        # Moving Pantheon from utility (early=0.485) to top (early=0.555) raises ally early avg noticeably!
        self.assertGreater(manual_comp['myCurve']['early'], auto_comp['myCurve']['early'] + 0.02)

    def test_top_comp_pill_geometry_clamping_and_rendering(self):
        mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
        analysis = {
            'active': True,
            'pills': [
                {'kind': 'damage', 'tone': 'warn', 'text': '⚠ 全物理(4AD)'},
                {'kind': 'frontline', 'tone': 'warn', 'text': '⚠ 缺前排'},
                {'kind': 'spike', 'tone': 'early', 'text': '前25m强势'},
            ],
        }
        img = comp_ui.render_bp_comp_pills(analysis, scale=1.0)
        self.assertIsNotNone(img)
        self.assertGreater(img.width, 100)
        self.assertLessEqual(img.height, 36)

        # Centered client -> sits strictly ABOVE top edge of client
        centered = (320, 180, 1600, 900)
        geo = comp_ui.compute_comp_bar_geometry(mon, centered, img.size)
        self.assertEqual(geo['mode'], 'outer-top')
        self.assertLess(geo['y'] + geo['height'], centered[1])

        # Client flush against top edge -> smoothly clamps downward into monitor work area
        top_edge = (320, 0, 1600, 720)
        clamped = comp_ui.compute_comp_bar_geometry(mon, top_edge, img.size)
        self.assertEqual(clamped['mode'], 'clamped-top')
        self.assertGreaterEqual(clamped['y'], mon['top'])

        # Secondary monitor with negative coordinates
        neg_mon = {'left': -1920, 'top': 0, 'width': 1920, 'height': 1080}
        neg_geo = comp_ui.compute_comp_bar_geometry(neg_mon, (-1600, 180, -320, 900), img.size)
        self.assertGreaterEqual(neg_geo['x'], neg_mon['left'])
        self.assertLessEqual(neg_geo['x'] + neg_geo['width'], neg_mon['left'] + neg_mon['width'])


class TildeMatchupCardAndMutualExclusionTests(unittest.TestCase):
    def test_matchup_opponent_resolution_card_rendering_and_aram_mutual_exclusion(self):
        insights = ri.build_insights_snapshot({
            122: {
                'id': 122, 'primaryLane': 'top',
                'tags': {'damage': 'ad', 'frontline': True, 'engage': False},
                'lanes': {'top': {
                    'curve': {'early': 0.525, 'mid': 0.502, 'late': 0.488},
                    'soloKills': {'10': {'rate': 0.6275, 'games': 198, 'winRate': 0.4596}},
                }},
            },
            10: {
                'id': 10, 'primaryLane': 'top',
                'tags': {'damage': 'mixed', 'frontline': False, 'engage': False},
                'lanes': {'top': {
                    'curve': {'early': 0.468, 'mid': 0.512, 'late': 0.558},
                }},
            },
        })
        counter_snap = {
            'schemaVersion': 1, 'source': 'dual',
            'champions': {
                '122': {'id': 122, 'lanes': {'top': {'counters': [{'championId': 10, 'delta': 0.041}]}}},
            },
        }
        live_pl = [
            {'championId': 122, 'team': 'ORDER', 'position': 'TOP'},
            {'championId': 10, 'team': 'CHAOS', 'position': 'TOP'},
            {'championId': 38, 'team': 'CHAOS', 'position': 'MIDDLE'},
        ]
        resolved = ri.resolve_ingame_lane_opponent(122, live_playerlist=live_pl, insights=insights)
        self.assertTrue(resolved['matched'])
        self.assertEqual(resolved['enemyChampionId'], 10)
        self.assertEqual(resolved['lane'], 'top')

        card = ri.build_matchup_card_data(122, 10, 'top', insights=insights, counter_snapshot=counter_snap)
        self.assertAlmostEqual(card['soloKillRate'], 0.6275, places=4)
        self.assertAlmostEqual(card['matchupDelta'], -0.041, places=4)
        self.assertIn('对线强压', card['conclusion'])

        rendered = matchup_ui.render_matchup_card(card, 1920, 1080)
        self.assertIsNotNone(rendered)
        img, (ax, ay) = rendered
        # v5: Horizontally centered widescreen solo card (740-780 x 270-300) in upper-middle safe zone
        self.assertTrue(740 <= img.width <= 780, f'Unexpected solo card width: {img.width}')
        self.assertTrue(270 <= img.height <= 300, f'Unexpected solo card height: {img.height}')
        self.assertLessEqual(abs((ax + img.width // 2) - 1920 // 2), 2)
        self.assertGreaterEqual(ay, round(1080 * 0.17))
        self.assertLessEqual(ay + img.height, round(1080 * 0.70))

        # Unmatched opponent degrades gracefully without crashing
        unmatched = ri.build_matchup_card_data(122, None, 'top', insights=insights, counter_snapshot=counter_snap)
        self.assertFalse(unmatched['matched'])
        self.assertIsNotNone(matchup_ui.render_matchup_card(unmatched, 1920, 1080))

        # Mutual exclusion between Ranked `~` matchup card and ARAM `KIWI` playbook manual:
        # 1. In Ranked (queueId=420, gameMode='CLASSIC'): GuideInput receives enabled=False -> returns False
        gi = GuideInput()
        fake_guide = Mock(identity=(1, 122), progress=Mock(routes=[{'id': 'r1'}]))
        tilde_down = lambda vk: 0x8000 if vk == 0xC0 else 0
        self.assertFalse(gi.poll(fake_guide, False, tilde_down, tab=False))
        # 2. In ARAM (KIWI): GuideInput receives enabled=True -> opens ARAM manual on rising edge of `~`,
        # while Ranked card stays hidden!
        gi.poll(fake_guide, True, lambda vk: 0, tab=False)
        self.assertTrue(gi.poll(fake_guide, True, tilde_down, tab=False))
        with patch.dict(sys.modules, _overlay_stubs()):
            import overlay
            from playbook_overlay import GamePreferences
            sh = object.__new__(overlay.Shower)
            sh.settings = GamePreferences(ranked_matchup_card_enabled=True)
            sh.ranked_matchup_panel = Mock(desired=True, visible=True)
            sh.ranked_matchup_key = 'old'
            owner = Mock(target_hwnd=1, target_rect=(0, 0, 1920, 1080), mon={'left': 0, 'top': 0, 'width': 1920, 'height': 1080})
            sh.refresh_ranked_matchup(owner, {'state': 'in_game', 'gameMode': 'KIWI', 'heroId': 119}, True, True)
            sh.ranked_matchup_panel.hide.assert_called_once()

    def test_matchup_card_prefers_concise_hero_name_and_never_truncates_darius(self):
        """~ matchup card prefers short champion name (`德莱厄斯`/`凯尔`) and keeps 6-char fallback intact."""
        import game_states

        # 1. When concise champion-names data is available, Darius (122) resolves to `德莱厄斯` (not 6-char `诺克萨斯之手`)!
        fake_champs = {
            'Darius': {'id': 122, 'zh': '德莱厄斯'},
            'Kayle': {'id': 10, 'zh': '凯尔'},
        }
        with patch.object(game_states, 'CHAMPS', fake_champs), \
             patch('champion_titles.champion_title', side_effect=lambda cid, fb='': '诺克萨斯之手' if cid == 122 else '正义天使'):
            self.assertEqual(matchup_ui._champion_name(122), '德莱厄斯')
            self.assertEqual(matchup_ui._champion_name(10), '凯尔')
            self.assertEqual(matchup_ui._champion_name(888), '烈娜塔')
            self.assertEqual(matchup_ui._champion_name(136), '龙王')

        # 2. Even when falling back to 6-char epithet `诺克萨斯之手`, `_fit_header_name` & `render_matchup_card`
        #    render the complete title without `…` ellipsis truncation at 1080p!
        captured: list[str] = []
        orig_draw = matchup_ui.hx.draw_mixed_text

        def _spy_draw(draw, x, cy, text, *args, **kwargs):
            captured.append(text)
            return orig_draw(draw, x, cy, text, *args, **kwargs)

        card = {
            'myChampionId': 122, 'enemyChampionId': 10, 'lane': 'top', 'laneLabel': '上单',
            'soloKillRate': 0.6275, 'soloKillGames': 198, 'matchupDelta': -0.011,
            'conclusion': '对线强压 · 早推滚雪球', 'tone': 'pos',
            'myCurve': {'early': 0.512, 'mid': 0.498, 'late': 0.509},
            'enemyCurve': {'early': 0.447, 'mid': 0.555, 'late': 0.621},
            'matched': True,
        }
        with patch.object(game_states, 'CHAMPS', {}), \
             patch.object(matchup_ui, '_bundled_champion_names', return_value={}), \
             patch('champion_titles.champion_title', side_effect=lambda cid, fb='': '诺克萨斯之手' if cid == 122 else '正义天使'), \
             patch.object(matchup_ui.hx, 'draw_mixed_text', side_effect=_spy_draw):
            rendered = matchup_ui.render_matchup_card(card, 1920, 1080)
            self.assertIsNotNone(rendered)
        self.assertIn('诺克萨斯之手', captured)
        self.assertIn('正义天使', captured)
        self.assertFalse(any('…' in txt for txt in captured))


class TabVisibleItemGoldAndPreferencesTests(unittest.TestCase):
    def test_item_gold_calculation_stacking_unknowns_and_tab_rendering(self):
        prices = {3031: 3500, 3006: 1100, 2003: 50, 1036: 350}
        # Stacked items (2x Long Sword + 3x Health Potion) + Infinity Edge + Berserker's + unknown item 99999 + malformed
        items = [
            {'itemID': 3031, 'count': 1},
            {'itemID': 3006, 'count': 1},
            {'itemID': 1036, 'count': 2},
            {'itemID': 2003, 'count': 3},
            {'itemID': 99999, 'count': 1},
            {'itemID': 3031, 'count': 0},
            'bad-row',
        ]
        self.assertEqual(ri.compute_player_item_gold(items, prices), 3500 + 1100 + 700 + 150)
        self.assertEqual(ri.format_gold_compact(6250), '6.3k')
        self.assertEqual(ri.format_gold_compact(950), '950')
        self.assertEqual(ri.format_gold_compact(24800), '24.8k')
        self.assertEqual(ri.format_gold_compact(0), '0')

        live_pl = [
            {'championId': 122, 'team': 'ORDER', 'items': [{'itemID': 3031, 'count': 1}, {'itemID': 3006, 'count': 1}]},
            {'championId': 10, 'team': 'CHAOS', 'items': [{'itemID': 1036, 'count': 2}]},
        ]
        summary = ri.compute_live_teams_item_gold(live_pl, prices)
        self.assertEqual(summary['orderTotal'], 4600)
        self.assertEqual(summary['chaosTotal'], 700)
        self.assertEqual(summary['byChampionId'][122], 4600)
        self.assertEqual(summary['byChampionId'][10], 700)

        team_one = [{'championId': 122, 'status': 'ok', 'tierLabel': '翡翠II 48LP', 'primaryRank': {'tier': 'EMERALD', 'games': 40, 'winRate': 0.58}, 'kda': 3.2, 'streakTag': '3连胜', 'isSelf': True}]
        team_two = [{'championId': 10, 'status': 'hidden', 'tierLabel': '隐藏/暂无'}]
        rendered = stats_ui.render_tab_ranked_board(team_one, team_two, 1920, 1080, queue_id=420, item_gold=summary)
        self.assertIsNotNone(rendered)
        img, (ax, ay) = rendered
        self.assertGreater(img.width, 1000)
        self.assertGreaterEqual(ax, 0)
        self.assertGreaterEqual(ay, 0)

    def test_new_ranked_preferences_default_and_override(self):
        with patch.dict(sys.modules, _overlay_stubs()):
            from playbook_overlay import read_game_settings
            with tempfile.TemporaryDirectory() as tmp:
                cfg = Path(tmp) / 'settings.json'
                defaults = read_game_settings(cfg)
                self.assertTrue(defaults.ranked_bp_comp_enabled)
                self.assertTrue(defaults.ranked_matchup_card_enabled)
                self.assertTrue(defaults.ranked_auto_update_enabled)

                cfg.write_text(json.dumps({
                    'ranked_bp_comp_enabled': False,
                    'ranked_matchup_card_enabled': False,
                    'ranked_auto_update_enabled': False,
                }), encoding='utf-8')
                loaded = read_game_settings(cfg)
                self.assertFalse(loaded.ranked_bp_comp_enabled)
                self.assertFalse(loaded.ranked_matchup_card_enabled)
                self.assertFalse(loaded.ranked_auto_update_enabled)

    def test_m4_tab_item_gold_pairs_by_position_with_index_fallback(self):
        """M4: Tab item-gold +/-300g highlight compares same-lane opponent first, falling back to index."""
        team_one = [
            {'championId': 122, 'position': 'top', 'status': 'hidden'},
            {'championId': 157, 'position': 'middle', 'status': 'hidden'},
        ]
        # Opponents reversed in row order (middle at idx 0, top at idx 1)
        team_two = [
            {'championId': 103, 'position': 'middle', 'status': 'hidden'},
            {'championId': 10, 'position': 'top', 'status': 'hidden'},
        ]
        self.assertEqual(stats_ui._find_lane_opponent(team_one[0], team_two, 0)['championId'], 10)
        self.assertEqual(stats_ui._find_lane_opponent(team_one[1], team_two, 1)['championId'], 103)

        # Fallback to row index when position is missing
        unpos_one = [{'championId': 122, 'status': 'hidden'}, {'championId': 157, 'status': 'hidden'}]
        unpos_two = [{'championId': 10, 'status': 'hidden'}, {'championId': 103, 'status': 'hidden'}]
        self.assertEqual(stats_ui._find_lane_opponent(unpos_one[0], unpos_two, 0)['championId'], 10)
        self.assertEqual(stats_ui._find_lane_opponent(unpos_one[1], unpos_two, 1)['championId'], 103)

        # Render check: Darius (top, 3000g) vs Kayle (top, 2000g) leads by +1000g even though row 0 enemy Ahri has 5000g!
        gold = {
            'orderTotal': 5000, 'chaosTotal': 7000,
            'byTeamChampion': {('ORDER', 122): 3000, ('ORDER', 157): 2000, ('CHAOS', 103): 5000, ('CHAOS', 10): 2000},
            'byChampionId': {122: 3000, 157: 2000, 103: 5000, 10: 2000},
        }
        rendered = stats_ui.render_tab_ranked_board(team_one, team_two, 1920, 1080, queue_id=420, item_gold=gold)
        self.assertIsNotNone(rendered)
        img, _ = rendered
        # Row 0 (Darius) gold column on left side must contain gold-lead highlight (242, 212, 130, 255)
        left_row0 = img.crop((img.width // 2 - 90, 34, img.width // 2 - 4, 76))
        self.assertTrue(any(r > 230 and g > 200 and b < 145 and a > 120 for r, g, b, a in left_row0.getdata()))


class BlindReviewOverlayRegressionsTests(unittest.TestCase):
    def test_i1_no_target_hides_ranked_tab_and_matchup_without_requiring_sh_mode(self):
        """I1: Alt+Tab / minimize / game exit hides ranked Tab & ~ overlays even when sh.mode is None."""
        import ast
        src = (ROOT / 'src' / 'overlay.py').read_text(encoding='utf-8')
        tree = ast.parse(src)
        main_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        no_target_ifs = [
            n for n in ast.walk(main_fn)
            if isinstance(n, ast.If)
            and isinstance(n.test, ast.UnaryOp)
            and isinstance(n.test.op, ast.Not)
            and isinstance(n.test.operand, ast.Name)
            and n.test.operand.id == 'target'
        ]
        self.assertTrue(no_target_ifs, 'Expected `if not target:` branch in overlay.main')
        top_calls = {
            stmt.value.func.attr
            for stmt in no_target_ifs[0].body
            if isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Call)
            and isinstance(stmt.value.func, ast.Attribute)
            and isinstance(stmt.value.func.value, ast.Name)
            and stmt.value.func.value.id == 'sh'
        }
        self.assertIn('hide_ranked_tab', top_calls)
        self.assertIn('hide_ranked_matchup', top_calls)

        with patch.dict(sys.modules, _overlay_stubs()):
            import overlay
            sh = object.__new__(overlay.Shower)
            sh.mode = None
            sh.ranked_tab_panel = Mock(desired=True, visible=True)
            sh.ranked_tab_key = 'tab-k'
            sh.ranked_matchup_panel = Mock(desired=True, visible=True)
            sh.ranked_matchup_key = 'matchup-k'
            sh.hide_ranked_tab()
            sh.hide_ranked_matchup()
            sh.ranked_tab_panel.hide.assert_called_once()
            sh.ranked_matchup_panel.hide.assert_called_once()
            self.assertIsNone(sh.ranked_tab_key)
            self.assertIsNone(sh.ranked_matchup_key)

    def test_i2_finally_cleanup_closes_all_ranked_panels_including_rune_tip_and_bans(self):
        """I2: Exit cleanup closes ranked_bp_rune_tip, ranked_bp_bans, and all other ranked panels."""
        import ast
        src = (ROOT / 'src' / 'overlay.py').read_text(encoding='utf-8')
        tree = ast.parse(src)
        main_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        try_nodes = [n for n in ast.walk(main_fn) if isinstance(n, ast.Try) and n.finalbody]
        self.assertTrue(try_nodes)
        finally_calls = {
            n.func.attr
            for t in try_nodes
            for n in ast.walk(ast.Module(body=t.finalbody, type_ignores=[]))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and isinstance(n.func.value, ast.Name) and n.func.value.id == 'sh'
        }
        self.assertIn('close_ranked_panels', finally_calls)

        with patch.dict(sys.modules, _overlay_stubs()):
            import overlay
            self.assertIn('ranked_bp_rune_tip', overlay.RANKED_PANEL_ATTRS)
            self.assertIn('ranked_bp_bans', overlay.RANKED_PANEL_ATTRS)
            sh = object.__new__(overlay.Shower)
            mocks = {}
            for attr in overlay.RANKED_PANEL_ATTRS:
                m = Mock()
                setattr(sh, attr, m)
                mocks[attr] = m
            load_mocks = [Mock(), Mock()]
            sh.ranked_loading_windows = load_mocks
            sh.close_ranked_panels()
            for attr, m in mocks.items():
                m.close.assert_called_once()
            for lm in load_mocks:
                lm.close.assert_called_once()

    def test_m1_tick_keeps_dropdown_and_rune_tip_above_side_strips_and_rune_bar(self):
        """M1: After bp_win.tick(), visible dropdown stays above side strips and rune tip stays above rune bar."""
        with patch.dict(sys.modules, _overlay_stubs()):
            import overlay
            sh = object.__new__(overlay.Shower)
            sh.capture_dormant = True
            sh.mode = 'draft'
            sh.draft_event = {'draft': {'bp': {'isRanked': True}}}
            sh.loading_event = None
            sh.draft_panel = None
            sh.draft_right = None
            sh.comparison_panel = None
            sh.panel = Mock(target_kind='client', take_actions=Mock(return_value=[]))
            call_order = []

            def _mk(name, hwnd):
                m = Mock(desired=True, visible=True, hwnd=hwnd)
                m.tick.side_effect = lambda **kw: call_order.append(('tick', name))
                m.keep_above.side_effect = lambda other: call_order.append(('keep_above', name, other))
                return m

            sh.ranked_bp_left = _mk('left', 101)
            sh.ranked_bp_right = _mk('right', 102)
            sh.ranked_bp_dropdown = _mk('dropdown', 103)
            sh.ranked_bp_runes = _mk('runes', 104)
            sh.ranked_bp_rune_tip = _mk('rune_tip', 105)
            sh.ranked_bp_comp = _mk('comp', 106)
            sh.ranked_bp_bans = _mk('bans', 107)
            sh.ranked_tab_panel = None
            sh.ranked_matchup_panel = None
            sh.consume_ranked_bp_actions = Mock(return_value=False)
            sh.poll_ranked_bp_dropdown = Mock(return_value=False)
            sh.refresh_draft = Mock()

            sh.tick(focused=True)

            # All ticks must precede keep_above assertions!
            last_tick_idx = max(i for i, e in enumerate(call_order) if e[0] == 'tick')
            keep_indices = [i for i, e in enumerate(call_order) if e[0] == 'keep_above']
            self.assertTrue(keep_indices)
            self.assertGreater(min(keep_indices), last_tick_idx)
            self.assertIn(('keep_above', 'dropdown', 101), call_order)
            self.assertIn(('keep_above', 'dropdown', 102), call_order)
            self.assertIn(('keep_above', 'rune_tip', 104), call_order)

    def test_m3_show_decoration_clears_stale_controls_and_bp_uses_show_image(self):
        """M3: Panel.show_decoration bypasses fast path when _controls exist, and BP clears hotspots cleanly."""
        from PIL import Image
        import win_overlay

        p = object.__new__(win_overlay.Panel)
        p.target_hwnd = 777
        p.game = 777
        p.visible = True
        p.backgrounded = False
        p.size = (120, 60)
        p._controls = {999: ('old-btn', (0, 0, 20, 20))}
        p.show_image = Mock(return_value=True)
        p._upload = Mock()
        img = Image.new('RGBA', (120, 60), (0, 0, 0, 255))
        with patch.object(win_overlay, 'foreground', return_value=777):
            self.assertTrue(p.show_decoration(img))
        # Must NOT hit fast-path _upload; must route through show_image to clear stale _controls!
        p.show_image.assert_called_once_with(img, persistent=True)
        p._upload.assert_not_called()

        # Also verify refresh_ranked_bp passes hotspots=None via show_image when spots is empty.
        with patch.dict(sys.modules, _overlay_stubs()):
            import overlay
            from playbook_overlay import GamePreferences
            sh = object.__new__(overlay.Shower)
            mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
            sh.settings = GamePreferences(ranked_bp_counter_enabled=True, ranked_stats_enabled=False,
                                          ranked_bp_runes_enabled=False, ranked_bp_comp_enabled=False,
                                          ranked_ledger_enabled=False)
            sh.panel = Mock(desired=False, mon=mon)
            sh.draft_right = sh.draft_panel = None
            sh.ranked_bp_left = Mock(desired=True, visible=True)
            sh.ranked_bp_right = Mock(desired=False, visible=False)
            sh.ranked_bp_key = None
            sh.ranked_bp_manual_lanes = {}
            sh.ranked_bp_session_sig = None
            sh.visit = (777, None, 'champ_select', 1)
            bp_ev = {'draft': {'bp': {
                'queueId': 420, 'isRanked': True, 'anonymous': True, 'bans': [],
                'myTeam': [{'slot': 0, 'cellId': 0, 'championId': 157, 'locked': True, 'assignedPosition': 'middle', 'isSelf': True}],
                'theirTeam': [],
            }}}
            with patch('ranked_counter.compute_bp_counters', return_value={'active': True, 'myTeam': [], 'theirTeam': []}), \
                 patch('ranked_bp_overlay.render_bp_counter_strip', side_effect=[(img, {}), None]):
                sh.refresh_ranked_bp((777, (320, 180, 1600, 900), 'client'), bp_ev, True, force=True)
            sh.ranked_bp_left.show_image.assert_called_once_with(img, persistent=True, hotspots=None)
            sh.ranked_bp_left.show_decoration.assert_not_called()


class AuthoritativeLanesAndBotDuoMatchupTests(unittest.TestCase):
    def _sample_bot_insights(self):
        return ri.build_insights_snapshot(
            {
                # ADCs: Jinx (222), Lucian (236)
                222: {
                    'id': 222, 'primaryLane': 'bottom',
                    'tags': {'damage': 'ad', 'frontline': False, 'engage': False},
                    'lanes': {'bottom': {
                        'curve': {'early': 0.486, 'mid': 0.514, 'late': 0.542},
                        'soloKills': {'236': {'rate': 0.448, 'games': 210, 'winRate': 0.512}},
                    }},
                },
                236: {
                    'id': 236, 'primaryLane': 'bottom',
                    'tags': {'damage': 'ad', 'frontline': False, 'engage': False},
                    'lanes': {'bottom': {
                        'curve': {'early': 0.526, 'mid': 0.498, 'late': 0.474},
                    }},
                },
                # Supports: Braum (201), Lulu (117), Thresh (412)
                201: {
                    'id': 201, 'primaryLane': 'utility',
                    'tags': {'damage': 'ap', 'frontline': True, 'engage': True},
                    'lanes': {'utility': {
                        'curve': {'early': 0.504, 'mid': 0.518, 'late': 0.524},
                        'soloKills': {'117': {'rate': 0.538, 'games': 128, 'winRate': 0.522}},
                    }},
                },
                117: {
                    'id': 117, 'primaryLane': 'utility',
                    'tags': {'damage': 'ap', 'frontline': False, 'engage': False},
                    'lanes': {'utility': {
                        'curve': {'early': 0.494, 'mid': 0.506, 'late': 0.522},
                    }},
                },
                412: {
                    'id': 412, 'primaryLane': 'utility',
                    'tags': {'damage': 'ap', 'frontline': True, 'engage': True},
                    'lanes': {'utility': {
                        'curve': {'early': 0.515, 'mid': 0.505, 'late': 0.495},
                    }},
                },
                # Solo laners: Darius (122), Pantheon (80)
                122: {
                    'id': 122, 'primaryLane': 'top',
                    'tags': {'damage': 'ad', 'frontline': True, 'engage': False},
                    'lanes': {'top': {
                        'curve': {'early': 0.525, 'mid': 0.502, 'late': 0.488},
                        'soloKills': {'80': {'rate': 0.541, 'games': 160, 'winRate': 0.518}},
                    }},
                },
                80: {
                    'id': 80, 'primaryLane': 'top',
                    'tags': {'damage': 'ad', 'frontline': True, 'engage': True},
                    'lanes': {'top': {
                        'curve': {'early': 0.540, 'mid': 0.500, 'late': 0.460},
                    }},
                },
            },
            bot_synergies=ri.merge_bot_synergies(
                [
                    {'adcId': 222, 'supportId': 201, 'winRate': 0.5957, 'games': 94},   # raw +7.17pt -> shrunk +2.76pt -> 强搭档
                    {'adcId': 236, 'supportId': 117, 'winRate': 0.4680, 'games': 300},  # raw -4.90pt -> shrunk -3.27pt -> 胜率偏低
                    {'adcId': 222, 'supportId': 412, 'winRate': 0.5190, 'games': 559},  # raw +0.50pt -> shrunk +0.39pt -> 常规
                ],
                adc_base_wrs={222: 0.5090, 236: 0.5090},
                sup_base_wrs={201: 0.5150, 117: 0.5080, 412: 0.5050},
            ),
        )

    def test_authoritative_loading_and_2999_lanes_override_wrong_bp_guesses(self):
        """Official gameflow selectedPosition & 2999 position strictly override wrong BP lane guesses."""
        import game_states
        import ranked_stats as rs

        # BP guessed wrong: enemy Pantheon (80) was guessed as 'utility', enemy Thresh (412) as 'top',
        # and local player (122) had stale BP lane 'jungle' after a last-second role swap!
        wrong_bp = {
            'myChampionId': 122,
            'myLane': 'jungle',
            'allyLanes': {122: 'jungle', 64: 'top', 103: 'middle', 222: 'bottom', 201: 'utility'},
            'enemyLanes': {80: 'utility', 59: 'jungle', 61: 'middle', 236: 'bottom', 412: 'top'},
        }
        # 1. Loading gameflow session reveals official selectedPosition (Pantheon is TOP, Thresh is UTILITY, I am TOP!)
        gameflow = {
            'phase': 'GameStart',
            'gameData': {
                'queue': {'id': 420, 'type': 'RANKED_SOLO_5x5', 'gameMode': 'CLASSIC'},
                'teamOne': [
                    {'championId': 122, 'selectedPosition': 'TOP', 'riotId': 'Me#KR1'},
                    {'championId': 64, 'selectedPosition': 'JUNGLE'},
                    {'championId': 103, 'selectedPosition': 'MIDDLE'},
                    {'championId': 222, 'selectedPosition': 'BOTTOM'},
                    {'championId': 201, 'selectedPosition': 'UTILITY'},
                ],
                'teamTwo': [
                    {'championId': 80, 'selectedPosition': 'TOP'},
                    {'championId': 59, 'selectedPosition': 'JUNGLE'},
                    {'championId': 61, 'selectedPosition': 'MIDDLE'},
                    {'championId': 236, 'selectedPosition': 'BOTTOM'},
                    {'championId': 412, 'selectedPosition': 'UTILITY'},
                ],
            },
        }
        res_gf = ri.resolve_authoritative_match_lanes(
            122, gameflow_session=gameflow, bp_lanes=wrong_bp,
        )
        self.assertTrue(res_gf['authoritative'])
        self.assertEqual(res_gf['source'], 'gameflow')
        self.assertEqual(res_gf['myLane'], 'top')
        self.assertEqual(res_gf['enemyChampionId'], 80)
        self.assertEqual(res_gf['enemiesByLane']['top'], 80)
        self.assertEqual(res_gf['enemiesByLane']['utility'], 412)

        # 2. Live 2999 playerlist overrides even gameflow if players swapped after loading!
        live_pl = [
            {'championId': 122, 'team': 'ORDER', 'position': 'TOP', 'riotId': 'Me#KR1'},
            {'championId': 64, 'team': 'ORDER', 'position': 'JUNGLE'},
            {'championId': 103, 'team': 'ORDER', 'position': 'MIDDLE'},
            {'championId': 222, 'team': 'ORDER', 'position': 'BOTTOM'},
            {'championId': 201, 'team': 'ORDER', 'position': 'UTILITY'},
            {'championId': 80, 'team': 'CHAOS', 'position': 'MIDDLE'},  # swapped to mid in 2999
            {'championId': 61, 'team': 'CHAOS', 'position': 'TOP'},     # swapped to top in 2999
            {'championId': 59, 'team': 'CHAOS', 'position': 'JUNGLE'},
            {'championId': 236, 'team': 'CHAOS', 'position': 'BOTTOM'},
            {'championId': 412, 'team': 'CHAOS', 'position': 'UTILITY'},
        ]
        res_live = ri.resolve_authoritative_match_lanes(
            122, live_playerlist=live_pl, gameflow_session=gameflow, bp_lanes=wrong_bp,
        )
        self.assertTrue(res_live['authoritative'])
        self.assertEqual(res_live['source'], 'live_2999')
        self.assertEqual(res_live['enemiesByLane']['top'], 61)
        self.assertEqual(res_live['enemiesByLane']['middle'], 80)
        self.assertEqual(res_live['enemyChampionId'], 61)

        # extract_gameflow_players also prefers live 2999 position over gameflow selectedPosition!
        extracted = rs.extract_gameflow_players(gameflow, live_playerlist=live_pl, self_champion_id=122)
        t2_by_cid = {p['championId']: p['position'] for p in extracted['teamTwo']}
        self.assertEqual(t2_by_cid[61], 'top')
        self.assertEqual(t2_by_cid[80], 'middle')

        # gameflow_roster attaches allyLanes/enemyLanes when selectedPosition is present
        roster = game_states.gameflow_roster(
            gameflow,
            {'selfChampionId': 122, 'team': [{'championId': cid} for cid in (122, 64, 103, 222, 201)]},
        )
        self.assertEqual(roster['allyLanes'][122], 'top')
        self.assertEqual(roster['enemyLanes'][80], 'top')
        self.assertEqual(roster['enemyLanes'][412], 'utility')

        # 3. Graceful fallback to BP lanes when official positions are absent (e.g. custom mode)
        res_fb = ri.resolve_authoritative_match_lanes(122, bp_lanes=wrong_bp)
        self.assertFalse(res_fb['authoritative'])
        self.assertEqual(res_fb['source'], 'bp_fallback')
        self.assertEqual(res_fb['myLane'], 'jungle')
        self.assertEqual(res_fb['enemyChampionId'], 59)

        # 4. Tab equipment gold + overlay ~ card both synchronize to authoritative lanes!
        t1_raw = [{'championId': 122, 'position': 'jungle', 'status': 'hidden'},
                  {'championId': 64, 'position': 'top', 'status': 'hidden'}]
        t2_raw = [{'championId': 80, 'position': 'utility', 'status': 'hidden'},
                  {'championId': 412, 'position': 'top', 'status': 'hidden'}]
        t1_auth, t2_auth = ri.apply_authoritative_lanes_to_teams(t1_raw, t2_raw, res_gf)
        self.assertEqual(t1_auth[0]['position'], 'top')
        self.assertEqual(t2_auth[0]['position'], 'top')
        self.assertEqual(t2_auth[1]['position'], 'utility')
        # Tab lane-opponent lookup now pairs Darius (top) against Pantheon (top), NOT Thresh!
        self.assertEqual(stats_ui._find_lane_opponent(t1_auth[0], t2_auth, 0)['championId'], 80)

    def test_bot_synergy_parsing_merging_filtering_and_bayesian_smoothed_labels(self):
        """OP.GG botSynergies applies Bayesian shrinkage `rawDelta * games / (games + 150)` and plain labels."""
        adc_payload = {
            'data': [
                # Jinx + Braum small sample (94 games): raw ~+6.4pt -> shrunk ~+2.5pt -> 强搭档
                {'champion_id': 222, 'position': 'ADC', 'synergy_champion_id': 201, 'synergy_position': 'SUPPORT', 'play': 94, 'win': 55},
                # Jinx + Thresh medium sample: raw +1.73pt -> shrunk +1.36pt -> 常规 (< +2.0pt)
                {'champion_id': 222, 'position': 'ADC', 'synergy_champion_id': 412, 'synergy_position': 'SUPPORT', 'play': 559, 'win': 297},
                {'champion_id': 222, 'position': 'ADC', 'synergy_champion_id': 902, 'synergy_position': 'SUPPORT', 'play': 20, 'win': 14},  # < 30 filtered!
                {'champion_id': 222, 'position': 'ADC', 'synergy_champion_id': 3, 'synergy_position': 'MID', 'play': 102, 'win': 45},        # MID filtered!
            ]
        }
        kaisa_payload = {
            'data': [
                # Kai'Sa + Nautilus large sample (1855 games): raw ~-1.6pt -> shrunk ~-1.5pt -> 常规 (> -2.0pt)
                {'champion_id': 145, 'position': 'ADC', 'synergy_champion_id': 111, 'synergy_position': 'SUPPORT', 'play': 1855, 'win': 915},
            ]
        }
        sup_payload = {
            'data': [
                # Bidirectional duplicate with smaller sample (80 < 94) -> must keep 94!
                {'champion_id': 201, 'position': 'SUPPORT', 'synergy_champion_id': 222, 'synergy_position': 'ADC', 'play': 80, 'win': 40},
                # Large-sample clearly weak duo (Lucian + Braum: 300 games, 46.0% vs 52.4% -> raw -6.4pt -> shrunk -4.27pt -> 胜率偏低)
                {'champion_id': 201, 'position': 'SUPPORT', 'synergy_champion_id': 236, 'synergy_position': 'ADC', 'play': 300, 'win': 138},
                # Non-ADC partner filtered!
                {'champion_id': 201, 'position': 'SUPPORT', 'synergy_champion_id': 64, 'synergy_position': 'JUNGLE', 'play': 200, 'win': 110},
            ]
        }
        rows = (
            ri.parse_opgg_bot_synergies(222, 'bottom', adc_payload, min_games=30)
            + ri.parse_opgg_bot_synergies(145, 'bottom', kaisa_payload, min_games=30)
            + ri.parse_opgg_bot_synergies(201, 'utility', sup_payload, min_games=30)
        )
        merged = ri.merge_bot_synergies(
            rows,
            adc_base_wrs={222: 0.5090, 236: 0.5090, 145: 0.5040},
            sup_base_wrs={201: 0.5150, 412: 0.5050, 111: 0.5050},
            min_games=30,
        )
        self.assertEqual(set(merged.keys()), {'222:201', '222:412', '236:201', '145:111'})
        # Larger bidirectional sample kept (94 vs 80)
        self.assertEqual(merged['222:201']['games'], 94)
        self.assertAlmostEqual(merged['222:201']['winRate'], 55 / 94, places=4)
        self.assertAlmostEqual(merged['222:201']['expectedWr'], 0.5240, places=4)
        expected_raw = round(55 / 94 - 0.5240, 4)
        expected_shrunk = ri.shrink_synergy_delta(55 / 94 - 0.5240, 94)
        self.assertAlmostEqual(merged['222:201']['synergyDelta'], expected_raw, places=4)
        self.assertAlmostEqual(merged['222:201']['shrunkDelta'], expected_shrunk, places=4)
        # Small sample 94 games shrunk from ~+6.1pt down to ~+2.35pt (never inflated!)
        self.assertLess(merged['222:201']['shrunkDelta'], 0.030)
        self.assertGreaterEqual(merged['222:201']['shrunkDelta'], 0.020)

        snap = ri.build_insights_snapshot({}, bot_synergies=merged)
        pos_syn = ri.lookup_bot_synergy(snap, 222, 201)
        self.assertEqual(pos_syn['label'], '强搭档')
        self.assertEqual(pos_syn['tone'], 'pos')

        neg_syn = ri.lookup_bot_synergy(snap, 236, 201)
        self.assertEqual(neg_syn['label'], '胜率偏低')
        self.assertEqual(neg_syn['tone'], 'neg')

        # Kai'Sa + Nautilus (1855 games, raw ~-1.6pt -> shrunk ~-1.5pt) MUST be '常规'!
        kaisa_naut = ri.lookup_bot_synergy(snap, 145, 111)
        self.assertEqual(kaisa_naut['label'], '常规')
        self.assertEqual(kaisa_naut['tone'], 'neutral')
        self.assertGreater(kaisa_naut['shrunkDelta'], -0.020)

        mid_syn = ri.lookup_bot_synergy(snap, 222, 412)
        self.assertEqual(mid_syn['label'], '常规')
        self.assertIsNone(ri.lookup_bot_synergy(snap, 222, 999))

    def test_all_5_lane_ally_synergies_parsing_dedup_and_lookup(self):
        """All 5 lanes OP.GG /synergies parser filters ALL/same-lane/<30, deduplicates symmetrically & shrinks."""
        mid_payload = {
            'data': [
                {'champion_id': 268, 'position': 'MID', 'synergy_champion_id': 64, 'synergy_position': 'JUNGLE', 'play': 300, 'win': 168},
                {'champion_id': 268, 'position': 'MID', 'synergy_champion_id': 122, 'synergy_position': 'TOP', 'play': 150, 'win': 84},
                {'champion_id': 268, 'position': 'MID', 'synergy_champion_id': 99, 'synergy_position': 'ALL', 'play': 500, 'win': 260},       # ALL filtered
                {'champion_id': 268, 'position': 'MID', 'synergy_champion_id': 103, 'synergy_position': 'MID', 'play': 200, 'win': 110},     # same lane filtered
                {'champion_id': 268, 'position': 'MID', 'synergy_champion_id': 51, 'synergy_position': 'ADC', 'play': 20, 'win': 15},        # < 30 filtered
            ]
        }
        jg_payload = {
            'data': [
                # Symmetric duplicate with smaller sample (120 < 300) -> must keep 300!
                {'champion_id': 64, 'position': 'JUNGLE', 'synergy_champion_id': 268, 'synergy_position': 'MID', 'play': 120, 'win': 50},
            ]
        }
        rows = (
            ri.parse_opgg_ally_synergies(268, 'middle', mid_payload, min_games=30)
            + ri.parse_opgg_ally_synergies(64, 'jungle', jg_payload, min_games=30)
        )
        merged = ri.merge_ally_synergies(
            rows,
            lane_base_wrs={(268, 'middle'): 0.50, (64, 'jungle'): 0.51, (122, 'top'): 0.51},
            min_games=30,
        )
        self.assertEqual(len(merged), 2)
        snap = ri.build_insights_snapshot({}, ally_synergies=merged)
        # Symmetric lookup in either argument order returns identical result
        a = ri.lookup_ally_synergy(snap, 268, 'middle', 64, 'jungle')
        b = ri.lookup_ally_synergy(snap, 64, 'jungle', 268, 'middle')
        self.assertIsNotNone(a)
        self.assertEqual(a, b)
        self.assertEqual(a['games'], 300)
        # 168/300 = 0.56, expected = 0.51 -> raw = +0.05 -> shrunk = 0.05 * 300 / 450 = +0.0333
        self.assertAlmostEqual(a['rawDelta'], 0.05, places=4)
        self.assertAlmostEqual(a['shrunkDelta'], round(0.05 * 300 / 450, 4), places=4)

    def test_bot_duo_card_for_adc_and_support_vs_solo_card_for_top_and_rendering(self):
        """ADC & Support trigger kind='bot_duo' with both matchups & synergies; Top keeps kind='solo'."""
        insights = self._sample_bot_insights()
        counter_snap = {
            'schemaVersion': 1, 'source': 'dual',
            'champions': {
                '236': {'id': 236, 'lanes': {'bottom': {'counters': [{'championId': 222, 'delta': 0.014}]}}},
                '117': {'id': 117, 'lanes': {'utility': {'counters': [{'championId': 201, 'delta': 0.019}]}}},
                '80': {'id': 80, 'lanes': {'top': {'counters': [{'championId': 122, 'delta': 0.012}]}}},
            },
        }
        live_pl = [
            {'championId': 122, 'team': 'ORDER', 'position': 'TOP'},
            {'championId': 64, 'team': 'ORDER', 'position': 'JUNGLE'},
            {'championId': 103, 'team': 'ORDER', 'position': 'MIDDLE'},
            {'championId': 222, 'team': 'ORDER', 'position': 'BOTTOM'},
            {'championId': 201, 'team': 'ORDER', 'position': 'UTILITY'},
            {'championId': 80, 'team': 'CHAOS', 'position': 'TOP'},
            {'championId': 59, 'team': 'CHAOS', 'position': 'JUNGLE'},
            {'championId': 61, 'team': 'CHAOS', 'position': 'MIDDLE'},
            {'championId': 236, 'team': 'CHAOS', 'position': 'BOTTOM'},
            {'championId': 117, 'team': 'CHAOS', 'position': 'UTILITY'},
        ]

        # 1. Local player is ADC (Jinx 222) -> bot_duo with myLane='bottom'
        adc_card = ri.build_ranked_matchup_card(
            222, live_playerlist=live_pl, insights=insights, counter_snapshot=counter_snap,
        )
        self.assertEqual(adc_card['kind'], 'bot_duo')
        self.assertEqual(adc_card['myLane'], 'bottom')
        self.assertEqual(adc_card['adcMatchup']['myChampionId'], 222)
        self.assertEqual(adc_card['adcMatchup']['enemyChampionId'], 236)
        self.assertAlmostEqual(adc_card['adcMatchup']['mySoloKillRate'], 0.448, places=4)
        self.assertAlmostEqual(adc_card['adcMatchup']['enemySoloKillRate'], 0.552, places=4)
        self.assertEqual(adc_card['supportMatchup']['myChampionId'], 201)
        self.assertEqual(adc_card['supportMatchup']['enemyChampionId'], 117)
        self.assertAlmostEqual(adc_card['supportMatchup']['mySoloKillRate'], 0.538, places=4)
        self.assertAlmostEqual(adc_card['supportMatchup']['enemySoloKillRate'], 0.462, places=4)
        self.assertEqual(adc_card['allySynergy']['label'], '强搭档')
        self.assertEqual(adc_card['enemySynergy']['label'], '胜率偏低')

        # 2. Local player is Support (Braum 201) -> bot_duo with myLane='utility'
        sup_card = ri.build_ranked_matchup_card(
            201, live_playerlist=live_pl, insights=insights, counter_snapshot=counter_snap,
        )
        self.assertEqual(sup_card['kind'], 'bot_duo')
        self.assertEqual(sup_card['myLane'], 'utility')
        self.assertEqual(sup_card['adcMatchup']['myChampionId'], 222)
        self.assertEqual(sup_card['supportMatchup']['myChampionId'], 201)

        # 3. Local player is Top (Darius 122) -> stays kind='solo' (zero regression!)
        top_card = ri.build_ranked_matchup_card(
            122, live_playerlist=live_pl, insights=insights, counter_snapshot=counter_snap,
        )
        self.assertEqual(top_card['kind'], 'solo')
        self.assertEqual(top_card['myChampionId'], 122)
        self.assertEqual(top_card['enemyChampionId'], 80)
        self.assertAlmostEqual(top_card['mySoloKillRate'], 0.541, places=4)
        self.assertAlmostEqual(top_card['enemySoloKillRate'], 0.459, places=4)

        # 3b. Plain-language matchup delta wording & tug-of-war left=me / right=enemy rendering check
        self.assertEqual(matchup_ui.format_matchup_delta_label(0.009), ('打他 +0.9%', 'pos'))
        self.assertEqual(matchup_ui.format_matchup_delta_label(-0.021), ('难打 -2.1%', 'neg'))
        self.assertEqual(matchup_ui.format_matchup_delta_label(0.002), ('五五开', 'neutral'))
        self.assertEqual(matchup_ui.solo_kill_status_tag(0.44), ('被压', 'neg'))
        self.assertEqual(matchup_ui.solo_kill_status_tag(0.55), ('压制', 'pos'))
        self.assertEqual(matchup_ui.solo_kill_status_tag(0.50), ('均势', 'neutral'))

        drawn_bot: list[str] = []
        orig_draw0 = matchup_ui.hx.draw_mixed_text

        def _spy_bot_draw(draw, x, cy, text, *args, **kwargs):
            drawn_bot.append(text)
            return orig_draw0(draw, x, cy, text, *args, **kwargs)

        with patch.object(matchup_ui.hx, 'draw_mixed_text', side_effect=_spy_bot_draw):
            matchup_ui.render_matchup_card(adc_card, 1920, 1080)
        # Left is ALWAYS me (`我 45%`), right is ALWAYS enemy (`55% 敌`)
        self.assertIn('我 45%', drawn_bot)
        self.assertIn('55% 敌', drawn_bot)
        self.assertIn('被压', drawn_bot)
        self.assertIn('打他 +1.4%', drawn_bot)
        self.assertIn('压制', drawn_bot)
        self.assertTrue(any('强搭档' in t for t in drawn_bot))
        self.assertTrue(any('胜率偏低' in t for t in drawn_bot))
        self.assertFalse(any('相得益彰' in t or '配合偏弱' in t for t in drawn_bot))

        # 4. Render bot_duo card at 1080p & 2K — centered widescreen dual-column safe zone, no exceptions
        for vw, vh in ((1920, 1080), (2560, 1440)):
            rendered_adc = matchup_ui.render_matchup_card(adc_card, vw, vh)
            rendered_sup = matchup_ui.render_matchup_card(sup_card, vw, vh)
            self.assertIsNotNone(rendered_adc)
            self.assertIsNotNone(rendered_sup)
            img_a, (ax, ay) = rendered_adc
            img_s, _ = rendered_sup
            self.assertLessEqual(abs((ax + img_a.width // 2) - vw // 2), 2)
            self.assertGreaterEqual(ay, round(vh * 0.16))
            self.assertLessEqual(ay + img_a.height, round(vh * 0.72))
            if (vw, vh) == (1920, 1080):
                self.assertTrue(860 <= img_a.width <= 920, f'Unexpected bot-duo width: {img_a.width}')
                self.assertTrue(390 <= img_a.height <= 430, f'Unexpected bot-duo height: {img_a.height}')
            # Highlighted local lane differs visually between bottom & utility
            self.assertNotEqual(img_a.tobytes(), img_s.tobytes())

        # 5. Niche duo missing sample degrades silently to '暂无组合样本' without error
        niche_card = dict(adc_card, allySynergy=None, enemySynergy=None)
        captured: list[str] = []
        orig_draw = matchup_ui.hx.draw_mixed_text

        def _spy_draw(draw, x, cy, text, *args, **kwargs):
            captured.append(text)
            return orig_draw(draw, x, cy, text, *args, **kwargs)

        with patch.object(matchup_ui.hx, 'draw_mixed_text', side_effect=_spy_draw):
            rendered_niche = matchup_ui.render_matchup_card(niche_card, 1920, 1080)
        self.assertIsNotNone(rendered_niche)
        self.assertEqual(captured.count('暂无组合样本'), 2)

    def test_overlay_tab_and_matchup_both_switch_to_authoritative_lanes_in_game(self):
        """End-to-end Shower.refresh_ranked_tab & refresh_ranked_matchup use authoritative 2999 lanes over BP."""
        insights = self._sample_bot_insights()
        with patch.dict(sys.modules, _overlay_stubs()):
            import overlay
            from playbook_overlay import GamePreferences

            sh = object.__new__(overlay.Shower)
            mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
            sh.settings = GamePreferences(ranked_stats_enabled=True, ranked_matchup_card_enabled=True)
            sh.ranked_bp_final_lanes = {
                'myChampionId': 222,
                'myLane': 'middle',  # Stale/wrong BP lane!
                'allyLanes': {222: 'middle', 201: 'top'},
                'enemyLanes': {236: 'top', 117: 'middle'},
            }
            sh.ranked_loading_roster_cache = None
            sh.ranked_tab_panel = Mock(visible=False, desired=False)
            sh.ranked_tab_panel.show_decoration.return_value = True
            sh.ranked_tab_key = None
            sh.ranked_matchup_panel = Mock(visible=False, desired=False)
            sh.ranked_matchup_panel.show_decoration.return_value = True
            sh.ranked_matchup_key = None

            live_pl = [
                {'championId': 222, 'team': 'ORDER', 'position': 'BOTTOM'},
                {'championId': 201, 'team': 'ORDER', 'position': 'UTILITY'},
                {'championId': 236, 'team': 'CHAOS', 'position': 'BOTTOM'},
                {'championId': 117, 'team': 'CHAOS', 'position': 'UTILITY'},
            ]
            match_snap = {
                'phase': 'match',
                'queueId': 420,
                'teamOne': [
                    {'championId': 222, 'position': 'middle', 'status': 'hidden'},
                    {'championId': 201, 'position': 'top', 'status': 'hidden'},
                ],
                'teamTwo': [
                    {'championId': 236, 'position': 'top', 'status': 'hidden'},
                    {'championId': 117, 'position': 'middle', 'status': 'hidden'},
                ],
            }
            svc = Mock()
            svc.request_match.return_value = match_snap
            svc.current.return_value = match_snap
            svc.current_live_playerlist.return_value = live_pl
            svc.request_live_item_gold.return_value = {
                'orderTotal': 4000, 'chaosTotal': 3000,
                'byChampionId': {222: 2600, 201: 1400, 236: 1800, 117: 1200},
                'byTeamChampion': {('ORDER', 222): 2600, ('ORDER', 201): 1400, ('CHAOS', 236): 1800, ('CHAOS', 117): 1200},
            }
            sh.ranked_stats = svc
            owner = Mock(target_hwnd=10, target_rect=(0, 0, 1920, 1080), mon=mon)
            state = {'state': 'in_game', 'queueId': 420, 'gameMode': 'CLASSIC', 'heroId': 222}

            # 1. Tab board receives authoritative bottom/utility positions (not stale middle/top)!
            captured_tab = {}
            orig_tab = stats_ui.render_tab_ranked_board

            def _spy_tab(t1, t2, *a, **kw):
                captured_tab['t1'] = t1
                captured_tab['t2'] = t2
                return orig_tab(t1, t2, *a, **kw)

            with patch('ranked_stats_views.render_tab_ranked_board', side_effect=_spy_tab):
                sh.refresh_ranked_tab(owner, state, True, True, fresh=True)
            self.assertEqual({p['championId']: p['position'] for p in captured_tab['t1']}, {222: 'bottom', 201: 'utility'})
            self.assertEqual({p['championId']: p['position'] for p in captured_tab['t2']}, {236: 'bottom', 117: 'utility'})

            # 2. `~` matchup card switches from wrong BP 'middle' to authoritative 'bot_duo' (bottom + utility)!
            captured_card = {}
            orig_render = matchup_ui.render_matchup_card

            def _spy_card(card, *a, **kw):
                captured_card['card'] = card
                return orig_render(card, *a, **kw)

            with patch('ranked_insights.load_insights_snapshot', return_value=insights), \
                 patch('ranked_matchup_overlay.render_matchup_card', side_effect=_spy_card):
                sh.refresh_ranked_matchup(owner, state, True, True, fresh=True)
            self.assertEqual(captured_card['card']['kind'], 'bot_duo')
            self.assertEqual(captured_card['card']['myLane'], 'bottom')
            self.assertEqual(captured_card['card']['enemyAdcId'], 236)
            self.assertEqual(captured_card['card']['enemySupportId'], 117)

    def test_estimate_bot_2v2_outlook_math_sign_preservation_and_rendering(self):
        """Additive 2v2 outlook math: consistent sign preservation (no sign flip on losing lanes + tiny synergy)."""
        # 1. Anti-example: BOTH lanes lose matchup (ADC 45.5%, Sup 46.5% -> avg 46.0%) + small ally synergy edge (+0.8pt)
        #    MUST remain <= 47.5% ('偏劣', tone='neg') and never invert sign!
        anti = ri.estimate_bot_2v2_outlook(
            {'matchupWinRate': 0.455, 'matchupDelta': -0.045},
            {'matchupWinRate': 0.465, 'matchupDelta': -0.035},
            {'synergyDelta': 0.012, 'winRate': 0.560},
            {'synergyDelta': 0.004, 'winRate': 0.490},
        )
        self.assertIsNotNone(anti)
        self.assertAlmostEqual(anti['laneAvg'], 0.460, places=4)
        self.assertAlmostEqual(anti['synergyShift'], 0.008, places=4)
        self.assertAlmostEqual(anti['winRate'], 0.468, places=4)
        self.assertEqual(anti['label'], '偏劣')
        self.assertEqual(anti['tone'], 'neg')
        self.assertTrue(anti['hasFullSynergy'])
        self.assertTrue(anti['estimated'])
        self.assertEqual(anti['note'], '不含跨位克制')

        # 2. Positive advantage: delta fallback when matchupWinRate omitted
        pos = ri.estimate_bot_2v2_outlook(
            {'matchupDelta': 0.015},   # 0.515
            {'matchupDelta': 0.025},   # 0.525 -> avg 0.520
            {'synergyDelta': 0.030},
            {'synergyDelta': -0.010},  # shift +0.040 -> 0.560
        )
        self.assertAlmostEqual(pos['winRate'], 0.560, places=4)
        self.assertEqual(pos['label'], '偏优')
        self.assertEqual(pos['tone'], 'pos')

        # 3. Single-lane fallback + partial synergy + neutral band
        mid = ri.estimate_bot_2v2_outlook(
            {'matchupWinRate': 0.505},
            None,
            {'synergyDelta': 0.005},
            None,
        )
        self.assertAlmostEqual(mid['winRate'], 0.510, places=4)
        self.assertEqual(mid['label'], '均势')
        self.assertEqual(mid['tone'], 'neutral')
        self.assertFalse(mid['hasFullSynergy'])

        # 4. Clamping bounds [0.25, 0.75], small-sample Bayesian shrinkage in 2v2, and empty input returns None
        hi = ri.estimate_bot_2v2_outlook({'matchupWinRate': 0.70}, {'matchupWinRate': 0.70}, {'synergyDelta': 0.20}, {'synergyDelta': -0.10})
        lo = ri.estimate_bot_2v2_outlook({'matchupWinRate': 0.30}, {'matchupWinRate': 0.30}, {'synergyDelta': -0.20}, {'synergyDelta': 0.10})
        self.assertEqual(hi['winRate'], 0.75)
        self.assertEqual(lo['winRate'], 0.25)
        self.assertIsNone(ri.estimate_bot_2v2_outlook(None, None, None, None))

        # Small-sample raw +6.4pt (94 games) MUST use shrunkDelta (+2.47pt) in 2v2 calculation!
        shrunk_est = ri.estimate_bot_2v2_outlook(
            {'matchupWinRate': 0.500},
            {'matchupWinRate': 0.500},
            {'synergyDelta': 0.064, 'games': 94},
            {'synergyDelta': -0.016, 'games': 1855},
        )
        expected_shift = ri.shrink_synergy_delta(0.064, 94) - ri.shrink_synergy_delta(-0.016, 1855)
        self.assertAlmostEqual(shrunk_est['synergyShift'], round(expected_shift, 4), places=4)
        self.assertLess(shrunk_est['winRate'], 0.545)

        # 5. End-to-end bot_duo card includes outlook2v2 and renders '2v2 综合估算' + '不含跨位克制' cleanly!
        insights = self._sample_bot_insights()
        live_pl = [
            {'championId': 222, 'team': 'ORDER', 'position': 'BOTTOM'},
            {'championId': 201, 'team': 'ORDER', 'position': 'UTILITY'},
            {'championId': 236, 'team': 'CHAOS', 'position': 'BOTTOM'},
            {'championId': 117, 'team': 'CHAOS', 'position': 'UTILITY'},
        ]
        card = ri.build_ranked_matchup_card(222, live_playerlist=live_pl, insights=insights)
        self.assertIsNotNone(card['outlook2v2'])
        self.assertEqual(card['outlook2v2']['note'], '不含跨位克制')

        captured: list[str] = []
        orig_draw = matchup_ui.hx.draw_mixed_text

        def _spy_draw(draw, x, cy, text, *args, **kwargs):
            captured.append(text)
            return orig_draw(draw, x, cy, text, *args, **kwargs)

        with patch.object(matchup_ui.hx, 'draw_mixed_text', side_effect=_spy_draw):
            rendered = matchup_ui.render_matchup_card(card, 1920, 1080)
        self.assertIsNotNone(rendered)
        img, (ax, ay) = rendered
        self.assertLessEqual(ay + img.height, round(1080 * 0.70))
        self.assertIn('2v2 综合估算', captured)
        self.assertIn('不含跨位克制', captured)
        self.assertTrue(any('% ' in t for t in captured))

    def test_v5_tab_center_axis_gold_clash_mirrored_and_hidden_player_gold(self):
        """v5 Tab banner: esports center-axis team/lane gold clash, mirrored rows, hidden player still shows gold."""
        import numpy as np
        import ranked_preview as rp

        snap = rp.build_preview_loading_snapshot()
        drawn: list[str] = []
        orig_draw = stats_ui.hx.draw_mixed_text

        def _spy_tab_draw(draw, x, cy, text, *args, **kwargs):
            drawn.append(text)
            return orig_draw(draw, x, cy, text, *args, **kwargs)

        with patch.object(stats_ui.hx, 'draw_mixed_text', side_effect=_spy_tab_draw):
            rendered = stats_ui.render_tab_ranked_board(
                snap['teamOne'], snap['teamTwo'], 1920, 1080,
                queue_id=420, item_gold=snap['itemGold'],
            )
        self.assertIsNotNone(rendered)
        img, (ax, ay) = rendered
        # Safe dimensions at 1080p: wide ~1120-1240px, compact height ~196-214px (never covering scoreboard)
        self.assertTrue(1120 <= img.width <= 1240, f'Unexpected Tab width: {img.width}')
        self.assertTrue(196 <= img.height <= 214, f'Unexpected Tab height: {img.height}')
        self.assertLessEqual(abs((ax + img.width // 2) - 1920 // 2), 2)
        self.assertLessEqual(ay + img.height, 232)

        # Frameless alpha-feathered left/right wings
        alpha = np.asarray(img)[:, :, 3]
        self.assertLess(int(alpha[img.height // 2, 0]), 20)
        self.assertLess(int(alpha[img.height // 2, img.width - 1]), 20)
        self.assertGreater(int(alpha[img.height // 2, img.width // 2]), 200)

        # Golden C-position team gold clash (zero filler header prose, vector lead arrows + pure numerals)
        self.assertNotIn('单双排战绩速览', drawn)
        self.assertIn('22.9k', drawn)
        self.assertIn('19.8k', drawn)
        self.assertIn('+3.1k', drawn)
        # Per-lane center-axis gold diffs + hidden Thresh (3.2k vs 2.5k -> +0.7k) still displayed!
        self.assertIn('隐藏/暂无', drawn)
        self.assertIn('3.2k', drawn)
        self.assertIn('+1.2k', drawn)
        self.assertIn('+0.7k', drawn)
        # No Unicode tofu-prone arrows passed to font renderer
        self.assertFalse(any('◀' in t or '▶' in t for t in drawn))

        # Preview controller keeps centered ~ card cleanly below Tab banner when showing both together
        mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080, 'is_primary': True}
        panels = {}

        class _MiniPanel:
            def __init__(self, m, **_kw):
                self.mon = m
                self.visible = self.desired = False
                self.inline_anchor = (0, 0)
                self.last_image = None
            def show_decoration(self, im):
                self.last_image = im
                self.visible = self.desired = True
                return True
            def hide(self):
                self.visible = self.desired = False
            def close(self):
                self.hide()

        ctrl = rp.RankedPreviewController([mon], panel_factory=_MiniPanel)
        ctrl._render_ingame(force=True)
        tab_bot = ctrl.ingame_tab.inline_anchor[1] + ctrl.ingame_tab.last_image.height
        matchup_top = ctrl.ingame_matchup.inline_anchor[1]
        self.assertGreaterEqual(matchup_top, tab_bot + 10)
        ctrl.close()


if __name__ == '__main__':
    unittest.main()
