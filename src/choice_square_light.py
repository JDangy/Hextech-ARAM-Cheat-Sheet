"""Play a full entry pass followed by the isolated continuous card light.

The measured face occupies (282,268,444,730) within a 1008x1152 HUD plate.
The extra pixels preserve the incoming beam and the full-size arrows.
"""
from functools import lru_cache
from threading import Lock
from concurrent.futures import CancelledError
import ctypes

import cv2
import numpy as np

from choice_native_light import FX
from layer_pixels import LayerPixels


DEFAULT_STYLE = 'square-fixed'
LEGACY_STYLES = ('square-native', 'square-native-original')
STYLES = (DEFAULT_STYLE, *LEGACY_STYLES)
# These three distinct event passes retain their reviewed exposure and clock.
CLIPS = {'win': ('acquire', 304), 'route': ('stage', 143), 'both': ('skill', 304)}
PLATE = (1008, 1152)
FACE = (282, 268, 444, 730)
TIERS = ('silver', 'gold', 'prismatic')
_locks = {(signal,tier): Lock() for signal in CLIPS for tier in (*TIERS,None)}
_tail_locks = {key: Lock() for key in _locks}


def _film_lock(signal,tier):
    # Each event/tier owns its own VideoCapture; only calls to the same
    # decoder must serialize. Legacy styles share the original tier=None.
    return _locks[(signal,tier if tier in TIERS or tier is None else 'gold')]
# 60 Hz samples. The second white return aligns with the original audio.
# The independently rendered rim fades in while the entry decays.
PEAK_FRAME = {'win': 79, 'route': 22, 'both': 79}
# Source-frame indices, before or at the original audio cues. The linked
# acquire and skill plates start with a long black / near-black lead-in.
# Keep the original renderer and clip clock for replay and resume.
ENTRY_START = {'win': 19, 'route': 3, 'both': 19}
_ACTIVE_FRAMES = {name: PEAK_FRAME[key]+69 for key,(name,_) in CLIPS.items()}
TAIL_CYCLE_STEP = 1/30
# Five seconds closes the two glow emitter cycles at 1.6 emissions/second.
IDLE_LENGTH = dict.fromkeys(TIERS, 150)
IDLE_PLATE = (528,814)


def entry_frame_count(signal):
    return _ACTIVE_FRAMES[CLIPS[signal][0]] + 1


class _Film:
    def __init__(self, name, count, tier=None):
        self.tier = tier
        # No fallback to idle-*.webm. Those historical captures contain HUD
        # text and parts of the map outside the rim.
        filename = ('rim' if name == 'idle' else name)+('-'+tier if tier else '')+'.webm'
        path = FX / 'square-native' / filename
        if tier is not None:
            path = FX / 'linked' / filename
            count = IDLE_LENGTH[tier] if name == 'idle' else _ACTIVE_FRAMES[name]
        self.size = IDLE_PLATE if name == 'idle' else PLATE
        fps = 30 if name == 'idle' else 60
        self.frame_count = count
        self.reader = cv2.VideoCapture(str(path),
                                       cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, 2])
        if (not self.reader.isOpened() or round(self.reader.get(cv2.CAP_PROP_FRAME_COUNT)) != count
                or abs(self.reader.get(cv2.CAP_PROP_FPS)-fps) > .001):
            self.reader.release()
            raise OSError('无法读取推荐光层 '+name)
        self.index = -1
        self.pixels = None

    def frame(self, index):
        if not 0 <= index < self.frame_count:
            raise IndexError('推荐光层超出有效片段')
        if index == self.index:
            return self.pixels
        # Decode sequentially during playback. Skip conversion of missed frames;
        # the 12-frame keyframe interval also bounds work on a new deal/late seek.
        if index <= self.index or index > self.index+12:
            if not self.reader.set(cv2.CAP_PROP_POS_FRAMES, index):
                raise OSError('推荐光层定位失败')
            self.index = index-1
        while self.index < index:
            if not self.reader.grab():
                raise OSError('推荐光层提前结束')
            self.index += 1
        ok, pixels = self.reader.retrieve()
        if not ok or pixels.shape[:2] != self.size[::-1]:
            raise OSError('推荐光层画幅异常')
        self.pixels = pixels
        return pixels


@lru_cache(maxsize=12)
def _film(name, count, tier=None):
    return _Film(name, count, tier)


def _smooth(t):
    t = np.clip(t, 0., 1.)
    return t*t*(3.-2.*t)


