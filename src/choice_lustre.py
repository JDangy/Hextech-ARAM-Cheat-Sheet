"""Collect light at the card bevel and keep its facets reflecting independently."""

from functools import lru_cache
from math import cos, pi, sin

import numpy as np
from PIL import Image, ImageDraw

from choice_burst import _light
from choice_glow import _bank, _bevel_geometry, _nearest_point


FRAME_SECONDS = .02
STILL_FRAME = 57
LOOP_START = STILL_FRAME + 1
LOOP_FRAMES = 288
CREST_FRAME = 31
_INWARD = 70

_METAL = {
    'silver': (152,216,233), 'gold': (243,164,77), 'prismatic': (202,148,227),
}
_PEARL = {
    'silver': (226,249,255), 'gold': (255,231,181), 'prismatic': (239,218,255),
}
_GOLD = (255,203,127)
_WHITE = (255,250,243)
_THREADS = ((-.11,.18),(.09,1.059),(.35,1.063),(.83,1.061),(1.11,.79),
            (1.12,.30),(.89,.04),(-.13,.70))
# Clockwise from the top edge. A facet is a broad reflection. A glint
# is fixed on the metal while its intensity and the neighboring reflection vary.
_FACETS = ((.082,.053,.051),(.244,.061,.045),(.410,.087,.033),
           (.605,.091,.055),(.746,.066,.044),(.926,.084,.059))
_RIBBONS = ((.074,.115,.075),(.298,.118,.081),(.539,.104,.065),(.786,.146,.073))
_CROSSINGS = ((.166,.290,.02),(.513,.238,.38),(.811,.209,.71))
_GLINTS = ((.037,.115),(.124,.176),(.216,.081),(.282,.131),(.423,.209),
           (.568,.145),(.641,.184),(.735,.093),(.813,.218),(.921,.177),(.981,.081))
_REFLECTIONS = ((255,198,123),(192,159,255),(158,225,250))


def _unit(value):
    return max(0.,min(1.,value))


def _smooth(value):
    value = _unit(value)
    return value*value*(3-2*value)


@lru_cache(maxsize=3)
def _palette(tier, outward=36):
    d = np.linspace(-_INWARD,outward,(_INWARD+outward)*2+1,dtype=np.float32)[:,None,None]
    light = np.linspace(0,1,32,dtype=np.float32)[None,:,None]
    pearl = np.linspace(0,1,32,dtype=np.float32)[None,None,:]
    tail = np.clip(np.minimum(d+36,outward-d)/10,0,1)
    inner_fade = np.minimum(1,np.maximum(0,(d+_INWARD)/17))
    glass = np.exp(-.5*((d+2.3)/23)**2)*tail
    bevel = np.exp(-.5*((d+7.0)/12.6)**2)*tail
    specular = np.exp(-.5*((d+4.3)/5.7)**2)
    reflection = np.exp(-.5*((d+37.)/18.)**2)*inner_fade
    opacity = np.minimum(1, (.41*glass+.57*bevel+.22*reflection)*light+
                         (.25*glass+.71*specular+.26*reflection)*pearl)
    if outward > 36:
        spill = np.exp(-.5*((d-9)/24)**2)*tail
        opacity = np.minimum(1,opacity+.44*spill*light)
    gleam = np.minimum(1,.24*bevel*light+.92*specular*pearl)
    out = np.empty((*opacity.shape,4),dtype=np.uint8)
    for channel,(metal,hot) in enumerate(zip(_METAL[tier],_PEARL[tier])):
        base = metal+(hot-metal)*light*.76
        out[...,channel] = np.rint(base+(255-base)*gleam)
    out[...,3] = np.rint(opacity*255)
    return out.view(np.uint32).ravel()


def _route_focus(signal, rail, pad, width, height, rate_x):
    anchors = []
    if signal in ('win','both'):
        x = pad+max(.14,min(.86,rate_x))*width
        anchors.append(_nearest_point(rail,x,pad+height))
    if signal in ('route','both'):
        anchors.extend(_nearest_point(rail,pad+x*width,pad+height*.033) for x in (.029,.971))
    return anchors


def _quadratic(source, curve, end, amount):
    a = 1-amount
    return tuple(a*a*s+2*a*amount*c+amount*amount*e for s,c,e in zip(source,curve,end,strict=True))


