"""Scoreboard guide. Only the two painted route arrows have mouse targets."""
from functools import lru_cache
from math import ceil
import re

import numpy as np
from PIL import Image, ImageDraw, ImageColor, ImageChops, ImageEnhance

from banner_disc import platter
import panel_tactical as ui
from route_progress import bought_slots, credit_label
from single_line import fit_label, RUNE_SHORT_NAMES


_PAINT = {
    'silver': ('#10212b', '#06121b', '#92a8b3', '#92a8b3', '#92a8b3'),
    'gold': ('#161b1b', '#061015', '#c2a264', '#c2a264', '#c2a264'),
    'prismatic': ('#161d2b', '#080f1a', '#8ac6ce', '#bda6dd', '#dfceaa'),
}
_W, _H = 1520, 235
# Keep the original layout grid for glyphs and the native dial.
# At 4K the wings span x=546..3294, the recap ends at x=480. Only the
# backdrop and rules extend 34 px past each wing, leaving 32 px clear.
_WING_W = 1374
_FADE = 17
_VISIBLE_W = _WING_W + 2*_FADE
_RECAP_CLEARANCE = 240 + 16
_BACKUP_TITLE_Y = 136
_BACKUP_ITEM_Y = _BACKUP_TITLE_Y + 22
_ADVICE_Y = _BACKUP_ITEM_Y + 22.5
_BARS = (5, 8, 12, 10, 15, 19, 14, 16, 10, 11, 7, 4)


def tab_banner_area(w, h):
    """Top-aligned native HUD coordinates. Do not reuse the old two-wing y offset."""
    z = h / 1080
    width = min(round(_VISIBLE_W * z), w - 2*ceil(_RECAP_CLEARANCE*z))
    # Compact landscape viewports may have more usable pixels than
    # 800x600 after leaving room for the death recap. Preserve all older
    # placements and require enough rows for the native divider probe.
    if (w < 800 or h < 600) and (width < 514 or round(36*z) < 16):
        return None
    if width <= 0:
        return None
    return 'score-top', (w - width) // 2, 0, width, round(_H * z), ()


def _p(v):
    return round(v * 2)


def _box(x, y, size):
    return _p(x-size/2), _p(y-size/2), _p(x+size/2)-1, _p(y+size/2)-1


def _line(draw, pts, fill, width=2):
    draw.line([(_p(x), _p(y)) for x, y in pts], fill=fill, width=_p(width), joint='curve')


# Reference in 3840 x 2160 game pixels. The scoreboard trim starts at
# y=471. The dial itself is offset from screen centre and the two groups
# of bars are not quite mirror images. Left bounds inclusive, right exclusive.
_DIAL = (1917.5, 369.5, 126.)
_SPECTRUM = (
    (1588,1601,458), (1608,1620,444), (1627,1639,426), (1647,1659,437),
    (1666,1678,406), (1686,1698,437), (1705,1717,421), (1724,1736,432),
    (1744,1756,424), (1763,1775,405), (1783,1795,424), (1802,1814,437),
    (2030,2042,437), (2049,2061,424), (2068,2080,405), (2088,2100,424),
    (2107,2119,431), (2127,2139,421), (2146,2158,437), (2165,2177,406),
    (2185,2197,437), (2204,2216,427), (2224,2235,444), (2243,2255,458),
)


def _feather(t):
    v = np.clip(t, 0, 1)
    return 1 - v*v*(3 - 2*v)


def _native_cutout(alpha, x, y, offset):
    """Knock out just the game's dial and lit bars, in the 2x paint buffer."""
    x0 = (3840 - _p(_W)) // 2
    cx, cy, radius = _DIAL
    # Only the centre of the cached backdrop intersects the game artwork.
    disk = slice(int(cx-x0-radius-3)-offset, int(cx-x0+radius+4)-offset)
    r = np.hypot(x[None, disk]*2 + x0 - cx, y*2 - cy)
    alpha[:, disk] *= 1 - _feather((r - radius)/2)
    # Each solid stem stays clear all the way to its foot. The glow weakens
    # above the measured tip, without making the space between stems transparent.
    for left, right, tip in _SPECTRUM:
        strip = slice(left-x0-1-offset, right-x0+1-offset)
        local = x[strip]*2 + x0 + .5
        edge = np.minimum(local-left, right-local)
        side = 1 - _feather((edge + .75)/1.5)
        light = _feather((tip - 2*y)/max(6, .31*(470-tip)))
        alpha[:, strip] *= 1 - side * light


