"""Comprehensive unit tests for the opt-in Ranked enemy spell & ultimate stopwatch."""
from __future__ import annotations

import ast
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.append(str(ROOT / 'src'))
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))

import build_standalone
import ranked_insights as ri
import ranked_preview as rp
import ranked_spell_stopwatch as rsw
import ranked_stats_views as rsv


def _load_game_settings_api():
    """Import `GamePreferences` & `read_game_settings` directly, or extract from AST outside unpacked runtime."""
    try:
        import playbook_overlay as po
        return po.GamePreferences, po.read_game_settings
    except (ModuleNotFoundError, FileNotFoundError):
        src = (ROOT / 'src' / 'playbook_overlay.py').read_text(encoding='utf-8')
        tree = ast.parse(src)
        ns = {'json': json, 'NamedTuple': __import__('typing').NamedTuple}
        for node in tree.body:
            if (isinstance(node, ast.ClassDef) and node.name == 'GamePreferences') or (
                isinstance(node, ast.FunctionDef) and node.name == 'read_game_settings'
            ):
                exec(compile(ast.Module(body=[node], type_ignores=[]), 'playbook_overlay.py', 'exec'), ns)
        return ns['GamePreferences'], ns['read_game_settings']


class StopwatchConfigAndAssetsTests(unittest.TestCase):
    def test_default_off_in_game_preferences_and_settings_reader(self):
        GamePreferences, read_game_settings = _load_game_settings_api()
        prefs = GamePreferences()
        self.assertIs(prefs.ranked_spell_stopwatch_enabled, False)

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / 'settings.json'
            # Missing file -> False
            self.assertIs(read_game_settings(cfg).ranked_spell_stopwatch_enabled, False)
            # Empty JSON -> False
            cfg.write_text('{}', encoding='utf-8')
            self.assertIs(read_game_settings(cfg).ranked_spell_stopwatch_enabled, False)
            # Explicit false or truthy non-bool -> False
            cfg.write_text(json.dumps({'ranked_spell_stopwatch_enabled': False}), encoding='utf-8')
            self.assertIs(read_game_settings(cfg).ranked_spell_stopwatch_enabled, False)
            cfg.write_text(json.dumps({'ranked_spell_stopwatch_enabled': 1}), encoding='utf-8')
            self.assertIs(read_game_settings(cfg).ranked_spell_stopwatch_enabled, False)
            # Explicit true -> True
            cfg.write_text(json.dumps({'ranked_spell_stopwatch_enabled': True}), encoding='utf-8')
            self.assertIs(read_game_settings(cfg).ranked_spell_stopwatch_enabled, True)

    def test_bundled_spell_icons_and_insights_tables_and_build_whitelist(self):
        self.assertIn('mvp/vision/ranked_spell_stopwatch.py', build_standalone.RANKED_ADDITIONS)
        for sid in (1, 3, 4, 6, 7, 11, 12, 14, 21):
            self.assertTrue(build_standalone.is_ranked_addition(f'mvp/assets/spells/{sid}.png'))
            icon = rsw.load_spell_icon(sid, 24)
            self.assertIsNotNone(icon, f'Missing bundled spell icon {sid}.png')
            self.assertEqual(icon.size, (24, 24))
            self.assertEqual(icon.mode, 'RGBA')

        snap = ri.load_insights_snapshot()
        ults = ri.get_ult_cooldowns(snap)
        ah = ri.get_item_ability_haste(snap)
        uh = ri.get_item_ultimate_haste(snap)
        sh = ri.get_item_summoner_haste(snap)

        self.assertGreaterEqual(len(ults), 170)
        self.assertEqual(ults[122], (120.0, 100.0, 80.0))  # Darius
        self.assertEqual(ults[126], (6.0,))               # Jayce
        self.assertEqual(sh.get(3158), 10)                # Ionian Boots of Lucidity
        self.assertEqual(ah.get(3158), 10)
        self.assertEqual(ah.get(3071), 20)                # Black Cleaver
        self.assertEqual(uh.get(3118), 20)                # Malignance
        self.assertEqual(uh.get(3073), 30)                # Experimental Hexplate
        # Spear of Shojin (3161) grants Basic Ability Haste only — must NOT apply to ultimate haste
        self.assertEqual(ah.get(3161, 0), 0)
        self.assertEqual(uh.get(3161, 0), 0)


