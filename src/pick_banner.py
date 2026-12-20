"""Candidate pick 01. Local geometry starts at game y=0, not at the Tab rail."""
from functools import lru_cache

import numpy as np
from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageEnhance, ImageFilter

from banner_disc import platter
import game_playbook as gp
import panel_tactical as ui
from single_line import fit_label
from route_progress import credit_label


# Native coordinates at 1080p. Keep the rail at the portrait equator.
PICK_BODY = 131
PICK_BOTTOM = 179
PICK_GAP = 13
PICK_DIAMETER = 86

_PALETTE = {
    'neutral': ('#7c8889', '#0c181e', '#081217'),
    'silver': ('#bfd0dc', '#1b2b32', '#0a171e'),
    'gold': ('#d5ac61', '#29261b', '#111616'),
    'prismatic': ('#b6a9cd', '#18222f', '#0b141f'),
}
# Low and high stops of the decorative spectrum. Rune rims keep their own rarity.
_SPECTRUM = {
    'prismatic': ((142, 74, 223), (73, 225, 223)),
    'gold': ((197, 125, 40), (255, 235, 151)),
    'silver': ((142, 165, 192), (238, 248, 255)),
    'neutral': ((102, 127, 132), (180, 199, 204)),
}


@lru_cache(maxsize=4)
def _waves(paint):
    low, high = _SPECTRUM[paint]
    bars = Image.new('RGBA', (460, 72))
    pen = ImageDraw.Draw(bars)
    for i, height in enumerate((14, 22, 28, 24, 35, 42, 31, 36, 24, 28, 18, 10)):
        for j in range(height):
            f = j / height
            rgb = tuple(int(a + (b-a)*f) for a,b in zip(low, high))
            alpha = int(222*(1-.32*f)*(1-f**4)*(1-.65*(i/11)**4))
            for sign in (-1, 1):
                x = 230 + sign*(89 + 11*i)
                pen.line((x-3, 71-j, x+3, 71-j), fill=(*rgb, alpha))
    return bars.filter(ImageFilter.GaussianBlur(5)), bars


_RARITY = {'kGold': 'gold', 'kSilver': 'silver', 'kPrismatic': 'prismatic'}


def offer_paint(offer_ids, count):
    """Require a complete deal. Slot matches omit non-route cards and cannot prove tier."""
    if not offer_ids or len(offer_ids) != count or count not in (3, 4):
        return 'neutral'
    catalog = ui.data.choice_catalog()
    tiers = {_RARITY.get(catalog.get(i, {}).get('rarity')) for i in offer_ids}
    return next(iter(tiers)) if len(tiers) == 1 and None not in tiers else 'neutral'


@lru_cache(maxsize=8)
def _ground(width, paint, height=138):
    metal, shade, base = _PALETTE[paint]
    strip = Image.new('RGBA', (1, 2))
    strip.putpixel((0, 0), ImageColor.getrgb(shade))
    strip.putpixel((0, 1), ImageColor.getrgb(base))
    strip = strip.resize((width*2, 2*height), Image.Resampling.BILINEAR)
    colors = ['#8ac6ce', '#bda6dd', '#dfceaa', '#bda6dd', '#8ac6ce'] if paint == 'prismatic' else [metal]
    edge = Image.new('RGBA', (len(colors), 1))
    for i, color in enumerate(colors):
        ImageDraw.Draw(edge).point((i, 0), fill=color)
    edge = edge.resize((width*2, 3), Image.Resampling.BILINEAR)
    strip.paste(edge, (0, 0))
    strip.paste(edge, (0, 2*height-3))
    mask = Image.new('L', (width*2, 1), 255)
    for x in range(280):
        mask.putpixel((x, 0), round(255*x/280))
        mask.putpixel((width*2-1-x, 0), round(255*x/280))
    strip.putalpha(mask.resize(strip.size))
    return strip


