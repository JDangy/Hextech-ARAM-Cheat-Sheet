"""Transparent, tier-colored artwork for the recommendation's one-shot prism rim."""

from functools import lru_cache
from math import atan2, cos, degrees, hypot, pi, sin

import cv2
import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter


_TIER_DEPTH = {"prismatic": 1.0, "gold": .85, "silver": .62}
_PALETTES = {
    "prismatic": {
        "route": ("fff4c6", "ffc98f", "d2a5ff", "f9b985", "fff2d7"),
        "win": ("e6fff3", "65dfc8", "9bddff", "dcfff5", "7fe7d6"),
        "both": ("fff4c6", "ffc98f", "efc8ff", "adf7eb", "7adbde"),
    },
    "gold": {
        "route": ("fff3ce", "ffe6aa", "d79e5f", "ffcf83", "ffeeaf"),
        "win": ("fff4d6", "eddbb5", "a7e8e0", "76dbbf", "d9f6dd"),
        "both": ("fff4cc", "ffd791", "f6e3bd", "b2e8c9", "7edac2"),
    },
    "silver": {
        "route": ("fff8e1", "e8dbbe", "d5dae7", "bdbcda", "e0e2eb"),
        "win": ("eef8ff", "c4e8f1", "9cc8e9", "aef5ee", "83d7dd"),
        "both": ("ffeed2", "e6d9c8", "d7dceb", "b0e4ec", "89d4e3"),
    },
}
_FLASH = (.12, .40, .74, 1., .94, .78, .60, .43, .29, .18, .10, .05, .02, 0.)
_STAR_SPARK = (0., .28, .69, 1., .86, .62, .42, .24, .10, .03)
_ANIMATION_WIDTH_LIMIT = 322


def _hex_rgb(value):
    return tuple(bytes.fromhex(value))


def _gradient(size, colors):
    """Map a diagonal 0–255 ramp to the grade's five reference swatches."""
    width, height = size
    ramp = Image.linear_gradient("L").transform(
        size, Image.Transform.AFFINE,
        (0, 0, 128, 94 / width, 159 / height, 0),
        resample=Image.Resampling.BILINEAR,
    )
    stops = [_hex_rgb(color) for color in colors]
    rgb = [[], [], []]
    for value in range(256):
        step = value * (len(stops) - 1) / 255
        left = min(int(step), len(stops) - 2)
        weight = step - left
        for channel in range(3):
            rgb[channel].append(round(stops[left][channel] * (1 - weight) + stops[left + 1][channel] * weight))
    return Image.merge("RGB", tuple(ramp.point(channel) for channel in rgb))


def _ring(size, track, radius, thickness, offset=0):
    x1, y1, x2, y2 = track
    edge = (x1 - offset, y1 - offset, x2 + offset, y2 + offset)
    extent = thickness / 2
    mask = Image.new("L", size)
    ImageDraw.Draw(mask).rounded_rectangle(
        (edge[0] - extent, edge[1] - extent, edge[2] + extent, edge[3] + extent),
        radius=max(1, radius + offset + extent), outline=255, width=max(1, round(thickness)),
    )
    return mask


def _alpha(mask, opacity):
    return mask.point(lambda value: value * opacity)


def _tint(color, mask):
    layer = color.copy()
    layer.putalpha(mask)
    return layer


def _padding(width):
    return max(4, round(82 * (width / 644)))


