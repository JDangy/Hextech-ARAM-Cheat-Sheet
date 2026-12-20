"""The full-card recommendation: gather, flash, then moving bevel and glints."""

from functools import lru_cache
from math import cos, pi, sin

import numpy as np
from PIL import Image, ImageDraw

from choice_glow import _bank, _bevel_geometry, _nearest_point


FRAME_SECONDS = .04
STILL_FRAME = 26
LOOP_START = STILL_FRAME + 1
LOOP_FRAMES = 90
CREST_FRAME = 14

_METAL = {"silver": (162, 214, 236), "gold": (255, 180, 84), "prismatic": (194, 144, 252)}
_HOT = {"silver": (207, 244, 255), "gold": (255, 227, 168), "prismatic": (244, 221, 255)}
_WHITE = (255, 251, 243)
_STREAMS = ((.03,.11), (.29,.05), (.76,.03), (.98,.26),
            (1.,.63), (.82,1.08), (.36,1.04), (.01,.74))
_RAYS = ((-.87,-.38), (-.63,-.77), (-.26,-.94), (.13,-1.),
         (.62,-.77), (.91,-.47), (1.,.19), (.74,.65), (-.84,.44))


def _contact(t, start, peak, finish):
    if t <= start or t >= finish:
        return 0.
    if t < peak:
        return ((t-start)/(peak-start)) ** 2
    return ((finish-t)/(finish-peak)) ** 2


@lru_cache(maxsize=3)
def _rim_palette(tier):
    distance = np.linspace(-36,36,145,dtype=np.float32)[:,None,None]
    light = np.linspace(0,1,32,dtype=np.float32)[None,:,None]
    peak = np.linspace(0,1,32,dtype=np.float32)[None,None,:]
    glass = np.exp(-.5*((distance-.5)/15)**2)
    lip = np.exp(-.5*((distance+1.1)/5.5)**2)
    core = np.exp(-.5*((distance+2.7)/1.85)**2)
    alpha = np.minimum(1,glass*(.025+.57*light)+lip*(.08+.43*light)+core*.76*peak)
    white = np.minimum(1,.44*lip*light+.96*core*peak)
    colors = np.empty((*alpha.shape,4),dtype=np.uint8)
    for i,(dye,gold) in enumerate(zip(_METAL[tier],(255,208,132))):
        mixed = dye+(gold-dye)*light**2*.82
        colors[...,i] = mixed+(255-mixed)*white
    colors[...,3] = np.rint(alpha*255)
    return colors.view(np.uint32).ravel()


@lru_cache(maxsize=1)
def _radial():
    y,x = np.ogrid[-1:1:129j,-1:1:129j]
    radius = x*x+y*y
    return Image.fromarray(np.rint(255*np.maximum(0,1-radius)**2*np.exp(-1.65*radius)).astype('uint8'))


@lru_cache(maxsize=42)
def _bloom(width, height, color):
    sprite = Image.new('RGBA',(width,height),color)
    sprite.putalpha(_radial().resize(sprite.size,Image.Resampling.BILINEAR))
    return sprite


