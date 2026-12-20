import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from loading_card_readings import (LoadingReadings, READOUT_OFFSET, READOUT_WIDTH, own_name_columns,
                                   positions, render_row, visible_cells)


class ReadingsTest(unittest.TestCase):
    def test_every_bundled_champion_draws_both_numbers_in_a_full_lineup(self):
        # Read the same bundle as the renderer, independently of the local update cache.
        from data_snapshot import DATA
        heroes = json.loads((DATA/'champion-titles.json').read_text('utf-8-sig'))
        stats = json.loads((DATA/'hero-overview.json').read_text('utf-8-sig'))['rows']
        self.assertEqual(set(heroes), set(stats))
        self.assertGreaterEqual(len(heroes), 173)
        ids = sorted(map(int, heroes))
        self.assertEqual(sorted(v['rank'] for v in stats.values()), list(range(1,len(ids)+1)))
        for hero, values in stats.items():
            self.assertTrue(0 <= values['wr'] <= 1 and values['games'] > 0, hero)
            self.assertEqual(values['total'], len(ids), hero)
        for width, height in ((1280,720), (1920,1080), (3840,2160)):
            scale, centers, tops = positions(width, height)
            for start in range(0, len(ids), 10):
                lineup = [ids[(start+i)%len(ids)] for i in range(10)]
                for side, top in enumerate(tops):
                    row = lineup[side*5:side*5+5]
                    image, (left,y) = render_row(row, [True]*5, stats, lineup[0], centers, top, scale)
                    self.assertEqual(y, top)
                    mask = np.asarray(image)[:,:,3] >= 128
                    cell_width = round(READOUT_WIDTH*scale)
                    for hero, center in zip(row, centers):
                        x = center-round(READOUT_OFFSET*scale)-cell_width//2-left
                        cell = mask[:,x:x+cell_width]
                        split = image.height//2
                        self.assertTrue(cell[:split-1].any() and cell[split+1:].any(), (hero,width,side))

    def test_recorded_kiwi_frame_finds_ten_cards_and_repositions_local_player(self):
        from PIL import Image
        source = Path(__file__).parent/'verification/20261219-stage-gallery/frames/load-0.jpg'
        with Image.open(source) as frame:
            screen = np.asarray(frame.convert('RGB'))[:,:,::-1]
        height,width = screen.shape[:2]
        rect = (0,0,width,height)
        scale,centers,tops = positions(width,height)
        def grab(box):
            x,y = box['left'],box['top']
            return screen[y:y+box['height'], x:x+box['width']]
        capture = SimpleNamespace(grab=grab)
        self.assertEqual(visible_cells(capture,rect,centers,tops,scale), ((True,)*5,)*2)
        self.assertEqual(own_name_columns(capture,rect,centers,tops[1],scale), [3])
        owner = SimpleNamespace(target_rect=rect, target_hwnd=1)
        # The logged API lists Master Yi first. The actual card is between Ivern and Thresh.
        teams = [[875,112,517,122,27], [11,81,23,427,412]]
        rows = LoadingReadings()._confirm_kiwi_rows(capture,owner,11,1,teams,centers,tops,scale)
        self.assertEqual(rows, [[875,112,517,122,27], [81,23,427,11,412]])

    def fixture(self, width, height, visible=True):
        scale, centers, tops = positions(width,height)
        capture = Mock()
        def grab(box):
            self.assertIn(box['top']+box['height']//2, [109+v+round(38*scale) for v in tops])
            line = np.full((box['height'],width,4),255,dtype='uint8')
            if visible:
                for x in centers:
                    line[:,x-round(248*scale):x-round(49*scale),:3] = [19,16,13]
            return line
        capture.grab.side_effect = grab
        return scale,centers,tops,capture

    def test_text_occupies_only_left_of_native_portrait_and_false_background_is_rejected(self):
        for width,height in ((3840,2160),(1920,1080),(1280,720),(2560,1080)):
            scale,centers,tops,capture = self.fixture(width,height)
            rect = (-26,109,width-26,height+109)
            visible = visible_cells(capture,rect,centers,tops,scale)
            self.assertEqual(visible,((True,)*5,)*2)
            ids = [1,None,3,4,5]
            table = {str(i):dict(wr=.533,rank=157) for i in (1,3,4)}
            image,(left,top) = render_row(ids,visible[0],table,1,centers,tops[0],scale)
            ys,xs = np.nonzero(np.array(image)[:,:,3])
            occupied = xs + left
            for i,center in enumerate(centers):
                near = occupied[np.abs(occupied-center) < 250*scale]
                if i in (1,4):
                    self.assertEqual(near.size,0)
                else:
                    self.assertGreater(near.size,10)
                    self.assertLess(near.max(),center-55*scale)
            empty = self.fixture(width,height,False)[-1]
            self.assertEqual(visible_cells(empty,rect,centers,tops,scale),((False,)*5,)*2)

    def test_card_order_uses_physical_rows_and_waits_for_confirmed_columns(self):
        width,height=1920,1080
        _,_,_,capture=self.fixture(width,height)
        hud=LoadingReadings()
        owner=SimpleNamespace(target_rect=(-26,109,width-26,height+109), target_hwnd=1,mon={},log_path=None)
        windows=[]
        def create(*args,**kwargs):
            window=Mock(visible=True,desired=True); windows.append(window);return window
        allies = [200,56,25,75,267]
        enemies = [117,13,235,45,41]
        table={str(i):dict(wr=.50,rank=i) for i in allies+enemies}
        event={'heroId':200,'loadingRoster':{'allies':allies,'enemies':enemies}}
        with (patch('loading_card_readings.snapshot',return_value={'rows':table}),
              patch('loading_card_readings.render_row',wraps=render_row) as render):
            hud.refresh(owner,event,lambda:capture,create,0)
            self.assertEqual(len(windows),0)
            event['loadingRoster']['cardRows'] = [enemies,allies]
            hud.refresh(owner,event,lambda:capture,create,.6)
            self.assertEqual(len(windows),2)
            self.assertEqual([call.args[0] for call in render.call_args_list], [enemies,allies])
            self.assertTrue(all(call.args[2] is table for call in render.call_args_list))
            self.assertGreater(windows[1].inline_anchor[1],windows[0].inline_anchor[1])
            hud.refresh(owner,event,lambda:capture,create,1.2)
            for window in windows: window.show_image.assert_called_once()
            hud.hide()
            for window in windows: window.hide.assert_called_once()
            hud.close()
            for window in windows: window.close.assert_called_once()

    def test_kiwi_loading_name_resolves_local_seat_in_either_row(self):
        # Reproduce the canonical API order for the observed match. The native
        # name marker puts Ashe in physical slot two, after Xerath.
        allies = [22,101,804,950,81]
        enemies = [64,1,38,875,103]
        for width,height in ((3840,2160),(1920,1080)):
            for own_line in (0,1):
                with self.subTest(width=width, own_line=own_line):
                    scale,centers,tops,capture = self.fixture(width,height)
                    scanline = capture.grab.side_effect
                    columns = []
                    def grab(box):
                        if box['height'] == 2*max(1,round(8*scale))+1:
                            return scanline(box)
                        self.assertEqual(box['top'],109+tops[own_line]+round(93*scale))
                        strip = np.zeros((box['height'],width,4),dtype=np.uint8)
                        for col in columns:
                            center = centers[col]
                            strip[2:round(15*scale),center-round(10*scale):center+round(10*scale),:3] = [10,190,250]
                        return strip
                    capture.grab.side_effect = grab
                    hud = LoadingReadings()
                    owner = SimpleNamespace(target_rect=(-26,109,width-26,height+109),
                                            target_hwnd=1,mon={},log_path=None)
                    teams = [allies,enemies] if own_line == 0 else [enemies,allies]
                    event = {'heroId':22,'loadingRoster':{'cardRows':teams,'localCardRow':own_line}}
                    expected = [101,22,804,950,81]
                    table = {str(cid):dict(wr=.440 if cid == 22 else .496,rank=171 if cid == 22 else cid)
                             for cid in allies+enemies}
                    table['101']['rank'] = 84
                    with patch('loading_card_readings.render_row',wraps=render_row) as render:
                        create = lambda *a, **kw: Mock(visible=True,desired=True)
                        hud.refresh(owner,event,lambda:capture,create,0,table=table)
                        self.assertEqual([call.args[0] for call in render.call_args_list], [enemies])
                        columns[:] = [1]
                        hud.refresh(owner,event,lambda:capture,create,.6,table=table)
                        self.assertEqual(render.call_args.args[0],expected)
                        self.assertEqual((render.call_args.args[2]['22']['rank'],
                                          render.call_args.args[2]['101']['rank']),(171,84))
                        columns.clear()
                        hud.refresh(owner,event,lambda:capture,create,1.2,table=table)
                        self.assertEqual(render.call_count,2)
                        columns[:] = [0,1]
                        hud.refresh(owner,event,lambda:capture,create,1.8,table=table)
                        hud.windows[own_line].hide.assert_not_called()
                        self.assertEqual(hud.own_seat[1], 1)
                        owner.target_hwnd = 2
                        hud.refresh(owner,event,lambda:capture,create,2.4,table=table)
                        hud.windows[own_line].hide.assert_called_once()
                        self.assertIsNone(hud.own_seat)

    def test_loading_90_percent_recovers_missing_row_without_repainting_other_row(self):
        teams = [[58,80,86,876,202],[4,166,55,82,3]]
        event = {'heroId':4,'loadingRoster':{'cardRows':teams,'localCardRow':1}}
        owner = SimpleNamespace(target_rect=(0,0,3840,2160), target_hwnd=8,mon={},log_path=None)
        table = {str(i):dict(wr=.50,rank=i) for row in teams for i in row}
        hud = LoadingReadings()
        def create(*a, **kw):
            return Mock(visible=True, desired=True, hidden_by_focus=False)
        def scan(t):
            hud.refresh(owner,event,lambda:None,create,t,table=table)
        full,blank = (True,)*5, (False,)*5
        with (patch('loading_card_readings.visible_cells',return_value=(full,full)) as cells,
              patch('loading_card_readings.own_name_columns',return_value=[2]) as position,
              patch('loading_card_readings.render_row',wraps=render_row) as draw):
            scan(0.)
            self.assertEqual(draw.call_args.args[0], [166,55,4,82,3])
            upper, lower = hud.windows
            lower.visible = lower.desired = False
            def restore(image, persistent):
                lower.visible = lower.desired = True
                return True
            lower.show_image.side_effect = restore
            scan(.6)
            self.assertEqual(lower.show_image.call_count, 2)
            lower.visible = False
            lower.hidden_by_focus = True
            scan(1.2)
            self.assertEqual(lower.show_image.call_count, 2)
            lower.visible = True
            lower.hidden_by_focus = False
            cells.return_value = full, blank
            scan(1.8)
            lower.hide.assert_not_called()
            cells.return_value = full, full
            scan(2.4)
            self.assertEqual(lower.show_image.call_count, 2)
            cells.return_value = full, blank
            scan(3.)
            scan(3.6)
            lower.hide.assert_called_once()
            cells.return_value = full, full
            scan(4.2)
            self.assertEqual(lower.show_image.call_count, 3)
            upper.show_image.assert_called_once()
            position.assert_called_once()
            cells.return_value = blank, blank
            scan(4.8)
            upper.hide.assert_called_once()
            self.assertEqual(lower.hide.call_count, 2)

    def test_single_obscured_line_does_not_invalidate_a_row(self):
        for w,h in ((3840,2160),(1920,1080),(1280,720)):
            scale,centers,tops,capture = self.fixture(w,h)
            grab = capture.grab.side_effect
            def obscured(box):
                lines = grab(box)
                lines[len(lines)//2] = 255
                return lines
            capture.grab.side_effect = obscured
            self.assertEqual(visible_cells(capture,(-26,109,w-26,h+109),centers,tops,scale),
                             ((True,)*5,)*2)

    def test_real_loading_capture_only_paints_two_card_rows_and_retires_them(self):
        from PIL import Image
        import overlay
        from test_foreground_gate import RecordingShower

        base = Path(__file__).parent / 'research/display-logic-20261118/card-review/style-gallery/media/flow-loading.webp'
        with Image.open(base) as photo:
            screen = np.asarray(photo.convert('RGB'))[:, :, ::-1]
        height, width = screen.shape[:2]
        rect = (0, 0, width, height)
        def grab(box):
            x, y = box['left'], box['top']
            return screen[y:y+box['height'], x:x+box['width']]
        capture = SimpleNamespace(grab=grab)
        scale, centers, tops = positions(width, height)
        self.assertEqual(visible_cells(capture, rect, centers, tops, scale), ((True,)*5,)*2)

        teams = [[799,104,80,902,222], [31,84,74,21,517]]
        event = {'heroId':799, 'loadingRoster':{'cardRows':teams}}
        table = {str(ident): {'wr':.523, 'rank':15} for row in teams for ident in row}
        sh = RecordingShower()
        sh.mode = 'draft'
        sh.panel = sh.fake
        sh.fake.target_kind, sh.fake.target_rect, sh.fake.target_hwnd = 'game', rect, 4
        sh.fake.log_path, sh.fake.mon = None, {}
        sh.draft_right = Mock(desired=True)
        sh.comparison_panel = Mock()
        sh.loading_readings = LoadingReadings()
        sh.choice_capture = lambda: capture

        with (patch.object(overlay, 'game_visible', return_value=True),
              patch.object(overlay, 'Panel', side_effect=lambda *a, **kw: Mock(visible=True,desired=True)) as spawn,
              patch('player_overview.snapshot', return_value={'rows':table})):
            self.assertTrue(sh.show_loading(event))
            self.assertEqual(sh.fake.images, [])
            sh.comparison_panel.hide.assert_called_once()
            sh.draft_right.hide.assert_called_once()
            self.assertEqual(spawn.call_count, 2)
            for n, window in enumerate(sh.loading_readings.windows):
                self.assertTrue(spawn.call_args_list[n].kwargs['decorative'])
                self.assertEqual(window.view_kind, 'loading-reading')
                image = window.show_image.call_args.args[0]
                left, top = window.inline_anchor
                self.assertEqual(top, tops[n])
                mask = np.asarray(image)[:,:,3] > 0
                xx = np.flatnonzero(mask.any(axis=0)) + left
                for x in centers:
                    glyph_x = xx[(xx > x-250*scale) & (xx < x-55*scale)]
                    self.assertGreater(glyph_x.size, 10)
                self.assertLess(mask.mean(), .12)
            sh.clear_loading()
            for window in sh.loading_readings.windows:
                window.hide.assert_called_once()
            self.assertIsNone(sh.loading_event)
            self.assertIsNone(sh.loading_hero_table)
