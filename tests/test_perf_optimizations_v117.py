"""Comprehensive v0.1.117 performance optimization regression tests (Ranked + ARAM + shared chassis)."""
from __future__ import annotations

import ast
import http.client
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image, ImageChops

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.insert(0, str(ROOT / 'src'))


def _import_overlay_and_playbook():
    try:
        import overlay as _ov
        import playbook_overlay as _po
        return _ov, _po
    except (ModuleNotFoundError, FileNotFoundError):
        pass
    stubs = {}
    for mod in ('cv2', 'mss', 'mss.exception', 'match_headliner'):
        if mod not in sys.modules:
            m = types.ModuleType(mod)
            if mod == 'cv2':
                m.setNumThreads = lambda *a: None
                m.error = RuntimeError
            elif mod == 'mss.exception':
                m.ScreenShotError = type('ScreenShotError', (Exception,), {})
            elif mod == 'match_headliner':
                m.label = lambda *a, **kw: None
            stubs[mod] = m
    for name, mod in stubs.items():
        sys.modules[name] = mod
    try:
        import overlay as _ov
        import playbook_overlay as _po
        return _ov, _po
    finally:
        for name in stubs:
            sys.modules.pop(name, None)


overlay, po = _import_overlay_and_playbook()
import desktop_backend
import game_states as gs
import layer_pixels as lp
import ranked_counter as rc
import ranked_jungler_scout as js
import ranked_ledger as rl
import ranked_sgp as sgp
import ranked_spell_stopwatch as rssw
import ranked_stats as rs
import ranked_stats_views as rsv
import ranked_ui_style as hx
import start as start_mod
import win_overlay as wo


