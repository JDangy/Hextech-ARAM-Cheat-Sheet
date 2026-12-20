"""Replay the reviewed recommendation light on native three- and four-card captures."""
import unittest
from itertools import product
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

import choice_layout
import choice_square_light
from button import ButtonDetector, TEMPLATE_PATH
from scan_flow import page_frames


ROOT = Path(__file__).resolve().parent
SCENES = ROOT / 'research/display-logic-20261118/card-review/scene-assets'


class Capture:
    def __init__(self, bgr):
        self.bgr = bgr

    def grab(self, box):
        x, y, w, h = (box[key] for key in ('left', 'top', 'width', 'height'))
        return self.bgr[y:y+h, x:x+w]


def composite(scene, frames, active, phase):
    result = scene.copy()
    height, width = scene.shape[:2]
    windows = []
    for index in active:
        x, y, w, h = frames[index]
        signal, marks = (('both', (12, 79, 105)), ('win', (12, 78, 105)),
                         ('route', (0, 20, 55)), ('route', (0, 20, 55)))[index]
        layer, dx, dy = choice_square_light.render(
            w, h, signal, marks[phase], protect=True,
            bounds=(-x, -y, width-x, height-y))
        lw, lh = layer.size
        left, top = x+dx, y+dy
        windows.append((left, top, left+lw, top+lh))
        source = np.frombuffer(layer.bgra, np.uint8).reshape(lh, lw, 4)
        dest = result[top:top+lh, left:left+lw]
        background = (dest.astype(np.uint16) * (255-source[:, :, 3:]) + 127) // 255
        dest[:] = np.minimum(255, source[:, :, :3] + background)
    return Capture(result), windows


