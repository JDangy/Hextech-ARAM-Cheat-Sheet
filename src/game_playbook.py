"""Draw the local champion playbook and return only its actionable mouse regions."""
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from PIL import Image, ImageDraw, ImageOps, ImageEnhance

import panel_tactical as ui
from champion_titles import champion_title
from client_playbooks import champion_routes as _champion_routes, route_snapshot
from single_line import fit_label
from route_progress import abbreviated, bought_slots, credit_label, primary_rune_id, SWAPS


def route_count(hero_id):
    return len(_champion_routes(hero_id))


def _distinct_runes(route):
    seen = set()
    groups = ([], [])
    for key, group in zip(('runes', 'backup'), groups):
        for rune in route.get(key) or ():
            if rune['id'] not in seen:
                seen.add(rune['id'])
                group.append(rune)
    return groups


class CardMatch(NamedTuple):
    rune_id: int
    routes: tuple  # (route index, is core), ordered for this particular card


def offer_rune_ids(hero_id, offer, observed=()):
    """Resolve all ordinary card slots, even cards absent from the selected route."""
    if not offer or offer.get('heroId') != hero_id:
        return ()
    names = {row['name']: row['id'] for row in (offer.get('winrate') or {}).get('rows', [])
             if row.get('name') and row.get('id')
             and (row.get('choiceContext') or {}).get('kind') == 'augment'}
    return tuple(names.get(slot[0]) if len(slot) == 1
                and (not observed or (i < len(observed) and tuple(observed[i]) == tuple(slot))) else None
                for i, slot in enumerate(offer.get('slots') or ()))


def match_offer(hero_id, offer, observed=(), *, routes=None):
    """Index confirmed ordinary augments by both route and actual card slot."""
    if not offer or offer.get('heroId') != hero_id:
        return (), ()
    ids = offer_rune_ids(hero_id, offer, observed)
    held=set(offer.get('guideHeld') or ())
    matches = []
    by_id = {identifier: [] for identifier in ids if identifier is not None and identifier not in held}
    if routes is None:
        routes = _champion_routes(hero_id)
    for index, route in enumerate(routes):
        core_runes, backup_runes = _distinct_runes(route)
        core = tuple(rune['name'] for rune in core_runes if rune['id'] in by_id)
        backup = tuple(rune['name'] for rune in backup_runes if rune['id'] in by_id)
        if core or backup:
            matches.append((index, core, backup))
            for runes, is_core in ((core_runes, True), (backup_runes, False)):
                for rune in runes:
                    if rune['id'] in by_id:
                        by_id[rune['id']].append((index, is_core))
    matches.sort(key=lambda match: (-len(match[1]), -len(match[2]), match[0]))
    priority = {index: position for position, (index, _, _) in enumerate(matches)}
    slots = tuple(CardMatch(identifier, tuple(sorted(by_id[identifier],
                                                     key=lambda entry: (not entry[1], priority[entry[0]]))))
                  if by_id.get(identifier) else None for identifier in ids)
    return tuple(matches), slots


def other_core_hits(hero_id, offer, observed, routes, displayed, held=()):
    """Only annotate other authored builds. Never select a build or mark a card held."""
    if (not routes or displayed is None or not 0 <= displayed < len(routes)
            or not offer or offer.get('recognizing')
            or len(observed) not in (3, 4) or len(offer.get('slots') or ()) != len(observed)):
        return {}
    # current_offer clears a changed or unreadable slot. Other uniquely
    # matched slots retain their own IDs. They can keep a passive badge
    # without admitting a new recommendation or replaying the entry light.
    if offer.get('choiceComplete') is False and all(offer['slots']):
        return {}
    _, cards = match_offer(hero_id, offer, observed, routes=routes)
    hits = {}
    for i, card in enumerate(cards):
        if not card or card.rune_id in held or (displayed, True) in card.routes:
            continue
        for index, is_core in card.routes:
            entry = routes[index]
            if (not is_core or index == displayed or entry.get('kind') == 'stats'
                    or entry.get('heroId', hero_id) != hero_id):
                continue
            primary = primary_rune_id(entry)
            core = next((c for c in entry.get('runes') or () if c.get('id') == primary), None)
            if core and entry.get('id') and entry.get('title'):
                hits.setdefault(i, []).append(dict(id=entry['id'], title=entry['title'],
                                                   core=core, cardId=card.rune_id))
    return hits


def matching_routes(hero_id, offer, observed=()):
    return match_offer(hero_id, offer, observed)[0]


@lru_cache(maxsize=32)
def _draven_ultimate(size):
    path = ui.asset_root() / 'spell' / 'DravenRCast.png'
    if not path.exists():
        path = (Path(__file__).resolve().parent.parent / 'research' / 'display-logic-20261118'
                / 'card-review' / 'scene-assets' / 'draven-r.png')
    try:
        with Image.open(path) as source:
            return source.convert('RGBA').resize((size, size), Image.Resampling.LANCZOS)
    except OSError:
        return None


@lru_cache(maxsize=2048)
def _wrapped(text, width, size, scale, bold=False):
    """Measure using the same Chinese/Latin font and physical pixels used by Canvas."""
    face = ui.font(round(size * scale), bold=bold, text=text)
    lines = []
    current = ''
    for char in text:
        if current and face.getlength(current + char) > width * scale:
            if len(current) > 1 and char in '。！？、，：；）':
                lines.append(current[:-1])
                current = current[-1]
            else:
                lines.append(current)
                current = ''
        current += char
    if current:
        lines.append(current)
    return lines


