"""Offline unit tests for strictly read-only local LCU ranked stats queries.

Covers:
  - Read-only loopback & endpoint allowlist enforcement (anti-ban redlines)
  - Queue 420 Solo/Duo anonymity vs Queue 440 Flex non-anonymous teammate queries
  - Loading / InProgress 10-player queries (including Solo/Duo 420)
  - Ranked stats & match history parsing (filtering ranked queues, remakes, KDA, champ WR, streaks)
  - Per-PUUID TTL cache, concurrency cap (2..4), 403/404/429 silent degradation & backoff
"""
from __future__ import annotations

import io
import json
import sys
import threading
import time
import unittest
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.append(str(ROOT / 'src'))

import ranked_stats as rs


PUUID_A = '11111111-1111-1111-1111-111111111111'
PUUID_B = '22222222-2222-2222-2222-222222222222'
PUUID_C = '33333333-3333-3333-3333-333333333333'


class _FakeJsonResponse:
    def __init__(self, payload, status=200):
        self.status = status
        self._stream = io.BytesIO(json.dumps(payload).encode('utf-8'))

    def read(self, *args):
        return self._stream.read(*args)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeOpener:
    def __init__(self, handler):
        self._handler = handler
        self.calls = []
        self.lock = threading.Lock()
        self.active = 0
        self.max_active = 0

    def open(self, req, timeout=1.5):
        with self.lock:
            self.calls.append((req.get_method(), req.full_url))
            self.active += 1
            if self.active > self.max_active:
                self.max_active = self.active
        try:
            return self._handler(req)
        finally:
            with self.lock:
                self.active -= 1


class RankedStatsAntiBanAndLogicTests(unittest.TestCase):
    def test_readonly_url_and_method_allowlist_enforced(self):
        # Allowed read-only local GETs
        for ok_url in (
            f'https://127.0.0.1:54321/lol-ranked/v1/ranked-stats/{PUUID_A}',
            f'https://127.0.0.1:54321/lol-match-history/v1/products/lol/{PUUID_A}/matches?begIndex=0&endIndex=19',
            'https://127.0.0.1:54321/lol-gameflow/v1/session',
            'https://127.0.0.1:54321/lol-champ-select/v1/session',
            'https://127.0.0.1:2999/liveclientdata/playerlist',
        ):
            self.assertEqual(rs.validate_local_readonly_url(ok_url, 'GET'), ok_url)

        # Forbidden write methods
        for bad_method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            with self.assertRaises(ValueError):
                rs.validate_local_readonly_url('https://127.0.0.1:54321/lol-gameflow/v1/session', bad_method)

        # Forbidden hosts, schemes, deanonymization / chat / action endpoints
        for bad_url in (
            'http://127.0.0.1:54321/lol-gameflow/v1/session',
            'https://evil.example.com/lol-gameflow/v1/session',
            'https://riot:secret@127.0.0.1:54321/lol-gameflow/v1/session',
            'https://127.0.0.1:54321/chat/v5/participants/champ-select',
            'https://127.0.0.1:54321/lol-matchmaking/v1/ready-check/accept',
            'https://127.0.0.1:54321/lol-champ-select/v1/session/actions/1',
            'https://127.0.0.1:54321/lol-gameflow/v1/session/../../chat/v5/participants',
            'https://127.0.0.1:54321/lol-ranked/v1/ranked-stats/%2e%2e/%2e%2e/chat/v5/participants',
            'https://127.0.0.1:54321/lol-ranked/v1/ranked-stats/%252e%252e/chat',
            'https://127.0.0.1:54321/lol-ranked/v1/ranked-stats/foo%2fbar',
        ):
            with self.assertRaises(ValueError, msg=bad_url):
                rs.validate_local_readonly_url(bad_url, 'GET')

    def test_solo_duo_champ_select_strictly_anonymous_while_flex_queries_teammates(self):
        opener = _FakeOpener(lambda req: _FakeJsonResponse({}))
        client = rs.LocalRankedClient(
            port_token_fn=lambda: ('55555', 'tok'),
            opener=opener,
            jitter_range=(0.0, 0.0),
        )
        # Queue 420 Solo/Duo: must NOT make any HTTP call!
        solo = client.query_champ_select(
            session={'localPlayerCellId': 0, 'myTeam': [{'cellId': 0, 'puuid': PUUID_A, 'championId': 157}]},
            queue_id=420,
        )
        self.assertTrue(solo['anonymous'])
        self.assertEqual(solo['allies'], [])
        self.assertEqual(opener.calls, [])

        # Queue 440 Flex: queries teammates cleanly!
        def flex_handler(req):
            if '/lol-ranked/v1/ranked-stats/' in req.full_url:
                return _FakeJsonResponse({
                    'queueMap': {
                        'RANKED_FLEX_SR': {'tier': 'EMERALD', 'division': 'II', 'leaguePoints': 48, 'wins': 32, 'losses': 24},
                    }
                })
            if '/lol-match-history/' in req.full_url:
                return _FakeJsonResponse({'games': {'games': []}})
            raise AssertionError(req.full_url)

        opener2 = _FakeOpener(flex_handler)
        client2 = rs.LocalRankedClient(
            port_token_fn=lambda: ('55555', 'tok'),
            opener=opener2,
            jitter_range=(0.0, 0.0),
        )
        flex = client2.query_champ_select(
            session={'localPlayerCellId': 0, 'myTeam': [{'cellId': 0, 'puuid': PUUID_A, 'championId': 157}]},
            queue_id=440,
        )
        self.assertFalse(flex['anonymous'])
        self.assertEqual(len(flex['allies']), 1)
        self.assertEqual(flex['allies'][0]['tierLabel'], '翡翠II 48LP')
        self.assertTrue(all(method == 'GET' for method, _ in opener2.calls))

    def test_dynamic_420_public_teammates_queried_and_hidden_slots_skipped(self):
        def handler(req):
            if '/lol-ranked/v1/ranked-stats/' in req.full_url:
                return _FakeJsonResponse({
                    'queueMap': {
                        'RANKED_SOLO_5x5': {'tier': 'DIAMOND', 'division': 'IV', 'leaguePoints': 33, 'wins': 40, 'losses': 30},
                    }
                })
            if '/lol-match-history/' in req.full_url:
                return _FakeJsonResponse({'games': {'games': []}})
            raise AssertionError(req.full_url)

        # 1. CN Solo 420 with public teammates (and one mixed HIDDEN slot):
        #    anonymous=False, queries ONLY visible slots, ZERO HTTP calls for HIDDEN slot PUUID_C!
        opener_pub = _FakeOpener(handler)
        client_pub = rs.LocalRankedClient(
            port_token_fn=lambda: ('55555', 'tok'),
            opener=opener_pub,
            jitter_range=(0.0, 0.0),
        )
        cn_420_session = {
            'localPlayerCellId': 0,
            'myTeam': [
                {'cellId': 0, 'puuid': PUUID_A, 'championId': 157, 'nameVisibilityType': 'VISIBLE'},
                {'cellId': 1, 'puuid': PUUID_B, 'championId': 64, 'nameVisibilityType': 'VISIBLE'},
                {'cellId': 2, 'puuid': PUUID_C, 'championId': 412, 'nameVisibilityType': 'HIDDEN'},
            ],
        }
        res_pub = client_pub.query_champ_select(session=cn_420_session, queue_id=420)
        self.assertFalse(res_pub['anonymous'])
        self.assertEqual(len(res_pub['allies']), 3)
        self.assertEqual(res_pub['allies'][0]['tierLabel'], '钻石IV 33LP')
        self.assertEqual(res_pub['allies'][1]['tierLabel'], '钻石IV 33LP')
        self.assertEqual(res_pub['allies'][2]['status'], 'hidden')
        self.assertFalse(any(PUUID_C in url for _, url in opener_pub.calls))
        self.assertTrue(any(PUUID_B in url for _, url in opener_pub.calls))

        # 2. All non-self teammates HIDDEN in 420 -> anonymous=True, ZERO HTTP requests!
        opener_anon = _FakeOpener(handler)
        client_anon = rs.LocalRankedClient(
            port_token_fn=lambda: ('55555', 'tok'),
            opener=opener_anon,
            jitter_range=(0.0, 0.0),
        )
        anon_420_session = {
            'localPlayerCellId': 0,
            'myTeam': [
                {'cellId': 0, 'puuid': PUUID_A, 'championId': 157, 'nameVisibilityType': 'VISIBLE'},
                {'cellId': 1, 'puuid': PUUID_B, 'championId': 64, 'nameVisibilityType': 'HIDDEN'},
                {'cellId': 2, 'puuid': '00000000-0000-0000-0000-000000000000', 'summonerId': 0, 'championId': 412},
            ],
        }
        res_anon = client_anon.query_champ_select(session=anon_420_session, queue_id=420)
        self.assertTrue(res_anon['anonymous'])
        self.assertEqual(res_anon['allies'], [])
        self.assertEqual(opener_anon.calls, [])

        # 3. RankedStatsService.request_champ_select respects dynamic anonymous flag for 420!
        class _StubClient:
            def __init__(self):
                self.calls = 0

            def query_champ_select(self, queue_id=None):
                self.calls += 1
                return {
                    'phase': 'champ_select', 'queueId': queue_id, 'anonymous': False,
                    'allies': [{'championId': 64, 'status': 'ok', 'tierLabel': '钻石IV 33LP'}],
                }

        stub = _StubClient()
        svc = rs.RankedStatsService(client=stub)
        try:
            # Explicit anonymous=True -> zero calls!
            snap_anon = svc.request_champ_select(420, ('s1',), anonymous=True, min_interval=0.0)
            self.assertTrue(snap_anon['anonymous'])
            self.assertEqual(stub.calls, 0)

            # Public 420 (anonymous=False) -> triggers query!
            svc.reset()
            svc.request_champ_select(420, ('s2',), anonymous=False, min_interval=0.0)
            time.sleep(0.05)
            self.assertEqual(stub.calls, 1)
            self.assertFalse(svc.current()['anonymous'])
            self.assertEqual(len(svc.current()['allies']), 1)
        finally:
            svc.close()

    def test_match_history_filters_ranked_remakes_and_computes_kda_champ_wr_and_streak(self):
        raw_history = {
            'games': {
                'games': [
                    # Ranked 420 win #1 (newest) on Yasuo (157)
                    {'queueId': 420, 'gameCreation': 5000, 'gameDuration': 1800,
                     'participants': [{'championId': 157, 'stats': {'win': True, 'kills': 10, 'deaths': 2, 'assists': 6}}]},
                    # Remake (<240s) -> MUST be ignored!
                    {'queueId': 420, 'gameCreation': 4500, 'gameDuration': 185,
                     'participants': [{'championId': 157, 'stats': {'win': False, 'kills': 0, 'deaths': 0, 'assists': 0}}]},
                    # ARAM (450) -> MUST be ignored!
                    {'queueId': 450, 'gameCreation': 4200, 'gameDuration': 1100,
                     'participants': [{'championId': 157, 'stats': {'win': False, 'kills': 1, 'deaths': 9, 'assists': 2}}]},
                    # Ranked 440 win #2 on Yasuo (157)
                    {'queueId': 440, 'gameCreation': 4000, 'gameDuration': 1700,
                     'participants': [{'championId': 157, 'stats': {'win': True, 'kills': 8, 'deaths': 4, 'assists': 8}}]},
                    # Ranked 420 win #3 on Yone (777)
                    {'queueId': 420, 'gameCreation': 3000, 'gameDuration': 1600,
                     'participants': [{'championId': 777, 'stats': {'win': True, 'kills': 6, 'deaths': 2, 'assists': 6}}]},
                    # Ranked 420 loss #4 on Yasuo (157) -> breaks streak at 3 wins
                    {'queueId': 420, 'gameCreation': 2000, 'gameDuration': 1900,
                     'participants': [{'championId': 157, 'stats': {'win': False, 'kills': 4, 'deaths': 4, 'assists': 4}}]},
                ]
            }
        }
        summary = rs.parse_match_history_response(raw_history, PUUID_A, champion_id=157)
        self.assertEqual(summary['recentGames'], 4)
        self.assertEqual(summary['recentWins'], 3)
        self.assertAlmostEqual(summary['recentWinRate'], 0.75, places=4)
        # Total K=28, D=12, A=24 -> KDA = (28+24)/12 = 4.33
        self.assertAlmostEqual(summary['kda'], 4.33, places=2)
        # Yasuo (157): 3 games, 2 wins -> 66.67%
        self.assertEqual(summary['champGames'], 3)
        self.assertEqual(summary['champWins'], 2)
        self.assertAlmostEqual(summary['champWinRate'], 2 / 3, places=4)
        self.assertEqual(summary['streakKind'], 'win')
        self.assertEqual(summary['streakCount'], 3)
        self.assertEqual(summary['streakTag'], '3连胜')

    def test_ttl_cache_concurrency_cap_and_403_404_429_degradation(self):
        now = [100.0]

        def handler(req):
            if PUUID_A in req.full_url:
                time.sleep(0.02)
                if '/lol-ranked/' in req.full_url:
                    return _FakeJsonResponse({
                        'queueMap': {'RANKED_SOLO_5x5': {'tier': 'DIAMOND', 'division': 'IV', 'leaguePoints': 12, 'wins': 50, 'losses': 40}}
                    })
                return _FakeJsonResponse({'games': {'games': [
                    {'queueId': 420, 'gameCreation': 1000, 'gameDuration': 1500,
                     'participants': [{'championId': 157, 'stats': {'win': True, 'kills': 9, 'deaths': 3, 'assists': 6}}]},
                ]}})
            if PUUID_B in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 403, 'Forbidden', {}, None)
            if PUUID_C in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 429, 'Too Many Requests', {}, None)
            # Other synthetic PUUIDs for concurrency test
            time.sleep(0.02)
            if '/lol-ranked/' in req.full_url:
                return _FakeJsonResponse({'queueMap': {'RANKED_SOLO_5x5': {'tier': 'GOLD', 'division': 'I', 'leaguePoints': 5, 'wins': 10, 'losses': 10}}})
            return _FakeJsonResponse({'games': {'games': []}})

        opener = _FakeOpener(handler)
        client = rs.LocalRankedClient(
            port_token_fn=lambda: ('55555', 'tok'),
            opener=opener,
            max_workers=3,
            success_ttl=600.0,
            negative_ttl=300.0,
            jitter_range=(0.0, 0.0),
            clock=lambda: now[0],
            sleep=lambda _: None,
        )

        # 1. Query PUUID_A, then re-query with a different championId -> hits TTL cache, 0 extra requests!
        first = client.query_player(puuid=PUUID_A, champion_id=157, queue_id=420)
        self.assertEqual(first['status'], 'ok')
        self.assertEqual(first['champGames'], 1)
        calls_after_first = len(opener.calls)
        second = client.query_player(puuid=PUUID_A, champion_id=777, queue_id=420)
        self.assertEqual(len(opener.calls), calls_after_first)
        self.assertEqual(second['champGames'], 0)

        # 2. 403 Forbidden -> silent degradation to '隐藏/暂无' and negative TTL cached (no retry storm).
        hidden = client.query_player(puuid=PUUID_B, champion_id=157, queue_id=420)
        self.assertEqual(hidden['status'], 'hidden')
        self.assertEqual(hidden['tierLabel'], '隐藏/暂无')
        calls_after_403 = len(opener.calls)
        hidden_again = client.query_player(puuid=PUUID_B, champion_id=157, queue_id=420)
        self.assertEqual(hidden_again['status'], 'hidden')
        self.assertEqual(len(opener.calls), calls_after_403)

        # 3. 10-player batch in Loading/InProgress (Solo 420) respects concurrency cap <= 3!
        gameflow = {
            'phase': 'GameStart',
            'gameData': {
                'queue': {'id': 420, 'type': 'RANKED_SOLO_5x5', 'gameMode': 'CLASSIC'},
                'teamOne': [{'puuid': f'aaaa0000-0000-0000-0000-00000000000{i}', 'championId': 10 + i} for i in range(5)],
                'teamTwo': [{'puuid': f'bbbb0000-0000-0000-0000-00000000000{i}', 'championId': 20 + i} for i in range(5)],
            },
        }
        match_res = client.query_match(gameflow_session=gameflow, live_playerlist=[], self_champion_id=10)
        self.assertEqual(len(match_res['teamOne']), 5)
        self.assertEqual(len(match_res['teamTwo']), 5)
        self.assertLessEqual(opener.max_active, 3)

        # 4. 429 triggers backoff window -> subsequent requests degrade immediately without hitting opener.
        throttled = client.query_player(puuid=PUUID_C, champion_id=157, queue_id=420)
        self.assertEqual(throttled['status'], 'hidden')
        calls_after_429 = len(opener.calls)
        next_call = client.query_player(puuid='99999999-9999-9999-9999-999999999999', champion_id=157, queue_id=420)
        self.assertEqual(next_call['status'], 'hidden')
        self.assertEqual(len(opener.calls), calls_after_429)

    def test_m2_extract_participant_direct_puuid_and_no_wrong_fallback(self):
        game_multi = {
            'queueId': 420,
            'gameCreation': 6000,
            'gameDuration': 1500,
            'participants': [
                {'puuid': PUUID_B, 'championId': 64, 'stats': {'win': False, 'kills': 0, 'deaths': 10, 'assists': 0}},
                {'puuid': PUUID_A, 'championId': 157, 'stats': {'win': True, 'kills': 12, 'deaths': 2, 'assists': 8}},
            ],
        }
        summary = rs.parse_match_history_response({'games': {'games': [game_multi]}}, PUUID_A, champion_id=157)
        self.assertEqual(summary['recentGames'], 1)
        self.assertEqual(summary['recentWins'], 1)

        # When PUUID_C is absent from a 2-participant game, must NOT fall back to participants[0]!
        summary_missing = rs.parse_match_history_response({'games': {'games': [game_multi]}}, PUUID_C, champion_id=64)
        self.assertEqual(summary_missing['recentGames'], 0)

    def test_b3_service_retries_empty_roster_instead_of_locking_forever(self):
        class _FlakyClient:
            def __init__(self):
                self.match_calls = 0
                self.cs_calls = 0

            def query_match(self, self_champion_id=None):
                self.match_calls += 1
                if self.match_calls == 1:
                    return {'phase': 'match', 'queueId': 420, 'isRanked': True, 'teamOne': [], 'teamTwo': [], 'byChampionId': {}}
                return {
                    'phase': 'match', 'queueId': 420, 'isRanked': True,
                    'teamOne': [{'championId': 157, 'status': 'ok', 'tierLabel': '翡翠II 10LP'}],
                    'teamTwo': [], 'byChampionId': {},
                }

            def query_champ_select(self, queue_id=None):
                self.cs_calls += 1
                if self.cs_calls == 1:
                    return {'phase': 'champ_select', 'queueId': 440, 'anonymous': False, 'allies': []}
                return {
                    'phase': 'champ_select', 'queueId': 440, 'anonymous': False,
                    'allies': [{'championId': 157, 'status': 'ok', 'tierLabel': '黄金I 50LP'}],
                }

        flaky = _FlakyClient()
        svc = rs.RankedStatsService(client=flaky)
        try:
            # 1. Match: first call returns empty -> must NOT lock _active_key, second call retries and succeeds!
            svc.request_match(('match', 1), min_interval=0.0)
            time.sleep(0.05)
            self.assertIsNone(svc.current())
            svc.request_match(('match', 1), min_interval=0.0)
            time.sleep(0.05)
            self.assertEqual(flaky.match_calls, 2)
            self.assertEqual(len(svc.current()['teamOne']), 1)

            # 2. Flex ChampSelect: first call returns empty allies -> retries and succeeds!
            svc.reset()
            svc.request_champ_select(440, ('cs', 1), min_interval=0.0)
            time.sleep(0.05)
            self.assertIsNone(svc.current())
            svc.request_champ_select(440, ('cs', 1), min_interval=0.0)
            time.sleep(0.05)
            self.assertEqual(flaky.cs_calls, 2)
            self.assertEqual(len(svc.current()['allies']), 1)
        finally:
            svc.close()

    def test_i4_credentials_serialized_and_rediscovered_on_refused_or_401(self):
        now = [100.0]
        cred_lock_check = threading.Lock()
        cred_active = [0]
        cred_max_active = [0]
        port_state = [('11111', 'old-tok')]
        force_calls = []

        def fake_creds(force=False):
            with cred_lock_check:
                cred_active[0] += 1
                cred_max_active[0] = max(cred_max_active[0], cred_active[0])
            try:
                time.sleep(0.01)
                if force:
                    force_calls.append(now[0])
                    port_state[0] = ('22222', 'new-tok')
                return port_state[0]
            finally:
                with cred_lock_check:
                    cred_active[0] -= 1

        def handler(req):
            if ':11111/' in req.full_url:
                raise ConnectionRefusedError(10061, 'Connection refused')
            if '/lol-ranked/' in req.full_url:
                return _FakeJsonResponse({'queueMap': {'RANKED_SOLO_5x5': {'tier': 'PLATINUM', 'division': 'I', 'leaguePoints': 80, 'wins': 20, 'losses': 15}}})
            return _FakeJsonResponse({'games': {'games': []}})

        opener = _FakeOpener(handler)
        client = rs.LocalRankedClient(
            port_token_fn=fake_creds,
            opener=opener,
            max_workers=3,
            jitter_range=(0.0, 0.0),
            clock=lambda: now[0],
            sleep=lambda _: None,
        )
        res = client.query_player(puuid=PUUID_A, champion_id=157, queue_id=420)
        self.assertEqual(res['status'], 'ok')
        self.assertEqual(res['tierLabel'], '铂金I 80LP')
        self.assertEqual(len(force_calls), 1)
        self.assertEqual(cred_max_active[0], 1)

        # HTTP 401 after another restart also rediscovers once cooldown passes.
        now[0] += 10.0
        port_state[0] = ('33333', 'expired-tok')

        def handler_401(req):
            if ':33333/' in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 401, 'Unauthorized', {}, None)
            if '/lol-ranked/' in req.full_url:
                return _FakeJsonResponse({'queueMap': {'RANKED_SOLO_5x5': {'tier': 'EMERALD', 'division': 'III', 'leaguePoints': 22, 'wins': 15, 'losses': 10}}})
            return _FakeJsonResponse({'games': {'games': []}})

        client._opener = _FakeOpener(handler_401)
        res2 = client.query_player(puuid=PUUID_B, champion_id=157, queue_id=420)
        self.assertEqual(res2['status'], 'ok')
        self.assertEqual(res2['tierLabel'], '翡翠III 22LP')
        self.assertEqual(len(force_calls), 2)


