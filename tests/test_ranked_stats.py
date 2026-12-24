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

    def test_loading_frameless_render_multi_resolution_and_zero_overlap(self):
        """Frameless typography stays strictly left of portrait across 1080p/2K/4K with no hard box."""
        import numpy as np
        import ranked_stats_views as rv

        team = self._sample_team()
        for width, height in ((1920, 1080), (2560, 1440), (3840, 2160), (1280, 720), (2560, 1080)):
            scale, centers, tops = rv.loading_card_positions(width, height)
            offset_x = round(rv.LOAD_READOUT_OFFSET * scale)
            cell_w = max(48, round(rv.LOAD_READOUT_WIDTH * scale))
            for side in (0, 1):
                with self.subTest(resolution=(width, height), side=side):
                    rendered = rv.render_loading_ranked_row(team, width, height, side)
                    self.assertIsNotNone(rendered)
                    img, (ax, ay) = rendered
                    self.assertEqual(ay, tops[side])
                    self.assertLess(ay + img.height, tops[side] + round(93 * scale))
                    self.assertGreaterEqual(ax, 0)
                    self.assertLessEqual(ax + img.width, width)

                    rgba = np.asarray(img)
                    alpha = rgba[:, :, 3]
                    # Frameless guarantee: transparent corners and sparse glyph-only alpha (never opaque box)
                    self.assertEqual(int(alpha[0, 0]), 0)
                    self.assertEqual(int(alpha[-1, 0]), 0)
                    self.assertEqual(int(alpha[0, -1]), 0)
                    self.assertEqual(int(alpha[-1, -1]), 0)
                    self.assertLess(float((alpha > 0).mean()), 0.22)

                    # Every single card cell has ink strictly inside left-of-portrait safe pocket
                    # [center - 246*scale, center - 60*scale], never hitting left border or portrait circle.
                    ys, xs = np.nonzero(alpha > 0)
                    occ_x = xs + ax
                    for idx, center in enumerate(centers):
                        cell_left = center - offset_x - cell_w // 2 - ax
                        # Cell corners must remain transparent (proves zero rectangular card frame!)
                        self.assertEqual(int(alpha[0, max(0, cell_left)]), 0)
                        self.assertEqual(int(alpha[-1, min(img.width - 1, cell_left + cell_w - 1)]), 0)

                        near = occ_x[np.abs(occ_x - center) < 250 * scale]
                        self.assertGreater(near.size, 10, f'slot {idx} should render visible text')
                        self.assertGreaterEqual(int(near.min()), round(center - 246 * scale) - 1)
                        self.assertLessEqual(int(near.max()), round(center - 60 * scale) + 1)

                        # Non-hidden players have both primary and secondary lines rendered
                        if idx < 4:
                            cell_alpha = alpha[:, max(0, cell_left):min(img.width, cell_left + cell_w)]
                            mid = cell_alpha.shape[0] // 2
                            self.assertTrue(cell_alpha[:mid].any(), f'slot {idx} missing top line')
                            self.assertTrue(cell_alpha[mid:].any(), f'slot {idx} missing bottom line')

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

        # P1-2: 403 and 2 consecutive TimeoutErrors trigger throttled _rediscover_credentials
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
                (200, {'ok': 1}),
                TimeoutError('t1'),
                TimeoutError('t2'),
                (200, {'ok': 2}),
            ]),
            clock=lambda: now[0],
            sleep=lambda s: None,
            jitter_range=(0.0, 0.0),
        )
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


if __name__ == '__main__':
    unittest.main()