_EDGE = (107, 93, 110)
_EDGE_LIGHT = (184, 164, 130)
_DIVIDER = (67, 65, 72)
_CAPTION = (188, 182, 169)
_TACTIC_SIZE, _TACTIC_LINE = 15, 20


class _Crest(ui.Canvas):
    """An opaque inset with a narrow metal edge for the in-game guide."""
    def __init__(self, w, h, scale):
        super().__init__(w, h, scale)
        self.image.paste((0, 0, 0, 0), (0, 0, *self.image.size))
        rim = self.corners((0, 0, w - 1, h - 1), 7)
        self.draw.polygon(rim, fill=(48, 43, 53), outline=_EDGE, width=max(1, self.s(1)))
        mask = Image.new('L', self.image.size)
        ImageDraw.Draw(mask).polygon(self.corners((2, 2, w - 3, h - 3), 5), fill=255)
        tone = Image.linear_gradient('L').resize(self.image.size)
        surface = ImageOps.colorize(tone, (21, 28, 40), (9, 19, 27)).convert('RGBA')
        self.image.paste(surface, (0, 0), mask)
        self.draw.line(rim[7:] + rim[:3], fill=_EDGE_LIGHT, width=max(1, self.s(1)))

    def centered(self, center, y, value, size, color=ui.IVORY, bold=False, *, numeric=False):
        x = center - self.text_width(value, size, bold, numeric) / 2
        self.text(x, y, value, size, color, bold, numeric=numeric)


class _Section(_Crest):
    """Content on an existing backplate, with its own local drawing coordinates."""
    def __init__(self,w,h,scale):
        # The surface starts transparent. Skip drawing and clearing a full
        # background before painting the manual, banner or dock.
        ui.Canvas.__init__(self,w,h,scale,frame=False)


_LILAC = (231, 217, 248)
_DIM = (193, 185, 205)


def _chevron(card, x, y, direction, color=ui.BRASS, size=4):
    points = [(card.s(x-direction*size/2), card.s(y-size)),
              (card.s(x+direction*size/2), card.s(y)),
              (card.s(x-direction*size/2), card.s(y+size))]
    card.draw.line(points, fill=color, width=max(1, card.s(1.4)))


def _heading(card, title, detail_label=None, control_at_bottom=False, *, left=16):
    card.text(left, 8, title, 11, _CAPTION)
    if detail_label:
        y = card.h - 19 if control_at_bottom else 10
        right = card.w - 28
        card.text(right-10, y-2, detail_label, 11, ui.BRASS, right=True)
        _chevron(card, right-5, y+4, 1, size=3)
        return {'detail': (right - 45, y - 7, right, y + 17)}
    return {}


def _dismiss(card, key, bottom=False, *, row_height=29):
    top = card.h-26 if bottom else (row_height-23)/2
    bounds = (card.w-26, top, card.w-3, top+23)
    ui.dismiss_glyph(card.image, tuple(card.s(v) for v in bounds))
    return {key: bounds}


def _route_strip(route, index, count, width, scale, *, bare=False, byline=''):
    title_width = width - (90 if count > 1 else 54)
    # The book shares this header across all pages. Keep names intact and
    # clear of both arrows. A missing or overlong credit reserves no row.
    face = None
    if byline:
        for size in (13, 12):
            candidate = ui.font(round(size * scale), text=byline)
            if candidate.getlength(byline) + 2 <= round(title_width * scale):
                face = candidate
                break
    height = (61 if count > 1 else 51) if face else (32 if bare else 41)
    strip = (_Section if bare else _Crest)(width, height, scale)
    buttons = {}
    center = width / 2
    title_size = 17 if bare else 19
    title = route['title']
    while title_size > 15 and strip.text_width(title, title_size, True) > title_width:
        title_size -= 1
    title = fit_label(title, title_width, lambda value: strip.text_width(value, title_size, True))
    y = (5 if face else ((strip.h-12 if count > 1 else strip.h) - title_size - 1) / 2)
    strip.centered(center, max(2, y), title, title_size, ui.IVORY, True)
    if face:
        ui.draw_credit(strip.draw, (strip.s(center), strip.s(36)), byline, face)
    if count > 1:
        strip.centered(center, strip.h-11, f'{index+1} / {count}', 9, _CAPTION, numeric=True)
        for x, direction, key in ((35, -1, 'prev'), (width-35, 1, 'next')):
            _chevron(strip, x, strip.h/2, direction)
            buttons[key] = (x-9, 3, x+9, strip.h-3)
    if not bare:
        buttons.update(_dismiss(strip, 'dismiss', row_height=strip.h))
    return strip, buttons


_RUNE_COLUMN_GAP = 18
_RUNE_ICON_GAP = 6
_RUNE_ROW_GAP = 4
_RUNE_NAME_LINE = 16
_RUNE_LABEL_TOP = 2
_RUNE_CAPTION_LINE = 12
_RUNE_BODY_TOP = 25
_RUNE_BODY_BOTTOM = 8


def _rune_grid_height(rows):
    return sum(row_h for _, row_h, _, _ in rows) + _RUNE_ROW_GAP * max(0, len(rows)-1)


def _label_width(value, size, scale):
    return ui.font(round(size * scale), bold=True, text=value).getlength(value) / scale


