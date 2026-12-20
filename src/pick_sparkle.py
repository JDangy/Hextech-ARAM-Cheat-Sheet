"""Small, independent glints on already-starred pick-banner runes."""
from functools import lru_cache
from math import ceil, cos, exp, pi, sin
import zlib

import numpy as np
from PIL import Image

from layer_pixels import premultiplied_bgra


_TINT = {'gold': (255, 197, 106), 'prismatic': (203, 173, 255),
         'silver': (181, 215, 255)}


@lru_cache(maxsize=1)
def _ring_layers():
    from choice_native_light import FX
    planes = zlib.decompress((FX/'linked/rune-glints.z').read_bytes())
    return tuple(Image.fromarray(plane) for plane in np.frombuffer(planes, np.uint8).reshape(6,160,160))


@lru_cache(maxsize=12)
def _shape(diameter):
    # Work in the same 22px reference radius as the slot-7 study.
    reach = ceil(diameter*.93)
    axis = (np.arange(-reach, reach, dtype=np.float32)+.5)*44/diameter
    x, y = axis[None,:], axis[:,None]
    radius = np.hypot(x,y)
    rim = np.exp(-((radius-22.1)/1.32)**2)
    haze = np.exp(-((radius-23)/6.5)**2)
    pins = tuple(np.asarray(plane.resize((2*reach,2*reach), Image.Resampling.LANCZOS),
                            dtype=np.float32)/255 for plane in _ring_layers())
    return radius, rim, haze, pins


def _glint(diameter, seconds, offset):
    radius, rim, haze, pins = _shape(diameter)
    # Let the ring gather and flare in time with the incoming light. Keep
    # the actual symbol clear, then settle into asynchronous four-point stars.
    peak = exp(-((seconds-.99)/.078)**2)+.83*exp(-((seconds-1.10)/.096)**2)
    charge = min(1.,seconds/.48)*max(0.,min(1.,(1.75-seconds)/.53))
    wave = seconds-1.10
    phase = seconds+offset
    light = (.43+.28*charge+.31*peak+.08*cos(phase*3.7))*rim
    light += (.16+.31*charge+.16*peak)*haze
    if 0 < wave < .42:
        light += .39*sin(pi*wave/.42)*np.exp(-((radius-22-wave*32)/3.7)**2)
    for j, pin in enumerate(pins):
        t = phase/(1.25+.12*j)+j*.382
        beat = .5+.5*cos(2*pi*t+.8*sin(t*2.73+j))
        light += (.08+1.05*beat**3)*pin
    return light * min(1.,max(0.,(seconds-.04)/.19))


class PickSparkle:
    def __init__(self, image, marks):
        self.marks = []
        for index, (rid,x,y,diameter,tier) in enumerate(marks):
            reach = ceil(diameter*.93)
            rect = x-reach, y-reach, x+reach, y+reach
            base = image.crop(rect)
            bgra = np.frombuffer(premultiplied_bgra(base),np.uint8).reshape(2*reach,2*reach,4)
            tint = np.array((*_TINT.get(tier,(208,222,239))[::-1],255),np.float32)/255
            # Screen blend in premultiplied space, retaining transparency.
            self.marks.append((rect,diameter,index*.382,bgra,(255-bgra)*tint))
        self.size = image.size
        self.visit = object()
        self.next_time = 0.

    def frame(self, visit, now):
        if self.visit != visit:
            self.visit, self.start, self.next_time = visit, now, now
        if now < self.next_time:
            return ()
        self.next_time = now+1/30
        patches = []
        width,height = self.size
        for (x,y,right,bottom),diameter,offset,base,gain in self.marks:
            glow = _glint(diameter,now-self.start,offset)
            pixels = np.minimum(255.,base+glow[...,None]*gain).astype(np.uint8)
            left,top = max(0,x),max(0,y)
            right,bottom = min(width,right),min(height,bottom)
            tile = pixels[top-y:bottom-y,left-x:right-x]
            # Adjacent backup rows can share a few halo pixels.
            for px,py,prior in patches:
                l,t = max(left,px),max(top,py)
                r,b = min(right,px+prior.shape[1]),min(bottom,py+prior.shape[0])
                if l<r and t<b:
                    dest = tile[t-top:b-top,l-left:r-left]
                    np.maximum(dest,prior[t-py:b-py,l-px:r-px],out=dest)
            patches.append((left,top,tile))
        return patches