class StopwatchCooldownAndParsingTests(unittest.TestCase):
    def test_parse_summoner_spells_raw_english_and_chinese(self):
        cases = [
            ({'rawDisplayName': 'GeneratedTip_SummonerSpell_SummonerFlash_DisplayName', 'displayName': 'Flash'}, 4),
            ({'rawDisplayName': '', 'displayName': '闪现'}, 4),
            ({'rawDisplayName': 'GeneratedTip_SummonerSpell_S12_SummonerTeleportUpgrade_DisplayName', 'displayName': '解封的传送'}, 12),
            ({'displayName': 'Teleport'}, 12),
            ({'displayName': '传送'}, 12),
            ({'rawDisplayName': 'SummonerBoost', 'displayName': '净化'}, 1),
            ({'displayName': 'Cleanse'}, 1),
            ({'rawDisplayName': 'SummonerExhaust', 'displayName': '虚弱'}, 3),
            ({'rawDisplayName': 'SummonerHaste', 'displayName': '疾跑'}, 6),
            ({'displayName': '幽灵疾步'}, 6),
            ({'displayName': 'Ghost'}, 6),
            ({'rawDisplayName': 'SummonerHeal', 'displayName': '治疗术'}, 7),
            ({'rawDisplayName': 'SummonerSmiteAvatarOffensive', 'displayName': '烈焰惩戒'}, 11),
            ({'displayName': 'Smite'}, 11),
            ({'rawDisplayName': 'SummonerDot', 'displayName': '引燃'}, 14),
            ({'displayName': '点燃'}, 14),
            ({'displayName': 'Ignite'}, 14),
            ({'rawDisplayName': 'SummonerBarrier', 'displayName': '屏障'}, 21),
        ]
        for raw, expected in cases:
            self.assertEqual(rsw.parse_summoner_spell_id(raw), expected, f'Failed for {raw!r}')

    def test_nine_spells_base_cd_unleashed_tp_and_summoner_haste(self):
        expected_base = {1: 240, 3: 240, 4: 300, 6: 240, 7: 240, 11: 90, 12: 300, 14: 180, 21: 180}
        for sid, cd in expected_base.items():
            self.assertEqual(rsw.summoner_effective_cooldown(sid, game_time=300.0, summoner_haste=0), cd)

        # Teleport >= 10:00 (600s) automatically uses Unleashed Teleport 240s
        self.assertEqual(rsw.summoner_effective_cooldown(12, game_time=599.9, summoner_haste=0), 300)
        self.assertEqual(rsw.summoner_effective_cooldown(12, game_time=600.0, summoner_haste=0), 240)

        # Ionian Boots (+10 summoner haste): Flash 300 * 100 / 110 = 273s
        self.assertEqual(rsw.summoner_effective_cooldown(4, game_time=400.0, summoner_haste=10), 273)
        # Unleashed TP + Ionian Boots: 240 * 100 / 110 = 218s
        self.assertEqual(rsw.summoner_effective_cooldown(12, game_time=720.0, summoner_haste=10), 218)

    def test_ultimate_ranks_haste_pre6_and_short_ult_disabled(self):
        # Darius (122): 120 / 100 / 80
        pre6 = rsw.ultimate_slot_spec(122, 5)
        self.assertEqual(pre6['status'], 'locked_pre6')
        self.assertFalse(pre6['clickable'])
        self.assertEqual(pre6['disabledLabel'], '6级')

        lv6 = rsw.ultimate_slot_spec(122, 6, ability_haste=0, ultimate_haste=0)
        self.assertEqual((lv6['status'], lv6['rank'], lv6['effectiveCd']), ('ready', 1, 120))
        lv11 = rsw.ultimate_slot_spec(122, 11, ability_haste=20, ultimate_haste=30)
        # 100 * 100 / (100 + 50) = 67
        self.assertEqual((lv11['status'], lv11['rank'], lv11['effectiveCd']), ('ready', 2, 67))
        lv16 = rsw.ultimate_slot_spec(122, 16, ability_haste=25, ultimate_haste=0)
        # 80 * 100 / 125 = 64
        self.assertEqual((lv16['status'], lv16['rank'], lv16['effectiveCd']), ('ready', 3, 64))

        # Form-swap / short-CD champions (< 15s rank-1 CD or Karma/Shyvana) disabled cleanly
        for short_cid in (126, 76, 60, 77, 43, 38, 142, 96):
            spec = rsw.ultimate_slot_spec(short_cid, 11)
            self.assertEqual(spec['status'], 'disabled_short_ult', f'Champion {short_cid} should be disabled_short_ult')
            self.assertFalse(spec['clickable'])
            self.assertEqual(spec['disabledLabel'], '—')

    def test_item_haste_deduplicates_unique_passives(self):
        haste = rsw.compute_player_item_haste([
            {'itemID': 3071},  # Black Cleaver: 20 AH
            {'itemID': 3158},  # Ionian Boots: 10 AH + 10 SH
            {'itemID': 3158},  # Duplicate boots: SH unique passive stays 10
            {'itemID': 3118},  # Malignance: 15 AH + 20 UH
            {'itemID': 3073},  # Experimental Hexplate: 30 UH
        ])
        self.assertEqual(haste['summonerHaste'], 10)
        self.assertEqual(haste['ultimateHaste'], 50)
        self.assertGreaterEqual(haste['abilityHaste'], 45)


