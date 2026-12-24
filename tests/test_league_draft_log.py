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
