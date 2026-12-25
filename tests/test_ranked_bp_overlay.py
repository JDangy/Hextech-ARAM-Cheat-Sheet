"""Offline unit tests for Ranked BP outer counter strip geometry, screen-edge clamping,
native Hextech visual distinction (consensus vs single-source), loading/Tab views, and settings.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.append(str(ROOT / 'src'))

import ranked_bp_overlay as bp_ui
import ranked_stats_views as stats_ui


class BpOuterStripGeometryAndRenderingTests(unittest.TestCase):
    def test_outer_strip_alignment_and_screen_edge_clamping(self):
        monitor = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}

        # Centered 1280x720 client -> ample space on both sides -> mode='outer'
        centered = (320, 180, 1600, 900)
        left_geo = bp_ui.compute_strip_geometry(monitor, centered, 'left')
        right_geo = bp_ui.compute_strip_geometry(monitor, centered, 'right')
        self.assertEqual(left_geo['mode'], 'outer')
        self.assertEqual(right_geo['mode'], 'outer')
        self.assertLessEqual(left_geo['x'] + left_geo['width'], centered[0])
        self.assertGreaterEqual(right_geo['x'], centered[2])
        self.assertEqual(len(left_geo['slotBands']), 5)
        self.assertEqual(left_geo['y'], right_geo['y'])

        # Client flush against left edge -> left strip clamps cleanly inside monitor!
        flush_left = (0, 100, 1280, 820)
        clamped_left = bp_ui.compute_strip_geometry(monitor, flush_left, 'left')
        self.assertEqual(clamped_left['mode'], 'clamped-compact')
        self.assertGreaterEqual(clamped_left['x'], monitor['left'])
        self.assertLessEqual(clamped_left['x'] + clamped_left['width'], monitor['left'] + monitor['width'])

        # Client flush against right & bottom edges -> right strip stays strictly inside monitor!
        flush_rb = (640, 420, 1920, 1140)
        clamped_right = bp_ui.compute_strip_geometry(monitor, flush_rb, 'right')
        self.assertEqual(clamped_right['mode'], 'clamped-compact')
        self.assertGreaterEqual(clamped_right['x'], monitor['left'])
        self.assertLessEqual(clamped_right['x'] + clamped_right['width'], monitor['width'])
        self.assertGreaterEqual(clamped_right['y'], monitor['top'])
        self.assertLessEqual(clamped_right['y'] + clamped_right['height'], monitor['height'])

        # Secondary monitor with negative left coordinates
        neg_mon = {'left': -1920, 'top': 0, 'width': 1920, 'height': 1080}
        neg_client = (-1920, 180, -640, 900)
        neg_left = bp_ui.compute_strip_geometry(neg_mon, neg_client, 'left')
        self.assertGreaterEqual(neg_left['x'], neg_mon['left'])
        self.assertLessEqual(neg_left['x'] + neg_left['width'], neg_mon['left'] + neg_mon['width'])

    def test_consensus_vs_fallback_ring_visual_distinction_and_flex_badge(self):
        monitor = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
        client = (320, 180, 1600, 900)
        geo = bp_ui.compute_strip_geometry(monitor, client, 'right')

        # Unlocked-only team renders None (no visual noise).
        empty_slots = [{'slot': i, 'locked': False, 'counters': []} for i in range(5)]
        self.assertIsNone(bp_ui.render_bp_counter_strip(empty_slots, geo))

        # Slot 0 locked with 1 consensus counter + 2 single-source counters, plus flex badge.
        slots = [
            {
                'slot': 0,
                'championId': 79,
                'locked': True,
                'isSelf': False,
                'lane': 'top',
                'laneLabel': '上',
                'isFlex': True,
                'showLaneBadge': True,
                'counters': [
                    {'championId': 122, 'delta': 0.042, 'consensus': True},
                    {'championId': 58, 'delta': 0.031, 'consensus': False},
                    {'championId': 86, 'delta': 0.018, 'consensus': False},
                ],
            },
            *[{'slot': i, 'locked': False, 'counters': []} for i in range(1, 5)],
        ]
        img = bp_ui.render_bp_counter_strip(slots, geo)
        self.assertIsNotNone(img)
        self.assertEqual(img.size, (geo['width'], geo['height']))

        # Check pixel colors inside slot 0 band: consensus gold ring AND fallback muted ring both present,
        # while unlocked slot 4 band preserves v5 unified full-height wing continuity (no counter rings!).
        b0_top, b0_bot = geo['slotBands'][0]
        b4_top, b4_bot = geo['slotBands'][4]
        slot4_crop = img.crop((0, b4_top, img.width, b4_bot))
        self.assertIsNotNone(slot4_crop.getchannel('A').getbbox())
        slot4_pixels = list(slot4_crop.getdata())
        self.assertNotIn(bp_ui.HEX_CONSENSUS_RING, slot4_pixels)
        self.assertNotIn(bp_ui.HEX_FALLBACK_RING, slot4_pixels)

        slot0_pixels = list(img.crop((0, b0_top, img.width, b0_bot)).getdata())
        self.assertIn(bp_ui.HEX_CONSENSUS_RING, slot0_pixels)
        self.assertIn(bp_ui.HEX_FALLBACK_RING, slot0_pixels)

    def test_flex_left_strip_renders_teammate_stats_even_before_lock(self):
        monitor = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
        client = (320, 180, 1600, 900)
        geo = bp_ui.compute_strip_geometry(monitor, client, 'left', has_stats_header=True)
        slots = [{'slot': i, 'locked': False, 'counters': [], 'isSelf': i == 0} for i in range(5)]
        allies_stats = [
            {
                'status': 'ok',
                'tierLabel': '翡翠II 48LP',
                'primaryRank': {'tier': 'EMERALD', 'games': 56, 'winRate': 0.57},
                'recentGames': 10,
                'recentWinRate': 0.70,
                'kda': 3.4,
                'streakTag': '4连胜',
                'isSelf': True,
            },
            {'status': 'hidden', 'tierLabel': '隐藏/暂无'},
        ]
        img = bp_ui.render_bp_counter_strip(slots, geo, teammate_stats=allies_stats)
        self.assertIsNotNone(img)
        self.assertEqual(img.size, (geo['width'], geo['height']))

    def test_loading_and_tab_ranked_stats_renderers(self):
        players = [
            {
                'status': 'ok',
                'championId': 157,
                'position': 'middle',
                'tierLabel': '钻石IV 12LP',
                'primaryRank': {'tier': 'DIAMOND', 'games': 90, 'winRate': 0.556},
                'recentGames': 12,
                'recentWinRate': 0.667,
                'kda': 3.8,
                'champGames': 5,
                'champWinRate': 0.80,
                'streakTag': '3连胜',
                'isSelf': True,
            },
            {'status': 'hidden', 'championId': 64, 'position': 'jungle', 'tierLabel': '隐藏/暂无'},
            {'status': 'hidden', 'championId': 122, 'position': 'top', 'tierLabel': '隐藏/暂无'},
            {'status': 'hidden', 'championId': 22, 'position': 'bottom', 'tierLabel': '隐藏/暂无'},
            {'status': 'hidden', 'championId': 412, 'position': 'utility', 'tierLabel': '隐藏/暂无'},
        ]
        # I5: Without card_row, orders by canonical SR lanes (top, jungle, middle, bottom, utility).
        ordered_lane = stats_ui.order_loading_team_players(players)
        self.assertEqual([p['championId'] for p in ordered_lane], [122, 64, 157, 22, 412])
        # I5: With physical card_row, follows exact physical column order.
        ordered_card = stats_ui.order_loading_team_players(players, card_row=[412, 22, 157, 64, 122])
        self.assertEqual([p['championId'] for p in ordered_card], [412, 22, 157, 64, 122])

        # Loading row sits strictly in the above-name 58%~70% translucent obsidian-gold band
        # (never overlapping champion names, keystone/secondary runes, portraits, spells, or card borders).
        for side in (0, 1):
            slots = stats_ui.loading_slot_rects(1920, 1080, side)
            row = stats_ui.render_loading_ranked_row(players, 1920, 1080, side)
            self.assertIsNotNone(row)
            img, (ax, ay) = row
            self.assertEqual(ay, slots[0]['band'][1])
            self.assertLess(ay + img.height, slots[0]['champNameTop'])
            self.assertLess(ay + img.height, slots[0]['runeBarTop'])
            self.assertGreaterEqual(ax, 0)
            self.assertLessEqual(ax + img.width, 1920)

        board = stats_ui.render_tab_ranked_board(players[:2], players[:2], 1920, 1080, queue_id=420)
        self.assertIsNotNone(board)
        bimg, (bx, by) = board
        self.assertGreaterEqual(bx, 0)
        self.assertLessEqual(bx + bimg.width, 1920)
        self.assertGreaterEqual(by, 0)

    def test_overlay_mode_gating_multimonitor_and_policy_revisions(self):
        """Regression tests for I1, I2, I3, I6, I7, M1, and M4."""
        import types
        from unittest.mock import Mock
        from overlay_policy import DisplayPolicy

        # M1: DisplayPolicy increments revision when queueId or gameMode changes.
        policy = DisplayPolicy()
        policy.update_state({'state': 'loading', 'heroId': 157}, 10.0)
        rev0 = policy.revision
        policy.update_state({'state': 'loading', 'heroId': 157, 'queueId': 420}, 11.0)
        self.assertGreater(policy.revision, rev0)
        rev1 = policy.revision
        policy.update_state({'state': 'loading', 'heroId': 157, 'queueId': 420, 'gameMode': 'CLASSIC'}, 12.0)
        self.assertGreater(policy.revision, rev1)

        # M4: _circle_portrait cache key includes resolved icon path.
        with patch.object(bp_ui.data, 'icon_path', side_effect=['/nonexistent/a.png', '/nonexistent/b.png']) as mocked_path:
            bp_ui._circle_portrait_at.cache_clear()
            self.assertIsNone(bp_ui._circle_portrait(157, 32))
            self.assertIsNone(bp_ui._circle_portrait(157, 32))
            self.assertEqual(mocked_path.call_count, 2)
            self.assertEqual(bp_ui._circle_portrait_at.cache_info().currsize, 2)

        # Stub optional cv2/mss/match_headliner so overlay.py can be unit-tested offline.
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

            # I3: Strict queueId gating — normal CLASSIC (400/430/None) & ARAM (450) & KIWI must NOT trigger ranked!
            self.assertTrue(overlay._is_ranked_event({'queueId': 420}))
            self.assertTrue(overlay._is_ranked_event({'queueId': 440}))
            self.assertFalse(overlay._is_ranked_event({'gameMode': 'CLASSIC'}))
            self.assertFalse(overlay._is_ranked_event({'queueId': 400, 'gameMode': 'CLASSIC'}))
            self.assertFalse(overlay._is_ranked_event({'queueId': 450, 'gameMode': 'ARAM'}))
            self.assertFalse(overlay._is_ranked_event({'gameMode': 'KIWI'}))

            # I3: Tab board hides for non-ranked modes AND stale state (fresh=False).
            sh = object.__new__(overlay.Shower)
            sh.settings = overlay.GamePreferences(ranked_stats_enabled=True)
            sh.ranked_tab_panel = Mock(desired=True, visible=True)
            sh.ranked_stats = Mock()
            owner = Mock(target_hwnd=1, target_rect=(0, 0, 1920, 1080), mon={'left': 0, 'top': 0, 'width': 1920, 'height': 1080})
            sh.refresh_ranked_tab(owner, {'state': 'in_game', 'gameMode': 'CLASSIC', 'queueId': 400}, True, True, fresh=True)
            sh.ranked_tab_panel.hide.assert_called_once()
            sh.ranked_stats.request_match.assert_not_called()
            sh.ranked_tab_panel.hide.reset_mock()
            sh.refresh_ranked_tab(owner, {'state': 'in_game', 'queueId': 420}, True, True, fresh=False)
            sh.ranked_tab_panel.hide.assert_called_once()
            sh.ranked_stats.request_match.assert_not_called()

            # I6: Cross-monitor drag updates ranked_bp_key even when target rect is identical on a new monitor.
            sh2 = object.__new__(overlay.Shower)
            sh2.settings = overlay.GamePreferences(ranked_bp_counter_enabled=True, ranked_stats_enabled=False)
            sh2.panel = Mock(desired=False, mon={'left': 0, 'top': 0, 'width': 1920, 'height': 1080})
            sh2.draft_right = sh2.draft_panel = None
            sh2.ranked_bp_left = Mock(desired=False)
            sh2.ranked_bp_right = Mock(desired=False)
            sh2.ranked_bp_key = None
            bp_ev = {'draft': {'bp': {
                'queueId': 420, 'isRanked': True, 'anonymous': True, 'bans': [],
                'myTeam': [{'slot': 0, 'championId': 157, 'locked': True, 'assignedPosition': 'middle', 'isSelf': True}],
                'theirTeam': [],
            }}}
            target = (9, (100, 100, 1380, 820), 'client')
            with patch('ranked_counter.compute_bp_counters', return_value={
                'active': True,
                'myTeam': [{'slot': 0, 'locked': True, 'championId': 157, 'counters': [{'championId': 1, 'delta': 0.05, 'consensus': True}]}],
                'theirTeam': [],
            }):
                sh2.refresh_ranked_bp(target, bp_ev, True)
                key1 = sh2.ranked_bp_key
                sh2.panel.mon = {'left': 1920, 'top': 0, 'width': 1920, 'height': 1080}
                sh2.refresh_ranked_bp(target, bp_ev, True)
                key2 = sh2.ranked_bp_key
                self.assertNotEqual(key1, key2)

            # I7: Losing client target in refresh_draft hides ranked_bp panels.
            sh2.draft_event = bp_ev
            sh2.visit = 1
            sh2.dismissed_views = {}
            sh2.panel.target_hwnd = 9
            sh2.ranked_bp_left.desired = True
            sh2.ranked_bp_right.desired = True
            sh2.frame_target = None
            sh2.refresh_draft()
            sh2.ranked_bp_left.hide.assert_called()
            sh2.ranked_bp_right.hide.assert_called()

            # I1: Non-ranked ARAM (queueId=450) draft must NOT query ranked stats or pollute render_rail.
            sh_aram = object.__new__(overlay.Shower)
            sh_aram.mode, sh_aram.visit, sh_aram.dismissed_views = 'draft', 1, {}
            sh_aram.settings = overlay.GamePreferences(ranked_stats_enabled=True, draft_routes_enabled=False, draft_rank_enabled=False)
            sh_aram.panel = Mock(view_kind='draft', target_hwnd=8, desired=False, mon={'left': 0, 'top': 0, 'width': 1920, 'height': 1080})
            sh_aram.draft_panel = sh_aram.draft_right = sh_aram.draft_layout = sh_aram.draft_slot_layout = None
            sh_aram.draft_art = sh_aram.draft_painted = None
            sh_aram.ranked_stats = Mock()
            sh_aram.content_scale = lambda *a: 1.0
            sh_aram.frame_target = (8, (400, 100, 1680, 820), 'client')
            sh_aram.draft_event = {'queueId': 450, 'draft': {'queueId': 450, 'selfChampionId': 119, 'team': [], 'bench': []}}
            from PIL import Image
            with (patch.object(overlay, 'foreground', return_value=8),
                  patch('draft_attached.render_rail', return_value=Image.new('RGBA', (360, 720))) as rail,
                  patch.object(sh_aram, 'paint_panel', return_value=True)):
                sh_aram.refresh_draft(force=True)
                sh_aram.ranked_stats.request_champ_select.assert_not_called()
                self.assertNotIn('rankedTeamStats', rail.call_args.args[0])

            # I2: Disabling ARAM loading_stats_enabled must NOT clear ranked loading, and vice versa.
            sh_load = object.__new__(overlay.Shower)
            sh_load.mode = 'loading'
            sh_load.loading_readings = Mock()
            sh_load.ranked_loading_windows = [Mock(desired=True), Mock(desired=True)]
            sh_load.ranked_loading_key = 'k'
            sh_load.frame_target = (5, (0, 0, 1920, 1080), 'game')
            sh_load.panel = Mock(target_hwnd=5, target_rect=(0, 0, 1920, 1080), target_kind='game', mon={'left': 0, 'top': 0, 'width': 1920, 'height': 1080})
            sh_load.panel_for = lambda: sh_load.panel
            sh_load.settings = overlay.GamePreferences(loading_stats_enabled=False, ranked_stats_enabled=True)
            sh_load.ranked_stats = Mock(**{'request_match.return_value': None})
            sh_load.show_loading({'queueId': 420, 'heroId': 157})
            # Ranked loading stayed active even with loading_stats_enabled=False!
            self.assertEqual(sh_load.loading_event['queueId'], 420)
            sh_load.ranked_stats.request_match.assert_called_once()
            # Now disabling ranked_stats_enabled clears ranked loading cleanly.
            sh_load.settings = overlay.GamePreferences(loading_stats_enabled=True, ranked_stats_enabled=False)
            sh_load.show_loading({'queueId': 420, 'heroId': 157})
            self.assertIsNone(sh_load.loading_event)
            sh_load.ranked_loading_windows[0].hide.assert_called()

    def test_game_states_lcu_draft_attaches_ranked_bp_without_pii(self):
        import game_states as gs

        raw_session = {
            'localPlayerCellId': 0,
            'timer': {'phase': 'BAN_PICK'},
            'bans': {'myTeamBans': [122], 'theirTeamBans': []},
            'actions': [[{'actorCellId': 0, 'type': 'pick', 'championId': 157, 'completed': True}]],
            'myTeam': [{'cellId': 0, 'championId': 157, 'assignedPosition': 'middle', 'gameName': 'secret_name'}],
            'theirTeam': [{'cellId': 5, 'championId': 0}],
        }
        gameflow_420 = {'phase': 'ChampSelect', 'gameData': {'queue': {'id': 420, 'type': 'RANKED_SOLO_5x5', 'gameMode': 'CLASSIC'}}}

        class _Resp:
            def __init__(self, obj):
                self._obj = obj

            def read(self):
                return json.dumps(self._obj).encode('utf-8')

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_open(req, timeout=1.0):
            if '/lol-champ-select/v1/session' in req.full_url:
                return _Resp(raw_session)
            if '/lol-gameflow/v1/session' in req.full_url:
                return _Resp(gameflow_420)
            raise AssertionError(req.full_url)

        with (patch.object(gs, 'lcu_phase', return_value='ChampSelect'),
              patch.object(gs, 'lcu_port_token', return_value=('55555', 'tok')),
              patch.object(gs._OPENER, 'open', side_effect=fake_open),
              patch.dict(gs._draft, {'data': None, 'at': 0.0, 'phase': None}),
              patch.dict(gs._gameflow, {'data': None, 'at': 0.0})):
            draft = gs.lcu_draft(min_gap=0.0)
            self.assertEqual(draft['queueId'], 420)
            self.assertIn('bp', draft)
            self.assertTrue(draft['bp']['isRanked'])
            self.assertTrue(draft['bp']['anonymous'])
            self.assertEqual(draft['bp']['bans'], [122])
            self.assertNotIn('secret_name', json.dumps(draft))

    def test_ranked_preferences_parsing_and_defaults(self):
        import types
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
            from playbook_overlay import GamePreferences, read_game_settings
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'settings.json'
                defaults = GamePreferences()
                self.assertTrue(defaults.ranked_stats_enabled)
                self.assertTrue(defaults.ranked_bp_counter_enabled)
                self.assertEqual(defaults.ranked_counter_source, 'dual')
                path.write_text(json.dumps({
                    'ranked_stats_enabled': False,
                    'ranked_bp_counter_enabled': False,
                    'ranked_counter_source': 'opgg',
                }), encoding='utf-8')
                loaded = read_game_settings(path)
                self.assertFalse(loaded.ranked_stats_enabled)
                self.assertFalse(loaded.ranked_bp_counter_enabled)
                self.assertEqual(loaded.ranked_counter_source, 'opgg')
                path.write_text(json.dumps({'ranked_counter_source': 'invalid_src'}), encoding='utf-8')
                self.assertEqual(read_game_settings(path).ranked_counter_source, 'dual')

    def test_lane_button_states_hotspots_and_dropdown_clamping(self):
        """All locked slots emit lane trigger hotspots with 3 visual states; dropdown flips up/down and clamps."""
        monitor = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
        client = (320, 180, 1600, 900)
        geo = bp_ui.compute_strip_geometry(monitor, client, 'right')

        slots = [
            {
                'slot': 0, 'championId': 80, 'locked': True, 'isSelf': False,
                'lane': 'utility', 'laneLabel': '辅', 'autoLane': 'utility', 'autoLaneLabel': '辅',
                'isFlex': True, 'isFlexUnpinned': True, 'isManualLane': False,
                'availableLanes': ['top', 'jungle', 'utility'],
                'counters': [{'championId': 25, 'delta': 0.04, 'consensus': True}],
            },
            {
                'slot': 1, 'championId': 79, 'locked': True, 'isSelf': False,
                'lane': 'top', 'laneLabel': '上', 'autoLane': 'jungle', 'autoLaneLabel': '野',
                'isFlex': True, 'isFlexUnpinned': False, 'isManualLane': True,
                'availableLanes': ['top', 'jungle'],
                'counters': [{'championId': 122, 'delta': 0.035, 'consensus': True}],
            },
            {
                'slot': 2, 'championId': 157, 'locked': True, 'isSelf': False,
                'lane': 'middle', 'laneLabel': '中', 'autoLane': 'middle', 'autoLaneLabel': '中',
                'isFlex': False, 'isFlexUnpinned': False, 'isManualLane': False,
                'availableLanes': ['middle', 'top'],
                'counters': [{'championId': 84, 'delta': 0.03, 'consensus': False}],
            },
            {'slot': 3, 'locked': False, 'championId': None, 'counters': []},
            {'slot': 4, 'locked': False, 'championId': None, 'counters': []},
        ]
        rendered = bp_ui.render_bp_counter_strip(slots, geo, active_slot=0, return_hotspots=True)
        self.assertIsNotNone(rendered)
        img, hotspots = rendered
        # Locked slots 0, 1, 2 have hotspots; unlocked slots 3, 4 have NONE.
        self.assertEqual(set(hotspots.keys()), {'lane-btn:theirTeam:0', 'lane-btn:theirTeam:1', 'lane-btn:theirTeam:2'})
        for idx in (0, 1, 2):
            bl, bt, br, bb = hotspots[f'lane-btn:theirTeam:{idx}']
            b_top, b_bot = geo['slotBands'][idx]
            self.assertGreaterEqual(bl, 0)
            self.assertLessEqual(br, img.width)
            self.assertGreaterEqual(bt, b_top)
            self.assertLessEqual(bb, b_bot)

        # Verify distinct pixel colors for the 3 visual states: flex amber, manual cyan (#0ac8b9), auto dark-gold.
        px0 = list(img.crop(hotspots['lane-btn:theirTeam:0']).getdata())
        px1 = list(img.crop(hotspots['lane-btn:theirTeam:1']).getdata())
        px2 = list(img.crop(hotspots['lane-btn:theirTeam:2']).getdata())
        self.assertIn(bp_ui.HEX_FLEX_BORDER, px0)
        self.assertIn(bp_ui.HEX_MANUAL_BORDER, px1)
        self.assertIn(bp_ui.HEX_BADGE_BORDER, px2)

        # Render dropdown for slot 0 (Pantheon: top/jungle/utility available; middle/bottom unavailable).
        dd_img, dd_spots, dd_rows = bp_ui.render_lane_dropdown(slots[0], geo['scale'], hover_key='top')
        self.assertEqual(dd_img.size, bp_ui.dropdown_dimensions(geo['scale']))
        self.assertEqual(len(dd_rows), 6)
        self.assertIn('lane-select:auto', dd_spots)
        self.assertIn('lane-select:top', dd_spots)
        self.assertIn('lane-select:jungle', dd_spots)
        self.assertIn('lane-select:utility', dd_spots)
        self.assertIn('lane-disabled:middle', dd_spots)
        self.assertIn('lane-disabled:bottom', dd_spots)
        self.assertIn(bp_ui.HEX_DD_HOVER_BG, list(dd_img.getdata()))

        # Hit-test mapping: center of 'top' returns 'top'; center of disabled 'middle' returns None; outside returns None.
        tl, tt, tr, tb = dd_spots['lane-select:top']
        self.assertEqual(bp_ui.hit_test_dropdown_row(dd_rows, (tl + tr) // 2, (tt + tb) // 2), 'top')
        ml, mt, mr, mb = dd_spots['lane-disabled:middle']
        self.assertIsNone(bp_ui.hit_test_dropdown_row(dd_rows, (ml + mr) // 2, (mt + mb) // 2))
        self.assertIsNone(bp_ui.hit_test_dropdown_row(dd_rows, -5, 10))

        # Downward expansion for top slot (slot 0) on centered client.
        dd_down = bp_ui.compute_dropdown_geometry(monitor, geo, hotspots['lane-btn:theirTeam:0'], dd_img.size, client)
        self.assertEqual(dd_down['direction'], 'down')
        self.assertGreaterEqual(dd_down['x'], monitor['left'])
        self.assertLessEqual(dd_down['x'] + dd_down['width'], monitor['width'])
        self.assertGreaterEqual(dd_down['y'], monitor['top'])
        self.assertLessEqual(dd_down['y'] + dd_down['height'], monitor['height'])

        # Upward expansion for 5th slot (slot 4) when client sits near bottom of monitor!
        low_client = (320, 560, 1600, 1280)
        low_geo = bp_ui.compute_strip_geometry(monitor, low_client, 'right')
        b4_top, b4_bot = low_geo['slotBands'][4]
        slot4_btn = (low_geo['width'] - 38, b4_top + 6, low_geo['width'] - 4, b4_top + 22)
        dd_up = bp_ui.compute_dropdown_geometry(monitor, low_geo, slot4_btn, dd_img.size, low_client)
        self.assertEqual(dd_up['direction'], 'up')
        self.assertLessEqual(dd_up['y'] + dd_up['height'], low_geo['y'] + slot4_btn[1])
        self.assertGreaterEqual(dd_up['y'], monitor['top'])
        self.assertLessEqual(dd_up['y'] + dd_up['height'], monitor['height'])

        # Hard clamp on negative-coordinate monitor flush against left edge.
        neg_mon = {'left': -1920, 'top': 0, 'width': 1920, 'height': 1080}
        neg_client = (-1920, 340, -640, 1060)
        neg_geo = bp_ui.compute_strip_geometry(neg_mon, neg_client, 'left')
        dd_neg = bp_ui.compute_dropdown_geometry(neg_mon, neg_geo, (4, b4_top + 6, 38, b4_top + 22), dd_img.size, neg_client)
        self.assertGreaterEqual(dd_neg['x'], neg_mon['left'])
        self.assertLessEqual(dd_neg['x'] + dd_neg['width'], neg_mon['left'] + neg_mon['width'])
        self.assertGreaterEqual(dd_neg['y'], neg_mon['top'])
        self.assertLessEqual(dd_neg['y'] + dd_neg['height'], neg_mon['top'] + neg_mon['height'])

    def test_non_activating_window_styles_and_overlay_focus_whitelist(self):
        """Verify WS_EX_NOACTIVATE, WM_MOUSEACTIVATE->MA_NOACTIVATE, focus whitelist, and dropdown dismissal."""
        import types
        from unittest.mock import Mock
        import win_overlay as wo

        # 1. Verify Panel and its hotspot controls ALWAYS use WS_EX_NOACTIVATE and return MA_NOACTIVATE.
        created_ex_styles = []
        fake_hwnds = iter([1001, 2001, 2002])

        def fake_create(ex, cls, title, style, *rest):
            created_ex_styles.append(ex)
            return next(fake_hwnds)

        with (patch.object(wo.u32, 'RegisterClassW', return_value=1),
              patch.object(wo.u32, 'CreateWindowExW', side_effect=fake_create),
              patch.object(wo.u32, 'SetLayeredWindowAttributes', return_value=1),
              patch.object(wo.u32, 'SetWindowPos', return_value=1),
              patch.object(wo.u32, 'DestroyWindow', return_value=1),
              patch.object(wo.u32, 'ShowWindow', return_value=1)):
            panel = wo.Panel({'left': 0, 'top': 0, 'width': 1920, 'height': 1080})
            try:
                panel.size = (180, 400)
                panel.visible = True
                panel.game = 777
                panel.target_hwnd = 777
                panel.target_kind = 'client'
                panel.view_kind = 'ranked-bp-dropdown'
                panel.target_rect = (320, 180, 1600, 900)
                panel.inline_anchor = (1284, 90)
                self.assertEqual(panel.place(116, 160), (1604, 270))

                # Add 2 hotspot controls and verify ex-styles & WM_MOUSEACTIVATE handling!
                panel._set_controls({'lane-select:auto': (4, 5, 112, 29), 'lane-select:top': (4, 36, 112, 60)})
                self.assertEqual(len(created_ex_styles), 3)
                for ex in created_ex_styles:
                    self.assertTrue(ex & wo.WS_EX_NOACTIVATE)
                    self.assertTrue(ex & wo.WS_EX_TOOLWINDOW)

                # Main panel AND every control hwnd return MA_NOACTIVATE on WM_MOUSEACTIVATE.
                self.assertEqual(panel._wndproc(panel.hwnd, wo.WM_MOUSEACTIVATE, 0, 0), wo.MA_NOACTIVATE)
                for ctrl_hwnd in panel._controls:
                    self.assertEqual(panel._wndproc(ctrl_hwnd, wo.WM_MOUSEACTIVATE, 0, 0), wo.MA_NOACTIVATE)

                # Panel._focus_matches_game accepts client hwnd AND our own dropdown/control hwnds!
                self.assertTrue(panel._focus_matches_game(777))
                self.assertTrue(panel._focus_matches_game(panel.hwnd))
                for ctrl_hwnd in panel._controls:
                    self.assertTrue(panel._focus_matches_game(ctrl_hwnd))
                self.assertFalse(panel._focus_matches_game(99999))
            finally:
                panel.close()

        # 2. Verify overlay.py focus whitelist includes strip + dropdown + control hwnds AND full interaction flow.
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

            class _FakeInteractivePanel:
                def __init__(self, hwnd, ctrl_hwnds=()):
                    self.hwnd = hwnd
                    self._controls = {h: ('act', (0, 0, 10, 10)) for h in ctrl_hwnds}
                    self.visible = False
                    self.desired = False
                    self.actions = []
                    self.hotspots = {}
                    self.shown_count = 0

                def show_image(self, img, persistent=False, *, hotspots=None):
                    self.visible = self.desired = True
                    self.hotspots = dict(hotspots or {})
                    self.shown_count += 1
                    return True

                def show_decoration(self, img):
                    self.visible = self.desired = True
                    self.shown_count += 1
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
            sh.settings = overlay.GamePreferences(ranked_bp_counter_enabled=True, ranked_stats_enabled=False)
            mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
            sh.panel = Mock(desired=False, mon=mon)
            sh.draft_right = sh.draft_panel = None
            sh.ranked_bp_left = _FakeInteractivePanel(3001, (3101,))
            sh.ranked_bp_right = _FakeInteractivePanel(3002, (3102,))
            sh.ranked_bp_dropdown = _FakeInteractivePanel(3003, (3103, 3104))
            sh.ranked_bp_manual_lanes = {}
            sh.ranked_bp_open_menu = None
            sh.ranked_bp_hover_item = None
            sh.ranked_bp_hover_btn = None
            sh.ranked_bp_strip_meta = {}
            sh.ranked_bp_dropdown_meta = None
            sh.ranked_bp_key = None
            sh.ranked_bp_dropdown_key = None
            sh.ranked_bp_session_sig = None
            sh._bp_prev_keys = (False, False, False)
            sh.visit = (777, None, 'champ_select', 1)

            target = (777, (320, 180, 1600, 900), 'client')
            # Focus whitelist check: client, left strip, right strip, dropdown, and their control hwnds!
            hwnds = sh.ranked_bp_hwnds()
            self.assertEqual(hwnds, {3001, 3101, 3002, 3102, 3003, 3103, 3104})
            self.assertTrue(sh.is_ranked_bp_focused(target, fg=777))
            self.assertTrue(sh.is_ranked_bp_focused(target, fg=3003))   # dropdown panel hwnd
            self.assertTrue(sh.is_ranked_bp_focused(target, fg=3103))   # dropdown option control hwnd
            self.assertTrue(sh.is_ranked_bp_focused(target, fg=3102))   # right strip button control hwnd
            self.assertFalse(sh.is_ranked_bp_focused(target, fg=88888)) # external app

            # Snapshot with Pantheon (80) + Gragas (79) on enemy team.
            snap = {
                'schemaVersion': 1, 'source': 'dual',
                'champions': {
                    '80': {'id': 80, 'lanes': {
                        'utility': {'roleRate': 0.55, 'counters': [{'championId': 25, 'delta': 0.04, 'consensus': True}]},
                        'top': {'roleRate': 0.30, 'counters': [{'championId': 54, 'delta': 0.05, 'consensus': True}]},
                    }},
                    '79': {'id': 79, 'lanes': {
                        'top': {'roleRate': 0.52, 'counters': [{'championId': 122, 'delta': 0.04, 'consensus': True}]},
                        'jungle': {'roleRate': 0.48, 'counters': [{'championId': 121, 'delta': 0.045, 'consensus': True}]},
                    }},
                },
            }
            bp_ev = {'draft': {'bp': {
                'queueId': 420, 'isRanked': True, 'anonymous': True, 'bans': [],
                'myTeam': [],
                'theirTeam': [
                    {'slot': 0, 'cellId': 5, 'championId': 80, 'locked': True},
                    {'slot': 1, 'cellId': 6, 'championId': 79, 'locked': True},
                ],
            }}}

            with patch('ranked_counter.load_counter_snapshot', return_value=snap):
                sh.refresh_ranked_bp(target, bp_ev, True)
                self.assertTrue(sh.ranked_bp_right.visible)
                self.assertFalse(sh.ranked_bp_dropdown.visible)

                # Click right strip slot 0 lane button -> opens dropdown!
                sh.ranked_bp_right.actions.append('lane-btn:theirTeam:0')
                self.assertTrue(sh.consume_ranked_bp_actions())
                sh.refresh_ranked_bp(target, bp_ev, True, force=True)
                self.assertTrue(sh.ranked_bp_dropdown.visible)
                self.assertEqual(sh.ranked_bp_open_menu['slot'], 0)

                # Hover over 'top' row inside dropdown updates hover item.
                dd_geo = sh.ranked_bp_dropdown_meta['geo']
                tl, tt, tr, tb = sh.ranked_bp_dropdown_meta['hotspots']['lane-select:top']
                sh.poll_ranked_bp_dropdown(
                    True, key_state=lambda vk: 0,
                    cursor_pos=(dd_geo['x'] + (tl + tr) // 2, dd_geo['y'] + (tt + tb) // 2),
                )
                self.assertEqual(sh.ranked_bp_hover_item, 'top')

                # Click 'lane-select:top' -> locks Pantheon to top, closes dropdown, propagates Gragas to jungle!
                sh.ranked_bp_dropdown.actions.append('lane-select:top')
                self.assertTrue(sh.consume_ranked_bp_actions())
                sh.refresh_ranked_bp(target, bp_ev, True, force=True)
                self.assertFalse(sh.ranked_bp_dropdown.visible)
                self.assertEqual(sh.ranked_bp_manual_lanes[('theirTeam', 0)]['lane'], 'top')
                right_slots = sh.ranked_bp_strip_meta['theirTeam']['slots']
                self.assertEqual(right_slots[0]['lane'], 'top')
                self.assertTrue(right_slots[0]['isManualLane'])
                self.assertEqual(right_slots[1]['lane'], 'jungle')

                # Re-open dropdown -> press Esc -> closes dropdown!
                sh.ranked_bp_right.actions.append('lane-btn:theirTeam:0')
                sh.consume_ranked_bp_actions()
                sh.refresh_ranked_bp(target, bp_ev, True, force=True)
                self.assertTrue(sh.ranked_bp_dropdown.visible)
                sh._bp_prev_keys = (False, False, False)
                self.assertTrue(sh.poll_ranked_bp_dropdown(
                    True, key_state=lambda vk: 0x8000 if vk == 0x1B else 0, cursor_pos=(10, 10),
                ))
                self.assertIsNone(sh.ranked_bp_open_menu)
                self.assertFalse(sh.ranked_bp_dropdown.visible)

                # Re-open dropdown -> click outside dropdown & buttons -> closes dropdown!
                sh.ranked_bp_right.actions.append('lane-btn:theirTeam:0')
                sh.consume_ranked_bp_actions()
                sh.refresh_ranked_bp(target, bp_ev, True, force=True)
                self.assertTrue(sh.ranked_bp_dropdown.visible)
                sh._bp_prev_keys = (False, False, False)
                self.assertTrue(sh.poll_ranked_bp_dropdown(
                    True, key_state=lambda vk: 0x8000 if vk == 0x01 else 0, cursor_pos=(500, 500),
                ))
                self.assertIsNone(sh.ranked_bp_open_menu)

                # Re-open dropdown -> click SAME button again -> toggles closed!
                sh.ranked_bp_right.actions.append('lane-btn:theirTeam:0')
                sh.consume_ranked_bp_actions()
                sh.refresh_ranked_bp(target, bp_ev, True, force=True)
                self.assertTrue(sh.ranked_bp_dropdown.visible)
                sh.ranked_bp_right.actions.append('lane-btn:theirTeam:0')
                sh.consume_ranked_bp_actions()
                self.assertIsNone(sh.ranked_bp_open_menu)
                self.assertFalse(sh.ranked_bp_dropdown.visible)

                # Focus loss with visible client collapses dropdown while keeping strips attached in background
                # and preserving manual overrides for the same session!
                sh.ranked_bp_right.actions.append('lane-btn:theirTeam:0')
                sh.consume_ranked_bp_actions()
                sh.refresh_ranked_bp(target, bp_ev, True, force=True)
                sh.refresh_ranked_bp(target, bp_ev, False)
                self.assertIsNone(sh.ranked_bp_open_menu)
                self.assertFalse(sh.ranked_bp_dropdown.visible)
                self.assertTrue(sh.ranked_bp_right.visible)
                self.assertIn(('theirTeam', 0), sh.ranked_bp_manual_lanes)

                # Losing client visibility (minimized/closed) hides strips while keeping manual overrides!
                sh.refresh_ranked_bp(None, bp_ev, False)
                self.assertFalse(sh.ranked_bp_right.visible)
                self.assertIn(('theirTeam', 0), sh.ranked_bp_manual_lanes)

                # Exiting ChampSelect (hide_draft) clears ALL manual overrides so next game starts fresh!
                sh.mode = 'draft'
                sh.hide_draft()
                self.assertEqual(sh.ranked_bp_manual_lanes, {})

    def test_hextech_v2_craft_style_clearance_feathering_and_whitelist(self):
        """Route 1 Hextech UI craft guarantees:
        - build_standalone.py whitelists ranked_ui_style.py
        - zero consolab.ttf references across ranked UI renderers
        - explicit clearance between BP lane button and 3rd portrait metallic ring
        - rune hover tooltip clears the client's 1px bottom border in outer-bottom mode
        - Tab banner uses frameless alpha-feathered wings (transparent outer corners, solid center)
        """
        import io
        import zipfile
        import numpy as np
        sys.path.insert(0, str(ROOT))
        import build_standalone as bs
        import ranked_rune_overlay as rune_ui
        import ranked_ui_style as hx

        # 1. Packaging whitelist accepts mvp/vision/ranked_ui_style.py
        replacements = bs.sources()
        self.assertIn('mvp/vision/ranked_ui_style.py', replacements)
        self.assertTrue(bs.is_ranked_addition('mvp/vision/ranked_ui_style.py'))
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
            self.assertIn('mvp/vision/ranked_ui_style.py', additions)

        # 2. Zero consolab.ttf font usage in any ranked UI rendering module
        for rel in (
            'src/ranked_ui_style.py',
            'src/ranked_bp_overlay.py',
            'src/ranked_ban_overlay.py',
            'src/ranked_comp_overlay.py',
            'src/ranked_rune_overlay.py',
            'src/ranked_stats_views.py',
            'src/ranked_matchup_overlay.py',
        ):
            src_lines = [
                ln for ln in (ROOT / rel).read_text(encoding='utf-8').splitlines()
                if not ln.lstrip().startswith('#') and 'never using' not in ln.lower() and 'never `' not in ln.lower()
            ]
            self.assertNotIn('consolab.ttf', '\n'.join(src_lines), f'consolab.ttf still referenced in {rel}')

        # 3. Chamfered plaque corners are genuinely 45-deg transparent (not solid square)
        plaque = hx.render_chamfer_plaque(120, 44, 6)
        self.assertEqual(plaque.getpixel((0, 0))[3], 0)
        self.assertEqual(plaque.getpixel((119, 0))[3], 0)
        self.assertEqual(plaque.getpixel((0, 43))[3], 0)
        self.assertEqual(plaque.getpixel((119, 43))[3], 0)
        self.assertGreater(plaque.getpixel((60, 22))[3], 220)

        # 4. BP lane button has crisp vertical air gap above 3rd circular portrait ring (zero contact!)
        mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
        client = (320, 180, 1600, 900)
        geo = bp_ui.compute_strip_geometry(mon, client, 'right')
        slots = [{
            'slot': 0, 'championId': 10, 'locked': True, 'isSelf': False,
            'lane': 'top', 'laneLabel': '上',
            'counters': [
                {'championId': 54, 'delta': 0.08, 'consensus': True},
                {'championId': 164, 'delta': 0.06, 'consensus': True},
                {'championId': 240, 'delta': 0.04, 'consensus': True},
            ],
        }]
        img, spots = bp_ui.render_bp_counter_strip(slots, geo, return_hotspots=True)
        bl, bt, br, bb = spots['lane-btn:theirTeam:0']
        # Row bb+1 directly below the button must stay pure dark obsidian interior (no metallic gold ring pixels!)
        gap_strip = list(img.crop((bl, bb + 1, br, bb + 3)).getdata())
        self.assertFalse(any(r > 120 and g > 95 for r, g, b, a in gap_strip),
                         'Lane button collided with 3rd portrait ring!')

        # 5. Rune hover tooltip clears client bottom border (`cb`) in outer-bottom mode
        pages = [{
            'primaryStyleId': 8000, 'subStyleId': 8400,
            'primaryRunes': [8008, 9101, 9104, 8299], 'secondaryRunes': [8444, 8451],
            'statShards': [5005, 5008, 5001], 'winRate': 0.52, 'games': 2000, 'consensus': True,
        }]
        bar_img, _ = rune_ui.render_rune_bar(pages, active_index=0, scale=1.0)
        bar_geo = rune_ui.compute_rune_bar_geometry(mon, client, bar_img.size)
        tip_img = rune_ui.render_rune_hover_tooltip(pages, 0, base_winrate=0.50, scale=1.0)
        tip_geo = rune_ui.compute_rune_tooltip_geometry(mon, bar_geo, tip_img.size, client)
        self.assertEqual(bar_geo['mode'], 'outer-bottom')
        self.assertLessEqual(tip_geo['y'] + tip_geo['height'], client[3] - 5)
        self.assertLess(tip_geo['y'] + tip_geo['height'], bar_geo['y'])

        # 6. Tab banner has frameless alpha-feathered wings (outer edges dissolve to 0 alpha, center opaque)
        players = [{'championId': 122, 'position': 'top', 'status': 'ok', 'tierLabel': '翡翠I 62LP',
                    'primaryRank': {'tier': 'EMERALD', 'games': 60, 'winRate': 0.56}, 'kda': 3.5, 'isSelf': True}]
        tab_img, _ = stats_ui.render_tab_ranked_board(players, players, 1920, 1080, queue_id=420)
        alpha = np.asarray(tab_img)[:, :, 3]
        self.assertLess(int(alpha[tab_img.height // 2, 0]), 20)
        self.assertLess(int(alpha[tab_img.height // 2, tab_img.width - 1]), 20)
        self.assertGreater(int(alpha[tab_img.height // 2, tab_img.width // 2]), 200)

    def test_ranked_bp_background_attachment_collapses_popups_and_preserves_ingame_i1(self):
        import types
        from unittest.mock import Mock
        import game_states as gs
        import win_overlay as wo

        # 1. win_overlay accepts persistent 4-side BP views in passive visibility & background controls,
        #    while keeping dropdown and rune-tip strictly non-persistent.
        for view in ('ranked-bp-left', 'ranked-bp-right', 'ranked-bp-runes', 'ranked-bp-comp', 'ranked-bp-bans'):
            self.assertIn(view, wo.RANKED_BP_PERSISTENT_VIEWS)
        self.assertNotIn('ranked-bp-dropdown', wo.RANKED_BP_PERSISTENT_VIEWS)
        self.assertNotIn('ranked-bp-rune-tip', wo.RANKED_BP_PERSISTENT_VIEWS)

        p_left = object.__new__(wo.Panel)
        p_left.target_kind = 'client'
        p_left.view_kind = 'ranked-bp-left'
        p_left.game = 1001
        p_left._painted_owner = (1001, 42)
        p_left._painted_bounds = (100, 100, 1380, 820)
        self.assertTrue(p_left._background_draft_controls())
        with (patch.object(wo, 'passive_draft_target', return_value=(1001, (100, 100, 1380, 820), 'client')),
              patch.object(wo, '_client_fully_covered', return_value=False)):
            self.assertTrue(p_left._passive_game_visible())
        with (patch.object(wo, 'passive_draft_target', return_value=(1001, (100, 100, 1380, 820), 'client')),
              patch.object(wo, '_client_fully_covered', return_value=True)):
            self.assertFalse(p_left._passive_game_visible())

        p_dd = object.__new__(wo.Panel)
        p_dd.target_kind = 'client'
        p_dd.view_kind = 'ranked-bp-dropdown'
        p_dd.game = 1001
        p_dd._painted_owner = (1001, 42)
        p_dd._painted_bounds = (100, 100, 1380, 820)
        self.assertFalse(p_dd._background_draft_controls())
        self.assertFalse(p_dd._passive_game_visible())

        # 2. Shower.refresh_ranked_bp & Shower.tick preserve 4-side BP panels when unfocused,
        #    collapse dropdown & rune-tip, and keep in-game Tab/~ strictly foreground-only (I1).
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

            sh = object.__new__(overlay.Shower)
            sh.settings = overlay.GamePreferences(
                ranked_bp_counter_enabled=True,
                ranked_bp_runes_enabled=True,
                ranked_bp_comp_enabled=True,
                ranked_ledger_enabled=False,
                ranked_stats_enabled=False,
            )
            mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
            sh.mons = [mon]
            sh.last_idx = 0
            sh.panel = Mock(desired=False, mon=mon, target_hwnd=9, target_kind='client', take_actions=Mock(return_value=[]))
            sh.draft_right = sh.draft_panel = None
            sh.comparison_panel = None
            sh.mode = 'draft'
            sh.choice_probe = None
            sh.loading_event = None
            sh.ranked_bp_left = Mock(desired=True, visible=True, hwnd=101, take_actions=Mock(return_value=[]))
            sh.ranked_bp_right = Mock(desired=True, visible=True, hwnd=102, take_actions=Mock(return_value=[]))
            sh.ranked_bp_dropdown = Mock(desired=True, visible=True, hwnd=103, take_actions=Mock(return_value=[]))
            sh.ranked_bp_runes = Mock(desired=True, visible=True, hwnd=104, take_actions=Mock(return_value=[]))
            sh.ranked_bp_rune_tip = Mock(desired=True, visible=True, hwnd=105, take_actions=Mock(return_value=[]))
            sh.ranked_bp_comp = Mock(desired=True, visible=True, hwnd=106)
            sh.ranked_bp_bans = Mock(desired=True, visible=True, hwnd=107)
            sh.ranked_tab_panel = Mock(desired=True, visible=True)
            sh.ranked_matchup_panel = Mock(desired=True, visible=True)
            sh.ranked_bp_open_menu = {'side': 'theirTeam', 'slot': 0, 'championId': 79}
            sh.ranked_bp_hover_btn = ('theirTeam', 0)
            sh.ranked_bp_rune_hover = 0
            sh.ranked_bp_key = None

            bp_ev = {'draft': {'bp': {
                'queueId': 420, 'isRanked': True, 'anonymous': False, 'bans': [],
                'myTeam': [{'slot': 0, 'championId': 157, 'locked': True, 'assignedPosition': 'middle', 'isSelf': True}],
                'theirTeam': [{'slot': 0, 'championId': 79, 'locked': True, 'assignedPosition': None}],
            }}}
            target = (9, (320, 180, 1600, 900), 'client')
            sh.draft_event = bp_ev
            sh.frame_target = target

            with patch('ranked_counter.compute_bp_counters', return_value={
                'active': True,
                'myTeam': [{'slot': 0, 'locked': True, 'isSelf': True, 'lane': 'middle', 'championId': 157,
                            'counters': [{'championId': 84, 'delta': 0.04, 'consensus': True}]}],
                'theirTeam': [{'slot': 0, 'locked': True, 'isSelf': False, 'lane': 'top', 'championId': 79,
                               'counters': [{'championId': 122, 'delta': 0.05, 'consensus': True}]}],
            }):
                # Unfocused with visible client: strips stay shown, dropdown & rune-tip collapse!
                sh.refresh_ranked_bp(target, bp_ev, focused=False)
                self.assertIsNone(sh.ranked_bp_open_menu)
                self.assertIsNone(sh.ranked_bp_hover_btn)
                self.assertIsNone(sh.ranked_bp_rune_hover)
                sh.ranked_bp_dropdown.hide.assert_called()
                sh.ranked_bp_rune_tip.hide.assert_called()
                sh.ranked_bp_left.show_image.assert_called()
                sh.ranked_bp_right.show_image.assert_called()

            # tick(focused=False): persistent 4-side BP panels get allow_background=True,
            # while popups & in-game Tab/~ strictly get allow_background=False!
            sh.ranked_bp_left.desired = sh.ranked_bp_right.desired = True
            sh.ranked_bp_runes.desired = sh.ranked_bp_comp.desired = sh.ranked_bp_bans.desired = True
            sh.ranked_bp_dropdown.desired = sh.ranked_bp_rune_tip.desired = True
            with patch.object(sh, 'refresh_draft'), patch.object(sh, 'poll_ranked_bp_dropdown', return_value=False):
                sh.tick(focused=False)
            for attr in ('ranked_bp_left', 'ranked_bp_right', 'ranked_bp_runes', 'ranked_bp_comp', 'ranked_bp_bans'):
                getattr(sh, attr).tick.assert_called_with(allow_background=True)
            for attr in ('ranked_bp_dropdown', 'ranked_bp_rune_tip', 'ranked_tab_panel', 'ranked_matchup_panel'):
                getattr(sh, attr).tick.assert_called_with(allow_background=False)

            # Client minimized/closed (target=None) -> hides all ranked BP panels!
            sh.ranked_bp_left.hide.reset_mock()
            sh.ranked_bp_right.hide.reset_mock()
            sh.refresh_ranked_bp(None, bp_ev, focused=False)
            sh.ranked_bp_left.hide.assert_called()
            sh.ranked_bp_right.hide.assert_called()

        # 3. game_states.champ_select_payload forwards draftAnonymous dynamically.
        with (patch.object(gs, 'lcu_phase', return_value='ChampSelect'),
              patch.object(gs, 'lcu_draft', return_value={
                  'selfChampionId': 157, 'queueId': 420,
                  'bp': {'queueId': 420, 'isRanked': True, 'anonymous': False},
              })):
            payload_pub = gs.champ_select_payload(now=100.0)
            self.assertFalse(payload_pub['draftAnonymous'])
        with (patch.object(gs, 'lcu_phase', return_value='ChampSelect'),
              patch.object(gs, 'lcu_draft', return_value={
                  'selfChampionId': 157, 'queueId': 420,
                  'bp': {'queueId': 420, 'isRanked': True, 'anonymous': True},
              })):
            payload_anon = gs.champ_select_payload(now=101.0)
            self.assertTrue(payload_anon['draftAnonymous'])

    def test_p01_p11_opt1_covered_skip_restore_unfocused_click_and_caches(self):
        import types
        from unittest.mock import Mock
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
            import ranked_ui_style as hx
            import ranked_bp_overlay as bp_ui
            import ranked_stats_views as rv
            import ranked_matchup_overlay as rm

            class _FakePanel:
                def __init__(self, hwnd, *, show_ok=True):
                    self.hwnd = hwnd
                    self._controls = {}
                    self.visible = False
                    self.desired = False
                    self.hidden_by_focus = False
                    self.show_ok = show_ok
                    self.show_calls = 0
                    self.actions = []

                def show_image(self, img, persistent=False, *, hotspots=None):
                    self.show_calls += 1
                    if not self.show_ok:
                        self.visible = False
                        self.desired = False
                        return False
                    self.visible = True
                    self.desired = True
                    self.hidden_by_focus = False
                    return True

                def show_decoration(self, img):
                    self.show_calls += 1
                    self.visible = True
                    self.desired = True
                    self.hidden_by_focus = False
                    return True

                def keep_above(self, other):
                    pass

                def take_actions(self):
                    out, self.actions = self.actions, []
                    return out

                def tick(self, allow_background=False):
                    pass

                def hide(self):
                    self.visible = False
                    self.desired = False
                    self.hidden_by_focus = False

            sh = object.__new__(overlay.Shower)
            sh.settings = overlay.GamePreferences(
                ranked_bp_counter_enabled=True, ranked_bp_runes_enabled=False,
                ranked_bp_comp_enabled=False, ranked_ledger_enabled=False, ranked_stats_enabled=False,
            )
            mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
            sh.panel = Mock(desired=False, mon=mon)
            sh.draft_right = sh.draft_panel = None
            sh.ranked_stats = sh.ranked_ledger = None
            sh.ranked_bp_left = _FakePanel(5001)
            sh.ranked_bp_right = _FakePanel(5002)
            sh.ranked_bp_dropdown = _FakePanel(5003)
            sh.ranked_bp_runes = _FakePanel(5004)
            sh.ranked_bp_rune_tip = _FakePanel(5005)
            sh.ranked_bp_comp = _FakePanel(5006)
            sh.ranked_bp_bans = _FakePanel(5007)
            sh.ranked_tab_panel = _FakePanel(5008)
            sh.ranked_matchup_panel = _FakePanel(5009)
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
            sh._ranked_bp_covered = False
            sh._ranked_bp_eval_cache = None
            sh._ranked_bp_work_area_cache = None
            sh._bp_menu_just_opened = False
            sh._bp_prev_keys = (False, False, False)
            sh.visit = (9, None, 'champ_select', 1)
            sh.state = 'champ_select'
            sh.mode = 'draft'
            sh.choice_probe = None
            sh.draft_event = None
            sh.frame_target = None
            sh.draft_loading_rows = {}
            sh.loading_panel = None
            sh.loading_panel_bottom = None
            sh.choice_overlay = None
            sh.playbook_panel = None
            sh.badge = None
            sh.shop_panel = None

            bp_ev = {'draft': {'bp': {
                'queueId': 420, 'isRanked': True, 'anonymous': True, 'bans': [],
                'myTeam': [{'slot': 0, 'cellId': 0, 'championId': 157, 'locked': True, 'assignedPosition': 'middle', 'isSelf': True}],
                'theirTeam': [{'slot': 0, 'cellId': 5, 'championId': 79, 'locked': True, 'assignedPosition': None}],
            }}}
            target = (9, (320, 180, 1600, 900), 'client')
            eval_calls = []

            def fake_eval(bp_in, source='dual', manual_lanes=None):
                eval_calls.append(1)
                return {
                    'active': True,
                    'myTeam': [{'slot': 0, 'locked': True, 'isSelf': True, 'lane': 'middle', 'championId': 157,
                                'counters': [{'championId': 84, 'delta': 0.04, 'consensus': True}]}],
                    'theirTeam': [{'slot': 0, 'locked': True, 'isSelf': False, 'lane': 'top', 'championId': 79,
                                   'counters': [{'championId': 122, 'delta': 0.05, 'consensus': True}]}],
                }

            with patch('ranked_counter.compute_bp_counters', side_effect=fake_eval):
                # 1. Initial focused render succeeds & populates Opt-1 eval cache (1 call).
                sh.refresh_ranked_bp(target, bp_ev, focused=True)
                self.assertEqual(len(eval_calls), 1)
                self.assertEqual(sh.ranked_bp_right.show_calls, 1)
                self.assertIsNotNone(sh.ranked_bp_key)

                # Repeated 60Hz ticks with identical BP state hit cache: 0 extra evals, 0 extra renders!
                for _ in range(10):
                    sh.refresh_ranked_bp(target, bp_ev, focused=True)
                self.assertEqual(len(eval_calls), 1)
                self.assertEqual(sh.ranked_bp_right.show_calls, 1)

                # 2. P0-1: Fullscreen window covers client -> skips redraw completely while keeping desired=True!
                sh.ranked_bp_right.visible = False
                sh.ranked_bp_right.hidden_by_focus = True
                with patch.object(overlay, '_client_fully_covered', return_value=True):
                    for _ in range(5):
                        sh.refresh_ranked_bp(target, bp_ev, focused=False)
                self.assertTrue(sh._ranked_bp_covered)
                self.assertEqual(sh.ranked_bp_right.show_calls, 1)
                self.assertTrue(sh.ranked_bp_right.desired)

                # 3. P0-1: Uncover / focus restored -> clears _ranked_bp_covered and forces strip restoration!
                with patch.object(overlay, '_client_fully_covered', return_value=False):
                    sh.refresh_ranked_bp(target, bp_ev, focused=True)
                self.assertFalse(sh._ranked_bp_covered)
                self.assertEqual(sh.ranked_bp_right.show_calls, 2)
                self.assertTrue(sh.ranked_bp_right.visible)

                # 4. P0-1: If show_image fails, ranked_bp_key is NOT committed so the next tick retries.
                sh.ranked_bp_key = None
                sh.ranked_bp_right.show_ok = False
                sh.refresh_ranked_bp(target, bp_ev, focused=True)
                self.assertIsNone(sh.ranked_bp_key)
                sh.ranked_bp_right.show_ok = True
                sh.refresh_ranked_bp(target, bp_ev, focused=True)
                self.assertIsNotNone(sh.ranked_bp_key)

                # 5. P1-1: Unfocused click on lane-btn activates LeagueClientUx and keeps menu open on that tick!
                sh.draft_event = bp_ev
                sh.frame_target = target
                sh.ranked_bp_right.actions.append('lane-btn:theirTeam:0')
                with (patch.object(overlay.ctypes.windll.user32, 'SetForegroundWindow', return_value=1) as mock_fg,
                      patch.object(sh, 'refresh_draft') as mock_rd,
                      patch.object(sh, 'poll_ranked_bp_dropdown', return_value=False) as mock_poll):
                    sh.tick(focused=False)
                mock_fg.assert_called_once_with(9)
                self.assertIsNotNone(sh.ranked_bp_open_menu)
                self.assertEqual(sh.ranked_bp_open_menu['slot'], 0)
                mock_rd.assert_called_once_with(force=True, focused_override=True)
                mock_poll.assert_called_once_with(True)

            # 6. Opt-1: Style caches (font path, feathered banner copy, unified circle_portrait_at)
            hx.clear_style_caches()
            b1 = hx.render_feathered_banner(160, 44)
            b2 = hx.render_feathered_banner(160, 44)
            self.assertIsNot(b1, b2)
            self.assertEqual(b1.size, b2.size)
            self.assertGreaterEqual(hx._render_feathered_banner_cached.cache_info().hits, 1)
            # Unified portrait cache shared across all 3 overlay renderers
            self.assertIs(bp_ui._circle_portrait_at, hx.circle_portrait_at)
            self.assertIs(rv._circle_portrait_at, hx.circle_portrait_at)
            self.assertIs(rm._circle_portrait_at, hx.circle_portrait_at)

    def test_v5_bp_adaptive_widescreen_width_arch_corners_and_hitboxes(self):
        """v5 BP wings expand to 248-252px on ample margins, contract smoothly on tight margins,
        render sharp 90-degree architectural corners, and preserve non-overlapping lane hitboxes.
        """
        mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}

        # 1. Ample outer margin (centered 1280x720 on 1920x1080 -> 320px margin each side)
        centered = (320, 180, 1600, 900)
        l_wide = bp_ui.compute_strip_geometry(mon, centered, 'left', has_stats_header=True)
        r_wide = bp_ui.compute_strip_geometry(mon, centered, 'right', has_stats_header=False)
        self.assertEqual(l_wide['mode'], 'outer')
        self.assertEqual(r_wide['mode'], 'outer')
        self.assertTrue(236 <= l_wide['width'] <= 256, f'Unexpected wide left width: {l_wide["width"]}')
        self.assertTrue(236 <= r_wide['width'] <= 256, f'Unexpected wide right width: {r_wide["width"]}')
        self.assertLessEqual(l_wide['x'] + l_wide['width'], centered[0])
        self.assertGreaterEqual(r_wide['x'], centered[2])

        # 2. Moderate outer margin (214px left margin -> smooth contraction to outer-compact, zero client overlap)
        tight_left = (214, 180, 1494, 900)
        l_mid = bp_ui.compute_strip_geometry(mon, tight_left, 'left', has_stats_header=True)
        self.assertEqual(l_mid['mode'], 'outer-compact')
        self.assertGreaterEqual(l_mid['width'], bp_ui.COMPACT_STRIP_WIDTH)
        self.assertLess(l_mid['width'], l_wide['width'])
        self.assertLessEqual(l_mid['x'] + l_mid['width'], tight_left[0])

        # 3. Tight 1600x900 client on 1080p -> clamps cleanly inside monitor bounds
        big_client = (160, 90, 1760, 990)
        r_big = bp_ui.compute_strip_geometry(mon, big_client, 'right')
        self.assertGreaterEqual(r_big['x'], mon['left'])
        self.assertLessEqual(r_big['x'] + r_big['width'], mon['left'] + mon['width'])

        # 4. Sharp 90-degree architectural outer corners + exact hotspot alignment for locked slots
        slots = [
            {
                'slot': 0, 'championId': 122, 'locked': True, 'isSelf': True,
                'lane': 'top', 'laneLabel': '上',
                'counters': [
                    {'championId': 114, 'delta': 0.052, 'consensus': True},
                    {'championId': 58, 'delta': 0.034, 'consensus': True},
                    {'championId': 10, 'delta': 0.021, 'consensus': False},
                ],
            },
            {
                'slot': 1, 'championId': 64, 'locked': True, 'isSelf': False,
                'lane': 'jungle', 'laneLabel': '野', 'isManualLane': True,
                'counters': [{'championId': 234, 'delta': 0.038, 'consensus': True}],
            },
            *[{'slot': i, 'locked': False, 'counters': []} for i in range(2, 5)],
        ]
        img, spots = bp_ui.render_bp_counter_strip(slots, r_wide, return_hotspots=True)
        self.assertEqual(set(spots.keys()), {'lane-btn:theirTeam:0', 'lane-btn:theirTeam:1'})
        # Sharp 90-degree corners are opaque border pixels (no 45-deg transparent cutout)
        for corner in ((0, 0), (img.width - 1, 0), (0, img.height - 1), (img.width - 1, img.height - 1)):
            self.assertGreater(img.getpixel(corner)[3], 200)
        for idx in (0, 1):
            bl, bt, br, bb = spots[f'lane-btn:theirTeam:{idx}']
            b_top, b_bot = r_wide['slotBands'][idx]
            self.assertGreaterEqual(bt, b_top)
            self.assertLessEqual(bb, b_bot)
            self.assertGreater(br - bl, 30)
            self.assertGreater(bb - bt, 14)


if __name__ == '__main__':
    unittest.main()