class StopwatchStateMachineTests(unittest.TestCase):
    def test_default_5s_click_delay_deduction_floor_and_override(self):
        self.assertEqual(rsw.DEFAULT_CLICK_DELAY_S, 5.0)
        sw = rsw.RankedSpellStopwatch()
        # 300s Flash -> 295s initial remaining (progress starts at 1.0 full ring)
        self.assertTrue(sw.handle_click(0, 'D', 'left', 300, game_time=500.0, mono=10.0))
        self.assertAlmostEqual(sw.get_remaining(0, 'D', game_time=500.0, mono=10.0), 295.0, places=2)
        # 100s Ult -> 95s initial remaining
        self.assertTrue(sw.handle_click(1, 'R', 'left', 100, game_time=500.0, mono=10.0))
        self.assertAlmostEqual(sw.get_remaining(1, 'R', game_time=500.0, mono=10.0), 95.0, places=2)
        # Ultra-short 4s CD -> floors cleanly at 1.0s without immediately disappearing
        self.assertTrue(sw.handle_click(2, 'R', 'left', 4, game_time=500.0, mono=10.0))
        self.assertAlmostEqual(sw.get_remaining(2, 'R', game_time=500.0, mono=10.0), 1.0, places=2)
        # Pure cooldown formula stays untouched (no delay subtracted)
        self.assertEqual(rsw.summoner_effective_cooldown(4, game_time=300.0, summoner_haste=0), 300)
        # Explicit click_delay_seconds=0.0 disables deduction
        sw_zero = rsw.RankedSpellStopwatch(click_delay_seconds=0.0)
        self.assertTrue(sw_zero.handle_click(0, 'D', 'left', 300, game_time=500.0, mono=10.0))
        self.assertAlmostEqual(sw_zero.get_remaining(0, 'D', game_time=500.0, mono=10.0), 300.0, places=2)

    def test_click_start_throttle_adjust_right_clear_expiry_and_match_reset(self):
        sw = rsw.RankedSpellStopwatch()
        sw.sync_match(('match-1', 420), active=True)

        # Left click idle -> starts countdown using 273s Flash minus default 5s click delay = 268s
        self.assertTrue(sw.handle_click(0, 'D', 'left', 273, game_time=500.0, mono=10.0))
        self.assertAlmostEqual(sw.get_remaining(0, 'D', game_time=500.0, mono=10.0), 268.0, places=2)

        # Immediate double-click within 0.4s is ignored by throttle
        self.assertFalse(sw.handle_click(0, 'D', 'left', 273, game_time=500.2, mono=10.2))
        self.assertAlmostEqual(sw.get_remaining(0, 'D', game_time=500.2, mono=10.2), 267.8, places=2)

        # Left click after >= 0.4s subtracts 10s
        self.assertTrue(sw.handle_click(0, 'D', 'left', 273, game_time=501.0, mono=11.0))
        self.assertAlmostEqual(sw.get_remaining(0, 'D', game_time=501.0, mono=11.0), 257.0, places=2)

        # Right click immediately clears back to ready
        self.assertTrue(sw.handle_click(0, 'D', 'right', 273, game_time=502.0, mono=12.0))
        self.assertEqual(sw.get_remaining(0, 'D', game_time=502.0, mono=12.0), 0.0)
        self.assertFalse(sw.handle_click(0, 'D', 'right', 273, game_time=502.5, mono=12.5))

        # Left click adjust below 0 auto-resets cleanly (12s - 5s delay = 7s; -10s adjust -> 0)
        self.assertTrue(sw.handle_click(1, 'R', 'left', 12, game_time=600.0, mono=20.0))
        self.assertTrue(sw.handle_click(1, 'R', 'left', 12, game_time=601.0, mono=21.0))
        self.assertEqual(sw.get_remaining(1, 'R', game_time=601.0, mono=21.0), 0.0)

        # Natural expiry auto-resets cleanly (180s - 5s delay = 175s -> expires at 875s)
        self.assertTrue(sw.handle_click(2, 'F', 'left', 180, game_time=700.0, mono=30.0))
        self.assertTrue(sw.has_active_timers(game_time=874.0, mono=204.0))
        self.assertFalse(sw.has_active_timers(game_time=875.5, mono=205.5))

        # Match switch auto-clears all timers
        self.assertTrue(sw.handle_click(0, 'D', 'left', 300, game_time=900.0, mono=250.0))
        self.assertTrue(sw.sync_match(('match-2', 420), active=True))
        self.assertFalse(sw.has_active_timers(game_time=10.0, mono=260.0))

        # Leaving InProgress auto-clears all timers
        self.assertTrue(sw.handle_click(0, 'D', 'left', 300, game_time=100.0, mono=300.0))
        self.assertTrue(sw.sync_match(None, active=False))
        self.assertFalse(sw.has_active_timers(game_time=101.0, mono=301.0))

    def test_monotonic_fallback_when_game_time_absent(self):
        sw = rsw.RankedSpellStopwatch()
        self.assertTrue(sw.handle_click(0, 'D', 'left', 300, game_time=None, mono=50.0))
        self.assertAlmostEqual(sw.get_remaining(0, 'D', game_time=None, mono=65.0), 280.0, places=2)


