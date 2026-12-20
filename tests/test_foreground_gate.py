"""前台门的行为测试：调用真实的 Shower.show / show_loading。

不在前台时：方法返回 False、panel_for 完全不被调用、没有产生任何图像。
在前台时：有可显示的内容和已确认的位置才绘制。
不建窗口（假 Panel）。
"""
import sys
import unittest
from unittest.mock import Mock

from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parent/'src'))

import overlay as ov  # noqa: E402


class FakePanel:
    def __init__(self):
        self.images = []
        self.hidden = 0
        self.disabled = False
        self.desired = self.visible = False

    def show_image(self, img, persistent=False, *, hotspots=None):
        self.images.append(img)
        self.actions = []
        self.hotspots = hotspots
        self.desired = self.visible = True
        return True

    def take_actions(self):
        actions, self.actions = self.actions, []
        return actions

    def hide(self):
        self.hidden += 1
        self.desired = self.visible = False

    def tick(self):
        pass

    def close(self):
        pass


class RecordingShower(ov.Shower):
    """继承真实 Shower，只把窗口换成假对象，并记录 panel_for 被调用几次。"""

    def __init__(self):
        self.fake = FakePanel()
        self.panel = None
        self.last_idx = 0
        self.mode = None
        self.calls = 0
        self.mons = [{'left': 0, 'top': 0, 'width': 1920, 'height': 1080}]
        self.dismissed_views = {}
        self.visit = None
        self.loading_readings = Mock()

    def panel_for(self):
        self.calls += 1
        self.panel = self.fake
        return self.fake


EV_PICK = {'hero': '德莱文', 'lv': 11,
           'winrate': {'tier': 'gold', 'hero': {'name': '德莱文', 'wr': 50.9}, 'patch': '16.22',
                       'rows': [{'id': 1, 'name': '测试卡', 'stat': {'games': 1000, 'delta': 3.0}}]}}
EV_STATE = {'hero': '德莱文', 'respawn': 12, 'state': 'death',
            'winrate': {'tier': None, 'hero': {'name': '德莱文', 'wr': 50.9}, 'patch': '16.22',
                        'topRanked': {k: {'total': 3, 'rows': [
                            {'rank': 1, 'name': '测试卡', 'games': 1000, 'wr': 55.0, 'delta': 4.1}]}
                            for k in ('silver', 'gold', 'prismatic')}}}


class TestForegroundGate(unittest.TestCase):
    def setUp(self):
        self._gv = ov.game_visible

    def tearDown(self):
        ov.game_visible = self._gv

    def _assert_blocked(self, fn, ev):
        ov.game_visible = lambda: False
        sh = RecordingShower()
        self.assertFalse(fn(sh, ev))
        self.assertEqual(sh.calls, 0, 'panel_for 不该被调用')
        self.assertEqual(sh.fake.images, [], '不该产生图像')
        self.assertIsNone(sh.panel)

    def test_pick_blocked_when_not_foreground(self):
        self._assert_blocked(lambda sh, ev: sh.show(ev), EV_PICK)

    def test_loading_blocked_when_not_foreground(self):
        self._assert_blocked(lambda sh, ev: sh.show_loading(ev), dict(EV_STATE, state='waiting'))

    def test_pick_shown_when_foreground(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        import choice_layout
        from card_presets import official_cards

        monitor = {'left': 0, 'top': 0, 'width': 1280, 'height': 720}
        with patch.object(ov, 'monitors', return_value=[monitor]):
            shower = ov.Shower()
        side, inline = FakePanel(), FakePanel()
        side.mon, side.target_rect, side.target_hwnd = monitor, (0, 0, 1280, 720), 42
        side.target_kind, side.visible = 'game', False
        event = {'slots': [['秘术冲拳'], ['亮出你的剑'], ['珠光护手']],
                 'headliner': {'gameBuild': official_cards()['reviewedBuilds'][0]},
                 'winrate': {'rows': [{'id': i, 'name': name} for i, name in
                                      ((1058, '秘术冲拳'), (1134, '亮出你的剑'), (1048, '珠光护手'))]}}
        capture = Mock()
        capture.grab.return_value = SimpleNamespace(size=(1280, 720), rgb=bytes(1280*720*3))
        frames = choice_layout.viewport_frames(1280, 720)
        confirmed = choice_layout.place_footers(frames, (1280, 720), (180, 180, 180))
        with (patch.object(ov, 'game_visible', return_value=True),
              patch.object(shower, 'panel_for', return_value=side),
              patch.object(shower, 'choice_capture', return_value=capture),
              patch.object(choice_layout, 'locate', side_effect=[None, confirmed]),
              patch.object(ov, 'Panel', return_value=inline)):
            self.assertTrue(shower.show(event))
            self.assertFalse(shower.inline_placed)
            self.assertEqual(inline.images, [])
            self.assertTrue(shower.show(event))
            self.assertTrue(shower.inline_placed)
            self.assertEqual(len(inline.images), 1)
            self.assertEqual(side.images, [])

    def test_respawn_countdown_never_opens_a_panel_or_retains_a_manual_one(self):
        sh = RecordingShower()
        sh.mode = 'strategy'
        sh.panel = sh.fake
        sh.panel.target_kind = 'game'
        sh.visit = (1,119,'strategy',1)
        policy = ov.DisplayPolicy()
        for t in range(15):
            policy.update_state(dict(EV_STATE, gameMode='KIWI', heroId=119, respawn=15-t), t)
            self.assertIsNone(policy.choose(t, active=False))
            self.assertIsNone(policy.choose(t, active=True))
            self.assertFalse(sh.retain_background(policy,t,None))

    def test_close_keeps_module_hidden_until_next_visit(self):
        from PIL import Image
        sh = RecordingShower()
        panel = sh.fake
        panel.view_kind = 'strategy'
        image = Image.new('RGBA',(310,160))
        sh.visit = ('strategy',1)
        sh.paint_panel(panel,image)
        panel.actions.append('dismiss')
        sh.consume_actions(panel)
        sh.paint_panel(panel,image)
        self.assertEqual(len(panel.images),1)
        sh.visit = ('strategy',2)
        sh.paint_panel(panel,image)
        self.assertEqual(len(panel.images),2)

    def test_loading_without_confirmed_game_cards_has_no_side_panels(self):
        ov.game_visible = lambda: True
        sh = RecordingShower()
        self.assertTrue(sh.show_loading(dict(EV_STATE, state='waiting')))
        self.assertEqual(sh.fake.images, [])
        self.assertEqual(sh.mode, 'loading')
        self.assertIsNone(sh.loading_event)
        sh.loading_readings.refresh.assert_not_called()

    def test_loading_toggle_removes_old_readings_before_reenabling(self):
        ov.game_visible = lambda: True
        sh = RecordingShower()
        sh.settings = ov.GamePreferences(loading_stats_enabled=False)
        sh.mode, sh.loading_event = 'loading', {'heroId':119}
        self.assertTrue(sh.show_loading(EV_STATE))
        sh.loading_readings.hide.assert_called_once()
        sh.loading_readings.refresh.assert_not_called()
        self.assertIsNone(sh.loading_event)
        sh.fake.target_kind, sh.fake.target_rect = 'game', (0,0,1920,1080)
        sh.settings = ov.GamePreferences()
        self.assertTrue(sh.show_loading(EV_STATE))
        sh.loading_readings.refresh.assert_called_once()


if __name__ == '__main__':
    unittest.main(verbosity=1)
