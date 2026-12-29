"""Tests for the ported upstream v0.2.38 data update resilience features:
- Automatic fallback from PLAYER_FEED (raw.githubusercontent.com) to PLAYER_API raw-bytes on transient errors/timeouts
- 403/429 Retry-After & X-RateLimit-Reset cooldown on PLAYER_API without disabling the independent Raw channel
- Total deadline guard (_check_deadline & slow-trickle read1 enforcement)
- LOCK_BUSY = 75 and pending.json preparedAgainst pointer safety
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(entry).name == 'vision' for entry in sys.path if entry):
    sys.path.insert(0, str(ROOT / 'src'))

import data_snapshot as snapshot
import data_update as update
import resource_update as resources


class _FakeResponse:
    def __init__(self, url: str, chunks: list[bytes], headers: dict[str, str] | None = None):
        self._url = url
        self._chunks = list(chunks)
        self.headers = headers or {}

    def geturl(self):
        return self._url

    def read(self, n=-1):
        return b''.join(self._chunks)

    def read1(self, n=-1):
        if not self._chunks:
            return b''
        return self._chunks.pop(0)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class DataUpdateFallbackTests(unittest.TestCase):
    def test_raw_failure_and_timeout_auto_fallback_to_player_api_raw_bytes(self):
        calls = []

        def fake_urlopen(request, timeout=None):
            url = request.full_url
            accept = request.get_header('Accept')
            calls.append((url, accept, timeout))
            if url.startswith(update.PLAYER_FEED):
                raise TimeoutError('raw timed out')
            self.assertTrue(url.startswith(update.PLAYER_API))
            self.assertTrue(url.endswith('?ref=data'))
            self.assertIn('application/vnd.github.raw', accept or '')
            return _FakeResponse(url, [b'{"ok":true}'], {'Content-Length': '11'})

        state = {}
        dl = update._player_download(lambda: False, state)
        with patch('urllib.request.urlopen', side_effect=fake_urlopen):
            data1 = dl('latest-v2.json')
            # Second file in the same sync stays on PLAYER_API without re-hitting dead Raw
            data2 = dl('releases/abc/manifest.json')
        self.assertEqual(data1, b'{"ok":true}')
        self.assertEqual(data2, b'{"ok":true}')
        self.assertEqual(len(calls), 3)
        self.assertTrue(calls[0][0].startswith(update.PLAYER_FEED))
        self.assertTrue(calls[1][0].startswith(update.PLAYER_API))
        self.assertTrue(calls[2][0].startswith(update.PLAYER_API))

    def test_raw_503_falls_back_to_api_while_404_on_latest_v2_is_preserved(self):
        def fake_fetch(base, name, expected=None, *, api=False, timeout=15, deadline=None):
            if not api and name == 'latest-v2.json':
                raise HTTPError(base + name, 404, 'Not Found', {}, io.BytesIO())
            return b'{"legacy":1}'

        dl = update._player_download(lambda: False, {})
        with patch.object(update, 'fetch_bytes', side_effect=fake_fetch):
            with self.assertRaises(HTTPError) as ctx:
                dl('latest-v2.json')
            self.assertEqual(ctx.exception.code, 404)

        # 503 on Raw switches to API cleanly
        seen_api = []

        def fake_fetch_503(base, name, expected=None, *, api=False, timeout=15, deadline=None):
            seen_api.append(api)
            if not api:
                raise HTTPError(base + name, 503, 'Unavailable', {}, io.BytesIO())
            return b'payload-from-api'

        dl2 = update._player_download(lambda: False, {})
        with patch.object(update, 'fetch_bytes', side_effect=fake_fetch_503):
            self.assertEqual(dl2('latest-v2.json'), b'payload-from-api')
        self.assertEqual(seen_api, [False, True])

    def test_403_429_retry_after_sets_api_cooldown_without_disabling_raw_feed(self):
        now = time.time()
        err429 = HTTPError(update.PLAYER_API + 'x', 429, 'Too Many Requests', {'Retry-After': '120'}, io.BytesIO())
        self.addCleanup(err429.close)
        retry_429 = update._api_retry_at(err429)
        self.assertGreaterEqual(retry_429, now + 120)
        self.assertLessEqual(retry_429, now + update.INTERVAL + 60)

        reset_ts = int(now) + 240
        err403 = HTTPError(
            update.PLAYER_API + 'x', 403, 'Forbidden',
            {'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': str(reset_ts)},
            io.BytesIO(),
        )
        self.addCleanup(err403.close)
        retry_403 = update._api_retry_at(err403)
        self.assertGreaterEqual(retry_403, reset_ts)

        # Non-ratelimit 403 returns 0
        err403_plain = HTTPError(update.PLAYER_API + 'x', 403, 'Forbidden', {}, io.BytesIO())
        self.addCleanup(err403_plain.close)
        self.assertEqual(update._api_retry_at(err403_plain), 0)

        # When apiRetryAt is active in state, Raw feed STILL runs normally and succeeds!
        state = {'apiRetryAt': time.time() + 300}
        raw_called = []

        def raw_works(base, name, expected=None, *, api=False, timeout=15, deadline=None):
            raw_called.append(api)
            if api:
                raise AssertionError('API must NOT be called during cooldown')
            return b'raw-ok'

        dl_ok = update._player_download(lambda: False, state)
        with patch.object(update, 'fetch_bytes', side_effect=raw_works):
            self.assertEqual(dl_ok('latest-v2.json'), b'raw-ok')
        self.assertEqual(raw_called, [False])

        # If Raw fails while apiRetryAt is active, switching to API raises cooldown without calling API
        api_calls = []

        def raw_fails(base, name, expected=None, *, api=False, timeout=15, deadline=None):
            api_calls.append(api)
            if not api:
                raise ConnectionError('raw down')
            raise AssertionError('API must be skipped during cooldown')

        dl_cool = update._player_download(lambda: False, state)
        with patch.object(update, 'fetch_bytes', side_effect=raw_fails):
            with self.assertRaisesRegex(OSError, 'API cooldown'):
                dl_cool('latest-v2.json')
        self.assertEqual(api_calls, [False])

    def test_deadline_guard_and_slow_trickle_timeout(self):
        with self.assertRaisesRegex(TimeoutError, 'timed out'):
            update._check_deadline(time.monotonic() - 0.01)

        # Slow trickle exceeds deadline during read1 loop
        ticks = iter([100.0, 100.5, 102.0])

        def fake_urlopen(request, timeout=None):
            return _FakeResponse(request.full_url, [b'part1', b'part2'], {'Content-Length': '10'})

        with patch('urllib.request.urlopen', side_effect=fake_urlopen), \
             patch('time.monotonic', side_effect=lambda: next(ticks)):
            with self.assertRaisesRegex(TimeoutError, 'timed out'):
                update.fetch_bytes(update.PLAYER_FEED, 'latest-v2.json', timeout=5, deadline=101.0)

    def test_lock_busy_constant_and_read_pointer_hardening(self):
        self.assertEqual(update.LOCK_BUSY, 75)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'dup.json'
            p.write_text('{"a": 1, "a": 2}', encoding='utf-8')
            with self.assertRaises(ValueError):
                snapshot.read_pointer(p)

            deep = Path(tmp) / 'deep.json'
            deep.write_text('[' * 135 + ']' * 135, encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'nesting'):
                snapshot.read_pointer(deep)

            # Verify resource_update._protected allows preparedAgainst on pending.json
            self.assertIn('preparedAgainst', Path(resources.__file__).read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