@lru_cache(maxsize=3)
def _art(width, height, tier, signal):
    unit = width / 644
    depth = _TIER_DEPTH[tier]
    pad = _padding(width)
    size = (width + pad * 2, height + pad * 2)
    inset = max(1, round(10 * unit))
    track = (pad + inset, pad + inset, pad + width - 1 - inset, pad + height - 1 - inset)
    radius = max(1, round(48 * unit))
    gradient = _gradient(size, _PALETTES[tier][signal])
    color = Image.merge("RGBA", (*gradient.split(), Image.new("L", size, 255)))
    edge = _ring(size, track, radius, 8 * unit * depth)
    glass = _ring(size, track, radius, 24 * unit * depth).filter(ImageFilter.GaussianBlur(4 * unit))
    aura = _ring(size, track, radius, 44 * unit * depth).filter(ImageFilter.GaussianBlur(17 * unit))
    outside = Image.new("L", size, 255)
    exclusion = max(inset, round(34 * unit))
    ImageDraw.Draw(outside).rounded_rectangle(
        (pad + exclusion, pad + exclusion, pad + width - exclusion - 1, pad + height - exclusion - 1),
        radius=max(1, radius - (exclusion - inset)), fill=0,
    )
    steady_alpha = ImageChops.lighter(_alpha(aura, .41), _alpha(glass, .66))
    steady_alpha = ImageChops.lighter(steady_alpha, _alpha(edge, .84))
    steady = _tint(color, ImageChops.multiply(steady_alpha, outside))
    return color, steady, glass, outside, pad, track, radius, unit, depth


def _star(layer, x, y, radius, rgb, energy):
    if radius < 2 or energy <= .03:
        return
    extent = round(radius * 1.4)
    size = extent * 2 + 1
    core = Image.new("RGBA", (size, size))
    paint = ImageDraw.Draw(core)
    c = extent
    wing = max(1, radius * .13)
    paint.polygon(
        [(c, c-radius), (c+wing, c-wing), (c+radius*.72, c), (c+wing, c+wing),
         (c, c+radius), (c-wing, c+wing), (c-radius*.72, c), (c-wing, c-wing)],
        fill=(*rgb, round(237 * energy)),
    )
    blurred = core.filter(ImageFilter.GaussianBlur(max(1, radius * .18)))
    blurred.alpha_composite(core)
    layer.alpha_composite(blurred, (round(x) - c, round(y) - c))


def _render_at_size(width, height, tier, signal, phase):
    color, steady, glass, outside, pad, track, radius, unit, depth = _art(width, height, tier, signal)
    if phase == 13:
        return steady.copy(), pad

    strength = _FLASH[phase]
    spread = (2 + 4.2 * phase) * unit * depth
    wave = _ring(steady.size, track, radius, (66 - phase*2) * unit * depth, spread)
    wave = wave.filter(ImageFilter.GaussianBlur((21 + phase*.65) * unit * depth))
    alpha = ImageChops.lighter(_alpha(wave, .84 * strength), _alpha(glass, strength * .88))
    glow = _tint(color, ImageChops.multiply(alpha, outside))
    glow.alpha_composite(steady)

    x1, y1, x2, y2 = track
    corner = radius * .31
    stars = Image.new("RGBA", steady.size)
    anchors = ((x1+corner, y1+corner, 0, 48), (x2-corner, y1+corner, 1, 42),
               (x1+corner, y2-corner, 2, 35), (x2-corner, y2-corner, 2, 50))
    highlight = {"prismatic": (251, 247, 255), "gold": (255, 243, 220), "silver": (235, 250, 255)}[tier]
    for x, y, delay, length in anchors:
        elapsed = phase - delay
        if 0 <= elapsed < len(_STAR_SPARK):
            energy = _STAR_SPARK[elapsed]
            _star(stars, x, y, length * unit * depth * (.65 + energy * .35), highlight, energy)
    glow.alpha_composite(stars)
    glow.putalpha(ImageChops.multiply(glow.getchannel("A"), outside))
    return glow, pad


