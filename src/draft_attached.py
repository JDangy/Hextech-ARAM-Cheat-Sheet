"""Read-only player stats aligned to a visual confirmation of the draft bench."""
from functools import lru_cache

from PIL import Image, ImageDraw, ImageOps

import panel_design as data
import panel_tactical as ui
from draft_bench_geometry import REFERENCE_HEIGHT, footer_boxes
from player_overview import hero_stats
from single_line import fit_label
from champion_titles import champion_title


WIDTH, HEIGHT = 360, 720
# The confirmed client layout has five 96px rows on the 861px reference viewport.
TEAM_LINES = tuple(round(y * HEIGHT / 861) for y in range(112, 593, 96))
INK = (11, 22, 32, 255)
SUBTITLE = '#d4d9d5'


class _DraftRail(ui.Canvas):
    """Use the same YaHei face for CJK text, percentages and ranks."""
    def text_font(self, size, bold, numeric, value):
        path = 'C:/Windows/Fonts/msyhbd.ttc' if bold else 'C:/Windows/Fonts/msyh.ttc'
        return ui.font_file(path, max(9, self.s(size)))


RANK_BANDS = ((10, '#62ff82'), (30, '#9cddaa'), (70, '#f6c350'),
              (90, '#fa9494'), (100, '#eb5153'))


def rank_ink(stats):
    """Match the reviewed green / gold / red scale across the entire hero pool."""
    rank, total = stats.get('rank'), stats.get('total')
    rate, games = stats.get('wr'), stats.get('games')
    if (type(rank) is not int or type(total) is not int or not 1 <= rank <= total
            or not data.number(rate) or not 0 <= rate <= 1 or not data.number(games) or games <= 0):
        return None
    return next(color for limit, color in RANK_BANDS if 100*rank <= limit*total)


def bench_leader(bench):
    """Unique highest historical win rate for the text-only fallback."""
    ranked = [(hero_stats(identifier).get('wr'), identifier) for identifier in bench]
    if not ranked or any(not data.number(rate) or not 0 <= rate <= 1 for rate,_ in ranked):
        return None
    ranked.sort()
    if len(ranked) > 1 and ranked[-1][0] == ranked[-2][0]:
        return None
    return ranked[-1][1]


@lru_cache(maxsize=24)
def _strip(identifier, width, height, header, current):
    """Crop the native splash at its original aspect and fade under both text columns."""
    if type(identifier) is not int or identifier <= 0:
        return None
    try:
        with Image.open(ui.asset_root()/'splash'/f'{identifier}.jpg') as source:
            art_width = round(width*1.19) if header else round(width*.75)
            art = ImageOps.fit(source.convert('RGBA'), (art_width, height),
                               method=Image.Resampling.LANCZOS, centering=(.5, .2 if header else .35))
    except (OSError, ValueError):
        return None
    if header:
        art = art.crop((art_width-width, 0, art_width, height))
        stops = ((.18, 0), (.36, .4), (.58, 1), (.78, .33), (1, .07))
        opacity = .52
    else:
        stops = ((.22, 0), (.39, .6), (.53, 1), (.75, 0))
        opacity = .21 if current else .17
    fade = Image.new('L', (art.width, 1))
    for (a, lo), (b, hi) in zip(stops, stops[1:]):
        for x in range(round(a*width), min(art.width, round(b*width))):
            t = max(0, min(1, (x/width-a)/(b-a)))
            fade.putpixel((x, 0), round(255*opacity*(lo+t*(hi-lo))))
    art.putalpha(fade.resize(art.size))
    return art


def _art_strip(canvas, identifier, top, height, *, current=False, header=False):
    art = _strip(identifier, canvas.s(WIDTH-8), canvas.s(height), header, current)
    if art is not None:
        canvas.image.alpha_composite(art, (canvas.s(4), canvas.s(top)))


def _portrait(identifier, size):
    path = ui.data.icon_path('hero', identifier, ui.asset_root()/'hero'/f'{identifier}.png')
    return _portrait_at(identifier, size, path)


