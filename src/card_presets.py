"""Draw the paired card-footer presets in native 4K card coordinates."""
import json
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

from runtime_paths import PROBE


DATA = Path(__file__).resolve().parents[1] / 'data'
PREFERENCES = PROBE / 'card-layout-v2.txt'
INK = {'ivory': '#e9e3d4', 'gold': '#efd39a', 'quiet': '#b9b9ab'}
LABELS = {'rank': '同档位次', 'win': '持有胜率', 'heldWin': '持有胜率',
          'delta': '同档差', 'n': '样本数量', 'hold': '持有率'}


@lru_cache(maxsize=1)
def catalogue():
    definition = json.loads((DATA / 'card-presets.json').read_bytes())
    return definition, {row['id']: row for row in definition['layouts']}


@lru_cache(maxsize=1)
def official_cards():
    return json.loads((DATA / 'card-contents.json').read_bytes())


def selected():
    description, presets = catalogue()
    legacy = not PREFERENCES.exists()
    path = PREFERENCES.with_name('card-layout.txt') if legacy else PREFERENCES
    try:
        with path.open('r', encoding='utf-8-sig') as file:
            key = file.read(80).strip()
    except (OSError, UnicodeError):
        key = ''
    if legacy and key == 'original':
        return description['defaultId']
    return key if key in presets else description['defaultId']


def footer_height(identifier, build):
    """Look up the height assigned by the offline client-resource layout pass."""
    source = official_cards()
    card = source['cards'].get(str(identifier))
    if build in source['reviewedBuilds'] and card and card['enabled']:
        return card['footerHeight']
    return None


