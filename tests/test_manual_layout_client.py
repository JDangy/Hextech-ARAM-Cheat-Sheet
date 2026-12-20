"""Offline handbook geometry, credit, and reviewed insight interactions."""
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parent
sys.path.extend([str(ROOT/'src'), str(ROOT/'standalone-build/payload/mvp/vision')])
import playbook_manual as manual
import playbook_overlay as overlay
from route_progress import Progress
from test_playbook_overlay import RecordingPanel


META = dict(mode='normal',patch='16.24',lowSampleThreshold=3000)


def route(full):
    runes=[dict(id=i+1,name='测试符文',tier='gold') for i in range(12)]
    items=[dict(id=i+1,name='测试装备') for i in range(6)]
    return dict(id='full' if full else 'one',heroId=119,hero='德莱文',
                title='完整方案' if full else '单核心方案',
                source=dict(credit=dict(kind='reference',nickname='测试来源',bvid='BV1234567890')),
                runes=runes[:4 if full else 1],backup=runes[4:] if full else [],
                items=items if full else items[:1],itemAlternatives=items if full else [],
                how='说明。' if full else '',steps=['步骤'+str(i) for i in range(14)] if full else [])


def insight(scope='rune',**changes):
    row=dict(schema='hextech-rune-insight/v1',id='test-'+scope,topic='test',
             mode='normal',patch='16.24',runeId=1,scope=scope,status='verified',
             conditions=['条件一'],conclusion=scope+'的结论',limits=['限制一'],detail='详解。',
             review=dict(reviewer='甲',date='2026-09-01',basis='模拟复核'),
             evidence=[dict(kind='document',author='测试来源',locator='测试章节',url='https://example.org')])
    if scope!='rune':
        row['heroId']=119
    if scope=='routeRune':
        row['routeId']='full'
    return dict(row,**changes)


