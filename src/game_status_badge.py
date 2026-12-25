"""Status indicator anchored to the game's right HUD, in physical pixels."""
import json
from functools import lru_cache
from pathlib import Path
from PIL import Image, ImageDraw, ImageEnhance

# Retained for the historical workbench comparisons.
from game_status_badge_engraved import render_engraved as identity_image


def match_status(policy, now):
    ttl = policy.OBSERVATION_TTL if policy.native_tracking else policy.STATE_TTL
    if (policy.window == 'OPEN' and now - policy.window_at <= ttl
            and policy.close_at is None and policy.choice_kind != 'stat_shard'):
        return '选卡中' if policy.pick and any(policy.window_slots) else '识别中'
    if now - policy.state_at <= policy.STATE_TTL and policy.state.get('state') in ('loading', 'waiting'):
        return '加载中'
    return '运行中'


def badge_size(height):
    scale = max(.85, min(2, height / 1080))
    return round(68 * scale), round(18 * scale)


@lru_cache(maxsize=32)
def badge_logo(size):
    from runtime_paths import ROOT
    icon = ROOT/'resources/logo.ico'
    if not icon.is_file():
        icon = Path(__file__).resolve().parents[1]/'standalone-build/payload/resources/logo.ico'
    with Image.open(icon) as source:
        # The desktop icon is transparent. The in-game tile keeps its dark backing.
        tile = Image.new('RGBA', source.size, '#020912')
        tile.alpha_composite(source.convert('RGBA'))
        return tile.resize((size, size), Image.Resampling.LANCZOS)


