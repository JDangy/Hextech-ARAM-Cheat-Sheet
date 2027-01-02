"""Exercise the real manual dispatch branch with fake Win32 state. No input is sent."""
import ast
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import overlay
import playbook_overlay as hud
import win_overlay as win
from playbook_interaction import GuideInput, BOOK_KEY


class ManualDispatch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = Path(overlay.__file__)
        module = ast.parse(source.read_text('utf8'))
        main = next(n for n in module.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        loop = next(n for n in ast.walk(main) if isinstance(n, ast.While)
                    and ast.unparse(n.test) == 'not os.path.exists(STOP)')
        begin = next(i for i,n in enumerate(loop.body) if isinstance(n, ast.Assign)
                     and ast.unparse(n.targets[0]) == 'manual_ready')
        end = next(i for i,n in enumerate(loop.body) if isinstance(n, ast.If)
                   and ast.unparse(n.test).startswith('hold_detection_gap('))
        once = ast.parse('for _ in range(1): pass').body[0]
        once.body = loop.body[begin:end]
        cls.dispatch = compile(ast.fix_missing_locations(ast.Module(body=[once], type_ignores=[])),
                               str(source), 'exec')

    def setUp(self):
        self.api = self.enterContext(patch.object(win, 'u32'))
        self.api.RegisterRawInputDevices.return_value = True
        self.api.PeekMessageW.return_value = False
        self.api.GetAsyncKeyState.side_effect = lambda k: 0x8000 if k in self.keys else 0
        self.foreground = Mock(return_value=100)
        self.pid = Mock(return_value=51)
        self.hold = win.ManualHold()
        for mod in (win, overlay):
            self.enterContext(patch.object(mod, 'foreground', self.foreground))
            self.enterContext(patch.object(mod, '_window_pid', self.pid))
            self.enterContext(patch.object(mod, '_manual_hold', self.hold))
        self.guide = NS(identity=(100, 12), progress=NS(routes=[{}]), book=GuideInput(), hide=Mock())
        self.window = Mock(pid=51)
        self.env = dict(vars(overlay), guide=self.guide, game_window=self.window, sh=Mock(panel=Mock(hwnd=9)),
                        live_match=True, policy=NS(suppressed=False), settings=NS(tab_strip_enabled=True),
                        log=Mock(), target=(100, (), 'game'), manual_signal_ready=None, manual_rearm=False,
                        time=Mock(), status_badge=Mock())

    def step(self,*keys, focused=True, live=True, entry=False, tab=False):
        self.keys=set(keys)
        self.env['status_badge'].take_book_click.return_value=entry
        self.env.update(focused=focused, live_route=live, tab_down=tab, book_open=False,
                        key_state=self.api.GetAsyncKeyState if focused else None)
        exec(self.dispatch,self.env)
        return self.env['book_open']

    def test_focus_changes_between_detection_and_manual_dispatch(self):
        self.step()
        self.api.GetAsyncKeyState.reset_mock()
        self.foreground.return_value=99
        self.assertFalse(self.step(BOOK_KEY, entry=True))
        self.api.GetAsyncKeyState.assert_not_called()
        self.assertFalse(self.guide.book.pinned)
        self.assertIsNone(self.hold.game)

    def test_held_across_startup_without_focus_requires_a_new_press(self):
        self.foreground.return_value=99
        self.assertFalse(self.step(BOOK_KEY,focused=False))
        self.foreground.return_value=100
        for _ in range(4):
            self.assertFalse(self.step(BOOK_KEY))
        self.assertFalse(self.step())
        self.assertTrue(self.step(BOOK_KEY))
        self.assertTrue(self.step(BOOK_KEY))
        self.assertEqual(self.guide.book.visit,1)
        self.assertFalse(self.step())

    def test_same_hwnd_new_pid_cannot_inherit_pinned_book_or_key(self):
        self.assertTrue(self.step(entry=True))
        self.pid.return_value=52
        self.api.GetAsyncKeyState.reset_mock()
        self.assertFalse(self.step(BOOK_KEY))
        self.api.GetAsyncKeyState.assert_not_called()
        self.window.clear.assert_called_once_with()
        self.window.pid=52
        self.assertFalse(self.step(BOOK_KEY))
        self.assertFalse(self.step(BOOK_KEY))
        self.assertFalse(self.step())
        self.assertTrue(self.step(BOOK_KEY))
        self.assertEqual(self.guide.book.visit,2)

    def test_missing_pid_temporarily_disables_only_manual(self):
        self.step()
        self.pid.return_value=0
        self.api.GetAsyncKeyState.reset_mock()
        self.assertFalse(self.step(BOOK_KEY,entry=True))
        self.assertFalse(self.env['manual_ready'])
        self.api.GetAsyncKeyState.assert_not_called()
        self.guide.hide.assert_not_called()
        self.pid.return_value=51
        self.assertFalse(self.step())
        self.assertTrue(self.step(BOOK_KEY))

    def test_startup_while_focused_still_confirms_hold_once(self):
        self.assertFalse(self.step(BOOK_KEY))
        self.assertTrue(self.step(BOOK_KEY))
        self.assertTrue(self.step(BOOK_KEY))
        self.assertEqual(self.guide.book.visit,1)
        self.assertFalse(self.step())
        self.assertTrue(self.step(entry=True))
        self.assertFalse(self.step(BOOK_KEY))
        self.assertFalse(self.step(BOOK_KEY))

    def test_registration_denied_on_same_owner_keeps_polling_and_circle(self):
        self.api.RegisterRawInputDevices.return_value=False
        self.assertFalse(self.step())
        self.assertTrue(self.step(BOOK_KEY))
        self.assertFalse(self.step())
        self.assertTrue(self.step(entry=True))
        self.assertFalse(self.step(0x1B))
        self.assertFalse(self.step(BOOK_KEY,0x11))
        self.assertFalse(self.step(BOOK_KEY))
        self.assertEqual(self.guide.book.visit,2)

    def test_wait_breaks_on_focus_loss_before_any_background_poll(self):
        self.assertTrue(self.step(entry=True))
        self.pid.reset_mock()
        self.api.GetAsyncKeyState.reset_mock()
        now=[0.]
        self.foreground.side_effect=lambda:100 if now[0]<.024 else 99
        with patch.object(hud,'time') as timer:
            timer.monotonic.side_effect=lambda:now[0]
            timer.sleep.side_effect=lambda dt:now.__setitem__(0,now[0]+dt)
            if hasattr(overlay,'_manual_wait'):
                self.env['manual_rearm']=overlay._manual_wait(self.guide,100,True,.12,
                                                             self.env['key_state'],False,True)
            else:
                hud.wait_tab_edge(.12,self.env['key_state'],False,book_down=False)
        self.assertAlmostEqual(now[0],.03)
        self.assertEqual(self.api.GetAsyncKeyState.call_count,6)
        self.pid.assert_not_called()
        self.assertFalse(self.guide.book.pinned)
        self.assertIsNone(self.hold.game)
        self.foreground.side_effect=None
        self.assertFalse(self.step(BOOK_KEY))
        self.assertFalse(self.step(BOOK_KEY))
        self.assertFalse(self.step())
        self.assertTrue(self.step(BOOK_KEY))

    def test_raw_revoke_during_poll_does_not_poll_other_keys(self):
        self.step()
        self.api.GetAsyncKeyState.reset_mock()
        self.api.PeekMessageW.side_effect=[True,False]
        self.api.DispatchMessageW.side_effect=lambda _: self.hold.close()
        self.assertFalse(self.step())
        self.api.GetAsyncKeyState.assert_not_called()

    def test_new_hero_cannot_reuse_an_existing_hold(self):
        self.step()
        self.assertTrue(self.step(BOOK_KEY))
        self.guide.identity=(100,13)
        for _ in range(3):
            self.assertFalse(self.step(BOOK_KEY))
        self.assertFalse(self.step())
        self.assertTrue(self.step(BOOK_KEY))
        self.assertFalse(self.step(live=False))
        self.assertFalse(self.guide.book.held)

    def test_raw_only_tab_return_release_and_steady_focus(self):
        self.step()
        self.hold.down=True
        self.assertFalse(self.step(tab=True))
        self.assertTrue(self.step())
        self.assertTrue(self.step())
        self.assertEqual(self.guide.book.visit,1)
        self.hold.down=False
        self.assertFalse(self.step())
        self.assertFalse(self.step(live=False,entry=True))
        self.assertIsNone(self.hold.game)
        self.assertEqual(self.api.RegisterRawInputDevices.call_count,2)


if __name__=='__main__':
    unittest.main()