class TestP01ScoreboardProbeGatingAndThrottling(unittest.TestCase):
    def test_ranked_probe_off_by_default_and_uipi_fallback_on_elevated_block(self):
        target = (101, (0, 0, 1920, 1080), 'game')
        normal_state = {'state': 'in_game', 'gameMode': 'CLASSIC', 'queueId': 420, 'mapId': 11, 'heroId': 266}
        uipi_state = {**normal_state, 'lcuBlockedReason': 'elevated_lockfile_empty'}
        prefs = po.GamePreferences(ranked_stats_enabled=True)

        with patch.object(overlay, '_game_pid_uipi_blocked', return_value=False):
            # Normal non-elevated Ranked game: UIPI fallback is NOT needed -> 0 BitBlt/s
            self.assertFalse(overlay._is_ranked_uipi_fallback_needed(target, normal_state, is_admin=False))
            self.assertFalse(overlay._ranked_tab_probe_allowed(
                target, normal_state, fresh=True, focused=True, mode_allowed=True,
                suppressed=False, settings=prefs, require_uipi=True, uipi_fallback=False,
            ))
            # Elevated client (`elevated_lockfile_empty`) while non-admin -> UIPI fallback activates
            self.assertTrue(overlay._is_ranked_uipi_fallback_needed(target, uipi_state, is_admin=False))
            self.assertTrue(overlay._ranked_tab_probe_allowed(
                target, uipi_state, fresh=True, focused=True, mode_allowed=True,
                suppressed=False, settings=prefs, require_uipi=True, uipi_fallback=True,
            ))
            # Admin user or once native Tab key observed -> fallback stays OFF
            self.assertFalse(overlay._is_ranked_uipi_fallback_needed(target, uipi_state, is_admin=True))
            self.assertFalse(overlay._is_ranked_uipi_fallback_needed(
                target, uipi_state, is_admin=False, native_tab_seen=True,
            ))
            # Explicit compat opt-in overrides
            self.assertTrue(overlay._is_ranked_uipi_fallback_needed(
                target, normal_state, is_admin=True, compat_probe=True,
            ))

        # Game PID with higher integrity level (WeGame elevated game) activates UIPI fallback
        with patch.object(overlay, '_game_pid_uipi_blocked', return_value=True):
            self.assertTrue(overlay._is_ranked_uipi_fallback_needed(target, normal_state, is_admin=False))

    def test_scoreboard_probe_4hz_closed_10hz_open_no_flicker_in_ranked_and_kiwi(self):
        target = (101, (0, 0, 1920, 1080), 'game')
        probe = po.ScoreboardProbe()
        calls = []

        def fake_vis(_get_cap, _rect):
            calls.append(1)
            return visible_flag[0]

        visible_flag = [False]
        with patch.object(po, 'scoreboard_visible', side_effect=fake_vis):
            # Ranked UIPI closed interval = 250ms (4 Hz)
            self.assertFalse(probe.poll(target, True, False, lambda: None, 1.00, closed_interval=.250, open_interval=.10))
            self.assertEqual(len(calls), 1)
            # Within 250ms: throttled, 0 extra calls
            self.assertFalse(probe.poll(target, True, False, lambda: None, 1.15, closed_interval=.250, open_interval=.10))
            self.assertEqual(len(calls), 1)
            # At 1.25s: probes again and sees open board
            visible_flag[0] = True
            self.assertTrue(probe.poll(target, True, False, lambda: None, 1.25, closed_interval=.250, open_interval=.10))
            self.assertEqual(len(calls), 2)
            # Within 100ms open interval (10 Hz): returns cached True (NO flicker!) with 0 extra calls
            self.assertTrue(probe.poll(target, True, False, lambda: None, 1.29, closed_interval=.250, open_interval=.10))
            self.assertTrue(probe.poll(target, True, False, lambda: None, 1.33, closed_interval=.250, open_interval=.10))
            self.assertEqual(len(calls), 2)
            # At 1.35s: re-checks and sees closed
            visible_flag[0] = False
            self.assertFalse(probe.poll(target, True, False, lambda: None, 1.35, closed_interval=.250, open_interval=.10))
            self.assertEqual(len(calls), 3)

            # KIWI default open interval = 100ms (10 Hz)
            visible_flag[0] = True
            self.assertTrue(probe.poll(target, True, False, lambda: None, 2.00))
            self.assertEqual(len(calls), 4)
            self.assertTrue(probe.poll(target, True, False, lambda: None, 2.04))
            self.assertEqual(len(calls), 4)
            visible_flag[0] = False
            self.assertFalse(probe.poll(target, True, False, lambda: None, 2.11))
            self.assertEqual(len(calls), 5)


