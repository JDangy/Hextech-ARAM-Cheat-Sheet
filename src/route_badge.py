"""Paint matched routes once per footer redraw, in client-area coordinates."""
from functools import lru_cache
from math import ceil

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

import draft_sheet_views as sheet
import panel_tactical as ui


def _titles(matches):
    routes = {}
    for route in matches:
        if route.get('core') and route['core'].get('id'):
            routes.setdefault(route['id'], route)
    cores = {}
    for route in routes.values():
        core = route['core']
        cores.setdefault(core['id'], core)
    if len(routes) > 1:
        return f'另有{len(routes)}套', list(cores.values())
    return next(iter(routes.values()))['title'] if routes else '', list(cores.values())


def _split(title):
    text = ''.join(title.replace('·', '').split())
    mid = (len(text)+1)//2
    return text[:mid], text[mid:]


def _seal(cores, diameter):
    # Use the same rim thickness (2/40) and tier art as the draft book.
    groups = {
        1: ((0, 0, 1),),
        2: ((.07, .07, .64), (.29, .29, .64)),
        3: ((.245, .01, .51), (.02, .42, .51), (.47, .42, .51)),
    }
    image = Image.new('RGBA', (diameter, diameter))
    for core, (x, y, scale) in zip(cores, groups[min(3, len(cores))]):
        size = round(diameter*scale)
        canvas = ui.Canvas(40, 40, size/40, frame=False)
        sheet._ring(canvas, core, 0, 0, 40)
        stamp = canvas.image
        if stamp.width != size:
            stamp = stamp.resize((size, size), Image.Resampling.LANCZOS)
        image.alpha_composite(stamp, (round(x*diameter), round(y*diameter)))
    return image


@lru_cache(maxsize=128)
def _lettering(lines, size):
    # Measure actual ink, including Latin overhangs. Leave air inside the label.
    glyphs = []
    for line in lines:
        # Direct 10px YaHei hinting can put 12 rows of ink in an 11px line.
        # Rasterize that size at 4x and reduce it once, without cropping strokes.
        factor = 4 if size == 10 else 1
        face = ui.font(size*factor, bold=True, text=line)
        l, t, r, b = face.getbbox(line)
        glyph = Image.new('L', (max(1, r-l), max(1, b-t)))
        ImageDraw.Draw(glyph).text((-l, -t), line, font=face, fill=255)
        glyph = glyph.crop(glyph.getbbox())
        if factor > 1:
            target = max(1, round(glyph.width/factor)), max(1, round(glyph.height/factor))
            glyph = glyph.resize(target, Image.Resampling.LANCZOS)
        glyphs.append(glyph)
    return glyphs


FINISH = {
    'silver': ('526d87', '3d546d', '293e56', 'f5fcff', 'dfedfc'),
    'gold': ('956a29', '79511c', '57360f', 'fff9de', 'ffe8b5'),
    'prismatic': ('614b90', '494880', '284b70', 'fff8ff', 'efe3ff'),
}


