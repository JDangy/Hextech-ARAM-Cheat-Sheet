"""Replay only footer scheduling. No live window, screen capture or game connection."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from choice_layout import LayoutRetry


class FooterRecovery(unittest.TestCase):
    def test_fourth_deal_replay(self):
        import overlay

        retry = LayoutRetry()
        sh = SimpleNamespace(choice_detail_lane=None,
                             choice_glow_input=({}, [{'id': i} for i in (1087, 1105, 3052)]))
        at = 0.
        with patch.object(overlay, 'log') as log:
            for heights in ((0,0,0), (0,0,0), (0,0,0), (180,0,0), (180,0,90), (180,180,180)):
                sh.choice_probe = {'bands': heights, 'needsFooterProbe': not all(heights)}
                sh.inline_placed = any(heights)
                with patch.object(overlay.time, 'monotonic', return_value=at):
                    overlay._record_footer(retry, 'fourth', sh, False, at)
                at = retry.at
        events = [json.loads(call.args[0].split(' ', 1)[1]) for call in log.call_args_list]
        self.assertEqual([len(e['missing']) for e in events], [3,3,3,2,1,0])
        self.assertEqual([e['nextMs'] for e in events], [100,200,400,200,800,None])
        self.assertEqual(events[-1]['elapsedMs'], 1700)
        self.assertEqual(events[-1]['reason'], 'ready')
        self.assertIsNone(at)

    def test_last_probe_deadline_and_count_survive_progress_or_stall(self):
        for counts in ((3,3,3,2,1,1), (4,4,3,2,2,1), (3,3,3,3,3,3), (3,2,1,2,1,1)):
            with self.subTest(counts=counts):
                retry, at = LayoutRetry(), 0.
                for i, count in enumerate(counts):
                    info = retry.record('hand', False, at, footer=True, missing_count=count)
                    self.assertEqual(info['attempt'], i)
                    self.assertGreaterEqual(info['nextMs'], 100)
                    if counts == (3,3,3,3,3,3):
                        self.assertEqual(info['nextMs'], [100,200,400,800,1100,1600][i])
                    at = retry.at
                self.assertAlmostEqual(at, 4.2)
                self.assertIsNone(retry.record('hand', False, at, footer=True, missing_count=1)['nextMs'])
                self.assertFalse(retry.due('hand', 30.))

    def test_redraw_completion_and_changed_hand(self):
        for completed in (True, False):
            retry, at = LayoutRetry(), 0.
            for count in (3,3,3,2):
                retry.record('A', False, at, footer=True, missing_count=count)
                at = retry.at
            self.assertIsNone(retry.record('A', False, at-.01, footer=True, missing_count=1))
            self.assertEqual(retry.at, at)
            self.assertEqual(retry.attempt, 4)
            if completed:
                retry.record('A', True, at-.005)
            key = 'A' if completed else 'B'
            self.assertEqual(retry.record(key, False, at, footer=True, missing_count=1)['nextMs'], 100)
            self.assertFalse(retry.due(key, at+.05))

    def test_immediate_hit_has_no_retry(self):
        retry = LayoutRetry()
        self.assertIsNone(retry.record('A', True, 0., missing_count=0))
        self.assertFalse(retry.due('A', 99.))
