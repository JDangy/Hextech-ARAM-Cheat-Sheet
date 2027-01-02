"""Current champion rune readings and the D1 playbook anchored to the right opponent column."""
from functools import lru_cache
from math import ceil, sqrt
import re

from PIL import Image, ImageChops, ImageDraw, ImageOps

import panel_design as data
import panel_tactical as ui
from game_playbook import _champion_routes, _distinct_runes
from route_progress import credit_label
from single_line import fit_label, rune_label_candidates


TOP = 502
TIERS = ('prismatic', 'gold', 'silver')
RUNES_PER_TIER = 3
RUNE_TEXT_SIZE = 15
TIER_BACKGROUNDS = {'prismatic': '#302648', 'gold': '#3b2a11', 'silver': '#1d303c'}
RUNE_LAYOUTS = {
    'columns': '三档底色',
    'shelves': '档题上置',
    'lead': '三列齐左',
}


def _area(canvas, *box):
    return tuple(canvas.s(v) for v in box)


def rune_controls(scale, bench=False):
    if bench:
        return {'draft-bench-toggle': tuple(round(v*scale) for v in (80, 69, 202, 93))}
    return {}


def draw_runes(c, event, hero_name, layout='columns'):
    groups = (event.get('winrate') or {}).get('topRanked') or {}
    heading = fit_label(hero_name or '当前英雄', 90, lambda t: c.text_width(t, RUNE_TEXT_SIZE, True))
    c.text(14, TOP+6, heading, RUNE_TEXT_SIZE, ui.IVORY, True)
    c.text(23+c.text_width(heading, RUNE_TEXT_SIZE, True), TOP+6, '符文参考', RUNE_TEXT_SIZE, ui.BRASS, True)
    c.text(345, TOP+8, '同档胜率差（PT）', 12, '#d4d9d5', True, right=True)
    measure_name = lambda text: c.text_width(text, RUNE_TEXT_SIZE, True)
    first_x = 14 if layout == 'shelves' else 49
    cell_width = (346-first_x)/RUNES_PER_TIER
    icon_size = 24
    for index, tier in enumerate(TIERS):
        y = TOP + 31 + 59*index
        tone = ui.RARITY[tier]
        rows = ((groups.get(tier) or {}).get('rows') or [])[:RUNES_PER_TIER]
        start = first_x + (RUNES_PER_TIER - len(rows))*cell_width/2
        if layout == 'columns':
            ramp = Image.linear_gradient('L').transpose(Image.Transpose.ROTATE_90)
            row = ImageOps.colorize(ramp.resize((c.s(344), c.s(57))), TIER_BACKGROUNDS[tier], '#0d1c26')
            c.image.paste(row, (c.s(8), c.s(y-1)))
            for col in range(len(rows)):
                x = start + col*cell_width
                c.draw.line(_area(c, x, y+7, x, y+48), fill='#3c3b3c', width=max(1, c.s(.8)))
        if layout == 'shelves':
            c.text(14, y-1, data.TIERS[tier], 11, tone, True)
            c.line(y+5, 45, 345)
            content_y = y+14
        else:
            if index and layout != 'columns':
                c.line(y-6, 14, 345)
            c.text(14, y+21, data.TIERS[tier], 12, tone, True)
            content_y = y+3
        # Ranked rows have already passed the ordinary-pool and sample checks.
        for slot, row in enumerate(rows):
            x = start + cell_width*slot
            value = row.get('deltaTierMean')
            label = data.points(value)
            color = ui.MUTED if label == '—' or not value else (ui.POS if value > 0 else ui.NEG)
            group_width = icon_size+6+c.text_width(label, RUNE_TEXT_SIZE, True, True)
            left = x+(cell_width-group_width)/2 if layout == 'columns' else x+4
            icon = ui.icon('aug', row.get('id'), c.s(icon_size))
            if icon is not None:
                c.image.alpha_composite(icon, (c.s(left), c.s(content_y)))
            c.text(left+icon_size+6, content_y+6, label, RUNE_TEXT_SIZE, color, True, numeric=True)
            name = fit_label(row.get('name') or '—', cell_width-8, measure_name, rune_id=row.get('id'))
            if name.endswith('…'):
                name = name[:-1].rstrip(' ·!！、：，。')+'…'
            name_x = x+(cell_width-measure_name(name))/2 if layout == 'columns' else left
            c.text(name_x, content_y+27, name, RUNE_TEXT_SIZE, ui.IVORY, True)


D1_WIDTH = 307
# Keep a constant right-hand anchor. Only the selected route expands, in
# place, with the next available route immediately below its actual content.
_ACTIVE, _FOLDED = 35, 27
_GAP = 4


