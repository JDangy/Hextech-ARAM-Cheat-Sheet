"""Regress LCU discovery when the client starts or its command line is delayed."""

import os
import socket
import sys
import tempfile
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
        self.assertEqual(len(self.calls), 1)
        self.ready()
        self.clock += .5
        self.assertIsNone(states.lcu_port_token())
        self.assertEqual(len(self.calls), 1)
        # At +2.1s, lockfile retries quickly but WMI PowerShell stays in 10s cooldown (P1-3).
        self.clock += 1.6
        self.assertIsNone(states.lcu_port_token())
        self.assertEqual(len(self.calls), 1)
        # Once the 10s WMI cooldown expires, PowerShell WMI fallback runs and succeeds.
        self.clock += 8.5
        self.assertEqual(states.lcu_port_token(), ('12345', 'fixture-only'))
        self.assertEqual(len(self.calls), 2)

    def test_p12_force_rediscovery_clears_stale_cache_on_failure(self):
        self.processes = (123,)
        self.ready()
        self.assertEqual(states.lcu_port_token(), ('12345', 'fixture-only'))
        self.assertEqual(states._pt_cache['pt'], ('12345', 'fixture-only'))
        # Client restarts/disappears: force=True failure MUST clear stale _pt_cache['pt']!
        self.output = ''
        self.processes = ()
        self.assertIsNone(states.lcu_port_token(force=True))
        self.assertIsNone(states._pt_cache['pt'])
        self.assertEqual(states._pt_cache['at'], 0.0)

    def test_p13_dead_non_env_lockfile_pid_rejected_even_when_tcp_port_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            client_dir = Path(tmp) / 'LeagueClient'
            client_dir.mkdir()
            exe_path = client_dir / 'LeagueClient.exe'
            exe_path.write_bytes(b'')
            lf = client_dir / 'lockfile'
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            try:
                open_port = listener.getsockname()[1]
                # Lockfile points to dead PID 99999999 while another process holds open_port
                lf.write_text(f'LeagueClient:99999999:{open_port}:reused-port-tok:https', encoding='utf-8')
                self.processes = (8888,)
                states._pt_cache['league_client_pids'] = (7777,)
                with (patch.object(states, '_process_image_path', side_effect=lambda pid: exe_path if pid == 7777 else None),
                      patch.object(states, '_pid_alive', return_value=False),
                      patch.dict(os.environ, {'LOL_LCU_LOCKFILE': '', 'LOL_GAME_DIR': ''})):
                    self.assertFalse(states._is_lockfile_live(99999999, open_port, active_pids=(7777, 8888), from_env=False))
                    self.assertIsNone(states.lcu_port_token(force=True))
            finally:
                listener.close()

    def test_p24_p25_ascii_lockfile_token_and_no_client_start_executable(self):
        # P2-5: Non-ASCII Unicode digits/letters must be rejected by re.ASCII
        self.assertIsNone(states.parse_lockfile_content('LeagueClient:4321:51234:中文tok:https'))
        self.assertIsNone(states.parse_lockfile_content('LeagueClient:4321:51234:tok١٢٣:https'))
        self.assertIsNotNone(states.parse_lockfile_content('LeagueClient:4321:51234:Az09_-:https'))
        # P2-4: _registry_lockfile_paths must not read ClientStartExecutable
        src = (Path(__file__).resolve().parent.parent / 'src' / 'game_states.py').read_text(encoding='utf-8')
        self.assertNotIn('ClientStartExecutable', src)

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

    def test_lockfile_parse_and_validation(self):
        parsed = states.parse_lockfile_content('LeagueClient:4321:51234:abc_DEF-123:https\n')
        self.assertEqual(parsed, {
            'name': 'LeagueClient', 'pid': 4321, 'port': 51234,
            'password': 'abc_DEF-123', 'protocol': 'https',
        })
        for bad in (
            '',
            'LeagueClient:4321:51234:tok',
            'LeagueClient:0:51234:tok:https',
            'LeagueClient:4321:0:tok:https',
            'LeagueClient:4321:70000:tok:https',
            'LeagueClient:4321:51234::https',
            'LeagueClient:4321:51234:bad tok:https',
            'LeagueClient:4321:51234:tok:ftp',
        ):
            self.assertIsNone(states.parse_lockfile_content(bad), msg=bad)

    def test_lockfile_priority_zero_powershell_and_stale_fallback_to_wmi(self):
        with tempfile.TemporaryDirectory() as tmp:
            lf = Path(tmp) / 'lockfile'
            # 1. Valid lockfile with live PID -> returns immediately with ZERO PowerShell calls!
            lf.write_text(f'LeagueClient:{os.getpid()}:54321:lock-tok-99:https', encoding='utf-8')
            with patch.dict(os.environ, {'LOL_LCU_LOCKFILE': str(lf)}):
                self.assertEqual(states.lcu_port_token(force=True), ('54321', 'lock-tok-99'))
                self.assertEqual(self.calls, [])

            # 2. Stale lockfile (dead PID + closed port) -> rejected and falls back cleanly to WMI!
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(('127.0.0.1', 0))
            closed_port = sock.getsockname()[1]
            sock.close()
            lf.write_text(f'LeagueClient:99999999:{closed_port}:stale-tok:https', encoding='utf-8')
            self.processes = (123,)
            self.ready()
            with (patch.dict(os.environ, {'LOL_LCU_LOCKFILE': str(lf)}),
                  patch.object(states, '_pid_alive', return_value=False)):
                self.assertEqual(states.lcu_port_token(force=True), ('12345', 'fixture-only'))
                self.assertEqual(len(self.calls), 1)

            # 3. Live local TCP listener validates lockfile even if PID differs (zero PowerShell calls).
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            try:
                open_port = listener.getsockname()[1]
                lf.write_text(f'LeagueClient:99999999:{open_port}:tcp-live-tok:https', encoding='utf-8')
                with (patch.dict(os.environ, {'LOL_LCU_LOCKFILE': str(lf)}),
                      patch.object(states, '_pid_alive', return_value=False)):
                    self.assertEqual(states.lcu_port_token(force=True), (str(open_port), 'tcp-live-tok'))
                    self.assertEqual(len(self.calls), 1)
            finally:
                listener.close()

    def test_lockfile_shared_read_and_wegame_process_image_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            client_dir = Path(tmp) / 'LeagueClient'
            client_dir.mkdir()
            exe_path = client_dir / 'LeagueClient.exe'
            exe_path.write_bytes(b'')
            lf = client_dir / 'lockfile'
            lf.write_text('LeagueClient:7777:58888:wegame-tok:https', encoding='utf-8')

            # Shared-read works even while another handle holds GENERIC_WRITE with FILE_SHARE_READ|WRITE.
            if os.name == 'nt':
                import ctypes
                from ctypes import wintypes
                k32 = ctypes.WinDLL('kernel32', use_last_error=True)
                k32.CreateFileW.argtypes = [
                    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
                ]
                k32.CreateFileW.restype = wintypes.HANDLE
                k32.CloseHandle.argtypes = [wintypes.HANDLE]
                h = k32.CreateFileW(str(lf), 0x40000000, 0x1 | 0x2, None, 3, 0x80, None)
                self.assertNotEqual(h, ctypes.c_void_p(-1).value)
                try:
                    self.assertEqual(states._read_lockfile_shared(lf), 'LeagueClient:7777:58888:wegame-tok:https')
                finally:
                    k32.CloseHandle(h)

            # Active elevated WeGame process image path discovers lockfile with 0 PowerShell calls!
            self.processes = (8888,)
            states._pt_cache['league_client_pids'] = (7777,)
            with (patch.object(states, '_process_image_path', return_value=exe_path),
                  patch.dict(os.environ, {'LOL_LCU_LOCKFILE': '', 'LOL_GAME_DIR': ''})):
                self.assertEqual(states.lcu_port_token(force=True), ('58888', 'wegame-tok'))
                self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
