import unittest
from copy import deepcopy
from game_playbook import other_core_hits


class OtherCoreTest(unittest.TestCase):
    def setUp(self):
        self.card = dict(id=1204, name='叠角龙')
        self.main = dict(id=1048, name='珠光护手')
        self.slots = (('叠角龙',), ('测试',), ('珠光护手',))
        self.ev = dict(heroId=901, choiceComplete=True, slots=self.slots,
                       winrate=dict(rows=[dict(c, choiceContext={'kind':'augment'})
                                          for c in (self.card, self.main)]))
        self.routes = [
            dict(id='A', title='当前套路', heroId=901, runes=[self.main], backup=[self.card]),
            dict(id='B', title='另一套路', heroId=901, runes=[self.main, self.card]),
            dict(id='stats', title='高胜率组合', kind='stats', runes=[self.card])]

    def hits(self, displayed=0, held=()):
        return other_core_hits(901, self.ev, self.slots, self.routes, displayed, held)

    def test_backup_here_core_elsewhere_only(self):
        before = deepcopy((self.ev,self.routes))
        self.assertEqual(self.hits(), {0:[dict(id='B',title='另一套路',core=self.main,cardId=1204)]})
        self.assertFalse(self.hits(1))
        self.assertEqual((self.ev,self.routes),before)

    def test_ignore_held_invalid_unknown_and_stale(self):
        self.assertFalse(self.hits(None))
        self.assertFalse(self.hits(-1))
        self.assertFalse(self.hits(0, {1204}))
        for invalid in [dict(heroId=40),dict(choiceComplete=False),dict(recognizing=True),
                        dict(guideHeld=[1204]),dict(slots=(('其他',),*self.slots[1:]))]:
            self.assertFalse(other_core_hits(901,dict(self.ev,**invalid),self.slots,self.routes,0))

    def test_four_slots_multiple_other_cores(self):
        self.slots = self.ev['slots'] = (('测试',),('空',),('珠光护手',),('叠角龙',))
        self.routes.append(dict(self.routes[1],id='C',title='第三套路',primaryRuneId=1204))
        hits = self.hits()
        self.assertEqual(set(hits),{3})
        self.assertEqual([h['id'] for h in hits[3]],['B','C'])
        self.assertEqual(hits[3][1]['core'],self.card)

    def test_exclude_stats_wrong_champion_and_backups(self):
        self.routes[1]['heroId'] = 88
        self.assertFalse(self.hits())
        self.routes[1].update(heroId=901,runes=[self.main],backup=[self.card])
        self.assertFalse(self.hits())
        self.ev['winrate']['rows'][0]['choiceContext']['kind']='item'
        self.assertFalse(self.hits())