def _arrival(layer, geometry, size, tier, anchors, progress, surge):
    pad, rail = geometry
    width,height = size
    unit = width/644
    charge = Image.new('RGBA',layer.size)
    ink = ImageDraw.Draw(charge)
    for i,(px,py) in enumerate(_THREADS):
        start = .035+.028*(i%4)
        end = .57+.013*(i%3)
        q = (progress-start)/(end-start)
        if not 0 < q < 1:
            continue
        primary = anchors[i%len(anchors)]
        at = (primary + (i%5-2)*.020)%1
        target = tuple(rail[round(at*len(rail))%len(rail)])
        source = (pad+px*width,pad+py*height)
        bend = ((source[0]+target[0])/2 + (-1 if i%2 else 1)*.13*width,
                (source[1]+target[1])/2 - .18*height)
        lead = q*(.54+.46*q)
        tail = max(0.,lead-.18-.08*(1-q))
        power = sin(pi*q)**.6
        color = _GOLD if i%3 else _METAL[tier]
        trail = [_quadratic(source,bend,target,tail+(lead-tail)*j/7) for j in range(8)]
        for j,(a,b) in enumerate(zip(trail,trail[1:])):
            front = ((j+1)/7)**1.4
            ink.line((*a,*b),fill=(*color,round(115*power*front)),width=max(1,round(14*unit)))
            ink.line((*a,*b),fill=(*_WHITE,round(245*power*front)),width=max(1,round(3.5*unit)))
        _light(layer,*trail[-1],62*unit,67*unit,color,.83*power)
        _light(layer,*trail[-1],20*unit,22*unit,_WHITE,.92*power)
    layer.alpha_composite(charge)
    if surge > .015:
        # A single pass of reflected light through the card face at impact.
        # The glow rolls upward from the rim, leaving the text visible after the crest.
        cx,cy = pad+width*.50,pad+height*(.80-.78*progress)
        _light(layer,cx,cy,width*1.12,height*.96,_METAL[tier],.70*surge)
        _light(layer,cx,cy,width*.95,height*.64,_PEARL[tier],.64*surge)
        _light(layer,cx,cy,width*.46,height*.42,_WHITE,.48*surge**2)
        _light(layer,cx,cy,width*.84,height*.10,_WHITE,.62*surge)
    for j,at in enumerate(anchors):
        if surge < .01:
            continue
        x,y = rail[round(at*len(rail))%len(rail)]
        y += -37*unit if j == 0 and y>pad+height/2 else 26*unit
        _light(layer,x,y,320*unit,196*unit,_METAL[tier],.73*surge)
        _light(layer,x,y,266*unit,24*unit,_PEARL[tier],surge)
        _light(layer,x,y,21*unit,173*unit,_WHITE,.86*surge)
        _light(layer,x,y,107*unit,85*unit,_WHITE,.92*surge)


@lru_cache(maxsize=144)
def _star(size, tint, upright):
    y,x = np.ogrid[-1:1:complex(0,size),-1:1:complex(0,size)]
    if not upright:
        x,y = y,x
    ax,ay = np.abs(x),np.abs(y)
    r2 = x*x+y*y
    radiance = np.exp(-5.1*r2)
    core = np.exp(-84*r2)
    long = np.exp(-1.95*ay-20*ax*(1+3*ay))*np.maximum(0,1-ay)**1.24
    short = np.exp(-3.07*ax-29*ay*(1+3*ax))*np.maximum(0,1-ax)**1.36
    diagonal = np.exp(-18*np.abs(x+.69*y)-19*r2)*.18
    white = np.minimum(1,core+.92*long+.83*short)
    strength = np.minimum(1,.51*radiance+.96*white+diagonal)
    out = np.empty((size,size,4),dtype=np.uint8)
    for channel,value in enumerate(tint):
        out[:,:,channel] = np.rint(value+(255-value)*white)
    out[:,:,3] = np.rint(strength*255)
    return Image.fromarray(out)