class TestP02KeepAlivePoolPacingAndBoundedCache(unittest.TestCase):
    def test_keepalive_opener_reuses_socket_and_retries_once_on_remote_disconnect(self):
        payload = json.dumps({'ok': True, 'games': []}).encode('utf-8')
        drop_next = [False]
        accepted_sockets = []

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def do_GET(self):
                sid = id(self.connection)
                if sid not in accepted_sockets:
                    accepted_sockets.append(sid)
                if drop_next[0]:
                    drop_next[0] = False
                    # Abruptly drop socket before sending status line (simulates stale keep-alive EOF)
                    self.close_connection = True
                    return
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            def plain_factory(host, p, timeout=2.0, context=None):
                return http.client.HTTPConnection(host, p, timeout=timeout)

            for cls in (sgp._HttpsKeepAliveOpener, rs._LocalHttpsKeepAliveOpener):
                accepted_sockets.clear()
                opener = cls(sgp._LCU_SSL_CTX, max_per_host=2, connection_factory=plain_factory)
                try:
                    url = f'http://127.0.0.1:{port}/test'
                    for _ in range(6):
                        with opener.open(url, timeout=2.0) as resp:
                            self.assertEqual(resp.status, 200)
                            self.assertEqual(json.load(resp)['ok'], True)
                    self.assertEqual(opener.connections_created, 1)
                    self.assertEqual(opener.connections_reused, 5)
                    self.assertEqual(len(accepted_sockets), 1)

                    # Force server to abruptly close the reused connection -> auto-reconnects ONCE transparently
                    drop_next[0] = True
                    with opener.open(url, timeout=2.0) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(json.load(resp)['ok'], True)
                    self.assertEqual(opener.reconnect_retries, 1)
                    self.assertEqual(opener.connections_created, 2)
                finally:
                    opener.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_keepalive_opener_rejects_non_https_and_non_local_when_production_default(self):
        sgp_pool = sgp._build_sgp_opener()
        local_pool = rs._LocalHttpsKeepAliveOpener(rs._SSL_CTX)
        try:
            with self.assertRaises(ValueError):
                sgp_pool.open('http://hn1-k8s-sgp.lol.qq.com:21019/test')
            with self.assertRaises(ValueError):
                local_pool.open('https://example.com/lol-ranked/v1/ranked-stats/abc')
            with self.assertRaises(ValueError):
                local_pool.open('http://127.0.0.1:2999/liveclientdata/playerlist')
        finally:
            sgp_pool.close()
            local_pool.close()

    def test_sgp_pace_request_never_sleeps_while_holding_semaphore_or_rate_lock(self):
        now = [100.0]
        semaphore_was_available = []
        rate_lock_was_free = []

        def fake_sleep(dt):
            # Verify neither _rate_lock nor _semaphore is held during sleep!
            got_rate = cli._rate_lock.acquire(blocking=False)
            rate_lock_was_free.append(got_rate)
            if got_rate:
                cli._rate_lock.release()
            got_sem = cli._semaphore.acquire(blocking=False)
            semaphore_was_available.append(got_sem)
            if got_sem:
                cli._semaphore.release()
            now[0] += dt

        cli = sgp.SgpClient(
            min_interval=0.12,
            max_workers=1,
            clock=lambda: now[0],
            sleep=fake_sleep,
        )
        try:
            cli._pace_request()
            cli._pace_request()
            self.assertEqual(rate_lock_was_free, [True])
            self.assertEqual(semaphore_was_available, [True])
        finally:
            cli.close()

    def test_local_ranked_client_bounded_ordered_caches_and_reusable_batch_pool(self):
        now = [100.0]
        client = rs.LocalRankedClient(clock=lambda: now[0], sleep=lambda _: None)
        try:
            client._puuid_cache_max = 3
            client._sid_cache_max = 3
            for i in range(5):
                client._put_puuid_cache(f'p{i}', (now[0] + 60.0, 'ok', {}, [], (), 200, 'lcu'))
                client._put_sid_cache(i + 1, (now[0] + 60.0, f'p{i}'))
            self.assertEqual(len(client._puuid_cache), 3)
            self.assertEqual(list(client._puuid_cache.keys()), ['p2', 'p3', 'p4'])
            self.assertEqual(len(client._sid_cache), 3)
            self.assertEqual(list(client._sid_cache.keys()), [3, 4, 5])

            # Expired entries are purged on write
            now[0] += 120.0
            client._put_puuid_cache('fresh', (now[0] + 60.0, 'ok', {}, [], (), 200, 'lcu'))
            self.assertEqual(list(client._puuid_cache.keys()), ['fresh'])

            # Batch pool is lazily created once and reused across calls
            p1 = client._get_batch_pool()
            p2 = client._get_batch_pool()
            self.assertIs(p1, p2)
        finally:
            client.close()
        self.assertIsNone(client._batch_pool)

    def test_jungler_scout_uses_start_to_start_pacing(self):
        puuid = 'aaaa1111-2222-3333-4444-555566667777'
        call_starts = []

        def make_summary():
            games = []
            for i in range(4):
                games.append({
                    'metadata': {'match_id': f'HN1_{9000 + i}', 'participants': [puuid]},
                    'json': {
                        'gameId': 9000 + i, 'queueId': 420, 'gameDuration': 1600,
                        'gameCreation': 1760000000000 + i * 1000,
                        'participants': [{
                            'puuid': puuid, 'teamId': 200, 'championId': 121,
                            'teamPosition': 'JUNGLE', 'win': True,
                            'gameEndedInEarlySurrender': False, 'challenges': {},
                        }],
                    },
                })
            return {'games': games}

        class _SlowDetailsSgp:
            def discover_platform(self):
                return 'HN1'

            def get_cached_ranked_summary(self, *a, **kw):
                return make_summary()

            def fetch_game_details(self, match_id):
                call_starts.append(time.monotonic())
                time.sleep(0.06)  # Request itself takes 60ms
                return 200, {
                    'metadata': {'participants': [puuid]},
                    'json': {'frames': [
                        {'timestamp': 0, 'participantFrames': {'1': {'position': {'x': 14000, 'y': 14000}}}},
                        {'timestamp': 60000, 'participantFrames': {'1': {'position': {'x': 11000, 'y': 7000}}}},
                        {'timestamp': 120000, 'participantFrames': {'1': {'position': {'x': 11000, 'y': 7000}}}},
                        {'timestamp': 180000, 'participantFrames': {'1': {'position': {'x': 7200, 'y': 10700}, 'jungleMinionsKilled': 16}}},
                    ]},
                }

        # With details_interval=0.08 and 60ms request duration:
        # start-to-start takes ~3*0.08 + 0.06 = ~0.30s, whereas post-response sleep would take ~3*(0.06+0.08)+0.06 = 0.48s.
        svc = js.JunglerScoutService(_SlowDetailsSgp(), details_interval=0.08)
        t0 = time.monotonic()
        t1 = [{'championId': 266, 'position': 'top', 'isSelf': True, 'puuid': 'bbbb1111-2222-3333-4444-555566667777'}]
        t2 = [{'championId': 121, 'position': 'jungle', 'puuid': puuid}]
        svc.request_scout(('sig', 1), team_one=t1, team_two=t2, queue_id=420, my_champion_id=266, my_team='teamOne')
        self.assertTrue(svc.wait_for_idle(timeout=3.0))
        elapsed = time.monotonic() - t0
        self.assertEqual(len(call_starts), 4)
        # Verify consecutive starts are spaced by >= ~70ms (allowing minor OS timer jitter) and faster than post-response sleep
        for a, b in zip(call_starts, call_starts[1:]):
            self.assertGreaterEqual(b - a, 0.068)
        self.assertLess(elapsed, 0.44)
        svc.close()


