"""Loading-screen side panels with a five-portrait strip for each team."""
from math import ceil

from PIL import Image

import game_playbook
import panel_design as data
import panel_tactical as ui
from match_headliner import label as headliner_label
from player_overview import snapshot
from single_line import fit_label


WIDTH = 224
PAD = 13
TABLE_BOTTOM = 187
PANEL_GAP = 12
PERSONAL_HEIGHT = 420
GUIDE_LINE = 18
PAGE_ROWS = 3
NAME_SIZE = 14
RATE_SIZE = 14
DELTA_SIZE = 13
UNIT_SIZE = 10
META_SIZE = 11
HERO_SHORT_NAMES = {20: '努努', 136: '龙王', 888: '烈娜塔'}
TIERS = (('prismatic', '棱彩'), ('gold', '黄金'), ('silver', '白银'))


def placement(width, height):
    margin = max(8, round(width * .006))
    gutter = min(width * .122, height * .217)
    scale = min(height / 1080, (gutter - margin) / WIDTH)
    return margin, round(height * .115), scale


def _center(canvas, y, value, size, color=ui.IVORY, bold=False, *, center=WIDTH/2, limit=WIDTH-2*PAD):
    value = fit_label(value, limit, lambda text: canvas.text_width(text, size, bold))
    canvas.text(center-canvas.text_width(value,size,bold)/2, y, value, size, color, bold)


def _compact_rates(canvas, champions, table):
    column = (WIDTH-2*PAD)/5
    return any(canvas.text_width(data.percent(table.get(str(hero), {}).get('wr')), 11, True) > column-2
               for hero in champions)


def _roster(canvas, champions, table, own_hero, label, color, *, compact_rate=None):
    _center(canvas, 15, label, 16, color, True)
    slots = list(champions[:5])
    if not any(slots):
        _center(canvas, 86, '阵容待同步', NAME_SIZE, ui.MUTED, True)
        return

    slots.extend([None] * (5 - len(slots)))
    rows = [table.get(str(hero), {}) for hero in slots]
    wins = [data.percent(row.get('wr')) for row in rows]
    column = (WIDTH - 2*PAD) / 5
    if compact_rate is None:
        compact_rate = _compact_rates(canvas, slots, table)
    # At narrow window sizes Pillow keeps a 9px minimum font. Give each row
    # enough physical height, and move the percent sign into the shared legend.
    minimum_step = ceil(10 / canvas.scale) + 2
    name_y = 86 if compact_rate else 90
    win_y = max(109, name_y + minimum_step)
    rank_y = max(126, win_y + minimum_step)
    for index, (identifier, row, win) in enumerate(zip(slots, rows, wins)):
        center = PAD + (index + .5) * column
        canvas.icon('hero', identifier, center - 16.5, 51, 33)
        name = row.get('name') or '—'
        measure = lambda value: canvas.text_width(value, 10, True)
        if measure(name) > column - 2:
            name = HERO_SHORT_NAMES.get(identifier, name)
        shortened = fit_label(name, column - 2, measure)
        name = name[:1] if shortened in ('', '…') else shortened
        if compact_rate:
            win = win.removesuffix('%').removesuffix('.0')
        for text, y, size, ink, numeric in (
            (name, name_y, 10, ui.BRASS if identifier and identifier == own_hero else ui.IVORY, False),
            (win, win_y, 11, ui.IVORY, False),
            (row.get('rank') or '—', rank_y, 15, ui.BRASS, True),
        ):
            width = canvas.text_width(text, size, True, numeric)
            canvas.text(center - width/2, y, text, size, ink, True, numeric=numeric)

    totals = {row['total'] for row in rows if row.get('total')}
    suffix = ' / ' + str(totals.pop()) if len(totals) == 1 else ''
    legend_y = 161
    canvas.line(legend_y-9, PAD, WIDTH-PAD)
    caption = ('胜率 %' if compact_rate else '历史胜率') + '　·　全英雄位次' + suffix
    _center(canvas, legend_y, caption, UNIT_SIZE, ui.MUTED, True)


def _side_ids(ev):
    match = ev.get('loadingRoster') or {}
    allies = match.get('allies')
    if not allies:
        allies = [member.get('championId') for member in (ev.get('draft') or {}).get('team', [])]
    return allies, match.get('enemies') or []


def _material_height(kind, entries):
    return 51 if kind == 'item' else 21 + 30*ceil(len(entries)/2)