class _Banner:
    """Draw at 2x reference resolution, then resample the complete composition once."""
    scale = 2

    @staticmethod
    def s(x):
        return round(2*x)

    def __init__(self, width, paint, *, surface=None, bottom=174, show_lights=True):
        if surface is None:
            surface = _ground(width, paint)
        self.height = surface.height / 2
        self.top = bottom - self.height
        self.image = Image.new('RGBA', (2*width, self.s(bottom)))
        self.image.paste(surface, (0, self.s(self.top)))
        self.draw = ImageDraw.Draw(self.image)
        self.paint = paint
        self.metal = _PALETTE[paint][0]
        self.starred = []
        self.show_lights = show_lights

    def label(self, x, y, text, size, ink, room, rid=None, *, min_size=14):
        while size > min_size and gp._label_width(text, size, 2) > room:
            size -= 1
        text = fit_label(text, room, lambda s: gp._label_width(s, size, 2), rune_id=rid)
        font = ui.font(size*2, bold=True, text=text)
        self.draw.text((self.s(x), self.s(y)), text, fill=ink, font=font, anchor='mm',
                       stroke_width=2, stroke_fill='#000a12')

    def disk(self, x, y, size, kind, rid, metal):
        d = self.s(size)
        pos = self.s(x)-d//2, self.s(y)-d//2
        self.draw.ellipse((*pos, pos[0]+d-1, pos[1]+d-1), fill='#020a12', outline=metal, width=3)
        icon = ui.icon(kind, rid, d-6)
        if icon is not None:
            art = icon.copy()
            circle = Image.new('L', art.size)
            ImageDraw.Draw(circle).ellipse((0, 0, d-7, d-7), fill=255)
            art.putalpha(ImageChops.multiply(art.getchannel('A'), circle))
            self.image.alpha_composite(art, (pos[0]+3, pos[1]+3))

    def credit(self, x, route, y=147, *, name_color=ui.CREDIT_NAME):
        label = credit_label(route)
        if not label:
            return False
        for size in (15, 14, 13):
            font = ui.font(self.s(size), text=label)
            if font.getlength(label) <= self.s(204):
                ui.draw_credit(self.draw, (self.s(x),self.s(y)), label, font, name_color, stroke=2)
                return True
        return False

    def record(self, x, hero, *, rail):
        cx, cy = self.s(x), self.s(rail)
        for layer in _waves(self.paint):
            self.image.alpha_composite(layer, (cx-230, cy-72))
        self.image.alpha_composite(platter(self.metal), (cx-91, cy-91))
        rim = '#756979' if self.paint == 'prismatic' else self.metal
        self.disk(x, rail, 60, 'hero', hero, rim)

    def rune(self, rune, x, y, size, hits, held):
        rid = rune['id']
        owned = rid in held
        skip = rid == 3123 and 1048 in held and not owned
        hit = rid in hits and not owned and not skip
        ink = '#7adcc7' if owned else '#ffdf87' if hit else ui.QUIET if skip else ui.IVORY
        tier = rune.get('tier') or self.paint
        rim = ink if owned else ui.RARITY.get(tier, self.metal)
        if hit and self.show_lights:
            self.starred.append((rid, x, y, size, tier))
            light = ui.RARITY.get(tier, (208, 222, 239, 255))
            glow = Image.new('RGBA', (size*2+80,)*2)
            ImageDraw.Draw(glow).ellipse((40, 40, size*2+40, size*2+40), fill=(*light[:3], 214))
            self.image.alpha_composite(glow.filter(ImageFilter.GaussianBlur(13)),
                                       (self.s(x)-size-40, self.s(y)-size-40))
        self.disk(x, y, size, 'aug', rid, rim)
        if owned:
            gp._tick(self, x+size*.2, y+size*.16, 12)
        elif hit and self.show_lights:
            a, b = self.s(x-size*.36), self.s(y-size*.36)
            self.draw.polygon([(a+dx, b+dy) for dx, dy in
                               [(0,-12),(3,-3),(12,0),(3,3),(0,12),(-3,3),(-12,0),(-3,-3)]],
                              fill=tuple((v+3*255)//4 for v in light[:3]))
        return ink

    def wing(self, center, span, items, core, hits, held):
        # Re-space the rows inside a shorter panel without shrinking the artwork.
        def row(y):
            return self.top + (y-36)*self.height/138

        self.label(center, row(59), '核心符文' if core else '备选符文', 17, '#d2c399', span)
        n = len(items)
        names = {3078:'鼓声暴起', 1336:'升级无尽'}
        labels = []
        for rune in items:
            name = names.get(rune['id'], rune['name'])
            skill = rune.get('skill')
            if not skill and rune.get('spellIcon') == 'scene-assets/draven-r.png' and rune.get('spellName') == '冷血追命':
                skill = 'R'
            if skill in ('Q','W','E','R'):
                name += ' ' + skill
            labels.append(name)
        if core or n <= 3:
            size = [0, 56, 51, 46, 46][n]
            step = span * [0, 1, .36, .32, .25][n]
            for i, rune in enumerate(items):
                x = center + (i-(n-1)/2)*step
                ink = self.rune(rune, x, row(104), size, hits, held)
                self.label(x, row(121+size/2), labels[i], 18, ink, step-5, rune['id'])
            return
        split = (n+1)//2
        for start, end, y in [(0, split, row(96)), (split, n, row(141))]:
            count = end-start
            size, font, gap = (34, 17, 34 if count==2 else 18)
            if count == 4:
                size, font, gap = (29, 15, 10) if span < 500 else (29, 17, 22)
            widths = [gp._label_width(name, font, 2) for name in labels[start:end]]
            budget = span - count*(size+6) - (count-1)*gap
            for j in sorted(range(count), key=widths.__getitem__):
                widths[j] = min(widths[j], budget/count)
                budget -= widths[j]
                count -= 1
            total = sum(widths)+(end-start)*(size+6+gap)-gap
            x = center-total/2
            for i, room in enumerate(widths, start):
                ink = self.rune(items[i], x+size/2, y, size, hits, held)
                self.label(x+size+6+room/2, y, labels[i], font, ink, room, items[i]['id'])
                x += room+size+6+gap


def deal_span(count):
    """Full horizontal span and center column in 1080p units."""
    if count not in (3, 4):
        raise ValueError('Expected a three/four-card deal')
    return (1432, 220) if count == 3 else (1800, 238)


@lru_cache(maxsize=8)
def _veil_layers(count, paint):
    """Cache geometry and the non-capture fallback only. Coordinates are at 1080p."""
    width, _ = deal_span(count)
    y, x = np.ogrid[PICK_BOTTOM-PICK_BODY:PICK_BOTTOM, :width]
    half = 554 if count == 3 else 738
    horizontal = np.clip((half + 54 - abs(x + .5 - width/2)) / 54, 0, 1)
    vertical = np.interp(y, [57, 80, 173, PICK_BOTTOM], [0, 1, 1, 0])
    mask = Image.fromarray(np.rint(horizontal * vertical * 255).astype('uint8'))
    rim = np.interp(y, [84, 139, PICK_BOTTOM], [0, .25, .68])
    mix = Image.fromarray(np.rint(rim * 255).astype('uint8')).resize(mask.size)

    # A quiet colour wash remains available if a capture is unsafe or unavailable.
    colors = np.array([(51, 66, 83), (16, 32, 45), (46, 57, 78)])
    glow = {'gold': (144, 103, 66), 'silver': (72, 127, 143),
            'prismatic': (103, 91, 145), 'neutral': (67, 100, 115)}[paint]
    dx = (x - width/2 + (184 if count == 3 else 0)) % 368 - 184
    light = np.maximum(0, 1 - np.hypot(dx, y-217) / 147)
    fallback = np.empty((PICK_BODY, width, 3), dtype='uint8')
    for i, tint in enumerate(glow):
        base = np.interp(y, [62, 135, PICK_BOTTOM], colors[:, i])
        fallback[:, :, i] = base + (tint-base) * light

    # Darken the type independently of the feathered edges and the scene colour.
    u = np.minimum(x, width-1-x) * 100 / (width-1)
    alpha = np.interp(u, [0, 6, 18, 30, 39, 46, 50], [0, .45, .62, .60, .50, .43, .40])
    wash = alpha * .66 * np.interp(y, [48, 74, 148, 178], [.86, 1, .96, .64])
    axis = np.exp(-((x-width/2)/95)**4 - ((y-139)/40)**4)
    wash += (.70 - wash) * axis
    wash = Image.fromarray(np.rint(wash * 255).astype('uint8'))
    border = _ground(width, paint, PICK_BODY).resize(mask.size, Image.Resampling.BOX)
    return mask, mix, Image.fromarray(fallback), wash, border


def _reflected_light(samples, mix, fallback):
    if not samples or len(samples) != 2 or not all(isinstance(s, Image.Image) for s in samples):
        return fallback
    # Only the two narrow bands outside the tip row enter the reflection.
    width = mix.width // 2
    upper, lower = samples
    upper = upper.convert('RGB').resize((width, 39), Image.Resampling.BILINEAR)
    lower = lower.convert('RGB').resize((width, 90), Image.Resampling.BILINEAR)
    if upper.getbbox() is None or lower.getbbox() is None:
        return fallback
    scene = Image.new('RGB', lower.size)
    scene.paste(upper)
    scene.paste(upper.transpose(Image.Transpose.FLIP_TOP_BOTTOM), (0, 39))
    scene.paste(upper, (0, 78))

    def diffuse(strip, radius, gain, saturation):
        blurred = strip.filter(ImageFilter.GaussianBlur(radius))
        tinted = ImageEnhance.Color(blurred).enhance(saturation)
        return tinted.point([min(166, round(v * gain)) for v in range(256)] * 3)

    reflected = Image.blend(diffuse(scene, 2, 1.6, .78), diffuse(scene, 15, 1.45, .64), .56)
    bottom = diffuse(lower, 7, .89, .78)
    region = (0, (PICK_BOTTOM-PICK_BODY)//2, width, 90)
    return Image.composite(bottom.crop(region).resize(mix.size, Image.Resampling.BILINEAR),
                           reflected.crop(region).resize(mix.size, Image.Resampling.BILINEAR), mix)


def _ambient_body(count, paint, samples, ink):
    mask, mix, fallback, wash, border = _veil_layers(count, paint)
    body = _reflected_light(samples, mix, fallback).convert('RGBA')
    body.putalpha(mask)
    top = 2 * (PICK_BOTTOM-PICK_BODY)
    field = ink.crop((0, top, ink.width, ink.height)).getchannel('A')
    field = field.resize((mask.width//2, 66), Image.Resampling.BOX)
    cover = field.filter(ImageFilter.GaussianBlur(6.5)).point(lambda a: min(255, a*255/68))
    alpha = Image.composite(Image.new('L', mask.size, 179), wash,
                            cover.resize(mask.size, Image.Resampling.BILINEAR))
    # Keep the two fine rules out of the reflection. The lower one fades at the axis.
    for row, stops, values in [(0, [0, 8, 27, 50], [0, 184, 217, 198]),
                               (PICK_BODY-1, [0, 6, 27, 43], [0, 146, 182, 0])]:
        x = np.arange(mask.width)
        u = np.minimum(x, mask.width-1-x) * 100 / (mask.width-1)
        alpha.paste(Image.fromarray(np.interp(u, stops, values)[None, :].astype('uint8')), (0, row))
    tint = border.copy()
    tint.putalpha(alpha)
    body.alpha_composite(tint)
    return body


def render_pick_banner(routes, index, width, scale, height_limit, columns, slot_matches,
                       progress=None, *, offer_ids=(), paint='auto', ambient_samples=None, show_lights=True):
    """Return RGBA and local half-open prev/next hit boxes, like game_playbook.render.

    Supply a centered lane of 1432/1800 by 179 reference pixels. The caller can
    keep the existing renderer for details, hidden groups and unsupported data.
    """
    count = len(columns or slot_matches or offer_ids or ()) or 3
    if not routes or count not in (3, 4):
        raise ValueError('Expected a route and a three/four-card deal')
    index %= len(routes)
    route = progress.route(index) if progress else routes[index]
    core, backup = gp._distinct_runes(route)
    if not (1 <= len(core) <= 4 and len(backup) <= 8):
        raise ValueError('Unsupported rune counts')
    span, center = deal_span(count)
    z = min(scale, width/span, height_limit/PICK_BOTTOM if height_limit is not None else scale)
    if z < .45:
        raise ValueError('Insufficient room for the pick banner')
    if paint == 'auto':
        paint = offer_paint(offer_ids, count)
    if paint not in _PALETTE:
        raise ValueError('Unsupported paint')
    held = progress.held if progress else frozenset()
    hits = {m.rune_id for m in slot_matches if m and any(i==index for i,_ in m.routes)}
    card = _Banner(span, paint, surface=Image.new('RGBA', (2*span, 2*PICK_BODY)),
                   bottom=PICK_BOTTOM, show_lights=show_lights)
    x = span/2
    wing = x-center/2-(159 if count==3 else 185)
    for side, items in [(-1, core), (1, backup)]:
        if items:
            card.wing(x+side*(wing+center)/2, wing-10, items, side==-1, hits, held)
    card.record(x, route.get('heroId'), rail=card.top+.5)
    title = route['title'].removesuffix(route.get('hero','')) or route['title']
    title_y = 125
    card.credit(x, route, y=152)
    card.label(x, title_y, title, 24, '#d7c693', center-68, min_size=16)
    spots = gp._Buttons()
    # Bind light to the actual rendered centres, including short backup rows.
    # These are display coordinates, never extra buttons.
    spots.starred = tuple((rid, round(x*z), round(y*z), round(size*z), tier)
                          for rid, x, y, size, tier in card.starred)
    if len(routes)>1:
        for direction, key in [(-1,'prev'), (1,'next')]:
            pos = x+direction*(center/2-17)
            gp._chevron(card, pos, title_y, direction, '#cab783', 6)
            spots[key] = tuple(round(t*z) for t in (pos-17, title_y-17, pos+17, title_y+17))
    body = _ambient_body(count, paint, ambient_samples, card.image)
    result = Image.new('RGBA', card.image.size)
    result.paste(body.resize((span*2, PICK_BODY*2), Image.Resampling.BILINEAR), (0, card.s(card.top)))
    result.alpha_composite(card.image)
    return result.resize((round(span*z), round(PICK_BOTTOM*z)), Image.Resampling.LANCZOS), spots
