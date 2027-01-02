"""Offline regression coverage for the playbook opened by the wave key or badge."""
import ctypes
import unittest
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.extend([str(Path(__file__).resolve().parent/'src')])
from PIL import Image
import game_playbook
import panel_tactical
import playbook_manual as manual
import playbook_overlay as overlay
from route_progress import Progress
from test_manual_layout_client import route, META
from layer_pixels import premultiplied_bgra, write_layer


class ManualViewport(unittest.TestCase):
    def test_sizing_by_actual_game_area(self):
        for w,h,expected in ((3840,2160,2880),(2560,1440,1920),(1920,1080,1440),
                             (1280,720,960),(1024,576,768),(1024,768,911),
                             (1280,1024,1139),(3440,1440,1920),(800,600,712)):
            _,x,y,width,height,_=overlay.frame_for('book',(w,h))
            self.assertEqual(width,expected)
            self.assertLessEqual(abs(w-2*x-width),1)
            self.assertLessEqual(abs(h-2*y-height),2)
            self.assertLessEqual(width,w*.89+.5)

    def test_sections_start_clear(self):
        for c in (panel_tactical.Canvas(90,60,1,frame=False),game_playbook._Section(90,60,1)):
            self.assertEqual(c.image.mode,'RGBA')
            self.assertIsNone(c.image.getbbox())
        self.assertIsNotNone(panel_tactical.Canvas(90,60,1).image.getbbox())

    @patch.object(manual,'hero_stats',return_value=dict(wr=.5,games=8000))
    @patch.object(manual,'route_snapshot',return_value=dict(meta=META,ha={}))
    def test_full_page_hotspots(self,*_):
        for size in ((1280,720),(1024,768),(1920,1080),(3840,2160)):
            _,x,y,width,height,_=overlay.frame_for('book',size)
            img,b=manual.render_manual(Progress([route(False),route(True)]),1,width,height,held=True)
            self.assertEqual(img.width,width)
            self.assertLessEqual(img.height,height)
            self.assertTrue(img.info.get('playbook_manual'))
            self.assertIn('route-1',b)
            for l,t,r,d in list(b.values())+b.tips:
                self.assertTrue(0<=l<r<=img.width and 0<=t<d<=img.height,(size,(l,t,r,d)))

    def test_bgra_exact_across_strip_edges(self):
        for color in (None,(0,0,0,0),(200,140,80,0),(31,60,220,128),(220,13,4,255)):
            im=Image.new('RGBA',(512,530))
            if color:
                im.paste((220,65,37,255),(1,10,511,512))
                for y in (0,255,256,511,512):
                    im.putpixel((235,y),color)
            im.info['playbook_manual']=True
            for decorative in (False,True):
                expected=(im.convert('RGBa').tobytes('raw','BGRa') if decorative else premultiplied_bgra(im))
                buf=ctypes.create_string_buffer(b'#'*(len(expected)+2),len(expected)+2)
                write_layer(ctypes.c_void_p(ctypes.addressof(buf)+1),im,decorative)
                self.assertTrue(buf.raw==b'#'+expected+b'#',(color,decorative))
