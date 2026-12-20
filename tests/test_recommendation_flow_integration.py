"""Headless flow checks spanning OCR observations, recommendations and playback admission.

These tests replace windows and audio output with mocks; no screen capture, GPU,
game process or hardware audio is used.
"""
import sys
import ast
import importlib.util
import time
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

# Release verification prepends the candidate EXE's own vision directory.
# Do not shadow it with workspace source or the test would validate the wrong build.
if not any(Path(entry).name == 'vision' for entry in sys.path if entry):
    sys.path.insert(0, str(Path(__file__).parent / 'standalone-build/payload/mvp/vision'))
    sys.path.insert(0, str(Path(__file__).parent / 'src'))
from choice_glow_hud import ChoiceLights, recommendations
from choice_square_light import DEFAULT_STYLE
from overlay_policy import DisplayPolicy


class Flow(unittest.TestCase):
    def setUp(self):
        self.log = []
        self.policy = DisplayPolicy(self.log.append)
        self.lights = ChoiceLights(self.log.append)
        self.lights.slots = [Mock() for _ in range(4)]
        for light in self.lights.slots:
            light.show.return_value = True
            light.playing = True
            light.began = 0.
        self.clock = patch('choice_glow_hud.time.monotonic', return_value=10.)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.player = patch.object(self.lights.audio, 'play')
        self.sound = self.player.start()
        self.addCleanup(self.player.stop)
        self.routes = ()

    def step(self, stamp, ids, *, winner=None, routes=(), follow=None, follow_rev=0,
             offer_id='round', evidence=True):
        slots = [[str(i)] if i is not None else [] for i in ids]
        self.policy.observe_choice(dict(event='choice_observation', state='OPEN', t=stamp,
            offerId=offer_id, visible_slots=slots, choiceKind=None))
        rows = [dict(id=i, tier='gold', usable=True, low=False, currentSnapshot=True,
                     measured=True, games=10000, wr=.55 if i == winner else .50,
                     choiceContext={'kind':'augment','rankScope':'tier'}) for i in ids]
        offer = dict(heroId=904, offerId=offer_id, slots=slots,
                     choiceContext={'kind':'augment','rankScope':'per-candidate-tier'},
                     winrate={'bestIds':[] if winner is None else [winner],
                              'choiceContext':{'rankScope':'per-candidate-tier'}})
        visit = self.policy.recommendation_visit.observe(1,904,offer,rows,self.policy.window_slots,
            evidence_time=self.policy.window_at, evidence_complete=self.policy.choice_evidence_complete)
        if visit is None:
            self.lights.hide()
            return None
        cards = tuple(SimpleNamespace(routes=routes[i]) if i < len(routes) and routes[i] else None
                      for i in range(len(ids)))
        with patch('choice_glow_hud.match_offer', return_value=((),cards)):
            selected = recommendations(offer, rows, self.policy.window_slots, follow, style=DEFAULT_STYLE)
        self.lights.show(SimpleNamespace(), {'frames':[() for _ in ids]}, selected,
                         (visit,follow_rev), rows, True, style=DEFAULT_STYLE)
        return visit

    def sounds(self):
        return [call.args[0].name for call in self.sound.call_args_list]

    def test_opening_requires_distinct_complete_title_observations(self):
        self.assertIsNone(self.step(1., [1,2,3], winner=2))
        self.assertIsNone(self.step(1., [1,2,3], winner=2))
        self.assertIsNone(self.step(1.08, [1,2,3], winner=2))
        self.assertEqual(self.step(1.16, [1,2,3], winner=2), 1)
        self.assertEqual(self.sounds(), ['stage.wav'])
        self.assertIsNone(self.step(1.24, [1,4,3], winner=4))
        self.assertIsNone(self.step(1.40, [1,4,3], winner=4))
        self.assertEqual(self.sounds(), ['stage.wav'])
        self.assertEqual(self.step(2.2, [1,4,3], winner=4), 2)

    def test_unreadable_or_changed_card_never_completes_old_opening(self):
        self.assertIsNone(self.step(10., [1,2,3,4], winner=2))
        self.assertIsNone(self.step(10.16, [1,None,3,4], winner=2))
        self.assertIsNone(self.step(10.24, [1,7,3,4], winner=7))
        self.assertIsNone(self.step(10.32, [1,7,3,4], winner=7))
        self.assertEqual(self.sounds(), [])
        self.assertEqual(self.step(10.40, [1,7,3,4], winner=7), 1)
        self.assertEqual(self.sounds(), ['stage.wav'])

    def test_late_stats_use_captures_only_when_fresh_and_uninterrupted(self):
        for t in (1., 1.16):
            self.policy.observe_choice(dict(event='choice_observation',state='OPEN',
                offerId='round',t=t,visible_slots=[['1'],['2'],['3']]))
        self.assertEqual(self.step(1.16,[1,2,3],winner=1),1)
        self.policy.recommendation_visit.retire()
        self.assertIsNone(self.step(2.,[4,5,6],winner=5))
        self.assertIsNone(self.step(6.,[4,5,6],winner=5))
        self.policy.recommendation_visit.block_pending_until_new_observation(6.05)
        self.assertIsNone(self.step(6.16,[4,5,6],winner=5))
        self.assertEqual(self.step(6.32,[4,5,6],winner=5),2)
        self.assertEqual(self.sounds(), ['stage.wav','stage.wav'])

    def test_scanner_extra_observation_is_once_and_requires_complete_names(self):
        from scan_flow import ChoiceObservation
        scan=ChoiceObservation()
        titles=['A','B','C']
        self.assertTrue(scan.emit(1.,[None,None,None]))
        self.assertIsNone(scan.emit(1.16,[None,None,None]))
        self.assertTrue(scan.emit(1.24,titles))
        self.assertIsNone(scan.emit(1.32,titles))
        self.assertTrue(scan.emit(1.4,titles))
        self.assertIsNone(scan.emit(1.56,titles))
        self.assertIsNone(scan.emit(2.32,titles))
        self.assertTrue(scan.emit(2.4,titles))

    def test_single_reroll_forwards_one_extra_read_without_moving_the_heartbeat(self):
        from scan_flow import ChoiceObservation
        scan = ChoiceObservation()
        for t in (1., 1.16):
            self.assertTrue(scan.emit(t, ['1','2','3']))
        self.assertTrue(scan.emit(2., ['1',None,'3']))
        self.assertIsNone(scan.emit(2.3, ['1',None,'3']))
        self.assertTrue(scan.emit(2.4, ['1','4','3']))
        self.assertIsNone(scan.emit(2.56, ['1','4','3']))
        self.assertTrue(scan.emit(2.64, ['1','4','3']))
        self.assertIsNone(scan.emit(2.90, ['1','4','3']))
        self.assertTrue(scan.emit(3.4, ['1','4','3']))
        self.assertTrue(scan.emit(4., ['1','2','3'], 'stat_shard'))
        self.assertTrue(scan.emit(4.1, ['1','2','4'], 'stat_shard'))
        self.assertIsNone(scan.emit(4.5, ['1','2','4'], 'stat_shard'))

    def test_late_footer_uses_two_existing_reroll_reads_but_never_one_twice(self):
        self.assertIsNone(self.step(1.,[1,2,3,4],winner=2))
        self.assertEqual(self.step(1.16,[1,2,3,4],winner=2),1)
        for t in (2., 2.24):
            self.policy.observe_choice(dict(event='choice_observation',state='OPEN',
                offerId='round',t=t,visible_slots=[['1'],['5'],['3'],['4']]))
        self.assertEqual(self.step(2.24,[1,5,3,4],winner=5),2)
        self.assertIsNone(self.step(3.,[1,6,3,4],winner=6))
        self.assertIsNone(self.step(3.,[1,6,3,4],winner=6))
        self.assertIsNone(self.step(3.16,[1,6,3,4],winner=6))
        self.assertEqual(self.step(3.20,[1,6,3,4],winner=6),3)
        self.assertEqual(self.sounds(), ['stage.wav']*3)

    def test_fast_reroll_revoked_on_obstruction_tab_and_contradiction(self):
        self.assertIsNone(self.step(1.,[1,2,3],winner=1))
        self.assertEqual(self.step(1.16,[1,2,3],winner=1),1)
        self.assertIsNone(self.step(2.,[4,2,3],winner=4))
        self.assertIsNone(self.step(2.1,[None,2,3],winner=4))
        self.assertIsNone(self.step(2.25,[4,2,3],winner=4))
        self.assertIsNone(self.step(3.,[5,2,3],winner=5))
        self.policy.recommendation_visit.block_pending_until_new_observation(3.1)
        self.assertIsNone(self.step(3.25,[5,2,3],winner=5))
        self.assertIsNone(self.step(3.35,[6,2,3],winner=6))
        self.assertIsNone(self.step(3.45,[6,2,3],winner=6))
        self.assertEqual(self.step(3.60,[6,2,3],winner=6),2)
        self.assertEqual(self.sounds(), ['stage.wav']*2)

    def test_reopen_same_hand_consumes_only_one_entry_but_rechecks_cards(self):
        hand = [3071, 3131, 1103]
        routes = ((), ((4, True),), ())
        self.assertIsNone(self.step(1., hand, routes=routes))
        self.assertEqual(self.step(2., hand, routes=routes), 1)
        for i, gap in enumerate((1.593, 1.573, 1.686)):
            at = 13. + 4*i
            self.policy.observe_choice(dict(event='choice_observation', state='NONE',
                                            t=at, confirmedClose=True))
            self.lights.hide()
            self.assertIsNone(self.policy.pick)
            self.assertIsNone(self.policy.recommendation_visit.signature)
            self.assertFalse(self.lights.entry_items)
            self.assertIsNone(self.step(at+gap, hand, routes=routes, offer_id=i+1))
            self.assertEqual(self.step(at+gap+1., hand, routes=routes, offer_id=i+1), 1)
            self.assertFalse(self.lights.slots[1].show.call_args.kwargs['allow_entry'])
            self.assertEqual(self.sounds(), ['acquire.wav'])
        changed = [2043, 3131, 2010]
        self.assertIsNone(self.step(26., changed, routes=routes, winner=3131))
        self.assertEqual(self.step(27., changed, routes=routes, winner=3131), 2)
        self.assertEqual(self.sounds(), ['acquire.wav', 'skill.wav'])

    def test_close_does_not_mute_next_round_or_reordered_four_cards(self):
        hand = [1, 2, 3, 4]
        for n, (start, cards) in enumerate(((1., hand), (6.01, hand),
                                           (9., [1, 3, 2, 4]), (12., [1, 3, 2, 4])), 1):
            if n == 4:
                self.policy.advice(dict(event='game_end'), start-.1)
            self.assertIsNone(self.step(start, cards, winner=2, offer_id=n))
            self.assertEqual(self.step(start+1., cards, winner=2, offer_id=n), n)
            self.policy.observe_choice(dict(event='choice_observation', state='NONE',
                                            t=start+2., confirmedClose=True))
            self.lights.hide()
        self.assertEqual(self.sounds(), ['stage.wav'] * 4)

    def test_new_hand_waits_for_complete_observations_then_plays_each_signal_once(self):
        routes = ((), ((4,True),), ())
        self.assertIsNone(self.step(1., [1,2,3], winner=1, routes=routes))
        self.assertEqual(self.sounds(), [])
        self.assertEqual(self.step(2., [1,2,3], winner=1, routes=routes),1)
        self.assertEqual(self.sounds(), ['stage.wav','acquire.wav'])
        self.assertEqual(self.step(2.2, [1,2,3], winner=1, routes=routes),1)
        self.assertEqual(self.sounds(), ['stage.wav','acquire.wav'])
        self.lights.hide()  # Tab or loss of focus after playback
        self.assertEqual(self.step(3., [1,2,3], winner=1, routes=routes),1)
        self.assertEqual(self.sounds(), ['stage.wav','acquire.wav'])

    def test_rolling_three_slot_refresh_does_not_play_intermediate_combinations(self):
        self.assertIsNone(self.step(1., [1,2,3], winner=2))
        self.assertEqual(self.step(2., [1,2,3], winner=2),1)
        self.assertEqual(self.sounds(), ['stage.wav'])
        for stamp, ids in ((3.,[4,2,3]),(3.5,[4,5,3]),(4.2,[4,5,6]),(5.,[4,5,6])):
            self.assertIsNone(self.step(stamp,ids,winner=5))
        self.assertEqual(self.sounds(), ['stage.wav'])
        self.assertEqual(self.step(5.2,[4,5,6],winner=5),2)
        self.assertEqual(self.sounds(), ['stage.wav','stage.wav'])

    def test_scanner_never_accelerates_whole_hand_refresh_or_a_burst(self):
        from scan_flow import ChoiceObservation
        scan = ChoiceObservation()
        admissions = []
        for ms in range(1000,5800,80):
            hand = ([1,2,3] if ms<3000 else [4,2,3] if ms<3500
                    else [4,5,3] if ms<4200 else [4,5,6])
            event = scan.emit(ms/1000, list(map(str,hand)))
            if event and self.step(event['t'],hand,winner=hand[1]) is not None:
                admissions.append(hand)
        self.assertEqual(self.sounds(), ['stage.wav','stage.wav'])
        self.assertNotIn([4,2,3], admissions)
        self.assertNotIn([4,5,3], admissions)
        self.assertEqual(admissions[-1],[4,5,6])
        scan.emit(6.,['4',None,'6'])
        scan.emit(6.1,['4','7','6'])
        scan.emit(6.17,[None,'7','6'])
        scan.emit(6.25,['8','7','6'])
        self.assertIsNone(scan.emit(6.50,['8','7','6']))
        self.assertTrue(scan.emit(7.25,['8','7','6']))

    def test_same_card_double_match_uses_one_skill_sound(self):
        routes = ((), ((4,True),), ())
        self.assertIsNone(self.step(1.,[1,2,3],winner=2,routes=routes))
        self.assertEqual(self.step(2.,[1,2,3],winner=2,routes=routes),1)
        self.assertEqual(self.sounds(),['skill.wav'])

    def test_four_card_swap_restarts_only_after_new_order_is_stable(self):
        self.assertIsNone(self.step(1.,[1,2,3,4],winner=2))
        self.assertEqual(self.step(2.,[1,2,3,4],winner=2),1)
        self.assertEqual(self.sounds(),['stage.wav'])
        self.assertIsNone(self.step(3.,[1,4,3,2],winner=2))
        self.assertIsNone(self.step(3.5,[1,4,3,2],winner=2))
        self.assertEqual(self.sounds(),['stage.wav'])
        self.assertEqual(self.step(4.,[1,4,3,2],winner=2),2)
        self.assertEqual(self.sounds(),['stage.wav','stage.wav'])
        self.assertEqual(self.lights.slots[3].show.call_args.args[2][:2],(3,2))

    def test_follow_change_replays_only_new_core_on_confirmed_hand(self):
        routes = (((4,True),), ((5,True),), ())
        self.assertIsNone(self.step(1.,[1,2,3],winner=3,routes=routes,follow=4))
        self.assertEqual(self.step(2.,[1,2,3],winner=3,routes=routes,follow=4),1)
        self.assertEqual(self.sounds(),['acquire.wav','stage.wav'])
        self.assertEqual(self.step(3.,[1,2,3],winner=3,routes=routes,follow=5,follow_rev=1),1)
        self.assertEqual(self.sounds(),['acquire.wav','stage.wav','acquire.wav'])

    def test_statistics_backfill_after_core_does_not_restart_accepted_hand(self):
        routes = ((), ((4,True),), ())
        self.assertIsNone(self.step(1.,[1,2,3],routes=routes))
        self.assertEqual(self.step(2.,[1,2,3],routes=routes),1)
        self.assertEqual(self.sounds(),['acquire.wav'])
        self.assertEqual(self.step(2.5,[1,2,3],winner=1,routes=routes),1)
        self.assertEqual(self.sounds(),['acquire.wav'])

    def test_statistics_backfill_changes_core_to_double_without_replaying(self):
        routes = ((), ((4,True),), ())
        self.assertIsNone(self.step(1.,[1,2,3],routes=routes))
        self.assertEqual(self.step(2.,[1,2,3],routes=routes),1)
        self.assertEqual(self.sounds(),['acquire.wav'])
        self.assertEqual(self.step(2.5,[1,2,3],winner=2,routes=routes),1)
        self.assertEqual(self.sounds(),['acquire.wav'])
        self.assertEqual(self.lights.slots[1].show.call_args.args[2],(1,2,'gold','both'))
        self.assertFalse(self.lights.slots[1].show.call_args.kwargs['allow_entry'])

    def test_new_followed_core_after_temporary_hide_enters_once(self):
        routes = (((4,True),), ((5,True),), ())
        self.assertIsNone(self.step(1.,[1,2,3],winner=3,routes=routes,follow=4))
        self.assertEqual(self.step(2.,[1,2,3],winner=3,routes=routes,follow=4),1)
        self.assertEqual(self.sounds(),['acquire.wav','stage.wav'])
        self.lights.hide()
        self.assertEqual(self.step(3.,[1,2,3],winner=3,routes=routes,follow=5,follow_rev=1),1)
        self.assertEqual(self.sounds(),['acquire.wav','stage.wav','acquire.wav'])
        self.assertEqual(self.step(3.5,[1,2,3],winner=3,routes=routes,follow=5,follow_rev=1),1)
        self.assertEqual(self.sounds(),['acquire.wav','stage.wav','acquire.wav'])

    def test_new_hand_without_initial_statistics_can_play_first_recommendation_later(self):
        self.assertIsNone(self.step(1.,[1,2,3]))
        self.assertEqual(self.step(2.,[1,2,3]),1)
        self.assertEqual(self.sounds(),[])
        self.assertEqual(self.step(2.5,[1,2,3],winner=2),1)
        self.assertEqual(self.sounds(),['stage.wav'])

    def test_same_capture_provisional_blank_does_not_hide_confirmed_hand(self):
        # Execute overlay.py's real nested batch handler rather than copying
        # its orchestration into the test; the backend remains mocked.
        source = Path(importlib.util.find_spec('overlay').origin)
        tree = ast.parse(source.read_text(encoding='utf-8'), filename=str(source))
        node = next(n for n in ast.walk(tree)
                    if isinstance(n, ast.FunctionDef) and n.name == 'sync_observations')
        scope = {}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),str(source),'exec'),scope)
        self.assertIsNone(self.step(10.,[1,2,3],winner=2))
        self.assertEqual(self.step(11.,[1,2,3],winner=2),1)
        slots = [['1'],['2'],['3']]
        def event(values):
            return dict(event='choice_observation', state='OPEN', t=12.,
                        offerId='round', visible_slots=values, choiceKind=None)
        sh = SimpleNamespace(mode='pick', choice_glow=self.lights, hide=Mock())
        scope.update(detector_tail=SimpleNamespace(read=lambda:[event([[],[],[]]),event(slots)]),
                     policy=self.policy,sh=sh,guide=SimpleNamespace(hide=Mock()),time=time)
        scope['sync_observations']()
        sh.hide.assert_not_called()

    def test_persistent_all_blank_still_hides_confirmed_hand(self):
        source = Path(importlib.util.find_spec('overlay').origin)
        tree = ast.parse(source.read_text(encoding='utf-8'), filename=str(source))
        node = next(n for n in ast.walk(tree)
                    if isinstance(n, ast.FunctionDef) and n.name == 'sync_observations')
        scope = {}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),str(source),'exec'),scope)
        self.assertIsNone(self.step(10.,[1,2,3],winner=2))
        self.assertEqual(self.step(11.,[1,2,3],winner=2),1)
        def event(stamp):
            return dict(event='choice_observation', state='OPEN', t=stamp,
                        offerId='round', visible_slots=[[],[],[]], choiceKind=None)
        sh = SimpleNamespace(mode='pick', choice_glow=self.lights, hide=Mock())
        batch = [event(12.)]
        scope.update(detector_tail=SimpleNamespace(read=lambda:batch[:]),
                     policy=self.policy,sh=sh,guide=SimpleNamespace(hide=Mock()),time=time)
        scope['sync_observations']()
        sh.hide.assert_not_called()
        batch[:] = [event(12.2)]
        scope['sync_observations']()
        self.assertEqual(sh.hide.call_count,1)


