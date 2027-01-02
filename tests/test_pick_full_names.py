import unittest
from unittest.mock import patch
import pick_banner as pick
import game_playbook as gp


class PickFullNames(unittest.TestCase):
    def test_kayle_uses_the_catalog_not_three_char_alias(self):
        names = ('男爵之手', '海牛阿福的勇士', '沃格勒特的巫师帽', '秘术冲拳', '小蜜蜂！！！', '王冠之重')
        ids = (1389,1154,1156,1058,3086,3132)
        runes=[dict(id=rid, name='巫师帽' if rid==1156 else name) for rid,name in zip(ids,names)]
        c=pick._Banner(1432,'silver',blank_height=131,bottom=179)
        with patch.object(c, 'label', wraps=c.label) as draw:
            c.wing(1060,437,runes,False,set(),set())
        rows=[call.args for call in draw.call_args_list[1:]]
        self.assertEqual([r[2] for r in rows],list(names))
        self.assertEqual({r[3] for r in rows},{15})
        for r in rows:
            self.assertLessEqual(gp._label_width(r[2],r[3],2),r[5])

    def test_never_substitute_the_two_forced_aliases(self):
        runes=[dict(id=3078,name='鼓声暴起 低音轰鸣'),dict(id=1336,name='升级：无尽之刃')]
        card=pick._Banner(1432,'silver',blank_height=131,bottom=179)
        with patch.object(card,'label',wraps=card.label) as draw:
            card.wing(360,437,runes,True,set(),set())
        self.assertEqual([c.args[2] for c in draw.call_args_list[1:]], [r['name'] for r in runes])

    def test_full_composition_dense_rows_and_no_skill_loss(self):
        names=('男爵之手','海牛阿福的勇士','沃格勒特的巫师帽','鼓声暴起 低音轰鸣',
               '升级：无尽之刃','纯粹主义者 - 术师','属性叠属性叠属性！','珠光手镯 Q')
        for span in (437,586):
            font, lines, rows=pick._rune_rows(names,span,False)
            self.assertGreaterEqual(font,13)
            self.assertEqual([''.join(''.join(s).split()) for s in lines],[''.join(name.split()) for name in names])
            for start,size,gap,widths in rows:
                self.assertLessEqual(sum(widths)+len(widths)*(size+6+gap)-gap,span+.001)
                for i,room in enumerate(widths,start):
                    self.assertLessEqual(max(gp._label_width(s,font,2) for s in lines[i]),room+.001)
