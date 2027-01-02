"""Regression checks for the selected native draft layout."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

import draft_attached as draft
import panel_tactical as ui


class DraftAttachedTests(unittest.TestCase):
    def test_recover_real_row_after_one_failed_grab_then_stop_sampling(self):
        import overlay
        from draft_bench_geometry import bench_slots
        dock = object.__new__(overlay.Shower)
        dock.draft_slot_layout = None
        target = (7,(180,36,1716,900),'client')
        expected = bench_slots(1536,864)
        strip = Image.new('RGB',(1536,86),'#03131a')
        draw = ImageDraw.Draw(strip)
        for x,y,w,h in expected:
            draw.line((x-4,y,x+w-5,y),fill='#424242')
        grab = Mock(side_effect=[OSError('not ready'), SimpleNamespace(size=strip.size,rgb=strip.tobytes())])
        dock.choice_capture = lambda: SimpleNamespace(grab=grab)
        with patch.object(overlay.HEAVY_WORK,'allow',return_value=True):
            self.assertEqual(dock._bench_layout(target,False,1),expected)
            grab.assert_not_called()
            self.assertEqual(dock._bench_layout(target,True,2),expected)
            self.assertEqual(dock._bench_layout(target,True,2.12),expected)
            restored = dock._bench_layout(target,True,2.19)
            self.assertEqual(restored,tuple((x-4,y,w,h) for x,y,w,h in expected))
            self.assertEqual(dock._bench_layout(target,True,8),restored)
            self.assertEqual(grab.call_count,2)

    def test_bad_grabs_are_bounded_and_never_sample_a_background_app(self):
        import overlay
        dock = object.__new__(overlay.Shower)
        dock.draft_slot_layout = None
        target = (99,(0,0,1024,768),'client')
        grab = Mock(side_effect=OSError('not ready'))
        dock.choice_capture = lambda: SimpleNamespace(grab=grab)
        with patch.object(overlay.HEAVY_WORK,'allow',return_value=False):
            self.assertFalse(dock._bench_layout(target,True,0))
            grab.assert_not_called()
        with patch.object(overlay.HEAVY_WORK,'allow',return_value=True):
            for i in range(1,301):
                self.assertFalse(dock._bench_layout(target,True,i/10))
            self.assertEqual(grab.call_count,4)
            dock._bench_layout(target,False,31)
            self.assertEqual(grab.call_count,4)
            dock._bench_layout(target,True,32)
            self.assertEqual(grab.call_count,5)

    def test_compact_client_routes_use_free_space_or_fit_inside(self):
        import overlay
        dock = object.__new__(overlay.Shower)
        dock.draft_right = Mock(desired=True)
        dock.panel = Mock()
        dock.panel.mon = {'top':0,'left':0,'width':1280,'height':720}
        for x, outside in ((120,True),(800,False)):
            dock.refresh_draft_right((19,(x,40,x+480,310),'client'),{'selfChampionId':119})
            im = dock.draft_right.show_image.call_args.args[0]
            dx,dy = dock.draft_right.inline_anchor
            self.assertEqual(dx>=480,outside)
            self.assertGreaterEqual(dx,0)
            self.assertLessEqual(x+dx+im.width,1280)
            self.assertLessEqual(40+dy+im.height,720)
            self.assertGreaterEqual(40+dy,0)

    def test_left_and_right_can_be_disabled_independently_without_hiding_bench(self):
        import overlay
        dock = object.__new__(overlay.Shower)
        dock.mode, dock.visit, dock.dismissed_views = 'draft', 1, {}
        dock.draft_event = {'draft':{'selfChampionId':119, 'team':[], 'bench':[40,16]}}
        dock.panel = Mock(view_kind='draft',target_hwnd=8,desired=True)
        dock.panel.mon = {'left':0,'top':0,'width':1960,'height':900}
        dock.draft_panel = dock.draft_layout = dock.draft_slot_layout = None
        dock.draft_art = dock.draft_painted = None
        dock.content_scale = lambda *unused: 861/720
        dock.frame_target = (8,(430,0,1957,861),'client')
        dock.draft_right = Mock(desired=True)
        with (patch.object(overlay, 'foreground', return_value=0),
              patch.object(overlay,'Panel',return_value=Mock(**{'show_decoration.return_value':True})),
              patch.object(draft,'render_rail',return_value=Image.new('RGBA',(430,861))) as rail):
            dock.settings = overlay.GamePreferences(draft_team_enabled=False)
            dock.refresh_draft(force=True)
            dock.panel.hide.assert_called_once()
            dock.draft_panel.show_decoration.assert_called_once()
            dock.draft_right.show_image.assert_called_once()
            rail.assert_not_called()
            dock.settings = overlay.GamePreferences(draft_routes_enabled=False)
            dock.refresh_draft(force=True)
            dock.draft_right.hide.assert_called_once()
            dock.panel.show_image.assert_called_once()
            dock.draft_panel.hide.assert_not_called()

    def test_initial_offer_only_paints_card_readings_when_available(self):
        import overlay

        target = (8, (430, 0, 1957, 861), 'client')
        dock = object.__new__(overlay.Shower)
        dock.mode, dock.visit, dock.dismissed_views = 'draft', 3, {}
        dock.frame_target = target
        dock.panel = Mock(view_kind='draft', target_hwnd=8, desired=False)
        dock.panel.mon = {'left': 0, 'top': 0, 'width': 1960, 'height': 900}
        dock.draft_right = dock.draft_panel = dock.draft_layout = dock.draft_slot_layout = None
        dock.content_scale = lambda *args: 861/720
        dock.choice_capture = Mock(side_effect=OSError('capture unavailable'))
        readings = Image.new('RGBA', (590, 18), '#fff2df')
        dock.draft_initial = Mock(scope=(target, (54, 74, 777)))
        dock.draft_initial.find.side_effect = [None, (readings, (440, 548)), None]
        decoration = Mock(desired=True, visible=True, **{'show_decoration.return_value': True})
        dock.draft_event = {'draft': {'initialSelectionPending': True, 'initialChoices': [74, 777, 54],
                                      'bench': [427], 'team': [{'championId': 427}]}}

        with (patch.object(overlay, 'foreground', return_value=8),
              patch.object(overlay, 'Panel', return_value=decoration),
              patch('draft_sheet_views.render_right', return_value=None) as right,
              patch.object(dock, 'paint_panel', return_value=True) as paint):
            dock.refresh_draft(force=True)
            paint.assert_not_called()
            decoration.show_decoration.assert_not_called()
            dock.refresh_draft()
            decoration.show_decoration.assert_called_once_with(readings)
            self.assertEqual(decoration.inline_anchor, (440, 548))
            dock.refresh_draft(force=True)
            decoration.hide.assert_called_once()
            paint.assert_not_called()
            # A session arriving before its first roster also keeps the rail hidden.
            dock.draft_event = {'state': 'champ_select'}
            dock.refresh_draft(force=True)
            paint.assert_not_called()
            right.assert_not_called()
            dock.draft_event = {'draft': {'initialSelectionPending': False, 'selfChampionId': 777}}
            dock.refresh_draft(force=True)
            self.assertIs(paint.call_args.args[0], dock.panel)

    def test_background_refresh_does_not_restore_the_rail_for_an_initial_offer(self):
        import overlay

        dock = object.__new__(overlay.Shower)
        dock.mode = 'draft'
        dock.panel = Mock(visible=True, desired=True, backgrounded=True)
        dock.draft_right = None
        dock.draft_panel = Mock(visible=True, desired=True)
        old = {'initialSelectionPending': True, 'initialChoices': [74, 777, 54]}
        dock.draft_event = {'draft': old}
        new = {**old, 'bench': [427], 'team': [{'championId': 427}]}
        with patch.object(dock, 'paint_panel') as paint:
            self.assertTrue(dock.refresh_retained_draft({'draft': new}))
            dock.panel.hide.assert_called_once()
            paint.assert_not_called()
            dock.draft_panel.hide.assert_not_called()

    def test_highlight_requires_a_unique_known_winner(self):
        by_id = {11: {'wr': .54}, 22: {'wr': .51}, 33: {'wr': .54}}
        with patch.object(draft, 'hero_stats', side_effect=lambda identifier: by_id.get(identifier, {})):
            self.assertEqual(draft.bench_leader((22,11)),11)
            self.assertEqual(draft.bench_leader((11,22)),11)
            self.assertIsNone(draft.bench_leader((11,33)))
            self.assertIsNone(draft.bench_leader((11,44)))
            self.assertIsNone(draft.bench_leader(()))

    def test_bench_shows_colored_corner_rank_without_a_winner_frame(self):
        frames = ((421,11,60,60),(491,11,60,60))
        sample = {'wr': .469, 'rank': 169, 'total': 173, 'games': 4000}
        self.assertTrue(draft.bench_can_attach(frames,861))
        calls = []
        original = ImageDraw.ImageDraw.text
        def paint(draw,point,value,**kwargs):
            calls.append((point,value,kwargs))
            return original(draw,point,value,**kwargs)
        with patch.object(draft, 'hero_stats', return_value=sample), \
             patch.object(ImageDraw.ImageDraw,'text',paint):
            image, (left,top) = draft.render_bench((40,16),frames,40,861)
        self.assertLessEqual(image.height+top,82)
        alpha = image.getchannel('A')
        self.assertEqual([value for _,value,_ in calls], ['169','169'])
        for ((cx,cy),_,kwargs),(x,y,w,h) in zip(calls,frames,strict=True):
            self.assertGreaterEqual(kwargs['font'].size,20)
            self.assertEqual(kwargs['anchor'],'lb')
            self.assertEqual(kwargs['fill'],'#eb5153')
            self.assertEqual((cx+left,cy+top),(x-4,y+h+4))
            self.assertIsNone(alpha.crop((x+2-left,y+2-top,x+w-2-left,y+41-top)).getbbox())
            self.assertIsNotNone(alpha.crop((x-6-left,y+h-top,x+w-2-left,image.height)).getbbox())
        self.assertEqual(alpha.getpixel((491+3-left,11+3-top)),0)
        self.assertEqual(alpha.getpixel((421-left,11+25-top)),0)

    def test_rank_colors_use_full_pool_and_ignore_unreliable_stats(self):
        stats = {'rank': 1, 'total': 173, 'wr': .52, 'games': 8000}
        for first, last, color in ((1,17,'#62ff82'), (18,51,'#9cddaa'), (52,121,'#f6c350'),
                                   (122,155,'#fa9494'), (156,173,'#eb5153')):
            for rank in (first, last):
                self.assertEqual(draft.rank_ink(dict(stats, rank=rank)), color)
        for bad in ({'rank':0}, {'rank':174}, {'rank':True}, {'total':None}, {'games':0},
                    {'wr':None}, {'wr':1.1}, {'wr':float('nan')}):
            self.assertIsNone(draft.rank_ink({**stats, **bad}))

    def test_frame_setting_matches_rank_colors_and_preserves_empty_slots(self):
        from playbook_overlay import GamePreferences, read_game_settings

        frames = ((421,11,60,60),(491,11,60,60),(561,11,60,60))
        def stats(hero):
            return {'rank': 2 if hero == 40 else 169, 'total': 173, 'games': 6000, 'wr': .5}
        with TemporaryDirectory() as folder, patch.object(draft, 'hero_stats', side_effect=stats):
            path = Path(folder)/'settings.json'
            self.assertEqual(read_game_settings(path), GamePreferences())
            for invalid in ('{', '[]', '{"draft_rank_frame":1,"draft_rank_frame_width":6}',
                            '{"draft_rank_enabled":0,"draft_rank_frame_width":true}'):
                path.write_text(invalid, encoding='utf8')
                self.assertEqual(read_game_settings(path), GamePreferences())
            for width in range(1, 6):
                path.write_text('{"draft_rank_frame":true,"draft_rank_frame_width":%d}' % width,
                                encoding='utf-8-sig')
                settings = read_game_settings(path)
                self.assertTrue(settings.draft_rank_enabled)
                self.assertTrue(settings.draft_rank_frame)
                image, (left, top) = draft.render_bench((40, 16, 0), frames, 40, 861,
                                                        frame_width=settings.draft_rank_frame_width)
                for x, color in ((421, (98,255,130,255)), (491, (235,81,83,255))):
                    self.assertEqual(image.getpixel((x-left+width-1, 30-top)), color)
                    self.assertEqual(image.getpixel((x-left+width, 30-top))[3], 0)
                self.assertEqual(image.getpixel((561-left, 30-top))[3], 0)

    def test_same_bench_toggles_rank_and_frame_independently_without_repainting_rails(self):
        import overlay

        dock = object.__new__(overlay.Shower)
        dock.mode, dock.visit, dock.dismissed_views = 'draft', 1, {}
        dock.draft_event = {'draft': {'selfChampionId': 119, 'team': [], 'bench': [40]}}
        dock.panel = Mock(view_kind='draft', target_hwnd=8, desired=True)
        dock.panel.mon = {'left': 0, 'top': 0, 'width': 1960, 'height': 900}
        dock.draft_panel = dock.draft_layout = dock.draft_slot_layout = None
        dock.draft_art = dock.draft_painted = None
        dock.content_scale = lambda *unused: 861/720
        dock.frame_target = (8, (430, 0, 1957, 861), 'client')
        dock.draft_right = Mock(desired=True)
        top = Mock(desired=True, **{'show_decoration.return_value': True})
        sample = {'rank': 2, 'total': 173, 'games': 6000, 'wr': .52}
        with (TemporaryDirectory() as folder, patch.object(overlay, 'foreground', return_value=0),
              patch.object(overlay, 'Panel', return_value=top), patch.object(draft, 'hero_stats', return_value=sample),
              patch.object(draft, 'render_rail', return_value=Image.new('RGBA', (430,861))) as rail):
            path = Path(folder)/'settings.json'
            for enabled, width in ((True, 0), (False, 2), (False, 4), (True, 4), (False, 0), (True, 0)):
                with self.subTest(enabled=enabled, width=width):
                    path.write_text('{"draft_rank_enabled":%s,"draft_rank_frame":%s,"draft_rank_frame_width":%d}'
                                    % (str(enabled).lower(), str(bool(width)).lower(), width or 2), encoding='utf-8-sig')
                    dock.settings = overlay.read_game_settings(path)
                    top.reset_mock()
                    dock.refresh_draft()
                    if not enabled and not width:
                        top.hide.assert_called_once()
                        top.show_decoration.assert_not_called()
                        self.assertIsNone(dock.draft_frames)
                        continue
                    top.show_decoration.assert_called_once()
                    alpha = top.show_decoration.call_args.args[0].getchannel('A')
                    left, upper = top.inline_anchor
                    self.assertEqual(sum(alpha.getpixel((419-left+x,30-upper)) > 0 for x in range(6)), width)
                    self.assertEqual(bool(alpha.crop((0,72-upper,alpha.width,alpha.height)).getbbox()), enabled)
            rail.assert_called_once()
            dock.draft_right.show_image.assert_called_once()
            dock.panel.hide.assert_not_called()
            dock.draft_right.hide.assert_not_called()

            # If placement is unsafe, only an enabled rank may fall back to the left rail.
            dock.frame_target = (8, (430, 0, 1957, 900), 'client')
            dock.refresh_draft()
            self.assertEqual(rail.call_args.kwargs['bench_fallback'], (40,))
            dock.settings = overlay.GamePreferences(draft_rank_enabled=False, draft_rank_frame=True)
            dock.refresh_draft()
            self.assertEqual(rail.call_args.kwargs['bench_fallback'], ())

    def test_rail_square_edges_tier_colors_and_shared_rank_ink(self):
        stats = {'rank': 17, 'total': 173, 'wr': .554, 'games': 8000, 'name': '德莱文'}
        draft_event = {'draft': {'selfChampionId':119, 'team':[{'championId':119,'isSelf':True}]}}
        with patch.object(draft, 'hero_stats', return_value=stats), \
             patch.object(ui.Canvas, 'text', autospec=True, side_effect=ui.Canvas.text) as calls:
            image = draft.render_rail(draft_event, 1)
        for x in (0, image.width-1):
            for y in (0, image.height-1):
                self.assertEqual(image.getpixel((x,y)), ui.BRASS)
        self.assertEqual(len({image.getpixel((10,y)) for y in (540,599,658)}), 3)
        matched = [args.args[5] for args in calls.call_args_list
                   if args.args[3] in ('55.4%', '第 17 / 173 位', '第', 17)]
        self.assertEqual(matched, ['#62ff82']*5)

    def test_small_bench_checks_timer_and_only_logs_anonymous_changes(self):
        import overlay
        from draft_bench_geometry import bench_slots
        dock = object.__new__(overlay.Shower)
        dock.mode, dock.visit, dock.dismissed_views = 'draft', 1, {}
        dock.frame_target = (8, (320, 0, 1344, 576), 'client')
        dock.panel = Mock(view_kind='draft', target_hwnd=8, desired=True)
        dock.panel.mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
        dock.draft_event = {'draft': {'selfChampionId': 119, 'bench': [40, 16], 'team': []}}
        dock.draft_panel = dock.draft_layout = dock.draft_slot_layout = None
        dock.draft_art = dock.draft_painted = None
        dock.content_scale = lambda *unused: .8
        dock.refresh_draft_right = Mock()
        dock.paint_panel = Mock()
        dock.choice_capture = Mock()
        dock.settings = overlay.GamePreferences(draft_rank_frame=True, draft_team_enabled=False)
        top = Mock(desired=True, visible=True, **{'show_decoration.return_value': True})
        strip = Image.new('RGB', (1024,58), '#010101')
        stats = {'rank': 173, 'total': 173, 'games': 123, 'wr': .4}
        with (patch.object(overlay, 'foreground', return_value=8),
              patch.object(overlay, 'Panel', return_value=top),
              patch.object(overlay, 'HEAVY_WORK', Mock(**{'allow.return_value': True})),
              patch.object(overlay, '_capture_rgb', return_value=strip),
              patch.object(overlay, 'log') as report,
              patch.object(draft, 'hero_stats', return_value=stats),
              patch.object(draft, 'render_rail', return_value=Image.new('RGBA',(288,576))) as rail):
            dock.refresh_draft()
            dock.refresh_draft(force=True)
            report.assert_called_once_with('draft-bench size=1024x576 count=2 status=ok')
            self.assertEqual(top.show_decoration.call_count, 2)
            self.assertTrue(dock.draft_frames)
            top.show_decoration.return_value = False
            dock.refresh_draft(force=True)
            report.assert_called_with('draft-bench size=1024x576 count=2 status=hidden')
            top.show_decoration.return_value = True
            dock.refresh_draft()
            report.assert_called_with('draft-bench size=1024x576 count=2 status=ok')

            # The measured row ends too close to the timer. Never fall back to
            # guessed coordinates when we measured an actual collision.
            dock.draft_slot_layout = None
            dock.settings = overlay.GamePreferences(draft_rank_frame=True)
            for x,_,w,_ in bench_slots(1024,576):
                ImageDraw.Draw(strip).line((x,10,x+w-1,10), fill='#444444')
            dock.refresh_draft()
            report.assert_called_with('draft-bench size=1024x576 count=2 status=unsafe')
            self.assertIsNone(dock.draft_frames)
            self.assertEqual(rail.call_args.kwargs['bench_fallback'], (40,16))
            top.hide.assert_called_once()
            dock.settings = overlay.GamePreferences(draft_rank_enabled=False)
            dock.refresh_draft()
            report.assert_called_with('draft-bench size=1024x576 count=2 status=disabled')
            dock.draft_event['draft']['bench'] = []
            dock.refresh_draft()
            report.assert_called_with('draft-bench size=1024x576 count=0 status=none')

    def test_small_corner_labels_stay_clear_of_timer_and_neighbouring_slots(self):
        from draft_bench_geometry import bench_slots
        def stats(rank):
            return {'rank': rank, 'total': 173, 'games': 300, 'wr': .51}
        with patch.object(draft,'hero_stats',side_effect=stats):
            for w,h in ((1024,576),(1060,596),(1152,648),(1226,692),(1280,720)):
                frames = bench_slots(w,h)
                for enabled, width in ((True,5),(False,5),(True,0)):
                    with self.subTest(size=(w,h), rank=enabled, border=width):
                        image, (l,t) = draft.render_bench((1,10,99,100,173)*2, frames, None, h,
                                                           rank_enabled=enabled, frame_width=width)
                        alpha = image.getchannel('A')
                        self.assertLessEqual(t+alpha.getbbox()[3], h*82//861-2)
                        for x,y,a,b in frames:
                            self.assertEqual(bool(alpha.getpixel((x-l,y-t))), bool(width))
                            ink = alpha.crop((x-l-3,y-t+b,x-l+a,y-t+b+5))
                            self.assertEqual(bool(ink.getbbox()), enabled)

    def test_layout_fits_before_native_timer_at_supported_scales(self):
        for frames,height in [(((421,11,60,60),),861),(((353,9,50,50),),720)]:
            with self.subTest(height=height):
                self.assertTrue(draft.bench_can_attach(frames,height))
                image,(_,top) = draft.render_bench((34,),frames,None,height)
                self.assertLessEqual(top+image.height,height*82//861)
        self.assertFalse(draft.bench_can_attach(((315,10,45,45),),620))

    def test_rail_has_five_rows_and_rune_reference_without_a_route(self):
        own = {'wr': .542, 'name': '娑娜', 'rank': 10, 'total': 173}
        team = [{'championId': i, 'isSelf': i == 37} for i in (51,134,11,902,37)]
        event = {'draft': {'team': team, 'selfChampionId':37, 'bench': []},
                 'winrate': {'topRanked':{'silver':{'rows':[{'id':3051, 'name':'蓝色屏障','wr':.58}]}}}}
        with patch.object(draft, 'hero_stats', return_value=own):
            image = draft.render_rail(event,861/720)
        self.assertEqual(image.size,(430,861))
        texts = [row['text'] for row in ui.CAPTURE_METRICS[-1]['bounds']]
        self.assertIn('5楼 · 你',texts)
        self.assertIn('蓝色屏障',texts)
        self.assertIn('同档胜率差（PT）',texts)
        self.assertNotIn('展开玩法',texts)
        self.assertNotIn('Alt+B',texts)

    def test_current_hero_gets_three_ranked_runes_per_row_without_filtering(self):
        from game_playbook import _champion_routes
        self.assertTrue(_champion_routes(901))
        ranked = {tier: {'rows': [
            {'name': label + str(rank), 'wr': .58, 'deltaTierMean': .041, 'games': 12000}
            for rank in range(1, 7)
        ]} for tier, label in draft.data.TIERS.items()}
        event = {'draft': {'selfChampionId': 901, 'team': []}, 'winrate': {'topRanked': ranked}}
        draft.render_rail(event, 1)
        labels = [row['text'] for row in ui.CAPTURE_METRICS[-1]['bounds']]
        self.assertIn('符文参考', labels)
        self.assertNotIn('玩法速览', labels)
        for tier in draft.data.TIERS.values():
            for rank in range(1, 4):
                self.assertIn(tier + str(rank),labels)
            self.assertNotIn(tier+'4',labels)
        positions = {entry['text']: entry['box'] for entry in ui.CAPTURE_METRICS[-1]['bounds']}
        previous_y = 0
        for tier in ('棱彩', '金色', '银色'):
            boxes = [positions[tier+str(i)] for i in range(1,4)]
            self.assertGreater(boxes[0][1], previous_y)
            previous_y = boxes[0][1]
            for left, right in zip(boxes, boxes[1:]):
                self.assertEqual(left[1], right[1])
                self.assertLess(left[2], right[0])
        self.assertEqual(labels.count('+4.1'),9)
        self.assertEqual(labels.count('同档胜率差（PT）'),1)
        self.assertNotIn('58.0%',labels)
        from draft_sheet_views import rune_controls
        self.assertEqual(rune_controls(1),{})

    def test_three_rune_layouts_fit_long_names_and_move_the_bench_control(self):
        from draft_sheet_views import RUNE_LAYOUTS, RUNE_TEXT_SIZE, rune_controls
        event = {'draft': {'selfChampionId': 22, 'team': []},
                 'winrate': {'topRanked': {tier: {'rows': [
                     {'name': '纯粹主义者 - 术师', 'deltaTierMean': value}
                     for value in (None, -.125, .149, 0)
                 ]} for tier in draft.data.TIERS}}}
        for scale in (.65, 1, 1.5):
            renders = set()
            for layout in RUNE_LAYOUTS:
                with self.subTest(layout=layout, scale=scale):
                    with patch.object(ui.Canvas, 'text', autospec=True, side_effect=ui.Canvas.text) as paint:
                        image = draft.render_rail(event, scale, bench_fallback=(11,), rune_layout=layout)
                    entries = [call.args for call in paint.call_args_list
                               if call.args[2] > 520 and (call.args[3] in ('—', '-12.5', '+14.9')
                                                          or call.args[3].startswith('纯粹'))]
                    self.assertEqual(len(entries), 18)
                    self.assertEqual({args[4] for args in entries}, {RUNE_TEXT_SIZE})
                    renders.add(image.tobytes())
                    rows = ui.CAPTURE_METRICS[-1]['bounds']
                    for item in rows:
                        if item['box'][1] > 500:
                            self.assertGreaterEqual(item['box'][0], 6)
                            self.assertLessEqual(item['box'][2], 354)
                            self.assertLess(item['box'][3], 715)
                    labels = [item['text'] for item in rows]
                    self.assertIn('查看备选席  ›', labels)
                    self.assertNotIn('展开玩法', labels)
                    box = next(item['box'] for item in rows if item['text']=='查看备选席  ›')
                    l,t,r,b = rune_controls(scale, bench=True)['draft-bench-toggle']
                    self.assertGreaterEqual(round(box[0]*scale), l)
                    self.assertLessEqual(round(box[2]*scale), r)
                    self.assertGreaterEqual(round(box[1]*scale), t)
                    self.assertLessEqual(round(box[3]*scale), b)
            self.assertEqual(len(renders), 3)


    def test_right_book_fits_chroma_and_switches_real_routes(self):
        from draft_sheet_views import render_right
        from game_playbook import _champion_routes
        import overlay
        dock = object.__new__(overlay.Shower)
        dock.panel = Mock()
        target = (101,(0,0,1226,692),'client')
        with patch.object(overlay, 'Panel',return_value=Mock()) as panel:
            dock.refresh_draft_right(target,{'selfChampionId':22})
            win=panel.return_value
            original=win.show_image.call_args.args[0]
            self.assertEqual(win.inline_anchor,(1226-original.width,34))
            original_controls = win.show_image.call_args.kwargs['hotspots']
            first = original_controls['draft-route-0']
            self.assertGreaterEqual(win.inline_anchor[0]+first[0],922)
            self.assertEqual(len(win.show_image.call_args.kwargs['hotspots']),len(_champion_routes(22)))
            dock.draft_route=1
            dock.refresh_draft_right(target,{'selfChampionId':22})
            self.assertNotEqual(original.tobytes(),win.show_image.call_args.args[0].tobytes())
            controls = win.show_image.call_args.kwargs['hotspots']
            self.assertEqual(win.inline_anchor,(1226-original.width,34))
            self.assertEqual(controls['draft-route-0'][1],0)
            self.assertEqual(controls['draft-route-1'][1],controls['draft-route-0'][3]+4)
            dock.refresh_draft_right(target,{'selfChampionId':22,'opponentsVisible':True})
            win.hide.assert_called()
            dock.refresh_draft_right(target,{'selfChampionId':11})
            self.assertEqual(dock.draft_route,0)
            for key,rect in win.show_image.call_args.kwargs['hotspots'].items():
                self.assertEqual(rect[2],win.show_image.call_args.args[0].width)
                self.assertLessEqual(rect[3],win.show_image.call_args.args[0].height)
        self.assertIsNone(render_right(999999,0,1))

    def test_draven_keeps_route_order_and_opens_directly_under_active_title(self):
        from draft_sheet_views import render_right

        from game_playbook import _champion_routes
        routes = _champion_routes(119)
        self.assertEqual([r['title'] for r in routes], ['居家办公流德莱文', '弹跳蜜蜂流', '大腕爆杀流', '高胜率组合'])
        keys = [f'draft-route-{i}' for i in range(len(routes))]
        original, _ = render_right(119,0,1)
        for selected in range(len(routes)):
            with self.subTest(selected=selected):
                image, controls = render_right(119,selected,1)
                self.assertEqual(list(controls),keys)
                self.assertEqual(controls[keys[0]][1],0)
                self.assertEqual(image.width,original.width)
                self.assertGreaterEqual(image.getpixel((100,controls[keys[selected]][3]+10))[3],250)
                if selected:
                    self.assertNotEqual(original.crop((0,0,image.width,40)).tobytes(),
                                        image.crop((0,0,image.width,40)).tobytes())
                for i,key in enumerate(keys):
                    _, top, _, bottom = controls[key]
                    self.assertEqual(bottom-top,35 if i==selected else 27)
                    next_top = controls[keys[i+1]][1] if i+1<len(keys) else image.height
                    if i==selected:
                        self.assertGreater(next_top-bottom,4)
                        pixel = image.getpixel((image.width-2,top+13))
                        for channel, gold in zip(pixel,(200,170,110)):
                            self.assertAlmostEqual(channel,gold,delta=3)
                    else:
                        self.assertEqual(next_top-bottom,4 if i+1<len(keys) else 0)

    def test_draft_docks_flush_and_keeps_bench_ink_across_a_reroll(self):
        import overlay
        dock = object.__new__(overlay.Shower)
        dock.visit, dock.dismissed_views = 3, {}
        dock.draft_event = {'draft':{'selfChampionId':37,'team':[],'bench':[40,16]}}
        dock.panel = Mock(view_kind='draft',target_hwnd=8)
        dock.panel.mon = {'left':0,'top':0,'width':1960,'height':900}
        dock.draft_panel, dock.draft_layout = None,None
        dock.draft_art, dock.draft_painted = None, None
        dock.draft_slot_layout = None
        dock.content_scale = lambda *unused: 861/720
        strip = Image.new('RGB',(1527,86),(9,11,15))
        # The portrait interiors are completely obscured by the native cooldown.
        grab = Mock(return_value=SimpleNamespace(size=strip.size,rgb=strip.tobytes()))
        dock.choice_capture = lambda: SimpleNamespace(grab=grab)
        frames=((419,12,60,60),(489,12,60,60))
        with (patch.object(overlay,'foreground_target',return_value=(8,(430,0,1957,861),'client')) as target,
              patch.object(overlay.HEAVY_WORK,'allow',return_value=True),
              patch.object(draft, 'hero_stats', side_effect=lambda hero: {'wr': {40:.58,16:.51,12:.63}[hero]}),
              patch.object(overlay,'Panel',return_value=Mock(**{'show_decoration.return_value':True})), 
              patch.object(draft,'render_rail',return_value=Image.new('RGBA',(430,861))) as rail):
            dock.refresh_draft(force=True)
            self.assertEqual(dock.panel.inline_anchor,(-430,0))
            self.assertEqual(dock.panel.show_image.call_args.args[0].size,(430,861))
            dismiss=dock.panel.show_image.call_args.kwargs['hotspots']['dismiss']
            self.assertLessEqual(dismiss[2],430)
            self.assertTrue(dock.draft_panel.show_decoration.called)
            self.assertEqual(dock.draft_art[0][:3],((40,16),frames,40))
            dock.draft_event['draft']['bench'] = [12,16]
            dock.refresh_draft(force=True)
            self.assertEqual(dock.draft_art[0][:3],((12,16),frames,12))
            self.assertEqual(rail.call_args.kwargs['bench_fallback'],())
            dock.draft_panel.hide.assert_not_called()
            grab.assert_called_once()
            dock.visit = 4
            dock.draft_event['draft']['bench'] = [12,40]
            dock.refresh_draft(force=True)
            self.assertEqual(dock.draft_art[0][2],12)
            dock.draft_panel.hide.assert_not_called()
            target.return_value=(8,(8,0,1535,861),'client')
            dock.refresh_draft(force=True)
            self.assertEqual(dock.draft_rail_slot,'ranks')
            self.assertIsNone(dock.panel.inline_anchor)  # team is empty, no stale data to show
            self.assertEqual(dock.draft_frames,frames)
            grab.assert_called_once()
            target.return_value=(8,(8,0,1535,1000),'client')
            dock.refresh_draft(force=True)
            self.assertEqual(dock.draft_rail_slot,'ranks')
            self.assertFalse(dock.draft_frames)
            self.assertEqual(rail.call_args.kwargs['bench_fallback'],())


if __name__ == '__main__':
    unittest.main()
