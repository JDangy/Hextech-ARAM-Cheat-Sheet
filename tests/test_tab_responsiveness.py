"""No game, window, or real key input required."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent
if __name__ == '__main__':
    sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'standalone-build/payload/mvp/vision')]
import playbook_overlay as hud
from test_playbook_overlay import RecordingPanel, TAB_ARROWS


class ScoreboardRecognition(unittest.TestCase):
    def setUp(self):
        self.target = (7, (0, 0, 3840, 2160), 'game')
        self.probe = hud.ScoreboardProbe()
        with Image.open(ROOT / 'verification/release-replay/alistar-score-header.png') as im:
            self.frame = np.array(im)[:, :, ::-1].copy()

    def capture(self):
        def grab(box):
            self.assertEqual(box, dict(left=1800, top=580, width=240, height=72))
            return self.frame
        return SimpleNamespace(grab=grab)

    def test_toggle_without_tab_and_close(self):
        self.assertTrue(self.probe.poll(self.target, True, False, self.capture, 1.0))
        self.frame[44:, 98:142] = 0
        self.assertFalse(self.probe.poll(self.target, True, False, self.capture, 1.04))
        self.assertFalse(self.probe.poll(self.target, True, False, self.fail, 1.08))
        self.frame.fill(0)
        self.assertFalse(self.probe.poll(self.target, True, False, self.capture, 1.25))

    def test_scoped_capture_and_immediate_key(self):
        self.assertFalse(self.probe.poll(None, False, False, self.fail, 1.0))
        self.assertTrue(self.probe.poll(self.target, True, True, self.fail, 1.1))
        self.assertFalse(self.probe.poll(self.target, False, False, self.fail, 1.2))
        self.assertFalse(self.probe.poll(self.target, True, False,
                                         lambda: SimpleNamespace(grab=lambda box: None), 1.3))

    @patch.object(hud, 'Panel', RecordingPanel)
    def test_alistar_board_shows_guide_without_key(self):
        owner = SimpleNamespace(target_hwnd=7, target_rect=self.target[1], mon={}, log_path=None)
        state = dict(heroId=12, inventoryIds=[1011, 3070, 220013], confirmedAugmentIds=[],
                     state='in_game', gameMode='KIWI')
        guide = hud.PlaybookHUD(self.fail)
        guide.sync_state(owner, state)
        active = self.probe.poll(self.target, True, False, self.capture, 1.)
        scene = hud.guide_scene(None, active, state, True, True, False)
        self.assertEqual(scene, 'tab')
        self.assertTrue(guide.show(owner, scene, state, True, None, visit=1, interactive=False,
                                   tab_active=lambda: hud.scoreboard_visible(self.capture, self.target[1])))
        self.assertIsNotNone(guide.panel.image.getbbox())
        self.assertFalse(guide.panel.spots)


class TabWake(unittest.TestCase):
    def test_only_transition_interrupts_idle_wait(self):
        for before in (False, True):
            for change in (.023, .50):
                now = [0.]
                def key_state(key):
                    self.assertEqual(key, 9)
                    return 0x8001 if (now[0] >= change) != before else 1
                with patch.object(hud, 'time') as timer:
                    timer.monotonic.side_effect = lambda: now[0]
                    timer.sleep.side_effect = lambda dt: now.__setitem__(0, now[0] + dt)
                    hud.wait_tab_edge(.12, key_state, before)
                self.assertAlmostEqual(now[0], .03 if change < .12 else .12)
                self.assertLessEqual(timer.sleep.call_count, 13)


@patch.object(hud, 'Panel', RecordingPanel)
class TabReuse(unittest.TestCase):
    def setUp(self):
        self.owner = SimpleNamespace(target_hwnd=7, target_rect=(0, 0, 3840, 2160), mon={}, log_path=None)
        self.state = dict(heroId=119, inventoryIds=[], confirmedAugmentIds=[])
        self.guide = hud.PlaybookHUD(self.fail)
        self.guide.sync_state(self.owner, self.state)
        self.assertGreater(len(self.guide.progress.routes), 1)
        draw = patch.object(hud, 'render_tab_banner', wraps=hud.render_tab_banner)
        self.draw = draw.start()
        self.addCleanup(draw.stop)

    def show(self, visit=1, active=True, interactive=True):
        return self.guide.show(self.owner, 'tab', self.state, False, None, visit=visit,
                               interactive=interactive, tab_active=lambda: active)

    def test_idle_does_not_show_and_repeated_visits_do_not_render(self):
        for _ in range(10):
            self.guide.prime_tab(self.owner)
        self.assertEqual(self.draw.call_count, 1)
        self.assertIsNone(self.guide.panel)
        for visit in range(1, 5):
            self.assertTrue(self.show(visit))
            self.assertTrue(self.show(visit))
            self.assertEqual(self.guide.panel.uploads, visit)
            self.assertEqual(set(self.guide.panel.spots), TAB_ARROWS)
            self.guide.hide()
            self.assertFalse(self.guide.panel.spots)
        self.assertEqual(self.draw.call_count, 1)

    def test_poppy_4k_arrow_centres_switch_only_with_multiple_routes(self):
        # Synthetic routes avoid relying on a particular release's Poppy catalogue.
        routes = [dict(id=f'test-78-{i}', heroId=78, hero='Poppy', title=f'Build {i}',
                       runes=[dict(id=1045, name='Core')]) for i in (1, 2)]
        self.state['heroId'] = 78
        with patch.object(hud, '_champion_routes', return_value=routes[:1]):
            self.assertTrue(self.show())
            self.assertTrue(self.guide.panel.image.getbbox())
            self.assertFalse(self.guide.panel.spots)
        self.owner.target_hwnd += 1
        with patch.object(hud, '_champion_routes', return_value=routes):
            self.assertTrue(self.show(2))
            panel = self.guide.panel
            self.assertEqual(set(panel.spots), TAB_ARROWS)
            # Absolute points on the title chevrons in a 3840x2160 game.
            for x, action, expected in ((2222, 'tab-next', 1), (1618, 'tab-prev', 0)):
                hits = [name for name, (l, t, r, b) in panel.spots.items()
                        if l <= x - panel.pos[0] < r and t <= 186 - panel.pos[1] < b]
                self.assertEqual(hits, [action])
                panel.actions.extend(hits)
                self.assertTrue(self.show(2))
                self.assertEqual((self.guide.route, self.guide.progress.main), (expected, expected))
                self.assertEqual(self.draw.call_args.args[1], expected)
            self.assertEqual(self.draw.call_count, 4)

    def test_passive_visit_uses_same_pixels_without_controls_or_stale_clicks(self):
        self.assertTrue(self.show())
        self.assertEqual(set(self.guide.panel.spots), TAB_ARROWS)
        self.guide.panel.actions.append('tab-next')
        self.guide.invalidate_tab()  # The foreground game was lost.
        self.assertFalse(self.guide.panel.spots)
        self.assertEqual(self.guide.route, 0)
        self.assertTrue(self.show(2, interactive=False))
        self.assertFalse(self.guide.panel.spots)
        self.guide.panel.actions.append('tab-next')
        self.assertTrue(self.show(2, interactive=False))
        self.assertTrue(self.show(2))
        self.assertEqual(set(self.guide.panel.spots), TAB_ARROWS)
        self.assertEqual(self.guide.route, 0)
        self.assertEqual(self.draw.call_count, 2)

    def test_inputs_invalidate_pixels_even_within_a_visit(self):
        self.guide.prime_tab(self.owner)
        self.assertTrue(self.show())
        self.state['inventoryIds'] = [1001]
        self.assertTrue(self.show())
        self.state['confirmedAugmentIds'] = [next(iter(self.guide.progress.available))]
        self.assertTrue(self.show())
        index = (self.guide.route + 1) % len(self.guide.progress.routes)
        self.guide.progress.select(index, 'lock')
        self.guide._sync_choice()
        self.assertTrue(self.show())
        self.assertEqual(self.draw.call_args.args[1], index)
        self.owner.target_rect = (0, 0, 1920, 1080)
        self.assertTrue(self.show())
        self.assertEqual(self.guide.panel.image.height, 235)
        self.state['heroId'] = 37
        self.assertTrue(self.show())
        self.owner.target_hwnd = 8
        self.assertTrue(self.show())
        self.assertEqual(self.draw.call_count, 7)

    def test_focus_loss_and_key_release_before_upload(self):
        self.assertFalse(self.show(active=False))
        self.assertEqual(self.guide.panel.uploads, 0)
        self.assertTrue(self.show(2))
        self.guide.invalidate_tab()
        self.assertFalse(self.guide.panel.visible)
        self.assertTrue(self.show(3))
        self.assertEqual(self.draw.call_count, 2)

    def test_unknown_hero_cannot_reuse_last_frame(self):
        self.assertTrue(self.show())
        self.state['heroId'] = None
        self.assertFalse(self.show())
        self.guide.prime_tab(self.owner)
        self.assertFalse(self.guide.panel.visible)
        self.assertEqual(self.draw.call_count, 1)


if __name__ == '__main__':
    unittest.main()
