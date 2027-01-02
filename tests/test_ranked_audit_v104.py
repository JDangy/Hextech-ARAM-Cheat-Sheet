"""Targeted regression tests for all 14 pre-release deep audit fixes (7 P1 + 7 P2) in v0.1.104."""
from __future__ import annotations

import ast
import io
import json
import os
import ssl
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path) and str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))
if str(ROOT / 'tests') not in sys.path:
    sys.path.append(str(ROOT / 'tests'))


def _import_overlay_offline():
    """Import `overlay`, falling back to lightweight stubs only when optional cv2/mss/headliners are absent."""
    try:
        import overlay
        return overlay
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
    with patch.dict(sys.modules, stubs):
        import overlay
        return overlay


def _load_watch_slots_live_helpers():
    """Extract `_LOCAL_OPENER`, `_player_identities`, and `live` from src/watch_slots.py without running mss loop."""
    source = (ROOT / 'src' / 'watch_slots.py').read_text(encoding='utf-8')
    tree = ast.parse(source, filename='watch_slots.py')
    keep_names = {'CTX', '_LOCAL_OPENER', '_player_identities', 'live'}
    selected = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in keep_names:
            selected.append(node)
        elif isinstance(node, ast.Assign):
            targets = {t.id for t in node.targets if isinstance(t, ast.Name)}
            if targets & keep_names:
                selected.append(node)
    mod = ast.Module(body=selected, type_ignores=[])
    ns = {'ssl': ssl, 'urllib': urllib, 'json': json}
    exec(compile(mod, 'watch_slots_helpers', 'exec'), ns)
    return ns