def render(width, height, tier, signal, phase):
    """Return (RGBA image, symmetric padding), for frames 0–12 and settled frame 13."""
    width, height = int(width), int(height)
    if min(width, height) < 8:
        raise ValueError("choice card dimensions are too small")
    tier = tier if tier in _TIER_DEPTH else "prismatic"
    if signal not in _PALETTES[tier]:
        raise ValueError("unknown recommendation signal")
    phase = max(0, min(13, int(phase)))
    if phase == 13 or width <= _ANIMATION_WIDTH_LIMIT:
        return _render_at_size(width, height, tier, signal, phase)

    # Compose the brief soft bloom at 1080p scale, then restore its exact
    # physical footprint. The persistent rim above keeps its original detail.
    work_height = max(8, round(height * _ANIMATION_WIDTH_LIMIT / width))
    bloom, _ = _render_at_size(_ANIMATION_WIDTH_LIMIT, work_height, tier, signal, phase)
    pad = _padding(width)
    size = (width + pad * 2, height + pad * 2)
    pixels = cv2.resize(np.asarray(bloom), size, interpolation=cv2.INTER_LINEAR)
    return Image.fromarray(pixels), pad

# Only the bevel is painted. Along-edge lighting is a periodic 1024-sample
# strip, mapped onto the game's rounded rim once per physical card geometry.
# This lets each live frame shade a narrow band and leave all card text clear.
_BEVEL_SAMPLES = 1024
_STRIP = np.arange(_BEVEL_SAMPLES, dtype=np.float32) / _BEVEL_SAMPLES
_EDGE_GRADE = {"gold": (255, 191, 94), "silver": (220, 224, 223), "prismatic": (240, 195, 170)}
_WHITE_GOLD = (255, 247, 218)
_LOOP_FRAMES = 80


@lru_cache(maxsize=3)
def _bevel_geometry(width, height, inward=36, outward=36):
    unit, pad = width / 644, _padding(width)
    inset = min(max(1., 10 * unit), min(width, height) / 5)
    left = top = pad + inset
    right, bottom = pad + width - 1 - inset, pad + height - 1 - inset
    radius = min(48 * unit, (right-left) / 2, (bottom-top) / 2)
    cx, cy = (left + right) / 2, (top + bottom) / 2
    side_x, side_y = (right-left)/2-radius, (bottom-top)/2-radius
    arc = pi * radius / 2
    sx, sy = 2*side_x, 2*side_y
    perimeter = 2*sx + 2*sy + 4*arc
    size = (width+2*pad, height+2*pad)
    # Distance from the centerline, positive outside. Work only on the band.
    gy, gx = np.ogrid[:size[1], :size[0]]
    qx = np.abs(gx.astype(np.float32)-cx) - side_x
    qy = np.abs(gy.astype(np.float32)-cy) - side_y
    d = np.hypot(np.maximum(qx,0),np.maximum(qy,0)) + np.minimum(np.maximum(qx,qy),0) - radius
    y, x = np.nonzero((d >= -max(2,unit*inward)) & (d <= max(2,unit*outward)))
    distance = d[y,x]/unit
    dx, dy = x-cx, y-cy
    corner = (np.abs(dx)>side_x) & (np.abs(dy)>side_y)
    vertical = (np.abs(dx)-side_x) > (np.abs(dy)-side_y)
    # Origin is the upper left tangent, clockwise along the top edge.
    u = np.where(vertical, np.where(dx>0,sx+arc+dy+side_y,
                                   2*sx+3*arc+sy+side_y-dy),
                 np.where(dy<0,dx+side_x,sx+2*arc+sy+side_x-dx))
    angle = np.arctan2(dy-np.sign(dy)*side_y, dx-np.sign(dx)*side_x)
    for mask, offset, start in (
        ((dx>0)&(dy<0), sx, -pi/2), ((dx>0)&(dy>=0), sx+arc+sy, 0),
        ((dx<=0)&(dy>0), 2*sx+2*arc+sy, pi/2), ((dx<=0)&(dy<=0), 2*sx+3*arc+2*sy, pi),
    ):
        where = corner & mask
        u[where] = offset + radius*((angle[where]-start)%(2*pi))
    indices = (np.rint(u/perimeter*_BEVEL_SAMPLES).astype(np.int32) % _BEVEL_SAMPLES)
    # The broader gold response, raised lip and inset white filament have
    # different cross sections. All three decay before the artwork begins.
    # Half-unit cross sections resolve the narrow filament at native 4K.
    profile = np.rint((np.clip(distance,-inward,outward)+inward)*2).astype(np.int32) << 10
    edge = [(left+radius, top)]
    for ax, ay, start in ((right-radius,top+radius,-pi/2), (right-radius,bottom-radius,0),
                          (left+radius,bottom-radius,pi/2), (left+radius,top+radius,pi)):
        for a in np.linspace(start,start+pi/2,17):
            edge.append((ax+radius*cos(a),ay+radius*sin(a)))
    points = np.array(edge, dtype=float)
    lengths = np.r_[0., np.hypot(*np.diff(points, axis=0).T).cumsum()]
    positions = _STRIP * lengths[-1]
    rail = np.column_stack([np.interp(positions,lengths,component) for component in points.T])
    return size,pad,(y*size[0]+x).astype(np.int32),indices,profile,rail


