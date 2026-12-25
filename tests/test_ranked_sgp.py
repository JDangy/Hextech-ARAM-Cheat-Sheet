"""Comprehensive unit tests for CN SGP pure-ranked match-history channel,
smart micro-badges (`补(主玩位)` / `红温` / `核心`), settings hot-toggle,
desensitized logging, and multi-resolution Tab collision safety.
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.append(str(ROOT / 'src'))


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
import ranked_insights as ri
import ranked_sgp as sgp
import ranked_stats as rs
import ranked_stats_views as rv

PUUID_TARGET = 'aaaa1111-2222-3333-4444-555566667777'
PUUID_ALLY_1 = 'bbbb1111-2222-3333-4444-555566667771'
PUUID_ALLY_2 = 'bbbb1111-2222-3333-4444-555566667772'
PUUID_ALLY_3 = 'bbbb1111-2222-3333-4444-555566667773'
PUUID_ALLY_4 = 'bbbb1111-2222-3333-4444-555566667774'
SECRET_TOKEN = 'eyJhbGciOiJSUzI1NiJ9.super-secret-sgp-token-do-not-log.sig'


class _FakeResp:
    def __init__(self, payload, status: int = 200):
        self.status = status
        raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self._buf = io.BytesIO(raw)

    def read(self, *args):
        return self._buf.read(*args)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _RecordingOpener:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[tuple[str, str, dict[str, str]]] = []
        self.lock = threading.Lock()
        self.active = 0
        self.max_active = 0

    def open(self, req, timeout=6.0):
        with self.lock:
            self.calls.append((req.get_method(), req.full_url, dict(req.header_items())))
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            return self._handler(req)
        finally:
            with self.lock:
                self.active -= 1


def _make_hn1_sgp_game(
    *,
    game_id: int,
    queue_id: int = 420,
    creation_ms: int = 1_760_000_000_000,
    duration_sec: int = 1800,
    end_ms: int | None = None,
    puuid: str = PUUID_TARGET,
    champion_id: int = 122,
    team_position: str = 'TOP',
    win: bool = True,
    kills: int = 8,
    deaths: int = 2,
    assists: int = 7,
    dmg_to_champs: int = 26000,
    gold_earned: int = 13500,
    vision_score: int = 24,
    include_challenges: bool = True,
    team_dmg_pct: float = 0.30,
    kp: float = 0.60,
    vpm: float = 0.80,
    early_surrender: bool = False,
    was_severe: bool = False,
    was_afk: bool = False,
    enemy_missing_pings: int = 0,
    ally_puuids: tuple[str, ...] = (PUUID_ALLY_1, PUUID_ALLY_2, PUUID_ALLY_3, PUUID_ALLY_4),
) -> dict:
    """Build a realistic desensitized HN1 SGP SUMMARY game entry matching live-verified structure."""
    actual_end = end_ms if end_ms is not None else creation_ms + duration_sec * 1000
    target_part = {
        'puuid': puuid,
        'summonerId': 90001,
        'teamId': 100,
        'championId': champion_id,
        'teamPosition': team_position,
        'win': win,
        'kills': kills,
        'deaths': deaths,
        'assists': assists,
        'goldEarned': gold_earned,
        'visionScore': vision_score,
        'totalDamageDealtToChampions': dmg_to_champs,
        'gameEndedInEarlySurrender': early_surrender,
        'teamEarlySurrendered': early_surrender,
        'wasSevereTransgressor': was_severe,
        'wasAfk': was_afk,
        'enemyMissingPings': enemy_missing_pings,
    }
    if include_challenges:
        target_part['challenges'] = {
            'teamDamagePercentage': team_dmg_pct,
            'killParticipation': kp,
            'visionScorePerMinute': vpm,
        }
    allies = [
        {
            'puuid': ap,
            'summonerId': 90010 + idx,
            'teamId': 100,
            'championId': 10 + idx,
            'teamPosition': ('JUNGLE', 'MIDDLE', 'BOTTOM', 'UTILITY')[idx % 4],
            'win': win,
            'kills': 4,
            'deaths': 4,
            'assists': 6,
            'goldEarned': 11000,
            'visionScore': 20,
            'totalDamageDealtToChampions': 16000,
            'gameEndedInEarlySurrender': early_surrender,
        }
        for idx, ap in enumerate(ally_puuids)
    ]
    enemies = [
        {
            'puuid': f'eeee0000-0000-0000-0000-00000000000{idx}',
            'summonerId': 91000 + idx,
            'teamId': 200,
            'championId': 50 + idx,
            'teamPosition': ('TOP', 'JUNGLE', 'MIDDLE', 'BOTTOM', 'UTILITY')[idx],
            'win': not win,
            'kills': 3,
            'deaths': 5,
            'assists': 5,
            'goldEarned': 10500,
            'visionScore': 18,
            'totalDamageDealtToChampions': 14000,
            'gameEndedInEarlySurrender': early_surrender,
        }
        for idx in range(5)
    ]
    all_parts = [target_part, *allies, *enemies]
    return {
        'metadata': {
            'tags': ['ranked', f'q_{queue_id}', '_prefix'],
            'participants': [p['puuid'] for p in all_parts],
            'timestamp': '2026-12-25T12:00:00Z',
            'private': False,
            'match_id': f'HN1_{game_id}',
        },
        'json': {
            'gameCreation': creation_ms,
            'gameDuration': duration_sec,
            'gameEndTimestamp': actual_end,
            'gameId': game_id,
            'queueId': queue_id,
            'participants': all_parts,
        },
    }


class SgpChannelAndParsingTests(unittest.TestCase):
    def test_region_endpoint_mapping_and_url_hard_redlines(self):
        # All 8 CN regions + PBE/PREPBE + TENCENT_ prefix & case insensitivity
        for region in ('HN1', 'HN10', 'NJ100', 'GZ100', 'CQ100', 'TJ100', 'TJ101', 'BGP2', 'PBE', 'PREPBE'):
            self.assertEqual(sgp.normalize_sgp_platform(region), region)
            self.assertEqual(sgp.normalize_sgp_platform(region.lower()), region)
            self.assertEqual(sgp.normalize_sgp_platform(f'TENCENT_{region}'), region)
            self.assertEqual(sgp.normalize_sgp_platform(f'tencent_{region.lower()}'), region)
            self.assertTrue(sgp.sgp_host_for_platform(region).startswith('https://'))
        self.assertIsNone(sgp.normalize_sgp_platform('KR'))
        self.assertIsNone(sgp.sgp_host_for_platform('NA1'))

        # Queue tag mapping
        self.assertEqual(sgp.sgp_tag_for_queue(420), 'q_420')
        self.assertEqual(sgp.sgp_tag_for_queue(440), 'q_440')
        self.assertEqual(sgp.sgp_tag_for_queue(3140), 'q_420')
        self.assertEqual(sgp.sgp_tag_for_queue(None), 'q_420')

        # Hard redline: ONLY SUMMARY GET allowed; DETAILS / replay / leagues-ledge / POST rejected
        ok = f'https://hn1-k8s-sgp.lol.qq.com:21019/match-history-query/v1/products/lol/player/{PUUID_TARGET}/SUMMARY?startIndex=0&count=25&tag=q_420'
        self.assertEqual(sgp.validate_sgp_remote_url(ok, 'GET'), ok)
        for bad_method in ('POST', 'PUT', 'DELETE', 'PATCH'):
            with self.assertRaises(ValueError):
                sgp.validate_sgp_remote_url(ok, bad_method)
        for forbidden_url in (
            f'https://hn1-k8s-sgp.lol.qq.com:21019/match-history-query/v1/products/lol/player/{PUUID_TARGET}/DETAILS',
            f'https://hn1-k8s-sgp.lol.qq.com:21019/match-history-query/v1/products/lol/player/{PUUID_TARGET}/replay',
            'https://hn1-k8s-sgp.lol.qq.com:21019/leagues-ledge/v2/rankedStats/puuid/foo',
            f'https://evil.example.com:21019/match-history-query/v1/products/lol/player/{PUUID_TARGET}/SUMMARY',
            f'http://hn1-k8s-sgp.lol.qq.com:21019/match-history-query/v1/products/lol/player/{PUUID_TARGET}/SUMMARY',
            f'https://hn1-k8s-sgp.lol.qq.com:21019/match-history-query/v1/products/lol/player/../DETAILS/SUMMARY',
        ):
            with self.assertRaises(ValueError, msg=forbidden_url):
                sgp.validate_sgp_remote_url(forbidden_url, 'GET')

    def test_parse_real_hn1_sgp_summary_and_fallback_share_calculations(self):
        base_ms = 1_760_000_000_000
        payload = {
            'games': [
                # Game 1: valid ranked with challenges
                _make_hn1_sgp_game(
                    game_id=1001, queue_id=420, creation_ms=base_ms - 3_600_000, duration_sec=1800,
                    champion_id=122, team_position='TOP', win=True, kills=10, deaths=2, assists=6,
                    dmg_to_champs=30000, gold_earned=15000, vision_score=24,
                    include_challenges=True, team_dmg_pct=0.31, kp=0.64, vpm=0.80,
                ),
                # Game 2: valid ranked WITHOUT challenges -> fallback computes team shares from same-team participants!
                _make_hn1_sgp_game(
                    game_id=1002, queue_id=420, creation_ms=base_ms - 7_200_000, duration_sec=1800,
                    champion_id=122, team_position='TOP', win=True, kills=8, deaths=2, assists=8,
                    dmg_to_champs=32000, gold_earned=14000, vision_score=30,
                    include_challenges=False,
                ),
                # Game 3: remake (<240s) -> filtered out!
                _make_hn1_sgp_game(
                    game_id=1003, queue_id=420, creation_ms=base_ms - 9_000_000, duration_sec=190,
                    win=False,
                ),
                # Game 4: early surrender -> filtered out!
                _make_hn1_sgp_game(
                    game_id=1004, queue_id=420, creation_ms=base_ms - 10_000_000, duration_sec=600,
                    win=False, early_surrender=True,
                ),
                # Game 5: ARAM (450) -> filtered out!
                _make_hn1_sgp_game(
                    game_id=1005, queue_id=450, creation_ms=base_ms - 12_000_000, duration_sec=1200,
                    win=False,
                ),
            ]
        }
        res = sgp.parse_sgp_summary_response(payload, PUUID_TARGET.upper(), champion_id=122, now_ms=base_ms)
        self.assertEqual(res['recentGames'], 2)
        self.assertEqual(res['recentWins'], 2)
        self.assertEqual(res['teamShareGames'], 2)
        # Game 2 fallback check:
        # dmg_share = 32000 / (32000 + 4*16000) = 32000 / 96000 = 0.3333
        # kp = (8+8) / (8 + 4*4) = 16 / 24 = 0.6667
        # vpm = 30 / (1800/60) = 1.0
        # gold_share = 14000 / (14000 + 4*11000) = 14000 / 58000 = 0.2414
        # dmgPerGold = 0.3333 / 0.2414 = 1.3809
        rec2 = res['records'][1]
        self.assertAlmostEqual(rec2['teamDamagePercentage'], 32000 / 96000, places=3)
        self.assertAlmostEqual(rec2['killParticipation'], 16 / 24, places=3)
        self.assertAlmostEqual(rec2['visionScorePerMinute'], 1.0, places=3)
        self.assertAlmostEqual(rec2['teamGoldPercentage'], 14000 / 58000, places=3)
        self.assertAlmostEqual(rec2['dmgPerGold'], (32000 / 96000) / (14000 / 58000), places=2)
        # Same-team (gameId, teamId) pairs exclude remakes/early-surrenders while retaining valid non-TFT queues
        self.assertEqual(res['recentSameTeamGames'], ((1001, 100), (1002, 100), (1005, 100)))
        self.assertEqual(len(res['records'][0]['sameTeamPuuids']), 5)

    def test_token_120s_cache_401_single_retry_429_backoff_and_platform_fallback(self):
        now = [1000.0]
        slept: list[float] = []
        tok_seq = [f'{SECRET_TOKEN}-v1', f'{SECRET_TOKEN}-v2']
        tok_fetches = [0]
        sgp_attempts = [0]

        def lcu_handler(req):
            if '/lol-chat/v1/me' in req.full_url:
                return _FakeResp({'platformId': ''})  # triggers fallback to rso-auth
            if '/lol-rso-auth/v1/authorization' in req.full_url:
                return _FakeResp({'currentPlatformId': 'TENCENT_HN1'})
            if '/entitlements/v1/token' in req.full_url:
                idx = min(tok_fetches[0], len(tok_seq) - 1)
                tok_fetches[0] += 1
                return _FakeResp({'accessToken': tok_seq[idx]})
            raise AssertionError(req.full_url)

        def sgp_handler(req):
            sgp_attempts[0] += 1
            auth = req.get_header('Authorization')
            if sgp_attempts[0] == 1:
                self.assertEqual(auth, f'Bearer {SECRET_TOKEN}-v1')
                raise urllib.error.HTTPError(req.full_url, 401, 'Unauthorized', {}, None)
            if sgp_attempts[0] == 2:
                # Automatically refreshed token and retried ONCE!
                self.assertEqual(auth, f'Bearer {SECRET_TOKEN}-v2')
                return _FakeResp({'games': [_make_hn1_sgp_game(game_id=2001)]})
            if sgp_attempts[0] == 3:
                # Reuses cached v2 token within 120s!
                self.assertEqual(auth, f'Bearer {SECRET_TOKEN}-v2')
                return _FakeResp({'games': [_make_hn1_sgp_game(game_id=2002)]})
            if sgp_attempts[0] == 4:
                raise urllib.error.HTTPError(req.full_url, 429, 'Too Many Requests', {}, None)
            raise AssertionError('Should be blocked by 429 backoff')

        lcu_opener = _RecordingOpener(lcu_handler)
        sgp_opener = _RecordingOpener(sgp_handler)
        cli = sgp.SgpClient(
            port_token_fn=lambda: ('51234', 'lcu-secret'),
            lcu_opener=lcu_opener,
            sgp_opener=sgp_opener,
            min_interval=0.12,
            token_ttl=120.0,
            clock=lambda: now[0],
            sleep=lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)),
        )

        # 1st call: 401 -> refresh token -> retry 1x -> 200
        st1, d1 = cli.fetch_ranked_summary(PUUID_TARGET, queue_id=420, count=25)
        self.assertEqual(st1, 200)
        self.assertEqual(len(d1['games']), 1)
        self.assertEqual(tok_fetches[0], 2)
        self.assertEqual(sgp_attempts[0], 2)
        # Spacing >= 120ms enforced between attempts
        self.assertTrue(any(s >= 0.12 - 1e-6 for s in slept))

        # 2nd call within 120s: reuses cached token (tok_fetches stays 2)
        now[0] += 30.0
        st2, _ = cli.fetch_ranked_summary(PUUID_TARGET, queue_id=420, count=25)
        self.assertEqual(st2, 200)
        self.assertEqual(tok_fetches[0], 2)

        # 3rd call hits 429 -> enters backoff; 4th call immediately returns 429 without hitting network!
        now[0] += 1.0
        st3, d3 = cli.fetch_ranked_summary(PUUID_TARGET, queue_id=420, count=25)
        self.assertEqual(st3, 429)
        self.assertIsNone(d3)
        self.assertTrue(cli.in_backoff())
        st4, d4 = cli.fetch_ranked_summary(PUUID_TARGET, queue_id=420, count=25)
        self.assertEqual(st4, 429)
        self.assertIsNone(d4)
        self.assertEqual(sgp_attempts[0], 4)  # zero extra network hit while in backoff!

    def test_seamless_fallback_to_lcu_on_disabled_error_or_440_empty_and_clean_logs(self):
        logs: list[str] = []
        sgp_enabled_box = [True]
        lcu_history_calls: list[str] = []
        sgp_calls: list[str] = []
        mode = ['ok_sgp']  # 'ok_sgp' | 'sgp_500' | 'sgp_440_empty'

        def lcu_handler(req):
            url = req.full_url
            if '/lol-chat/v1/me' in url:
                return _FakeResp({'platformId': 'HN1'})
            if '/entitlements/v1/token' in url:
                return _FakeResp({'accessToken': SECRET_TOKEN})
            if '/lol-ranked/v1/ranked-stats/' in url:
                return _FakeResp({
                    'queueMap': {
                        'RANKED_SOLO_5x5': {'tier': 'EMERALD', 'division': 'I', 'leaguePoints': 55, 'wins': 30, 'losses': 20},
                        'RANKED_FLEX_SR': {'tier': 'DIAMOND', 'division': 'IV', 'leaguePoints': 18, 'wins': 20, 'losses': 14},
                    }
                })
            if '/lol-match-history/' in url:
                lcu_history_calls.append(url)
                return _FakeResp({
                    'games': {
                        'games': [
                            {
                                'gameId': 8801, 'queueId': 440, 'gameCreation': 1_760_000_000_000,
                                'gameDuration': 1800,
                                'participants': [{
                                    'puuid': PUUID_TARGET, 'teamId': 100, 'championId': 122,
                                    'teamPosition': 'TOP',
                                    'stats': {'win': True, 'kills': 7, 'deaths': 2, 'assists': 8},
                                }],
                            }
                        ]
                    }
                })
            raise AssertionError(url)

        def sgp_handler(req):
            sgp_calls.append(req.full_url)
            if mode[0] == 'sgp_500':
                raise urllib.error.HTTPError(req.full_url, 503, 'Unavailable', {}, None)
            if mode[0] == 'sgp_440_empty':
                return _FakeResp({'games': []})
            return _FakeResp({'games': [_make_hn1_sgp_game(game_id=9001, queue_id=420)]})

        lcu_opener = _RecordingOpener(lcu_handler)
        sgp_opener = _RecordingOpener(sgp_handler)
        sgp_cli = sgp.SgpClient(
            port_token_fn=lambda: ('51234', 'lcu-tok'),
            lcu_opener=lcu_opener,
            sgp_opener=sgp_opener,
            min_interval=0.0,
        )
        client = rs.LocalRankedClient(
            port_token_fn=lambda: ('51234', 'lcu-tok'),
            opener=lcu_opener,
            sgp_client=sgp_cli,
            sgp_enabled=lambda: sgp_enabled_box[0],
            jitter_range=(0.0, 0.0),
            log_fn=logs.append,
            wall_clock_ms=lambda: 1_760_005_000_000,
        )

        # Case 1: SGP enabled & 200 -> dataSource='sgp', ZERO local /lol-match-history call!
        gf = {
            'phase': 'GameStart',
            'gameData': {
                'queue': {'id': 420, 'type': 'RANKED_SOLO_5x5', 'gameMode': 'CLASSIC'},
                'teamOne': [{'puuid': PUUID_TARGET, 'championId': 122, 'selectedPosition': 'TOP'}],
                'teamTwo': [],
            },
        }
        snap1 = client.query_match(gameflow_session=gf, live_playerlist=[])
        self.assertEqual(snap1['teamOne'][0]['dataSource'], 'sgp')
        self.assertEqual(len(lcu_history_calls), 0)
        self.assertEqual(len(sgp_calls), 1)
        self.assertTrue(any('sgp=1 lcu=0' in ln for ln in logs), logs)

        # Security check: ZERO leakage of token, Authorization, or PUUID in logs!
        all_log_text = '\n'.join(logs)
        self.assertNotIn(SECRET_TOKEN, all_log_text)
        self.assertNotIn('Authorization', all_log_text)
        self.assertNotIn(PUUID_TARGET, all_log_text)

        # Case 2: SGP 440 returns empty list -> automatically falls back to local LCU!
        client._puuid_cache.clear()
        mode[0] = 'sgp_440_empty'
        gf_flex = {
            'phase': 'GameStart',
            'gameData': {
                'queue': {'id': 440, 'type': 'RANKED_FLEX_SR', 'gameMode': 'CLASSIC'},
                'teamOne': [{'puuid': PUUID_TARGET, 'championId': 122, 'selectedPosition': 'TOP'}],
                'teamTwo': [],
            },
        }
        snap2 = client.query_match(gameflow_session=gf_flex, live_playerlist=[])
        self.assertEqual(snap2['teamOne'][0]['dataSource'], 'lcu')
        self.assertEqual(snap2['teamOne'][0]['recentGames'], 1)
        self.assertEqual(len(lcu_history_calls), 1)
        self.assertTrue(any('tag=q_440' in u for u in sgp_calls))

        # Case 3: SGP 503 -> seamless LCU fallback
        client._puuid_cache.clear()
        mode[0] = 'sgp_500'
        snap3 = client.query_match(gameflow_session=gf, live_playerlist=[])
        self.assertEqual(snap3['teamOne'][0]['dataSource'], 'lcu')
        self.assertEqual(len(lcu_history_calls), 2)

        # Case 4: Hot-disable ranked_sgp_enabled=False -> ZERO new SGP calls, pure LCU!
        client._puuid_cache.clear()
        sgp_before = len(sgp_calls)
        sgp_enabled_box[0] = False
        mode[0] = 'ok_sgp'
        snap4 = client.query_match(gameflow_session=gf, live_playerlist=[])
        self.assertEqual(snap4['teamOne'][0]['dataSource'], 'lcu')
        self.assertEqual(len(sgp_calls), sgp_before)
        self.assertTrue(any('sgp=0 lcu=1' in ln for ln in logs))


class SmartBadgesABCTests(unittest.TestCase):
    def test_a_autofill_main_role_and_authoritative_recompute(self):
        # Clear support main (>=4 & >=35%) autofilled to top -> 补(辅)
        self.assertEqual(
            rs.classify_player_archetype(
                recent_ranked_games=12, current_champion_id=122, current_champ_games=0, current_champ_wr=None,
                current_lane='top', recent_role_counts={'utility': 9, 'middle': 3},
            ),
            '补(辅)',
        )
        # Clear jungle main autofilled to bottom -> 补(野)
        self.assertEqual(
            rs.classify_player_archetype(
                recent_ranked_games=10, current_champion_id=222, current_champ_games=0, current_champ_wr=None,
                current_lane='bottom', recent_role_counts={'jungle': 5, 'top': 3, 'middle': 2},
            ),
            '补(野)',
        )
        # Dispersed roles (max 3 < 4 and 3/12 = 0.25 < 0.35) -> falls back to generic 补位
        self.assertEqual(
            rs.classify_player_archetype(
                recent_ranked_games=12, current_champion_id=412, current_champ_games=0, current_champ_wr=None,
                current_lane='utility', recent_role_counts={'top': 3, 'jungle': 3, 'middle': 3, 'bottom': 3},
            ),
            '补位',
        )
        # Main count >= 4 but share < 0.35 (e.g. 4/12 = 33.3%) -> falls back to generic 补位
        self.assertEqual(
            rs.classify_player_archetype(
                recent_ranked_games=12, current_champion_id=412, current_champ_games=0, current_champ_wr=None,
                current_lane='utility', recent_role_counts={'top': 4, 'jungle': 4, 'middle': 4},
            ),
            '补位',
        )
        # Authoritative lane change updates 补(辅) -> None (or vice versa)
        p = {
            'status': 'ok', 'championId': 412, 'position': 'top',
            'recentGames': 12, 'champGames': 3, 'champWinRate': 0.67,
            'recentRoleCounts': {'utility': 10, 'middle': 2},
            'archetypeTag': '补(辅)',
        }
        t1, _ = ri.apply_authoritative_lanes_to_teams([p], [], {'teamOneLanesByChamp': {412: 'utility'}, 'teamTwoLanesByChamp': {}})
        self.assertEqual(t1[0]['position'], 'utility')
        self.assertIsNone(t1[0]['archetypeTag'])

    def test_b_tilt_three_layers_and_zero_ping_dependency(self):
        now_ms = 1_760_050_000_000
        # Helper to build a game ending at `end_ms` with `dur` seconds
        def rec(win, k, d, a, end_ms, dur=1800, severe=False, afk=False, missing_pings=0):
            return {
                'win': win, 'kills': k, 'deaths': d, 'assists': a,
                'gameCreation': (end_ms - dur * 1000) if end_ms is not None else None,
                'gameEndTimestamp': end_ms,
                'gameDuration': dur,
                'wasSevereTransgressor': severe,
                'wasAfk': afk,
                'enemyMissingPings': missing_pings,
            }

        e0 = now_ms - 10 * 60_000       # 10m ago
        e1 = e0 - 30 * 60_000 - 10 * 60_000  # 10m gap between g1 end and g0 start
        e2 = e1 - 30 * 60_000 - 15 * 60_000  # 15m gap between g2 end and g1 start

        # 1. High enemyMissingPings (25 pings/game) with solid play MUST NEVER trigger 红温!
        ping_records = [
            rec(False, 6, 4, 8, e0, missing_pings=25),
            rec(False, 7, 4, 7, e1, missing_pings=25),
            rec(False, 5, 4, 9, e2, missing_pings=25),
            *[rec(True, 6, 4, 8, e2 - (i + 1) * 3_600_000, missing_pings=25) for i in range(5)],
        ]
        self.assertEqual(rs.classify_player_tilt(ping_records, now_ms=now_ms), '')

        # 2. Overnight (>3h ago) loss streak with terrible KDA -> MUST NOT trigger!
        old_e0 = now_ms - (3 * 3600 + 60) * 1000
        old_e1 = old_e0 - 40 * 60_000
        old_e2 = old_e1 - 40 * 60_000
        old_records = [
            rec(False, 0, 12, 1, old_e0),
            rec(False, 1, 11, 1, old_e1),
            rec(False, 0, 10, 2, old_e2),
        ]
        self.assertEqual(rs.classify_player_tilt(old_records, now_ms=now_ms), '')

        # 3. Inter-game gap > 30m (e.g. 45m cool-off) -> MUST NOT trigger!
        spaced_e1 = (e0 - 30 * 60_000) - 45 * 60_000
        spaced_e2 = (spaced_e1 - 30 * 60_000) - 10 * 60_000
        spaced_records = [
            rec(False, 0, 12, 1, e0),
            rec(False, 0, 11, 1, spaced_e1),
            rec(False, 0, 10, 1, spaced_e2),
        ]
        self.assertEqual(rs.classify_player_tilt(spaced_records, now_ms=now_ms), '')

        # 4. Missing timestamps -> conservatively MUST NOT trigger!
        no_ts = [
            rec(False, 0, 12, 1, None),
            rec(False, 0, 12, 1, None),
            rec(False, 0, 12, 1, None),
        ]
        self.assertEqual(rs.classify_player_tilt(no_ts, now_ms=now_ms), '')

        # 5. Positive trigger A: Death spike (>= 8.0 & >= 1.35x overall avg over >= 6 games)
        spike_records = [
            rec(False, 5, 9, 8, e0),
            rec(False, 4, 8, 9, e1),
            rec(False, 5, 9, 7, e2),  # avg_d3 = 8.67, KDA = 1.46 (>=1.3 so only death spike triggers)
            *[rec(True, 7, 3, 8, e2 - (i + 1) * 3_600_000) for i in range(7)],  # overall avg_d = 4.7, 1.35x = 6.35
        ]
        self.assertEqual(rs.classify_player_tilt(spike_records, now_ms=now_ms), '红温')

        # 6. Positive trigger A (< 6 games requires >= 9.0 avg deaths, so 8.33 does NOT trigger but 9.33 DOES)
        small_no = [rec(False, 5, 8, 8, e0), rec(False, 5, 9, 8, e1), rec(False, 5, 8, 8, e2)]
        self.assertEqual(rs.classify_player_tilt(small_no, now_ms=now_ms), '')
        small_yes = [rec(False, 6, 9, 8, e0), rec(False, 6, 10, 8, e1), rec(False, 6, 9, 8, e2)]
        self.assertEqual(rs.classify_player_tilt(small_yes, now_ms=now_ms), '红温')

        # 7. Positive trigger B: 3-game KDA < 1.3 AND avg deaths >= 6.0
        kda_collapse = [
            rec(False, 1, 7, 3, e0),
            rec(False, 2, 6, 3, e1),
            rec(False, 1, 6, 4, e2),  # sum_d=19 (avg 6.33), kda=(4+10)/19=0.74 < 1.3
        ]
        self.assertEqual(rs.classify_player_tilt(kda_collapse, now_ms=now_ms), '红温')

        # 8. Positive trigger C: wasSevereTransgressor or wasAfk in any of the 3 losses
        severe_rec = [
            rec(False, 4, 4, 6, e0, severe=True),
            rec(False, 5, 4, 6, e1),
            rec(False, 4, 3, 7, e2),
        ]
        self.assertEqual(rs.classify_player_tilt(severe_rec, now_ms=now_ms), '红温')
        afk_rec = [
            rec(False, 4, 4, 6, e0),
            rec(False, 5, 4, 6, e1, afk=True),
            rec(False, 4, 3, 7, e2),
        ]
        self.assertEqual(rs.classify_player_tilt(afk_rec, now_ms=now_ms), '红温')

    def test_c_core_role_thresholds_mutual_exclusion_and_team_cap_two(self):
        def make_player(**kw):
            base = {
                'status': 'ok', 'isBot': False, 'tiltTag': '',
                'position': 'middle', 'recentGames': 15, 'recentWinRate': 0.62,
                'teamShareGames': 10, 'kda': 3.6,
                'avgTeamDamageShare': 0.28, 'avgKillParticipation': 0.58,
                'avgVisionPerMin': 0.9, 'avgDmgPerGold': 1.20,
            }
            base.update(kw)
            return base

        # 1. Low winrate (52%) with huge damage MUST NOT qualify
        self.assertIsNone(rs.score_player_core(make_player(recentWinRate=0.52, avgTeamDamageShare=0.35)))
        # 2. Insufficient teamShareGames (< 6) MUST NOT qualify
        self.assertIsNone(rs.score_player_core(make_player(teamShareGames=5)))
        # 3. Mutually exclusive with 红温
        self.assertIsNone(rs.score_player_core(make_player(tiltTag='红温')))
        # 4. Top/Mid/Bot qualifies via dmg_per_gold >= 1.15 & kp >= 0.52 even if raw dmg share is 0.24
        self.assertIsNotNone(rs.score_player_core(make_player(
            position='bottom', avgTeamDamageShare=0.24, avgDmgPerGold=1.18, avgKillParticipation=0.54, kda=3.1,
        )))
        # Without teamGoldPercentage (avgDmgPerGold=None), only avgTeamDamageShare >= 0.26 qualifies
        self.assertIsNone(rs.score_player_core(make_player(
            position='bottom', avgTeamDamageShare=0.24, avgDmgPerGold=None, avgKillParticipation=0.60, kda=3.5,
        )))
        self.assertIsNotNone(rs.score_player_core(make_player(
            position='bottom', avgTeamDamageShare=0.27, avgDmgPerGold=None, avgKillParticipation=0.50, kda=3.1,
        )))
        # 5. Jungle calibrated thresholds: kda >= 3.2, kp >= 0.62, dmg_share >= 0.20
        self.assertIsNone(rs.score_player_core(make_player(
            position='jungle', kda=3.5, avgKillParticipation=0.60, avgTeamDamageShare=0.22,
        )))
        self.assertIsNotNone(rs.score_player_core(make_player(
            position='jungle', kda=3.3, avgKillParticipation=0.64, avgTeamDamageShare=0.21,
        )))
        # 6. Support calibrated thresholds: kda >= 3.5, kp >= 0.65, vision/min >= 1.8 (low dmg share OK!)
        self.assertIsNone(rs.score_player_core(make_player(
            position='utility', kda=4.0, avgKillParticipation=0.68, avgTeamDamageShare=0.09, avgVisionPerMin=1.5,
        )))
        self.assertIsNotNone(rs.score_player_core(make_player(
            position='utility', kda=3.8, avgKillParticipation=0.68, avgTeamDamageShare=0.09, avgVisionPerMin=2.1,
        )))

        # 7. Team-level cap: 4 qualified teammates -> strictly ONLY top 2 receive `核心`!
        team = [
            make_player(championId=122, position='top', recentWinRate=0.68, kda=4.5, avgTeamDamageShare=0.31),
            make_player(championId=64, position='jungle', recentWinRate=0.60, kda=3.4, avgKillParticipation=0.64, avgTeamDamageShare=0.21),
            make_player(championId=103, position='middle', recentWinRate=0.65, kda=4.2, avgTeamDamageShare=0.30),
            make_player(championId=412, position='utility', recentWinRate=0.58, kda=3.6, avgKillParticipation=0.66, avgTeamDamageShare=0.10, avgVisionPerMin=1.9),
            make_player(championId=222, position='bottom', tiltTag='红温', recentWinRate=0.70, kda=5.0, avgTeamDamageShare=0.35),
        ]
        tagged = rs.assign_team_core_tags(team)
        core_champs = [p['championId'] for p in tagged if p['coreTag'] == '核心']
        self.assertEqual(len(core_champs), 2)
        self.assertEqual(set(core_champs), {122, 103})
        # Tilted bottom laner strictly excluded
        self.assertEqual(tagged[4]['coreTag'], '')


class SgpSettingsAndMultiResTabCollisionTests(unittest.TestCase):
    def test_ranked_sgp_enabled_defaults_true_and_reads_false(self):
        self.assertTrue(po.GamePreferences().ranked_sgp_enabled)
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / 'settings.json'
            self.assertTrue(po.read_game_settings(cfg).ranked_sgp_enabled)
            cfg.write_text(json.dumps({'ranked_sgp_enabled': False}), encoding='utf-8')
            self.assertFalse(po.read_game_settings(cfg).ranked_sgp_enabled)
            cfg.write_text(json.dumps({'ranked_sgp_enabled': True}), encoding='utf-8')
            self.assertTrue(po.read_game_settings(cfg).ranked_sgp_enabled)

        # Verify overlay._ranked_stats_service() hot-reads settings.ranked_sgp_enabled dynamically
        sh = overlay.Shower.__new__(overlay.Shower)
        sh.ranked_stats = None
        try:
            sh.settings = po.GamePreferences(ranked_sgp_enabled=True)
            svc = sh._ranked_stats_service()
            self.assertTrue(svc.client._is_sgp_enabled())
            sh.settings = po.GamePreferences(ranked_sgp_enabled=False)
            self.assertFalse(svc.client._is_sgp_enabled())
        finally:
            if getattr(sh, 'ranked_stats', None) is not None:
                sh.ranked_stats.close()

        # Verify overlay render cache keys include tiltTag, coreTag, archetypeTag, dataSource
        ov_src = (ROOT / 'src' / 'overlay.py').read_text(encoding='utf-8')
        for field in ("'tiltTag'", "'coreTag'", "'archetypeTag'", "'dataSource'"):
            self.assertGreaterEqual(ov_src.count(field), 3, f'Expected {field} in BP/Loading/Tab cache keys')

    def test_badge_priority_and_mutual_exclusion_in_views(self):
        # Priority: 红温 > 补(X) > 绝活 > 核心 > 首秀, max 2, 红温 excludes 核心
        p1 = {'status': 'ok', 'tiltTag': '红温', 'archetypeTag': '补(辅)', 'coreTag': '核心'}
        b1 = [lbl for lbl, _ in rv.select_player_micro_badges(p1, max_badges=2)]
        self.assertEqual(b1, ['红温', '补(辅)'])

        p2 = {'status': 'ok', 'tiltTag': '', 'archetypeTag': '绝活', 'coreTag': '核心'}
        b2 = [lbl for lbl, _ in rv.select_player_micro_badges(p2, max_badges=2)]
        self.assertEqual(b2, ['绝活', '核心'])

        p3 = {'status': 'ok', 'tiltTag': '', 'archetypeTag': '补(野)', 'coreTag': '核心'}
        b3 = [lbl for lbl, _ in rv.select_player_micro_badges(p3, max_badges=2)]
        self.assertEqual(b3, ['补(野)', '核心'])

    def test_tab_multi_resolution_and_125_dpi_zero_overlap_for_widest_badge_combos(self):
        # Stress-test widest combinations:
        #   - `双排 + 补(辅)` + `(近25场)` + `KDA · champ`
        #   - `双排 + 绝活 + 核心` + `(近25场)`
        #   - `红温 + 补(野)`
        #   - `隐藏/暂无` with visible item gold
        team_one = [
            {
                'championId': 122, 'position': 'top', 'status': 'ok', 'isSelf': True,
                'tierLabel': '翡翠I 62LP', 'recentGames': 25, 'recentWinRate': 0.64, 'kda': 3.8,
                'champGames': 18, 'champWinRate': 0.67, 'streakTag': '4连胜',
                'premadeGroupId': 1, 'premadeLabel': '双排', 'premadeSize': 2,
                'archetypeTag': '绝活', 'tiltTag': '', 'coreTag': '核心',
                'primaryRank': {'tier': 'EMERALD', 'division': 'I', 'lp': 62, 'games': 0, 'winRate': None, 'lossesKnown': False},
            },
            {
                'championId': 64, 'position': 'jungle', 'status': 'ok', 'isSelf': False,
                'tierLabel': '钻石IV 28LP', 'recentGames': 25, 'recentWinRate': 0.44, 'kda': 1.8,
                'champGames': 2, 'champWinRate': 0.0, 'streakTag': '3连败',
                'premadeGroupId': 1, 'premadeLabel': '双排', 'premadeSize': 2,
                'archetypeTag': '补(辅)', 'tiltTag': '', 'coreTag': '',
                'primaryRank': {'tier': 'DIAMOND', 'division': 'IV', 'lp': 28, 'games': 0, 'winRate': None, 'lossesKnown': False},
            },
            {
                'championId': 103, 'position': 'middle', 'status': 'ok', 'isSelf': False,
                'tierLabel': '翡翠II 48LP', 'recentGames': 25, 'recentWinRate': 0.40, 'kda': 1.1,
                'champGames': 0, 'champWinRate': None, 'streakTag': '4连败',
                'premadeGroupId': None, 'premadeLabel': '', 'premadeSize': 0,
                'archetypeTag': '补(野)', 'tiltTag': '红温', 'coreTag': '',
                'primaryRank': {'tier': 'EMERALD', 'division': 'II', 'lp': 48, 'games': 0, 'winRate': None, 'lossesKnown': False},
            },
            {
                'championId': 222, 'position': 'bottom', 'status': 'ok', 'isSelf': False,
                'tierLabel': '铂金I 82LP', 'recentGames': 25, 'recentWinRate': 0.60, 'kda': 3.5,
                'champGames': 14, 'champWinRate': 0.64, 'streakTag': '',
                'premadeGroupId': None, 'premadeLabel': '', 'premadeSize': 0,
                'archetypeTag': '绝活', 'tiltTag': '', 'coreTag': '核心',
                'primaryRank': {'tier': 'PLATINUM', 'division': 'I', 'lp': 82, 'games': 60, 'winRate': 0.60},
            },
            {
                'championId': 412, 'position': 'utility', 'status': 'hidden', 'isSelf': False,
                'tierLabel': '隐藏/暂无', 'premadeGroupId': None, 'premadeLabel': '', 'premadeSize': 0,
                'archetypeTag': None, 'tiltTag': '', 'coreTag': '',
            },
        ]
        team_two = [dict(p, isSelf=False) for p in team_one]
        item_gold = {
            'orderTotal': 23400, 'chaosTotal': 20100,
            'byTeamChampion': {
                ('ORDER', 122): 5400, ('ORDER', 64): 4600, ('ORDER', 103): 4200, ('ORDER', 222): 5800, ('ORDER', 412): 3400,
                ('CHAOS', 122): 4900, ('CHAOS', 64): 4100, ('CHAOS', 103): 3900, ('CHAOS', 222): 4600, ('CHAOS', 412): 2600,
            },
        }

        # Resolutions: 1280x720, 1536x864 (1920x1080 @ 125% DPI), 1600x900, 1920x1080, 2560x1440
        for width, height in ((1280, 720), (1536, 864), (1600, 900), (1920, 1080), (2560, 1440)):
            with self.subTest(resolution=f'{width}x{height}'):
                drawn_calls: list[tuple[float, float, str, float]] = []
                orig_draw = rv.hx.draw_mixed_text

                def _spy(draw, x, cy, text, size, fill, *args, **kwargs):
                    w = orig_draw(draw, x, cy, text, size, fill, *args, **kwargs)
                    align = kwargs.get('align', 'left')
                    if align == 'right':
                        x0, x1 = x - w, x
                    elif align == 'center':
                        x0, x1 = x - w / 2.0, x + w / 2.0
                    else:
                        x0, x1 = x, x + w
                    drawn_calls.append((x0, x1, text, cy))
                    return w

                with patch.object(rv.hx, 'draw_mixed_text', side_effect=_spy):
                    res = rv.render_tab_ranked_board(team_one, team_two, width, height, queue_id=420, item_gold=item_gold)
                self.assertIsNotNone(res)
                img, _ = res
                geo = rv.tab_ranked_board_geometry(width, height)
                y0 = geo['rowStartY']
                row_h = geo['rowHeight']
                img_w = geo['width']

                # Verify ZERO horizontal overlap and ZERO out-of-bounds clipping on every row!
                for row_idx in range(5):
                    rcy = y0 + (row_idx + 0.5) * row_h
                    row_boxes = [
                        (x0, x1, txt)
                        for x0, x1, txt, cy in drawn_calls
                        if abs(cy - rcy) < row_h * 0.35
                    ]
                    self.assertGreaterEqual(len(row_boxes), 4)
                    for x0, x1, txt in row_boxes:
                        self.assertGreaterEqual(x0, 0.0, f'Left clipped: {txt}')
                        self.assertLessEqual(x1, float(img_w) + 1.0, f'Right clipped: {txt}')
                    row_boxes.sort(key=lambda item: item[0])
                    for a, b in zip(row_boxes, row_boxes[1:]):
                        self.assertLessEqual(
                            a[1], b[0] + 0.5,
                            f'Overlap at {width}x{height} row {row_idx}: {a} vs {b}',
                        )

                # At >= 1536px wide, all key smart badges must visibly render on screen!
                if width >= 1536:
                    rendered_texts = {txt for _, _, txt, _ in drawn_calls}
                    for expected in ('双排', '补(辅)', '红温', '绝活', '核心', '隐藏/暂无', '3.4k'):
                        self.assertIn(expected, rendered_texts)


if __name__ == '__main__':
    unittest.main()
