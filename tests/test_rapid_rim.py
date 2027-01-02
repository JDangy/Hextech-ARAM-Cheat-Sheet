"""Rapid rerolls against the real policy and the HUD branch, with no windows or clocks."""
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock
import textwrap
import unittest

import overlay_policy
from overlay_policy import DisplayPolicy

# Redacted event extracts. All offsets are ms from the named minute.
# Each hand keeps its ordered card IDs, complete detector timestamps, advice
# arrival and first text submission with ALL footers. A title is represented
# by its ID after checking that it maps one-to-one in the source observations.
# The three logs agreed on the same offer, session, recovery and hero per case.
# The log records one actual initial win entry, and all subsequent bestIds match
# that slot. Exact computed choices at subframes are a condition, NOT a log field.
CASES = [
    dict(minute="19:10", opened=51381, initial_frame=51992, winner=3131,
         final_frame=59743, blank=60283, close=61376,
         hands=[
             (None, [1029,3131,1401,3118], [51748,51915,52950,54027,55187,56276], 51786, 51874),
             (56734, [1029,3131,1353,3118], [56977], 57017, 57107),
             (57304, [1029,3131,1353,1326], [57484], 57524, 57662),
             (58408, [3129,3131,1353,1326], [58608,59075,59687], 58646, 58966),
         ]),
    dict(minute="19:42", opened=23797, initial_frame=24547, winner=1353,
         final_frame=None, blank=27726, close=28786,
         hands=[
             (None, [1401,1353,3150], [24337,24496,25580], 24370, 24451),
             (26344, [1401,1353,2143], [26518], 26548, 26645),
             (26823, [1326,1353,2143], [27094], 27120, 27210),
         ]),
]


overlay = Path(overlay_policy.__file__).with_name("overlay.py").read_text("utf-8-sig")
start = overlay.index("                selected = choices if offer_visit")
end = overlay.index("                if settings.card_hover_blue_edge and focused:",start)
shadow = compile(textwrap.dedent(overlay[start:end]), "visible-rim-branch", "exec")


class Match:
    """Fixture events are integer ms within the minute. No real time or sockets."""
    def __init__(self, case):
        self.case = case
        self.policy = DisplayPolicy()
        self.n = len(case['hands'][0][1])
        self.key = ("session",0,1,"offer",1,1,None,self.n,0,"full")
        self.item = (1,case["winner"],"gold","win")
        self.ui = NS(delivered=set(), offer_key=None, sound_visit=None, entry_items=set(),
                     show=Mock(), hide=Mock(), keep_text_above=Mock())
        self.accepted = []
        self.notice(case['opened'],[0]*self.n)
        _,ids,times,advice,_ = case['hands'][0]
        self.notice(times[0],ids)
        self.advise(advice)
        self.notice(times[1],ids)
        assert self.visit == 1 and times[1] < case['initial_frame']
        self.ui.offer_key = self.key
        self.ui.delivered = {self.item}
        self.ui.sound_visit = (self.visit,0)
        self.policy.same_rim.admit(self.policy,self.ui,self.key,self.offer,self.rows,
                                   (self.item,),self.visit,case['initial_frame']/1000)
        for t in times[2:]:
            self.notice(t,ids)

    def check(self):
        p = self.policy
        v = p.recommendation_visit
        if p.pick is None:
            return
        prev = v.generation
        self.visit = v.observe(1,1,p.pick,self.rows,p.window_slots,
                               evidence_time=p.window_at,evidence_complete=p.choice_evidence_complete)
        if prev != v.generation:
            self.accepted.append(round(p.window_at*1000))

    def notice(self,t,ids,**extra):
        event = dict(event="choice_observation", t=t/1000, state="OPEN", offerId="offer",
                     slotCount=len(ids), liveSession="session", liveRecovery=0,
                     visible_slots=[[str(i)] if i else [] for i in ids])
        self.policy.observe_choice(dict(event,**extra))
        self.ids = ids
        self.check()

    def advise(self,t):
        self.rows = [dict(id=i,tier="gold") for i in self.ids]
        self.offer = dict(heroId=1,offerId="offer",liveSession="session",liveRecovery=0,
                          capturedAt=self.policy.window_at, slots=self.policy.window_slots,
                          winrate=dict(rows=self.rows),choiceComplete=True)
        self.policy.advice(self.offer,t/1000)
        self.check()

    def pending(self):
        self.notice(26344,[1401,1353,0])
        self.notice(26518,[1401,1353,2143])
        self.advise(26548)

    def draw(self,t=26645,**override):
        assert self.visit is None
        prior = vars(self.policy.recommendation_visit).copy()
        route_light = NS(active=True, hide=Mock(), sync=Mock())
        args = dict(policy=self.policy,sh=NS(choice_glow=self.ui,inline_placed=True,comparison_panel=1,
                                            route_light=route_light),
                    layout=dict(bands=[True]*self.n),offer=self.offer,offer_visit=None,offer_key=self.key,
                    focused=True, choices=(self.item,),time=NS(time=lambda:t/1000), guide=NS(panel=1),
                    settings=NS(recommendation_volume=100),rows=self.rows,p=1,CLIP_STYLE="fixed")
        args.update(override)
        self.ui.show.reset_mock()
        self.ui.hide.reset_mock()
        exec(shadow,args)
        route_light.hide.assert_called_once_with()
        route_light.sync.assert_not_called()
        assert vars(self.policy.recommendation_visit)==prior
        if self.ui.show.called:
            assert self.ui.show.call_count==1 and not self.ui.hide.called
            a,k = self.ui.show.call_args
            assert a[2]==(self.item,) and a[3]==self.ui.sound_visit
            assert k["allow_entry"] is False and k["sound"] is False
            return True
        assert self.ui.hide.called
        return False