@lru_cache(maxsize=16)
def _protection(aspect):
    """Fade the light inside the bevel using only the card frame geometry."""
    _, _, w, h = FACE
    u = (np.arange(w, dtype=np.float32)[None, :]+.5)/w
    v = (np.arange(h, dtype=np.float32)[:, None]+.5)/h
    side = .11+1.6*np.maximum(0., np.maximum(.125-v, v-.868))
    edge = _smooth(np.minimum(np.minimum(u-side, 1-side-u),
                              np.minimum((v-.066)*aspect, (.941-v)*aspect))/.076)
    transmittance = np.rint(255*(1.-edge*.92)).astype('uint8')
    return cv2.merge([transmittance]*4)


def project(width, height):
    # Round opposite endpoints separately so the measured card's rail stays
    # in place even when its size isn't an integer multiple of the source face.
    sx, sy, w, h = FACE
    left, top = -round(width*sx/w), -round(height*sy/h)
    right = width + round(width*(PLATE[0]-sx-w)/w)
    bottom = height + round(height*(PLATE[1]-sy-h)/h)
    return left, top, right, bottom


@lru_cache(maxsize=4)
def _tone_fields(width,height):
    """Spatial masks matching the review renderer's card geometry."""
    yy,xx = np.indices((height,width), dtype=np.float32)
    xx = (xx+.5)*(PLATE[0]/width)-.5
    yy = (yy+.5)*(PLATE[1]/height)-.5
    cx,cy = (xx-FACE[0])/FACE[2], (yy-FACE[1])/FACE[3]
    halo = _smooth((np.maximum(np.abs(cx-.5),np.abs(cy-.5))-.25)/(.74-.25))
    shift = _smooth((.75*cx+.30*cy-.02)/(1.04-.02))
    # Rainbow-tier cards already have a violet/cyan frame. Preserve only a
    # small residual of the warm source light, with less warmth in its halo.
    return tuple(np.rint(x*255).astype(np.uint8) for x in
                 (.69-.39*halo,.14-.10*halo,shift))


@lru_cache(maxsize=3)
def _tone_table(tier):
    """Reference shader broken out by brightness, warm ratio and card position.

    The source detail is applied separately, so this remains a small LUT rather
    than three complete pre-rendered video sets in the shipped executable.
    """
    strength = np.arange(256,dtype=np.float32)/255
    peak = _smooth((strength-.72)/.28)
    amber_mix = _smooth((strength-.13)/(.68-.13))
    source_mix = (.08 if tier=='prismatic' else .14)*(1-peak)
    base = strength*(1-peak)*(1-source_mix)
    out=[]
    # Work in BGR to avoid a conversion of every decoded frame.
    for i in range(3):
        amber = (np.array([.30,.60,1.],dtype=np.float32)[i]*(1-amber_mix)
                 +np.array([.52,.82,1.],dtype=np.float32)[i]*amber_mix)
        if tier=='silver':
            silver = _smooth((strength-.14)/(.76-.14))
            rim = (np.array([1.,.79,.62],dtype=np.float32)[i]*(1-silver)
                   +np.array([1.,.96,.90],dtype=np.float32)[i]*silver)
            hot = ( .96,.99,1.)[i]
            shift_delta = 0.
        elif tier=='prismatic':
            polished = _smooth((strength-.31)/(.88-.31))*.61
            rim = np.array([1.,.85,.47],dtype=np.float32)[i]*(1-polished)+np.array([1.,.92,.96],dtype=np.float32)[i]*polished
            shift_delta = (np.array([1.,.56,.83],dtype=np.float32)[i]-np.array([1.,.85,.47],dtype=np.float32)[i])*(1-polished)
            # Neutral-white hot core with a faint cool cast, rather than an
            # amber peak superimposed on an iridescent card.
            hot = (1.,.97,.99)[i]
        else:
            rim = ( .45,.74,1.)[i]
            hot = (.82,.95,1.)[i]
            shift_delta = 0.
        value = 255*(base*rim+strength*peak*hot)
        warm_delta = 255*base*(amber-rim)
        shift_delta = 255*base*shift_delta
        lut=lambda x: np.rint(np.broadcast_to(x,(256,))).clip(0,255).astype(np.uint8)
        out.append((lut(value),lut(np.maximum(0,warm_delta)),lut(np.maximum(0,-warm_delta)),
                    lut(np.maximum(0,shift_delta)),lut(np.maximum(0,-shift_delta))))
    coeff = np.rint(255*((.08 if tier=='prismatic' else .14)*(1-peak)*(1-peak))).astype(np.uint8)
    # Three-channel lookup lets OpenCV apply each curve to all components in
    # one SIMD pass instead of doing separate B/G/R passes.
    tables = tuple(np.stack([out[channel][column] for channel in range(3)],axis=1)
                   .reshape(256,1,3) for column in range(5))
    return tables,coeff


