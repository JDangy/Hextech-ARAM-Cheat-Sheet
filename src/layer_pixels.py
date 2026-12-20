"""Premultiplied Win32 BGRA without loading a numerical runtime."""
from PIL import Image, ImageChops
from typing import NamedTuple


class LayerPixels(NamedTuple):
    size: tuple[int, int]
    bgra: bytes

def premultiplied_bgra(image):
    r,g,b,a=image.convert('RGBA').split()
    return Image.merge('RGBA', (ImageChops.multiply(b,a),ImageChops.multiply(g,a),
                                ImageChops.multiply(r,a),a)).tobytes()
