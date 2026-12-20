"""Offline checks for purchase state in the shop's right-hand rail."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from PIL import Image

# Release checks prepend the candidate's vision directory.
sys.path.append(str(Path(__file__).resolve().parent / 'src'))

import shop_dock as dock
from route_progress import Progress


class ShopPurchasedTint(unittest.TestCase):
    def setUp(self):
        self.art = Image.new('RGBA', (36, 36), (245, 119, 35, 255))
        self.enterContext(patch.object(dock.ui, 'icon',
                                      side_effect=lambda kind, ident, size: self.art.resize((size, size))))
        item = dict(id=6676, name='收集者')
        second = dict(id=3031, name='无尽之刃')
        route = dict(id='a', title='甲', heroId=119, runes=[], items=[item, item, second],
                     _displayCredit='@测试')
        self.progress = Progress([route, dict(route, id='b', title='乙', items=[second, item])])

    def render(self, inventory, index=0, scale=1.0, drawer=None):
        self.progress.feed({'inventoryIds': inventory})
        return dock.render_dock(self.progress, index, drawer, scale, 800)

    def test_shop_plate_has_no_separate_band_at_right_edge(self):
        for scale in (.75, 1, 1.25, 1.5, 2):
            plate = dock._plate(75, 80, scale)
            edge = max(1, plate.s(1))
            row = plate.image.crop((edge, plate.s(35), plate.image.width-edge, plate.s(35)+1))
            self.assertEqual(len(row.getcolors()), 1)
            self.assertNotEqual(plate.image.getpixel((0, plate.s(35))), row.getpixel((0, 0)))

    def test_native_width_and_single_header_with_or_without_author(self):
        self.progress.routes[0]['items'][0]['name']='多米尼克领主的致意'
        for label in ('@百香里_','','@海斗小助手'):
            self.progress.routes[0].update(_displayCredit=label,title='新版梅尔（W挡先手·E叠层·R收割）')
            with patch.object(dock.ui,'draw_credit',wraps=dock.ui.draw_credit) as credits, \
                 patch.object(dock._Section,'centered',autospec=True,side_effect=dock._Section.centered) as labels:
                image,buttons=self.render([],scale=2)
            self.assertEqual(image.width,150)
            self.assertEqual([c.args[2] for c in credits.call_args_list],[label] if label else [])
            self.assertEqual([c.args[3] for c in labels.call_args_list if c.args[2]<75],['新版梅尔…'])
            self.assertEqual(buttons.title_rect,(0,0,150,150))
            self.assertIn('gear-0',buttons.shop_regions)

    def test_route_title_stays_on_one_line_without_moving_equipment_or_controls(self):
        route = self.progress.routes[0]
        route['runes'] = [dict(id=2087, name='大法师')]
        for scale in (.75, 1, 1.25, 1.5, 2):
            with self.subTest(scale=scale):
                route['title'] = '短标题'
                before, controls = self.render([6676], scale=scale)
                route['title'] = '大法师 E 刷 R 流'
                with patch.object(dock._Section, 'centered', autospec=True,
                                  side_effect=dock._Section.centered) as labels:
                    after, spots = self.render([6676], scale=scale)
                title = [c.args[3] for c in labels.call_args_list if c.args[2] < 75]
                self.assertEqual(len(title),1)
                self.assertTrue(title[0].startswith('大法师') and title[0].endswith('…'))
                self.assertEqual(before.size, after.size)
                self.assertEqual(spots, controls)
                self.assertIn('shop-routes', spots)
                self.assertEqual(spots.title_rect, (0, 0, before.width, round(75*scale)))
                equipment = (0, round(75*scale), before.width, before.height)
                self.assertEqual(before.crop(equipment).tobytes(), after.crop(equipment).tobytes())

    def test_extra_long_title_respects_available_space_and_drawer(self):
        title = '新版梅尔（W挡先手·E叠层·R收割）'
        self.progress.routes[0]['title'] = title
        for room in (75, 157, 189, 800):
            with self.subTest(room=room), patch.object(
                    dock._Section, 'centered', autospec=True, side_effect=dock._Section.centered) as labels:
                image, spots = dock.render_dock(self.progress, 0, None, 1, room)
                text = [c.args[3] for c in labels.call_args_list if c.args[2] < 75]
                self.assertEqual(len(text), 1)
                display = ''.join(text)
                self.assertEqual(image.width, 75)
                self.assertTrue(display.endswith('…'))
                self.assertTrue(title.startswith(display[:-1]))
                self.assertLessEqual(image.width, room)
                self.assertEqual(spots.title_rect[2], image.width if room>=189 else 0)
                if room >= 157:
                    tip, regions = dock.render_dock(self.progress, 0, None, 1, room, hover='title')
                    self.assertLessEqual(tip.width, room)
                    if room>=189:
                        self.assertGreater(tip.width, image.width)
                    else:
                        # The full title cannot fit in two lines of the narrow gutter.
                        self.assertEqual(tip.width, image.width)
                    self.assertEqual(spots, regions)
                if room >= 189:
                    expanded, regions = dock.render_dock(self.progress, 0, 'routes', 1, room)
                    self.assertLessEqual(expanded.width, room)
                    self.assertIn('route-1', regions)
                    self.assertEqual(spots['gear-0'], regions['gear-0'])

    def assert_owned(self, image, index, scale=1.0):
        y = 83 + 65 * index
        original = self.art.getpixel((0, 0))[:3]
        x = dock._RAIL//2
        center = image.getpixel((round(x * scale), round((y + 18) * scale)))[:3]
        def light(c):
            return .299*c[0] + .587*c[1] + .114*c[2]

        def chroma(c):
            return (max(c)-min(c))/light(c)

        self.assertAlmostEqual(chroma(center)/chroma(original), .76, delta=.02)
        self.assertAlmostEqual(light(center)/light(original), .50, delta=.02)
        rail = image.crop(tuple(round(n * scale) for n in (x-32, y-3, x+33, y+40)))
        pixels = rail.load()
        green = []
        for z in range(rail.height):
            for x in range(rail.width):
                r, g, b, _ = pixels[x,z]
                if g > 200 and g-r > 90 and g-b > 60:
                    green.append((x,z))
        self.assertTrue(green)
        self.assertTrue(all(x >= 36*scale and z >= 24*scale for x,z in green))

    def test_hover_only_uses_the_correct_source_name_and_adds_no_hit_region(self):
        route = self.progress.routes[0]
        route['title'] = '回响 Q 丢子流'
        route['items'][2] = dict(id=6653, name='兰德里的折磨')
        for scale in (.75, 1, 1.25, 1.5, 2):
            before, controls = self.render([], scale=scale)
            self.assertEqual(before.width,round(75*scale))
            for key, expected in [('title', '回响 Q 丢子流'), ('gear-2', '兰德里的折磨')]:
                with patch.object(dock._Section, 'wrap', autospec=True,
                                  side_effect=dock._Section.wrap) as lines:
                    after, regions = dock.render_dock(self.progress, 0, None, scale, 800, hover=key)
                self.assertEqual([call.args[3] for call in lines.call_args_list], [expected])
                self.assertEqual(controls, regions)
                self.assertGreater(after.width, before.width)
                self.assertEqual(after.crop((0, 0, *before.size)).tobytes(), before.tobytes())
            narrow, _ = dock.render_dock(self.progress, 0, None, scale, before.width, hover='gear-2')
            narrow_base, no_drawer = dock.render_dock(self.progress, 0, None, scale, before.width)
            self.assertEqual(narrow.tobytes(), narrow_base.tobytes())
            self.assertFalse(no_drawer)
            self.assertFalse(no_drawer.shop_regions)
        with patch.object(dock._Section, 'text', autospec=True, side_effect=dock._Section.text) as text:
            self.render([], drawer='gear-2')
        self.assertNotIn(route['title'], [c.args[3] for c in text.call_args_list if c.args[0].w > dock._RAIL])

    def test_purchase_only_changes_owned_slot_at_hud_scales(self):
        for scale in (.75, 1, 1.25, 1.5, 2):
            with self.subTest(scale=scale):
                unknown, _ = self.render(None, scale=scale)
                before, controls = self.render([], scale=scale)
                after, marked = self.render([6676], scale=scale)
                self.assertEqual(before.tobytes(), unknown.tobytes())
                self.assertEqual(before.size, after.size)
                self.assertEqual(controls, marked)
                self.assert_owned(after, 0, scale)
                rest = (0, round(144*scale), before.width, before.height)
                self.assertEqual(after.crop(rest).tobytes(), before.crop(rest).tobytes())

    def test_duplicates_and_sale(self):
        start, controls = self.render([])
        single, after = self.render([6676])
        self.assertEqual(controls, after)
        self.assert_owned(single, 0)
        self.assertEqual(single.getpixel((dock._RAIL//2-13, 153)), self.art.getpixel((0, 0)))
        self.assertNotEqual(single.getpixel((dock._RAIL//2-19, 147))[:3], dock._GOLD)
        double, _ = self.render([6676, 6676])
        self.assert_owned(double, 0)
        self.assert_owned(double, 1)
        self.assertEqual(self.render([])[0].tobytes(), start.tobytes())

    def test_shop_switch_compacts_only_the_bottom_edge(self):
        for scale in (.75,1,1.25,1.5,2):
            first,controls=self.render([],scale=scale)
            second,after=self.render([],index=1,scale=scale)
            self.assertEqual(first.width,second.width)
            self.assertAlmostEqual(first.height-second.height,65*scale,delta=1)
            self.assertEqual(controls['gear-0'],after['gear-0'])
            self.assertEqual(controls['gear-1'],after['gear-1'])
            self.assertNotIn('gear-2',after)
            self.assertNotIn('gear-2',after.shop_regions)

    def test_missing_or_invalid_inventory_never_inherits_previous_mark(self):
        for inventory in (None, [None], [0]):
            self.render([6676])
            image, _ = self.render(inventory)
            self.assertEqual(image.getpixel((dock._RAIL//2-13, 88)), self.art.getpixel((0, 0)))
            self.assertNotEqual(image.getpixel((dock._RAIL//2-19, 82))[:3], dock._GOLD)

    def test_switch_route_and_keep_label(self):
        with patch.object(dock._Section, 'centered', autospec=True) as labels:
            image, controls = self.render([6676], index=1, scale=1.25, drawer='gear-1')
        self.assert_owned(image, 1, 1.25)
        self.assertEqual(image.getpixel((round((dock._RAIL//2-13)*1.25), 110)), self.art.getpixel((0, 0)))
        self.assertIn('shop-close', controls)
        self.assertIn(('收集者', dock._OWNED_LABEL),
                      [(call.args[3], call.args[5]) for call in labels.call_args_list])

    def test_detail_reports_inventory_without_claiming_purchase_order(self):
        for inventory, slot, expected in ((None, 0, '背包未确认'), ([], 0, '未购'),
                                          ([6676], 0, '已购'), ([6676], 1, '未购'),
                                          ([3031], 0, '未购'), ([3031], 2, '已购')):
            with self.subTest(inventory=inventory, slot=slot):
                with patch.object(dock._Section, 'text', autospec=True,
                                  side_effect=dock._Section.text) as labels:
                    self.render(inventory, drawer=f'gear-{slot}')
                text = [call.args[3] for call in labels.call_args_list]
                self.assertIn(expected, text)
                self.assertFalse(any('下一件' in t or t == f'第 {slot+1} 件' for t in text))


if __name__ == '__main__':
    unittest.main()
