"""Present native HUD acquisition passes on a transparent Windows surface."""
from functools import lru_cache
from math import cos, exp, pi
from pathlib import Path
import json
import struct
import zlib

import numpy as np
from PIL import Image, ImageFilter
from layer_pixels import LayerPixels

from card_presets import RANK_CENTER_Y, rank_06
from choice_flare import STILL_FRAME, render as render_edge
from choice_tier_light import (FRAME_SECONDS as PRESENT_FRAME_SECONDS, STYLES,
                              duration as tier_duration, render as render_tier_light)

HERE = Path(__file__).resolve().parent
FX = HERE.parent.parent / 'resources' / 'desktop' / 'choice-fx'
if not FX.is_dir():
    FX = HERE.parent / 'desktop-resources' / 'choice-fx'
FRAME_SECONDS = .050
IDLE_FRAMES = 30
IDLE_FRAME_SECONDS = 1/15
PRESENT_IDLE_SECONDS = IDLE_FRAME_SECONDS / 4
IDLE_STYLES = {'sweep': '金白扫光', 'double': '双道掠光', 'pulse': '整字柔闪'}
WIDTH, HEIGHT, PAD = 232, 386, 24
TILE = (WIDTH + 2*PAD, HEIGHT + 2*PAD)
# Time of impact, pulse width and numerator ink for each native motion.
CONTACT = {
    'both': (1.08, .22, (255, 254, 245)),
    'win': (1.08, .17, (255, 251, 229)),
    'route': (.365, .095, (255, 247, 219)),
}


@lru_cache(maxsize=3)
def duration(signal):
    return int((FX/signal/'frames.txt').read_text('ascii'))


@lru_cache(maxsize=4)
def _sheet(signal, index):
    with Image.open(FX/signal/f'{index:02}.png') as source:
        return source.convert('RGBA')


@lru_cache(maxsize=12)
def _rank_ink(width, rank, total):
    row = {'ranked':True, 'measured':True, 'rank':rank, 'total':total}
    mask = rank_06(row,numerator_only=True).getchannel('A')
    ink = mask.resize((width,max(1,round(mask.height * width/mask.width))),Image.Resampling.LANCZOS)
    radius = max(1,round(.005*width))
    return ink, ink.filter(ImageFilter.MaxFilter(2*radius+1))


@lru_cache(maxsize=16)
def _idle_shape(width, rank):
    mask,_ = _rank_ink(width,*rank)
    left,top,right,bottom = mask.getbbox()
    margin=max(4,round(width*.014))
    bounds = (left-margin,top-margin,right+margin,bottom+margin)
    strokes = mask.crop(bounds)
    yy,xx = np.indices((strokes.height,strokes.width),dtype='float32')
    diagonal = ((.67*(xx-margin)/max(1,right-left-1))
                + .33*(1-(yy-margin)/max(1,bottom-top-1)))
    ink=np.asarray(strokes,dtype='float32')/255
    halo=np.asarray(strokes.filter(ImageFilter.GaussianBlur(max(1.2,width*.006))),dtype='float32')/255
    return ink,halo,diagonal,bounds[:2],mask.height


@lru_cache(maxsize=16)
def _impact_shape(width,rank):
    mask,keyline=_rank_ink(width,*rank)
    bounds=keyline.getbbox()
    digits=mask.crop(bounds)
    ink=np.asarray(digits,dtype='float32')/255
    yy,xx=np.indices(ink.shape,dtype='float32')
    # The typographic center of "17" can fall in an empty gap. Register its
    # highest-energy point to the nearest solid pixel of the actual ink.
    cx,cy=np.average(xx,weights=ink),np.average(yy,weights=ink)
    distance=(xx-cx)**2+(yy-cy)**2
    iy,ix=np.unravel_index(np.argmin(np.where(ink>.75,distance,np.inf)),ink.shape)
    spot=np.exp(-.5*((xx-ix)**2+(yy-iy)**2)/max(1.6,width*.013)**2)
    return digits,keyline.crop(bounds),spot,bounds[:2],mask.height


def render_idle_digit(width, height, signal, phase, rank, style='sweep', *, tier=None):
    """Return only the numerator's tiny DIB and its position within the card."""
    ink, halo, diagonal, (left,top), line_height = _idle_shape(width,rank)
    progress = (phase%IDLE_FRAMES)/IDLE_FRAMES
    head = -.35+1.75*min(1.,progress/.88)**1.75
    breath = .5-.5*cos(2*pi*progress)
    flash = exp(-.5*((progress-.76)/.055)**2)
    if style == 'double':
        first = np.exp(-.5*((diagonal-head)/.105)**2)
        second = np.exp(-.5*((diagonal-head+.30)/.13)**2)
        light = first + .75*second + .22*flash
        bloom = .40
    elif style == 'pulse':
        light = .27*breath + .88*exp(-.5*((progress-.58)/.095)**2)
        light = np.full_like(diagonal, light)
        bloom = .86
    else:
        light = np.exp(-.5*((diagonal-head)/.17)**2) + .65*flash
        bloom = .60
    strength = {'both':1.,'win':.93,'route':.85}[signal]
    energy = np.minimum(1,strength*light)
    base = np.array([239,214,160],dtype='float32')
    material = STYLES.get(tier)
    white = np.array(material.hot if material else (255,255,248),dtype='float32')
    tint = np.array(material.colors[-1] if material else (255,238,194),dtype='float32')
    fill = base+energy[:,:,None]*(white-base)
    glow = np.clip(halo*(.14+.23*breath+(1.2+bloom)*energy),0,1)
    glow *= 1-ink
    alpha = ink+glow
    rgb = (ink[:,:,None]*fill + glow[:,:,None]*tint)/np.maximum(alpha[:,:,None],1e-6)
    rgba = np.empty((*ink.shape,4),'uint8')
    rgba[:,:,:3] = np.rint(rgb).clip(0,255).astype('uint8')
    rgba[:,:,3] = np.rint(alpha*255).astype('uint8')
    image = Image.fromarray(rgba)
    return image,(left,top+round(height*RANK_CENTER_Y-line_height/2))


