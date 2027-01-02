import unittest
from unittest.mock import patch,Mock
from types import SimpleNamespace
from client_playbooks import champion_routes
from game_playbook import other_core_hits
from choice_results import current_offer
import route_hit_glow as fx


class KayleBadge(unittest.TestCase):
    def test_other_slots_stay_without_reusing_stale_card(self):
        routes=champion_routes(10)
        shown=next(i for i,r in enumerate(routes) if r.get('kind')=='stats')
        names=['屹立不倒','面包和奶酪','奥术公理']
        rows=[dict(id=rid,name=name,choiceContext={'kind':'augment'}) for rid,name in zip([3131,1151,3118],names)]
        ev=dict(heroId=10, slots=[[n] for n in names], winrate=dict(rows=rows))
        def hit(slots):
            partial=current_offer(ev,slots,complete=True)
            result=other_core_hits(10,partial,slots,routes,shown)
            return {i: [row['id'] for row in items] for i,items in result.items()}
        a,b,c=ev['slots']
        self.assertEqual(hit([a,b,c]),{0:['N-R106']})
        self.assertEqual(hit([a,[],c]),{0:['N-R106']})
        self.assertEqual(hit([a,['罪恶快感！'],c]),{0:['N-R106']})
        self.assertFalse(hit([[],b,c]))
        self.assertFalse(hit([a,a,c]))
        self.assertFalse(hit([['屹立不倒','其他'],b,c]))

    def test_submitted_frames_only_once_not_at_zero_opacity(self):
        for existing,expected in ((set(),2),({0},1)):
            reports=[]
            fxplayer=fx.RouteHitGlow(self.fail,report=reports.append)
            owner=SimpleNamespace(target_hwnd=45,mon=1,log_path=None,hwnd=46)
            def tick(t):
                fxplayer.sync(owner,(0,0,3840,2160),dict(frames=[(860,385,644,1058)],
                              routeBadgeCenters={0:(1431,1370,107)}),{0:[dict(cardId=3131)]},existing,1,t)
            with patch.object(fx,'Panel',side_effect=lambda *a,**k:Mock(visible=True,backgrounded=False)),patch.object(fx,'animations_enabled',return_value=True):
                tick(0)
                self.assertFalse(reports)
                for t in (.05,.2,.3,1,1.5,2):
                    tick(t)
                self.assertEqual(len(reports),expected)
                self.assertIn('卡=3131 部位=圆标',reports[-1])
                fxplayer.close()