def _rune_columns(runes, columns, budget, size, scale):
    desired = [max(_label_width(rune['name'], size, scale) for rune in runes[col::columns])
               for col in range(columns)]
    widths = [0] * columns
    # Release unused width from short columns to the columns with longer names.
    for remaining, col in zip(range(columns, 0, -1), sorted(range(columns), key=desired.__getitem__)):
        widths[col] = min(desired[col], budget / remaining)
        budget -= widths[col]
    return widths


def _rune_label(rune, width, size, scale):
    return fit_label(rune['name'], width, lambda value: _label_width(value, size, scale),
                     rune_id=rune['id'])


def _rune_rows(route, width, scale, descriptions):
    core, backup = _distinct_runes(route)
    entries = [(rune, False) for rune in core] + [(rune, bool(core)) for rune in backup[:max(0, 4-len(core))]]
    columns = min(2, len(entries))
    if not columns:
        return [], [], 0, 14
    size = min(26, max(18, (width - 20) * .12))
    label_size = 14
    budget = width - 20 - (columns - 1) * _RUNE_COLUMN_GAP - columns * (size + _RUNE_ICON_GAP)
    labels_width = ([budget / columns] * columns if descriptions else
                    _rune_columns([rune for rune, _ in entries], columns, budget, label_size, scale))
    widths = [0] * columns
    rows = []
    for i in range(0, len(entries), 2):
        row = []
        for col, (rune, backup) in enumerate(entries[i:i + 2]):
            available = labels_width[col]
            name = [_rune_label(rune, available, label_size, scale)]
            notes = _wrapped(rune['description'], available, 11, scale) if descriptions and rune.get('description') else []
            labels = [(line, label_size, True) for line in name] + [(line, 11, False) for line in notes]
            if backup:
                labels.append(('备选', 10, False))
            measured = max(ui.font(round(font_size * scale), bold=bold, text=line).getlength(line) / scale
                           for line, font_size, bold in labels)
            widths[col] = max(widths[col], size + _RUNE_ICON_GAP + measured)
            row.append((rune, name, notes, backup))
        names_end = _RUNE_LABEL_TOP + _RUNE_NAME_LINE * max(len(name) for _, name, _, _ in row)
        caption = _RUNE_CAPTION_LINE if any(backup for _, _, _, backup in row) else 0
        details_top = max(size, names_end + caption)
        row_h = details_top + 15 * max(len(notes) for _, _, notes, _ in row)
        rows.append((row, row_h, names_end, details_top))
    return rows, widths, size, label_size


def _rune_icon(card, rune, x, y, size):
    if rune.get('spellIcon'):
        ultimate = _draven_ultimate(card.s(size))
        if ultimate is not None:
            card.image.alpha_composite(ultimate, (card.s(x), card.s(y)))
            return
    card.icon('aug', rune['id'], x, y, size)


def _rune_plate(width, scale, layout, height, backup=False, *, embedded=False, title=None):
    card = (_Section if embedded else _Crest)(width, height, scale)
    title = title or ('备选符文' if backup else '推荐符文')
    rows, widths, size, label_size = layout
    if not rows:
        _heading(card, title)
        card.centered(width / 2, 33, '未列核心符文', 12, _DIM)
        return card
    grid_width = sum(widths) + (len(widths) - 1) * _RUNE_COLUMN_GAP
    grid_height = _rune_grid_height(rows)
    left = (width - grid_width) / 2
    _heading(card, title, left=left)
    y = _RUNE_BODY_TOP + (height - _RUNE_BODY_TOP - _RUNE_BODY_BOTTOM - grid_height) / 2
    for row, row_h, names_end, details_top in rows:
        x = left
        for col, (rune, name, notes, is_backup) in enumerate(row):
            _rune_icon(card, rune, x, y, size)
            text_x = x + size + _RUNE_ICON_GAP
            for j, line in enumerate(name):
                card.text(text_x, y + _RUNE_LABEL_TOP + j * _RUNE_NAME_LINE, line, label_size,
                          ui.MUTED if is_backup else ui.IVORY, True)
            if is_backup:
                card.text(text_x, y + names_end, '备选', 10, _DIM)
            for j, line in enumerate(notes):
                card.text(text_x, y + details_top + 15 * j, line, 11, _DIM)
            x += widths[col] + _RUNE_COLUMN_GAP
        y += row_h + _RUNE_ROW_GAP
    return card


_EQUIPMENT_LABEL_WIDTH = 46
_EQUIPMENT_GAP = 5


def _gear_size(width, count, maximum):
    return min(maximum, max(1, int((width - _EQUIPMENT_GAP * (count - 1)) / count)))


def _gear_icon(card, item, x, y, size):
    card.icon('item', item['id'], x, y, size)
    card.draw.rectangle((card.s(x), card.s(y), card.s(x + size) - 1, card.s(y + size) - 1),
                       outline=_DIVIDER, width=max(1, card.s(1)))


_OWNED_CHECK=(95,249,145)


def _mark_owned(card,x,y,size,*,circle=False,grayed=False):
    # Tint only this instance. Repeated items may still be unpurchased.
    left,top,side=card.s(x),card.s(y),card.s(size)
    # Icon size and border endpoints round independently at fractional HUD scales.
    box=(left,top,max(left+side,card.s(x+size)),max(top+side,card.s(y+size)))
    if circle:
        # Include the two-pixel rarity ring, keeping the corners of the row untouched.
        box=(left-2,top-2,left+side+2,top+side+2)
    tile=ImageEnhance.Color(card.image.crop(box)).enhance(0 if grayed else .76)
    mask=None
    if circle:
        mask=Image.new('L',tile.size)
        ImageDraw.Draw(mask).ellipse((0,0,tile.width-1,tile.height-1),fill=255)
    card.image.paste(ImageEnhance.Brightness(tile).enhance(.57 if grayed else .50),box,mask)
    # Use the same outlined check on the native shop rail and in the handbook.
    check=Image.new('RGBA',(72,64))
    pen=ImageDraw.Draw(check)
    for color,width in (((1,19,22),21),(_OWNED_CHECK,11)):
        pen.line([(11,31),(27,47),(61,12)],fill=color,width=width,joint='curve')
    check=check.resize((card.s(18),card.s(16)),Image.Resampling.LANCZOS)
    card.image.alpha_composite(check,(card.s(x+size-13),card.s(y+size-13)))