@lru_cache(maxsize=1)
def _backdrop_mask():
    # Only the dial and the bars vary vertically. All three paints share
    # these exact alpha samples. Keep one row for the two flat wings.
    width = _p(_W)
    x = np.arange(width, dtype=np.float32) / 2
    y = np.arange(70, _H, .5, dtype=np.float32)[:, None]
    u = np.minimum(x, _W-x) / _W * 100
    edge = _feather((np.abs(x-_W/2)-_WING_W/2)/_FADE)
    veil = np.interp(u, [0, 6, 18, 30, 39, 46, 50], [0, .73, .90, .89, .77, .65, .59])
    # Outside the title feather (55+142.5) and dial mask (100),
    # the existing formulas leave exactly the original veil in every row.
    center = slice(_p(760-200), _p(760+200))
    radius = np.hypot(x[center]-760, y-184)
    alpha = np.interp(radius, [0,55,100], [0,.06,1]) * veil[center]
    # Kill announcements share the route title's baseline. Feather the same
    # background under the label and arrows, stopping at the native dial rim.
    across = np.interp(u[center], [33, 40], [0, 1])
    down = np.interp(y, [70, 85, 92, 117, 121, 140, 160], [.15, .82, .96, .96, .91, .35, 0])
    title = across * down * np.interp(radius, [61, 62, 64], [0, .05, 1])
    # 整行渐隐: feather just the extra title shading. The review mask uses
    # 2x canvas pixels; x and y here are in logical 1080p units.
    row = .76 * _feather((np.abs(y-103)-11.5)/34) * _feather((np.abs(x[center]-760)-55)/142.5)
    alpha += (1 - alpha) * title * row
    # Preserve the existing announcement dimming behind the title. Restore the
    # continuous veil at the dial shoulders before cutting out the exact artwork.
    alpha += (veil[center] - alpha) * (1 - _feather((y-120)/16))
    del radius, row, title
    # The foot reaches 235 logical pixels either side of the middle.
    half = _p(235)
    left = width//2 - half
    band = slice(left, left+2*half)
    middle = np.broadcast_to(veil[band], (len(y), 2*half)).copy()
    middle[:, center.start-left:center.stop-left] = alpha
    del alpha
    distance = np.abs(x[band]-760)
    foot = 222 + 13 * _feather((distance-170)/65)
    lower = np.searchsorted(y[:, 0], 221.5)
    middle[lower:] *= np.clip((foot-y[lower:])*2, 0, 1)
    _native_cutout(middle, x[band], y, left)
    middle *= edge[band]
    middle *= 255
    row = Image.fromarray((veil*edge*255).astype('uint8')[None, :])
    return row, Image.fromarray(middle.astype('uint8')), left


def _background(paint):
    shade, base, outer, mid, inner = map(ImageColor.getrgb, _PAINT[paint])
    width = _p(_W)
    x = np.arange(width, dtype=np.float32) / 2
    y = np.arange(70, _H, .5, dtype=np.float32)[:, None]
    distance = np.abs(x-760)
    u = np.minimum(x, _W-x) / _W * 100
    edge = _feather((np.abs(x-_W/2)-_WING_W/2)/_FADE)
    # Expand the original row colours without filtering. The returned
    # canvas is owned by this render, never the cached final Tab frame.
    column = np.zeros((_p(_H), 1, 4), dtype=np.uint8)
    for i in range(3):
        column[_p(70):,:,i] = np.interp(y, [70,222], [shade[i],base[i]])
    result = Image.fromarray(column).resize((width, _p(_H)), Image.Resampling.NEAREST)
    row, center, left = _backdrop_mask()
    mask = Image.new('L', result.size)
    mask.paste(row.resize((width, _p(222-70)), Image.Resampling.NEAREST), (0, _p(70)))
    mask.paste(center, (left, _p(70)))
    result.putalpha(mask)
    colors = np.empty((width,4), dtype=np.uint8)
    for i in range(3):
        colors[:,i] = np.interp(u,[8,27,50],[outer[i],mid[i],inner[i]])
    for top, stops, values in [(70,[0,8,27,50],[0,.88,1,.94]),(222,[0,6,27,42],[0,.75,.95,0])]:
        colors[:,3] = np.interp(u,stops,values)*edge*255
        if top == 222:
            colors[:,3] = np.rint(colors[:,3] * (1 - _feather((distance-235)/48)))
        line = Image.fromarray(np.repeat(colors[None,:,:],4,axis=0))
        result.alpha_composite(line, (0,_p(top-1)))
    return result


