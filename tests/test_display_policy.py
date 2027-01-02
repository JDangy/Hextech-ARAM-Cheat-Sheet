import json
import tempfile
import unittest
from pathlib import Path
from overlay_policy import DisplayPolicy, JsonTail, panel_scale, panel_position


class TestDisplayPriority(unittest.TestCase):
    def test_death_heartbeats_do_not_override_choices(self):
        p=DisplayPolicy()
        p.update_state({'state':'in_game','heroId':901,'t':300},100)
        p.advice({'hero':'斯莫德','winrate':{'rows':[]}},100)
        for second in range(1,30):
            p.update_state({'state':'death','heroId':901,'t':300+second,'respawn':30-second},100+second)
            self.assertEqual(p.choose(100+second),'pick')

    def test_death_stays_quiet_before_and_after_live_choice(self):
        p=DisplayPolicy()
        p.update_state({'state':'death'},100)
        self.assertIsNone(p.choose(100))
        p.advice({'winrate':{'rows':[]}},101)
        self.assertEqual(p.choose(101),'pick')
        p.advice({'event':'close'},102)
        self.assertEqual(p.choose(102.5),'pick')
        self.assertIsNone(p.choose(103.1))
        self.assertEqual(p.state['state'], 'death')
        p.update_state({'state':'in_game'},104)
        self.assertIsNone(p.choose(104))

    def test_reroll_then_old_close_is_cancelled(self):
        p=DisplayPolicy()
        p.advice({'winrate':{'rows':[1]}},1)
        p.advice({'event':'close'},2)
        p.advice({'winrate':{'rows':[2]}},2.5)
        self.assertEqual(p.choose(3.5),'pick')
        self.assertEqual(p.pick['winrate']['rows'],[2])

    def test_manual_and_focus_loss(self):
        p=DisplayPolicy();p.manual=True
        p.update_state({'state':'in_game'},1)
        self.assertEqual(p.choose(2),'strategy')
        self.assertIsNone(p.choose(2,False))
        self.assertFalse(p.manual)

    def test_stale_death_does_not_stick(self):
        p=DisplayPolicy();p.update_state({'state':'death'},1)
        self.assertIsNone(p.choose(14))

    def test_new_game_clears_previous_choice(self):
        p=DisplayPolicy();p.update_state({'state':'in_game','t':500},1)
        p.advice({'winrate':{'rows':[]}},1)
        p.update_state({'state':'champ_select','heroId':92},2)
        self.assertEqual(p.choose(2),'champ_select')
        self.assertIsNone(p.pick)

    def test_non_game_states_allow_null_game_time(self):
        p=DisplayPolicy()
        for index,state in enumerate(('offline','champ_select','champ_select','loading','waiting','in_game')):
            p.update_state({'state':state,'t':None,'heroId':901},index+1)
            p.choose(index+1)

    def test_open_window_remains_even_after_a_minute(self):
        p=DisplayPolicy();p.advice({'winrate':{'rows':[]}},1)
        for t in range(2,120,4):
            p.advice({'event':'choice_state','state':'OPEN'},t)
            p.update_state({'state':'death','respawn':20},t)
            self.assertEqual(p.choose(t),'pick')

    def test_open_before_ocr_does_not_show_death(self):
        p=DisplayPolicy();p.update_state({'state':'death'},1)
        p.advice({'event':'choice_state','state':'OPEN'},2)
        self.assertEqual(p.choose(2),'recognizing')
        p.advice({'winrate':{'rows':[]}},3)
        self.assertEqual(p.choose(3),'pick')

    def test_stale_choice_detector_hides_while_dead(self):
        p=DisplayPolicy();p.advice({'event':'choice_state','state':'OPEN'},1)
        p.advice({'winrate':{'rows':[]}},1)
        p.update_state({'state':'death'},14)
        self.assertIsNone(p.choose(14))

    def test_close_then_reopen_same_level(self):
        p=DisplayPolicy();p.advice({'event':'choice_state','state':'OPEN'},1)
        p.advice({'winrate':{'rows':[]}},1)
        p.advice({'event':'choice_state','state':'NONE'},2)
        p.choose(4)
        self.assertIsNone(p.pick)
        p.advice({'event':'choice_state','state':'OPEN'},5)
        self.assertEqual(p.choose(5),'recognizing')