def _equipment_rows(route, width, *, max_size=39):
    alternatives = route.get('itemAlternatives')
    if alternatives:
        groups = (('主出装', route['items']), ('备选', alternatives))
        width -= _EQUIPMENT_LABEL_WIDTH
    else:
        groups = (('', route['items']),)
    return [(label, items, _gear_size(width - 22, len(items), max_size if label != '备选' else max_size - 4))
            for label, items in groups if items]


def _item_plate(width, scale, rows, height, route, *, embedded=False, inventory=None):
    card = (_Section if embedded else _Crest)(width, height, scale)
    with_alternatives = bool(route.get('itemAlternatives'))
    source = route.get('source')
    title = '公开装备' if isinstance(source, dict) and source.get('publicEquipment') else '主出装'
    if not rows:
        return card
    total = sum(size + 5 for _, _, size in rows) - 5
    y = 25 + (height - 31 - total) / 2
    row_width = max(len(items) * size + _EQUIPMENT_GAP * (len(items) - 1) for _, items, size in rows)
    label_width = _EQUIPMENT_LABEL_WIDTH if with_alternatives else 0
    left = (width - row_width - label_width) / 2
    paid=bought_slots(route['items'],inventory)
    if paid is not None:
        title += '  ·  已购 '+str(len(paid))+'/'+str(len(route['items']))
    _heading(card, '推荐装备' if with_alternatives else title, left=left)
    for label, items, size in rows:
        if label:
            card.text(left, y + (size - 11) / 2, label, 11, _CAPTION if label == '备选' else ui.BRASS)
        x = left + label_width
        for index,item in enumerate(items):
            _gear_icon(card, item, x, y, size)
            if paid and label!='备选' and index in paid:
                _tick(card,x+size*.26,y+size*.28,size*.55)
            x += size + _EQUIPMENT_GAP
        y += size + 5
    return card


def _description(card, lines, y):
    for line in lines:
        card.text(16, y, line, _TACTIC_SIZE, ui.IVORY, True)
        y += _TACTIC_LINE
    return y


def _steps(card, paragraphs, y, line_height=15):
    for lines in paragraphs:
        x = 14
        card.rect((x, y + 4, x + 2, y + 9), fill=_LILAC, radius=0)
        for line in lines:
            card.text(x + 9, y, line, 11, _DIM)
            y += line_height
        y += 3


class _Buttons(dict):
    """Clickable regions for Win32. The read-only hover region stays click-through."""
    hover_rect = None
    detail_pages = 1


def _paginate(paragraphs, budget):
    pages = []
    page = []
    remaining = budget
    for lines in paragraphs:
        at_start = True
        for line in lines:
            cost = 18 if at_start else 15
            if page and remaining < cost:
                pages.append(page)
                page, remaining, at_start, cost = [], budget, True, 18
            if at_start:
                page.append([])
                at_start = False
            page[-1].append(line)
            remaining -= cost
    if page:
        pages.append(page)
    return pages


def _detail_pager(card, index, count, y):
    caption = f'{index + 1} / {count}'
    card.centered(57, y + 4, caption, 10, _DIM)
    controls = {}
    for x, direction, key in ((19, -1, 'detail-prev'), (93, 1, 'detail-next')):
        points = [(card.s(x - direction * 2), card.s(y + 4)),
                  (card.s(x + direction * 2), card.s(y + 8)),
                  (card.s(x - direction * 2), card.s(y + 12))]
        card.draw.line(points, fill=_LILAC, width=max(1, card.s(1.5)))
        controls[key] = (x - 11, y, x + 11, y + 18)
    return controls


def _assemble(size, elements, bottom_control):
    image = Image.new('RGBA', size)
    buttons = _Buttons()
    for card, x, y, controls in elements:
        image.alpha_composite(card.image, (x, y))
        if 'detail' in controls:
            buttons.hover_rect = (x, y, x + card.image.width, y + card.image.height)
        for key, (l, t, r, b) in controls.items():
            if bottom_control and key in ('detail','dismiss-play'):
                # Rounding bottom-relative edges independently makes the cursor stable at fractional DPI.
                bottom = y + card.image.height
                end = 2 if key=='detail' else 3
                buttons[key] = (x + card.s(l), bottom - card.s(26), x + card.s(r), bottom - card.s(end))
            else:
                buttons[key] = (x + card.s(l), y + card.s(t), x + card.s(r), y + card.s(b))
    return image, buttons




def _rune_runs(runes, room, scale):
    """Pack complete icon/name pairs. Each returned row has measured advances."""
    rows, row, used = [], [], 0
    for rune in runes:
        span = 22 + _label_width(rune['name'], 13, scale) + 13
        if row and used + span > room:
            rows.append(row)
            row, used = [], 0
        row.append((rune, span))
        used += span
    if row:
        rows.append(row)
    return rows


