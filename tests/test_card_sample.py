"""Exercise production card geometry with recorded BGRX buffers, never the desktop."""
from unittest import TestCase
from unittest.mock import patch

import numpy as np
from mss.screenshot import ScreenShot
from PIL import Image, ImageDraw
import choice_layout as layout
import overlay


class Replay:
    def __init__(self, image, origin=(-322, 40)):
        self.origin = origin
        self.rect = (*origin, origin[0]+image.width, origin[1]+image.height)
        self.bgra = np.asarray(image.convert('RGBA'))[:, :, [2, 1, 0, 3]].copy()
        self.grabs = []

    def grab(self, box):
        x, y = box['left']-self.origin[0], box['top']-self.origin[1]
        w, h = box['width'], box['height']
        self.grabs.append((x, y, w, h))
        assert 0 <= x < x+w <= self.bgra.shape[1] and 0 <= y < y+h <= self.bgra.shape[0]
        return ScreenShot.from_size(bytearray(np.ascontiguousarray(self.bgra[y:y+h, x:x+w])),w,h)


class CardSampleTest(TestCase):
    def verify(self, scene, count, *, calls=1):
        replay = Replay(scene)
        args = (replay, replay.rect, count, [90]*count, [], None, False)
        with patch.object(layout, 'capture_card_sample', return_value=None):
            expected = overlay._read_card_layout(*args)
        replay.grabs.clear()
        self.assertEqual(overlay._read_card_layout(*args), expected)
        self.assertEqual(len(replay.grabs), calls)
        if calls == 2:
            self.assertEqual(replay.grabs[-1], (0, 0, *scene.size))
        return expected

    def test_bicubic_filter_neighborhood_matches_all_original_rails(self):
        rng = np.random.default_rng(772)
        for scale in (1.25, 1.5, 2, 2.5, 3):
            w, h = round(1280*scale), round(720*scale)
            image = Image.fromarray(rng.integers(0, 256, (h, w, 3), dtype=np.uint8))
            replay = Replay(image)
            for n in (3, 4):
                sample = layout.capture_card_sample(replay, replay.rect, n)
                self.assertLess(sample.pixels.nbytes, w*h*4*.46)
                with patch.object(layout, '_is_rail', side_effect=[False,True]*n) as check:
                    expected = layout._scaled_standard(image, n)
                    original = [c.args[0] for c in check.call_args_list]
                with patch.object(layout, '_is_rail', side_effect=[False,True]*n) as check:
                    self.assertEqual(layout._scaled_standard(sample, n), expected)
                    for call, pixels in zip(check.call_args_list, original, strict=True):
                        np.testing.assert_array_equal(call.args[0], pixels)
            del replay, image, sample

    def test_unverified_rails_flat_and_unsupported_sizes(self):
        for fill in ('black','white'):
            self.assertEqual(self.verify(Image.new('RGB',(1920,1080),fill),3,calls=2),(None,None))
        self.verify(Image.new('RGB',(1366,768)),4)
        scene = Image.new('RGB',(1920,1080))
        draw = ImageDraw.Draw(scene)
        for x,y,w,h in layout.viewport_frames(*scene.size,3):
            draw.rectangle((x+43,y,x+43+w-1,y+h-1),outline='white',width=8)
        self.assertIsNotNone(self.verify(scene,3,calls=2)[0])

    def test_tooltip_blocks_stats_regardless_of_space_below_cards(self):
        for count in (3,4):
            scene = Image.new('RGB',(1920,1080))
            draw = ImageDraw.Draw(scene)
            for x,y,w,h in layout.viewport_frames(*scene.size,count):
                draw.rectangle((x,y,x+w-1,y+h-1),outline='white',width=10)
            self.assertIsNone(self.verify(scene,count)[1])
            for bottom in (708,875):
                draw.rectangle((710,570,1210,bottom),fill=(8,12,16),outline=(160,108,52),width=3)
                self.assertEqual(self.verify(scene,count)[1],'blocked')

    def test_missing_or_truncated_sample_is_not_used(self):
        class Capture:
            def grab(self, box):
                return ScreenShot.from_size(bytearray(1),box['width'],box['height'])
        self.assertIsNone(layout.capture_card_sample(Capture(),(0,0,3840,2160),3))
