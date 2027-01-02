"""Premultiplied Win32 BGRA without loading a numerical runtime."""
import ctypes
from PIL import Image, ImageChops
from typing import NamedTuple


class LayerPixels(NamedTuple):
    size: tuple[int, int]
    bgra: bytes


class InsetLayer(NamedTuple):
    """Lossless inset. Rebuild transparency in the existing full-size upload DIB."""
    size: tuple[int, int]
    xy: tuple[int, int]
    pixels: object

    def _restore(self, target=None):
        import cv2
        x,y=self.xy
        w,h=self.size
        rows,cols=self.pixels.shape[:2]
        return cv2.copyMakeBorder(self.pixels,y,h-y-rows,x,w-x-cols,
                                  cv2.BORDER_CONSTANT | cv2.BORDER_ISOLATED,
                                  dst=target,value=(0,0,0,0))

    @property
    def bgra(self):
        return self._restore().tobytes()

    def write(self, bits):
        import numpy as np
        w,h=self.size
        if (self.pixels.dtype != np.uint8 or self.pixels.ndim != 3
                or self.pixels.shape[2]!=4 or min(self.xy)<0
                or self.xy[0]+self.pixels.shape[1]>w or self.xy[1]+self.pixels.shape[0]>h):
            raise ValueError('Invalid inset layer')
        address = bits.value if isinstance(bits,ctypes.c_void_p) else bits
        if not address:
            raise ValueError('Missing layer destination')
        buf=(ctypes.c_ubyte*(w*h*4)).from_address(address)
        dst=np.frombuffer(buf,dtype=np.uint8).reshape(h,w,4)
        image=self._restore(dst)
        if image.ctypes.data!=address:
            np.copyto(dst,image,casting='no')


def premultiplied_bgra(image):
    cached = getattr(image, '_premultiplied_bgra', None)
    if cached is not None:
        return cached
    r,g,b,a=(image if image.mode=='RGBA' else image.convert('RGBA')).split()
    return Image.merge('RGBA', (ImageChops.multiply(b,a),ImageChops.multiply(g,a),
                                ImageChops.multiply(r,a),a)).tobytes()


def _opaque_manual(strip):
    # A rectangular manual can have a transparent one-pixel outside edge
    # after DPI rounding. Check the actual alpha before skipping multiplies.
    # Include hidden RGB in the bounds so a colored transparent pixel
    # always takes the standard premultiplied path.
    box=strip.getbbox(alpha_only=False)
    if not box:
        return bytes(strip.width*strip.height*4)
    alpha=strip.getchannel('A')
    if box!=(0,0,strip.width,strip.height):
        alpha=alpha.crop(box)
    if alpha.getextrema()[0]==255:
        return strip.tobytes('raw','BGRA')
    return premultiplied_bgra(strip)


def write_layer(bits, image, decorative=False):
    """Fill a top-down 32-bit DIB. The caller commits once after the last strip."""
    w,h=image.size
    if isinstance(image, InsetLayer):
        return image.write(bits)
    if isinstance(image, LayerPixels):
        if len(image.bgra)!=w*h*4:
            raise ValueError('Unexpected layer byte count')
        ctypes.memmove(bits, image.bgra, len(image.bgra))
        return
    cached = getattr(image, '_premultiplied_bgra', None)
    if cached is not None and len(cached) == w * h * 4:
        ctypes.memmove(bits, cached, len(cached))
        return

    # Avoid holding a full-size copy of the four input planes, the multiplied
    # planes and a packed copy at once on wide banners and 4K loading screens.
    # Preserve the distinct alpha rounding of the two established renderers.
    manual=not decorative and image.mode=='RGBA' and image.info.get('playbook_manual')
    step=max(1,131072//w)
    for y in range(0,h,step):
        strip=image if h<=step else image.crop((0,y,w,min(h,y+step)))
        if decorative:
            rgba=strip if strip.mode=='RGBA' else strip.convert('RGBA')
            data=rgba.convert('RGBa').tobytes('raw','BGRa')
        elif manual:
            data=_opaque_manual(strip)
        else:
            data=premultiplied_bgra(strip)
        ctypes.memmove(bits.value+y*w*4,data,len(data))
        del data