@lru_cache(maxsize=48)
def _medal_face(size, style):
    # The Claude layout uses a filled metal disc for route buttons and an
    # open, tier-coloured rim over a dark inset for each rune in the book.
    mask = Image.new('L', (size, size))
    ImageDraw.Draw(mask).ellipse((0, 0, size-1, size-1), fill=255)
    if style == 'prismatic':
        colors = [(231, 166, 255), (127, 216, 255), (198, 245, 213),
                  (255, 201, 240), (178, 140, 255), (231, 166, 255)]
        face = Image.new('RGB', mask.size)
        draw = ImageDraw.Draw(face)
        for i in range(90):
            a, b = colors[i//18:i//18+2]
            tint = tuple(round(u+(v-u)*(i%18)/18) for u, v in zip(a, b))
            draw.pieslice((0, 0, size-1, size-1), 110+4*i, 114+4*i, fill=tint)
    else:
        palette = {
            'button': ('#f0d797', '#785a28', '#c8aa6e'),
            'gold': ('#f0d797', '#a07a35', '#f0d797'),
            'silver': ('#eef3f6', '#7f8d96', '#dfe7ec'),
        }
        top, mid, bottom = palette.get(style, palette['gold'])
        # A 160-degree CSS gradient sampled over the full circle. Rotating
        # a square bitmap would leave flat, unlit wedges at the diagonals.
        light = Image.linear_gradient('L').transform(
            mask.size, Image.Transform.AFFINE, (0, 0, 128, 68/size, 187/size, 0),
            resample=Image.Resampling.BILINEAR)
        face = ImageOps.colorize(light, top, bottom, mid=mid, midpoint=148)
    face.putalpha(mask)
    return face


def _ring(c, rune, x, y, size, *, button=False):
    style = 'button' if button else rune.get('tier')
    c.image.alpha_composite(_medal_face(c.s(size), style), (c.s(x), c.s(y)))
    inset = 3 if button else 2
    if not button:
        c.draw.ellipse(_area(c, x+inset, y+inset, x+size-inset, y+size-inset),
                       fill='#0b1418')
    art = ui.icon('aug', rune.get('id'), c.s(size-2*inset))
    if art is not None:
        badge = art.copy()
        mask = Image.new('L', badge.size)
        ImageDraw.Draw(mask).ellipse((0, 0, badge.width-1, badge.height-1), fill=255)
        badge.putalpha(ImageChops.multiply(badge.getchannel('A'), mask))
        c.image.alpha_composite(badge, (c.s(x+inset), c.s(y+inset)))


# Reference client 1226 x 692. The 1497 x 846 workbench crop starts at (423,117)
# and the runtime panel sits 34 px below the top, flush with the right edge.
# One circle clears all three chroma controls, including the uppermost button.
_RIM_RIGHT = 750 * 1226 / 1497
_RIM_Y = 344 * 692 / 846 - 34
_RIM_RADIUS = 394 * 1226 / 1497
_MARGIN = 12


def _span(y, height=0):
    """Narrowest distance from the rim to the right edge for a whole line."""
    dy = max(y-_RIM_Y, _RIM_Y-y-height, 0)
    return _RIM_RIGHT - sqrt(max(0, _RIM_RADIUS**2 - dy**2))


def team_rank_edges(width, height):
    """Row centers and right edges mirrored from the opponent guide's rim.

    Tall/wide clients use the actual row height and the smaller scale for
    the lateral inset. All values returned are client-local physical pixels.
    """
    if width <= 0 or height <= 0:
        return ()
    scale = min(width/1226, height/692)
    edges = []
    for i in range(5):
        center = (160 + 96*i)*692/861
        # The guide starts 34 units below the client title. Keep both the
        # top and bottom of the number outside the center artwork.
        limit = _span(center-34-10,20) - 5
        edges.append((round(limit*scale),round(center*height/692)))
    return tuple(edges)


def _body_frame(c, top, bottom):
    # Punch one supersampled circular cutout through the body. This never
    # rounds an x coordinate per line or cuts into neighbouring title strips.
    frame = Image.new('RGBA', (c.image.width, c.s(bottom)-c.s(top)), '#010a13')
    draw = ImageDraw.Draw(frame)
    ink, stroke = '#957442', max(1, c.s(1.15))
    draw.rectangle((0, 0, frame.width-1, frame.height-1), outline=ink, width=stroke)
    # Anchor to the physical right edge, including at fractional DPI. Pillow
    # draws strokes inside an inclusive pixel box, so grow it by the stroke.
    cx, cy = frame.width-_RIM_RIGHT*c.scale, _RIM_Y*c.scale-c.s(top)
    r = _RIM_RADIUS*c.scale+stroke
    draw.ellipse((round(cx-r), round(cy-r), round(cx+r)-1, round(cy+r)-1), fill=(0, 0, 0, 0),
                 outline=ink, width=stroke)
    c.image.alpha_composite(frame, (0, c.s(top)))


def _section_title(c, y, title, count=None):
    x = c.w-_span(y, 21)+_MARGIN
    c.text(x, y, title, 13, ui.BRASS, True)
    line_start = x + c.text_width(title, 13, True) + 8
    line_end = c.w - (44 if count is not None else _MARGIN)
    fade = Image.linear_gradient('L').transpose(Image.Transpose.ROTATE_90)
    rule = ImageOps.colorize(fade.resize((c.s(line_end-line_start), c.s(1))), '#785a28', '#091116')
    c.image.alpha_composite(rule.convert('RGBA'), (c.s(line_start), c.s(y+7)))
    if count is not None:
        c.text(c.w-_MARGIN, y+1, f'{count} 个', 12, '#8f897c', right=True)


def _rune_lines(c, rune, room, size):
    """Prefer an intact name; reserve two lines even for short labels."""
    for name in rune_label_candidates(rune.get('name'), rune.get('id')):
        if c.text_width(name, size, True) <= room:
            return [name]
        candidates = []
        for i in range(2, len(name)-1):
            left, right = name[:i].rstrip(), name[i:].lstrip()
            if (len(left) < 2 or len(right) < 2 or left[-1] in '（【'
                    or right[0] in '，。！？：、；）】%·-…'):
                continue
            a, b = c.text_width(left, size, True), c.text_width(right, size, True)
            if max(a, b) <= room:
                boundary = left.endswith(('的', '：', '，', '、', '-')) or ' ' in name[i-1:i+1]
                candidates.append((abs(a-b) - (2.5*size if boundary else 0), -a, [left, right]))
        if candidates:
            return min(candidates)[2]
    return []


def _draw_group(c, group, label, top, columns, height, size, font_size):
    if not group:
        return
    _section_title(c, top, label, len(group))
    # Split the last two rows evenly (4 → 2+2, 7 → 3+2+2).
    offset = 0
    y = top + 17
    while offset < len(group):
        remaining = len(group)-offset
        count = ceil(remaining / ceil(remaining/columns))
        span = _span(y, height)
        step = (span-2*_MARGIN+5)/columns
        for col, rune in enumerate(group[offset:offset+count]):
            x = c.w-span+_MARGIN+col*step
            _ring(c, rune, x, y+(height-size)/2, size)
            lines = _rune_lines(c, rune, step-size-9, font_size)
            leading = height/2
            text_y = y+(height-len(lines)*leading)/2+1
            for n, line in enumerate(lines):
                c.text(x+size+4, text_y+n*leading, line, font_size,
                       ui.IVORY if columns == 2 else '#d8cfb8', True)
        offset += count
        y += height


def _plan_lines(text, room, size, scale):
    # Keep number/unit pairs, skill keys, brackets and punctuation together.
    words = re.findall(r'[（【「『《]?(?:[+-]?\d+(?:\.\d+)?(?:[%％秒层次件级点])?|[A-Za-z]+|.)[。！？、，：；）】」』》]*', text)
    face = ui.font(round(scale*size), text=text)
    rows = [[]]
    for word in words:
        if face.getlength(word) > room*scale:
            return []
        if face.getlength(''.join(rows[-1])+word) > room*scale:
            rows.append([])
        rows[-1].append(word)
    if len(rows) > 1 and len(''.join(rows[-1]).strip()) == 1 and len(rows[-2]) > 1:
        if face.getlength(rows[-2][-1]+rows[-1][0]) <= room*scale:
            rows[-1].insert(0, rows[-2].pop())
    return [''.join(row) for row in rows]


def _plan(route, top, scale):
    span = _span(top, 3*14)
    for field, limit in (('summary', 3), ('preview', 2)):
        text = (route.get(field) or '').strip()
        if not text:
            continue
        lines = _plan_lines('玩法　'+text, span-2*_MARGIN, 12, scale)
        if lines and len(lines) <= limit:
            return [(top+i*14, span, line) for i, line in enumerate(lines)]
    return []


def _draw_header(c, entry, y, active):
    hh = _ACTIVE if active else _FOLDED
    header_w = min(c.w, 304, int(_span(y, hh)))
    offset = c.w-header_w
    ramp = Image.linear_gradient('L').transpose(Image.Transpose.ROTATE_90)
    ramp = ramp.resize((c.image.width-c.s(offset), c.s(hh)))
    end_tone = '#3a2f18' if active else '#1e2328'
    face = ImageOps.colorize(ramp, '#1e2328', end_tone).convert('RGBA')
    face.putalpha(ramp.point(lambda v: min(241 if active else 219, v*3)))
    c.image.alpha_composite(face, (c.s(offset), c.s(y)))
    if active:
        c.rect((c.w-3, y, c.w, y+hh-1), fill='#c8aa6e', radius=0)
    size = 30 if active else 24
    # The medal centres stay in one column when a different route opens.
    medal_x = c.w-23-size/2
    runes = entry.get('runes') or entry.get('backup') or ()
    if runes:
        _ring(c, runes[0], medal_x, y+(hh-size)/2, size, button=True)
    end = medal_x-12
    room = end-offset-6
    title = entry.get('title')
    byline = credit_label(entry)
    credit_size = 12 if active else 11
    title_size = 17 if active else 13
    ink = '#ffe39f' if active else ui.IVORY
    if title:
        measure = lambda value: c.text_width(value, title_size, True)
        if byline:
            # Reserve the credit first, keeping room for a recognisable title.
            byline = fit_label(byline, room-6-min(4*title_size, measure(' '.join(title.split()))),
                               lambda value: c.text_width(value, credit_size))
        reserve = c.text_width(byline, credit_size)+6 if byline else 0
        name = fit_label(title, room-reserve, measure)
        for value, right, fs, color, bold in ((name,end-reserve,title_size,ink,True),
                                              (byline,end,credit_size,ui.CREDIT_NAME,False)):
            if value:
                face = c.text_font(fs,bold,False,value)
                height = face.getbbox(value,anchor='lt')[3]/c.scale
                c.text(right, y+(hh-height)/2, value, fs, color, bold, right=True,
                       stroke=.32 if active and bold else 0, stroke_fill='#856c3d')
    else:
        core, backup = _distinct_runes(entry)
        counts = [('核心', len(core)), ('备选', len(backup)), ('成装', len(entry.get('items') or ()))]
        label = ' · '.join(f'{key} {n}' for key, n in counts if n)
        if label:
            c.text(end, y+(hh-title_size)/2, label, title_size, ink, True, right=True)
    return offset, y, c.w, y+hh


def _draw_gear(c, gear, top):
    gear_y = top+20
    _section_title(c, top, '成装')
    x0 = c.w-_span(gear_y, 24)+_MARGIN
    for pos, item in enumerate(gear):
        if not item or not item.get('id'):
            continue
        x = x0+pos*28
        art = ui.icon('item', item['id'], c.s(22))
        if art is not None:
            c.rect((x, gear_y, x+24, gear_y+24), '#10171c', radius=0, outline='#8c7549')
            c.image.alpha_composite(art, (c.s(x+1), c.s(gear_y+1)))
        elif item.get('name'):
            name = fit_label(item['name'], 40, lambda s: c.text_width(s, 10))
            for line, part in enumerate((name[:2], name[2:])):
                if part:
                    c.text(x+1, gear_y+2+line*11, part, 10, ui.IVORY, max_width=22)


def render_right(hero, index, scale):
    routes = _champion_routes(hero)
    if not routes or scale <= 0:
        return None
    index %= len(routes)
    route = routes[index]
    core, backup = _distinct_runes(route)
    output_scale = min(4, scale)
    draw_scale = max(2, output_scale)
    w = ceil(max(D1_WIDTH, _span(_FOLDED+_GAP)))
    body_top = index*(_FOLDED+_GAP)+_ACTIVE+_GAP
    y = body_top+8
    sections = []
    for group, label, cols, row_h, size, font_size in (
            (core, '核心符文', 2, 28, 22, 13), (backup, '备选符文', 3, 24, 18, 12)):
        if group:
            sections.append((group, label, y, cols, row_h, size, font_size))
            y += 17 + ceil(len(group)/cols)*row_h + _GAP
    gear = route.get('items') or ()
    gear_top = y if any(item and item.get('id') for item in gear) else None
    if gear_top is not None:
        y += 44 + _GAP
    plan = _plan(route, y, draw_scale)
    body_end = y + len(plan)*14 + (7 if plan else 3)
    h = body_end + (len(routes)-index-1)*(_FOLDED+_GAP)
    c = ui.Canvas(w, h, draw_scale)
    c.image.paste((0, 0, 0, 0), (0, 0, *c.image.size))
    hits = {}
    y = 0
    for i, entry in enumerate(routes):
        rect = _draw_header(c, entry, y, i == index)
        if len(routes) > 1:
            hits['draft-route-'+str(i)] = tuple(round(v*output_scale) for v in rect)
        y = (body_end if i == index else rect[3])+_GAP

    _body_frame(c, body_top, body_end)
    for section in sections:
        _draw_group(c, *section)
    if gear_top is not None:
        _draw_gear(c, gear, gear_top)
    for y, span, line in plan:
        c.text(c.w-span+_MARGIN, y, line, 12, '#c9beaa')
    target = (round(w*output_scale), round(h*output_scale))
    if min(target) < 1:
        return None
    artwork = c.image if target == c.image.size else c.image.resize(target, Image.Resampling.LANCZOS)
    return artwork, hits
