"""Continuous asymmetrical reflections on the recommended card's rim."""

from math import pi, sin

import numpy as np
from PIL import Image

from choice_glow import _bank, _bevel_geometry, _nearest_point
from choice_lustre import _INWARD, _METAL, _palette


FRAME_SECONDS = .040
STILL_FRAME = 0
LOOP_START = STILL_FRAME + 1
LOOP_FRAMES = 240
CREST_FRAME = 0

_OUTWARD = 62
_SIDES = ((.322,.144,.075),(.818,.155,.071))


def render(width, height, tier, signal, phase, *, hover_at=None, hover_power=1., rate_x=.50):
    if min(width,height)<8 or signal not in ('win','route','both'):
        raise ValueError('invalid card effect bounds or recommendation')
    tier = tier if tier in _METAL else 'prismatic'
    size,pad,pixels,indices,profile,rail = _bevel_geometry(width,height,_INWARD,_OUTWARD)
    clock = (phase-LOOP_START)%LOOP_FRAMES/LOOP_FRAMES if phase >= LOOP_START else 0.
    turn = 2*pi*clock
    edge = np.full(len(rail),.31,dtype=np.float32)
    specular = np.full(len(rail),.12,dtype=np.float32)
    for i,(at,span,shift) in enumerate(_SIDES):
        center = at+shift*sin(turn+i*2.02)
        edge += .36*_bank(at,.18) + .51*_bank(center,span)
        specular += .63*_bank(center,span*.70)
    if hover_at is not None and hover_power > 0:
        focus = _nearest_point(rail,pad+hover_at[0]*width,pad+hover_at[1]*height)
        edge += .27*hover_power*_bank(focus,.13)
        specular += .30*hover_power*_bank(focus,.071)
    edge = np.minimum(1,edge)
    specular = np.minimum(1,specular)
    shade = (np.rint(edge*31).astype(np.int32)<<5) | np.rint(specular*31).astype(np.int32)
    rgba = np.zeros(size[0]*size[1],np.uint32)
    tint = 'gold' if signal == 'win' else tier
    rgba[pixels] = _palette(tint,_OUTWARD)[profile | shade[indices]]
    return Image.fromarray(rgba.view(np.uint8).reshape((size[1],size[0],4))),pad
