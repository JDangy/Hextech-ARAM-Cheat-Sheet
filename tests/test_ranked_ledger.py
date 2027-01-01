"""Comprehensive offline unit tests for the pure-local Ranked 14-minute laning ledger,
personal recommended Ban capsule, BP matchup micro-tags, and strict zero-in-game-I/O guarantees.
"""
from __future__ import annotations

import io
import json
import re
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.append(str(ROOT / 'src'))
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))

import build_standalone
import ranked_ban_overlay as ban_ui
import ranked_bp_overlay as bp_ui
import ranked_ledger as rl
import ranked_stats as rs

PUUID_ME = '11111111-1111-1111-1111-111111111111'
PUUID_EN = '22222222-2222-2222-2222-222222222222'


def _make_game(
    game_id: int,
    *,
    queue_id: int = 420,
    game_creation: int = 1_700_000_000_000,
    game_duration: int = 1800,
    patch: str = '16.8.123.456',
    my_champ: int = 122,
    enemy_champ: int = 114,
    my_lane: str = 'TOP',
    enemy_lane: str = 'TOP',
    win: bool = True,
    my_timeline: dict | None = None,
    en_timeline: dict | None = None,
    my_gold_total: int = 12000,
    en_gold_total: int = 10500,
    my_cs_total: int = 210,
    en_cs_total: int = 180,
    early_surrender: bool = False,
) -> dict:
    my_p = {
        'participantId': 1,
        'teamId': 100,
        'puuid': PUUID_ME,
        'championId': my_champ,
        'individualPosition': my_lane,
        'teamPosition': my_lane,
        'stats': {
            'win': win,
            'goldEarned': my_gold_total,
            'totalMinionsKilled': my_cs_total,
            'neutralMinionsKilled': 0,
            'gameEndedInEarlySurrender': early_surrender,
        },
        'timeline': my_timeline or {},
    }
    en_p = {
        'participantId': 6,
        'teamId': 200,
        'puuid': PUUID_EN,
        'championId': enemy_champ,
        'individualPosition': enemy_lane,
        'teamPosition': enemy_lane,
        'stats': {
            'win': not win,
            'goldEarned': en_gold_total,
            'totalMinionsKilled': en_cs_total,
            'neutralMinionsKilled': 0,
            'gameEndedInEarlySurrender': early_surrender,
        },
        'timeline': en_timeline or {},
    }
    return {
        'gameId': game_id,
        'queueId': queue_id,
        'gameCreation': game_creation,
        'gameDuration': game_duration,
        'gameVersion': patch,
        'participants': [my_p, en_p],
        'participantIdentities': [
            {'participantId': 1, 'player': {'puuid': PUUID_ME}},
            {'participantId': 6, 'player': {'puuid': PUUID_EN}},
        ],
    }


def _make_timeline(
    *,
    my_gold_14: int = 5600,
    en_gold_14: int = 4400,
    my_cs_14: int = 112,
    en_cs_14: int = 90,
    my_xp_14: int = 6200,
    en_xp_14: int = 5400,
    events: list[dict] | None = None,
    frame_count: int = 16,
) -> dict:
    frames = []
    for minute in range(frame_count):
        ev_list = []
        if minute == 10 and events:
            ev_list = list(events)
        if minute == 14 or (frame_count <= 14 and minute == frame_count - 1):
            pframes = {
                '1': {'participantId': 1, 'totalGold': my_gold_14, 'minionsKilled': my_cs_14, 'jungleMinionsKilled': 0, 'xp': my_xp_14},
                '6': {'participantId': 6, 'totalGold': en_gold_14, 'minionsKilled': en_cs_14, 'jungleMinionsKilled': 0, 'xp': en_xp_14},
            }
        else:
            pframes = {
                '1': {'participantId': 1, 'totalGold': minute * 300, 'minionsKilled': minute * 7, 'jungleMinionsKilled': 0, 'xp': minute * 400},
                '6': {'participantId': 6, 'totalGold': minute * 300, 'minionsKilled': minute * 7, 'jungleMinionsKilled': 0, 'xp': minute * 400},
            }
        frames.append({'timestamp': minute * 60_000, 'participantFrames': pframes, 'events': ev_list})
    return {'frames': frames}


class LaningMetricExtractionTests(unittest.TestCase):
    def test_l1_exact_14m_frames_and_kill_cutoff(self):
        game = _make_game(1001, win=False, my_champ=122, enemy_champ=114)
        tl = _make_timeline(
            my_gold_14=5600, en_gold_14=4400,
            my_cs_14=112, en_cs_14=90,
            my_xp_14=6200, en_xp_14=5400,
            events=[
                # Pre-14m solo kill by me (included)
                {'type': 'CHAMPION_KILL', 'timestamp': 360_000, 'killerId': 1, 'victimId': 6, 'assistingParticipantIds': []},
                # Pre-14m kill by me with assist (included)
                {'type': 'CHAMPION_KILL', 'timestamp': 780_000, 'killerId': 1, 'victimId': 6, 'assistingParticipantIds': [2]},
                # Pre-14m death by me (included)
                {'type': 'CHAMPION_KILL', 'timestamp': 840_000, 'killerId': 6, 'victimId': 1, 'assistingParticipantIds': []},
                # Post-14m (15:00 = 900,000ms) death MUST be ignored!
                {'type': 'CHAMPION_KILL', 'timestamp': 900_000, 'killerId': 6, 'victimId': 1, 'assistingParticipantIds': []},
            ],
        )
        rec = rl.extract_laning_14m_record(game, PUUID_ME, timeline=tl)
        self.assertIsNotNone(rec)
        self.assertEqual(rec['metric_source'], rl.METRIC_TIMELINE_FRAMES_14)
        self.assertEqual(rec['my_lane'], 'top')
        self.assertEqual(rec['win'], 0)
        self.assertEqual(rec['gold_diff_14'], 1200.0)
        self.assertEqual(rec['cs_diff_14'], 22.0)
        self.assertEqual(rec['xp_diff_14'], 800.0)
        self.assertEqual(rec['kills_14'], 2)
        self.assertEqual(rec['deaths_14'], 1)
        self.assertEqual(rec['enemy_deaths_14'], 2)
        # Even though full game was lost (win=0), 14m lane_score_14 is strongly positive!
        self.assertGreater(rec['lane_score_14'], 25.0)

    def test_l2_weighted_14m_deltas_exact_formula(self):
        # Exact formula: 10 * d("0-10") + 4 * d("10-20")
        my_tl = {
            'goldPerMinDeltas': {'0-10': 310.0, '10-20': 400.0},  # 3100 + 1600 = 4700
            'csDiffPerMinDeltas': {'0-10': -1.2, '10-20': -2.0},  # -12 - 8 = -20
            'xpDiffPerMinDeltas': {'0-10': -40.0, '10-20': -50.0},  # -400 - 200 = -600
        }
        en_tl = {
            'goldPerMinDeltas': {'0-10': 350.0, '10-20': 450.0},  # 3500 + 1800 = 5300 -> diff = -600
        }
        game = _make_game(1002, win=True, my_timeline=my_tl, en_timeline=en_tl)
        rec = rl.extract_laning_14m_record(game, PUUID_ME, timeline=None)
        self.assertIsNotNone(rec)
        self.assertEqual(rec['metric_source'], rl.METRIC_TIMELINE_DELTAS_14)
        self.assertAlmostEqual(rec['gold_diff_14'], -600.0, places=1)
        self.assertAlmostEqual(rec['cs_diff_14'], -20.0, places=1)
        self.assertAlmostEqual(rec['xp_diff_14'], -600.0, places=1)
        self.assertLess(rec['lane_score_14'], -10.0)

    def test_l3_full_game_fallback_and_remake_non_ranked_filtering(self):
        # 28-minute game -> scale_14 = 14 / 28 = 0.5
        game = _make_game(
            1003, game_duration=1680, my_gold_total=11000, en_gold_total=12200,
            my_cs_total=180, en_cs_total=210,
        )
        rec = rl.extract_laning_14m_record(game, PUUID_ME, timeline=None)
        self.assertIsNotNone(rec)
        self.assertEqual(rec['metric_source'], rl.METRIC_FULL_GAME_FALLBACK)
        self.assertAlmostEqual(rec['gold_diff_14'], -600.0, places=1)
        self.assertAlmostEqual(rec['cs_diff_14'], -15.0, places=1)

        # Non-ranked (ARAM 450) and remakes (<240s or early surrender) must return None.
        self.assertIsNone(rl.extract_laning_14m_record(_make_game(1004, queue_id=450), PUUID_ME))
        self.assertIsNone(rl.extract_laning_14m_record(_make_game(1005, game_duration=180), PUUID_ME))
        self.assertIsNone(rl.extract_laning_14m_record(_make_game(1006, early_surrender=True), PUUID_ME))


