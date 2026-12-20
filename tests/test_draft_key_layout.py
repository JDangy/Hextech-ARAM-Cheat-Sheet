"""Bounds of the native hotkey-style rank, in client pixels."""
import unittest
from unittest.mock import patch

import draft_attached as draft
from draft_bench_geometry import REFERENCE_HEIGHT, TIMER_TOP, bench_slots


class DraftKeyLayoutTests(unittest.TestCase):
    def test_ranks_stay_on_their_slots_and_clear_the_timer(self):
        bench = (1, 2, 0, 3, 4, 5, None, 6, 7, 8)
        ranks = {1: 1, 2: 50, 3: 173, 4: 0, 5: 11, 6: 99, 7: 155}
        for w, h in [(1280, 720), (1527, 861), (1920, 1080), (3840, 2160)]:
            with self.subTest(size=(w, h)), patch.object(
                    draft, 'hero_stats', side_effect=lambda i: {'rank': ranks.get(i)}):
                frames = bench_slots(w, h)
                layer, (left, top) = draft.render_bench(bench, frames, None, h)
                self.assertLessEqual(top + layer.height, TIMER_TOP * h // REFERENCE_HEIGHT)
                alpha = layer.getchannel('A')
                self.assertGreater(alpha.getbbox()[0], 0)
                for hero, (x, y, width, height) in zip(bench, frames, strict=True):
                    x, y = x - left, y - top
                    start = x - round(width * .12)
                    box = alpha.crop((start, 0, x + round(width * .8), layer.height)).getbbox()
                    if not ranks.get(hero):
                        self.assertIsNone(box)
                        continue
                    self.assertLess(start + box[0], x)
                    self.assertGreater(box[1], y + height * 41 / 60)
                    self.assertGreater(box[3], y + height)
