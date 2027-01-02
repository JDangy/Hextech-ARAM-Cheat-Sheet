"""Manual control tests use only local synthetic messages and held states."""
import ctypes
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import win_overlay as win
from playbook_interaction import BOOK_KEY, GuideInput
from playbook_overlay import wait_tab_edge


class ManualSignal(unittest.TestCase):
    def setUp(self):
        self.api = self.enterContext(patch.object(win, 'u32'))
        self.focus = self.enterContext(patch.object(win, 'foreground', return_value=100))
        self.pid = self.enterContext(patch.object(win, '_window_pid', return_value=50))
        self.s = win.ManualHold()
        self.enterContext(patch.object(win, '_manual_hold', self.s))
        self.book = GuideInput()
        self.guide = SimpleNamespace(identity=(101, 2), progress=SimpleNamespace(routes=[{}]))
        self.reg = []
        self.api.RegisterRawInputDevices.side_effect = self.register
        self.api.PeekMessageW.return_value = False
        self.api.GetAsyncKeyState.return_value = 0
        self.assertTrue(self.s.sync(90, 100))
        self.assertFalse(self.poll())

    def register(self, ref, count, size):
        d = ref._obj
        self.assertEqual((count, size), (1, ctypes.sizeof(win._RawDevice)))
        self.reg.append((d.page, d.usage, d.flags, d.target))
        return True

    def poll(self, tab=False, entry=False):
        return self.book.poll(self.guide, True, self.s.key_state, tab, entry, tab_switch=False)

    def send(self, scan=0x29, vk=BOOK_KEY, flags=0, kind=1, dst=90, bad=0):
        def read(handle, cmd, buf, size, header):
            self.assertEqual((handle, cmd, header), (87, 0x10000003, ctypes.sizeof(win._RawHeader)))
            data = buf._obj
            data.header.size = ctypes.sizeof(data)
            data.header.kind = kind
            data.scan, data.vk, data.flags = scan, vk, flags
            return data.header.size + bad
        self.api.GetRawInputData.side_effect = read
        win.Panel._wndproc(None, dst, 0xff, 1, 87)
        self.api.DefWindowProcW.assert_called_with(dst, 0xff, 1, 87)

    def test_hold_without_poll_signal_and_release(self):
        for _ in range(6):
            self.send()
            self.assertTrue(self.poll())
            self.assertEqual(self.book.visit, 1)
        self.send(flags=1)
        self.assertFalse(self.poll())
        self.assertFalse(self.book.pinned)

    def test_wrong_scan_extended_foreign_or_truncated_do_nothing(self):
        for case in (dict(scan=0x12, vk=0x45), dict(flags=2), dict(flags=4), dict(kind=0),
                     dict(vk=255), dict(dst=222), dict(bad=-1)):
            self.send(**case)
            self.assertFalse(self.poll())

    def test_physical_layout_and_tab_priority(self):
        self.send(vk=222)
        self.assertFalse(self.poll(tab=True))
        self.assertTrue(self.poll())
        self.send(vk=222, flags=1)
        self.assertFalse(self.poll())

    def test_deactivation_and_same_hwnd_replacement_drop_without_read(self):
        for source in (self.focus, self.pid):
            old = source.return_value
            source.return_value = 999
            self.send()
            self.api.GetRawInputData.assert_not_called()
            self.assertFalse(self.s.down)
            self.assertIsNone(self.s.receiver)
            source.return_value = old
            self.assertTrue(self.s.sync(90, 100))

    def test_no_subscription_churn_on_steady_target(self):
        for _ in range(10):
            self.assertTrue(self.s.sync(90, 100))
        self.send()
        self.assertTrue(self.s.sync(91, 100))
        self.assertFalse(self.poll())
        self.s.close()
        self.s.close()
        self.assertEqual(self.reg, [(1, 6, 256, 90), (1, 6, 1, None),
                                     (1, 6, 256, 91), (1, 6, 1, None)])

    def test_never_bind_outside_foreground_and_cancel_stale_press(self):
        self.send()
        self.focus.return_value = 55
        self.assertEqual(self.s.key_state(BOOK_KEY), 0)
        self.assertFalse(self.s.sync(90, 100))
        self.assertFalse(self.s.down)
        self.assertFalse(self.s.sync(None, None))
        self.assertEqual(self.reg[-1], (1, 6, 1, None))

    def test_denied_registration_keeps_polling_and_circle(self):
        self.s.close()
        self.api.RegisterRawInputDevices.side_effect = None
        self.api.RegisterRawInputDevices.return_value = False
        with patch.object(win.time, 'monotonic', return_value=10.):
            for _ in range(5):
                self.assertFalse(self.s.sync(90, 100))
        self.assertEqual(self.api.RegisterRawInputDevices.call_count, 3)
        self.api.GetAsyncKeyState.side_effect = lambda k: -32768 if k == BOOK_KEY else 0
        self.assertTrue(self.poll())
        self.api.GetAsyncKeyState.side_effect = None
        self.assertFalse(self.poll())
        self.assertTrue(self.poll(entry=True))

    def test_only_one_pinned_visit_until_close(self):
        for _ in range(6):
            self.assertTrue(self.poll(entry=True))
        self.assertEqual(self.book.visit, 1)
        self.send()
        self.assertFalse(self.poll())
        self.send(flags=1)
        self.assertFalse(self.poll())

    def test_no_modifier_or_escape_reopen(self):
        self.api.GetAsyncKeyState.side_effect = lambda k: 0x8000 if k == 0x11 else 0
        self.send()
        self.assertFalse(self.poll())
        self.api.GetAsyncKeyState.side_effect = None
        self.assertFalse(self.poll())
        self.send(flags=1)
        self.assertFalse(self.poll())
        self.send()
        self.assertTrue(self.poll())
        self.api.GetAsyncKeyState.side_effect = lambda k: 0x8000 if k == 0x1b else 0
        self.assertFalse(self.poll())
        self.api.GetAsyncKeyState.side_effect = None
        self.assertFalse(self.poll())

    def test_message_wakes_idle_wait_on_both_edges(self):
        for down in (False, True):
            self.api.PeekMessageW.side_effect = [True, False]
            self.api.DispatchMessageW.side_effect = lambda _: self.send(flags=int(down))
            with patch('playbook_overlay.time.sleep', side_effect=AssertionError('missed input')):
                wait_tab_edge(.12, self.s.key_state, False, book_down=down)
            self.api.PeekMessageW.side_effect = None
            self.assertEqual(self.poll(), not down)
