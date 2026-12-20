"""Regress LCU discovery when the client starts or its command line is delayed."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.append(str(Path(__file__).parent / 'src'))
import game_states as states


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.clock = 100.0
        self.processes = ()
        self.output = ''
        self.calls = []
        self.cache = patch.dict(states._pt_cache, {
            'pt': None, 'at': 0.0, 'phase': None, 'phase_at': 0.0, 'neg_at': 0.0,
        }, clear=True)
        self.cache.start()
        self.addCleanup(self.cache.stop)
        for p in (
            patch.object(states.time, 'time', side_effect=lambda: self.clock),
            patch.object(states, '_lcu_process_ids', side_effect=lambda: self.processes, create=True),
            patch.object(states.subprocess, 'run', side_effect=self.run_command),
        ):
            p.start()
            self.addCleanup(p.stop)

    def run_command(self, *args, **kwargs):
        self.calls.append(self.clock)
        return SimpleNamespace(stdout=self.output)

    def ready(self):
        self.output = '--app-port=12345 --remoting-auth-token=fixture-only'

    def test_new_client_invalidates_absent_negative_cache(self):
        self.assertIsNone(states.lcu_port_token())
        self.processes = (123,)
        self.ready()
        self.clock += 1.1
        self.assertEqual(states.lcu_port_token(), ('12345', 'fixture-only'))
        self.assertEqual(len(self.calls), 2)

    def test_running_client_command_line_retries_quickly_but_is_throttled(self):
        self.processes = (123,)
        self.assertIsNone(states.lcu_port_token())
        self.ready()
        self.clock += .5
        self.assertIsNone(states.lcu_port_token())
        self.assertEqual(len(self.calls), 1)
        self.clock += 1.6
        self.assertEqual(states.lcu_port_token(), ('12345', 'fixture-only'))
        self.assertEqual(len(self.calls), 2)

    def test_absent_client_retains_long_negative_cache(self):
        self.assertIsNone(states.lcu_port_token())
        for offset in (1.1, 5, 19):
            self.clock = 100 + offset
            self.assertIsNone(states.lcu_port_token())
        self.assertEqual(len(self.calls), 1)
        self.clock = 120.1
        self.assertIsNone(states.lcu_port_token())
        self.assertEqual(len(self.calls), 2)

    def test_failed_process_snapshot_falls_back_to_long_negative_cache(self):
        self.processes = None
        self.assertIsNone(states.lcu_port_token())
        self.clock += 3
        self.assertIsNone(states.lcu_port_token())
        self.assertEqual(len(self.calls), 1)


if __name__ == '__main__':
    unittest.main()