@lru_cache(maxsize=3)
def _bevel_palette(tier):
    # Precompute RGBA for each distance, band brightness and core brightness.
    # Per-frame work is then two integer gathers confined to the visible rim.
    d = np.linspace(-36,36,145,dtype=np.float32)[:,None,None]
    broad = np.linspace(0,1.2,32,dtype=np.float32)[None,:,None]
    bright = np.linspace(0,1,32,dtype=np.float32)[None,None,:]
    glass = np.exp(-.5*((d-.5)/13.8)**2)
    lip = np.exp(-.5*((d+1.4)/4.5)**2)
    filament = np.exp(-.5*((d+2.4)/1.65)**2)
    alpha = np.minimum(1,glass*(.07+.46*broad)+lip*(.12+.46*broad)+filament*bright*.72)
    white = np.minimum(1,.28*lip*broad+.97*filament*bright)
    table = np.empty((*alpha.shape,4),dtype=np.uint8)
    for c,(metal,warm) in enumerate(zip(_EDGE_GRADE[tier],(255,182,84))):
        mid = metal+(warm-metal)*np.minimum(broad,1)
        table[...,c] = mid+(255-mid)*white
    table[...,3] = np.rint(255*alpha)
    return table.view(np.uint32).ravel()


def _bank(center, radius):
    distance = np.abs((_STRIP-center+.5)%1-.5) / radius
    return np.maximum(0,1-distance**2)**2


def _nearest_point(rail,x,y):
    delta = rail-(x,y)
    return int(np.argmin((delta*delta).sum(axis=1)))/len(rail)


