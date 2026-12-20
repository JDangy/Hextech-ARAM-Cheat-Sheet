import unittest
from PIL import Image,ImageDraw
import choice_layout
import panel_design
import panel_tactical

class ChoiceLayout(unittest.TestCase):
    def test_reroll_checks_current_geometry_and_recomputes_footer_heights(self):
        from unittest.mock import Mock, patch
        import overlay
        rect = (-1280, 30, 0, 750)
        key = ('same-offer', 42, rect, 3)
        frames = choice_layout.viewport_frames(1280, 720, 3)
        shower = overlay.Shower.__new__(overlay.Shower)
        shower.measured_choice = key, frames
        with (patch.object(shower, 'choice_capture', return_value=Mock()),
              patch.object(overlay, 'choice_visibility_occlusions', return_value=([], [])),
              patch.object(choice_layout, 'still_visible', return_value=True) as rails,
              patch.object(choice_layout, 'captured_detail_lane', return_value='below')):
            result = shower.reroll_layout(key, rect, (90, None, 180))
            self.assertEqual(result['frames'], frames)
            self.assertEqual(result['footerHeights'], [90, None, 180])
            self.assertEqual(shower.choice_detail_lane, 'below')
            self.assertIsNone(shower.reroll_layout(('another-offer', 42, rect, 3), rect, (180,)*3))
            rails.assert_called_once()
            rails.return_value = False
            self.assertIsNone(shower.reroll_layout(key, rect, (180,)*3))

    def event(self, identifiers):
        from card_presets import official_cards
        source = official_cards()
        rows = [{'id': identifier, 'name': source['cards'][str(identifier)]['name'],
                 'rankInTier': 5, 'tierTotal': 39, 'tier': 'prismatic',
                 'stat': {'wr': .581, 'games': 327017}}
                for identifier in identifiers]
        return {'slots': [[row['name']] for row in rows], 'winrate': {'rows': rows},
                'headliner': {'gameBuild': source['reviewedBuilds'][0]}}

    def test_offline_heights_and_unreviewed_cards_use_distinct_placements(self):
        from card_presets import footer_height
        frames = [(0, 0, 644, 1058), (655, 0, 644, 1058), (1310, 0, 644, 1058)]
        build = self.event((1048,))['headliner']['gameBuild']
        for identifier in (1048, 1058, 1079, 1353):
            self.assertEqual(footer_height(identifier, build), 180)
        self.assertEqual(footer_height(2102, build), 90)
        self.assertIsNone(footer_height(1048, 'unreviewed'))
        self.assertIsNone(footer_height(None, build))
        layout = choice_layout.place_footers(frames, (1954, 1058), (180, 90, None))
        self.assertEqual(layout['bands'], [(0, 790, 644, 970), (655, 880, 1299, 970), None])

    def test_unreviewed_cards_share_a_compact_line_above_native_badges(self):
        frames = [(0, 0, 644, 1058), (655, 0, 644, 1058), (1310, 0, 644, 1058)]
        frame = Image.new('RGB', (1954, 1058))
        native = ImageDraw.Draw(frame)
        for x, _, _, _ in frames[:2]:
            native.rectangle((x + 120, 952, x + 220, 968), fill='white')
        rows = panel_design.normalize(self.event((1211, 1301, 3132)), 'popup')['rows']
        initial = choice_layout.place_footers(frames, frame.size, (None,) * 3)
        measured = choice_layout.fit_live_footers(frame, initial, rows, 'signOnly')

        self.assertFalse(measured['needsFooterProbe'])
        self.assertEqual(measured['footerHeights'], [90, 90, 90])
        self.assertEqual([box[1] for box in measured['bands']], [843, 843, 843])
        self.assertTrue(all(box[3] < 952 for box in measured['bands']))

    def compact_layout_between_body_and_badge(self, body_bottom):
        frames = [(0, 0, 644, 1058), (655, 0, 644, 1058), (1310, 0, 644, 1058)]
        frame = Image.new('RGB', (1954, 1058))
        native = ImageDraw.Draw(frame)
        native.rectangle((655 + 110, 845, 655 + 530, body_bottom), fill='white')
        for x, _, _, _ in frames:
            native.rectangle((x + 130, 938, x + 250, 970), fill='white')
        rows = panel_design.normalize(self.event((1211, 1301, 3132)), 'popup')['rows']
        initial = choice_layout.place_footers(frames, frame.size, (None,) * 3)
        return choice_layout.fit_live_footers(frame, initial, rows, 'signOnly')

    def test_unreviewed_compact_uses_clear_gap_between_body_and_native_badge(self):
        # 85 clear rows fit the real compact artwork and its safety padding.
        measured = self.compact_layout_between_body_and_badge(852)
        self.assertFalse(measured['needsFooterProbe'])
        self.assertTrue(all(measured['bands']))

    def test_unreviewed_compact_rejects_tight_gap_between_body_and_native_badge(self):
        # The original 71-row gap would overlap the middle card's native text.
        measured = self.compact_layout_between_body_and_badge(866)
        self.assertTrue(measured['needsFooterProbe'])
        self.assertIsNone((measured['bands'] or [None] * 3)[1])

    def test_unreviewed_compact_does_not_cover_long_native_description(self):
        frames = [(0, 0, 644, 1058), (655, 0, 644, 1058), (1310, 0, 644, 1058)]
        frame = Image.new('RGB', (1954, 1058))
        native = ImageDraw.Draw(frame)
        native.rectangle((655 + 105, 720, 655 + 540, 970), fill='white')
        rows = panel_design.normalize(self.event((1211, 1301, 3132)), 'popup')['rows']
        initial = choice_layout.place_footers(frames, frame.size, (None,) * 3)
        measured = choice_layout.fit_live_footers(frame, initial, rows, 'signOnly')
        self.assertTrue(measured['needsFooterProbe'])
        self.assertIsNone((measured['bands'] or [None] * 3)[1])

    def test_live_footer_recovers_bevel_and_last_reward_in_each_real_offer(self):
        import numpy as np

        frames = [(x, 384, 645, 1053) for x in (858, 1599, 2340)]
        for hero, ids, long_card, held, expected in (
            (904, (2102, 1068, 3263), 0, (None, None, 90), [90, 180, 90]),
            (4, (1018, 1030, 3079), 2, (180, None, None), [180, 180, 90]),
        ):
            with self.subTest(hero=hero):
                event = dict(self.event(ids), heroId=hero, showCardChampionPortrait=True)
                rows = panel_design.normalize(event, 'popup')['rows']
                frame = Image.new('RGB', (3840, 2160), '#061218')
                brush = ImageDraw.Draw(frame)
                # The final reward extends into the usual compact line. The
                # neighbouring bevel glows inside the full layout's padding.
                x = frames[long_card][0]
                brush.rectangle((x+220, 1251, x+413, 1278), fill='gold')
                brush.rectangle((x+100, 1361, x+545, 1374), fill='white')
                brush.rectangle((1702, 1333, 1711, 1348), fill=(95, 80, 68))
                if held[2]:
                    brush.rectangle((2550, 1200, 2770, 1219), fill='gold')
                # Test the first draw and a retry with the successful card
                # already visible in the screenshot.
                for previous in ((None,)*3, held):
                    initial = choice_layout.place_footers(frames, frame.size, previous)
                    if initial['bands']:
                        brush.rectangle(initial['bands'][2-long_card], fill='white')
                    result = choice_layout.fit_live_footers(frame, initial, rows, 'signOnly')
                    self.assertEqual(result['footerHeights'], expected)
                    self.assertFalse(result['needsFooterProbe'])
                    self.assertTrue(all(result['bands']))
                    if initial['bands']:
                        self.assertEqual(result['bands'][2-long_card], initial['bands'][2-long_card])
                    art, (left, top) = choice_layout.render_presets(result, rows, 'signOnly', rank_above=True)
                    for index in (long_card, 1):
                        l, t, r, b = result['bands'][index]
                        ink = np.asarray(art.getchannel('A').crop((l-left, t-top, r-left, b-top))) > 4
                        self.assertTrue(ink.any())
                        self.assertFalse(np.any(ink & (np.asarray(frame.crop((l,t,r,b))).max(axis=2) > 70)))

    def test_live_footer_preserves_adjusted_geometry_while_another_slot_retries(self):
        frames = [(i*655, 0, 644, 1058) for i in range(4)]
        frame = Image.new('RGB', (2610, 1058))
        brush = ImageDraw.Draw(frame)
        brush.rectangle((210, 873, 410, 899), fill='gold')
        brush.rectangle((2200, 800, 2390, 998), fill='white')
        rows = panel_design.normalize(self.event((2102, 1068, 3263, 1030)), 'popup')['rows']
        initial = choice_layout.place_footers(frames, frame.size, (None,)*4)
        before = choice_layout.fit_live_footers(frame, initial, rows, 'signOnly')
        self.assertTrue(before['needsFooterProbe'])
        self.assertEqual(before['footerHeights'], [90, 180, 180, None])
        self.assertNotEqual(before['bands'][0][1], 880)
        brush.rectangle((2200, 800, 2390, 998), fill='black')
        brush.rectangle(before['bands'][0], fill='white')
        after = choice_layout.fit_live_footers(frame, before, rows, 'signOnly')
        self.assertFalse(after['needsFooterProbe'])
        self.assertEqual(after['footerHeights'], [90, 180, 180, 180])
        self.assertEqual(after['bands'][:3], before['bands'][:3])

    def test_champion_portrait_tracks_the_hero_rate_only_and_keeps_both_footer_heights(self):
        from unittest.mock import patch
        from card_presets import catalogue, render
        from PIL import ImageChops

        event = dict(self.event((1048,)), heroId=901)
        row = panel_design.normalize(event, 'popup')['rows'][0]
        self.assertNotIn('portraitHeroId', row)
        event['showCardChampionPortrait'] = True
        enabled, unknown, _ = panel_design.normalize(event, 'popup')['rows']
        self.assertEqual(enabled['portraitHeroId'], 901)
        self.assertNotIn('portraitHeroId', unknown)
        picture = Image.new('RGBA', (40, 40), 'aqua')
        get_icon = panel_tactical.icon
        def icon(kind, identifier, size):
            if kind == 'hero':
                return picture.resize((size, size)) if identifier == 901 else None
            return get_icon(kind, identifier, size)

        with patch.object(panel_tactical, 'icon', side_effect=icon):
            for compact, expected_height in ((False, 180), (True, 90)):
                old = render(row, 'signOnly', compact, rank_above=True)
                new = render(enabled, 'signOnly', compact, rank_above=True)
                self.assertEqual(new.size, (644, expected_height))
                self.assertEqual(render(dict(row, portraitHeroId=999999), 'signOnly', compact).tobytes(), old.tobytes())
                changes = ImageChops.difference(old.convert('RGB'), new.convert('RGB')).getbbox()
                self.assertIsNotNone(changes)
                self.assertGreater(changes[0], 210)
                self.assertLess(changes[2], 430)
                self.assertGreater(changes[1], 55 if compact else 105)
                self.assertGreater(new.info['rate_anchor'], old.info['rate_anchor'])
                # Every existing numeric reading remains complete when a portrait is enabled.
                for style in catalogue()[1]:
                    with self.subTest(compact=compact, style=style):
                        before = render(row, style, compact, rank_above=True)
                        after = render(enabled, style, compact, rank_above=True)
                        if 'rate_anchor' in before.info:
                            self.assertIn('rate_anchor', after.info)

    def test_rank_availability_does_not_make_the_renderer_compact(self):
        from card_presets import catalogue, render
        event = self.event((1058,))
        row = panel_design.normalize(event, 'popup')['rows'][0]
        row.update(ranked=False, measured=False, rank=None, total=None, games=None, wr=None)
        _, styles = catalogue()
        for style in styles:
            self.assertEqual(render(row, style).size, (644, 180), style)

    def test_normal_rank_layouts_hold_the_win_rate_at_the_same_position(self):
        from card_presets import catalogue, render

        row = panel_design.normalize(self.event((3132,)), 'popup')['rows'][0]
        base = dict(row, rank=7, total=49, low=False, deltaTierMean=.042)
        middle = dict(row, id=1113, rank=46, total=49, low=True, deltaTierMean=None)
        far = dict(row, id=1238, rank=12, total=49, low=False, deltaTierMean=.024)
        _, styles = catalogue()
        adjusted = {'a', 'wings', 'baseline', 'signature'}
        self.assertEqual({key for key, spec in styles.items() if spec.get('numeralScale') == .88}, adjusted)
        for style in adjusted:
            wing = (66, 0, 180, 180)
            expected = render(base, style).crop(wing)
            self.assertIsNotNone(expected.getbbox(), style)
            for variant in (middle, far):
                self.assertEqual(render(variant, style).crop(wing).tobytes(), expected.tobytes(), style)

    def test_default_mixed_card_heights_share_the_numeric_row(self):
        event = self.event((1048, 1058, 1079, 2102))
        rows = panel_design.normalize(event, 'popup')['rows']
        for scale in (1, .5):
            width, height = round(644*scale), round(1058*scale)
            frames = [(i*(width+30), 50, width, height) for i in range(4)]
            layout = choice_layout.place_footers(frames, (frames[-1][0]+width, height+50),
                                                 (180, 180, 180, 90))
            for rank, low in ((7, False), (16, False), (108, True)):
                with self.subTest(scale=scale, rank=rank):
                    samples = [dict(row, rank=rank, total=112, low=low, deltaTierMean=.012) for row in rows]
                    image, (x, y) = choice_layout.render_presets(layout, samples, 'original')
                    _, top, _, bottom = layout['bands'][-1]
                    numeric_row = [image.crop((left-x, top-y+round(7*scale), left-x+width,
                                               bottom-y-round(36*scale))) for left, *_ in layout['bands']]
                    self.assertIsNotNone(numeric_row[-1].getbbox())
                    # Downsampling can bring a faint halo from the sample caption into this crop.
                    shapes = [card.getchannel('A').point(lambda value: 255 if value >= 96 else 0).tobytes()
                              for card in numeric_row]
                    self.assertTrue(all(shape == shapes[-1] for shape in shapes))

    def test_new_build_fits_each_card_and_keeps_ranks_independent_of_footer_space(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        import overlay

        monitor = dict(left=0, top=0, width=1280, height=720)
        for count in (3, 4):
            with self.subTest(cards=count):
                frames = choice_layout.viewport_frames(1280, 720, count)
                picture = Image.new('RGB', (1280, 720), (5, 17, 21))
                brush = ImageDraw.Draw(picture)
                for x, y, w, h in frames:
                    brush.rectangle((x, y, x+w-1, y+h-1), outline=(220,190,145), width=6)
                empty = picture.copy()
                for i, height in ((1, 180), (2, 90)):
                    band = choice_layout.place_footers([frames[i]], picture.size, [height])['bands'][0]
                    x = (band[0]+band[2])//2
                    brush.rectangle((x-25, band[1]+3, x+25, band[1]+7), fill='white')

                capture = Mock()
                def feed(im):
                    capture.grab.return_value = SimpleNamespace(size=im.size, rgb=im.tobytes())
                feed(picture)
                side = Mock(mon=monitor, target_kind='game', target_hwnd=42,
                            target_rect=(0,0,1280,720), visible=False)
                inline = Mock(visible=True)
                event = self.event((1048, 1058, 2102, 1079)[:count])
                event.update(offerId='first', headliner={'gameBuild':'unreviewed'})
                with (patch.object(overlay, 'monitors', return_value=[monitor]),
                      patch.object(overlay, 'Panel', return_value=inline),
                      patch.object(overlay, 'game_visible', return_value=True)):
                    shower = overlay.Shower()
                    shower.panel, shower.last_idx = side, 0
                    shower._choice_capture = capture
                    with patch.object(shower, 'panel_for', return_value=side):
                        shower.show(event)
                        self.assertEqual(shower.choice_probe['footerHeights'], [180,90,None,180][:count])
                        self.assertTrue(shower.choice_probe['needsFooterProbe'])
                        image = side.show_image.call_args.args[0]
                        left = side.inline_anchor[0]
                        for x, y, w, h in frames:
                            self.assertIsNotNone(image.crop((x-left, 0, x+w-left, image.height)).getbbox())

                        # The same offer retries a temporarily covered slot. A
                        # new offer must inspect the native body afresh even
                        # when the observed names and frame geometry match.
                        feed(empty)
                        shower.show(event, retry_footer=True)
                        self.assertEqual(shower.choice_probe['footerHeights'], [180,90,180,180][:count])
                        covered = empty.copy()
                        for x,y,w,h in frames:
                            ImageDraw.Draw(covered).rectangle((x+w//3, y+round(h*.77),
                                                               x+2*w//3, y+round(h*.91)), fill='white')
                        feed(covered)
                        shower.show(dict(event, offerId='second'))
                        self.assertIsNone(shower.choice_probe['bands'])
                        self.assertFalse(shower.inline_placed)
                        self.assertEqual(side.show_image.call_count, 3)

    def test_low_sample_names_wings_explains_blank_tier_delta_at_both_heights(self):
        from unittest.mock import patch
        from card_presets import Typeset, rank_06, render

        entry = panel_design.normalize(self.event((1056,)), 'popup')['rows'][0]
        few = dict(entry,rank=34,total=44,low=True,games=391,wr=181/391,deltaTierMean=None)
        eligible = dict(entry,rank=9,total=17,low=False,games=13902,deltaTierMean=-.003761)
        for row,label in ((few,'全样本第'),(eligible,'同档第')):
            with patch.object(Typeset,'text',autospec=True) as printed:
                rank_06(row)
                self.assertIn(label,[call.args[3] for call in printed.call_args_list])
            for compact in (False,True):
                with patch.object(Typeset,'text',autospec=True) as printed:
                    footer = render(row,'signOnly',compact=compact,rank_above=True)
                    self.assertEqual(footer.height,90 if compact else 180)
                    labels = [call.args[3] for call in printed.call_args_list]
                    if row['low']:
                        self.assertIn('样本不足',labels)
                        self.assertIn('391 场',labels)
                        self.assertNotIn('同档差 PT',labels)
                    else:
                        self.assertIn('-0.4',labels)
                        self.assertIn('同档差 PT',labels)

    def test_rank_06_stays_above_the_name_recognition_area(self):
        from scan_flow import title_region
        from region_ocr import band_box
        for w, h in ((1280, 720), (1920, 1080), (3840, 2160), (3440, 1440)):
            for count in (3, 4):
                frames = choice_layout.viewport_frames(w, h, count)
                layout = choice_layout.place_footers(frames, (w, h), [180]*count)
                rows = [dict(measured=True, ranked=True, rank=k, total=108)
                        for k in (1, 17, 108, 45)[:count]]
                image, (_, y) = choice_layout.render_ranks(layout, rows)
                names = band_box(w, h)
                self.assertLessEqual(y+image.height, title_region(frames[0], names['height'], top=names['top'])[1])
                self.assertIsNone(choice_layout.render_ranks(layout, [dict(row, ranked=False) for row in rows]))

    def test_one_unavailable_band_does_not_remove_other_two(self):
        ev={'slots':[['a'],['b'],['c']]}
        layout={'bands':[(0,0,329,123),None,(800,0,1129,123)]}
        image,anchor=choice_layout.render(ev,layout)
        self.assertIsNotNone(image.crop((0,0,329,123)).getbbox())
        self.assertIsNone(image.crop((400,0,729,123)).getbbox())
        self.assertIsNotNone(image.crop((800,0,1129,123)).getbbox())

    def test_refresh_of_same_cards_keeps_inline_window_visible(self):
        from types import SimpleNamespace
        from unittest.mock import Mock,patch
        import overlay
        frame=self.frame()
        capture=Mock()
        capture.grab.return_value=SimpleNamespace(size=frame.size,rgb=frame.tobytes())
        monitor={'left':0,'top':0,'width':1280,'height':720}
        side=Mock(mon=monitor,target_kind='game',target_hwnd=42,target_rect=(0,0,1280,720),visible=False)
        inline=Mock()
        event=self.event((1048, 1058, 2102))
        with patch.object(overlay,'monitors',return_value=[monitor]):
            shower=overlay.Shower()
        shower.panel,shower.last_idx=side,0
        with patch.object(shower,'panel_for',return_value=side), patch.object(shower,'choice_capture',return_value=capture), \
                patch.object(overlay,'Panel',return_value=inline), patch.object(overlay,'game_visible',return_value=True), \
                patch.object(overlay,'ctypes',Mock()):
            self.assertTrue(shower.show(event))
            self.assertTrue(shower.inline_placed)
            original=shower.choice_probe['bands']
            self.assertTrue(shower.show(event))
            self.assertEqual(shower.choice_probe['bands'],original)
            capture.grab.assert_called_once()
            inline.hide.assert_not_called()
            self.assertEqual(inline.show_image.call_count,2)
            shower.hide()
            inline.hide.assert_called_once()
            self.assertIsNone(shower.choice_probe)

    def test_layout_rebuild_preserves_only_same_confirmed_hand(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        import overlay

        frame = self.frame()
        capture = Mock()
        capture.grab.return_value = SimpleNamespace(size=frame.size, rgb=frame.tobytes())
        monitor = {'left': 0, 'top': 0, 'width': 1280, 'height': 720}
        side = Mock(mon=monitor, target_kind='game', target_hwnd=42,
                    target_rect=(0, 0, 1280, 720), visible=False)
        event = dict(self.event((1048, 1058, 2102)), offerId='hand-1', heroId=901)
        with patch.object(overlay, 'monitors', return_value=[monitor]):
            shower = overlay.Shower()
        shower.panel, shower.last_idx = side, 0
        shower.choice_glow = Mock()
        with (patch.object(shower, 'panel_for', return_value=side),
              patch.object(shower, 'choice_capture', return_value=capture),
              patch.object(shower, 'reroll_layout', return_value=None),
              patch.object(overlay, 'Panel', return_value=Mock()),
              patch.object(overlay, 'game_visible', return_value=True),
              patch.object(overlay, 'ctypes', Mock())):
            self.assertTrue(shower.show(event))
            shower.choice_glow.reset_mock()
            # Portrait setting changes the layout key but not the confirmed cards.
            self.assertTrue(shower.show(dict(event, showCardChampionPortrait=True)))
            shower.choice_glow.keep_during_layout.assert_called_once()
            shower.choice_glow.hide.assert_not_called()
            shower.choice_glow.reset_mock()
            # A new offer remains a hard boundary.
            self.assertTrue(shower.show(dict(event, offerId='hand-2')))
            shower.choice_glow.hide.assert_called_once()
            shower.choice_glow.keep_during_layout.assert_not_called()

    def test_confirmed_missing_winrate_and_occlusion_do_not_open_top_ribbon(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        import overlay
        from choice_results import current_offer

        event = self.event((1337, 3149, 1154))
        event['winrate']['rows'][0].update(name=None, stat=None)
        event['candidates'] = [{'id': 1337, 'name': '尊我为王'}]
        event['headliner'].update(id='kda', name='K/DA')
        frame = self.frame()
        capture = Mock()
        capture.grab.return_value = SimpleNamespace(size=frame.size, rgb=frame.tobytes())
        monitor = {'left': 0, 'top': 0, 'width': 1280, 'height': 720}
        side = Mock(mon=monitor, target_kind='game', target_hwnd=42, target_rect=(0,0,1280,720), visible=False)
        inline = Mock()
        with patch.object(overlay, 'monitors', return_value=[monitor]):
            shower = overlay.Shower()
        shower.panel, shower.comparison_panel, shower.last_idx = side, inline, 0
        with (
            patch.object(shower, 'panel_for', return_value=side),
            patch.object(shower, 'choice_capture', return_value=capture),
            patch.object(overlay, 'game_visible', return_value=True),
        ):
            confirmed = current_offer(event, event['slots'], complete=True)
            self.assertTrue(shower.show(confirmed))
            self.assertEqual(shower.choice_probe['footerHeights'], [180, 180, 180])
            self.assertEqual(panel_design.missing_winrate_note(shower.choice_glow_input[1][0]),
                             '任务完成后换卡 · 未收录选取胜率')
            occluded = current_offer(event, [[], *event['slots'][1:]], complete=True)
            self.assertTrue(shower.show(occluded))
            self.assertIsNone(shower.choice_probe['bands'][0])
            self.assertTrue(shower.inline_placed)
            self.assertEqual(inline.show_image.call_count, 2)
            # The two measured slots have 06 ranks above their titles. The
            # unidentified left slot has neither a footer nor a rank.
            self.assertEqual(side.show_image.call_count, 2)
            self.assertEqual(side.view_kind, 'choice-ranks')
            self.assertGreater(side.inline_anchor[0], shower.choice_probe['frames'][0][0] +
                               shower.choice_probe['frames'][0][2])

            # A tall native tooltip covers both safe placements; retain the probe for recovery.
            inline.hide.reset_mock()
            shower.choice_detail_lane = 'blocked'
            self.assertTrue(shower.show(occluded))
            self.assertFalse(shower.inline_placed)
            self.assertIsNotNone(shower.choice_probe)
            inline.hide.assert_called_once()
            shower.choice_detail_lane = None
            self.assertTrue(shower.show(occluded))
            self.assertTrue(shower.inline_placed)
            self.assertEqual(inline.show_image.call_count, 3)

            # Invalid geometry must not restore either surface.
            shower.hide()
            side.show_image.reset_mock()
            with patch('choice_layout.locate', return_value=None):
                measured = self.event((1048, 1058, 2102))
                self.assertTrue(shower.show(measured))
            self.assertFalse(shower.inline_placed)
            self.assertIsNone(shower.choice_probe)
            side.show_image.assert_not_called()

    def test_live_footers_keep_their_offline_heights_under_card_glow(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        import overlay

        clear = self.frame()
        glowing = clear.copy()
        ImageDraw.Draw(glowing).rectangle((561, 373, 725, 430), fill='white')
        monitor = {'left': 0, 'top': 0, 'width': 1280, 'height': 720}
        side = Mock(mon=monitor, target_kind='game', target_hwnd=42, target_rect=(0,0,1280,720), visible=False)
        inline = Mock()
        layouts = []
        for frame in (clear, glowing):
            capture = Mock()
            capture.grab.return_value = SimpleNamespace(size=frame.size, rgb=frame.tobytes())
            with patch.object(overlay, 'monitors', return_value=[monitor]):
                shower = overlay.Shower()
            shower.panel, shower.last_idx = side, 0
            with patch.object(shower, 'panel_for', return_value=side), \
                    patch.object(shower, 'choice_capture', return_value=capture), \
                    patch.object(overlay, 'Panel', return_value=inline), \
                    patch.object(overlay, 'game_visible', return_value=True):
                self.assertTrue(shower.show(self.event((2102, 1048, 1058))))
                self.assertTrue(shower.inline_placed)
                self.assertEqual(shower.choice_probe['footerHeights'], [90, 180, 180])
                layouts.append(shower.choice_probe['bands'])
                shower.choice_detail_lane = 'below'
                self.assertTrue(shower.show(self.event((2102, 1048, 1058))))
                self.assertEqual(shower.choice_probe['footerHeights'], [90, 180, 180])
                shower.choice_detail_lane = None
                self.assertTrue(shower.show(self.event((2102, 1048, 1058))))
                self.assertEqual(shower.choice_probe['bands'], layouts[-1])
                capture.grab.assert_called_once()
        self.assertEqual(layouts[0], layouts[1])

    def test_pending_footer_retry_is_not_consumed_by_unrelated_redraws(self):
        retry = choice_layout.LayoutRetry()
        retry.record('same-choice', False, 0)
        retry.record('same-choice', False, .1)
        retry.record('same-choice', False, .2)
        self.assertEqual(retry.attempt, 1)
        self.assertTrue(retry.due('same-choice', .5))

    def test_retry_stops_after_three_attempts_and_resets_for_new_choice(self):
        retry=choice_layout.LayoutRetry()
        for index,now in enumerate((0,1,3)):
            retry.record('same-choice',False,now)
            self.assertFalse(retry.due('same-choice',now))
            self.assertTrue(retry.due('same-choice',now+3))
        retry.record('same-choice',False,6)
        self.assertFalse(retry.due('same-choice',600))
        retry.record('new-choice',False,10)
        self.assertTrue(retry.due('new-choice',11))
        retry.record('new-choice',True,11)
        self.assertFalse(retry.due('new-choice',600))
    def frame(self):
        im=Image.new('RGB',(1280,720),(5,17,21));d=ImageDraw.Draw(im)
        for x in (288,534,780):
            d.rectangle((x,130,x+214,478),outline=(220,190,145),width=8)
            d.rectangle((x+28,340,x+180,372),fill=(235,225,200))
        return im

    def test_aligned_frames_get_one_empty_band_per_card(self):
        result=choice_layout.locate(self.frame());self.assertIsNotNone(result)
        self.assertEqual(len(result['bands']),3)
        for x,y,r,b in result['bands']:
            self.assertGreater(y,372);self.assertLess(b,470)

    def test_not_three_cards_or_no_empty_space_has_no_placement(self):
        self.assertIsNone(choice_layout.locate(Image.new('RGB',(1280,720),'black')))
        im=self.frame();d=ImageDraw.Draw(im)
        for x in (288,534,780):d.rectangle((x+25,350,x+189,465),fill='white')
        self.assertIsNone(choice_layout.locate(im)['bands'])

    def test_frame_probes_distinguish_open_cards_from_gameplay(self):
        import numpy as np
        class Capture:
            def __init__(self,im):self.im=im
            def grab(self,box):
                a=np.asarray(self.im.crop((box['left'],box['top'],box['left']+box['width'],box['top']+box['height'])))
                return a[:,:,::-1]
        im=self.frame();layout=choice_layout.locate(im)
        self.assertTrue(choice_layout.still_visible(Capture(im),(0,0,1280,720),layout))
        self.assertFalse(choice_layout.still_visible(Capture(Image.new('RGB',im.size,'black')),(0,0,1280,720),layout))

    def test_dim_pink_silver_frames_place_all_three_stats(self):
        import numpy as np
        from scan_flow import page_visible
        frame=Image.new('RGB',(1280,720),(5,17,21))
        draw=ImageDraw.Draw(frame)
        for x,y,w,h in choice_layout.viewport_frames(*frame.size):
            draw.rectangle((x,y,x+w-1,y+h-1),outline=(109,87,100),width=8)
        class Capture:
            def grab(self,box):
                x,y,w,h=(box[k] for k in ('left','top','width','height'))
                return np.asarray(frame.crop((x,y,x+w,y+h)))[:,:,::-1]
        self.assertTrue(page_visible(Capture(),(0,0,*frame.size)))
        self.assertTrue(all(choice_layout.locate(frame)['bands']))

    def test_overlay_waits_for_confirmation_of_frame_loss(self):
        from concurrent.futures import Future
        from unittest.mock import Mock,patch
        import overlay
        monitor={'left':0,'top':0,'width':1280,'height':720}
        with patch.object(overlay,'monitors',return_value=[monitor]):
            shower=overlay.Shower()
        shower.panel=Mock(target_rect=(0,0,1280,720))
        shower.comparison_panel=Mock()
        shower.panel.take_actions.return_value=[]
        shower.comparison_panel.take_actions.return_value=[]
        shower.choice_probe={'frames':choice_layout.viewport_frames(1280,720)}
        shower.mode='pick'
        results = iter((False,True,False,False))
        def submit(*args):
            future = Future()
            future.set_result((next(results, True),None,.08))
            return future
        shower._choice_probe_worker = Mock()
        shower._choice_probe_worker.submit.side_effect = submit
        with patch.object(overlay,'choice_visibility_occlusions',return_value=([], [])), \
             patch.object(overlay.HEAVY_WORK,'allow',return_value=True), \
             patch.object(overlay.time,'monotonic',side_effect=(1,2,3,4,5)), \
             patch.object(overlay.METRICS,'flush'),patch.object(overlay.METRICS,'record'),patch.object(overlay,'log'):
            for _ in range(4):
                shower.tick()
                shower.panel.hide.assert_not_called()
                shower.comparison_panel.hide.assert_not_called()
            shower.tick()
        shower.panel.hide.assert_called_once()
        shower.comparison_panel.hide.assert_called_once()

    def test_old_background_probe_does_not_hide_a_new_offer(self):
        from concurrent.futures import Future
        from unittest.mock import Mock,patch
        import overlay
        with patch.object(overlay,'monitors',return_value=[{'is_primary':True}]):
            shower=overlay.Shower()
        rect = (0,0,1280,720)
        shower.panel = Mock(target_rect=rect, target_hwnd=1)
        shower.visit = 2
        shower.choice_probe = {'frames':choice_layout.viewport_frames(1280,720)}
        future = Future()
        shower._pending_choice_probe = (future, shower.choice_probe, 1, (1,rect), False)
        with patch.object(overlay.time,'monotonic',return_value=.1):
            shower.tick_choice_visibility()
            self.assertIs(shower._pending_choice_probe[0],future)
            future.set_result((False,None,.08))
            shower.tick_choice_visibility()
        self.assertEqual(shower.choice_probe_misses,0)
        shower.panel.hide.assert_not_called()

    def test_combined_strips_preserve_transparent_gaps(self):
        layout=choice_layout.locate(self.frame())
        event={'slots':[['a'],['b'],['c']]}
        strip,anchor=choice_layout.render(event,layout)
        self.assertEqual(strip.getpixel((230,20))[3],0)
        self.assertEqual(anchor,layout['bands'][0][:2])

    def test_each_native_card_gets_its_own_compact_row(self):
        ev={'slots':[['a'],['b'],['c']]}
        source=panel_design.render(ev,'popup')
        layout={'bands':[(0,0,329,123),(400,0,729,123),(800,0,1129,123)]}
        image,anchor=choice_layout.render(ev,layout,source)
        for i,x in enumerate((0,400,800)):
            expected=panel_tactical.choice(ev,1,embedded=True).crop((16,177+i*136,345,300+i*136))
            self.assertEqual(image.crop((x,0,x+329,123)).tobytes(),expected.tobytes())

    def test_card_keeps_comparable_numbers_in_tooltip_lane_and_breakdown_in_sidebar(self):
        event={'winrate':{'rows':[
            {'id':2099,'name':'飞升仪式','rankInTier':35,'tierTotal':45,
             'stat':{'wr':.512,'games':65812,'sample':{'currentGames':5144,'previousGames':60668,'previousPatch':'16.22'}}},
            {'id':1015,'name':'死亡之环','rankInTier':27,'tierTotal':45,
             'stat':{'wr':.531,'games':1270,'low':True,'sample':{'reason':'card-changed'}}}]}}
        panel_tactical.choice(event,2,embedded=True)
        labels=panel_tactical.CAPTURE_METRICS[-1]['bounds']
        expected=[{'35','/ 45','51.2%','6.58万人次'},{'27','/ 45','!','53.1%','1,270人次'},{'待识别'}]
        for index,values in enumerate(expected):
            top=177+index*136
            row=[b for b in labels if top<=b['box'][1]<top+123]
            self.assertEqual({b['text'] for b in row},values)
            self.assertTrue(all(top+67<=b['box'][1]<b['box'][3]<=top+122 for b in row))
            ordered=sorted(b['box'] for b in row)
            self.assertTrue(all(a[2]<=b[0] for a,b in zip(ordered,ordered[1:])))
        panel_tactical.choice(event,2)
        sidebar={b['text'] for b in panel_tactical.CAPTURE_METRICS[-1]['bounds']}
        self.assertIn('合计 65,812人次',sidebar)
        self.assertIn('本期 5,144 + 上期 60,668',sidebar)
        self.assertIn('符文已调整 · 取本期',sidebar)

    def test_late_empty_content_has_no_visible_canvas(self):
        ev={'heroId':82,'hero':'莫德凯撒','level':17,'strategy':{'status':'placeholder'}}
        self.assertEqual(panel_design.layout_spec('death',ev),(1,1))
        self.assertIsNone(panel_design.render(ev,'death').getbbox())

    def test_sample_header_does_not_confuse_card_count_with_games(self):
        panel_design.render({'slots':[['a'],['b'],['c']]},'popup')
        text=' '.join(b['text'] for b in panel_tactical.CAPTURE_METRICS[-1]['bounds'])
        self.assertNotIn('/3',text)

    def test_top_rankings_belong_to_draft_only(self):
        from overlay_policy import DisplayPolicy
        policy = DisplayPolicy()
        for t,stage in enumerate(('champ_select','loading','in_game','death','in_game')):
            policy.update_state({'state':stage, 'heroId':119, 'gameMode':'KIWI'},t)
            self.assertEqual(policy.choose(t), ('champ_select','loading',None,None,None)[t])

    def test_loading_wait_updates_do_not_expire_midload(self):
        from overlay_policy import DisplayPolicy
        p=DisplayPolicy()
        for t in range(0,121):
            if t%5==0:p.update_state({'state':'waiting','heroId':82},t)
            self.assertEqual(p.choose(t),'loading')