@lru_cache(maxsize=1)
def _warm_lookup():
    ratio = np.arange(256,dtype=np.float32)/255
    return np.rint(_smooth((ratio+.04)/.27)*255).astype(np.uint8)


def _tone_sample(light,tier):
    """Tone each source frame, preserving texture, glow strength and highlights."""
    if tier not in TIERS:
        tier='gold'
    b,g,r = cv2.split(light)
    strength = cv2.max(b,cv2.max(g,r))
    # Negative red-blue values are clamped. This only affects the shader's
    # tiny warm contribution at the neutral threshold and avoids a costly
    # per-pixel floating-point divide.
    ratio = cv2.divide(cv2.subtract(r,b),strength,scale=255)
    warmth = cv2.LUT(ratio,_warm_lookup())
    table,coeff = _tone_table(tier)
    if tier!='gold':
        fields = _tone_fields(light.shape[1],light.shape[0])
        warmth = cv2.multiply(warmth,fields[0 if tier=='silver' else 1],scale=1/255)
    shifted = None
    if tier=='prismatic':
        shifted = cv2.multiply(cv2.bitwise_not(warmth),fields[2],scale=1/255)
    strength_rgb = cv2.merge((strength,strength,strength))
    warmth_rgb = cv2.merge((warmth,warmth,warmth))
    base,plus,minus,sp,sm = table
    color = cv2.LUT(strength_rgb,base)
    color = cv2.add(color,cv2.multiply(cv2.LUT(strength_rgb,plus),warmth_rgb,scale=1/255))
    color = cv2.subtract(color,cv2.multiply(cv2.LUT(strength_rgb,minus),warmth_rgb,scale=1/255))
    if shifted is not None:
        shift_rgb = cv2.merge((shifted,shifted,shifted))
        color = cv2.add(color,cv2.multiply(cv2.LUT(strength_rgb,sp),shift_rgb,scale=1/255))
        color = cv2.subtract(color,cv2.multiply(cv2.LUT(strength_rgb,sm),shift_rgb,scale=1/255))
    retained = cv2.LUT(strength,coeff)
    retained_rgb = cv2.merge((retained,retained,retained))
    color = cv2.add(color,cv2.multiply(light,retained_rgb,scale=1/255))
    color = cv2.min(color,strength_rgb)
    return cv2.merge((*cv2.split(color),strength))


@lru_cache(maxsize=8)
def _source(signal, index, tier='gold'):
    name, count = CLIPS[signal]
    if tier is not None and tier not in TIERS:
        tier='gold'
    rgb = _film(name, count, tier).frame(index)
    return _emission(rgb)


def _emission(rgb):
    # One encoded RGB plate avoids doubling decode work. Its scalar alpha is
    # reconstructed from emission; this approximates source-over after toning.
    # It also guarantees RGB <= alpha for the Win32 premultiplied surface.
    b,g,r = cv2.split(rgb)
    alpha = cv2.max(b,cv2.max(g,r))
    return cv2.merge((b,g,r,alpha))


def _upload(pixels, left, top, bounds):
    # Bounds are the game client expressed in this card's local coordinates.
    if bounds is not None:
        bottom, right = top+pixels.shape[0], left+pixels.shape[1]
        x0,y0,x1,y1 = bounds
        x0,y0,x1,y1 = max(left,x0),max(top,y0),min(right,x1),min(bottom,y1)
        if x0>=x1 or y0>=y1:
            raise ValueError('推荐光层未落入游戏窗口')
        pixels = pixels[y0-top:y1-top,x0-left:x1-left]
        left,top = x0,y0
    # LayerPixels goes directly into ctypes.memmove in Panel._upload. Keep the
    # array alive with its ctypes view and avoid a second 10 MB copy at 4K.
    pixels = np.ascontiguousarray(pixels)
    buffer = (ctypes.c_ubyte*pixels.nbytes).from_buffer(pixels)
    return LayerPixels((pixels.shape[1],pixels.shape[0]),buffer), left, top


def _phase(tier, slot):
    # Keep adjacent cards at different phases of the same continuous light.
    return IDLE_LENGTH[tier] * (slot % 4) // 4


_REMOVE_NOISE = np.arange(256,dtype=np.uint8)
_REMOVE_NOISE[:3] = 0