@lru_cache(maxsize=96)
def _paint_label(tier, lines, size, font_size):
    """Fit the native YaHei Bold ink to equal outer margins at 4x."""
    a,b,c,light,shade=FINISH.get(tier, FINISH['prismatic'])
    face=ui.font(font_size*4,bold=True,text=''.join(lines))
    scale=4
    w,h=(n*scale for n in size)
    y,x=np.mgrid[0:h,0:w].astype(np.float32)
    x=(x+.5)/w
    y=(y+.5)/h
    t=.90*x+.10*y
    color=_ramp(a,b,np.minimum(1,2*t))+_ramp(b,c,np.maximum(0,2*t-1))-_rgb(b)
    # A soft top shoulder, with no outline or corners drawn over the text.
    color+=(4*np.exp(-y*6)-8*np.exp((y-1)*12))[...,None]
    mask=Image.new('L',(w,h))
    ImageDraw.Draw(mask).rounded_rectangle((0,0,w-1,h-1),4*scale,fill=255)
    ink=Image.new('L',(w,h))
    glyphs=[]
    for line in lines:
        l,top,r,bottom=face.getbbox(line)
        row=Image.new('L',(r-l,bottom-top))
        ImageDraw.Draw(row).text((-l,-top),line,font=face,fill=255)
        glyphs.append(row.crop(row.getbbox()))
    # Keep all glyphs inside the area already cleared by _label,
    # including compact two-row labels beside dense footer statistics.
    margin=max(2,round(h*.046))
    gap=min(round(h/12),max(2,h-2*margin-sum(g.height for g in glyphs)))
    limit_w=w-2*margin
    limit_h=(h-2*margin-(len(lines)-1)*gap)//len(lines)
    glyphs=[g.resize((min(limit_w,g.width),min(limit_h,g.height)),Image.Resampling.LANCZOS)
            if g.width>limit_w or g.height>limit_h else g for g in glyphs]
    occupied=sum(g.height for g in glyphs)+(len(glyphs)-1)*gap
    ty=(h-occupied)//2
    for row in glyphs:
        ink.paste(row,((w-row.width)//2,ty))
        ty+=row.height+gap
    shadow=Image.new('L',(w,h))
    shadow.paste(ink,(0,scale))
    shadow=shadow.filter(ImageFilter.GaussianBlur(.65*scale))
    color*=(1-.36*np.asarray(shadow,dtype=np.float32)/255)[...,None]
    # Keep thin strokes readable after the client's second downsample.
    result=Image.fromarray(np.clip(color+.5,0,255).astype(np.uint8))
    result=result.resize(size,Image.Resampling.LANCZOS)
    fg=Image.fromarray(_ramp(light,shade,y).astype(np.uint8)).resize(size,Image.Resampling.LANCZOS)
    coverage=ink.resize(size,Image.Resampling.LANCZOS).point(lambda p:round(255*(p/255)**.86))
    result.paste(fg,mask=coverage)
    result.putalpha(mask.resize(size,Image.Resampling.LANCZOS))
    return result


def _rgb(code):
    return np.frombuffer(bytes.fromhex(code), np.uint8).astype(np.float32)


def _ramp(start, finish, t):
    return _rgb(start) + t[...,None]*(_rgb(finish)-_rgb(start))


def _tag(lines, width, height, size, tier):
    return _paint_label(tier, lines, (width, height), size)


def _label(title, scale, edge, clear, tier=None):
    """All search bounds are relative to a 644 x 1058 card."""
    def px(n):
        return round(n*scale)

    clean = ''.join(title.replace('·', '').split())
    if not clean:
        return
    candidates = []
    if len(title) <= 48:
        candidates.extend(((title,), px(size), 36) for size in (24, 22))
    heights = (48, 44, 42, 40) if scale <= .51 else (48, 44)
    def double(text):
        halves = _split(text)
        if all(halves):
            candidates.extend((halves, max(10, px(18)), h) for h in heights)
    if len(clean) <= 48:
        double(clean)
    # Bound raster work for imported titles. Keep both rows balanced.
    for count in (14, 12, 10, 8, 6):
        if len(clean) > count:
            double(clean[:count-1] + '…')
    rooms = {}
    for lines, size, h in candidates:
        glyphs = _lettering(lines, size)
        height = px(h)
        # The narrowest 1080p case uses the 4x ink fit in _paint_label.
        if h != 40 and height < len(lines)*max(g.height for g in glyphs)+1:
            continue
        ink = max(g.width for g in glyphs)
        minimum = ink + px(10)
        if minimum > px(144):
            continue
        for right in dict.fromkeys((min(edge, px(518)), px(512), px(508))):
            # At 1080p some compact PT columns have two rows of faint
            # antialiasing below the letters. Fit the plate below both of them.
            narrow = len(lines) == 2 and h <= 44 and scale <= .51
            # Keep clear of the y=999 bevel even after independent pixel rounding.
            if len(lines) == 1:
                positions = range(952, 937, -1)
            else:
                positions = (*range(944, 937, -2), *range(946, 999-h, 2))
            for y in positions:
                top = px(y)
                if top + height >= px(999):
                    continue
                key = top, height, right, narrow
                if key not in rooms:
                    rooms[key] = clear(*key)
                room = rooms[key]
                if room >= minimum:
                    width = min(px(144), room, ink+px(16))
                    return right-width, top, _tag(lines, width, height, size, tier)


def _place(rect, title, cores, footer, anchor, frame, tier=None):
    x, y, w, h = rect
    scale = min(w/644, h/1058)
    def px(n):
        return round(n*scale)

    # Only inspect the lower right pocket. A blank captured frame is never
    # required, and no part of the original statistics is moved to make room.
    x0, y0 = px(350), px(924)
    ax, ay = anchor
    region = (x+x0, y+y0, x+w, y+h)
    part = footer.crop((x+x0-ax, y+y0-ay, x+w-ax, y+h-ay))
    alpha = np.asarray(part.getchannel('A'))
    mask = (alpha > 0).astype(np.uint8)
    pad = max(1, round(w/160))
    kernel = np.ones((2*pad+1, 2*pad+1), np.uint8)
    protected = cv2.dilate(mask, kernel)
    for base in (108, 92, 80, 68):
        diameter = px(base)
        left, top = px(630)-diameter, px(1045)-diameter
        area = protected[top-y0:top-y0+diameter, left-x0:left-x0+diameter]
        if not area.any():
            break
        yy, xx = np.nonzero(area)
        radius = diameter/2
        if np.all((yy+.5-radius)**2+(xx+.5-radius)**2 > (radius+1)**2):
            break
    else:
        return []
    pieces = [(x+left, y+top, _seal(cores, diameter))]
    if not title:
        return pieces

    if frame is not None:
        if hasattr(frame, 'bright_footer'):
            native = frame.bright_footer(region)
        else:
            from choice_layout import _bright_footer_pixels
            native = _bright_footer_pixels(np.asarray(frame.crop(region))[:, :, :3])
        mask |= native
        protected = cv2.dilate(mask, kernel)
    slim = None
    def clear(top, height, right, narrow):
        nonlocal slim
        if narrow and slim is None:
            # Keep every source pixel intact but reserve extra vertical space
            # only for visible ink, matching the footer's >4 threshold.
            visible = (alpha > 4).astype(np.uint8)
            if frame is not None:
                visible |= native
            slim = cv2.dilate(visible, np.ones((3, 5), np.uint8)) | mask
        guard = slim if narrow else protected
        strip = guard[top-y0:top-y0+height, px(360)-x0:right-x0]
        occupied = np.flatnonzero(strip.any(axis=0))
        return strip.shape[1] - (int(occupied[-1])+1 if occupied.size else 0)

    tag = _label(title, scale, left-px(4), clear, tier)
    if tag:
        tx, ty, plate = tag
        pieces.append((x+tx, y+ty, plate))
    return pieces


def render_badges(layout, rows, matches, footer, anchor, *, frame=None):
    """Return an expanded RGBA strip and its client origin, leaving footer intact."""
    centers = layout['routeBadgeCenters'] = {}
    if not matches or not layout.get('bands'):
        return footer, anchor
    pieces = []
    for i, (rect, band, row) in enumerate(zip(layout['frames'], layout['bands'], rows)):
        if not band or row.get('id') is None or not matches.get(i):
            continue
        title, cores = _titles(matches[i])
        if not cores or min(rect[2:]) < 160:
            continue
        added = _place(rect, title, cores, footer, anchor, frame, row.get('tier'))
        if added:
            x, y, disc = added[0]
            centers[i] = (x+disc.width//2, y+disc.height//2, disc.width)
            pieces.extend(added)
    if not pieces:
        return footer, anchor
    ax, ay = anchor
    layers = [(ax, ay, footer), *pieces]
    left = min(x for x, y, layer in layers)
    top = min(y for x, y, layer in layers)
    right = max(x+layer.width for x, y, layer in layers)
    bottom = max(y+layer.height for x, y, layer in layers)
    result = Image.new('RGBA', (right-left, bottom-top))
    result.info.update(footer.info)
    result.paste(footer, (ax-left, ay-top))
    for x, y, layer in pieces:
        result.alpha_composite(layer, (x-left, y-top))
    return result, (left, top)
