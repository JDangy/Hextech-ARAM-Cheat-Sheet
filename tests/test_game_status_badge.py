import unittest
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parent
sys.path.extend([str(PROJECT/'src'), str(PROJECT/'standalone-build/payload/mvp/vision')])
from game_status_badge import (
    GameStatusBadge, hud_anchor, hud_image, match_status, route_hud_anchor, route_hud_image,
)
from overlay_policy import DisplayPolicy


class BadgeTest(unittest.TestCase):
    def test_fixed_score_ignores_legacy_preference(self):
        from playbook_overlay import read_game_preferences
        import json
        with TemporaryDirectory() as directory:
            path = Path(directory)/'settings.json'
            self.assertEqual(read_game_preferences(path)[-1], 'score')
            for value in [True, False, None, [], {}, 'top', 'score', 'fps', 'entry']:
                path.write_text(json.dumps(dict(game_badge_identity=True, game_badge_position=value)), encoding='utf-8')
                self.assertEqual(read_game_preferences(path)[-1], 'score')
                self.assertEqual(read_game_preferences(path, with_audio=True)[-2:], ('score', True))

    def test_fixed_score_and_entry_are_visible_together(self):
        from unittest.mock import MagicMock
        panes = [MagicMock(visible=True, backgrounded=False, desired=True) for _ in range(2)]
        with patch('win_overlay.Panel', side_effect=panes) as constructor:
            badge = GameStatusBadge()
            policy = DisplayPolicy()
            target = (20,(-800,10,3040,2170),'game')
            badge.update(target,policy,10,True)
            for pane, slot in zip(panes, ('score', 'entry')):
                image = pane.show_image.call_args.args[0]
                self.assertEqual(pane.inline_anchor,route_hud_anchor(slot,(3840,2160),image.size))
                self.assertIs(image,route_hud_image(slot,'运行中',1)[0])
                self.assertGreater(pane.inline_anchor[0], 2600)
            badge.update(target,policy,11,True)
            self.assertEqual(panes[0].show_image.call_count,1)
            self.assertEqual(constructor.call_count,2)
            self.assertEqual(panes[1].show_image.call_count,1)
            badge.update(target,policy,11.5,True,focused=False)
            badge.update(target,policy,12,False)
            for pane in panes:
                pane.tick.assert_called_once_with(allow_background=True)
                pane.hide.assert_called_once()
            self.assertIsNone(badge.key)
            self.assertIsNone(badge.entry_key)
            badge.close()
            for pane in panes:
                pane.close.assert_called_once()

    def test_top_is_invariant_when_changing_routes_and_never_receives_input(self):
        for pos in ('score','fps'):
            for w,h in [(1280,720),(1920,1080),(2560,1440),(3840,2160),(3440,1440),(1024,768)]:
                k = min(h/2160,w/2880)
                for label in ('运行中','识别中','选卡中'):
                    status, no_button = route_hud_image(pos,label,k)
                    self.assertIsNone(no_button)
                    for route in (('随发牌',None),('居家办公',3132),('这是一个超出长度限制的完整套路名称',3018)):
                        image, button = route_hud_image(pos,label,k,route,True,True)
                        self.assertIs(image,status)
                        self.assertIsNone(button)
                    x,y = route_hud_anchor(pos,(w,h),status.size)
                    self.assertGreater(x,w/2)
                    self.assertGreaterEqual(y,0)
                    self.assertLess(x+status.width,w)

    def test_route_id_priority_and_entry_safety(self):
        from route_progress import primary_rune_id
        route = dict(runes=[{'id':3132},{'id':1048}],backup=[{'id':3018}])
        self.assertEqual(primary_rune_id(route),3132)
        self.assertEqual(primary_rune_id(dict(route,primaryRuneId=1048)),1048)
        self.assertEqual(primary_rune_id(dict(route,primaryRuneId=True)),3132)
        self.assertEqual(primary_rune_id(dict(route,runes=[])),3018)
        self.assertIsNone(primary_rune_id({}))
        import panel_tactical
        from game_status_badge import _entry_image
        _entry_image.cache_clear()
        panel_tactical.icon.cache_clear()
        self.addCleanup(_entry_image.cache_clear)
        self.addCleanup(panel_tactical.icon.cache_clear)
        assets = panel_tactical.asset_root()
        if not (assets/'aug/3132.png').is_file():
            assets = PROJECT/'standalone-build/payload/dist/assets'
        with patch.object(panel_tactical,'asset_root',return_value=assets):
            neutral=route_hud_image('entry','运行中',1)[0]
            self.assertIs(route_hud_image('entry','运行中',1,('随发牌',None))[0],neutral)
            crown,btn=route_hud_image('entry','运行中',1,('居家办公',3132))
            wrist=route_hud_image('entry','运行中',1,('大腕',3018))[0]
            self.assertIsNone(btn)
            self.assertEqual(crown.size,(84,84))
            self.assertTrue(crown.tobytes() != neutral.tobytes())
            self.assertTrue(crown.tobytes() != wrist.tobytes())
            self.assertEqual(route_hud_anchor('entry',(3840,2160),crown.size),(3742,414))
            for art in (crown,neutral,wrist):
                self.assertEqual(art.getpixel((74,74))[:3],(104,214,152))

    def test_entry_switch_and_expiry_do_not_repaint_the_top(self):
        from unittest.mock import MagicMock
        top,entry = [MagicMock(visible=True,backgrounded=False,desired=True) for _ in range(2)]
        policy=DisplayPolicy()
        policy.update_state(dict(state='in_game',heroId=119,gameMode='KIWI'),1)
        badge=GameStatusBadge()
        target=(1,(0,0,3840,2160),'game')
        with patch('win_overlay.Panel',side_effect=[top,entry]):
            for rune_id in [3132,3132,3018]:
                badge.set_route(('已关注',rune_id))
                badge.update(target,policy,1.3,True)
                self.assertEqual(badge.entry_key[-1],rune_id)
            self.assertEqual(entry.show_image.call_count,2)
            badge.update(target,policy,policy.STATE_TTL+3,True)
            self.assertIsNone(badge.entry_key[-1])
            self.assertEqual(top.show_image.call_count,1)
            badge.update(target,policy,1.5,True)
            badge.ended_at=1.6
            badge.update(target,policy,1.7,True)
            self.assertIsNone(badge.entry_key[-1])
            badge.update((1,(0,0,0,0),'game'),policy,1.8,True)
            for pane in (top,entry):
                pane.hide.assert_called_once()

    def test_unselected_entry_opens_once_only_while_live_and_focused(self):
        from unittest.mock import MagicMock
        top, entry = [MagicMock(visible=True, backgrounded=False, desired=True) for _ in range(2)]
        policy = DisplayPolicy()
        policy.update_state(dict(state='in_game', heroId=119, gameMode='KIWI'), 1)
        target = (3, (0, 0, 1920, 1080), 'game')
        badge = GameStatusBadge()
        badge.set_route(('随发牌', None))
        with patch('win_overlay.Panel', side_effect=[top, entry]):
            badge.update(target, policy, 1.1, True)
            self.assertNotIn('hotspots', top.show_image.call_args.kwargs)
            self.assertEqual(entry.show_image.call_args.kwargs['hotspots'], {'open-book': (2,2,40,40)})
            entry.take_actions.side_effect = [['open-book'], [], ['open-book'], [], [], []]
            self.assertTrue(badge.take_book_click())
            self.assertFalse(badge.take_book_click())
            badge.update(target, policy, 1.2, True, focused=False)
            self.assertFalse(badge.take_book_click())
            self.assertNotIn('hotspots', entry.show_image.call_args.kwargs)
            badge.update(target, policy, 1.3, True)
            self.assertIn('hotspots', entry.show_image.call_args.kwargs)
            self.assertFalse(badge.take_book_click())
            policy.suppressed = True
            badge.update(target, policy, 1.4, True)
            # The manual entry stays available when automatic recommendations are hidden.
            self.assertIn('hotspots', entry.show_image.call_args.kwargs)
            policy.suppressed = False
            badge.update(target, policy, policy.STATE_TTL+3, True)
            self.assertNotIn('hotspots', entry.show_image.call_args.kwargs)
            self.assertEqual(top.show_image.call_count, 1)

    def test_native_entry_region_and_click_delivery_without_focusing_window(self):
        import ctypes
        from ctypes import wintypes as wt
        import win_overlay as win
        badge = GameStatusBadge()
        panel = badge.entry_panel = win.Panel({}, decorative=True)
        self.addCleanup(badge.close)
        panel.size = (84, 84)
        # Create a real Win32 control but keep it hidden throughout the test.
        with patch.object(panel, '_position_controls'):
            panel._set_controls({'open-book': (4, 4, 80, 80)})
        hwnd, = panel._controls
        region = win.g32.CreateEllipticRgn(0, 0, 1, 1)
        self.addCleanup(win.g32.DeleteObject, region)
        self.assertGreater(win.u32.GetWindowRgn(wt.HWND(hwnd), wt.HANDLE(region)), 0)
        for x,y,inside in [(38,38,True),(3,38,True),(1,1,False),(74,74,False)]:
            self.assertEqual(bool(win.g32.PtInRegion(wt.HANDLE(region), x, y)), inside)
        self.assertEqual(panel._wndproc(hwnd,win.WM_MOUSEACTIVATE,0,0),win.MA_NOACTIVATE)
        self.assertEqual(panel._wndproc(panel.hwnd,win.WM_NCHITTEST,0,0),win.HTTRANSPARENT)
        panel.visible = True
        panel.game = 12
        badge.entry_enabled = True
        with patch('win_overlay.foreground',return_value=12), patch.object(win.u32,'SetCapture'):
            for x,y,click in [(38,38,True),(74,74,False)]:
                panel._wndproc(hwnd, win.WM_LBUTTONDOWN, 0, 38 | (38<<16))
                panel._wndproc(hwnd, win.WM_LBUTTONUP, 0, x | (y<<16))
                self.assertEqual(badge.take_book_click(), click)
                self.assertFalse(badge.take_book_click())
            panel.backgrounded = True
            self.assertEqual(panel._wndproc(hwnd,win.WM_NCHITTEST,0,0),win.HTTRANSPARENT)

    def test_status_logo_text_and_neighbour_spacing(self):
        from PIL import ImageChops
        for pos, native, gap, top, side, inside in [('score',3129,90,15,28,14),('fps',3520,93,76,23,20)]:
            for k in (1/3,.5,2/3,1):
                pad=max(1,round(3*k))
                ink_h=round(side*k)
                extra=max(1,round(4*k))
                edge=ink_h+2*extra
                for label in ('运行中','识别中','选卡中'):
                    im,_=route_hud_image(pos,label,k)
                    x,y=route_hud_anchor(pos,(round(3840*k),round(2160*k)),im.size)
                    self.assertEqual(round(3840*k)-round((3840-native)*k)-(x+im.width-pad),round(gap*k))
                    self.assertEqual(y+pad+extra,round(top*k))
                    # Independently measure the tile (excluding the corner lamp)
                    # and visible ink. A transparent icon fails the corner check.
                    face=im.crop((pad,0,pad+edge,im.height))
                    text=im.crop((pad+edge+round(inside*k),0,im.width,im.height))
                    left=face.crop((0,0,edge//2,im.height)).getchannel('A')
                    bb=left.point(lambda i:255 if i>175 else 0).getbbox()
                    self.assertEqual(bb[1::2],(pad,pad+edge))
                    self.assertTrue(left.crop((0,pad,edge//2,pad+edge)).getextrema()[0]>190)
                    visible=ImageChops.multiply(text.getchannel('R'),text.getchannel('A'))
                    threshold=85 if label=='运行中' else 38
                    ink=visible.point(lambda i:255 if i>threshold else 0).getbbox()
                    self.assertEqual(ink[1::2],(pad+extra,pad+extra+ink_h))
                    if k==1:
                        self.assertEqual(bb[1]+bb[3],ink[1]+ink[3])
                        self.assertEqual(bb[3]-bb[1],36 if pos=='score' else 31)
                        if label=='运行中':
                            lamp=face.getpixel((edge-5,edge+pad-5))[:3]
                            self.assertTrue(all(abs(a-b)<=3 for a,b in zip(lamp,(104,214,152))))

    def test_inline_ink_and_frame_share_height_no_bar_and_pick_is_dim(self):
        for pos,side in [('score',28),('fps',24)]:
            image = hud_image(pos,'运行中',1)
            self.assertEqual(image.crop((0,0,side,image.height)).getbbox(),(0,2,side,side+2))
            self.assertIsNone(image.crop((side,0,side+5,image.height)).getbbox())
            for label in ('运行中','识别中','选卡中'):
                im = hud_image(pos,label,1)
                text = im.crop((side+30,0,im.width,im.height))
                channel = text.getchannel('R')
                self.assertEqual(channel.getbbox()[1::2],(2,side+2))
                self.assertEqual(channel.getextrema()[1],204 if label=='运行中' else 93)
        for w,h in [(1280,720),(1920,1080),(2560,1440),(3840,2160),(3440,1440),(1024,768)]:
            for pos in ('score','fps','entry'):
                im = hud_image(pos,'运行中',min(h/2160,w/2880))
                x,y = hud_anchor(pos,(w,h),im.size)
                self.assertTrue(w/2<x<=w-im.width and 0<=y<=h-im.height)

    def test_fresh_choice_results_and_retired_results(self):
        policy = DisplayPolicy()
        policy.update_state({'state': 'loading'}, 1)
        self.assertEqual(match_status(policy, 2), '加载中')
        self.assertEqual(match_status(policy, 20), '运行中')
        policy.observe_choice({'event':'choice_observation', 'offerId':'a', 'visible_slots': [[], [], [], []],
                               'state':'OPEN', 't':21})
        self.assertEqual(match_status(policy, 22), '识别中')
        policy.observe_choice({'event':'choice_observation', 'offerId':'a', 'visible_slots': [['甲'], [], [], []],
                               'state':'OPEN', 't':22})
        policy.advice({'offerId':'a','capturedAt':22,'slots':[['甲'],[],[],[]],'candidates':[]},22)
        self.assertEqual(match_status(policy, 23), '选卡中')
        self.assertEqual(match_status(policy, 32), '运行中')
        policy.observe_choice({'event':'choice_observation','state':'NONE','t':23.5})
        self.assertEqual(match_status(policy, 24), '运行中')

    def test_bitmap_and_window_contract(self):
        from win_overlay import Panel, u32, WS_EX_NOACTIVATE, WS_EX_TRANSPARENT
        badge = GameStatusBadge()
        pane = Panel({}, decorative=True)
        entry = Panel({}, decorative=True)
        badge.panel, badge.entry_panel = pane, entry
        try:
            style = u32.GetWindowLongW(pane.hwnd, -20)
            self.assertTrue(style & WS_EX_NOACTIVATE and style & WS_EX_TRANSPARENT)
            for h in (720,1080,1440,2160):
                rect = (-1920, 20, 0, 20+h)
                with patch.object(entry,'show_image'), patch.object(pane,'show_image') as paint:
                    badge.update((12,rect,'game'),DisplayPolicy(),1,True)
                    img = paint.call_args.args[0]
                    self.assertIs(img,route_hud_image('score','运行中',min(h/2160,1920/2880),None,False,False)[0])
                    x,y = route_hud_anchor('score',(1920,h),img.size)
                    self.assertEqual(pane.place(*img.size),(rect[0]+x,20+y))
                    pane.visible = True
                    badge.update((12,rect,'game'),DisplayPolicy(),1.4,True)
                    self.assertEqual(paint.call_count,1)
                    pane.visible = False
            self.assertIs(hud_image('score','识别中',1),hud_image('score','识别中',1))
            pane.desired = True
            with patch.object(pane,'tick') as tick:
                badge.update(None,DisplayPolicy(),2,True)
                tick.assert_called_once_with(allow_background=True)
            loading = DisplayPolicy()
            loading.update_state({'state': 'loading'}, 2)
            with patch.object(pane,'show_image') as paint:
                badge.update((12,rect,'game'),loading,2.1,True)
                paint.assert_not_called()
                self.assertFalse(pane.desired)
            pane.desired = True
            badge.update((13,(0,0,1536,864),'client'),DisplayPolicy(),2,True)
            self.assertFalse(pane.desired)
        finally:
            badge.close()