@lru_cache(maxsize=2)
def _preview_edge(width,height,tier,signal):
    return render_edge(width,height,tier,signal,STILL_FRAME)


def render_idle(width, height, tier, signal, phase, rank):
    """Composite the persistent edge and numeral sweep for offline previews."""
    edge,pad = _preview_edge(width,height,tier,signal)
    image = edge.copy()
    if rank:
        glyph,(x,y) = render_idle_digit(width,height,signal,phase,rank)
        image.alpha_composite(glyph,(pad+x,pad+y))
    return image,pad


def render_entry_digit(width,height,signal,index,rank,*, tier=None, frame_seconds=FRAME_SECONDS, impact=None):
    if rank is None or index is None: return None
    center, spread, color = CONTACT[signal]
    if impact is not None:
        center = impact
    pulse = exp(-.5*((index*frame_seconds-center)/spread)**2)
    if pulse <= .03: return None
    digits,keyline,spot,(left,top),line_height=_impact_shape(width,rank)
    overlay = Image.new('RGBA',digits.size)
    material = STYLES.get(tier)
    tint = material.colors[-1] if material else (255,238,194)
    overlay.paste((*tint,round(100*pulse)),(0,0,*digits.size),keyline)
    if material:
        color = material.hot
    warm=np.array(color,dtype='float32')
    ink_rgb=np.rint(warm+spot[:,:,None]*(255-warm)).astype('uint8')
    face=Image.fromarray(ink_rgb).convert('RGBA')
    face.putalpha(digits.point(lambda n:round(n*pulse)))
    overlay.alpha_composite(face)
    return overlay,(left,top+round(height*RANK_CENTER_Y-line_height/2))


def render(width, height, tier, signal, index, rank=None):
    if index is None:
        return render_edge(width, height, tier, signal, STILL_FRAME)
    sheet = _sheet(signal, index//8)
    x,y = index%4*TILE[0],index%8//4*TILE[1]
    tile = sheet.crop((x,y,x+TILE[0],y+TILE[1]))
    pad = max(1,round(PAD*width/WIDTH))
    size = (width+2*pad, height+2*pad)
    image = tile.resize(size,Image.Resampling.BILINEAR)
    glyph=render_entry_digit(width,height,signal,index,rank)
    if glyph:
        overlay,(x,y)=glyph
        image.alpha_composite(overlay,(pad+x,pad+y))
    return image,pad


@lru_cache(maxsize=4)
def _tier_clip(tier, signal, style='tier-motion'):
    path = FX/style/f'{tier}-{signal}.bin'
    if not path.is_file():
        return None
    data = path.read_bytes()
    count = struct.unpack_from('<I',data)[0]//4
    offsets = struct.unpack_from(f'<{count}I',data)
    return data,offsets


@lru_cache(maxsize=1)
def quest_timing():
    return json.loads((FX/'quest-rim'/'timing.json').read_text('ascii'))


@lru_cache(maxsize=16)
def _upload_tile(tier, signal, index, style='tier-motion'):
    clip = _tier_clip(tier,signal,style)
    if clip is None and style != 'tier-motion':
        clip = _tier_clip(tier,signal)
    if clip:
        data,offsets = clip
        raw = zlib.decompress(data[offsets[index]:offsets[index+1]])
    else:
        raw = render_tier_light(tier,signal,index).convert('RGBa').tobytes('raw','BGRa')
    return np.frombuffer(raw,dtype=np.uint8).reshape(TILE[1],TILE[0],4)


def render_entry_upload(width, height, tier, signal, index, rank, above, *, style='tier-motion'):
    """Scale one independently drawn frame and upload its premultiplied pixels."""
    import cv2

    tile = _upload_tile(tier,signal,index,style)
    pad = max(1,round(PAD*width/WIDTH))
    above = min(pad, above)
    size = (width+2*pad, height+2*pad)
    pixels = cv2.resize(tile, size, interpolation=cv2.INTER_LINEAR)
    impact = (quest_timing()['signals'][signal]['peak']*PRESENT_FRAME_SECONDS
              if style=='quest-rim' and rank else None)
    glyph = render_entry_digit(width,height,signal,index,rank,tier=tier,frame_seconds=PRESENT_FRAME_SECONDS,
                               impact=impact)
    if glyph:
        image, (x,y) = glyph
        patch = np.frombuffer(image.convert('RGBa').tobytes('raw','BGRa'),dtype=np.uint8).reshape(image.height,image.width,4)
        crop = pixels[pad+y:pad+y+image.height,pad+x:pad+x+image.width]
        crop[:] = patch + ((crop.astype(np.uint16)*(255-patch[:,:,3:]) + 127)//255).astype(np.uint8)
    pixels = pixels[pad-above:]
    return LayerPixels((pixels.shape[1],pixels.shape[0]), pixels.tobytes()), pad, above
