"""Regression tests for v0.1.107 zero-LCU Ranked carryover, ux-log fallback,
WMI 60s backoff, DraftLog catalog anti-pollution, zero-LCU in-game overlays,
and WeGame elevation console controls.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.append(str(ROOT / 'src'))
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))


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


import game_states as gs
import league_draft_log as logs
overlay, po = _import_overlay_and_playbook()
import ranked_stats as rs


class ZeroLcuCarryoverAndBackoffTests(unittest.TestCase):
    def test_zero_lcu_champ_select_to_in_game_carries_queue_420_and_clears_on_idle_or_expiry(self):
        # 1) ChampSelect (client-log) seeds sticky queueId=420
        sticky = {'queueId': 420, 'gameMode': None, 'isCustomGame': None, 'mapId': None, 'isRankedTest': None}

        # 2) Transition to GameStart via log_phase (ph=None, effective_phase='GameStart') -> stays LOADING + queueId=420
        active_gs, sticky = gs.resolve_session_metadata_for_state(
            gs.LOADING, 'GameStart', sticky, lambda: {}, now=1000.0, offline_since=None,
        )
        self.assertEqual(active_gs['queueId'], 420)
        self.assertEqual(sticky['queueId'], 420)

        # 3) Transient offline with effective_phase=None within 45s grace -> sticky queueId=420 preserved!
        active_off, sticky = gs.resolve_session_metadata_for_state(
            gs.OFFLINE, None, sticky, lambda: {}, now=1008.0, offline_since=1002.0,
        )
        self.assertIsNone(active_off['queueId'])
        self.assertIsNotNone(sticky)
        self.assertEqual(sticky['queueId'], 420)

        # 4) 2999 waiting (t=0.2, CLASSIC, mapId=11) -> queueId=420 applied!
        active_wait, sticky = gs.resolve_session_metadata_for_state(
            gs.WAITING, None, sticky, lambda: {}, now=1012.0, offline_since=None,
        )
        self.assertEqual(active_wait['queueId'], 420)
        merged_wait = gs._apply_session_metadata(
            {'state': gs.WAITING, 't': 0.2, 'gameMode': 'CLASSIC', 'mapId': 11, 'heroId': 126},
            active_wait,
        )
        self.assertEqual(merged_wait['queueId'], 420)

        # 5) 2999 in_game (t=394.3, CLASSIC, mapId=11) -> queueId=420 still preserved!
        active_live, sticky = gs.resolve_session_metadata_for_state(
            gs.IN_GAME, None, sticky, lambda: {}, now=1406.0, offline_since=None,
        )
        merged_live = gs._apply_session_metadata(
            {'state': gs.IN_GAME, 't': 394.346, 'gameMode': 'CLASSIC', 'mapId': 11, 'heroId': 126},
            active_live,
        )
        self.assertEqual(merged_live['queueId'], 420)
        self.assertTrue(overlay._is_ranked_event(merged_live))

        # 6) Offline past 45s grace window -> clears sticky metadata cleanly
        _, sticky_expired = gs.resolve_session_metadata_for_state(
            gs.OFFLINE, None, sticky, lambda: {}, now=1500.0, offline_since=1450.0,
        )
        self.assertIsNone(sticky_expired)

        # 7) Explicit 'None' phase -> clears sticky metadata immediately
        _, sticky_none = gs.resolve_session_metadata_for_state(
            gs.OFFLINE, 'None', sticky, lambda: {}, now=1410.0, offline_since=None,
        )
        self.assertIsNone(sticky_none)

        # 8) EndOfGame preserves end-of-game meta, then Lobby with ARAM overwrites it
        active_eog, sticky_eog = gs.resolve_session_metadata_for_state(
            gs.OFFLINE, 'EndOfGame', sticky, lambda: {}, now=1420.0,
        )
        self.assertEqual(active_eog['queueId'], 420)
        active_lobby, sticky_lobby = gs.resolve_session_metadata_for_state(
            gs.OFFLINE, 'Lobby', sticky_eog, lambda: {'queueId': 450, 'gameMode': 'KIWI', 'mapId': 12}, now=1430.0,
        )
        self.assertEqual(active_lobby['queueId'], 450)
        self.assertEqual(sticky_lobby['queueId'], 450)

    def test_run_loop_zero_lcu_preserves_queue_420_and_lcu_phase_across_gamestart_waiting_ingame(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / 'states.jsonl'
            cs_event = {
                'state': gs.CHAMP_SELECT, 't': None, 'wall': 100.0,
                'heroId': 126, 'hero': '杰斯', 'level': None,
                'source': 'client-log-champ-select', 'queueId': 420,
                'draft': {'selfChampionId': 126, 'queueId': 420, 'bp': {'queueId': 420, 'isRanked': True}},
            }
            tick_idx = {'n': 0}

            def fake_poll(_self, now=None):
                n = tick_idx['n']
                tick_idx['n'] += 1
                if n == 0:
                    gs._pt_cache['phase'] = None
                    gs._pt_cache['log_phase'] = 'ChampSelect'
                    return dict(cs_event)
                elif n == 1:
                    gs._pt_cache['phase'] = None
                    gs._pt_cache['log_phase'] = 'GameStart'
                    return None
                elif n == 2:
                    gs._pt_cache['phase'] = None
                    gs._pt_cache['log_phase'] = 'InProgress'
                    return None
                else:
                    gs._pt_cache['phase'] = None
                    gs._pt_cache['log_phase'] = 'InProgress'
                    return None

            raw_samples = [
                None,  # tick 1: GameStart before 2999 responds
                {'t': 0.2, 'hero': '杰斯', 'heroId': 126, 'level': 1, 'isDead': False,
                 'respawn': 0.0, 'gameMode': 'CLASSIC', 'mapId': 11},  # tick 2: waiting
                {'t': 394.3, 'hero': '杰斯', 'heroId': 126, 'level': 6, 'isDead': False,
                 'respawn': 0.0, 'gameMode': 'CLASSIC', 'mapId': 11},  # tick 3: in_game
            ]
            sample_iter = iter(raw_samples)

            with (patch.dict(gs._pt_cache, {'pt': None, 'at': 0.0, 'phase': None, 'phase_at': 0.0,
                                            'neg_at': 0.0, 'log_phase': None,
                                            'lcu_blocked_reason': 'elevated_lockfile_empty'}, clear=True),
                  patch.object(gs.ChampSelectTracker, 'poll', fake_poll),
                  patch.object(gs, 'fetch', return_value={}),
                  patch.object(gs, 'sample_of', side_effect=lambda _d: next(sample_iter, None)),
                  patch.object(gs, 'lcu_champion', return_value=(None, None)),
                  patch.object(gs, 'lcu_draft', return_value=None),
                  patch.object(gs, 'lcu_loading_roster', return_value=None),
                  patch.object(gs, 'lcu_queue_info', return_value={}),
                  patch.object(gs.time, 'sleep', return_value=None)):
                gs.run(out_path=str(out_path), interval=0.0, heartbeat=5.0, max_ticks=4)

            rows = [json.loads(line) for line in out_path.read_text(encoding='utf-8').splitlines() if line.strip()]
            states_seq = [r['state'] for r in rows]
            self.assertEqual(states_seq, [gs.CHAMP_SELECT, gs.LOADING, gs.WAITING, gs.IN_GAME])
            for row in rows:
                self.assertEqual(row.get('queueId'), 420, f'Lost queueId on {row}')
                self.assertEqual(row.get('lcuBlockedReason'), 'elevated_lockfile_empty')
            self.assertEqual(rows[1].get('lcuPhase'), 'GameStart')
            self.assertEqual(rows[1].get('heroId'), 126)
            self.assertEqual(rows[3].get('lcuPhase'), 'InProgress')

    def test_ux_log_discovery_and_sanitization(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp) / 'Logs' / 'LeagueClient Logs'
            log_dir.mkdir(parents=True)
            secret_tok = 'UxLogSecretTok_987654'
            ux_log = log_dir / '2026-12-25T19-00-00_23020_LeagueClientUx.log'
            ux_log.write_text(
                '000001.000| OKAY| Launch args: --app-port=54321 --remoting-auth-token=' + secret_tok + '\n',
                encoding='utf-8',
            )
            with (patch.dict(os.environ, {'LOL_UX_LOG_DIR': str(log_dir)}),
                  patch.object(gs, '_verify_lcu_endpoint', return_value=True) as mock_verify):
                pt = gs._lcu_port_token_from_ux_log(ux_pids=(23020,))
            self.assertEqual(pt, ('54321', secret_tok))
            mock_verify.assert_called_once_with('54321', secret_tok)

            # Unverified endpoint must be rejected (returns None)
            with (patch.dict(os.environ, {'LOL_UX_LOG_DIR': str(log_dir)}),
                  patch.object(gs, '_verify_lcu_endpoint', return_value=False)):
                self.assertIsNone(gs._lcu_port_token_from_ux_log(ux_pids=(23020,)))

            # Redacted/empty log returns None
            ux_log.write_text('000001.000| OKAY| Launch args: --app-port=54321 --remoting-auth-token=***\n', encoding='utf-8')
            with (patch.dict(os.environ, {'LOL_UX_LOG_DIR': str(log_dir)}),
                  patch.object(gs, '_verify_lcu_endpoint', return_value=True)):
                self.assertIsNone(gs._lcu_port_token_from_ux_log(ux_pids=(23020,)))

    def test_wmi_60s_backoff_blocked_reason_lifecycle_and_ranked_stats_fast_skip(self):
        clock = {'t': 100.0}
        wmi_calls = []
        stdout_buf = io.StringIO()

        def fake_run(*args, **kwargs):
            wmi_calls.append(clock['t'])
            return SimpleNamespace(stdout='')

        with tempfile.TemporaryDirectory() as tmp:
            empty_lf = Path(tmp) / 'lockfile'
            empty_lf.write_bytes(b'')
            with (patch.dict(gs._pt_cache, {'pt': None, 'at': 0.0, 'phase': None, 'phase_at': 0.0, 'neg_at': 0.0}, clear=True),
                  patch.dict(os.environ, {'LOL_LCU_LOCKFILE': str(empty_lf), 'LOL_GAME_DIR': '', 'LOL_UX_LOG_DIR': ''}),
                  patch.object(gs.time, 'time', side_effect=lambda: clock['t']),
                  patch.object(gs, '_lcu_process_ids', return_value=(23020,)),
                  patch.object(gs, '_lcu_port_token_from_ux_log', return_value=None),
                  patch.object(gs.subprocess, 'run', side_effect=fake_run),
                  patch('sys.stdout', stdout_buf)):
                # 1st miss at t=100 -> 10s normal cooldown (not yet elevated_lockfile_empty)
                self.assertIsNone(gs.lcu_port_token())
                self.assertEqual(len(wmi_calls), 1)
                self.assertIsNone(gs.lcu_blocked_reason())

                # 2nd miss at t=110.5 -> escalates to elevated_lockfile_empty + 60s cooldown!
                clock['t'] = 110.5
                self.assertIsNone(gs.lcu_port_token())
                self.assertEqual(len(wmi_calls), 2)
                self.assertEqual(gs.lcu_blocked_reason(), 'elevated_lockfile_empty')
                self.assertTrue(gs.is_lcu_blocked_elevated())

                # At t=140.0 (+29.5s < 60s), WMI MUST NOT run again!
                clock['t'] = 140.0
                self.assertIsNone(gs.lcu_port_token())
                self.assertEqual(len(wmi_calls), 2)

                # LocalRankedClient.fetch_gameflow_session fast-skips without spawning WMI!
                client = rs.LocalRankedClient()
                self.assertIsNone(client.fetch_gameflow_session())
                self.assertEqual(len(wmi_calls), 2)

                # At t=171.0 (+60.5s >= 60s), 60s cooldown expires and WMI probes once
                clock['t'] = 171.0
                self.assertIsNone(gs.lcu_port_token())
                self.assertEqual(len(wmi_calls), 3)

                # Sanitized single-line diagnostic logged once, zero credentials
                printed = stdout_buf.getvalue()
                self.assertEqual(printed.count('reason=elevated_lockfile_empty'), 1)
                self.assertIn('lockfile_bytes=0', printed)

            # Client exits -> clears elevated_lockfile_empty cleanly
            with (patch.dict(gs._pt_cache, {'pt': None, 'at': 0.0, 'phase': None, 'phase_at': 0.0,
                                            'neg_at': 0.0, 'lcu_blocked_reason': 'elevated_lockfile_empty',
                                            'process_last_ids': (23020,), 'process_probe_at': 0.0}, clear=True),
                  patch.object(gs.time, 'time', return_value=200.0),
                  patch.object(gs, '_lcu_process_ids', return_value=()),
                  patch.object(gs, '_lcu_port_token_from_ux_log', return_value=None),
                  patch.object(gs.subprocess, 'run', side_effect=fake_run)):
                gs.lcu_port_token()
                self.assertIsNone(gs.lcu_blocked_reason())


class DraftLogHardeningTests(unittest.TestCase):
    def test_catalog_and_telemetry_lines_do_not_overwrite_ranked_queue_id(self):
        reader = logs.DraftLog(gs._parse_draft)
        reader._consume(b'000010.000| OKAY| rcp-be-lol-lobby| Lobby updated: {"gameConfig":{"queue":{"id":420,"type":"RANKED_SOLO_5x5"}}}')
        self.assertEqual(reader.queue_id, 420)
        # Catalog / multi-queue / telemetry lines containing 450/400 must be ignored!
        noisy_lines = [
            b'000011.000| OKAY| rcp-be-lol-gameflow| /lol-game-queues/v1/queues: [{"id":400},{"id":450}]',
            b'000012.000| OKAY| rcp-be-lol-lobby| {"availableQueues":[{"queueId":450},{"queueId":400}]}',
            b'000013.000| OKAY| rcp-be-lol-matchmaking| eligibility check {"queueId":450}',
            b'000014.000| OKAY| rcp-be-lol-gameflow| telemetry event {"queueId":400}',
            b'000015.000| OKAY| rcp-be-lol-lobby| [{"queueId":450}]',
        ]
        for line in noisy_lines:
            reader._consume(line)
            self.assertEqual(reader.queue_id, 420, f'Overwritten by noisy line: {line!r}')

    def test_saw_clear_followed_by_new_lobby_still_backscans_queue_id_on_large_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / 'big.log'
            ranked_session = {
                'localPlayerCellId': 0, 'allowSubsetChampionPicks': False, 'benchEnabled': False,
                'isSpectating': False, 'timer': {'phase': 'BAN_PICK'},
                'actions': [[{'actorCellId': 0, 'type': 'pick', 'championId': 126, 'completed': True}]],
                'myTeam': [{'cellId': 0, 'championId': 126, 'assignedPosition': 'top'}],
                'theirTeam': [{'cellId': 5, 'championId': 80}],
            }
            with log_path.open('wb') as f:
                f.write(b'000001.000| OKAY| rcp-be-lol-lobby| {"queueId": 420}\n')
                pad = b'000002.000| OKAY| rcp-be-lol-chat| ' + (b'z' * 220) + b'\n'
                for _ in range(2800):  # >512KB so read() jumps to tail
                    f.write(pad)
                # Tail begins with an old EndOfGame clear, then enters a new Lobby/ChampSelect without re-logging queueId
                f.write(b"000050.000| OKAY| rcp-be-lol-gameflow| GameflowStateMachine LogStateEntry:OnEnd 'Gameflow::EndOfGame'\n")
                f.write(b"000051.000| OKAY| rcp-be-lol-gameflow| GameflowStateMachine LogStateEntry:OnLobby 'Gameflow::Lobby'\n")
                f.write(b"000052.000| OKAY| rcp-be-lol-gameflow| GameflowStateMachine LogStateEntry:OnCS 'Gameflow::ChampSelect'\n")
                f.write(b'000053.000| OKAY| rcp-be-lol-champ-select| /lol-champ-select/v1/session: '
                        + json.dumps(ranked_session).encode() + b'\n')
            reader = logs.DraftLog(gs._parse_draft)
            with patch.object(logs, 'locate', return_value=log_path):
                reader.poll((1,), (2,))
            self.assertEqual(reader.queue_id, 420)
            self.assertTrue(reader.draft['bp']['isRanked'])

    def test_practice_tool_and_sr_custom_attach_bp_while_aram_kiwi_never_do(self):
        sess = {
            'localPlayerCellId': 0, 'allowSubsetChampionPicks': False, 'benchEnabled': False,
            'isSpectating': False, 'timer': {'phase': 'FINALIZATION'},
            'actions': [[{'actorCellId': 0, 'type': 'pick', 'championId': 126, 'completed': True}]],
            'myTeam': [{'cellId': 0, 'championId': 126, 'assignedPosition': 'top'}],
            'theirTeam': [],
        }
        # Practice Tool (3140 / PRACTICETOOL) -> attaches isRankedTest BP
        r_pt = logs.DraftLog(gs._parse_draft)
        r_pt._consume(b'000001.000| OKAY| rcp-be-lol-lobby| {"queueId": 3140, "gameMode": "PRACTICETOOL", "mapId": 11, "isCustomGame": true}')
        r_pt._consume(b"000002.000| OKAY| rcp-be-lol-gameflow| GameflowStateMachine LogStateEntry:OnCS 'Gameflow::ChampSelect'")
        r_pt._consume(b'000003.000| OKAY| rcp-be-lol-champ-select| /lol-champ-select/v1/session: ' + json.dumps(sess).encode())
        self.assertTrue(r_pt.draft.get('isRankedTest'))
        self.assertTrue(r_pt.draft.get('bp', {}).get('isRankedTest'))

        # KIWI / mapId=12 Custom -> strictly rejected, NO bp!
        r_kiwi = logs.DraftLog(gs._parse_draft)
        r_kiwi._consume(b'000001.000| OKAY| rcp-be-lol-lobby| {"gameMode": "KIWI", "mapId": 12, "isCustomGame": true}')
        r_kiwi._consume(b"000002.000| OKAY| rcp-be-lol-gameflow| GameflowStateMachine LogStateEntry:OnCS 'Gameflow::ChampSelect'")
        r_kiwi._consume(b'000003.000| OKAY| rcp-be-lol-champ-select| /lol-champ-select/v1/session: ' + json.dumps(sess).encode())
        self.assertNotIn('bp', r_kiwi.draft)
        self.assertFalse(r_kiwi.draft.get('isRankedTest', False))


class ZeroLcuOverlayEndToEndTests(unittest.TestCase):
    def test_zero_lcu_2999_ranked_tab_matchup_and_loading_skip(self):
        # Populate CHAMPS for 10 real champions so extract_gameflow_players resolves all 10 from 2999
        ten_champs = {
            'Jayce': {'zh': '杰斯', 'id': 126}, 'Ekko': {'zh': '艾克', 'id': 245},
            'Lissandra': {'zh': '丽桑卓', 'id': 127}, 'Twitch': {'zh': '图奇', 'id': 29},
            'Nautilus': {'zh': '诺提勒斯', 'id': 111}, 'Pantheon': {'zh': '潘森', 'id': 80},
            'Khazix': {'zh': '卡兹克', 'id': 121}, 'Malzahar': {'zh': '玛尔扎哈', 'id': 90},
            'Xayah': {'zh': '霞', 'id': 498}, 'Alistar': {'zh': '阿利斯塔', 'id': 12},
        }
        live_pl = [
            {'team': 'ORDER', 'position': 'TOP', 'championName': '杰斯', 'rawChampionName': 'game_character_displayname_Jayce', 'items': [{'itemID': 3133, 'count': 1}]},
            {'team': 'ORDER', 'position': 'JUNGLE', 'championName': '艾克', 'rawChampionName': 'game_character_displayname_Ekko', 'items': []},
            {'team': 'ORDER', 'position': 'MIDDLE', 'championName': '丽桑卓', 'rawChampionName': 'game_character_displayname_Lissandra', 'items': []},
            {'team': 'ORDER', 'position': 'BOTTOM', 'championName': '图奇', 'rawChampionName': 'game_character_displayname_Twitch', 'items': []},
            {'team': 'ORDER', 'position': 'UTILITY', 'championName': '诺提勒斯', 'rawChampionName': 'game_character_displayname_Nautilus', 'items': []},
            {'team': 'CHAOS', 'position': 'TOP', 'championName': '潘森', 'rawChampionName': 'game_character_displayname_Pantheon', 'items': [{'itemID': 1036, 'count': 2}]},
            {'team': 'CHAOS', 'position': 'JUNGLE', 'championName': '卡兹克', 'rawChampionName': 'game_character_displayname_Khazix', 'items': []},
            {'team': 'CHAOS', 'position': 'MIDDLE', 'championName': '玛尔扎哈', 'rawChampionName': 'game_character_displayname_Malzahar', 'items': []},
            {'team': 'CHAOS', 'position': 'BOTTOM', 'championName': '霞', 'rawChampionName': 'game_character_displayname_Xayah', 'items': []},
            {'team': 'CHAOS', 'position': 'UTILITY', 'championName': '阿利斯塔', 'rawChampionName': 'game_character_displayname_Alistar', 'items': []},
        ]
        with patch.dict(gs.CHAMPS, ten_champs, clear=False), patch.dict(gs.ZH2ID, {v['zh']: v for v in ten_champs.values()}, clear=False):
            extracted = rs.extract_gameflow_players(None, live_playerlist=live_pl, self_champion_id=126)
        self.assertEqual(len(extracted['teamOne']), 5)
        self.assertEqual(len(extracted['teamTwo']), 5)
        self.assertTrue(any(p['championId'] == 126 and p['isSelf'] for p in extracted['teamOne']))

        # Build zero-LCU match snapshot (all 10 status='hidden')
        for p in extracted['players']:
            p['status'] = 'hidden'
        match_snap = {
            'phase': 'match', 'queueId': 420, 'isRanked': True,
            'teamOne': extracted['teamOne'], 'teamTwo': extracted['teamTwo'],
            'byChampionId': {p['championId']: p for p in extracted['players']},
        }

        sh = overlay.Shower.__new__(overlay.Shower)
        sh.settings = po.GamePreferences(ranked_stats_enabled=True, ranked_matchup_card_enabled=True)
        sh.ranked_loading_windows = [None, None]
        sh.ranked_loading_key = None
        sh.ranked_loading_roster_cache = None
        sh.ranked_bp_final_lanes = None
        sh.ranked_tab_panel = None
        sh.ranked_tab_key = None
        sh.ranked_matchup_panel = None
        sh.ranked_matchup_key = None
        sh.ranked_matchup_visible_logged = None
        sh.ranked_stats = Mock()
        sh.ranked_stats.request_match.return_value = match_snap
        sh.ranked_stats.current_live_playerlist.return_value = live_pl
        from ranked_insights import compute_live_teams_item_gold
        sh.ranked_stats.request_live_item_gold.return_value = compute_live_teams_item_gold(live_pl)
        sh.ranked_stats.current_item_gold.return_value = compute_live_teams_item_gold(live_pl)
        sh.ranked_stats.current.return_value = match_snap

        owner = SimpleNamespace(
            mon={'left': 0, 'top': 0, 'width': 1600, 'height': 900},
            target_hwnd=101, target_rect=(0, 0, 1600, 900), target_kind='game',
        )

        # 1) Loading with elevated_lockfile_empty + all 10 hidden -> skips redundant empty rows cleanly
        loading_ev = {
            'state': 'waiting', 'queueId': 420, 'heroId': 126, 'gameMode': 'CLASSIC',
            'mapId': 11, 'lcuBlockedReason': 'elevated_lockfile_empty',
        }
        sh.refresh_ranked_loading(owner, loading_ev, force=True)
        self.assertEqual(sh.ranked_loading_windows, [None, None])

        # 2) Non-ranked CLASSIC show_loading returns False (never emits misleading 显示状态 -> loading)
        sh_non_ranked = overlay.Shower.__new__(overlay.Shower)
        sh_non_ranked.settings = po.GamePreferences()
        sh_non_ranked.clear_loading = Mock()
        self.assertFalse(sh_non_ranked.show_loading({'state': 'waiting', 'gameMode': 'CLASSIC', 'mapId': 11}))
        sh_non_ranked.clear_loading.assert_called_once()

        # 3) Tab equipment gold board & Alt+~ matchup card render cleanly under zero-LCU!
        fake_tab_panel = Mock()
        fake_tab_panel.show_decoration.return_value = True
        fake_tab_panel.show_image.return_value = True
        fake_tab_panel.desired = False
        fake_matchup_panel = Mock()
        fake_matchup_panel.show_decoration.return_value = True
        fake_matchup_panel.show_image.return_value = True
        fake_matchup_panel.desired = False
        ingame_ev = {
            'state': 'in_game', 't': 394.3, 'queueId': 420, 'heroId': 126,
            'gameMode': 'CLASSIC', 'mapId': 11, 'lcuBlockedReason': 'elevated_lockfile_empty',
        }
        with patch.object(overlay, 'Panel', side_effect=[fake_tab_panel, fake_matchup_panel]):
            sh.refresh_ranked_tab(owner, ingame_ev, True, True, fresh=True, trigger='Tab')
            sh.refresh_ranked_matchup(owner, ingame_ev, True, True, fresh=True)
        self.assertTrue(fake_tab_panel.show_decoration.called or fake_tab_panel.show_image.called)
        self.assertTrue(fake_matchup_panel.show_decoration.called or fake_matchup_panel.show_image.called)

        # 4) Verify overlay.py source uses 'waiting' in in_match
        ov_src = (ROOT / 'src' / 'overlay.py').read_text(encoding='utf-8')
        self.assertIn("in_match = policy.state.get('state') in ('loading', 'waiting', 'in_game', 'death')", ov_src)


class DesktopElevationControlsAndManifestTests(unittest.TestCase):
    def test_manifest_stays_as_invoker_and_elevation_controls_exist(self):
        manifest = (ROOT / 'desktop' / 'DesktopApp.manifest').read_text(encoding='utf-8')
        self.assertIn('level="asInvoker"', manifest)
        self.assertNotIn('requireAdministrator', manifest)

        desktop_cs = (ROOT / 'desktop' / 'RuneDesktop.cs').read_text(encoding='utf-8')
        self.assertIn('--takeover-elevated', desktop_cs)
        self.assertIn('lcuBlockedReason', desktop_cs)
        self.assertIn('UnauthorizedAccessException', desktop_cs)
        self.assertIn('NativeErrorCode == 1223', desktop_cs)

        # Verify real WPF XamlReader.Load finds the new elevation controls
        xaml_path = (ROOT / 'desktop' / 'RuneSkin.xaml').resolve()
        pwsh = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        script = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationCore, PresentationFramework, WindowsBase
$stream = [System.IO.File]::OpenRead($env:HEXTECH_XAML_PATH)
try { $root = [System.Windows.Markup.XamlReader]::Load($stream) } finally { $stream.Dispose() }
foreach ($name in @('WeGameElevationBanner','WeGameElevationFeedback','RestartAsAdmin','RankedElevationBanner','RankedElevationFeedback','RankedRestartAsAdmin','RuntimePrivilegeValue')) {
    if ($null -eq $root.FindName($name)) { throw "Missing XAML element: $name" }
}
Write-Output 'ELEVATION_XAML_OK'
"""
        proc = subprocess.run(
            [str(pwsh), '-NoProfile', '-NonInteractive', '-STA', '-Command', script],
            env={**os.environ, 'HEXTECH_XAML_PATH': str(xaml_path)},
            capture_output=True, text=True, encoding='utf-8', timeout=45,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('ELEVATION_XAML_OK', proc.stdout)


if __name__ == '__main__':
    unittest.main()
