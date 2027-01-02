"""Carry native observation identity across the calculator boundary."""
import unittest
from unittest.mock import Mock
from live_advisor import ObservedOffers


class AdviceIdentity(unittest.TestCase):
    def setUp(self):
        self.query=Mock(return_value=dict(heroId=11, liveSession='stale', liveRecovery=99))
        self.state=ObservedOffers(self.query)
        self.row=dict(offerId='deal',t=101.,state='OPEN',gt=2.,lv=3,
                      visible_slots=[['甲'],['乙'],['丙']],champion='MasterYi')

    def test_current_frame_overrides_cached_fields_and_queries_only_once_per_change(self):
        for index,(session,seq) in enumerate([('one',0), ('one',1), ('two',0)]):
            row=dict(self.row, t=102.+index, liveSession=session,liveRecovery=seq)
            result=self.state.feed(row)
            self.assertEqual(result['liveSession'],session)
            self.assertEqual(result['liveRecovery'],seq)
            self.assertIsNone(self.state.feed(row))
            self.assertEqual(self.query.call_count,index+1)
            self.assertEqual(self.query.return_value['liveSession'],'stale')

    def test_plain_replay_does_not_inherit_a_session_from_the_calculator(self):
        result=self.state.feed(self.row)
        self.assertNotIn('liveSession',result)
        self.assertNotIn('liveRecovery',result)