@lru_cache(maxsize=32)
def badge_image(label, width, height):
    from panel_tactical import font
    img = Image.new('RGBA', (width, height))
    draw = ImageDraw.Draw(img)
    k = height / 18
    draw.rounded_rectangle((0, -round(4*k), width-1, height-1), radius=round(4*k),
                           fill=(8, 19, 27, 230), outline=(134, 117, 79, 230), width=max(1, round(k)))
    size = round(13*k)
    img.alpha_composite(badge_logo(size), (round(5*k), (height-size)//2))
    ink = (221, 199, 148) if label == '识别中' else (223, 226, 211)
    draw.text((round(23*k), height//2), label, font=font(round(11*k), text=label), fill=ink, anchor='lm')
    return img


@lru_cache(maxsize=1)
def hero_titles():
    from data_snapshot import DATA
    try:
        rows = json.loads((DATA/'mvp-data.json').read_text(encoding='utf-8'))['heroes']
        return {row['id']: row['title'] for row in rows if row.get('title')}
    except (OSError, KeyError, TypeError, ValueError):
        return {}


def _scale(w, h):
    return max(.25, min(h / 2160, w / 2880))


def hud_anchor(position, bounds, size):
    """Each row has its own measured pitch. All X offsets start at the right edge."""
    w, h = bounds
    k = _scale(w, h)
    dx, y = {'entry': (56, 456), 'score': (858, 29), 'fps': (451, 88)}[position]
    return (round(w - dx*k - size[0]/2), round(y*k - size[1]/2))


def _status_text(label, height, color):
    from panel_tactical import font
    mask = Image.new('L', (480, 150))
    ImageDraw.Draw(mask).text((6, 0), label, font=font(104, bold=True, text=label), fill=255)
    mask = mask.crop(mask.getbbox())
    mask = mask.resize((round(height * mask.width / mask.height), height), Image.Resampling.LANCZOS)
    ink = Image.new('RGBA', mask.size, color)
    ink.putalpha(mask)
    return ink


@lru_cache(maxsize=48)
def hud_image(position, label, scale, shape='quest'):
    """Round entry and historical logo variants used by the offline gallery."""
    # 4K full-resolution masters. The letter ink, not font em, sets the icon edge.
    orb = position == 'entry'
    side = 76 if orb else 28 if position == 'score' else 24
    knob = 14 if orb else 10 if position == 'score' else 9
    gap = 8 if position == 'score' else 7
    attached = orb or shape.endswith('-dot')
    kind = 'ring' if orb else shape.split('-')[0]
    ink = _status_text(label, side, (204, 204, 204)) if not orb else None
    width = 84 if orb else side + gap + (0 if attached else gap+knob) + ink.width + 3
    height = 84 if orb else side + 6
    img = Image.new('RGBA', (width, height))
    x, y = (4, 4) if orb else (0, 2)
    emblem = Image.new('RGBA', (side, side))
    draw = ImageDraw.Draw(emblem)
    box = (0, 0, side-1, side-1)
    if kind == 'ring':
        draw.ellipse(box, fill='#08181e', outline='#b59955', width=3 if orb else 2)
        pad = 8 if orb else 3
        logo = badge_logo(side-2*pad).copy()
        mask = Image.new('L', logo.size)
        ImageDraw.Draw(mask).ellipse((0,0,logo.width-1,logo.height-1),fill=255)
        emblem.paste(logo, (pad,pad), mask)
    else:
        pad = 2 if kind == 'quest' else 0
        if pad:
            draw.rectangle(box, fill='#091318', outline='#b0955a', width=2)
        emblem.alpha_composite(badge_logo(side-2*pad), (pad,pad))
    img.alpha_composite(emblem, (x, y))
    if not orb:
        tx = width - ink.width - 2
        shadow = Image.new('RGBA', ink.size, (0, 0, 0))
        shadow.putalpha(ink.getchannel('A'))
        img.alpha_composite(shadow, (tx+1, y+2))
        img.alpha_composite(ink, (tx, y))
    lamp = {'运行中':'#68d698','识别中':'#70c7da','选卡中':'#e3be65'}.get(label,'#68d698')
    left, top = ((side-knob+5, side-knob+5) if orb else
                 (side-knob+2, y+side-knob+2) if attached else (side+gap, y+(side-knob)//2))
    draw = ImageDraw.Draw(img)
    if attached:
        draw.ellipse((left-2,top-2,left+knob+1,top+knob+1), fill='#041116')
    draw.ellipse((left,top,left+knob-1,top+knob-1),fill=lamp)
    if label in ('识别中','选卡中'):
        img = ImageEnhance.Brightness(img).enhance(.46)
    size = (max(1,round(width*scale)), max(1,round(height*scale)))
    return img.resize(size, Image.Resampling.LANCZOS) if img.size != size else img


# 3840 x 2160, measured foreground edges in media/right-hud/tab-img.png.
# Native group start (from right), gap to its neighbour, ink Y, ink height,
# and within-group spacing. The score uses the gap from "4 vs 6" to the sword,
# the FPS row uses "160" to "32ms". Keep a fixed right edge for each status.
_ROWS = {'score': (711, 90, 15, 28, 14), 'fps': (320, 93, 76, 23, 20)}
_LIGHTS = {'运行中': '#68d698', '识别中': '#70c7da', '选卡中': '#e3be65'}


def route_hud_anchor(position, bounds, size):
    if position == 'entry':
        return hud_anchor(position, bounds, size)
    native, gap, top, _, _ = _ROWS[position]
    k = _scale(*bounds)
    _, _, extra, _, pad = _row_geometry(position, k)
    return bounds[0] - round(native*k) - round(gap*k) - size[0] + pad, round(top*k) - pad - extra


def _corner_lamp(image, label, right, bottom, diameter, stroke):
    dot = (right-diameter, bottom-diameter, right-1, bottom-1)
    draw = ImageDraw.Draw(image)
    draw.ellipse((dot[0]-stroke, dot[1]-stroke, dot[2]+stroke, dot[3]+stroke), fill='#041116')
    draw.ellipse(dot, fill=_LIGHTS[label])


def _row_geometry(position, scale):
    _, _, _, h, inner_gap = _ROWS[position]
    ink_h = max(1, round(h*scale))
    # Four additional pixels on BOTH sides of the ink at 2160p. Round the
    # overhang once to preserve the same centre, including odd pixel heights.
    extra = max(1, round(4*scale))
    side = ink_h+2*extra
    return ink_h, side, extra, max(1,round(inner_gap*scale)), max(1,round(3*scale))


@lru_cache(maxsize=48)
def _status_row(position, label, scale):
    """Full square service icon with its own black field and corner indicator."""
    ink_h, side, extra, gap, pad = _row_geometry(position, scale)
    ss = 4
    ink = _status_text(label, ink_h*ss, '#cccccc')
    tw = round(ink.width/ss)
    ink = ink.resize((tw*ss, ink_h*ss), Image.Resampling.LANCZOS)
    width, height = 2*pad+side+gap+tw, 2*pad+side
    image = Image.new('RGBA', (width*ss, height*ss))
    tx, ty = (pad+side+gap)*ss, (pad+extra)*ss
    text_shadow = Image.new('RGBA', ink.size, 'black')
    text_shadow.putalpha(ink.getchannel('A'))
    image.alpha_composite(text_shadow, (tx+round(scale*ss), ty+round(2*scale*ss)))
    image.alpha_composite(ink, (tx, ty))
    # Keep the uncut app tile, including its dark rays. The lamp is drawn over
    # the corner and does not participate in either axis of the alignment.
    image.alpha_composite(badge_logo(side*ss), (pad*ss, pad*ss))
    corner = (pad+side)*ss
    _corner_lamp(image, label, corner, corner, max(3*ss, round(ink_h*ss*.37)),
                 max(2, round(ink_h*ss*.065)))
    image = image.resize((width, height), Image.Resampling.LANCZOS)
    return ImageEnhance.Brightness(image).enhance(.46) if label != '运行中' else image


@lru_cache(maxsize=128)
def _entry_image(label, scale, rune_id):
    from panel_tactical import icon
    rune = icon('aug', rune_id, 144) if rune_id else None
    if rune is None:
        return hud_image('entry', label, scale)
    # Independent from the top row. Keep the original 76px circle at 4K.
    image = Image.new('RGBA', (168, 168))
    draw = ImageDraw.Draw(image)
    draw.ellipse((8, 8, 159, 159), fill='#07151e', outline='#bd9c59', width=5)
    mask = Image.new('L', (144, 144))
    ImageDraw.Draw(mask).ellipse((0, 0, 143, 143), fill=255)
    field = Image.new('RGBA', mask.size, '#07151e')
    field.alpha_composite(rune)
    image.paste(field, (12, 12), mask)
    _corner_lamp(image, label, 162, 162, 28, 4)
    if label != '运行中':
        image = ImageEnhance.Brightness(image).enhance(.46)
    size = max(1, round(84*scale))
    return image.resize((size, size), Image.Resampling.LANCZOS)


def route_hud_image(position, label, scale, route=None, hover=False, expanded=False):
    """The gallery also uses this API. Neither mark has a clickable rectangle."""
    if position == 'entry':
        return _entry_image(label, scale, route[1] if route else None), None
    return _status_row(position, label, scale), None


def _completion_glow(image, frame):
    """Reuse the pick rim and a single soft pulse, preserving the entry's alpha."""
    import numpy as np
    from choice_tier_light import _pulse
    from pick_sparkle import _shape, _TINT

    _, rim, haze, _ = _shape(round(image.width*76/84))
    offset = (rim.shape[0]-image.width)//2
    disc = slice(offset, offset+image.width)
    light = (.84*rim[disc,disc]+.32*haze[disc,disc])*_pulse(frame/24, .28, .116)
    pixels = np.array(image)
    rgb = pixels[:,:,:3]
    gain = np.array(_TINT['gold'],np.float32)/255
    rgb[:] = np.minimum(255, rgb+(255-rgb)*gain*light[:,:,None])
    return Image.fromarray(pixels)


class GameStatusBadge:
    """The score is passive. Only the upper entry disc can open a live playbook."""
    def __init__(self):
        self.panel = self.entry_panel = None
        self.key = self.entry_key = None
        self.ended_at = 0
        self.route = None
        self.entry_enabled = False
        self._completion = None

    def set_route(self, route):
        self.route = route

    def _hide(self):
        self._completion = None
        for panel in (self.panel, self.entry_panel):
            if panel and panel.desired:
                panel.hide()
        self.key = self.entry_key = None

    @staticmethod
    def _paint(panel, old_key, target, bounds, label, position, focused, rune_id=None, clickable=False, frame=None):
        key = (target[0], tuple(target[1]), label, position, clickable, rune_id)
        if frame is not None:
            key = (frame, *key)
        if old_key == key and panel.visible:
            if panel.backgrounded or not focused:
                panel.tick(allow_background=True)
            if panel.visible:
                return key
        scale = _scale(*bounds)
        image = (_entry_image(label, scale, rune_id) if position == 'entry'
                 else _status_row(position, label, scale))
        if frame is not None:
            image = _completion_glow(image, frame)
        panel.target_hwnd, panel.target_rect, panel.target_kind = target
        panel.inline_anchor = route_hud_anchor(position, bounds, image.size)
        panel.view_kind = 'status'
        if clickable:
            # The 84px master contains the 76px disc and a separate status dot.
            # The input window follows the disc, including its circular outline.
            inset = max(1, round(image.width * 4 / 84))
            rect = (inset, inset, image.width-inset, image.height-inset)
            panel.show_image(image, persistent=True, hotspots={'open-book': rect})
        else:
            panel.show_image(image, persistent=True)
        return key

    def update(self, target, policy, now, allowed, *, focused=True, progress=None, show_entry=None):
        self.entry_enabled = False
        label = match_status(policy, now)
        if not allowed or label == '加载中' or (target and target[2] != 'game'):
            self._hide()
            return
        if not target:
            self._completion = None
            for panel in (self.panel, self.entry_panel):
                if panel and panel.desired:
                    panel.tick(allow_background=True)
            return
        _, rect, _ = target
        bounds = (rect[2]-rect[0], rect[3]-rect[1])
        if min(bounds) <= 0:
            self._hide()
            return
        live = (policy.state.get('state') in ('in_game','death')
                and now - policy.state_at <= policy.STATE_TTL
                and (not self.ended_at or policy.state_at > self.ended_at))
        if show_entry is None:
            state_mode = policy.state.get('gameMode')
            is_ranked_queue = policy.state.get('queueId') in (420, 440)
            entry_visible = not is_ranked_queue and state_mode in (None, '', 'KIWI')
        else:
            entry_visible = bool(show_entry)
        rune_id = self.route[1] if live and self.route else None
        if not self.panel:
            from win_overlay import Panel
            self.panel = Panel({}, over_game=True, decorative=True)
            if entry_visible:
                self.entry_panel = Panel({}, over_game=True, decorative=True)
        self.key = self._paint(self.panel, self.key, target, bounds, label, 'score', focused)
        if not entry_visible:
            self._completion = None
            if self.entry_panel and self.entry_panel.desired:
                self.entry_panel.hide()
            self.entry_key = None
            return
        if not self.entry_panel:
            from win_overlay import Panel
            self.entry_panel = Panel({}, over_game=True, decorative=True)
        # A valid route set may still be in auto mode with no rune selected.
        self.entry_enabled = bool(live and focused and self.route is not None
                                  and policy.state.get('gameMode') == 'KIWI' and not policy.suppressed)
        frame = None
        if (self.entry_enabled and rune_id and progress is not None and progress.held
                and policy.window != 'OPEN' and policy.pick is None and policy.close_at is None):
            if self._completion and self._completion[:3] != (progress, progress.main, rune_id):
                self._completion = None
            if self._completion is None and progress.take_completion() == rune_id:
                from choice_glow_hud import animations_enabled
                from panel_tactical import icon
                if animations_enabled() and icon('aug', rune_id, 144) is not None:
                    self._completion = (progress, progress.main, rune_id, now)
            if self._completion:
                elapsed = now-self._completion[3]
                if 0 <= elapsed < .70:
                    frame = int(elapsed*24)
                else:
                    self._completion = None
        else:
            self._completion = None
        self.entry_key = self._paint(self.entry_panel, self.entry_key, target, bounds, label,
                                     'entry', focused, rune_id, self.entry_enabled, frame)

    def take_book_click(self):
        panel = self.entry_panel
        if not panel or not panel.visible:
            return False
        if not self.entry_enabled:
            panel.take_actions()
            return False
        panel.tick(allow_background=True)
        return 'open-book' in panel.take_actions()

    def close(self):
        self._completion = None
        for panel in (self.panel, self.entry_panel):
            if panel:
                panel.close()
        self.panel = self.entry_panel = self.key = self.entry_key = None
