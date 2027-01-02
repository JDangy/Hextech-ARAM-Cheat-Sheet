"""Offline checks for early reads and reuse across native offers."""
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

if not any(Path(entry).name == 'vision' for entry in sys.path if entry):
    sys.path.insert(0, str(Path(__file__).parent / 'src'))
import live_advisor as advisor


class MatchWarmupTests(unittest.TestCase):
    def setUp(self):
        self.children = []
        self.rev = ('batch1', 'reference1')
        self.worker = advisor.OfferWorker()
        self.addCleanup(self.worker.close)
        with patch.object(advisor, 'open', return_value=io.StringIO(
                '{"heroes":[{"id":901,"name":"斯莫德","alias":"Smolder"}]}')):
            self.match = advisor.MatchAdvisor(self.worker, advisor.make_advise_fn(self.worker))
        self.start(patch.object(advisor, 'stats_revision', side_effect=lambda: self.rev))
        self.start(patch.object(advisor.subprocess, 'Popen', side_effect=self.spawn))
        self.budget = self.start(patch.object(advisor.HEAVY_WORK, 'allow', return_value=True))
        self.live = self.start(patch.object(advisor, 'fetch_live', return_value={
            'activePlayer': {'riotId': 'local'}, 'allPlayers':[{'riotId':'local','championName':'斯莫德'}]}))
        self.ready = dict(event='game_ready', gameMode='KIWI', champion='Smolder', gt=0, t=0.)
        self.cards = dict(event='choice_observation', state='OPEN', offerId='hand1',
                          gameMode='KIWI', champion='Smolder', gt=19, t=19., lv=3,
                          visible_slots=[['珠光护手'], ['最万用的瞄准镜'], ['玻璃大炮']])

    def start(self, mock_patch):
        self.addCleanup(mock_patch.stop)
        return mock_patch.start()

    def spawn(self, *args, **kwargs):
        proc = Mock(stdin=io.BytesIO(), stdout=io.BytesIO(b'{"candidates":[]}\n'*6))
        proc.poll.return_value = None
        self.children.append(proc)
        return proc

    def test_loading_and_different_offers_share_tables_only(self):
        self.assertIsNone(self.match.observe(self.ready, 0))
        child, = self.children
        self.assertEqual(child.stdin.getvalue(), b'')
        self.live.assert_not_called()
        first = self.match.observe(self.cards, 19)
        self.assertEqual(first['heroId'], 901)
        self.assertIsNone(self.match.observe(self.cards, 20))
        self.match.observe(dict(self.cards, state='NONE'), 21)
        for i in range(25, 205, 5):
            self.match.observe({'gameMode':'KIWI', 'm':'idle'}, i)
            self.match.idle(i + 1)
        second = self.match.observe(dict(self.cards, offerId='hand2', gt=205,
                                         visible_slots=self.cards['visible_slots'][::-1]), 205)
        self.assertEqual(second['offerId'], 'hand2')
        self.assertEqual(len(self.children), 1)
        self.assertEqual(self.live.call_count, 2)
        payloads = list(map(json.loads, child.stdin.getvalue().splitlines()))
        self.assertEqual(payloads[1]['slots'], payloads[0]['slots'][::-1])
        self.match.end()
        child.kill.assert_called_once()
        self.assertIsNone(self.worker.process)
        self.assertIsNone(self.match.offers.last)

    def test_early_rail_works_without_ready_and_revision_or_champion_invalidates(self):
        self.assertIsNone(self.match.observe(dict(self.cards,visible_slots=[[],[],[]]), 18))
        self.match.observe(self.cards, 19)
        self.assertEqual(len(self.children), 1)
        self.rev = ('batch2', 'reference1')
        self.match.observe(self.cards, 20)
        self.rev = ('batch2', 'reference2')
        self.match.observe(self.cards, 21)
        self.match.observe(dict(self.cards,champion='Annie'), 22)
        self.assertEqual(len(self.children), 4)
        self.assertTrue(all(c.stdin.closed for c in self.children[:-1]))

    def test_silence_pressure_mode_replay_and_restart(self):
        self.match.observe(self.ready, 0, replay=True)
        self.match.observe(dict(self.ready, gameMode='CLASSIC'), 1)
        self.budget.return_value = False
        self.match.observe(self.ready, 2)
        self.assertFalse(self.children)
        self.budget.return_value = True
        self.match.observe(self.ready, 4)
        self.match.idle(4 + self.match.SILENCE_LIMIT)
        self.assertIsNone(self.worker.process)
        self.match.observe(self.cards, 90)
        self.budget.return_value = False
        self.match.idle(91)
        self.assertIsNone(self.worker.process)
        self.budget.return_value = True
        self.match.observe(self.ready, 100)
        self.match.observe(self.cards, 119)
        self.assertEqual(self.live.call_count, 2)

    def test_failed_preparation_does_not_publish_or_lose_first_offer(self):
        with patch.object(self.worker, 'prepare', side_effect=OSError('unavailable')):
            self.assertIsNone(self.match.observe(self.ready, 0))
        self.assertEqual(self.match.observe(self.cards, 19)['heroId'], 901)


class PreviewFocusTests(unittest.TestCase):
    def test_preview_never_reads_while_unfocused_or_after_deadline(self):
        import overlay
        dock = object.__new__(overlay.Shower)
        dock.draft_initial = Mock()
        dock.draft_panel = Mock(desired=True)
        draft = dict(initialPreview=True, initialSelectionPending=True,
                     readInitialTitles=True, initialPreviewUntil=10.)
        with patch.object(overlay.time,'time',return_value=10.):
            dock.refresh_initial_draft(None, (1, (), 'client'), draft, 10., True)
        dock.refresh_initial_draft(None, (1, (), 'client'), draft, 2., False)
        dock.draft_initial.find.assert_not_called()
        self.assertEqual(dock.draft_initial.reset.call_count, 2)
        self.assertEqual(dock.draft_panel.hide.call_count, 2)
        dock.draft_event = {'draft': draft}
        with patch.object(dock,'hide_draft') as hide:
            self.assertFalse(dock.refresh_retained_draft(dock.draft_event))
            hide.assert_called_once()


if __name__ == '__main__':
    unittest.main()