def sample_label(count):
    if count < 10000:
        return f'{count:,}'
    if count < 100000:
        return f'{count / 10000:.2f}万'
    return '约' + str((count + 5000) // 10000) + '万'


def values(row):
    import panel_tactical as ui

    measured, ranked = row['measured'], row['ranked']
    rank = str(int(row['rank'])) if ranked else '—'
    total = str(int(row['total'])) if ranked else ''
    low = '!' if ranked and row.get('low') else ''
    delta = row.get('deltaTierMean')
    valid_delta = measured and ui.data.number(delta) and not row.get('low')
    hold = row.get('hold')
    return {
        'name': row['name'], 'rank': rank, 'total': total, 'low': low,
        'rankText': rank + ('/' + total if total else '') + (' ' + low if low else ''),
        'win': ui.data.percent(row.get('wr')) if measured else '—',
        'heldWin': ui.data.percent(row.get('wr')) if measured else '—',
        'delta': ui.data.points(delta) if valid_delta else '—',
        'deltaColor': ui.POS if valid_delta and delta >= 0 else ui.NEG if valid_delta else INK['quiet'],
        'n': sample_label(int(row['games'])) if measured else '暂无样本',
        'hold': f'{hold * 100:.2f}%' if measured and ui.data.number(hold) and 0 <= hold <= 1 else '—',
        'tier': ui.data.TIERS.get(row.get('tier'), ''),
        'slot': row.get('label', ''),
        'bestNote': '低样本' if row.get('low') else '达标胜率最高' if row.get('best') else '',
    }


class Typeset:
    def __init__(self, image, portrait_id=None):
        self.image = image
        self.draw = ImageDraw.Draw(image)
        self.portrait_id = portrait_id

    @staticmethod
    def face(size, role, content):
        from panel_tactical import font
        return font(round(size), bold=role != 'text', numeric=role == 'number', text=content)

    def text(self, x, y, text, size, color, align='middle', role='text', limit=None, *, rate_value=None):
        if not text:
            return
        left = 66
        right = 578
        fit = (right - x if align == 'start' else x - left if align == 'end'
               else 2 * min(x - left, right - x))
        if limit is not None:
            fit = min(limit, fit)
        portrait = None
        portrait_space = 0
        if self.portrait_id and rate_value and rate_value in text:
            from panel_tactical import icon
            room = fit - self.face(12, role, text).getlength(text)
            diameter = min(40, round(size * 1.2), int(fit * .30), int(room / 1.16), int(room - 4))
            if diameter >= 14:
                portrait = icon('hero', self.portrait_id, diameter)
                if portrait is not None:
                    portrait_space = diameter + max(4, round(diameter * .16))
                    fit -= portrait_space
        font = self.face(size, role, text)
        if font.getlength(text) > fit:
            target_size = max(12, size * fit / font.getlength(text))
            if portrait is not None:
                # Tight columns must keep every digit and the percentage sign.
                target_size = int(target_size)
                while target_size > 12 and self.face(target_size, role, text).getlength(text) > fit:
                    target_size -= 1
            font = self.face(target_size, role, text)
            while text and font.getlength(text) > fit:
                text = text[:-2].rstrip('…') + '…' if len(text) > 1 else ''
        if not text:
            return
        x0, y0, x1, y1 = font.getbbox(text)
        xshift = 0 if align == 'start' else x1 if align == 'end' else (x0 + x1) / 2
        if portrait is not None:
            # Anchor the combined portrait and reading as one unit in its metric column.
            x += portrait_space * (1 if align == 'start' else 0 if align == 'end' else .5)
            self.image.alpha_composite(portrait, (round(x - xshift - portrait_space),
                                                   round(y - portrait.height / 2)))
        if rate_value and rate_value in text:
            start = text.index(rate_value)
            center = x-xshift + font.getlength(text[:start]) + font.getlength(rate_value)/2
            self.image.info['rate_anchor'] = center / self.image.width
            self.image.info['rate_anchor_y'] = y / self.image.height
        self.draw.text((round(x - xshift), round(y - (y0 + y1) / 2)), text,
                       font=font, fill=color)

    def rank(self, x, y, data, size, align='middle', limit=164, numeral_scale=1):
        value = data['rank']
        suffix = ('/ ' + data['total'] if data['total'] else '')
        low = data['low']
        leading = self.face(size * numeral_scale, 'number', value).getlength(value)
        secondary = self.face(size * .43, 'text', suffix).getlength(suffix)
        alert = self.face(size * .42, 'number', low).getlength(low)
        width = leading + ((secondary + 6) if suffix else 0) + ((alert + 5) if low else 0)
        if width > limit:
            size *= limit / width
            leading = self.face(size * numeral_scale, 'number', value).getlength(value)
            secondary = self.face(size * .43, 'text', suffix).getlength(suffix)
            alert = self.face(size * .42, 'number', low).getlength(low)
            width = leading + ((secondary + 6) if suffix else 0) + ((alert + 5) if low else 0)
        left = x if align == 'start' else x - width / 2
        self.text(left, y, value, size * numeral_scale, INK['gold'], 'start', 'number')
        self.text(left + leading + 6, y + size * .14, suffix, size * .43, INK['quiet'], 'start')
        self.text(left + leading + secondary + 11, y - size * .09, low, size * .42,
                  INK['gold'], 'start', 'number')

    def icon(self, x, y, identifier, size):
        from panel_tactical import icon
        size = round(size)
        asset = icon('aug', identifier, size)
        if asset:
            self.image.alpha_composite(asset, (round(x - size / 2), round(y - size / 2)))


RANK_CENTER_Y = .405


def rank_06(row, *, numerator_only=False):
    """Transparent 06 numerator, with the small qualifier and denominator on its lower baseline."""
    if not row['ranked'] or not row.get('measured'):
        return None
    image = Image.new('RGBA', (644, 86))
    block = Typeset(image)
    number = str(int(row['rank']))
    half = block.face(74, 'number', number).getlength(number) / 2
    block.text(322, 43, number, 74, '#efd6a0', role='number')
    if numerator_only:
        return image
    label = '全样本第' if row.get('low') else '同档第'
    block.text(322 - half - 12, 58, label, 19, '#94988f', 'end')
    block.text(322 + half + 12, 58, '/ ' + str(int(row['total'])), 19, '#94988f', 'start')
    return image


def rank_in_footer(element):
    kind = element[0]
    return (kind in ('rank', 'ruler') or
            (kind == 'text' and ('{rankText}' in element[3] or '位次' in element[3])))


def compact_image(row, spec, data, descriptor, *, rank_above=False):
    card_width = descriptor['cardWidth']
    height = descriptor['compactHeight']
    image = Image.new('RGBA', (card_width, height))
    block = Typeset(image, row.get('portraitHeroId'))
    layout_type = descriptor['compactType']
    ability = (row.get('choiceContext') or {}).get('abilityKey')
    normal = spec['normal']
    rank = next(element for element in normal if element[0] == 'rank'
                or (element[0] == 'text' and element[3] == '{rankText}'))
    position = spec['normalPlacement']
    top = position['top'] + descriptor['normalHeight'] - height
    if spec['id'] == 'original':
        # Use the same bottom-aligned metrics row on both card heights.
        stats = normal[normal.index(rank):]
        if ability and not row['ranked']:
            _, x, y, *_ = rank
            stats[0] = ['text', x, y, ability, 22, 'quiet', 'start', 'number']
        if rank_above and row['ranked']:
            stats = [element for element in stats if not rank_in_footer(element)]
        if row.get('best'):
            stats = [
                [*element[:3], '达标胜率最高', *element[4:]]
                if element[0] == 'text' and element[3] == '持有胜率' else element
                for element in stats
            ]
        sample = '{n}样本 · 低样本' if row.get('low') else '{n}样本'
        stats.append(['text', rank[1], stats[-1][2], sample, 11, 'quiet', 'start'])
        return normal_ink(row, spec, data, position['vertical'], elements=stats).crop(
            (0, top, card_width, top + height))

    for field, x, width in spec['compact']:
        if field == 'icon':
            block.icon(x, layout_type['statY'], row.get('id'), layout_type['iconSize'])
            continue
        if field == 'rank':
            if rank_above and row['ranked']:
                continue
            if row['ranked']:
                # Preserve the preset's rank ink wherever its compact column has room.
                ink = normal_ink(row, spec, data, position['vertical'], elements=(rank,))
                left, y, right, bottom = ink.getbbox()
                glyph = ink.crop((left, y, right, bottom))
                clearance = layout_type['labelY'] - layout_type['labelSize'] // 2 - 6
                glyph.thumbnail((width, clearance - 3), Image.Resampling.LANCZOS)
                image.alpha_composite(glyph, (
                    round(max(x - width / 2, min(left, x + width / 2 - glyph.width))),
                    max(3, min(y - top, clearance - glyph.height)),
                ))
            else:
                block.text(x, layout_type['rankY'], ability or '—', layout_type['statSize'],
                           INK['quiet'], role='bold', limit=width)
        else:
            color = data['deltaColor'] if field == 'delta' else INK['ivory']
            size = layout_type['sampleSize'] if field == 'n' else layout_type['statSize']
            block.text(x, layout_type['statY'], data[field], size, color,
                       role='bold' if field == 'n' else 'number', limit=width,
                       rate_value=data['win'] if field in ('win','heldWin') else None)
        label = '技能强化' if field == 'rank' and ability and not row['ranked'] else LABELS[field]
        if field == 'rank' and row.get('low'):
            label = '低样本位次'
        if field in ('win', 'heldWin') and row.get('best'):
            label = '达标胜率最高'
        block.text(x, layout_type['labelY'], label, layout_type['labelSize'], INK['quiet'], limit=width)
    return image


def normal_ink(row, spec, data, vertical, *, reserve_icon=False, elements=None):
    image = Image.new('RGBA', (644, 285))
    block = Typeset(image, row.get('portraitHeroId'))
    legacy = spec['width'] == 329
    scale = 1.46 if legacy else 1.29
    inset = (644 - spec['width'] * scale) / 2
    x_at = lambda x: inset + x * scale
    y_at = lambda y: 28 + y * vertical * scale

    def text(x, y, value, size, color='ivory', align='middle', role='text', limit=None):
        real_color = data['deltaColor'] if color == 'delta' else INK[color]
        block.text(x_at(x), y_at(y), value.format_map(data), size * scale,
                   real_color, align, role, limit,
                   rate_value=data['win'] if '{win}' in value or '{heldWin}' in value else None)

    def line(x, y, x2, y2):
        block.draw.line((round(x_at(x)), round(y_at(y)), round(x_at(x2)), round(y_at(y2))),
                        fill=(116, 129, 122, 170))

    if elements is None:
        elements = spec['normal']
    for kind, *args in elements:
        if kind == 'text':
            text(*args, limit=160 if '{name}' in args[2] and legacy else None)
        elif kind == 'icon':
            x, y, diameter = args
            size = min(diameter, 56 if legacy else 60) * scale
            center_x, center_y = x_at(x), y_at(y + diameter / 2) - size / 2
            if reserve_icon:
                pixels = round(size)
                left, top = round(center_x - pixels / 2), round(center_y - pixels / 2)
                block.draw.rectangle((left, top, left + pixels - 1, top + pixels - 1), fill=INK['ivory'])
            else:
                block.icon(center_x, center_y, row.get('id'), size)
        elif kind == 'line':
            line(*args)
        elif kind == 'rank':
            x, y, size, *align = args
            if spec['id'] not in ('bareRank', 'bareTrust'):
                size = min(size, 74)
            block.rank(x_at(x), y_at(y), data, size * scale, align[0] if align else 'middle',
                       limit=154 if legacy else 199, numeral_scale=spec.get('numeralScale', 1))
        elif kind == 'metric':
            field, x, y, size = args
            text(x, y, '{' + field + '}', size, 'delta' if field == 'delta' else 'ivory',
                 role='number' if field != 'n' else 'bold', limit=152)
            text(x, y + max(23, size * .62 + 8), LABELS[field], 14, 'quiet')
        elif kind == 'small':
            field, x, y = args
            label = '样本' if field == 'n' else LABELS[field]
            text(x, y, label + ' {' + field + '}', 13 if field == 'n' else 16,
                 'delta' if field == 'delta' else 'quiet', limit=164)
        elif kind == 'name':
            x, y, size = args
            text(x, y, '{name}', size, role='bold', limit=166)
        elif kind in ('cap', 'value'):
            field, x, y, *size = args
            text(x, y, '{' + field + '}' if size else LABELS[field], size[0] if size else 16,
                 'ivory' if size else 'quiet', role='number' if size else 'text', limit=155)
        elif kind == 'row':
            field, x, end, y = args
            text(x, y, LABELS[field], 14, 'quiet', 'start')
            # Keep the value out of the label's text column even for exact numerals.
            text(end, y, '{' + field + '}', 18 if field == 'n' else 22,
                 'delta' if field == 'delta' else 'ivory', 'end', 'number', (end - x - 56) * scale)
        elif kind == 'ruler':
            x, end, y = args
            line(x, y, end, y)
            for i in range(5):
                at = x + (end - x) * i / 4
                line(at, y - 3, at, y + 3)
            if row['ranked']:
                at = x_at(x + (end - x) * (row['rank'] - 1) / max(1, row['total'] - 1))
                middle = y_at(y)
                block.draw.ellipse((round(at - 4), round(middle - 4), round(at + 4), round(middle + 4)),
                                   fill=INK['gold'])
    return image


def _symbol_span(asset):
    """Longest bright edge, ignoring transparent padding and the dark motif."""
    if asset is None:
        return 0
    red, green, blue, alpha = asset.split()
    peak = ImageChops.lighter(red, ImageChops.lighter(green, blue))
    bounds = ImageChops.multiply(peak, alpha).point(_SYMBOL_LUT).getbbox()
    if not bounds:
        return 0
    left, top, right, bottom = bounds
    return max(right - left, bottom - top)


_SYMBOL_LUT = tuple(255 if value > 145 else 0 for value in range(256))


@lru_cache(maxsize=512)
def _symbol_size(path, identifier, compact):
    # Use the actual downsampled artwork. Snapshot paths include the revision,
    # so a replacement icon is measured again even if its rune ID is reused.
    from panel_tactical import _icon

    base, target, limit = (28, 16, 34) if compact else (48, 28, 66)
    span = _symbol_span(_icon(path, identifier, base))
    if not span or span >= target:
        return base
    # Even diameters keep the center on the same pixel. Check actual coverage
    # again after sampling, especially for the live 64 px atlas.
    size = max(base + 2, min(limit, 2 * round(base * target / (2 * span))))
    best, error = base, target - span
    direction = 0
    for _ in range(4):
        if not base < size <= limit:
            break
        measured = _symbol_span(_icon(path, identifier, size))
        distance = abs(target - measured)
        if measured >= span and (distance < error or (best == base and distance == error)):
            best, error = size, distance
        if measured == target or not measured:
            break
        step = 2 if measured < target else -2
        if direction and step != direction:
            break
        direction = step
        size += step
    return best


def footer_symbol_size(identifier, compact):
    import panel_tactical as ui
    path = ui.data.icon_path('aug', identifier, ui.asset_root()/'aug'/f'{identifier}.png')
    return _symbol_size(path, identifier, compact)


def name_wings(row, data, width, height, symbol_size=None):
    """Unboxed native type; keep the name and absolute rate centered between the two deltas."""
    import panel_tactical as ui

    image = Image.new('RGBA', (width, height))
    block = Typeset(image, row.get('portraitHeroId'))
    center = width / 2
    if height == 90:
        icon_y, icon_size, name_y, win_y = 17, 28, 46, 72
        metric_y, caption_y, metric_size, name_size = 34, 62, 28, 18
    else:
        icon_y, icon_size, name_y, win_y = 48, 48, 94, 133
        metric_y, caption_y, metric_size, name_size = 80, 114, 34, 24
    if symbol_size is None:
        symbol_size = footer_symbol_size(row.get('id'), height == 90)
    block.icon(center, icon_y, row.get('id'), max(icon_size, symbol_size))
    block.text(center, name_y, data['name'], name_size, INK['ivory'], role='bold', limit=168)
    block.text(center, win_y, data['win'], 23 if height == 90 else 30, INK['ivory'],
               role='number', limit=160, rate_value=data['win'])
    for x, label, delta in ((143, '同档差', row.get('deltaTierMean')),
                            (width - 143, '英雄差', row.get('otherDiff'))):
        if label == '同档差' and row.get('low'):
            block.text(x, metric_y, '样本不足', 21 if height == 90 else 25,
                       INK['ivory'], role='bold', limit=150)
            block.text(x, caption_y, data['n']+' 场', 16 if height == 90 else 19, INK['quiet'])
            continue
        valid = ui.data.number(delta) and -1 <= delta <= 1
        color = ui.POS if valid and delta > 0 else ui.NEG if valid and delta < 0 else INK['quiet']
        block.text(x, metric_y, ui.data.points(delta) if valid else '—', metric_size, color,
                   role='number', limit=150)
        block.text(x, caption_y, label + ' PT', 16 if height == 90 else 19, INK['quiet'])
    return image


def render(row, key, compact=False, *, rank_above=False, symbol_size=None):
    descriptor, presets = catalogue()
    spec = presets[key]
    if not row['measured']:
        from panel_design import missing_winrate_note
        height = descriptor['compactHeight' if compact else 'normalHeight']
        image = Image.new('RGBA', (descriptor['cardWidth'], height))
        Typeset(image).text(descriptor['cardWidth']/2, height-39, missing_winrate_note(row), 24, INK['quiet'])
        return image
    data = values(row)
    if key == 'signOnly':
        return name_wings(row, data, descriptor['cardWidth'],
                          descriptor['compactHeight' if compact else 'normalHeight'], symbol_size)
    if compact:
        return compact_image(row, spec, data, descriptor, rank_above=rank_above)
    position = spec['normalPlacement']
    elements = spec['normal']
    if rank_above and row['ranked']:
        elements = [element for element in elements if not rank_in_footer(element)]
    ink = normal_ink(row, spec, data, position['vertical'], elements=elements)
    if not ink.getbbox() and rank_above:
        return Image.new('RGBA', (descriptor['cardWidth'], descriptor['normalHeight']))
    budget = descriptor['normalHeight']
    top = position['top']
    bbox = ink.getbbox()
    if not bbox or bbox[1] < top or bbox[3] > top + budget:
        raise ValueError(f'Card preset {key} exceeds {budget} px')
    return ink.crop((0, top, descriptor['cardWidth'], top + budget))
