"""Unit tests for the opt-in Summoner's Rift Custom & Practice Tool Ranked test mode.

Covers:
  1. Default-off config (`ranked_custom_practice_enabled: False`) and exact v0.1.104 parity when disabled.
  2. Precise queue/mode/map gating: allows PRACTICETOOL/3140 & SR Custom (mapId=11, CLASSIC + isCustomGame/queueId=0/-1);
     strictly rejects KIWI, ARAM, CHERRY, mapId=12, Normal Draft/Quickplay, and empty lobbies.
  3. LCU -> 2999 -> EndOfGame metadata persistence (`isCustomGame`, `mapId`, `queueId`, `gameMode`) in `game_states.py`.
  4. Absolute protection of `ranked_ledger.py` (strictly 420/440 only; zero writes & zero endgame backfill on practice/custom).
  5. Bot zero-LCU handling (no HTTP calls, no retries, no negative-cache pollution; humans still queried; mirror-match safe).
  6. 1v0 / 1v1 / partial-team end-to-end rendering across BP, bottom runes, Loading, Tab gold, manual stopwatch, and `~` auto-pairing.
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.append(str(ROOT / 'src'))
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))


def _import_overlay_and_playbook():
    """Import `overlay` and `playbook_overlay`, falling back to lightweight stubs if cv2/mss are absent."""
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


import game_states as gs
overlay, po = _import_overlay_and_playbook()
import ranked_bp_overlay as bp_ov
import ranked_counter as rc
import ranked_insights as ri
import ranked_ledger as rl
import ranked_matchup_overlay as rmo
import ranked_rune_overlay as rro
import ranked_runes as rr
import ranked_spell_stopwatch as rss
import ranked_stats as rs
import ranked_stats_views as rsv


class _FakeHttpResponse:
    def __init__(self, payload: dict | list, status: int = 200):
        self._buf = io.BytesIO(json.dumps(payload).encode('utf-8'))
        self.status = status

    def read(self, *args, **kwargs):
        return self._buf.read(*args, **kwargs)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class CustomPracticeGatingAndConfigTests(unittest.TestCase):
    def test_settings_default_false_and_reads_true_explicitly(self):
        self.assertFalse(po.GamePreferences().ranked_custom_practice_enabled)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'settings.json'
            self.assertFalse(po.read_game_settings(p).ranked_custom_practice_enabled)
            p.write_text(json.dumps({'ranked_custom_practice_enabled': 'true'}), encoding='utf-8')
            self.assertFalse(po.read_game_settings(p).ranked_custom_practice_enabled)
            p.write_text(json.dumps({'ranked_custom_practice_enabled': True}), encoding='utf-8')
            self.assertTrue(po.read_game_settings(p).ranked_custom_practice_enabled)

    def test_gate_allows_practice_and_sr_custom_and_strictly_rejects_aram_kiwi_normal(self):
        # Allowed test events
        allowed = [
            {'gameMode': 'PRACTICETOOL', 'mapId': 11, 'queueId': 3140, 'isCustomGame': True},
            {'gameMode': 'PRACTICETOOL'},
            {'queueId': 3140},
            {'gameMode': 'CLASSIC', 'mapId': 11, 'isCustomGame': True, 'queueId': 0},
            {'gameMode': 'CLASSIC', 'mapId': 11, 'isCustomGame': True, 'queueId': -1},
            {'isCustomGame': True, 'mapId': 11},
            {'isCustomGame': True, 'gameMode': 'CLASSIC'},
            {'gameMode': 'CLASSIC', 'mapId': 11, 'queueId': 0},
            {'gameMode': 'CLASSIC', 'queueId': -1},
            {'draft': {'isCustomGame': True, 'mapId': 11, 'gameMode': 'CLASSIC', 'queueId': 0,
                       'bp': {'isRanked': False, 'isRankedTest': True}}},
        ]
        for ev in allowed:
            self.assertTrue(overlay._is_ranked_test_event(ev), f'Should allow: {ev}')
            self.assertFalse(overlay._is_ranked_event(ev), f'Must not be real ranked: {ev}')
            # Default OFF -> inactive
            self.assertFalse(overlay._is_ranked_mode_active(ev, po.GamePreferences(ranked_custom_practice_enabled=False)))
            # Opt-in ON -> active
            self.assertTrue(overlay._is_ranked_mode_active(ev, po.GamePreferences(ranked_custom_practice_enabled=True)))

        # Strictly rejected events (even when opt-in switch is ON!)
        rejected = [
            {'gameMode': 'KIWI', 'mapId': 12, 'queueId': 450, 'isCustomGame': False},
            {'gameMode': 'KIWI', 'isCustomGame': True, 'queueId': 0},
            {'gameMode': 'ARAM', 'mapId': 12, 'isCustomGame': True, 'queueId': 0},
            {'gameMode': 'CLASSIC', 'mapId': 12, 'isCustomGame': True, 'queueId': 0},
            {'gameMode': 'CHERRY', 'mapId': 30, 'isCustomGame': True, 'queueId': 1700},
            {'gameMode': 'PRACTICETOOL', 'mapId': 12},
            {'gameMode': 'CLASSIC', 'mapId': 11, 'queueId': 400, 'isCustomGame': False},
            {'gameMode': 'CLASSIC', 'mapId': 11, 'queueId': 430, 'isCustomGame': False},
            {'gameMode': 'CLASSIC', 'mapId': 11, 'queueId': 490, 'isCustomGame': False},
            {'gameMode': 'CLASSIC', 'mapId': 11, 'queueId': 420},  # real ranked, not test
            {'gameMode': 'CLASSIC', 'mapId': 11},  # live 2999 without custom flag or queueId=0/-1
            {'queueId': -1, 'isCustomGame': False},
            {'state': 'offline'},
        ]
        on_prefs = po.GamePreferences(ranked_custom_practice_enabled=True)
        for ev in rejected:
            self.assertFalse(overlay._is_ranked_test_event(ev), f'Must reject test event: {ev}')
            if ev.get('queueId') not in (420, 440):
                self.assertFalse(overlay._is_ranked_mode_active(ev, on_prefs), f'Must not activate ranked: {ev}')

    def test_overlay_dormancy_hotkeys_and_strategy_skip_respect_toggle(self):
        practice_cs = {
            'state': 'champ_select',
            'queueId': 3140,
            'gameMode': 'PRACTICETOOL',
            'isCustomGame': True,
            'mapId': 11,
            'draft': {'bp': {'isRanked': False, 'isRankedTest': True}},
        }
        off_prefs = po.GamePreferences(ranked_custom_practice_enabled=False)
        on_prefs = po.GamePreferences(ranked_custom_practice_enabled=True)

        self.assertFalse(overlay._is_non_kiwi_match_event(practice_cs, off_prefs))
        self.assertTrue(overlay._is_non_kiwi_match_event(practice_cs, on_prefs))
        self.assertTrue(overlay._aram_hotkey_allowed(False, practice_cs, off_prefs))
        self.assertFalse(overlay._aram_hotkey_allowed(False, practice_cs, on_prefs))
        self.assertFalse(overlay._should_skip_strategy_build('champ_select', practice_cs, off_prefs))
        self.assertTrue(overlay._should_skip_strategy_build('champ_select', practice_cs, on_prefs))

        # Shower._bp_is_ranked_active respects toggle strictly
        sh = overlay.Shower.__new__(overlay.Shower)
        sh.settings = off_prefs
        self.assertFalse(sh._bp_is_ranked_active(practice_cs, practice_cs['draft']['bp']))
        sh.settings = on_prefs
        self.assertTrue(sh._bp_is_ranked_active(practice_cs, practice_cs['draft']['bp']))
        # KIWI/ARAM never activates even when toggle is ON
        kiwi_cs = {
            'state': 'champ_select', 'gameMode': 'KIWI', 'mapId': 12, 'isCustomGame': True,
            'draft': {'bp': {'isRanked': False, 'isRankedTest': False}},
        }
        self.assertFalse(sh._bp_is_ranked_active(kiwi_cs, kiwi_cs['draft']['bp']))


class GameStatesMetadataContinuityTests(unittest.TestCase):
    def test_queue_metadata_and_2999_sample_extract_custom_and_map(self):
        gf_custom = {
            'map': {'id': 11, 'gameMode': 'CLASSIC'},
            'gameData': {
                'isCustomGame': True,
                'queue': {'id': 0, 'gameMode': 'CLASSIC', 'type': 'NONE'},
            },
        }
        meta = rc.queue_metadata(gf_custom)
        self.assertEqual(meta['queueId'], 0)
        self.assertEqual(meta['mapId'], 11)
        self.assertEqual(meta['gameMode'], 'CLASSIC')
        self.assertTrue(meta['isCustomGame'])
        self.assertFalse(meta['isRanked'])
        self.assertTrue(meta['isRankedTest'])

        gf_aram_custom = {
            'map': {'id': 12, 'gameMode': 'ARAM'},
            'gameData': {'isCustomGame': True, 'queue': {'id': 0, 'gameMode': 'ARAM'}},
        }
        aram_meta = rc.queue_metadata(gf_aram_custom)
        self.assertEqual(aram_meta['mapId'], 12)
        self.assertTrue(aram_meta['isCustomGame'])
        self.assertFalse(aram_meta['isRankedTest'])

        sample = gs.sample_of({
            'activePlayer': {'riotId': 'Me#CN1', 'level': 6},
            'allPlayers': [{'riotId': 'Me#CN1', 'rawChampionName': 'game_character_displayname_Darius', 'level': 6, 'isDead': False}],
            'gameData': {'gameTime': 125.0, 'gameMode': 'CLASSIC', 'mapNumber': 11},
        })
        self.assertEqual(sample['gameMode'], 'CLASSIC')
        self.assertEqual(sample['mapId'], 11)

    def test_resolve_session_metadata_carries_is_custom_game_into_2999_and_endgame(self):
        # 1) Custom SR Lobby -> captures isCustomGame=True, mapId=11, queueId=0
        active, sticky = gs.resolve_session_metadata_for_state(
            gs.OFFLINE, 'Lobby', None,
            lambda: {'queueId': 0, 'gameMode': 'CLASSIC', 'isCustomGame': True, 'mapId': 11},
        )
        self.assertTrue(active['isCustomGame'])
        self.assertEqual(active['mapId'], 11)
        self.assertEqual(active['queueId'], 0)

        # 2) InProgress (2999 live) when LCU session briefly drops fields -> preserves sticky isCustomGame/mapId
        active_live, sticky = gs.resolve_session_metadata_for_state(
            gs.IN_GAME, 'InProgress', sticky,
            lambda: {},
        )
        self.assertTrue(active_live['isCustomGame'])
        self.assertEqual(active_live['mapId'], 11)
        self.assertEqual(active_live['queueId'], 0)

        # Applying metadata onto 2999 payload preserves 2999 gameMode/mapId and adds isCustomGame/queueId
        merged = gs._apply_session_metadata(
            {'state': gs.IN_GAME, 'gameMode': 'CLASSIC', 'mapId': 11},
            active_live,
        )
        self.assertTrue(merged['isCustomGame'])
        self.assertEqual(merged['queueId'], 0)
        self.assertTrue(overlay._is_ranked_test_event(merged))

        # 3) EndOfGame preserves custom metadata so ledger knows NOT to trigger ranked backfill
        active_end, sticky = gs.resolve_session_metadata_for_state(
            gs.OFFLINE, 'EndOfGame', sticky,
            lambda: {},
        )
        self.assertTrue(active_end['isCustomGame'])

        # 4) Return to None -> clears sticky metadata cleanly
        active_none, sticky = gs.resolve_session_metadata_for_state(
            gs.OFFLINE, 'None', sticky,
            lambda: {},
        )
        self.assertIsNone(sticky)
        self.assertIsNone(active_none['isCustomGame'])


class RankedLedgerProtectionTests(unittest.TestCase):
    def test_ledger_never_records_practice_or_custom_and_skips_endgame_backfill(self):
        puuid = '11111111-2222-3333-4444-555555555555'
        # 1) extract_laning_14m_record rejects practice (3140) and custom (0 / -1)
        for bad_qid in (3140, 0, -1, 450):
            fake_game = {
                'gameId': 90001 + abs(bad_qid),
                'queueId': bad_qid,
                'gameDuration': 1500,
                'participants': [
                    {'participantId': 1, 'puuid': puuid, 'teamId': 100, 'championId': 122,
                     'individualPosition': 'TOP', 'stats': {'win': True, 'goldEarned': 12000}},
                    {'participantId': 2, 'puuid': '22222222-2222-3333-4444-555555555555', 'teamId': 200,
                     'championId': 86, 'individualPosition': 'TOP', 'stats': {'win': False, 'goldEarned': 9000}},
                ],
            }
            self.assertIsNone(rl.extract_laning_14m_record(fake_game, puuid))

        # 2) RankedLedgerStore.upsert_records strictly blocks non-420/440 rows even if crafted directly
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'ledger.db'
            store = rl.RankedLedgerStore(db)
            bad_rows = [
                {
                    'game_id': 80001, 'puuid': puuid, 'queue_id': 3140,
                    'game_creation': 1710000000000, 'game_duration': 1500, 'patch': '16.24',
                    'my_champion_id': 122, 'my_lane': 'top', 'enemy_champion_id': 86, 'win': 1,
                    'gold_diff_14': 500.0, 'cs_diff_14': 10.0, 'xp_diff_14': 200.0,
                    'lane_score_14': 10.0, 'metric_source': rl.METRIC_FULL_GAME_FALLBACK,
                },
                {
                    'game_id': 80002, 'puuid': puuid, 'queue_id': 0,
                    'game_creation': 1710000001000, 'game_duration': 1500, 'patch': '16.24',
                    'my_champion_id': 122, 'my_lane': 'top', 'enemy_champion_id': 86, 'win': 1,
                    'gold_diff_14': 500.0, 'cs_diff_14': 10.0, 'xp_diff_14': 200.0,
                    'lane_score_14': 10.0, 'metric_source': rl.METRIC_FULL_GAME_FALLBACK,
                },
            ]
            self.assertEqual(store.upsert_records(bad_rows), 0)
            self.assertEqual(store.total_games(), 0)

            # 3) RankedLedgerService skips EndOfGame sync completely for Practice Tool & Custom SR
            fake_client = Mock()
            svc = rl.RankedLedgerService(store=store, client=fake_client)
            self.assertEqual(
                svc.on_phase_update('EndOfGame', enabled=True, queue_id=3140, game_mode='PRACTICETOOL', is_custom_game=True),
                'skipped_non_ranked',
            )
            self.assertEqual(
                svc.on_phase_update('PreEndOfGame', enabled=True, queue_id=0, game_mode='CLASSIC', is_custom_game=True),
                'skipped_non_ranked',
            )
            fake_client.fetch_match_history_raw.assert_not_called()
            fake_client.fetch_current_summoner.assert_not_called()

            # 4) Shower.sync_ranked_ledger_phase forwards practice/custom fields even when test toggle is ON
            sh = overlay.Shower.__new__(overlay.Shower)
            sh.settings = po.GamePreferences(ranked_ledger_enabled=True, ranked_custom_practice_enabled=True)
            sh.ranked_ledger = svc
            res = sh.sync_ranked_ledger_phase({
                'state': 'offline', 'lcuPhase': 'EndOfGame',
                'queueId': 3140, 'gameMode': 'PRACTICETOOL', 'isCustomGame': True,
            })
            self.assertEqual(res, 'skipped_non_ranked')
            svc.close()


class BotZeroLcuAndPartialTeamTests(unittest.TestCase):
    def test_bots_trigger_zero_lcu_requests_while_humans_still_query_cleanly(self):
        human_puuid = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
        requested_urls: list[str] = []

        class _Opener:
            def open(self, req, timeout=1.5):
                url = req.full_url
                requested_urls.append(url)
                if f'/lol-ranked/v1/ranked-stats/{human_puuid}' in url:
                    return _FakeHttpResponse({
                        'queueMap': {
                            'RANKED_SOLO_5x5': {
                                'tier': 'EMERALD', 'division': 'II', 'leaguePoints': 55, 'wins': 30, 'losses': 20,
                            }
                        }
                    })
                if f'/lol-match-history/v1/products/lol/{human_puuid}/matches' in url:
                    return _FakeHttpResponse({'games': {'games': []}})
                raise AssertionError(f'Unexpected LCU request for non-human URL: {url}')

        client = rs.LocalRankedClient(
            port_token_fn=lambda force=False: ('29999', 'token'),
            opener=_Opener(),
            jitter_range=(0.0, 0.0),
        )
        # 5v5 Custom game: 1 human (you) + 9 bots with various LCU bot signatures
        gameflow = {
            'map': {'id': 11, 'gameMode': 'CLASSIC'},
            'gameData': {
                'isCustomGame': True,
                'queue': {'id': 0, 'gameMode': 'CLASSIC'},
                'teamOne': [
                    {'puuid': human_puuid, 'summonerId': 1001, 'championId': 122, 'botSkillLevel': 0},
                    {'puuid': '00000000-0000-0000-0000-000000000000', 'summonerId': 0, 'championId': 64, 'botSkillLevel': 1},
                    {'puuid': '', 'summonerId': 0, 'championId': 103, 'botDifficulty': 'MEDIUM'},
                    {'championId': 222, 'isBot': True},
                    {'championId': 201, 'playerType': 'BOT'},
                ],
                'teamTwo': [
                    {'puuid': '00000000-0000-0000-0000-000000000000', 'summonerId': 0, 'championId': 122},  # mirror bot!
                    {'puuid': '00000000-0000-0000-0000-000000000000', 'summonerId': 0, 'championId': 86, 'botSkillLevel': 2},
                    {'championId': 99, 'isBot': True},
                    {'championId': 51, 'botDifficulty': 'BEGINNER'},
                    {'championId': 89, 'summonerId': 0},
                ],
            },
        }
        live_pl = [
            {'championId': 122, 'team': 'ORDER', 'isBot': False, 'level': 6, 'items': [{'itemID': 3078, 'count': 1}]},
            {'championId': 122, 'team': 'CHAOS', 'isBot': True, 'level': 6, 'items': []},
        ]
        res = client.query_match(gameflow_session=gameflow, live_playerlist=live_pl, self_champion_id=122)

        # Exactly 2 LCU requests total (ranked-stats + match-history) — ONLY for the 1 human player!
        self.assertEqual(len(requested_urls), 2)
        self.assertTrue(all(human_puuid in u for u in requested_urls))
        self.assertEqual(len(client._puuid_cache), 1)
        self.assertEqual(len(client._sid_cache), 0)

        # Human gets real Emerald rank and isSelf=True; all 9 bots get clean '人机' placeholder & isSelf=False
        me = res['teamOne'][0]
        self.assertEqual(me['status'], 'ok')
        self.assertTrue(me['isSelf'])
        self.assertIn('翡翠II', me['tierLabel'])

        bots = res['teamOne'][1:] + res['teamTwo']
        self.assertEqual(len(bots), 9)
        for b in bots:
            self.assertEqual(b['status'], 'bot')
            self.assertTrue(b['isBot'])
            self.assertFalse(b['isSelf'])
            self.assertEqual(b['tierLabel'], '人机')
            self.assertEqual(b['premadeLabel'], '')
            self.assertIsNone(b['archetypeTag'])

    def test_practice_tool_1v0_and_1v1_bp_loading_tab_stopwatch_and_tilde_matchup(self):
        # 1) Practice Tool BP (1 locked player, 0 enemies) -> left wing + bottom runes render cleanly; right wing None
        bp_1v0 = rc.parse_bp_session(
            {
                'localPlayerCellId': 0,
                'timer': {'phase': 'FINALIZATION'},
                'actions': [],
                'myTeam': [{'cellId': 0, 'championId': 122, 'assignedPosition': ''}],
                'theirTeam': [],
            },
            queue_id=3140,
            is_ranked_test=True,
            game_mode='PRACTICETOOL',
            is_custom_game=True,
            map_id=11,
        )
        self.assertFalse(bp_1v0['isRanked'])
        self.assertTrue(bp_1v0['isRankedTest'])
        counters = rc.compute_bp_counters(bp_1v0)
        self.assertTrue(counters['active'])
        self.assertTrue(counters['myTeam'][0]['locked'])
        self.assertEqual(counters['myTeam'][0]['championId'], 122)
        self.assertTrue(counters['myTeam'][0]['lane'])

        mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
        client_rect = (320, 180, 1600, 900)
        l_geo = bp_ov.compute_strip_geometry(mon, client_rect, 'left')
        r_geo = bp_ov.compute_strip_geometry(mon, client_rect, 'right')
        l_img, l_spots = bp_ov.render_bp_counter_strip(counters['myTeam'], l_geo, return_hotspots=True)
        r_res = bp_ov.render_bp_counter_strip(counters['theirTeam'], r_geo, return_hotspots=True)
        self.assertIsNotNone(l_img)
        self.assertIn('lane-btn:myTeam:0', l_spots)
        self.assertIsNone(r_res)

        pages = rr.get_recommended_runes(122, counters['myTeam'][0]['lane'])
        self.assertTrue(pages)
        rune_img, _ = rro.render_rune_bar(pages, active_index=0, scale=1.0)
        self.assertGreater(rune_img.width, 100)

        # 2) Loading screen 1v0 & 1v1
        me_stats = {
            'status': 'ok', 'isSelf': True, 'championId': 122, 'slot': 0, 'side': 'teamOne',
            'tierLabel': '翡翠II 55LP',
            'primaryRank': {'tier': 'EMERALD', 'division': 'II', 'lp': 55, 'games': 50, 'winRate': 0.60},
            'recentGames': 10, 'recentWinRate': 0.6, 'kda': 3.2,
        }
        bot_stats = rs.bot_player_stats(champion_id=86, slot=0, side='teamTwo')

        load_ally = rsv.render_loading_ranked_row([me_stats], 1920, 1080, 0)
        load_empty = rsv.render_loading_ranked_row([], 1920, 1080, 1)
        load_bot = rsv.render_loading_ranked_row([bot_stats], 1920, 1080, 1)
        self.assertIsNotNone(load_ally)
        self.assertIsNone(load_empty)
        self.assertIsNotNone(load_bot)

        # 3) Tab board & manual stopwatch in 1v0 and 1v1
        gold_1v0 = {'orderTotal': 3500, 'chaosTotal': 0, 'byChampionId': {122: 3500}, 'byTeamChampion': {('ORDER', 122): 3500}}
        tab_1v0 = rsv.render_tab_ranked_board([me_stats], [], 1920, 1080, queue_id=3140, item_gold=gold_1v0)
        self.assertIsNotNone(tab_1v0)
        rows_1v0 = rss.build_enemy_stopwatch_rows([], [], enemy_live_team='CHAOS', game_time=300.0)
        self.assertIsNone(rsv.render_tab_stopwatch_strip(rows_1v0, 1920, 1080, dock_side='right'))

        live_1v1 = [
            {
                'championId': 122, 'team': 'ORDER', 'position': '', 'level': 7, 'isBot': False,
                'items': [{'itemID': 3078, 'count': 1}],
                'summonerSpells': {'summonerSpellOne': {'rawDisplayName': 'SummonerFlash'},
                                   'summonerSpellTwo': {'rawDisplayName': 'SummonerHaste'}},
            },
            {
                'championId': 86, 'team': 'CHAOS', 'position': '', 'level': 7, 'isBot': True,
                'items': [{'itemID': 3047, 'count': 1}],
                'summonerSpells': {'summonerSpellOne': {'rawDisplayName': 'SummonerFlash'},
                                   'summonerSpellTwo': {'rawDisplayName': 'SummonerDot'}},
            },
        ]
        gold_1v1 = ri.compute_live_teams_item_gold(live_1v1)
        tab_1v1 = rsv.render_tab_ranked_board([me_stats], [bot_stats], 1920, 1080, queue_id=3140, item_gold=gold_1v1)
        self.assertIsNotNone(tab_1v1)
        rows_1v1 = rss.build_enemy_stopwatch_rows([bot_stats], live_1v1, enemy_live_team='CHAOS', game_time=300.0)
        sw = rss.RankedSpellStopwatch()
        self.assertTrue(sw.handle_click(0, 'D', 'left', rows_1v1[0]['slots']['D']['effectiveCd'], game_time=300.0, mono=10.0))
        enriched_1v1 = sw.apply_to_rows(rows_1v1, game_time=305.0, mono=15.0)
        sw_res = rsv.render_tab_stopwatch_strip(enriched_1v1, 1920, 1080, dock_side='right')
        self.assertIsNotNone(sw_res)
        sw_img, _, sw_spots = sw_res
        self.assertGreater(sw_img.width, 60)
        self.assertEqual(set(sw_spots.keys()), {'timer:0:D', 'timer:0:F', 'timer:0:R'})

        # 4) `~` widescreen matchup card: auto-pairs sole bot opponent even when position == '' (cross-lane & ADC 1v1!)
        # Case A: Yasuo (mid) vs Garen bot (top, position=='')
        live_cross = [
            {'championId': 157, 'team': 'ORDER', 'position': '', 'isBot': False},
            {'championId': 86, 'team': 'CHAOS', 'position': '', 'isBot': True},
        ]
        card_cross = ri.build_ranked_matchup_card(157, live_playerlist=live_cross)
        self.assertEqual(card_cross['kind'], 'solo')
        self.assertTrue(card_cross['matched'])
        self.assertEqual(card_cross['enemyChampionId'], 86)
        rendered_cross = rmo.render_matchup_card(card_cross, 1920, 1080)
        self.assertIsNotNone(rendered_cross)

        # Case B: Caitlyn (bottom ADC) vs Lux bot (position=='') -> 1v1 solo card, auto-paired!
        live_adc_1v1 = [
            {'championId': 51, 'team': 'ORDER', 'position': '', 'isBot': False},
            {'championId': 99, 'team': 'CHAOS', 'position': '', 'isBot': True},
        ]
        card_adc = ri.build_ranked_matchup_card(51, live_playerlist=live_adc_1v1)
        self.assertEqual(card_adc['kind'], 'solo')
        self.assertTrue(card_adc['matched'])
        self.assertEqual(card_adc['enemyChampionId'], 99)
        rendered_adc = rmo.render_matchup_card(card_adc, 1920, 1080)
        self.assertIsNotNone(rendered_adc)


if __name__ == '__main__':
    unittest.main()
