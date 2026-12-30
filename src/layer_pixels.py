"""Premultiplied Win32 BGRA without loading a numerical runtime."""
from typing import NamedTuple


class LayerPixels(NamedTuple):
    size: tuple[int, int]
    bgra: bytes


def premultiplied_bgra(image):
    cached = getattr(image, '_premultiplied_bgra', None)
    if cached is not None:
        return cached
    rgba = image if image.mode == 'RGBA' else image.convert('RGBA')
    return rgba.convert('RGBa').tobytes('raw', 'BGRa')