class Tests(unittest.TestCase):
    def test_recorded_groups(self):
        for case in CASES:
            m = Match(case)
            for gap,ids,checks,advice,layout in case['hands'][1:]:
                m.notice(gap,[i if i==j else 0 for i,j in zip(m.ids,ids)])
                m.notice(checks[0],ids)
                m.advise(advice)
                if gap==58408:
                    self.assertFalse(m.draw(58745,layout=dict(bands=[0,1,1,1])))
                self.assertTrue(m.draw(layout))
                self.assertTrue(m.draw(layout+1))
                for t in checks[1:]:
                    m.notice(t,ids)
            self.assertEqual(m.accepted,[51915,59687] if m.n==4 else [24496])
            m.notice(case['blank'],[0]*m.n)
            self.assertIsNone(m.policy.same_rim.key)

    def test_owner_or_winner(self):
        for index,value in enumerate(("other",1,2,"other",2,2,"stat_shard",4,1,"off")):
            with self.subTest(index=index):
                m = Match(CASES[1])
                m.pending()
                key = m.key[:index]+(value,)+m.key[index+1:]
                self.assertFalse(m.draw(offer_key=key))
        for choices in [(),((1,1353,"gold","both"),),((1,1353,"silver","win"),),
                        ((0,1401,"gold","win"),),((1,1353,"gold","win"),(2,2143,"gold","route"))]:
            m = Match(CASES[1])
            m.pending()
            self.assertFalse(m.draw(choices=choices))

    def test_invalid_or_late(self):
        for action in ("stale", "absent", "newrank", "stillplaying","paused","expired","incomplete","lost"):
            with self.subTest(action=action):
                m = Match(CASES[1])
                m.pending()
                if action=="stale": m.offer['capturedAt'] -= .01
                if action=="absent": m.ui.delivered.clear()
                if action=="newrank": m.rows[0]["tier"]="silver"
                if action=="stillplaying": m.ui.entry_items.add(m.item)
                if action=="paused": m.policy.recommendation_visit.block_pending_until_new_observation(26.55)
                if action=="incomplete": m.offer["choiceComplete"]=False
                self.assertFalse(m.draw(27019 if action=="expired" else 26645, focused=action!="lost"))

    def test_wrong_evidence(self):
        for gap,ids,stamp in [
            ([0,1353,0],[1401,1353,2143],26518),
            ([1401,0,3150],[1401,1353,2143],26518),
            ([1401,1353,0],[1401,1353,2143],26344),
            ([1401,1353,0],[1401,1353,2143],26945),
            ([1401,1353,0],[1326,1353,2143],26518),
            ([1401,1353,0],[1401,1353,1353],26518),
            ([1401,1353,0],[1401,2143,1353],26518),
        ]:
            m = Match(CASES[1])
            m.notice(26344,gap)
            m.notice(stamp,ids)
            m.advise(stamp+30)
            self.assertFalse(m.draw(stamp+100))

    def test_unrelated_recovery_between_visible_frames(self):
        for extra in (dict(offerId="other"),dict(liveSession="other"),dict(liveRecovery=1),
                      dict(choiceKind="stat_shard"),dict(state="NONE")):
            m = Match(CASES[1])
            m.notice(26344,[1401,1353,0],**extra)
            self.assertIsNone(m.policy.same_rim.key)

    def test_new_winner_uses_normal_rules(self):
        m = Match(CASES[1])
        m.pending()
        self.assertFalse(m.draw(choices=((2,2143,"gold","win"),)))
        m.notice(26717,m.ids)
        self.assertIsNone(m.visit)
        m.notice(26718,m.ids)
        self.assertEqual(m.visit,2)

    def test_no_restoration_after_losing_the_proof(self):
        for event in ("missing_generation","retired","focus_loss","new_session","expired","different_tier"):
            m = Match(CASES[1])
            m.pending()
            if event=="missing_generation": del m.offer["liveRecovery"]
            if event=="retired": m.policy.recommendation_visit.retire()
            if event=="focus_loss": self.assertFalse(m.draw(focused=False))
            if event=="new_session": m.offer["liveSession"]="other"
            if event=="different_tier": m.rows[1]["tier"]="silver"
            if event=="expired":
                self.assertTrue(m.draw())
                self.assertFalse(m.draw(27769))
            self.assertFalse(m.draw())

    def test_repeated_replacement_of_same_slot_stays_on_baseline(self):
        m = Match(CASES[1])
        m.pending()
        self.assertTrue(m.draw())
        m.notice(26823,[1401,1353,0])
        m.notice(27094,[1401,1353,1326])
        m.advise(27120)
        self.assertFalse(m.draw(27210))


if __name__ == "__main__":
    unittest.main()