class ManualLayout(unittest.TestCase):
    def setUp(self):
        self.snapshot=dict(meta=META,ha={'119':{'1':[3,0,0,0],'2':[0,0,1],'3':[3000,.5,0,1500]}})
        for target,value in [('route_snapshot',self.snapshot),('hero_stats',dict(wr=.5,games=8000))]:
            mock=patch.object(manual,target,return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_slots_and_buttons_stay_in_place(self):
        one,full=route(False),route(True)
        progress=Progress([one,full])
        for resolution in ((1280,720),(1920,1080),(2560,1440),(3840,2160),(3440,1440)):
            with self.subTest(resolution=resolution):
                _,_,_,w,h,_=overlay.frame_for('book',resolution)
                small,a=manual.render_manual(progress,0,w,h)
                large,b=manual.render_manual(progress,1,w,h)
                restored,c=manual.render_manual(Progress([one]),0,w,h)
                self.assertEqual(small.size,large.size)
                self.assertEqual(small.size,restored.size)
                self.assertEqual(a['route-0'][2],a['route-1'][0])
                self.assertEqual(c['route-0'],(*a['route-0'][:2],*a['route-1'][2:]))
                self.assertFalse({'prev','next'} & set(a))
                self.assertFalse(any(key.startswith('policy-') for key in b))
                self.assertEqual(large.size,(w,round(w*776/1520)))
                self.assertNotIn('route-1',c)
                self.assertNotIn('dismiss-play',a)
                self.assertNotIn('detail-next',a)
                self.assertGreater(b.detail_pages,1)
                self.assertNotIn('route-2',b)
                for key in a:
                    self.assertEqual(a[key],b[key])
                self.assertEqual(len(a.tips),2)
                self.assertEqual(len(b.tips),24)
                self.assertEqual(a.tips,[b.tips[0],b.tips[12]])
                self.assertEqual(a.tips,c.tips)
                empty=small.crop(b.tips[18])
                self.assertEqual(empty.getcolors(),[(empty.width*empty.height,(4,21,31,255))])

    def test_fractional_tab_edges_fill_the_bar_without_width_drift(self):
        for resolution,n in (((1440,810),3),((2400,1350),5),((4320,2430),3)):
            with self.subTest(resolution=resolution, count=n):
                _,_,_,w,h,_=overlay.frame_for('book',resolution)
                progress=Progress([dict(route(False),id=str(j)) for j in range(n)])
                scale=min(w/manual.WIDTH,h/manual.HEIGHT)
                left,right=round(2*scale),round((manual.WIDTH-2)*scale)
                for selected in (0,n-1):
                    _,buttons=manual.render_manual(progress,selected,w,h)
                    tabs=[buttons[f'route-{j}'] for j in range(n)]
                    self.assertEqual((tabs[0][0],tabs[-1][2]),(left,right))
                    for a,b in zip(tabs,tabs[1:]):
                        self.assertEqual(a[2],b[0])
                    widths=[r-l for l,_,r,_ in tabs]
                    self.assertLessEqual(max(widths)-min(widths),1)

    def test_titles_credits_and_real_zero(self):
        class Capture(manual._Section):
            def __init__(self,*args):
                super().__init__(*args)
                self.bounds=labels
        labels=[]
        one,full=route(False),route(True)
        one.update(kind='stats',title='高胜率组合')
        full['source']['credit']['kind']='equipment'
        with patch.object(manual,'_Section',Capture),patch.object(manual.ui,'draw_credit',wraps=manual.ui.draw_credit) as log:
            manual.render_manual(Progress([one,full]),1,manual.WIDTH,manual.HEIGHT)
        self.assertEqual([call.args[2] for call in log.call_args_list],
                         ['@_百香里','@测试来源'])
        texts=[cell['text'] for cell in labels]
        self.assertIn('0.0%',texts)
        self.assertIn('样本少',texts)
        self.assertIn('暂无数据',texts)
        self.assertNotIn('-50.0',texts)
        self.assertFalse(set(texts) & {'随发牌','关注','本局使用'})

    def test_signed_points_use_hero_base_and_omit_uncertain_values(self):
        c=manual._Section(370,450,1)
        rows=[(.635,10000,False),(.464,6000,False),(.4999,10000,False),
              (.91,10,True),None,(.4,6000,False)]
        for i,reading in enumerate(rows):
            manual._reading(c,350,36+i*69,reading,None if i==5 else .5)
        labels=[box['text'] for box in c.bounds]
        self.assertEqual(labels.count('PT'),3)
        for text in ('+13.5','-3.6','0.0','样本少','暂无数据','—'):
            self.assertIn(text,labels)
        self.assertNotIn('-0.0',labels)

    def test_confirmed_icons_are_gray_with_checks_until_removed(self):
        from PIL import Image
        p=Progress([route(True)])
        def art(kind,ident,d):
            return Image.new('RGBA',(d,d),(230,80,30,255))
        def render(state):
            p.feed(state)
            with patch.object(manual.ui,'icon',side_effect=art):
                return manual.render_manual(p,0,manual.WIDTH,manual.HEIGHT)
        normal,spots=render(dict(held=[dict(runeId=1,evidence='candidate')]))
        owned,updated=render(dict(confirmedAugmentIds=[1,5],inventoryIds=[1,2,2]))
        self.assertEqual(spots.tips,updated.tips)
        self.assertEqual(len(spots.tips),24)
        # Primary A and B, plus the extra B among alternative items.
        marked={0,4,12,13,19}
        for i,(x,y,r,b) in enumerate(spots.tips):
            box=(x,y,x+77 if i<12 else r,b)
            tile=owned.crop(box)
            self.assertEqual(tile.tobytes()!=normal.crop(box).tobytes(),i in marked)
            if i in marked:
                red,green,blue,_=tile.getpixel((39 if i<12 else 27,tile.height//2))
                self.assertEqual(red,green)
                self.assertEqual(red,blue)
                colors=tile.getcolors(tile.width*tile.height)
                self.assertTrue(any(g>200 and g-r>90 and g-b>55 for _,(r,g,b,_) in colors))
        cleared,_=render(dict(confirmedAugmentIds=[],inventoryIds=[]))
        for box in spots.tips:
            self.assertEqual(normal.crop(box).tobytes(),cleared.crop(box).tobytes())

    def test_insights_only_show_specific_current_reviewed_topics(self):
        full=route(True)
        general,hero,local=insight(),insight('heroRune'),insight('routeRune')
        def topics(*rows):
            return manual._insights(full,rows,'16.24',META)
        self.assertIn('routeRune的结论',topics(general,hero,local)[1][0])
        self.assertIn('heroRune的结论',topics(general,hero,dict(local,routeId='another'))[1][0])
        self.assertIn('rune的结论',topics(general,dict(hero,heroId=222))[1][0])
        self.assertFalse(topics(general,dict(local,status='conflict')))
        self.assertFalse(topics(general,dict(general,conclusion='不同的结论')))
        self.assertFalse(topics(dict(general,status='draft'),dict(general,patch='16.23'),
                                dict(general,mode='other'),dict(general,review={}),dict(general,evidence=[])))
        self.assertFalse(manual._insights(full,[general],None,META))

    @patch.object(overlay,'Panel',RecordingPanel)
    @patch.object(overlay,'cursor_local',return_value=None)
    def test_insight_click_restores_previous_page_and_never_selects(self,_):
        hud=overlay.PlaybookHUD(self.fail)
        owner=SimpleNamespace(target_hwnd=5,target_rect=(0,0,1920,1080),mon={},log_path=None)
        state=dict(heroId=119,gameMode='KIWI',gameBuild='16.24.1.2')
        hud.sync_state(owner,state)
        hud.progress=Progress([route(True),route(False)],insights=[insight(),insight(topic='other')])
        def show(action=None):
            if action:
                self.assertIn(action,hud.panel.spots)
                hud.panel.actions.append(action)
            self.assertTrue(hud.show(owner,'book',state,False,None))
        show()
        show('detail-next')
        before=hud.panel.image.tobytes()
        show('insight-1')
        self.assertEqual(hud.detail_page,0)
        self.assertEqual(hud.detail_pages,2)
        self.assertIn('insight-back',hud.panel.spots)
        show('insight-back')
        self.assertEqual(hud.detail_page,1)
        self.assertEqual(before,hud.panel.image.tobytes())
        show('insight-1')
        self.assertIsNone(hud.progress.main)
        show('route-1')
        self.assertIsNone(hud._book_insight)
        self.assertEqual(hud.progress.main,1)
        state['gameBuild']='16.25.1.0'
        show()
        self.assertNotIn('insight-1',hud.panel.spots)


if __name__=='__main__':
    unittest.main()