class RankedLoadingNativeUiTests(unittest.TestCase):
    def _sample_team(self):
        return [
            {
                'status': 'ok',
                'championId': 122,
                'position': 'top',
                'tierLabel': '翡翠I 64LP',
                'primaryRank': {'tier': 'EMERALD', 'division': 'I', 'lp': 64, 'games': 72, 'winRate': 0.57},
                'kda': 3.6,
                'streakTag': '3连胜',
            },
            {
                'status': 'ok',
                'championId': 64,
                'position': 'jungle',
                'tierLabel': '钻石IV 18LP',
                'primaryRank': {'tier': 'DIAMOND', 'division': 'IV', 'lp': 18, 'games': 88, 'winRate': 0.54},
                'kda': 4.1,
                'streakTag': '',
            },
            {
                'status': 'ok',
                'championId': 157,
                'position': 'middle',
                'tierLabel': '大师 124LP',
                'primaryRank': {'tier': 'MASTER', 'division': '', 'lp': 124, 'games': 110, 'winRate': 0.59},
                'kda': 4.5,
                'streakTag': '4连胜',
                'isSelf': True,
            },
            {
                'status': 'ok',
                'championId': 222,
                'position': 'bottom',
                'tierLabel': '铂金II 52LP',
                'primaryRank': {'tier': 'PLATINUM', 'division': 'II', 'lp': 52, 'games': 64, 'winRate': 0.45},
                'kda': 2.4,
                'streakTag': '3连败',
            },
            {
                'status': 'hidden',
                'championId': 412,
                'position': 'utility',
                'tierLabel': '隐藏/暂无',
            },
        ]

    def test_loading_geometry_matches_native_loading_card_readings(self):
        """Ranked loading anchor coordinates match loading_card_readings.py pixel-for-pixel."""
        import ast
        import ranked_stats_views as rv

        src = (ROOT / 'src' / 'loading_card_readings.py').read_text(encoding='utf-8')
        tree = ast.parse(src)
        consts = {}
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                name = node.targets[0].id
                if name in ('CENTERS', 'ROW_TOPS', 'READOUT_OFFSET', 'READOUT_HEIGHT'):
                    consts[name] = ast.literal_eval(node.value)
        self.assertEqual(rv.LOAD_CENTERS, consts['CENTERS'])
        self.assertEqual(rv.LOAD_ROW_TOPS, consts['ROW_TOPS'])
        self.assertEqual(rv.LOAD_READOUT_OFFSET, consts['READOUT_OFFSET'])
        self.assertEqual(rv.LOAD_READOUT_HEIGHT, consts['READOUT_HEIGHT'])

        for width, height in ((1280, 720), (1920, 1080), (2560, 1440), (3840, 2160), (2560, 1080)):
            scale, centers, tops = rv.loading_card_positions(width, height)
            ref_scale = min(width / 3840, height / 2160)
            ref_left = (width - 3840 * ref_scale) / 2
            ref_top = (height - 2160 * ref_scale) / 2
            self.assertAlmostEqual(scale, ref_scale, places=9)
            self.assertEqual(centers, [round(ref_left + x * ref_scale) for x in consts['CENTERS']])
            self.assertEqual(tops, [round(ref_top + y * ref_scale) for y in consts['ROW_TOPS']])

    def test_loading_formatting_compact_tier_subline_and_hidden_degradation(self):
        import ranked_stats_views as rv

        team = self._sample_team()
        self.assertEqual(rv.format_loading_tier(team[0]), '翡翠I 64')
        self.assertEqual(rv.format_loading_tier(team[1]), '钻石IV 18')
        self.assertEqual(rv.format_loading_tier(team[2]), '大师 124')
        self.assertEqual(rv.format_loading_tier(team[4]), '隐藏/暂无')
        # Fallback when only tierLabel is provided
        self.assertEqual(rv.format_loading_tier({'status': 'ok', 'tierLabel': '黄金II 30LP'}), '黄金II 30')
        self.assertEqual(rv.format_loading_tier({'status': 'ok', 'tierLabel': '未定级'}), '未定级')

        self.assertEqual(''.join(t for t, _ in rv.format_loading_subline_parts(team[0])), '57% · 3连胜')
        self.assertEqual(''.join(t for t, _ in rv.format_loading_subline_parts(team[1])), '54% · 4.1KDA')
        self.assertEqual(''.join(t for t, _ in rv.format_loading_subline_parts(team[3])), '45% · 3连败')
        self.assertEqual(rv.format_loading_subline_parts(team[4]), [])

    def test_loading_above_name_band_multi_resolution_anti_collision_and_badges(self):
        """v13 above-name translucent band clears runes, names, faces & borders across 6 aspect ratios."""
        from unittest.mock import patch
        import numpy as np
        import ranked_preview as rp
        import ranked_stats_views as rv

        snap = rp.build_preview_loading_snapshot()
        resolutions = (
            (1280, 720),
            (1600, 900),
            (1920, 1080),
            (2560, 1440),
            (2560, 1080),  # 21:9 ultrawide centered
            (1920, 1200),  # 16:10 centered
        )
        for width, height in resolutions:
            for side, team in enumerate((snap['teamOne'], snap['teamTwo'])):
                with self.subTest(resolution=(width, height), side=side):
                    slots = rv.loading_slot_rects(width, height, side)
                    self.assertEqual(len(slots), 5)
                    rendered = rv.render_loading_ranked_row(team, width, height, side)
                    self.assertIsNotNone(rendered)
                    img, (ax, ay) = rendered
                    self.assertGreaterEqual(ax, 0)
                    self.assertLessEqual(ax + img.width, width)
                    self.assertGreaterEqual(ay, 0)
                    self.assertLessEqual(ay + img.height, height)

                    rgba = np.asarray(img)
                    alpha = rgba[:, :, 3]

                    # Verify horizontal centering symmetry for 16:9, 21:9 ultrawide, and 16:10
                    scale = min(width / 3840.0, height / 2160.0)
                    left_origin = (width - 3840.0 * scale) / 2.0
                    expected_mid_x = left_origin + ((rv.LOAD_CENTERS[0] + rv.LOAD_CENTERS[-1]) / 2.0) * scale
                    mid_band_x = (slots[0]['band'][0] + slots[4]['band'][2]) / 2.0
                    self.assertLessEqual(abs(mid_band_x - expected_mid_x), 1.0)

                    # Verify every slot's band geometry & inter-card transparency
                    for idx, s in enumerate(slots):
                        cl, ct, cr, cb = s['card']
                        bl, bt, br, bb = s['band']
                        hl, ht, hr, hb = s['hiddenBand']
                        card_w = cr - cl
                        card_h = cb - ct

                        # Inset 4%~6% inside card metal borders (never touching left/right border lines)
                        inset_l = (bl - cl) / card_w
                        inset_r = (cr - br) / card_w
                        self.assertGreaterEqual(inset_l, 0.04)
                        self.assertLessEqual(inset_l, 0.065)
                        self.assertGreaterEqual(inset_r, 0.04)
                        self.assertLessEqual(inset_r, 0.065)

                        # Vertical 58%~70% interval: strictly below 55% splash face, strictly above 72% name & 79% runes
                        top_ratio = (bt - ct) / card_h
                        bot_ratio = (bb - ct) / card_h
                        self.assertGreaterEqual(top_ratio, 0.57)
                        self.assertLessEqual(bot_ratio, 0.71)
                        self.assertLess(bb, s['champNameTop'])
                        self.assertLess(bb, s['runeBarTop'])

                        # Hidden band is sleeker than full band and flush to the exact same 70% bottom baseline
                        self.assertEqual(hb, bb)
                        self.assertGreater(ht, bt)
                        self.assertEqual((hl, hr), (bl, br))

                        # No overlap between adjacent slots; inter-card gap must remain 100% transparent!
                        if idx > 0:
                            prev_br = slots[idx - 1]['band'][2]
                            self.assertGreater(bl, prev_br + 4)
                            gap_l = max(0, prev_br - ax + 1)
                            gap_r = min(img.width, bl - ax - 1)
                            if gap_r > gap_l:
                                self.assertEqual(int(alpha[:, gap_l:gap_r].max()), 0)

                        # Verify actual rendered pixels stay strictly inside each card's band (or sleek hidden band)
                        lx0 = max(0, bl - ax)
                        lx1 = min(img.width, br - ax)
                        cell_alpha = alpha[:, lx0:lx1]
                        self.assertTrue(cell_alpha.any(), f'slot {idx} should render visible pixels')
                        if team[idx].get('status') != 'ok':
                            # Upper empty region above hidden single-line bar stays transparent
                            hidden_top_rel = ht - ay
                            if hidden_top_rel > 2:
                                self.assertEqual(int(cell_alpha[:hidden_top_rel - 1, :].max()), 0)
                        else:
                            # Translucent glass backdrop (semi-transparent, not solid opaque 255)
                            center_alpha = int(cell_alpha[cell_alpha.shape[0] // 2, cell_alpha.shape[1] // 2])
                            self.assertGreaterEqual(center_alpha, 180)
                            self.assertLessEqual(center_alpha, 240)

        # Verify all required micro-badges, premade, 近25场, 隐藏/暂无 render at 1080p with ZERO fake 100%!
        drawn_texts: list[str] = []
        orig_draw = rv.hx.draw_mixed_text

        def _spy_draw(draw, x, cy, text, *args, **kwargs):
            drawn_texts.append(text)
            return orig_draw(draw, x, cy, text, *args, **kwargs)

        fake100_player = {
            'championId': 122, 'position': 'top', 'status': 'ok', 'isSelf': False,
            'tierLabel': '铂金II 41LP',
            'primaryRank': {
                'tier': 'PLATINUM', 'division': 'II', 'lp': 41,
                'wins': 45, 'losses': 0, 'lossesKnown': False, 'games': 0, 'winRate': None,
            },
            'recentGames': 0, 'recentWinRate': None, 'kda': None,
        }
        with patch.object(rv.hx, 'draw_mixed_text', side_effect=_spy_draw):
            rv.render_loading_ranked_row(snap['teamOne'], 1920, 1080, 0)
            rv.render_loading_ranked_row(snap['teamTwo'], 1920, 1080, 1)
            rv.render_loading_ranked_row([fake100_player], 1920, 1080, 0)

        for expected in ('双排', '补(辅)', '补位', '红温', '核心', '绝活', '首秀', '近25场', '隐藏/暂无'):
            self.assertIn(expected, drawn_texts, f'Missing expected loading label: {expected}')
        self.assertFalse(any('100%' in t for t in drawn_texts), f'Unexpected fake 100% in {drawn_texts}')

    def test_p12_p15_p16_p25_rediscover_status0_nocache_backoff_and_puuid_strip(self):
        import io
        import json as _json
        import urllib.error
        import ranked_stats as rs

        # P2-5: whitespace-padded zero PUUID must be rejected
        self.assertFalse(rs.is_valid_puuid('  00000000-0000-0000-0000-000000000000  '))
        self.assertTrue(rs.is_valid_puuid('  11111111-2222-3333-4444-555555555555  '))

        class _Resp:
            def __init__(self, status, payload):
                self.status = status
                self._raw = _json.dumps(payload).encode('utf-8')
            def read(self, n=-1):
                return self._raw
            def __enter__(self): return self
            def __exit__(self, *a): return False

        class _SeqOpener:
            def __init__(self, items, log=None):
                self._items = list(items)
                self._log = log
            def open(self, req, timeout=None):
                if self._log is not None:
                    self._log.append(req.full_url)
                nxt = self._items.pop(0)
                if isinstance(nxt, BaseException):
                    raise nxt
                st, body = nxt
                if st >= 400:
                    raise urllib.error.HTTPError(req.full_url, st, f'HTTP {st}', {}, io.BytesIO(b''))
                if st == 0:
                    raise urllib.error.URLError(TimeoutError('transient'))
                return _Resp(st, body)

        # P1-2 / P2-2: HTTP 403 (CN privacy hidden) must NOT trigger _rediscover_credentials;
        # only HTTP 401 and 2 consecutive TimeoutErrors trigger throttled _rediscover_credentials.
        now = [100.0]
        rediscovers = []
        creds = [('12345', 'old-tok')]

        def port_token_fn(force=False):
            if force:
                rediscovers.append(now[0])
                creds[0] = (str(54321 + len(rediscovers)), f'new-tok-{len(rediscovers)}')
            return creds[0]

        cli = rs.LocalRankedClient(
            port_token_fn=port_token_fn,
            opener=_SeqOpener([
                (403, None),
                (401, None),
                (200, {'ok': 1}),
                TimeoutError('t1'),
                TimeoutError('t2'),
                (200, {'ok': 2}),
            ]),
            clock=lambda: now[0],
            sleep=lambda s: None,
            jitter_range=(0.0, 0.0),
        )
        st403, body403 = cli._local_get_json('/lol-ranked/v1/ranked-stats/private-puuid')
        self.assertEqual((st403, body403), (403, None))
        self.assertEqual(len(rediscovers), 0)

        st, body = cli._local_get_json('/lol-summoner/v1/current-summoner')
        self.assertEqual((st, body), (200, {'ok': 1}))
        self.assertEqual(len(rediscovers), 1)

        # Advance past 5s rediscovery interval; 1st timeout does not rediscover, 2nd triggers rediscover!
        now[0] += 6.0
        st1, _ = cli._local_get_json('/lol-summoner/v1/current-summoner')
        self.assertEqual(st1, 0)
        self.assertEqual(len(rediscovers), 1)
        st2, body2 = cli._local_get_json('/lol-summoner/v1/current-summoner')
        self.assertEqual((st2, body2), (200, {'ok': 2}))
        self.assertEqual(len(rediscovers), 2)

        # P1-5: status==0 must NOT be negative-cached for 300s; 429 cached 30s; 403 cached 300s
        now2 = [200.0]
        calls = []
        cli2 = rs.LocalRankedClient(
            port_token_fn=lambda force=False: ('12345', 'tok'),
            opener=_SeqOpener([
                (0, None),
                (0, None),
                (200, {'queueMap': {'RANKED_SOLO_5x5': {'tier': 'GOLD', 'division': 'II', 'leaguePoints': 40, 'wins': 10, 'losses': 8}}}),
                (200, {'games': {'games': []}}),
                (429, None),
                (403, None),
            ], log=calls),
            clock=lambda: now2[0],
            sleep=lambda s: None,
            jitter_range=(0.0, 0.0),
            negative_ttl=300.0,
        )
        p_ok = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
        p_429 = 'bbbbbbbb-bbbb-cccc-dddd-eeeeeeeeeeee'
        p_403 = 'cccccccc-bbbb-cccc-dddd-eeeeeeeeeeee'

        # First call returns status=0 (transient error) -> NOT negative-cached -> immediate retry succeeds!
        r0 = cli2.query_player(puuid=p_ok)
        self.assertEqual(r0['status'], 'hidden')
        r1 = cli2.query_player(puuid=p_ok)
        self.assertEqual(r1['status'], 'ok')

        # 429 triggers in_backoff() and short 30s negative cache (not 300s)
        r429 = cli2.query_player(puuid=p_429)
        self.assertEqual(r429['status'], 'hidden')
        self.assertTrue(cli2.in_backoff())
        now2[0] += 10.0  # past backoff (5s) but within 30s negative cache
        before = len(calls)
        self.assertEqual(cli2.query_player(puuid=p_429)['status'], 'hidden')
        self.assertEqual(len(calls), before)

        # 403 uses full 300s negative cache
        now2[0] += 35.0
        r403 = cli2.query_player(puuid=p_403)
        self.assertEqual(r403['status'], 'hidden')
        now2[0] += 60.0
        before403 = len(calls)
        self.assertEqual(cli2.query_player(puuid=p_403)['status'], 'hidden')
        self.assertEqual(len(calls), before403)

        # P1-6: fetch_game_detail_with_status & fetch_game_timeline_with_status expose exact status codes
        cli3 = rs.LocalRankedClient(
            port_token_fn=lambda force=False: ('12345', 'tok'),
            opener=_SeqOpener([(404, None), (200, {'frames': []}), (429, None)]),
            clock=lambda: now2[0],
            sleep=lambda s: None,
            jitter_range=(0.0, 0.0),
        )
        self.assertEqual(cli3.fetch_game_timeline_with_status(1), (404, None))
        self.assertEqual(cli3.fetch_game_timeline_with_status(2), (200, {'frames': []}))
        self.assertEqual(cli3.fetch_game_timeline_with_status(3), (429, None))
        self.assertTrue(cli3.in_backoff())


class RankedPremadeAndArchetypeTests(unittest.TestCase):
    @staticmethod
    def _make_game(
        game_id: int,
        *,
        team_id: int = 100,
        champion_id: int = 122,
        win: bool = True,
        queue_id: int = 420,
        duration: int = 1800,
        lane: str | None = 'TOP',
        role: str | None = 'SOLO',
        team_position: str | None = None,
        early_surrender: bool = False,
        creation: int | None = None,
    ) -> dict:
        part: dict = {
            'teamId': team_id,
            'championId': champion_id,
            'stats': {
                'win': win,
                'kills': 8 if win else 2,
                'deaths': 2 if win else 6,
                'assists': 6 if win else 3,
                'gameEndedInEarlySurrender': early_surrender,
            },
        }
        if team_position is not None:
            part['teamPosition'] = team_position
        if lane is not None or role is not None:
            part['timeline'] = {'lane': lane or 'NONE', 'role': role or 'NONE'}
        return {
            'gameId': game_id,
            'queueId': queue_id,
            'gameCreation': creation if creation is not None else game_id * 1000,
            'gameDuration': duration,
            'participants': [part],
        }

    def test_match_history_extracts_same_team_games_roles_and_filters_remakes_under_300s(self):
        raw = {
            'games': {
                'games': [
                    # Valid ranked TOP
                    self._make_game(1001, team_id=100, champion_id=122, duration=1800, lane='TOP', role='SOLO'),
                    # Remake 295s (< 300s) -> must NOT enter recentSameTeamGames
                    self._make_game(1002, team_id=100, champion_id=122, duration=295, lane='TOP', role='SOLO'),
                    # Early surrender -> must NOT enter recentSameTeamGames or ranked stats
                    self._make_game(1003, team_id=100, champion_id=122, duration=900, early_surrender=True),
                    # Valid ranked BOTTOM DUO_CARRY -> bottom
                    self._make_game(1004, team_id=200, champion_id=222, duration=1700, lane='BOTTOM', role='DUO_CARRY'),
                    # Valid ranked BOTTOM DUO_SUPPORT -> utility
                    self._make_game(1005, team_id=200, champion_id=412, duration=1600, lane='BOTTOM', role='DUO_SUPPORT'),
                    # Ambiguous BOTTOM DUO -> role stays unknown (None), never miscounted as ADC or Support
                    self._make_game(1006, team_id=100, champion_id=222, duration=1500, lane='BOTTOM', role='DUO'),
                    # Modern teamPosition field overrides ambiguous timeline
                    self._make_game(1007, team_id=100, champion_id=64, duration=1500, lane='NONE', role='NONE', team_position='JUNGLE'),
                    # Valid ARAM game -> contributes to same-team games for premade detection, not ranked stats
                    self._make_game(1008, team_id=100, champion_id=157, queue_id=450, duration=1200, lane='NONE', role='NONE'),
                ]
            }
        }
        summary = rs.parse_match_history_response(raw, PUUID_A, champion_id=122)
        same_team = dict(summary['recentSameTeamGames'])
        self.assertIn(1001, same_team)
        self.assertEqual(same_team[1001], 100)
        self.assertNotIn(1002, same_team)  # < 300s remake ignored
        self.assertNotIn(1003, same_team)  # early surrender ignored
        self.assertEqual(same_team[1004], 200)
        self.assertEqual(same_team[1005], 200)
        self.assertEqual(same_team[1008], 100)
        self.assertEqual(summary['recentRoleCounts'], {'top': 2, 'bottom': 1, 'utility': 1, 'jungle': 1})
        self.assertEqual(summary['recentChampCounts'][122], 2)

    def test_detect_team_premades_rules_thresholds_queues_and_multigroup(self):
        # 1. Opposite teams in same gameId must NEVER count as premade; same team >= 2 counts as 双排
        team_basic = [
            {'status': 'ok', 'primaryRank': {'tier': 'EMERALD'}, 'recentSameTeamGames': ((1, 100), (2, 100), (3, 100))},
            {'status': 'ok', 'primaryRank': {'tier': 'DIAMOND'}, 'recentSameTeamGames': ((1, 100), (2, 100))},
            # Played in games 1 & 2 on OPPOSITE team (200) -> NOT premade with 0/1!
            {'status': 'ok', 'primaryRank': {'tier': 'EMERALD'}, 'recentSameTeamGames': ((1, 200), (2, 200))},
            # Second distinct duo pair on same team (group 2)
            {'status': 'ok', 'primaryRank': {'tier': 'PLATINUM'}, 'recentSameTeamGames': ((9, 200), (10, 100))},
            {'status': 'ok', 'primaryRank': {'tier': 'GOLD'}, 'recentSameTeamGames': ((9, 200), (10, 100))},
        ]
        res = rs.detect_team_premades(team_basic, queue_id=420)
        self.assertEqual(set(res.keys()), {0, 1, 3, 4})
        self.assertEqual(res[0]['groupId'], 1)
        self.assertEqual(res[1]['groupId'], 1)
        self.assertEqual(res[0]['label'], '双排')
        self.assertEqual(res[3]['groupId'], 2)
        self.assertEqual(res[4]['groupId'], 2)
        self.assertEqual(res[3]['label'], '双排')
        self.assertNotIn(2, res)

        # 2. Apex tier (Master+) raises threshold to >= 3 shared same-team games
        team_apex_2 = [
            {'status': 'ok', 'primaryRank': {'tier': 'MASTER'}, 'recentSameTeamGames': ((1, 100), (2, 100))},
            {'status': 'ok', 'primaryRank': {'tier': 'DIAMOND'}, 'recentSameTeamGames': ((1, 100), (2, 100))},
        ]
        self.assertEqual(rs.detect_team_premades(team_apex_2, queue_id=420), {})

        team_apex_3 = [
            {'status': 'ok', 'primaryRank': {'tier': 'GRANDMASTER'}, 'recentSameTeamGames': ((1, 100), (2, 100), (3, 200))},
            {'status': 'ok', 'primaryRank': {'tier': 'DIAMOND'}, 'recentSameTeamGames': ((1, 100), (2, 100), (3, 200))},
        ]
        apex_res = rs.detect_team_premades(team_apex_3, queue_id=420)
        self.assertEqual(set(apex_res.keys()), {0, 1})
        self.assertEqual(apex_res[0]['label'], '双排')

        # 3. Queue 420 caps coincidental 3-node connected component to highest-overlap disjoint pair
        team_chain = [
            # 0-1 share 2 games; 1-2 share 4 games -> 420 must pair (1, 2) only and NOT emit 3黑!
            {'status': 'ok', 'primaryRank': {'tier': 'EMERALD'}, 'recentSameTeamGames': ((1, 100), (2, 100))},
            {'status': 'ok', 'primaryRank': {'tier': 'EMERALD'}, 'recentSameTeamGames': ((1, 100), (2, 100), (3, 100), (4, 100), (5, 100), (6, 100))},
            {'status': 'ok', 'primaryRank': {'tier': 'EMERALD'}, 'recentSameTeamGames': ((3, 100), (4, 100), (5, 100), (6, 100))},
        ]
        solo_cap = rs.detect_team_premades(team_chain, queue_id=420)
        self.assertEqual(set(solo_cap.keys()), {1, 2})
        self.assertEqual(solo_cap[1]['label'], '双排')
        self.assertEqual(solo_cap[2]['size'], 2)

        # 4. Queue 440 Flex: 3黑, 车队 (4 visible + 1 privacy hidden), and 5黑
        flex_3 = rs.detect_team_premades(team_chain, queue_id=440)
        self.assertEqual(set(flex_3.keys()), {0, 1, 2})
        self.assertTrue(all(v['label'] == '3黑' and v['size'] == 3 for v in flex_3.values()))

        shared_5 = ((11, 100), (12, 200))
        flex_4_plus_hidden = [
            {'status': 'ok', 'primaryRank': {'tier': 'GOLD'}, 'recentSameTeamGames': shared_5},
            {'status': 'ok', 'primaryRank': {'tier': 'GOLD'}, 'recentSameTeamGames': shared_5},
            {'status': 'ok', 'primaryRank': {'tier': 'GOLD'}, 'recentSameTeamGames': shared_5},
            {'status': 'ok', 'primaryRank': {'tier': 'GOLD'}, 'recentSameTeamGames': shared_5},
            {'status': 'hidden', 'recentSameTeamGames': shared_5},  # hidden must NEVER be linked
        ]
        res_4 = rs.detect_team_premades(flex_4_plus_hidden, queue_id=440)
        self.assertEqual(set(res_4.keys()), {0, 1, 2, 3})
        self.assertNotIn(4, res_4)
        self.assertTrue(all(v['label'] == '车队' for v in res_4.values()))

        flex_5 = [
            {'status': 'ok', 'primaryRank': {'tier': 'GOLD'}, 'recentSameTeamGames': shared_5}
            for _ in range(5)
        ]
        res_5 = rs.detect_team_premades(flex_5, queue_id=440)
        self.assertEqual(len(res_5), 5)
        self.assertTrue(all(v['label'] == '5黑' for v in res_5.values()))

    def test_classify_player_archetype_thresholds_priority_and_authoritative_lane_recompute(self):
        import ranked_insights as ri

        # Low sample (< 8 games) -> None
        self.assertIsNone(rs.classify_player_archetype(
            recent_ranked_games=7, current_champion_id=122, current_champ_games=7, current_champ_wr=0.86,
            current_lane='top', recent_role_counts={'top': 7},
        ))
        # Hidden player -> None
        self.assertIsNone(rs.classify_player_archetype({'status': 'hidden', 'recentGames': 20, 'champGames': 15, 'champWinRate': 0.7}))

        # 绝活 branches:
        # (a) cg >= 5, share >= 40%, wr >= 50%
        self.assertEqual(rs.classify_player_archetype(
            recent_ranked_games=12, current_champion_id=122, current_champ_games=5, current_champ_wr=0.60,
        ), '绝活')
        # (b) cg >= 8, wr >= 50% even if share < 40% (8/22 = 36.4%)
        self.assertEqual(rs.classify_player_archetype(
            recent_ranked_games=22, current_champion_id=122, current_champ_games=8, current_champ_wr=0.50,
        ), '绝活')
        # (c) cg >= 10, share >= 60%, wr >= 48%
        self.assertEqual(rs.classify_player_archetype(
            recent_ranked_games=16, current_champion_id=122, current_champ_games=10, current_champ_wr=0.49,
        ), '绝活')
        # Low winrate OTP filtered out (wr = 0.45)
        self.assertIsNone(rs.classify_player_archetype(
            recent_ranked_games=16, current_champion_id=122, current_champ_games=10, current_champ_wr=0.45,
            current_lane='top', recent_role_counts={'top': 16},
        ))

        # 补位 branches (also accepts uppercase TOP/MID/SUPPORT keys; clear main role -> 补(上))
        self.assertEqual(rs.classify_player_archetype(
            recent_ranked_games=10, current_champion_id=64, current_champ_games=2, current_champ_wr=0.50,
            current_lane='JUNGLE', recent_role_counts={'TOP': 8, 'MID': 2},
        ), '补(上)')
        # Secondary 补位 rule: rg >= 15, lane_games <= 1, cg == 0 -> 补(上)
        self.assertEqual(rs.classify_player_archetype(
            recent_ranked_games=16, current_champion_id=412, current_champ_games=0, current_champ_wr=None,
            current_lane='SUPPORT', recent_role_counts={'TOP': 15, 'SUPPORT': 1},
        ), '补(上)')
        # Dispersed roles without >=35% main role -> falls back to generic 补位
        self.assertEqual(rs.classify_player_archetype(
            recent_ranked_games=12, current_champion_id=412, current_champ_games=0, current_champ_wr=None,
            current_lane='utility', recent_role_counts={'top': 3, 'jungle': 3, 'middle': 3, 'bottom': 3},
        ), '补位')
        # Insufficient role-tagged games (< 8) -> does NOT false-positive 补位
        self.assertEqual(rs.classify_player_archetype(
            recent_ranked_games=10, current_champion_id=64, current_champ_games=0, current_champ_wr=None,
            current_lane='jungle', recent_role_counts={'top': 5},
        ), '首秀')

        # 首秀: on-role with 0 recent champ games and >= 8 ranked games
        self.assertEqual(rs.classify_player_archetype(
            recent_ranked_games=10, current_champion_id=103, current_champ_games=0, current_champ_wr=None,
            current_lane='middle', recent_role_counts={'middle': 10},
        ), '首秀')

        # Strict priority: 绝活 > 补位 > 首秀
        # Qualifies for both 绝活 and 补位 -> 绝活 wins!
        self.assertEqual(rs.classify_player_archetype(
            recent_ranked_games=12, current_champion_id=122, current_champ_games=6, current_champ_wr=0.67,
            current_lane='jungle', recent_role_counts={'top': 12},
        ), '绝活')
        # Qualifies for both 补位 and 首秀 -> 补(上) wins!
        self.assertEqual(rs.classify_player_archetype(
            recent_ranked_games=12, current_champion_id=64, current_champ_games=0, current_champ_wr=None,
            current_lane='jungle', recent_role_counts={'top': 12},
        ), '补(上)')

        # Authoritative lane re-confirmation recomputes 补(上) -> clears stale BP-guessed autofill!
        player_bp_guessed = {
            'status': 'ok',
            'championId': 122,
            'position': 'jungle',  # wrong BP guess
            'recentGames': 12,
            'champGames': 3,
            'champWinRate': 0.67,
            'recentRoleCounts': {'top': 12},
            'archetypeTag': '补(上)',
        }
        self.assertEqual(rs.classify_player_archetype(player_bp_guessed), '补(上)')
        t1_new, _ = ri.apply_authoritative_lanes_to_teams(
            [player_bp_guessed],
            [],
            {'teamOneLanesByChamp': {122: 'top'}, 'teamTwoLanesByChamp': {}},
        )
        self.assertEqual(t1_new[0]['position'], 'top')
        self.assertIsNone(t1_new[0]['archetypeTag'])

    def test_query_match_detects_premades_and_archetypes_with_zero_extra_lcu_requests(self):
        # 5 blue + 5 red; blue slot 4 has zero PUUID (hidden -> 0 requests);
        # blue 0+1 share 3 games (group 1), blue 2+3 share 2 games (group 2).
        blue_puuids = [f'aaaa0000-0000-0000-0000-00000000000{i}' for i in range(4)] + ['00000000-0000-0000-0000-000000000000']
        red_puuids = [f'bbbb0000-0000-0000-0000-00000000000{i}' for i in range(5)]

        def build_history(puuid: str):
            games = []
            if puuid == blue_puuids[0]:
                # Top OTP Darius (122): 8/10 games, 75% WR, shares 5001/5002/5003 on team 100 with blue[1]
                for idx in range(10):
                    games.append(self._make_game(
                        5001 + idx, team_id=100, champion_id=122 if idx < 8 else 266,
                        win=(idx < 7), lane='TOP', role='SOLO',
                    ))
            elif puuid == blue_puuids[1]:
                # Jungle Lee Sin (64), shares 5001/5002/5003 on team 100 with blue[0]
                for idx in range(10):
                    games.append(self._make_game(
                        5001 + idx if idx < 3 else 6001 + idx, team_id=100,
                        champion_id=64 if idx < 2 else 234, win=(idx % 2 == 0), lane='JUNGLE', role='NONE',
                    ))
            elif puuid == blue_puuids[2]:
                # Mid Ahri (103) 首秀 (0 games on 103, 10 games mid on 157), shares 7001/7002 on team 200 with blue[3]
                for idx in range(10):
                    games.append(self._make_game(
                        7001 + idx if idx < 2 else 7100 + idx, team_id=200,
                        champion_id=157, win=(idx < 5), lane='MIDDLE', role='SOLO',
                    ))
            elif puuid == blue_puuids[3]:
                # Autofill ADC Jinx (222) 补位 (10 games TOP, 0 BOTTOM), shares 7001/7002 on team 200 with blue[2]
                for idx in range(10):
                    games.append(self._make_game(
                        7001 + idx if idx < 2 else 7200 + idx, team_id=200,
                        champion_id=266, win=(idx < 4), lane='TOP', role='SOLO',
                    ))
            else:
                for idx in range(10):
                    games.append(self._make_game(
                        8000 + hash(puuid) % 1000 + idx, team_id=100,
                        champion_id=99, win=(idx < 5), lane='TOP', role='SOLO',
                    ))
            return {'games': {'games': games}}

        def handler(req):
            if '/lol-ranked/v1/ranked-stats/' in req.full_url:
                return _FakeJsonResponse({
                    'queueMap': {
                        'RANKED_SOLO_5x5': {'tier': 'EMERALD', 'division': 'I', 'leaguePoints': 60, 'wins': 30, 'losses': 25},
                    }
                })
            if '/lol-match-history/' in req.full_url:
                for p in blue_puuids + red_puuids:
                    if p in req.full_url:
                        return _FakeJsonResponse(build_history(p))
            raise AssertionError(f'Unexpected extra LCU request: {req.full_url}')

        opener = _FakeOpener(handler)
        client = rs.LocalRankedClient(
            port_token_fn=lambda: ('55555', 'tok'),
            opener=opener,
            max_workers=3,
            jitter_range=(0.0, 0.0),
        )
        lanes = ('TOP', 'JUNGLE', 'MIDDLE', 'BOTTOM', 'UTILITY')
        blue_champs = (122, 64, 103, 222, 412)
        red_champs = (10, 234, 157, 51, 111)
        gameflow = {
            'phase': 'GameStart',
            'gameData': {
                'queue': {'id': 420, 'type': 'RANKED_SOLO_5x5', 'gameMode': 'CLASSIC'},
                'teamOne': [
                    {'puuid': blue_puuids[i], 'championId': blue_champs[i], 'selectedPosition': lanes[i]}
                    for i in range(5)
                ],
                'teamTwo': [
                    {'puuid': red_puuids[i], 'championId': red_champs[i], 'selectedPosition': lanes[i]}
                    for i in range(5)
                ],
            },
        }
        match_res = client.query_match(gameflow_session=gameflow, live_playerlist=[], self_puuid=blue_puuids[0])
        # Strictly 9 valid players * 2 read-only GETs = 18 calls (ZERO extra calls for premades/archetypes!)
        self.assertEqual(len(opener.calls), 18)
        self.assertTrue(all(method == 'GET' for method, _ in opener.calls))

        t1 = match_res['teamOne']
        self.assertEqual((t1[0]['premadeGroupId'], t1[0]['premadeLabel']), (1, '双排'))
        self.assertEqual((t1[1]['premadeGroupId'], t1[1]['premadeLabel']), (1, '双排'))
        self.assertEqual((t1[2]['premadeGroupId'], t1[2]['premadeLabel']), (2, '双排'))
        self.assertEqual((t1[3]['premadeGroupId'], t1[3]['premadeLabel']), (2, '双排'))
        self.assertIsNone(t1[4]['premadeGroupId'])
        self.assertEqual(t1[4]['premadeLabel'], '')
        self.assertEqual(t1[0]['archetypeTag'], '绝活')
        self.assertIsNone(t1[1]['archetypeTag'])
        self.assertEqual(t1[2]['archetypeTag'], '首秀')
        self.assertEqual(t1[3]['archetypeTag'], '补(上)')
        self.assertIsNone(t1[4]['archetypeTag'])

    def test_loading_and_tab_v5_render_with_duo_groups_and_archetypes_no_overflow(self):
        from unittest.mock import patch
        import numpy as np
        import ranked_preview as rp
        import ranked_stats_views as rv

        snap = rp.build_preview_loading_snapshot()
        # Group 1 and Group 2 must use visually distinct colors
        self.assertNotEqual(rv.premade_group_style(1)[0], rv.premade_group_style(2)[0])

        # 1. Loading screen across 1080p / 1440p / 4K stays strictly inside above-name 58%~70% card band
        for width, height in ((1920, 1080), (2560, 1440), (3840, 2160)):
            for side_idx, team in enumerate((snap['teamOne'], snap['teamTwo'])):
                slots = rv.loading_slot_rects(width, height, side_idx)
                rendered = rv.render_loading_ranked_row(team, width, height, side_idx)
                self.assertIsNotNone(rendered)
                img, (ax, ay) = rendered
                rgba = np.asarray(img)
                alpha = rgba[:, :, 3]
                self.assertEqual(ay, slots[0]['band'][1])
                self.assertLess(ay + img.height, slots[0]['champNameTop'])
                self.assertLess(ay + img.height, slots[0]['runeBarTop'])
                for idx, s in enumerate(slots):
                    bl, _, br, _ = s['band']
                    lx0, lx1 = max(0, bl - ax), min(img.width, br - ax)
                    self.assertTrue(alpha[:, lx0:lx1].any(), f'slot {idx} should render visible pixels')
                    if idx > 0:
                        prev_br = slots[idx - 1]['band'][2]
                        gap_l, gap_r = max(0, prev_br - ax + 1), min(img.width, bl - ax - 1)
                        if gap_r > gap_l:
                            self.assertEqual(int(alpha[:, gap_l:gap_r].max()), 0)

        # 2. Tab v5 at 1080p: renders all 3 coexisting badges without colliding with KDA or gold bars
        drawn_calls: list[tuple[float, float, str, str, float]] = []
        orig_draw = rv.hx.draw_mixed_text

        def _spy_draw(draw, x, cy, text, size, fill, *args, **kwargs):
            w = orig_draw(draw, x, cy, text, size, fill, *args, **kwargs)
            align = kwargs.get('align', 'left')
            if align == 'right':
                x0, x1 = x - w, x
            elif align == 'center':
                x0, x1 = x - w / 2.0, x + w / 2.0
            else:
                x0, x1 = x, x + w
            drawn_calls.append((x0, x1, text, align, cy))
            return w

        with patch.object(rv.hx, 'draw_mixed_text', side_effect=_spy_draw):
            tab_res = rv.render_tab_ranked_board(
                snap['teamOne'], snap['teamTwo'], 1920, 1080,
                queue_id=420, item_gold=snap['itemGold'],
            )
        self.assertIsNotNone(tab_res)
        texts = [t for _, _, t, _, _ in drawn_calls]
        for expected in ('双排', '绝活', '补位', '首秀', '4连胜', '3连败', '隐藏/暂无'):
            self.assertIn(expected, texts)

        # Verify Blue Row 0 (Darius: 3.4 · 67%/18 + 4连胜 + 绝活 + 双排 + 5.2k) has strictly non-overlapping X intervals!
        row0_items = [
            (x0, x1, txt)
            for x0, x1, txt, _, cy in drawn_calls
            if abs(cy - 63.5) < 6.0 and x1 < 570 and txt in ('3.4 · 67%/18', '4连胜', '绝活', '双排', '5.2k')
        ]
        self.assertEqual(len(row0_items), 5, f'Expected 5 non-overlapping row0 items, got {row0_items}')
        row0_items.sort(key=lambda item: item[0])
        for a, b in zip(row0_items, row0_items[1:]):
            self.assertLess(a[1], b[0], f'Horizontal overlap between {a} and {b}')

        # Narrow width (1280x720) renders cleanly without crash
        narrow_res = rv.render_tab_ranked_board(
            snap['teamOne'], snap['teamTwo'], 1280, 720,
            queue_id=420, item_gold=snap['itemGold'],
        )
        self.assertIsNotNone(narrow_res)

    def test_extract_gameflow_players_falls_back_to_2999_live_playerlist_when_gameflow_empty(self):
        # 1. gameflow_session is None, 2999 live_playerlist has 1v0 Yunara -> builds teamOne cleanly!
        live_1v0 = [
            {'rawChampionName': 'game_character_displayname_Yunara', 'championName': '芸阿娜',
             'team': 'ORDER', 'position': 'BOTTOM', 'isBot': False},
        ]
        ex_1v0 = rs.extract_gameflow_players(None, live_playerlist=live_1v0, self_champion_id=804)
        self.assertEqual(len(ex_1v0['teamOne']), 1)
        self.assertEqual(len(ex_1v0['teamTwo']), 0)
        self.assertEqual(ex_1v0['teamOne'][0]['championId'], 804)
        self.assertTrue(ex_1v0['teamOne'][0]['isSelf'])
        self.assertFalse(ex_1v0['teamOne'][0]['isBot'])
        self.assertEqual(ex_1v0['teamOne'][0]['position'], 'bottom')

        # 2. gameflow_session has empty teamOne/teamTwo, 2999 live_playerlist has 1v1 with enemy bot
        empty_gf = {'phase': 'InProgress', 'gameData': {'teamOne': [], 'teamTwo': []}}
        live_1v1 = [
            {'championId': 804, 'team': 'ORDER', 'position': '', 'isBot': False},
            {'championId': 22, 'team': 'CHAOS', 'position': '', 'isBot': True},
        ]
        ex_1v1 = rs.extract_gameflow_players(empty_gf, live_playerlist=live_1v1, self_champion_id=804)
        self.assertEqual(len(ex_1v1['teamOne']), 1)
        self.assertEqual(len(ex_1v1['teamTwo']), 1)
        self.assertTrue(ex_1v1['teamOne'][0]['isSelf'])
        self.assertTrue(ex_1v1['teamTwo'][0]['isBot'])
        self.assertFalse(ex_1v1['teamTwo'][0]['isSelf'])
        self.assertEqual(ex_1v1['teamTwo'][0]['championId'], 22)


class RankedLossesStrippedAndDisplayWinrateTests(unittest.TestCase):
    @staticmethod
    def _make_recent_games(puuid: str, wins: int, losses: int, *, queue_id=420, champ_id=157, summoner_id=None):
        games = []
        total = wins + losses
        for idx in range(total):
            is_win = idx < wins
            player_obj = {'puuid': puuid}
            if summoner_id is not None:
                player_obj['summonerId'] = summoner_id
            games.append({
                'queueId': queue_id,
                'gameId': 900000 + idx,
                'gameCreation': 100000 - idx * 1000,
                'gameDuration': 1800,
                'participants': [
                    {
                        'participantId': 1,
                        'teamId': 100,
                        'championId': champ_id,
                        'stats': {'win': is_win, 'kills': 8, 'deaths': 4, 'assists': 6},
                    },
                    {
                        'participantId': 2,
                        'teamId': 200,
                        'championId': 64,
                        'stats': {'win': not is_win, 'kills': 3, 'deaths': 6, 'assists': 4},
                    },
                ],
                'participantIdentities': [
                    {'participantId': 1, 'player': player_obj},
                    {'participantId': 2, 'player': {'puuid': '99999999-9999-9999-9999-999999999999'}},
                ],
            })
        return {'games': {'games': games}}

    def test_parse_ranked_stats_distinguishes_missing_losses_from_int(self):
        parsed = rs.parse_ranked_stats_response({
            'queueMap': {
                'RANKED_SOLO_5x5': {'tier': 'PLATINUM', 'division': 'II', 'leaguePoints': 41, 'wins': 45},
                'RANKED_FLEX_SR': {'tier': 'GOLD', 'division': 'I', 'leaguePoints': 10, 'wins': 30, 'losses': 30},
            }
        })
        self.assertIsNone(parsed['solo']['losses'])
        self.assertFalse(parsed['solo']['lossesKnown'])
        self.assertEqual(parsed['solo']['games'], 0)
        self.assertIsNone(parsed['solo']['winRate'])
        self.assertEqual(parsed['solo']['wins'], 45)

        self.assertEqual(parsed['flex']['losses'], 30)
        self.assertTrue(parsed['flex']['lossesKnown'])
        self.assertEqual(parsed['flex']['games'], 60)
        self.assertAlmostEqual(parsed['flex']['winRate'], 0.5, places=4)

    def test_non_self_stripped_losses_zero_falls_back_to_recent_and_preserves_cache(self):
        def handler(req):
            if '/lol-ranked/v1/ranked-stats/' in req.full_url:
                return _FakeJsonResponse({
                    'queueMap': {
                        'RANKED_SOLO_5x5': {
                            'tier': 'PLATINUM', 'division': 'II', 'leaguePoints': 41,
                            'wins': 45, 'losses': 0,
                        },
                    }
                })
            if '/lol-match-history/' in req.full_url:
                return _FakeJsonResponse(self._make_recent_games(PUUID_B, 11, 9))
            raise AssertionError(req.full_url)

        opener = _FakeOpener(handler)
        client = rs.LocalRankedClient(
            port_token_fn=lambda: ('55555', 'tok'),
            opener=opener,
            jitter_range=(0.0, 0.0),
        )
        # Non-self teammate: Riot stripped losses=0 -> season WR scrubbed, falls back to recent 55% (20 games)
        mate = client.query_player(puuid=PUUID_B, champion_id=157, queue_id=420, is_self=False)
        self.assertEqual(mate['status'], 'ok')
        self.assertEqual(mate['tierLabel'], '铂金II 41LP')
        self.assertIsNone(mate['primaryRank']['winRate'])
        self.assertEqual(mate['primaryRank']['games'], 0)
        self.assertFalse(mate['primaryRank']['lossesKnown'])
        self.assertEqual(mate['primaryRank']['wins'], 45)
        self.assertEqual(rs.resolve_display_winrate(mate), (0.55, 20, True))

        # Verify _puuid_cache raw dict was NOT mutated in place!
        cached_ranked = client._puuid_cache[PUUID_B][2]
        self.assertEqual(cached_ranked['solo']['games'], 45)
        self.assertEqual(cached_ranked['solo']['winRate'], 1.0)
        self.assertTrue(cached_ranked['solo']['lossesKnown'])

        # Self with legitimate wins=30, losses=30 keeps season (0.5, 60, False)
        def self_handler(req):
            if '/lol-ranked/v1/ranked-stats/' in req.full_url:
                return _FakeJsonResponse({
                    'queueMap': {
                        'RANKED_SOLO_5x5': {
                            'tier': 'PLATINUM', 'division': 'III', 'leaguePoints': 72,
                            'wins': 30, 'losses': 30,
                        },
                    }
                })
            if '/lol-match-history/' in req.full_url:
                return _FakeJsonResponse(self._make_recent_games(PUUID_A, 12, 8))
            raise AssertionError(req.full_url)

        client_self = rs.LocalRankedClient(
            port_token_fn=lambda: ('55555', 'tok'),
            opener=_FakeOpener(self_handler),
            jitter_range=(0.0, 0.0),
        )
        me = client_self.query_player(puuid=PUUID_A, champion_id=81, queue_id=420, is_self=True)
        self.assertEqual(rs.resolve_display_winrate(me), (0.5, 60, False))
        self.assertTrue(me['primaryRank']['lossesKnown'])

        # Self with wins=10, losses=0 BUT recent 420 matches contain a loss -> scrubbed & falls back to recent!
        def self_contradict_handler(req):
            if '/lol-ranked/v1/ranked-stats/' in req.full_url:
                return _FakeJsonResponse({
                    'queueMap': {
                        'RANKED_SOLO_5x5': {
                            'tier': 'DIAMOND', 'division': 'IV', 'leaguePoints': 15,
                            'wins': 10, 'losses': 0,
                        },
                    }
                })
            if '/lol-match-history/' in req.full_url:
                return _FakeJsonResponse(self._make_recent_games(PUUID_C, 7, 3))
            raise AssertionError(req.full_url)

        client_c = rs.LocalRankedClient(
            port_token_fn=lambda: ('55555', 'tok'),
            opener=_FakeOpener(self_contradict_handler),
            jitter_range=(0.0, 0.0),
        )
        me_c = client_c.query_player(puuid=PUUID_C, champion_id=81, queue_id=420, is_self=True)
        self.assertIsNone(me_c['primaryRank']['winRate'])
        self.assertFalse(me_c['primaryRank']['lossesKnown'])
        self.assertEqual(rs.resolve_display_winrate(me_c), (0.7, 10, True))

    def test_real_smurf_teammate_and_hidden_history_teammate_behavior(self):
        # 1. Teammate smurf: wins=3, losses=0, recent 3 ranked wins -> returns real (1.0, 3, True)
        def smurf_handler(req):
            if '/lol-ranked/v1/ranked-stats/' in req.full_url:
                return _FakeJsonResponse({
                    'queueMap': {
                        'RANKED_SOLO_5x5': {'tier': 'PLATINUM', 'division': 'IV', 'leaguePoints': 60, 'wins': 3, 'losses': 0},
                    }
                })
            if '/lol-match-history/' in req.full_url:
                return _FakeJsonResponse(self._make_recent_games(PUUID_A, 3, 0))
            raise AssertionError(req.full_url)

        smurf_client = rs.LocalRankedClient(
            port_token_fn=lambda: ('55555', 'tok'),
            opener=_FakeOpener(smurf_handler),
            jitter_range=(0.0, 0.0),
        )
        smurf = smurf_client.query_player(puuid=PUUID_A, champion_id=157, queue_id=420, is_self=False)
        self.assertIsNone(smurf['primaryRank']['winRate'])
        self.assertEqual(rs.resolve_display_winrate(smurf), (1.0, 3, True))

        # 2. Teammate hidden history (403) with wins=45, losses=0 -> keeps tier LP, NO 100% anywhere!
        def hidden_hist_handler(req):
            if '/lol-ranked/v1/ranked-stats/' in req.full_url:
                return _FakeJsonResponse({
                    'queueMap': {
                        'RANKED_SOLO_5x5': {'tier': 'PLATINUM', 'division': 'II', 'leaguePoints': 41, 'wins': 45, 'losses': 0},
                    }
                })
            if '/lol-match-history/' in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 403, 'Forbidden', {}, None)
            raise AssertionError(req.full_url)

        hh_client = rs.LocalRankedClient(
            port_token_fn=lambda: ('55555', 'tok'),
            opener=_FakeOpener(hidden_hist_handler),
            jitter_range=(0.0, 0.0),
        )
        hidden_mate = hh_client.query_player(puuid=PUUID_B, champion_id=64, queue_id=420, is_self=False)
        self.assertEqual(hidden_mate['status'], 'ok')
        self.assertEqual(hidden_mate['tierLabel'], '铂金II 41LP')
        self.assertEqual(rs.resolve_display_winrate(hidden_mate), (None, 0, False))

        import ranked_bp_overlay as bp_ui
        import ranked_stats_views as rv

        # BP header: tier LP only, zero '100%' or dangling ' · '
        bp_segs = bp_ui._format_ally_header_segments(hidden_mate, compact=False)
        bp_text = ''.join(t for t, _, _ in bp_segs)
        self.assertEqual(bp_text, '铂金II 41')
        self.assertNotIn('100%', bp_text)

        # Loading subline: empty (no fake 100%)
        self.assertEqual(rv.format_loading_subline_parts(hidden_mate), [])

        # Compact summary: tier LP only, no fake 100%
        headline, subline = rv.format_compact_summary(hidden_mate)
        self.assertEqual(headline, '铂金II 41LP')
        self.assertNotIn('100%', headline)
        self.assertEqual(subline, '近期暂无排位记录')

        # Loading subline with recent-only fallback (no streak/kda/archetype) marks 近N场
        recent_only = dict(hidden_mate)
        recent_only['recentGames'] = 20
        recent_only['recentWinRate'] = 0.55
        self.assertEqual(''.join(t for t, _ in rv.format_loading_subline_parts(recent_only)), '55% · 近20场')
        season_only = {
            'status': 'ok',
            'isSelf': True,
            'tierLabel': '铂金III 72LP',
            'primaryRank': {'tier': 'PLATINUM', 'division': 'III', 'lp': 72, 'wins': 30, 'losses': 30, 'games': 60, 'winRate': 0.5, 'lossesKnown': True},
        }
        self.assertEqual(''.join(t for t, _ in rv.format_loading_subline_parts(season_only)), '50% · 60场')

    def test_extract_participant_case_insensitive_puuid_summoner_id_and_string_queue_id(self):
        upper_puuid = '11111111-AAAA-BBBB-CCCC-111111111111'
        lower_puuid = upper_puuid.lower()
        raw_case = self._make_recent_games(upper_puuid, 2, 1, queue_id='420', champ_id=157)
        summary_case = rs.parse_match_history_response(raw_case, f'  {lower_puuid}  ', champion_id=157)
        self.assertEqual(summary_case['recentGames'], 3)
        self.assertEqual(summary_case['recentWins'], 2)
        self.assertAlmostEqual(summary_case['recentWinRate'], round(2 / 3, 4), places=4)

        # Missing puuid in participantIdentities, matched via summonerId fallback
        raw_sid = self._make_recent_games('', 3, 1, queue_id='440', champ_id=64, summoner_id=778899)
        summary_sid = rs.parse_match_history_response(raw_sid, PUUID_A, champion_id=64, summoner_id=778899)
        self.assertEqual(summary_sid['recentGames'], 4)
        self.assertEqual(summary_sid['recentWins'], 3)
        self.assertAlmostEqual(summary_sid['recentWinRate'], 0.75, places=4)

    def test_bp_header_and_tab_board_no_fake_100_no_mismatch_and_no_overflow(self):
        from unittest.mock import patch
        import ranked_bp_overlay as bp_ui
        import ranked_stats_views as rv

        self_player = {
            'status': 'ok',
            'isSelf': True,
            'championId': 81,
            'position': 'bottom',
            'tierLabel': '铂金III 72LP',
            'primaryRank': {
                'tier': 'PLATINUM', 'division': 'III', 'lp': 72,
                'wins': 30, 'losses': 30, 'lossesKnown': True, 'games': 60, 'winRate': 0.50,
            },
            'recentGames': 20,
            'recentWinRate': 0.55,
            'kda': 3.2,
            'streakTag': '',
        }
        teammate_recent = {
            'status': 'ok',
            'isSelf': False,
            'championId': 64,
            'position': 'jungle',
            'tierLabel': '钻石IV 99LP',
            'primaryRank': {
                'tier': 'DIAMOND', 'division': 'IV', 'lp': 99,
                'wins': 45, 'losses': 0, 'lossesKnown': False, 'games': 0, 'winRate': None,
            },
            'recentGames': 20,
            'recentWinRate': 0.55,
            'kda': 3.5,
            'champGames': 6,
            'champWinRate': 0.67,
            'streakTag': '3连胜',
        }
        teammate_hidden = {
            'status': 'ok',
            'isSelf': False,
            'championId': 122,
            'position': 'top',
            'tierLabel': '铂金II 41LP',
            'primaryRank': {
                'tier': 'PLATINUM', 'division': 'II', 'lp': 41,
                'wins': 52, 'losses': 0, 'lossesKnown': False, 'games': 0, 'winRate': None,
            },
            'recentGames': 0,
            'recentWinRate': None,
            'kda': None,
            'streakTag': '',
        }

        # 1. BP strip in BOTH wide ('outer') and compact ('clamped-compact') modes
        monitor = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
        slots = [
            {
                'slot': i, 'championId': cid, 'locked': True, 'isSelf': i == 0,
                'lane': lane, 'laneLabel': lbl,
                'counters': [{'championId': 10, 'delta': 0.03, 'consensus': True}],
            }
            for i, (cid, lane, lbl) in enumerate((
                (81, 'bottom', '下'),
                (64, 'jungle', '野'),
                (122, 'top', '上'),
            ))
        ] + [{'slot': i, 'locked': False, 'counters': []} for i in range(3, 5)]
        allies_stats = [self_player, teammate_recent, teammate_hidden, None, None]

        for client_rect in ((320, 180, 1600, 900), (0, 180, 1280, 900)):
            geo = bp_ui.compute_strip_geometry(monitor, client_rect, 'left', has_stats_header=True)
            drawn_bp: list[tuple[float, float, str, float]] = []
            orig_bp_draw = bp_ui.hx.draw_mixed_text

            def _spy_bp(draw, x, cy, text, size, fill, *args, **kwargs):
                w = orig_bp_draw(draw, x, cy, text, size, fill, *args, **kwargs)
                align = kwargs.get('align', 'left')
                x0 = x - w if align == 'right' else (x - w / 2.0 if align == 'center' else x)
                drawn_bp.append((x0, x0 + w, text, cy))
                return w

            with patch.object(bp_ui.hx, 'draw_mixed_text', side_effect=_spy_bp):
                res = bp_ui.render_bp_counter_strip(
                    slots, geo, teammate_stats=allies_stats, return_hotspots=True,
                )
            self.assertIsNotNone(res)
            _img, hotspots = res
            bp_texts = [t for _, _, t, _ in drawn_bp]
            self.assertNotIn('100%', bp_texts)
            self.assertIn('50%', bp_texts)
            self.assertIn('55%', bp_texts)
            # Every top-row text drawn left of the lane button stays strictly before btn_rect[0] - gap!
            gap_min = max(8, round(9 * geo['scale']))
            for slot_idx in range(3):
                btn = hotspots[f'lane-btn:myTeam:{slot_idx}']
                for x0, x1, txt, cy in drawn_bp:
                    if btn[1] <= cy <= btn[3] and x0 < btn[0]:
                        self.assertLessEqual(
                            x1, btn[0] - gap_min + 1.0,
                            f'Header text {txt!r} crowded lane button {btn} in mode={geo["mode"]}',
                        )

        # 2. Tab board blue + red: (60场) for self, (近20场) for recent teammate, '—' (no 100%) for hidden mate
        drawn_tab: list[tuple[float, float, str, float]] = []
        orig_tab_draw = rv.hx.draw_mixed_text

        def _spy_tab(draw, x, cy, text, size, fill, *args, **kwargs):
            w = orig_tab_draw(draw, x, cy, text, size, fill, *args, **kwargs)
            align = kwargs.get('align', 'left')
            x0 = x - w if align == 'right' else (x - w / 2.0 if align == 'center' else x)
            drawn_tab.append((x0, x0 + w, text, cy))
            return w

        blue_team = [teammate_hidden, teammate_recent, self_player]
        red_team = [dict(teammate_hidden, isSelf=False), dict(teammate_recent, isSelf=False), dict(self_player, isSelf=False)]
        with patch.object(rv.hx, 'draw_mixed_text', side_effect=_spy_tab):
            tab_out = rv.render_tab_ranked_board(blue_team, red_team, 1920, 1080, queue_id=420)
        self.assertIsNotNone(tab_out)
        tab_texts = [t for _, _, t, _ in drawn_tab]
        self.assertNotIn('100%', tab_texts)
        self.assertNotIn('(45)', tab_texts)
        self.assertNotIn('(45场)', tab_texts)
        self.assertIn('(60场)', tab_texts)
        self.assertIn('(近20场)', tab_texts)
        self.assertIn('—', tab_texts)

    def test_tab_hidden_unavailable_error_loading_players_always_render_gold_totals_and_diffs(self):
        from unittest.mock import patch
        import numpy as np
        import ranked_stats_views as rv

        team_one = [
            {
                'championId': 122, 'position': 'top', 'status': 'hidden', 'isSelf': False,
                'tierLabel': '隐藏/暂无', 'itemGold': 5200,
            },
            {
                'championId': 64, 'position': 'jungle', 'status': 'ok', 'isSelf': False,
                'tierLabel': '钻石IV 28LP', 'itemGold': 4500,
                'primaryRank': {
                    'tier': 'DIAMOND', 'division': 'IV', 'lp': 28,
                    'wins': 48, 'losses': 0, 'lossesKnown': False, 'games': 0, 'winRate': None,
                },
                'recentGames': 20, 'recentWinRate': 0.55, 'kda': 3.4,
                'champGames': 12, 'champWinRate': 0.58,
                'premadeGroupId': 1, 'premadeLabel': '双排', 'premadeSize': 2,
                'streakTag': '3连胜',
            },
            {
                'championId': 103, 'position': 'middle', 'status': 'ok', 'isSelf': False,
                'tierLabel': '铂金II 41LP', 'itemGold': 4700,
                'primaryRank': {
                    'tier': 'PLATINUM', 'division': 'II', 'lp': 41,
                    'wins': 45, 'losses': 0, 'lossesKnown': False, 'games': 0, 'winRate': None,
                },
                'recentGames': 0, 'recentWinRate': None, 'kda': None,
            },
            {
                'championId': 222, 'position': 'bottom', 'status': 'ok', 'isSelf': True,
                'tierLabel': '铂金I 82LP', 'itemGold': 5400,
                'primaryRank': {
                    'tier': 'PLATINUM', 'division': 'I', 'lp': 82,
                    'wins': 37, 'losses': 31, 'lossesKnown': True, 'games': 68, 'winRate': 0.5441,
                },
                'recentGames': 20, 'recentWinRate': 0.60, 'kda': 3.9,
                'champGames': 15, 'champWinRate': 0.67,
                'premadeGroupId': 1, 'premadeLabel': '双排', 'premadeSize': 2,
                'archetypeTag': '绝活', 'streakTag': '4连胜',
            },
            {
                'championId': 412, 'position': 'utility', 'status': 'hidden', 'isSelf': False,
                'tierLabel': '隐藏/暂无', 'itemGold': 3200,
            },
        ]
        team_two = [
            {
                'championId': 10, 'position': 'top', 'status': 'ok', 'isSelf': False,
                'tierLabel': '大师 145LP', 'itemGold': 4000,
                'primaryRank': {
                    'tier': 'MASTER', 'division': '', 'lp': 145,
                    'wins': 82, 'losses': 58, 'lossesKnown': True, 'games': 140, 'winRate': 0.5857,
                },
                'recentGames': 20, 'recentWinRate': 0.65, 'kda': 3.6,
                'champGames': 26, 'champWinRate': 0.62,
                'archetypeTag': '绝活', 'streakTag': '5连胜',
            },
            {
                'championId': 234, 'position': 'jungle', 'status': 'error', 'isSelf': False,
                'tierLabel': '隐藏/暂无', 'itemGold': 4900,
            },
            {
                'championId': 126, 'position': 'middle', 'status': 'unavailable', 'isSelf': False,
                'tierLabel': '隐藏/暂无', 'itemGold': 5100,
            },
            {
                'championId': 51, 'position': 'bottom', 'status': 'loading', 'isSelf': False,
                'tierLabel': '隐藏/暂无', 'itemGold': 3800,
            },
            {
                'championId': 111, 'position': 'utility', 'status': 'hidden', 'isSelf': False,
                'tierLabel': '隐藏/暂无', 'itemGold': 2500,
            },
        ]
        # Blue total = 5200+4500+4700+5400+3200 = 23000 (23.0k)
        # Red total  = 4000+4900+5100+3800+2500 = 20300 (20.3k)
        # Diff       = +2700 (+2.7k)
        gold_map_no_totals = {
            'byTeamChampion': {
                ('ORDER', p['championId']): p['itemGold'] for p in team_one
            } | {
                ('CHAOS', p['championId']): p['itemGold'] for p in team_two
            },
        }
        gold_full = {
            **gold_map_no_totals,
            'byChampionId': {p['championId']: p['itemGold'] for p in (*team_one, *team_two)},
            'orderTotal': 23000,
            'chaosTotal': 20300,
        }

        for mode_name, passed_gold in (
            ('full_item_gold', gold_full),
            ('by_team_champ_only', gold_map_no_totals),
            ('player_itemGold_only', None),
        ):
            with self.subTest(mode=mode_name):
                drawn: list[str] = []
                orig_draw = rv.hx.draw_mixed_text

                def _spy(draw, x, cy, text, *args, **kwargs):
                    drawn.append(text)
                    return orig_draw(draw, x, cy, text, *args, **kwargs)

                with patch.object(rv.hx, 'draw_mixed_text', side_effect=_spy):
                    res = rv.render_tab_ranked_board(
                        team_one, team_two, 1920, 1080, queue_id=420, item_gold=passed_gold,
                    )
                self.assertIsNotNone(res)
                img, _anchor = res
                # Top team gold totals include ALL hidden/unavailable/error/loading rows
                self.assertIn('23.0k', drawn)
                self.assertIn('20.3k', drawn)
                self.assertIn('+2.7k', drawn)
                # All 10 personal equipment values are drawn
                for g_lbl in ('5.2k', '4.0k', '4.5k', '4.9k', '4.7k', '5.1k', '5.4k', '3.8k', '3.2k', '2.5k'):
                    self.assertIn(g_lbl, drawn)
                # All 5 center-axis per-lane diffs are drawn
                for d_lbl in ('+1.2k', '+0.4k', '+1.6k', '+0.7k'):
                    self.assertIn(d_lbl, drawn)
                self.assertEqual(drawn.count('+0.4k'), 2)
                # Outer stats zone shows 隐藏/暂无 for all 6 non-ok rows, 铂II 41 + — for tier-only mid, ZERO fake 100%
                self.assertEqual(drawn.count('隐藏/暂无'), 6)
                self.assertIn('铂II 41', drawn)
                self.assertIn('(近20场)', drawn)
                self.assertIn('(68场)', drawn)
                self.assertNotIn('100%', drawn)

                # Real pixel check: every hidden/unavailable/error/loading row has real bright foreground pixels
                # in both its equipment value box AND the center-axis diff box!
                rgba = np.asarray(img)
                geo = rv.tab_ranked_board_geometry(1920, 1080)
                mid_x = int(geo['width']) // 2
                axis_half = round(44 * float(geo['scale']))
                axis_l = mid_x - axis_half
                axis_r = mid_x + axis_half
                y0 = int(geo['rowStartY'])
                row_h = int(geo['rowHeight'])

                for row_idx in range(5):
                    ry0 = y0 + row_idx * row_h + 3
                    ry1 = y0 + (row_idx + 1) * row_h - 3
                    # Blue personal gold pixel box (just left of center axis)
                    blue_box = rgba[ry0:ry1, axis_l - 64:axis_l - 4, :3]
                    self.assertGreater(int((blue_box.max(axis=2) > 150).sum()), 30, f'row {row_idx} blue gold blank')
                    # Red personal gold pixel box (just right of center axis)
                    red_box = rgba[ry0:ry1, axis_r + 4:axis_r + 64, :3]
                    self.assertGreater(int((red_box.max(axis=2) > 150).sum()), 30, f'row {row_idx} red gold blank')
                    # Center-axis diff pixel box
                    diff_box = rgba[ry0:ry1, axis_l + 6:axis_r - 6, :3]
                    self.assertGreater(int((diff_box.max(axis=2) > 150).sum()), 25, f'row {row_idx} center diff blank')

    def test_attach_live_item_gold_and_overlay_tab_cache_key_track_hidden_players(self):
        from unittest.mock import MagicMock, patch
        import overlay as ov
        import ranked_stats_views as rv

        # 1. query_match attaches itemGold/itemCount even on 403/hidden/no_puuid players, and preserves position!
        def handler(req):
            if '/lol-ranked/v1/ranked-stats/' in req.full_url:
                if PUUID_A in req.full_url:
                    raise urllib.error.HTTPError(req.full_url, 403, 'Forbidden', {}, None)
                return _FakeJsonResponse({
                    'queueMap': {'RANKED_SOLO_5x5': {'tier': 'GOLD', 'division': 'I', 'leaguePoints': 20, 'wins': 10, 'losses': 10}}
                })
            if '/lol-match-history/' in req.full_url:
                return _FakeJsonResponse({'games': {'games': []}})
            raise AssertionError(req.full_url)

        client = rs.LocalRankedClient(
            port_token_fn=lambda: ('55555', 'tok'),
            opener=_FakeOpener(handler),
            jitter_range=(0.0, 0.0),
        )
        direct_hidden = client.query_player(puuid=PUUID_A, champion_id=122, queue_id=420, position='top')
        self.assertEqual(direct_hidden['status'], 'hidden')
        self.assertEqual(direct_hidden['position'], 'top')

        gameflow = {
            'phase': 'InProgress',
            'gameData': {
                'queue': {'id': 420, 'type': 'RANKED_SOLO_5x5', 'gameMode': 'CLASSIC'},
                'teamOne': [
                    {'puuid': PUUID_A, 'championId': 122, 'selectedPosition': 'TOP'},
                    {'puuid': '00000000-0000-0000-0000-000000000000', 'championId': 412, 'selectedPosition': 'UTILITY'},
                ],
                'teamTwo': [
                    {'puuid': PUUID_B, 'championId': 10, 'selectedPosition': 'TOP'},
                ],
            },
        }
        live_pl = [
            {'championId': 122, 'team': 'ORDER', 'position': 'TOP', 'items': [{'itemID': 3071, 'count': 1}]},
            {'championId': 412, 'team': 'ORDER', 'position': 'UTILITY', 'items': [{'itemID': 3158, 'count': 1}]},
            {'championId': 10, 'team': 'CHAOS', 'position': 'TOP', 'items': [{'itemID': 3115, 'count': 1}]},
        ]
        snap = client.query_match(gameflow_session=gameflow, live_playerlist=live_pl, self_puuid=PUUID_B)
        self.assertEqual(snap['teamOne'][0]['status'], 'hidden')
        self.assertEqual(snap['teamOne'][1]['status'], 'hidden')
        self.assertGreater(snap['teamOne'][0].get('itemGold', 0), 0)
        self.assertGreater(snap['teamOne'][1].get('itemGold', 0), 0)
        self.assertEqual(snap['teamOne'][0].get('itemCount'), 1)
        self.assertEqual(snap['teamOne'][1].get('itemCount'), 1)
        self.assertEqual(
            snap['itemGold']['orderTotal'],
            snap['teamOne'][0]['itemGold'] + snap['teamOne'][1]['itemGold'],
        )

        # 2. Shower.refresh_ranked_tab invalidates cache & redraws immediately when a hidden player buys an item!
        sh = ov.Shower.__new__(ov.Shower)
        sh.settings = MagicMock(
            ranked_stats_enabled=True,
            ranked_mode_enabled=True,
            ranked_spell_stopwatch_enabled=False,
        )
        fake_panel = MagicMock()
        fake_panel.visible = True
        fake_panel.show_decoration.return_value = True
        sh.ranked_tab_panel = fake_panel
        sh.ranked_tab_key = None
        sh.ranked_bp_final_lanes = None
        sh.ranked_loading_roster_cache = None
        sh.hide_ranked_tab = MagicMock()
        sh.hide_ranked_tab_timers = MagicMock()

        gold_state = {
            'cur': {
                'orderTotal': 5200, 'chaosTotal': 4000,
                'byChampionId': {122: 5200, 10: 4000},
                'byTeamChampion': {('ORDER', 122): 5200, ('CHAOS', 10): 4000},
                'byTeamPosition': {('ORDER', 'top'): 5200, ('CHAOS', 'top'): 4000},
            }
        }
        fake_svc = MagicMock()
        fake_svc.request_match.return_value = {
            'phase': 'match', 'queueId': 420, 'isRanked': True,
            'teamOne': [{'championId': 122, 'position': 'top', 'status': 'hidden', 'tierLabel': '隐藏/暂无'}],
            'teamTwo': [{'championId': 10, 'position': 'top', 'status': 'ok', 'tierLabel': '大师 145LP'}],
        }
        fake_svc.request_live_item_gold.side_effect = lambda **_kw: gold_state['cur']
        fake_svc.current_live_playerlist.return_value = None
        sh._ranked_stats_service = lambda: fake_svc

        owner = MagicMock(target_hwnd=1001, target_rect=(0, 0, 1920, 1080), mon={'left': 0, 'top': 0, 'width': 1920, 'height': 1080})
        st = {'state': 'in_game', 'queueId': 420, 'heroId': 122, 'gameMode': 'CLASSIC'}

        render_calls = []
        orig_render = rv.render_tab_ranked_board

        def _spy_render(t1, t2, *args, **kwargs):
            render_calls.append((t1[0].get('itemGold'), kwargs.get('item_gold', {}).get('orderTotal')))
            return orig_render(t1, t2, *args, **kwargs)

        with patch('ranked_stats_views.render_tab_ranked_board', side_effect=_spy_render):
            sh.refresh_ranked_tab(owner, st, True, True, fresh=True)
            sh.refresh_ranked_tab(owner, st, True, True, fresh=True)  # cache hit
            self.assertEqual(len(render_calls), 1)
            self.assertEqual(render_calls[0], (5200, 5200))
            # Hidden player buys an item -> gold changes from 5200 to 6300 -> must redraw immediately!
            gold_state['cur'] = {
                'orderTotal': 6300, 'chaosTotal': 4000,
                'byChampionId': {122: 6300, 10: 4000},
                'byTeamChampion': {('ORDER', 122): 6300, ('CHAOS', 10): 4000},
                'byTeamPosition': {('ORDER', 'top'): 6300, ('CHAOS', 'top'): 4000},
            }
            sh.refresh_ranked_tab(owner, st, True, True, fresh=True)
            self.assertEqual(len(render_calls), 2)
            self.assertEqual(render_calls[1], (6300, 6300))


class RankedMatchHistoryTimeoutRetryTests(unittest.TestCase):
    @staticmethod
    def _ranked_payload(tier='EMERALD', division='II', lp=55, wins=40, losses=32):
        return {
            'queueMap': {
                'RANKED_SOLO_5x5': {
                    'tier': tier, 'division': division, 'leaguePoints': lp,
                    'wins': wins, 'losses': losses,
                },
            }
        }

    @staticmethod
    def _history_games(puuid: str, champ_id: int, *, total: int = 12, champ_games: int = 8,
                       wins: int = 8, shared_game_ids: tuple[int, ...] = (), lane: str = 'TOP',
                       string_champ_id: bool = False):
        games = []
        for idx in range(total):
            gid = shared_game_ids[idx] if idx < len(shared_game_ids) else (700000 + idx)
            cid = champ_id if idx < champ_games else 86
            games.append({
                'gameId': gid,
                'queueId': 420,
                'gameCreation': 200000 - idx * 1000,
                'gameDuration': 1800,
                'participants': [{
                    'puuid': puuid,
                    'teamId': 100,
                    'championId': str(cid) if string_champ_id else cid,
                    'teamPosition': lane,
                    'stats': {
                        'win': idx < wins,
                        'kills': 9 if idx < wins else 2,
                        'deaths': 3,
                        'assists': 6,
                    },
                }],
            })
        return {'games': {'games': games}}

    def test_match_history_uses_independent_timeout_and_string_champion_id(self):
        timeouts_by_path: list[tuple[str, float]] = []

        class _TimeoutSpyOpener:
            def open(self, req, timeout=None):
                timeouts_by_path.append((req.full_url, float(timeout)))
                if '/lol-ranked/v1/ranked-stats/' in req.full_url:
                    return _FakeJsonResponse(RankedMatchHistoryTimeoutRetryTests._ranked_payload())
                if '/lol-match-history/' in req.full_url:
                    return _FakeJsonResponse(
                        RankedMatchHistoryTimeoutRetryTests._history_games(
                            PUUID_A, 157, total=10, champ_games=8, wins=7, lane='MIDDLE', string_champ_id=True,
                        )
                    )
                raise AssertionError(req.full_url)

        client = rs.LocalRankedClient(
            port_token_fn=lambda: ('55555', 'secret-tok-xyz'),
            opener=_TimeoutSpyOpener(),
            timeout=1.5,
            match_history_timeout=4.5,
            jitter_range=(0.0, 0.0),
        )
        res = client.query_player(puuid=PUUID_A, champion_id=157, queue_id=420, position='middle')
        self.assertEqual(res['status'], 'ok')
        self.assertFalse(res['historyPending'])
        self.assertEqual(res['historyStatus'], 200)
        # String championId '157' parsed cleanly into int -> champGames=8 & archetypeTag='绝活'
        self.assertEqual(res['champGames'], 8)
        self.assertEqual(res['archetypeTag'], '绝活')

        ranked_timeouts = [t for url, t in timeouts_by_path if '/lol-ranked/' in url]
        history_timeouts = [t for url, t in timeouts_by_path if '/lol-match-history/' in url]
        self.assertEqual(ranked_timeouts, [1.5])
        self.assertEqual(history_timeouts, [4.5])

        # fetch_match_history_raw also uses match_history_timeout
        timeouts_by_path.clear()
        raw = client.fetch_match_history_raw(PUUID_A, beg_index=0, end_index=5)
        self.assertIsInstance(raw, dict)
        self.assertEqual([t for _, t in timeouts_by_path], [4.5])

    def test_transient_match_history_failures_never_poison_600s_cache_while_403_does_not_retry(self):
        now = [100.0]
        p_timeout = '10000000-0000-0000-0000-000000000001'
        p_503 = '10000000-0000-0000-0000-000000000002'
        p_429 = '10000000-0000-0000-0000-000000000003'
        p_403 = '10000000-0000-0000-0000-000000000004'
        fail_mode = {p_timeout: 'timeout', p_503: '503', p_429: '429', p_403: '403'}

        def handler(req):
            if '/lol-ranked/v1/ranked-stats/' in req.full_url:
                return _FakeJsonResponse(self._ranked_payload(tier='DIAMOND', division='III', lp=42))
            if '/lol-match-history/' in req.full_url:
                for p, mode in fail_mode.items():
                    if p in req.full_url:
                        if mode == 'timeout':
                            raise TimeoutError('match-history timed out')
                        if mode == '503':
                            raise urllib.error.HTTPError(req.full_url, 503, 'Service Unavailable', {}, None)
                        if mode == '429':
                            raise urllib.error.HTTPError(req.full_url, 429, 'Too Many Requests', {}, None)
                        if mode == '403':
                            raise urllib.error.HTTPError(req.full_url, 403, 'Forbidden', {}, None)
                        return _FakeJsonResponse(self._history_games(p, 122, total=10, champ_games=7, wins=6))
            raise AssertionError(req.full_url)

        opener = _FakeOpener(handler)
        client = rs.LocalRankedClient(
            port_token_fn=lambda: ('55555', 'tok'),
            opener=opener,
            success_ttl=600.0,
            history_denied_ttl=120.0,
            jitter_range=(0.0, 0.0),
            clock=lambda: now[0],
            sleep=lambda _: None,
        )

        # 1. Timeout (m_status=0): keeps tier/LP, marks historyPending=True, NEVER writes _puuid_cache!
        r_to = client.query_player(puuid=p_timeout, champion_id=122, queue_id=420, position='top')
        self.assertEqual(r_to['status'], 'ok')
        self.assertEqual(r_to['tierLabel'], '钻石III 42LP')
        self.assertTrue(r_to['historyPending'])
        self.assertEqual(r_to['historyStatus'], 0)
        self.assertNotIn(p_timeout, client._puuid_cache)

        # 2. HTTP 503: keeps tier/LP, marks historyPending=True, NEVER writes _puuid_cache!
        r_503 = client.query_player(puuid=p_503, champion_id=122, queue_id=420, position='top')
        self.assertEqual(r_503['status'], 'ok')
        self.assertEqual(r_503['tierLabel'], '钻石III 42LP')
        self.assertTrue(r_503['historyPending'])
        self.assertEqual(r_503['historyStatus'], 503)
        self.assertNotIn(p_503, client._puuid_cache)

        # 3. HTTP 429 on match-history: keeps tier/LP, marks historyPending=True, NEVER writes _puuid_cache!
        r_429 = client.query_player(puuid=p_429, champion_id=122, queue_id=420, position='top')
        self.assertEqual(r_429['status'], 'ok')
        self.assertEqual(r_429['tierLabel'], '钻石III 42LP')
        self.assertTrue(r_429['historyPending'])
        self.assertEqual(r_429['historyStatus'], 429)
        self.assertNotIn(p_429, client._puuid_cache)

        # Advance past 429 backoff
        now[0] += 10.0

        # 4. HTTP 403 on match-history: confirmed private -> historyPending=False, cached for 120s (no retry storm)!
        r_403 = client.query_player(puuid=p_403, champion_id=122, queue_id=420, position='top')
        self.assertEqual(r_403['status'], 'ok')
        self.assertEqual(r_403['tierLabel'], '钻石III 42LP')
        self.assertFalse(r_403['historyPending'])
        self.assertEqual(r_403['historyStatus'], 403)
        self.assertIn(p_403, client._puuid_cache)
        self.assertAlmostEqual(client._puuid_cache[p_403][0], now[0] + 120.0, places=2)
        calls_before = len(opener.calls)
        r_403_again = client.query_player(puuid=p_403, champion_id=122, queue_id=420, position='top')
        self.assertFalse(r_403_again['historyPending'])
        self.assertEqual(len(opener.calls), calls_before)

        # 5. Once transient failures recover, re-querying immediately succeeds and populates KDA + 绝活!
        fail_mode[p_timeout] = 'ok'
        r_to_ok = client.query_player(puuid=p_timeout, champion_id=122, queue_id=420, position='top')
        self.assertFalse(r_to_ok['historyPending'])
        self.assertEqual(r_to_ok['historyStatus'], 200)
        self.assertIsNotNone(r_to_ok['kda'])
        self.assertEqual(r_to_ok['archetypeTag'], '绝活')
        self.assertIn(p_timeout, client._puuid_cache)

    def test_service_bounded_match_retry_recovers_kda_archetypes_premade_and_logs_sanitized_summary(self):
        now = [100.0]
        p_ok = 'aaaa1000-0000-0000-0000-000000000001'
        p_rec1 = 'aaaa1000-0000-0000-0000-000000000002'  # times out round 1, recovers retry 1 -> 绝活 + 双排 with p_ok
        p_rec2 = 'aaaa1000-0000-0000-0000-000000000003'  # 503 round 1, recovers retry 1 -> 首秀
        p_403 = 'aaaa1000-0000-0000-0000-000000000004'   # 403 -> never retried
        p_stuck = 'aaaa1000-0000-0000-0000-000000000005' # always times out -> stops after max 2 retries
        secret_tok = 'SUPER-SECRET-LCU-TOKEN-9999'

        hist_calls: dict[str, int] = {p: 0 for p in (p_ok, p_rec1, p_rec2, p_403, p_stuck)}
        ranked_calls: dict[str, int] = {p: 0 for p in (p_ok, p_rec1, p_rec2, p_403, p_stuck)}
        log_lines: list[str] = []

        gameflow = {
            'phase': 'InProgress',
            'gameData': {
                'queue': {'id': 420, 'type': 'RANKED_SOLO_5x5', 'gameMode': 'CLASSIC'},
                'teamOne': [
                    {'puuid': p_ok, 'championId': 64, 'selectedPosition': 'JUNGLE'},
                    {'puuid': p_rec1, 'championId': 122, 'selectedPosition': 'TOP'},
                    {'puuid': p_rec2, 'championId': 103, 'selectedPosition': 'MIDDLE'},
                    {'puuid': p_403, 'championId': 222, 'selectedPosition': 'BOTTOM'},
                    {'puuid': p_stuck, 'championId': 412, 'selectedPosition': 'UTILITY'},
                ],
                'teamTwo': [],
            },
        }

        def handler(req):
            if '/lol-gameflow/v1/session' in req.full_url:
                return _FakeJsonResponse(gameflow)
            if '/liveclientdata/playerlist' in req.full_url:
                return _FakeJsonResponse([])
            if '/lol-ranked/v1/ranked-stats/' in req.full_url:
                for p in ranked_calls:
                    if p in req.full_url:
                        ranked_calls[p] += 1
                return _FakeJsonResponse(self._ranked_payload(tier='PLATINUM', division='I', lp=66, wins=35, losses=0))
            if '/lol-match-history/' in req.full_url:
                for p in hist_calls:
                    if p in req.full_url:
                        hist_calls[p] += 1
                        c = hist_calls[p]
                        if p == p_ok:
                            return _FakeJsonResponse(
                                self._history_games(p, 64, total=10, champ_games=2, wins=6,
                                                    shared_game_ids=(91001, 91002, 91003), lane='JUNGLE')
                            )
                        if p == p_rec1:
                            if c == 1:
                                raise TimeoutError('transient timeout')
                            return _FakeJsonResponse(
                                self._history_games(p, 122, total=10, champ_games=8, wins=7,
                                                    shared_game_ids=(91001, 91002, 91003), lane='TOP')
                            )
                        if p == p_rec2:
                            if c == 1:
                                raise urllib.error.HTTPError(req.full_url, 503, 'Service Unavailable', {}, None)
                            # 10 middle games on champion 86 -> 0 games on current Ahri(103) -> 首秀
                            return _FakeJsonResponse(
                                self._history_games(p, 103, total=10, champ_games=0, wins=5, lane='MIDDLE')
                            )
                        if p == p_403:
                            raise urllib.error.HTTPError(req.full_url, 403, 'Forbidden', {}, None)
                        if p == p_stuck:
                            raise TimeoutError('persistent timeout')
            raise AssertionError(req.full_url)

        client = rs.LocalRankedClient(
            port_token_fn=lambda: ('55555', secret_tok),
            opener=_FakeOpener(handler),
            max_workers=2,
            jitter_range=(0.0, 0.0),
            clock=lambda: now[0],
            sleep=lambda _: None,
            log_fn=log_lines.append,
        )
        svc = rs.RankedStatsService(
            client=client,
            retry_delays=(8.0, 20.0),
            clock=lambda: now[0],
        )
        try:
            # Round 1: initial fetch publishes snapshot immediately with tiers intact and 3 pending players
            svc.request_match(('m', 1), self_champion_id=64, min_interval=0.0)
            for _ in range(50):
                if svc.current() is not None and not svc._in_flight:
                    break
                time.sleep(0.01)
            snap1 = svc.current()
            self.assertIsNotNone(snap1)
            by_p = {r['puuid']: r for r in snap1['teamOne']}
            self.assertEqual(by_p[p_rec1]['tierLabel'], '铂金I 66LP')
            self.assertTrue(by_p[p_rec1]['historyPending'])
            self.assertIsNone(by_p[p_rec1]['kda'])
            self.assertIsNone(by_p[p_rec1]['archetypeTag'])
            self.assertEqual(by_p[p_ok]['premadeLabel'], '')
            self.assertFalse(by_p[p_403]['historyPending'])

            # Before 8s retry delay -> does NOT launch retry yet
            now[0] += 5.0
            svc.request_match(('m', 1), self_champion_id=64, min_interval=0.0)
            time.sleep(0.02)
            self.assertEqual(hist_calls[p_rec1], 1)

            # Past 8s delay -> Retry 1 runs ONLY for the 3 pending players (0 extra calls for p_ok/p_403, 0 extra ranked!)
            now[0] += 4.0
            svc.request_match(('m', 1), self_champion_id=64, min_interval=0.0)
            for _ in range(50):
                if not svc._in_flight and hist_calls[p_rec1] >= 2:
                    break
                time.sleep(0.01)
            snap2 = svc.current()
            by_p2 = {r['puuid']: r for r in snap2['teamOne']}
            self.assertFalse(by_p2[p_rec1]['historyPending'])
            self.assertIsNotNone(by_p2[p_rec1]['kda'])
            self.assertEqual(by_p2[p_rec1]['archetypeTag'], '绝活')
            self.assertEqual(by_p2[p_rec1]['premadeLabel'], '双排')
            self.assertEqual(by_p2[p_ok]['premadeLabel'], '双排')
            self.assertEqual(by_p2[p_rec2]['archetypeTag'], '首秀')
            self.assertFalse(by_p2[p_rec2]['historyPending'])
            self.assertTrue(by_p2[p_stuck]['historyPending'])
            # Already-resolved players (p_ok, p_403) were NOT re-queried; ranked-stats was NOT re-queried!
            self.assertEqual(hist_calls[p_ok], 1)
            self.assertEqual(hist_calls[p_403], 1)
            self.assertTrue(all(v == 1 for v in ranked_calls.values()))

            # Past 20s second retry delay -> Retry 2 runs ONLY for p_stuck
            now[0] += 21.0
            svc.request_match(('m', 1), self_champion_id=64, min_interval=0.0)
            for _ in range(50):
                if not svc._in_flight and hist_calls[p_stuck] >= 3:
                    break
                time.sleep(0.01)
            self.assertEqual(hist_calls[p_stuck], 3)
            self.assertEqual(hist_calls[p_rec1], 2)

            # Max 2 retries reached -> advancing clock 100s triggers ZERO additional retries!
            now[0] += 100.0
            svc.request_match(('m', 1), self_champion_id=64, min_interval=0.0)
            time.sleep(0.03)
            self.assertEqual(hist_calls[p_stuck], 3)

            # Verify sanitized batch summary logs: 3 lines (initial + retry1 + retry2), zero sensitive leaks!
            self.assertEqual(len(log_lines), 3)
            self.assertIn('ranked200=5/5', log_lines[0])
            self.assertIn('history200=1/5', log_lines[0])
            self.assertIn('timeout=2', log_lines[0])
            self.assertIn('h403=1', log_lines[0])
            self.assertIn('err={503:1}', log_lines[0])
            self.assertIn('pending=3', log_lines[0])
            self.assertIn('match(补拉1)', log_lines[1])
            self.assertIn('history200=3/5', log_lines[1])
            self.assertIn('pending=1', log_lines[1])
            self.assertIn('match(补拉2)', log_lines[2])
            for line in log_lines:
                self.assertNotIn(secret_tok, line)
                for p in (p_ok, p_rec1, p_rec2, p_403, p_stuck):
                    self.assertNotIn(p, line)
        finally:
            svc.close()

    def test_bp_transient_timeout_recovers_in_bp_retry_and_never_poisons_match_phase(self):
        now = [50.0]
        p_ally = 'bbbb2000-0000-0000-0000-000000000001'
        hist_attempts = [0]

        cs_session = {
            'localPlayerCellId': 0,
            'myTeam': [
                {'cellId': 0, 'puuid': p_ally, 'championId': 157, 'nameVisibilityType': 'VISIBLE'},
            ],
        }
        gf_session = {
            'phase': 'GameStart',
            'gameData': {
                'queue': {'id': 440, 'type': 'RANKED_FLEX_SR', 'gameMode': 'CLASSIC'},
                'teamOne': [{'puuid': p_ally, 'championId': 157, 'selectedPosition': 'MIDDLE'}],
                'teamTwo': [],
            },
        }

        def handler(req):
            if '/lol-champ-select/v1/session' in req.full_url:
                return _FakeJsonResponse(cs_session)
            if '/lol-gameflow/v1/session' in req.full_url:
                return _FakeJsonResponse(gf_session)
            if '/liveclientdata/playerlist' in req.full_url:
                return _FakeJsonResponse([])
            if '/lol-ranked/v1/ranked-stats/' in req.full_url:
                return _FakeJsonResponse(self._ranked_payload(tier='GOLD', division='I', lp=88))
            if '/lol-match-history/' in req.full_url:
                hist_attempts[0] += 1
                if hist_attempts[0] == 1:
                    raise TimeoutError('BP transient timeout')
                return _FakeJsonResponse(
                    self._history_games(p_ally, 157, total=10, champ_games=7, wins=6, lane='MIDDLE')
                )
            raise AssertionError(req.full_url)

        # Scenario A: BP times out -> enters match immediately -> match fetches clean history (no poison cache!)
        client_a = rs.LocalRankedClient(
            port_token_fn=lambda: ('55555', 'tok'),
            opener=_FakeOpener(handler),
            jitter_range=(0.0, 0.0),
            clock=lambda: now[0],
            sleep=lambda _: None,
        )
        bp_res = client_a.query_champ_select(session=cs_session, queue_id=440)
        self.assertTrue(bp_res['allies'][0]['historyPending'])
        self.assertNotIn(p_ally, client_a._puuid_cache)
        match_res = client_a.query_match(gameflow_session=gf_session, live_playerlist=[], self_puuid=p_ally)
        self.assertFalse(match_res['teamOne'][0]['historyPending'])
        self.assertEqual(match_res['teamOne'][0]['archetypeTag'], '绝活')
        self.assertIsNotNone(match_res['teamOne'][0]['kda'])

        # Scenario B: BP times out -> stays in BP -> bounded BP retry recovers history!
        hist_attempts[0] = 0
        client_b = rs.LocalRankedClient(
            port_token_fn=lambda: ('55555', 'tok'),
            opener=_FakeOpener(handler),
            jitter_range=(0.0, 0.0),
            clock=lambda: now[0],
            sleep=lambda _: None,
        )
        svc_b = rs.RankedStatsService(client=client_b, bp_retry_delays=(8.0, 20.0), clock=lambda: now[0])
        try:
            svc_b.request_champ_select(440, ('bp', 1), anonymous=False, min_interval=0.0)
            for _ in range(50):
                if svc_b.current() is not None and not svc_b._in_flight:
                    break
                time.sleep(0.01)
            self.assertTrue(svc_b.current()['allies'][0]['historyPending'])
            now[0] += 9.0
            svc_b.request_champ_select(440, ('bp', 1), anonymous=False, min_interval=0.0)
            for _ in range(50):
                if not svc_b._in_flight and not svc_b.current()['allies'][0]['historyPending']:
                    break
                time.sleep(0.01)
            self.assertFalse(svc_b.current()['allies'][0]['historyPending'])
            self.assertEqual(svc_b.current()['allies'][0]['archetypeTag'], '绝活')
        finally:
            svc_b.close()

    def test_overlay_tab_redraws_automatically_when_retry_completes_kda_and_archetype(self):
        from unittest.mock import MagicMock, patch
        import overlay as ov
        import ranked_stats_views as rv

        sh = ov.Shower.__new__(ov.Shower)
        sh.settings = MagicMock(
            ranked_stats_enabled=True,
            ranked_mode_enabled=True,
            ranked_spell_stopwatch_enabled=False,
        )
        fake_panel = MagicMock()
        fake_panel.visible = True
        fake_panel.show_decoration.return_value = True
        sh.ranked_tab_panel = fake_panel
        sh.ranked_tab_key = None
        sh.ranked_bp_final_lanes = None
        sh.ranked_loading_roster_cache = None
        sh.hide_ranked_tab = MagicMock()
        sh.hide_ranked_tab_timers = MagicMock()

        snap_state = {
            'cur': {
                'phase': 'match', 'queueId': 420, 'isRanked': True,
                'teamOne': [{
                    'championId': 122, 'position': 'top', 'status': 'ok', 'tierLabel': '钻石III 42LP',
                    'primaryRank': {'tier': 'DIAMOND', 'division': 'III', 'lp': 42, 'wins': 30, 'losses': 25, 'games': 55, 'winRate': 0.5455, 'lossesKnown': True},
                    'kda': None, 'champGames': 0, 'champWinRate': None, 'streakTag': '',
                    'premadeGroupId': None, 'premadeLabel': '', 'archetypeTag': None, 'historyPending': True,
                }],
                'teamTwo': [],
            }
        }
        fake_svc = MagicMock()
        fake_svc.request_match.side_effect = lambda *_a, **_kw: snap_state['cur']
        fake_svc.request_live_item_gold.return_value = None
        fake_svc.current_live_playerlist.return_value = None
        sh._ranked_stats_service = lambda: fake_svc

        owner = MagicMock(target_hwnd=2001, target_rect=(0, 0, 1920, 1080), mon={'left': 0, 'top': 0, 'width': 1920, 'height': 1080})
        st = {'state': 'in_game', 'queueId': 420, 'heroId': 122, 'gameMode': 'CLASSIC'}

        render_snapshots = []
        orig_render = rv.render_tab_ranked_board

        def _spy_render(t1, t2, *args, **kwargs):
            render_snapshots.append((t1[0].get('kda'), t1[0].get('archetypeTag'), t1[0].get('historyPending')))
            return orig_render(t1, t2, *args, **kwargs)

        with patch('ranked_stats_views.render_tab_ranked_board', side_effect=_spy_render):
            sh.refresh_ranked_tab(owner, st, True, True, fresh=True)
            self.assertEqual(len(render_snapshots), 1)
            self.assertEqual(render_snapshots[0], (None, None, True))
            # Retry finishes and fills KDA + champGames (even if tier/season WR unchanged) -> MUST redraw!
            snap_state['cur'] = {
                'phase': 'match', 'queueId': 420, 'isRanked': True,
                'teamOne': [{
                    'championId': 122, 'position': 'top', 'status': 'ok', 'tierLabel': '钻石III 42LP',
                    'primaryRank': {'tier': 'DIAMOND', 'division': 'III', 'lp': 42, 'wins': 30, 'losses': 25, 'games': 55, 'winRate': 0.5455, 'lossesKnown': True},
                    'kda': 4.2, 'champGames': 9, 'champWinRate': 0.67, 'streakTag': '3连胜',
                    'premadeGroupId': None, 'premadeLabel': '', 'archetypeTag': '绝活', 'historyPending': False,
                }],
                'teamTwo': [],
            }
            sh.refresh_ranked_tab(owner, st, True, True, fresh=True)
            self.assertEqual(len(render_snapshots), 2)
            self.assertEqual(render_snapshots[1], (4.2, '绝活', False))


if __name__ == '__main__':
    unittest.main()