def _paint_rune_run(card, row, x, y, hits):
    for rune, span in row:
        _rune_icon(card, rune, x, y, 18)
        hit = rune['id'] in hits
        if hit:
            card.rect((x-1, y-1, x+18, y+18), fill=None, radius=3, outline=ui.BRASS)
        card.text(x+22, y+3, rune['name'], 13, ui.BRASS if hit else ui.IVORY, True)
        x += span


def _pick_detail_pages(route, width, scale, rows_per_page, hidden):
    """Resources and strategy have their own pages; page height stays fixed."""
    content = width - 129
    core, backup = _distinct_runes(route)
    resources = []
    if 'runes' not in hidden:
        for label, runes in [('核心符文', core), ('备选符文', backup)]:
            for row in _rune_runs(runes, content, scale):
                resources.append((label, 'runes', row))
    if 'items' not in hidden:
        main = '公开装备' if route['source'].get('publicEquipment') else '主出装'
        for label, items in [(main, route['items']), ('备选装备', route.get('itemAlternatives') or [])]:
            for start in range(0, len(items), 6):
                resources.append((label, 'items', items[start:start+6]))
    notes = []
    if 'play' not in hidden:
        seen = set()
        for text in [route['summary'], *route['steps']]:
            if not text or text in seen or text.startswith('备选符文：'): continue
            seen.add(text)
            notes.extend(('', 'text', line) for line in _wrapped(text, width-54, 13, scale))
    pages = []
    for label, entries in [('符文与装备', resources), ('玩法说明', notes)]:
        for i in range(0, len(entries), rows_per_page):
            pages.append((label, entries[i:i+rows_per_page]))
    return pages or [('', [])]


def _pick_details(route, width, scale, budget, page, hidden, hits):
    rows = min(3, int((budget-31)/24))
    if rows < 1: raise ValueError('Insufficient space above the cards')
    pages = _pick_detail_pages(route, width, scale, rows, hidden)
    index = page % len(pages)
    label, entries = pages[index]
    card = _Crest(width, 31+24*min(rows,max(len(entries) for _,entries in pages)), scale)
    controls = {}
    card.text(14, 7, label, 12, ui.BRASS, True)
    title = fit_label(route['title'], width-248, lambda v: card.text_width(v,12,True))
    card.text(96, 7, title, 12, _CAPTION, True)
    if len(pages)>1:
        center = width-54
        card.centered(center, 8, f'{index+1}/{len(pages)}', 11, _CAPTION, numeric=True)
        for x, direction, key in ((center-30,-1,'detail-prev'),(center+30,1,'detail-next')):
            _chevron(card, x, 14, direction, size=3.5)
            controls[key] = (x-10,3,x+10,25)
    card.line(25,12,width-12)
    for i, (group, kind, data) in enumerate(entries):
        y = 30+i*24
        if group: card.text(14,y+3,group,12,_CAPTION)
        if kind == 'runes': _paint_rune_run(card,data,96,y,hits)
        elif kind == 'items':
            for col,item in enumerate(data): _gear_icon(card,item,96+col*27,y,20)
        else: card.text(14,y+2,data,13,ui.IVORY)
        close = 'dismiss-' + ('play' if kind == 'text' else kind)
        if close not in controls:
            bounds = (width-26,y-1,width-5,y+20)
            ui.dismiss_glyph(card.image, tuple(card.s(v) for v in bounds))
            controls[close] = bounds
    return card, controls, len(pages)


def _tick(card,x,y,size):
    points = [(x,y+size*.52),(x+size*.34,y+size*.84),(x+size,y+size*.14)]
    for color,pen in (((2,21,31),4),((97,246,209),2)):
        card.draw.line([(card.s(a),card.s(b)) for a,b in points],fill=color,width=max(1,card.s(pen)))


def _rune_token(card,rune,x,y,budget,held,hits):
    rid = rune['id']
    hit = rid in hits and rid not in held
    ink = (255,221,126) if hit else ui.CYAN if rid in held else ui.IVORY
    if hit:
        card.rect((x-3,y-2,x+budget-4,y+22),fill=(63,50,26),radius=3,outline=(152,118,63))
    _rune_icon(card,rune,x,y,20)
    if rid in held:
        _tick(card,x+9,y+10,11)
    name = _rune_label(rune,budget-29,13,card.scale)
    card.text(x+24,y+3,name,13,ink,True)


