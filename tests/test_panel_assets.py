"""Opaque hidden RGB must not leak when a transparent PNG receives a shape mask."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image,ImageDraw
import panel_tactical as p

class AlphaAssets(unittest.TestCase):
    def test_every_augment_in_the_shipped_statistics_has_visible_art(self):
        stats = json.loads((Path(p.__file__).resolve().parents[1]/'data/winrate.json').read_text(encoding='utf-8'))
        for key, row in stats['augments'].items():
            with self.subTest(augment=row['name'], identifier=key):
                icon = p.icon('aug',int(key),48)
                self.assertIsNotNone(icon)
                self.assertIsNotNone(icon.getchannel('A').getbbox())

    def test_shape_mask_preserves_asset_transparency(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'aug').mkdir()
            source=Image.new('RGBA',(32,32),(255,0,255,0))
            ImageDraw.Draw(source).rectangle((10,10,21,21),fill=(200,180,110,255))
            source.save(root/'aug'/'999999.png')
            p.icon.cache_clear()
            try:
                with patch.object(p,'asset_root',return_value=root):
                    for size in (24,56,112):
                        im=p.icon('aug',999999,size)
                        self.assertEqual(im.getpixel((size//5,size//2))[3],0)
                        self.assertEqual(im.getpixel((size//2,size//2))[3],255)
                        base=Image.new('RGBA',im.size,(9,20,27,255));base.alpha_composite(im)
                        self.assertEqual(base.getpixel((size//5,size//2)),(9,20,27,255))
            finally:p.icon.cache_clear()

    def test_real_high_resolution_augment_keeps_a_transparent_canvas(self):
        im=p.icon('aug',3078,112)
        self.assertIsNotNone(im)
        alpha=im.getchannel('A')
        self.assertEqual(alpha.getextrema(),(0,255))
        self.assertGreater(sum(v==0 for v in alpha.getdata()),112*112*.4)

if __name__=='__main__':unittest.main()