class TestObservedChoices(unittest.TestCase):
    @staticmethod
    def page(t, offer, slots, kind=None, state='OPEN'):
        return dict(event='choice_observation', state=state, t=t, offerId=offer,
                    visible_slots=slots, choiceKind=kind)

    @staticmethod
    def stats(t, offer, slots):
        return dict(offerId=offer, capturedAt=t, heroId=904, slots=slots, candidates=[])

    def test_unstable_multi_slot_refresh_never_admits_intermediate_hands(self):
        p = DisplayPolicy()
        slots = [['旧甲'], ['旧乙'], ['旧丙']]
        def evidence(stamp, values, ids):
            p.observe_choice(self.page(stamp, 'round', values))
            return p.recommendation_visit.observe(
                1, 904, self.stats(stamp, 'round', values),
                [{'id': value, 'tier': 'gold'} for value in ids], p.window_slots,
                evidence_time=p.window_at, evidence_complete=p.choice_evidence_complete)
        self.assertIsNone(evidence(10., slots, (1,2,3)))
        # Re-running the UI loop without a newer detector observation is not evidence.
        for _ in range(3):
            self.assertIsNone(p.recommendation_visit.observe(
                1,904,self.stats(10.,'round',slots),
                [{'id': i,'tier':'gold'} for i in (1,2,3)], slots,
                evidence_time=10.,evidence_complete=True))
        self.assertEqual(evidence(11., slots, (1,2,3)), 1)
        self.assertIsNone(evidence(12., [['新甲'],['旧乙'],['旧丙']], (4,2,3)))
        self.assertIsNone(evidence(12.6, [['新甲'],['新乙'],['旧丙']], (4,5,3)))
        final = [['新甲'],['新乙'],['新丙']]
        self.assertIsNone(evidence(13.3, final, (4,5,6)))
        self.assertIsNone(evidence(14.1, final, (4,5,6)))
        self.assertEqual(evidence(14.3, final, (4,5,6)), 2)
        self.assertEqual(evidence(14.4, final, (4,5,6)), 2)

    def test_pending_hand_short_missing_title_pauses_but_does_not_starve(self):
        p = DisplayPolicy()
        slots = [['甲'],['乙'],['丙']]
        rows = [{'id': i,'tier':'prismatic'} for i in (1,2,3)]
        def full(stamp):
            p.observe_choice(self.page(stamp, 'round', slots))
            return p.recommendation_visit.observe(1,904,self.stats(stamp,'round',slots),rows,p.window_slots,
                evidence_time=p.window_at,evidence_complete=p.choice_evidence_complete)
        self.assertIsNone(full(10.))
        p.observe_choice(self.page(10.4,'round',[[],slots[1],slots[2]]))
        self.assertIsNone(full(10.5))
        p.observe_choice(self.page(10.7,'round',[[],slots[1],slots[2]]))
        self.assertIsNone(full(10.8))
        self.assertIsNone(full(11.0))
        self.assertEqual(full(11.2),1)
        # Already accepted hand stays accepted through the ordinary OCR grace.
        p.observe_choice(self.page(11.3,'round',[[],slots[1],slots[2]]))
        self.assertEqual(full(11.4),1)

    def test_pending_gap_close_conflict_and_user_focus_require_fresh_evidence(self):
        p = DisplayPolicy(); slots = [['甲'],['乙'],['丙']]
        rows = [{'id': i,'tier':'gold'} for i in (1,2,3)]
        def full(stamp):
            p.observe_choice(self.page(stamp,'round',slots))
            return p.recommendation_visit.observe(1,904,self.stats(stamp,'round',slots),rows,p.window_slots,
                evidence_time=p.window_at,evidence_complete=p.choice_evidence_complete)
        self.assertIsNone(full(10.))
        p.observe_choice(self.page(10.1,'round',[[],slots[1],slots[2]]))
        self.assertIsNone(full(10.8))  # gap exceeded grace
        p.recommendation_visit.cancel_pending()  # Tab or lost foreground
        self.assertIsNone(full(12.))
        p.observe_choice(self.page(12.1,'round',[['别的'],slots[1],slots[2]]))
        self.assertIsNone(full(13.))
        p.observe_choice(self.page(13.1,'round',[[],[],[]]))
        self.assertIsNone(full(14.))
        self.assertEqual(full(15.),1)

    def test_first_evidence_after_tab_or_focus_loss_cannot_be_old_ocr(self):
        p = DisplayPolicy(); slots = [['甲'],['乙'],['丙']]
        rows = [{'id': i,'tier':'gold'} for i in (1,2,3)]
        def observe():
            return p.recommendation_visit.observe(1,904,self.stats(p.window_at,'round',slots),rows,p.window_slots,
                evidence_time=p.window_at,evidence_complete=p.choice_evidence_complete)
        p.observe_choice(self.page(10.,'round',slots))
        self.assertIsNone(observe())
        p.recommendation_visit.block_pending_until_new_observation(11.)
        self.assertIsNone(observe())  # the pre-Tab frame cannot start a new window
        p.observe_choice(self.page(11.1,'round',slots))
        self.assertIsNone(observe())
        p.observe_choice(self.page(11.2,'round',slots))
        self.assertIsNone(observe())
        p.observe_choice(self.page(12.1,'round',slots))
        self.assertEqual(observe(),1)

    def test_detector_silence_cannot_count_as_stability(self):
        p = DisplayPolicy(); slots = [['甲'],['乙'],['丙']]
        rows = [{'id':i,'tier':'gold'} for i in (1,2,3)]
        def full(stamp):
            p.observe_choice(self.page(stamp,'round',slots))
            return p.recommendation_visit.observe(1,904,self.stats(stamp,'round',slots),rows,p.window_slots,
                evidence_time=p.window_at,evidence_complete=p.choice_evidence_complete)
        self.assertIsNone(full(10.))
        self.assertIsNone(full(14.))  # stale first observation is not four seconds of evidence
        self.assertEqual(full(15.),1)

    def test_generation_diagnostic_logs_once_and_reports_changed_card(self):
        messages=[]; p=DisplayPolicy(log=messages.append)
        first=[['甲'],['乙'],['丙']]; changed=[['甲'],['丁'],['丙']]
        def show(stamp, slots, ids):
            p.observe_choice(self.page(stamp,'round',slots))
            return p.recommendation_visit.observe(1,904,self.stats(stamp,'round',slots),
                [{'id': i,'tier':'gold'} for i in ids],p.window_slots,
                evidence_time=p.window_at,evidence_complete=p.choice_evidence_complete)
        self.assertIsNone(show(10.,first,(1,2,3)))
        self.assertEqual(show(11.,first,(1,2,3)),1)
        self.assertEqual(show(11.2,first,(1,2,3)),1)
        self.assertIsNone(show(12.,changed,(1,4,3)))
        self.assertEqual(show(13.,changed,(1,4,3)),2)
        self.assertEqual(len(messages),2)
        self.assertIn('旧=((1, \'gold\'), (2, \'gold\'), (3, \'gold\'))',messages[1])
        self.assertIn('新=((1, \'gold\'), (4, \'gold\'), (3, \'gold\'))',messages[1])
        self.assertIn('变化槽位=[2]',messages[1])

    def test_same_capture_provisional_blank_does_not_starve_but_true_blank_resets(self):
        p = DisplayPolicy(); slots = [['甲'],['乙'],['丙']]
        rows = [{'id':i,'tier':'gold'} for i in (1,2,3)]
        def full(stamp):
            p.observe_choice(self.page(stamp,'round',slots))
            return p.recommendation_visit.observe(1,904,self.stats(stamp,'round',slots),rows,p.window_slots,
                evidence_time=p.window_at,evidence_complete=p.choice_evidence_complete)
        self.assertIsNone(full(10.))
        p.observe_choice(self.page(11.,'round',[[],[],[]]))
        self.assertEqual(full(11.),1)  # same underlying capture resolved immediately
        # A distinct capture after a real blank has to start a fresh candidate.
        p.recommendation_visit.retire()
        self.assertIsNone(full(12.))
        p.observe_choice(self.page(12.1,'round',[[],[],[]]))
        self.assertIsNone(full(12.2))
        self.assertEqual(full(13.2),2)

    def test_same_capture_blank_after_partial_is_not_a_new_gap(self):
        p = DisplayPolicy(); slots = [['甲'],['乙'],['丙']]
        rows = [{'id':i,'tier':'gold'} for i in (1,2,3)]
        def full(stamp):
            p.observe_choice(self.page(stamp,'round',slots))
            return p.recommendation_visit.observe(1,904,self.stats(stamp,'round',slots),rows,p.window_slots,
                evidence_time=p.window_at,evidence_complete=p.choice_evidence_complete)
        self.assertIsNone(full(10.))
        p.observe_choice(self.page(10.4,'round',[[],slots[1],slots[2]]))
        p.observe_choice(self.page(10.5,'round',[[],[],[]]))
        self.assertIsNone(full(10.5))
        self.assertEqual(full(11.1),1)  # 1.0 seconds of complete evidence, excluding the 0.1s gap

    def test_blank_cannot_be_forgiven_by_a_later_blank_and_same_frame_full(self):
        p = DisplayPolicy(); slots = [['甲'],['乙'],['丙']]
        rows = [{'id':i,'tier':'gold'} for i in (1,2,3)]
        def full(stamp):
            p.observe_choice(self.page(stamp,'round',slots))
            return p.recommendation_visit.observe(1,904,self.stats(stamp,'round',slots),rows,p.window_slots,
                evidence_time=p.window_at,evidence_complete=p.choice_evidence_complete)
        self.assertIsNone(full(10.))
        p.observe_choice(self.page(10.2,'round',[[],[],[]]))
        p.observe_choice(self.page(10.3,'round',[[],[],[]]))
        self.assertIsNone(full(10.3))
        self.assertIsNone(full(11.0))
        self.assertEqual(full(11.4),1)

    def test_multiple_missing_slots_reset_pending_in_three_and_four_card_hands(self):
        for count in (3,4):
            with self.subTest(count=count):
                p=DisplayPolicy(); slots=[[str(i)] for i in range(count)]
                rows=[{'id':i+1,'tier':'gold'} for i in range(count)]
                def full(stamp):
                    p.observe_choice(self.page(stamp,'round',slots))
                    return p.recommendation_visit.observe(1,904,self.stats(stamp,'round',slots),rows,p.window_slots,
                        evidence_time=p.window_at,evidence_complete=p.choice_evidence_complete)
                self.assertIsNone(full(10.))
                p.observe_choice(self.page(10.3,'round',[[],[]]+slots[2:]))
                self.assertIsNone(full(10.4))
                self.assertIsNone(full(11.0))
                self.assertEqual(full(11.4),1)

    def test_four_card_swap_and_tier_change_are_new_stable_generations(self):
        p = DisplayPolicy(); slots = [['甲'],['乙'],['丙'],['丁']]
        def show(stamp, names, ids, tiers):
            p.observe_choice(self.page(stamp,'round',names))
            return p.recommendation_visit.observe(1,904,self.stats(stamp,'round',names),
                [{'id':i,'tier':t} for i,t in zip(ids,tiers)],p.window_slots,
                evidence_time=p.window_at,evidence_complete=p.choice_evidence_complete)
        ids=(1,2,3,4); tiers=('gold',)*4
        self.assertIsNone(show(10.,slots,ids,tiers))
        self.assertEqual(show(11.,slots,ids,tiers),1)
        swapped=[slots[1],slots[0],slots[2],slots[3]]
        self.assertIsNone(show(12.,swapped,(2,1,3,4),tiers))
        self.assertEqual(show(13.,swapped,(2,1,3,4),tiers),2)
        higher=('silver','gold','gold','gold')
        self.assertIsNone(show(14.,swapped,(2,1,3,4),higher))
        self.assertEqual(show(15.,swapped,(2,1,3,4),higher),3)

    def test_brief_partial_ocr_keeps_confirmed_hand_but_never_hides_real_change(self):
        p = DisplayPolicy()
        names = [['珠光护手'], ['科学狂人'], ['最终形态']]
        rows = [{'id': value, 'tier': 'prismatic'} for value in (1048, 1053, 1049)]
        p.observe_choice(self.page(100., 'round', names))
        offer = self.stats(100., 'round', names)
        p.advice(offer, 100.)
        self.assertEqual(p.recommendation_visit.observe(1, 904, offer, rows, names), 1)
        # Actual failure: left OCR disappears and returns several times.
        for stamp in (100.1, 100.4, 100.7):
            self.assertFalse(p.observe_choice(self.page(stamp, 'round', [[], names[1], names[2]])))
            self.assertEqual(p.window_slots, names)
            self.assertEqual(p.choose(stamp), 'pick')
            self.assertFalse(p.observe_choice(self.page(stamp+.1, 'round', names)))
            self.assertEqual(p.recommendation_visit.observe(1, 904, offer, rows, p.window_slots), 1)
        # A contradicting title is not an OCR gap and is revoked immediately.
        self.assertTrue(p.observe_choice(self.page(101., 'round', [names[0], names[1], ['亮出你的剑']])))
        self.assertNotEqual(p.window_slots, names)

    def test_partial_and_confirmed_blank_grace_expire(self):
        def confirmed():
            p = DisplayPolicy()
            names = [['甲'], ['乙'], ['丙']]
            p.observe_choice(self.page(100., 'round', names))
            offer = self.stats(100., 'round', names)
            p.advice(offer, 100.)
            p.recommendation_visit.observe(1, 904, offer,
                                           [{'id': n, 'tier': 'gold'} for n in (1, 2, 3)], names)
            return p, names
        p, names = confirmed()
        partial = [names[0], [], names[2]]
        self.assertFalse(p.observe_choice(self.page(100.1, 'round', partial)))
        self.assertTrue(p.observe_choice(self.page(100.9, 'round', partial)))
        self.assertEqual(p.window_slots, partial)
        self.assertIsNone(p.choose(104.1))  # detector observation itself also expires
        p, names = confirmed()
        self.assertFalse(p.observe_choice(self.page(100.1, 'round', [[], [], []])))
        self.assertEqual(p.window_slots, names)
        self.assertEqual(p.choose(100.2), 'pick')
        self.assertIsNone(p.choose(100.23))  # expires even without a new detector event
        self.assertTrue(p.observe_choice(self.page(100.24, 'round', [[], [], []])))
        self.assertEqual(p.window_slots, [[], [], []])

    def test_same_capture_provisional_blank_preserves_confirmed_hand_in_four_slots(self):
        p = DisplayPolicy()
        names = [['甲'], ['乙'], ['丙'], ['丁']]
        rows = [{'id': value, 'tier': 'gold'} for value in (1, 2, 3, 4)]
        p.observe_choice(self.page(10., 'round', names))
        offer = self.stats(10., 'round', names)
        p.advice(offer, 10.)
        self.assertEqual(p.recommendation_visit.observe(1, 904, offer, rows, names), 1)
        self.assertFalse(p.observe_choice(self.page(11., 'round', [[], [], [], []])))
        self.assertFalse(p.choice_evidence_complete)
        self.assertFalse(p.observe_choice(self.page(11., 'round', names)))
        self.assertTrue(p.choice_evidence_complete)
        self.assertEqual(p.recommendation_visit.observe(1, 904, offer, rows, p.window_slots), 1)
        self.assertEqual(p.choose(11.01), 'pick')

    def test_blank_after_reroll_keeps_new_stats_without_confirming_light(self):
        from choice_results import current_offer
        p = DisplayPolicy()
        old = [['虚幻武器'], ['命运之武器'], ['尖端发明家']]
        new = old[:2] + [['缩小引擎']]
        def light(right):
            rows = [{'id': i, 'tier': 'gold'} for i in (1029, 3081, right)]
            return p.recommendation_visit.observe(
                1, 904, p.pick, rows, p.window_slots, evidence_time=p.window_at,
                evidence_complete=p.choice_evidence_complete)

        for stamp, generation in ((41.268, None), (41.552, 1)):
            p.observe_choice(self.page(stamp, 'round', old))
            p.advice(self.stats(stamp, 'round', old), stamp)
            self.assertEqual(light(1002), generation)
        p.observe_choice(self.page(41.935, 'round', old[:2] + [[]]))
        self.assertEqual(p.window_slots, old)
        p.observe_choice(self.page(42.076, 'round', new))
        p.advice(self.stats(42.076, 'round', new), 42.166)
        self.assertIsNone(light(1373))
        self.assertFalse(p.observe_choice(self.page(42.428, 'round', [[], [], []])))
        self.assertEqual(current_offer(p.pick, p.window_slots, complete=True)['slots'], new)
        self.assertFalse(p.choice_evidence_complete)
        self.assertIsNone(light(1373))
        self.assertEqual(p.recommendation_visit.generation, 1)
        self.assertEqual(p.choose(42.503), 'pick')
        self.assertIsNone(p.choose(42.549))
        p.observe_choice(dict(self.page(43.288, 'round', [], state='NONE'), confirmedClose=True))
        self.assertIsNone(p.pick)

    def test_reroll_gap_never_restores_a_conflicting_light_or_unresolved_stats(self):
        old = [['甲'], ['乙'], ['丙'], ['丁']]
        new = old[:3] + [['新卡']]
        for has_stats, gap in ((False, [[], [], [], []]), (True, [[], *old[1:]])):
            p = DisplayPolicy()
            p.observe_choice(self.page(10., 'round', old))
            p.advice(self.stats(10., 'round', old), 10.)
            p.recommendation_visit.observe(1, 904, p.pick,
                [{'id': i, 'tier': 'gold'} for i in (1, 2, 3, 4)], old)
            p.observe_choice(self.page(11., 'round', new))
            if has_stats:
                p.advice(self.stats(11., 'round', new), 11.)
            self.assertTrue(p.observe_choice(self.page(11.1, 'round', gap)))
            self.assertEqual(p.window_slots, gap)

    def test_blank_grace_never_masks_a_changed_title_or_new_page(self):
        def confirmed():
            p = DisplayPolicy()
            names = [['甲'], ['乙'], ['丙']]
            p.observe_choice(self.page(10., 'round', names))
            offer = self.stats(10., 'round', names)
            p.advice(offer, 10.)
            p.recommendation_visit.observe(1, 904, offer,
                [{'id': i, 'tier': 'gold'} for i in (1, 2, 3)], names)
            return p, names
        p, names = confirmed()
        self.assertFalse(p.observe_choice(self.page(11., 'round', [[], [], []])))
        changed = [names[0], ['新卡'], names[2]]
        self.assertTrue(p.observe_choice(self.page(11.01, 'round', changed)))
        self.assertEqual(p.window_slots, changed)
        p, names = confirmed()
        self.assertFalse(p.observe_choice(self.page(11., 'round', [[], [], []])))
        self.assertTrue(p.observe_choice(self.page(11.01, 'new-round', [[], [], []])))
        self.assertIsNone(p.pick)

    def test_quick_close_and_same_size_fragment_never_revives_previous_page(self):
        p = DisplayPolicy()
        old = [['注魔'], ['扇巴掌'], ['孤勇者']]
        p.observe_choice(self.page(1, 'old', old))
        result = self.stats(1, 'old', old)
        p.advice(result, 1.05)
        self.assertEqual(p.choose(1.05), 'pick')
        self.assertTrue(p.observe_choice(self.page(2, 'old', [[], [], []], state='NONE')))
        self.assertIsNone(p.pick)
        p.advice({'event': 'close'}, 2.001)
        p.observe_choice(self.page(2.301, 'new', [[], [], []]))
        p.advice(result, 2.4)
        self.assertEqual(p.choose(2.4), 'recognizing')
        self.assertIsNone(p.pick)
        shards = [['力量碎片'], ['迅捷碎片'], ['坚不可摧碎片']]
        p.observe_choice(self.page(2.5, 'shards', shards, 'stat_shard'))
        p.advice(self.stats(2.5, 'shards', shards), 2.6)
        self.assertEqual(p.choice_kind, 'stat_shard')
        self.assertIsNone(p.pick)

    def test_occlusion_only_retires_affected_slot(self):
        from choice_results import current_offer
        p = DisplayPolicy()
        names = [['甲'], ['乙'], ['丙']]
        p.observe_choice(self.page(1, 'page', names))
        p.advice(self.stats(1, 'page', names), 1.01)
        self.assertTrue(p.observe_choice(self.page(2, 'page', [['甲'], [], ['丙']])))
        partial = current_offer(p.pick, p.window_slots, complete=True)
        self.assertEqual(partial['slots'], [['甲'], [], ['丙']])
        self.assertFalse(partial['choiceComplete'])
        p.observe_choice(self.page(2.1, 'page', [['甲'], ['丁'], ['丙']]))
        self.assertEqual(current_offer(p.pick, p.window_slots, complete=True)['slots'], [['甲'], [], ['丙']])
        p.advice(self.stats(2.1, 'page', [['甲'], ['丁'], ['丙']]), 2.2)
        self.assertTrue(current_offer(p.pick, p.window_slots, complete=True)['choiceComplete'])
        p.advice(self.stats(1, 'page', names), 2.3)
        self.assertEqual(p.pick['slots'][1], ['丁'])
        self.assertIsNone(p.choose(6))

    def test_detector_gap_preserves_only_the_previous_confirmed_hand(self):
        p = DisplayPolicy()
        names = [['甲'], ['乙'], ['丙']]
        rows = [{'id': value, 'tier': 'gold'} for value in (1, 2, 3)]
        p.observe_choice(self.page(100., 'page', names))
        offer = self.stats(100., 'page', names)
        p.advice(offer, 100.)
        self.assertFalse(p.choice_detection_gap)
        self.assertEqual(p.recommendation_visit.observe(1, 904, offer, rows, names), 1)

        self.assertFalse(p.observe_choice(self.page(100.1, 'page', [['甲'], [], ['丙']])))
        self.assertEqual(p.window_slots, names)
        self.assertFalse(p.choice_detection_gap)
        self.assertFalse(p.observe_choice(self.page(100.2, 'page', names)))
        self.assertFalse(p.choice_detection_gap)
        self.assertEqual(p.recommendation_visit.observe(1, 904, offer, rows, names), 1)

        blank = [[], [], []]
        self.assertFalse(p.observe_choice(self.page(100.3, 'page', blank)))
        self.assertFalse(p.choice_detection_gap)
        self.assertTrue(p.observe_choice(self.page(100.4, 'page', [[], ['丁'], []])))
        self.assertFalse(p.choice_detection_gap)
        self.assertTrue(p.observe_choice(self.page(100.5, 'new-page', blank)))
        self.assertFalse(p.choice_detection_gap)

    def test_advisor_reuses_still_correct_rows_during_hover(self):
        from live_advisor import ObservedOffers
        requests = []
        def advise(request):
            requests.append(request)
            return dict(heroId=904, candidates=[])
        advisor = ObservedOffers(advise)
        def read(t, names, kind=None):
            row = self.page(t, 'page', names, kind)
            row['gt'] = 99
            return advisor.feed(row)
        names = [['甲'], ['乙'], ['丙']]
        self.assertEqual(read(1, [['甲'], [], []])['slots'], [['甲'], [], []])
        self.assertEqual(read(2, names)['offerId'], 'page')
        self.assertIsNone(read(3, [['甲'], [], ['丙']]))
        self.assertIsNone(read(4, names))
        self.assertIsNone(read(5, [['力量碎片'], [], []], 'stat_shard'))
        self.assertEqual(len(requests), 2)