class TestP03TabAndMatchupSingleFrameCacheAndEdgeWake(unittest.TestCase):
    def test_tab_and_matchup_reuse_single_frame_cache_and_invalidate_on_reset(self):
        sh = overlay.Shower.__new__(overlay.Shower)
        sh.settings = po.GamePreferences(ranked_stats_enabled=True, ranked_matchup_card_enabled=True)
        sh.ranked_tab_panel = None
        sh.ranked_tab_key = None
        sh._ranked_tab_render_cache = None
        sh.ranked_tab_timers_panel = None
        sh.ranked_tab_timers_key = None
        sh.ranked_tab_timers_hover = None
        sh._ranked_tab_timers_meta = None
        sh.ranked_corner_timers_panel = None
        sh.ranked_corner_timers_key = None
        sh._ranked_stopwatch_roster = None
        sh.ranked_spell_stopwatch = None
        sh.ranked_matchup_panel = None
        sh.ranked_matchup_key = None
        sh._ranked_matchup_render_cache = None
        sh.ranked_bp_final_lanes = None
        sh.ranked_loading_roster_cache = None

        fake_snap = {
            'phase': 'match', 'queueId': 420, 'isRanked': True,
            'teamOne': [{'championId': 266, 'position': 'top', 'status': 'ok', 'isSelf': True, 'tierLabel': '翡翠II',
                         'primaryRank': {'tier': 'EMERALD', 'division': 'II', 'lp': 50, 'games': 30, 'winRate': 0.55}}],
            'teamTwo': [{'championId': 122, 'position': 'top', 'status': 'ok', 'tierLabel': '翡翠II',
                         'primaryRank': {'tier': 'EMERALD', 'division': 'II', 'lp': 40, 'games': 30, 'winRate': 0.51}}],
        }
        fake_svc = Mock()
        fake_svc.request_match.return_value = fake_snap
        fake_svc.current.return_value = fake_snap
        fake_svc.request_live_item_gold.return_value = {
            'orderTotal': 4200, 'chaosTotal': 3900,
            'byChampionId': {266: 4200, 122: 3900},
            'byTeamChampion': {('ORDER', 266): 4200, ('CHAOS', 122): 3900},
        }
        fake_svc.current_live_playerlist.return_value = []
        sh.ranked_stats = fake_svc

        class _FakePanel:
            def __init__(self, *a, **kw):
                self.visible = False
                self.desired = False
                self.shown_images = []

            def show_decoration(self, img):
                self.shown_images.append(img)
                self.visible = True
                self.desired = True
                return True

            def hide(self):
                self.visible = False
                self.desired = False

        owner = types.SimpleNamespace(target_hwnd=99, target_rect=(0, 0, 1920, 1080), mon={'left': 0, 'top': 0, 'width': 1920, 'height': 1080})
        state = {'state': 'in_game', 'queueId': 420, 'heroId': 266, 'gameMode': 'CLASSIC', 't': 600.0}

        with patch.object(overlay, 'Panel', _FakePanel), \
             patch.object(rsv, 'render_tab_ranked_board', wraps=rsv.render_tab_ranked_board) as tab_spy:
            # 1st press renders
            sh.refresh_ranked_tab(owner, state, True, True, fresh=True)
            self.assertEqual(tab_spy.call_count, 1)
            self.assertTrue(hasattr(sh.ranked_tab_panel.shown_images[-1], '_premultiplied_bgra'))
            # Release Tab -> hides window, keeps 1-frame cache
            sh.hide_ranked_tab()
            self.assertFalse(sh.ranked_tab_panel.visible)
            # 2nd press with identical key -> ZERO Pillow re-renders!
            sh.refresh_ranked_tab(owner, state, True, True, fresh=True)
            self.assertEqual(tab_spy.call_count, 1)
            self.assertEqual(len(sh.ranked_tab_panel.shown_images), 2)
            # Match reset invalidates cache -> next press re-renders cleanly
            sh.hide_ranked_tab()
            sh.reset_ranked_stats()
            sh.refresh_ranked_tab(owner, state, True, True, fresh=True)
            self.assertEqual(tab_spy.call_count, 2)

        import ranked_matchup_overlay as rmo
        with patch.object(overlay, 'Panel', _FakePanel), \
             patch.object(rmo, 'render_matchup_card', wraps=rmo.render_matchup_card) as matchup_spy:
            sh.refresh_ranked_matchup(owner, state, True, True, fresh=True)
            self.assertEqual(matchup_spy.call_count, 1)
            sh.hide_ranked_matchup()
            sh.refresh_ranked_matchup(owner, state, True, True, fresh=True)
            self.assertEqual(matchup_spy.call_count, 1)
            sh.hide_ranked_matchup()
            sh.reset_ranked_stats()
            sh.refresh_ranked_matchup(owner, state, True, True, fresh=True)
            self.assertEqual(matchup_spy.call_count, 2)

    def test_wait_ranked_key_edge_wakes_on_tab_or_tilde(self):
        for trigger_key in (0x09, 0xC0):
            now = [0.0]

            def key_state(k):
                return 0x8001 if (k == trigger_key and now[0] >= 0.018) else 0

            with patch.object(po, 'time') as mock_time:
                mock_time.monotonic.side_effect = lambda: now[0]
                mock_time.sleep.side_effect = lambda dt: now.__setitem__(0, now[0] + dt)
                po.wait_ranked_key_edge(0.06, key_state, False, False)
            self.assertAlmostEqual(now[0], 0.02, places=4)