def _idle_pixels(bgr):
    # Remove compression noise without a spatial cut or a per-pixel selection.
    return _emission(cv2.LUT(bgr,_REMOVE_NOISE))


@lru_cache(maxsize=4)
def _anchor(tier, slot):
    reader = _Film('idle', IDLE_LENGTH[tier], tier)
    try:
        return _idle_pixels(reader.frame(_phase(tier,slot)))
    finally:
        reader.reader.release()


def _tail(signal, tier='gold', slot=0):
    if tier not in TIERS:
        tier = 'gold'
    with _tail_locks[signal,tier]:
        return _anchor(tier, slot)


def prewarm(signal, tier, slot=0):
    """Prime only a requested clip on the worker, before its ambient tail."""
    with _film_lock(signal,tier):
        # A second slot may use this exact decoder while another is playing.
        # Never rewind its shared stream to prefetch the new slot.
        if _film(*CLIPS[signal],tier).index < 0:
            _source(signal,ENTRY_START[signal],tier)
    _tail(signal,tier,slot)


def _project_image(pixels, width, height):
    left,top,right,bottom = project(width,height)
    resized = cv2.resize(pixels,(right-left,bottom-top),interpolation=cv2.INTER_LINEAR)
    return resized,left,top


def _idle_geometry(width, height):
    # All spill is preserved. The decoded plate has 75/83 px around the
    # original 642 x 1054 card at 4K, including the continuous upper falloff.
    x = round(width*75/642)
    y = round(height*83/1054)
    return -x,-y,width+2*x,height+2*y


def _idle_upload(pixels,width,height,bounds):
    left,top,w,h = _idle_geometry(width,height)
    return _upload(cv2.resize(pixels,(w,h)), left,top,bounds)


def render_tail(width, height, signal, *, bounds=None, tier='gold', slot=0):
    return _idle_upload(_tail(signal,tier,slot),width,height,bounds)


class _TailStream:
    """One sequential reader per lit card. Only its next sample is queued."""
    def __init__(self,width,height,tier,slot,bounds,cancel,initial):
        self.width,self.height,self.bounds = width,height,bounds
        self.initial,self.cancel = initial,cancel
        self.offset = _phase(tier,slot)
        self.reader = _Film('idle',IDLE_LENGTH[tier],tier)

    def __len__(self):
        return self.reader.frame_count

    def __getitem__(self,step):
        if self.cancel is not None and self.cancel.is_set():
            raise CancelledError()
        if step<0:
            step+=len(self)
        if not 0<=step<len(self):
            raise IndexError(step)
        if not step and self.initial is not None:
            return self.initial
        p=self.reader.frame((step+self.offset)%len(self))
        return _idle_upload(_idle_pixels(p),self.width,self.height,self.bounds)


def render_tail_cycle(width, height, signal, *, bounds=None, tier='gold', cancel_event=None, initial=None, slot=0):
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError()
    if tier not in TIERS:
        tier='gold'
    return _TailStream(width,height,tier,slot,bounds,cancel_event,initial)


def tail_step(elapsed):
    return int(max(0.,elapsed)/TAIL_CYCLE_STEP)


def render(width, height, signal, index, *, protect, bounds=None, extend=False, tier='gold', slot=0):
    settled = entry_frame_count(signal)-1
    seconds = (index-PEAK_FRAME[signal])/60
    if tier is not None and (index >= settled or (extend and seconds >= 1.07)):
        return render_tail(width,height,signal,bounds=bounds,tier=tier,slot=slot)
    with _film_lock(signal,tier):
        pixels = _source(signal,index,tier)
    if tier is None and protect:
        # Only archived, ungraded comparison clips used this legacy filter.
        pixels = pixels.copy()
        x,y,w,h = FACE
        face = pixels[y:y+h,x:x+w]
        cv2.multiply(face,_protection(round(height/width,3)),face,scale=1/255)
    if extend and tier is not None and seconds > .75:
        # The opening beam already fades out from .86 to 1.07 s. Introduce
        # the isolated rim at the original .75 s cue, without stacking light.
        a = float(_smooth((seconds-.75)/.22))
        pixels = pixels.copy()
        x,y,w,h = FACE
        l,t,pw,ph = _idle_geometry(w,h)
        part = pixels[y+t:y+t+ph,x+l:x+l+pw]
        rim = cv2.resize(_tail(signal,tier,slot),(pw,ph))
        cv2.max(part,cv2.convertScaleAbs(rim,alpha=a),dst=part)
    return _upload(*_project_image(pixels,width,height),bounds)