class LedgerStorageWindowDecayAndNemesisTests(unittest.TestCase):
    def _rec(
        self,
        gid: int,
        enemy: int,
        *,
        my_champ: int = 122,
        lane: str = 'top',
        win: int = 0,
        gold: float = -600.0,
        cs: float = -18.0,
        xp: float = -400.0,
        creation: int | None = None,
        patch: str = '16.8',
        source: str = rl.METRIC_TIMELINE_FRAMES_14,
    ) -> dict:
        return {
            'game_id': gid,
            'puuid': PUUID_ME,
            'queue_id': 420,
            'game_creation': creation if creation is not None else 1_700_000_000_000 + gid * 3_600_000,
            'game_duration': 1800,
            'patch': patch,
            'my_champion_id': my_champ,
            'my_lane': lane,
            'enemy_champion_id': enemy,
            'win': win,
            'gold_diff_14': gold,
            'cs_diff_14': cs,
            'xp_diff_14': xp,
            'kills_14': 0,
            'deaths_14': 0,
            'assists_14': 0,
            'enemy_deaths_14': 0,
            'lane_score_14': rl.compute_lane_score_14(gold, cs, xp),
            'metric_source': source,
        }

    def test_sqlite_dedup_persistence_and_disentangled_loss_not_misclassified(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'ledger.db'
            store = rl.RankedLedgerStore(db)

            # 1) Enemy 114 (Fiora): 4 games, genuine lane nemesis (-620g, -18cs, 1-3)
            fiora_rows = [
                self._rec(1, 114, win=0, gold=-650, cs=-20),
                self._rec(2, 114, win=0, gold=-700, cs=-22),
                self._rec(3, 114, win=1, gold=-500, cs=-14),
                self._rec(4, 114, win=0, gold=-630, cs=-16),
            ]
            # 2) Enemy 86 (Garen): 5 games where player STOMPED lane (+1200g, +22cs) but LOST all 5 games due to team!
            garen_rows = [
                self._rec(10 + i, 86, win=0, gold=1200, cs=22, xp=700) for i in range(5)
            ]
            # 3) Enemy 164 (Camille): only 2 games (-900g) -> below strict min_games=3 floor -> MUST NOT appear!
            camille_rows = [
                self._rec(20, 164, win=0, gold=-900, cs=-25),
                self._rec(21, 164, win=0, gold=-950, cs=-28),
            ]

            inserted_first = store.upsert_records(fiora_rows + garen_rows + camille_rows)
            self.assertEqual(inserted_first, 11)
            # Duplicate insert with same game_ids inserts 0 rows!
            self.assertEqual(store.upsert_records(fiora_rows), 0)

            # Re-open a fresh store instance on the same file to verify persistence across restarts!
            store2 = rl.RankedLedgerStore(db)
            bans = store2.query_personal_bans(PUUID_ME, 'top', banned_ids=(), limit=3, min_games=3)
            self.assertEqual([b['championId'] for b in bans], [114])
            self.assertLess(bans[0]['avgGoldDiff14'], -550)
            # Garen (stomped lane +1200g despite 0-5 full-game record) MUST NOT be suggested as a nemesis ban!
            self.assertNotIn(86, [b['championId'] for b in bans])
            # Camille (<3 games) MUST NOT appear!
            self.assertNotIn(164, [b['championId'] for b in bans])

            # Real-time ban filtering removes Fiora when already banned.
            self.assertEqual(store2.query_personal_bans(PUUID_ME, 'top', banned_ids={114}), [])

            # Personal matchup query for Garen shows 'advantage' (+1200g) with honest 0-5 record!
            garen_pm = store2.query_personal_matchup(PUUID_ME, 'top', 86, my_champ_id=122, min_games=3)
            self.assertIsNotNone(garen_pm)
            self.assertEqual(garen_pm['tone'], 'advantage')
            self.assertEqual(garen_pm['tag'], '你14m +1200g · 0-5')

            # Personal matchup query for Camille (<3 games) strictly returns None!
            self.assertIsNone(store2.query_personal_matchup(PUUID_ME, 'top', 164, my_champ_id=122, min_games=3))

            # Exact champion matchup preference vs lane fallback:
            # Add 3 games playing Sett (875) vs Fiora (+400g) -> querying as Sett returns exact 'champion' scope,
            # querying as Jax (24, 0 games vs Fiora) falls back to 'lane' scope!
            store2.upsert_records([
                self._rec(30 + i, 114, my_champ=875, win=1, gold=400, cs=12) for i in range(3)
            ])
            sett_vs_fiora = store2.query_personal_matchup(PUUID_ME, 'top', 114, my_champ_id=875, min_games=3)
            self.assertEqual(sett_vs_fiora['scope'], 'champion')
            self.assertEqual(sett_vs_fiora['tone'], 'advantage')
            jax_vs_fiora = store2.query_personal_matchup(PUUID_ME, 'top', 114, my_champ_id=24, min_games=3)
            self.assertEqual(jax_vs_fiora['scope'], 'lane')

    def test_sliding_100_game_window_ignores_30_day_cutoff_and_applies_gentle_decay(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = rl.RankedLedgerStore(Path(tmp) / 'window.db')
            # 3 old games from 90 DAYS ago (way past 30 days!) inside the recent 100-game window -> MUST STILL COUNT!
            day_ms = 86_400_000
            now_ms = 1_750_000_000_000
            ancient_vs_teemo = [
                self._rec(1 + i, 17, win=0, gold=-800, cs=-20, creation=now_ms - 90 * day_ms + i * 1000)
                for i in range(3)
            ]
            # 60 filler games vs neutral champ (not negative)
            filler = [
                self._rec(100 + i, 54, win=1, gold=100, cs=2, xp=100, creation=now_ms - (80 - i) * day_ms)
                for i in range(60)
            ]
            # Decay test vs Jax (24): 2 older games (-800g) + 2 very recent games (+800g) -> recent weight > older weight -> avg > 0!
            jax_old = [
                self._rec(200 + i, 24, win=0, gold=-800, cs=-20, xp=-500, creation=now_ms - 85 * day_ms + i * 1000)
                for i in range(2)
            ]
            jax_recent = [
                self._rec(300 + i, 24, win=1, gold=800, cs=20, xp=500, creation=now_ms - (2 - i) * 3_600_000)
                for i in range(2)
            ]
            store.upsert_records(ancient_vs_teemo + filler + jax_old + jax_recent)

            # Teemo from 90 days ago is within last 100 games -> shows up in bans!
            bans = store.query_personal_bans(PUUID_ME, 'top', window_games=100, min_games=3)
            self.assertIn(17, [b['championId'] for b in bans])
            # Jax had equal magnitude old(-800) & recent(+800), so exponential recency decay makes weighted avg POSITIVE!
            jax_pm = store.query_personal_matchup(PUUID_ME, 'top', 24, window_games=100, min_games=3)
            self.assertGreater(jax_pm['avgGoldDiff14'], 0)
            self.assertNotIn(24, [b['championId'] for b in bans])

            # Now push 100 brand-new games -> the 90-day-old Teemo games slide cleanly OUT of the 100-game window!
            newer = [
                self._rec(500 + i, 54, win=1, gold=50, cs=1, xp=100, creation=now_ms + (i + 1) * 60_000)
                for i in range(100)
            ]
            store.upsert_records(newer)
            self.assertEqual(store.query_personal_bans(PUUID_ME, 'top', window_games=100, min_games=3), [])


class PhaseGateZeroInGameIoAndAllowlistTests(unittest.TestCase):
    def test_lcu_timeline_and_game_detail_readonly_allowlist(self):
        # Valid pure-numeric GET paths
        for ok_url in (
            'https://127.0.0.1:54321/lol-match-history/v1/game-timelines/1234567890',
            'https://127.0.0.1:54321/lol-match-history/v1/games/987654321',
            'https://127.0.0.1:54321/lol-summoner/v1/current-summoner',
        ):
            self.assertEqual(rs.validate_local_readonly_url(ok_url, 'GET'), ok_url)

        # Illegal non-numeric / extra-segment / traversal / write methods MUST be rejected!
        for bad_url in (
            'https://127.0.0.1:54321/lol-match-history/v1/game-timelines/',
            'https://127.0.0.1:54321/lol-match-history/v1/game-timelines/abc123',
            'https://127.0.0.1:54321/lol-match-history/v1/game-timelines/123/extra',
            'https://127.0.0.1:54321/lol-match-history/v1/game-timelines/123/../456',
            'https://127.0.0.1:54321/lol-match-history/v1/games/not_digits',
        ):
            with self.assertRaises(ValueError, msg=bad_url):
                rs.validate_local_readonly_url(bad_url, 'GET')

        for method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            with self.assertRaises(ValueError):
                rs.validate_local_readonly_url(
                    'https://127.0.0.1:54321/lol-match-history/v1/game-timelines/123456',
                    method,
                )

    def test_strict_zero_writes_and_zero_scans_in_progress_and_gamestart(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'phase_gate.db'
            store = rl.RankedLedgerStore(db)
            now = [100.0]

            game_end_payload = _make_game(8888, win=False, my_champ=122, enemy_champ=114)
            tl_payload = _make_timeline(my_gold_14=4100, en_gold_14=4800, my_cs_14=85, en_cs_14=105)

            fake_client = Mock()
            fake_client.fetch_current_summoner.return_value = {'puuid': PUUID_ME}
            fake_client.fetch_match_history_raw.return_value = {'games': {'games': [game_end_payload]}}
            fake_client.fetch_game_detail.return_value = game_end_payload
            fake_client.fetch_game_timeline.return_value = tl_payload

            svc = rl.RankedLedgerService(
                store=store,
                client=fake_client,
                backfill_interval=180.0,
                clock=lambda: now[0],
            )
            try:
                # 1. InProgress & GameStart & ChampSelect: STRICTLY 0 LCU calls and 0 DB writes!
                for forbidden_phase in ('InProgress', 'GameStart', 'ChampSelect', 'Matchmaking'):
                    res = svc.on_phase_update(forbidden_phase, enabled=True, wait=True)
                    self.assertEqual(res, 'rejected_in_game')
                self.assertFalse(db.exists(), 'SQLite DB must not even be created during InProgress/GameStart!')
                fake_client.fetch_match_history_raw.assert_not_called()
                fake_client.fetch_game_timeline.assert_not_called()

                # Direct store.upsert_records with enforce_phase=True also blocks InProgress!
                rec = rl.extract_laning_14m_record(game_end_payload, PUUID_ME, timeline=tl_payload)
                self.assertEqual(store.upsert_records([rec], phase='InProgress', enforce_phase=True), 0)
                self.assertFalse(db.exists())

                # 2. Disabled toggle blocks sync even in Lobby / EndOfGame!
                self.assertEqual(svc.on_phase_update('Lobby', enabled=False, wait=True), 'skipped_disabled')
                self.assertFalse(db.exists())

                # 3. EndOfGame: triggers single-match ingest ONCE, writes to SQLite, then deduplicates on repeat ticks!
                self.assertEqual(svc.on_phase_update('EndOfGame', enabled=True, wait=True), 'endgame_sync')
                self.assertTrue(db.is_file())
                self.assertEqual(store.existing_game_ids(PUUID_ME), {8888})
                calls_after_end = fake_client.fetch_match_history_raw.call_count
                self.assertEqual(svc.on_phase_update('EndOfGame', enabled=True, wait=True), 'noop')
                self.assertEqual(fake_client.fetch_match_history_raw.call_count, calls_after_end)

                # 4. Lobby cold-start backfill runs once, then throttles within backfill_interval!
                self.assertEqual(svc.on_phase_update('Lobby', enabled=True, wait=True), 'backfill_sync')
                self.assertEqual(svc.on_phase_update('Lobby', enabled=True, wait=True), 'throttled')
            finally:
                svc.close()


class BanOverlayMutualExclusionAndPackagingTests(unittest.TestCase):
    def test_top_edge_mutual_exclusion_and_personal_ban_rendering(self):
        bp_ban_phase = {
            'isRanked': True, 'queueId': 420, 'timerPhase': 'BAN_PICK',
            'hasPendingBans': True, 'bans': [], 'pickedIds': [],
        }
        bp_pick_done = {
            'isRanked': True, 'queueId': 420, 'timerPhase': 'BAN_PICK',
            'hasPendingBans': False, 'bans': [1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 'pickedIds': [122, 114],
        }
        comp_inactive = {'active': False, 'pills': []}
        comp_active = {'active': True, 'pills': [{'kind': 'damage', 'tone': 'warn', 'text': '⚠ 全物理(4AD)'}]}

        # Ban phase + comp inactive -> show bans
        self.assertTrue(ban_ui.should_show_personal_bans(bp_ban_phase, comp_inactive))
        # Once comp triggers -> MUST yield immediately (never stack two rows!)
        self.assertFalse(ban_ui.should_show_personal_bans(bp_ban_phase, comp_active))
        # Once ban phase ends -> hide bans
        self.assertFalse(ban_ui.should_show_personal_bans(bp_pick_done, comp_inactive))
        # Disabled ledger -> hide bans
        self.assertFalse(ban_ui.should_show_personal_bans(bp_ban_phase, comp_inactive, ledger_enabled=False))

        # Empty nemeses -> render returns None (completely silent!)
        self.assertIsNone(ban_ui.render_personal_ban_bar([], 'top'))

        # Non-empty nemeses -> crisp top capsule with proper geometry clamping
        bans = [
            {'championId': 114, 'avgGoldDiff14': -620, 'goldLabel': '-620g', 'games': 5},
            {'championId': 10, 'avgGoldDiff14': -480, 'goldLabel': '-480g', 'games': 4},
            {'championId': 17, 'avgGoldDiff14': -390, 'goldLabel': '-390g', 'games': 3},
        ]
        img = ban_ui.render_personal_ban_bar(bans, 'top', scale=1.0)
        self.assertIsNotNone(img)
        self.assertTrue(34 <= img.height <= 50)
        mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
        geo = ban_ui.compute_ban_bar_geometry(mon, (320, 180, 1600, 900), img.size)
        self.assertEqual(geo['mode'], 'outer-top')
        self.assertLess(geo['y'] + geo['height'], 180)

    def test_enemy_slot_personal_matchup_micro_tag_renders_cleanly_within_card_bounds(self):
        mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
        client = (320, 180, 1600, 900)
        geo = bp_ui.compute_strip_geometry(mon, client, 'right')

        slot_base = {
            'slot': 0, 'championId': 114, 'locked': True, 'isSelf': False,
            'lane': 'top', 'laneLabel': '上', 'isFlex': False,
            'counters': [
                {'championId': 54, 'delta': 0.041, 'consensus': True},
                {'championId': 75, 'delta': 0.032, 'consensus': True},
                {'championId': 122, 'delta': 0.018, 'consensus': False},
            ],
        }
        img_plain = bp_ui.render_bp_counter_strip([slot_base], geo)
        slot_with_disadv = dict(slot_base, personalMatchup={
            'tone': 'disadvantage', 'tag': '你14m -620g · 1-4', 'games': 5,
        })
        slot_with_adv = dict(slot_base, personalMatchup={
            'tone': 'advantage', 'tag': '你14m +540g · 4-1', 'games': 5,
        })
        img_disadv = bp_ui.render_bp_counter_strip([slot_with_disadv], geo)
        img_adv = bp_ui.render_bp_counter_strip([slot_with_adv], geo)

        # Strip dimensions remain identical (zero height bloat!), and tag pixels visibly render inside slot 0 band.
        self.assertEqual(img_plain.size, img_disadv.size)
        self.assertEqual(img_plain.size, img_adv.size)
        self.assertNotEqual(img_plain.tobytes(), img_disadv.tobytes())
        b0_top, b0_bot = geo['slotBands'][0]
        disadv_pixels = list(img_disadv.crop((0, b0_top, img_disadv.width, b0_bot)).getdata())
        adv_pixels = list(img_adv.crop((0, b0_top, img_adv.width, b0_bot)).getdata())
        self.assertIn(bp_ui.HEX_LEDGER_TAG_STYLES['disadvantage'][1], disadv_pixels)
        self.assertIn(bp_ui.HEX_LEDGER_TAG_STYLES['advantage'][1], adv_pixels)

    def test_overlay_top_edge_mutual_exclusion_runtime_and_preference_sync(self):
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

        with patch.dict(sys.modules, stubs), tempfile.TemporaryDirectory() as tmp:
            import overlay
            from playbook_overlay import GamePreferences, read_game_settings

            # Preference default & override
            self.assertTrue(GamePreferences().ranked_ledger_enabled)
            cfg = Path(tmp) / 'settings.json'
            cfg.write_text(json.dumps({'ranked_ledger_enabled': False}), encoding='utf-8')
            self.assertFalse(read_game_settings(cfg).ranked_ledger_enabled)

            # Seed local SQLite ledger with 4 losing games vs Fiora (114) in top.
            store = rl.RankedLedgerStore(Path(tmp) / 'runtime.db')
            store.upsert_records([
                {
                    'game_id': 9000 + i, 'puuid': PUUID_ME, 'queue_id': 420,
                    'game_creation': 1_750_000_000_000 + i * 1000, 'game_duration': 1800, 'patch': '16.8',
                    'my_champion_id': 122, 'my_lane': 'top', 'enemy_champion_id': 114, 'win': 0,
                    'gold_diff_14': -620.0, 'cs_diff_14': -18.0, 'xp_diff_14': -400.0,
                    'kills_14': 0, 'deaths_14': 2, 'assists_14': 0, 'enemy_deaths_14': 0,
                    'lane_score_14': -22.0, 'metric_source': rl.METRIC_TIMELINE_FRAMES_14,
                }
                for i in range(4)
            ])
            ledger_svc = rl.RankedLedgerService(store=store)
            ledger_svc.set_local_puuid(PUUID_ME)

            class _FakePanel:
                def __init__(self, hwnd):
                    self.hwnd = hwnd
                    self._controls = {}
                    self.visible = False
                    self.desired = False
                    self.last_img = None

                def show_image(self, img, persistent=False, *, hotspots=None):
                    self.visible = self.desired = True
                    self.last_img = img
                    return True

                def show_decoration(self, img):
                    self.visible = self.desired = True
                    self.last_img = img
                    return True

                def keep_above(self, other):
                    pass

                def take_actions(self):
                    return []

                def hide(self):
                    self.visible = self.desired = False

            sh = object.__new__(overlay.Shower)
            sh.settings = GamePreferences(
                ranked_bp_counter_enabled=True, ranked_bp_runes_enabled=False,
                ranked_bp_comp_enabled=True, ranked_ledger_enabled=True, ranked_stats_enabled=False,
            )
            mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
            sh.panel = Mock(desired=False, mon=mon)
            sh.draft_right = sh.draft_panel = None
            sh.ranked_ledger = ledger_svc
            sh.ranked_bp_left = _FakePanel(4001)
            sh.ranked_bp_right = _FakePanel(4002)
            sh.ranked_bp_dropdown = _FakePanel(4003)
            sh.ranked_bp_runes = _FakePanel(4004)
            sh.ranked_bp_rune_tip = _FakePanel(4005)
            sh.ranked_bp_comp = _FakePanel(4006)
            sh.ranked_bp_bans = _FakePanel(4007)
            sh.ranked_bp_manual_lanes = {}
            sh.ranked_bp_open_menu = None
            sh.ranked_bp_hover_item = None
            sh.ranked_bp_hover_btn = None
            sh.ranked_bp_strip_meta = {}
            sh.ranked_bp_dropdown_meta = None
            sh.ranked_bp_key = None
            sh.ranked_bp_dropdown_key = None
            sh.ranked_bp_runes_key = None
            sh.ranked_bp_rune_tip_key = None
            sh.ranked_bp_comp_key = None
            sh.ranked_bp_bans_key = None
            sh.ranked_bp_rune_index = 0
            sh.ranked_bp_rune_context = None
            sh.ranked_bp_rune_bar_meta = None
            sh.ranked_bp_rune_hover = None
            sh.ranked_bp_session_sig = None
            sh._bp_prev_keys = (False, False, False)
            sh.visit = (777, None, 'champ_select', 1)

            target = (777, (320, 180, 1600, 900), 'client')
            # 1) Ban phase, comp inactive -> personal bans SHOW, comp HIDDEN!
            bp_ban = {
                'isRanked': True, 'queueId': 420, 'anonymous': True,
                'timerPhase': 'BAN_PICK', 'hasPendingBans': True, 'bans': [],
                'myTeam': [{'slot': 0, 'cellId': 0, 'championId': None, 'locked': False, 'assignedPosition': 'top', 'isSelf': True}],
                'theirTeam': [],
            }
            with patch('ranked_insights.analyze_bp_comp', return_value={'active': False, 'pills': []}):
                sh._refresh_ranked_bp_top_edge(target, mon, bp_ban, [], [])
            self.assertTrue(sh.ranked_bp_bans.visible)
            self.assertFalse(sh.ranked_bp_comp.visible)

            # 2) Comp health pill triggers -> comp SHOWS, personal bans IMMEDIATELY YIELD/HIDE!
            with patch('ranked_insights.analyze_bp_comp', return_value={
                'active': True,
                'pills': [{'kind': 'damage', 'tone': 'warn', 'text': '⚠ 全物理(4AD)'}],
            }):
                sh._refresh_ranked_bp_top_edge(target, mon, bp_ban, [], [])
            self.assertTrue(sh.ranked_bp_comp.visible)
            self.assertFalse(sh.ranked_bp_bans.visible)
            ledger_svc.close()

    def test_build_standalone_whitelist_and_pure_readonly_audit(self):
        replacements = build_standalone.sources()
        self.assertIn('mvp/vision/ranked_ledger.py', replacements)
        self.assertIn('mvp/vision/ranked_ban_overlay.py', replacements)

        base_files = [name for name in replacements if not build_standalone.is_ranked_addition(name)]
        buf = io.BytesIO()
        manifest = {'files': [{'path': name, 'bytes': 1, 'sha256': '0' * 64} for name in base_files]}
        with zipfile.ZipFile(buf, 'w') as zf:
            zf.writestr('manifest.json', json.dumps(manifest))
            for name in base_files:
                zf.writestr(name, b'x')
        buf.seek(0)
        with zipfile.ZipFile(buf, 'r') as zf:
            _, additions = build_standalone.check_paths(zf, replacements, seed_sha256='0' * 64)
            self.assertIn('mvp/vision/ranked_ledger.py', additions)
            self.assertIn('mvp/vision/ranked_ban_overlay.py', additions)

        # Static pure-readonly audit on new modules
        forbidden = re.compile(r"method\s*=\s*['\"](?:POST|PUT|PATCH|DELETE)['\"]", re.IGNORECASE)
        for rel in ('src/ranked_ledger.py', 'src/ranked_ban_overlay.py'):
            text = (ROOT / rel).read_text(encoding='utf-8')
            self.assertIsNone(forbidden.search(text), rel)

    def test_m2_champ_select_tracker_emits_when_has_pending_bans_flips_on_empty_ban(self):
        """M2: Empty-ban completion flips hasPendingBans True->False and immediately emits a new state."""
        import game_states as gs

        def _payload(pending: bool) -> dict:
            return {
                'state': gs.CHAMP_SELECT,
                'heroId': None,
                'hero': None,
                'source': 'lcu-champ-select',
                'draft': {
                    'queueId': 420,
                    'team': [],
                    'bench': [],
                    'bp': {
                        'queueId': 420,
                        'isRanked': True,
                        'hasPendingBans': pending,
                        'bans': [114, 157],
                        'myTeam': [{'slot': 0, 'championId': None, 'locked': False, 'assignedPosition': 'top'}],
                        'theirTeam': [],
                    },
                },
            }

        tracker = gs.ChampSelectTracker()
        with patch.object(gs, 'champ_select_payload', return_value=_payload(True)):
            first = tracker.poll(100.0)
            self.assertIsNotNone(first)
            # Identical payload is deduplicated
            self.assertIsNone(tracker.poll(100.4))
        # Ban phase ends with an empty 10th ban -> bans/teams identical, ONLY hasPendingBans flips to False!
        with patch.object(gs, 'champ_select_payload', return_value=_payload(False)):
            second = tracker.poll(100.8)
            self.assertIsNotNone(second)
            self.assertFalse(second['draft']['bp']['hasPendingBans'])

    def test_m5_composite_primary_key_multi_account_and_lossless_legacy_migration(self):
        """M5: Composite PRIMARY KEY (game_id, puuid) supports shared-device Flex games & lossless migration."""
        import contextlib
        import sqlite3

        puuid_a = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'
        puuid_b = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb'

        def _mk_rec(gid: int, puuid: str, gold: float) -> dict:
            return {
                'game_id': gid,
                'puuid': puuid,
                'queue_id': 440,
                'game_creation': 1_710_000_000_000 + gid,
                'game_duration': 1800,
                'patch': '16.24',
                'my_champion_id': 122,
                'my_lane': 'top',
                'enemy_champion_id': 114,
                'win': 1 if gold > 0 else 0,
                'gold_diff_14': gold,
                'cs_diff_14': 10.0,
                'xp_diff_14': 200.0,
                'kills_14': 1,
                'deaths_14': 0,
                'assists_14': 0,
                'enemy_deaths_14': 1,
                'lane_score_14': rl.compute_lane_score_14(gold, 10.0, 200.0),
                'metric_source': rl.METRIC_TIMELINE_FRAMES_14,
            }

        with tempfile.TemporaryDirectory() as tmp:
            # 1) Fresh DB: same game_id for two different accounts both persist; same (game_id, puuid) deduplicates.
            fresh_db = Path(tmp) / 'fresh.db'
            store = rl.RankedLedgerStore(fresh_db)
            self.assertEqual(store.upsert_records([_mk_rec(9001, puuid_a, -500.0)]), 1)
            self.assertEqual(store.upsert_records([_mk_rec(9001, puuid_b, 400.0)]), 1)
            self.assertEqual(store.upsert_records([_mk_rec(9001, puuid_a, -500.0)]), 0)
            self.assertEqual(len(store.recent_records(puuid_a)), 1)
            self.assertEqual(len(store.recent_records(puuid_b)), 1)
            self.assertEqual(store.recent_records(puuid_a)[0]['gold_diff_14'], -500.0)
            self.assertEqual(store.recent_records(puuid_b)[0]['gold_diff_14'], 400.0)

            # 2) Legacy DB with old single-column `game_id INTEGER PRIMARY KEY`:
            legacy_db = Path(tmp) / 'legacy.db'
            with contextlib.closing(sqlite3.connect(str(legacy_db))) as conn:
                conn.executescript("""
                    CREATE TABLE ranked_matchups (
                        game_id INTEGER PRIMARY KEY,
                        puuid TEXT NOT NULL,
                        queue_id INTEGER NOT NULL,
                        game_creation INTEGER NOT NULL,
                        game_duration INTEGER NOT NULL,
                        patch TEXT NOT NULL DEFAULT '',
                        my_champion_id INTEGER NOT NULL,
                        my_lane TEXT NOT NULL,
                        enemy_champion_id INTEGER NOT NULL,
                        win INTEGER NOT NULL,
                        gold_diff_14 REAL NOT NULL,
                        cs_diff_14 REAL NOT NULL,
                        xp_diff_14 REAL NOT NULL,
                        kills_14 INTEGER NOT NULL DEFAULT 0,
                        deaths_14 INTEGER NOT NULL DEFAULT 0,
                        assists_14 INTEGER NOT NULL DEFAULT 0,
                        enemy_deaths_14 INTEGER NOT NULL DEFAULT 0,
                        lane_score_14 REAL NOT NULL,
                        metric_source TEXT NOT NULL,
                        created_at INTEGER NOT NULL DEFAULT 0
                    );
                """)
                conn.execute(
                    """
                    INSERT INTO ranked_matchups VALUES (
                        8888, ?, 440, 1710000000000, 1800, '16.24',
                        122, 'top', 114, 0, -650.0, -15.0, -300.0,
                        0, 2, 0, 0, -15.0, 'timeline_frames_14', 100
                    )
                    """,
                    (puuid_a,),
                )
                conn.commit()

            migrated = rl.RankedLedgerStore(legacy_db)
            # Read-only query works safely on legacy schema before migration
            self.assertEqual(len(migrated.recent_records(puuid_a)), 1)
            # Writing a second account's record for the SAME game_id triggers atomic lossless migration!
            self.assertEqual(migrated.upsert_records([_mk_rec(8888, puuid_b, 350.0)]), 1)
            self.assertEqual(len(migrated.recent_records(puuid_a)), 1)
            self.assertEqual(migrated.recent_records(puuid_a)[0]['gold_diff_14'], -650.0)
            self.assertEqual(len(migrated.recent_records(puuid_b)), 1)
            self.assertEqual(migrated.recent_records(puuid_b)[0]['gold_diff_14'], 350.0)

            with contextlib.closing(sqlite3.connect(str(legacy_db))) as conn:
                cols = conn.execute('PRAGMA table_info(ranked_matchups)').fetchall()
                pk_cols = [r[1] for r in sorted((r for r in cols if r[5] > 0), key=lambda r: r[5])]
                self.assertEqual(pk_cols, ['game_id', 'puuid'])

    def test_p14_wal_mode_and_clear_all_prevents_resurrection_and_concurrent_upsert(self):
        import contextlib
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'wal_clear.db'
            store = rl.RankedLedgerStore(db)
            rec_old = {
                'game_id': 5001, 'puuid': PUUID_ME, 'queue_id': 420,
                'game_creation': 1_700_000_000_000, 'game_duration': 1800, 'patch': '16.24',
                'my_champion_id': 122, 'my_lane': 'top', 'enemy_champion_id': 114, 'win': 0,
                'gold_diff_14': -500.0, 'cs_diff_14': -12.0, 'xp_diff_14': -200.0,
                'kills_14': 0, 'deaths_14': 2, 'assists_14': 0, 'enemy_deaths_14': 0,
                'lane_score_14': -14.0, 'metric_source': rl.METRIC_TIMELINE_FRAMES_14,
            }
            self.assertEqual(store.upsert_records([rec_old]), 1)

            # Verify SQLite WAL mode is enabled (P1-4)
            with contextlib.closing(store._connect()) as conn:
                mode = str(conn.execute('PRAGMA journal_mode').fetchone()[0]).lower()
                self.assertEqual(mode, 'wal')

            store.set_meta(f'backfill_cursor:{PUUID_ME}', '{"nextBegIndex":20,"rankedScanned":10,"completed":false}')
            cleared = store.clear_all(now_ms=1_700_000_500_000)
            self.assertEqual(cleared, 1)
            self.assertEqual(store.get_cleared_at_ms(), 1_700_000_500_000)
            self.assertEqual(store.get_meta(f'backfill_cursor:{PUUID_ME}', ''), '')

            # Concurrent/late upsert of an old game (<= cleared_at_ms) MUST be rejected!
            self.assertEqual(store.upsert_records([rec_old]), 0)
            self.assertEqual(store.total_games(), 0)

            # Sync worker running 180s later must skip old games <= cleared_at_ms (zero resurrection!)
            old_summary = {'gameId': 5001, 'queueId': 420, 'gameCreation': 1_700_000_000_000, 'gameDuration': 1800}
            new_summary = {'gameId': 5002, 'queueId': 420, 'gameCreation': 1_700_001_000_000, 'gameDuration': 1800}
            new_detail = {
                'gameId': 5002, 'queueId': 420, 'gameCreation': 1_700_001_000_000, 'gameDuration': 1800,
                'gameVersion': '16.24.1',
                'participantIdentities': [
                    {'participantId': 1, 'player': {'puuid': PUUID_ME}},
                    {'participantId': 6, 'player': {'puuid': PUUID_EN}},
                ],
                'participants': [
                    {'participantId': 1, 'teamId': 100, 'championId': 122,
                     'timeline': {'lane': 'TOP', 'role': 'SOLO', 'goldPerMinDeltas': {'0-10': 380.0, '10-20': 420.0},
                                  'creepsPerMinDeltas': {'0-10': 7.0, '10-20': 8.0},
                                  'xpPerMinDeltas': {'0-10': 450.0, '10-20': 500.0}},
                     'stats': {'win': True, 'goldEarned': 12000, 'totalMinionsKilled': 180, 'neutralMinionsKilled': 10,
                               'champLevel': 15, 'kills': 5, 'deaths': 2, 'assists': 3}},
                    {'participantId': 6, 'teamId': 200, 'championId': 114,
                     'timeline': {'lane': 'TOP', 'role': 'SOLO', 'goldPerMinDeltas': {'0-10': 330.0, '10-20': 360.0},
                                  'creepsPerMinDeltas': {'0-10': 6.0, '10-20': 6.5},
                                  'xpPerMinDeltas': {'0-10': 400.0, '10-20': 440.0}},
                     'stats': {'win': False, 'goldEarned': 9800, 'totalMinionsKilled': 150, 'neutralMinionsKilled': 5,
                               'champLevel': 14, 'kills': 2, 'deaths': 5, 'assists': 1}},
                ],
            }

            class _FakeClient:
                def in_backoff(self): return False
                def fetch_current_summoner(self): return {'puuid': PUUID_ME}
                def fetch_match_history_raw(self, puuid, beg_index=0, end_index=19):
                    return {'games': {'games': [new_summary, old_summary]}} if beg_index == 0 else {'games': {'games': []}}
                def fetch_game_detail_with_status(self, gid):
                    return (200, new_detail) if gid == 5002 else (404, None)
                def fetch_game_timeline_with_status(self, gid):
                    return (404, None)

            svc = rl.RankedLedgerService(store=store, client=_FakeClient(), sleep_fn=lambda s: None)
            svc._current_phase = 'Lobby'
            svc._sync_worker(mode='backfill', max_games=10)
            rows = store.recent_records(PUUID_ME)
            self.assertEqual([r['game_id'] for r in rows], [5002])
            svc.close()

    def test_p16_429_and_transport_error_abort_without_downgrade_while_404_degrades(self):
        detail = {
            'gameId': 6101, 'queueId': 420, 'gameCreation': 1_750_000_000_000, 'gameDuration': 1800,
            'gameVersion': '16.24.1',
            'participantIdentities': [
                {'participantId': 1, 'player': {'puuid': PUUID_ME}},
                {'participantId': 6, 'player': {'puuid': PUUID_EN}},
            ],
            'participants': [
                {'participantId': 1, 'teamId': 100, 'championId': 122,
                 'timeline': {'lane': 'TOP', 'role': 'SOLO', 'goldPerMinDeltas': {'0-10': 380.0, '10-20': 420.0},
                              'creepsPerMinDeltas': {'0-10': 7.0, '10-20': 8.0},
                              'xpPerMinDeltas': {'0-10': 450.0, '10-20': 500.0}},
                 'stats': {'win': True, 'goldEarned': 12000, 'totalMinionsKilled': 180, 'neutralMinionsKilled': 10,
                           'champLevel': 15, 'kills': 5, 'deaths': 2, 'assists': 3}},
                {'participantId': 6, 'teamId': 200, 'championId': 114,
                 'timeline': {'lane': 'TOP', 'role': 'SOLO', 'goldPerMinDeltas': {'0-10': 330.0, '10-20': 360.0},
                              'creepsPerMinDeltas': {'0-10': 6.0, '10-20': 6.5},
                              'xpPerMinDeltas': {'0-10': 400.0, '10-20': 440.0}},
                 'stats': {'win': False, 'goldEarned': 9800, 'totalMinionsKilled': 150, 'neutralMinionsKilled': 5,
                           'champLevel': 14, 'kills': 2, 'deaths': 5, 'assists': 1}},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            # 1) 429 on timeline -> abort round, 0 rows persisted (no permanent L2 downgrade!)
            for fail_status in (429, 0):
                db = Path(tmp) / f'fail_{fail_status}.db'
                store = rl.RankedLedgerStore(db)
                backoff_flag = [False]

                class _RateLimitedClient:
                    def in_backoff(self): return backoff_flag[0]
                    def fetch_current_summoner(self): return {'puuid': PUUID_ME}
                    def fetch_match_history_raw(self, puuid, beg_index=0, end_index=19):
                        return {'games': {'games': [{'gameId': 6101, 'queueId': 420, 'gameCreation': 1_750_000_000_000, 'gameDuration': 1800}]}}
                    def fetch_game_detail_with_status(self, gid):
                        return (200, detail)
                    def fetch_game_timeline_with_status(self, gid):
                        if fail_status == 429:
                            backoff_flag[0] = True
                        return (fail_status, None)

                svc = rl.RankedLedgerService(store=store, client=_RateLimitedClient(), sleep_fn=lambda s: None)
                svc._current_phase = 'Lobby'
                svc._sync_worker(mode='backfill', max_games=10)
                self.assertEqual(store.total_games(), 0, msg=f'status={fail_status} must not permanently downgrade')
                svc.close()

            # 2) Explicit 404 on timeline -> degrades cleanly to L2 delta and persists!
            db404 = Path(tmp) / 'ok_404.db'
            store404 = rl.RankedLedgerStore(db404)

            class _NotFoundTimelineClient:
                def in_backoff(self): return False
                def fetch_current_summoner(self): return {'puuid': PUUID_ME}
                def fetch_match_history_raw(self, puuid, beg_index=0, end_index=19):
                    return {'games': {'games': [{'gameId': 6101, 'queueId': 420, 'gameCreation': 1_750_000_000_000, 'gameDuration': 1800}]}} if beg_index == 0 else {'games': {'games': []}}
                def fetch_game_detail_with_status(self, gid):
                    return (200, detail)
                def fetch_game_timeline_with_status(self, gid):
                    return (404, None)

            svc404 = rl.RankedLedgerService(store=store404, client=_NotFoundTimelineClient(), sleep_fn=lambda s: None)
            svc404._current_phase = 'Lobby'
            svc404._sync_worker(mode='backfill', max_games=10)
            rows = store404.recent_records(PUUID_ME)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['metric_source'], rl.METRIC_TIMELINE_DELTAS_14)
            svc404.close()

    def test_opt2_progressive_80_game_backfill_tiered_timeline_and_shared_client(self):
        # 45 ranked games: recent 30 fetch timeline (L1), games 31..45 skip timeline (L2 deltas)
        all_games = [
            {'gameId': 80000 + i, 'queueId': 420, 'gameCreation': 1_760_000_000_000 - i * 1000, 'gameDuration': 1800}
            for i in range(45)
        ]

        def _mk_detail(gid):
            return {
                'gameId': gid, 'queueId': 420, 'gameCreation': 1_760_000_000_000 - (gid - 80000) * 1000,
                'gameDuration': 1800, 'gameVersion': '16.24.1',
                'participantIdentities': [
                    {'participantId': 1, 'player': {'puuid': PUUID_ME}},
                    {'participantId': 6, 'player': {'puuid': PUUID_EN}},
                ],
                'participants': [
                    {'participantId': 1, 'teamId': 100, 'championId': 122,
                     'timeline': {'lane': 'TOP', 'role': 'SOLO', 'goldPerMinDeltas': {'0-10': 380.0, '10-20': 420.0},
                                  'creepsPerMinDeltas': {'0-10': 7.0, '10-20': 8.0},
                                  'xpPerMinDeltas': {'0-10': 450.0, '10-20': 500.0}},
                     'stats': {'win': True, 'goldEarned': 12000, 'totalMinionsKilled': 180, 'neutralMinionsKilled': 10,
                               'champLevel': 15, 'kills': 5, 'deaths': 2, 'assists': 3}},
                    {'participantId': 6, 'teamId': 200, 'championId': 114,
                     'timeline': {'lane': 'TOP', 'role': 'SOLO', 'goldPerMinDeltas': {'0-10': 330.0, '10-20': 360.0},
                                  'creepsPerMinDeltas': {'0-10': 6.0, '10-20': 6.5},
                                  'xpPerMinDeltas': {'0-10': 400.0, '10-20': 440.0}},
                     'stats': {'win': False, 'goldEarned': 9800, 'totalMinionsKilled': 150, 'neutralMinionsKilled': 5,
                               'champLevel': 14, 'kills': 2, 'deaths': 5, 'assists': 1}},
                ],
            }

        timeline_frames = {
            'frames': [
                {'timestamp': 0, 'participantFrames': {
                    '1': {'totalGold': 500, 'minionsKilled': 0, 'jungleMinionsKilled': 0, 'xp': 0},
                    '6': {'totalGold': 500, 'minionsKilled': 0, 'jungleMinionsKilled': 0, 'xp': 0},
                }, 'events': []},
                {'timestamp': 840_000, 'participantFrames': {
                    '1': {'totalGold': 5200, 'minionsKilled': 110, 'jungleMinionsKilled': 0, 'xp': 6200},
                    '6': {'totalGold': 4600, 'minionsKilled': 96, 'jungleMinionsKilled': 0, 'xp': 5700},
                }, 'events': []},
            ],
        }
        tl_calls = []
        sleeps = []

        class _PagedClient:
            def in_backoff(self): return False
            def fetch_current_summoner(self): return {'puuid': PUUID_ME}
            def fetch_match_history_raw(self, puuid, beg_index=0, end_index=19):
                return {'games': {'games': all_games[beg_index:end_index + 1]}}
            def fetch_game_detail_with_status(self, gid):
                return (200, _mk_detail(gid))
            def fetch_game_timeline_with_status(self, gid):
                tl_calls.append(gid)
                return (200, timeline_frames)

        with tempfile.TemporaryDirectory() as tmp:
            store = rl.RankedLedgerStore(Path(tmp) / 'paged.db')
            svc = rl.RankedLedgerService(
                store=store,
                client=_PagedClient(),
                backfill_target_games=80,
                backfill_batch_size=10,
                timeline_recent_limit=30,
                sleep_fn=lambda s: sleeps.append(s),
            )
            svc._current_phase = 'Lobby'
            # Round 1: processes 10 games (all L1 timeline)
            svc._sync_worker(mode='backfill', max_games=80)
            self.assertEqual(store.total_games(), 10)
            self.assertEqual(len(tl_calls), 10)
            self.assertGreater(len(sleeps), 0)
            # Rounds 2..5 finish all 45 games; games 31..45 must NOT call timeline!
            for _ in range(4):
                svc._sync_worker(mode='backfill', max_games=80)
            self.assertEqual(store.total_games(), 45)
            self.assertEqual(len(tl_calls), 30)
            rows = store.recent_records(PUUID_ME, window_games=100)
            l1 = sum(1 for r in rows if r['metric_source'] == rl.METRIC_TIMELINE_FRAMES_14)
            l2 = sum(1 for r in rows if r['metric_source'] == rl.METRIC_TIMELINE_DELTAS_14)
            self.assertEqual((l1, l2), (30, 15))
            # Cursor marked completed -> subsequent round does zero extra timeline/detail fetches
            svc._sync_worker(mode='backfill', max_games=80)
            self.assertEqual(len(tl_calls), 30)
            svc.close()

        # Verify overlay.Shower isolates RankedLedgerService onto its own 1-worker LocalRankedClient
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
            sh = object.__new__(overlay.Shower)
            sh.ranked_stats = None
            sh.ranked_ledger = None
            st_svc = sh._ranked_stats_service()
            lg_svc = sh._ranked_ledger_service()
            self.assertIsNot(lg_svc._client, st_svc.client)
            self.assertEqual(lg_svc._client.max_workers, 1)
            self.assertIsNotNone(st_svc.client.log_fn)
            st_svc.close()
            lg_svc.close()


class V119RoleSolverUpgradeAndSyncTests(unittest.TestCase):
    """v0.1.119 regression tests: multi-signal 5v5 role solver, legacy v1 overwrite, SGP backfill,
    hidden-profile non-displacement proof, desktop async refresh, and cross-elevation mutex dialog.
    """

    @staticmethod
    def _make_5v5_v4_game_and_timeline(
        game_id: int,
        *,
        my_slot_pid: int = 4,
        my_champ: int = 222,       # Jinx (ADC)
        enemy_adc_champ: int = 51, # Caitlyn (ADC)
        enemy_sup_champ: int = 412,# Thresh (Support)
        enemy_top_champ: int = 75, # Nasus (Top, mislabeled NONE/DUO_SUPPORT!)
        enemy_jg_champ: int = 102, # Shyvana (Jungle, mislabeled NONE/DUO_SUPPORT!)
        creation: int = 1_765_000_000_000,
        hide_enemy_puuids: bool = False,
        double_smite_enemy: bool = False,
        afk_enemy_pid: int | None = None,
    ) -> tuple[dict, dict]:
        """Build a realistic LCU Match-V4 5v5 game where Riot mislabels Nasus/Shyvana/ADC as NONE/DUO_SUPPORT."""
        # Team 100 (Blue): 1=Top, 2=Jungle(Smite), 3=Mid, 4=ADC(me), 5=Support(World Atlas 3866)
        # Team 200 (Red):  6=Nasus Top(mislabeled!), 7=Shyvana JG(Smite, mislabeled!), 8=Mid, 9=Caitlyn ADC, 10=Thresh Sup(3869)
        t1_specs = [
            (1, 100, 122, 4, 12, 0, 88, 0, 'NONE', 'DUO_SUPPORT'),
            (2, 100, 64, 11, 4, 0, 12, 72, 'NONE', 'DUO_SUPPORT'),
            (3, 100, 103, 4, 14, 0, 96, 0, 'MIDDLE', 'SOLO'),
            (4, 100, my_champ, 4, 7, 0, 108, 0, 'NONE', 'DUO_SUPPORT'),
            (5, 100, 89, 4, 14, 3866, 18, 0, 'BOTTOM', 'DUO_SUPPORT'),
        ]
        t2_specs = [
            (6, 200, enemy_top_champ, 11 if double_smite_enemy else 4, 12, 0, 74, 0, 'NONE', 'DUO_SUPPORT'),
            (7, 200, enemy_jg_champ, 11, 4, 0, 10, 68, 'NONE', 'DUO_SUPPORT'),
            (8, 200, 238, 4, 14, 0, 94, 0, 'MIDDLE', 'SOLO'),
            (9, 200, enemy_adc_champ, 4, 7, 0, 92, 0, 'BOTTOM', 'DUO_CARRY'),
            (10, 200, enemy_sup_champ, 4, 14, 3869, 16, 0, 'BOTTOM', 'DUO_SUPPORT'),
        ]
        participants = []
        identities = []
        for pid, tid, cid, s1, s2, item0, lcs, jcs, rlane, rrole in (t1_specs + t2_specs):
            is_blue = tid == 100
            p_puuid = PUUID_ME if pid == my_slot_pid else ('' if (hide_enemy_puuids and not is_blue) else f'{pid:08x}-1111-2222-3333-444455556666')
            participants.append({
                'participantId': pid,
                'teamId': tid,
                'championId': cid,
                'spell1Id': s1,
                'spell2Id': s2,
                'stats': {
                    'win': is_blue,
                    'goldEarned': 13000 if is_blue else 10000,
                    'totalMinionsKilled': lcs * 2,
                    'neutralMinionsKilled': jcs * 2,
                    'item0': item0,
                    'item1': 3006,
                    'gameEndedInEarlySurrender': False,
                },
                'timeline': {'lane': rlane, 'role': rrole},
            })
            identities.append({'participantId': pid, 'player': {'puuid': p_puuid}})

        # 2-12m coordinates placing each role accurately on Summoner's Rift
        lane_coords = {
            1: (2200, 12600), 6: (2600, 12900),    # Top
            2: (4200, 7600),  7: (10600, 7200),    # Jungle
            3: (7200, 7300),  8: (7600, 7600),     # Mid
            4: (12400, 2200), 9: (12800, 2600),    # Bot ADC
            5: (12200, 2500), 10: (12600, 2900),   # Bot Support
        }
        gold_14 = {1: 5000, 2: 4900, 3: 5100, 4: 5800, 5: 3800, 6: 4300, 7: 3731, 8: 4950, 9: 4600, 10: 3600}
        cs_map = {pid: (lcs, jcs) for pid, _, _, _, _, _, lcs, jcs, _, _ in (t1_specs + t2_specs)}

        frames = []
        for minute in range(16):
            pframes = {}
            for pid in range(1, 11):
                lcs, jcs = cs_map[pid]
                pos = lane_coords[pid]
                if afk_enemy_pid == pid:
                    pos = (14250, 14250)  # Stuck in Red fountain
                scale = min(1.0, minute / 14.0)
                pframes[str(pid)] = {
                    'participantId': pid,
                    'totalGold': gold_14[pid] if minute >= 14 else int(500 + minute * 300),
                    'minionsKilled': int(round(lcs * scale)),
                    'jungleMinionsKilled': int(round(jcs * scale)),
                    'xp': minute * 450,
                    'position': {'x': pos[0], 'y': pos[1]},
                }
            events = []
            if minute == 1:
                events.append({'type': 'ITEM_PURCHASED', 'timestamp': 15_000, 'participantId': 5, 'itemId': 3865})
                events.append({'type': 'ITEM_PURCHASED', 'timestamp': 15_000, 'participantId': 10, 'itemId': 3865})
            frames.append({'timestamp': minute * 60_000, 'participantFrames': pframes, 'events': events})

        game = {
            'gameId': game_id,
            'queueId': 420,
            'gameCreation': creation,
            'gameDuration': 1860,
            'gameVersion': '16.24.1.1',
            'participants': participants,
            'participantIdentities': identities,
        }
        return game, {'frames': frames}

    def test_v2_solver_fixes_shyvana_nasus_mislabeled_duo_support_and_splits_bot_duo(self):
        game, tl = self._make_5v5_v4_game_and_timeline(77001, my_slot_pid=4)
        rec = rl.extract_laning_14m_record(game, PUUID_ME, timeline=tl)
        self.assertIsNotNone(rec)
        self.assertEqual(rec['role_algo_version'], rl.ROLE_ALGO_VERSION)
        # User (pid 4, Jinx) must be resolved as BOTTOM vs enemy Caitlyn (51), NOT Support vs Shyvana (102)/Nasus (75)!
        self.assertEqual(rec['my_lane'], 'bottom')
        self.assertEqual(rec['enemy_champion_id'], 51)
        self.assertEqual(rec['gold_diff_14'], 1200.0)  # 5800 - 4600

        # Verify all 10 roles on both teams are solved strictly 1-to-1
        solved = rl.solve_match_roles(game, timeline=tl)
        self.assertIsNotNone(solved)
        role_by_pid, _ = solved
        self.assertEqual(role_by_pid[6], 'top')      # Nasus -> top, never utility
        self.assertEqual(role_by_pid[7], 'jungle')   # Shyvana -> jungle, never utility
        self.assertEqual(role_by_pid[8], 'middle')
        self.assertEqual(role_by_pid[9], 'bottom')   # Caitlyn -> bottom
        self.assertEqual(role_by_pid[10], 'utility') # Thresh -> utility

        # Verify hidden enemy PUUIDs do NOT displace participants in LCU games/{id}
        game_hidden, tl_hidden = self._make_5v5_v4_game_and_timeline(77002, my_slot_pid=4, hide_enemy_puuids=True)
        rec_hidden = rl.extract_laning_14m_record(game_hidden, PUUID_ME, timeline=tl_hidden)
        self.assertIsNotNone(rec_hidden)
        self.assertEqual(rec_hidden['my_lane'], 'bottom')
        self.assertEqual(rec_hidden['enemy_champion_id'], 51)

    def test_v2_solver_prefers_authoritative_match_v5_team_position_and_rejects_abnormal_games(self):
        # 1) Authoritative Match-V5 SGP game (flat participant fields, no timeline coordinates)
        lanes = ('TOP', 'JUNGLE', 'MIDDLE', 'BOTTOM', 'UTILITY')
        parts = []
        for idx, pos in enumerate(lanes):
            parts.append({
                'participantId': idx + 1, 'teamId': 100,
                'puuid': PUUID_ME if idx == 3 else f'a{idx:07d}-1111-2222-3333-444455556666',
                'championId': 200 + idx, 'teamPosition': pos, 'individualPosition': pos,
                'summoner1Id': 11 if pos == 'JUNGLE' else 4, 'summoner2Id': 7,
                'win': True, 'goldEarned': 12600, 'totalMinionsKilled': 190, 'neutralMinionsKilled': 0,
                'gameEndedInEarlySurrender': False,
            })
        for idx, pos in enumerate(lanes):
            parts.append({
                'participantId': idx + 6, 'teamId': 200,
                'puuid': f'b{idx:07d}-1111-2222-3333-444455556666',
                'championId': 300 + idx, 'teamPosition': pos, 'individualPosition': pos,
                'summoner1Id': 11 if pos == 'JUNGLE' else 4, 'summoner2Id': 7,
                'win': False, 'goldEarned': 10200, 'totalMinionsKilled': 160, 'neutralMinionsKilled': 0,
                'gameEndedInEarlySurrender': False,
            })
        sgp_game = {
            'gameId': 77010, 'queueId': 420, 'gameCreation': 1_766_000_000_000,
            'gameDuration': 1680, 'gameVersion': '16.24.1', 'participants': parts,
        }
        rec = rl.extract_laning_14m_record(sgp_game, PUUID_ME, timeline=None)
        self.assertIsNotNone(rec)
        self.assertEqual(rec['my_lane'], 'bottom')
        self.assertEqual(rec['enemy_champion_id'], 303)

        # 2) Double-Smite abnormal enemy team -> rejected (returns None, never hallucinates fake pairing!)
        game_ds, tl_ds = self._make_5v5_v4_game_and_timeline(77011, double_smite_enemy=True)
        self.assertIsNone(rl.extract_laning_14m_record(game_ds, PUUID_ME, timeline=tl_ds))

        # 3) Fountain-AFK enemy -> rejected
        game_afk, tl_afk = self._make_5v5_v4_game_and_timeline(77012, afk_enemy_pid=9)
        self.assertIsNone(rl.extract_laning_14m_record(game_afk, PUUID_ME, timeline=tl_afk))

        # 4) Pure garbage NONE/DUO_SUPPORT with no coords, no Smite, no support item, no CS -> rejected
        garbage_parts = [
            {'participantId': i, 'teamId': 100 if i <= 5 else 200, 'puuid': PUUID_ME if i == 1 else f'{i:08x}-aaaa-bbbb-cccc-ddddeeeeffff',
             'championId': 10 + i, 'stats': {'win': i <= 5, 'goldEarned': 8000, 'gameEndedInEarlySurrender': False},
             'timeline': {'lane': 'NONE', 'role': 'DUO_SUPPORT'}}
            for i in range(1, 11)
        ]
        garbage_game = {
            'gameId': 77013, 'queueId': 420, 'gameCreation': 1_766_000_000_000,
            'gameDuration': 1500, 'participants': garbage_parts,
        }
        self.assertIsNone(rl.extract_laning_14m_record(garbage_game, PUUID_ME, timeline=None))

    def test_legacy_v1_record_auto_overwritten_in_window_and_out_of_window_preserved(self):
        import contextlib
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'legacy_v1.db'
            # Create a legacy pre-v0.1.119 DB without `role_algo_version` containing:
            #   - game 77101 (in-window): corrupted Shyvana utility +2069g
            #   - game 70001 (out-of-window): older record that must remain untouched
            with contextlib.closing(sqlite3.connect(str(db))) as conn:
                conn.executescript("""
                    CREATE TABLE ranked_matchups (
                        game_id INTEGER NOT NULL,
                        puuid TEXT NOT NULL,
                        queue_id INTEGER NOT NULL,
                        game_creation INTEGER NOT NULL,
                        game_duration INTEGER NOT NULL,
                        patch TEXT NOT NULL DEFAULT '',
                        my_champion_id INTEGER NOT NULL,
                        my_lane TEXT NOT NULL,
                        enemy_champion_id INTEGER NOT NULL,
                        win INTEGER NOT NULL,
                        gold_diff_14 REAL NOT NULL,
                        cs_diff_14 REAL NOT NULL,
                        xp_diff_14 REAL NOT NULL,
                        kills_14 INTEGER NOT NULL DEFAULT 0,
                        deaths_14 INTEGER NOT NULL DEFAULT 0,
                        assists_14 INTEGER NOT NULL DEFAULT 0,
                        enemy_deaths_14 INTEGER NOT NULL DEFAULT 0,
                        lane_score_14 REAL NOT NULL,
                        metric_source TEXT NOT NULL,
                        created_at INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY (game_id, puuid)
                    );
                    CREATE TABLE ledger_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
                """)
                conn.execute(
                    "INSERT INTO ranked_matchups VALUES (77101, ?, 420, 1765000000000, 1860, '16.24', 222, 'utility', 102, 1, 2069.0, 25.0, 500.0, 2, 0, 1, 1, 40.0, 'timeline_frames_14', 100)",
                    (PUUID_ME,),
                )
                conn.execute(
                    "INSERT INTO ranked_matchups VALUES (70001, ?, 420, 1750000000000, 1800, '16.20', 222, 'bottom', 51, 1, 350.0, 10.0, 200.0, 1, 0, 1, 1, 10.0, 'timeline_frames_14', 90)",
                    (PUUID_ME,),
                )
                conn.execute("INSERT INTO ledger_meta VALUES (?, ?)", (f'backfill_cursor:{PUUID_ME}', '{"nextBegIndex":0,"rankedScanned":80,"completed":true}'))
                conn.commit()

            game_fix, tl_fix = self._make_5v5_v4_game_and_timeline(77101, my_slot_pid=4, creation=1_765_000_000_000)
            game_missed, tl_missed = self._make_5v5_v4_game_and_timeline(77102, my_slot_pid=4, enemy_adc_champ=21, creation=1_765_100_000_000)
            # Put 22 ARAM games ahead of ranked games to verify multi-page LCU fallback isn't blocked by 20-game cap!
            aram_noise = [
                {'gameId': 99000 + i, 'queueId': 450, 'gameCreation': 1_765_500_000_000 - i * 1000, 'gameDuration': 1200}
                for i in range(22)
            ]
            lcu_pages = aram_noise + [
                {'gameId': 77102, 'queueId': 420, 'gameCreation': 1_765_100_000_000, 'gameDuration': 1860},
                {'gameId': 77101, 'queueId': 420, 'gameCreation': 1_765_000_000_000, 'gameDuration': 1860},
            ]

            class _LcuCatchupClient:
                def in_backoff(self): return False
                def fetch_gameflow_session(self): return {'phase': 'Lobby'}
                def fetch_current_summoner(self): return {'puuid': PUUID_ME}
                def fetch_match_history_raw(self, puuid, beg_index=0, end_index=19):
                    return {'games': {'games': lcu_pages[beg_index:end_index + 1]}}
                def fetch_game_detail_with_status(self, gid):
                    if gid == 77101:
                        return 200, game_fix
                    if gid == 77102:
                        return 200, game_missed
                    return 404, None
                def fetch_game_timeline_with_status(self, gid):
                    if gid == 77101:
                        return 200, tl_fix
                    if gid == 77102:
                        return 200, tl_missed
                    return 404, None

            store = rl.RankedLedgerStore(db)
            svc = rl.RankedLedgerService(store=store, client=_LcuCatchupClient(), sleep_fn=lambda s: None)
            try:
                # Manual sync_recent_now catches up missed game 77102 behind 22 ARAMs AND overwrites legacy 77101!
                res = svc.sync_recent_now(max_games=30)
                self.assertTrue(res['synced'])
                self.assertEqual(res['updated'], 2)

                rows = {r['game_id']: r for r in store.recent_records(PUUID_ME, window_games=50)}
                self.assertEqual(set(rows.keys()), {77102, 77101, 70001})
                # 77101 overwritten from Shyvana(102) utility +2069g -> Caitlyn(51) bottom +1200g!
                self.assertEqual(rows[77101]['my_lane'], 'bottom')
                self.assertEqual(rows[77101]['enemy_champion_id'], 51)
                self.assertEqual(rows[77101]['gold_diff_14'], 1200.0)
                # 77102 newly caught up!
                self.assertEqual(rows[77102]['my_lane'], 'bottom')
                self.assertEqual(rows[77102]['enemy_champion_id'], 21)
                # 70001 out-of-window preserved non-destructively at version 1!
                versions = store.existing_game_algo_versions(PUUID_ME)
                self.assertEqual(versions[77101], rl.ROLE_ALGO_VERSION)
                self.assertEqual(versions[77102], rl.ROLE_ALGO_VERSION)
                self.assertEqual(versions[70001], 1)

                # InProgress phase MUST strictly reject sync_recent_now!
                in_match_res = svc.sync_recent_now(max_games=30, phase='InProgress')
                self.assertFalse(in_match_res['synced'])
                self.assertEqual(in_match_res['reason'], 'in_match')
            finally:
                svc.close()

    def test_sgp_pure_ranked_summary_backfill_bypasses_aram_noise_and_desktop_checks(self):
        lanes = ('TOP', 'JUNGLE', 'MIDDLE', 'BOTTOM', 'UTILITY')
        parts = [
            {'participantId': i + 1, 'teamId': 100, 'puuid': PUUID_ME if i == 3 else f'p1{i:06d}-1111-2222-3333-444455556666',
             'championId': 222 if i == 3 else (10 + i), 'teamPosition': lanes[i], 'win': True,
             'goldEarned': 13500, 'totalMinionsKilled': 200, 'neutralMinionsKilled': 0, 'gameEndedInEarlySurrender': False}
            for i in range(5)
        ] + [
            {'participantId': i + 6, 'teamId': 200, 'puuid': f'p2{i:06d}-1111-2222-3333-444455556666',
             'championId': 51 if i == 3 else (30 + i), 'teamPosition': lanes[i], 'win': False,
             'goldEarned': 10500, 'totalMinionsKilled': 160, 'neutralMinionsKilled': 0, 'gameEndedInEarlySurrender': False}
            for i in range(5)
        ]
        sgp_summary_420 = {
            'games': [{
                'metadata': {'match_id': 'HN1_88201', 'participants': [p['puuid'] for p in parts]},
                'json': {
                    'gameId': 88201, 'queueId': 420, 'gameCreation': 1_767_000_000_000,
                    'gameDuration': 1800, 'gameVersion': '16.24.1', 'participants': parts,
                },
            }]
        }
        sgp_details_tl = {
            'metadata': {'participants': [p['puuid'] for p in parts]},
            'json': {
                'frames': [
                    {'timestamp': 0, 'participantFrames': {
                        '4': {'totalGold': 500, 'minionsKilled': 0, 'jungleMinionsKilled': 0, 'xp': 0},
                        '9': {'totalGold': 500, 'minionsKilled': 0, 'jungleMinionsKilled': 0, 'xp': 0},
                    }, 'events': []},
                    {'timestamp': 840_000, 'participantFrames': {
                        '4': {'totalGold': 5900, 'minionsKilled': 115, 'jungleMinionsKilled': 0, 'xp': 6400},
                        '9': {'totalGold': 4700, 'minionsKilled': 95, 'jungleMinionsKilled': 0, 'xp': 5600},
                    }, 'events': []},
                ]
            },
        }

        class _FakeSgp:
            def in_backoff(self): return False
            def discover_platform(self): return 'HN1'
            def fetch_ranked_summary(self, puuid, queue_id=420, count=25, start_index=0):
                if queue_id == 420 and start_index == 0:
                    return 200, sgp_summary_420
                return 200, {'games': []}
            def fetch_game_details(self, match_id):
                return (200, sgp_details_tl) if match_id == 'HN1_88201' else (404, None)

        class _LcuWith404Timeline:
            def in_backoff(self): return False
            def fetch_current_summoner(self): return {'puuid': PUUID_ME}
            def fetch_match_history_raw(self, *a, **kw):
                raise AssertionError('LCU mixed match-history must not be called when SGP SUMMARY succeeds')
            def fetch_game_timeline_with_status(self, gid):
                return 404, None  # Falls back cleanly to SGP DETAILS!

        with tempfile.TemporaryDirectory() as tmp:
            store = rl.RankedLedgerStore(Path(tmp) / 'sgp_ledger.db')
            svc = rl.RankedLedgerService(
                store=store, client=_LcuWith404Timeline(), sgp_client=_FakeSgp(), sleep_fn=lambda s: None,
            )
            try:
                res = svc.sync_recent_now(max_games=30, phase='Lobby')
                self.assertTrue(res['synced'])
                self.assertEqual(res['updated'], 1)
                rows = store.recent_records(PUUID_ME)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['game_id'], 88201)
                self.assertEqual(rows[0]['my_lane'], 'bottom')
                self.assertEqual(rows[0]['enemy_champion_id'], 51)
                self.assertEqual(rows[0]['gold_diff_14'], 1200.0)
                self.assertEqual(rows[0]['metric_source'], rl.METRIC_TIMELINE_FRAMES_14)
            finally:
                svc.close()

        # Verify RuneDesktop.cs cross-elevation mutex dialog, async Refresh sync, and asInvoker manifest
        cs_text = (ROOT / 'desktop' / 'RuneDesktop.cs').read_text(encoding='utf-8')
        mutex_idx = cs_text.index('new Mutex(true, @"Local\\LOLHextechAssistant.Desktop.v1"')
        mutex_block = cs_text[mutex_idx:mutex_idx + 1200]
        self.assertIn('catch (UnauthorizedAccessException)', mutex_block)
        self.assertIn('MessageBox.Show', mutex_block)
        self.assertIn('以管理员权限', mutex_block)
        self.assertIn('以管理员身份运行', mutex_block)
        self.assertIn('RefreshRankedLedgerDashboard(true)', cs_text)
        self.assertIn('--ranked-ledger-dashboard --sync --report ', cs_text)
        self.assertIn('UseShellExecute = false', cs_text[cs_text.index('void ApplyStagedUpdateAndRestart()'):cs_text.index('void ApplyStagedUpdateAndRestart()') + 1300])
        manifest_text = (ROOT / 'desktop' / 'DesktopApp.manifest').read_text(encoding='utf-8')
        self.assertIn('level="asInvoker"', manifest_text)

    def test_desktop_backend_ranked_ledger_dashboard_sync_flag(self):
        import desktop_backend

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'sync_dash.db'
            with patch.object(rl.RankedLedgerService, 'sync_recent_now', return_value={'synced': True, 'reason': 'ok', 'updated': 0}) as spy:
                # sync=False must NEVER invoke sync_recent_now
                d0 = desktop_backend.ranked_ledger_dashboard(db_path=db, sync=False)
                self.assertTrue(d0['ready'])
                self.assertNotIn('syncResult', d0)
                spy.assert_not_called()

                # sync=True invokes bounded sync_recent_now and returns dashboard with syncResult
                d1 = desktop_backend.ranked_ledger_dashboard(db_path=db, sync=True)
                self.assertTrue(d1['ready'])
                self.assertEqual(d1['syncResult'], {'synced': True, 'reason': 'ok', 'updated': 0})
                spy.assert_called_once()


class V120LedgerAuditFixTests(unittest.TestCase):
    """v0.1.120 (ROLE_ALGO_VERSION=3) regression tests covering all 6 audited ledger defects."""

    @staticmethod
    def _mk_v4_part(pid, tid, cid, s1, s2, item0, lcs_tot, jcs_tot, lane='NONE', role='DUO_SUPPORT'):
        return {
            'participantId': pid,
            'teamId': tid,
            'championId': cid,
            'spell1Id': s1,
            'spell2Id': s2,
            'stats': {
                'win': tid == 100,
                'goldEarned': 11000 if tid == 100 else 10000,
                'totalMinionsKilled': lcs_tot,
                'neutralMinionsKilled': jcs_tot,
                'item0': item0,
                'gameEndedInEarlySurrender': False,
            },
            'timeline': {'lane': lane, 'role': role},
        }

    def test_v3_priority1_cross_checks_support_item_coords_and_smite(self):
        self.assertEqual(rl.ROLE_ALGO_VERSION, 3)

        # 1) SGP Match-V5 teamPosition wrongly labels Kayle (10, Top) as UTILITY and Thresh (412, item 3869) as TOP!
        #    Also tests totalAllyJungleMinionsKilled + totalEnemyJungleMinionsKilled fallback (no neutralMinionsKilled).
        team_parts = [
            (6, {'participantId': 6, 'teamId': 200, 'championId': 10, 'teamPosition': 'UTILITY',
                 'summoner1Id': 4, 'summoner2Id': 12, 'item0': 3115, 'totalMinionsKilled': 160}),
            (7, {'participantId': 7, 'teamId': 200, 'championId': 102, 'teamPosition': 'JUNGLE',
                 'summoner1Id': 11, 'summoner2Id': 4, 'item0': 3078, 'totalMinionsKilled': 20,
                 'totalAllyJungleMinionsKilled': 110, 'totalEnemyJungleMinionsKilled': 30}),
            (8, {'participantId': 8, 'teamId': 200, 'championId': 103, 'teamPosition': 'MIDDLE',
                 'summoner1Id': 4, 'summoner2Id': 14, 'item0': 3089, 'totalMinionsKilled': 210}),
            (9, {'participantId': 9, 'teamId': 200, 'championId': 51, 'teamPosition': 'BOTTOM',
                 'summoner1Id': 4, 'summoner2Id': 7, 'item0': 3031, 'totalMinionsKilled': 230}),
            (10, {'participantId': 10, 'teamId': 200, 'championId': 412, 'teamPosition': 'TOP',
                  'summoner1Id': 4, 'summoner2Id': 14, 'item0': 3869, 'totalMinionsKilled': 30}),
        ]
        coords = {
            6: {'top': 0.85, 'middle': 0.05, 'bottom': 0.0, 'jungle': 0.10},
            7: {'top': 0.10, 'middle': 0.10, 'bottom': 0.10, 'jungle': 0.70},
            8: {'top': 0.0, 'middle': 0.85, 'bottom': 0.05, 'jungle': 0.10},
            9: {'top': 0.0, 'middle': 0.05, 'bottom': 0.85, 'jungle': 0.10},
            10: {'top': 0.0, 'middle': 0.10, 'bottom': 0.75, 'jungle': 0.15},
        }
        solved = rl.solve_team_roles(team_parts, coord_fracs=coords, game_duration=1800)
        self.assertIsNotNone(solved)
        self.assertEqual(solved[6], 'top')      # Kayle corrected from UTILITY -> top!
        self.assertEqual(solved[7], 'jungle')   # Shyvana -> jungle
        self.assertEqual(solved[10], 'utility') # Thresh (3869) corrected from TOP -> utility!

        # 2) Even WITHOUT support item, coords contradiction (Kayle top=0.85, bottom=0.0) rejects bad teamPosition!
        team_no_item = [
            (pid, {k: v for k, v in p.items() if k != 'item0'})
            for pid, p in team_parts
        ]
        cs14 = {6: (60.0, 0.0), 7: (10.0, 65.0), 8: (95.0, 0.0), 9: (102.0, 0.0), 10: (20.0, 0.0)}
        solved_no_item = rl.solve_team_roles(team_no_item, cs14_by_pid=cs14, coord_fracs=coords, game_duration=1800)
        self.assertIsNotNone(solved_no_item)
        self.assertEqual(solved_no_item[6], 'top')
        self.assertEqual(solved_no_item[10], 'utility')

        # 3) Smite contradiction triggers even if mislabeled jungler farmed 6 jungle monsters (>=5)!
        team_bad_jg = [
            (6, {'participantId': 6, 'teamId': 200, 'championId': 10, 'teamPosition': 'JUNGLE',
                 'summoner1Id': 4, 'summoner2Id': 12, 'totalMinionsKilled': 180, 'neutralMinionsKilled': 15}),
            (7, {'participantId': 7, 'teamId': 200, 'championId': 102, 'teamPosition': 'TOP',
                 'summoner1Id': 11, 'summoner2Id': 4, 'totalMinionsKilled': 18, 'neutralMinionsKilled': 150}),
            (8, {'participantId': 8, 'teamId': 200, 'championId': 103, 'teamPosition': 'MIDDLE',
                 'summoner1Id': 4, 'summoner2Id': 14, 'totalMinionsKilled': 200, 'neutralMinionsKilled': 0}),
            (9, {'participantId': 9, 'teamId': 200, 'championId': 51, 'teamPosition': 'BOTTOM',
                 'summoner1Id': 4, 'summoner2Id': 7, 'totalMinionsKilled': 220, 'neutralMinionsKilled': 0}),
            (10, {'participantId': 10, 'teamId': 200, 'championId': 412, 'teamPosition': 'UTILITY',
                  'summoner1Id': 4, 'summoner2Id': 14, 'item0': 3869, 'totalMinionsKilled': 25, 'neutralMinionsKilled': 0}),
        ]
        solved_jg = rl.solve_team_roles(team_bad_jg, coord_fracs=coords, game_duration=1800)
        self.assertIsNotNone(solved_jg)
        self.assertEqual(solved_jg[7], 'jungle')
        self.assertEqual(solved_jg[6], 'top')

        # 4) _resolve_participant_ids prioritizes timeline['json']['participants'] explicit participantId!
        parts_list = [{'participantId': 1, 'puuid': PUUID_ME}, {'participantId': 6, 'puuid': PUUID_EN}]
        sgp_tl = {
            'metadata': {'participants': [PUUID_EN, PUUID_ME]},  # reversed order in metadata
            'json': {'participants': [{'participantId': 4, 'puuid': PUUID_ME}, {'participantId': 9, 'puuid': PUUID_EN}]},
        }
        pid_map = rl._resolve_participant_ids({}, parts_list, timeline=sgp_tl)
        self.assertEqual(pid_map[0], 4)
        self.assertEqual(pid_map[1], 9)

    def test_v3_low_cs_top_kayle_never_utility_guard_blocks_low_cs_and_ties_rejected(self):
        # Defect S2a: 40m no-timeline game, Support sold support item (115 cs -> 40.25@14),
        # Top Kayle got camped (90 cs -> 31.5@14, raw_lane=TOP/SOLO). Kayle must NOT become utility!
        t_kayle = [
            (6, self._mk_v4_part(6, 200, 10, 4, 12, 0, 90, 0, 'TOP', 'SOLO')),
            (7, self._mk_v4_part(7, 200, 102, 11, 4, 0, 20, 180, 'JUNGLE', 'NONE')),
            (8, self._mk_v4_part(8, 200, 103, 4, 14, 0, 260, 0, 'MIDDLE', 'SOLO')),
            (9, self._mk_v4_part(9, 200, 51, 4, 7, 0, 280, 0, 'BOTTOM', 'DUO_CARRY')),
            (10, self._mk_v4_part(10, 200, 99, 4, 14, 0, 115, 0, 'BOTTOM', 'DUO_SUPPORT')),
        ]
        solved = rl.solve_team_roles(t_kayle, game_duration=2400)
        self.assertIsNotNone(solved)
        self.assertEqual(solved[6], 'top')
        self.assertEqual(solved[10], 'utility')

        # Defect S2b: Anti-hallucination guard blocks utility assignment when cf['bottom'] < 0.20
        # and no support item EVEN WHEN lane_cs < 55 (e.g. 25 CS)!
        t_low_cs_non_bot = [
            (6, self._mk_v4_part(6, 200, 10, 4, 12, 0, 50, 0, 'NONE', 'DUO_SUPPORT')),  # 25 cs@14, in top!
            (7, self._mk_v4_part(7, 200, 102, 11, 4, 0, 20, 150, 'NONE', 'DUO_SUPPORT')),
            (8, self._mk_v4_part(8, 200, 103, 4, 14, 0, 180, 0, 'NONE', 'DUO_SUPPORT')),
            (9, self._mk_v4_part(9, 200, 51, 4, 7, 0, 190, 0, 'NONE', 'DUO_SUPPORT')),
            (10, self._mk_v4_part(10, 200, 99, 4, 14, 0, 170, 0, 'NONE', 'DUO_SUPPORT')),
        ]
        # Suppose 6 spent time in top (bottom=0.0) while 10 spent time in top/mid (forcing 6 into utility via low CS)
        coords_weird = {
            6: {'top': 0.20, 'middle': 0.0, 'bottom': 0.0, 'jungle': 0.80},
            7: {'top': 0.0, 'middle': 0.0, 'bottom': 0.0, 'jungle': 1.0},
            8: {'top': 0.0, 'middle': 0.90, 'bottom': 0.0, 'jungle': 0.10},
            9: {'top': 0.0, 'middle': 0.0, 'bottom': 0.95, 'jungle': 0.05},
            10: {'top': 0.90, 'middle': 0.0, 'bottom': 0.0, 'jungle': 0.10},
        }
        self.assertIsNone(
            rl.solve_team_roles(
                t_low_cs_non_bot,
                cs14_by_pid={6: (25.0, 0.0), 7: (8.0, 70.0), 8: (90.0, 0.0), 9: (95.0, 0.0), 10: (88.0, 0.0)},
                coord_fracs=coords_weird,
            )
        )

        # Defect S3: No timeline + all raw_lane='NONE' -> Top/Mid/ADC tie symmetrically -> MUST return None!
        t_tie = [
            (1, self._mk_v4_part(1, 100, 222, 4, 7, 0, 200, 0, 'NONE', 'DUO_SUPPORT')),
            (2, self._mk_v4_part(2, 100, 103, 4, 14, 0, 190, 0, 'NONE', 'DUO_SUPPORT')),
            (3, self._mk_v4_part(3, 100, 10, 4, 12, 0, 180, 0, 'NONE', 'DUO_SUPPORT')),
            (4, self._mk_v4_part(4, 100, 64, 11, 4, 0, 20, 160, 'NONE', 'DUO_SUPPORT')),
            (5, self._mk_v4_part(5, 100, 412, 4, 14, 3869, 30, 0, 'NONE', 'DUO_SUPPORT')),
        ]
        self.assertIsNone(rl.solve_team_roles(t_tie, game_duration=1800))

    def test_v3_deletes_rejected_v1_v2_ghost_rows_while_preserving_out_of_window(self):
        import contextlib
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'ghost_cleanup.db'
            store = rl.RankedLedgerStore(db)
            store.ensure_schema()
            # Seed 3 legacy rows:
            #   - 88001 (v1, in window): double-Smite abnormal game -> v3 returns None -> MUST BE DELETED!
            #   - 88002 (v2, in window): bad Kayle utility row, now v3 returns None (symmetric tie) -> MUST BE DELETED!
            #   - 80001 (v1, out of window): not returned by match history -> MUST BE PRESERVED!
            with contextlib.closing(sqlite3.connect(str(db))) as conn:
                conn.executemany(
                    """
                    INSERT INTO ranked_matchups VALUES (
                        ?, ?, 420, ?, 1800, '16.24', 222, 'utility', ?, 1,
                        1500.0, 20.0, 400.0, 1, 0, 1, 1, 30.0, 'timeline_frames_14', ?, 100
                    )
                    """,
                    [
                        (88001, PUUID_ME, 1_768_000_000_000, 102, 1),
                        (88002, PUUID_ME, 1_768_000_100_000, 10, 2),
                        (80001, PUUID_ME, 1_750_000_000_000, 51, 1),
                    ],
                )
                conn.commit()

            game_ds, tl_ds = V119RoleSolverUpgradeAndSyncTests._make_5v5_v4_game_and_timeline(
                88001, double_smite_enemy=True, creation=1_768_000_000_000,
            )
            game_ok, tl_ok = V119RoleSolverUpgradeAndSyncTests._make_5v5_v4_game_and_timeline(
                88003, my_slot_pid=4, creation=1_768_000_200_000,
            )
            # Game 88002: symmetric tie with no timeline -> v3 returns None
            tie_parts = [
                self._mk_v4_part(1, 100, 222, 4, 7, 0, 200, 0, 'NONE', 'DUO_SUPPORT'),
                self._mk_v4_part(2, 100, 103, 4, 14, 0, 190, 0, 'NONE', 'DUO_SUPPORT'),
                self._mk_v4_part(3, 100, 10, 4, 12, 0, 180, 0, 'NONE', 'DUO_SUPPORT'),
                self._mk_v4_part(4, 100, 64, 11, 4, 0, 20, 160, 'NONE', 'DUO_SUPPORT'),
                self._mk_v4_part(5, 100, 412, 4, 14, 3869, 30, 0, 'NONE', 'DUO_SUPPORT'),
                self._mk_v4_part(6, 200, 10, 4, 12, 0, 180, 0, 'NONE', 'DUO_SUPPORT'),
                self._mk_v4_part(7, 200, 102, 11, 4, 0, 20, 160, 'NONE', 'DUO_SUPPORT'),
                self._mk_v4_part(8, 200, 238, 4, 14, 0, 190, 0, 'NONE', 'DUO_SUPPORT'),
                self._mk_v4_part(9, 200, 51, 4, 7, 0, 200, 0, 'NONE', 'DUO_SUPPORT'),
                self._mk_v4_part(10, 200, 89, 4, 14, 3869, 30, 0, 'NONE', 'DUO_SUPPORT'),
            ]
            tie_parts[0]['puuid'] = PUUID_ME
            game_tie = {
                'gameId': 88002, 'queueId': 420, 'gameCreation': 1_768_000_100_000,
                'gameDuration': 1800, 'gameVersion': '16.24.1', 'participants': tie_parts,
            }

            class _GhostClient:
                def in_backoff(self): return False
                def fetch_gameflow_session(self): return {'phase': 'Lobby'}
                def fetch_current_summoner(self): return {'puuid': PUUID_ME}
                def fetch_match_history_raw(self, puuid, beg_index=0, end_index=19):
                    if beg_index > 0:
                        return {'games': {'games': []}}
                    return {'games': {'games': [
                        {'gameId': 88003, 'queueId': 420, 'gameCreation': 1_768_000_200_000, 'gameDuration': 1860},
                        {'gameId': 88002, 'queueId': 420, 'gameCreation': 1_768_000_100_000, 'gameDuration': 1800},
                        {'gameId': 88001, 'queueId': 420, 'gameCreation': 1_768_000_000_000, 'gameDuration': 1860},
                    ]}}
                def fetch_game_detail_with_status(self, gid):
                    return {88001: (200, game_ds), 88002: (200, game_tie), 88003: (200, game_ok)}.get(gid, (404, None))
                def fetch_game_timeline_with_status(self, gid):
                    return {88001: (200, tl_ds), 88002: (404, None), 88003: (200, tl_ok)}.get(gid, (404, None))

            svc = rl.RankedLedgerService(store=store, client=_GhostClient(), sleep_fn=lambda s: None)
            try:
                res = svc.sync_recent_now(max_games=30)
                self.assertEqual(res, {'synced': True, 'reason': 'ok', 'updated': 1, 'deleted': 2})
                remaining = {r['game_id']: r for r in store.recent_records(PUUID_ME, window_games=50)}
                self.assertEqual(set(remaining.keys()), {88003, 80001})
                self.assertNotIn(88001, remaining)
                self.assertNotIn(88002, remaining)
                self.assertEqual(store.existing_game_algo_versions(PUUID_ME), {88003: 3, 80001: 1})
            finally:
                svc.close()

    def test_v3_timeline_timeout_4_5s_sgp_fallback_non_abort_and_incremental_flush(self):
        # 1) Verify LocalRankedClient.fetch_game_timeline_with_status uses >= 4.5s timeout
        seen_timeouts: list[float] = []

        class _TimeoutSpyOpener:
            def open(self, req, timeout=1.5):
                seen_timeouts.append(float(timeout))
                return io.BytesIO(b'{"frames": []}')

        cli = rs.LocalRankedClient(
            port_token_fn=lambda force=False: ('12345', 'tok'),
            opener=_TimeoutSpyOpener(),
            jitter_range=(0.0, 0.0),
        )
        try:
            st, data = cli.fetch_game_timeline_with_status(99901)
            self.assertEqual(st, 200)
            self.assertIsInstance(data, dict)
            self.assertGreaterEqual(seen_timeouts[-1], 4.5)
        finally:
            cli.close()

        # 2) 7 games in SGP SUMMARY:
        #    - game 0: LCU timeline timeout (0) -> SGP DETAILS 200 rescues it!
        #    - game 1: LCU timeline timeout (0) AND SGP DETAILS 0 -> skipped ONLY this game (partial_timeout),
        #      does NOT abort games 2..6!
        #    - games 2..6: LCU timeline 200 -> incremental flush every 5 games persists all 6 valid games!
        games_and_tls = [
            V119RoleSolverUpgradeAndSyncTests._make_5v5_v4_game_and_timeline(
                91000 + i, my_slot_pid=4, creation=1_769_000_000_000 - i * 1000,
            )
            for i in range(7)
        ]
        # Convert games into SGP SUMMARY payload
        sgp_entries = []
        for idx, (g, _tl) in enumerate(games_and_tls):
            sgp_entries.append({
                'metadata': {'match_id': f'HN1_{91000 + idx}'},
                'json': dict(g),
            })

        sgp_details_called: list[str] = []

        class _RescueSgp:
            def in_backoff(self): return False
            def discover_platform(self): return 'HN1'
            def fetch_ranked_summary(self, puuid, queue_id=420, count=25, start_index=0):
                if queue_id == 420 and start_index == 0:
                    return 200, {'games': sgp_entries}
                return 200, {'games': []}
            def fetch_game_details(self, match_id):
                sgp_details_called.append(match_id)
                if match_id == 'HN1_91000':
                    return 200, {'json': games_and_tls[0][1]}
                return 0, None

        class _FlakyTimelineLcu:
            def in_backoff(self): return False
            def fetch_current_summoner(self): return {'puuid': PUUID_ME}
            def fetch_game_timeline_with_status(self, gid):
                if gid in (91000, 91001):
                    return 0, None  # transient timeout
                return 200, games_and_tls[gid - 91000][1]

        with tempfile.TemporaryDirectory() as tmp:
            store = rl.RankedLedgerStore(Path(tmp) / 'flush.db')
            upsert_batch_sizes: list[int] = []
            orig_upsert = store.upsert_records

            def _counting_upsert(recs, **kw):
                upsert_batch_sizes.append(len(recs))
                return orig_upsert(recs, **kw)

            store.upsert_records = _counting_upsert
            svc = rl.RankedLedgerService(
                store=store, client=_FlakyTimelineLcu(), sgp_client=_RescueSgp(), sleep_fn=lambda s: None,
            )
            try:
                res = svc.sync_recent_now(max_games=20, phase='Lobby')
                self.assertTrue(res['synced'])
                self.assertEqual(res['reason'], 'partial_timeout')
                self.assertEqual(res['updated'], 6)  # 91000 rescued + 91002..91006 = 6 (91001 skipped)
                self.assertEqual(res['deleted'], 0)
                self.assertIn('HN1_91000', sgp_details_called)
                self.assertIn('HN1_91001', sgp_details_called)
                # Incremental 5-game flushing persisted first batch of 5, then remaining 1!
                self.assertEqual(upsert_batch_sizes, [5, 1])
                stored_ids = store.existing_game_ids(PUUID_ME)
                self.assertEqual(stored_ids, {91000, 91002, 91003, 91004, 91005, 91006})
            finally:
                svc.close()

    def test_v3_dashboard_groups_by_enemy_and_lane_sync_result_and_lightweight_import_guard(self):
        import desktop_backend
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'lane_split.db'
            store = rl.RankedLedgerStore(db)
            # Same enemy Kayle (10): 1 game in top (-700g) + 1 game in utility (+400g) -> MUST stay separate!
            store.upsert_records([
                {
                    'game_id': 92001, 'puuid': PUUID_ME, 'queue_id': 420,
                    'game_creation': 1_769_000_000_000, 'game_duration': 1800, 'patch': '16.24',
                    'my_champion_id': 122, 'my_lane': 'top', 'enemy_champion_id': 10, 'win': 0,
                    'gold_diff_14': -700.0, 'cs_diff_14': -18.0, 'xp_diff_14': -300.0,
                    'kills_14': 0, 'deaths_14': 2, 'assists_14': 0, 'enemy_deaths_14': 0,
                    'lane_score_14': -20.0, 'metric_source': rl.METRIC_TIMELINE_FRAMES_14,
                    'role_algo_version': rl.ROLE_ALGO_VERSION,
                },
                {
                    'game_id': 92002, 'puuid': PUUID_ME, 'queue_id': 420,
                    'game_creation': 1_769_000_100_000, 'game_duration': 1800, 'patch': '16.24',
                    'my_champion_id': 412, 'my_lane': 'utility', 'enemy_champion_id': 10, 'win': 1,
                    'gold_diff_14': 400.0, 'cs_diff_14': 2.0, 'xp_diff_14': 150.0,
                    'kills_14': 1, 'deaths_14': 0, 'assists_14': 2, 'enemy_deaths_14': 1,
                    'lane_score_14': 12.0, 'metric_source': rl.METRIC_TIMELINE_FRAMES_14,
                    'role_algo_version': rl.ROLE_ALGO_VERSION,
                },
            ])
            dash = rl.summarize_ledger_dashboard(db)
            self.assertEqual(len(dash['nemesisTop5']), 1)
            self.assertEqual(dash['nemesisTop5'][0]['championId'], 10)
            self.assertEqual(dash['nemesisTop5'][0]['lane'], 'top')
            self.assertEqual(dash['nemesisTop5'][0]['laneLabel'], '上单')
            self.assertEqual(len(dash['preyTop5']), 1)
            self.assertEqual(dash['preyTop5'][0]['championId'], 10)
            self.assertEqual(dash['preyTop5'][0]['lane'], 'utility')

            # desktop_backend forwards deleted & sanitized errorCode without bare exception swallowing
            with patch.object(rl.RankedLedgerService, 'sync_recent_now', side_effect=RuntimeError('secret-token-should-not-leak')):
                d_err = desktop_backend.ranked_ledger_dashboard(db_path=db, sync=True)
                self.assertEqual(d_err['syncResult']['synced'], False)
                self.assertEqual(d_err['syncResult']['reason'], 'error')
                self.assertEqual(d_err['syncResult']['errorCode'], 'RuntimeError')
                self.assertEqual(d_err['syncResult']['deleted'], 0)
                self.assertNotIn('secret', json.dumps(d_err))

        # Verify RuneDesktop.cs & RunePreferences.cs deserialize syncResult & render feedback strings
        cs_desk = (ROOT / 'desktop' / 'RuneDesktop.cs').read_text(encoding='utf-8')
        cs_pref = (ROOT / 'desktop' / 'RunePreferences.cs').read_text(encoding='utf-8')
        self.assertIn('sealed class RankedLedgerSyncResult', cs_desk)
        self.assertIn('public RankedLedgerSyncResult syncResult;', cs_desk)
        self.assertIn('syncRecent ? 60000 : 15000', cs_desk)
        self.assertIn('FormatRankedLedgerSyncNote', cs_pref)
        self.assertIn('客户端未提权或未连接，暂无法同步', cs_pref)
        self.assertIn('同步部分超时，已保存已完成场次', cs_pref)

        # Pure stdlib lightweight import guard on src/ranked_ledger.py
        code = (
            "import json, sys; "
            f"sys.path.insert(0, {str(ROOT / 'src')!r}); "
            "import ranked_ledger; "
            "heavy = [m for m in ('PIL', 'numpy', 'cv2', 'ranked_stats', 'ranked_sgp', 'urllib.request', 'http.client', 'concurrent.futures') if m in sys.modules]; "
            "print(json.dumps({'ver': ranked_ledger.ROLE_ALGO_VERSION, 'heavy': heavy}))"
        )
        p = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, timeout=20, check=True)
        out = json.loads(p.stdout.strip())
        self.assertEqual(out['ver'], 3)
        self.assertEqual(out['heavy'], [])


if __name__ == '__main__':
    unittest.main()
