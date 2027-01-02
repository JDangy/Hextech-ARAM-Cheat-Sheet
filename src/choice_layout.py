"""Locate native augment cards and anchor the chosen footer heights."""
import time
from functools import lru_cache
from pathlib import Path
from perf_runtime import configure_threads
configure_threads()
import numpy as np
import cv2
cv2.setNumThreads(1)
from PIL import Image


SUPPORTED_COUNTS = (3, 4)
# The native detail window opens over the body of cards. The upper rail next
# to the icon stays exposed in that case; the middle rail covers upper HUDs.
RAIL_SPANS = ((.13, .34), (.33, .75))


def viewport_frames(width, height, count=3):
    w, h, gap = round(height * .298), round(height * .488), round(height * .045)
    left, top = round((width - count*w - (count-1)*gap) / 2), round(height * .178)
    return [(left + i*(w + gap), top, w, h) for i in range(count)]


def has_sidebar_space(frames, panel_left, gap):
    """All coordinates are relative to the game's client area."""
    x,_,width,_=frames[-1]
    return x+width+gap<=panel_left


def muted_frame_edge(rgb):
    """K/DA's tinted silver rails can be dim, but run down the same columns."""
    if rgb.size == 0:
        return False
    r, g, b = [rgb[:, :, i] for i in range(3)]
    low = rgb.min(axis=2)
    return _muted_rail(r,g,b,low,rgb.max(axis=2)-low)


def _muted_rail(r,g,b,low,spread):
    # Require a muted pink/silver color and a long vertical run. A few bright
    # pixels or a broad patch of color on a gameplay frame are insufficient.
    muted = ((low >= 68) & (r >= 96) & (r >= g * np.float32(.96))
             & (b >= g * np.float32(.85)) & (spread <= 80))
    return np.count_nonzero(muted.mean(axis=0) >= .73) >= max(2, round(r.shape[1] * .16))