class TestP04DesktopBackendAndLedgerImportSlimming(unittest.TestCase):
    def test_ranked_ledger_import_is_pure_stdlib_without_ranked_stats(self):
        code = (
            "import json, sys; "
            f"sys.path.insert(0, {str(ROOT / 'src')!r}); "
            "import ranked_ledger; "
            "heavy = [m for m in ('ranked_stats', 'ranked_counter', 'ranked_counter_data', 'urllib.request', 'http.client', 'concurrent.futures', 'PIL', 'numpy') if m in sys.modules]; "
            "print(json.dumps(heavy))"
        )
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        p = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, env=env, timeout=20, check=True)
        self.assertEqual(json.loads(p.stdout.strip()), [])

        # Constants & validator stay 100% in sync with ranked_stats / ranked_counter
        self.assertEqual(rl.RANKED_QUEUES, rc.RANKED_QUEUES)
        self.assertEqual(rl.REMAKE_MIN_DURATION_SEC, rs.REMAKE_MIN_DURATION_SEC)
        for sample in ('11111111-2222-3333-4444-555566667777', '00000000-0000-0000-0000-000000000000', 'bad', None):
            self.assertEqual(rl.is_valid_puuid(sample), rs.is_valid_puuid(sample))

    def test_desktop_backend_status_and_ledger_avoid_heavy_imports(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'ledger.db'
            probe = Path(tmp) / 'probe'
            code = (
                "import json, sys; "
                f"sys.path.insert(0, {str(ROOT / 'src')!r}); "
                "import desktop_backend; "
                f"s = desktop_backend.ranked_data_status(db_path={str(db)!r}, probe_dir={str(probe)!r}, installed_build_fn=lambda: '16.24.1.1'); "
                f"d = desktop_backend.ranked_ledger_dashboard(db_path={str(db)!r}); "
                "heavy = [m for m in ('PIL', 'numpy', 'cv2', 'ranked_data_updater', 'ranked_stats', 'data_update', 'urllib.request', 'http.client', 'concurrent.futures') if m in sys.modules]; "
                "print(json.dumps({'statusReady': s['ready'], 'dashReady': d['ready'], 'counterPatch': s['counter']['patch'], 'heavy': heavy}))"
            )
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
            p = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, env=env, timeout=20, check=True)
            out = json.loads(p.stdout.strip())
            self.assertTrue(out['statusReady'])
            self.assertTrue(out['dashReady'])
            self.assertTrue(bool(out['counterPatch']))
            self.assertEqual(out['heavy'], [])