def _pick_strip(routes,index,width,scale,height_limit,expanded,detail_page,hidden,
                columns,slots,hit_count,following,progress=None):
    """A single list anchored to the whole deal. No per-slot captions."""
    route = routes[index]
    held = progress.held if progress else frozenset()
    groups = _distinct_runes(route)
    hits = {m.rune_id for m in slots if m and any(i==index for i,_ in m.routes)}
    hits -= held
    rows = [] if 'runes' in hidden else [
        (key,items) for key,items in zip(('核心','备选'),groups) if items]
    cap = height_limit or round(174*scale)
    base = 40
    scale = min(scale,cap/(max(101,base+4+29*len(rows))+3))
    if scale < .45: raise ValueError('Insufficient space above the cards')
    room=min(1030,width/scale-4)
    longest=max((len(items) for _,items in rows),default=0)
    span=min(room,max(960,74+longest*124 if rows else 798))
    body_height=4+29*len(rows)
    if expanded: rows=[]
    panel=_Crest(span,base,scale)
    controls=_dismiss(panel,'dismiss',row_height=base)
    panel.icon('hero',route.get('heroId'),12,7,26)
    title = champion_title(route.get('heroId'), route.get('hero',''))
    panel.text(45,11,title,16,ui.BRASS,True,max_width=85)
    edge=span-30
    if following is not None:
        caption='恢复随发牌' if following else '关注'
        panel.centered(edge-39,13,caption,12,ui.CYAN if following else ui.BRASS,True)
        controls['follow-route']=(edge-76,3,edge,37)
        edge-=76
    panel.centered(edge-24,13,'收起' if expanded else '详情',13,ui.IVORY,True)
    controls['detail']=(edge-47,3,edge,37)
    edge-=52
    if hit_count and len(routes)>1:
        panel.centered(edge-31,13,f'命中{hit_count}套 ›',11,ui.BRASS,True)
        controls['next-match']=(edge-63,3,edge,37)
        edge-=66
    caption='识别中' if not slots else ('本轮无命中' if not hits else
        '  '.join(f'{label} {count}' for label,items in zip(('核心','备选'),groups)
                   if (count:=sum(r['id'] in hits for r in items))))
    panel.text(edge-8,13,caption,12,(255,222,141) if hits else _CAPTION,True,right=True,max_width=96)
    left,right=134,edge-109
    if len(routes)>1:
        for pos,direction,key in ((left+10,-1,'prev'),(right-10,1,'next')):
            _chevron(panel,pos,20,direction,size=4)
            controls[key]=(pos-10,3,pos+10,37)
        left+=22
        right-=22
    # Keep the active build visible even on smaller windows or longer lists.
    visible=max(1,min(len(routes),3,int((right-left)/108)))
    start=max(0,min(index-visible//2,len(routes)-visible))
    step=(right-left)/visible
    for j in range(start,start+visible):
        entry=routes[j]
        x=left+(j-start)*step
        if j==index:
            panel.rect((x,3,x+step-1,36),fill=(49,45,32))
            panel.rect((x,35,x+step-1,37),fill=(251,207,106))
        name=entry['title'].removesuffix(entry.get('hero','')) or entry['title']
        name=fit_label(name,step-32,lambda t:panel.text_width(t,14,True))
        tx=x+(step-24-panel.text_width(name,14,True))/2
        if entry.get('runes'):
            panel.icon('aug',entry['runes'][0]['id'],tx,10,20)
        panel.text(tx+24,12,name,14,ui.IVORY if j==index else _CAPTION,True)
        controls[f'route-{j}']=(x,3,x+step-1,37)
    if rows: body=_Crest(span,4+29*len(rows),scale)
    for row,(label,items) in enumerate(rows):
        y=3+row*29
        body.text(16,y+5,label,12,ui.BRASS if not row else _CAPTION,True)
        budget=(span-70)/len(items)
        for col,rune in enumerate(items):
            _rune_token(body,rune,58+col*budget,y+2,budget,held,hits)
    elements=[]
    details_h,pages=0,1
    if rows:
        elements.append((body,0,panel.image.height,{}))
        details_h=body.image.height
    if expanded:
        detail,pager,pages=_pick_details(route,span,scale,max(55,body_height),detail_page,hidden,hits)
        details_h=max(detail.image.height,round(body_height*scale))
        elements.append((detail,0,panel.image.height,pager))
    elements.append((panel,0,0,controls))
    image,spots=_assemble((panel.image.width,details_h+panel.image.height),elements,False)
    spots.hover_rect=None
    spots.detail_pages=pages
    return image,spots


def render_tab_compare(progress, index, width, limit, columns, scale):
    """Two passive wings. The entire central band is transparent, including its top."""
    target = Image.new('RGBA', (width, limit))
    held = progress.held
    alternatives = [j for j in range(len(progress.routes)) if j != index]
    # Prefer another route supported by confirmed core runes, then use source order.
    other = max(alternatives, key=lambda j: len(progress.core[j] & held), default=None)
    wing = columns[-1][1]
    z = min(scale, limit / 164, wing / 466)
    w = int(wing / z)
    for pos, j in enumerate((index,other)):
        if j is None:
            continue
        route = progress.route(j)
        core,backup = _distinct_runes(route)
        card = _Crest(w,164,z)
        accent = (251,210,126) if not pos else (142,207,215)
        label = '可转' if pos else '当前' if progress.main is not None else '参考'
        card.text(14,9,label,13,accent,True)
        name = route['title'].removesuffix(route['hero']) or route['title']
        card.text(56,6,name,18,ui.IVORY,True,max_width=w-252)
        kit = route['items']
        paid = bought_slots(kit,progress.inventory)
        start = w-12-len(kit)*27
        card.text(start-34,9,'出装',12,_CAPTION,True)
        for k,it in enumerate(kit):
            x = start+27*k
            _gear_icon(card,it,x,4,24)
            if paid and k in paid:
                _tick(card,x+14,17,11)
        card.line(31,12,w-12)
        for caption,items,top in (('核心',core,36),('备选',backup,64)):
            card.text(14,top+4,caption,13,accent if top==36 else _CAPTION,True)
            if not items:
                card.text(56,top+4,'—',13,_CAPTION)
            step = (w-64)/max(1,min(len(items),4))
            for k,rune in enumerate(items):
                x,y = 56+(k%4)*step,top+(k//4)*24
                taken = rune['id'] in held
                _rune_icon(card,rune,x,y,21)
                if taken:
                    _tick(card,x+9,y+10,11)
                text = _rune_label(rune,step-28,14,z)
                card.text(x+25,y+3,text,14,ui.CYAN if taken else ui.IVORY,True)
        card.line(114,12,w-12)
        card.text(14,123,'玩法',13,accent,True)
        summary = route.get('summary') or '暂无打法说明'
        lines = _wrapped(summary,w-72,15,z,bold=True)
        for k,line in enumerate(lines[:2]):
            if k==1 and len(lines)>2:
                line = line[:-1]+'…'
            card.text(56,121+19*k,line,15,ui.IVORY,True,max_width=w-70)
        target.alpha_composite(card.image,(width-card.image.width if pos else 0,0))
    return target,_Buttons()


def _ledger(route,width,scale,height,progress):
    core,backup=_distinct_runes(route)
    card=_Crest(width,height,scale)
    spots={}
    caption='已拿' if progress.authoritative else '点击标记已拿'
    seen=sum(r['id'] in progress.held for r in core+backup)
    card.text(12,8,f'{caption}   {seen} / {len(core)+len(backup)}',12,ui.BRASS,True,max_width=width-42)
    card.line(26,10,width-10)
    y=31
    for label,items in [('核心',core),('备选',backup)]:
        for offset in range(0,len(items),2):
            if not offset:
                card.text(11,y+4,label,11,ui.BRASS if label=='核心' else _CAPTION,True)
            budget=(width-46)/2
            for col,rune in enumerate(items[offset:offset+2]):
                x=40+col*budget
                _rune_icon(card,rune,x,y,18)
                held=rune['id'] in progress.held
                if held:
                    _tick(card,x+7,y+8,11)
                name=_rune_label(rune,budget-26,12,scale)
                card.text(x+22,y+3,name,12,ui.CYAN if held else ui.IVORY,True)
                if not progress.authoritative:
                    spots['held-'+str(rune['id'])]=(x-1,y-1,x+budget-3,y+19)
            y+=21
    return card,spots


def render(hero_id, route_index=0, expanded=False, *, width, scale=1.0, layout='rail', columns=None,
           preview=False, detail_page=0, height_limit=None, hover_open=False, hidden=(),
           slot_matches=(), hit_count=0, following=None, progress=None):
    """Return an RGBA card group and half-open, local button bounds in physical pixels.

    Columns are (left, width) pairs in physical pixels, relative to the overlay.
    Buttons.hover_rect is a passive cursor region, independent of the click targets.
    """
    routes = progress.routes if progress else _champion_routes(hero_id)
    if not routes:
        raise ValueError('No playbook for this champion')
    if layout not in ('rail', 'score-rail', 'score-top', 'top', 'pick-strip') or width < 1 or scale <= 0:
        raise ValueError('Invalid playbook geometry')
    index = route_index % len(routes)
    if progress:
        routes = [progress.route(j) for j in range(len(routes))]
    route = routes[index]
    scale = min(float(scale), 4)
    if layout=='pick-strip':
        return _pick_strip(routes,index,width,min(scale,width/620),height_limit,
                           expanded,detail_page,hidden,columns,slot_matches,hit_count,following,progress)
    pick = layout == 'top'
    scoreboard = layout == 'score-top'
    top = pick or scoreboard
    if top and columns is None:
        gap = round(7 * scale)
        edges = [round(i * (width + gap) / 3) for i in range(4)]
        columns = [(edges[i], edges[i + 1] - edges[i] - gap) for i in range(3)]
    if top:
        if len(columns) != 3:
            raise ValueError('Three native playbook columns required')
        previous_end = 0
        for left, span in columns:
            if not isinstance(left, int) or not isinstance(span, int) or left < previous_end or span <= 0 or left + span > width:
                raise ValueError('Columns outside playbook area')
            previous_end = left + span
        scale = min(scale, min(span for _, span in columns) / 195)
    else:
        columns = [(0, width)] * 3
        scale = min(scale, width / 195)
    if scale < .45:
        raise ValueError('Playbook area is too small')
    logical = [span / scale for _, span in columns]
    runes = _rune_rows(route, logical[0], scale, descriptions=not top and logical[0] >= 290)
    rune_h = max(59, _RUNE_BODY_TOP + _RUNE_BODY_BOTTOM + _rune_grid_height(runes[0]))
    ledger = progress if scoreboard else None
    if ledger:
        n = sum((len(group)+1)//2 for group in _distinct_runes(route))
        rune_h = 36 + n*21
    gear = _equipment_rows(route, logical[1])
    item_h = max(59, 35 + sum(size + 5 for _, _, size in gear))
    title = route['summary']
    summary = _wrapped(title, logical[2] - 32, _TACTIC_SIZE, scale, bold=True)
    paragraphs = route['steps'][:]
    if len(summary) > 2:
        summary = _wrapped(route.get('preview') or '', logical[2]-32, _TACTIC_SIZE, scale, bold=True)
        if len(summary) > 2:
            summary = []
        paragraphs.insert(0, title)
    summary_height = len(summary)*_TACTIC_LINE
    play_h = 34 + summary_height
    all_lines = [_wrapped(step, logical[2] - 38, 11, scale) for step in paragraphs if step]
    if ledger and route['id']=='draven-home-office' and route.get('swaps') is None and SWAPS.keys() <= progress.held:
        item_h += 53
    if top:
        # The pick plates cover the full native hint envelope, including the
        # lower border. Keep the physical coverage when type scales to fit.
        floor = height_limit * .55 / scale if pick and height_limit else (94 if pick else 75)
        rune_h = item_h = play_h = max(floor, rune_h, item_h, play_h)
    full_base = 37 + summary_height + (18 if pick else 0)
    if top:
        reserve = 6 if pick else 0
        inline_score = scoreboard and columns[2][0] - columns[1][0] - columns[1][1] > 100*scale
        max_height = height_limit / scale if height_limit else (170 if pick or inline_score else 153)
        notes_budget = max(36, max_height - full_base - reserve)
    else:
        notes_budget = max(48, 414 - 41 - 18 - rune_h - item_h - full_base)
    total_notes_height = sum(3 + len(p) * 15 for p in all_lines)
    paged = total_notes_height > notes_budget
    # Reserve the page controls before breaking lines. All pages retain the same footprint.
    controls_h = 18 if paged and not pick else 0
    pages = _paginate(all_lines, max(18, notes_budget - controls_h))
    selected = detail_page % len(pages) if pages else 0
    steps = pages[selected] if expanded and pages else []
    detail_h = max((sum(3 + len(p) * 15 for p in page) for page in pages), default=0)
    detail_h += controls_h
    full_play_h = full_base + detail_h
    extra_line = route.get('preview') if preview and not expanded else None
    if extra_line == ''.join(summary):
        extra_line = None
    preview_lines = _wrapped(extra_line, logical[2] - 38, 11, scale) if extra_line else []
    if len(preview_lines) > 2:
        preview_lines = []
    if steps:
        play_h = max(play_h, full_play_h)
    if preview_lines:
        play_h = max(play_h, 39 + summary_height + len(preview_lines) * 15 + (18 if pick else 0))
    rune_spots = {}
    if ledger:
        rune,rune_spots = _ledger(route,logical[0],scale,rune_h,progress)
    else:
        rune = _rune_plate(logical[0], scale, runes, rune_h, backup=not route['runes'] and bool(route.get('backup')))
    equip = _item_plate(logical[1], scale, gear, item_h, route, inventory=progress.inventory if ledger else None)
    gear_spots={}
    if ledger and route['id']=='draven-home-office' and route.get('swaps') is None and SWAPS.keys() <= progress.held:
        twin = 3018 if progress.branch==1134 else 1134
        equip.centered(equip.w/2,equip.h-18,'第五件可改为'+SWAPS[twin][1]+'  ›',12,ui.CYAN,True)
        gear_spots['swap']=(6,equip.h-24,equip.w-6,equip.h-2)
    play = _Crest(logical[2], play_h, scale)
    detail_label = ('固定' if hover_open else '收起') if expanded else '展开'
    play_controls = _heading(play, '玩法思路', detail_label if pages else None, control_at_bottom=pick)
    has_body_notes = preview_lines or steps
    y = 29 if has_body_notes else max(27, (play_h - summary_height + (2 if pick else 17)) / 2)
    last_line = _description(play, summary, y)
    if steps:
        _steps(play, steps, last_line + 3)
        if len(pages) > 1:
            play_controls.update(_detail_pager(play, selected, len(pages), play.h - 22))
    elif preview_lines:
        _steps(play, [preview_lines], last_line + 3)
    strip_width = min(275, width / scale)
    if scoreboard and columns[2][0] > columns[1][0] + columns[1][1] + 100 * scale:
        middle_width = columns[2][0] - columns[1][0] - columns[1][1]
        strip_width = min(strip_width, middle_width / scale - 12)
    byline = credit_label(route) if layout == 'rail' else ''
    strip, pager = _route_strip(route, index, len(routes), strip_width, scale, byline=byline)
    if ledger and len(routes)>1:
        # Leave the scoreboard emblem below the centered title unobstructed.
        head=_Crest(strip_width,59,scale)
        head.image.alpha_composite(strip.image)
        mid=strip_width/2
        for k,caption in enumerate(('随发牌','关注','锁定')):
            pos=mid+(k-1)*54
            chosen = progress.policy==('auto','follow','lock')[k] and (k==0 or progress.pinned==index)
            head.centered(pos,43,caption,11,ui.CYAN if chosen else _CAPTION,True)
            pager['policy-'+('auto','follow','lock')[k]]=(pos-25,41,pos+25,58)
        strip=head
    strip_x = (width - strip.image.width) // 2
    elements = [(strip, strip_x, 0, pager)]
    plates = (
        (rune, {**rune_spots,**_dismiss(rune, 'dismiss-runes')}, 'runes'),
        (equip, {**gear_spots,**_dismiss(equip, 'dismiss-items')}, 'items'),
        (play, {**play_controls, **_dismiss(play,'dismiss-play',bottom=pick)}, 'play'),
    )
    gap = round(6 * scale)
    if top:
        if pick:
            height = max(height_limit or round(166 * scale), rune.image.height, equip.image.height, play.image.height)
        else:
            height = max(strip.image.height, rune.image.height, equip.image.height, play.image.height)
        for (left, _), (card, controls, name) in zip(columns, plates):
            # Non-live previews may supply ordinary three equal columns.
            top_y = height - card.image.height if pick else 0
            if scoreboard and columns[2][0] - columns[1][0] - columns[1][1] < 100 * scale:
                top_y = strip.image.height + gap
            if name not in hidden:
                elements.append((card,left,top_y,controls))
            height = max(height, top_y + card.image.height)
    else:
        height = strip.image.height
        for card,controls,name in plates:
            if name not in hidden:
                elements.append((card,0,height+gap,controls))
            height += gap + card.image.height
    image, buttons = _assemble((width, height), elements, pick)
    buttons.detail_pages = max(1, len(pages))
    return image, buttons
