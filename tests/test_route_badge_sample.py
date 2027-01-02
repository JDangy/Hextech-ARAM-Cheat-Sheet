"""05 follows the submitted main frame with a pair of arcs inside the seal."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

import route_hit_glow as fx


def pixels(index, effect, diameter):
    image, ox, oy = fx.badge_layer(fx.badge_sample(index, effect), diameter)
    assert image.size == (diameter, diameter)
    assert (ox, oy) == (diameter//2, diameter//2)
    return np.frombuffer(image.bgra, np.uint8).reshape(diameter, diameter, 4)


class BadgeSampleTest(unittest.TestCase):
    def test_only_acquire_and_skill_use_their_own_submitted_frame_window(self):
        with patch.object(fx.cv2, 'VideoCapture', side_effect=AssertionError):
            for effect, first, last in (('win', 84, 133), ('both', 83, 132)):
                for index in range(269):
                    expected = (index, effect) if first <= index <= last else None
                    self.assertEqual(fx.badge_sample(index, effect), expected)
                    self.assertIsNone(fx.badge_sample(index, 'route'))  # stage
            self.assertIsNone(fx.badge_sample(108, 'unknown'))

    def test_clipped_premultiplied_ring_at_all_sizes_on_every_active_frame(self):
        for d in (34, 54, 72, 107):
            axis = np.arange(d) + .5 - d / 2
            outside = np.hypot(axis[None, :], axis[:, None]) >= d / 2
            for step in range(-24, 26):
                with self.subTest(diameter=d, step=step):
                    p = pixels(108 + step, 'win', d)
                    # Skill's moving rim reaches the seal one frame earlier.
                    self.assertTrue(np.array_equal(p, pixels(107 + step, 'both', d)))
                    self.assertFalse(p[outside].any())
                    self.assertTrue((p[:, :, :3] <= p[:, :, 3:]).all())
                    alpha = p[:, :, 3].astype(np.int16)
                    self.assertGreater(alpha.max(), 0)
                    self.assertLessEqual(alpha[d//2, d//2], 3)
                    self.assertLessEqual(np.abs(alpha - alpha[:, ::-1]).max(), 1)

    def test_equal_arcs_rise_from_bottom_ice_left_lilac_right_then_white_star(self):
        for effect, contact in (('win', 108), ('both', 107)):
            start = pixels(contact - 18, effect, 107)
            self.assertGreater(start[99, 53, 3], 100)
            self.assertFalse(start[:54, :, 3].any())
            mid = pixels(contact - 8, effect, 107)
            self.assertFalse(mid[9, 53, 3])
            left, right = mid[53, 7], mid[53, 99]
            # Premultiplied BGRA. Both halves have the same coverage.
            self.assertEqual(left[3], right[3])
            self.assertGreater(left[3], 180)
            self.assertGreater(left[1], left[2])
            self.assertGreater(right[2], right[1])
            self.assertGreater(right[0], right[2])
            self.assertGreater(left[0], left[2])
            crest = pixels(contact + 2, effect, 107)
            self.assertTrue((crest[9, 53] >= 250).all())
            self.assertLess(crest[99, 53, 2], 230)

    def test_crest_and_release_finish_before_the_ambient_rim(self):
        for effect, contact in (('win', 108), ('both', 107)):
            energy = [int(pixels(contact + step, effect, 107)[:, :, 3].sum())
                      for step in range(-24, 26)]
            self.assertEqual(int(np.argmax(energy)) - 24, 2)
            self.assertTrue(all(a > b for a, b in zip(energy[30:], energy[31:])))
            self.assertLess(energy[-1], .01 * max(energy))
            for index in (contact + 26, 144, 148, 268):
                self.assertIsNone(fx.badge_sample(index, effect))

    def test_only_submitted_frames_follow_primary_without_a_second_timer(self):
        owner = SimpleNamespace(target_hwnd=2,mon=1,log_path=None,hwnd=5)
        layout = dict(frames=[(858,384,645,1053)], routeBadgeCenters={0:(1431,1370,107)})
        reports = []
        hud = fx.RouteHitGlow(self.fail, report=reports.append)
        self.addCleanup(hud.close)
        panel = Mock(visible=True, backgrounded=False)
        make = self.enterContext(patch.object(fx,'Panel',return_value=panel))
        self.enterContext(patch.object(fx,'_image',side_effect=AssertionError))
        self.enterContext(patch.object(fx.cv2,'VideoCapture',side_effect=AssertionError))
        light = SimpleNamespace(key=None,entry_frame=None,badge_frame=None)

        def sync(now,signal='route',card=3131,allow=True):
            hud.sync(owner,(0,0,3840,2160),layout,{0:[dict(cardId=card)]},
                     {0:signal},'hand',now,allow,lights=[light])

        sync(0)
        self.assertFalse(hud.active)
        light.key = (2, 'visit', (0,3131,'gold','route'),False,'square-fixed')
        light.entry_frame = 79
        light.badge_frame = fx.badge_sample(79, 'win')
        sync(.05)
        self.assertFalse(hud.active)
        make.assert_not_called()
        light.entry_frame = 84
        light.badge_frame = fx.badge_sample(84, 'win')
        panel.show_decoration.return_value = False
        sync(.1)
        self.assertFalse(reports)
        panel.show_decoration.return_value = True
        sync(.2)
        self.assertEqual(panel.inline_anchor,(1378,1317))
        self.assertEqual(panel.decorative_alpha,fx.BADGE_OPACITY)
        self.assertIn('卡=3131 部位=圆标 帧=84', reports[0])
        image,dx,dy = fx.badge_layer(light.badge_frame,107,'gold')
        panel.show_decoration.assert_called_with(image)
        self.assertEqual((panel.inline_anchor[0]+dx,panel.inline_anchor[1]+dy),(1431,1370))
        sync(4.0)
        self.assertEqual(panel.show_decoration.call_count, 2)
        self.assertTrue(hud.active)
        light.entry_frame = 110
        light.badge_frame = fx.badge_sample(110, 'win')
        sync(4.1)
        self.assertEqual(panel.show_decoration.call_count,3)
        self.assertEqual(len(reports),1)
        self.assertEqual(make.call_count,2)  # one failed window and one accepted
        sync(4.2,card=1151)
        self.assertFalse(hud.active)
        light.key = (2, 'visit', (0,1151,'gold','both'),False,'square-fixed')
        sync(4.3,'both',1151)
        self.assertFalse(hud.active)
        light.badge_frame = fx.badge_sample(110, 'both')
        sync(4.4,'both',1151)
        self.assertTrue(hud.active)
        self.assertIn('卡=1151 部位=圆标 帧=110', reports[-1])
        sync(4.5,'both',1151,False)
        self.assertFalse(hud.active)
        light.entry_frame = 111  # previous sample cannot follow an unmatched upload
        sync(4.6,'both',1151)
        self.assertFalse(hud.active)
        light.entry_frame = 132
        light.badge_frame = fx.badge_sample(132, 'both')
        sync(4.7,'both',1151)
        self.assertTrue(hud.active)
        panel.close.reset_mock()
        last_count = panel.show_decoration.call_count
        for frame in (133, 144, 148, 268):
            light.entry_frame = frame
            light.badge_frame = fx.badge_sample(frame, 'both')
            sync(4.8 + frame/60, 'both', 1151)
            self.assertFalse(hud.active)
        self.assertEqual(panel.show_decoration.call_count, last_count)
        panel.close.assert_called_once()