def _light(layer, x, y, width, height, color, power):
    opacity = min(255, round(power*255))
    if opacity < 3:
        return
    sprite = _bloom(max(2,round(width)),max(2,round(height)),color)
    if opacity < 255:
        sprite = sprite.copy()
        sprite.putalpha(sprite.getchannel('A').point([i*opacity//255 for i in range(256)]))
    layer.alpha_composite(sprite,(round(x-sprite.width/2),round(y-sprite.height/2)))


def _ray(draw, start, end, width, color, power):
    power = min(1,max(0,power))
    if power < .03:
        return
    x,y = start
    dx,dy = end[0]-x,end[1]-y
    for i in range(5):
        a,b = i/5,(i+1)/5
        draw.line((x+dx*a,y+dy*a,x+dx*b,y+dy*b),
                  fill=(*color,round(power*255*b)),width=max(1,round(width*(.35+.65*b))))


def _arrival(layer, pad, width, height, tier, progress, x, y):
    crest = _contact(progress,.425,.54,.73)
    veil = _contact(progress,.28,.54,1.)
    unit = width/644
    ink = Image.new('RGBA',layer.size)
    draw = ImageDraw.Draw(ink)
    colors = (_METAL[tier], (255,202,122), _HOT[tier])
    for i,(px,py) in enumerate(_STREAMS):
        q = (progress-(i%3)*.036)/(.53-(i%3)*.036)
        if not 0 < q < 1:
            continue
        t = q**1.65
        ax,ay = pad+(px-.50)*1.24*width+width*.5, pad+py*height
        lead = (ax+(x-ax)*t,ay+(y-ay)*t)
        tail = (ax+(x-ax)*max(0.,t-.33),ay+(y-ay)*max(0.,t-.33))
        power = sin(pi*q)**.68
        color = colors[i%3]
        _light(layer,*lead,84*unit,84*unit,color,.80*power)
        _light(layer,*lead,26*unit,26*unit,_WHITE,power)
        _ray(draw,tail,lead,9*unit,color,.86*power)
        _ray(draw,tail,lead,2.4*unit,_WHITE,.95*power)
    for i,(dx,dy) in enumerate(_RAYS):
        reach = (.62 + .36*(i%3)/2) * (.58 + .50*progress)
        edge = (x+dx*width*.72*reach, y+dy*height*.62*reach)
        head = (x+dx*width*.075, y+dy*height*.075)
        _ray(draw,edge,head,5*unit,colors[i%3],.80*crest)
        _ray(draw,edge,head,1.6*unit,_WHITE,crest)
    if ink.getbbox():
        layer.alpha_composite(ink)

    # Compose the smooth, diffuse light at half resolution. Thin flares and
    # the moving bevel stay at the native pixel scale.
    if veil > .015:
        diffuse = Image.new('RGBA',((layer.width+1)//2,(layer.height+1)//2))
        _light(diffuse,(pad+width*.5)/2,(pad+height*.43)/2,width*.77,height*.91,_HOT[tier],.56*veil)
        _light(diffuse,x/2,y/2,width*.68,height*.76,colors[0],.70*veil)
        _light(diffuse,x/2,y/2,width*.52,height*.67,_HOT[tier],.95*crest)
        _light(diffuse,x/2,y/2,width*.10,height*.71,_HOT[tier],.93*crest)
        layer.alpha_composite(diffuse.resize(layer.size,Image.Resampling.BILINEAR))
    _light(layer,x,y,width*1.45,height*.060,_WHITE,crest)
    _light(layer,x,y,width*.52,height*.30,_WHITE,crest)


@lru_cache(maxsize=24)
def _glint(width, color):
    sprite = Image.new('RGBA',(width,width))
    center = width/2
    _light(sprite,center,center,width,width,color,.8)
    _light(sprite,center,center,width*.15,width,_WHITE,.97)
    _light(sprite,center,center,width*.75,width*.12,_WHITE,.86)
    _light(sprite,center,center,width*.30,width*.34,_WHITE,1)
    return sprite


def render(width, height, tier, signal, phase, *, hover_at=None, rate_x=.50):
    """Render one bounded RGBA overlay at the desktop HUD cadence."""
    if min(width,height)<8 or signal not in ('win','route','both'):
        raise ValueError('invalid card effect bounds or recommendation')
    tier = tier if tier in _METAL else 'prismatic'
    size,pad,pixels,indices,profile,rail = _bevel_geometry(width,height)
    progress = min(1,phase/STILL_FRAME)
    clock = (phase-LOOP_START)%LOOP_FRAMES/LOOP_FRAMES if phase >= LOOP_START else 0.
    edge = .06 + .89*_bank(.09+clock,.17) + .77*_bank(.48+clock,.105) + .73*_bank(.83-clock,.14)
    tips = .64*_bank(.12+clock,.056) + .75*_bank(.49+clock,.040) + .60*_bank(.82-clock,.059)
    if signal in ('win','both'):
        at = _nearest_point(rail,pad+max(.08,min(.92,rate_x))*width,pad+height)
        edge += .76*_bank(at,.115)
        tips += .69*_bank(at,.043)
    if signal in ('route','both'):
        for side in (.022,.978):
            at = _nearest_point(rail,pad+side*width,pad+.015*height)
            edge += .85*_bank(at,.101)
            tips += .74*_bank(at,.035)
    if hover_at is not None:
        at = _nearest_point(rail,pad+hover_at[0]*width,pad+hover_at[1]*height)
        edge += .96*_bank(at + .015*sin(2*pi*clock),.15)
        tips += .93*_bank(at,.056)
    crest = _contact(progress,.36,.54,.84)
    edge = (.26+.74*min(1,progress*2.2))*edge + .84*crest
    tips = (.16+.84*min(1,progress*1.9))*tips + 1.0*crest
    shade = (np.rint(np.minimum(edge,1)*31).astype(np.int32)<<5) | np.rint(np.minimum(tips,1)*31).astype(np.int32)
    pixels_rgba = np.zeros(size[1]*size[0],np.uint32)
    pixels_rgba[pixels] = _rim_palette(tier)[profile | shade[indices]]
    layer = Image.fromarray(pixels_rgba.view(np.uint8).reshape((size[1],size[0],4)))

    if 0 < phase < STILL_FRAME:
        cx = .5 + (.18*(rate_x-.5) if signal != 'route' else 0.)
        cy = .31 if signal == 'route' else .64 if signal == 'both' else .72
        _arrival(layer,pad,width,height,tier,progress,pad+width*cx,pad+height*cy)
    for i in range(13):
        position = (i*.618034+.071+.040*cos(2*pi*(clock+i*.37)))%1
        x,y = rail[int(position*len(rail))%len(rail)]
        # Offsets and different harmonics stagger the flashes across the rail.
        power = (.5+.5*sin(2*pi*(clock*(2+i%5)+i*.381966)))**(3+i%4)
        power *= min(1,progress*1.8)
        opacity = min(255,round(255*(power*.95+crest*.30)))
        if opacity < 19:
            continue
        sprite = _glint(max(8,round(width*(.075+.017*(i%3)))),_HOT[tier])
        if opacity < 255:
            sprite = sprite.copy()
            sprite.putalpha(sprite.getchannel('A').point([j*opacity//255 for j in range(256)]))
        layer.alpha_composite(sprite,(round(x-sprite.width/2),round(y-sprite.height/2)))
    return layer,pad
