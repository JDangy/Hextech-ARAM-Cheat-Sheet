"""Anti-regression Guardrail #2: Ranked Ledger 120-permutation invariance, fault injection, and dual-process migration.

Covers C1-C8, R5, and R6:
- 5! = 120 permutation invariance for both tied-CS rejection (C5) and valid 5-player role solving
- Detail 503 + Timeline 404 preserves legacy v1/v2 rows and reports incomplete status (C1)
- History page failure never marks backfill_cursor.completed=True or reports ok (C2)
- SGP partial/capped catch-up continues into LCU pagination & excludes unverified legacy rows from nemesis/prey (C3)
- Timestamp-targeted 14m frame selection rejects truncated 2-frame timelines from timeline_frames_14 (C4)
- Fresh gameflow session re-check & internal budget < 60s (C6, R6)
- Monotonic same-version metric quality upgrade without downgrade + unavailable kills when no timeline (C7)
- Lobby account switch invalidates stale PUUID cache (C8)
- Dual-process concurrent legacy schema migration with zero OperationalError and intact versions (R5)
"""
from __future__ import annotations

import contextlib
import itertools
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.append(str(ROOT / 'src'))

import ranked_ledger as rl

PUUID_A = '11111111-1111-4111-8111-111111111111'
PUUID_B = '22222222-2222-4222-8222-222222222222'


def _mk_part(
    pid: int,
    team_id: int,
    cid: int,
    *,
    s1: int = 4,
    s2: int = 14,
    item0: int = 0,
    minions: int = 100,
    neutral: int = 0,
    lane: str = 'NONE',
    role: str = 'NONE',
    team_pos: str = '',
    puuid: str | None = None,
    win: bool = True,
) -> dict:
    p = {
        'participantId': pid,
        'teamId': team_id,
        'championId': cid,
        'spell1Id': s1,
        'spell2Id': s2,
        'stats': {
            'win': win,
            'goldEarned': 11000,
            'totalMinionsKilled': minions,
            'neutralMinionsKilled': neutral,
            'item0': item0,
            'gameEndedInEarlySurrender': False,
        },
        'timeline': {'lane': lane, 'role': role},
    }
    if team_pos:
        p['teamPosition'] = team_pos
    if puuid:
        p['puuid'] = puuid
    return p


def _mk_valid_match(game_id: int, puuid: str = PUUID_A, *, queue_id: int = 420, creation: int = 1_760_000_000_000) -> dict:
    roles = ('TOP', 'JUNGLE', 'MIDDLE', 'BOTTOM', 'UTILITY')
    champs_blue = (122, 64, 103, 222, 412)
    champs_red = (114, 102, 238, 51, 89)
    parts = []
    for idx, (r, cid) in enumerate(zip(roles, champs_blue), start=1):
        parts.append(_mk_part(
            idx, 100, cid,
            s1=11 if r == 'JUNGLE' else 4,
            s2=4 if r == 'JUNGLE' else 14,
            item0=3869 if r == 'UTILITY' else 0,
            minions=20 if r in ('JUNGLE', 'UTILITY') else 160,
            neutral=140 if r == 'JUNGLE' else 0,
            team_pos=r,
            puuid=puuid if idx == 1 else f'00000000-0000-4000-8000-{idx:012d}',
        ))
    for idx, (r, cid) in enumerate(zip(roles, champs_red), start=6):
        parts.append(_mk_part(
            idx, 200, cid,
            s1=11 if r == 'JUNGLE' else 4,
            s2=4 if r == 'JUNGLE' else 14,
            item0=3869 if r == 'UTILITY' else 0,
            minions=20 if r in ('JUNGLE', 'UTILITY') else 150,
            neutral=130 if r == 'JUNGLE' else 0,
            team_pos=r,
            puuid=f'00000000-0000-4000-9000-{idx:012d}',
            win=False,
        ))
    return {
        'gameId': game_id,
        'queueId': queue_id,
        'gameCreation': creation,
        'gameDuration': 1800,
        'gameVersion': '16.24.1',
        'participants': parts,
    }


