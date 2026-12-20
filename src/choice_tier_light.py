"""Draw the assistant's recommendation light at distinct 60 Hz positions."""
from functools import lru_cache
from math import exp, pi, sin
from typing import NamedTuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from card_presets import RANK_CENTER_Y
from choice_burst import _light
from choice_glow import _bank, _bevel_geometry


FPS = 60
FRAME_SECONDS = 1 / FPS
WIDTH, HEIGHT, PAD = 232, 386, 24
TILE = (WIDTH + 2*PAD, HEIGHT + 2*PAD)


class LightStyle(NamedTuple):
    colors: tuple
    hot: tuple[int, int, int]
    edge_width: float
    trail_width: float
    origins: tuple


STYLES = {
    'silver': LightStyle(((144,202,230),(191,223,236)), (240,251,255), 7.2, 1.,
                         ((.12,.15),(.83,.10),(.95,.74),(.07,.80))),
    'gold': LightStyle(((246,174,87),(255,216,146)), (255,249,225), 9.8, 1.45,
                       ((.06,.23),(.94,.23),(.12,.72),(.88,.72),(.33,.93),(.67,.93))),
    'prismatic': LightStyle(((145,217,244),(197,171,248),(244,190,230)), (253,247,255), 11.2, 1.3,
                            ((.22,.08),(.83,.08),(.91,.28),(.96,.69),(.73,.94),(.29,.89),(.04,.70),(.10,.30))),
}

# The recommendation determines the timing and intensity. Card tier determines
# the material, launch positions and shape of the reflected light.
CONTACT = {'both': 1.08, 'win': 1.08, 'route': .365}
_STRENGTH = {'both': 1., 'win': .79, 'route': .59}
_SETTLE = {'both': 1.28, 'win': 1.05, 'route': .70}


def duration(signal):
    return round((CONTACT[signal]+_SETTLE[signal])*FPS)+1


@lru_cache(maxsize=len(STYLES))
def _rim_table(tier):
    style = STYLES[tier]
    distance = np.linspace(-70,50,241, dtype=np.float32)[:,None,None]
    strength = np.linspace(0,1,32,dtype=np.float32)[None,:,None]
    glint = np.linspace(0,1,32,dtype=np.float32)[None,None,:]
    broad = np.exp(-.5*((distance-1.5)/(style.edge_width*1.8))**2)
    bevel = np.exp(-.5*((distance+3)/style.edge_width)**2)
    crest = np.exp(-.5*((distance+3.8)/2.35)**2)
    alpha = np.minimum(1, (.23*broad+.55*bevel)*strength+(.18*bevel+.82*crest)*glint)
    white = np.minimum(1,.30*bevel*strength+.95*crest*glint)
    families=[]
    for i, rgb in enumerate(style.colors):
        next_rgb = style.colors[(i+1)%len(style.colors)]
        for amount in (0.,.25,.50,.75):
            families.append(tuple(a+(b-a)*amount for a,b in zip(rgb,next_rgb)))
    tables=[]
    for rgb in families:
        pixels = np.empty((*alpha.shape,4),dtype=np.uint8)
        tint = np.array(rgb,dtype=np.float32)
        hot = np.array(style.hot,dtype=np.float32)
        pixels[...,:3] = np.rint(tint+(hot-tint)*white[...,None])
        pixels[...,3] = np.rint(alpha*255)
        tables.append(pixels.view(np.uint32).ravel())
    return np.stack(tables)


def _pulse(time, center, width):
    return exp(-.5*((time-center)/width)**2)


