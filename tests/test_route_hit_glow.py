import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import route_hit_glow as fx


class FakePanel:
    created = []

    def __init__(self, mon, log_path, *, decorative):
        assert decorative
        self.created.append(self)
        self.frames = []
        self.closed = False

    def show_decoration(self, image):
        self.frames.append((self.inline_anchor, self.decorative_alpha, image))
        return True

    def keep_above(self, hwnd):
        self.above = hwnd

    def close(self):
        self.closed = True


class HitGlowTest(unittest.TestCase):
    def setUp(self):
        FakePanel.created.clear()
        self.enterContext(patch.object(fx, 'Panel', FakePanel))
        self.allowed = self.enterContext(patch.object(fx, 'animations_enabled', return_value=True))
        self.owner = SimpleNamespace(mon=1, target_hwnd=9, log_path=None, hwnd=15)
        self.rect = (100, 40, 3940, 2200)
        self.layout = {'frames': [(200+730*i, 380, 644, 1058) for i in range(4)],
                       'routeBadgeCenters': {i: (776+730*i, 1371, 108) for i in range(4)}}
        self.glow = fx.RouteHitGlow(self.fail)
        self.addCleanup(self.glow.close)

    def tick(self, now, cards=(1,), existing=(), visit='hand', allow=True):
        hits = {i: [{'cardId': card}, {'cardId': card}] for i, card in enumerate(cards) if card}
        self.glow.sync(self.owner, self.rect, self.layout, hits, set(existing), visit, now, allow)

    def test_double_glow_has_shared_peak_and_clear_text(self):
        self.tick(0)
        self.tick(1)
        top, badge = FakePanel.created
        self.assertTrue(self.glow.active)
        self.assertEqual(badge.above, self.owner.hwnd)
        for panel, cx, cy, opacity in [(top, 522, 618, 199), (badge, 776, 1371, 140)]:
            (x,y), alpha, image = panel.frames[-1]
            w,h = image.size
            self.assertEqual(alpha, opacity)
            self.assertLessEqual(abs(x+w/2-cx), 1)
            self.assertLessEqual(abs(y+h/2-cy), 1)
            pixels = np.frombuffer(image.bgra, np.uint8).reshape(h,w,4)
            self.assertTrue((pixels[:,:,:3] <= pixels[:,:,3:]).all())
            self.assertGreater(pixels[h//2,w//2,3], 245)
            self.assertEqual(pixels[0,0,3], 0)
        self.assertGreater(top.inline_anchor[1], 380+60)
        self.assertLess(top.inline_anchor[1]+top.frames[-1][2].size[1], 380+435)
        self.assertGreater(badge.inline_anchor[0], 776-54)
        self.tick(1.01)
        self.assertEqual(len(top.frames), 2)
        self.tick(1.48)
        self.assertFalse(self.glow.active)
        self.assertTrue(top.closed and badge.closed)
        self.tick(3)
        self.assertEqual(len(FakePanel.created), 2)

    def test_mirrored_beams_and_no_video(self):
        with patch.object(fx.cv2, 'VideoCapture', side_effect=AssertionError):
            left, right = [np.frombuffer(fx._image(6, 96, small).bgra, np.uint8)
                           .reshape(96,96,4)[:,:,3] for small in (False, True)]
        self.assertTrue(np.array_equal(left, right[:,::-1]))
        self.assertGreater(left[:42,:42].sum(), left[:42,54:].sum()*2)

    def test_existing_light_owns_upper_slot_even_if_it_stops(self):
        self.tick(0, (1,2,3,4), (0,3))
        self.assertEqual(len(FakePanel.created), 6)
        self.tick(.5, (1,2,3,4), (1,2))
        self.assertEqual(len([p for p in FakePanel.created if not p.closed]), 4)
        self.assertTrue(all(p.inline_anchor[1]>1200 for p in FakePanel.created if not p.closed))
        self.tick(.7, (1,2,3,4))
        self.assertEqual(len(FakePanel.created), 6)

    def test_hide_does_not_replay_and_only_replaced_slots_restart(self):
        self.tick(0, (1,2))
        self.glow.hide()
        self.tick(.1, (1,2))
        self.assertFalse(self.glow.active)
        self.tick(.2, (1,3))
        self.assertEqual(len(FakePanel.created), 6)
        self.tick(.4, (1,None))
        self.assertFalse(self.glow.active)
        self.tick(.5, (1,2))
        self.assertEqual(len(FakePanel.created), 8)
        self.tick(.6, (1,2), visit='new')
        self.assertEqual(len(FakePanel.created), 12)
        self.glow.reset()
        self.tick(.7, (1,2), visit='new')
        self.assertEqual(len(FakePanel.created), 16)
        self.glow.close()
        self.assertTrue(all(p.closed for p in FakePanel.created))

    def test_disabled_and_missing_targets(self):
        self.tick(0, allow=False)
        self.tick(.1)
        self.allowed.return_value = False
        self.tick(.2, (2,))
        self.allowed.return_value = True
        self.tick(.3, (2,))
        self.layout['routeBadgeCenters'].clear()
        self.tick(.4, (3,))
        self.assertFalse(self.glow.active)
        self.assertFalse(FakePanel.created)

    def test_windows_closed_on_failed_upload(self):
        messages = []
        self.glow.log = messages.append
        with patch.object(FakePanel, 'show_decoration', side_effect=OSError('upload')):
            self.tick(0)
        self.assertFalse(self.glow.active)
        self.assertEqual(len(messages), 1)
        self.assertTrue(all(p.closed for p in FakePanel.created))
