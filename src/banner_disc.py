"""Shared vinyl portrait rim. Cache only artwork, never a champion or game capture."""
from functools import lru_cache

import numpy as np
from PIL import Image, ImageColor


@lru_cache(maxsize=8)
def platter(metal, diameter=183):
    if diameter != 183:
        return platter(metal).resize((diameter, diameter), Image.Resampling.LANCZOS)
    y,x=np.mgrid[-91:92,-91:92]
    r=np.hypot(x,y)
    t=np.arctan2(y,x)
    light=np.maximum(0,np.cos(2*(t+.9)))**9
    rim=np.array(ImageColor.getrgb(metal))
    shine=(1+np.cos(t+2.2))*.5
    val=6+7*shine+light*16+(np.cos(r*1.85)*1.7)
    rgb=np.array([10,11,20])+val[:,:,None]
    for lo,hi,c in [(84,86,.62),(81,82,.16),(73,74,.09),(67,68,.13),(63,64,.25),(61,62,.54)]:
        rgb=np.where(((r>=lo)&(r<hi))[:,:,None],rim*c*(.6+shine*.65)[:,:,None],rgb)
    a=np.clip(86.5-r,0,1)
    return Image.fromarray(np.dstack((rgb,255*a)).clip(0,255).astype('uint8'))
