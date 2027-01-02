"""Silent, once-per-card accents for unfollowed routes in the pick footer."""
from functools import lru_cache
from math import exp

import cv2
import numpy as np

from layer_pixels import LayerPixels
from win_overlay import Panel


_DURATION = 1.48
_FPS = 30
BADGE_OPACITY = 255
ARC_COLORS = {
    'silver': ((104, 204, 255), (169, 199, 255)),
    'gold': ((255, 205, 80), (255, 149, 37)),
    'prismatic': ((85, 249, 233), (234, 130, 255)),
}


def animations_enabled():
    from choice_glow_hud import animations_enabled as enabled
    return enabled()


def badge_sample(index, effect):
    """Advance only on a submitted acquire or skill frame. Never sample the rim."""
    if effect in ('win','both') and -25 < index - (108 if effect == 'win' else 107) < 26:
        return index, effect
    return None


def _ease(value):
    t = min(1.,max(0.,value))
    return t*t*(3-2*t)


@lru_cache(maxsize=4)
def _ring_fields(d):
    # Work at the actual size of the seal. There is no spill beyond it.
    axis = ((np.arange(d, dtype=np.float32)+.5)*2/d)-1
    x,y = axis[None,:],axis[:,None]
    radius = np.hypot(x,y)
    inside = np.clip((1-radius)*d*.5,0,1)
    phase = np.arctan2(np.abs(x),y)/np.pi
    # Extend a little toward the dark interior so the light is still
    # legible when the outside edge is already bright gold.
    r = (radius-.866)**2
    band = .93*np.exp(-r*294) + .28*np.exp(-r*44)
    tip = np.exp(-r*31)
    # The point of contact is just inside the upper rim. Keep the star's
    # rays tapered and clear of the lettering and adjacent frame.
    u,v = x, y+.831
    star = .70*np.exp(-26*(u*u+v*v)) + .78*np.exp(-5*u*u-1160*v*v)
    star += .88*np.exp(-1180*u*u-7*v*v)
    star += .4*np.exp(-36*(u*u+v*v))*(np.exp(-800*(u-v)**2)+np.exp(-800*(u+v)**2))
    return phase,inside,band,tip,star,np.clip(.5+3*x,0,1)


@lru_cache(maxsize=6)
def _ring_layer(d, step, tier):
    phase,inside,band,tip,star,right = _ring_fields(d)
    # Two equal arcs rise from six o'clock and join at twelve.
    k = _ease((step+24)/26)
    envelope = _ease((step+25)/10)*_ease((26-step)/21)
    flash = _ease((step+4)/6)*_ease((19-step)/17)
    lead = k-phase
    drawn = np.clip(lead*51+1,0,1)
    head = np.exp(-510*lead**2)*tip
    stroke = band*drawn
    outer = (stroke*.91+head*.65)*envelope
    # Keep the moving points white-hot and their trails tinted. On the
    # resting medal the outermost pixels are already close to white.
    shine = (head*1.18+stroke*stroke*.31)*envelope + flash*(star*1.17 + stroke*.09)
    a = np.minimum(outer+shine,1)*inside
    # Emit premultiplied BGRA for the existing transparent badge window.
    cool = np.minimum(outer,1)*inside*(1-np.minimum(shine,1))
    # The card controls the moving light. The underlying seal always
    # belongs to the route's primary rune, which can have a different tier.
    left, end = ARC_COLORS.get(tier, ARC_COLORS['prismatic'])
    def channel(i):
        return a-cool*((255-left[i])/255 + (left[i]-end[i])/255*right)
    r, g, b = (channel(i) for i in range(3))
    pixels = cv2.merge((b,g,r,a))
    return LayerPixels((d,d),cv2.convertScaleAbs(pixels,alpha=255).tobytes())


def badge_layer(sample, diameter, tier='prismatic'):
    index,effect = sample
    step = index - (108 if effect == 'win' else 107)
    return _ring_layer(diameter,step,tier),diameter//2,diameter//2


