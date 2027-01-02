"""Initial pick timing with synthetic frames, no client, capture or OCR."""
from concurrent.futures import Future
import unittest
from unittest.mock import Mock, patch

import initial_draft_cards as cards


class InitialCardTiming(unittest.TestCase):
    def setUp(self):
        self.lines = []
        self.reader = cards.InitialDraftCards(self.lines.append)
        self.addCleanup(self.reader.close)
        self.target = (1, (0, 0, 1538, 864), 'client')
        self.frames = ((10, 20, 210, 320), (290, 20, 210, 320))
        self.clock = 0.
        self.capture = Mock()
        self.enterContext(patch.object(cards, 'monotonic', side_effect=lambda: self.clock))
        self.enterContext(patch.object(cards, 'time', side_effect=lambda: 1700000000 + self.clock))
        self.enterContext(patch.object(cards.Image, 'frombytes'))
        self.locate = self.enterContext(patch.object(cards, 'locate_cards', return_value=()))
        self.render = self.enterContext(patch.object(cards, 'render_readings'))
        self.pending = Future()
        self.submit = self.enterContext(patch.object(self.reader.worker, 'submit', return_value=self.pending))

    def probe(self, when, read_titles=True):
        self.clock = when
        return self.reader.find(self.target, (), self.capture, now=when, read_titles=read_titles)

    def test_wait_recognition_and_present_are_distinct(self):
        for i in range(10):
            self.reader.note_focus(True)
            self.assertIsNone(self.probe(i * .2))
        self.submit.assert_not_called()
        self.locate.return_value = self.frames
        self.assertIsNone(self.probe(2.))
        self.assertIsNone(self.probe(2.3))
        self.pending.set_result((83251, 83252))
        self.assertIs(self.probe(2.576), self.render.return_value)
        self.submit.assert_called_once()
        self.assertTrue(any('时间=1700000002.576' in s and '提交后=576ms' in s for s in self.lines))
        self.assertTrue(any('等待卡框 2000ms，定位后 576ms' in s for s in self.lines))
        self.assertFalse(any('提交成功' in s for s in self.lines))
        for ok in (False, False, True, True):
            self.reader.note_presented(ok)
        for _ in range(20):
            self.reader.note_focus(False)
            self.reader.reset()
        for event in ('前台', '等待稳定卡框', '等待标题识别', '收到识别结果',
                      '提交未成功', '提交成功', '失焦', '重置'):
            self.assertEqual(sum(event in s for s in self.lines), 1, event)
        self.assertFalse(any('8325' in s for s in self.lines))

    def test_missing_metadata_and_grab_are_rate_limited(self):
        self.capture.return_value.grab.return_value = None
        for i in range(20):
            self.assertIsNone(self.probe(i * .2, read_titles=i >= 10))
        self.assertIsNone(self.reader.scope)
        self.reader.reset()
        for event in ('等待候选信息', '未取得画面', '重置'):
            self.assertEqual(sum(event in s for s in self.lines), 1, event)
        self.submit.assert_not_called()
        self.render.assert_not_called()

    def test_first_miss_reuses_next_probe_without_delaying_regular_retry(self):
        self.locate.return_value = self.frames
        normal, early, later = self.pending, Future(), Future()
        self.submit.side_effect = [normal, early, later]
        self.probe(0.)
        normal.set_result((None, None))
        self.probe(.10)
        self.assertEqual(self.submit.call_count, 1)
        self.probe(.15)
        self.assertEqual(self.submit.call_count, 2)
        early.set_result((None, None))
        for t in (.16, .31, .46):
            self.probe(t)
        self.assertEqual(self.submit.call_count, 2)
        self.probe(.61)
        self.assertEqual(self.submit.call_count, 3)
        later.set_result((1, 2))
        self.assertIs(self.probe(.62), self.render.return_value)
        self.assertEqual(self.capture.return_value.grab.call_count, 6)

    def test_early_read_cannot_repaint_closed_or_replaced_offer(self):
        self.locate.return_value = self.frames
        self.probe(0.)
        self.pending.set_result((None, None))
        early = Future()
        self.submit.return_value = early
        self.probe(.29)
        self.assertEqual(self.submit.call_count, 2)
        self.locate.return_value = ()
        self.probe(.44)
        early.set_result((1, 2))
        self.assertIsNone(self.probe(.45))
        self.render.assert_not_called()

    def test_compact_second_pass_must_independently_confirm_same_hero(self):
        from PIL import Image
        import numpy as np
        image = Image.new('RGB', (936, 474))
        fake = dict(heroes=np.array([78, 875]), offsets=np.array([0, 1, 2]),
                    points=np.zeros((2, 2)), descriptors=np.zeros((2, 128)))
        with (patch.object(cards.np, 'load') as index,
              patch.object(cards, '_features', return_value=(None, np.zeros((30, 128))))):
            index.return_value.__enter__.return_value = fake
            for votes, expected in [([11,20,0,12], {0:875}), ([11,20,12,0], {}),
                                    ([11,20,0,11], {}), ([11,20,9,12], {}),
                                    ([12,12], {}), ([2,18], {0:875})]:
                with self.subTest(votes=votes), patch.object(cards, '_votes', side_effect=votes):
                    self.assertEqual(cards._match_unreadable(image, self.frames, [0], {78,875}, True), expected)

    def test_empty_portraits_cannot_trigger_index_load(self):
        from PIL import Image
        image = Image.new("RGB", (936, 474))
        with patch.object(cards.np, 'load') as load:
            self.assertEqual(cards._match_unreadable(image, self.frames, [0,1], {}), {})
            load.assert_not_called()

    def test_confirmed_match_drops_only_hidden_draft_bitmap(self):
        import overlay
        state = object.__new__(overlay.Shower)
        for view, active, visible in [('draft', True, False), ('draft', False, True),
                                      ('inline', False, False), ('draft', False, False)]:
            panel = state.panel = Mock(view_kind=view, desired=active, visible=visible)
            state.release_draft_assets()
            if view == 'draft' and not active and not visible:
                panel._free_bitmap.assert_called_once()
            else:
                panel._free_bitmap.assert_not_called()
            panel.close.assert_not_called()

    def test_match_releases_only_draft_assets_once(self):
        import overlay
        import draft_attached
        import draft_bench_geometry
        import draft_sheet_views
        state = object.__new__(overlay.Shower)
        state.draft_panel, state.draft_right, state.draft_initial = Mock(), Mock(), Mock()
        draft = state.draft_panel, state.draft_right, state.draft_initial
        main = state.panel = Mock()
        caches = (cards._reference, draft_attached._strip, draft_attached._portrait_at,
                  draft_bench_geometry._reference_patch, draft_sheet_views._medal_face)
        flush = [self.enterContext(patch.object(cache, 'cache_clear')) for cache in caches]
        state.release_draft_assets()
        for clear in flush:
            clear.assert_called_once()
        state.release_draft_assets()
        for component in draft:
            component.close.assert_called_once()
        self.assertIsNone(state.draft_panel)
        self.assertIsNone(state.draft_right)
        self.assertIsNone(state.draft_initial)
        self.assertIs(state.panel, main)
        main.close.assert_not_called()

    def test_closed_batch_discards_late_result(self):
        self.locate.return_value = self.frames
        self.probe(0.)
        self.reader.reset()
        self.pending.set_result((83251, 83252))
        self.submit.return_value = Future()
        self.assertIsNone(self.probe(2.))
        self.render.assert_not_called()
        self.assertEqual(sum('等待标题识别' in s for s in self.lines), 2)
        self.assertFalse(any('收到识别结果' in s for s in self.lines))


if __name__ == '__main__':
    unittest.main()
