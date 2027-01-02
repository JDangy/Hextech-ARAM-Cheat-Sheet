"""Exercise the real Tab polling and display branch with an offline clock and panel."""
import ast
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

import numpy as np
import playbook_overlay as hud


class TabLifecycle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(hud.__file__).with_name('overlay.py')
        main = next(f for f in ast.parse(path.read_text(encoding='utf8')).body
                    if isinstance(f, ast.FunctionDef) and f.name == 'main')
        loop = next(n for n in ast.walk(main) if isinstance(n, ast.While)
                    and any(ast.unparse(s).startswith('held_tab =') for s in n.body))
        body = loop.body
        def at(prefix):
            return next(i for i, n in enumerate(body) if ast.unparse(n).startswith(prefix))
        # Omit real window acquisition, navigation and the unrelated book hotkey.
        steps = body[at('held_tab ='):at('if not capture_dormant:\n    sh.tick_choice_press(')]
        steps += body[at('if tab_down and'):at("hero_id = policy.state.get('heroId')")]
        once = ast.parse('for _ in (0,): pass')
        once.body[0].body = steps
        cls.tick_code = compile(once, str(path), 'exec')

    def setUp(self):
        frame = np.zeros((36, 120, 3), dtype=np.uint8)
        frame[2:11] = (48, 38, 14)
        frame[14:18] = frame[24:33, 54:66] = (30, 125, 175)
        self.frame = frame
        self.capture = Mock()
        self.capture.grab.return_value = frame
        self.logs, self.waits = [], []
        self.now = 1.
        guide = Mock(panel=NS(disabled=False), book=NS(deferred=False))
        guide.progress.routes = [1]
        guide.show.side_effect = lambda *a, **kw: kw['tab_active']()
        state = dict(gameMode='KIWI', state='in_game', heroId=901, source='lcu2999')
        policy = NS(state=state, state_at=1., STATE_TTL=60, suppressed=False, epoch=1)
        self.env = dict(
            live_panel_state=hud.live_panel_state,
            target=(7, (0, 0, 1920, 1080), 'game'), focused=True, mode_allowed=True,
            foreground=lambda: 7, key_state=Mock(return_value=0), p=None, guide=guide,
            _prepare_light_video=Mock(), settings=NS(tab_strip_enabled=True,
            shop_panel_enabled=False, shift_paging=False), level=0, policy=policy,
            sh=Mock(mode=None, draft_event=False, choice_capture=lambda: self.capture),
            scoreboard=hud.ScoreboardProbe(), scoreboard_visible=hud.scoreboard_visible,
            guide_scene=hud.guide_scene, last_tab=False, tab_visit=0, page_context=None,
            book_open=False, current_pick=False, METRICS=Mock(), log=self.logs.append,
            manual_ready=True, bound=False, HEAVY_WORK=Mock(), time=NS(monotonic=lambda: self.now),
            _manual_wait=lambda *args: self.waits.append(args[3]),
            native_tab_seen_hwnd=None,
            in_match=True,
            front=None,
            draft_window=Mock(),
            ranked_preview=Mock(active=False, tick=Mock(return_value=False)),
            ranked_updater=Mock(),
            _ranked_tab_probe_allowed=lambda *a, **kw: False,
            _is_ranked_uipi_fallback_needed=lambda *a, **kw: False,
            _is_ranked_mode_active=lambda *a, **kw: False,
            ranked_matchup_active=False,
            show_ranked_matchup=False,
            preview_active=False,
            wait_tab_edge=lambda *args: self.waits.append(args[0]),
            wait_ranked_key_edge=lambda *args: self.waits.append(args[0]),
            check_capture=None)
        self.env['sh'].sync_capture_dormancy = Mock(return_value=False)
        self.env['sh'].choice_glow = Mock(slots=[])
        self.env['sh'].route_light = Mock(active=False)
        guide.detect_shop.return_value = False

    def tick(self, mode=None):
        self.env.update(tick_started=self.now, now=self.now, mode=mode)
        before = len(self.waits)
        exec(self.tick_code, self.env)
        if len(self.waits) > before:
            self.now += self.waits[-1]
        return self.env['mode']

    def test_client_tab_does_not_cancel_draft(self):
        self.env['target'] = (7, (0, 0, 1280, 720), 'client')
        self.env['policy'].state['state'] = 'champ_select'
        self.env['key_state'].return_value = 0x8000
        self.assertEqual(self.tick('champ_select'), 'champ_select')
        self.env['key_state'].assert_not_called()
        self.capture.grab.assert_not_called()

    def test_held_tab_refuses_client_log_then_recovers_with_live_state(self):
        self.env['key_state'].return_value = 0x8000
        state = self.env['policy'].state
        state['source'] = 'client-log-gameflow'
        self.tick()
        self.env['guide'].show.assert_not_called()
        state['source'] = 'lcu2999'
        self.tick()
        self.env['guide'].show.assert_called_once()
        self.env['METRICS'].record.assert_called_once()
        self.assertEqual(self.env['tab_visit'],1)
        self.capture.grab.assert_not_called()

    def test_one_failed_recheck_then_recovers_once(self):
        # Header is visible on the scan, temporarily unreadable at submission.
        self.capture.grab.side_effect = [self.frame, OSError(), *([self.frame] * 4)]
        for _ in range(3):
            self.tick()
        self.assertEqual(self.waits, [.01, .04, .04])
        self.assertEqual(sum('计分板推荐已显示' in m for m in self.logs), 1)
        self.assertEqual(sum('计分板推荐未贴出' in m for m in self.logs), 1)
        record = self.env['METRICS'].record
        record.assert_called_once()
        self.assertAlmostEqual(record.call_args.args[1], .01)

    def test_failure_is_bounded_and_disabled_panel_stays_idle(self):
        self.env['guide'].show.side_effect = None
        self.env['guide'].show.return_value = False
        for _ in range(3):
            self.tick()
        self.assertEqual(self.waits, [.01, .12, .12])
        self.env['guide'].panel.disabled = True
        self.env['last_tab'] = False
        self.tick()
        self.assertEqual(self.waits[-1], .12)
        self.env['METRICS'].record.assert_not_called()

    def test_close_during_recheck_does_not_show_late(self):
        self.capture.grab.side_effect = [self.frame] + [np.zeros_like(self.frame)] * 2
        self.tick()
        self.tick()
        self.assertEqual(self.waits, [.01, .12])
        self.env['guide'].show.assert_called_once()
        self.env['METRICS'].record.assert_not_called()

    def test_held_tab_uses_no_captures_and_close_hides(self):
        self.env['key_state'].return_value = 0x8000
        self.tick()
        self.assertTrue(self.env['guide'].show.call_args.kwargs['interactive'])
        self.capture.grab.assert_not_called()
        self.env['key_state'].return_value = 0
        self.frame.fill(0)
        self.tick()
        self.assertEqual(self.waits, [.04, .12])
        self.env['guide'].hide.assert_called_once()
        self.env['METRICS'].record.assert_called_once()