class ChoiceLightVisibility(unittest.TestCase):
    def test_sona_offer_and_badge_survive_repeated_light_over_the_left_rail(self):
        from game_status_badge import match_status
        from overlay_policy import DisplayPolicy
        from scan_flow import ChoiceObservation

        fixture = ROOT/'verification/release-replay/sona-choice-card-area.webp'
        image = Image.new('RGB', (3840, 2160))
        with Image.open(fixture) as area:
            image.paste(area, (674, 368))
        for width, height in ((1920, 1080), (3840, 2160)):
            with self.subTest(width=width):
                rect = (0, 0, width, height)
                native = np.asarray(image.resize((width, height)))[:, :, ::-1].copy()
                frames = choice_layout.viewport_frames(width, height, 3)
                self.assertEqual(page_frames(Capture(native), rect), frames)
                observation, policy = ChoiceObservation(), DisplayPolicy()
                names = ('纯粹主义者 - 术师', '火狐', '急救用具')
                opened = observation.emit(10., names)
                policy.update_state({'state': 'in_game', 'heroId': 37}, 10.)
                policy.observe_choice(opened)
                policy.advice(dict(offerId=opened['offerId'], capturedAt=10.,
                                   slots=opened['visible_slots'], candidates=[]), 10.)
                self.assertEqual(policy.choose(10.), 'pick')
                for step, (active, phase) in enumerate(
                        ((slots, phase) for slots in ((0,), (0, 2)) for phase in range(3)), start=1):
                    lit, windows = composite(native, frames, active, phase)
                    found = page_frames(lit, rect, 3, windows, active_count=3)
                    self.assertEqual(found, frames, (active, phase))
                    now = 10. + step*.5
                    notice = observation.emit(now, names)
                    if notice:
                        self.assertFalse(policy.observe_choice(notice))
                    self.assertEqual(policy.offer_id, opened['offerId'])
                    self.assertEqual(policy.choose(now), 'pick')
                    self.assertEqual(match_status(policy, now), '选卡中')
                self.assertTrue(policy.observe_choice(observation.emit(13.5)))
                self.assertIsNone(policy.choose(13.5))

    def test_covered_rails_keep_an_open_offer_only_with_the_native_button(self):
        rect = (0, 0, 3840, 2160)
        frames = choice_layout.viewport_frames(3840, 2160, 3)
        covered = [(610, 40, 1900, 1710)]
        badge_only = [(1810, 0, 2030, 35)]
        with (patch('choice_layout.still_visible', return_value=False),
              patch('scan_flow._changed_count_visible', return_value=False),
              patch('scan_flow._open_button_visible', return_value=True) as button):
            self.assertEqual(page_frames(None, rect, 3, covered, active_count=3), frames)
            self.assertEqual(page_frames(None, rect, 3, badge_only, active_count=3), [])
            self.assertEqual(page_frames(None, rect, 3, covered), [])
            button.return_value = False
            self.assertEqual(page_frames(None, rect, 3, covered, active_count=3), [])

    def test_weak_tail_exemption_requires_the_native_button_and_keeps_other_windows(self):
        rect = (0, 0, 3840, 2160)
        windows = [(1800, 200, 2020, 450)]
        tails = [(780, 380, 1500, 1440)]
        for visible_count in (3, 4):
            with self.subTest(cards=visible_count):
                frames = choice_layout.viewport_frames(3840, 2160, visible_count)
                with (patch('choice_layout.still_visible',
                            side_effect=lambda _, __, layout, occlusions, **options:
                            occlusions == windows and layout['frames'] == frames) as rails,
                      patch('scan_flow._changed_count_visible', return_value=False),
                      patch('scan_flow._open_button_visible', return_value=True) as button):
                    self.assertEqual(page_frames(None, rect, 3, windows, active_count=3, tail_occlusions=tails), frames)
                    self.assertEqual(rails.call_args.args[-1], windows)
                    button.return_value = False
                    self.assertEqual(page_frames(None, rect, 3, windows, active_count=3, tail_occlusions=tails), [])
                    self.assertEqual(rails.call_args.args[-1], tuple(windows + tails))

    def test_native_card_count_survives_the_light_and_expires_on_gameplay(self):
        template = Path(TEMPLATE_PATH)
        if not template.is_file():
            template = ROOT / 'standalone-build/payload/resources/海克斯强化按钮.png'
        detector = patch('scan_flow._switch_button_detector', return_value=ButtonDetector(template))
        detector.start()
        self.addCleanup(detector.stop)
        video = cv2.VideoCapture(str(ROOT / 'research/skill-upgrade-wad/高清原片对照/40-47秒-完整画面.mp4'))
        try:
            # The clip opens on a three-card page; at 45 seconds the HUD has returned.
            self.assertTrue(video.set(cv2.CAP_PROP_POS_FRAMES, 300))
            ok, game = video.read()
            self.assertTrue(ok)
        finally:
            video.release()
        photos = {}
        for count, filename in ((3, 'gold-full.webp'), (4, 'four-card-native-blue.png')):
            with Image.open(SCENES / filename) as photo:
                photos[count] = np.asarray(photo.convert('RGB'))[:, :, ::-1].copy()
        for viewport in ((1920, 1080), (3840, 2160)):
            self.check_viewport(viewport, photos, game)

    def test_real_continuous_light_does_not_fake_old_card_count(self):
        # Paste actual runtime tails at the prior offer's measured locations,
        # then inspect a real screenshot of the other native card count.
        template = Path(TEMPLATE_PATH)
        if not template.is_file():
            template = ROOT / 'standalone-build/payload/resources/海克斯强化按钮.png'
        photos = {}
        for count, filename in ((3, 'gold-full.webp'), (4, 'four-card-native-blue.png')):
            with Image.open(SCENES / filename) as photo:
                photos[count] = cv2.resize(np.asarray(photo.convert('RGB'))[:, :, ::-1].copy(),
                                           (1920, 1080), interpolation=cv2.INTER_AREA)
        viewport = (1920, 1080)
        rect = (0, 0, *viewport)
        with patch('scan_flow._switch_button_detector', return_value=ButtonDetector(template)):
            for old in (3, 4):
                before = choice_layout.viewport_frames(*viewport, old)
                after = choice_layout.viewport_frames(*viewport, 7-old)
                for signal, tier in product(choice_square_light.CLIPS, choice_square_light.TIERS):
                    with self.subTest(old=old, signal=signal, tier=tier):
                        result = photos[7-old].copy()
                        windows = []
                        for x, y, w, h in before:
                            layer, dx, dy = choice_square_light.render_tail(
                                w, h, signal, bounds=(-x, -y, viewport[0]-x, viewport[1]-y), tier=tier)
                            lw, lh = layer.size
                            left, top = x+dx, y+dy
                            windows.append((left, top, left+lw, top+lh))
                            source = np.frombuffer(layer.bgra, np.uint8).reshape(lh, lw, 4)
                            dest = result[top:top+lh, left:left+lw]
                            background = (dest.astype(np.uint16)*(255-source[:, :, 3:])+127)//255
                            dest[:] = np.minimum(255, source[:, :, :3]+background)
                        self.assertEqual(page_frames(Capture(result), rect, old, (), active_count=old,
                                                     tail_occlusions=windows), after)

    def check_viewport(self, viewport, photos, game):
        rect = (0, 0, *viewport)
        game = cv2.resize(game, viewport, interpolation=cv2.INTER_AREA)
        scenes = {count:cv2.resize(photo, viewport, interpolation=cv2.INTER_AREA)
                  for count, photo in photos.items()}
        for count, native in scenes.items():
            frames = choice_layout.viewport_frames(*viewport, count)
            other = choice_layout.viewport_frames(*viewport, 7-count)
            for active in [(slot,) for slot in range(count)] + [tuple(range(count))]:
                for phase in range(3):
                    with self.subTest(viewport=viewport, count=count, lit=active, phase=phase):
                        lit, windows = composite(native, frames, active, phase)
                        self.assertEqual(page_frames(lit, rect, 7-count, windows, active_count=count), frames)
                        self.assertFalse(choice_layout.still_visible(lit, rect, {'frames':other}, windows, retain=True))
                        exited, windows = composite(game, frames, active, phase)
                        self.assertEqual(page_frames(exited, rect, count, windows, active_count=count), [])
                        swapped, windows = composite(scenes[7-count], frames, active, phase)
                        self.assertEqual(page_frames(swapped, rect, count, windows, active_count=count), other)