@lru_cache(maxsize=1)
def _fields():
    # A small shared light plate. The radial cutoff keeps both versions
    # entirely inside their own icon, including the mirrored badge beam.
    axis = np.linspace(-1, 1, 96, dtype=np.float32)
    x, y = axis[None, :], axis[:, None]
    r2 = x*x + y*y
    mask = np.clip((1-r2)*3.2, 0, 1)
    along = -.6*x - .8*y
    cross = .8*x - .6*y
    ray = np.exp(-520*cross**2) + .3*np.exp(-80*cross**2)
    halo = .5*np.exp(-5*r2) + .7*np.exp(-35*r2)
    star = (np.exp(-820*x*x) + np.exp(-820*y*y)) * np.exp(-4*r2)
    star += .45*(np.exp(-500*(x-y)**2) + np.exp(-500*(x+y)**2))*np.exp(-9*r2)
    return mask, along, ray, halo, star


@lru_cache(maxsize=4)
def _sprite(step):
    # Match the preview's F19 start, F79 white peak and .395 s release.
    t = step / _FPS
    mask, along, ray, halo, star = _fields()
    head = .81 * max(0., 1-t/.72)
    beam = ray * np.exp(-11*(along-head-.09)**2) * min(1., max(0., (.96-t)/.25))
    pulse = exp(-((t-.76)/.095)**2)*.5 + exp(-((t-1)/.093)**2)
    intensity = beam*.74 + halo*(.10+.42*min(t/.78, 1.)+.7*pulse) + star*.82*pulse
    alpha = np.minimum(intensity, 1.) * mask
    # Premultiplied BGRA: cool blue at low intensity, near-white at the focus.
    a = np.rint(255*alpha).astype(np.uint8)
    return cv2.merge((a, (a*(.87+.13*alpha)).astype(np.uint8),
                      (a*(.65+.35*alpha)).astype(np.uint8), a))


def _image(step, diameter, badge):
    plate = _sprite(step)
    if badge:
        plate = cv2.flip(plate, 1)
    pixels = cv2.resize(plate, (diameter, diameter), interpolation=cv2.INTER_LINEAR)
    return LayerPixels((diameter, diameter), pixels.tobytes())


