"""Offline rerolls. Exercise the normal HUD with fake decoder samples and windows."""
import unittest
from unittest.mock import patch

import test_choice_glow_hud as harness
from choice_glow_hud import PRESENT_FRAME_SECONDS
from choice_square_light import DEFAULT_STYLE


class GlowContinuityTest(unittest.TestCase):
    card = (0, 3129, 'gold', 'win')

    def setUp(self):
        self.lights, self.owner, self.layout = harness.RecommendationTest().released_light_harness()
        self.logs = []
        self.lights.log = self.logs.append
        self.enterContext(patch('choice_glow_hud.animations_enabled', return_value=True))
        self.clock = self.enterContext(patch('choice_glow_hud.time.monotonic', return_value=10.))
        self.entry = self.enterContext(patch('choice_glow_hud.square.render', return_value=(object(), 0, 0)))
        sample = (object(), 2, 3)
        self.tail = self.enterContext(patch('choice_glow_hud.square.render_tail', return_value=sample))
        self.enterContext(patch('choice_glow_hud.square.render_tail_cycle', return_value=(sample,) * 5))
        self.audio = self.enterContext(patch.object(self.lights.audio, 'play'))

    def present(self, generation, *choices, batch='first', mode='full', frames=40):
        self.lights.hide()  # OCR invalidation before the next confirmed hand
        self.assertIsNone(self.lights.slots[0].drawn)
        for _ in range(frames):
            self.clock.return_value += PRESENT_FRAME_SECONDS
            self.lights.show(self.owner, self.layout, choices, (generation, 0), [{}, {}], True,
                             style=DEFAULT_STYLE, offer_key=batch, effect_mode=mode)

    def test_captured_three_consecutive_hands(self):
        self.present(9, self.card)
        calls = self.entry.call_count
        self.assertGreater(calls, 0)
        for generation in (10, 11):
            self.present(generation, self.card)
            self.assertIsNotNone(self.lights.slots[0].drawn)
            self.assertFalse(self.lights.slots[0].playing)
        self.assertEqual(self.entry.call_count, calls)
        self.assertEqual(self.tail.call_count, 2)
        self.audio.assert_called_once()
        self.assertEqual(sum('推荐延续已确认' in line for line in self.logs), 2)
        self.assertEqual(sum('持续光提交时间=' in line for line in self.logs), 2)
        self.assertEqual(sum('推荐入场帧已提交窗口' in line for line in self.logs), 1)

    def test_recovery_after_idle_trim_loads_only_rim_until_new_card_or_offer(self):
        g = self.lights
        g.warmer = g.slots[0].worker  # run the real queue on the deterministic test executor
        warm = self.enterContext(patch('choice_glow_hud.square.prewarm'))
        trim = self.enterContext(patch('choice_glow_hud.square.release_entry_cache'))
        self.enterContext(patch('choice_glow_hud.square.retire_replaced'))

        def restore(generation, card, batch='first'):
            g.hide()
            self.clock.return_value += .4
            g.trim_idle(self.clock.return_value)
            self.assertFalse(g.warmed)
            self.assertIsNone(g.warm_hand)
            choices = (card,)
            g.prewarm(choices, hand=(batch, choices), offer_key=batch)
            self.present(generation, card, batch=batch)
            self.assertIsNotNone(g.slots[0].drawn)

        restore(1, self.card)
        calls = self.entry.call_count
        restore(2, self.card)
        self.assertTrue(trim.call_args.kwargs['anchors'])
        self.assertFalse(trim.call_args.kwargs['cancelled'].is_set())
        self.assertEqual(self.entry.call_count, calls)
        self.tail.assert_called_once()
        warm.assert_called_once()
        self.audio.assert_called_once()
        next_card = (0, 3039, 'gold', 'win')
        restore(3, next_card)
        restore(4, next_card, batch='new')
        self.assertEqual(warm.call_count, 3)
        self.assertEqual(self.audio.call_count, 3)

    def test_simultaneous_new_recommendation_enters_and_old_one_can_be_revoked(self):
        other = (1, 1002, 'gold', 'route')
        self.present(1, self.card)
        self.present(2, self.card, other)
        self.assertEqual([call.args[0].name for call in self.audio.call_args_list],
                         ['stage.wav', 'acquire.wav'])
        self.present(3, other)
        self.assertIsNone(self.lights.slots[0].drawn)
        self.present(4, self.card)
        self.assertEqual(self.audio.call_count, 3)

    def test_new_signal_slot_card_batch_and_reconnect(self):
        for i, item in enumerate((self.card, (0, 3129, 'gold', 'both'),
                                  (1, 3129, 'gold', 'both'), (1, 3111, 'gold', 'both'))):
            self.present(i, item)
        self.present(4, item, batch='new')
        self.present(5, item, batch='reconnected')
        self.assertEqual(self.audio.call_count, 6)

    def test_no_frame_committed_does_not_consume_next_entry(self):
        self.present(1, self.card, frames=1)
        self.assertIsNone(self.lights.slots[0].drawn)
        self.present(2, self.card)
        self.audio.assert_called_once()

    def test_static_and_audio_only(self):
        for mode in ('static', 'off'):
            self.audio.reset_mock()
            self.present(1, self.card, mode=mode, batch=mode)
            self.present(2, self.card, mode=mode, batch=mode)
            self.audio.assert_called_once()
        self.entry.assert_not_called()
