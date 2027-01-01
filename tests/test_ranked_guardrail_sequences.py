"""Anti-regression Guardrail #1: Sanitized fake-clock multi-event sequence replay.

Covers deterministic end-to-end sequences across gameflow, 2999, SGP SUMMARY/DETAILS,
Tab/Stopwatch rendering, BP lock detection, mirror-match side detection, connection pool
lifecycle, and KIWI advisor cursor safety (A1-A7, B1-B4, R1-R4, R10).
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.append(str(ROOT / 'src'))

import desktop_backend
import game_states as gs
import live_advisor as la


def _import_overlay():
    try:
        import overlay as _ov
        return _ov
    except (ModuleNotFoundError, FileNotFoundError):
        pass
    import types as _types
    stubs = {}
    for mod in ('cv2', 'mss', 'mss.exception', 'match_headliner'):
        if mod not in sys.modules:
            m = _types.ModuleType(mod)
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
        return _ov
    finally:
        for name in stubs:
            sys.modules.pop(name, None)


overlay = _import_overlay()
import ranked_counter as rc
import ranked_insights as ri
import ranked_jungler_scout as rjs
import ranked_sgp as rsgp
import ranked_spell_stopwatch as rsw
import ranked_stats as rs
import ranked_stats_views as rsv

PUUID_A = '11111111-1111-4111-8111-111111111111'
PUUID_B = '22222222-2222-4222-8222-222222222222'
PUUID_EN1 = '33333333-3333-4333-8333-333333333333'
PUUID_EN2 = '44444444-4444-4444-8444-444444444444'


class _JsonResp:
    def __init__(self, status: int, payload: object):
        self.status = status
        self._body = json.dumps(payload).encode('utf-8')

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class GuardrailSequenceTests(unittest.TestCase):
    def test_a1_sgp_disabled_zero_remote_requests_across_all_paths(self):
        """A1: Disabling ranked_sgp_enabled produces 0 remote SGP calls in overlay stats, scout, ledger, and desktop_backend."""
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp)
            (probe / 'settings.json').write_text(json.dumps({'ranked_sgp_enabled': False}), encoding='utf-8')
            self.assertFalse(desktop_backend._read_ranked_sgp_enabled(probe))

            sgp_remote_calls: list[str] = []

            class _CountingSgpOpener:
                def open(self, req, timeout=6.0):
                    url = req.full_url if hasattr(req, 'full_url') else str(req)
                    sgp_remote_calls.append(url)
                    return _JsonResp(200, {'games': []})

            # 1) Overlay stats + ledger + scout with ranked_sgp_enabled = False
            sh = overlay.Shower.__new__(overlay.Shower)
            sh.settings = SimpleNamespace(
                ranked_sgp_enabled=False,
                ranked_jungler_scout_enabled=True,
                ranked_ledger_enabled=True,
            )
            stats_svc = sh._ranked_stats_service()
            ledger_svc = sh._ranked_ledger_service()
            try:
                self.assertIsNone(stats_svc.client._get_sgp_client())
                self.assertIsNone(ledger_svc._lcu_client()._get_sgp_client())
                # Dynamic toggle: flip True -> creates SGP, flip back False -> immediately returns None!
                sh.settings.ranked_sgp_enabled = True
                self.assertIsNotNone(ledger_svc._lcu_client()._get_sgp_client())
                sh.settings.ranked_sgp_enabled = False
                self.assertIsNone(ledger_svc._lcu_client()._get_sgp_client())
            finally:
                stats_svc.close()
                ledger_svc.close()

            # 2) desktop_backend manual sync reads settings.json -> sgp_enabled=False -> 0 remote SGP calls
            with patch.object(rsgp, '_build_sgp_opener', return_value=_CountingSgpOpener()):
                with patch.object(rs.LocalRankedClient, 'fetch_gameflow_session', return_value={'phase': 'Lobby'}), \
                     patch.object(rs.LocalRankedClient, 'fetch_current_summoner', return_value={'puuid': PUUID_A}), \
                     patch.object(rs.LocalRankedClient, 'fetch_match_history_with_status', return_value=(200, {'games': {'games': []}})):
                    dash = desktop_backend.ranked_ledger_dashboard(
                        db_path=probe / 'ledger.db', sync=True, probe_dir=probe,
                    )
                    self.assertTrue(dash['ready'])
            self.assertEqual(sgp_remote_calls, [])

    def test_a2_discover_platform_recovers_after_transient_timeout_and_respects_ttl(self):
        """A2: Transient timeouts do not poison _platform_checked; recovers HN1 once LCU answers."""
        now = [100.0]
        calls = {'count': 0, 'mode': 'timeout'}

        class _FlakyLcuOpener:
            def open(self, req, timeout=1.0):
                calls['count'] += 1
                if calls['mode'] == 'timeout':
                    raise TimeoutError('LCU still booting')
                if calls['mode'] == 'unknown':
                    return _JsonResp(200, {'platformId': 'NA1', 'currentPlatformId': 'NA1', 'rsoPlatformId': 'NA1'})
                return _JsonResp(200, {'platformId': 'TENCENT_HN1'})

        cli = rsgp.SgpClient(
            port_token_fn=lambda force=False: ('12345', 'tok'),
            lcu_opener=_FlakyLcuOpener(),
            clock=lambda: now[0],
            sleep=lambda s: None,
            min_interval=0.0,
        )
        try:
            # Round 1: all 3 endpoints time out -> returns None, transient flag set, NOT permanently locked
            self.assertIsNone(cli.discover_platform())
            self.assertTrue(cli.platform_probe_was_transient())
            c1 = calls['count']
            self.assertEqual(c1, 3)

            # Within 2s backoff -> does not hammer LCU
            now[0] += 0.5
            self.assertIsNone(cli.discover_platform())
            self.assertEqual(calls['count'], c1)

            # Past short backoff -> LCU responds HN1 -> permanently cached!
            now[0] += 5.0
            calls['mode'] = 'hn1'
            self.assertEqual(cli.discover_platform(), 'HN1')
            self.assertFalse(cli.platform_probe_was_transient())
            c2 = calls['count']

            # Subsequent calls hit permanent cache (even if LCU later breaks)
            calls['mode'] = 'timeout'
            now[0] += 1000.0
            self.assertEqual(cli.discover_platform(), 'HN1')
            self.assertEqual(calls['count'], c2)

            # Unknown region (NA1) uses bounded 300s TTL then re-probes
            cli.reset()
            calls['mode'] = 'unknown'
            self.assertIsNone(cli.discover_platform())
            self.assertFalse(cli.platform_probe_was_transient())
            c_unk = calls['count']
            now[0] += 60.0
            self.assertIsNone(cli.discover_platform())
            self.assertEqual(calls['count'], c_unk)
            now[0] += 300.0
            calls['mode'] = 'hn1'
            self.assertEqual(cli.discover_platform(), 'HN1')
        finally:
            cli.close()

    def test_a3_incomplete_2999_roster_and_ranked_429_recover_with_bounded_retry(self):
        """A3: Initial 1-row 2999 placeholder (gameflowReady=False) recovers once LCU arrives; ranked 429 stays pending."""
        now = [100.0]
        state = {'gameflow_ready': False, 'ranked_429': True, 'match_calls': 0}

        class _FakeClient:
            def in_backoff(self):
                return False

            def query_match(self, self_champion_id=None):
                state['match_calls'] += 1
                if not state['gameflow_ready']:
                    return {
                        'phase': 'match',
                        'queueId': 420,
                        'isRanked': True,
                        'gameflowReady': False,
                        'teamOne': [{'championId': 122, 'puuid': None, 'status': 'hidden', 'reason': 'no_puuid', 'isBot': False, 'historyPending': False}],
                        'teamTwo': [],
                        'byChampionId': {},
                    }
                return {
                    'phase': 'match',
                    'queueId': 420,
                    'isRanked': True,
                    'gameflowReady': True,
                    'teamOne': [{'championId': 122, 'puuid': PUUID_A, 'status': 'hidden' if state['ranked_429'] else 'ok',
                                 'reason': 'http_429' if state['ranked_429'] else 'ok', 'isBot': False,
                                 'historyPending': state['ranked_429']}],
                    'teamTwo': [{'championId': 114, 'puuid': PUUID_EN1, 'status': 'ok', 'reason': 'ok', 'isBot': False, 'historyPending': False}],
                    'byChampionId': {},
                }

            def retry_pending_match(self, snap, attempt=1):
                state['ranked_429'] = False
                return self.query_match()

        svc = rs.RankedStatsService(client=_FakeClient(), retry_delays=(3.0, 8.0), clock=lambda: now[0])
        try:
            svc.request_match(('m', 420), self_champion_id=122, min_interval=0.0)
            for _ in range(50):
                if svc.current() is not None and not svc._in_flight:
                    break
                time.sleep(0.01)
            self.assertFalse(svc.current()['gameflowReady'])
            self.assertEqual(state['match_calls'], 1)

            # LCU gameflow becomes ready -> bounded roster refresh triggers after 3s!
            state['gameflow_ready'] = True
            now[0] += 4.0
            svc.request_match(('m', 420), self_champion_id=122, min_interval=0.0)
            for _ in range(50):
                if svc.current().get('gameflowReady') and not svc._in_flight:
                    break
                time.sleep(0.01)
            self.assertTrue(svc.current()['gameflowReady'])
            self.assertTrue(svc.current()['teamOne'][0]['historyPending'])

            # After retry delay -> 429 pending row recovers to status='ok'!
            now[0] += 4.0
            svc.request_match(('m', 420), self_champion_id=122, min_interval=0.0)
            for _ in range(50):
                if svc.current()['teamOne'][0]['status'] == 'ok' and not svc._in_flight:
                    break
                time.sleep(0.01)
            self.assertEqual(svc.current()['teamOne'][0]['status'], 'ok')
            self.assertFalse(svc.current()['teamOne'][0]['historyPending'])
        finally:
            svc.close()

    def test_a4_queue_420_and_440_history_caches_are_isolated(self):
        """A4: Same PUUID queried in 420 then 440 reuses account rank but fetches distinct q_440 SGP history."""
        now = [100.0]
        sgp_tags: list[str] = []
        ranked_hits = [0]

        class _MockOpener:
            def open(self, req, timeout=1.5):
                url = req.full_url if hasattr(req, 'full_url') else str(req)
                if '/lol-ranked/v1/ranked-stats/' in url:
                    ranked_hits[0] += 1
                    return _JsonResp(200, {'queues': [
                        {'queueType': 'RANKED_SOLO_5x5', 'tier': 'DIAMOND', 'division': 'IV', 'leaguePoints': 50, 'wins': 30, 'losses': 20},
                        {'queueType': 'RANKED_FLEX_SR', 'tier': 'EMERALD', 'division': 'II', 'leaguePoints': 10, 'wins': 10, 'losses': 10},
                    ]})
                return _JsonResp(404, {})

        class _MockSgp:
            _cached_platform = 'HN1'

            def fetch_ranked_summary(self, puuid, queue_id=None, count=25, start_index=0):
                tag = rsgp.sgp_tag_for_queue(queue_id)
                sgp_tags.append(tag)
                if tag == 'q_420':
                    # 3 wins in Solo/Duo
                    games = [
                        {'json': {'gameId': 10 + i, 'queueId': 420, 'gameDuration': 1800, 'gameCreation': 1_750_000_000_000 + i * 1000,
                                  'participants': [{'puuid': puuid, 'championId': 122, 'teamId': 100, 'win': True, 'kills': 8, 'deaths': 2, 'assists': 6}]}}
                        for i in range(3)
                    ]
                else:
                    # 2 losses in Flex
                    games = [
                        {'json': {'gameId': 20 + i, 'queueId': 440, 'gameDuration': 1800, 'gameCreation': 1_750_000_000_000 + i * 1000,
                                  'participants': [{'puuid': puuid, 'championId': 122, 'teamId': 100, 'win': False, 'kills': 1, 'deaths': 7, 'assists': 2}]}}
                        for i in range(2)
                    ]
                return 200, {'games': games}

        cli = rs.LocalRankedClient(
            port_token_fn=lambda force=False: ('12345', 'tok'),
            opener=_MockOpener(),
            sgp_client=_MockSgp(),
            sgp_enabled=True,
            clock=lambda: now[0],
            sleep=lambda s: None,
            jitter_range=(0.0, 0.0),
        )
        try:
            r420 = cli.query_player(puuid=PUUID_A, champion_id=122, queue_id=420)
            r440 = cli.query_player(puuid=PUUID_A, champion_id=122, queue_id=440)
            self.assertEqual(sgp_tags, ['q_420', 'q_440'])
            self.assertEqual(ranked_hits[0], 1)  # Account-level rank reused!
            self.assertEqual(r420['recentGames'], 3)
            self.assertEqual(r420['recentWins'], 3)
            self.assertEqual(r440['recentGames'], 2)
            self.assertEqual(r440['recentWins'], 0)
        finally:
            cli.close()

    def test_a5_queued_sgp_thread_blocked_after_429_backoff(self):
        """A5: A thread waiting on the SGP semaphore MUST abort once thread 1 triggers 429 backoff."""
        entered_first = threading.Event()
        release_first = threading.Event()
        opener_backoff_states: list[bool] = []
        cli_holder: list[rsgp.SgpClient] = []

        class _Blocking429Opener:
            def open(self, req, timeout=6.0):
                opener_backoff_states.append(cli_holder[0].in_backoff())
                entered_first.set()
                release_first.wait(timeout=3.0)
                raise urllib.error.HTTPError(req.full_url, 429, 'Too Many Requests', {}, None)

        class _LcuOk:
            def open(self, req, timeout=1.0):
                url = req.full_url
                if '/entitlements/v1/token' in url:
                    return _JsonResp(200, {'accessToken': 'dummy-access-tok'})
                return _JsonResp(200, {'platformId': 'HN1'})

        cli = rsgp.SgpClient(
            port_token_fn=lambda force=False: ('12345', 'tok'),
            lcu_opener=_LcuOk(),
            sgp_opener=_Blocking429Opener(),
            max_workers=1,
            min_interval=0.0,
            backoff_base=30.0,
            sleep=lambda s: None,
        )
        cli_holder.append(cli)
        try:
            self.assertEqual(cli.discover_platform(), 'HN1')
            self.assertEqual(cli.get_access_token(), 'dummy-access-tok')

            res: list[tuple[int, object]] = [None, None]
            t1 = threading.Thread(target=lambda: res.__setitem__(0, cli.fetch_ranked_summary(PUUID_A, queue_id=420)))
            t2 = threading.Thread(target=lambda: res.__setitem__(1, cli.fetch_ranked_summary(PUUID_B, queue_id=420)))
            t1.start()
            self.assertTrue(entered_first.wait(timeout=2.0))
            t2.start()
            time.sleep(0.05)  # Let t2 queue behind semaphore
            release_first.set()
            t1.join(timeout=3.0)
            t2.join(timeout=3.0)

            self.assertEqual(res[0][0], 429)
            self.assertEqual(res[1][0], 429)
            # Only thread 1 entered the remote opener; thread 2 was intercepted inside semaphore!
            self.assertEqual(opener_backoff_states, [False])
        finally:
            cli.close()

    def test_a6_scout_recovers_after_first_round_failure_and_aborts_batch_on_403(self):
        """A6: First-round SUMMARY timeout retries cleanly; DETAILS 403 stops entire batch immediately."""
        now = [100.0]
        summary_calls = [0]
        details_calls: list[str] = []

        class _FlakyScoutSgp:
            def in_backoff(self):
                return False

            def discover_platform(self):
                return 'HN1'

            def get_cached_ranked_summary(self, *a, **kw):
                return None

            def fetch_ranked_summary(self, puuid, queue_id=None, count=25, start_index=0):
                summary_calls[0] += 1
                if summary_calls[0] == 1:
                    return 0, None  # transient timeout on first round!
                games = [
                    {
                        'metadata': {'match_id': f'HN1_{500 + i}'},
                        'json': {
                            'gameId': 500 + i, 'queueId': 420, 'gameDuration': 1800,
                            'gameCreation': 1_750_000_000_000 - i * 1000,
                            'participants': [{'puuid': puuid, 'championId': 64, 'teamId': 100, 'teamPosition': 'JUNGLE', 'win': True}],
                        },
                    }
                    for i in range(6)
                ]
                return 200, {'games': games}

            def fetch_game_details(self, match_id):
                details_calls.append(match_id)
                return 403, None  # auth failure -> MUST abort whole batch after 1 call!

        svc = rjs.JunglerScoutService(
            _FlakyScoutSgp(),
            details_interval=0.0,
            retry_delays=(3.0, 8.0),
            clock=lambda: now[0],
        )
        t1 = [{'championId': 122, 'puuid': PUUID_A, 'position': 'top', 'isSelf': True}]
        t2 = [{'championId': 64, 'puuid': PUUID_EN1, 'position': 'jungle', 'spell1Id': 11, 'spell2Id': 4}]
        try:
            # Round 1: SUMMARY times out -> active key released for retry
            svc.request_scout(('sig', 1), team_one=t1, team_two=t2, queue_id=420, my_champion_id=122, my_team='teamOne')
            self.assertTrue(svc.wait_for_idle(3.0))
            self.assertEqual(summary_calls[0], 1)
            self.assertIsNone(svc.current())

            # Past 3s retry delay -> retries, succeeds SUMMARY, then hits 403 on first DETAILS and aborts batch!
            now[0] += 4.0
            svc.request_scout(('sig', 1), team_one=t1, team_two=t2, queue_id=420, my_champion_id=122, my_team='teamOne')
            self.assertTrue(svc.wait_for_idle(3.0))
            self.assertGreaterEqual(summary_calls[0], 2)
            self.assertEqual(len(details_calls), 1)
            snap = svc.current()
            self.assertIsNotNone(snap)
            self.assertEqual(snap['status'], 'partial')
            self.assertEqual(snap['truncatedReason'], 'http_403')
        finally:
            svc.close()

    def test_a7_duplicate_summoner_name_does_not_steal_spells(self):
        """A7: Two selections with identical summonerName cannot steal another champion's Smite/Flash."""
        session = {
            'gameData': {
                'queue': {'id': 420},
                'playerChampionSelections': [
                    {'summonerName': 'SameName', 'championId': 1, 'spell1Id': 4, 'spell2Id': 14},
                    {'summonerName': 'SameName', 'championId': 2, 'spell1Id': 11, 'spell2Id': 4},
                ],
                'teamOne': [
                    {'summonerName': 'SameName', 'championId': 1},
                    {'summonerName': 'SameName', 'championId': 2},
                ],
                'teamTwo': [],
            }
        }
        extracted = rs.extract_gameflow_players(session)
        by_cid = {p['championId']: p for p in extracted['teamOne']}
        self.assertEqual(by_cid[1]['spell1Id'], 4)
        self.assertEqual(by_cid[2]['spell1Id'], 11)

    def test_b1_stopwatch_timer_and_click_stay_with_player_after_lane_reorder(self):
        """B1: Reordering lanes never migrates a running stopwatch timer to a different champion; stale layout_gen clicks ignored."""
        sw = rsw.RankedSpellStopwatch(click_delay_seconds=5.0)
        sw.sync_match(('hwnd', 420, 122, 'teamTwo'), active=True)

        # Initial unknown lanes: row 0 = champ 11 (Flash D=4), row 1 = champ 22 (Flash D=4)
        enemy_before = [
            {'championId': 11, 'puuid': PUUID_EN1, 'position': 'top', 'spell1Id': 4, 'spell2Id': 14},
            {'championId': 22, 'puuid': PUUID_EN2, 'position': 'jungle', 'spell1Id': 4, 'spell2Id': 11},
        ]
        rows_before = rsw.build_enemy_stopwatch_rows(enemy_before, enemy_live_team='CHAOS', game_time=600.0)
        row0 = rows_before[0]
        self.assertEqual(row0['championId'], 11)
        self.assertTrue(sw.handle_click(
            0, 'D', 'left', 300,
            player_key=row0['playerKey'], enemy_team=row0['enemyTeam'], spell_id=4,
            game_time=600.0, mono=10.0,
        ))

        # Authoritative lanes reorder: champ 22 moves to top (row 0), champ 11 moves to jungle (row 1)!
        enemy_after = [
            {'championId': 22, 'puuid': PUUID_EN2, 'position': 'top', 'spell1Id': 4, 'spell2Id': 11},
            {'championId': 11, 'puuid': PUUID_EN1, 'position': 'jungle', 'spell1Id': 4, 'spell2Id': 14},
        ]
        rows_after = rsw.build_enemy_stopwatch_rows(enemy_after, enemy_live_team='CHAOS', game_time=601.0)
        enriched = sw.apply_to_rows(rows_after, game_time=601.0, mono=11.0)

        # Row 0 (now champ 22) MUST be idle; Row 1 (champ 11) MUST still carry the 294s timer!
        self.assertEqual(enriched[0]['championId'], 22)
        self.assertFalse(enriched[0]['slots']['D']['running'])
        self.assertEqual(enriched[1]['championId'], 11)
        self.assertTrue(enriched[1]['slots']['D']['running'])
        self.assertEqual(enriched[1]['slots']['D']['displaySec'], 294)

        # Hotspots with layout_gen encode layout_gen & player identity
        res_strip = rsv.render_tab_stopwatch_strip(enriched, 1920, 1080, layout_gen=7)
        self.assertIsNotNone(res_strip)
        _, _, hotspots = res_strip
        self.assertTrue(any(k.startswith('timer-id:7:D:4:puuid:') for k in hotspots))

    def test_b2_stopwatch_only_mode_works_with_zero_history_http(self):
        """B2: ranked_stats_enabled=False + ranked_spell_stopwatch_enabled=True renders stopwatch with 0 request_match calls."""
        match_requests = [0]
        timer_calls = [0]

        class _MockStatsSvc:
            def request_match(self, *a, **kw):
                match_requests[0] += 1
                return None

            def request_live_item_gold(self, min_interval=1.5):
                return None

            def current_live_playerlist(self):
                return [
                    {'team': 'ORDER', 'championName': 'Darius', 'rawChampionName': 'game_character_displayname_Darius', 'position': 'TOP', 'level': 6},
                    {'team': 'CHAOS', 'championName': 'Fiora', 'rawChampionName': 'game_character_displayname_Fiora', 'position': 'TOP', 'level': 6,
                     'summonerSpells': {'summonerSpellOne': {'rawDisplayName': 'GeneratedTip_SummonerSpell_SummonerFlash_DisplayName'}}},
                ]

        sh = overlay.Shower.__new__(overlay.Shower)
        sh.settings = SimpleNamespace(
            ranked_stats_enabled=False,
            ranked_spell_stopwatch_enabled=True,
            ranked_matchup_card_enabled=False,
            ranked_custom_practice_enabled=False,
        )
        sh.ranked_stats = _MockStatsSvc()
        sh.ranked_tab_panel = None
        sh.ranked_tab_key = None
        sh._refresh_ranked_tab_timers = lambda *a, **kw: timer_calls.__setitem__(0, timer_calls[0] + 1)

        owner = SimpleNamespace(target_hwnd=101, target_rect=(0, 0, 1920, 1080), mon={'left': 0, 'top': 0, 'width': 1920, 'height': 1080})
        state = {'state': 'in_game', 'queueId': 420, 'gameMode': 'CLASSIC', 'mapId': 11, 'heroId': 122, 'myTeam': 'ORDER', 't': 300.0}
        sh.prewarm_ranked_match(owner, state, fresh=True)
        sh.refresh_ranked_tab(owner, state, focused=True, tab_held=True, fresh=True)
        self.assertEqual(match_requests[0], 0)
        self.assertEqual(timer_calls[0], 1)

    def test_b3_empty_actions_in_planning_or_ban_pick_is_hover_not_locked(self):
        """B3: PLANNING/BAN_PICK with empty actions treats positive championId as unlocked hover."""
        for phase in ('PLANNING', 'BAN_PICK'):
            sess = {
                'localPlayerCellId': 0,
                'timer': {'phase': phase},
                'actions': [],
                'myTeam': [{'cellId': 0, 'championId': 122, 'assignedPosition': 'top'}],
                'theirTeam': [{'cellId': 5, 'championId': 114, 'assignedPosition': 'top'}],
            }
            bp = rc.parse_bp_session(sess, queue_id=420)
            self.assertIsNotNone(bp)
            self.assertFalse(bp['myTeam'][0]['locked'])
            self.assertFalse(bp['theirTeam'][0]['locked'])
            self.assertEqual(bp['pickedIds'], [])

        # FINALIZATION locks cleanly
        sess_fin = {
            'localPlayerCellId': 0,
            'timer': {'phase': 'FINALIZATION'},
            'actions': [],
            'myTeam': [{'cellId': 0, 'championId': 122, 'assignedPosition': 'top'}],
            'theirTeam': [{'cellId': 5, 'championId': 114, 'assignedPosition': 'top'}],
        }
        bp_fin = rc.parse_bp_session(sess_fin, queue_id=420)
        self.assertTrue(bp_fin['myTeam'][0]['locked'])
        self.assertEqual(bp_fin['pickedIds'], [114, 122])

    def test_b4_custom_mirror_champion_uses_matched_my_team(self):
        """B4: Mirror champion on ORDER and CHAOS preserves player's CHAOS team instead of first ORDER match."""
        raw_2999 = {
            'activePlayer': {'summonerName': 'RedPlayer#0001', 'level': 6},
            'gameData': {'gameTime': 200.0, 'gameMode': 'CLASSIC', 'mapNumber': 11},
            'allPlayers': [
                {'summonerName': 'BluePlayer#0001', 'team': 'ORDER', 'championName': 'Annie', 'rawChampionName': 'game_character_displayname_Annie', 'position': 'MIDDLE', 'level': 6},
                {'summonerName': 'RedPlayer#0001', 'team': 'CHAOS', 'championName': 'Annie', 'rawChampionName': 'game_character_displayname_Annie', 'position': 'MIDDLE', 'level': 6},
            ],
        }
        sample = gs.sample_of(raw_2999)
        self.assertEqual(sample['myTeam'], 'CHAOS')

        resolved = ri.resolve_authoritative_match_lanes(
            1,
            live_playerlist=[
                {'team': 'ORDER', 'championId': 1, 'position': 'MIDDLE'},
                {'team': 'CHAOS', 'championId': 1, 'position': 'MIDDLE'},
            ],
            my_team=sample['myTeam'],
        )
        self.assertEqual(resolved['myTeam'], 'teamTwo')

        # Without explicit my_team, mirror champ must NOT falsely guess teamOne from ORDER-first order!
        resolved_ambig = ri.resolve_authoritative_match_lanes(
            1,
            live_playerlist=[
                {'team': 'ORDER', 'championId': 1, 'position': 'MIDDLE'},
                {'team': 'CHAOS', 'championId': 1, 'position': 'MIDDLE'},
            ],
        )
        self.assertIsNone(resolved_ambig['myTeam'])

    def test_r1_ranked_to_kiwi_transition_clears_stale_420_and_lifts_dormancy(self):
        """R1: Transitioning from Ranked 420 -> KIWI clears stale 420/nested draft flags and lifts dormancy."""
        stale_meta = {'queueId': 420, 'gameMode': 'CLASSIC', 'isCustomGame': False, 'mapId': 11, 'isRankedTest': False}
        # 2999 reports KIWI (map 12) while LCU still hasn't produced a new queue
        kiwi_payload = {
            'state': 'in_game', 't': 30.0, 'gameMode': 'KIWI', 'mapId': 12,
            'queueId': 420, 'draft': {'queueId': 420, 'bp': {'isRanked': True}},
        }
        cleaned = gs._apply_session_metadata(kiwi_payload, stale_meta)
        self.assertNotIn('queueId', cleaned)
        self.assertFalse(cleaned['draft']['bp']['isRanked'])
        self.assertFalse(overlay._is_ranked_event(cleaned))
        self.assertFalse(overlay._is_non_kiwi_match_event(cleaned))
        self.assertTrue(overlay._aram_hotkey_allowed(False, cleaned))

        # Even if a raw event still has stale queueId=420 alongside gameMode=KIWI, overlay vetoes it!
        self.assertFalse(overlay._is_ranked_event({'state': 'in_game', 'gameMode': 'KIWI', 'mapId': 12, 'queueId': 420}))

        # Real SR Ranked brief LCU drop STILL preserves queueId=420!
        sr_payload = {'state': 'in_game', 't': 120.0, 'gameMode': 'CLASSIC', 'mapId': 11}
        preserved = gs._apply_session_metadata(sr_payload, stale_meta)
        self.assertEqual(preserved.get('queueId'), 420)
        self.assertTrue(overlay._is_ranked_event(preserved))

    def test_r2_wegame_powershell_error_falls_through_to_ux_log_and_lockfile_recovers(self):
        """R2: PowerShell WMI exception records probe_error and falls through to UX log recovery."""
        with patch.dict(gs._pt_cache, {
            'pt': None, 'at': 0.0, 'neg_at': 0.0, 'wmi_at': 0.0, 'ux_log_at': 0.0,
            'process_probe_at': 0.0, 'process_probe_ids': None, 'process_last_ids': None,
            'league_client_pids': [999], 'wmi_empty_streak': 0,
            'lcu_blocked_reason': None, 'lcu_probe_status': None,
        }, clear=True):
            with patch.object(gs, '_lcu_process_ids', return_value=[999]), \
                 patch.object(gs, '_inspect_lockfile_candidates', return_value=(None, 0)), \
                 patch.object(gs.subprocess, 'run', side_effect=OSError('powershell failed')), \
                 patch.object(gs, '_lcu_port_token_from_ux_log', return_value=('54321', 'ux-recovered-tok')) as ux_spy:
                pt = gs.lcu_port_token(force=True)
                self.assertEqual(pt, ('54321', 'ux-recovered-tok'))
                self.assertEqual(ux_spy.call_count, 1)
                self.assertEqual(gs.lcu_probe_status(), 'ok')

    def test_r3_pool_rejects_post_close_checkin_and_evicts_old_ports(self):
        """R3: Checking in a connection after close() closes it instead of repopulating the pool."""
        closed_conns: list[object] = []

        class _FakeConn:
            def __init__(self):
                self.sock = object()
                self.timeout = 1.0

            def close(self):
                closed_conns.append(self)
                self.sock = None

        opener = rsgp._HttpsKeepAliveOpener(rsgp._SGP_SSL_CTX, connection_factory=lambda h, p, timeout, context: _FakeConn())
        c1, _, gen1 = opener._checkout('127.0.0.1', 11111, 1.0)
        opener._checkin('127.0.0.1', 11111, c1, gen1)
        self.assertEqual(len(opener._pools.get(('127.0.0.1', 11111), [])), 1)

        # Port rotation evicts old port 11111
        evicted = opener.evict_other_ports(keep_port=22222)
        self.assertEqual(evicted, 1)
        self.assertEqual(opener._pools, {})

        # Checkout before close -> close -> late checkin MUST be rejected and closed!
        c2, _, gen2 = opener._checkout('127.0.0.1', 22222, 1.0)
        opener.close()
        opener._checkin('127.0.0.1', 22222, c2, gen2)
        self.assertEqual(opener._pools, {})
        self.assertIn(c2, closed_conns)

    def test_r4_live_item_gold_expires_after_disconnect_stale_ttl(self):
        """R4: Prolonged 2999 disconnect expires stale item gold to None instead of showing frozen diffs."""
        now = [100.0]
        live_ok = [True]

        class _MockClient:
            def fetch_live_playerlist(self):
                if not live_ok[0]:
                    return None
                return [
                    {'team': 'ORDER', 'championName': 'Darius', 'rawChampionName': 'game_character_displayname_Darius', 'position': 'TOP', 'items': [{'itemID': 1055, 'count': 1}]},
                    {'team': 'CHAOS', 'championName': 'Fiora', 'rawChampionName': 'game_character_displayname_Fiora', 'position': 'TOP', 'items': []},
                ]

        svc = rs.RankedStatsService(client=_MockClient(), live_stale_ttl=20.0, clock=lambda: now[0])
        try:
            svc.request_live_item_gold(min_interval=0.0)
            for _ in range(50):
                if svc.current_item_gold() is not None and not svc._live_in_flight:
                    break
                time.sleep(0.01)
            self.assertIsNotNone(svc.current_item_gold())

            # 2999 disconnects -> attempts keep advancing _live_fetched_at, NOT _live_success_at
            live_ok[0] = False
            now[0] += 25.0
            self.assertIsNone(svc.current_item_gold())
        finally:
            svc.close()

    def test_r10_live_advisor_complete_line_reader_handles_partial_and_corrupt_lines(self):
        """R10: CompleteLineReader retains unterminated lines until newline and counts/skips corrupt JSON."""
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / 'slots.jsonl'
            log_path.write_bytes(b'{"event":"game_end"}\n{corrupt_json\n{"event":"headliner"')
            reader = la.CompleteLineReader(str(log_path), start_at_end=False)

            first = reader.read_records()
            self.assertEqual(first, [{'event': 'game_end'}])
            self.assertEqual(reader.bad_lines, 1)

            # Complete the previously half-written third line
            with open(log_path, 'ab') as fp:
                fp.write(b',"hero":"Ahri"}\n')
            second = reader.read_records()
            self.assertEqual(second, [{'event': 'headliner', 'hero': 'Ahri'}])
            self.assertEqual(reader.bad_lines, 1)


if __name__ == '__main__':
    unittest.main()
