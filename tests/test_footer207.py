"""Never turn a single bright pixel into a full-width paragraph."""
import unittest
from unittest.mock import patch
from PIL import Image
import numpy as np
import choice_layout as layout


class Footer207(unittest.TestCase):
    def test_complete_neighbourhood_across_both_crop_edges(self):
        mask = np.zeros((190,644), dtype=np.uint8)
        x, right = round(644*.42), round(644*.58)
        for dx, dy in [(0,0), (-1,0), (-1,1), (0,1), (1,-1), (1,0), (14,0), (0,-12)]:
            mask[:] = 0
            mask[179,x] = mask[179+dy,x+dx] = 1
            center = mask[:180,x:right]
            rows = np.flatnonzero(center.any(axis=1))
            self.assertEqual(layout._isolated_footer_pixel(mask,center,rows,65,4),
                             dx == dy == 0, (dx,dy))

    @staticmethod
    def render(wide, points):
        # Same fixed ink height on both bands, spaced to keep one point in a
        # transparent margin. For the collision case extend ink to the bottom.
        def art(row, style, size, rank, width, pixels, *args, **opts):
            frame = Image.new('RGBA',(width,pixels))
            frame.paste((255,255,255,255),(width//2-20,0,width//2+20,pixels if wide else pixels-17))
            return frame
        rects = [(655*i,0,644,1058) for i in range(3)]
        sheet = Image.new('RGB',(1960,1058))
        original = layout.place_footers(rects,sheet.size,[180]*3)['bands']
        for dx,dy in points:
            sheet.putpixel((655+322+dx,original[1][3]-1+dy),(0,0,71))
        initial = layout.place_footers(rects,sheet.size,[None]*3)
        with patch.object(layout, '_live_art', art):
            measured = layout.fit_live_footers(sheet,initial,[dict(id=i,measured=False) for i in (1,2,3)],'signOnly')
        return original,measured

    def test_isolated_spark_must_not_force_a_compact_footer(self):
        # A single point near the middle of the card is inside the 16%
        # body sampler but 26px outside the actual ink. Both sizes can fit.
        original, result = self.render(False, [(46,-60)])
        self.assertEqual(result['footerHeights'], [180,180,180])
        self.assertEqual(result['bands'], original)
        # Real neighbouring pixels must still act as a text line.
        _, guarded = self.render(False, [(46,-60),(45,-60)])
        self.assertNotEqual(guarded['footerHeights'][1],180)
        self.assertEqual(guarded['bands'][::2],original[::2])

    def test_restore_only_absent_slot_at_original_position(self):
        original, result = self.render(False, [(0,0)])
        self.assertEqual(result['bands'],original)
        self.assertEqual(result['footerHeights'],[180]*3)
        self.assertFalse(result['needsFooterProbe'])

    def test_collision_real_line_or_second_dot_stays_blocked(self):
        for wide,points in [(True,[(0,0)]),(False,[(0,0),(1,0)]),
                            (False,[(0,0),(0,1)]),(False,[(0,0),(38,0)]),
                            (False,[(x,0) for x in range(-80,80)])]:
            original, result = self.render(wide,points)
            self.assertEqual(result['bands'],[original[0],None,original[2]])
            self.assertEqual(result['footerHeights'],[180,None,180])
            self.assertTrue(result['needsFooterProbe'])