def _receiver(glow, rail, at, unit, power, is_route, progress):
    """Trails feed a single hot contact before light travels along the metal."""
    idx = round(at*len(rail))%len(rail)
    x,y = rail[idx]
    direction = rail[(idx+1)%len(rail)]-rail[(idx-1)%len(rail)]
    length = max(.0001,hypot(*direction))
    tx,ty = direction/length
    nx,ny = ty,-tx
    if 0 < progress < 1:
        # Draw tapered strokes on a small antialiased tile. The warm mist and
        # white tip travel together, with no square line caps on scaled scenes.
        radius = 128
        scale = max(1.,2*unit)
        bound = round(radius*scale)
        sparks = Image.new("RGBA",(2*bound+1,2*bound+1))
        brush = ImageDraw.Draw(sparks)
        for i in range(9):
            primary = i in (1,4,7)
            q = (progress - (i%4)*.08) / (.57 + .04*(i%3))
            if not 0 < q < 1:
                continue
            spread = ((i*53)%101-50)*1.5
            reach = 48+(i*29)%47
            def point(t):
                st = spread*(1-t)**1.2 + sin(pi*t)*((i%3)-1)*11
                nd = reach*(1-t)**1.38
                return (bound+scale*(tx*st+nx*nd),bound+scale*(ty*st+ny*nd))
            head, tail = point(q), point(max(0,q-(.34 if primary else .18)))
            mid = point(max(0,q-.115))
            brightness = sin(pi*q)**.60
            tone = (192,125,254) if i in (3,7) else (255,185,75)
            vx,vy=head[0]-tail[0],head[1]-tail[1]
            beam = (4.5 if primary else 2)*scale/max(1,hypot(vx,vy))
            ox,oy=-vy*beam,vx*beam
            brush.polygon((tail,(mid[0]+ox,mid[1]+oy),head,(mid[0]-ox,mid[1]-oy)),
                          fill=(*tone,round(235*brightness)))
            brush.line((mid,head),fill=(*_WHITE_GOLD,round(248*brightness)),
                       width=max(1,round((2.5 if primary else 1.1)*scale)))
        diameter = max(1,round(2*radius*unit))
        layer = sparks.resize((diameter,diameter),Image.Resampling.LANCZOS)
        haze = layer.filter(ImageFilter.GaussianBlur(max(.5,2.4*unit)))
        haze.alpha_composite(layer)
        glow.alpha_composite(haze,(round(x-diameter/2),round(y-diameter/2)))
    if power <= .02:
        return
    # Pre-render a compact elliptical bloom, then modulate its opacity. The
    # narrow white line lies on the bevel, not across the card face.
    sprite = _contact_sprite(round(unit,4),is_route)
    alpha = sprite.getchannel("A").point(lambda value: value*min(1,power))
    stamp = sprite.copy()
    stamp.putalpha(alpha)
    glow.alpha_composite(stamp,(round(x-stamp.width/2),round(y-stamp.height/2)))
    # The receiving point briefly burns white *after* the incoming streaks.
    # It has a visible area at gameplay scale, then collapses into the edge.
    impact = max(0.,1-((progress-.52)/.21)**2)**2
    if impact:
        angle = round((-degrees(atan2(ty,tx))+90)%180-90)
        hot = _impact_sprite(round(unit,4),is_route,angle)
        stamp = hot.copy()
        stamp.putalpha(hot.getchannel("A").point(lambda value: value*impact))
        glow.alpha_composite(stamp,(round(x-stamp.width/2),round(y-stamp.height/2)))


@lru_cache(maxsize=8)
def _contact_sprite(unit,is_route):
    rx,ry = max(3,round(68*unit)),max(2,round(54*unit))
    yy,xx=np.mgrid[-ry:ry+1,-rx:rx+1]
    xx,yy=xx/unit,yy/unit
    soft=np.exp(-.5*((xx/28)**2+(yy/17)**2))
    line=np.exp(-.5*((xx/33)**2+(yy/2.5)**2))
    needle=np.exp(-.5*((xx/2.3)**2+(yy/23)**2))
    core=np.exp(-.5*((xx/10)**2+(yy/8)**2))
    strength=np.minimum(1,.74*soft+.68*line+.53*needle+.96*core)
    white=np.minimum(1,.8*line+.49*needle+1.5*core)
    gold=(255,153,63) if not is_route else (238,146,165)
    image=np.zeros((*strength.shape,4),dtype=np.uint8)
    for c in range(3):
        image[:,:,c]=gold[c]+(255-gold[c])*white
    image[:,:,3]=np.rint(255*strength)
    return Image.fromarray(image)


@lru_cache(maxsize=15)
def _impact_sprite(unit,is_route,angle):
    rx,ry = max(3,round(78*unit)),max(2,round(54*unit))
    yy,xx=np.mgrid[-ry:ry+1,-rx:rx+1]
    xx,yy=xx/unit,yy/unit
    # 20 x 13 source pixels of white at peak in a 4K capture. Surround it
    # with an amber falloff, secondary cool refraction and a tangential beam.
    white=np.clip(1.86-np.hypot(xx/12,yy/8),0,1)
    corona=np.exp(-.5*((xx/35)**2+(yy/19)**2))
    glass=np.exp(-.5*(((xx+14)/19)**2+((yy-7)/11)**2))
    beam=np.exp(-.5*((xx/46)**2+(yy/2.4)**2))
    alpha=np.minimum(1, .82*corona+.62*beam+.84*white)
    image=np.zeros((*alpha.shape,4),dtype=np.uint8)
    for c,(warm,cool) in enumerate(zip((255,169,62),(198,143,255) if is_route else (255,197,176))):
        tone=warm+.56*glass*(cool-warm)
        image[:,:,c]=tone+(255-tone)*np.maximum(white,beam*.73)
    image[:,:,3]=np.rint(255*alpha)
    return Image.fromarray(image).rotate(angle,Image.Resampling.BICUBIC,expand=True)


