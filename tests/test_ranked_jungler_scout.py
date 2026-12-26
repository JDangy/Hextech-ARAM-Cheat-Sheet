"""Unit tests for enemy jungler pathing & early gank scout (`src/ranked_jungler_scout.py`),
SGP `fetch_game_details` security/auth redlines, 3-wave progressive fetching, circuit breaker,
mandatory sample-count copy, multi-resolution loading capsule non-overlap, and `~` matchup footer.
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import time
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
import ranked_jungler_scout as js
import ranked_matchup_overlay as rmo
import ranked_preview as rp
import ranked_sgp as sgp
import ranked_stats_views as rv

PUUID_JG = '1111aaaa-2222-3333-4444-555566667777'
PUUID_SELF = '2222bbbb-2222-3333-4444-555566667777'
SECRET_TOKEN = 'eyJhbGciOiJSUzI1NiJ9.jungler-scout-secret-token.sig'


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

    def open(self, req, timeout=6.5):
        with self.lock:
            self.calls.append((req.get_method(), req.full_url, dict(req.header_items())))
        return self._handler(req, timeout)


def _make_summary_game(
    game_id: int,
    *,
    puuid: str = PUUID_JG,
    team_id: int = 200,
    champion_id: int = 64,
    queue_id: int = 420,
    position: str = 'JUNGLE',
    duration: int = 1800,
    early_surrender: bool = False,
    creation_ms: int | None = None,
    challenges: dict | None = None,
) -> dict:
    c_ms = creation_ms if creation_ms is not None else (1_760_000_000_000 + game_id * 1000)
    part = {
        'puuid': puuid,
        'teamId': team_id,
        'championId': champion_id,
        'teamPosition': position,
        'win': True,
        'kills': 6,
        'deaths': 3,
        'assists': 8,
        'gameEndedInEarlySurrender': early_surrender,
        'challenges': challenges if challenges is not None else {
            'killsOnLanersEarlyJungleAsJungler': 2,
            'jungleCsBefore10Minutes': 55,
            'initialBuffCount': 2,
            'buffsStolen': 1,
            'dragonTakedowns': 1,
            'voidMonsterKill': 4,
            'riftHeraldTakedowns': 1,
        },
    }
    return {
        'metadata': {'match_id': f'HN1_{game_id}', 'participants': [puuid]},
        'json': {
            'gameId': game_id,
            'queueId': queue_id,
            'gameDuration': duration,
            'gameCreation': c_ms,
            'gameEndTimestamp': c_ms + duration * 1000,
            'participants': [part],
        },
    }


def _make_timeline(
    *,
    puuid: str = PUUID_JG,
    pid: int = 7,
    pos1: tuple[int, int] = (11200, 7200),
    pos2: tuple[int, int] = (11031, 6990),
    pos3: tuple[int, int] = (7066, 10837),
    jcs3: int = 16,
    events: list[dict] | None = None,
    wrap_json: bool = True,
    use_meta_participants: bool = False,
) -> dict:
    frames = [
        {'timestamp': 0, 'participantFrames': {str(pid): {'position': {'x': 14300, 'y': 14300}, 'jungleMinionsKilled': 0}}, 'events': []},
        {'timestamp': 60000, 'participantFrames': {str(pid): {'position': {'x': pos1[0], 'y': pos1[1]}, 'jungleMinionsKilled': 0}}, 'events': []},
        {'timestamp': 120000, 'participantFrames': {str(pid): {'position': {'x': pos2[0], 'y': pos2[1]}, 'jungleMinionsKilled': 8}}, 'events': []},
        {'timestamp': 180000, 'participantFrames': {str(pid): {'position': {'x': pos3[0], 'y': pos3[1]}, 'jungleMinionsKilled': jcs3}}, 'events': events or []},
        {'timestamp': 240000, 'participantFrames': {str(pid): {'position': {'x': pos3[0], 'y': pos3[1]}, 'jungleMinionsKilled': jcs3 + 4}}, 'events': []},
    ]
    if use_meta_participants:
        plist = [f'00000000-0000-0000-0000-0000000000{i:02d}' for i in range(1, 11)]
        plist[pid - 1] = puuid
        body = {'frames': frames}
        return {'metadata': {'participants': plist}, 'json': body} if wrap_json else {'metadata': {'participants': plist}, **body}
    body = {
        'participants': [{'participantId': pid, 'puuid': puuid}],
        'frames': frames,
    }
    return {'json': body} if wrap_json else body


class SgpDetailsAndTimelineParsingTests(unittest.TestCase):
    def test_fetch_game_details_url_redlines_401_retry_and_zero_secret_logs(self):
        # Hard redline: validate_sgp_details_url allows ONLY GET .../lol/{match_id}/DETAILS
        ok = 'https://hn1-k8s-sgp.lol.qq.com:21019/match-history-query/v1/products/lol/HN1_99887766/DETAILS'
        self.assertEqual(sgp.validate_sgp_details_url(ok, 'GET'), ok)
        for bad_method in ('POST', 'PUT', 'DELETE', 'PATCH'):
            with self.assertRaises(ValueError):
                sgp.validate_sgp_details_url(ok, bad_method)
        for forbidden in (
            'https://hn1-k8s-sgp.lol.qq.com:21019/match-history-query/v1/products/lol/HN1_99887766/replay',
            'https://hn1-k8s-sgp.lol.qq.com:21019/leagues-ledge/v2/rankedStats/puuid/foo',
            f'https://hn1-k8s-sgp.lol.qq.com:21019/match-history-query/v1/products/lol/player/{PUUID_JG}/DETAILS',
            'https://evil.example.com:21019/match-history-query/v1/products/lol/HN1_99887766/DETAILS',
            'https://hn1-k8s-sgp.lol.qq.com:21019/match-history-query/v1/products/lol/../replay/DETAILS',
        ):
            with self.assertRaises(ValueError, msg=forbidden):
                sgp.validate_sgp_details_url(forbidden, 'GET')

        # 401 single refresh + independent 6.5s timeout + zero token/PUUID log leakage
        logs: list[str] = []
        tok_n = [0]
        det_attempts = [0]
        seen_timeouts: list[float] = []

        def lcu_h(req, _to):
            if '/lol-chat/v1/me' in req.full_url:
                return _FakeResp({'platformId': 'HN1'})
            if '/entitlements/v1/token' in req.full_url:
                tok_n[0] += 1
                return _FakeResp({'accessToken': f'{SECRET_TOKEN}-v{tok_n[0]}'})
            raise AssertionError(req.full_url)

        def sgp_h(req, to):
            seen_timeouts.append(to)
            det_attempts[0] += 1
            if det_attempts[0] == 1:
                self.assertEqual(req.get_header('Authorization'), f'Bearer {SECRET_TOKEN}-v1')
                raise urllib.error.HTTPError(req.full_url, 401, 'Unauthorized', {}, None)
            self.assertEqual(req.get_header('Authorization'), f'Bearer {SECRET_TOKEN}-v2')
            return _FakeResp(_make_timeline())

        cli = sgp.SgpClient(
            port_token_fn=lambda: ('51234', 'lcu-secret'),
            lcu_opener=_RecordingOpener(lcu_h),
            sgp_opener=_RecordingOpener(sgp_h),
            min_interval=0.0,
            log_fn=logs.append,
        )
        st, data = cli.fetch_game_details('HN1_99887766')
        self.assertEqual(st, 200)
        self.assertIsInstance(data, dict)
        self.assertEqual(det_attempts[0], 2)
        self.assertEqual(tok_n[0], 2)
        self.assertEqual(seen_timeouts, [6.5, 6.5])
        # Invalid/unsafe match_id rejected before network
        st_bad, d_bad = cli.fetch_game_details('../replay')
        self.assertEqual(st_bad, 0)
        self.assertIsNone(d_bad)
        joined = '\n'.join(logs)
        self.assertNotIn(SECRET_TOKEN, joined)
        self.assertNotIn('Authorization', joined)
        self.assertNotIn(PUUID_JG, joined)

    def test_blue_red_mirror_coordinates_clear_dir_invade_and_afk_exclusion(self):
        # 1. Blue (team 100) starts Red (bot: 7772, 4028) -> clears to Blue (top: 3821, 7901) => bot_to_top + red
        tl_blue_red = _make_timeline(pid=2, pos2=(7772, 4028), pos3=(3821, 7901), wrap_json=True)
        p1 = js.parse_game_details_timeline(tl_blue_red, PUUID_JG, team_id=100, champion_id=64)
        self.assertIsNotNone(p1)
        self.assertEqual(p1['startSide'], 'bot')
        self.assertEqual(p1['startBuff'], 'red')
        self.assertEqual(p1['clearDir'], 'bot_to_top')
        self.assertFalse(p1['earlyInvade2m'])

        # 2. Blue (team 100) starts Blue (top: 3821, 7901) -> clears to Red (bot: 7772, 4028) => top_to_bot + blue
        tl_blue_blue = _make_timeline(pid=2, pos2=(3821, 7901), pos3=(7772, 4028), wrap_json=False)
        p2 = js.parse_game_details_timeline(tl_blue_blue, PUUID_JG, team_id=100, champion_id=64)
        self.assertEqual(p2['startSide'], 'top')
        self.assertEqual(p2['startBuff'], 'blue')
        self.assertEqual(p2['clearDir'], 'top_to_bot')

        # 3. Red (team 200) starts Blue (bot: 11031, 6990) -> clears to Red (top: 7066, 10837) => bot_to_top + blue
        tl_red_blue = _make_timeline(pid=7, pos2=(11031, 6990), pos3=(7066, 10837), use_meta_participants=True)
        p3 = js.parse_game_details_timeline(tl_red_blue, PUUID_JG, team_id=200, champion_id=64)
        self.assertEqual(p3['startSide'], 'bot')
        self.assertEqual(p3['startBuff'], 'blue')
        self.assertEqual(p3['clearDir'], 'bot_to_top')
        self.assertFalse(p3['earlyInvade2m'])

        # 4. Red (team 200) starts Red (top: 7066, 10837) -> clears to Blue (bot: 11031, 6990) => top_to_bot + red
        tl_red_red = _make_timeline(pid=7, pos2=(7066, 10837), pos3=(11031, 6990))
        p4 = js.parse_game_details_timeline(tl_red_red, PUUID_JG, team_id=200, champion_id=64)
        self.assertEqual(p4['startSide'], 'top')
        self.assertEqual(p4['startBuff'], 'red')
        self.assertEqual(p4['clearDir'], 'top_to_bot')

        # 5. Early 2:00 invade: Blue jungler deep in Red's Blue buff (11031, 6990) -> earlyInvade2m=True
        tl_invade = _make_timeline(pid=2, pos2=(11031, 6990), pos3=(7772, 4028))
        p5 = js.parse_game_details_timeline(tl_invade, PUUID_JG, team_id=100, champion_id=64)
        self.assertTrue(p5['earlyInvade2m'])

        # 6. Fountain AFK exclusion (Blue at (420, 450) at 2:00; Red at (14200, 14100) at 2:00)
        self.assertIsNone(js.parse_game_details_timeline(
            _make_timeline(pid=2, pos2=(420, 450), pos3=(3821, 7901)), PUUID_JG, team_id=100,
        ))
        self.assertIsNone(js.parse_game_details_timeline(
            _make_timeline(pid=7, pos2=(14200, 14100), pos3=(11031, 6990)), PUUID_JG, team_id=200,
        ))

        # 7. Frame 3 zero jungle CS anomaly exclusion
        self.assertIsNone(js.parse_game_details_timeline(
            _make_timeline(pid=7, pos2=(11031, 6990), pos3=(7066, 10837), jcs3=0), PUUID_JG, team_id=200,
        ))

    def test_first_gank_lane_classification_in_95s_to_270s_window(self):
        # Kill before 95s (level 1 invade) & after 270s must be ignored; first participation in [95000, 270000] wins.
        cases = [
            ('top', (2100, 12600)),
            ('mid', (7400, 7500)),
            ('bot', (12600, 2200)),
            ('jungle_river', (4600, 10000)),
        ]
        for expected_lane, (gx, gy) in cases:
            with self.subTest(expected_lane=expected_lane):
                events = [
                    {'type': 'CHAMPION_KILL', 'timestamp': 70000, 'killerId': 7, 'assistingParticipantIds': [], 'position': {'x': 12600, 'y': 2200}},
                    {'type': 'CHAMPION_KILL', 'timestamp': 195000, 'killerId': 6, 'assistingParticipantIds': [7], 'position': {'x': gx, 'y': gy}},
                    {'type': 'CHAMPION_KILL', 'timestamp': 240000, 'killerId': 7, 'assistingParticipantIds': [], 'position': {'x': 7400, 'y': 7400}},
                ]
                parsed = js.parse_game_details_timeline(_make_timeline(pid=7, events=events), PUUID_JG, team_id=200)
                self.assertEqual(parsed['firstGankLane'], expected_lane)
                self.assertEqual(parsed['firstGankTs'], 195000)

        # Event after 270s -> None
        late_only = [{'type': 'CHAMPION_KILL', 'timestamp': 285000, 'killerId': 7, 'assistingParticipantIds': [], 'position': {'x': 2100, 'y': 12600}}]
        parsed_late = js.parse_game_details_timeline(_make_timeline(pid=7, events=late_only), PUUID_JG, team_id=200)
        self.assertIsNone(parsed_late['firstGankLane'])


class AggregationAndServiceBehaviorTests(unittest.TestCase):
    def test_side_priority_vs_fallback_same_champ_and_mandatory_sample_labels(self):
        summary_games = [
            {'matchId': f'HN1_{i}', 'teamId': 200, 'championId': 64, 'challenges': {
                'killsOnLanersEarlyJungleAsJungler': 2, 'jungleCsBefore10Minutes': 54,
                'initialBuffCount': 2, 'dragonTakedowns': 1, 'voidMonsterKill': 4, 'riftHeraldTakedowns': 1,
            }}
            for i in range(12)
        ]
        # 1. Same-side >= 5 (6 red games + 4 blue games) + same-champ >= 5 (7 Lee Sin games)
        details_side = [
            *[{'teamId': 200, 'championId': 64, 'clearDir': 'bot_to_top', 'startBuff': 'blue', 'firstGankLane': 'top'} for _ in range(5)],
            {'teamId': 200, 'championId': 64, 'clearDir': 'top_to_bot', 'startBuff': 'red', 'firstGankLane': 'top'},
            {'teamId': 100, 'championId': 64, 'clearDir': 'bot_to_top', 'startBuff': 'red', 'firstGankLane': 'mid'},
            *[{'teamId': 100, 'championId': 234, 'clearDir': 'bot_to_top', 'startBuff': 'red', 'firstGankLane': 'top'} for _ in range(3)],
        ]
        snap_side = js.build_jungler_scout_snapshot(
            enemy_champion_id=64, enemy_champion_name='盲僧', enemy_team_side='red',
            summary_games=summary_games, parsed_details=details_side, status='ready',
        )
        self.assertIn('红方', snap_side['openingText'])
        self.assertIn('下往上刷(蓝开)', snap_side['openingText'])
        self.assertIn('盲僧7局', snap_side['sameChampText'])
        self.assertIn('前4.5m偏抓上', snap_side['gankText'])
        self.assertEqual(snap_side['sampleLabel'], '参考 10 局 · 红方 6 局')
        self.assertIn('参考 10 局 · 红方 6 局', snap_side['fullLine'])

        # 2. Same-side < 5 (only 3 red games, 7 blue games) -> falls back to all-sides clearDir + `参考 10 局`
        details_fb = [
            *[{'teamId': 200, 'championId': 234, 'clearDir': 'bot_to_top', 'startBuff': 'blue', 'firstGankLane': None} for _ in range(3)],
            *[{'teamId': 100, 'championId': 234, 'clearDir': 'bot_to_top', 'startBuff': 'red', 'firstGankLane': None} for _ in range(7)],
        ]
        snap_fb = js.build_jungler_scout_snapshot(
            enemy_champion_id=64, enemy_champion_name='盲僧', enemy_team_side='red',
            summary_games=summary_games, parsed_details=details_fb, status='ready',
        )
        self.assertNotIn('红方', snap_fb['openingText'])
        self.assertIn('100% 下往上刷', snap_fb['openingText'])
        self.assertEqual(snap_fb['sameChampText'], '')
        self.assertEqual(snap_fb['gankText'], '前4.5m少抓(偏刷)')
        self.assertEqual(snap_fb['sampleLabel'], '参考 10 局')
        self.assertIn('参考 10 局', snap_fb['fullLine'])

        # 3. Verify EVERY status mandates sample count in sampleLabel & fullLine
        snap_l1 = js.build_jungler_scout_snapshot(
            enemy_champion_id=64, enemy_champion_name='盲僧', enemy_team_side='red',
            summary_games=summary_games, parsed_details=[], status='loading_details', total_target=12,
        )
        self.assertIn('汇总参考 12 局', snap_l1['sampleLabel'])
        self.assertIn('汇总参考 12 局', snap_l1['fullLine'])

        snap_w1 = js.build_jungler_scout_snapshot(
            enemy_champion_id=64, enemy_champion_name='盲僧', enemy_team_side='red',
            summary_games=summary_games, parsed_details=details_side[:8], status='loading_details', total_target=12,
        )
        self.assertIn('参考 8/12 局', snap_w1['sampleLabel'])
        self.assertIn('参考 8/12 局', snap_w1['fullLine'])

        snap_part = js.build_jungler_scout_snapshot(
            enemy_champion_id=64, enemy_champion_name='盲僧', enemy_team_side='red',
            summary_games=summary_games, parsed_details=details_fb[:6], status='partial', total_target=12,
        )
        self.assertIn('参考 6 局', snap_part['sampleLabel'])
        self.assertIn('参考 6 局', snap_part['fullLine'])

        snap_insuff = js.build_jungler_scout_snapshot(
            enemy_champion_id=64, enemy_champion_name='盲僧', enemy_team_side='red',
            summary_games=summary_games[:2], parsed_details=[], status='insufficient',
        )
        self.assertIn('仅 2 局打野样本', snap_insuff['sampleLabel'])
        self.assertIn('仅 2 局打野样本', snap_insuff['fullLine'])

    def test_autofill_below_3_games_skips_all_details_and_1v0_sends_zero_requests(self):
        detail_calls: list[str] = []
        summary_calls: list[int] = []

        class _FakeSgp:
            def discover_platform(self):
                return 'HN1'

            def get_cached_ranked_summary(self, *a, **kw):
                return None

            def fetch_ranked_summary(self, puuid, *, queue_id=None, count=25, start_index=0):
                summary_calls.append(start_index)
                # Only 2 jungle games + 8 top games (<25 so no page 2)
                games = [_make_summary_game(100 + i, position='JUNGLE') for i in range(2)]
                games += [_make_summary_game(200 + i, position='TOP') for i in range(8)]
                return 200, {'games': games}

            def fetch_game_details(self, mid):
                detail_calls.append(mid)
                return 200, _make_timeline()

        svc = js.JunglerScoutService(_FakeSgp(), details_interval=0.0)
        # 1v0 practice (no enemies): 0 requests!
        self.assertIsNone(svc.request_scout(
            'm0', team_one=[{'championId': 122, 'isSelf': True, 'position': 'top'}], team_two=[], queue_id=420,
        ))
        self.assertEqual(summary_calls, [])
        self.assertEqual(detail_calls, [])

        # Enemy jungler with only 2 jungle games -> insufficient, 0 DETAILS calls!
        t1 = [{'championId': 122, 'isSelf': True, 'position': 'top', 'puuid': PUUID_SELF}]
        t2 = [{'championId': 64, 'isSelf': False, 'position': 'jungle', 'puuid': PUUID_JG}]
        svc.request_scout('m1', team_one=t1, team_two=t2, queue_id=420)
        self.assertTrue(svc.wait_for_idle(3.0))
        snap = svc.current()
        self.assertEqual(snap['status'], 'insufficient')
        self.assertIn('仅 2 局打野样本', snap['fullLine'])
        self.assertEqual(detail_calls, [])

    def test_50_game_pagination_3_waves_lru_cache_and_smite_fallback(self):
        summary_calls: list[tuple[int, int]] = []
        details_calls: list[str] = []
        observed_snapshots: list[tuple[str, int, int]] = []
        logs: list[str] = []

        # Page 1 (25 games): 18 jungle + 7 mid -> triggers 1 extra page (startIndex=25)
        page1_games = [_make_summary_game(1000 + i, position='JUNGLE', team_id=200 if i % 2 == 0 else 100) for i in range(18)]
        page1_games += [_make_summary_game(1100 + i, position='MIDDLE') for i in range(7)]
        # Page 2 (25 games): 16 jungle + 9 top -> merged total 34 jungle games -> capped strictly at 30!
        page2_games = [_make_summary_game(2000 + i, position='JUNGLE', team_id=200 if i % 2 == 0 else 100) for i in range(16)]
        page2_games += [_make_summary_game(2100 + i, position='TOP') for i in range(9)]

        class _FakeSgp:
            def discover_platform(self):
                return 'HN1'

            def get_cached_ranked_summary(self, puuid, *, queue_id=None, count=25, start_index=0):
                # Simulates RankedStatsService already fetched page 0!
                if start_index == 0:
                    return {'games': page1_games}
                return None

            def fetch_ranked_summary(self, puuid, *, queue_id=None, count=25, start_index=0):
                summary_calls.append((start_index, queue_id or 0))
                if start_index == 25:
                    return 200, {'games': page2_games}
                return 200, {'games': page1_games}

            def fetch_game_details(self, mid):
                details_calls.append(mid)
                return 200, _make_timeline(
                    pid=7, pos2=(11031, 6990), pos3=(7066, 10837),
                    events=[{'type': 'CHAMPION_KILL', 'timestamp': 185000, 'killerId': 7, 'assistingParticipantIds': [], 'position': {'x': 2100, 'y': 12600}}],
                )

        svc = js.JunglerScoutService(_FakeSgp(), details_interval=0.0, log_fn=logs.append)
        orig_pub = svc._publish

        def _spy_pub(gen, kwargs):
            ok = orig_pub(gen, kwargs)
            if ok:
                cur = svc.current()
                observed_snapshots.append((cur['status'], cur['wave'], cur['detailsSampleCount']))
            return ok

        svc._publish = _spy_pub

        # Smite fallback (no 'position', only spell2Id=11)
        t1 = [{'championId': 122, 'isSelf': True, 'position': 'top', 'puuid': PUUID_SELF}]
        t2 = [{'championId': 64, 'isSelf': False, 'spell1Id': 4, 'spell2Id': 11, 'puuid': PUUID_JG}]
        svc.request_scout('match-a', team_one=t1, team_two=t2, queue_id=440)
        self.assertTrue(svc.wait_for_idle(5.0))

        # Reused page 0 from cache -> ONLY 1 SUMMARY request (startIndex=25, queue 440)
        self.assertEqual(summary_calls, [(25, 440)])
        self.assertEqual(len(details_calls), 30)
        # Verify Layer 1 (0) -> Wave 1 (8) -> Wave 2 (20) -> Wave 3 (30 ready)
        self.assertEqual(
            observed_snapshots,
            [
                ('loading_details', 0, 0),
                ('loading_details', 1, 8),
                ('loading_details', 2, 20),
                ('ready', 3, 30),
            ],
        )
        final = svc.current()
        self.assertEqual(final['detailsSampleCount'], 30)
        self.assertIn('参考 30 局', final['sampleLabel'])
        # Desensitized log present with zero PUUID/token leakage
        self.assertTrue(any('敌方打野偏好汇总' in ln and 'details=30/30' in ln for ln in logs), logs)
        self.assertNotIn(PUUID_JG, '\n'.join(logs))

        # Re-scouting same enemy jungler in a new match hits LRU cache -> ZERO new DETAILS requests!
        details_before = len(details_calls)
        svc.request_scout('match-b', team_one=t1, team_two=t2, queue_id=440)
        self.assertTrue(svc.wait_for_idle(5.0))
        self.assertEqual(len(details_calls), details_before)
        self.assertEqual(svc.current()['detailsSampleCount'], 30)

    def test_429_circuit_breaker_preserves_partial_samples_and_cancel_stops_immediately(self):
        # Part A: HTTP 429 on 6th DETAILS request immediately stops and preserves 5 samples as 'partial'
        details_calls_a: list[str] = []
        games = [_make_summary_game(3000 + i, position='JUNGLE', team_id=200) for i in range(15)]

        class _RateLimitedSgp:
            def discover_platform(self):
                return 'HN1'

            def get_cached_ranked_summary(self, *a, **kw):
                return {'games': games}

            def fetch_ranked_summary(self, *a, **kw):
                return 200, {'games': games}

            def fetch_game_details(self, mid):
                details_calls_a.append(mid)
                if len(details_calls_a) == 6:
                    return 429, None
                return 200, _make_timeline(pid=7)

        svc_a = js.JunglerScoutService(_RateLimitedSgp(), details_interval=0.0)
        t1 = [{'championId': 122, 'isSelf': True, 'position': 'top', 'puuid': PUUID_SELF}]
        t2 = [{'championId': 64, 'isSelf': False, 'position': 'jungle', 'puuid': PUUID_JG}]
        svc_a.request_scout('m-429', team_one=t1, team_two=t2, queue_id=420)
        self.assertTrue(svc_a.wait_for_idle(3.0))
        snap_a = svc_a.current()
        self.assertEqual(snap_a['status'], 'partial')
        self.assertEqual(snap_a['detailsSampleCount'], 5)
        self.assertEqual(snap_a['truncatedReason'], 'http_429')
        self.assertEqual(len(details_calls_a), 6)  # halted immediately on 429!
        self.assertIn('参考 5 局', snap_a['fullLine'])

        # Part B: cancel_event stops background worker promptly without draining remaining games
        started_first = threading.Event()
        calls_b: list[str] = []

        class _SlowSgp:
            def discover_platform(self):
                return 'HN1'

            def get_cached_ranked_summary(self, *a, **kw):
                return {'games': games}

            def fetch_ranked_summary(self, *a, **kw):
                return 200, {'games': games}

            def fetch_game_details(self, mid):
                calls_b.append(mid)
                started_first.set()
                return 200, _make_timeline(pid=7)

        svc_b = js.JunglerScoutService(_SlowSgp(), details_interval=0.5)
        svc_b.request_scout('m-cancel', team_one=t1, team_two=t2, queue_id=420)
        self.assertTrue(started_first.wait(2.0))
        t0 = time.monotonic()
        svc_b.reset()
        self.assertTrue(svc_b.wait_for_idle(1.0))
        self.assertLess(time.monotonic() - t0, 0.35)
        self.assertLessEqual(len(calls_b), 2)
        self.assertIsNone(svc_b.current())


class JunglerScoutSettingsAndUiLayoutTests(unittest.TestCase):
    def test_settings_default_true_hot_toggle_and_overlay_reset_lifecycle(self):
        self.assertTrue(po.GamePreferences().ranked_jungler_scout_enabled)
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / 'settings.json'
            self.assertTrue(po.read_game_settings(cfg).ranked_jungler_scout_enabled)
            cfg.write_text(json.dumps({'ranked_jungler_scout_enabled': False}), encoding='utf-8')
            self.assertFalse(po.read_game_settings(cfg).ranked_jungler_scout_enabled)

        sh = overlay.Shower.__new__(overlay.Shower)
        sh.ranked_stats = None
        sh.ranked_jungler_scout = None
        sh.ranked_loading_scout_window = None
        try:
            sh.settings = po.GamePreferences(ranked_sgp_enabled=True, ranked_jungler_scout_enabled=True)
            scout_svc = sh._ranked_jungler_scout_service()
            self.assertTrue(scout_svc._is_enabled())
            sh.settings = po.GamePreferences(ranked_sgp_enabled=True, ranked_jungler_scout_enabled=False)
            self.assertFalse(scout_svc._is_enabled())
            sh.settings = po.GamePreferences(ranked_sgp_enabled=False, ranked_jungler_scout_enabled=True)
            self.assertFalse(scout_svc._is_enabled())
            sh.reset_ranked_stats()
            self.assertIsNone(scout_svc.current())
        finally:
            if getattr(sh, 'ranked_jungler_scout', None) is not None:
                sh.ranked_jungler_scout.close()
            if getattr(sh, 'ranked_stats', None) is not None:
                sh.ranked_stats.close()

    def test_loading_bottom_capsule_multi_resolution_zero_card_overlap_and_bounds(self):
        scout = rp.build_preview_loading_snapshot()['junglerScout']
        resolutions = (
            (1280, 720),
            (1600, 900),
            (1920, 1080),
            (2560, 1440),
            (2560, 1080),
            (1920, 1200),
        )
        for width, height in resolutions:
            with self.subTest(resolution=f'{width}x{height}'):
                slots_top = rv.loading_slot_rects(width, height, 0)
                slots_bot = rv.loading_slot_rects(width, height, 1)
                rendered = rv.render_loading_jungler_scout_bar(scout, width, height)
                self.assertIsNotNone(rendered)
                img, (ax, ay) = rendered
                # Strictly within viewport
                self.assertGreaterEqual(ax, 0)
                self.assertLessEqual(ax + img.width, width)
                self.assertGreaterEqual(ay, 0)
                self.assertLessEqual(ay + img.height, height)
                # Strictly below ALL 10 loading cards (zero overlap with cards, runes, names, borders)
                for s in slots_top + slots_bot:
                    _, _, _, card_b = s['card']
                    self.assertGreater(ay, card_b, f'Capsule overlaps card bottom {card_b} at {width}x{height}')

    def test_matchup_card_solo_and_bot_duo_footer_height_and_sample_count(self):
        scout = rp.build_preview_loading_snapshot()['junglerScout']
        solo_data = ri.build_matchup_card_data(122, 10, 'top')
        img_no_s, _ = rmo.render_matchup_card(solo_data, 1920, 1080)
        img_with_s, _ = rmo.render_matchup_card(solo_data, 1920, 1080, jungler_scout=scout)
        self.assertEqual(img_no_s.height, rmo.CARD_HEIGHT)
        self.assertGreaterEqual(img_with_s.height - img_no_s.height, 34)
        self.assertLessEqual(img_with_s.height - img_no_s.height, 44)

        bot_data = {
            'kind': 'bot_duo',
            'laneLabel': '下路双人路全景',
            'myLane': 'bottom',
            'myChampionId': 222,
            'allyAdcId': 222,
            'allySupportId': 412,
            'enemyAdcId': 51,
            'enemySupportId': 111,
            'adcMatchup': ri.build_matchup_card_data(222, 51, 'bottom'),
            'supportMatchup': ri.build_matchup_card_data(412, 111, 'utility'),
        }
        b_no_s, _ = rmo.render_matchup_card(bot_data, 1920, 1080)
        b_with_s, _ = rmo.render_matchup_card(bot_data, 1920, 1080, jungler_scout=scout)
        self.assertEqual(b_no_s.height, rmo.BOT_DUO_CARD_HEIGHT)
        self.assertGreaterEqual(b_with_s.height - b_no_s.height, 34)
        self.assertLessEqual(b_with_s.height - b_no_s.height, 44)


if __name__ == '__main__':
    unittest.main()
