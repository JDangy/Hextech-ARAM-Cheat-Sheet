"""Offline tests for the route layer. No client capture or window is opened."""
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

import route_badge as rb


def match(number=1, title='伊泽瑞尔术师低音大招', core=1048):
    return dict(id=f'r{number}', title=title,
                core=dict(id=core, name='珠光护手', tier='prismatic'))


def fixture(scale=1):
    def px(x):
        return round(x*scale)
    left, top = 182, 101
    w, h = px(644), px(1058)
    box = left, top+px(820), left+w, top+px(990)
    layout = dict(frames=[(left, top, w, h)], bands=[box])
    footer = Image.new('RGBA', (w, box[3]-box[1]))
    pen = ImageDraw.Draw(footer)
    pen.rectangle((px(260), 0, px(355), px(150)), fill=(10, 20, 30, 153))
    pen.rectangle((px(440), 0, px(510), px(110)), fill=(20, 40, 60, 255))
    footer.info['rate_anchors'] = {0: (300, 90)}
    return layout, [dict(id=1048)], footer, box[:2]


class RouteBadges(unittest.TestCase):
    def test_cleanup_and_skipped_bands(self):
        layout, rows, footer, anchor = fixture()
        layout['routeBadgeCenters'] = {1: (4, 8, 12)}
        self.assertIs(rb.render_badges(layout, rows, {}, footer, anchor)[0], footer)
        self.assertEqual(layout['routeBadgeCenters'], {})
        layout['bands'] = [None]
        self.assertIs(rb.render_badges(layout, rows, {0: [match()]}, footer, anchor)[0], footer)
        self.assertEqual(layout['routeBadgeCenters'], {})

    def test_preserve_pixels_and_centers(self):
        for scale, size in ((1, 18), (2/3, 12), (.5, 10)):
            with self.subTest(scale=scale):
                layout, rows, footer, anchor = fixture(scale)
                original = np.asarray(footer).copy()
                with patch.object(rb, '_lettering', wraps=rb._lettering) as letters:
                    image, (x, y) = rb.render_badges(layout, rows, {0: [match()]}, footer, anchor)
                self.assertEqual(letters.call_args.args, (('伊泽瑞尔术', '师低音大招'), size))
                self.assertEqual(image.info['rate_anchors'], footer.info['rate_anchors'])
                np.testing.assert_array_equal(np.asarray(footer), original)
                dx, dy = anchor[0]-x, anchor[1]-y
                main = np.asarray(image)[dy:dy+footer.height, dx:dx+footer.width]
                ink = original[:, :, 3] > 0
                np.testing.assert_array_equal(main[ink], original[ink])
                cx, cy, diameter = layout['routeBadgeCenters'][0]
                self.assertEqual(diameter, round(108*scale))
                self.assertAlmostEqual(cx, 182+576*scale, delta=1)
                self.assertAlmostEqual(cy, 101+991*scale, delta=1)
                self.assertEqual(image.getpixel((cx-x, cy-y))[3], 255)
                self.assertGreater(image.height, footer.height)

    def test_single_and_double_lower_and_collision_fallback(self):
        for scale in (.5, 2/3, 1):
            for tier in ('silver', 'gold', 'prismatic'):
                def clear(*args):
                    return round(144*scale)
                one = rb._label('茂凯术师树苗' if scale == 1 else '术师树苗', scale, round(518*scale), clear, tier)
                two = rb._label('伊泽瑞尔术师低音大招', scale, round(518*scale), clear, tier)
                self.assertEqual(one[1], round(952*scale))
                self.assertEqual(two[1], round(944*scale))
                self.assertEqual(one[2].height, round(36*scale))
                self.assertGreaterEqual(round(999*scale)-one[1]-one[2].height, int(11*scale))
        blocked = rb._label('茂凯术师树苗', 1, 518, lambda y, *args: 144 if y <= 942 else 0)
        self.assertEqual(blocked[1], 942)

    def test_single_and_balanced_lines(self):
        self.assertEqual(rb._split(' 灼 烧 ·  转治疗 '), ('灼烧转', '治疗'))
        for room, size in ((144, 24), (123, 22)):
            with patch.object(rb, '_lettering', wraps=rb._lettering) as letters:
                x, y, plate = rb._label('超负荷飞刀', 1, 518, lambda *args: room)
            self.assertEqual(letters.call_args.args, (('超负荷飞刀',), size))
            self.assertEqual(plate.height, 36)
            self.assertEqual(plate.getpixel((0, 0))[3], 0)
            self.assertLessEqual(plate.width, room)
            self.assertGreaterEqual(x, 360)
            self.assertEqual(y+plate.height, 988)

    def test_multiple_deduplicate_rings_and_count_routes(self):
        routes = [match(), match(), match(2), match(3, core=1058)]
        text, cores = rb._titles(routes)
        self.assertEqual(text, '另有3套')
        self.assertEqual([r['id'] for r in cores], [1048, 1058])
        layout, rows, footer, anchor = fixture()
        with patch.object(rb.sheet, '_ring', wraps=rb.sheet._ring) as ring:
            rb.render_badges(layout, rows, {0: routes}, footer, anchor)
        self.assertEqual(ring.call_count, 2)

    def test_1080p_long_description_with_antialiasing_below_pt(self):
        layout, rows, footer, anchor = fixture(.5)
        pen = ImageDraw.Draw(footer)
        pen.rectangle((180, 0, 259, 66), fill=(220, 230, 240, 255))
        pen.rectangle((180, 67, 259, 68), fill=(220, 230, 240, 4))
        with patch.object(rb, '_tag', wraps=rb._tag) as tag:
            image, origin = rb.render_badges(layout, rows, {0: [match()]}, footer, anchor)
        tag.assert_called_once()
        self.assertEqual(image.getpixel((240, 68)), footer.getpixel((240, 68)))
        self.assertEqual(origin, anchor)
        self.assertEqual(len(tag.call_args.args[0]), 2)

    def test_extra_long_titles_are_bounded_and_balanced(self):
        for scale in (.5, 2/3, 1):
            with patch.object(rb, '_tag', wraps=rb._tag) as tag:
                _, y, plate = rb._label('超长套路名字'*20, scale, round(518*scale),
                                        lambda *args: round(144*scale))
            first, second = tag.call_args.args[0]
            self.assertTrue(second.endswith('…'))
            self.assertLessEqual(abs(len(first)-len(second)), 1)
            self.assertLess(y+plate.height, round(999*scale))

    def test_native_copy_and_stats_take_priority_over_label(self):
        for scale in (.5, 2/3, 1):
            layout, _, footer, anchor = fixture(scale)
            rect = layout['frames'][0]
            x, y, w, h = rect
            for bottom in range(924, 1001, 2):
                native = Image.new('RGB', (x+w, y+h))
                end = y + round(bottom*scale)
                ImageDraw.Draw(native).rectangle(
                    (x+round(360*scale), y+round(900*scale), x+round(518*scale), end),
                    fill='white')
                for title in ('树苗', '茂凯术师无限树苗', '超长套路名字'*20):
                    parts = rb._place(rect, title, [match()['core']], footer, anchor, native)
                    self.assertTrue(parts)
                    if bottom == 924:
                        self.assertEqual(len(parts), 2)
                    if bottom >= 980:
                        self.assertEqual(len(parts), 1)
                    if len(parts) == 2:
                        tx, ty, plate = parts[1]
                        self.assertGreater(ty, end)
                        self.assertLess(ty+plate.height, y+round(999*scale))
                        self.assertLess(tx+plate.width, parts[0][0])

    def test_obstructed_label_or_whole_corner(self):
        layout, rows, footer, anchor = fixture()
        native = Image.new('RGB', (1100, 1300))
        ImageDraw.Draw(native).rectangle((182+360, 101+922, 182+520, 101+999), fill='white')
        with patch.object(rb, '_tag', wraps=rb._tag) as tag:
            rb.render_badges(layout, rows, {0: [match()]}, footer, anchor, frame=native)
        tag.assert_not_called()
        self.assertIn(0, layout['routeBadgeCenters'])
        footer = Image.new('RGBA', (644, 235), (255, 255, 255, 5))
        image, _ = rb.render_badges(layout, rows, {0: [match()]}, footer, anchor)
        self.assertIs(image, footer)
        self.assertFalse(layout['routeBadgeCenters'])

    def test_expand_left_without_changing_client_coordinates(self):
        layout, rows, footer, anchor = fixture()
        cropped = footer.crop((0, 0, 180, 100))
        _, origin = rb.render_badges(layout, rows, {0: [match()]}, cropped, (1000, 930))
        self.assertLess(origin[0], 1000)
        self.assertEqual(layout['routeBadgeCenters'][0], (758, 1092, 108))


if __name__ == '__main__':
    unittest.main()