class TestP11WatchSlotsZeroHttpHibernate(unittest.TestCase):
    @staticmethod
    def _load_watch_helpers():
        source = (ROOT / 'src' / 'watch_slots.py').read_text(encoding='utf-8')
        tree = ast.parse(source, filename='watch_slots.py')
        keep = {'should_hibernate_watch', 'read_latest_state_record', 'should_skip_live_poll'}
        body = [
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name in keep
        ]
        mod = ast.Module(body=body, type_ignores=[])
        ast.fix_missing_locations(mod)
        ns = {'os': os, 'json': json, 'STATES_PATH': ''}
        exec(compile(mod, 'watch_slots_hibernate', 'exec'), ns)
        return ns

    def test_non_kiwi_states_skip_2999_and_kiwi_resumes_immediately(self):
        ns = self._load_watch_helpers()
        skip = ns['should_skip_live_poll']
        read_latest = ns['read_latest_state_record']
        now = 2000.0

        # Fresh Ranked / Classic / Practice / Lobby / ChampSelect -> skip 2999 (0 HTTP!)
        self.assertTrue(skip({'state': 'in_game', 'gameMode': 'CLASSIC', 'queueId': 420, 'wall': now - 2.0}, now))
        self.assertTrue(skip({'state': 'in_game', 'gameMode': 'PRACTICETOOL', 'queueId': 3140, 'wall': now - 1.0}, now))
        self.assertTrue(skip({'state': 'offline', 'wall': now - 1.0}, now))
        self.assertTrue(skip({'state': 'champ_select', 'queueId': 420, 'wall': now - 1.0}, now))

        # Fresh KIWI match -> NEVER skip (immediately resume ARAM polling!)
        self.assertFalse(skip({'state': 'in_game', 'gameMode': 'KIWI', 'wall': now - 1.0}, now))
        self.assertFalse(skip({'state': 'death', 'gameMode': 'KIWI', 'wall': now - 1.0}, now))
        # Stale or missing states.jsonl -> fall back to polling 2999
        self.assertFalse(skip({'state': 'in_game', 'gameMode': 'CLASSIC', 'wall': now - 30.0}, now))
        self.assertFalse(skip(None, now))

        # Tail read on > 16KB states.jsonl ignores truncated leading line and returns last record
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'states.jsonl'
            with p.open('w', encoding='utf-8') as f:
                for i in range(400):
                    f.write(json.dumps({'state': 'in_game', 'gameMode': 'CLASSIC', 'wall': 1000.0 + i, 'pad': 'x' * 50}) + '\n')
                f.write(json.dumps({'state': 'in_game', 'gameMode': 'KIWI', 'wall': now}) + '\n')
            rec = read_latest(str(p))
            self.assertEqual(rec['gameMode'], 'KIWI')
            self.assertFalse(skip(rec, now))


