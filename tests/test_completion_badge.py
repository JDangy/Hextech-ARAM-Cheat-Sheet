"""Confirmation only changes the existing rune disc for one short pulse."""
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

sys.path.append(str(Path(__file__).resolve().parent/'src'))
from game_status_badge import GameStatusBadge, _entry_image
from overlay_policy import DisplayPolicy
from route_progress import Progress


class CompletionBadgeTest(unittest.TestCase):
    def setUp(self):
        self.policy = DisplayPolicy()
        self.policy.update_state(dict(state='in_game',gameMode='KIWI',heroId=119),1)
        self.target = (42,(0,0,1920,1080),'game')
        self.badge = GameStatusBadge()
        self.badge.set_route(('测试',3132))
        self.score, self.entry = [MagicMock(visible=True,backgrounded=False,desired=True) for _ in range(2)]
        self.enterContext(patch('win_overlay.Panel',side_effect=[self.score,self.entry]))
        _entry_image.cache_clear()
        self.addCleanup(_entry_image.cache_clear)
        self.enterContext(patch('panel_tactical.icon',return_value=Image.new('RGBA',(144,144),'#263236')))
        self.animation = self.enterContext(patch('choice_glow_hud.animations_enabled',return_value=True))
        self.route = dict(id='case',runes=[dict(id=3132)],backup=[dict(id=3018)],
                          completionAll=[[dict(runeId=3132)],[dict(runeId=3018,skill='R')]])
        self.progress = Progress([self.route])
        self.full = {'held':[dict(runeId=3132,evidence='confirmed'),
                             dict(runeId=3018,skill='R',evidence='confirmed')]}

    def update(self,now,allowed=True,focused=True):
        self.badge.update(self.target,self.policy,now,allowed,focused=focused,progress=self.progress)

    def test_pulse_once_with_stable_anchor_and_no_new_hit_area(self):
        self.update(1.0)
        original = self.entry.show_image.call_args
        before = original.args[0]
        anchor = self.entry.inline_anchor
        self.progress.feed(self.full)
        self.update(1.1)
        self.update(1.38)
        peak = self.entry.show_image.call_args
        after = peak.args[0]
        self.assertEqual(peak.kwargs,original.kwargs)
        self.assertEqual(peak.kwargs['hotspots'],{'open-book':(2,2,40,40)})
        self.assertEqual(anchor,self.entry.inline_anchor)
        self.assertEqual(before.size,after.size)
        self.assertEqual(before.getchannel('A').tobytes(),after.getchannel('A').tobytes())
        self.assertEqual(before.getpixel((21,21)),after.getpixel((21,21)))
        self.assertNotEqual(before.tobytes(),after.tobytes())
        self.update(1.39)
        self.assertEqual(self.entry.show_image.call_count,3)
        self.update(1.9)
        self.assertIs(self.entry.show_image.call_args.args[0],before)
        self.progress.feed(self.full)
        self.update(2.2)
        self.assertEqual(self.entry.show_image.call_count,4)
        self.assertEqual(self.score.show_image.call_count,1)
        self.assertEqual(self.progress.completed,{'case'})

    def test_wait_for_close_focus_and_enabled_live_game_before_consuming(self):
        self.progress.feed(self.full)
        with patch.object(self.progress,'take_completion',wraps=self.progress.take_completion) as take:
            self.update(1.1,allowed=False)
            self.update(1.2,focused=False)
            self.policy.suppressed = True
            self.update(1.3)
            self.policy.suppressed = False
            self.policy.window = 'OPEN'
            self.policy.window_at = 1.4
            self.update(1.4)
            self.policy.choice_kind = 'stat_shard'
            self.update(1.5)
            self.policy.window = 'NONE'
            self.policy.pick = {'offerId':'abc'}
            self.update(1.6)
            take.assert_not_called()
            self.policy.pick = None
            self.update(1.7)
            take.assert_called_once_with()
            self.update(1.8,focused=False)
            self.assertIsNone(self.badge._completion)
            self.update(2.0)
            self.assertIsNone(self.badge._completion)

    def test_no_evidence_wrong_skill_or_no_rule_never_lights(self):
        self.update(1.0)
        self.progress.feed(dict(held=[dict(runeId=3132,evidence='candidate')]))
        self.update(1.1)
        self.progress.feed(dict(confirmedAugmentIds=[3132,3018]))
        self.update(1.2)
        self.progress.feed(dict(held=[self.full['held'][0],dict(self.full['held'][1],skill='E')]))
        self.update(1.3)
        del self.route['completionAll']
        self.progress.feed(self.full)
        self.update(1.4)
        self.assertFalse(self.progress.completed)
        self.assertEqual(self.entry.show_image.call_count,1)
        self.animation.assert_not_called()

    def test_system_motion_preference_disables_glow(self):
        self.animation.return_value = False
        self.update(1.0)
        self.progress.feed(self.full)
        self.update(1.1)
        self.update(1.4)
        self.assertIsNone(self.badge._completion)
        self.assertEqual(self.entry.show_image.call_count,1)


if __name__ == '__main__':
    unittest.main()
