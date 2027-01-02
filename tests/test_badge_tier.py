"""Rarity is the offered card's, while the seal stays the route's."""
import unittest
from unittest.mock import patch

import numpy as np
import route_badge as rb
import route_hit_glow as fx
from test_route_badge import fixture, match


class TierBadgeTest(unittest.TestCase):
    def test_offered_tier_changes_label_but_never_primary_art(self):
        for scale in (.5, 2/3, 1):
            seals = set()
            labels = set()
            for tier in ('silver','gold','prismatic'):
                layout,rows,footer,anchor = fixture(scale)
                rows[0]['tier'] = tier
                with patch.object(rb, '_tag', wraps=rb._tag) as tag:
                    layer, (x,y) = rb.render_badges(layout,rows,{0:[match()]},footer,anchor)
                self.assertEqual(tag.call_args.args[-1],tier)
                cx,cy,d = layout['routeBadgeCenters'][0]
                bx,by = cx-x-d//2,cy-y-d//2
                seals.add(layer.crop((bx,by,bx+d,by+d)).tobytes())
                labels.add(rb._tag(*tag.call_args.args).tobytes())
            self.assertEqual(len(seals),1)
            self.assertEqual(len(labels),3)

    def test_light_geometry_is_stable_for_every_tier(self):
        for diameter in (34,54,72,107):
            for step in range(-24,26):
                frames = []
                for tier in ('silver','gold','prismatic'):
                    raw,_,_ = fx.badge_layer((107+step,'both'),diameter,tier)
                    pixels = np.frombuffer(raw.bgra,np.uint8).reshape(-1,4)
                    self.assertTrue((pixels[:,:3] <= pixels[:,3:]).all())
                    frames.append(pixels)
                for arr in frames[1:]:
                    np.testing.assert_array_equal(frames[0][:,3],arr[:,3])
                if step == -10:
                    self.assertEqual(len({a.tobytes() for a in frames}),3)
