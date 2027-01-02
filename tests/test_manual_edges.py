"""Synthetic in-foreground playbook input. No live polling or desktop input."""
import ctypes
import unittest
from unittest.mock import patch
import test_hotkey207 as manual
import win_overlay as win
import overlay
import playbook_overlay as hud
from playbook_interaction import BOOK_KEY


class ManualReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        manual.ManualDispatch.setUpClass()

    def setUp(self):
        t = self.t = manual.ManualDispatch()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.assertFalse(t.step())

    def send(self, *, up=False, extra=0, wrong=0, scan=0x29, vk=BOOK_KEY):
        def read(handle, command, ptr, capacity, header):
            length = ctypes.sizeof(win._KeyPacket) + extra
            if length > capacity._obj.value:
                capacity._obj.value = length
                return 0xFFFFFFFF
            buf = ptr._obj
            buf.header.kind, buf.header.size = 1, length + wrong
            buf.scan, buf.vk, buf.flags = scan, vk, int(up)
            return length
        self.t.api.GetRawInputData.side_effect = read
        win.Panel._wndproc(None, 9, win.WM_INPUT, 1, 87)

    def test_custom_key_hot_reload_raw_input_and_pin(self):
        t = self.t
        book = t.guide.book
        self.send()
        self.assertTrue(t.step())
        t.hold.set_book_key(0x4B, book)
        self.send()
        self.send(vk=0xDE)
        self.assertFalse(t.step(BOOK_KEY))
        self.send(scan=0x25, vk=0x4B)
        self.assertTrue(t.step())
        t.hold.set_book_key(0x4B, book)
        self.assertTrue(t.step())
        self.send(scan=0x25, vk=0x4B, up=True)
        self.assertFalse(t.step())
        self.assertTrue(t.step(entry=True))
        t.hold.set_book_key(BOOK_KEY, book)
        self.assertTrue(t.step(0x4B))
        self.assertTrue(book.pinned)
        self.assertFalse(t.step(BOOK_KEY))

    def test_custom_key_bound_poll_wait_and_foreground(self):
        t = self.t
        t.hold.set_book_key(0x4B, t.guide.book)
        self.assertFalse(t.step(BOOK_KEY))
        self.assertTrue(t.step(0x4B))
        self.assertEqual(t.env['key_state'](BOOK_KEY), 0x8000)
        self.assertFalse(t.step(0x4B, focused=False))
        self.assertFalse(t.step(0x4B))
        self.assertFalse(t.step())
        self.assertTrue(t.step(0x4B))
        self.assertFalse(t.step())

    def test_custom_key_poll_only_and_modifier(self):
        t = self.t
        t.hold.close()
        t.api.RegisterRawInputDevices.return_value = False
        t.hold.set_book_key(0x71, t.guide.book)
        self.assertFalse(t.step(BOOK_KEY))
        self.assertFalse(t.step(0x71, 0x11))
        self.assertFalse(t.step())
        self.assertTrue(t.step(0x71))
        self.assertFalse(t.step())
        self.assertFalse(t.step(0x71, tab=True))
        self.assertTrue(t.step(0x71))
        self.assertFalse(t.step(0x71, 0x1B))

    def test_key_settings_whitelist(self):
        from unittest.mock import Mock
        import json
        path = Mock()
        for vk in [0x41, 0x5A, 0x30, 0x39, 0x70, 0x7B, 0xBA, 0xC0, 0xDB, 0xDE, 0xE2, 75.0]:
            path.read_text.return_value = json.dumps({'playbook_key': vk})
            self.assertEqual(hud.read_game_settings(path).book_key, int(vk))
        for vk in [None, False, 'K', '75', 75.2, 9, 27, 0x25, 0x27, 0x11, 0x5B, 0x7C, -1, 255]:
            path.read_text.return_value = json.dumps({'playbook_key': vk})
            self.assertEqual(hud.read_game_settings(path).book_key, BOOK_KEY)
        path.read_text.return_value = '{}'
        self.assertEqual(hud.read_game_settings(path).book_key, BOOK_KEY)

    def test_padded_packet_covers_both_edges(self):
        for padding in (0, 4, 8, 24):
            self.send(extra=padding)
            self.assertTrue(self.t.step(), padding)
            self.send(extra=padding, up=True)
            self.assertFalse(self.t.step(), padding)

    def test_truncated_inconsistent_and_oversize_are_not_keys(self):
        for length, wrong in ((-1, 0), (-4, 0), (4, -4), (0, 4), (512, 0)):
            self.send(extra=length, wrong=wrong)
            self.assertFalse(self.t.step())

    def test_physical_release_overrules_stale_poll(self):
        self.send()
        self.assertTrue(self.t.step())
        self.send(up=True)
        self.assertFalse(self.t.step(BOOK_KEY))
        self.send()
        self.assertTrue(self.t.step())
        self.assertEqual(self.t.guide.book.visit, 2)

    def test_stale_poll_does_not_merge_rejected_hold_with_next(self):
        self.send()
        self.assertFalse(self.t.step(0x11))
        self.send(up=True)
        self.assertFalse(self.t.step(BOOK_KEY))
        self.send()
        self.assertTrue(self.t.step())
        self.assertEqual(self.t.guide.book.visit, 1)

    def test_short_tap_does_not_latch(self):
        self.send()
        self.send(up=True)
        self.assertFalse(self.t.step(BOOK_KEY))
        self.assertFalse(self.t.step())
        self.assertEqual(self.t.guide.book.visit, 0)

    def test_break_and_make_between_samples_are_distinct(self):
        self.send()
        self.assertFalse(self.t.step(0x11))
        self.send(up=True)
        self.send()
        self.assertTrue(self.t.step())
        self.assertEqual(self.t.guide.book.visit, 1)

    def test_break_and_make_wake_wait_even_if_down_matches(self):
        self.send()
        self.assertFalse(self.t.step(0x11))
        self.send(up=True)
        self.send()
        with patch.object(hud, 'time') as clock:
            clock.monotonic.side_effect = [0, 0, .121]
            if hasattr(overlay, '_manual_wait'):
                overlay._manual_wait(self.t.guide, 100, True, .12, self.t.env['key_state'], False, True)
            else:
                hud.wait_tab_edge(.12, self.t.env['key_state'], False, book_down=self.t.guide.book.key_down)
            clock.sleep.assert_not_called()
        self.assertTrue(self.t.step())

    def test_lost_break_after_cancel_can_recover_from_confirmed_poll(self):
        self.send()
        self.assertFalse(self.t.step(BOOK_KEY, 0x11))
        # No WM_INPUT break. Two independent up samples must release the
        # cancelled hold before a fresh press can show the book.
        self.assertFalse(self.t.step())
        self.assertFalse(self.t.step())
        self.send()
        self.assertTrue(self.t.step(BOOK_KEY))

    def test_single_low_sample_and_missing_poll_do_not_drop_a_hold(self):
        self.send()
        self.assertTrue(self.t.step(BOOK_KEY))
        self.assertTrue(self.t.step())
        self.assertTrue(self.t.step(BOOK_KEY))
        self.assertEqual(self.t.guide.book.visit, 1)
        self.send(up=True)
        self.assertFalse(self.t.step())
        self.send()
        for _ in range(5):
            self.assertTrue(self.t.step())
        self.assertEqual(self.t.guide.book.visit, 2)

    def test_poll_make_and_raw_break_do_not_merge(self):
        self.assertFalse(self.t.step(BOOK_KEY, 0x11))
        self.send(up=True)
        self.send()
        self.assertTrue(self.t.step())


