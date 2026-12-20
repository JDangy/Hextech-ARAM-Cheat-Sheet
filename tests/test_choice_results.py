"""A cached recommendation must never move to an unconfirmed physical card."""
import unittest

from choice_results import current_offer
from panel_design import normalize


class CurrentOfferTests(unittest.TestCase):
    def setUp(self):
        names = ('注魔', '扇巴掌', '孤勇者')
        self.slots = [[name] for name in names]
        self.event = {
            'slots': self.slots,
            'candidates': [{'id': i, 'name': name} for i, name in enumerate(names, 1)],
            'choiceContext': {'kind': 'augment', 'poolId': 'silver', 'rankScope': 'tier'},
            'winrate': {
                'best': 2, 'bestIds': [2], 'tier': 'silver',
                'rows': [{'id': i, 'name': name, 'rankInTier': i, 'tierTotal': 44,
                          'stat': {'wr': .5 + i / 100, 'deltaTierMean': i / 100, 'games': 5_000},
                          'choiceContext': {'kind': 'augment', 'rankScope': 'tier'}}
                         for i, name in enumerate(names, 1)],
            },
            'globalPopularity': {'byId': {'1': {}, '2': {}, '3': {}}},
            'pick': '扇巴掌',
        }

    def test_same_slots_keep_individual_metrics_while_room_is_incomplete(self):
        slots = [self.slots[0], ['一种新卡'], self.slots[2]]
        result = current_offer(self.event, slots, complete=True)
        self.assertEqual(result['slots'], [['注魔'], [], ['孤勇者']])
        self.assertFalse(result['choiceComplete'])
        self.assertIsNone(result['pick'])
        self.assertEqual(result['winrate']['bestIds'], [])
        self.assertEqual(list(result['globalPopularity']['byId']), ['1', '3'])
        left, middle, right = normalize(result, 'popup')['rows']
        self.assertTrue(left['ranked'])
        self.assertEqual(left['id'], 1)
        self.assertFalse(middle['measured'])
        self.assertIsNone(middle['id'])
        self.assertAlmostEqual(right['wr'], .53)
        self.assertAlmostEqual(right['deltaTierMean'], .03)
        self.assertFalse(any(row['best'] for row in (left, middle, right)))
        self.assertEqual(self.event['winrate']['bestIds'], [2])

    def test_same_name_reappearing_in_another_slot_needs_fresh_result(self):
        result = current_offer(self.event, [self.slots[1], self.slots[0], self.slots[2]], complete=True)
        self.assertEqual(result['slots'], [[], [], ['孤勇者']])
        self.assertEqual([row['name'] for row in result['winrate']['rows']], ['孤勇者'])

    def test_complete_requires_all_confirmed_names_and_permission(self):
        incomplete = current_offer(self.event, self.slots)
        self.assertFalse(incomplete['choiceComplete'])
        self.assertIsNone(incomplete['winrate']['best'])
        complete = current_offer(self.event, self.slots, complete=True)
        self.assertTrue(complete['choiceComplete'])
        self.assertEqual(complete['winrate']['bestIds'], [2])

    def test_previous_page_with_different_count_cannot_supply_any_statistics(self):
        result = current_offer(self.event, [*self.slots, ['四号位']], complete=True)
        self.assertEqual(result['slots'], [[], [], [], []])
        self.assertEqual(result['winrate']['rows'], [])


if __name__ == '__main__':
    unittest.main()
