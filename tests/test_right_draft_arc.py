"""Geometry and content checks for the champion-select route panel."""
from math import sqrt
import unittest
from unittest.mock import patch

import draft_sheet_views as draft


def rim_width(y):
    # Workbench reference: right edge x=1920, portrait centre (1170,461),
    # radius 394. The panel starts 34 logical pixels below client top.
    scale = 1226/1497
    dy = (y+34-344*692/846)/scale
    return scale*(750-sqrt(394**2-dy**2))


class RightDraftArcTests(unittest.TestCase):
    @staticmethod
    def _fixture():
        tokens = [dict(id=i+1, name='符文'+str(i+1), tier='silver') for i in range(12)]
        return dict(title='测试路线', _displayCredit='参考 @测试作者', runes=tokens[:4],
                    backup=tokens[4:], items=[dict(id=3000+i) for i in range(6)],
                    summary='只有满足条件时才换装。')

    def test_empty_groups_compact_without_residual_text_or_invisible_switches(self):
        full = self._fixture()
        sparse = dict(full, runes=full['runes'][:1], backup=[], items=[])
        for scale in (.75, 1, 2.5):
            with self.subTest(scale=scale), patch.object(draft, '_champion_routes', return_value=[sparse, full]):
                first, hits = draft.render_right(1, 0, scale)
                second, hits2 = draft.render_right(1, 1, scale)
                third, _ = draft.render_right(1, 0, scale)
                self.assertEqual(first.width, second.width)
                # 1 extra core row, 3 backup rows with heading and 1 gear row.
                self.assertAlmostEqual(second.height-first.height,(28+17+3*24+4+48)*scale,delta=1)
                self.assertEqual(first.tobytes(), third.tobytes())
                self.assertEqual(hits.keys(), hits2.keys())
                self.assertEqual(len(hits), 2)
                self.assertEqual(hits['draft-route-1'][3], first.height)
            with patch.object(draft, '_champion_routes', return_value=[sparse]):
                single, switches = draft.render_right(1, 0, scale)
                self.assertEqual(single.width, first.width)
                self.assertAlmostEqual(first.height-single.height,31*scale,delta=1)
                self.assertEqual(switches, {})
            with patch.object(draft, '_champion_routes', return_value=[dict(sparse, summary='')]):
                no_plan, _ = draft.render_right(1, 0, scale)
                self.assertAlmostEqual(single.height-no_plan.height,18*scale,delta=1)

    def test_titles_keep_their_slot_when_byline_absent_or_too_long(self):
        for label in ('', '参考 @'+'一'*32):
            canvas = draft.ui.Canvas(364, 458, 2)
            route = dict(self._fixture(), _displayCredit=label, summary='先核实条件。'*20, preview='仅在有护盾时选。')
            draft._draw_header(canvas, route, 0, True)
            draft._draw_header(canvas, route, 52, False)
            labels = [b['text'] for b in canvas.bounds]
            labels.extend(line for _,_,line in draft._plan(route, 128, 2))
            self.assertEqual(labels.count(route['title']),2)
            self.assertNotIn(label,labels)
            self.assertIn('玩法　仅在有护盾时选。', labels)
            credits = [v for v in labels if v.startswith('@')]
            self.assertEqual(len(credits),2 if label else 0)
            self.assertTrue(all(v.endswith('…') for v in credits))
            self.assertNotIn('先核实条件', ''.join(labels))

    def test_expanded_title_is_heavier_and_medals_stay_aligned(self):
        canvas = draft.ui.Canvas(375, 100, 2)
        with patch.object(canvas, 'text', wraps=canvas.text) as text, patch.object(draft, '_ring') as ring:
            draft._draw_header(canvas, self._fixture(), 0, True)
            draft._draw_header(canvas, self._fixture(), 39, False)
        names = [call for call in text.call_args_list if call.args[2] == '测试路线']
        self.assertEqual([call.args[3] for call in names], [17, 13])
        self.assertTrue(names[0].args[5])
        self.assertGreater(names[0].kwargs['stroke'], names[1].kwargs['stroke'])
        self.assertEqual([call.args[4] for call in ring.call_args_list], [30, 24])
        self.assertEqual([call.args[2]+call.args[4]/2 for call in ring.call_args_list], [352, 352])

    def test_long_title_yields_to_handle_in_one_row(self):
        for active in (True, False):
            canvas=draft.ui.Canvas(364, 50, 2)
            route=dict(self._fixture(),title='特别长的套路名称\n'*6)
            left,_,right,height=draft._draw_header(canvas,route,0,active)
            name,credit=canvas.bounds
            self.assertTrue(name['text'].endswith('…'))
            self.assertEqual(credit['text'],'@测试作者')
            self.assertLessEqual(right-left,304)
            self.assertLess(name['box'][2],credit['box'][0])
            for row in (name,credit):
                self.assertAlmostEqual((row['box'][1]+row['box'][3])/2,height/2,delta=1)

    def test_balanced_backup_rows_leave_other_slots_empty(self):
        for count, expected in ((0, []), (3, [3]), (4, [2, 2]), (5, [3, 2]),
                                (6, [3, 3]), (7, [3, 2, 2]), (8, [3, 3, 2])):
            with self.subTest(count=count):
                canvas = draft.ui.Canvas(364, 458, 2)
                group = self._fixture()['backup'][:count]
                with patch.object(draft, '_ring') as ring:
                    draft._draw_group(canvas, group, '备选符文', 126, 3, 24, 18, 12)
                ys = [call.args[3] for call in ring.call_args_list]
                self.assertEqual([ys.count(y) for y in sorted(set(ys))], expected)
                self.assertEqual(bool(canvas.bounds), bool(count))

    def test_raster_follows_one_arc_and_headers_are_the_only_hit_targets(self):
        for scale in (.75, 1, 1.25, 2.5):
            count = len(draft._champion_routes(119))
            for index in range(count):
                with self.subTest(scale=scale, index=index):
                    image, hits = draft.render_right(119, index, scale)
                    self.assertEqual(list(hits), [f'draft-route-{i}' for i in range(count)])
                    buttons = list(hits.values())
                    start = round((31*index+39)*scale)
                    end = image.height - round((count-index-1)*31*scale)
                    for i, (x, y, right, bottom) in enumerate(buttons):
                        self.assertEqual(right, image.width)
                        self.assertGreaterEqual(x, 0)
                        self.assertLessEqual(bottom, image.height)
                        self.assertLessEqual(abs((bottom-y)-(35 if i==index else 27)*scale), 1)
                        self.assertTrue(bottom < start or y > end)
                        self.assertLessEqual(right-x, min(rim_width(y/scale),rim_width(bottom/scale))*scale+2)
                    alpha = image.getchannel('A').point(lambda a: 255 if a >= 128 else 0)
                    for y in range(start+2, end-2, 3):
                        bounds = alpha.crop((0, y, image.width, y+1)).getbbox()
                        self.assertIsNotNone(bounds)
                        self.assertEqual(bounds[2], image.width)
                        expected = rim_width((y+.5)/scale)*scale
                        # Allow one logical pixel and the two raster roundings.
                        self.assertAlmostEqual(image.width-bounds[0], expected, delta=max(2, scale))

    def test_text_follows_rim_without_clipping_or_truncating_real_routes(self):
        canvases = []

        class RecordedCanvas(draft.ui.Canvas):
            def __init__(self, *args):
                super().__init__(*args)
                canvases.append(self)

        with patch.object(draft.ui, 'Canvas', RecordedCanvas):
            for hero in (119, 22, 11, 266):
                for index, route in enumerate(draft._champion_routes(hero)):
                    with self.subTest(hero=hero, index=index):
                        draft.render_right(hero, index, 1)
                        canvas = canvases.pop()
                        self.assertLessEqual(canvas.h, 458)
                        end = canvas.h-31*(len(draft._champion_routes(hero))-1-index)
                        body = [b for b in canvas.bounds if 39+31*index <= b['box'][1] < end]
                        header = [b['text'] for b in canvas.bounds if 31*index <= b['box'][1] < 31*index+35]
                        byline = draft.credit_label(route)
                        if byline:
                            self.assertIn(byline, header)
                            self.assertEqual(sum(b['text']==route['title'] for b in canvas.bounds),1)
                        else:
                            self.assertIn(route['title'], header)
                        text = ''.join(b['text'] for b in body)
                        for runes in draft._distinct_runes(route):
                            for rune in runes:
                                # A space at a phrase break becomes the newline.
                                self.assertIn(rune['name'].replace(' ', ''), text.replace(' ', ''))
                        self.assertIn(route.get('summary', ''), text)
                        for b in body:
                            left, top, right, bottom = b['box']
                            self.assertGreaterEqual(left, canvas.w-min(rim_width(top), rim_width(bottom))+8)
                            self.assertLessEqual(right, canvas.w-8)
                            self.assertLessEqual(bottom, end)


if __name__ == '__main__':
    unittest.main()