class ManualLog(unittest.TestCase):
    setUpClass = classmethod(ManualReplay.setUpClass.__func__)
    send = ManualReplay.send

    def setUp(self):
        ManualReplay.setUp(self)
        self.records = []
        self.t.hold.report = self.records.append

    def test_health_sample_when_no_key_arrives(self):
        self.t.hold.frames = 399
        self.t.step()
        self.assertIn('前台采样=400 窗口按下=0 轮询命中采样=0 累计按下=0', self.records[-1])

    def test_no_io_in_message_handler_and_only_target_counted(self):
        self.send(scan=0x12, vk=0x45)
        self.t.step(0x45)
        self.t.step()
        for _ in range(20):
            self.send()
        self.assertEqual(self.records, [])
        self.assertTrue(self.t.step(BOOK_KEY))
        for _ in range(10):
            self.send()
            self.assertTrue(self.t.step(BOOK_KEY))
        self.send(up=True)
        self.assertFalse(self.t.step())
        self.assertEqual(len(self.records), 2)
        self.assertIn('累计按下=1 按下=1 松开=0 来源=窗口 处理=请求显示 访问=1', self.records[0])
        self.assertIn('按下=0 松开=1 来源=窗口 处理=已松开', self.records[1])

    def test_many_short_taps_counted_once_each(self):
        for _ in range(6):
            self.send()
            self.send(up=True)
        self.assertFalse(self.t.step())
        self.assertIn('累计按下=6 按下=6 松开=6 来源=窗口 处理=采样前已松开', self.records[0])
        self.assertEqual(len(self.records), 1)

    def test_foreground_receipt_times_are_bounded_and_paired(self):
        with patch.object(win.time, 'time_ns', side_effect=[1_001_000_000, 1_078_000_000]):
            self.send()
            self.send(up=True)
        self.assertFalse(self.t.step())
        self.assertIn('收到=按' + overlay._input_clock(1001) + ',松' + overlay._input_clock(1078), self.records[-1])
        self.assertEqual(self.t.hold.edge_times, [])
        for _ in range(18):
            self.send()
            self.send(up=True)
        self.assertFalse(self.t.step())
        self.assertIn('按下=18 松开=18', self.records[-1])
        self.assertEqual(self.records[-1].count(','), 15)

    def test_no_trace_after_loss_of_foreground(self):
        self.send()
        self.t.foreground.return_value = 999
        self.send(up=True)
        self.t.step(focused=False)
        self.t.foreground.return_value = 100
        self.t.step()
        self.assertEqual(self.records, [])

    def test_tab_deferral_and_rejection_only_log_semantic_state(self):
        self.assertFalse(self.t.step(BOOK_KEY, 0x11))
        self.assertIn('来源=轮询 处理=组合或取消', self.records[-1])
        self.t.step()
        self.assertFalse(self.t.step(BOOK_KEY, tab=True))
        self.assertIn('处理=计分板优先', self.records[-1])
        self.assertTrue(self.t.step(BOOK_KEY))
        self.assertIn('累计按下=2 按下=0 松开=0 来源=延续 处理=请求显示', self.records[-1])

    def test_registration_denied_poll_still_traced(self):
        self.t.hold.close()
        self.t.api.RegisterRawInputDevices.return_value = False
        self.assertTrue(self.t.step(BOOK_KEY))
        self.assertFalse(self.t.step())
        self.assertEqual(len(self.records), 2)
        self.assertIn('来源=轮询 处理=请求显示', self.records[0])

    def test_raw_retry_does_not_recount_a_continuous_polled_hold(self):
        self.t.hold.close()
        self.t.api.RegisterRawInputDevices.return_value = False
        with patch.object(win, 'time') as clock:
            clock.time_ns.return_value = 10_000_000_000
            clock.monotonic.return_value = 10
            self.assertTrue(self.t.step(BOOK_KEY))
            clock.monotonic.return_value = 16
            self.assertTrue(self.t.step(BOOK_KEY))
            self.t.api.RegisterRawInputDevices.return_value = True
            clock.monotonic.return_value = 22
            self.assertTrue(self.t.step(BOOK_KEY))
        self.assertEqual(len(self.records), 1)


if __name__ == '__main__':
    unittest.main()
