"""Off-screen DIB byte comparisons, including the final short strip."""
import ctypes as ct
import unittest
from unittest.mock import Mock
from types import SimpleNamespace
from PIL import Image, ImageChops

from layer_pixels import write_layer, LayerPixels
from win_overlay import Panel


def reference(image, decorative):
    rgba = image.convert('RGBA')
    if decorative:
        return rgba.convert('RGBa').tobytes('raw','BGRa')
    r,g,b,a=rgba.split()
    return Image.merge('RGBA',tuple(ImageChops.multiply(c,a) for c in (b,g,r))+(a,)).tobytes()


class LayerWriteTest(unittest.TestCase):
    def check(self, image, expected, decorative):
        buffer=ct.create_string_buffer(b'X'*(len(expected)+32))
        ptr=ct.c_void_p(ct.addressof(buffer)+16)
        panel=SimpleNamespace(_bits=ptr,_memdc=1,_hbmp=1,_bitmap_size=image.size,
                              decorative_alpha=0 if decorative else None,_commit_bitmap=Mock())
        Panel._upload(panel,image)
        panel._commit_bitmap.assert_called_once_with(*image.size)
        self.assertTrue(buffer.raw==b'X'*16+expected+b'X'*16+b'\x00')

    def test_rgb_alpha_and_odd_pitch(self):
        for size in [(1,1),(2189,267),(2864,262),(3600,396)]:
            for mode in ('RGB','RGBA'):
                length=size[0]*size[1]*len(mode)
                raw=(bytes(range(255,-1,-1))*((length+255)//256))[:length]
                im=Image.frombytes(mode,size,raw)
                for decorative in (True,False):
                    with self.subTest(size=size,mode=mode,decorative=decorative):
                        self.check(im,reference(im,decorative),decorative)

    def test_preconverted_light_bytes_and_owned_buffer(self):
        raw=bytes(range(256))
        for source in (raw,(ct.c_ubyte*256).from_buffer_copy(raw)):
            self.check(LayerPixels((16,4),source),raw,False)
        with self.assertRaises(ValueError):
            write_layer(ct.c_void_p(),LayerPixels((16,3),raw))