def render_recommendation(width, height, tier, signal, phase, *, hover_at=None, rate_x=.50):
    """Card-local RGBA. 0..12 arrive, 13 is the still, 14+ loops at 25 fps."""
    width, height = int(width), int(height)
    if min(width,height)<8 or signal not in ("win","route","both"):
        raise ValueError("invalid game card recommendation")
    size,pad,pixels,indices,profile,rail = _bevel_geometry(width,height)
    phase = max(0,int(phase))
    settled = phase >= 13
    progress = min(1,phase/12)
    clock = (phase-14)%_LOOP_FRAMES/_LOOP_FRAMES if phase>=14 else .0
    beat = sin(2*pi*clock)
    receivers=[]
    if signal in ("win","both"):
        x = pad+max(.02,min(.98,rate_x))*width
        receivers.append((_nearest_point(rail,x,pad+height),False))
    if signal in ("route","both"):
        # Place route receivers on the curved shoulders. This brings their
        # lateral incoming beams into view below the playbook strip's top crop.
        receivers.extend((_nearest_point(rail,pad+x*width,pad+.016*height),True) for x in (.024,.976))

    # Two unequal waves at different speeds, deliberately separated by shadow.
    light = .05 + .66*_bank(.28+clock,.132) + .53*_bank(.74-clock,.085)
    peak = .32*_bank(.27+clock,.044) + .30*_bank(.75-clock,.031)
    front = min(1,max(0,(progress-.26)/.67))
    propagation = 1-(1-front)**2
    for i,(at,is_route) in enumerate(receivers):
        width_u = (.116 if is_route else .18)*(.23+.77*propagation)
        drift = .013*beat if settled else 0
        light += (.60+.31*propagation)*_bank(at+drift,width_u)
        # A strong warm contact and its two finer tips recede at different rates.
        peak += .92*_bank(at+drift,width_u*.44)
        for sign in (-1,1):
            tip=at+sign*(width_u*.70 + .008*sin(2*pi*clock+i))
            peak += .51*_bank(tip,width_u*.19)
    if hover_at is not None:
        hx,hy = hover_at
        at = _nearest_point(rail,pad+hx*width,pad+hy*height)
        light += .91*_bank(at+.025*beat,.123)
        peak += .78*_bank(at+.021*beat,.032)

    if not settled:
        light *= .28+.72*min(1,progress*2)
        peak *= .18+.82*min(1,progress*1.7)
    broad = np.rint(np.minimum(light,1.2)*(31/1.2)).astype(np.int32)
    bright = np.rint(np.minimum(peak,1.)*31).astype(np.int32)
    illumination = (broad<<5) | bright
    palette = _bevel_palette(tier if tier in _EDGE_GRADE else "prismatic")
    out = np.zeros(size[1]*size[0],np.uint32)
    out[pixels] = palette[profile | illumination[indices]]
    glow = Image.fromarray(out.view(np.uint8).reshape((size[1],size[0],4)))
    pulse = .14+.05*beat if settled else .15+.84*sin(pi*progress)**2
    for at,is_route in receivers:
        _receiver(glow,rail,at,width/644,pulse,is_route,progress)
    # Even at the two curved shoulders keep both the name scan and the game
    # artwork fully transparent under the farthest sub-pixel glow fragments.
    inset = min(round(60*width/644),width//2,height//2)
    glow.paste((0,0,0,0),(pad+inset,pad+inset,pad+width-inset,pad+height-inset))
    return glow,pad