def _rim(tier, time, contact, strength, impact, wash):
    size,pad,pixels,path,profile,_ = _bevel_geometry(WIDTH,HEIGHT,70,50)
    bands = np.full(1024,.19+.20*strength+wash*.31,dtype=np.float32)
    peaks = np.full(1024,.05+impact*.48,dtype=np.float32)
    motion = min(1.,time/contact)
    shine = min(1.,time/.30)*max(0.,1-max(0.,time-contact)/.62)
    for corner, distance, span in ((.12,.23,.10),(.47,.14,.13),(.71,.26,.10),(.88,.18,.08)):
        center = (corner+distance*(1-motion)**2)%1
        bands += (.17+.33*shine)*_bank(center,span)
        peaks += (.18+.45*shine)*_bank(center,span*.38)
    tone = np.rint(np.minimum(1,bands)*31).astype(np.int32) << 5
    core = np.rint(np.minimum(1,peaks)*31).astype(np.int32)
    families = _rim_table(tier)
    material = ((path+145)*len(families)//1024)%len(families)
    layer = np.zeros(size[0]*size[1],np.uint32)
    layer[pixels] = families[material,profile | tone[path] | core[path]]
    return Image.fromarray(layer.view(np.uint8).reshape(size[1],size[0],4)),pad


def _curve(source, bend, focus, phase):
    rest = 1-phase
    return (rest*rest*source[0]+2*rest*phase*bend[0]+phase*phase*focus[0],
            rest*rest*source[1]+2*rest*phase*bend[1]+phase*phase*focus[1])


def _trails(layer, pad, style, time, contact, focus, strength, signal):
    masks = [Image.new('L',layer.size) for color in style.colors]
    soft = [ImageDraw.Draw(mask) for mask in masks]
    light = Image.new('RGBA',layer.size)
    sharp = ImageDraw.Draw(light)
    origins = style.origins if signal!='route' else style.origins[::2]
    for i, (x,y) in enumerate(origins):
        start = (.03+.055*(i%5))*contact
        arrival = contact*(.98-.019*(i%4))
        progress = (time-start)/(arrival-start)
        if not 0 < progress < 1:
            continue
        start_point = (pad+x*WIDTH,pad+y*HEIGHT)
        side = -1 if x<.5 else 1
        bend = ((start_point[0]+focus[0])/2+side*WIDTH*.12,
                (start_point[1]+focus[1])/2+(y-.45)*HEIGHT*.22)
        head = progress**1.9
        tail = max(0.,head-(.22+progress*.08))
        points = [_curve(start_point,bend,focus,tail+(head-tail)*j/8) for j in range(9)]
        material = i%len(style.colors)
        gain = strength*sin(pi*progress)**.52
        for j, (a,b) in enumerate(zip(points,points[1:]),1):
            weight = (j/8)**1.6
            soft[material].line((*a,*b),round(164*gain*weight),width=max(1,round(3.9*style.trail_width)))
            sharp.line((*a,*b),(*style.hot,round(200*gain*weight)),width=max(1,round(style.trail_width)))
        x,y = points[-1]
        _light(light,x,y,11*style.trail_width,14*style.trail_width,style.hot,gain*.78)
    for tint,mask in zip(style.colors,masks):
        if mask.getbbox():
            ink = Image.new('RGBA',layer.size,tint)
            ink.putalpha(mask.filter(ImageFilter.GaussianBlur(2.2*style.trail_width)))
            layer.alpha_composite(ink)
    layer.alpha_composite(light)


def render(tier, signal, index):
    """Render a transparent 280 × 434 light frame with no card image or text."""
    style = STYLES[tier]
    contact = CONTACT[signal]
    strength = _STRENGTH[signal]
    time = min(index,duration(signal)-1)*FRAME_SECONDS
    impact = strength*_pulse(time,contact,.075 if signal=='route' else .114)
    wash = strength*_pulse(time,contact+.085,.21)
    layer,pad = _rim(tier,time,contact,strength,impact,wash)
    focus = (pad+WIDTH/2,pad+HEIGHT*RANK_CENTER_Y)
    _trails(layer,pad,style,time,contact,focus,strength,signal)
    fx,fy = focus
    scale = .82+style.trail_width*.24
    _light(layer,fx,fy,100*scale,86*scale,style.colors[0],.39*wash)
    _light(layer,fx,fy,58*scale,48*scale,style.colors[-1],.67*impact)
    _light(layer,fx,fy,52*scale,5*scale,style.hot,.90*impact)
    _light(layer,fx,fy,5*scale,47*scale,style.hot,.74*impact)
    _light(layer,fx,fy,16*scale,16*scale,style.hot,impact)
    # Align this compositor's rim padding with the independent card surface.
    if pad != PAD:
        offset=pad-PAD
        layer=layer.crop((offset,offset,offset+TILE[0],offset+TILE[1]))
    return layer