class PreReleaseDeepAuditV104Tests(unittest.TestCase):

    # ------------------------------------------------------------------
    # [P1-1] Cross-match dirty cache reset & no stale snapshot flash
    # ------------------------------------------------------------------
    def test_p1_1_cross_match_reset_and_no_stale_snapshot_leak(self):
        import ranked_stats as rs

        gate_match2 = threading.Event()
        calls = {'match': 0, 'cs': 0}

        class _StubClient:
            def query_match(self, self_champion_id=None):
                calls['match'] += 1
                idx = calls['match']
                if idx == 2:
                    gate_match2.wait(timeout=2.0)
                return {
                    'phase': 'match',
                    'queueId': 420,
                    'teamOne': [{'championId': 122 if idx == 1 else 266, 'position': 'top'}],
                    'teamTwo': [{'championId': 114 if idx == 1 else 24, 'position': 'top'}],
                }

            def query_champ_select(self, queue_id=None):
                calls['cs'] += 1
                idx = calls['cs']
                if idx == 2:
                    gate_match2.wait(timeout=2.0)
                return {
                    'phase': 'champ_select',
                    'queueId': queue_id,
                    'anonymous': False,
                    'allies': [{'championId': 122 if idx == 1 else 86, 'status': 'ok'}],
                }

            def fetch_live_playerlist(self):
                return [{'championName': 'Darius', 'rawChampionName': 'game_character_displayname_Darius',
                         'team': 'ORDER', 'position': 'TOP', 'items': [{'itemID': 3078, 'count': 1}]}]

        svc = rs.RankedStatsService(client=_StubClient())
        try:
            # Match 1 completes and populates snapshot + live 2999 caches
            snap1 = svc.request_match(('m1',), min_interval=0.0)
            for _ in range(40):
                if snap1 is not None:
                    break
                time.sleep(0.01)
                snap1 = svc.request_match(('m1',), min_interval=0.0)
            self.assertIsNotNone(snap1)
            self.assertEqual(snap1['teamOne'][0]['championId'], 122)

            svc.request_live_item_gold(min_interval=0.0)
            for _ in range(40):
                if svc.current_live_playerlist() is not None:
                    break
                time.sleep(0.01)
            self.assertIsNotNone(svc.current_live_playerlist())

            # Requesting Match 2 before Match 2 finishes MUST return None (never flash Match 1 snapshot!)
            res_m2 = svc.request_match(('m2',), min_interval=0.0)
            self.assertIsNone(res_m2)
            # Even while in-flight, repeated calls for Match 2 return None (not Match 1!)
            self.assertIsNone(svc.request_match(('m2',), min_interval=0.0))

            # Calling reset() while Match 2 is in-flight bumps generation and clears all caches
            svc.reset()
            self.assertIsNone(svc.current())
            self.assertIsNone(svc.current_live_playerlist())
            self.assertIsNone(svc.current_item_gold())

            # Release old in-flight Match 2 thread -> stale result MUST be discarded due to generation mismatch!
            gate_match2.set()
            time.sleep(0.05)
            self.assertIsNone(svc.current())

            # ChampSelect: populates lobby 1, clears any stale live playerlist, and never flashes lobby 1 for lobby 2
            gate_match2.clear()
            svc._live_playerlist = [{'championName': 'Stale'}]
            svc._live_item_gold = {'orderTotal': 9999}
            cs1 = svc.request_champ_select(440, ('lobby1',), anonymous=False, min_interval=0.0)
            self.assertIsNone(svc.current_live_playerlist())
            self.assertIsNone(svc.current_item_gold())
            for _ in range(40):
                if cs1 is not None:
                    break
                time.sleep(0.01)
                cs1 = svc.request_champ_select(440, ('lobby1',), anonymous=False, min_interval=0.0)
            self.assertIsNotNone(cs1)
            self.assertEqual(cs1['allies'][0]['championId'], 122)

            # New lobby 2 while in-flight must return None (never flash lobby 1 allies!)
            self.assertIsNone(svc.request_champ_select(440, ('lobby2',), anonymous=False, min_interval=0.0))
            gate_match2.set()
            time.sleep(0.05)
        finally:
            gate_match2.set()
            svc.close()

    def test_p1_1_overlay_reset_ranked_stats_helper(self):
        overlay = _import_overlay_offline()

        sh = object.__new__(overlay.Shower)
        # Safe no-op when uninstantiated
        sh.reset_ranked_stats()
        fake_svc = MagicMock()
        sh.ranked_stats = fake_svc
        sh.reset_ranked_stats()
        fake_svc.reset.assert_called_once()

    # ------------------------------------------------------------------
    # [P1-2] Tab board + stopwatch unified canonical lane ordering
    # ------------------------------------------------------------------
    def test_p1_2_tab_board_and_stopwatch_canonical_lane_order_blue_and_red(self):
        overlay = _import_overlay_offline()
        import ranked_stats_views as views

        # Scrambled BP pick order (not TOP->JG->MID->BOT->SUP)
        raw_blue = [
            {'championId': 412, 'position': 'utility', 'status': 'ok', 'isSelf': False},
            {'championId': 122, 'position': 'top', 'status': 'ok', 'isSelf': True},
            {'championId': 222, 'position': 'bottom', 'status': 'ok', 'isSelf': False},
            {'championId': 103, 'position': 'middle', 'status': 'ok', 'isSelf': False},
            {'championId': 64, 'position': 'jungle', 'status': 'ok', 'isSelf': False},
        ]
        raw_red = [
            {'championId': 51, 'position': 'bottom', 'status': 'ok', 'isSelf': False},
            {'championId': 111, 'position': 'utility', 'status': 'ok', 'isSelf': False},
            {'championId': 114, 'position': 'top', 'status': 'ok', 'isSelf': False},
            {'championId': 3, 'position': 'middle', 'status': 'ok', 'isSelf': False},
            {'championId': 234, 'position': 'jungle', 'status': 'ok', 'isSelf': False},
        ]

        sorted_blue = views.order_team_players_by_lane(raw_blue)
        sorted_red = views.order_team_players_by_lane(raw_red)
        self.assertEqual([p['championId'] for p in sorted_blue], [122, 64, 103, 222, 412])
        self.assertEqual([p['championId'] for p in sorted_red], [114, 234, 3, 51, 111])

        # Authoritative lane_map overrides stale position; missing/duplicate lanes stay stably ordered
        dup_team = [
            {'championId': 1, 'position': ''},
            {'championId': 2, 'position': 'middle'},
            {'championId': 3, 'position': ''},
            {'championId': 4, 'position': 'top'},
            {'championId': 5, 'position': 'top'},
        ]
        ordered_dup = views.order_team_players_by_lane(dup_team, lane_map={3: 'jungle'})
        self.assertEqual([p['championId'] for p in ordered_dup], [4, 5, 3, 2, 1])

        # End-to-end check on Overlay.refresh_ranked_tab(): both render_tab_ranked_board and
        # _refresh_ranked_tab_timers receive the EXACT same sorted team_one & team_two for Blue AND Red.
        for side_label, self_cid, blue_self, red_self, expected_enemy_cids in (
            ('blue', 122, True, False, [114, 234, 3, 51, 111]),
            ('red', 114, False, True, [122, 64, 103, 222, 412]),
        ):
            t1 = [dict(p, isSelf=(blue_self and p['championId'] == 122)) for p in raw_blue]
            t2 = [dict(p, isSelf=(red_self and p['championId'] == 114)) for p in raw_red]
            snap = {'phase': 'match', 'queueId': 420, 'teamOne': t1, 'teamTwo': t2}
            fake_svc = MagicMock()
            fake_svc.request_match.return_value = snap
            fake_svc.request_live_item_gold.return_value = {
                'orderTotal': 15000, 'chaosTotal': 14000,
                'byChampionId': {122: 3500, 64: 3000, 103: 3200, 222: 3300, 412: 2000,
                                 114: 3100, 234: 2900, 3: 3000, 51: 3100, 111: 1900},
            }
            fake_svc.current_live_playerlist.return_value = None

            sh = object.__new__(overlay.Shower)
            sh.settings = SimpleNamespace(ranked_stats_enabled=True, ranked_spell_stopwatch_enabled=True)
            sh.ranked_stats = fake_svc
            sh.ranked_tab_panel = MagicMock(visible=False)
            sh.ranked_tab_panel.show_decoration.return_value = True
            owner = SimpleNamespace(
                target_hwnd=100, target_rect=(0, 0, 1920, 1080), mon={'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
            )
            state = {'state': 'in_game', 'queueId': 420, 'gameMode': 'CLASSIC', 'heroId': self_cid}

            captured = {}

            def _fake_render_board(bt1, bt2, *args, **kwargs):
                captured['board'] = ([p['championId'] for p in bt1], [p['championId'] for p in bt2])
                return (MagicMock(), (100, 10))

            def _fake_timers(own, st, tt1, tt2, *args, **kwargs):
                captured['timers'] = ([p['championId'] for p in tt1], [p['championId'] for p in tt2])
                from ranked_spell_stopwatch import resolve_enemy_side
                ek, _, _ = resolve_enemy_side(tt1, tt2, my_champion_id=self_cid)
                et = tt2 if ek == 'teamTwo' else tt1
                captured['enemy_timer_order'] = [p['championId'] for p in et]

            with patch('ranked_stats_views.render_tab_ranked_board', side_effect=_fake_render_board), \
                 patch.object(sh, '_refresh_ranked_tab_timers', side_effect=_fake_timers):
                sh.refresh_ranked_tab(owner, state, True, True, fresh=True)

            self.assertEqual(captured['board'], ([122, 64, 103, 222, 412], [114, 234, 3, 51, 111]), side_label)
            self.assertEqual(captured['timers'], captured['board'], side_label)
            self.assertEqual(captured['enemy_timer_order'], expected_enemy_cids, side_label)

    # ------------------------------------------------------------------
    # [P1-3] watch_slots.py proxy bypass & safe case-insensitive riotId match
    # ------------------------------------------------------------------
    def test_p1_3_watch_slots_bypasses_proxy_and_safe_riotid_matching(self):
        ns = _load_watch_slots_live_helpers()
        opener = ns['_LOCAL_OPENER']
        live = ns['live']

        # Verify ProxyHandler({}) stripped all proxy handlers from _LOCAL_OPENER so HTTP_PROXY/HTTPS_PROXY is bypassed
        self.assertFalse(any(isinstance(h, urllib.request.ProxyHandler) for h in opener.handlers))
        src = (ROOT / 'src' / 'watch_slots.py').read_text(encoding='utf-8')
        self.assertIn('urllib.request.ProxyHandler({})', src)
        self.assertNotIn('urllib.request.urlopen(', src)

        # Case 1: riotId differs in case & whitespace
        payload1 = {
            'activePlayer': {'riotId': '  PlayerOne#CN1  '},
            'allPlayers': [{
                'riotId': 'playerone#cn1',
                'level': 7, 'isDead': False, 'respawnTimer': 0.0,
                'rawChampionName': 'game_character_displayname_Ahri',
            }],
            'gameData': {'gameTime': 412.6, 'gameMode': 'KIWI'},
        }

        class _FakeResp(io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        with patch.object(opener, 'open', return_value=_FakeResp(json.dumps(payload1).encode('utf-8'))):
            res1 = live()
        self.assertEqual(res1, {'gt': 413, 'lv': 7, 'dead': False, 'resp': 0.0,
                                'gameMode': 'KIWI', 'champion': 'game_character_displayname_Ahri'})

        # Case 2: missing riotId -> falls back to riotIdGameName#riotIdTagLine and summonerName without KeyError
        payload2 = {
            'activePlayer': {'riotIdGameName': 'SummonerX', 'riotIdTagLine': '9527'},
            'allPlayers': [{'summonerName': 'summonerx#9527', 'level': 3, 'isDead': True,
                            'respawnTimer': 8.44, 'championName': 'Jinx'}],
            'gameData': {'gameTime': 95.1, 'gameMode': 'KIWI'},
        }
        with patch.object(opener, 'open', return_value=_FakeResp(json.dumps(payload2).encode('utf-8'))):
            res2 = live()
        self.assertEqual(res2, {'gt': 95, 'lv': 3, 'dead': True, 'resp': 8.4, 'gameMode': 'KIWI', 'champion': 'Jinx'})

        # Case 3: malformed payload (missing keys) returns None safely (no KeyError)
        with patch.object(opener, 'open', return_value=_FakeResp(b'{"activePlayer": {}, "allPlayers": [{}], "gameData": {}}')):
            self.assertIsNone(live())

    # ------------------------------------------------------------------
    # [P1-4] sync-pause.flag cleaned up after user pause
    # ------------------------------------------------------------------
    def test_p1_4_pause_flag_cleaned_after_user_pause_and_auto_update_resumes(self):
        import ranked_data_updater as rdu

        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp)
            # Write pause command + pause flag
            rdu.write_sync_command('pause', probe_dir=probe)
            flag = rdu.sync_pause_flag_path(probe)
            self.assertTrue(flag.is_file())

            # 1. Direct sync_ranked_data(force=False) exits as user_paused AND cleans up sync-pause.flag!
            res = rdu.sync_ranked_data(probe_dir=probe, force=False)
            self.assertEqual(res['state'], 'paused')
            self.assertEqual(res['reason'], 'user_paused')
            self.assertFalse(flag.exists())

            # 2. Scheduler consuming pause command while idle cleans up sync-pause.flag & does NOT brick future upgrade!
            rdu.write_sync_command('pause', probe_dir=probe)
            self.assertTrue(flag.is_file())
            builds = ['16.24']
            started = []

            def _fake_sync(**kwargs):
                started.append(kwargs.get('force'))
                return {'state': 'up_to_date', 'patch': '16.25', 'message': 'ok'}

            sched = rdu.RankedAutoUpdateScheduler(
                probe_dir=probe,
                sync_fn=_fake_sync,
                installed_build_fn=lambda: builds[0],
                start_time=100.0,
            )
            settings = SimpleNamespace(ranked_auto_update_enabled=True)
            # Idle tick consumes 'pause' command when not running -> clears flag & defers next auto check
            sched.tick(state=None, state_fresh=False, settings=settings, game_present=False, now=101.0)
            self.assertFalse(flag.exists())
            self.assertEqual(started, [])
            self.assertGreaterEqual(sched._next_auto_check, 101.0 + sched.CHECK_INTERVAL_SECONDS - 1.0)

            # First build poll records 16.24
            sched.tick(state=None, state_fresh=False, settings=settings, game_present=False, now=120.0)
            self.assertEqual(started, [])

            # Game upgrades to 16.25 -> build poll triggers auto check cleanly without being blocked by old pause flag!
            builds[0] = '16.25'
            sched.tick(state=None, state_fresh=False, settings=settings, game_present=False,
                       now=120.0 + sched.BUILD_CHECK_INTERVAL_SECONDS + 1.0)
            sched.stop(timeout=2.0)
            self.assertEqual(started, [False])

    # ------------------------------------------------------------------
    # [P1-5] PreEndOfGame 0-insert does not lock endgame sync; retries cleanly
    # ------------------------------------------------------------------
    def test_p1_5_preendofgame_zero_insert_retries_on_endofgame_and_cooldown(self):
        import ranked_ledger as rl

        puuid = '11111111-2222-3333-4444-555555555555'
        now = [100.0]
        hist_calls = [0]

        delayed_game = {
            'gameId': 99001,
            'queueId': 420,
            'gameDuration': 1600,
            'gameCreation': 1760000000000,
            'participantIdentities': [
                {'participantId': 1, 'player': {'puuid': puuid}},
                {'participantId': 6, 'player': {'puuid': '22222222-2222-3333-4444-555555555555'}},
            ],
            'participants': [
                {'participantId': 1, 'teamId': 100, 'championId': 122, 'stats': {'win': True},
                 'timeline': {'lane': 'TOP', 'role': 'SOLO', 'goldPerMinDeltas': {'0-10': 420.0, '10-20': 460.0}}},
                {'participantId': 6, 'teamId': 200, 'championId': 114, 'stats': {'win': False},
                 'timeline': {'lane': 'TOP', 'role': 'SOLO', 'goldPerMinDeltas': {'0-10': 380.0, '10-20': 400.0}}},
            ],
        }

        class _DelayedClient:
            def fetch_current_summoner(self):
                return {'puuid': puuid}

            def fetch_match_history_raw(self, p, beg_index=0, end_index=4):
                hist_calls[0] += 1
                # First call (PreEndOfGame) has no new match yet; second call (EndOfGame) has it!
                if hist_calls[0] == 1:
                    return {'games': {'games': []}}
                return {'games': {'games': [delayed_game]}}

            def fetch_game_timeline_with_status(self, gid):
                return 404, None

        with tempfile.TemporaryDirectory() as tmp:
            store = rl.RankedLedgerStore(Path(tmp) / 'ledger.sqlite3')
            svc = rl.RankedLedgerService(
                store=store, client=_DelayedClient(), clock=lambda: now[0], sleep_fn=lambda _: None
            )
            try:
                # 1. PreEndOfGame runs -> 0 inserted -> MUST NOT lock _endgame_synced!
                self.assertEqual(svc.on_phase_update('PreEndOfGame', enabled=True, wait=True), 'endgame_sync')
                self.assertEqual(store.existing_game_ids(puuid), set())
                self.assertFalse(svc._endgame_synced)

                # 2. Immediate heartbeat in same PreEndOfGame (<6s) -> throttled as 'noop'
                now[0] += 1.0
                self.assertEqual(svc.on_phase_update('PreEndOfGame', enabled=True, wait=True), 'noop')

                # 3. Transition PreEndOfGame -> EndOfGame immediately retries and ingests 99001!
                now[0] += 1.0
                self.assertEqual(svc.on_phase_update('EndOfGame', enabled=True, wait=True), 'endgame_sync')
                self.assertEqual(store.existing_game_ids(puuid), {99001})
                self.assertTrue(svc._endgame_synced)

                # 4. Once ingested, subsequent EndOfGame ticks return 'noop' even after cooldown
                now[0] += 20.0
                self.assertEqual(svc.on_phase_update('EndOfGame', enabled=True, wait=True), 'noop')
            finally:
                svc.close()

        # Verify bounded retries (max 3 attempts total) when history stays empty in EndOfGame
        empty_client = MagicMock()
        empty_client.fetch_current_summoner.return_value = {'puuid': puuid}
        empty_client.fetch_match_history_raw.return_value = {'games': {'games': []}}
        now2 = [200.0]
        with tempfile.TemporaryDirectory() as tmp:
            store2 = rl.RankedLedgerStore(Path(tmp) / 'ledger2.sqlite3')
            svc2 = rl.RankedLedgerService(
                store=store2, client=empty_client, clock=lambda: now2[0], sleep_fn=lambda _: None
            )
            try:
                self.assertEqual(svc2.on_phase_update('EndOfGame', enabled=True, wait=True), 'endgame_sync')
                now2[0] += 2.0
                self.assertEqual(svc2.on_phase_update('EndOfGame', enabled=True, wait=True), 'noop')
                now2[0] += 6.5
                self.assertEqual(svc2.on_phase_update('EndOfGame', enabled=True, wait=True), 'endgame_sync')
                now2[0] += 6.5
                self.assertEqual(svc2.on_phase_update('EndOfGame', enabled=True, wait=True), 'endgame_sync')
                # 4th attempt capped!
                now2[0] += 20.0
                self.assertEqual(svc2.on_phase_update('EndOfGame', enabled=True, wait=True), 'noop')
                self.assertEqual(empty_client.fetch_match_history_raw.call_count, 3)
            finally:
                svc2.close()

    # ------------------------------------------------------------------
    # [P1-6] atomic_write_bytes Windows os.replace retry & tmp cleanup
    # ------------------------------------------------------------------
    def test_p1_6_atomic_write_bytes_windows_replace_retry_and_tmp_cleanup(self):
        import ranked_data_updater as rdu

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'snapshot.json'
            sleeps = []
            attempts = [0]
            real_replace = os.replace

            def _flaky_replace(src, dst):
                attempts[0] += 1
                if attempts[0] == 1:
                    raise PermissionError(13, 'Access denied')
                if attempts[0] == 2:
                    err = OSError(13, 'Sharing violation')
                    err.winerror = 32
                    raise err
                return real_replace(src, dst)

            with patch('os.replace', side_effect=_flaky_replace):
                rdu.atomic_write_bytes(target, b'{"ok":true}', sleep=sleeps.append)

            self.assertEqual(target.read_bytes(), b'{"ok":true}')
            self.assertEqual(attempts[0], 3)
            self.assertEqual(len(sleeps), 2)
            self.assertEqual(list(Path(tmp).glob('*.tmp')), [])

            # Exhausting retries raises PermissionError and still cleans up temp file
            sleeps2 = []
            with patch('os.replace', side_effect=PermissionError(13, 'Locked')):
                with self.assertRaises(PermissionError):
                    rdu.atomic_write_bytes(target, b'{"v":2}', max_attempts=4, sleep=sleeps2.append)
            self.assertEqual(len(sleeps2), 3)
            self.assertEqual(list(Path(tmp).glob('*.tmp')), [])

    # ------------------------------------------------------------------
    # [P1-7] Ranked disables ARAM hotkey & skips synchronous node advise.js
    # ------------------------------------------------------------------
    def test_p1_7_ranked_disables_aram_hotkey_and_skips_node_advise(self):
        overlay = _import_overlay_offline()

        ranked_cs = {'state': 'champ_select', 'queueId': 420, 'gameMode': 'CLASSIC', 'heroId': 122}
        ranked_load = {'state': 'loading', 'queueId': 440, 'gameMode': 'CLASSIC', 'heroId': 122}
        ranked_game = {'state': 'in_game', 'queueId': 420, 'gameMode': 'CLASSIC', 'heroId': 122}
        kiwi_cs = {'state': 'champ_select', 'queueId': 450, 'gameMode': 'KIWI', 'heroId': 122}
        kiwi_load = {'state': 'loading', 'queueId': 450, 'gameMode': 'KIWI', 'heroId': 122}
        kiwi_game = {'state': 'in_game', 'queueId': 450, 'gameMode': 'KIWI', 'heroId': 122}

        # ARAM gameplay hotkey disabled in Ranked / dormant; enabled in KIWI
        self.assertFalse(overlay._aram_hotkey_allowed(True, ranked_game))
        self.assertFalse(overlay._aram_hotkey_allowed(False, ranked_cs))
        self.assertFalse(overlay._aram_hotkey_allowed(True, {'state': 'in_game', 'gameMode': 'CLASSIC'}))
        self.assertTrue(overlay._aram_hotkey_allowed(False, kiwi_cs))
        self.assertTrue(overlay._aram_hotkey_allowed(False, kiwi_game))

        # Synchronous node advise.js skipped on Ranked champ_select & loading, kept on KIWI
        self.assertTrue(overlay._should_skip_strategy_build('champ_select', ranked_cs))
        self.assertTrue(overlay._should_skip_strategy_build('loading', ranked_load))
        self.assertFalse(overlay._should_skip_strategy_build('champ_select', kiwi_cs))
        self.assertFalse(overlay._should_skip_strategy_build('loading', kiwi_load))
        self.assertFalse(overlay._should_skip_strategy_build('strategy', kiwi_game))

    # ------------------------------------------------------------------
    # [P2-1] Render cache keys include ranked_data_revision()
    # ------------------------------------------------------------------
    def test_p2_1_ranked_render_cache_keys_include_data_revision(self):
        overlay = _import_overlay_offline()
        import ranked_data_updater as rdu

        sh = object.__new__(overlay.Shower)
        sh.settings = SimpleNamespace(
            ranked_bp_runes_enabled=True,
            ranked_bp_counter_enabled=True,
            ranked_bp_comp_enabled=False,
            ranked_ledger_enabled=False,
            ranked_stats_enabled=True,
            ranked_matchup_card_enabled=True,
            ranked_spell_stopwatch_enabled=False,
            ranked_counter_source='dual',
        )
        mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
        target = (100, (320, 180, 1600, 900), 'client')
        owner = SimpleNamespace(target_hwnd=200, target_rect=(0, 0, 1920, 1080), mon=mon)

        # 1. Runes bar key changes when ranked_data_revision increments
        fake_rune_panel = MagicMock(visible=True, hidden_by_focus=False)
        fake_rune_panel.show_image.return_value = True
        sh.ranked_bp_runes = fake_rune_panel
        sh.ranked_bp_rune_index = 0
        sh._cached_work_area = lambda _m: mon
        my_slots = [{'isSelf': True, 'locked': True, 'championId': 122, 'lane': 'top'}]
        fake_pages = [{'primaryStyle': 8000, 'subStyle': 8400, 'perks': [8010, 9111, 9104, 8299, 8444, 8451], 'statShards': [5005, 5008, 5001]}]
        with patch('ranked_runes.get_recommended_runes', return_value=fake_pages), \
             patch('ranked_rune_overlay.render_rune_bar', return_value=(MagicMock(size=(200, 40)), {})), \
             patch('ranked_rune_overlay.compute_rune_bar_geometry', return_value={'anchor': (10, 10), 'x': 10, 'y': 10, 'width': 200, 'height': 40, 'scale': 1.0}), \
             patch.object(sh, '_refresh_ranked_bp_rune_tip'):
            sh._refresh_ranked_bp_runes(target, mon, my_slots, force=False, focused=True)
            k1 = sh.ranked_bp_runes_key
            rdu.invalidate_ranked_caches()
            sh._refresh_ranked_bp_runes(target, mon, my_slots, force=False, focused=True)
            k2 = sh.ranked_bp_runes_key
        self.assertNotEqual(k1, k2)
        self.assertEqual(fake_rune_panel.show_image.call_count, 2)

        # 2. Tab key & Matchup key include ranked_data_revision
        fake_svc = MagicMock()
        fake_svc.request_match.return_value = {
            'phase': 'match', 'queueId': 420,
            'teamOne': [{'championId': 122, 'position': 'top', 'isSelf': True, 'status': 'ok'}],
            'teamTwo': [{'championId': 114, 'position': 'top', 'isSelf': False, 'status': 'ok'}],
        }
        fake_svc.current.return_value = fake_svc.request_match.return_value
        fake_svc.request_live_item_gold.return_value = None
        fake_svc.current_live_playerlist.return_value = None
        sh.ranked_stats = fake_svc
        sh.ranked_tab_panel = MagicMock(visible=True)
        sh.ranked_tab_panel.show_decoration.return_value = True
        sh.ranked_matchup_panel = MagicMock(visible=True)
        sh.ranked_matchup_panel.show_decoration.return_value = True
        state = {'state': 'in_game', 'queueId': 420, 'gameMode': 'CLASSIC', 'heroId': 122}
        with patch('ranked_stats_views.render_tab_ranked_board', return_value=(MagicMock(), (0, 0))), \
             patch('ranked_matchup_overlay.render_matchup_card', return_value=(MagicMock(), (0, 0))):
            sh.refresh_ranked_tab(owner, state, True, True, fresh=True)
            tk1 = sh.ranked_tab_key
            sh.refresh_ranked_matchup(owner, state, True, True, fresh=True)
            mk1 = sh.ranked_matchup_key
            rdu.invalidate_ranked_caches()
            sh.refresh_ranked_tab(owner, state, True, True, fresh=True)
            tk2 = sh.ranked_tab_key
            sh.refresh_ranked_matchup(owner, state, True, True, fresh=True)
            mk2 = sh.ranked_matchup_key
        self.assertNotEqual(tk1, tk2)
        self.assertNotEqual(mk1, mk2)

    # ------------------------------------------------------------------
    # [P2-2] HTTP 403 does not trigger LCU credential rediscovery
    # ------------------------------------------------------------------
    def test_p2_2_http_403_never_triggers_lcu_credential_rediscovery(self):
        import ranked_stats as rs

        rediscover_count = [0]

        def _pt(force=False):
            if force:
                rediscover_count[0] += 1
            return ('22222', 'secret-token')

        class _Always403Opener:
            def open(self, req, timeout=1.5):
                raise urllib.error.HTTPError(req.full_url, 403, 'Forbidden', {}, io.BytesIO(b''))

        cli = rs.LocalRankedClient(
            port_token_fn=_pt,
            opener=_Always403Opener(),
            sleep=lambda _: None,
            jitter_range=(0.0, 0.0),
        )
        res = cli.query_player(puuid='dddddddd-bbbb-cccc-dddd-eeeeeeeeeeee')
        self.assertEqual(res['status'], 'hidden')
        self.assertEqual(rediscover_count[0], 0)

    # ------------------------------------------------------------------
    # [P2-3] Ranked hides ARAM right-side entry disc while keeping top badge
    # ------------------------------------------------------------------
    def test_p2_3_ranked_hides_aram_entry_disc_while_keeping_top_status(self):
        from game_status_badge import GameStatusBadge
        from overlay_policy import DisplayPolicy

        top_panel = MagicMock(visible=True, backgrounded=False, desired=True)
        entry_panel = MagicMock(visible=True, backgrounded=False, desired=True)
        target = (42, (0, 0, 1920, 1080), 'game')

        # Ranked CLASSIC -> only top badge painted, entry_panel never created/shown
        from PIL import Image
        dummy_img = Image.new('RGBA', (84, 84), (0, 0, 0, 0))
        badge = GameStatusBadge()
        policy = DisplayPolicy()
        policy.update_state({'state': 'in_game', 'queueId': 420, 'gameMode': 'CLASSIC', 'heroId': 122}, 10.0)
        with patch('win_overlay.Panel', side_effect=[top_panel, entry_panel]) as ctor, \
             patch('game_status_badge._status_row', return_value=dummy_img), \
             patch('game_status_badge._entry_image', return_value=dummy_img):
            badge.update(target, policy, 10.5, True, focused=True)
            self.assertEqual(ctor.call_count, 1)
            self.assertEqual(top_panel.show_image.call_count, 1)
            self.assertIsNone(badge.entry_panel)
            self.assertFalse(badge.entry_enabled)

            # Switch to KIWI -> entry_panel now created & shown
            policy.update_state({'state': 'in_game', 'queueId': 450, 'gameMode': 'KIWI', 'heroId': 122}, 11.0)
            badge.set_route(('随发牌', None))
            badge.update(target, policy, 11.5, True, focused=True)
            self.assertEqual(ctor.call_count, 2)
            self.assertEqual(entry_panel.show_image.call_count, 1)
            self.assertTrue(badge.entry_enabled)

            # Switch back to Ranked -> entry_panel immediately hidden
            policy.update_state({'state': 'in_game', 'queueId': 440, 'gameMode': 'CLASSIC', 'heroId': 122}, 12.0)
            badge.update(target, policy, 12.5, True, focused=True)
            entry_panel.hide.assert_called_once()
            self.assertIsNone(badge.entry_key)
            self.assertFalse(badge.entry_enabled)

    # ------------------------------------------------------------------
    # [P2-4] Staged progress across QQ 101 (0..35) -> OP.GG (35..85) -> CDragon/icons (85..100)
    # ------------------------------------------------------------------
    def test_p2_4_updater_reports_smooth_staged_progress_without_100pct_stall(self):
        import ranked_data_updater as rdu
        import test_ranked_data_updater as base_ut

        _, _, mock_urlopen = base_ut._build_mock_universe(
            [122, 114, 24], patch='16.25', stat_date='20261220', item_count=10
        )
        events = []
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / 'probe'
            res = rdu.sync_ranked_data(
                probe_dir=probe,
                force=True,
                workers=1,
                delay=0.0,
                jitter=0.0,
                champion_ids=[122, 114, 24],
                min_valid_champions=3,
                min_valid_item_prices=5,
                now_utc=datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc),
                progress_callback=lambda st: events.append(dict(st)),
                urlopen=mock_urlopen,
                sleep=lambda _: None,
                existing_perk_dirs=[],
                existing_hero_dirs=[],
            )
        self.assertEqual(res['state'], 'updated')
        running = [e for e in events if e.get('state') == 'running']
        pcts = [e['completed'] for e in running]
        self.assertTrue(all(e['total'] == 100 for e in running))
        # Monotonically non-decreasing, never prematurely jumps to 100% during QQ/OPGG/CDragon!
        self.assertEqual(pcts, sorted(pcts))
        self.assertTrue(any(p <= 35 for p in pcts))
        self.assertTrue(any(35 <= p <= 85 for p in pcts))
        self.assertTrue(any(85 <= p < 100 for p in pcts))
        self.assertNotIn(100, pcts)
        self.assertEqual((res['completed'], res['total']), (100, 100))

    # ------------------------------------------------------------------
    # [P2-5] Tahm Kench (223) R cooldown fallback & stopwatch enabled
    # ------------------------------------------------------------------
    def test_p2_5_tahm_kench_223_ult_cooldown_fallback_and_stopwatch_enabled(self):
        import ranked_insights as ri
        import ranked_spell_stopwatch as sw

        # 1. Bundled mvp-src/data/ranked-insights-dual.json has patched Tahm Kench [120, 100, 80]
        bundled = json.loads((ROOT / 'mvp-src' / 'data' / 'ranked-insights-dual.json').read_text(encoding='utf-8'))
        self.assertEqual(bundled['ultCooldowns']['223'], [120, 100, 80])
        self.assertEqual(bundled['ultCooldowns']['102'], [0, 0, 0])

        # 2. extract_champion_ult_cooldowns patches DDragon [0, 0, 0] for 223 while keeping 102 as [0, 0, 0]
        fake_dd = {
            'data': {
                'TahmKench': {'key': '223', 'spells': [{}, {}, {}, {'cooldown': [0, 0, 0]}]},
                'Shyvana': {'key': '102', 'spells': [{}, {}, {}, {'cooldown': [0, 0, 0]}]},
                'Darius': {'key': '122', 'spells': [{}, {}, {}, {'cooldown': [120, 100, 80]}]},
            }
        }
        extracted = ri.extract_champion_ult_cooldowns(fake_dd)
        self.assertEqual(extracted['223'], [120, 100, 80])
        self.assertEqual(extracted['102'], [0, 0, 0])

        # 3. Runtime stopwatch enables Tahm Kench R even if a stale disk snapshot still has [0, 0, 0]
        stale_snap = {'ultCooldowns': {'223': [0, 0, 0], '102': [0, 0, 0]}}
        tk_lv6 = sw.ultimate_slot_spec(223, 6, snapshot=stale_snap)
        tk_lv11 = sw.ultimate_slot_spec(223, 11, snapshot=stale_snap)
        tk_lv16 = sw.ultimate_slot_spec(223, 16, snapshot=stale_snap)
        self.assertTrue(tk_lv6['clickable'])
        self.assertEqual((tk_lv6['effectiveCd'], tk_lv11['effectiveCd'], tk_lv16['effectiveCd']), (120, 100, 80))

        shyv = sw.ultimate_slot_spec(102, 11, snapshot=stale_snap)
        self.assertFalse(shyv['clickable'])
        self.assertEqual(shyv['disabledLabel'], '—')

    # ------------------------------------------------------------------
    # [P2-6] Rebrand cleanup: assistant_monitor.py & LeagueLinkSetup.cs
    # ------------------------------------------------------------------
    def test_p2_6_rebrand_monitor_exe_matching_and_desktop_shortcut_migration(self):
        import assistant_monitor as am

        self.assertEqual(am.ROOT_NAME, '海克斯助手.exe')
        self.assertEqual(am.LINK_NAME, '海克斯助手联动.exe')
        self.assertTrue(am.is_assistant_root_name('海克斯助手.exe'))
        self.assertTrue(am.is_assistant_root_name('HextechAssistant-0.1.104.exe'))
        self.assertTrue(am.is_assistant_root_name('hextechassistant.exe'))
        self.assertFalse(am.is_assistant_root_name('海克斯符文助手.exe'))
        self.assertFalse(am.is_assistant_root_name('海斗小抄.exe'))
        self.assertFalse(am.is_assistant_root_name('notepad.exe'))
        self.assertFalse(am.is_assistant_root_name('HextechAssistant-0.1.104.txt'))

        cs = (ROOT / 'desktop' / 'LeagueLinkSetup.cs').read_text(encoding='utf-8')
        # Strict coexistence: never touch upstream shortcuts
        self.assertNotIn('PreviousShortcutName', cs)
        self.assertNotIn('海斗小抄.lnk', cs)
        self.assertNotIn('海克斯符文助手.lnk', cs)
        self.assertIn('if (!OwnedShortcut(link,ShortcutName,installed)) return;', cs)
        self.assertIn('if (!exists && !create) return;', cs)

    # ------------------------------------------------------------------
    # [P2-7] game_states._identity casefold & new-champion ranked fallback
    # ------------------------------------------------------------------
    def test_p2_7_game_states_case_insensitive_identity_and_ranked_champion_fallback(self):
        import game_states as gs

        # Case-insensitive & whitespace-trimmed identity intersection
        ap = {'riotId': '  Faker#KR1 ', 'summonerName': 'Faker'}
        pl = {'riotIdGameName': 'faker', 'riotIdTagLine': 'kr1'}
        self.assertTrue(bool(gs._identity(ap) & gs._identity(pl)))
        self.assertEqual(gs._identity(None), set())

        # New champion absent from ARAM CHAMPS/ZH2ID resolves via ranked-insights championNames fallback
        fake_snap = {
            'schemaVersion': 1,
            'champions': {'9991': {'id': 9991, 'tags': {'damage': 'ap', 'frontline': False, 'engage': False}, 'lanes': {}}},
            'championNames': {'9991': {'alias': 'YunaraTest', 'zh': '测试新英雄'}},
        }
        gs._ranked_champ_cache = (None, {}, {})
        with patch('ranked_insights.load_insights_snapshot', return_value=fake_snap):
            en_hit = gs._champion_key({'rawChampionName': 'game_character_displayname_YunaraTest', 'championName': '测试新英雄'})
            zh_hit = gs._champion_key({'rawChampionName': '', 'championName': '测试新英雄'})
        self.assertEqual(en_hit, ('YunaraTest', '测试新英雄', 9991))
        self.assertEqual(zh_hit, ('YunaraTest', '测试新英雄', 9991))


if __name__ == '__main__':
    unittest.main()