class TestBackgroundChoice(unittest.TestCase):
    def test_holds_only_a_confirmed_choice_under_fresh_match_state(self):
        policy = DisplayPolicy()
        policy.update_state({'state': 'in_game', 'heroId': 19}, 100)
        policy.observe_choice({'event': 'choice_observation', 'state': 'OPEN', 't': 100,
                               'offerId': 'round', 'visible_slots': [['甲'], ['乙'], ['丙']]})
        self.assertFalse(policy.retain_choice(100))
        policy.advice({'offerId': 'round', 'capturedAt': 100, 'winrate': {'rows': []}}, 101)
        self.assertTrue(policy.retain_choice(104))
        self.assertFalse(policy.retain_choice(113))
        policy.update_state({'state': 'in_game', 'heroId': 19}, 119)
        self.assertTrue(policy.retain_choice(119))
        self.assertFalse(policy.retain_choice(121))
        policy.observe_choice({'event': 'choice_observation', 'state': 'NONE', 't': 119})
        self.assertFalse(policy.retain_choice(119))


class TestNativePlacement(unittest.TestCase):
    def test_no_third_card_overlap_in_user_geometry(self):
        mon={'left':0,'top':0,'width':3840,'height':2160}
        scale=panel_scale(mon,(0,0,3840,2160))
        w,h=round(430*scale),round(342*scale)
        x,y=panel_position(mon,(0,0,3840,2160),'game',w,h)
        self.assertGreater(x,2980)  # user's actual third-card right edge
        self.assertLessEqual(x+w,3840)

    def test_client_uses_empty_left_space(self):
        mon={'left':0,'top':0,'width':3840,'height':2160}
        x,y=panel_position(mon,(1154,610,2690,1476),'client',600,1000)
        self.assertLessEqual(x+600,1154)

    def test_negative_monitor_and_windowed_game(self):
        mon={'left':-1920,'top':0,'width':1920,'height':1080}
        rect=(-1850,100,-550,850)
        x,y=panel_position(mon,rect,'game',250,600)
        self.assertGreaterEqual(x,-1920)
        self.assertLessEqual(x+250,rect[2])


class TestRecordTail(unittest.TestCase):
    def test_partial_line_not_lost(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'events.jsonl';p.write_bytes(b'')
            tail=JsonTail(p)
            p.write_bytes(b'{"state":"death"')
            self.assertEqual(tail.read(),[])
            with p.open('ab') as f:f.write(b'}\n')
            self.assertEqual(tail.read(),[{'state':'death'}])
            self.assertEqual(tail.read(),[])


if __name__=='__main__':unittest.main()