class TestP12PremultipliedBgraAndP13TailRotation(unittest.TestCase):
    def test_premultiplied_bgra_matches_reference_and_uses_cache(self):
        img = Image.new('RGBA', (16, 16), (0, 0, 0, 0))
        px = img.load()
        for y in range(16):
            for x in range(16):
                px[x, y] = (x * 16, y * 16, (x + y) * 8, (x * 17) % 256)
        r, g, b, a = img.split()
        ref = Image.merge('RGBA', (ImageChops.multiply(b, a), ImageChops.multiply(g, a), ImageChops.multiply(r, a), a)).tobytes()
        got = lp.premultiplied_bgra(img)
        self.assertEqual(len(got), len(ref))
        max_diff = max(abs(x - y) for x, y in zip(got, ref))
        self.assertLessEqual(max_diff, 1)

        # Cached _premultiplied_bgra short-circuits
        sentinel = b'\x01\x02\x03\x04'
        img._premultiplied_bgra = sentinel
        self.assertIs(lp.premultiplied_bgra(img), sentinel)

    def test_tail_event_32kb_seek_and_startup_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'states.jsonl'
            # Write > 64 KB so tail_event must seek via bounded suffix and drop truncated leading line
            with p.open('w', encoding='utf-8') as f:
                for i in range(900):
                    f.write(json.dumps({'idx': i, 'state': 'in_game', 'pad': 'a' * 80}) + '\n')
            last = overlay.tail_event(str(p))
            self.assertEqual(last['idx'], 899)
            # Trailing garbage/partial line fails closed (upstream v0.2.54 test_tail213 restart safety)
            with p.open('a', encoding='utf-8') as f:
                f.write('{corrupt-trailing-line\n')
            self.assertIsNone(overlay.tail_event(str(p)))

            # Empty / missing returns None
            empty = Path(tmp) / 'empty.jsonl'
            empty.write_text('', encoding='utf-8')
            self.assertIsNone(overlay.tail_event(str(empty)))
            self.assertIsNone(overlay.tail_event(str(Path(tmp) / 'missing.jsonl')))

            # Startup rotation rotates files > max_bytes to .previous.jsonl
            big = Path(tmp) / 'big.jsonl'
            big.write_bytes(b'x' * 2048)
            self.assertFalse(start_mod.rotate_jsonl_on_startup(str(big), max_bytes=4096))
            self.assertTrue(start_mod.rotate_jsonl_on_startup(str(big), max_bytes=1024))
            self.assertFalse(big.exists())
            self.assertTrue((Path(tmp) / 'big.previous.jsonl').is_file())

            big2 = Path(tmp) / 'states2.jsonl'
            big2.write_bytes(b'y' * 2048)
            self.assertTrue(gs.rotate_jsonl_if_oversized(str(big2), max_bytes=1024))
            self.assertTrue((Path(tmp) / 'states2.previous.jsonl').is_file())