class RouteHitGlow:
    def __init__(self, log, *, report=None):
        self.log = log
        self.report = report
        self._reported = set()
        self._panels = {}
        self._drawn = {}
        self._playing = {}
        self._cards = {}
        self._visit = None

    @property
    def active(self):
        return bool(self._playing or self._panels)

    def _discard(self, key):
        self._drawn.pop(key, None)
        panel = self._panels.pop(key, None)
        if panel is not None:
            panel.close()

    def hide(self):
        # Retain the last confirmed card per slot across focus/OCR gaps.
        self._playing.clear()
        for key in tuple(self._panels):
            self._discard(key)

    def reset(self):
        self.hide()
        self._reported.clear()
        self._cards.clear()
        self._visit = None

    def close(self):
        self.reset()

    def _paint(self, owner, rect, key, center, size, step, images=None, *, sample=None, tier=None):
        cx, cy = center
        if size < 4:
            self._discard(key)
            return
        drawing = rect, center, size, step, self._cards[key[0]], sample and sample[1], tier
        if self._drawn.get(key) == drawing:
            return
        badge = key[1]
        if sample is not None:
            image,ox,oy = badge_layer(sample,size,tier)
            anchor = round(cx-ox),round(cy-oy)
            opacity = BADGE_OPACITY
        else:
            anchor = round(cx-size/2), round(cy-size/2)
            # Compatibility for standalone 0.2.45 replays without a HUD.
            frame = step, size, badge
            if frame not in images:
                images[frame] = _image(*frame)
            image = images[frame]
            t = step/_FPS
            fade = min(1., t/.115, (_DURATION-t)/.395)
            opacity = round((140 if badge else 199)*fade)
        if (min(anchor)<0 or anchor[0]+image.size[0]>rect[2]-rect[0]
                or anchor[1]+image.size[1]>rect[3]-rect[1]):
            self._discard(key)
            return
        panel = self._panels.get(key)
        if panel is None:
            panel = Panel(owner.mon, log_path=owner.log_path, decorative=True)
            self._panels[key] = panel
        panel.mon = owner.mon
        panel.target_hwnd, panel.target_rect, panel.target_kind = owner.target_hwnd, rect, 'game'
        panel.inline_anchor = anchor
        panel.decorative_alpha = opacity
        if not panel.show_decoration(image):
            self._discard(key)
            return
        if badge:
            panel.keep_above(getattr(owner, 'hwnd', None))
        self._drawn[key] = drawing
        if (self.report and panel.decorative_alpha > 0 and key not in self._reported
                and panel.visible and not panel.backgrounded):
            self._reported.add(key)
            part = '圆标' if badge else '卡面'
            self.report(f'套路聚光首帧已提交：位置={key[0]+1} 卡={self._cards[key[0]]} 部位={part} 帧={step}')

    def _sync_submitted(self, owner, rect, centers, previous, existing, lights):
        # The main HUD owns admission, pauses, skipped frames and the clock.
        # During warm-up, after the rim transition and on failed/missing
        # samples there is no independent effect to start or advance.
        live = set()
        for i, card in self._cards.items():
            key = i, True
            if previous.get(i) != card:
                self._reported.discard(key)
            if i >= len(lights) or i not in existing:
                continue
            light = lights[i]
            sample = light.badge_frame
            if not sample or not light.key or sample[0] != light.entry_frame:
                continue
            slot, rid, tier, signal = light.key[2]
            if (slot != i or rid != card or existing[i] != signal
                    or (signal, sample[1]) not in (('route', 'win'), ('both', 'both'))):
                continue
            bx, by, diameter = centers[i]
            live.add(key)
            self._paint(owner, rect, key, (bx, by), diameter, sample[0], sample=sample, tier=tier)
        for key in tuple(self._panels):
            if key not in live:
                self._discard(key)

    def sync(self, owner, rect, layout, hits, existing, visit, now, allow_entry=True, *, lights=None):
        if not rect or not layout or visit is None:
            self.hide()
            return
        identity = owner.target_hwnd, visit
        if self._visit != identity:
            self.reset()
            self._visit = identity
        frames = layout.get('frames') or ()
        centers = layout.get('routeBadgeCenters') or {}
        cards = {i: group[0]['cardId'] for i, group in hits.items()
                 if group and group[0].get('cardId') and 0 <= i < len(frames) and i in centers}
        previous, self._cards = self._cards, cards
        if not allow_entry:
            self.hide()
            return
        try:
            if lights is not None:
                return self._sync_submitted(owner, rect, centers, previous, existing, lights)
            for i in tuple(self._playing):
                start, top = self._playing[i]
                if (cards.get(i) != previous.get(i) or i not in centers
                        or not 0 <= now-start < _DURATION):
                    del self._playing[i]
                elif top and i in existing:
                    self._playing[i] = start, False
            for i, card in cards.items():
                if card != previous.get(i) and i in centers and animations_enabled():
                    self._reported.discard((i, True))
                    self._reported.discard((i, False))
                    self._playing[i] = now, i not in existing
            for key in tuple(self._panels):
                slot, badge = key
                if slot not in self._playing or not (badge or self._playing[slot][1]):
                    self._discard(key)
            images = {}
            for i, (start, top) in self._playing.items():
                step = int((now-start)*_FPS)
                x, y, w, h = frames[i]
                bx, by, diameter = centers[i]
                # The acquire plate puts the rune 164px below a 730px face.
                # Keep the full square below the top bevel and above rank text.
                if top:
                    center = x+w*.5, y+h*(164/730)
                    self._paint(owner, rect, (i, False), center, round(min(w*.52, h*.32)), step, images)
                self._paint(owner, rect, (i, True), (bx, by), round(diameter*.90), step, images)
        except (OSError, RuntimeError, ValueError, cv2.error) as error:
            self.hide()
            self.log('套路命中聚光已收起：'+str(error))