def _frame_mask(a):
    # Bound float temporaries on the full-thumbnail fallback. Only pointwise
    # colors are split. Morphology and contours still see an unbroken image.
    if a.shape[0] * a.shape[1] <= 65536:
        return _frame_colors(a)
    mask = np.empty(a.shape[:2], dtype=np.bool_)
    rows = max(1, 65536 // a.shape[1])
    for y in range(0, len(a), rows):
        mask[y:y+rows] = _frame_colors(a[y:y+rows])
    return mask


def _frame_colors(a):
    r,g,b=[a[:,:,i] for i in range(3)]
    # Three fixed color planes. Avoid three per-pixel reductions of a full
    # thumbnail when a standard rail is missing.
    lo = np.minimum(np.minimum(r,g),b)
    hi = np.maximum(np.maximum(r,g),b)
    return ((r>145)&(g>115)&(b>65)&(r>b*np.float32(1.18))&(g>b*np.float32(1.08))&(r>g*np.float32(.98))) | ((lo>130)&((hi-lo)<100))


def _rail_regions(box):
    x,y,bw,bh=box
    for lo,hi in RAIL_SPANS:
        yield x+1,y+round(bh*lo),x+round(bw*.09),y+round(bh*hi)


def _is_rail(pixels,edge=None):
    if edge is None:edge=_frame_mask(pixels)
    return edge.size and (float(edge.mean())>=.10 or muted_frame_edge(pixels))


def _verified_rail(a,box,mask=None):
    x,_,bw,_=box
    if x<0 or x+bw>a.shape[1]:return False
    for left,top,right,bottom in _rail_regions(box):
        edge=None if mask is None else mask[top:bottom,left:right]
        if _is_rail(a[top:bottom,left:right],edge):
            return True
    return False


def _has_horizontal_detail(pixels):
    """A flat capture or full-width horizontal stripes cannot show card edges."""
    return pixels.shape[1]>1 and cv2.norm(pixels[:,1:],pixels[:,:-1],cv2.NORM_INF)>0


def _detail_range(width, frames):
    x, _, w, _ = frames[0]
    right = frames[-1][0] + frames[-1][2]
    return max(0, x-w//4), min(width, right+w//4)


def _standard_scale(width, height):
    scale = width / 1280
    # At 4x and above Pillow also performs integer reduction in thumbnail().
    if scale in (1.25, 1.5, 2, 2.5, 3) and height == 720*scale:
        return scale
    return None


class OutsideCardSample(ValueError):
    """A new layout or tooltip needs pixels outside the one-shot crop."""


class CardSample:
    """One native BGRX read. Keep coordinates in the game's full viewport."""
    mode = 'RGB'

    def __init__(self, size, origin, pixels):
        self.size = size
        self.width, self.height = size
        self.left, self.top = origin
        self.pixels = pixels

    def _bounds(self, box):
        x, y, right, bottom = box
        x, right = x-self.left, right-self.left
        y, bottom = y-self.top, bottom-self.top
        if x < 0 or y < 0 or right > self.pixels.shape[1] or bottom > self.pixels.shape[0]:
            raise OutsideCardSample(box)
        return x, y, right, bottom

    def bright_footer(self, box):
        """Read the native row pitch directly. X is padding, never a color."""
        x, y, right, bottom = self._bounds(box)
        pixels = self.pixels[y:bottom, x:right]
        dark = cv2.inRange(pixels, (0, 0, 0, 0), (70, 70, 70, 255))
        return np.logical_not(dark, out=dark)

    def crop(self, box):
        x, y, right, bottom = self._bounds(box)
        # Decode BGRX straight from the requested row and keep the source pitch.
        # A reversed NumPy channel view would materialize a second packed copy.
        source = memoryview(self.pixels).cast('B')
        pitch = self.pixels.strides[0]
        offset = y*pitch + x*4
        return Image.frombytes('RGB', (right-x, bottom-y), source[offset:], 'raw', 'BGRX', pitch)


def capture_card_sample(capture, rect, count):
    """Read rails, tooltip lines and optional live footers together, never mix ticks."""
    l, t, r, b = rect
    size = r-l, b-t
    scale = _standard_scale(*size)
    if scale is None or count not in SUPPORTED_COUNTS:
        return None
    boxes = viewport_frames(1280, 720, count)
    frames = [tuple(round(v*scale) for v in box) for box in boxes]
    left, right = _detail_range(size[0], frames)
    top = int(next(_rail_regions(boxes[0]))[1]*scale) - 8
    # All live footer checks stop at the card edge, above the reroll buttons.
    bottom = frames[0][1] + frames[0][3]
    w, h = right-left, bottom-top
    shot = capture.grab(dict(left=l+left, top=t+top, width=w, height=h))
    raw = getattr(shot, 'raw', None)
    if not isinstance(raw, (bytes, bytearray, memoryview)) or tuple(shot.size) != (w, h):
        return None
    if memoryview(raw).nbytes != w*h*4:
        return None
    return CardSample(size, (left, top), np.frombuffer(raw, np.uint8).reshape(h, w, 4))


def _scaled_standard(image,count):
    """Sample the same rails as the full RGB thumbnail, without a whole-frame copy."""
    scale=_standard_scale(image.width, image.height)
    if image.mode!='RGB' or scale is None:
        return None
    boxes=viewport_frames(1280,720,count)
    detail=False
    for box in boxes:
        for region in _rail_regions(box):
            left,top,right,bottom=region
            source = image
            bounds = tuple(v*scale for v in region)
            if isinstance(image, CardSample):
                # Bicubic needs two source radii on each side. Eight native
                # pixels include rounding and the largest supported 3x scale.
                x, y, end_x, end_y = map(int, bounds)
                x -= 8
                y -= 8
                source = image.crop((x, y, end_x+8, end_y+8))
                bounds = tuple(v-d for v,d in zip(bounds,(x,y,x,y)))
            strip=source.resize((right-left,bottom-top),Image.Resampling.BICUBIC,box=bounds)
            pixels=np.asarray(strip)
            if _is_rail(pixels):
                detail=detail or _has_horizontal_detail(pixels)
                break
        else:
            return None
    # A bright flash can flatten every sampled edge. Check the rest of the
    # thumbnail on the ordinary path before rejecting a real glowing row.
    if detail:
        return [tuple(round(v*scale) for v in box) for box in boxes]
    return None


def _locate_boxes(a,expected_count,fixed_footers):
    h,w=a.shape[:2]
    # With a known count and fixed footers both contour outcomes prefer these
    # exact boxes when every rail verifies. Test just those pixels first.
    if fixed_footers and expected_count in SUPPORTED_COUNTS:
        standard=viewport_frames(w,h,expected_count)
        if all(_verified_rail(a,box) for box in standard):
            return standard

    mask=_frame_mask(a)
    # Closing preserves binary 0/1 and findContours accepts any nonzero value.
    gold=cv2.morphologyEx(mask.view(np.uint8),cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
    contours,_=cv2.findContours(gold,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    boxes=[]
    for contour in contours:
        x,y,bw,bh=cv2.boundingRect(contour)
        # Width fractions alone reject real off-grid rails on 5:4 and
        # 32:9. Only admit an extra contour when it has native proportions
        # and a verified vertical rail. The row alignment checks still apply.
        if not (.32*h<bh<.73*h and .35<bw/bh<.9):
            continue
        if .1*w<bw<.23*w or ((w < 1.4*h or w > 2.8*h)
                and .26*h<bw<.33*h and .43*h<bh<.55*h
                and _verified_rail(a,(x,y,bw,bh),mask)):
            boxes.append((x,y,bw,bh))
    # Ambiguous frames do not earn placement over native game content.
    boxes.sort()
    counts=(expected_count,) if expected_count in SUPPORTED_COUNTS else SUPPORTED_COUNTS
    aligned=(len(boxes) in counts and max(y for x,y,bw,bh in boxes)-min(y for x,y,bw,bh in boxes)<.035*h
             and max(bw for x,y,bw,bh in boxes)/min(bw for x,y,bw,bh in boxes)<1.15
             and np.ptp(np.diff([box[0] for box in boxes]))<.025*w
             and abs((boxes[0][0]+boxes[-1][0]+boxes[-1][2])/2-w/2)<.04*w)

    if not aligned:
        # Animated prismatic glows sometimes connect the three contours. The
        # viewport geometry is only a proposal; real frame-edge pixels must agree.
        for count in counts:
            boxes=viewport_frames(w,h,count)
            if all(_verified_rail(a,box,mask) for box in boxes):break
        else:return None
    elif fixed_footers:
        # A hover glow can enlarge one contour by tens of pixels. Prefer the
        # common viewport geometry when its rails independently verify.
        standard = viewport_frames(w,h,len(boxes))
        if all(_verified_rail(a,expected,mask) for expected in standard):
            boxes=standard
        else:
            # Aligned contours describe a single card row even when the
            # viewport proposal is off. Keep the centres and share the scale.
            top = round(float(np.median([box[1] for box in boxes])))
            width = round(float(np.median([box[2] for box in boxes])))
            height = round(float(np.median([box[3] for box in boxes])))
            boxes = [(x + round((bw - width) / 2), top, width, height) for x, _, bw, _ in boxes]
    return boxes


def _rgb_thumbnail(image):
    """Keep the original Pillow filter and RGBX behavior on the full fallback."""
    pixels = image.pixels
    if image.width > 1280 or image.height > 720:
        # Map BGRX without copying. RGBX filters each byte independently.
        im = Image.frombuffer('RGBX', image.size, pixels, 'raw', 'RGBX', 0, 1)
        scale = _standard_scale(image.width, image.height)
        if scale is not None:
            # Exactly representable scales below Pillow's reduction threshold.
            # Each box addresses the whole source so bicubic taps cross seams.
            # Bound the horizontal pass instead of allocating 1280 x H x 4.
            rgb = np.empty((720, 1280, 3), np.uint8)
            for y in range(0, 720, 60):
                box = (0, y*scale, image.width, (y+60)*scale)
                strip = im.resize((1280, 60), Image.Resampling.BICUBIC, box=box)
                cv2.cvtColor(np.asarray(strip), cv2.COLOR_BGRA2RGB, dst=rgb[y:y+60])
            return rgb
        im.thumbnail((1280, 720))
        pixels = np.asarray(im)
        del im
    return cv2.cvtColor(pixels, cv2.COLOR_BGRA2RGB)


def locate(image,footprints=None,expected_count=None,footer_heights=None):
    original=image.size
    if footer_heights is not None and expected_count in SUPPORTED_COUNTS:
        frames=_scaled_standard(image,expected_count)
        if frames is not None:
            return place_footers(frames,original,footer_heights)
    if isinstance(image, CardSample):
        if image.left or image.top or image.pixels.shape[:2] != (image.height, image.width):
            # Unverified partial samples must fall back to the entire viewport.
            return None
        a = _rgb_thumbnail(image)
    else:
        im=image.convert('RGB');im.thumbnail((1280,720))
        a=np.asarray(im)
    h,w=a.shape[:2]
    boxes=_locate_boxes(a,expected_count,footer_heights is not None)
    if boxes is None:return None
    if not _has_horizontal_detail(a[h//3:h//3+1]) and not _has_horizontal_detail(a):
        return None
    sx,sy=original[0]/w,original[1]/h
    frames=[(round(x*sx),round(y*sy),round(bw*sx),round(bh*sy)) for x,y,bw,bh in boxes]
    if footer_heights is not None:
        return place_footers(frames, original, footer_heights)
    start=max(y+round(bh*.64) for x,y,bw,bh in boxes)
    # Each candidate band overlaps almost all the pixels of the previous one.
    # Count bright pixels once per row instead of reducing every rectangle.
    bright=a.max(axis=2)>105
    yy=None; fraction=.76
    # Bottom helper art leaves less vertical room in some rounds. Scale the
    # COMPLETE row within a bounded range, preserving its aspect and hierarchy.
    # Keep the same strict empty-pixel test; never paint over native descriptions.
    for fraction in (.76,.72,.68,.64):
        columns=[];inset=(1-fraction)/2
        for x,y,bw,bh in boxes:
            stripe=bright[:,max(0,x+round(bw*inset)-1):min(w,x+round(bw*(1-inset))+1)]
            prefix=np.concatenate((np.zeros(1,dtype=np.int64),np.cumsum(stripe.sum(axis=1))))
            columns.append((prefix,stripe.shape[1]))
        band_h=round(max(bw for x,y,bw,bh in boxes)*fraction*123/329)
        stop=min(y+round(bh*.985)-band_h for x,y,bw,bh in boxes)
        for candidate in range(stop-(stop-start)%2,start-1,-2):
            lo,hi=max(0,candidate-3),min(h,candidate+band_h+3)
            if all((prefix[hi]-prefix[lo])/((hi-lo)*width)<.006 for prefix,width in columns):
                yy=candidate;break
        if yy is not None:break
    if yy is None and footprints and len(footprints)==len(boxes):
        # Curved native borders may enter the transparent corners of our row.
        # Check the actual padded drawing footprint, independently per card,
        # instead of suppressing all three rows for one long description.
        bands=[];fractions=[]
        for index,(x,y,bw,bh) in enumerate(boxes):
            center=bright[y+round(bh*.6):y+round(bh*.82),x+round(bw*.2):x+round(bw*.8)]
            ink=np.flatnonzero(center.sum(axis=1)>center.shape[1]*.06)
            floor=y+round(bh*.64)
            if ink.size:floor=max(floor,y+round(bh*.6)+int(ink[-1])+4)
            placed=None
            for fraction in (.76,.72,.68,.64):
                width=round(bw*fraction);height=round(width*123/329)
                xx=x+round((bw-width)/2)
                mask=np.asarray(footprints[index].resize((width,height),Image.Resampling.LANCZOS))>4
                mask=cv2.dilate(mask.astype(np.uint8),np.ones((3,3),np.uint8)).astype(np.float32)
                area=float(mask.sum())
                scores=cv2.matchTemplate(bright[:,xx:xx+width].astype(np.float32),mask,cv2.TM_CCORR)[:,0]
                stop=min(h-height,y+round(bh*.985)-height)
                for candidate in range(stop,floor-1,-1):
                    if scores[candidate]/max(1,area)<.003:
                        placed=(round(xx*sx),round(candidate*sy),round((xx+width)*sx),round((candidate+height)*sy));break
                if placed:break
            bands.append(placed);fractions.append(fraction if placed else None)
        return {'bands':bands if any(bands) else None,'frames':frames,'frameSize':list(original),
                'widthFraction':min((v for v in fractions if v is not None),default=None),
                'perCardFractions':fractions,'evidence':'padded-alpha-footprint-below-native-body-text'}
    if yy is None:return {'bands':None,'frames':frames,'frameSize':list(original)}
    inset=(1-fraction)/2
    bands=[(round((x+bw*inset)*sx),round(yy*sy),round((x+bw*(1-inset))*sx),round((yy+band_h)*sy)) for x,y,bw,bh in boxes]
    return {'bands':bands,'frames':frames,'frameSize':list(original),'widthFraction':fraction,'evidence':'aligned-native-frames-and-empty-interiors'}


def place_footers(frames, frame_size, heights):
    """Scale the offline bands to the native frames, without reading card pixels."""
    from card_presets import official_cards

    geometry = official_cards()['geometry']
    card_height = geometry['cardHeight']
    bands = []
    for (x, y, width, frame_height), height in zip(frames, heights, strict=True):
        if height is None:
            bands.append(None)
            continue
        scale = frame_height / card_height
        bottom = y + round(geometry['statisticsBottom'] * scale)
        pixels = max(1, round(height * scale))
        bands.append((x, bottom - pixels, x + width, bottom))
    return {'bands': bands if any(bands) else None, 'frames': frames, 'frameSize': list(frame_size),
            'footerHeights': list(heights), 'evidence': 'offline-footer-heights'}


def _bright_footer_pixels(native):
    """Mark any channel above 70. Repeated candidate bands need a 0/1 mask."""
    if native.dtype==np.uint8 and native.shape[2]==3:
        return (cv2.inRange(native,(0,0,0),(70,70,70))==0).astype(np.uint8)
    return (native.max(axis=2)>70).astype(np.uint8)


def _live_art(row, style, height, rank_above, width, pixels, tight=False, *, symbol_size=None):
    from card_presets import render
    art = render(row, style, compact=height == 90, rank_above=rank_above, symbol_size=symbol_size)
    result = art.resize((width, pixels), Image.Resampling.LANCZOS)
    result.info.update(art.info)
    if not tight:
        return result

    # Only for the measured 90 px name_wings preset. Keep all five fields,
    # the two side columns and the center icon. Snap each side reading to
    # whole device pixels so its antialiasing can't spill into the badge.
    cut = round(width*225/art.width)
    if tight == 'sides' and style == 'signOnly':
        # Before downsampling, a valid cut goes through a real blank gutter.
        # A long translated name or a different font can fill these gutters.
        alpha = np.asarray(art.getchannel('A'))
        result.info['compact_gutters'] = not (
            alpha[:,224:226].any() or alpha[:,-226:-224].any() or
            alpha[32:34,225:-225].any() or alpha[56:58,225:-225].any())
    for start, end, x in ((0, cut, 0), (width-cut, width, art.width-225)):
        result.paste((0, 0, 0, 0), (start, 0, end, pixels))
        top = 4*pixels//art.height
        for a, b in ((0,48),(48,90)):
            part = art.crop((x, a, x+225, b))
            bounds = part.getbbox()
            if not bounds:
                continue
            glyphs = part.crop(bounds)
            dims = (max(1, round(glyphs.width*width/art.width)),
                    max(1, glyphs.height*pixels//art.height))
            result.paste(glyphs.resize(dims, Image.Resampling.LANCZOS),
                         (round((x+bounds[0])*width/art.width), top))
            top += dims[1] + int(pixels >= art.height)
    # On an exceptionally short center lane (e.g. illuminated bevel),
    # close the transparent gaps between center rows, without scaling.
    if tight == 'center':
        middle = result.crop((cut, 0, width-cut, pixels))
        result.paste((0, 0, 0, 0), (cut, 0, width-cut, pixels))
        cursor = None
        for a, b in ((0,33), (33,57), (57,90)):
            part = middle.crop((0, round(a*pixels/90), middle.width, round(b*pixels/90)))
            box = part.getchannel('A').point(lambda v: 255 if v>4 else 0).getbbox()
            if not box:
                continue
            if cursor is None:
                cursor = box[1]
            result.paste(part.crop(box), (cut + box[0], cursor))
            cursor += box[3]-box[1] + int(a == 0)
    return result


def _fit_symbol(row, size, pack, w, pixels, band_y, below, guard):
    """Try a larger icon only AFTER the original card and all text are placed."""
    from card_presets import footer_symbol_size

    compact = size == 90
    base = 28 if compact else 48
    if pack == 'center':
        # This last-resort pack closes the gaps between center rows based
        # on ink height. A different icon could displace the name and rate.
        return base
    preferred = footer_symbol_size(row['id'], compact)
    if preferred == base:
        return base
    # Fast path for empty space around the whole icon, including resampling.
    sy = pixels / size
    cy = 17 if compact else 48
    half = preferred / 2
    x0 = max(0, int(w * (.5 - half/644)) - 4)
    y0 = band_y + int((cy - half) * sy) - 4
    y1 = band_y + int((cy + half) * sy) + 5
    if y0 >= below and y1 <= len(guard) and not guard[y0:y1, x0:w-x0].any():
        return preferred
    # A label or last line is close. Test the real alpha at the fixed origin,
    # never move text or demote the card to make room for a larger icon.
    for candidate in (preferred, (base + preferred) // 4 * 2):
        if candidate <= base:
            break
        art = _live_art(row, 'signOnly', size, True, w, pixels, pack, symbol_size=candidate)
        ink = (np.asarray(art.getchannel('A')) > 4).astype(np.uint8)
        x, y, width, height = cv2.boundingRect(ink)
        top = band_y + y
        if (height and top >= below and top + height <= len(guard)
                and not np.any(guard[top:top+height, x:x+width] & ink[y:y+height, x:x+width])):
            return candidate
    return base


def _compact_parts(art, guard, below, bottom, copy_rows, pad):
    """Only after whole-band placement fails, move intact compact glyph groups."""
    if not art.info.get('compact_gutters'):
        return None
    w, pixels = art.size
    cut = round(w * 225 / 644)
    alpha = np.asarray(art.getchannel('A'))
    ink = (alpha > 4).astype(np.uint8)
    if ink[:,cut-1:cut+1].any() or ink[:,w-cut-1:w-cut+1].any():
        return None

    def part(x, y, right, end):
        dx, dy, width, height = cv2.boundingRect(ink[y:end, x:right])
        return (x + dx, y + dy, width, height)

    left = part(0, 0, cut, pixels)
    middle = part(cut, 0, w-cut, pixels)
    right = part(w-cut, 0, w, pixels)
    if not all(p[2] for p in (left, middle, right)):
        return None

    # Only the topmost ink in the center may need a one-pixel adjustment.
    # Align the three columns at their visible tops instead of their canvas.
    if all(below + h <= bottom and not guard[below:below+h, x:x+width].any()
           for x, _, width, h in (left, middle, right)):
        return below, [(p, p[0], 0) for p in (left, right, middle)]

    # Never insert statistics into paragraph gaps or a solid native panel.
    # The final task/reward line must be distinct from the preceding line.
    breaks = np.flatnonzero(np.diff(copy_rows) > 1)
    if not breaks.size:
        return None
    previous = int(copy_rows[breaks[-1]]) + 1 + pad
    last = int(copy_rows[breaks[-1]+1])
    # Existing annotations can resemble two short stacked lines in the
    # center. Require a real line spanning the gaps towards both wings.
    penultimate = int(copy_rows[breaks[-2]+1]) if breaks.size > 1 else int(copy_rows[0])
    def spans_body(start, end):
        return (guard[start:end, round(.34*w):round(.39*w)].any() and
                guard[start:end, round(.61*w):round(.66*w)].any())

    wide = spans_body(last,below-pad)
    if not wide and not spans_body(penultimate,previous-pad):
        return None
    a, b = round(33*pixels/90), round(57*pixels/90)
    # Resampling can merge antialiased fringes even across that blank
    # gutter. Never cut through connected solid ink on the device grid.
    for y in (a, b):
        if not 0 < y < pixels:
            return None
        above, under = alpha[y-1:y+1,cut:w-cut] >= 128
        if (above & under).any() or (above[1:] & under[:-1]).any() or (above[:-1] & under[1:]).any():
            return None
    cells = [part(cut, y, w-cut, end) for y, end in ((0,a), (a,b), (b,pixels))]
    if not all(p[2] for p in cells):
        return None
    gap = max(1, round(w/200))
    margin = round(w*.16)

    def lane(y, size, h, ideal, lo=margin, hi=w-margin):
        if y < 0 or y+h > bottom or size > hi-lo:
            return None
        # Rectangular clearance protects the gaps between letters as well.
        busy = guard[y:y+h, lo:hi].any(axis=0)
        sums = np.cumsum(np.r_[0, busy], dtype=np.int32)
        xs = np.flatnonzero(sums[size:] == sums[:-size]) + lo
        return int(xs[np.argmin(abs(xs-ideal))]) if xs.size else None

    # A narrow final reward leaves two flanks open beside it. Only use
    # those flanks together and keep both readings below the previous line.
    side_h = max(left[3], right[3])
    icon, name, rate = cells
    top = max(previous, below+max(icon[3],name[3])-pixels)
    if not wide and top <= last <= top+side_h and top+side_h <= below-gap:
        lx = lane(top, left[2], side_h, left[0], margin, round(.41*w))
        rx = lane(top, right[2], side_h, right[0], round(.59*w), w-margin)
        if lx is not None and rx is not None:
            title = icon[2]+gap+name[2]
            span = title+gap+rate[2]
            x = lane(below, title, max(icon[3],name[3]), (w-span)//2)
            if x is not None:
                # On the sloped lower corner the portrait may need to sit
                # slightly higher. Check its entire rectangle on each row.
                start = min(below, top+pixels-rate[3])
                for y in range(start, max(top+side_h+gap, below-2*pad)-1, -1):
                    u = lane(y,rate[2],rate[3],x+title+gap,x+title+gap)
                    if u is not None:
                        return top, [(left,lx,0), (right,rx,0), (icon,x,below-top),
                                     (name,x+icon[2]+gap,below-top), (rate,u,y-top)]

    # For a broad reward put the original icon and name between the two
    # wings, and the hero and rate immediately below, inside the bevel.
    if not wide:
        return None
    span = left[2]+icon[2]+name[2]+right[2]+3*gap
    line = max(side_h,icon[3],name[3])
    x = lane(below,span,line,(w-span)//2)
    if x is None:
        return None
    y = below+max(icon[3],name[3])+1
    lo,hi = x+left[2]+gap, x+span-right[2]-gap
    # If the rate extends under a wing, move it below both columns.
    if hi-lo < rate[2]:
        y = below+line+gap
        lo,hi = margin,w-margin
    u = lane(y,rate[2],rate[3],x+(span-rate[2])//2,lo,hi)
    if u is None or y+rate[3] > below+pixels:
        return None
    return below, [(left,x,0), (right,x+span-right[2],0), (icon,x+left[2]+gap,0),
                   (name,x+left[2]+icon[2]+2*gap,0), (rate,u,y-below)]


def _place_compact_parts(art, parts):
    result = Image.new('RGBA', art.size)
    result.info.update(art.info)
    for (x, y, w, h), left, top in parts:
        result.paste(art.crop((x, y, x+w, y+h)), (left, top))
    # The center column, or its final portrait/rate piece, owns the anchor.
    if 'rate_anchor' in art.info:
        (x, y, _, _), left, top = parts[-1]
        result.info['rate_anchor'] += (left-x)/art.width
        if 'rate_anchor_y' in art.info:
            result.info['rate_anchor_y'] += (top-y)/art.height
    return result


def _clear_offset(lane, ink, lo, hi, anchor):
    """Exact binary overlap, nearest Y first. Ties prefer the upper band."""
    h = len(ink)
    first = max(lo, min(anchor, hi))
    if not (lane[first:first+h] & ink).any():
        return first
    if lo == hi:
        return None
    # A blocked anchor needs only vertical shifts of the same bit footprint.
    # Pack each row separately so its final padding bits agree at every offset.
    packed = np.packbits(lane[lo:hi+h], axis=1)
    mask = np.packbits(ink, axis=1)
    scratch = np.empty_like(mask)
    for step in range(1, max(first-lo, hi-first)+1):
        for y in (first-step, first+step):
            if lo <= y <= hi and not np.bitwise_and(
                    packed[y-lo:y-lo+h], mask, out=scratch).any():
                return y
    return None


def _isolated_footer_pixel(bright, center, copy_rows, anchor, pad):
    """A lone sample can obstruct ink, but cannot establish a line of copy."""
    if not copy_rows.size or (copy_rows.size > 1 and copy_rows[-2] + pad >= anchor):
        return False
    y = int(copy_rows[-1])
    columns = np.flatnonzero(center[y])
    if columns.size != 1:
        return False
    x = round(bright.shape[1]*.42) + int(columns[0])
    # Inspect the uncropped neighbourhood, including the row just below the
    # statistics band and columns outside the central strip. Keep all pixels
    # in the normal dilated collision mask, even if this test succeeds.
    return np.count_nonzero(bright[max(0,y-pad):y+pad+1, max(0,x-pad):x+pad+1]) == 1


def _footer_witness(bright, x, start, band, shared_y):
    """Remember only a narrow bright run, never a reference to the captured frame."""
    w = bright.shape[1]
    # Prefer the scanline already read by detail_lane. Otherwise watch the
    # last line of copy, or the sides if only the outer columns are occupied.
    for margin in (.42, .12):
        left = round(w * margin)
        region = bright[band[1]-start:band[3]-start, left:w-left]
        occupied = region.any(axis=1)
        hits = np.flatnonzero(occupied)
        if not hits.size:
            continue
        shared = shared_y - band[1]
        last = int(hits[-1])
        # An earlier line of body text may stay bright after a lower badge
        # disappears. Only share the scanline inside the same occupied run.
        row = shared if 0 <= shared <= last and occupied[shared:last+1].all() else last
        cols = np.flatnonzero(region[row])
        first = int(cols[0])
        width = min(128, int(cols[-1])+1-first)
        count = int(np.count_nonzero(region[row,first:first+width]))
        return x+left+first, band[1]+row, width, count


def _footer_art(layout, index, row, key, rank_above):
    x, y, right, bottom = layout['bands'][index]
    art = _live_art(row, key, layout['footerHeights'][index], rank_above, right-x, bottom-y,
                    layout.get('tightSides', {}).get(index),
                    symbol_size=layout.get('footerSymbols', {}).get(index))
    if key == 'signOnly' and index in layout.get('footerParts', {}):
        art = _place_compact_parts(art, layout['footerParts'][index])
    return art


def _exclude_own_footer(bright, frame, layout, index, row, style, start):
    # The compact ink was already placed on verified clear pixels. Remove
    # only matching composited ink, never blank the entire compact band.
    box = layout['bands'][index]
    art = np.asarray(_footer_art(layout, index, row, style, True))
    mask = bright[box[1]-start:box[3]-start]
    yy, xx = np.nonzero((art[:,:,3] > 4) & (mask != 0))
    if not yy.size:
        return
    actual = np.asarray(frame.crop(box))[yy,xx,:3].astype(np.int16)
    rgba = art[yy,xx].astype(np.int32)
    alpha = rgba[:,3:]
    lower = (rgba[:,:3]*alpha)//255
    upper = lower + (70*(255-alpha))//255
    # Allow minor compositing differences at antialiased edges.
    matches = ((actual >= lower-12) & (actual <= upper+12)).all(axis=1)
    mask[yy[matches],xx[matches]] = 0


def fit_live_footers(frame, layout, rows, style, *, revisit=False, visible=False):
    """Fit each footprint independently. A side badge is not a horizontal rule."""
    frames = layout['frames']
    heights = list(layout['footerHeights'])
    bands = list(layout['bands'] or [None]*len(frames))
    tight = dict(layout.get('tightSides', {}))
    symbols = dict(layout.get('footerSymbols', {}))
    parts = dict(layout.get('footerParts', {}))
    missing = False
    witnesses = []
    # Retain only numeric geometry and the reason the full-size row failed.
    # Rechecks must clear obsolete decisions for any remeasured slot.
    blocked = dict(layout.get('_fullSizeBlocked', {}))

    for index, (row, rect, height) in enumerate(zip(rows, frames, heights, strict=True)):
        promoting = revisit and height == 90 and index+1 in blocked
        if (height is not None and not promoting) or row['id'] is None:
            continue
        x, y, w, h = rect
        blocked.pop(index+1, None)
        pad = max(1, round(w/160))
        first = place_footers([rect], frame.size, [180])['bands'][0]
        # One crop from the same capture covers every candidate, including
        # modest downward shifts. Never read into the controls below the card.
        shift = round(h*.075)
        start = first[1] - shift - pad
        end = y + h
        if x < 0 or start < 0 or x+w > frame.width or end > frame.height:
            blocked[index+1] = ('outside', w, h)
            missing = True
            continue
        region = (x, start, x+w, end)
        bright = (frame.bright_footer(region) if isinstance(frame, CardSample)
                  else _bright_footer_pixels(np.asarray(frame.crop(region))))
        if promoting and visible:
            _exclude_own_footer(bright, frame, layout, index, row, style, start)
        # The center of the card carries the last line of body copy. Don't
        # jump over that line to fit the numbers into a paragraph gap.
        center = bright[:first[3]-start, round(w*.42):round(w*.58)]
        copy_rows = np.flatnonzero(center.any(axis=1))
        below = int(copy_rows[-1])+1+pad if copy_rows.size else pad
        guard = cv2.dilate(bright, np.ones((2*pad+1, 2*pad+1), np.uint8))
        choices = [(180,False),(90,False)]
        compact = None
        if style == 'signOnly' and row['measured']:
            choices.extend(((90,'sides'), (90,'center')))
        for size, pack in (choices[:1] if promoting else choices):
            box = first if size == 180 else place_footers([rect],frame.size,[90])['bands'][0]
            pixels = box[3]-box[1]
            # Measure the original approved layout, regardless of icon scaling.
            art = _live_art(row, style, size, True, w, pixels, pack, symbol_size=0)
            if pack == 'sides':
                compact = art
            ink = (np.asarray(art.getchannel('A')) > 4).astype(np.uint8)
            bounds = cv2.boundingRect(ink)
            left, top, width, rows_used = bounds
            if not rows_used:
                continue
            ink = ink[top:top+rows_used, left:left+width]
            lane = guard[:,left:left+width]
            anchor = box[1]-start+top
            lo = max(below, anchor-shift)
            # Icon-only presets have a mostly transparent lower half. Allow
            # their visible part to travel as far as the original compact row.
            travel = max(shift, pixels-rows_used) if rows_used <= pixels//2 else shift
            hi = min(anchor+travel, end-start-round(h*.038)-rows_used)
            if (size == 180 and below > anchor and anchor <= hi
                    and _isolated_footer_pixel(bright, center, copy_rows, anchor, pad)):
                # One unconnected spark cannot define body text. Test the
                # original footprint against every dilated pixel, including
                # that spark, before considering a compact layout.
                if not (lane[anchor:anchor+rows_used] & ink).any():
                    below = int(copy_rows[-2])+1+pad if copy_rows.size > 1 else pad
                    lo = max(below, anchor-shift)
            if lo > hi:
                if size == 180:
                    blocked[index+1] = ('gap', w, h, lo-anchor, hi-anchor)
                continue
            # Usually the original anchor works. For a blocked anchor, test
            # all integer offsets on this card, never shrink its neighbors.
            best = _clear_offset(lane, ink, lo, hi, anchor)
            if best is None:
                if size == 180:
                    blocked[index+1] = ('collision', w, h, lo-anchor, hi-anchor)
                continue
            new_top = start + best - top
            bands[index] = (x, new_top, x+w, new_top+pixels)
            heights[index] = size
            if promoting:
                tight.pop(index, None)
                parts.pop(index, None)
                symbols.pop(index, None)
            if style == 'signOnly' and row['measured']:
                symbols[index] = _fit_symbol(row, size, pack, w, pixels, new_top-start, below, guard)
            if pack:
                tight[index] = pack
            break
        else:
            if promoting:
                # Keep the previous safe compact layout without flicker.
                continue
            recovered = (compact is not None and _compact_parts(
                compact, guard, below, end-start-round(h*.046), copy_rows, pad))
            if not recovered:
                missing = True
                witness = _footer_witness(bright, x, start, first, _detail_y(frames))
                if witness:
                    witnesses.append(witness)
                continue
            top, parts[index] = recovered
            bands[index] = (x, start+top, x+w, start+top+compact.height)
            heights[index], tight[index], symbols[index] = 90, 'sides', 28

    if parts or 'footerParts' in layout:
        layout = dict(layout, footerParts=parts)
    if symbols or 'footerSymbols' in layout:
        layout = dict(layout, footerSymbols=symbols)
    result = dict(layout, bands=bands if any(bands) else None, footerHeights=heights,
                  evidence='verified-card-interiors', needsFooterProbe=missing, tightSides=tight)
    if blocked:
        result['_fullSizeBlocked'] = blocked
    else:
        result.pop('_fullSizeBlocked', None)
    if witnesses:
        result['_footerWitnesses'] = tuple(witnesses)
    else:
        result.pop('_footerWitnesses', None)
    return result


class LayoutRetry:
    """Retry a transiently occupied footer sooner than a missing card frame."""
    delays=(.5,1.2,2.5)
    # Keep the same 4.2 second horizon, with early checks for the deal animation.
    footer_delays=(.10,.20,.40,.80,1.10,1.60)
    def __init__(self):
        self.signature=None;self.at=None;self.attempt=0;self.started=None
        self.missing_count = None
        self.advance = 0.
    def due(self,signature,now):
        return signature==self.signature and self.at is not None and now>=self.at
    def advance_on_clear(self, signature, now):
        # Only the pending 400 ms slot may move. If the full test still fails,
        # record() repays the saved time on the next interval.
        if (self.signature != signature or self.attempt != 3 or not self.missing_count
                or self.advance or self.at is None or self.at <= now + .04):
            return False
        self.advance = self.at - now
        self.at = now
        return True

    def record(self,signature,placed,now,*,footer=False,started=None,missing_count=None):
        if signature != self.signature:
            self.attempt, self.at, self.started = 0, None, None
            self.missing_count, self.advance = None, 0.
        self.signature = signature
        if not placed and self.at is not None and self.missing_count is None:
            # A fresh partial row after a tooltip or missing frame should not
            # inherit a long wait. Borrow time from the next interval without
            # consuming an extra attempt. Undo the loan if the tooltip returns.
            soon = now + self.footer_delays[0]
            if footer and missing_count and soon < self.at:
                self.advance, self.at = self.at - soon, soon
                return dict(attempt=self.attempt, elapsedMs=round((now-self.started)*1000),
                            nextMs=round((soon-now)*1000))
            if not footer and self.advance:
                self.at += self.advance
                self.advance = 0.
        if not placed and self.at is not None and now < self.at:
            return
        if self.started is None:
            self.started = now if started is None else started
        delays = self.footer_delays if footer else self.delays
        attempt, elapsed = self.attempt, round((now-self.started)*1000)
        pending = self.at is not None
        self.at = None
        if placed:
            self.attempt, self.started = 0, None
            self.missing_count, self.advance = None, 0.
            if not attempt:
                return
        elif attempt < len(delays):
            # Move only the next probe forward when a slot clears. Repay
            # that time on the following interval so the last probe stays
            # at the original deadline, without adding any capture.
            progress = (footer and self.missing_count is not None and missing_count is not None
                        and 0 < missing_count < self.missing_count)
            advance = max(0., delays[attempt] - .20) if progress and attempt < len(delays)-1 else 0.
            self.at = now + (delays[attempt] + self.advance - advance)
            self.advance = advance
            self.missing_count = missing_count if footer else None
            self.attempt += 1
        elif not pending:
            return
        return dict(attempt=attempt, elapsedMs=elapsed,
                    nextMs=None if self.at is None else round((self.at-now)*1000))


def _uncovered_rail(rect, frame, occlusions, span):
    x,y,w,h=frame
    left=rect[0]+x+max(1,round(w*.005))
    top=rect[1]+y+round(h*span[0])
    width,height=max(3,round(w*.09)),max(8,round(h*(span[1]-span[0])))
    bottom=top+height
    # A single transparent window spans every card bottom. Its upper edge can
    # clip a few pixels of several rails while hundreds of native pixels remain.
    blocked=sorted((max(top,t),min(bottom,b)) for l,t,r,b in occlusions
                   if l<left+width and left<r and t<bottom and top<b)
    start=top
    best_top,best_height=top,0
    for lo,hi in [*blocked,(bottom,bottom)]:
        if lo-start>best_height:
            best_top,best_height=start,lo-start
        start=max(start,hi)
    if best_height<max(8,(height+1)//2):
        return None
    return {'left':left,'top':best_top,'width':width,'height':best_height}


def _has_rail(grab):
    a=np.asarray(grab)[:,:,:3];b,g,r=[a[:,:,i] for i in range(3)]
    # The same channel extremes are used by both checks. Avoid six independent
    # axis reductions on the strided BGRX surface for every negative probe.
    low=np.minimum(np.minimum(r,g),b)
    spread=np.maximum(np.maximum(r,g),b)-low
    pale=((r>135)&(g>105)&(b>55)&(r>b*np.float32(1.14))&(g>b*np.float32(1.05))) | ((low>125)&(spread<105))
    columns=np.count_nonzero(pale.mean(axis=0)>=.70)
    return columns>=max(2,round(a.shape[1]*.12)) or _muted_rail(r,g,b,low,spread)


@lru_cache(maxsize=8)
def _reroll_templates(width,height):
    here=Path(__file__).resolve().parent
    path=here.parent.parent/'resources/desktop/choice-fx/reroll-controls.png'
    if not path.exists(): path=here.parent/'desktop-resources/choice-fx/reroll-controls.png'
    with Image.open(path) as image:
        return tuple(np.asarray(image.crop((0,y,90,y+36)).resize((width,height),Image.Resampling.LANCZOS))
                     for y in (0,36))


@lru_cache(maxsize=8)
def _reroll_edge_templates(width, height):
    return tuple(cv2.Sobel(template, cv2.CV_32F, 1, 0) for template in _reroll_templates(width, height))


def reroll_box(rect, frame):
    x,y,w,h=frame
    width,height=max(8,round(w*90/644)),max(5,round(h*36/1054))
    dx,dy=max(3,round(w*.015)),max(2,round(h*.007))
    cx=rect[0]+x+round(w*.513)
    cy=rect[1]+y+round(h*1.084)
    return {'left':cx-width//2-dx,'top':cy-height//2-dy,'width':width+2*dx,'height':height+2*dy}


class ProbeStrip:
    """Share one narrow, same-tick desktop read across adjacent HUD probes."""
    def __init__(self, capture, boxes):
        self.capture = capture
        left = min(b['left'] for b in boxes)
        top = min(b['top'] for b in boxes)
        self.box = dict(left=left, top=top,
                        width=max(b['left']+b['width'] for b in boxes)-left,
                        height=max(b['top']+b['height'] for b in boxes)-top)
        self.pixels = None

    def grab(self, box):
        x, y = box['left']-self.box['left'], box['top']-self.box['top']
        w, h = box['width'], box['height']
        if x < 0 or y < 0 or x+w > self.box['width'] or y+h > self.box['height']:
            return self.capture.grab(box)
        if self.pixels is None:
            frame = np.asarray(self.capture.grab(self.box))
            if frame.ndim != 3 or frame.shape[2] < 3 or frame.shape[:2] != (self.box['height'], self.box['width']):
                raise ValueError('Incomplete HUD strip')
            self.pixels = frame
        return self.pixels[y:y+h, x:x+w]


def _visible_reroll(sct, rect, frame):
    """Use the native enabled/disabled reroll glyph below a fully covered rail."""
    _,_,w,h=frame
    width,height=max(8,round(w*90/644)),max(5,round(h*36/1054))
    grab=cv2.cvtColor(np.asarray(sct.grab(reroll_box(rect,frame)))[:,:,:3],cv2.COLOR_BGR2GRAY)
    if any(cv2.matchTemplate(grab,template,cv2.TM_CCOEFF_NORMED).max()>=.82
           for template in _reroll_templates(width,height)):
        return True
    # A recommendation flash adds broad light across the reroll. Its native
    # curved arrow keeps sharp left/right edges at the original card position.
    edges = cv2.Sobel(grab, cv2.CV_32F, 1, 0)
    return any(cv2.matchTemplate(edges, template, cv2.TM_CCOEFF_NORMED).max() >= .82
               for template in _reroll_edge_templates(width, height))


def _first_rail_pair(sct,rect,frame):
    """For an unconfirmed layout, read the two overlapping spans in one grab."""
    from mss.exception import ScreenShotError
    rails=[_uncovered_rail(rect,frame,(),span) for span in RAIL_SPANS]
    if None in rails or rails[0]['top']+rails[0]['height']<rails[1]['top']:
        return None
    strip=ProbeStrip(sct,rails)
    try:
        top=strip.grab(rails[0])
    except (ScreenShotError,ValueError):
        return None  # Recheck the original narrow boxes before deciding.
    return _has_rail(top) or _has_rail(strip.grab(rails[1]))


def still_visible(sct,rect,layout,occlusions=(),retain=False):
    """Verify native frames outside assistant windows, even behind a detail popup."""
    frames=layout['frames']
    checked=0
    missing=[]
    for index,frame in enumerate(frames):
        if index==0 and not retain and not occlusions:
            paired=_first_rail_pair(sct,rect,frame)
            if paired is not None:
                if not paired:return False
                checked+=1
                continue
        sampled=False
        for span in RAIL_SPANS:
            rail=_uncovered_rail(rect,frame,occlusions,span)
            if rail is None:continue
            sampled=True
            if _has_rail(sct.grab(rail)):
                checked+=1
                break
        else:
            if sampled:
                if not retain or missing:return False
                missing.append(frame)
            elif retain and _visible_reroll(sct,rect,frame):
                checked+=1
    if checked<max(2,len(frames)-1):return False
    if not missing:return True
    # One rail may be behind a tall native detail. Require the other cards
    # and a tooltip spanning this specific missing rail before retaining it.
    x,y,w,h=missing[0]
    l,t,r,_=rect
    for fraction in (.19,.30,.50):
        shot=sct.grab({'left':l,'top':t+y+round(h*fraction),'width':r-l,'height':1})
        span=detail_span(np.asarray(shot)[0,:,:3][:,::-1],w)
        if span and span[0]<=x+w*.045<=span[1]:return True
    return False


def detail_span(rgb, card_width):
    """Look for both gold edges enclosing the League tooltip's flat dark fill."""
    a=np.asarray(rgb,dtype=np.int16).reshape(-1,3)
    if a.shape[0]<card_width:return None
    r,g,b=a[:,0],a[:,1],a[:,2]
    dark=(r>=4)&(r<=12)&(g>=8)&(g<=16)&(b>=12)&(b<=20)
    runs=np.flatnonzero(np.diff(np.r_[False,dark,False])).reshape(-1,2)
    margin=max(2,round(card_width*.009))
    runs=runs[runs[:,1]-runs[:,0]>=margin]
    if not len(runs):return None
    gold=(r>=64)&(r<=205)&(g>=42)&(r>g*1.08)&(g>b*1.16)
    pad=margin+2
    lefts=[l for l,_ in runs if gold[max(0,l-pad):l].any()]
    rights=[r for _,r in runs if gold[r:r+pad].any()]
    fill=np.r_[0,np.cumsum(dark)]
    return next(((int(left),int(right)) for left in lefts for right in reversed(rights)
                 if right-left>=card_width*.45 and fill[right]-fill[left]>(right-left)*.55),None)


def _detail_y(frames):
    return frames[0][1] + round(frames[0][3]*.82)


def detail_lane(size,frames,read_line):
    """Hide the row while a native tooltip overlaps the cards."""
    _,y,w,h=frames[0]
    left,right=_detail_range(size[0],frames)
    for yy in (_detail_y(frames), y+round(h*.94), y+round(h*.70)):
        if detail_span(read_line(left,yy,right),w) is not None:
            return 'blocked'
    return None


def shared_footer_witness(layout):
    # This line is always read first by detail_lane. Do not add a capture.
    samples = layout.get('_footerWitnesses')
    if samples:
        shared = _detail_y(layout['frames'])
        return next((sample for sample in samples if sample[1] == shared), None)


def next_footer_witness(layout):
    """Only a depleted retry schedule can arm this check. Called on the UI thread."""
    samples = layout.get('_footerWitnesses')
    if not samples or not layout.get('_footerRechecks'):
        return None
    tick = layout.get('_footerTick', 0)
    layout['_footerTick'] = tick + 1
    sample = samples[tick % len(samples)]
    if sample[1] != _detail_y(layout['frames']):
        # Outside the existing scanline allow at most 48 tiny reads for
        # the hand, spaced out via the existing visibility worker.
        if layout.get('_footerReads', 0) >= 48:
            if not any(row == _detail_y(layout['frames']) for _,row,_,_ in samples):
                layout.pop('_footerRechecks', None)
            return None
        if (tick // len(samples)) % 2:
            return None
        layout['_footerReads'] = layout.get('_footerReads', 0) + 1
    return sample


def captured_detail_lane(capture, rect, frames, witness=None):
    l,t,r,b=rect
    cleared = None
    def read_line(x,y,right):
        nonlocal cleared
        shot=capture.grab({'left':l+x,'top':t+y,'width':right-x,'height':1})
        line = np.asarray(shot)[0,:,:3][:,::-1]
        if witness and y == witness[1]:
            left, _, width, count = witness
            pixels = line[left-x:left-x+width]
            # A change only permits a new full collision test. Never place
            # text based on this sparse evidence.
            cleared = len(pixels) == width and np.count_nonzero((pixels > 70).any(axis=1))*2 < count
        return line
    lane = detail_lane((r-l,b-t),frames,read_line)
    if not witness:
        return lane
    if lane is None and cleared is None:
        from mss.exception import ScreenShotError
        x, y, width, _ = witness
        try:
            read_line(x, y, x+width)
        except (OSError, ValueError, RuntimeError, ScreenShotError):
            pass  # Keep the successful card-visibility result.
    return lane, bool(cleared and lane is None)


def embedded(event,scale=1):
    import panel_tactical as ui
    return ui.choice(event,scale,embedded=True)


def footprints(reference,count=3):
    scale=reference.width/360
    return [reference.crop(tuple(round(v*scale) for v in (16,177+i*136,345,300+i*136))).getchannel('A') for i in range(count)]


def render_ranks(layout, rows):
    from card_presets import RANK_CENTER_Y, rank_06

    tiles = []
    for (x, y, w, h), row in zip(layout['frames'], rows, strict=True):
        ink = rank_06(row)
        if ink is None:
            continue
        scaled = ink.resize((w, max(1, round(ink.height * w / ink.width))), Image.Resampling.LANCZOS)
        bounds = scaled.getbbox()
        if bounds:
            origin = y + round(h * RANK_CENTER_Y - scaled.height / 2)
            tiles.append((scaled.crop(bounds), x + bounds[0], origin + bounds[1]))
    if not tiles:
        return None
    left, top = min(x for _, x, _ in tiles), min(y for _, _, y in tiles)
    right, bottom = max(x + im.width for im, x, _ in tiles), max(y + im.height for im, _, y in tiles)
    image = Image.new('RGBA', (right-left, bottom-top))
    for tile, x, y in tiles:
        image.alpha_composite(tile, (x-left, y-top))
    return image, (left, top)


def render_presets(layout, rows, key, *, rank_above=False):
    bands = layout['bands']
    present = [box for box in bands if box]
    left, top = min(box[0] for box in present), min(box[1] for box in present)
    right, bottom = max(box[2] for box in present), max(box[3] for box in present)
    combined = Image.new('RGBA',(right-left,bottom-top))
    rate_anchors = {}
    for index, (box, row, height) in enumerate(zip(bands, rows, layout['footerHeights'], strict=True)):
        if not box:
            continue
        preview = _footer_art(layout, index, row, key, rank_above)
        if 'rate_anchor' in preview.info:
            rate_anchors[index] = preview.info['rate_anchor']
        combined.alpha_composite(preview,
                                 (box[0] - left, box[1] - top))
    combined.info['rate_anchors'] = rate_anchors
    return combined,(left,top)


def render(event,layout,reference=None,embedded_reference=None):
    """Place each compact stat row in its native card's available space."""
    import panel_tactical as ui
    source_scale=reference.width/360 if reference is not None else 2
    reference=embedded_reference if embedded_reference is not None else ui.choice(event,source_scale,embedded=True)
    source_scale=reference.width/360
    bands=layout['bands'];present=[b for b in bands if b]
    left=min(b[0] for b in present);top=min(b[1] for b in present)
    right=max(b[2] for b in present);bottom=max(b[3] for b in present)
    combined=Image.new('RGBA',(right-left,bottom-top),(0,0,0,0))
    for index,box in enumerate(bands):
        if box is None:continue
        bw,bh=box[2]-box[0],box[3]-box[1]
        sy=177+index*136
        strip=reference.crop(tuple(round(v*source_scale) for v in (16,sy,345,sy+123)))
        height=round(bw*strip.height/strip.width)
        if height>bh+1:raise ValueError('The card statistics do not fit this space')
        strip=strip.resize((bw,height),Image.Resampling.LANCZOS)
        at=(box[0]-left,box[3]-top-height)
        combined.alpha_composite(strip,at)
    return combined,(left,top)