def _place_star(layer, x, y, size, tint, upright, strength):
    sprite = _star(size,tint,upright).copy()
    opacity = min(255,round(strength*255))
    sprite.putalpha(sprite.getchannel('A').point([value*opacity//255 for value in range(256)]))
    layer.alpha_composite(sprite,(round(x-size/2),round(y-size/2)))


def render(width, height, tier, signal, phase, *, hover_at=None, hover_power=1., rate_x=.50,
           finish='facets'):
    if min(width,height)<8 or signal not in ('win','route','both'):
        raise ValueError('invalid card effect bounds or recommendation')
    tier = tier if tier in _METAL else 'prismatic'
    size,pad,pixels,indices,profile,rail = _bevel_geometry(width,height,_INWARD)
    entry = _unit(phase/STILL_FRAME)
    clock = ((phase-LOOP_START)%LOOP_FRAMES/LOOP_FRAMES if phase >= LOOP_START else 0.)
    live = .21+.79*_smooth((entry-.16)/.54)
    surge = _smooth((entry-.45)/.092)*_smooth((.82-entry)/.278)
    turn = 2*pi*clock
    anchors = _route_focus(signal,rail,pad,width,height,rate_x)

    edge = np.full(len(rail), .17, dtype=np.float32)
    hot = np.full(len(rail), .038, dtype=np.float32)
    ribbons = finish == 'ribbon'
    reflections = []
    for i,(center,span,reach) in enumerate(_RIBBONS if ribbons else _FACETS):
        rhythm = turn*(1+i%2)+i*2.399963
        drift = reach*sin(rhythm)
        power = .59+.41*cos(rhythm+.92)
        edge += (.41+.64*power)*_bank(center+drift,span)
        hot += (.36+.71*power)*_bank(center+drift,span*(.65 if ribbons else .43))
    for i,(start,length,offset) in enumerate(_CROSSINGS):
        travel = (clock+offset)%1
        at = start+length*travel
        power = sin(pi*travel)**2
        edge += .89*power*_bank(at,.107 if ribbons else .071)
        hot += .98*power*_bank(at,.061 if ribbons else .034)
        if ribbons and power > .08:
            index = round(at*len(rail))%len(rail)
            direction = rail[(index+1)%len(rail)]-rail[(index-1)%len(rail)]
            reflections.append((rail[index],abs(direction[0])>abs(direction[1]),power,i))
    for at in anchors:
        wave = .5+.5*cos(2*turn+at*5)
        edge += (.45+.45*wave)*_bank(at,.091)
        hot += (.40+.32*wave)*_bank(at,.037)
    focus = None
    if hover_at is not None:
        focus = _nearest_point(rail,pad+hover_at[0]*width,pad+hover_at[1]*height)
        drift = .022*sin(turn*2)
        edge += .83*hover_power*_bank(focus+drift,.109)
        hot += .85*hover_power*_bank(focus+drift,.048)
    edge = edge*live+.74*surge
    hot = hot*live+.87*surge
    shade = (np.rint(np.minimum(edge,1)*31).astype(np.int32)<<5) | np.rint(np.minimum(hot,1)*31).astype(np.int32)
    rgba = np.zeros(size[0]*size[1],np.uint32)
    rgba[pixels] = _palette(tier)[profile | shade[indices]]
    image = Image.fromarray(rgba.view(np.uint8).reshape((size[1],size[0],4)))
    if 0 < phase < STILL_FRAME and .034 < entry < .83:
        _arrival(image,(pad,rail),(width,height),tier,anchors,entry,surge)
    for (cx,cy),horizontal,power,i in reflections:
        w,h = (width*.41,width*.116) if horizontal else (width*.116,width*.41)
        tint = _REFLECTIONS[(0,2,1)[i]] if tier == 'prismatic' else _PEARL[tier]
        _light(image,cx,cy,w,h,tint,.80*power*live)
        _light(image,cx,cy,w*.70,h*.70,_WHITE,.52*power*live)
    for i,(at,magnitude) in enumerate(_GLINTS):
        phase_offset = turn*(2+i%4)+i*2.399963
        pulse = (.5+.5*cos(phase_offset))**(2+i%4)
        if focus is None:
            near = 0.
        else:
            distance = abs((at-focus+.5)%1-.5)
            near = hover_power*_smooth(1-distance/.17)
        strength = (pulse*(.56 if ribbons else 1.14) + near*.49 + .34*surge)*live
        if strength < .065:
            continue
        cx,cy = rail[round(at*len(rail))%len(rail)]
        tint = _REFLECTIONS[i%3] if tier == 'prismatic' else _PEARL[tier]
        if not ribbons and magnitude>.17 and strength>.25:
            halo = ((strength-.25)/.75)**1.5
            _light(image,cx,cy,width*.248,width*.305,tint,.48*halo)
        _place_star(image,cx,cy,max(9,round(width*magnitude*(.76 if ribbons else 1.24))),tint,i%3!=0,strength)
    contact = _GOLD if signal == 'win' else _PEARL[tier]
    for i,at in enumerate(anchors):
        cx,cy = rail[round(at*len(rail))%len(rail)]
        wave = .5+.5*cos(3*turn+i*1.84+at*2)
        _light(image,cx,cy,width*.35,width*.10,contact,(.42+.46*wave)*live)
        _place_star(image,cx,cy,max(9,round(width*.22)),contact,True,(.32+.67*wave)*live)
    return image,pad
