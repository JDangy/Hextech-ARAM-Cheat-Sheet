"""Offline checks. Loading watch_slots normally would start screen capture."""
import ast
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, call, patch

import ocr_runtime
from scan_gate import ScanGate


class DetectionWarmupTests(unittest.TestCase):
    def setUp(self):
        # Run the real coordinator without executing the detector's main loop.
        source = Path(ocr_runtime.__file__).with_name('watch_slots.py')
        tree = ast.parse(source.read_text(encoding='utf-8'), filename=str(source))
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef) and node.name == 'DetectionWarmup')
        self.clock = Mock(return_value=10.)
        scope = dict(time=SimpleNamespace(monotonic=self.clock), warm_up=ocr_runtime.warm_up)
        exec(compile(ast.Module(body=[cls], type_ignores=[]), str(source), 'exec'), scope)
        self.metrics, self.log = Mock(), Mock()
        self.metrics.span.return_value = nullcontext()
        self.warmup = scope['DetectionWarmup'](self.metrics, self.log)
        self.state = dict(gameMode='KIWI', gt=0, lv=1, champion='game_character_displayname_Smolder')
        self.gate = ScanGate()
        self.engine = self.enterContext(patch.object(ocr_runtime, 'WindowsOCR'))
        self.enterContext(patch.object(ocr_runtime, '_local', threading.local()))

    def test_notification_precedes_synthetic_ocr_and_real_read_reuses_engine(self):
        self.warmup.observe(9., dict(self.state, gameMode='CLASSIC'), self.gate)
        self.log.assert_not_called()
        self.engine.assert_not_called()
        expected = dict(event='game_ready', t=10., gameMode='KIWI', gt=0,
                        champion=self.state['champion'])
        thread = threading.get_ident()

        def synthetic(image):
            self.log.assert_called_once_with(expected)
            self.assertEqual(threading.get_ident(), thread)
            self.assertIsNotNone(image.getbbox())

        reader = self.engine.return_value
        reader.recognize.side_effect = synthetic
        self.warmup.observe(10., self.state, self.gate)
        self.warmup.observe(11., self.state, self.gate)
        reader.recognize.assert_called_once()
        self.metrics.span.assert_called_once_with('ocr_warmup')
        self.clock.return_value = 12.
        self.warmup.window_available()
        self.warmup.window_available()
        self.metrics.record.assert_called_once_with('game_ready_to_window', 2.)
        reader.recognize.side_effect = None
        ocr_runtime.recognize('first real hand')
        reader.recognize.assert_called_with('first real hand')
        self.warmup.reset_match()
        self.warmup.observe(20., self.state, self.gate)
        self.assertEqual(self.log.call_args_list, [call(expected), call(dict(expected, t=20.))])
        self.engine.assert_called_once()
        self.assertEqual(reader.recognize.call_count, 2)

    def test_window_delays_are_split_once_before_detection(self):
        self.warmup.observe(1., dict(self.state, lv=3), self.gate)
        self.warmup.window_pending(False)
        self.clock.return_value = 11.
        self.warmup.window_pending(False)
        self.clock.return_value = 14.
        self.warmup.window_pending(True)
        self.clock.return_value = 37.
        self.warmup.window_available()
        self.warmup.window_pending(True)
        self.warmup.window_available()
        self.assertEqual(self.metrics.record.call_args_list, [
            call('window_not_found', 4.), call('game_ready_to_window', 27.),
            call('window_unconfirmed', 23.)])

    def test_midgame_and_visible_hand_do_not_wait_for_warmup(self):
        self.warmup.observe(1., dict(self.state, lv=3, gt=20), self.gate)
        self.warmup.reset_match()
        self.gate.open = True
        self.warmup.observe(2., self.state, self.gate)
        self.assertEqual(self.log.call_count, 2)
        self.engine.assert_not_called()

    def test_failed_probe_does_not_poison_real_read_or_retry_each_match(self):
        bad, good = Mock(), Mock()
        bad.recognize.side_effect = RuntimeError('transient OCR initialization failure')
        self.engine.side_effect = [bad, good]
        self.warmup.observe(1., self.state, self.gate)
        self.warmup.reset_match()
        self.warmup.observe(2., self.state, self.gate)
        self.metrics.count.assert_called_once_with('ocr_warmup_failed')
        bad.close.assert_called_once()
        self.engine.assert_called_once()
        ocr_runtime.recognize('first real hand')
        good.recognize.assert_called_once_with('first real hand')

    def test_unwritable_notification_does_not_block_detection(self):
        self.log.side_effect = OSError('unavailable')
        self.warmup.observe(1., self.state, self.gate)
        self.warmup.observe(2., self.state, self.gate)
        self.log.assert_called_once()
        self.metrics.count.assert_called_once_with('game_ready_log_failed')
        self.engine.return_value.recognize.assert_called_once()