class OfferWorkerTests(unittest.TestCase):
    def test_reuse_ends_on_hero_revision_offer_and_close_even_if_titles_are_unchanged(self):
        from live_advisor import ObservedOffers
        lookup = Mock(return_value={'heroId':11})
        close = Mock()
        offers = ObservedOffers(lookup, close)
        row = dict(gt=1, lv=3, t=1., state='OPEN', champion='MasterYi',
                   offerId='round', visible_slots=[['甲'], ['乙'], ['丙']])
        self.assertTrue(offers.feed(row, ('x','y')))
        self.assertIsNone(offers.feed(row, ('x','y')))
        close.reset_mock()
        self.assertTrue(offers.feed(row, ('x','z')))
        self.assertTrue(offers.feed(dict(row, champion='Annie'), ('x','z')))
        self.assertTrue(offers.feed(dict(row, champion='Annie', offerId='next'), ('x','z')))
        self.assertIsNone(offers.feed(dict(row, state='NONE')))
        self.assertIsNone(offers.last)
        self.assertEqual(close.call_count,4)
        self.assertEqual(lookup.call_count,4)

    def test_worker_reuses_child_restarts_after_exit_and_releases_on_failure(self):
        import io
        import live_advisor as advisor
        from contextlib import closing
        children=[]
        def spawn(*args, **kwargs):
            proc = Mock()
            proc.stdin = io.BytesIO()
            proc.stdout = io.BytesIO(b'{"candidates":[]}\n'*2)
            proc.poll.return_value=None
            children.append(proc)
            return proc
        with patch.object(advisor.subprocess, 'Popen', side_effect=spawn), closing(advisor.OfferWorker()) as worker:
            self.assertTrue(worker.query(1,b'{}'))
            self.assertTrue(worker.query(1,b'{}'))
            self.assertEqual(len(children),1)
            self.assertEqual(children[0].stdin.getvalue(),b'{}\n{}\n')
            children[0].poll.return_value=1
            self.assertTrue(worker.query(1,b'{}'))
            self.assertEqual(len(children),2)
            self.assertTrue(worker.query(2,b'{}'))
            children[1].kill.assert_called_once()
            self.assertTrue(worker.query(2,b'{}'))
            self.assertIsNone(worker.query(2,b'{}'))  # EOF before a response
            children[2].kill.assert_called_once()
            self.assertIsNone(worker.process)
            self.assertTrue(worker.query(2,b'{}'))
        children[3].kill.assert_called_once()
        self.assertTrue(all(child.stdin.closed and child.stdout.closed for child in children))

    def test_worker_failure_retries_one_shot_and_does_not_cache_live_player_across_offers(self):
        import io
        import live_advisor as advisor
        live = dict(activePlayer={'riotId':'local'}, allPlayers=[dict(riotId='local', championName='安妮')])
        worker = Mock()
        worker.query.return_value = None
        req = dict(offerScope=('first','Annie',1),gt=10,lv=3,slots=[['甲'],['乙'],[]])
        with (patch.object(advisor,'open',return_value=io.StringIO('{"heroes":[{"id":1,"name":"安妮"}]}')),
              patch.object(advisor,'fetch_live',side_effect=[live,None,None]),
              patch.object(advisor.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout=b'{}')) as run):
            advise = advisor.make_advise_fn(worker)
            self.assertEqual(advise(req)['heroId'],1)
            self.assertEqual(advise(req)['heroId'],1)
            self.assertIsNone(advise(dict(req,offerScope=('second','other',1)))['heroId'])
            self.assertEqual(run.call_count,3)
            self.assertNotIn('--offer',run.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
