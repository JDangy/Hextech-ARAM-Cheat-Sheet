"""Exercise confirmed hands with the released decoder/window test harness."""
import unittest
from unittest.mock import patch

import test_choice_glow_hud as harness
from choice_glow_hud import PRESENT_FRAME_SECONDS
from choice_square_light import DEFAULT_STYLE


class RouteEntryTransitions(unittest.TestCase):
    win = (0, 3131, 'gold', 'win')
    both = (0, 3131, 'gold', 'both')
    route = (0, 3131, 'gold', 'route')
    other = (1, 1151, 'gold', 'route')

    def setUp(self):
        self.lights, self.owner, self.layout = harness.RecommendationTest().released_light_harness()
        self.enterContext(patch('choice_glow_hud.animations_enabled', return_value=True))
        self.clock = self.enterContext(patch('choice_glow_hud.time.monotonic', return_value=10.))
        sample = (object(), 2, 3)
        self.entry = self.enterContext(patch('choice_glow_hud.square.render', return_value=sample))
        self.enterContext(patch('choice_glow_hud.square.render_tail', return_value=sample))
        self.enterContext(patch('choice_glow_hud.square.render_tail_cycle', return_value=(sample,) * 5))
        self.audio = self.enterContext(patch.object(self.lights.audio, 'play'))

    def present(self, *items, hand=1, follow=0, ready=True, batch=1, mode='full',
                frames=40, interactive=True, allow_entry=True):
        key = ('game', 0, 4, batch, 1, 10, 'augment', 3, follow, mode)
        rows = [dict(id=3131, tier='gold'), dict(id=1151, tier='gold'), {}]
        for _ in range(frames):
            self.clock.return_value += PRESENT_FRAME_SECONDS
            self.lights.show(self.owner, self.layout, items, (hand, follow), rows,
                             interactive, style=DEFAULT_STYLE, offer_key=key, effect_mode=mode,
                             route_ready=ready, allow_entry=allow_entry)

    def sounds(self):
        return [call.args[0].name for call in self.audio.call_args_list]

    def test_revision_only_does_not_repeat_an_unchanged_core_or_double(self):
        self.present(self.both, self.other)
        calls = self.entry.call_count
        for revision in (1, 2):
            self.lights.hide()
            self.present(self.both, self.other, follow=revision)
        self.assertEqual(self.entry.call_count, calls)
        self.assertEqual(self.sounds(), ['skill.wav', 'acquire.wav'])

    def test_follow_still_admits_a_new_core_and_a_new_offer_rearms(self):
        self.present(self.both)
        self.present(self.both, self.other, follow=1)
        self.assertEqual(self.sounds(), ['skill.wav', 'acquire.wav'])
        self.present(self.both, hand=2, follow=1, batch=2)
        self.assertEqual(self.sounds(), ['skill.wav', 'acquire.wav', 'skill.wav'])

    def test_late_live_match_upgrades_only_the_initial_winner_once(self):
        self.present(self.win, ready=False)
        self.present(self.both)
        self.assertEqual(self.sounds(), ['stage.wav', 'skill.wav'])
        calls = self.entry.call_count
        for _ in range(2):
            self.present(self.win, ready=False)
            self.present(self.both)
        self.lights.hide()
        self.present(self.both, hand=2)
        self.assertEqual(self.entry.call_count, calls)
        self.assertEqual(self.sounds(), ['stage.wav', 'skill.wav'])

    def test_expiry_during_a_reroll_does_not_rearm_an_accepted_double(self):
        self.present(self.both)
        self.lights.hide()
        self.present(self.win, hand=2, ready=False)
        self.present(self.both, hand=2)
        self.assertEqual(self.sounds(), ['skill.wav'])

    def test_stats_backfill_and_later_state_expiry_are_not_initial_evidence(self):
        self.present(self.route)
        self.present(self.both)
        self.present(self.win, ready=False)
        self.present(self.both)
        self.assertEqual(self.sounds(), ['acquire.wav'])

    def test_revision_only_cannot_turn_later_statistics_into_a_new_entry(self):
        self.present(self.route)
        self.present(self.route, follow=1)
        self.present(self.both, follow=1)
        self.assertEqual(self.sounds(), ['acquire.wav'])

    def test_expired_guide_does_not_forget_a_still_observed_route_card(self):
        self.present(self.route)
        self.present(ready=False)
        self.present(self.route, follow=1)
        self.assertEqual(self.sounds(), ['acquire.wav'])

    def test_wrong_slot_or_id_or_tier_never_inherits_the_pending_winner(self):
        for hand, card in enumerate(((1, 3131, 'gold', 'both'), (0, 1151, 'gold', 'both'),
                                     (0, 3131, 'silver', 'both')), 1):
            self.present(self.win, hand=hand, batch=hand, ready=False)
            self.present(card, hand=hand, batch=hand)
            self.present(self.both, hand=hand, batch=hand)
        self.assertEqual(self.sounds(), ['stage.wav'] * 3)

    def test_focus_loss_unconfirmed_rim_and_missing_evidence_cannot_upgrade(self):
        for hand, opts in enumerate((dict(interactive=False), dict(allow_entry=False), dict(ready=None)), 1):
            self.present(self.win, hand=hand, batch=hand, ready=False)
            self.present(self.both, hand=hand, batch=hand, **opts)
            self.present(self.both, hand=hand, batch=hand)
        self.assertEqual(self.sounds(), ['stage.wav'] * 3)

    def test_static_and_disabled_effects_do_not_play_a_second_cue(self):
        for hand, mode in enumerate(('static', 'off'), 1):
            self.present(self.win, hand=hand, ready=False, mode=mode)
            self.present(self.both, hand=hand, mode=mode)
        self.assertEqual(self.sounds(), ['stage.wav'] * 2)
        self.entry.assert_not_called()