class TestP14WinOverlaySettledAndP2Fixes(unittest.TestCase):
    def test_panel_tick_skips_setwindowpos_for_settled_ranked_and_restores_on_zorder_drop(self):
        panel = wo.Panel.__new__(wo.Panel)
        panel.desired = True
        panel.disabled = False
        panel.over_game = False
        panel.preserve_game_cursor = False
        panel.visible = True
        panel.hwnd = 555
        panel.view_kind = 'ranked-corner-timers'
        panel.last_top = 0.0
        panel.shown_at = time.time()
        panel.follow_target = Mock(return_value=False)
        panel._check_visible = Mock()
        panel._present_foreground = Mock(return_value=True)
        panel._above_game = Mock(return_value=True)
        panel._hide_controls = Mock()

        with patch.object(wo.u32, 'PeekMessageW', return_value=0), \
             patch.object(wo.u32, 'IsWindowVisible', return_value=1), \
             patch.object(wo, '_topmost', return_value=True):
            # Settled ranked panel -> skips _present_foreground (0 SetWindowPos calls)
            panel.tick()
            panel._present_foreground.assert_not_called()

            # Drops below game Z-order -> immediately restores via _present_foreground
            panel.last_top = 0.0
            panel._above_game.return_value = False
            panel.tick()
            panel._present_foreground.assert_called_once()

    def test_stopwatch_hex_font_bugfix_and_spell_badge_cache(self):
        self.assertFalse(hasattr(hx, 'load_font'))
        w1 = rssw._measure_time_label_width('142s', 11)
        w2 = rssw._measure_time_label_width('9s', 11)
        self.assertGreater(w1, w2)

        rssw.clear_spell_icon_cache()
        b1 = rssw._render_orbital_spell_badge('D', 4, 14, urgent=False)
        b2 = rssw._render_orbital_spell_badge('D', 4, 14, urgent=False)
        self.assertIs(b1, b2)
        info = rssw._render_orbital_spell_badge_cached.cache_info()
        self.assertEqual(info.hits, 1)
        self.assertEqual(info.misses, 1)

    def test_game_states_kernel32_singleton_cached(self):
        if os.name == 'nt':
            k1, e1 = gs._get_kernel32()
            k2, e2 = gs._get_kernel32()
            self.assertIs(k1, k2)
            self.assertIs(e1, e2)

    def test_rune_desktop_tray_throttle_fingerprint_cache_and_single_process_scan(self):
        cs = (ROOT / 'desktop' / 'RuneDesktop.cs').read_text(encoding='utf-8')
        self.assertIn('ActivePulseMs = 600, TrayPulseMs = 2000', cs)
        self.assertIn('void SyncPulseInterval()', cs)
        self.assertIn('lastStatesFileLength', cs)
        self.assertIn('lastStatesFileWriteUtc', cs)
        self.assertIn('lastRenderedTrayCaption', cs)
        self.assertIn('ScanLeagueProcesses(', cs)
        self.assertIn('Process.GetProcesses()', cs)
        self.assertNotIn('SessionProcessId(', cs)
        idx = cs.index('void RefreshProcessPresence(')
        block = cs[idx:idx + 900]
        self.assertIn('Task.Run(', block)
        self.assertIn('ScanLeagueProcesses(', block)
        self.assertNotIn('GetProcessesByName(', block)


if __name__ == '__main__':
    unittest.main()