def _guide_materials(routes):
    for route in routes:
        core, backup = game_playbook._distinct_runes(route)
        groups = [('核心符文', 'aug', core), ('核心装备', 'item', route['items'])]
        if len(routes) == 1:
            groups.append(('备选符文', 'aug', backup[:2]))
        yield route, tuple(group for group in groups if group[2])


def _materials(canvas, y, label, kind, entries):
    _center(canvas, y, label, 12, ui.BRASS, True)
    if kind == 'item':
        ui.item_strip(canvas, entries, PAD, y+19, WIDTH-2*PAD, max_size=26, centered=True)
        return
    step = (WIDTH-2*PAD)/2
    for start in range(0,len(entries),2):
        pair = entries[start:start+2]
        top = y+19+30*(start//2)
        for index, entry in enumerate(pair):
            col = (WIDTH-2*PAD)/len(pair)
            center = PAD+(index+.5)*col
            lines = game_playbook._wrapped(entry['name'], step-28, 13, canvas.scale, bold=True)
            if len(lines)>2:
                lines[1:] = [fit_label(lines[1]+'…',step-28,lambda value: canvas.text_width(value,13,True))]
            name_width = max(canvas.text_width(line,13,True) for line in lines)
            x = center-(25+name_width)/2
            game_playbook._rune_icon(canvas,entry,x,top+2,20)
            name_y = top + (0 if len(lines)>1 else 6)
            for offset, line in enumerate(lines):
                canvas.text(x+25,name_y+13*offset,line,13,ui.IVORY,True)


def _tier_rows(canvas, groups, page):
    name_x = PAD + 23
    pt_right = WIDTH - PAD
    pt_value_right = pt_right - canvas.text_width('PT', UNIT_SIZE, bold=True) - 3
    # Take actual numeric measurements so the columns keep their alignment
    # and the name can use every pixel between the icon and the values.
    shown = []
    for tier, title, rows in groups:
        stats = []
        for row in rows[page*PAGE_ROWS:(page+1)*PAGE_ROWS]:
            delta = row.get('deltaTierMean')
            delta_label = data.points(delta)
            stats.append((row, data.percent(row.get('wr')), delta_label, delta))
        shown.append((tier, title, stats))
    pt_width = max((canvas.text_width(label, DELTA_SIZE, bold=True)
                    for _, _, rows in shown for _, _, label, _ in rows), default=0)
    win_width = max((canvas.text_width(win, RATE_SIZE, bold=True)
                     for _, _, rows in shown for _, win, _, _ in rows), default=0)
    delta_header = canvas.text_width('同档差', META_SIZE, bold=True)
    win_right = min(171, pt_value_right - pt_width - 8, pt_right - delta_header - 8)
    name_width = win_right - win_width - 7 - name_x
    title, win_title = '符文参考', '持有胜率'
    if PAD + canvas.text_width(title, NAME_SIZE, bold=True) + 6 > win_right - canvas.text_width(win_title, META_SIZE, bold=True):
        title, win_title = '符文', '胜率'
    canvas.text(PAD, 40, title, NAME_SIZE, ui.BRASS, True)
    canvas.text(win_right, 43, win_title, META_SIZE, ui.MUTED, True, right=True)
    canvas.text(pt_right, 43, '同档差', META_SIZE, ui.MUTED, True, right=True)
    for group_index, (tier, title, rows) in enumerate(shown):
        y = 62 + 98*group_index
        canvas.text(PAD,y,title,13,ui.RARITY[tier],True)
        if not rows and page == 0:
            canvas.text(PAD, y+24, '样本待补', NAME_SIZE, ui.MUTED, True)
        for index, (row, win, delta_label, delta) in enumerate(rows):
            yy = y + 17 + 25*index
            identifier = row.get('id')
            name = fit_label(row.get('name') or '待补充', name_width,
                             lambda value: canvas.text_width(value, NAME_SIZE, bold=True),
                             rune_id=identifier)
            canvas.icon('aug',identifier,PAD,yy+4,18)
            canvas.text(name_x, yy+7, name, NAME_SIZE, ui.IVORY, True)
            canvas.text(win_right, yy+8, win, RATE_SIZE, ui.IVORY, True, right=True)
            color = ui.POS if delta_label != '—' and delta > 0 else ui.NEG if delta_label != '—' and delta < 0 else ui.MUTED
            canvas.text(pt_value_right, yy+8, delta_label, DELTA_SIZE, color, True, right=True)
            if delta_label != '—':
                canvas.text(pt_right, yy+10, 'PT', UNIT_SIZE, ui.MUTED, True, right=True)


def _stack(team, personal):
    heads, body = team.finish(), personal.finish()
    y = team.s(TABLE_BOTTOM+PANEL_GAP)
    image = Image.new('RGBA',(heads.width,y+body.height))
    image.alpha_composite(heads)
    image.alpha_composite(body,(0,y))
    return image


def render_rosters_and_guides(ev, scale, page=0, *, champions=None):
    name, hero = ui.hero_identity(ev)
    routes = game_playbook._champion_routes(hero)[:2]
    allies, enemies = _side_ids(ev)
    if champions is None:
        champions = snapshot().get('rows', {})
    ranked = (ev.get('winrate') or {}).get('topRanked') or {}
    groups = [(tier, title, (ranked.get(tier) or {}).get('rows') or []) for tier, title in TIERS]
    page_count = max(1, max(ceil(len(rows) / PAGE_ROWS) for _, _, rows in groups))
    page %= page_count
    scope = ui.sample_scope_text(ev)

    allied = ui.Canvas(WIDTH, TABLE_BOTTOM, scale)
    enemy = ui.Canvas(WIDTH, TABLE_BOTTOM, scale)
    compact_rate = _compact_rates(allied, [*allies, *enemies], champions)
    _roster(allied, allies, champions, hero, '我方阵容', ui.CYAN, compact_rate=compact_rate)
    _roster(enemy, enemies, champions, None, '对方阵容', ui.NEG, compact_rate=compact_rate)

    summary_lines = 3 if len(routes)==1 else 2
    line_height = max(GUIDE_LINE, ceil(10/scale)+1)
    guide_heights = [(route, bits, 35 + sum(_material_height(kind, entries) for _,kind,entries in bits)
                      + summary_lines*line_height) for route,bits in _guide_materials(routes)]
    height = max(PERSONAL_HEIGHT, 86 + sum(row[2] for row in guide_heights))
    left = ui.Canvas(WIDTH, height, scale)
    right = ui.Canvas(WIDTH, height, scale)
    _center(left, 14, '我的符文 · '+name if hero else '我的符文', 14, ui.MUTED, True)
    _center(right, 14, '我的出装与玩法', 14, ui.MUTED, True)
    left.line(32, PAD, WIDTH-PAD)
    right.line(32, PAD, WIDTH-PAD)
    _tier_rows(left,groups,page)
    bottom = height - 52
    left.line(bottom, PAD, WIDTH-PAD)
    controls = {}
    if page_count > 1:
        page_label = f'{page+1} / {page_count}'
        _center(left, bottom+10, page_label, RATE_SIZE, ui.IVORY, True)
        shift = left.s(TABLE_BOTTOM+PANEL_GAP)
        for x, sign, action in ((PAD, '‹', 'loading-prev'), (WIDTH-PAD-34, '›', 'loading-next')):
            left.rect((x, bottom+5, x+34, bottom+31), fill=ui.RAISED, outline=ui.RULE)
            left.text(x+13, bottom+13, sign, 15, ui.IVORY, True)
            controls[action] = (left.s(x),shift+left.s(bottom+5),left.s(x+34),shift+left.s(bottom+31))
    _center(left, height-20, scope or '按样本充足的普通符文排名', META_SIZE, ui.MUTED)

    if not guide_heights:
        _center(right, 73, '暂无已核玩法', NAME_SIZE, ui.MUTED)
    y = 43
    for index,(route, bits, space) in enumerate(guide_heights):
        if index:
            right.line(y-7, PAD, WIDTH-PAD)
        _center(right, y, route['title'], 11, ui.MUTED)
        content_y = y+20
        for label, kind, entries in bits:
            _materials(right,content_y,label,kind,entries)
            content_y += _material_height(kind, entries)
        right.wrap(PAD, content_y+4, route['summary'], 11, ui.MUTED, width=WIDTH-2*PAD,
                   lines=summary_lines, line_height=line_height)
        y += space
    theme = ev.get('headliner') or {}
    right.line(bottom, PAD, WIDTH-PAD)
    _center(right,bottom+9,headliner_label(theme) or '赛季之星待确认',11,
            ui.BRASS if theme.get('name') else ui.MUTED,True)
    if theme.get('rule'):
        right.wrap(PAD, bottom+24, theme['rule'], 10, ui.MUTED,
                   width=WIDTH-2*PAD, lines=2, line_height=13)
    return (_stack(allied,left),controls,page_count), _stack(enemy,right)
