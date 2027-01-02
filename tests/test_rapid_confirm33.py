"""Replays of consecutive rerolls. Times are independent captures, never timer ticks."""
import unittest
from scan_flow import ChoiceObservation
from overlay_policy import DisplayPolicy


class RapidConfirm(unittest.TestCase):
    def setUp(self):
        self.scan = ChoiceObservation()
        self.policy = DisplayPolicy()

    def feed(self, stamp, hand, late=False):
        notice = self.scan.emit(stamp, [str(v) if v else None for v in hand])
        if not notice:
            return
        self.policy.observe_choice(notice)
        if late or not all(hand):
            return
        slots = notice['visible_slots']
        return self.policy.recommendation_visit.observe(
            1, 79, dict(heroId=79, offerId=notice['offerId'], slots=slots),
            [dict(id=v, tier='gold') for v in hand], self.policy.window_slots,
            evidence_time=self.policy.window_at,
            evidence_complete=self.policy.choice_evidence_complete)

    def previous(self, four=False):
        extra = [4] if four else []
        old = [1030, 2, 1344] + extra
        self.assertIsNone(self.feed(54.826, old))
        self.assertEqual(self.feed(55.827, old), 1)
        self.feed(56.556, [1030, None, 1344] + extra)
        new = [1030, 1332, 1344] + extra
        self.assertIsNone(self.feed(56.856, new))
        self.assertEqual(self.feed(57.139, new), 2)

    def test_gragas_consecutive_changes(self):
        for four in (False, True):
            for late in (False, True):
                with self.subTest(four=four, late=late):
                    self.setUp()
                    self.previous(four)
                    extra = [4] if four else []
                    self.feed(57.326, [1030, 1332, None] + extra)
                    new = [1030, 1332, 1195] + extra
                    self.assertIsNone(self.feed(57.507, new, late=late))
                    self.assertIsNone(self.feed(57.507, new))
                    self.assertIsNone(self.feed(57.667, new))
                    self.assertIsNone(self.feed(57.706, new))
                    self.assertEqual(self.feed(57.747, new), 3)
                    # Send exactly one extra notice and keep the 1s heartbeat.
                    for ms in range(57748, 58507, 40):
                        self.assertIsNone(self.feed(ms/1000, new))
                    self.assertEqual(self.feed(58.507, new), 3)
                    self.assertEqual(self.policy.recommendation_visit.generation, 3)

    def test_only_valid_after_a_clean_independent_gap(self):
        for gaps, new in [
            ([], [1030,1332,1195]),
            ([(57.507,[1030,1332,None])], [1030,1332,1195]),
            ([(57.139,[1030,1332,None])], [1030,1332,1195]),
            ([(57.326,[1030,None,1344])], [1030,2,1344]),
            ([(57.326,[1030,None,None])], [1030,2,1195]),
            ([(57.326,[1030,1332,None])], [1031,1332,1195]),
            ([(57.310,[None]*3),(57.326,[1030,1332,None])], [1030,1332,1195]),
            ([(57.310,[None,1332,1344]),(57.326,[1030,1332,None])], [1030,1332,1195]),
        ]:
            with self.subTest(gaps=gaps,new=new):
                self.setUp()
                self.previous()
                for stamp, hand in gaps:
                    self.feed(stamp, hand)
                self.assertIsNone(self.feed(57.507, new))
                self.assertFalse(self.scan.confirm_change)
                self.assertIsNone(self.feed(57.747, new))
                self.assertEqual(self.feed(58.541, new), 3)

    def test_interrupted_or_failed_delivery_does_not_authorize_the_next_hand(self):
        for mode in ('tab','lost-check','lost-gap','contradiction','close','gap'):
            with self.subTest(mode=mode):
                self.setUp()
                self.previous()
                if mode == 'lost-check':
                    self.scan.sent_at = float('-inf')
                self.feed(57.326, [1030,1332,None])
                if mode == 'lost-gap':
                    self.scan.sent_at = float('-inf')
                new = [1030,1332,1195]
                self.feed(57.507, new)
                if mode == 'tab':
                    self.policy.observe_choice(self.scan.temporarily_unreadable(57.600))
                elif mode == 'close':
                    self.policy.observe_choice(self.scan.emit(57.600))
                elif mode == 'contradiction':
                    self.feed(57.600, [1030,1332,22])
                elif mode == 'gap':
                    self.feed(57.600, [1030,1332,None])
                self.assertIsNone(self.feed(57.747, new))
                self.assertEqual(self.policy.recommendation_visit.generation, 2)

    def test_never_accelerate_an_unsettled_burst(self):
        for kind in (None, 'stat_shard'):
            scan = ChoiceObservation()
            for stamp, hand in ((1.,'123'),(1.2,'123'),(2.,'1_3'),(2.2,'143'),
                                (2.3,'14_'),(2.4,'145')):
                scan.emit(stamp, [c if c != '_' else None for c in hand], kind)
            self.assertIsNone(scan.emit(2.65, '145', kind))
            self.assertTrue(scan.emit(3.4, '145', kind))


if __name__ == '__main__':
    unittest.main()