@lru_cache(maxsize=32)
def _portrait_at(identifier, size, path):
    if type(identifier) is not int or identifier <= 0:
        return None
    try:
        with Image.open(path) as source:
            return ImageOps.fit(source.convert('RGBA'), (size, size), method=Image.Resampling.LANCZOS)
    except (OSError, ValueError):
        return None


def _avatar(c, identifier, x, y, size, current=False):
    c.rect((x, y, x+size, y+size), ui.BRASS if current else (120, 103, 80, 255), radius=0)
    art = _portrait(identifier, c.s(size-5))
    if art is not None:
        c.rect((x+1.5, y+1.5, x+size-1.5, y+size-1.5), '#050a11', radius=0)
        c.image.alpha_composite(art, (c.s(x+2.5), c.s(y+2.5)))
    else:
        c.icon('hero', identifier, x+2, y+2, size-4)


def _bench_fallback(c, bench):
    """Keep confirmed LCU candidates readable if portrait placement is obscured."""
    top = TEAM_LINES[-1]+12
    c.text(18, top+4, '备选席', 13, ui.BRASS, True)
    c.text(340, top+6, '胜率 / 位次 · 客户端顺序', 10, ui.MUTED, right=True)
    c.line(top+24,18,340)
    for index, identifier in enumerate(bench[:10]):
        x, y = 18+(index%2)*164, top+29+(index//2)*27
        stats = hero_stats(identifier)
        c.icon('hero',identifier,x,y,22)
        name = fit_label(champion_title(identifier, stats.get('name') or '待选'), 53, lambda text: c.text_width(text, 11, True))
        c.text(x+25,y+5,name,11,ui.IVORY,True)
        color = rank_ink(stats)
        c.text(x+119,y+5,data.percent(stats.get('wr')),11,color or ui.IVORY,True,right=True)
        c.text(x+155,y+3,stats.get('rank') or '—',14,color or ui.BRASS,True,right=True,numeric=True)


def render_rail(event, scale, *, bench_fallback=(), rune_layout='columns'):
    from draft_sheet_views import draw_runes
    c = _DraftRail(WIDTH, HEIGHT, scale)
    c.draw.rectangle((0, 0, c.image.width-1, c.image.height-1), fill='#09141b')
    draft = event['draft']
    own = draft.get('selfChampionId')
    stats = hero_stats(own)
    _art_strip(c, own, 4, 64, current=True, header=True)
    _avatar(c, own, 17, 12, 52, current=True)
    title = champion_title(own, stats.get('name') or event.get('hero') or '待选')
    c.text(80, 13, title, 20, ui.IVORY, True, max_width=139)
    c.text(80, 42, '当前英雄 · '+data.games(stats.get('games')), 12, SUBTITLE, True, max_width=142)
    color = rank_ink(stats)
    c.text(330, 13, data.percent(stats.get('wr')), 24, color or ui.IVORY, True, right=True)
    rank = stats.get('rank') or '—'
    total = stats.get('total') or '—'
    c.text(330, 43, f'第 {rank} / {total} 位', 13, color or ui.BRASS, True, right=True)
    c.text(17, 74, '队伍已选', 13, ui.BRASS, True)
    show_bench = bool(bench_fallback and event.get('draftBenchOpen'))
    if bench_fallback:
        c.text(87, 75, '返回符文  ‹' if show_bench else '查看备选席  ›', 11, ui.BRASS, True)
    c.text(252, 74, '胜率', 12, SUBTITLE, True, right=True)
    c.text(338, 74, '全英雄位次', 12, SUBTITLE, True, right=True)

    team = draft.get('team') or ()
    for index, (top, bottom) in enumerate(zip(TEAM_LINES, TEAM_LINES[1:])):
        member = team[index] if index < len(team) else {}
        identifier = member.get('championId')
        current = bool(member.get('isSelf'))
        shade = (26, 27, 21, 255) if current else INK
        c.draw.rectangle((c.s(2), c.s(top+1), c.s(358), c.s(bottom-1)), fill=shade)
        _art_strip(c, identifier, top+1, bottom-top-2, current=current)
        c.line(top, 3, 356)
        if current:
            c.draw.rectangle((c.s(3), c.s(top+2), c.s(5), c.s(bottom-2)), fill=ui.BRASS)
        portrait = 68
        _avatar(c, identifier, 17, (top+bottom-portrait)/2, portrait, current=current)
        s = hero_stats(identifier)
        label = champion_title(identifier, s.get('name') or ('英雄待识别' if identifier else '待选'))
        rate = data.percent(s.get('wr'))
        room = 252 - c.text_width(rate,20,True) - 95 - 7
        font_size = next((v for v in (17,16,15,14) if c.text_width(label,v,True)<=room),13)
        c.text(95, top+20, label, font_size, ui.BRASS if current else ui.IVORY, True, max_width=room)
        c.text(95, top+46, f'{index+1}楼'+(' · 你' if current else ''), 12, SUBTITLE, True)
        if identifier:
            color = rank_ink(s)
            c.text(252, top+31, rate, 20, color or ui.IVORY, True, right=True)
            rank = s.get('rank')
            if rank:
                rank_left = 338-c.text_width(str(rank), 25, True, True)
                c.text(rank_left-5, top+34, '第', 13, color or ui.BRASS, True, right=True)
            c.text(338, top+29, rank or '—', 25, color or ui.BRASS, True, right=True, numeric=True)
    c.line(TEAM_LINES[-1], 3, 356)
    if show_bench:
        _bench_fallback(c,bench_fallback)
    else:
        draw_runes(c, event, title, rune_layout)
    # Keep Canvas' text metrics but replace its shared clipped-corner silhouette.
    image = c.finish()
    image.putalpha(255)
    for inset, stroke in ((0, ui.BRASS), (c.s(3), ui.RULE)):
        c.draw.rectangle((inset, inset, image.width-1-inset, image.height-1-inset),
                         outline=stroke, width=max(1, c.s(1)))
    return image


def bench_can_attach(frames, client_height):
    return bool(footer_boxes(frames, client_height))


def render_bench(bench, frames, leader, client_height=REFERENCE_HEIGHT, *, rank_enabled=True, frame_width=0):
    """Draw corner ranks and optional portrait frames independently."""
    footers = footer_boxes(frames, client_height)
    if not footers:
        raise ValueError("No space for the selected bench layout")
    # At 58 px the reference key starts 4 px left of the portrait. Reserve
    # the dark stroke too, without letting the layer enter the timer band.
    pad = max(3,round(frames[0][2]*.12))
    left = max(0,frames[0][0]-pad)
    top = max(0,min(y for _,y,_,_ in frames)-pad)
    right = frames[-1][0]+frames[-1][2]+pad
    bottom = min(footers[0][3], max(y+h for _,y,_,h in frames)+pad)
    image = Image.new('RGBA',(right-left,bottom-top))
    draw = ImageDraw.Draw(image)
    for identifier,(x,y,w,h) in zip(bench,frames,strict=True):
        if type(identifier) is not int or identifier <= 0:
            continue
        stats = hero_stats(identifier)
        rank = stats.get('rank')
        if type(rank) is not int or rank < 1:
            continue
        x,y = x-left,y-top
        color = rank_ink(stats)
        if frame_width and color:
            draw.rectangle((x, y, x+w-1, y+h-1), outline=color,
                           width=max(1, round(frame_width*w/58)))
        if not rank_enabled:
            continue
        label = str(rank)
        font = ui.font(round(h*(19 if rank >= 100 else 20)/58),True,False,label)
        stroke = max(1,round(h/38))
        # Pillow anchors to ink, whereas the CSS line box includes descent.
        baseline = min(y+h+round(h*4/58),image.height-stroke-1)
        draw.text((x-round(w*4/58),baseline),label,font=font,anchor='lb',
                  fill=color or '#e1cf99',stroke_width=stroke,stroke_fill='#010407')
    return image,(left,top)
