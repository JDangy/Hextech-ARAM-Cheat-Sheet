"""Late recovery uses recorded pixels only. No windows, input, or live screen reads."""
from concurrent.futures import Future
from contextlib import ExitStack, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

import numpy as np
from PIL import Image, ImageDraw

import choice_layout as cl
import overlay


def scene(count):
    im = Image.new('RGB', (1280,720), (5,17,21))
    draw = ImageDraw.Draw(im)
    for x,y,w,h in cl.viewport_frames(*im.size, count):
        draw.rectangle((x,y,x+w-1,y+h-1), outline=(220,190,145), width=8)
        draw.rectangle((x+28,y+210,x+180,y+242), fill=(235,225,200))
    pixels = np.asarray(im.convert('RGBA')).copy()
    pixels[:,:,:3] = pixels[:,:,2::-1]
    return pixels


class Replay:
    """Run the real show, scheduler and visibility paths under a controlled clock."""
    def __init__(self, frame, count, ui=overlay, layout=cl):
        self.ui = ui
        self.rect = (-int(frame.shape[1]), 20, 0, 20+int(frame.shape[0]))
        self.frame = frame.copy()
        self.clean = frame
        self.captures = []
        self.now = 0.
        self.retry = layout.LayoutRetry()
        self.side = Mock(mon={}, target_kind='game', target_hwnd=42, target_rect=self.rect, visible=False)
        self.mini = Mock(visible=False)
        self.mini.show_image.side_effect = lambda *a, **kw: setattr(self.mini,'visible',True) or True
        self.mini.hide.side_effect = lambda *a, **kw: setattr(self.mini,'visible',False)
        sh = self.sh = ui.Shower.__new__(ui.Shower)
        sh.panel, sh.comparison_panel = self.side, self.mini
        sh.panel_for = lambda: self.side
        sh.owner_visible = lambda: True
        sh.mode = None
        sh.choice_probe = sh.choice_layout_key = sh.choice_detail_lane = sh.choice_glow_input = None
        sh.choice_glow, sh.choice_hover = Mock(), Mock()
        sh.choice_redraw = sh.choice_suspended = sh.inline_placed = False
        sh.measured_choice = sh._pending_choice_probe = None
        sh.choice_probe_at = 0.
        sh.visit, sh.dismissed_views = 1, {}
        sh._choice_probe_worker = SimpleNamespace(submit=self.submit)
        sh.choice_capture = lambda: SimpleNamespace(grab=self.grab_layout)
        from card_presets import official_cards
        cards = official_cards()['cards']
        rows = [dict(id=i, name=cards[str(i)]['name'], rankInTier=5, tierTotal=39,
                     tier='prismatic', stat=dict(wr=.581, games=327017))
                for i in (1074,3081,1084,1048)[:count]]
        self.event = dict(slots=[[row['name']] for row in rows], winrate={'rows':rows},
                          headliner={'gameBuild':'16.24.unknown'}, heroId=119,
                          choiceComplete=True, offerId='offline', showCardChampionPortrait=True)

    def __enter__(self):
        ui = self.ui
        self.stack = ExitStack()
        for obj, attr, value in (
            (ui, 'log', Mock()), (ui, 'Panel', Mock(side_effect=AssertionError)),
            (ui, 'METRICS', Mock(span=lambda *_: nullcontext())),
            (ui, 'choice_visibility_occlusions', lambda: ((),())),
            (ui.mss, 'MSS', lambda: nullcontext(self)),
            (ui.time, 'monotonic', lambda: self.now),
        ):
            self.stack.enter_context(patch.object(obj, attr, value))
        return self

    def __exit__(self, *args):
        self.stack.close()

    @staticmethod
    def submit(fn, *args):
        future = Future()
        future.set_result(fn(*args))
        return future

    def grab(self, spec):
        x, y = spec['left']-self.rect[0], spec['top']-self.rect[1]
        w, h = spec['width'], spec['height']
        assert 0 <= x <= self.frame.shape[1]-w and 0 <= y <= self.frame.shape[0]-h
        self.captures.append((w,h))
        return self.frame[y:y+h,x:x+w].copy()

    def grab_layout(self, spec):
        arr = self.grab(spec)
        return SimpleNamespace(raw=memoryview(arr), size=(arr.shape[1],arr.shape[0]))

    def show(self, scheduled=False):
        assert self.sh.show(self.event, retry_footer=scheduled, retry_only=scheduled)
        self.side.visible = True
        self.ui._record_footer(self.retry, self.event['offerId'], self.sh, False, self.now)

    def exhaust(self):
        self.show()
        while self.retry.at is not None:
            self.now = self.retry.at
            self.show(True)

    def tick(self):
        self.now += .19
        self.sh.tick_choice_visibility()
        self.sh.tick_choice_visibility()
        if self.sh.choice_redraw:
            self.show()
            return True
        return False

    def cover(self, slots, height=44):
        self.frame[:] = self.clean
        for i in slots:
            x,y,w,h = cl.viewport_frames(self.frame.shape[1],self.frame.shape[0],len(self.event['slots']))[i]
            bottom = y+round(h*.916)
            self.frame[bottom-height:bottom+1, x+w//3:x+2*w//3, 0] = 245


class LateFooter(unittest.TestCase):
    def test_early_clear_moves_only_the_scheduled_collision_test(self):
        for n in (3,4):
            with self.subTest(count=n), Replay(scene(n), n) as trial:
                trial.cover([1])
                trial.show()
                for _ in range(2):
                    trial.now = trial.retry.at
                    trial.show(True)
                before = trial.sh.choice_probe['bands']
                self.assertFalse(before[1])
                due = trial.retry.at
                trial.cover([])
                trial.captures.clear()
                self.assertFalse(trial.tick())
                self.assertFalse(any(w<=128 and h==1 for w,h in trial.captures))
                self.assertTrue(trial.sh.choice_probe.pop('_footerCleared'))
                self.assertFalse(trial.retry.advance_on_clear('different-hand',trial.now))
                self.assertTrue(trial.retry.advance_on_clear('offline',trial.now))
                self.assertLess(trial.retry.at,due)
                self.assertFalse(trial.retry.advance_on_clear('offline',trial.now))
                self.assertFalse(trial.sh.choice_probe['bands'][1])
                trial.show(True)
                self.assertTrue(all(trial.sh.choice_probe['bands']))
                self.assertIsNone(trial.retry.at)

    def test_early_clear_keeps_collision_guard_and_final_deadline(self):
        with Replay(scene(3), 3) as trial:
            trial.cover([0,1,2])
            trial.show()
            for _ in range(2):
                trial.now=trial.retry.at
                trial.show(True)
            trial.cover([])
            trial.tick()
            self.assertTrue(trial.sh.choice_probe.pop('_footerCleared'))
            self.assertTrue(trial.retry.advance_on_clear('offline',trial.now))
            trial.cover([0,1,2])
            trial.show(True)
            self.assertFalse(any(trial.sh.choice_probe['bands'] or ()))
            self.assertAlmostEqual(trial.retry.at, 1.5)
            while trial.retry.at is not None:
                trial.now=trial.retry.at
                trial.show(True)
            self.assertAlmostEqual(trial.now, 4.2)
            self.assertEqual(trial.retry.attempt,6)
            self.assertFalse(any(trial.sh.choice_probe['bands'] or ()))

    def test_early_clear_ignores_obstructions_off_the_shared_line(self):
        with Replay(scene(3),3) as trial:
            trial.cover([1], 2)
            trial.show()
            for _ in range(2):
                trial.now=trial.retry.at
                trial.show(True)
            self.assertNotIn('_footerEarlyLine',trial.sh.choice_probe)
            trial.cover([])
            trial.captures.clear()
            trial.tick()
            self.assertNotIn('_footerCleared',trial.sh.choice_probe)
            self.assertFalse(any(w<=128 and h==1 for w,h in trial.captures))

    def test_late_clear_three_and_four(self):
        for count in (3,4):
            with self.subTest(count=count), Replay(scene(count), count) as trial:
                trial.cover(range(count))
                trial.exhaust()
                self.assertAlmostEqual(trial.now, 4.2)
                self.assertEqual(len(trial.captures), 7)
                self.assertFalse(trial.sh.inline_placed)
                trial.captures.clear()
                for _ in range(12):
                    self.assertFalse(trial.tick())
                self.assertEqual(len(trial.captures), (count+3)*12)
                trial.cover([])
                self.assertTrue(trial.tick())
                self.assertTrue(trial.sh.inline_placed)
                self.assertEqual(trial.sh.choice_probe['footerHeights'], [180]*count)
                self.assertEqual(trial.mini.show_image.call_count, 1)
                self.assertFalse(trial.tick())

    def test_partial_recovery_does_not_move_successful_slots(self):
        with Replay(scene(4), 4) as trial:
            trial.cover([0,3])
            trial.exhaust()
            before = trial.sh.choice_probe['bands'][1:3]
            self.assertTrue(all(before))
            trial.cover([3])
            self.assertTrue(trial.tick())
            self.assertEqual(trial.sh.choice_probe['footerHeights'], [180,180,180,None])
            self.assertEqual(trial.sh.choice_probe['bands'][1:3], before)
            trial.cover([])
            self.assertTrue(trial.tick())
            self.assertEqual(trial.sh.choice_probe['footerHeights'], [180]*4)
            self.assertNotIn('_footerRechecks', trial.sh.choice_probe)
            self.assertFalse(trial.tick())

    def test_budget_for_flickering_or_permanent_occupancy(self):
        with Replay(scene(3), 3) as trial:
            trial.cover([1])
            trial.exhaust()
            trial.captures.clear()
            for _ in range(16):
                # The rail worker briefly sees a clear line, but the next
                # real measurement always finds the obstruction back in place.
                trial.cover([])
                trial.now += .19
                trial.sh.tick_choice_visibility()
                trial.cover([1])
                trial.sh.tick_choice_visibility()
                if trial.sh.choice_redraw:
                    trial.show()
                self.assertEqual(trial.sh.choice_probe['footerHeights'], [180,None,180])
            self.assertEqual(trial.captures.count((1280,720)), 2)
            self.assertIsNone(trial.retry.at)

    def test_late_narrow_obstruction_is_bounded(self):
        with Replay(scene(4), 4) as trial:
            trial.cover([2], 2)
            trial.exhaust()
            trial.captures.clear()
            for _ in range(120):
                self.assertFalse(trial.tick())
            tiny = [(w,h) for w,h in trial.captures if w <= 128 and h == 1]
            self.assertEqual(len(tiny), 48)
            self.assertEqual(len(trial.captures), 7*120+48)
            self.assertNotIn('_footerRechecks', trial.sh.choice_probe)

    def test_final_retry_uses_latest_occupied_row_and_keeps_real_line_safe(self):
        with Replay(scene(3), 3) as trial:
            trial.cover([2])
            trial.show()
            while trial.retry.at is not None:
                trial.now = trial.retry.at
                if trial.now >= 4:
                    trial.cover([2], 2)
                trial.show(True)
            trial.captures.clear()
            self.assertFalse(trial.tick())
            self.assertTrue(any(w <= 128 and h == 1 for w,h in trial.captures))
            trial.cover([])
            self.assertFalse(trial.tick())  # narrow reads alternate with normal polls
            self.assertTrue(trial.tick())
            self.assertEqual(trial.sh.choice_probe['footerHeights'], [180]*3)

    def test_disappearing_scanline_cannot_override_collision(self):
        with Replay(scene(3), 3) as trial:
            trial.cover([2])
            trial.exhaust()
            trial.cover([2], 2)
            self.assertTrue(trial.tick())
            self.assertEqual(trial.sh.choice_probe['footerHeights'], [180,180,None])
            trial.cover([])
            self.assertTrue(any(trial.tick() for _ in range(2)))
            self.assertEqual(trial.sh.choice_probe['footerHeights'], [180]*3)

    def test_pending_clear_cannot_cross_hands_or_dismissal(self):
        for action in ('changed_hand', 'dismissed', 'unfocused', 'moved', 'other_visit'):
            with self.subTest(action=action), Replay(scene(3),3) as trial:
                trial.cover(range(3))
                trial.exhaust()
                trial.cover([])
                trial.now += .19
                sh = trial.sh
                sh.tick_choice_visibility()
                self.assertTrue(sh._pending_choice_probe[0].result()[3])
                if action == 'changed_hand':
                    trial.side.visible = trial.mini.visible = False
                    trial.event['offerId'] = 'new'
                    trial.cover(range(3))
                    trial.show()
                    self.assertNotIn('_footerRechecks', sh.choice_probe)
                    self.assertAlmostEqual(trial.retry.at, trial.now+.1)
                elif action == 'dismissed':
                    overlay._record_footer(trial.retry, 'offline', sh, True, trial.now)
                elif action == 'moved':
                    trial.side.target_rect = (0,0,1280,720)
                elif action == 'other_visit':
                    sh.visit += 1
                sh.tick_choice_visibility(focused=action != 'unfocused')
                self.assertFalse(sh.choice_redraw)
                self.assertFalse(sh.inline_placed)

    def test_normal_background_and_open_detail_have_no_extra_reads(self):
        with Replay(scene(3),3) as trial:
            trial.exhaust()
            self.assertTrue(trial.sh.inline_placed)
            self.assertNotIn('_footerWitnesses', trial.sh.choice_probe)
            trial.captures.clear()
            self.assertFalse(trial.tick())
            self.assertEqual(len(trial.captures), 6)
        with Replay(scene(3),3) as trial:
            trial.cover([1], 2)
            trial.exhaust()
            trial.cover([])
            trial.captures.clear()
            for _ in range(4):
                trial.now += .19
                trial.sh.tick_choice_visibility(False)
                trial.sh.tick_choice_visibility(False)
            self.assertFalse(trial.sh.choice_redraw)
            self.assertEqual(len(trial.captures), 24)
            with patch.object(cl, 'detail_lane', return_value='blocked'):
                marker = cl.next_footer_witness(trial.sh.choice_probe)
                lane, change = cl.captured_detail_lane(trial, trial.rect,
                                                      trial.sh.choice_probe['frames'], marker)
                self.assertEqual((lane, change), ('blocked', False))
                self.assertEqual(len(trial.captures), 24)
