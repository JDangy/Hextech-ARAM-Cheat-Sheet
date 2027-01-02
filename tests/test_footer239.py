"""Probe only the transient compact layout. Run with no League windows."""
import unittest

import numpy as np
from PIL import Image
import choice_layout as cl
from test_footer208 import Replay, scene


def obstruct(trial, index=1):
    count = len(trial.event['slots'])
    rect = cl.viewport_frames(1280, 720, count)[index]
    left, top, right, _ = cl.place_footers([rect], (1280, 720), [180])['bands'][0]
    mid = (left + right) // 2
    trial.frame[top+3:top+35, mid-25:mid+26, :3] = 245


def paint_stats(trial):
    game = Image.fromarray(trial.frame[:, :, [2, 1, 0, 3]])
    game.alpha_composite(trial.mini.show_image.call_args.args[0], trial.mini.inline_anchor)
    trial.frame[:] = np.asarray(game)[:, :, [2, 1, 0, 3]]


class CompactFooterRecovery(unittest.TestCase):
    def test_clear_recovers_with_own_statistics_already_visible(self):
        for count in (3, 4):
            with self.subTest(count=count), Replay(scene(count), count) as trial:
                obstruct(trial)
                trial.show()
                before = trial.sh.choice_probe
                self.assertEqual(before['footerHeights'][1], 90)
                self.assertAlmostEqual(trial.retry.at, .1)
                trial.frame[:] = trial.clean
                paint_stats(trial)
                trial.now = trial.retry.at
                trial.show(True)
                after = trial.sh.choice_probe
                self.assertEqual(after['footerHeights'], [180]*count)
                self.assertNotIn('_fullSizeBlocked', after)
                self.assertNotIn(1, after.get('tightSides', {}))
                self.assertNotIn(1, after.get('footerParts', {}))
                for index in range(count):
                    if index != 1:
                        self.assertEqual(after['bands'][index], before['bands'][index])
                self.assertIsNone(trial.retry.at)
                trial.mini.hide.assert_not_called()

    def test_persistent_body_text_never_hidden_or_redrawn(self):
        with Replay(scene(3), 3) as trial:
            obstruct(trial)
            trial.show()
            self.assertEqual(trial.sh.choice_probe['footerHeights'], [180, 90, 180])
            paint_stats(trial)
            for deadline in (.1, .3, .7):
                self.assertAlmostEqual(trial.retry.at, deadline)
                trial.now = trial.retry.at
                trial.show(True)
                self.assertEqual(trial.sh.choice_probe['footerHeights'], [180, 90, 180])
            self.assertIsNone(trial.retry.at)
            self.assertEqual(trial.mini.show_image.call_count, 1)
            trial.mini.hide.assert_not_called()

    def test_full_size_adds_no_timer(self):
        with Replay(scene(3), 3) as trial:
            trial.show()
            self.assertEqual(trial.sh.choice_probe['footerHeights'], [180]*3)
            self.assertIsNone(trial.retry.at)

    def test_empty_slot_first_then_promote(self):
        with Replay(scene(3), 3) as trial:
            trial.cover([2])
            obstruct(trial, 0)
            trial.show()
            self.assertEqual(trial.sh.choice_probe['footerHeights'], [90, 180, None])
            trial.cover([])
            trial.now = trial.retry.at
            trial.show(True)
            self.assertEqual(trial.sh.choice_probe['footerHeights'], [90, 180, 180])
            trial.now = trial.retry.at
            trial.show(True)
            self.assertEqual(trial.sh.choice_probe['footerHeights'], [180, 180, 180])
            self.assertIsNone(trial.retry.at)
