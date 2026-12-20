import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from choice_hover import ChoiceHover, hovered_card, surface
from win_overlay import HTTRANSPARENT, MA_NOACTIVATE, Panel, WM_MOUSEACTIVATE, WM_NCHITTEST


class CardHoverTests(unittest.TestCase):
    frames = [(8, 20, 80, 130), (100, 20, 80, 130), (192, 20, 80, 130), (284, 20, 80, 130)]

    def test_pointer_needs_to_be_inside_a_physical_card(self):
        for count in (3, 4):
            frames = self.frames[:count]
            for i, (x,y,w,h) in enumerate(frames):
                self.assertEqual(hovered_card(frames, (x+w//2, y+h//2)), i)
                self.assertIsNone(hovered_card(frames, (x,y)))
                self.assertIsNone(hovered_card(frames, (x+w+2,y+h//2)))
                self.assertIsNone(hovered_card(frames, (x+w//2,y+h+6)))
            self.assertIsNone(hovered_card(frames, None))

    def test_enter_hold_move_to_recommended_card_and_leave(self):
        hover = ChoiceHover(self.fail)
        owner = SimpleNamespace(mon={}, target_hwnd=14, target_rect=(-3840,0,0,2160), log_path=None)
        panel = Mock()
        panel.desired = True
        with (patch('choice_hover.game_cursor', return_value=(44,55)) as cursor,
              patch('choice_hover.animations_enabled', return_value=True),
              patch('choice_hover.Panel', return_value=panel) as factory):
            recommended = ((2,123,'gold','route'),)
            hover.update(owner, self.frames, 3, recommended, 2.)
            self.assertTrue(hover.transitioning)
            hover.update(owner, self.frames, 3, recommended, 2.2)
            self.assertFalse(hover.transitioning)
            self.assertEqual(panel.decorative_alpha, 240)
            hover.update(owner, self.frames, 3, recommended, 3.)
            self.assertEqual(panel.show_decoration.call_count, 2)
            cursor.return_value = (230,55)
            hover.update(owner, self.frames, 3, recommended, 3.1)
            hover.update(owner, self.frames, 3, recommended, 3.3)
            self.assertEqual(panel.inline_anchor, self.frames[2][:2])
            self.assertEqual(panel.decorative_alpha, 148)
            cursor.return_value = None
            hover.update(owner, self.frames, 3, recommended, 3.4)
            panel.hide.assert_called_once()
            self.assertIsNone(hover.drawn)
            factory.assert_called_once_with({}, log_path=None, decorative=True)

    def test_transparent_center_and_pointer_passthrough(self):
        image = surface(322, 530)
        # A present but transparent center must not rewrite icon, name, rank or footer.
        for y in (90,210,265,400,460):
            self.assertEqual(image.bgra[(y*322+160)*4:(y*322+160)*4+4], bytes(4))
        self.assertGreater(max(image.bgra[3::4]), 160)
        decorative = Panel.__new__(Panel)
        decorative._controls = {}
        self.assertEqual(decorative._wndproc(1, WM_NCHITTEST, 0, 0), HTTRANSPARENT)
        self.assertEqual(decorative._wndproc(1, WM_MOUSEACTIVATE, 0, 0), MA_NOACTIVATE)
