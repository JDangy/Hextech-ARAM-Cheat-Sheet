"""Reproduce a missing client endpoint without saving any personal fields."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).parent/'src'))
import game_states as gs
import league_draft_log as logs


class DraftLogTest(unittest.TestCase):
    def setUp(self):
        temp=self.enterContext(tempfile.TemporaryDirectory())
        self.path=Path(temp)/'client.log'
        self.reader=logs.DraftLog(gs._parse_draft)
        self.enterContext(patch.object(logs,'locate',return_value=self.path))
        self.enterContext(patch.object(gs,'_client_log',self.reader))
        self.enterContext(patch.object(gs,'_lcu_client_presence',return_value=(2,)))
        self.enterContext(patch.dict(gs._pt_cache,league_client_pids=(1,)))
        self.enterContext(patch.dict(gs._champ))
        self.phase=self.enterContext(patch.object(gs,'lcu_phase',return_value=None))
        self.tracker=gs.ChampSelectTracker()
        self.write("rcp-be-lol-gameflow| GameflowStateMachine LogStateEntry:OnEnterChampSelect 'Gameflow::ChampSelect'")

    def write(self,line,ending=True):
        with self.path.open('ab') as f:
            f.write(b'000035.001|   OKAY|    '+line.encode()+ (b'\n' if ending else b''))

    def session(self,hero,cell=7,ending=True):
        row=dict(myTeam=[dict(cellId=5,championId=53),dict(cellId=7,championId=hero,gameName='hidden')],
                 localPlayerCellId=cell,benchEnabled=True,benchChampions=[dict(championId=29)],
                 allowSubsetChampionPicks=True,actions=[[dict(actorCellId=7,type='pick',completed=bool(hero))]])
        self.write('rcp-be-lol-champ-select| /lol-champ-select/v1/session: '+json.dumps(row),ending)

    def test_initial_pick_swap_and_exit(self):
        self.session(0)
        start=self.tracker.poll()
        self.assertIsNone(start['heroId'])
        self.assertTrue(start['draft']['readInitialTitles'])
        self.assertNotIn('hidden',str(start))
        for hero in (23,11):
            self.session(hero)
            item=self.tracker.poll()
            self.assertEqual((item['heroId'],item['draft']['bench'],item['source']),(hero,[29],'client-log-champ-select'))
            self.assertIsNone(self.tracker.poll())
        self.write("rcp-be-lol-gameflow| GameflowStateMachine LogStateEntry:OnGameStart 'Gameflow::GameStart'")
        self.session(53)
        self.assertIsNone(self.tracker.poll())
        self.assertIsNone(self.tracker.key)
        self.assertIsNone(self.reader.draft)

    def test_no_stale_log_no_ambiguous_owner_or_self(self):
        self.session(23,cell=4)
        self.assertIsNone(self.tracker.poll())
        self.session(11)
        self.assertEqual(self.tracker.poll()['heroId'],11)
        self.reader.poll((1,),(2,),now=time.time()+120)
        self.assertIsNone(self.reader.draft)
        self.reader.poll((1,3),(2,))
        self.assertIsNone(self.reader.draft)
        self.assertIsNone(self.reader.owner)

    def test_partial_and_bad_lines(self):
        self.session(11,ending=False)
        self.assertIsNone(self.tracker.poll())
        with self.path.open('ab') as f:
            f.write(b'\n')
        self.assertEqual(self.tracker.poll()['heroId'],11)
        self.write('rcp-be-lol-champ-select| /lol-champ-select/v1/session: {invalid')
        self.assertIsNone(self.tracker.poll())
        self.session(23)
        self.write('rcp-be-lol-champ-select| Deleting champ select session.')
        self.assertIsNone(self.tracker.poll())

    def test_live_client_always_wins(self):
        self.session(23)
        self.phase.return_value='Lobby'
        self.assertIsNone(self.tracker.poll())
        self.phase.return_value='ChampSelect'
        with patch.object(gs,'lcu_draft',return_value={'selfChampionId':11}):
            self.assertEqual(self.tracker.poll()['heroId'],11)
            self.assertEqual(self.tracker.source,'lcu-champ-select')

    def test_ranked_draft_session_retained_and_lcu_timeout_fallback(self):
        self.write('rcp-be-lol-gameflow| Session updated: {"gameData":{"queue":{"id":420,"type":"RANKED_SOLO_5x5"}}}')
        ranked_session = {
            'localPlayerCellId': 0,
            'allowSubsetChampionPicks': False,
            'benchEnabled': False,
            'isSpectating': False,
            'timer': {'phase': 'BAN_PICK'},
            'bans': {'myTeamBans': [122], 'theirTeamBans': [25]},
            'actions': [
                [{'actorCellId': 0, 'type': 'pick', 'championId': 157, 'completed': True}],
                [{'actorCellId': 5, 'type': 'pick', 'championId': 79, 'completed': True}],
            ],
            'myTeam': [
                {'cellId': 0, 'championId': 157, 'assignedPosition': 'middle',
                 'puuid': '11111111-1111-1111-1111-111111111111', 'nameVisibilityType': 'VISIBLE', 'gameName': 'secret_self'},
                {'cellId': 1, 'championId': 64, 'assignedPosition': 'jungle',
                 'puuid': '22222222-2222-2222-2222-222222222222', 'nameVisibilityType': 'VISIBLE', 'gameName': 'secret_ally'},
            ],
            'theirTeam': [
                {'cellId': 5, 'championId': 79},
            ],
        }
        self.write('rcp-be-lol-champ-select| /lol-champ-select/v1/session: ' + json.dumps(ranked_session))
        item = self.tracker.poll()
        self.assertIsNotNone(item)
        self.assertEqual(item['heroId'], 157)
        self.assertEqual(item['queueId'], 420)
        self.assertEqual(item['source'], 'client-log-champ-select')
        self.assertFalse(item['draftAnonymous'])
        self.assertTrue(item['draft']['bp']['isRanked'])
        self.assertFalse(item['draft']['bp']['anonymous'])
        self.assertEqual(item['draft']['bp']['bans'], [25, 122])
        self.assertNotIn('secret_self', str(item))
        self.assertNotIn('secret_ally', str(item))
        self.assertNotIn('11111111-1111-1111-1111-111111111111', str(item))

        # Spectating sessions must still be rejected.
        spectating = dict(ranked_session, isSpectating=True)
        self.write('rcp-be-lol-champ-select| /lol-champ-select/v1/session: ' + json.dumps(spectating))
        self.assertIsNone(self.tracker.poll())

        # Transient LCU timeout while phase == ChampSelect falls back to log; when LCU recovers, LCU wins!
        self.write('rcp-be-lol-champ-select| /lol-champ-select/v1/session: ' + json.dumps(ranked_session))
        self.phase.return_value = 'ChampSelect'
        with patch.object(gs, 'lcu_draft', return_value=None):
            fallback_item = self.tracker.poll()
            self.assertIsNotNone(fallback_item)
            self.assertEqual(fallback_item['source'], 'client-log-champ-select')
            self.assertEqual(fallback_item['heroId'], 157)
        with patch.object(gs, 'lcu_draft', return_value={'selfChampionId': 238, 'queueId': 420}):
            live_item = self.tracker.poll()
            self.assertEqual(live_item['source'], 'lcu-champ-select')
            self.assertEqual(live_item['heroId'], 238)

    def test_p02_queue_id_extraction_nested_config_lobby_preserve_4mb_backscan_and_enrich(self):
        # 1. Exact queueId extraction without false-matching nested gameTypeConfig.id
        nested_line = (
            'rcp-be-lol-lobby| Lobby updated: '
            '{"gameConfig":{"queue":{"gameTypeConfig":{"id":2,"name":"DRAFT"},"id":420,"type":"RANKED_SOLO_5x5"}}}'
        )
        self.assertEqual(logs._extract_queue_id(nested_line.encode()), 420)
        self.assertEqual(logs._extract_queue_id(b'rcp-be-lol-matchmaking| {"queueId": 440}'), 440)
        self.assertEqual(logs._extract_queue_id(b'rcp-be-lol-gameflow| queueId=420'), 420)
        self.assertEqual(logs._extract_queue_id(b'rcp-be-lol-lobby| "queueType":"RANKED_FLEX_SR"'), 440)
        self.assertIsNone(logs._extract_queue_id(b'rcp-be-lol-gameflow| {"queue":{"gameTypeConfig":{"id":2}}}'))

        # 2. Lobby/Matchmaking preserves queue_id while clearing stale draft; EndOfGame clears queue_id
        self.write(nested_line)
        self.reader.poll((1,), (2,))
        self.assertEqual(self.reader.queue_id, 420)
        self.phase.return_value = 'Lobby'
        self.assertIsNone(self.tracker.poll())
        self.assertEqual(self.reader.queue_id, 420)
        self.phase.return_value = 'Matchmaking'
        self.assertIsNone(self.tracker.poll())
        self.assertEqual(self.reader.queue_id, 420)
        self.phase.return_value = 'EndOfGame'
        self.assertIsNone(self.tracker.poll())
        self.assertIsNone(self.reader.queue_id)

        # 3. Large log file (>512KB) where queue_id sits before the 512KB tail -> 4MB backscan recovers it!
        with tempfile.TemporaryDirectory() as big_tmp:
            big_path = Path(big_tmp) / 'big_client.log'
            ranked_session = {
                'localPlayerCellId': 0,
                'allowSubsetChampionPicks': False,
                'benchEnabled': False,
                'isSpectating': False,
                'timer': {'phase': 'BAN_PICK'},
                'actions': [[{'actorCellId': 0, 'type': 'pick', 'championId': 157, 'completed': True}]],
                'myTeam': [{'cellId': 0, 'championId': 157, 'assignedPosition': 'middle', 'nameVisibilityType': 'VISIBLE'}],
                'theirTeam': [{'cellId': 5, 'championId': 79}],
            }
            with big_path.open('wb') as f:
                f.write(b'000001.000|   OKAY|    rcp-be-lol-lobby| {"queueId": 420}\n')
                pad = b'000002.000|   OKAY|    rcp-be-lol-chat| ' + (b'x' * 200) + b'\n'
                for _ in range(3000):  # ~720KB > 512KB TAIL
                    f.write(pad)
                f.write(b"000050.000|   OKAY|    rcp-be-lol-gameflow| GameflowStateMachine LogStateEntry:OnEnterChampSelect 'Gameflow::ChampSelect'\n")
                f.write(b'000051.000|   OKAY|    rcp-be-lol-champ-select| /lol-champ-select/v1/session: '
                        + json.dumps(ranked_session).encode() + b'\n')
            big_reader = logs.DraftLog(gs._parse_draft)
            with patch.object(logs, 'locate', return_value=big_path):
                big_reader.poll((1,), (2,))
            self.assertEqual(big_reader.queue_id, 420)
            self.assertIsNotNone(big_reader.draft)
            self.assertEqual(big_reader.draft.get('queueId'), 420)
            self.assertTrue(big_reader.draft['bp']['isRanked'])

        # 4. LCU timeout fallback in ChampSelect enriches missing bp via lcu_queue_info() + parse_bp_session
        raw_ranked = {
            'localPlayerCellId': 0, 'allowSubsetChampionPicks': False, 'benchEnabled': False,
            'isSpectating': False, 'timer': {'phase': 'BAN_PICK'},
            'actions': [[{'actorCellId': 0, 'type': 'pick', 'championId': 157, 'completed': True}]],
            'myTeam': [{'cellId': 0, 'championId': 157, 'assignedPosition': 'middle'}],
            'theirTeam': [{'cellId': 5, 'championId': 79}],
        }
        self.reader.reset()
        self.reader.phase = 'ChampSelect'
        self.reader.draft = {'selfChampionId': 157, 'team': [], 'bench': [], 'readInitialTitles': False, 'completed': True}
        self.reader.last_session = raw_ranked
        self.phase.return_value = 'ChampSelect'
        with (patch.object(gs, 'lcu_draft', return_value=None),
              patch.object(gs, 'lcu_queue_info', return_value={'queueId': 420, 'isRanked': True}),
              patch.object(self.reader, 'poll', return_value=self.reader.draft)):
            payload = gs.champ_select_payload(now=time.time())
        self.assertIsNotNone(payload)
        self.assertEqual(payload['queueId'], 420)
        self.assertTrue(payload['draft']['bp']['isRanked'])

        # 5. Unified is_aram check recognizes benchEnabled=True even if allowSubsetChampionPicks=False
        self.reader.reset()
        self.reader.phase = 'ChampSelect'
        self.reader.queue_id = 450
        aram_bench_only = {
            'localPlayerCellId': 0, 'allowSubsetChampionPicks': False, 'benchEnabled': True,
            'benchChampions': [{'championId': 29}], 'myTeam': [{'cellId': 0, 'championId': 53}],
            'theirTeam': [], 'actions': [],
        }
        self.reader._consume(b'000100.000| OKAY| rcp-be-lol-champ-select| /lol-champ-select/v1/session: '
                             + json.dumps(aram_bench_only).encode())
        self.assertIsNotNone(self.reader.draft)
        self.assertNotIn('bp', self.reader.draft)
