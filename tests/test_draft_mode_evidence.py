"""Anonymous client event sequences. No client, game window or network needed."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parent / 'src'))
from league_draft_log import DraftLog


class DraftModeEvidence(unittest.TestCase):
    def setUp(self):
        self.log = DraftLog(lambda s: dict(team=[dict(cellId=m['cellId'],
                                                   isSelf=m['cellId'] == s['localPlayerCellId'])
                                              for m in s['myTeam']]))

    def emit(self, body, live_at=100.):
        self.log._consume(b'000042.800| ALWAYS|    ' + body.encode(), live_at)

    def phase(self, name):
        self.emit(f"rcp-be-lol-gameflow| GameflowStateMachine LogStateEntry:OnEnter 'Gameflow::{name}'")

    def queue(self, qid=2400, mode='KIWI', custom=False, **fields):
        self.emit('rcp-be-lol-gameflow| UpdateQueueData: ' + json.dumps(
            dict(gameMode=mode, id=qid, mapId=12, isCustom=custom,
                 gameTypeConfig=dict(id=19 if custom else 21), **fields)))

    def session(self, **fields):
        data = dict(allowSubsetChampionPicks=True, benchEnabled=True, myTeam=[dict(cellId=2)],
                    localPlayerCellId=2, isSpectating=False)
        data.update(fields)
        self.emit('rcp-be-lol-champ-select| /lol-champ-select/v1/session: ' + json.dumps(data))

    def test_matchmade_retry_without_another_queue_event(self):
        # Observed Dec 24: a failed ready check re-entered matchmaking.
        self.phase('Lobby')
        self.queue()
        self.phase('Matchmaking')
        self.queue()
        self.phase('ReadyCheck')
        self.phase('Matchmaking')
        self.phase('ReadyCheck')
        self.emit('rcp-be-lol-champ-select| Creating champ select session.')
        self.assertFalse(self.log.kiwi_confirmed)
        self.phase('ChampSelect')
        self.assertTrue(self.log.kiwi_confirmed)
        self.assertTrue(self.log.draft['initialPreview'])
        self.session(queueId=2400, isCustomGame=False)
        self.assertTrue(self.log.kiwi_confirmed)
        self.assertNotIn('initialPreview', self.log.draft)
        self.phase('GameStart')
        self.assertFalse(self.log.kiwi_confirmed)

    def test_custom_lobby_and_queue_refresh_after_select(self):
        # Dec 20: Lobby identified the mode, then another event followed ChampSelect.
        self.phase('Lobby')
        self.queue(3270, custom=True)
        self.phase('Matchmaking')
        self.phase('ReadyCheck')
        self.emit('rcp-be-lol-champ-select| Creating champ select session.')
        self.phase('ChampSelect')
        self.assertTrue(self.log.kiwi_confirmed)
        self.assertIsNone(self.log.draft)
        self.queue(3270, custom=True)
        self.session(queueId=3270, isCustomGame=True)
        self.assertTrue(self.log.kiwi_confirmed)
        self.assertIsNotNone(self.log.draft)

    def test_direct_custom_rematch_has_only_selection_id(self):
        self.phase('PostGame::EndOfGame')
        self.phase('ReadyCheck')
        self.emit('rcp-be-lol-champ-select| Creating champ select session.')
        self.phase('ChampSelect')
        self.assertFalse(self.log.kiwi_confirmed)
        self.session(queueId=3270, isCustomGame=True)
        self.assertTrue(self.log.kiwi_confirmed)

    def test_custom_without_ready_check_and_new_explicit_mode(self):
        self.phase('Lobby')
        self.queue(8001, custom=True)
        self.phase('ChampSelect')
        self.session(queueId=8001, isCustomGame=True)
        self.assertTrue(self.log.kiwi_confirmed)

    def test_ordinary_modes_cannot_use_identical_card_layout_or_kiwi_id(self):
        for mode in ('ARAM', 'CLASSIC', 'OTHER'):
            for custom in (True, False):
                with self.subTest(mode=mode, custom=custom):
                    self.phase('Lobby')
                    qid = 3270 if custom else 2400
                    self.queue(qid, mode=mode, custom=custom)
                    self.phase('ChampSelect')
                    self.session(queueId=qid, isCustomGame=custom)
                    self.assertFalse(self.log.kiwi_confirmed)
                    self.assertTrue(self.log.kiwi_rejected)

    def test_queue_veto_survives_confirmation_and_correct_session_number(self):
        for conflict in (dict(mode='ARAM'), dict(isSpectating=True), dict(isSpectator=True),
                         dict(isCoopVsAI=True), dict(isTutorial=True), dict(custom=True)):
            with self.subTest(conflict=conflict):
                self.phase('Lobby')
                self.queue(**conflict)
                self.phase('Matchmaking')
                self.queue()
                self.phase('ReadyCheck')
                self.emit('rcp-be-lol-champ-select| Creating champ select session.')
                self.phase('ChampSelect')
                self.assertIsNone(self.log.draft)
                self.session(queueId=2400)
                self.assertFalse(self.log.kiwi_confirmed)
                self.assertTrue(self.log.kiwi_rejected)

    def test_new_queue_in_same_lobby_replaces_an_old_mode(self):
        for switch_at in ('Lobby', 'Matchmaking'):
            for qid in (2400, 3270):
                with self.subTest(phase=switch_at, qid=qid):
                    self.phase('Lobby')
                    self.queue(450, mode='ARAM')
                    if switch_at == 'Lobby':
                        self.queue(qid, custom=qid == 3270)
                    self.phase('Matchmaking')
                    self.queue(qid, custom=qid == 3270)
                    self.phase('ReadyCheck')
                    self.phase('ChampSelect')
                    self.session(queueId=qid, isCustomGame=qid == 3270)
                    self.assertTrue(self.log.kiwi_confirmed)

    def test_reverse_switch_partial_and_late_changes_never_bypass_veto(self):
        self.phase('Lobby')
        self.queue(2400)
        self.queue(450, mode='ARAM')
        self.phase('ChampSelect')
        self.session(queueId=2400)
        self.assertFalse(self.log.kiwi_confirmed)
        for phase, qid in (('Lobby', None), ('Lobby', True), ('ReadyCheck', 2400),
                           ('ChampSelect', 2400)):
            with self.subTest(phase=phase, qid=qid):
                self.phase('Lobby')
                self.queue(450, mode='ARAM')
                if phase != 'Lobby':
                    self.phase(phase)
                self.queue(qid)
                if phase != 'ChampSelect':
                    self.phase('ChampSelect')
                self.session(queueId=2400)
                self.assertFalse(self.log.kiwi_confirmed)

    def test_late_queue_cannot_retag_an_already_confirmed_session(self):
        self.phase('ChampSelect')
        self.session(queueId=2400, isCustomGame=False)
        self.assertTrue(self.log.kiwi_confirmed)
        self.queue(3270, custom=True)
        self.assertFalse(self.log.kiwi_confirmed)

    def test_session_veto_wins_over_explicit_kiwi_queue(self):
        for flag in ('isSpectating', 'isSpectator', 'isCoopVsAI', 'isTutorial'):
            with self.subTest(flag=flag):
                self.phase('Lobby')
                self.queue()
                self.phase('ChampSelect')
                self.session(queueId=2400, **{flag: True})
                self.assertFalse(self.log.kiwi_confirmed)
                self.assertTrue(self.log.kiwi_rejected)

    def test_custom_teammates_and_lobby_capabilities_do_not_veto(self):
        self.phase('Lobby')
        self.queue(3270, custom=True, spectatorEnabled=True, isBotHonoringAllowed=True)
        self.phase('ChampSelect')
        self.session(queueId=3270, isCustomGame=True,
                     myTeam=[dict(cellId=2), dict(cellId=3, isBot=True, aiDifficulty='MEDIUM')])
        self.assertTrue(self.log.kiwi_confirmed)

    def test_missing_or_untrusted_identifiers_never_confirm(self):
        for values in ({}, dict(gameMode='KIWI'), dict(isCustomGame=True),
                       dict(queueId=19), dict(queueId=21), dict(queueId=450),
                       dict(queueId=2400.0), dict(queueId='3270'), dict(queueId=True),
                       dict(queueId=2400, isCustomGame=True), dict(queueId=3270, isCustomGame=False),
                       dict(queueId=2400, gameMode='ARAM'), dict(queueId=3270, isSpectating=True)):
            with self.subTest(values=values):
                self.phase('ChampSelect')
                self.session(**values)
                self.assertFalse(self.log.kiwi_confirmed)

    def test_no_borrowed_lobby_queue(self):
        self.phase('Lobby')
        self.queue()
        self.phase('ChampSelect')
        self.session(queueId=450)
        self.assertFalse(self.log.kiwi_confirmed)
        self.assertTrue(self.log.kiwi_rejected)
        self.phase('Lobby')
        self.queue(3270, custom=True)
        self.phase('ChampSelect')
        self.session(isCustomGame=False)
        self.assertFalse(self.log.kiwi_confirmed)

    def test_mode_veto_and_session_replacement(self):
        self.phase('ChampSelect')
        self.session(queueId=2400)
        self.assertTrue(self.log.kiwi_confirmed)
        self.emit('rcp-be-lol-champ-select| /lol-champ-select/v1/session: {invalid')
        self.assertFalse(self.log.kiwi_confirmed)
        self.session(queueId=2400)
        self.queue(mode='ARAM')
        self.session(queueId=2400)
        self.assertFalse(self.log.kiwi_confirmed)
        self.assertTrue(self.log.kiwi_rejected)

    def test_end_new_lobby_delete_and_owner_loss_clear_mode(self):
        for next_phase in ('Lobby', 'None', 'GameStart', 'InProgress', 'PostGame::EndOfGame',
                           'ChampSelect', 'Delete', 'Detach'):
            with self.subTest(next_phase=next_phase):
                self.phase('Lobby')
                self.queue()
                self.phase('ChampSelect')
                self.session(queueId=2400)
                self.assertTrue(self.log.kiwi_confirmed)
                if next_phase == 'Delete':
                    self.emit('rcp-be-lol-champ-select| Deleting champ select session.')
                elif next_phase == 'Detach':
                    self.log.poll((1, 2), (3,))
                else:
                    self.phase(next_phase)
                self.assertFalse(self.log.kiwi_confirmed)
                self.phase('ChampSelect')
                self.session()
                self.assertFalse(self.log.kiwi_confirmed)

    def test_chat_nested_fields_and_queue_id_without_mode_do_not_confirm(self):
        self.phase('ChampSelect')
        self.emit('chat| rcp-be-lol-gameflow| UpdateQueueData: {"gameMode":"KIWI"}')
        self.log._consume(b'000042.801| CHAT| rcp-be-lol-gameflow| UpdateQueueData: {"gameMode":"KIWI"}')
        self.assertFalse(self.log.kiwi_confirmed)
        self.emit('rcp-be-lol-gameflow| UpdateQueueData: {"id":2400,"nested":{"gameMode":"KIWI"}}')
        self.session()
        self.assertFalse(self.log.kiwi_confirmed)


if __name__ == '__main__':
    unittest.main()
