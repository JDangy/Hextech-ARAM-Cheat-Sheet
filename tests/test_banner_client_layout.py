"""Offline renderer checks. No writeback to the route library or stats."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from PIL import Image, ImageChops

sys.path.append(str(Path(__file__).resolve().parent / 'src'))
import game_playbook as gp
import pick_banner as pick
import shop_dock as dock
import tab_banner as tab
from route_progress import Progress


class ClientBanners(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(tab.ui, 'icon', side_effect=lambda kind, ident, size:
                                          Image.new('RGBA',(size,size),'#226677') if ident != 42 else None))
        runes=[dict(id=i+1, name='测试符文'+str(i+1)) for i in range(12)]
        gear=[dict(id=i+21,name='主装'+str(i+1)) for i in range(6)]
        self.full=dict(id='full',heroId=119,hero='德莱文',title='固定布局',_displayCredit='@作者',
                       runes=runes[:4],backup=runes[4:],items=gear,itemAlternatives=gear,
                       summary='中期没有关键装备时不要先手。')
        self.single=dict(self.full,id='single',runes=runes[:1],backup=[],items=gear[:1],itemAlternatives=[])
        self.progress=Progress([self.full,self.single])

    def test_tab_poppy_arrow_hits_follow_the_painted_pixels(self):
        route = dict(self.full, heroId=78, hero='波比', title='波比豪猪贴身流')
        single = Progress([route])
        multiple = Progress([route, dict(route, id='second', title='波比大法师撞墙')])
        for w, h in [(3840, 2160), (1920, 1080), (1600, 1200), (1280, 720), (800, 600)]:
            with self.subTest(size=(w, h)):
                _, x, y, width, limit, columns = tab.tab_banner_area(w, h)
                args = (0, width, limit, columns, h / 1080)
                base, empty = tab.render_tab_banner(single, *args)
                image, spots = tab.render_tab_banner(multiple, *args)
                self.assertFalse(empty)
                self.assertEqual(set(spots), {'tab-prev', 'tab-next'})
                # Isolate the arrows from the identical single-route artwork.
                # Ignore faint resampling halos at fractional scales.
                ink = ImageChops.difference(image, base).getchannel('R').point(lambda v: 255 if v > 40 else 0)
                mid = width // 2
                for name, start, end, click in [('tab-prev', 0, mid, 1618), ('tab-next', mid, width, 2222)]:
                    bounds = ink.crop((start, 0, end, limit)).getbbox()
                    self.assertIsNotNone(bounds)
                    a, b, c, d = bounds
                    left, top, right, bottom = spots[name]
                    self.assertTrue(start <= left <= start + a < start + c <= right <= end)
                    self.assertTrue(0 <= top <= b < d <= bottom <= limit)
                    self.assertAlmostEqual((left + right) / 2, start + (a + c) / 2, delta=2)
                    self.assertAlmostEqual((top + bottom) / 2, (b + d) / 2, delta=2)
                    if w == 3840:
                        point = (click - x, 192 - y)
                        self.assertEqual(image.getpixel(point), (205, 190, 145, 255))
                        self.assertTrue(left <= point[0] < right and top <= point[1] < bottom)

    def test_tab_lines_have_identical_origins_with_or_without_optional_groups(self):
        positions=[]
        for route in (self.full,self.single,self.full):
            with patch.object(tab,'_text',wraps=tab._text) as draw:
                tab._render(self.progress,route,'gold',show_credit=True)
            coords={c.args[3]:c.args[1:3] for c in draw.call_args_list}
            positions.append((coords[route['title']],coords[route['summary']]))
            if route is self.full:
                self.assertEqual(coords['备选符文'][1],coords['备选装备'][1])
            else:
                self.assertNotIn('备选符文',coords)
                self.assertNotIn('备选装备',coords)
        self.assertEqual(len(set(positions)),1)

    def test_tab_empty_build_and_missing_art_preserve_other_content(self):
        bad_art=dict(id=42,name='缺图')
        for items in ([],[bad_art]):
            progress=Progress([dict(self.single,items=items,runes=[bad_art])])
            with patch.object(tab,'_text',wraps=tab._text) as draw:
                image,spots=tab.render_tab_banner(progress,0,1408,235,(),1)
            texts=[c.args[3] for c in draw.call_args_list]
            self.assertIn(self.single['title'],texts)
            self.assertIn('缺图',texts)
            self.assertEqual(image.size,(1408,235))
            self.assertFalse(spots)

    def test_tab_advice_fallback_keeps_complete_preview(self):
        route=dict(self.single,summary='超'*110,preview='未确认命中前不要换装。')
        with patch.object(tab,'_text',wraps=tab._text) as draw:
            tab.render_tab_banner(Progress([route]),0,1408,235,(),1)
        texts=[c.args[3] for c in draw.call_args_list]
        self.assertIn(route['preview'],texts)
        self.assertFalse(any('超' in s for s in texts))

    def test_tab_raised_headings_share_ink_bounds_and_leave_three_rows_for_advice(self):
        summary='甲乙丙丁戊己庚辛壬癸'*9
        route=dict(self.full,summary=summary,preview='替代短句。')
        p=Progress([route])
        with patch.object(tab,'_text',wraps=tab._text) as draw:
            image,_=tab.render_tab_banner(p,0,2816,470,(),2)
        # Check the gold glyphs themselves, not only their anchor arguments.
        bounds=[]
        for x in (550,2266):
            region=image.crop((x-70,250,x+70,293))
            ink=[(a,b+250) for a in range(region.width) for b in range(region.height)
                 if region.getpixel((a,b))[:3]==(210,189,137)]
            self.assertTrue(ink)
            xs,ys=zip(*ink)
            self.assertAlmostEqual((min(xs)+max(xs))/2,70,delta=2)
            bounds.append((min(ys),max(ys)))
        self.assertEqual(bounds[0],bounds[1])
        self.assertLess(bounds[0][1],290)
        rows=[c.args for c in draw.call_args_list if c.args[5]=='#f4ead9']
        self.assertEqual(''.join(row[3] for row in rows),summary)
        self.assertEqual(len(rows),3)
        previous=342
        for _,x,y,value,size,*rest in rows:
            font=tab._font(size)
            self.assertLessEqual(font.getlength(value),990)
            _,top,_,bottom=font.getbbox(value)
            actual_top=tab._p(y)-(top+bottom)//2+top-1
            self.assertGreater(actual_top,previous)
            previous=actual_top+bottom-top+2
        self.assertLess(previous,442)

    def test_broken_cells_keep_indices_and_do_not_cancel_other_groups(self):
        # Corrupt only the view after the progress object has been prepared.
        self.full['runes']=[None,dict(id=2,name=['bad']),dict(id=42,name='缺图核心'),dict(id=4,name='有效核心')]
        self.full['backup']=[dict(id=[],name='文字备选'),False,dict(id=42,name='缺图备选')]
        self.full['items']=[{},dict(id=42,name='缺图装备'),dict(id=24,name='完整装备')]
        self.full['itemAlternatives']=[None,dict(id=42,name='备用')]
        with patch.object(tab,'_text',wraps=tab._text) as draw, patch.object(tab,'_icon',wraps=tab._icon) as icons:
            image,_=tab.render_tab_banner(self.progress,0,1408,235,(),1)
        self.assertIsNotNone(image.getbbox())
        texts=[c.args[3] for c in draw.call_args_list]
        for value in ('缺图核心','有效核心','文字备选','缺图备选','缺图装备','备用',self.full['summary']):
            self.assertIn(value,texts)
        self.assertNotIn('bad',texts)
        main=[(c.args[3],c.args[4]) for c in icons.call_args_list if c.args[2]=='item' and c.args[5]==70]
        self.assertEqual(main,[(None,1075),(42,1189),(24,1303)])
        self.assertEqual(self.full['runes'][0],None)

    def test_empty_or_invalid_header_never_hides_the_valid_row(self):
        for title in (None,'','   ','标题\n换行','太长'*10,{}):
            route=dict(self.single,title=title)
            with patch.object(tab,'_text',wraps=tab._text) as draw, patch.object(tab.ui,'draw_credit') as credit:
                image,spots=tab.render_tab_banner(Progress([route,self.full]),0,1408,235,(),1)
            self.assertFalse(spots)
            self.assertIsNotNone(image.getbbox())
            self.assertIn('测试符文1',[c.args[3] for c in draw.call_args_list])
            credit.assert_not_called()

    def test_invalid_names_credit_and_summary_do_not_escape_their_slots(self):
        route=dict(self.full,source='bad',hero=[],summary='错误\r摘要',preview='替代短句。',
                   runes=[dict(id=3078,name='太长'*30),dict(id=20,name='\x00')],
                   backup=[None],itemAlternatives=[{}])
        self.progress.routes[0]=route
        self.progress.routes[1]=None
        with patch.object(tab,'_text',wraps=tab._text) as draw:
            image,spots=tab.render_tab_banner(self.progress,0,1408,235,(),1)
        self.assertFalse(spots)
        self.assertIsNotNone(image.getbbox())
        texts=[c.args[3] for c in draw.call_args_list]
        self.assertIn('鼓声暴起',texts)
        self.assertIn('替代短句。',texts)
        for value in ('备选符文','备选装备','错误\r摘要','\x00'):
            self.assertNotIn(value,texts)

    def test_bad_section_counts_or_types_are_never_silently_truncated(self):
        for key,count in [('runes',0),('runes',5),('backup',9),('items',7),('itemAlternatives',7)]:
            for invalid in ([self.single['runes'][0]]*count,'bad'):
                self.progress.routes[0]=dict(self.single,**{key:invalid})
                image,spots=tab.render_tab_banner(self.progress,0,1408,235,(),1)
                self.assertIsNone(image.getbbox())
                self.assertFalse(spots)

    def test_missing_author_reserves_space_without_suppressing_the_title(self):
        for label in ('','@'+'长'*32):
            route=dict(self.full,_displayCredit=label)
            with patch.object(tab,'_text',wraps=tab._text) as draw:
                tab.render_tab_banner(Progress([route]),0,1408,235,(),1)
            self.assertIn(route['title'],[c.args[3] for c in draw.call_args_list])
            with patch.object(pick._Banner,'label',autospec=True,side_effect=pick._Banner.label) as draw:
                pick.render_pick_banner([route],0,1432,1,179,(),(),paint='gold')
            self.assertIn(route['title'],[c.args[3] for c in draw.call_args_list])
            _,buttons=dock.render_dock(Progress([route]),0,None,1,800,hover='title')
            self.assertIn('title',buttons.shop_regions)

    def test_pick_switch_controls_and_hits_have_stable_positions(self):
        matches=(gp.CardMatch(1,((0,True),(1,True))),gp.CardMatch(5,((0,False),)),None)
        for n in (3,4):
            width=pick.deal_span(n)[0]
            controls=[]
            for i in (0,1,0):
                image,spots=pick.render_pick_banner(self.progress.routes,i,width,1,179,
                                                     (1,)*n,matches,self.progress,paint='gold')
                self.assertEqual(image.size,(width,pick.PICK_BOTTOM))
                self.assertEqual([s[0] for s in spots.starred],[1] if i else [1,5])
                controls.append(dict(spots))
            self.assertEqual(controls[0],controls[1])
            self.assertEqual(controls[1],controls[2])

    def test_skill_suffix_requires_this_route_to_bind_the_rune(self):
        for fields,suffix in (({},''),({'skill':'Q'},' Q'),
                              ({'spellIcon':'scene-assets/draven-r.png','spellName':'冷血追命'},' R')):
            route=dict(self.single,runes=[dict(id=3123,name='珠光手镯',**fields)])
            with patch.object(pick._Banner,'label',autospec=True,side_effect=pick._Banner.label) as draw:
                pick.render_pick_banner([route],0,1432,1,179,(),(),paint='gold')
            names=[c.args[3] for c in draw.call_args_list if c.args[3].startswith('珠光手镯')]
            self.assertEqual(names,['珠光手镯'+suffix])

    def test_shop_rail_uses_real_item_count_and_keeps_first_slot_at_hud_scales(self):
        for scale in (2/3,.75,1,1.25,1.5,2):
            large,full=dock.render_dock(self.progress,0,None,scale,800)
            small,single=dock.render_dock(self.progress,1,None,scale,800)
            self.assertEqual(large.width,small.width)
            self.assertEqual(large.height,round((84+65*6)*scale))
            self.assertEqual(small.height,round((84+65)*scale))
            self.assertEqual(full['gear-0'],single['gear-0'])
            self.assertEqual(full.title_rect,single.title_rect)
            self.assertIn('gear-5',full)
            self.assertNotIn('gear-1',single)
            self.assertNotIn('gear-1',single.shop_regions)
            self.assertGreaterEqual(small.height,single['gear-0'][3])

    def test_narrow_shop_gutter_retains_only_passive_labels(self):
        _,tiny=dock.render_dock(self.progress,0,None,1,75)
        self.assertFalse(tiny)
        self.assertFalse(tiny.shop_regions)
        _,narrow=dock.render_dock(self.progress,0,None,1,157,tooltip=(77,145))
        self.assertFalse(narrow)
        self.assertNotIn('gear-0',narrow.shop_regions)
        self.assertIn('gear-1',narrow.shop_regions)
        with self.assertRaises(ValueError):
            dock.render_dock(Progress([dict(self.single,items=[])]),0,None,1,800)

    def test_shop_selector_omits_empty_build_without_renumbering(self):
        routes=[self.full,dict(self.single,id='no-items',items=[]),self.single]
        image,buttons=dock.render_dock(Progress(routes),2,'routes',1,800)
        self.assertIn('route-0',buttons)
        self.assertNotIn('route-1',buttons)
        self.assertIn('route-2',buttons)
        self.assertEqual(buttons['route-2'][1]-buttons['route-0'][1],46)
        self.assertEqual(image.height,63+46*2)


if __name__=='__main__':
    unittest.main()
