"""Tests for visual confirmation before positioning the live draft overlay."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from draft_bench_geometry import confirmed_bench_frames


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

    def confirm(self, bench, frame=None):
        return confirmed_bench_frames(frame or self.frame, bench, self.client_size)

    def test_places_two_portraits_at_the_client_slots(self):
        self.assertEqual(self.confirm([421, 166]), ((421, 11, 60, 60), (491, 11, 60, 60)))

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
        self.assertIsNone(confirmed_bench_frames(self.frame, [421, 166], (1527, 1000)))
        self.assertIsNone(confirmed_bench_frames(self.frame, [421, 166]))


if __name__ == '__main__':
    unittest.main()
