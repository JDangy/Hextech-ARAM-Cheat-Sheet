"""Tests for visual confirmation before positioning the live draft overlay."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from draft_bench_geometry import bench_slots, confirmed_bench_frames, footer_boxes


class DraftBenchGeometryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        assets = Path(folder.name)
        self.assets = assets
        (assets / 'hero').mkdir()
        catalog = patch('draft_bench_geometry.asset_root', return_value=assets)
        catalog.start()
        self.addCleanup(catalog.stop)

        first = Image.new('RGB', (120, 120), (36, 61, 145))
        ImageDraw.Draw(first).polygon(((73, 15), (115, 88), (18, 76)), fill=(240, 140, 32))
        second = Image.new('RGB', (120, 120), (134, 17, 34))
        ImageDraw.Draw(second).ellipse((11, 30, 93, 81), fill=(60, 177, 45))
        first.save(assets / 'hero' / '421.png')
        second.save(assets / 'hero' / '166.png')

        self.client_size = (1527, 861)
        self.frame = Image.new('RGB', (1527, 80), (23, 25, 26))
        self.frame.paste(first.resize((60, 60), Image.Resampling.LANCZOS), (421, 11))
        self.frame.paste(second.resize((60, 60), Image.Resampling.LANCZOS), (491, 11))

        # This fixture represents a cropped desktop. The visible rules, not
        # the nominal dimensions, give the actual 421/491 coordinates.
        for i in range(10):
            x = 421 + round(70.36*i)
            ImageDraw.Draw(self.frame).line((x,11,x+59,11),fill='#444444')

    def confirm(self, bench, frame=None):
        return confirmed_bench_frames(frame or self.frame, bench, self.client_size)

    def test_places_two_portraits_at_the_client_slots(self):
        self.assertEqual(self.confirm([421, 166]), ((421, 11, 60, 60), (491, 11, 60, 60)))

    def test_small_clients_keep_all_ten_slots_and_reserve_the_timer_gap(self):
        for height in range(230, 2161):
            with self.subTest(height=height):
                frames = bench_slots(round(height*16/9), height)
                self.assertEqual(len(frames), 10)
                self.assertEqual(len(footer_boxes(frames, height)), 10)
        self.assertEqual(bench_slots(1024, 576)[0], (281, 8, 40, 40))
        for size in ((256, 144), (1024, 768), (1280, 740)):
            self.assertFalse(bench_slots(*size))
        self.assertFalse(footer_boxes(((282, 10, 40, 40),), 576))
        self.assertFalse(footer_boxes(((282, 7, 40, 40), (326, 7, 40, 40)), 576))

    def test_small_client_still_checks_portrait_order_and_empty_slots(self):
        size = (1024, 576)
        strip = Image.new('RGB', (1024, 58), (23, 25, 26))
        frames = bench_slots(*size)
        for hero, (x,y,w,h) in zip((421,166), frames):
            with Image.open(self.assets/'hero'/f'{hero}.png') as icon:
                strip.paste(icon.resize((w,h), Image.Resampling.LANCZOS), (x,y))
        self.assertEqual(confirmed_bench_frames(strip, [421,166], size), frames[:2])
        self.assertIsNone(confirmed_bench_frames(strip, [166,421], size))
        self.assertIsNone(confirmed_bench_frames(strip, [421], size))

    def test_checks_sequence_and_trailing_empty_slots(self):
        self.assertIsNone(self.confirm([166, 421]))
        self.assertIsNone(self.confirm([421]))
        self.assertIsNone(self.confirm([421, 166, 999]))

    def test_verification_survives_its_own_labels(self):
        draw = ImageDraw.Draw(self.frame)
        draw.rectangle((421, 11, 480, 27), fill=(88, 54, 27))
        draw.rectangle((421, 54, 480, 70), fill=(88, 54, 27))
        self.assertIsNotNone(self.confirm([421, 166]))
        draw.rectangle((430, 30, 454, 51), fill=(6, 9, 14))
        self.assertIsNone(self.confirm([421, 166]))

    def test_native_rules_locate_tiles_and_allow_a_tightly_cropped_face(self):
        assets = self.assets
        strip = Image.new('RGB', (1536, 86), (19, 21, 23))
        draw = ImageDraw.Draw(strip)
        starts = (422,492,563,633,703,774,844,915,985,1055)
        for i, x in enumerate(starts):
            if i < 2:
                with Image.open(assets / 'hero' / f'{(421,166)[i]}.png') as icon:
                    tile = icon.resize((60,60)) if i == 0 else icon.resize(
                        (60,60), Image.Resampling.BILINEAR, box=(26,26,94,94))
                    strip.paste(tile,(x,12))
            draw.rectangle((x,12,x+59,71),outline=(60,60,65))
        self.assertEqual(confirmed_bench_frames(strip,(421,166),(1536,864)),
                         ((422,12,60,60),(492,12,60,60)))
        self.assertIsNone(confirmed_bench_frames(strip,(166,421),(1536,864)))
        self.assertIsNone(confirmed_bench_frames(strip,(421,),(1536,864)))

    def test_fails_closed_for_bad_input_and_unsafe_client_sizes(self):
        self.assertIsNone(self.confirm([421, 421]))
        self.assertIsNone(self.confirm([421, None, 166]))
        self.assertIsNone(self.confirm([421, 166], self.frame.crop((0, 0, 1527, 58))))
        self.assertIsNotNone(confirmed_bench_frames(self.frame, [421, 166], (1527, 1000)))
        self.assertIsNone(confirmed_bench_frames(Image.new('RGB',self.frame.size), [421,166], (1527,1000)))
        self.assertIsNone(confirmed_bench_frames(self.frame, [421, 166]))


if __name__ == '__main__':
    unittest.main()