def _draw_waves(draw, distance):
    for mid in (331, 1189):
        for side in (-1, 1):
            # Only the two outside accents can reach the short fade. Keep
            # all twelve bars and the existing clearance around the icons.
            outer = (mid-_W/2)*side > 0
            tight = outer and abs(mid-_W/2)+distance+26.5 > _WING_W/2
            offset, pitch = (distance-17, 3.1) if tight else (distance, 4.6)
            for i, height in enumerate(_BARS):
                x = _p(mid + side*(offset + (i-5.5)*pitch))
                strength = 205 * (.6 + .4*np.sin(i*np.pi/11))
                for j in range(_p(height)):
                    f = j/_p(height)
                    color = (int(142-69*f), int(74+151*f), 223, int(strength*(1-f**3)))
                    draw.line((x-2, 137-j, x+2, 137-j), fill=color)


def _font(size, bold=False):
    return ui.font(_p(size), bold=bold, text='中文')


def _text(draw, x, y, value, size, color='#efe6d4', bold=False):
    if not value:
        return
    font = _font(size,bold)
    left,top,right,bottom = font.getbbox(value)
    xy = (_p(x)-(left+right)//2, _p(y)-(top+bottom)//2)
    draw.text(xy,value,font=font,fill=color,stroke_width=1,stroke_fill='#020a10')


def _name_lines(value, size, room, bold=False):
    """Break a rune name only when needed, measuring both lines in the actual font."""
    value = value.strip()
    font = _font(size, bold)
    limit = _p(room)
    if font.getlength(value) <= limit:
        return [value]
    options = []
    for i in range(1, len(value)):
        first, last = value[:i].rstrip(), value[i:].lstrip()
        w1, w2 = font.getlength(first), font.getlength(last)
        if max(w1, w2) > limit:
            continue
        orphan = min(sum(c.isalnum() for c in s) for s in (first,last)) < 2
        awkward = last[0] in '，。！？；、：）】%·-…' or first[-1] in '（【'
        token = first[-1] + last[0]
        split_word = token.isascii() and token.isalnum() and token == value[i-1:i+1]
        boundary = ' ' in value[i-1:i+1] or first.endswith(('的','：','，','、','-'))
        # Prefer a phrase boundary within two character widths of the ideal break.
        score = abs(w1-w2) - (2.5*font.size if boundary else 0)
        options.append(((awkward,orphan,split_word,score,-w1), [first,last]))
    # If even two lines cannot fit this one label, leave the icon in place.
    return min(options)[1] if options else ['']


def _split(value, size, room, bold=False):
    """Keep the entire sentence and prefer punctuation over arbitrary wraps."""
    font = _font(size,bold)
    fits = lambda s: font.getlength(s) <= _p(room)
    if fits(value):
        return [value]
    cuts = [i for i in range(1,len(value)) if value[i-1] in '，；、。！？' and fits(value[:i]) and fits(value[i:])]
    if cuts:
        cut = min(cuts,key=lambda i:abs(font.getlength(value[:i])-font.getlength(value[i:])))
        return [value[:cut],value[cut:]]
    lines, line = [], ''
    for word in re.findall(r'[a-zA-Z0-9.]+%?|.[，。？！；、）]?',value):
        if line and not fits(line+word):
            lines.append(line.rstrip())
            line = ''
        line += word
    return lines + [line.strip()]


@lru_cache(maxsize=8)
def _portrait_mask(side):
    mask = Image.new('L', (side * 4, side * 4))
    ImageDraw.Draw(mask).ellipse((0, 0, mask.width - 1, mask.height - 1), fill=255)
    return mask.resize((side, side), Image.Resampling.BOX)


def _portrait(art, side):
    # Champion tiles have a baked-in square vignette. Inset the 120 px source
    # before resampling so the dark strips never meet the inner circular rim.
    inset = art.width // 12
    face = art.crop((inset, inset, art.width - inset, art.height - inset))
    face = face.resize((side, side), Image.Resampling.LANCZOS)
    face.putalpha(ImageChops.multiply(_portrait_mask(side), face.getchannel('A')))
    return face


def _icon(image, draw, kind, ident, x, y, size, color, owned=False, socket=False):
    if ident is None:
        return False
    art = ui.icon(kind,ident,_p(size) * (2 if kind == 'hero' else 1))
    if art is None:
        # A missing asset must not erase the entire scoreboard banner.
        return False
    square = kind == 'item'
    if socket:
        r = size/2 + 4
        # Clear the straight top rule and bend it around each socket.
        l,t,right,b = _box(x,y,size+8)
        draw.rectangle((l,t+_p(r-1),right,t+_p(r+1)-1),fill=(0,0,0,0))
        if square:
            _line(draw,[(x-r,y),(x-r,y+r-5),(x-r+5,y+r),(x+r-5,y+r),(x+r,y+r-5),(x+r,y)],color)
        else:
            draw.arc((l,t,right,b),0,180,fill=color,width=3)
    if kind == 'hero':
        art = _portrait(art, _p(size))
    elif not square:
        art=art.copy()
        mask=Image.new('L',art.size)
        ImageDraw.Draw(mask).ellipse((0,0,art.width-1,art.height-1),fill=255)
        art.putalpha(ImageChops.multiply(mask,art.getchannel('A')))
    elif owned:
        art=ImageEnhance.Brightness(art).enhance(.48)
    shape=draw.rectangle if square else draw.ellipse
    shape(_box(x,y,size+3),fill='#06121b',outline='#89e4c9' if owned else color,width=2)
    image.alpha_composite(art,_box(x,y,size)[:2])
    if owned:
        a,b=x+size*.35,y+size*.37
        draw.ellipse(_box(a,b,12),fill='#06141c')
        _line(draw,[(a-4,b),(a-1,b+3),(a+4,b-3)],'#89e4c9')
    return True


def _backup_row(group, icon, start_size):
    """Choose one text size and one gap for this row, independent of its neighbour."""
    count = len(group)
    width = 500
    names = [r['name'] for r in group]
    for fs in range(start_size, 11, -1):
        font = _font(fs)
        widths = [icon + 6 + font.getlength(name)/2 for name in names]
        remaining = width - sum(widths)
        if remaining >= 14*(count-1):
            gap = min((0, 0, 78, 45, 22)[count], remaining/max(1,count-1))
            return fs, [[name] for name in names], widths, gap
    # At the 10-character limit a balanced two-line name fits the narrowest cell.
    cell = (width-12*(count-1))/count
    font = _font(13)
    labels = [_name_lines(name,13,cell-icon-6) for name in names]
    widths = [icon + 6 + max(font.getlength(s) for s in lines)/2 for lines in labels]
    gap = min((0, 0, 78, 45, 22)[count], (width-sum(widths))/max(1,count-1))
    return 13, labels, widths, gap


def _backup_heading(draw, center, label):
    _text(draw,center,_BACKUP_TITLE_Y,label,15,'#d2bd89',True)


def _backup(image, draw, backup, held, metal):
    n = len(backup)
    if not n:
        return
    step = n if n<=3 else ceil(n/2)
    size = (0,38,34,30,25,23,23,21,21)[n]
    fs = (0,17,17,16,15,15,15,14,14)[n]
    rows = [backup[i:i+step] for i in range(0,n,step)]
    plans = [_backup_row(row,size,fs) for row in rows]
    _backup_heading(draw,331,'备选符文')
    for row, (group,(font,labels,widths,gap)) in enumerate(zip(rows,plans)):
        x = 331 - (sum(widths)+gap*(len(group)-1))/2
        y = 182 if len(rows)==1 else 162+row*32
        for entry,lines,w in zip(group,labels,widths):
            active = entry['id'] in held
            _icon(image,draw,'aug',entry['id'],x+size/2,y,size,metal,active)
            for k,line in enumerate(lines):
                _text(draw,x+(w+size+6)/2,y+(k-(len(lines)-1)/2)*(font+1.5),line,font,
                      '#89e4c9' if active else '#efe6d4')
            x += w+gap


def _equipment(image, draw, items, inventory, y, size, step, metal, *, main):
    paid = bought_slots(items,inventory) or ()
    first = 1189 - (len(items)-1)*step/2
    for i,item in enumerate(items):
        x = first+i*step
        if not _icon(image,draw,'item',item['id'],x,y,size,metal,i in paid,main):
            name = fit_label(item.get('name'), step-4, lambda s: _font(12).getlength(s)/2)
            _text(draw,x,y,name,12,'#89e4c9' if i in paid else '#efe6d4')


def _strategy(image, draw, alt, summary, inventory, metal, preview=''):
    # Keep a fixed first baseline even when the item row is empty. Prefer
    # the complete summary, then a complete preview. Never cut a condition.
    if alt:
        _backup_heading(draw,1189,'备选装备')
        _equipment(image,draw,alt,inventory,_BACKUP_ITEM_Y,22,42,metal,main=False)
    for value in (summary, preview):
        value = _display_text(value, 256)
        if not value:
            continue
        for size,max_lines,lead in ((15,2,18),(14,3,16)):
            lines = _split(value,size,495)
            if len(lines)<=max_lines and all(_font(size).getlength(s)<=_p(495) for s in lines):
                for i,line in enumerate(lines):
                    _text(draw,1189,_ADVICE_Y+i*lead,line,size,'#f4ead9')
                return


def _valid(r):
    # Only reject an unidentifiable hero or a layout we cannot represent.
    # A broken label, asset or cell should never take down its neighbours.
    if not isinstance(r,dict) or type(r.get('heroId')) is not int or r['heroId']<=0:
        return False
    for key, minimum, maximum in (('runes',1,4), ('backup',0,8), ('items',0,6), ('itemAlternatives',0,6)):
        values = r.get(key)
        if values is None and not minimum:
            continue
        if not isinstance(values,(tuple,list)) or not minimum<=len(values)<=maximum:
            return False
    return True


def _display_text(value, limit):
    if not isinstance(value,str) or not value.isprintable():
        return ''
    value=value.strip()
    return value if len(value)<=limit else ''


def _slots(values, *, runes=False):
    """Keep original indices, including blank cells. Never infer IDs from labels."""
    result=[]
    for value in values or ():
        row=value if isinstance(value,dict) else {}
        ident=row.get('id')
        if type(ident) is not int or not 0<ident<2**31:
            ident=None
        name=_display_text(row.get('name'),10 if runes else 16)
        if runes and not name:
            name=RUNE_SHORT_NAMES.get(ident,'')
        result.append({'id':ident, 'name':name})
    return result if any(slot['id'] or slot['name'] for slot in result) else []


def tab_route_available(route):
    return _valid(route) and bool(_display_text(route.get('title'),18))


def _render(progress,r,paint,*,show_credit=False,credit_color=ui.CREDIT_NAME,arrows=None):
    image=_background(paint)
    draw=ImageDraw.Draw(image)
    metal,inner=_PAINT[paint][-2:]
    core=_slots(r['runes'],runes=True)
    backup=_slots(r.get('backup'),runes=True)
    gear=_slots(r.get('items'))
    alt=_slots(r.get('itemAlternatives'))
    count,m=len(core),len(gear)
    cs=(0,60,56,48,44)[count]
    gs=(0,60,54,50,46,44,42)[m]
    dx=(0,180,180,174,127)[count]
    gx=min(114,454//max(1,m))
    _draw_waves(draw,ceil(max((count-1)*dx+cs,(m-1)*gx+gs)/2)+43.5)
    # Fit the two central lines between the healing timers and the band dial.
    title = _display_text(r.get('title'),18)
    try:
        byline = credit_label(r) if show_credit and title else ''
    except (TypeError,AttributeError,KeyError,IndexError):
        byline = ''
    if byline and _font(13).getlength(byline) > _p(275):
        byline = ''  # Never abbreviate a creator's identity.
    hero_y, size, title_y, ts = 65,34,93,17
    diameter = _p(size+5)
    image.alpha_composite(platter('#d7b773', diameter),
                          (_p(760)-diameter//2, _p(hero_y)-diameter//2))
    _icon(image,draw,'hero',r['heroId'],760,hero_y,size-4,inner)
    if title:
        title=title.removesuffix(_display_text(r.get('hero'),32)).strip() or title
        while _font(ts,True).getlength(title)>_p(275) and ts>14:
            ts-=.5
        _text(draw,760,title_y,title,ts,'#e6d2a0',True)
        if byline:
            ui.draw_credit(draw, (_p(760),_p(112)), byline, _font(13), credit_color)
        if sum(tab_route_available(v) for v in progress.routes)>1:
            for side,action in ((-1,'tab-prev'),(1,'tab-next')):
                x=760+side*151
                _line(draw,[(x-side*4,title_y-8),(x+side*4,title_y),(x-side*4,title_y+8)],'#cdbe91')
                if arrows is not None:
                    arrows[action]=(x,title_y)
    fs=(0,21,17,16,16)[count]
    for i,a in enumerate(core):
        # Only long labels in a four-rune row can reach the raised heading.
        size = 14 if count==4 and _font(fs,True).getlength(a['name'])>_p(dx-6) else fs
        lines = _name_lines(a['name'],size,265 if count==1 else dx-6,True)
        center = 112 if len(lines)>1 else 115
        x=331+(i-(count-1)/2)*dx
        held=a['id'] in progress.held
        _icon(image,draw,'aug',a['id'],x,70,cs,metal,held,True)
        for j,s in enumerate(lines):
            _text(draw,x,center+(j-(len(lines)-1)/2)*15,s,size,'#89e4c9' if held else '#efe6d4',True)
    _equipment(image,draw,gear,progress.inventory,70,gs,gx,metal,main=True)
    _backup(image,draw,backup,progress.held,metal)
    _strategy(image,draw,alt,r.get('summary'),progress.inventory,metal,r.get('preview'))
    return image


def render_tab_banner(progress,index,width,limit,columns,scale,paint='gold'):
    """Return the pixels and arrow targets in final panel-local coordinates."""
    from game_playbook import _Buttons
    def empty():
        return Image.new('RGBA',(width,limit))
    try:
        if not 0<=index<len(progress.routes):
            return empty(),_Buttons()
        route=progress.route(index)
        if not _valid(route):
            return empty(),_Buttons()
        arrows={}
        image=_render(progress,route,paint if paint in _PAINT else 'gold',show_credit=True,arrows=arrows)
    except (ValueError,KeyError,TypeError,AttributeError):
        return empty(),_Buttons()
    z=min(width/_VISIBLE_W,limit/_H,scale)
    size=(min(width,round(_VISIBLE_W*z)),min(limit,round(_H*z)))
    # Skip only the transparent margins of the 2x canvas.
    inset=_W-_VISIBLE_W
    box=(inset,0,image.width-inset,image.height)
    visible=image.crop(box)
    del image
    if visible.size != size:
        visible=visible.resize(size,Image.Resampling.LANCZOS)
    # Narrow clients limit the width first. Keep the disc at the native
    # HUD height so the portrait stays below the healing timers.
    top=round((limit-size[1])*_DIAL[1]/_p(_H))
    # On a transparent destination the source wins even at alpha=1.
    # Preserve zero RGB in all fully transparent pixels.
    if size == (width,limit):
        blank = visible
        blank.paste((0,0,0,0), mask=visible.getchannel('A').point([255]+[0]*255))
    else:
        blank = empty()
        blank.alpha_composite(visible,((width-size[0])//2,top))
    # The resampling halo around the raised portrait must not reach the timers.
    blank.paste((0,0,0,0), (round(width*.44),0,round(width*.56),round(45*z)))
    # Apply the same crop, rounded resize and vertical offset as the bitmap.
    # A narrow window can be width-limited even on a tall display.
    spots=_Buttons()
    sx,sy=size[0]/_VISIBLE_W,size[1]/_H
    dx,dy=max(8,round(13*sx)),max(10,round(15*sy))
    for action,(x,y) in arrows.items():
        cx=(width-size[0])//2+round((x-inset/2)*sx)
        cy=top+round(y*sy)
        spots[action]=(cx-dx,cy-dy,cx+dx,cy+dy)
    return blank,spots