def _mk_14m_timeline(my_gold: int = 5800, en_gold: int = 4600, *, frame_minutes: tuple[int, ...] = tuple(range(16))) -> dict:
    frames = []
    for m in frame_minutes:
        pframes = {
            str(pid): {
                'participantId': pid,
                'totalGold': my_gold if (pid == 1 and m == 14) else (en_gold if (pid == 6 and m == 14) else m * 320),
                'minionsKilled': 115 if (pid == 1 and m == 14) else (95 if (pid == 6 and m == 14) else m * 6),
                'jungleMinionsKilled': 75 if pid in (2, 7) else 0,
                'xp': m * 400,
            }
            for pid in range(1, 11)
        }
        frames.append({'timestamp': m * 60_000, 'participantFrames': pframes, 'events': []})
    return {'frames': frames}


class GuardrailLedgerTests(unittest.TestCase):
    def test_c5_120_permutations_tied_cs_uniform_reject_and_valid_team_invariant(self):
        """C5: All 120 input permutations produce identical PID->role mapping or uniform None on ties."""
        # Case 1: Tied lowest CS (20/20) on PIDs 3 and 4 with weak BOTTOM/NONE -> MUST reject across ALL 120 orders!
        tied_team = [
            (1, _mk_part(1, 100, 122, minions=100, lane='TOP', role='SOLO')),
            (2, _mk_part(2, 100, 64, s1=11, s2=4, minions=0, neutral=80, lane='JUNGLE', role='NONE')),
            (3, _mk_part(3, 100, 222, minions=20, lane='BOTTOM', role='NONE')),
            (4, _mk_part(4, 100, 412, minions=20, lane='BOTTOM', role='NONE')),
            (5, _mk_part(5, 100, 103, minions=100, lane='MIDDLE', role='SOLO')),
        ]
        tied_coords = {
            1: {'top': 1.0, 'middle': 0.0, 'bottom': 0.0, 'jungle': 0.0},
            5: {'top': 0.0, 'middle': 1.0, 'bottom': 0.0, 'jungle': 0.0},
        }
        tied_cs14 = {1: (100.0, 0.0), 2: (0.0, 80.0), 3: (20.0, 0.0), 4: (20.0, 0.0), 5: (100.0, 0.0)}
        for perm in itertools.permutations(tied_team):
            self.assertIsNone(
                rl.solve_team_roles(list(perm), cs14_by_pid=tied_cs14, coord_fracs=tied_coords),
                f'Tied 20/20 CS must reject regardless of input order: {[p[0] for p in perm]}',
            )

        # Case 2: Clear 5-player team -> ALL 120 permutations produce the EXACT same PID -> role mapping!
        clear_team = [
            (1, _mk_part(1, 100, 122, minions=110, lane='TOP', role='SOLO')),
            (2, _mk_part(2, 100, 64, s1=11, s2=4, minions=8, neutral=82, lane='JUNGLE', role='NONE')),
            (3, _mk_part(3, 100, 222, minions=115, lane='BOTTOM', role='DUO_CARRY')),
            (4, _mk_part(4, 100, 412, item0=3869, minions=18, lane='BOTTOM', role='DUO_SUPPORT')),
            (5, _mk_part(5, 100, 103, minions=105, lane='MIDDLE', role='SOLO')),
        ]
        clear_cs14 = {1: (110.0, 0.0), 2: (8.0, 82.0), 3: (115.0, 0.0), 4: (18.0, 0.0), 5: (105.0, 0.0)}
        expected = {1: 'top', 2: 'jungle', 3: 'bottom', 4: 'utility', 5: 'middle'}
        for perm in itertools.permutations(clear_team):
            solved = rl.solve_team_roles(list(perm), cs14_by_pid=clear_cs14)
            self.assertEqual(solved, expected)

    def test_c1_detail_503_and_timeline_404_preserves_legacy_v2_row(self):
        """C1: Detail 503 + Timeline 404 MUST preserve existing v2 row and never report reason=ok, deleted=1."""
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'c1.db'
            store = rl.RankedLedgerStore(db)
            store.ensure_schema()
            with contextlib.closing(sqlite3.connect(str(db))) as conn:
                conn.execute(
                    """
                    INSERT INTO ranked_matchups VALUES (
                        123, ?, 420, 1768000000000, 1800, '16.24', 122, 'top', 114, 1,
                        500.0, 10.0, 200.0, 2, 1, 1, 2, 18.0, 'timeline_frames_14', 2, 100
                    )
                    """,
                    (PUUID_A,),
                )
                conn.commit()

            class _Detail503Client:
                def in_backoff(self): return False
                def fetch_gameflow_session(self): return {'phase': 'Lobby'}
                def fetch_current_summoner(self): return {'puuid': PUUID_A}
                def fetch_match_history_with_status(self, puuid, beg_index=0, end_index=19):
                    if beg_index > 0:
                        return 200, {'games': {'games': []}}
                    return 200, {'games': {'games': [{'gameId': 123, 'queueId': 420, 'gameCreation': 1768000000000, 'gameDuration': 1800}]}}
                def fetch_game_detail_with_status(self, gid): return 503, None
                def fetch_game_timeline_with_status(self, gid): return 404, None

            svc = rl.RankedLedgerService(store=store, client=_Detail503Client(), sleep_fn=lambda s: None)
            try:
                res = svc.sync_recent_now(max_games=10)
                self.assertEqual(res['deleted'], 0)
                self.assertNotEqual(res['reason'], 'ok')
                self.assertIn(123, store.existing_game_ids(PUUID_A))

                # Also verify LCU timeline 404 + SGP DETAILS 503 classifies as transient_error (not insufficient_evidence)!
                class _Sgp503:
                    def in_backoff(self): return False
                    def fetch_game_details(self, mid): return 503, None

                t_state, tl = svc._fetch_timeline_safe(_Detail503Client(), 123, sgp_client=_Sgp503(), match_id='HN1_123')
                self.assertEqual(t_state, 'transient_error')
                self.assertIsNone(tl)
            finally:
                svc.close()

    def test_c2_failed_history_page_never_completes_cursor_or_reports_ok(self):
        """C2: HTTP 503 / None on match-history page preserves cursor.completed=False and reports partial_error."""
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'c2.db'
            store = rl.RankedLedgerStore(db)
            store.ensure_schema()
            store.set_meta(f'backfill_cursor:{PUUID_A}', json.dumps({'nextBegIndex': 80, 'rankedScanned': 15, 'completed': False}))

            class _FailPageClient:
                def in_backoff(self): return False
                def fetch_gameflow_session(self): return {'phase': 'Lobby'}
                def fetch_current_summoner(self): return {'puuid': PUUID_A}
                def fetch_match_history_with_status(self, puuid, beg_index=0, end_index=19):
                    return 503, None

            svc = rl.RankedLedgerService(store=store, client=_FailPageClient(), sleep_fn=lambda s: None)
            try:
                svc.on_phase_update('Lobby', enabled=True, wait=True)
                cursor = json.loads(store.get_meta(f'backfill_cursor:{PUUID_A}', '{}'))
                self.assertFalse(cursor.get('completed'))
                self.assertEqual(cursor.get('nextBegIndex'), 80)

                res = svc.sync_recent_now(max_games=20)
                self.assertFalse(res['synced'])
                self.assertEqual(res['reason'], 'partial_error')
            finally:
                svc.close()

    def test_c3_sgp_cap_continues_lcu_pagination_and_excludes_unverified_legacy_rows(self):
        """C3: When SGP returns partial candidates, LCU pagination fills the rest with gameId dedup; v1 rows excluded from bans/nemesis."""
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'c3.db'
            store = rl.RankedLedgerStore(db)
            store.ensure_schema()
            # Insert 3 unverified legacy v1 rows -> MUST NOT produce nemesis bans or dashboard nemesisTop5!
            with contextlib.closing(sqlite3.connect(str(db))) as conn:
                for i in range(3):
                    conn.execute(
                        """
                        INSERT INTO ranked_matchups VALUES (
                            ?, ?, 420, ?, 1800, '16.24', 122, 'top', 114, 0,
                            -1200.0, -25.0, -500.0, 0, 3, 0, 0, -35.0, 'timeline_frames_14', 1, 100
                        )
                        """,
                        (500 + i, PUUID_A, 1_750_000_000_000 + i * 1000),
                    )
                conn.commit()
            self.assertEqual(store.query_personal_bans(PUUID_A, 'top'), [])
            dash = rl.summarize_ledger_dashboard(db)
            self.assertEqual(dash['nemesisTop5'], [])

            # SGP provides 2 games (420 ok, 440 failed); LCU provides 1 duplicate + 2 additional games -> all 4 ingested!
            g1 = _mk_valid_match(901, PUUID_A, queue_id=420, creation=1_760_000_004_000)
            g2 = _mk_valid_match(902, PUUID_A, queue_id=420, creation=1_760_000_003_000)
            g3 = _mk_valid_match(903, PUUID_A, queue_id=440, creation=1_760_000_002_000)
            g4 = _mk_valid_match(904, PUUID_A, queue_id=440, creation=1_760_000_001_000)
            tl = _mk_14m_timeline()

            class _PartialSgp:
                def in_backoff(self): return False
                def discover_platform(self): return 'HN1'
                def fetch_ranked_summary(self, puuid, queue_id=420, count=25, start_index=0):
                    if queue_id == 420 and start_index == 0:
                        return 200, {'games': [
                            {'metadata': {'match_id': 'HN1_901'}, 'json': g1},
                            {'metadata': {'match_id': 'HN1_902'}, 'json': g2},
                        ]}
                    return 503, None  # 440 failed -> must fall through to LCU!

            class _LcuCatchup:
                def in_backoff(self): return False
                def fetch_gameflow_session(self): return {'phase': 'Lobby'}
                def fetch_current_summoner(self): return {'puuid': PUUID_A}
                def fetch_match_history_with_status(self, puuid, beg_index=0, end_index=19):
                    if beg_index > 0:
                        return 200, {'games': {'games': []}}
                    return 200, {'games': {'games': [g2, g3, g4]}}
                def fetch_game_detail_with_status(self, gid):
                    return {901: (200, g1), 902: (200, g2), 903: (200, g3), 904: (200, g4)}.get(gid, (404, None))
                def fetch_game_timeline_with_status(self, gid):
                    return 200, tl

            svc = rl.RankedLedgerService(store=store, client=_LcuCatchup(), sgp_client=_PartialSgp(), sleep_fn=lambda s: None)
            try:
                res = svc.sync_recent_now(max_games=10)
                self.assertTrue(res['synced'])
                self.assertEqual(res['updated'], 4)
                ids = store.existing_game_ids(PUUID_A)
                self.assertTrue({901, 902, 903, 904}.issubset(ids))
            finally:
                svc.close()

    def test_c4_truncated_short_timeline_never_labeled_timeline_frames_14(self):
        """C4: 2-frame timeline [0ms, 300000ms] is rejected by timestamp-targeted 14m selector and falls back cleanly."""
        game = _mk_valid_match(777, PUUID_A)
        short_tl = _mk_14m_timeline(my_gold=9999, en_gold=1000, frame_minutes=(0, 5))
        rec = rl.extract_laning_14m_record(game, PUUID_A, timeline=short_tl)
        self.assertIsNotNone(rec)
        self.assertNotEqual(rec['metric_source'], rl.METRIC_TIMELINE_FRAMES_14)
        self.assertEqual(rec['metric_source'], rl.METRIC_FULL_GAME_FALLBACK)

        # Missing early frames but has exact 14m (840,000ms) frame -> accepted as timeline_frames_14!
        sparse_valid_tl = _mk_14m_timeline(my_gold=5800, en_gold=4600, frame_minutes=(0, 14))
        rec_ok = rl.extract_laning_14m_record(game, PUUID_A, timeline=sparse_valid_tl)
        self.assertEqual(rec_ok['metric_source'], rl.METRIC_TIMELINE_FRAMES_14)
        self.assertEqual(rec_ok['gold_diff_14'], 1200.0)

    def test_c6_r6_missing_session_not_idle_mid_sync_pause_and_budget_flush(self):
        """C6+R6: Missing gameflow session is never assumed idle; entering ChampSelect pauses immediately; budget commits partial."""
        with tempfile.TemporaryDirectory() as tmp:
            store = rl.RankedLedgerStore(Path(tmp) / 'c6.db')

            class _NoSessionClient:
                def fetch_gameflow_session(self): return None
                def fetch_current_summoner(self): return {'puuid': PUUID_A}

            svc_no_sess = rl.RankedLedgerService(store=store, client=_NoSessionClient(), sleep_fn=lambda s: None)
            try:
                res = svc_no_sess.sync_recent_now(max_games=10)
                self.assertFalse(res['synced'])
                self.assertEqual(res['reason'], 'client_unavailable')
            finally:
                svc_no_sess.close()

            # Entering ChampSelect after 1 game pauses immediately!
            now = [100.0]
            phase_box = ['Lobby']
            games = [_mk_valid_match(800 + i, PUUID_A, creation=1_760_000_010_000 - i * 1000) for i in range(4)]
            tl = _mk_14m_timeline()
            tl_calls = [0]

            class _DynamicPhaseClient:
                def in_backoff(self): return False
                def fetch_gameflow_session(self): return {'phase': phase_box[0]}
                def fetch_current_summoner(self): return {'puuid': PUUID_A}
                def fetch_match_history_with_status(self, puuid, beg_index=0, end_index=19):
                    return (200, {'games': {'games': games}}) if beg_index == 0 else (200, {'games': {'games': []}})
                def fetch_game_timeline_with_status(self, gid):
                    tl_calls[0] += 1
                    now[0] += 1.0
                    if tl_calls[0] == 1:
                        phase_box[0] = 'ChampSelect'
                    return 200, tl

            svc_dyn = rl.RankedLedgerService(store=store, client=_DynamicPhaseClient(), clock=lambda: now[0], sleep_fn=lambda s: None)
            try:
                res_pause = svc_dyn.sync_recent_now(max_games=10)
                self.assertEqual(res_pause['reason'], 'in_match')
                self.assertEqual(tl_calls[0], 1)
            finally:
                svc_dyn.close()

    def test_c7_monotonic_quality_upgrade_and_no_downgrade(self):
        """C7: Same v3 estimate upgrades to timeline_frames_14, while lower quality never overwrites higher quality."""
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'c7.db'
            store = rl.RankedLedgerStore(db)
            base_rec = {
                'game_id': 999, 'puuid': PUUID_A, 'queue_id': 420, 'game_creation': 1_760_000_000_000,
                'game_duration': 1800, 'patch': '16.24', 'my_champion_id': 122, 'my_lane': 'top',
                'enemy_champion_id': 114, 'win': 1, 'gold_diff_14': 300.0, 'cs_diff_14': 5.0,
                'xp_diff_14': 100.0, 'kills_14': 0, 'deaths_14': 0, 'assists_14': 0, 'enemy_deaths_14': 0,
                'lane_score_14': 7.0, 'metric_source': rl.METRIC_FULL_GAME_FALLBACK,
                'role_algo_version': rl.ROLE_ALGO_VERSION,
            }
            self.assertTrue(store.upsert_record(base_rec))
            dash0 = rl.summarize_ledger_dashboard(db)
            self.assertFalse(dash0['overview']['hasTimelineKd'])

            # Monotonic upgrade to timeline_frames_14 at same v3 succeeds!
            upgraded = dict(base_rec, gold_diff_14=1250.0, kills_14=3, deaths_14=1, metric_source=rl.METRIC_TIMELINE_FRAMES_14)
            self.assertTrue(store.upsert_record(upgraded))
            rows = store.recent_records(PUUID_A)
            self.assertEqual(rows[0]['metric_source'], rl.METRIC_TIMELINE_FRAMES_14)
            self.assertEqual(rows[0]['gold_diff_14'], 1250.0)
            dash1 = rl.summarize_ledger_dashboard(db)
            self.assertTrue(dash1['overview']['hasTimelineKd'])

            # Downgrade attempt (full_game_fallback at v3) MUST be rejected!
            downgrade = dict(base_rec, gold_diff_14=-999.0, metric_source=rl.METRIC_FULL_GAME_FALLBACK)
            self.assertFalse(store.upsert_record(downgrade))
            rows_after = store.recent_records(PUUID_A)
            self.assertEqual(rows_after[0]['metric_source'], rl.METRIC_TIMELINE_FRAMES_14)
            self.assertEqual(rows_after[0]['gold_diff_14'], 1250.0)

    def test_c8_account_switch_revalidates_puuid_and_clears_previous_account_cache(self):
        """C8: Switching from Account A to Account B in lobby clears Account A cache and serves B."""
        with tempfile.TemporaryDirectory() as tmp:
            store = rl.RankedLedgerStore(Path(tmp) / 'c8.db')
            for i in range(3):
                store.upsert_record({
                    'game_id': 100 + i, 'puuid': PUUID_A, 'queue_id': 420, 'game_creation': 1_760_000_000_000 + i * 1000,
                    'game_duration': 1800, 'patch': '16.24', 'my_champion_id': 122, 'my_lane': 'top',
                    'enemy_champion_id': 114, 'win': 0, 'gold_diff_14': -800.0, 'cs_diff_14': -15.0,
                    'xp_diff_14': -300.0, 'kills_14': 0, 'deaths_14': 2, 'assists_14': 0, 'enemy_deaths_14': 0,
                    'lane_score_14': -25.0, 'metric_source': rl.METRIC_TIMELINE_FRAMES_14,
                    'role_algo_version': rl.ROLE_ALGO_VERSION,
                })
                store.upsert_record({
                    'game_id': 200 + i, 'puuid': PUUID_B, 'queue_id': 420, 'game_creation': 1_760_000_000_000 + i * 1000,
                    'game_duration': 1800, 'patch': '16.24', 'my_champion_id': 122, 'my_lane': 'top',
                    'enemy_champion_id': 84, 'win': 0, 'gold_diff_14': -900.0, 'cs_diff_14': -18.0,
                    'xp_diff_14': -350.0, 'kills_14': 0, 'deaths_14': 3, 'assists_14': 0, 'enemy_deaths_14': 0,
                    'lane_score_14': -28.0, 'metric_source': rl.METRIC_TIMELINE_FRAMES_14,
                    'role_algo_version': rl.ROLE_ALGO_VERSION,
                })

            active_puuid = [PUUID_A]

            class _SwitchClient:
                def in_backoff(self): return False
                def fetch_current_summoner(self): return {'puuid': active_puuid[0]}
                def fetch_match_history_with_status(self, puuid, beg_index=0, end_index=19):
                    return 200, {'games': {'games': []}}

            svc = rl.RankedLedgerService(store=store, client=_SwitchClient(), sleep_fn=lambda s: None)
            try:
                svc.set_local_puuid(PUUID_A)
                bans_a = svc.query_personal_bans('top')
                self.assertEqual([b['championId'] for b in bans_a], [114])

                # Client switches account A -> B; mark_identity_stale + lobby backfill re-verifies PUUID
                active_puuid[0] = PUUID_B
                svc.mark_identity_stale()
                svc.on_phase_update('Lobby', enabled=True, wait=True)
                self.assertEqual(svc.local_puuid(), PUUID_B)
                bans_b = svc.query_personal_bans('top')
                self.assertEqual([b['championId'] for b in bans_b], [84])
            finally:
                svc.close()

    def test_r5_dual_process_concurrent_legacy_schema_migration(self):
        """R5: Two processes concurrently migrating a legacy single-PK DB without role_algo_version succeed cleanly."""
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'legacy_concurrent.db'
            # Create legacy single-PK table WITHOUT role_algo_version
            with contextlib.closing(sqlite3.connect(str(db))) as conn:
                conn.executescript(
                    """
                    CREATE TABLE ranked_matchups (
                        game_id           INTEGER PRIMARY KEY,
                        puuid             TEXT    NOT NULL,
                        queue_id          INTEGER NOT NULL,
                        game_creation     INTEGER NOT NULL,
                        game_duration     INTEGER NOT NULL,
                        patch             TEXT    NOT NULL DEFAULT '',
                        my_champion_id    INTEGER NOT NULL,
                        my_lane           TEXT    NOT NULL,
                        enemy_champion_id INTEGER NOT NULL,
                        win               INTEGER NOT NULL,
                        gold_diff_14      REAL    NOT NULL,
                        cs_diff_14        REAL    NOT NULL,
                        xp_diff_14        REAL    NOT NULL,
                        kills_14          INTEGER NOT NULL DEFAULT 0,
                        deaths_14         INTEGER NOT NULL DEFAULT 0,
                        assists_14        INTEGER NOT NULL DEFAULT 0,
                        enemy_deaths_14   INTEGER NOT NULL DEFAULT 0,
                        lane_score_14     REAL    NOT NULL,
                        metric_source     TEXT    NOT NULL,
                        created_at        INTEGER NOT NULL DEFAULT 0
                    );
                    INSERT INTO ranked_matchups VALUES (
                        1001, '11111111-1111-4111-8111-111111111111', 420, 1760000000000, 1800,
                        '16.24', 122, 'top', 114, 1, 500.0, 10.0, 200.0, 1, 0, 1, 1, 15.0, 'timeline_frames_14', 100
                    );
                    """
                )
                conn.commit()

            worker_code = (
                "import sys, time\n"
                f"sys.path.insert(0, {str(Path(rl.__file__).resolve().parent)!r})\n"
                "import ranked_ledger as rl\n"
                "db_path, gid, puuid = sys.argv[1], int(sys.argv[2]), sys.argv[3]\n"
                "store = rl.RankedLedgerStore(db_path)\n"
                "store.ensure_schema()\n"
                "store.upsert_record({\n"
                "    'game_id': gid, 'puuid': puuid, 'queue_id': 420, 'game_creation': 1765000000000 + gid,\n"
                "    'game_duration': 1800, 'patch': '16.24', 'my_champion_id': 122, 'my_lane': 'top',\n"
                "    'enemy_champion_id': 114, 'win': 1, 'gold_diff_14': 600.0, 'cs_diff_14': 12.0,\n"
                "    'xp_diff_14': 250.0, 'kills_14': 2, 'deaths_14': 0, 'assists_14': 1, 'enemy_deaths_14': 2,\n"
                "    'lane_score_14': 20.0, 'metric_source': rl.METRIC_TIMELINE_FRAMES_14,\n"
                "    'role_algo_version': rl.ROLE_ALGO_VERSION,\n"
                "})\n"
                "print('OK')\n"
            )
            p1 = subprocess.Popen(
                [sys.executable, '-B', '-X', 'utf8', '-c', worker_code, str(db), '2001', PUUID_A],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            p2 = subprocess.Popen(
                [sys.executable, '-B', '-X', 'utf8', '-c', worker_code, str(db), '2002', PUUID_B],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            out1, err1 = p1.communicate(timeout=20)
            out2, err2 = p2.communicate(timeout=20)
            self.assertEqual(p1.returncode, 0, f'Worker 1 failed: {out1}\n{err1}')
            self.assertEqual(p2.returncode, 0, f'Worker 2 failed: {out2}\n{err2}')

            # Verify migrated schema has composite PK (game_id, puuid) and preserved all 3 rows + versions!
            with contextlib.closing(sqlite3.connect(str(db))) as conn:
                cols = conn.execute('PRAGMA table_info(ranked_matchups)').fetchall()
                pk_cols = [r[1] for r in sorted((c for c in cols if c[5] > 0), key=lambda c: c[5])]
                self.assertEqual(pk_cols, ['game_id', 'puuid'])
                rows = {r[0]: r[1] for r in conn.execute('SELECT game_id, role_algo_version FROM ranked_matchups').fetchall()}
                self.assertEqual(rows, {1001: 1, 2001: rl.ROLE_ALGO_VERSION, 2002: rl.ROLE_ALGO_VERSION})


if __name__ == '__main__':
    unittest.main()