class StopwatchDockingLayoutAndIntegrationTests(unittest.TestCase):
    def test_blue_and_red_auto_dock_to_enemy_side_with_non_overlapping_hitboxes(self):
        snap = rp.build_preview_loading_snapshot()
        team_one = snap['teamOne']
        team_two = snap['teamTwo']

        # Local player on Blue (teamOne) -> enemy is Red (teamTwo), dock right
        self.assertEqual(rsw.resolve_enemy_side(team_one, team_two), ('teamTwo', 'CHAOS', 'right'))

        # Local player on Red (teamTwo) -> enemy is Blue (teamOne), dock left
        t1_other = [{**p, 'isSelf': False} for p in team_one]
        t2_self = [{**p, 'isSelf': (idx == 0)} for idx, p in enumerate(team_two)]
        self.assertEqual(rsw.resolve_enemy_side(t1_other, t2_self), ('teamOne', 'ORDER', 'left'))

        rows = rsw.build_enemy_stopwatch_rows(team_two, None, enemy_live_team='CHAOS', game_time=900.0)
        sw = rsw.RankedSpellStopwatch()
        sw.set_timer_for_preview(0, 'D', 248.0, 273.0, game_time=900.0, mono=100.0)
        sw.set_timer_for_preview(1, 'R', 86.0, 100.0, game_time=900.0, mono=100.0)
        sw.set_timer_for_preview(3, 'D', 18.0, 300.0, game_time=900.0, mono=100.0)
        enriched = sw.apply_to_rows(rows, game_time=900.0, mono=100.0)

        # Plan A: centered horizontal dock directly below Tab banner across 720p / 1080p / 1440p
        for vw, vh in ((1280, 720), (1920, 1080), (2560, 1440)):
            tab_geo = rsv.tab_ranked_board_geometry(vw, vh, with_stopwatch=True)
            self.assertIsNotNone(tab_geo)
            self.assertGreaterEqual(tab_geo['anchorY'], 4)
            sb_top = round(vh * (580.0 / 2160.0))

            for side in ('right', 'left'):
                img, (ax, ay), hotspots = rsv.render_tab_stopwatch_strip(
                    enriched, vw, vh, dock_side=side, hover_action='timer:0:F',
                )
                tab_cx = tab_geo['anchorX'] + tab_geo['width'] / 2.0
                dock_cx = ax + img.width / 2.0
                self.assertLessEqual(abs(dock_cx - tab_cx), 2.0, f'{vw}x{vh} dock must center under Tab')
                tab_bot = tab_geo['anchorY'] + tab_geo['height']
                self.assertGreaterEqual(ay - tab_bot, 3)
                self.assertLessEqual(ay - tab_bot, 6)
                # Strictly above native scoreboard divider (`scoreboard_box`) and native top border
                self.assertLess(ay + img.height, sb_top, f'{vw}x{vh} dock must stay above scoreboard_box')
                self.assertLess(ay + img.height, tab_geo['nativeScoreboardTop'])

                if (vw, vh) == (1920, 1080):
                    self.assertGreaterEqual(img.width, 600)
                    self.assertLessEqual(img.width, 665)
                    self.assertGreaterEqual(img.height, 36)
                    self.assertLessEqual(img.height, 44)

                # Disabled R slots (Jayce row 2 form-swap, Nautilus row 4 lv5 pre-6) must NOT be in hotspots
                self.assertNotIn('timer:2:R', hotspots)
                self.assertNotIn('timer:4:R', hotspots)
                self.assertIn('timer:0:D', hotspots)
                self.assertIn('timer:1:R', hotspots)
                self.assertIn('timer:3:D', hotspots)

                # Strict pairwise non-overlap of all hotspot rects
                rects = list(hotspots.values())
                for i, (l1, t1, r1, b1) in enumerate(rects):
                    self.assertTrue(0 <= l1 < r1 <= img.width and 0 <= t1 < b1 <= img.height)
                    for l2, t2, r2, b2 in rects[i + 1:]:
                        overlap = (l1 < r2 and l2 < r1 and t1 < b2 and t2 < b1)
                        self.assertFalse(overlap, f'Hotspots overlap on {vw}x{vh} {side}: {(l1,t1,r1,b1)} vs {(l2,t2,r2,b2)}')

        # Non-full team (1v1 / 2v2): renders ONLY present enemy slots and keeps centered without empty holes
        partial_1 = [enriched[0]]
        partial_2 = [enriched[0], enriched[3]]
        img_1, (ax1, _), hs1 = rsv.render_tab_stopwatch_strip(partial_1, 1920, 1080)
        img_2, (ax2, _), hs2 = rsv.render_tab_stopwatch_strip(partial_2, 1920, 1080)
        self.assertLess(img_1.width, img_2.width)
        self.assertLess(img_2.width, 320)
        self.assertLessEqual(abs((ax1 + img_1.width / 2.0) - 960.0), 2.0)
        self.assertLessEqual(abs((ax2 + img_2.width / 2.0) - 960.0), 2.0)
        self.assertTrue(all(k.startswith('timer:0:') for k in hs1))
        self.assertTrue(any(k.startswith('timer:1:') for k in hs2))

    def test_overlay_and_preview_zero_overhead_when_disabled_and_cleanup_in_finally(self):
        src = (ROOT / 'src' / 'overlay.py').read_text(encoding='utf-8')
        self.assertIn("'ranked_tab_timers_panel'", src)
        tree = ast.parse(src)
        panel_attrs = None
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == 'RANKED_PANEL_ATTRS':
                        panel_attrs = ast.literal_eval(node.value)
        self.assertIsNotNone(panel_attrs)
        self.assertIn('ranked_tab_timers_panel', panel_attrs)
        main_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        try_nodes = [n for n in ast.walk(main_fn) if isinstance(n, ast.Try) and n.finalbody]
        finally_calls = {
            (n.func.value.id, n.func.attr)
            for t in try_nodes
            for n in ast.walk(ast.Module(body=t.finalbody, type_ignores=[]))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and isinstance(n.func.value, ast.Name)
        }
        self.assertIn(('sh', 'close_ranked_panels'), finally_calls)

        # Preview controller: off by default -> no ingame_tab_timers panel created; on -> created & visible
        if str(ROOT / 'tests') not in sys.path:
            sys.path.append(str(ROOT / 'tests'))
        from test_ranked_mode_ui import _FakePanel
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'ranked_preview.json'
            mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080, 'is_primary': True}
            ctrl = rp.RankedPreviewController([mon], panel_factory=_FakePanel, path=p)
            rp.write_preview_request('ingame', path=p, now=1000.0, token='ig-off')
            settings_off = Mock(ranked_counter_source='dual', ranked_ledger_enabled=True, ranked_spell_stopwatch_enabled=False)
            self.assertTrue(ctrl.tick(
                settings=settings_off, state={'state': 'offline'}, state_fresh=True,
                now=1001.0, key_state=lambda vk: 0, cursor_pos=(0, 0),
            ))
            self.assertTrue(ctrl.ingame_tab.visible)
            self.assertIsNone(ctrl.ingame_tab_timers)

            settings_on = Mock(ranked_counter_source='dual', ranked_ledger_enabled=True, ranked_spell_stopwatch_enabled=True)
            self.assertTrue(ctrl.tick(
                settings=settings_on, state={'state': 'offline'}, state_fresh=True,
                now=1002.0, key_state=lambda vk: 0, cursor_pos=(0, 0),
            ))
            self.assertIsNotNone(ctrl.ingame_tab_timers)
            self.assertTrue(ctrl.ingame_tab_timers.visible)
            self.assertGreater(len(ctrl.ingame_tab_timers.last_hotspots), 10)
            ctrl.close()
            self.assertIsNone(ctrl.ingame_tab_timers)


if __name__ == '__main__':
    unittest.main()
