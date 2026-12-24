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
        # while unlocked slot 4 band remains completely transparent!
        b0_top, b0_bot = geo['slotBands'][0]
        b4_top, b4_bot = geo['slotBands'][4]
        self.assertIsNone(img.crop((0, b4_top, img.width, b4_bot)).getchannel('A').getbbox())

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

        # I5: Loading row stays strictly in the dark safe-zone left of each portrait (never over splash or name).
        scale = 1080 / 2160.0
        for side, expected_top in ((0, round(885 * scale)), (1, round(1932 * scale))):
            row = stats_ui.render_loading_ranked_row(players, 1920, 1080, side)
            self.assertIsNotNone(row)
            img, (ax, ay) = row
            self.assertEqual(ay, expected_top)
            self.assertLess(ay + img.height, expected_top + round(93 * scale))  # Strictly above summoner name!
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


if __name__ == '__main__':
    unittest.main()
