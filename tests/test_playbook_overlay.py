"""Offline integration checks for the Draven playbook's scene and input transitions."""
from pathlib import Path
import json
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
if not any(Path(p).parts[-2:] == ('mvp', 'vision') for p in sys.path):
    sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'standalone-build/payload/mvp/vision')]

import data_snapshot
from game_states import CHAMPS, StateMachine, run, sample_of
from overlay_policy import DisplayPolicy


TAB_ARROWS = frozenset({'tab-prev', 'tab-next'})


def _fixture_payload():
    vision = Path(data_snapshot.__file__).resolve().parent
    if '--run-suite' in sys.argv and vision != Path(sys.argv[1]).resolve()/'mvp/vision':
        raise AssertionError(f'Unexpected candidate runtime: {vision}')
    if vision == ROOT/'src':
        return ROOT/'standalone-build/payload'
    if vision.parts[-2:] != ('mvp', 'vision'):
        raise AssertionError(f'Unknown fixture runtime: {vision}')
    return vision.parent.parent


def live_sample(mode, dead=False, seconds=90):
    game = {'gameTime': seconds}
    if mode is not None:
        game['gameMode'] = mode
    return sample_of({
        'gameData': game,
        'activePlayer': {'riotId': 'example#local', 'level': 9},
        'allPlayers': [{'riotId': 'example#local', 'rawChampionName': 'game_character_displayname_Draven',
                        'level': 9, 'isDead': dead, 'respawnTimer': 12 if dead else 0}],
    })


class GameModeSignals(unittest.TestCase):
    def setUp(self):
        # Keep this decision test independent of generated deployment assets.
        catalog_patch = patch.dict(CHAMPS, {'Draven': {'id':119, 'zh':'德莱文'}})
        catalog_patch.start()
        self.addCleanup(catalog_patch.stop)

    def test_mode_survives_live_api_normalization_and_confirmed_state_changes(self):
        for mode in ('KIWI', 'ARAM', 'CLASSIC', None):
            with self.subTest(mode=mode):
                sm = StateMachine()
                for seconds, dead, phase in ((0,False,'waiting'), (90,False,'in_game'),
                                             (91,True,'in_game'), (92,True,'death'), (93,False,'in_game')):
                    sample = live_sample(mode, dead, seconds)
                    self.assertEqual(sample['heroId'],119)
                    self.assertEqual(sample.get('gameMode'),mode)
                    _, event = sm.feed(sample)[-1]
                    self.assertEqual(event['state'],phase)
                    self.assertEqual(event.get('gameMode'),mode)
                _, offline = sm.feed(None)[-1]
                self.assertIsNone(offline.get('gameMode'))

    def test_lost_mode_is_published_before_next_heartbeat(self):
        samples = [live_sample(mode) for mode in ('KIWI', None, 'CLASSIC', 'CLASSIC')]
        with TemporaryDirectory() as temp, patch('game_states.champ_select_payload', return_value=None), \
                patch('game_states.fetch', side_effect=samples), patch('game_states.sample_of', side_effect=lambda s:s):
            path = Path(temp) / 'states.jsonl'
            run(str(path), interval=0, heartbeat=3600, max_ticks=len(samples))
            output = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
        self.assertEqual([e.get('gameMode') for e in output], ['KIWI', None, 'CLASSIC'])



class PlaybookSceneTransitions(unittest.TestCase):
    def test_choice_tab_fight_death_foreground_and_stale_state(self):
        from playbook_overlay import guide_scene

        policy = DisplayPolicy()
        state = {'state':'in_game', 'gameMode':'KIWI', 'heroId':119}
        policy.update_state(state, 10)

        def guide(now, tab=False, game=True):
            return guide_scene(policy.choose(now, game), tab, policy.state,
                               now - policy.state_at <= policy.STATE_TTL, game, policy.suppressed)

        self.assertIsNone(guide(10))
        self.assertEqual(guide(10, tab=True), 'tab')
        self.assertIsNone(guide(10, tab=True, game=False))
        self.assertIsNone(guide(10))
        policy.advice({'event':'choice_state', 'state':'OPEN', 'slots':[[], [], []]}, 11)
        self.assertEqual(guide(11), 'pick')
        self.assertEqual(guide(11, tab=True), 'tab')
        self.assertEqual(guide(11), 'pick')
        policy.advice({'event':'choice_state','state':'NONE'}, 12)
        self.assertIsNone(guide(12))
        policy.update_state(dict(state, state='death'), 13)
        self.assertIsNone(guide(13))
        self.assertEqual(guide(13, tab=True), 'tab')
        self.assertIsNone(guide(13))
        self.assertIsNone(guide(13, game=False))
        policy.suppressed = True
        self.assertIsNone(guide(13))
        self.assertIsNone(guide(13, tab=True))
        policy.update_state(state, 14)
        self.assertIsNone(guide(14))
        self.assertIsNone(guide(27, tab=True))

    def test_no_playbook_for_non_matching_game_mode(self):
        from playbook_overlay import guide_scene

        for mode in ('ARAM','CLASSIC',None):
            for phase, tab in (('death',False),('pick',False),(None,True)):
                with self.subTest(gameMode=mode, phase=phase, tab=tab):
                    state = {'state':'death', 'heroId':119, 'gameMode':mode}
                    self.assertIsNone(guide_scene(phase, tab, state, True, True, False))


class PlaybookPaging(unittest.TestCase):
    def test_phase_settings_load_existing_preferences_and_reject_wrong_types(self):
        from playbook_overlay import GamePreferences, read_game_settings
        with TemporaryDirectory() as temp:
            path = Path(temp) / 'settings.json'
            defaults = GamePreferences()
            for malformed in ('[]', '{', '{"choice_effect_mode": [], "recommendation_volume": true, "tab_strip_enabled": 0}'):
                path.write_text(malformed, encoding='utf-8')
                self.assertEqual(read_game_settings(path), defaults)
            custom = defaults._replace(draft_team_enabled=False, draft_routes_enabled=False,
                                       loading_stats_enabled=False, tab_strip_enabled=False,
                                       shop_panel_enabled=False, choice_effect_mode='static',
                                       recommendation_volume=27, shift_paging=False, recommendation_sound=False)
            config = dict(custom._asdict(), playbookShiftArrows=False)
            del config['shift_paging']
            path.write_text(json.dumps(config), encoding='utf-8-sig')
            self.assertEqual(read_game_settings(path), custom)
            for value, expected in ((-5,100), (120,100), (0,0)):
                path.write_text(json.dumps({'recommendation_volume':value}), encoding='utf-8')
                self.assertEqual(read_game_settings(path), defaults._replace(recommendation_volume=expected))

    def test_desktop_preferences_and_existing_installs(self):
        from choice_square_light import DEFAULT_STYLE
        from playbook_overlay import overlay_preferences, preferences

        with TemporaryDirectory() as temp:
            path = Path(temp) / 'settings.json'
            self.assertIs(preferences(path), True)
            self.assertEqual(overlay_preferences(path),(True,DEFAULT_STYLE))
            path.write_text(json.dumps({'playbookPickPlacement':'right', 'playbookTabPlacement':'top',
                                        'playbookShiftArrows':True}), encoding='utf-8-sig')
            self.assertIs(preferences(path), True)
            path.write_text('[]', encoding='utf-8')
            self.assertIs(preferences(path), True)
            path.write_text(json.dumps({'playbookShiftArrows':False}), encoding='utf-8')
            self.assertIs(preferences(path), False)
            path.write_text(json.dumps({'choiceLightStyle':'frame-fold', 'playbookShiftArrows':False}), encoding='utf-8')
            self.assertEqual(overlay_preferences(path),(False,DEFAULT_STYLE))
            path.write_text(json.dumps({'choiceLightStyle':'unknown'}),encoding='utf-8')
            self.assertEqual(overlay_preferences(path),(True,DEFAULT_STYLE))

    def test_card_appearance_requires_explicit_player_choices(self):
        from choice_square_light import DEFAULT_STYLE
        from playbook_overlay import card_appearance_preferences, read_overlay_preferences

        with TemporaryDirectory() as temp:
            path = Path(temp) / 'settings.json'
            self.assertEqual(read_overlay_preferences(path),(True,DEFAULT_STYLE,False,False))
            for data, expected in [
                ({'choiceLightStyle':'frame-fold'}, (True,DEFAULT_STYLE,False,False)),
                ({'choiceLightStyle':'quest-rim', 'champion_portrait_on_cards':True}, (True,DEFAULT_STYLE,True,False)),
                ({'choiceLightStyle':'tier-motion'}, (True,DEFAULT_STYLE,False,False)),
                ({'choiceLightStyle':'square-native'}, (True,DEFAULT_STYLE,False,False)),
                ({'preserve_recommendation_text':False}, (True,DEFAULT_STYLE,False,False)),
                ({'choiceLightStyle':'frame-fold','preserve_recommendation_text':False}, (True,DEFAULT_STYLE,False,False)),
                ({'playbookShiftArrows':False, 'card_hover_blue_edge':True}, (False,DEFAULT_STYLE,False,True)),
                ({'card_hover_blue_edge':'true', 'champion_portrait_on_cards':1}, (True,DEFAULT_STYLE,False,False)),
            ]:
                with self.subTest(data=data):
                    path.write_text(json.dumps(data),encoding='utf-8-sig')
                    self.assertEqual(read_overlay_preferences(path),expected)
                    self.assertEqual(card_appearance_preferences(path),expected[2:])

    def test_route_change_only_on_a_fresh_shift_arrow_edge(self):
        from playbook_overlay import ShiftPaging

        paging = ShiftPaging()
        keys = set()
        def poll(enabled=True):
            return paging.poll(enabled, lambda vk: 0x8000 if vk in keys else 0)
        self.assertIsNone(poll())
        keys.add(0x27)
        self.assertIsNone(poll())
        keys.clear()
        self.assertIsNone(poll())
        keys.update((0x10, 0x27))
        self.assertEqual(poll(), 'next')
        self.assertIsNone(poll())
        keys.clear()
        self.assertIsNone(poll())
        keys.update((0x10, 0x25))
        self.assertEqual(poll(), 'prev')
        self.assertIsNone(poll(False))
        self.assertIsNone(poll())  # Focus returns while Shift and Left are held.
        self.assertIsNone(poll())
        keys.clear()
        self.assertIsNone(poll())
        for modifier in (0x11, 0x12, 0x5B, 0x5C, 0x25):
            keys.update((0x10, 0x27, modifier))
            self.assertIsNone(poll())
            keys.clear()
            self.assertIsNone(poll())



class PlaybookBounds(unittest.TestCase):
    def test_tab_full_names_fit_without_widows(self):
        from tab_banner import _name_lines
        for name, expected in [
            ('属性叠属性叠属性！',['属性叠属性','叠属性！']),
            ('鼓声暴起 低音轰鸣',['鼓声暴起','低音轰鸣']),
            ('沃格勒特的巫师帽',['沃格勒特的','巫师帽']),
            ('和我一起困在这里',['和我一起','困在这里']),
            ('秘术冲拳',['秘术冲拳']),
        ]:
            with self.subTest(name=name):
                self.assertEqual(_name_lines(name,16,121,True),expected)
                self.assertEqual(_name_lines(name,13,89),expected)

    def test_tab_backup_headings_follow_their_own_groups(self):
        import tab_banner as banner
        for left,right in [(True,True),(True,False),(False,True),(False,False)]:
            with self.subTest(left=left,right=right), patch.object(banner,'_text') as text, patch.object(banner,'_icon') as icon:
                rune = [{'id':123,'name':'秘术冲拳'}] if left else []
                items = [{'id':1},{'id':2}] if right else []
                banner._backup(None,None,rune,(),None)
                banner._strategy(None,None,items,'保留玩法',(),None)
                titles = {c.args[3]:c.args[1:3] for c in text.call_args_list}
                self.assertEqual(titles.get('备选符文'),(331,136) if left else None)
                self.assertEqual(titles.get('备选装备'),(1189,136) if right else None)
                self.assertIn('保留玩法',titles)
                if right:
                    xs = [c.args[4] for c in icon.call_args_list if c.args[2]=='item']
                    self.assertEqual(sum(xs)/len(xs),1189)

    def test_tab_short_fade_clears_death_recap(self):
        from tab_banner import _background, tab_banner_area
        for w,h in [(1280,720),(1920,1080),(1920,1200),(2560,1440),(3840,2160)]:
            _, left, _, width, _, _ = tab_banner_area(w,h)
            self.assertGreaterEqual(left,256*h/1080)
            self.assertGreaterEqual(w-left-width,256*h/1080)
            if w*9==h*16:
                # Reserve a whole pixel at either edge on fractional scales.
                self.assertAlmostEqual(width,round(2816*h/2160),delta=1)
        for paint in ('gold','prismatic','silver'):
            alpha=_background(paint).getchannel('A')
            for y in (140,206,444):
                for side in (1,-1):
                    fade=[alpha.getpixel((1520+side*(1408-i),y)) for i in range(35)]
                    self.assertEqual(fade[0],0)
                    self.assertEqual(fade,sorted(fade))
                    self.assertGreater(fade[-1],110)
                    self.assertGreater(len(set(fade)),24)

    def test_pick_disc_palette_requires_complete_same_tier_deal(self):
        import pick_banner as pick
        catalog = {i: {'rarity':rarity} for i,rarity in enumerate(
            ('kPrismatic', 'kGold', 'kSilver'), 1)}
        with patch.object(pick.ui.data, 'choice_catalog', return_value=catalog):
            for count in (3, 4):
                for i,tier in enumerate(('prismatic','gold','silver'),1):
                    self.assertEqual(pick.offer_paint([i]*count, count), tier)
                for last in ([], [1], [99]):
                    self.assertEqual(pick.offer_paint([2]*(count-1)+last, count), 'neutral')
        for tier in ('gold', 'silver', 'prismatic'):
            bars = pick._waves(tier)[1]
            rim = pick._ground(1432,tier).getpixel((1432,0))[:3]
            r,g,b,a = bars.getpixel((230+89,71))
            self.assertGreater(a, 180)
            if tier == 'gold':
                self.assertTrue(r>g>b and rim[0]>rim[2])
            elif tier == 'silver':
                self.assertTrue(b>g>r and rim[2]>rim[0])
            else:
                self.assertTrue(b>r>g)
                self.assertNotEqual(rim,pick._ground(1432,tier).getpixel((720,0))[:3])

    def test_tab_native_spectrum_has_no_lower_seam(self):
        from tab_banner import _background
        # Positions sampled in the 3840 x 2160 bee capture, in screen pixels.
        left = (1594,1614,1633,1653,1672,1692,1711,1730,1750,1769,1789,1808)
        right = (2249,2229,2210,2191,2171,2152,2133,2113,2094,2074,2055,2036)
        tips = (458,444,426,437,406,437,421,432,424,405,424,437)
        for paint in ('silver', 'gold', 'prismatic'):
            with self.subTest(paint=paint):
                alpha = _background(paint).getchannel('A')
                def opacity(x, y):
                    return alpha.getpixel((x - 400, y))
                for bars in (left, right):
                    for x, tip in zip(bars, tips):
                        # Expose every bright stem, even across the old y=444 line.
                        self.assertIsNone(alpha.crop((x-404,tip+1,x-396,470)).getbbox())
                        if abs(x-1918) > 128:
                            self.assertGreater(opacity(x, tip-22), 145)
                    for a, b in zip(bars,bars[1:]):
                        gap = (a+b)//2
                        # No holes between stems and no second gold border.
                        self.assertGreater(opacity(gap, 440), 145)
                        self.assertEqual(opacity(gap,440), opacity(gap,444))
                        self.assertEqual(opacity(gap,444), opacity(gap,469))
                for side in (-1, 1):
                    self.assertGreater(opacity(1920+side*404,408),130)
                    self.assertGreater(opacity(1920+side*372,350),155)
                    self.assertGreater(opacity(1920+side*858,430),200)

    def test_tab_dial_follows_the_rim_at_multiple_sizes(self):
        from tab_banner import _background
        from PIL import Image
        import math
        for height in (1080,1440,2160):
            factor = height / 2160
            channel = _background('gold').getchannel('A').resize(
                (round(3040*factor), round(470*factor)), Image.Resampling.LANCZOS)
            def sample(x, y):
                return channel.getpixel((round((x-400)*factor),round(y*factor)))
            with self.subTest(height=height):
                for deg in range(170,371,10):
                    angle = math.radians(deg)
                    def radial(r):
                        return sample(1917.5 + r*math.cos(angle),369.5 + r*math.sin(angle))
                    self.assertLess(radial(121), 12)
                    self.assertGreater(radial(132), 135)
                for x in (1672,1769,2074,2171):
                    self.assertLess(sample(x,424), 15)
                    self.assertGreater(sample(x+10,424), 108)

    def test_tab_kill_announcement_is_dimmed_only_behind_heading(self):
        from tab_banner import _background
        for paint in ('silver', 'gold', 'prismatic'):
            with self.subTest(paint=paint):
                alpha = _background(paint).getchannel('A')
                # 4K native HUD. The Sona screenshot has the kill text directly
                # below the heading, with portraits on both sides.
                # The row fade preserves some of the announcement. Check the
                # title, both portraits and both tails of the horizontal mask.
                self.assertEqual(alpha.getpixel((1520,206)), 210)
                for side in (-1, 1):
                    self.assertEqual(alpha.getpixel((1520+side*124,218)), 227)
                    self.assertEqual(alpha.getpixel((1520+side*270,206)), 207)
                self.assertEqual(alpha.getpixel((1520,162)), 189)
                self.assertEqual(alpha.getpixel((1520,240)), 179)
                self.assertEqual(alpha.getpixel((1520,80)), 0)   # healing timers
                self.assertLessEqual(alpha.getpixel((1520,246)), 32)  # dial top
                self.assertEqual(alpha.getpixel((1520,368)), 0)  # native crest
                self.assertEqual(alpha.getpixel((662,206)), 228)  # unchanged wings
                self.assertEqual(alpha.getpixel((2378,206)), 228)
                self.assertEqual(alpha.getpixel((0,206)), 0)

    @patch('playbook_overlay.Panel', lambda *args, **kwargs: RecordingPanel(*args, **kwargs))
    def test_controls_and_card_groups_stay_in_safe_hud_areas(self):
        from choice_layout import viewport_frames
        from playbook_overlay import PlaybookHUD, frame_for
        from route_progress import credit_label

        for game_size in ((1280,720),(1920,1080),(1920,1200),(2560,1080),(3840,2160)):
            w, h = game_size
            for count in (3,4):
                frames = viewport_frames(w, h, count)
                self.assertIsNone(frame_for('death', game_size, frames))
                for scene in ('pick','tab'):
                    with self.subTest(size=game_size, cards=count, scene=scene):
                        spec = frame_for(scene, game_size, frames if scene=='pick' else [])
                        self.assertIsNotNone(spec)
                        layout, x, y, width, limit, columns = spec
                        self.assertGreaterEqual(x,0)
                        self.assertGreaterEqual(y,0)
                        self.assertLessEqual(x+width,w)
                        self.assertLessEqual(y+limit,h)
                        self.assertEqual(y,0)
                        self.assertLessEqual(abs(x+width/2-w/2),1)
                        if scene=='pick':
                            self.assertEqual(layout,'pick-strip')
                            span = 1800 if count == 4 else 1432
                            self.assertEqual(width,min(w,round(span*h/1080)))
                            top = min(f[1] for f in frames)
                            self.assertEqual(limit,min(round(179*h/1080),top-round(13*h/1080)))
                            self.assertEqual(columns,tuple((f[0]-x,f[2]) for f in frames))
                        else:
                            from tab_banner import tab_banner_area
                            self.assertEqual(layout,'score-top')
                            self.assertEqual(spec,tab_banner_area(w,h))
                            self.assertLessEqual(limit,h*.218+1)
                        owner = SimpleNamespace(target_hwnd=1, target_rect=(0,0,w,h), mon={}, log_path=None)
                        guide = PlaybookHUD(self.fail)
                        self.assertTrue(guide.show(owner,scene,{'heroId':119},False,None,
                                                   frames if scene == 'pick' else ()))
                        panel = guide.panel
                        self.assertLessEqual(panel.image.width,width)
                        self.assertLessEqual(panel.image.height,limit)
                        self.assertEqual(set(panel.spots),{'prev','next'} if scene=='pick' else TAB_ARROWS)
                        self.assertIsNone(guide.hover_rect)
                        for left,upper,right,bottom in panel.spots.values():
                            self.assertTrue(0 <= left < right <= panel.image.width)
                            self.assertTrue(0 <= upper < bottom <= panel.image.height)
                            self.assertGreater(panel.image.getpixel(((left+right)//2,(upper+bottom)//2))[3],0)
                        px,py = panel.inline_anchor
                        self.assertLessEqual(abs(px+panel.image.width/2-w/2),1)
                        if scene=='pick':
                            self.assertEqual(py+panel.image.height,limit)
                            if h == 1080:
                                self.assertEqual(limit,179)
                                self.assertEqual(top-limit,13)
                                self.assertGreaterEqual(panel.image.getchannel('A').getbbox()[1],2)
                                for _,y0,_,y1 in panel.spots.values():
                                    signed = credit_label(guide.progress.route(guide.route))
                                    self.assertEqual((y0+y1)//2,125 if signed else 134)
                            self.assertLess(limit,top)
                        else:
                            self.assertEqual((px,py),(x,y))
                            alpha = panel.image.getchannel('A')
                            self.assertTrue(alpha.crop((0,0,width//3,limit)).getbbox())
                            self.assertTrue(alpha.crop((2*width//3,0,width,limit)).getbbox())
                            self.assertIsNone(alpha.crop((round(width*.44),0,round(width*.56),
                                                         round(h*45/1080))).getbbox())
                            self.assertLessEqual(alpha.getpixel((width//2,round(limit*184/235))),6)


class RecordingPanel:
    """Only the last pixel upload / hit regions are replaced. Draw and placement are real."""
    def __init__(self, *_, **__):
        self.visible = self.desired = self.disabled = False
        self.actions = []
        self.uploads = 0
        self.spots = {}

    def hide(self):
        self.visible = self.desired = False
        self.actions.clear()
        self.spots.clear()

    def show_image(self, image, *, hotspots):
        self.visible = self.desired = True
        self.image = image
        self.pos = (self.target_rect[0] + self.inline_anchor[0], self.target_rect[1] + self.inline_anchor[1])
        self.spots = hotspots.copy()
        self.uploads += 1
        return True

    def take_actions(self):
        actions, self.actions = self.actions, []
        return actions


class GameCursorTests(unittest.TestCase):
    """Route the actual Win32 messages without moving the desktop pointer."""

    def setUp(self):
        import win_overlay as win

        self.win = win
        self.api = self.enterContext(patch.object(win, 'u32'))
        self.pid = self.enterContext(patch.object(win, '_window_pid', return_value=7))
        self.api.GetForegroundWindow.return_value = 111
        self.api.PeekMessageW.return_value = False
        self.api.IsIconic.return_value = False
        self.api.DefWindowProcW.return_value = 99
        self.api.WindowFromPoint.return_value = 111
        self.flags, self.cursor = win.CURSOR_SHOWING, 0x1234abcd

        def cursor_info(ptr):
            info = ptr._obj
            self.assertEqual(info.cbSize, win.ctypes.sizeof(win.CURSORINFO))
            info.flags, info.hCursor = self.flags, self.cursor
            info.ptScreenPos = win.wt.POINT(*self.point)
            return True

        self.api.GetCursorInfo.side_effect = cursor_info
        self.api.GetCursor.side_effect = lambda: self.cursor
        self.api.IsChild.return_value = False
        self.point = (-180,400)
        self.arrow, self.hand = 32512, 32649  # mock game-provided handles
        def bounds(hwnd, ptr):
            ptr._obj.right, ptr._obj.bottom = 3840, 2160
            return True
        def origin(hwnd, ptr):
            ptr._obj.x, ptr._obj.y = -1920, 0
            return True
        self.api.GetClientRect.side_effect = bounds
        self.api.ClientToScreen.side_effect = origin
        self.api.SetCursor.side_effect = lambda h: setattr(self, 'cursor', h)
        panel = self.panel = win.Panel.__new__(win.Panel)
        panel.hwnd = 222
        panel.target_hwnd = panel.game = 111
        panel._painted_owner = (111, 7)
        panel.target_kind = 'game'
        panel._controls = {333: ('shop-routes', (0, 0, 70, 75)), 444: ('gear-0', (2, 78, 70, 140))}
        panel._actions = []
        panel._pressed = panel._game_cursor = None
        panel.visible = panel.desired = panel.over_game = panel.preserve_game_cursor = True
        panel.hidden_by_focus = panel.disabled = panel.backgrounded = False
        panel.last_top = panel.shown_at = win.time.time()
        panel.follow_target = panel._check_visible = lambda now: None

    def enter(self, control=333):
        self.api.WindowFromPoint.return_value = control
        return self.panel._wndproc(control, self.win.WM_SETCURSOR, control, 0x02000001)

    def test_tab_arrows_accept_only_completed_foreground_clicks(self):
        from playbook_overlay import PlaybookHUD

        w, panel = self.win, self.panel
        panel._cls = 'TestTabControls'
        self.api.CreateWindowExW.side_effect = [555, 666]
        guide = PlaybookHUD(self.fail)
        owner = SimpleNamespace(target_hwnd=111, target_rect=(0, 0, 3840, 2160), mon={}, log_path=None)
        state = {'heroId': 119}
        with patch('playbook_overlay.Panel', RecordingPanel):
            self.assertTrue(guide.show(owner, 'tab', state, False, None))
        panel.size, panel.pos = guide.panel.image.size, guide.panel.pos
        panel._set_controls(guide.panel.spots)
        guide.panel.take_actions = panel.take_actions
        self.assertEqual(len(panel._controls), 2)
        self.assertEqual(panel._wndproc(panel.hwnd, w.WM_NCHITTEST, 0, 0), w.HTTRANSPARENT)
        button = next(h for h, (action, _) in panel._controls.items() if action == 'tab-next')
        self.assertEqual(panel._wndproc(button, w.WM_MOUSEACTIVATE, 0, 0), w.MA_NOACTIVATE)
        self.assertEqual(panel._wndproc(button, w.WM_NCHITTEST, 0, 0), w.HTCLIENT)
        l, t, r, b = panel._controls[button][1]
        point = ((192 - panel.pos[1] - t) << 16) | (2222 - panel.pos[0] - l)
        panel._wndproc(button, w.WM_LBUTTONDOWN, 0, point)
        panel._wndproc(button, w.WM_LBUTTONUP, 0, r - l)  # Released outside.
        self.assertEqual(panel.take_actions(), [])
        panel._wndproc(button, w.WM_LBUTTONDOWN, 0, point)
        self.api.GetForegroundWindow.return_value = 777
        self.assertEqual(panel._wndproc(button, w.WM_NCHITTEST, 0, 0), w.HTTRANSPARENT)
        panel._wndproc(button, w.WM_LBUTTONUP, 0, point)
        self.api.GetForegroundWindow.return_value = 111
        self.assertEqual(panel.take_actions(), [])
        panel._wndproc(button, w.WM_LBUTTONDOWN, 0, point)
        panel._wndproc(button, w.WM_LBUTTONUP, 0, point)
        guide.hide()
        self.assertEqual((guide.route, guide.progress.main), (1, 1))
        self.assertEqual(panel.take_actions(), [])

    def test_only_game_sample_used_across_shop_controls(self):
        w, p = self.win, self.panel
        p.tick()
        self.api.SetCursor.assert_not_called()
        handle, self.cursor = self.cursor, 123  # desktop pointer seen over the overlay
        for control in (333, 444):
            self.cursor = 123
            self.assertEqual(self.enter(control), 1)
            self.api.SetCursor.assert_called_with(handle)
            p.tick()
            self.assertEqual(p._wndproc(control, w.WM_NCHITTEST, 0, 0), w.HTCLIENT)
            self.assertEqual(p._wndproc(control, w.WM_MOUSEACTIVATE, 0, 0), w.MA_NOACTIVATE)
            p._wndproc(control, w.WM_LBUTTONDOWN, 0, 0)
            p._wndproc(control, w.WM_LBUTTONUP, 0, 0x00050005)
        self.assertEqual(p.take_actions(), ['shop-routes', 'gear-0'])
        self.assertEqual(self.api.SetCursor.call_count, 2)
        self.api.DefWindowProcW.assert_not_called()
        self.assertEqual(p._wndproc(p.hwnd, w.WM_NCHITTEST, 0, 0), w.HTTRANSPARENT)

    def test_shop_drawer_does_not_sample_the_arrow_during_button_relayout(self):
        from unittest.mock import Mock
        p, w, api = self.panel, self.win, self.api
        p._cls = 'TestShopControls'
        p.target_rect = (0, 0, 3840, 2160)
        p.pos = (2632, 428)
        p.place = lambda *_: p.pos
        p._upload, p.watch = Mock(), Mock()
        p._present_foreground = lambda: True
        p.tick()
        native = self.cursor
        self.enter(333)
        api.CreateWindowExW.return_value = 555
        def hide(hwnd, _cmd):
            # Old hit windows are hidden before the expanded shop is uploaded.
            self.cursor = 123
            api.WindowFromPoint.return_value = 111
        api.ShowWindow.side_effect = hide
        areas = dict(p._controls.values())
        areas['policy-auto'] = (160, 344, 614, 398)
        self.assertTrue(p.show_image(SimpleNamespace(size=(624, 948)), hotspots=areas))
        self.assertEqual(self.enter(555), 1)
        api.SetCursor.assert_called_with(native)
        p._wndproc(555, w.WM_LBUTTONDOWN, 0, 0)
        p._wndproc(555, w.WM_LBUTTONUP, 0, 0x00050005)
        self.assertEqual(p.take_actions(), ['policy-auto'])

    def test_running_game_corrects_an_arrow_while_stationary_on_policy_button(self):
        p = self.panel
        p._controls[555] = ('policy-auto', (160, 344, 614, 398))
        p.tick()
        native = self.cursor
        self.enter(555)
        self.api.SetCursor.reset_mock()
        self.cursor = self.arrow
        p.tick()
        self.api.SetCursor.assert_called_once_with(native)
        self.cursor = native
        p.tick()
        self.api.SetCursor.assert_called_once_with(native)

    def test_game_can_switch_from_hidden_to_any_stock_or_custom_cursor(self):
        p = self.panel
        self.flags, self.cursor = 0, None
        p.tick()
        for actual in (self.arrow, self.hand, 456, self.arrow):
            self.api.WindowFromPoint.return_value = 111
            self.flags, self.cursor = 1, actual
            p.tick()
            self.api.SetCursor.reset_mock()
            self.enter()
            self.api.SetCursor.assert_not_called()
            self.cursor = 999
            p.tick()
            self.api.SetCursor.assert_called_once_with(actual)
            self.enter()
            p.tick()
            self.api.SetCursor.assert_called_once_with(actual)

    def test_software_pointer_remains_hidden_only_on_this_game_control(self):
        p = self.panel
        self.flags, self.cursor = 0, None
        p.tick()
        self.flags, self.cursor = 1, 123
        self.enter()
        self.api.SetCursor.assert_called_once_with(None)
        self.api.ShowCursor.assert_not_called()
        self.api.WindowFromPoint.return_value = 777
        p.tick()
        self.enter()
        self.api.SetCursor.assert_called_once_with(None)

    def test_cursor_follows_badge_to_manual_without_learning_desktop_arrow(self):
        from copy import copy
        p = self.panel
        p._controls = {333: ('open-book', (0, 0, 40, 40))}
        p.tick()
        peer = copy(p)
        peer._controls = {555: ('dismiss', (0, 0, 15, 15))}
        peer._game_cursor = None
        handle, self.cursor = self.cursor, 123
        with patch.object(self.win, '_panels', [p, peer]):
            self.enter(333)
            peer.tick()
            self.assertEqual(peer._game_cursor, (p._painted_owner, handle))
            self.api.WindowFromPoint.return_value = 555
            p.tick()
            self.assertEqual(peer._wndproc(555, self.win.WM_SETCURSOR, 555, 1), 1)
            self.api.SetCursor.assert_called_with(handle)
            peer._painted_owner = (111, 9)
            p.tick()
            self.assertIsNone(p._game_cursor)

    def test_game_hotspots_sample_on_activation_and_stay_live_on_repaint(self):
        from unittest.mock import Mock
        p = self.panel
        p._cls = 'TestControl'
        self.enterContext(patch.object(self.win, 'g32'))
        p._controls = {}
        p.preserve_game_cursor = False
        p.target_rect = (0, 0, 1920, 1080)
        p.pos = (10, 10)
        p.place = lambda *_: p.pos
        p._upload, p.watch = Mock(), Mock()
        p._present_foreground = lambda: True
        image = SimpleNamespace(size=(100, 100))
        rect = (1, 1, 51, 51)
        self.api.CreateWindowExW.return_value = 333
        for action in ('open-book', 'prev', 'next', 'dismiss', 'route-1', 'gear-0'):
            self.assertTrue(p.show_image(image))
            self.assertFalse(p.preserve_game_cursor)
            self.assertIsNone(p._game_cursor)
            self.api.WindowFromPoint.return_value = 111
            self.cursor = 321
            self.assertTrue(p.show_image(image, hotspots={action: rect}))
            self.assertTrue(p.preserve_game_cursor)
            self.cursor = 123
            self.assertEqual(self.enter(), 1)
            self.api.SetCursor.assert_called_with(321)
            p._wndproc(333, self.win.WM_LBUTTONDOWN, 0, 0)
            p.show_image(image, hotspots={action: rect})
            self.assertEqual(p._pressed, 333)
            p._wndproc(333, self.win.WM_LBUTTONUP, 0, 0x00190019)
            self.assertEqual(p.take_actions(), [action])
        # Returning to the client must discard the game sample and leave
        # visible client controls and the desktop pointer alone.
        p.target_kind = 'client'
        self.api.SetCursor.reset_mock()
        self.api.GetCursorInfo.reset_mock()
        self.assertTrue(p.show_image(image, hotspots={'dismiss': rect}))
        self.assertFalse(p.preserve_game_cursor)
        self.assertIsNone(p._game_cursor)
        self.assertEqual(self.enter(), 99)
        p._wndproc(333, self.win.WM_LBUTTONDOWN, 0, 0)
        self.assertTrue(p.show_image(image, hotspots={'dismiss': rect}))
        self.assertEqual(p._pressed, 333)
        p._wndproc(333, self.win.WM_LBUTTONUP, 0, 0x00190019)
        self.assertEqual(p.take_actions(), ['dismiss'])
        p.tick()
        self.api.SetCursor.assert_not_called()
        self.api.GetCursorInfo.assert_not_called()

    def test_first_hit_with_no_game_sample_never_substitutes_a_pointer(self):
        p = self.panel
        for action in ('open-book', 'dismiss', 'prev', 'next', 'route-1',
                       'gear-0', 'shop-routes', 'policy-auto'):
            with self.subTest(action=action):
                p._controls = {333: (action, (0, 0, 40, 40))}
                p._game_cursor = None
                self.api.SetCursor.reset_mock()
                for current in (self.arrow, self.hand, 12345):
                    self.cursor = current
                    self.assertEqual(self.enter(), 1)
                    p.tick()
                    self.assertIsNone(p._game_cursor)
                self.api.SetCursor.assert_not_called()

    def test_only_game_client_area_and_same_process_children_are_trusted(self):
        p = self.panel
        p.tick()
        self.api.WindowFromPoint.return_value = 555
        self.api.IsChild.return_value = True
        self.cursor = 987
        p.tick()
        self.assertEqual(p._game_cursor, ((111,7),987))
        self.pid.side_effect = lambda hwnd: 7 if hwnd==111 else 8
        p.tick()
        self.assertIsNone(p._game_cursor)
        self.api.WindowFromPoint.return_value = 111
        self.point = (0, -1)
        p.tick()
        self.assertIsNone(p._game_cursor)
        self.cursor = 888
        self.enter()
        self.api.SetCursor.assert_not_called()

    def test_direct_entry_borrows_only_an_active_game_sample(self):
        from copy import copy
        w, p = self.win, self.panel
        p._controls = {333: ('open-book', (0, 0, 40, 40))}
        peer = copy(p)
        peer.hwnd = 567
        peer._controls = {555: ('dismiss', (0, 0, 15, 15))}
        peer._game_cursor = ((111, 7), 12345)
        self.cursor = self.arrow
        with patch.object(w, '_panels', [p, peer]):
            self.enter()
            self.api.SetCursor.assert_called_once_with(12345)
            for key, value in (('backgrounded', True), ('target_kind', 'client'),
                               ('_painted_owner', (111, 9)), ('visible', False)):
                before = getattr(peer, key)
                setattr(peer, key, value)
                p._game_cursor = None
                self.api.SetCursor.reset_mock()
                self.enter()
                self.api.SetCursor.assert_not_called()
                self.assertIsNone(p._game_cursor)
                setattr(peer, key, before)

    def test_game_pointer_change_reaches_peers_before_their_next_tick(self):
        from copy import copy
        w, p = self.win, self.panel
        peer = copy(p)
        peer.hwnd = 567
        peer._controls = {555: ('dismiss', (0, 0, 15, 15))}
        peer._game_cursor = ((111, 7), 12345)
        with patch.object(w, '_panels', [p,peer]):
            self.cursor = self.hand
            p.tick()
            self.api.WindowFromPoint.return_value = 555
            self.cursor = self.arrow
            peer._wndproc(555, w.WM_SETCURSOR, 555, 1)
            self.api.SetCursor.assert_called_once_with(self.hand)

    def test_global_match_does_not_imply_this_thread_owns_the_game_pointer(self):
        # WM_SETCURSOR can run before the cursor switches input queues.
        p = self.panel
        for action in ('shop-routes', 'gear-0', 'open-book', 'dismiss', 'route-1'):
            for native in (0x123456, self.hand, self.arrow, None):
                with self.subTest(action=action, native=native):
                    p._controls = {333: (action, (0, 0, 40, 40))}
                    self.api.WindowFromPoint.return_value = 111
                    self.flags, self.cursor = int(native is not None), native
                    p.tick()
                    local = [self.hand if native == self.arrow else self.arrow]
                    self.api.GetCursor.side_effect = lambda: local[0]
                    self.api.SetCursor.side_effect = lambda h: local.__setitem__(0, h)
                    self.api.SetCursor.reset_mock()
                    self.assertEqual(self.enter(), 1)
                    self.assertEqual(local[0], native)
                    self.api.SetCursor.assert_called_once_with(native)
                    p.tick()
                    self.api.SetCursor.assert_called_once_with(native)
        self.api.ShowCursor.assert_not_called()

    def test_transient_hide_on_shop_does_not_erase_game_cursor_for_badge(self):
        from copy import copy
        p, w = self.panel, self.win
        badge = copy(p)
        badge.hwnd = 777
        badge._controls = {555: ('open-book', (0, 0, 76, 76))}
        with patch.object(w, '_panels', [p, badge]):
            native = self.cursor
            p.tick()
            self.flags, self.cursor = 0, None
            self.assertEqual(self.enter(444), 1)
            self.assertEqual(p._game_cursor, ((111, 7), native))
            self.assertEqual(badge._game_cursor, p._game_cursor)
            self.flags, self.cursor = 1, self.arrow
            self.api.WindowFromPoint.return_value = 555
            badge._wndproc(555, w.WM_SETCURSOR, 555, 1)
            self.assertEqual(self.cursor, native)
            # A real game hide is still authoritative.
            self.api.WindowFromPoint.return_value = 111
            self.flags, self.cursor = 0, None
            p.tick()
            self.assertEqual(badge._game_cursor, ((111, 7), None))
            self.flags, self.cursor = 1, self.arrow
            self.enter()
            self.assertIsNone(self.cursor)
            self.api.ShowCursor.assert_not_called()

    def test_captured_shop_drag_does_not_override_another_window(self):
        w, p = self.win, self.panel
        p.tick()
        self.enter()
        p._wndproc(333, w.WM_LBUTTONDOWN, 0, 0)
        self.api.WindowFromPoint.return_value = 777
        self.cursor = self.arrow
        self.api.SetCursor.reset_mock()
        p.tick()
        self.assertIsNone(p._game_cursor)
        p._wndproc(333, w.WM_LBUTTONUP, 0, 0xffff0005)
        self.assertFalse(p.take_actions())
        self.api.SetCursor.assert_not_called()

    def test_control_outside_game_bounds_invalidates_peers(self):
        from copy import copy
        w, p = self.win, self.panel
        peer = copy(p)
        peer.hwnd = 567
        peer._controls = {555: ('dismiss', (0, 0, 15, 15))}
        with patch.object(w, '_panels', [p,peer]):
            for point, flags in (((0,-1),1), ((-180,-1),0)):
                self.api.WindowFromPoint.return_value = 111
                self.cursor, self.flags, self.point = 999, 1, (-180,400)
                p.tick()
                self.assertEqual(peer._game_cursor, ((111,7),999))
                self.cursor, self.flags, self.point = self.arrow, flags, point
                self.enter()
                self.assertIsNone(peer._game_cursor)
                self.flags, self.point = 1, (-180,400)
                self.enter()
                self.api.SetCursor.assert_not_called()

    def test_passive_artwork_does_not_erase_a_valid_native_pointer(self):
        from copy import copy
        w, p = self.win, self.panel
        p.tick()
        native = self.cursor
        peer = copy(p)
        peer.hwnd = 777
        peer.preserve_game_cursor = False
        peer._game_cursor = None
        peer._controls = {}
        with patch.object(w, '_panels', [p, peer]):
            for hit in (222, 777):
                self.api.WindowFromPoint.return_value = hit
                self.cursor = self.arrow
                p.tick()
                self.api.SetCursor.assert_not_called()
                self.enter()
                self.api.SetCursor.assert_called_once_with(native)
                self.api.SetCursor.reset_mock()

    def test_suppressed_or_missing_pointer_never_restored(self):
        self.assertEqual(self.enter(), 1)  # entered before any game sample
        for flags, handle in ((2, 555), (1, None)):
            self.api.WindowFromPoint.return_value = 111
            self.flags, self.cursor = 1, 888
            self.panel.tick()
            self.flags, self.cursor = flags, handle
            self.assertEqual(self.enter(), 1)
            self.assertIsNone(self.panel._game_cursor)
        self.api.SetCursor.assert_not_called()
        self.api.ShowCursor.assert_not_called()

    def test_unrelated_window_focus_loss_and_hide_clear_sample(self):
        self.panel.tick()
        self.api.WindowFromPoint.return_value = 777
        self.panel.tick()
        self.enter()
        self.api.SetCursor.assert_not_called()
        self.api.WindowFromPoint.return_value = 111
        self.panel.tick()
        self.api.GetForegroundWindow.return_value = 777
        self.panel.tick()
        self.assertIsNone(self.panel._game_cursor)
        self.assertEqual(self.enter(), 99)
        self.api.GetForegroundWindow.return_value = 111
        self.panel.hide()
        self.assertFalse(self.panel.preserve_game_cursor)
        self.assertEqual(self.enter(), 99)
        self.api.SetCursor.assert_not_called()

    def test_reused_handle_and_disabled_controls_never_apply_game_cursor(self):
        self.panel.tick()
        self.pid.return_value = 8
        self.assertEqual(self.enter(), 99)
        self.assertIsNone(self.panel._game_cursor)
        self.panel.preserve_game_cursor = False
        self.assertEqual(self.enter(), 99)
        self.api.SetCursor.assert_not_called()

    def test_focus_change_during_hit_test_and_failed_cursor_read(self):
        self.panel.tick()
        self.api.GetForegroundWindow.side_effect = [111, 777]
        self.assertEqual(self.enter(), 99)
        self.assertIsNone(self.panel._game_cursor)
        self.api.GetForegroundWindow.side_effect = None
        self.api.WindowFromPoint.return_value = 111
        self.panel.tick()
        self.api.GetCursorInfo.side_effect = None
        self.api.GetCursorInfo.return_value = False
        self.assertEqual(self.enter(), 1)
        self.assertIsNone(self.panel._game_cursor)
        self.api.SetCursor.assert_not_called()


class PlaybookHUDIntegration(unittest.TestCase):
    @patch('playbook_overlay.Panel', RecordingPanel)
    @patch('playbook_overlay.cursor_local', return_value=None)
    def test_disabled_tab_and_shop_drop_input_probes_without_disabling_manual(self, cursor):
        from playbook_overlay import PlaybookHUD, GamePreferences
        hud = PlaybookHUD(self.fail)
        owner = SimpleNamespace(target_hwnd=111, target_rect=(0, 0, 1920, 1080), mon={}, log_path=None)
        state = {'heroId': 119, 'gameMode': 'KIWI', 'state': 'in_game'}
        self.assertTrue(hud.show(owner, 'tab', state, True, None))
        self.assertEqual(set(hud.panel.spots), TAB_ARROWS)
        hud.panel.actions.append('tab-next')
        hud.apply_settings(GamePreferences(tab_strip_enabled=False))
        self.assertFalse(hud.panel.spots)
        self.assertEqual(hud.route, 0)
        hud.prime_tab(owner)
        self.assertIsNone(hud._tab_frame)
        self.assertFalse(hud.panel.visible)
        self.assertFalse(hud.show(owner, 'tab', state, True, None))
        hud.book.poll(hud, True, lambda k: 0, False)
        hud.book.poll(hud, True, lambda k: 0x8000 if k == 0x27 else 0, True,
                      tab_switch=hud.settings.tab_strip_enabled)
        self.assertEqual(hud.route, 0)
        hud.shop_anchor = (1370, 146, 1)
        self.assertTrue(hud.show(owner, 'shop', state, True, None))
        hud.apply_settings(hud.settings._replace(shop_panel_enabled=False))
        self.assertFalse(hud.panel.visible)
        self.assertFalse(hud.panel.spots)
        self.assertIsNone(hud.shop_anchor)
        self.assertFalse(hud.detect_shop(owner, state, self.fail, 1.))
        self.assertTrue(hud.show(owner, 'book', state, True, None))
        self.assertTrue(hud.panel.visible)
        hud.apply_settings(GamePreferences())
        self.assertTrue(hud.show(owner, 'tab', state, True, None))

    def setUp(self):
        # The fixture's equipment was published with the bundled snapshot.
        # A checkout may hold an older baseline without matching equipment.
        import panel_design
        payload = _fixture_payload()
        self.enterContext(patch.object(panel_design, 'ASSETS', str(payload/'dist/assets')))
        base = payload/'mvp/data'
        rates = data_snapshot.read(base/'winrate.json')
        self.enterContext(patch('data_snapshot.resolve', return_value=(
            'test', 'test-'+rates['meta']['snapshotAt'],
            {name:base/name for name in data_snapshot.FILES}, rates['meta'])))

    @patch('playbook_overlay.Panel', RecordingPanel)
    @patch('playbook_overlay.foreground', return_value=111)
    @patch('playbook_overlay.locate_shop', return_value=(1370, 146, 1))
    def test_native_shop_tooltip_clips_pixels_and_clicks_then_restores(self, locate, foreground):
        import numpy as np
        from playbook_overlay import PlaybookHUD

        hud = PlaybookHUD(self.fail)
        owner = SimpleNamespace(target_hwnd=111, target_rect=(-1920, 40, 0, 1120), mon={}, log_path=None)
        state = {'heroId': 119, 'gameMode': 'KIWI', 'state': 'death'}
        # A right-hand seam and a native tooltip like the 15:27 shop capture.
        # Never include the dock itself in the sample, even after it yields.
        lane = np.full((1080, 23, 4), (39, 28, 4, 255), 'uint8')
        lane[:, -3:] = (45, 84, 110, 255)
        clean = lane.copy()

        def grab(box):
            self.assertEqual(box['left']+box['width'], -1920+1370)
            y = box['top']-40
            return lane[y:y+box['height'], -box['width']:]

        capture = SimpleNamespace(grab=grab)
        def update(now):
            if not hud.detect_shop(owner, state, lambda: capture, now):
                return False
            return hud.show(owner, 'shop', state, False, None)

        with patch('playbook_overlay.cursor_local', return_value=None):
            self.assertFalse(update(1))
            self.assertTrue(update(1.1))
            hud.panel.actions.append('shop-routes')
            self.assertTrue(update(1.2))
            image, spots = hud.panel.image.copy(), hud.panel.spots.copy()
            self.assertIn('route-1', spots)
            lane[318:636] = (16, 12, 8, 255)
            self.assertTrue(update(1.3))  # No gold lip, no occlusion.
            self.assertEqual(hud.panel.image.tobytes(), image.tobytes())
            lane[318:321] = lane[398:399] = (82, 138, 165, 255)
            self.assertTrue(update(1.4))
            start, end = 318-hud.panel.inline_anchor[1], 636-hud.panel.inline_anchor[1]
            mask = hud.panel.image.getchannel('A')
            self.assertIsNone(mask.crop((0, start, image.width, end)).getbbox())
            self.assertIsNotNone(mask.crop((0, 0, image.width, start)).getbbox())
            self.assertIsNotNone(mask.crop((0, end, image.width, image.height)).getbbox())
            for _, t, _, b in (*hud.panel.spots.values(), *hud._shop_regions.values()):
                self.assertTrue(b <= start or t >= end)
            uploads = hud.panel.uploads
            self.assertTrue(update(1.5))
            self.assertEqual(hud.panel.uploads, uploads)
            lane[:] = clean
            self.assertTrue(update(1.6))
            self.assertEqual(hud.panel.image.tobytes(), image.tobytes())
            self.assertEqual(hud.panel.spots, spots)

    @patch('playbook_overlay.Panel', RecordingPanel)
    def test_shop_label_waits_then_leaves_without_capturing_or_leaking_to_tab(self):
        from playbook_overlay import PlaybookHUD
        hud = PlaybookHUD(self.fail)
        owner = SimpleNamespace(target_hwnd=111, target_rect=(0, 0, 1920, 1080), mon={}, log_path=None)
        state = {'heroId': 4}
        hud.sync_state(owner, state)
        hud.shop_anchor = (1310, 180, 1)

        def show():
            self.assertTrue(hud.show(owner, 'shop', state, False, None))
            return hud.panel.image.width

        base = show()
        with patch('playbook_overlay.cursor_local', return_value=(32, 162)) as cursor, \
                patch('playbook_overlay.time.monotonic', return_value=1.0) as now:
            self.assertEqual(show(), base)
            now.return_value = 1.2
            self.assertGreater(show(), base)
            cursor.return_value = (32, 227)
            self.assertEqual(show(), base)
            now.return_value = 1.5
            self.assertGreater(show(), base)
            cursor.return_value = None
            self.assertEqual(show(), base)
            cursor.side_effect = AssertionError('Tab must not poll for hover')
            self.assertTrue(hud.show(owner, 'tab', state, False, None))
            self.assertEqual(set(hud.panel.spots), TAB_ARROWS)

    @patch('playbook_overlay.Panel', RecordingPanel)
    def test_shop_actions_do_not_leak_into_tab_or_pick(self):
        from playbook_overlay import PlaybookHUD

        hud = PlaybookHUD(self.fail)
        owner = SimpleNamespace(target_hwnd=111, target_rect=(0, 0, 1920, 1080), mon={}, log_path=None)
        state = {'heroId': 119}
        hud.sync_state(owner, state)
        hud.shop_anchor = (1310, 180, 1)

        def show(scene):
            self.assertTrue(hud.show(owner, scene, state, False, None))
            self.assertEqual(hud.panel.target_kind, 'game')

        show('shop')
        self.assertIn('shop-routes', hud.panel.spots)
        hud.panel.actions.append('shop-routes')
        show('shop')
        hud.panel.actions.append('route-1')
        show('shop')
        self.assertEqual(hud.progress.main, 1)
        hud.panel.actions.append('gear-0')
        show('shop')
        self.assertEqual(hud.drawer, 'gear-0')
        show('tab')
        self.assertEqual(set(hud.panel.spots), TAB_ARROWS)
        show('pick')
        self.assertEqual(hud.progress.main, 1)

    @patch('playbook_overlay.Panel', RecordingPanel)
    def test_multiple_hits_only_follow_explicit_paging(self):
        from playbook_overlay import PlaybookHUD
        from game_playbook import matching_routes
        from choice_layout import viewport_frames

        hud = PlaybookHUD(self.fail)
        owner = SimpleNamespace(target_hwnd=1, target_rect=(0,0,1920,1080), mon={}, log_path=None)
        state = {'heroId':119}
        offered = [('王冠之重',3132,'augment'), ('大腕',3018,'augment'), ('弹跳蜜蜂',3048,'theme_ability')]
        offer = {'heroId':119,'slots':[[name] for name,_,_ in offered], 'winrate':{'rows':[
            {'id':identifier,'name':name,'choiceContext':{'kind':kind}} for name,identifier,kind in offered
        ]}}
        matches = matching_routes(119,offer)
        self.assertEqual(matches,((0,('王冠之重','大腕'),()),(2,('大腕',),()),(1,(),('大腕',))))
        self.assertEqual(matching_routes(119,offer,[[],[],[]]),())
        frames=viewport_frames(1920,1080)
        self.assertTrue(hud.show(owner,'pick',state,False,None,frames,offer=offer))
        self.assertEqual(set(hud.panel.spots),{'prev','next'})
        self.assertEqual((hud.route,hud.followed),(0,None))
        hud.panel.actions.append('prev')
        hud.show(owner,'pick',state,False,None,frames,offer=offer)
        self.assertEqual((hud.route,hud.followed,hud.progress.policy),(3,3,'follow'))
        hud.show(owner,'tab',state,False,None)
        self.assertEqual(hud.route,3)
        self.assertEqual(set(hud.panel.spots), TAB_ARROWS)

    @patch('playbook_overlay.Panel', RecordingPanel)
    def test_jeweled_augments_are_independent_in_matching_ticks_and_starlight(self):
        from choice_layout import viewport_frames
        from game_playbook import match_offer
        from pick_banner import render_pick_banner
        from playbook_overlay import PlaybookHUD
        import game_playbook

        owner = SimpleNamespace(target_hwnd=1, target_rect=(0, 0, 1920, 1080), mon={}, log_path=None)
        state = {'heroId':119, 'gameMode':'KIWI', 'state':'in_game'}
        hud = PlaybookHUD(self.fail)
        hud.sync_state(owner, state)
        idx = next(i for i, r in enumerate(hud.progress.routes) if r['id']=='draven-home-office')
        hud.progress.select(idx, 'follow')
        hud._sync_choice()
        frames = viewport_frames(1920,1080,3)
        jewels = {1048:'珠光护手', 3123:'珠光手镯'}
        for held, offered in (({1048},3123), ({3123},1048), ({1048,3123},3123), ({1048,3123},1048)):
            with self.subTest(held=held, offered=offered):
                slots = [['其他卡一'], [jewels[offered]], ['其他卡二']]
                rows = [dict(id=offered, name=jewels[offered], choiceContext={'kind':'augment'})]
                offer = dict(heroId=119, slots=slots, winrate={'rows':rows}, guideHeld=sorted(held))
                _, matches = match_offer(119, offer, slots, routes=hud.progress.routes)
                expected = [] if offered in held else [offered]
                self.assertEqual([m.rune_id for m in matches if m], expected)
                hud.progress._update(frozenset(held))
                stars = []

                def capture(*args, **kwargs):
                    image, spots = render_pick_banner(*args, **kwargs)
                    stars.extend(rid for rid, *_ in spots.starred)
                    return image, spots

                with patch('playbook_overlay.render_pick_banner', side_effect=capture), \
                        patch('game_playbook._tick', wraps=game_playbook._tick) as tick:
                    self.assertTrue(hud.show(owner,'pick',state,False,None,frames,offer=offer,observed=slots))
                self.assertEqual(hud.progress.held, held)
                self.assertEqual(tick.call_count, len(held))
                self.assertEqual(stars, expected)

    @patch('playbook_overlay.Panel', RecordingPanel)
    def test_card_match_tracks_slots_and_ignores_a_reroll_before_click_delivery(self):
        from choice_layout import viewport_frames
        from game_playbook import match_offer
        from playbook_overlay import PlaybookHUD

        owner = SimpleNamespace(target_hwnd=1,target_rect=(0,0,1920,1080),mon={},log_path=None)
        state = {'heroId':119}
        names = [['王冠之重'],['大腕'],['亮出你的剑'],['弹跳蜜蜂']]
        rows = [dict(id=rid,name=name[0],choiceContext={'kind':kind}) for name,rid,kind in
                zip(names,(3132,3018,1134,3048),('augment','augment','augment','theme_ability'))]
        offer = {'heroId':119,'slots':names,'winrate':{'rows':rows}}
        _, slots = match_offer(119,offer,names)
        self.assertEqual(slots[1].routes,((0,True),(2,True),(1,False)))
        # 亮出你的剑 is a statistical core but remains a backup for the guide.
        self.assertIn((3,True),slots[2].routes)
        self.assertIn((0,False),slots[2].routes)
        self.assertTrue(all(not core for j,core in slots[2].routes if j!=3))
        self.assertIsNone(slots[3])
        frames = viewport_frames(1920,1080,4)
        hud = PlaybookHUD(self.fail)
        with patch.object(hud,'preview_at_cursor',return_value=False):
            self.assertTrue(hud.show(owner,'pick',state,False,None,frames,offer=offer,observed=names))
            self.assertFalse(any(key.startswith('card-match-') for key in hud.panel.spots))
            self.assertEqual(set(hud.panel.spots),{'prev','next'})
            hud.panel.actions.append('prev')
            hud.show(owner,'pick',state,False,None,frames,offer=offer,observed=names)
            self.assertEqual(hud.progress.route(hud.route)['kind'], 'stats')
            hud.panel.actions.append('next')
            hud.show(owner,'pick',state,False,None,frames,offer=offer,observed=names)
            self.assertEqual(hud.progress.route(hud.route)['title'],'居家办公流德莱文')
            before=hud.panel.image.tobytes()
            left,top=hud.panel.pos
            self.assertLess(top+hud.panel.image.height,frames[0][1])
            self.assertLessEqual(abs(left+hud.panel.image.width/2-960),1)
            # A stale, previously queued per-slot click cannot alter the route.
            changed=[names[0],['尚未识别'],names[2],names[3]]
            hud.panel.actions.append('card-match-1-3018')
            hud.show(owner,'pick',state,False,None,frames,offer=offer,observed=changed)
            self.assertEqual((hud.route,hud.followed),(0,0))
            self.assertNotEqual(hud.panel.image.tobytes(),before)
            self.assertEqual((hud.panel.pos,hud.progress.held),((left,top),frozenset()))
            hud.show(owner,'pick',state,False,None,frames,offer=offer,observed=[[]]*4)
            self.assertNotIn('next-match',hud.panel.spots)

    @patch('playbook_overlay.Panel', RecordingPanel)
    def test_tab_ignores_hover_shift_paging_and_unrelated_actions(self):
        from playbook_overlay import PlaybookHUD

        hud = PlaybookHUD(self.fail)
        owner = SimpleNamespace(target_hwnd=5, target_rect=(-1920, 0, 0, 1080), mon={}, log_path=None)

        def show(*keys):
            self.assertTrue(hud.show(owner, 'tab', {'heroId': 119}, True,
                                     lambda key: 0x8000 if key in keys else 0))
            self.assertEqual(set(hud.panel.spots), TAB_ARROWS)
            self.assertIsNone(hud.hover_rect)

        with patch('playbook_overlay.cursor_local', side_effect=AssertionError('cursor read')):
            show()
            base = hud.panel.image.tobytes()
            show()  # A visible frame with no keys would arm ShiftPaging in pick or shop.
            show(0x10, 0x27)
            self.assertEqual(hud.route, 0)
            show()
            show(0x10, 0x25)
            self.assertEqual(hud.route, 0)
            hud.panel.actions.extend(('route-2', 'next', 'detail', 'dismiss', 'held-1048', 'policy-lock'))
            show()
            self.assertFalse(hud.expanded)
            self.assertEqual((hud.route, hud.progress.policy), (0, 'auto'))
            self.assertFalse(hud.progress.held)
            self.assertEqual(hud.panel.image.tobytes(), base)
            self.assertEqual(hud.panel.uploads, 1)

    @patch('playbook_overlay.Panel', RecordingPanel)
    def test_tab_clicks_wrap_keep_lock_and_follow_across_scenes(self):
        from playbook_overlay import PlaybookHUD

        hud = PlaybookHUD(self.fail)
        owner = SimpleNamespace(target_hwnd=5, target_rect=(-1920, 0, 0, 1080), mon={}, log_path=None)
        state = {'heroId': 119}

        def show(scene='tab'):
            self.assertTrue(hud.show(owner, scene, state, False, None))
            if scene == 'tab':
                self.assertEqual(set(hud.panel.spots), TAB_ARROWS)

        show()
        first = hud.panel.image.tobytes()
        hud.panel.actions.append('tab-next')
        show()
        self.assertNotEqual(first, hud.panel.image.tobytes())
        self.assertEqual((hud.route, hud.followed, hud.progress.main, hud.progress.policy), (1, 1, 1, 'follow'))
        hud.hide()
        hud.shop_anchor = (1310, 180, 1)
        for scene in ('pick', 'book', 'shop', 'tab'):
            with self.subTest(scene=scene):
                show(scene)
                self.assertEqual((hud.route, hud.followed, hud.progress.main), (1, 1, 1))
                if scene != 'tab':
                    self.assertTrue(TAB_ARROWS.isdisjoint(hud.panel.spots))

        hud.progress.select(1, 'lock')
        last = len(hud.progress.routes) - 1
        for action, target in (('tab-prev', 0), ('tab-prev', last), ('tab-next', 0)):
            hud.panel.actions.append(action)
            show()
            self.assertEqual((hud.route, hud.followed, hud.progress.main, hud.progress.policy),
                             (target, target, target, 'lock'))

    @patch('playbook_overlay.Panel', RecordingPanel)
    def test_tab_completed_click_survives_immediate_release_once(self):
        from playbook_overlay import PlaybookHUD

        hud = PlaybookHUD(self.fail)
        owner = SimpleNamespace(target_hwnd=5, target_rect=(0, 0, 1920, 1080), mon={}, log_path=None)
        state = {'heroId': 119}
        self.assertTrue(hud.show(owner, 'tab', state, False, None))
        self.assertIn('tab-next', hud.panel.spots)
        hud.panel.actions.append('tab-next')
        hud.hide()  # Key up after mouse up, before the next Tab render.
        self.assertFalse(hud.panel.spots)
        self.assertEqual((hud.route, hud.followed, hud.progress.policy), (1, 1, 'follow'))
        self.assertTrue(hud.show(owner, 'book', state, False, None))
        self.assertEqual(hud.route, 1)
        self.assertTrue(hud.show(owner, 'tab', state, False, None, visit=2))
        self.assertEqual((hud.route, hud.progress.main), (1, 1))

    @patch('playbook_overlay.Panel', RecordingPanel)
    def test_manual_close_individual_plate_for_one_visit(self):
        from playbook_overlay import PlaybookHUD

        hud = PlaybookHUD(self.fail)
        owner = SimpleNamespace(target_hwnd=5,target_rect=(0,0,1920,1080),mon={},log_path=None)

        def show(visit,scene='book'):
            self.assertTrue(hud.show(owner,scene,{'heroId':119},False,None,visit=visit))

        show(1)
        self.assertIn('dismiss-play',hud.panel.spots)
        hud.panel.actions.append('route-3')
        show(1)
        self.assertEqual(hud.progress.route(hud.route)['kind'], 'stats')
        self.assertNotIn('dismiss-play',hud.panel.spots)
        hud.panel.actions.append('route-0')
        show(1)
        self.assertTrue({'dismiss-runes','dismiss-items','dismiss-play'} <= hud.panel.spots.keys())
        hud.panel.actions.append('dismiss-items')
        show(1)
        self.assertNotIn('dismiss-items',hud.panel.spots)
        hud.panel.actions.append('next')
        show(1)
        self.assertNotIn('dismiss-items',hud.panel.spots)
        show(1,'tab')
        self.assertEqual(set(hud.panel.spots), TAB_ARROWS)
        show(1)
        self.assertNotIn('dismiss-items',hud.panel.spots)
        show(2)
        self.assertIn('dismiss-items',hud.panel.spots)

    @patch('playbook_overlay.Panel', RecordingPanel)
    def test_pick_shift_paging_and_stale_actions_across_tab(self):
        from playbook_overlay import PlaybookHUD

        hud = PlaybookHUD(self.fail)
        owner = SimpleNamespace(target_hwnd=111,target_rect=(-1920,0,0,1080),mon={},log_path=None)

        def show(*keys,scene='pick'):
            self.assertTrue(hud.show(owner,scene,{'heroId':119},True,lambda k: 0x8000 if k in keys else 0))
            self.assertEqual(set(hud.panel.spots),{'prev','next'} if scene=='pick' else TAB_ARROWS)

        show()
        show(0x10,0x27)
        self.assertEqual(hud.route,0)
        show()
        show(0x10,0x27)
        self.assertEqual(hud.route,1)
        show(0x10,0x27)
        self.assertEqual(hud.route,1)
        hud.panel.actions.append('next')
        show(scene='tab')
        show()
        self.assertEqual((hud.route,hud.followed),(1,1))

    @patch('playbook_overlay.Panel', RecordingPanel)
    def test_tab_direction_keys_are_edges_and_keep_lock_policy(self):
        from playbook_overlay import PlaybookHUD

        hud = PlaybookHUD(self.fail)
        owner = SimpleNamespace(target_hwnd=111,target_rect=(-1920,0,0,1080),mon={},log_path=None)
        state = {'heroId':119}
        hud.sync_state(owner,state)

        def step(*keys, enabled=True):
            self.assertFalse(hud.book.poll(hud,enabled,lambda k: 0x8000 if k in keys else 0,True))
            self.assertTrue(hud.show(owner,'tab',state,False,None))
            self.assertEqual(set(hud.panel.spots), TAB_ARROWS)
            return hud.route

        self.assertEqual(step(0x27),0)
        step()
        first = hud.panel.image.tobytes()
        self.assertEqual(step(0x27),1)
        self.assertEqual((hud.followed,hud.progress.policy),(1,'follow'))
        self.assertNotEqual(first,hud.panel.image.tobytes())
        uploads = hud.panel.uploads
        self.assertEqual(step(0x27),1)
        self.assertEqual(hud.panel.uploads,uploads)
        for modifier in (0x10,0x11,0x12,0x5B,0x5C,0x25):
            step()
            self.assertEqual(step(modifier,0x27),1)
        step()
        self.assertEqual(step(0x25),0)
        step()
        hud.progress.select(0,'lock')
        last = len(hud.progress.routes) - 1
        self.assertEqual(step(0x25),last)
        self.assertEqual((hud.followed,hud.progress.policy),(last,'lock'))
        step(enabled=False)
        self.assertEqual(step(0x27),last)
        owner.target_hwnd = 222
        hud.sync_state(owner,state)
        self.assertEqual(step(0x27),0)

    @patch('playbook_overlay.Panel', RecordingPanel)
    def test_manual_hold_entry_pin_tab_escape_and_focus(self):
        from playbook_overlay import PlaybookHUD
        hud = PlaybookHUD(self.fail)
        owner = SimpleNamespace(target_hwnd=5,target_rect=(0,0,1920,1080),mon={},log_path=None)
        hud.sync_state(owner,{'heroId':119})

        def poll(*keys,tab=False,entry=False,enabled=True):
            return hud.book.poll(hud,enabled,lambda k: 0x8000 if k in keys else 0,tab,entry)

        self.assertFalse(poll())
        self.assertTrue(poll(0xC0))
        self.assertTrue(poll(0xC0))
        self.assertEqual(hud.book.visit,1)
        self.assertFalse(poll())
        self.assertFalse(poll(0x11,0xC0))
        self.assertTrue(poll(entry=True))
        self.assertTrue(hud.book.pinned)
        self.assertFalse(poll(tab=True))
        self.assertTrue(poll())
        self.assertEqual(hud.book.visit,2)
        self.assertFalse(poll(0x1B))
        self.assertFalse(poll())
        self.assertTrue(poll(entry=True))
        self.assertFalse(poll(0xC0))
        self.assertTrue(poll(entry=True))
        self.assertFalse(poll(enabled=False))
        self.assertFalse(poll(0xC0))
        self.assertFalse(hud.book.pinned)

    @patch('playbook_overlay.Panel', RecordingPanel)
    @patch('playbook_overlay.cursor_local', return_value=None)
    def test_manual_tab_is_current_choice_and_close_preserves_it(self, cursor):
        from playbook_overlay import PlaybookHUD, frame_for
        hud = PlaybookHUD(self.fail)
        owner = SimpleNamespace(target_hwnd=5,target_rect=(0,0,1920,1080),mon={},log_path=None)
        state = {'heroId':119}
        hud.sync_state(owner,state)

        def show(action=None):
            if action:
                hud.panel.actions.append(action)
            self.assertTrue(hud.show(owner,'book',state,False,None,visit=hud.book.visit))
            self.assertTrue(hud.expanded)
            self.assertLessEqual(hud.panel.image.height,frame_for('book',(1920,1080))[4])
            self.assertFalse({'prev','next','policy-auto','policy-follow','policy-lock'} & hud.panel.spots.keys())
            self.assertTrue({'route-0','route-1','dismiss'} <= hud.panel.spots.keys())

        show()
        uploads = hud.panel.uploads
        show()
        self.assertEqual(hud.panel.uploads,uploads)
        show('route-1')
        self.assertEqual((hud.route,hud.followed),(1,1))
        if hud.detail_pages > 1:
            first = hud.panel.image.tobytes()
            show('detail-next')
            self.assertEqual(hud.detail_page,1)
            self.assertNotEqual(first,hud.panel.image.tobytes())
            show('detail-prev')
            self.assertEqual(first,hud.panel.image.tobytes())
        self.assertEqual((hud.route,hud.followed),(1,1))
        hud.hide()
        self.assertEqual(hud.route,1)
        self.assertFalse(hud.panel.visible)
        self.assertFalse(hud.panel.spots)
        show()
        show('route-1')
        self.assertEqual((hud.followed,hud.progress.policy),(1,'follow'))
        show('route-0')
        self.assertEqual((hud.followed,hud.progress.policy),(0,'follow'))
        hud.book.pinned=True
        hud.panel.actions.append('dismiss')
        self.assertFalse(hud.show(owner,'book',state,False,None))
        self.assertFalse(hud.book.pinned)
        self.assertFalse(hud.panel.visible)
        self.assertEqual((hud.followed,hud.progress.policy),(0,'follow'))


class SonaPlaybookRegression(unittest.TestCase):
    @patch('playbook_overlay.Panel', RecordingPanel)
    def test_milk_shield_real_hand_and_all_four_views(self):
        from game_playbook import CardMatch, match_offer
        from playbook_overlay import PlaybookHUD
        import panel_design
        self.enterContext(patch.object(panel_design, 'ASSETS', str(_fixture_payload()/'dist/assets')))
        panel_design.choice_catalog.cache_clear()
        self.addCleanup(panel_design.choice_catalog.cache_clear)

        owner = SimpleNamespace(target_hwnd=37, target_rect=(0, 0, 1920, 1080), mon={}, log_path=None)
        state = {'heroId': 37, 'gameMode': 'KIWI', 'state': 'in_game'}
        hud = PlaybookHUD(self.fail)
        hud.sync_state(owner, state)
        self.assertTrue(hud.progress.routes)
        self.assertEqual(hud.progress.routes[-1]['title'], '高胜率组合')
        self.assertEqual(hud.progress.route(0)['id'], 'dsh-37-1')
        hud.progress.select(0, 'follow')
        hud._sync_choice()
        route = hud.progress.route(0)
        self.assertIn('奶盾', route['title'])
        self.assertEqual({r['id'] for r in route['runes']}, {1095, 1388})
        self.assertIn(1030, [r['id'] for r in route['backup']])
        self.assertEqual((len(route['items']), len(route['itemAlternatives'])), (6, 1))

        hand = [(1344, '最终形态'), (1030, '尤里卡'), (1335, '夺金')]
        slots = [[name] for _, name in hand]
        rows = [{'id': rid, 'name': name, 'choiceContext': {'kind': 'augment'}} for rid, name in hand]
        offer = {'heroId': 37, 'choiceComplete': True, 'slots': slots, 'winrate': {'rows': rows}}
        matches, cards = match_offer(37, offer, slots)
        self.assertEqual(matches, ((0, (), ('尤里卡',)),))
        self.assertEqual(cards, (None, CardMatch(1030, ((0, False),)), None))
        for sample, observed in [(dict(offer, guideHeld=[1030]), slots),
                                 (offer, [slots[0], [], slots[2]])]:
            self.assertEqual(match_offer(37, sample, observed), ((), (None, None, None)))

        def show(scene, **options):
            self.assertTrue(hud.show(owner, scene, state, False, None, **options))
            self.assertTrue(hud.panel.visible)
            self.assertIsNotNone(hud.panel.image.getchannel('A').getbbox(), scene)
            self.assertEqual(hud.route, 0)

        show('pick', offer=offer, observed=slots)
        from pick_banner import offer_paint
        self.assertEqual(offer_paint(tuple(rid for rid, _ in hand), 3), 'prismatic')
        self.assertFalse(hud.progress.held)
        hit = hud.panel.image.copy()
        show('pick', offer=dict(offer, guideHeld=[1030]), observed=slots)
        # The same three cards should lose only the right-hand backup highlight.
        left = (0, 0, hit.width//2, hit.height)
        right = (hit.width//2, 0, hit.width, hit.height)
        self.assertEqual(hit.crop(left).tobytes(), hud.panel.image.crop(left).tobytes())
        self.assertNotEqual(hit.crop(right).tobytes(), hud.panel.image.crop(right).tobytes())
        from tab_banner import render_tab_banner
        with patch('playbook_overlay.render_tab_banner', wraps=render_tab_banner) as render:
            show('tab')
            expected, _ = render_tab_banner(*render.call_args.args[:6], paint='gold')
            self.assertEqual(hud.panel.image.tobytes(), expected.tobytes())
        self.assertEqual(set(hud.panel.spots), TAB_ARROWS)
        show('book')
        self.assertTrue({'route-0', 'route-1'} <= hud.panel.spots.keys())
        self.assertFalse({'policy-auto', 'policy-follow', 'policy-lock'} & hud.panel.spots.keys())
        hud.shop_anchor = (1310, 180, 1)
        show('shop')
        self.assertEqual({k for k in hud.panel.spots if k.startswith('gear-')},
                         {'gear-' + str(i) for i in range(6)})


if __name__ == '__main__':
    unittest.main()

