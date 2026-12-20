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
    # Require a muted pink/silver color and a long vertical run. A few bright
    # pixels or a broad patch of color on a gameplay frame are insufficient.
    muted = ((rgb.min(axis=2) >= 68) & (r >= 96) & (r >= g * np.float32(.96))
             & (b >= g * np.float32(.85)) & (rgb.max(axis=2) - rgb.min(axis=2) <= 80))
    return np.count_nonzero(muted.mean(axis=0) >= .73) >= max(2, round(rgb.shape[1] * .16))


def locate(image,footprints=None,expected_count=None,footer_heights=None):
    original=image.size
    im=image.convert('RGB');im.thumbnail((1280,720))
    a=np.asarray(im);h,w=a.shape[:2]
    r,g,b=[a[:,:,i] for i in range(3)]
    mask=((r>145)&(g>115)&(b>65)&(r>b*np.float32(1.18))&(g>b*np.float32(1.08))&(r>g*np.float32(.98))) | ((a.min(axis=2)>130)&((a.max(axis=2)-a.min(axis=2))<100))
    gold=mask.astype(np.uint8)*255
    gold=cv2.morphologyEx(gold,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
    contours,_=cv2.findContours(gold,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    boxes=[]
    for contour in contours:
        x,y,bw,bh=cv2.boundingRect(contour)
        if .1*w<bw<.23*w and .32*h<bh<.73*h and .35<bw/bh<.9:
            boxes.append((x,y,bw,bh))
    # Ambiguous frames do not earn placement over native game content.
    boxes.sort()
    counts=(expected_count,) if expected_count in SUPPORTED_COUNTS else SUPPORTED_COUNTS
    aligned=(len(boxes) in counts and max(y for x,y,bw,bh in boxes)-min(y for x,y,bw,bh in boxes)<.035*h
             and max(bw for x,y,bw,bh in boxes)/min(bw for x,y,bw,bh in boxes)<1.15
             and np.ptp(np.diff([box[0] for box in boxes]))<.025*w
             and abs((boxes[0][0]+boxes[-1][0]+boxes[-1][2])/2-w/2)<.04*w)

    def verified(box):
        x,y,bw,bh=box
        if x<0 or x+bw>w:return False
        columns=slice(x+1,x+round(bw*.09))
        for lo,hi in RAIL_SPANS:
            rows=slice(y+round(bh*lo),y+round(bh*hi))
            edge=mask[rows,columns]
            if edge.size and (float(edge.mean())>=.10 or muted_frame_edge(a[rows,columns])):
                return True
        return False

    if not aligned:
        # Animated prismatic glows sometimes connect the three contours. The
        # viewport geometry is only a proposal; real frame-edge pixels must agree.
        for count in counts:
            boxes=viewport_frames(w,h,count)
            if all(verified(box) for box in boxes):break
        else:return None
    elif footer_heights is not None:
        # A hover glow can enlarge one contour by tens of pixels. Prefer the
        # common viewport geometry when its rails independently verify.
        standard = viewport_frames(w,h,len(boxes))
        if all(verified(expected) for expected in standard):
            boxes=standard
        else:
            # Aligned contours describe a single card row even when the
            # viewport proposal is off. Keep the centres and share the scale.
            top = round(float(np.median([box[1] for box in boxes])))
            width = round(float(np.median([box[2] for box in boxes])))
            height = round(float(np.median([box[3] for box in boxes])))
            boxes = [(x + round((bw - width) / 2), top, width, height) for x, _, bw, _ in boxes]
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


def fit_live_footers(frame, layout, rows, style):
    """Fit an unreviewed card in the captured empty space beneath its native copy."""
    from card_presets import render

    ink_cache = {}

    def artwork(row, size, width, pixels):
        key = (id(row), size, width, pixels)
        if key not in ink_cache:
            art = render(row, style, compact=size == 90, rank_above=True)
            ink = np.asarray(art.getchannel('A').resize((width, pixels), Image.Resampling.LANCZOS)) > 4
            ink_cache[key] = ink, np.flatnonzero(ink.any(axis=1))
        return ink_cache[key]

    def fits(row, box, size, *, visible_only=False, trim_bottom=False):
        left, top, right, bottom = box
        width, pixels = right - left, bottom - top
        pad = max(1, round(width / 160))
        if left < 0 or top < pad or right > frame.width or bottom + pad > frame.height:
            return False
        native = np.asarray(frame.crop((left, top-pad, right, bottom+pad)))
        bright = (native.max(axis=2) > 70).astype(np.uint8)
        inset = round(width * .16)
        if not (visible_only or trim_bottom) and bright[:-pad, inset:width-inset].any():
            return False
        ink, occupied_rows = artwork(row, size, width, pixels)
        if not occupied_rows.size:
            return False
        # Keep the entire visible row clear, including the spaces between its
        # numbers. Transparent padding outside the rendered artwork does not
        # occupy the native card and must not reject an otherwise usable gap.
        start = int(occupied_rows[0]) if visible_only else 0
        end = int(occupied_rows[-1]) + 2*pad + 1 if visible_only or trim_bottom else pad + pixels
        if bright[start:end, inset:width-inset].any():
            return False
        # Keep transparent corners clear of native art and bevels.
        bright = cv2.dilate(bright, np.ones((2*pad+1, 2*pad+1), np.uint8))[pad:-pad]
        return not np.any(bright & ink)

    def below_copy(row, box):
        # A long last line (often the gold reward) can cross the top of the
        # compact lane. Only follow that line a short distance down the card.
        # Do not chase isolated effects or a badge further down the lane.
        left, top, right, bottom = box
        width, height = right - left, bottom - top
        pad = max(1, round(width / 160))
        inset = width // 4
        strip = frame.crop((left+inset, top-pad, right-inset, top+height//3))
        occupied = np.asarray(strip).max(axis=(1, 2)) > 70
        if not occupied[:pad].any() or not occupied[pad:].any() or occupied[-1]:
            return None
        clear_top = top - pad + int(np.flatnonzero(occupied)[-1]) + 1
        for scale in (1, .92, .84, .80):
            w, h = round(width*scale), round(height*scale)
            _, ink_rows = artwork(row, 90, w, h)
            if not ink_rows.size:
                continue
            y = clear_top + max(1, round(w/160)) - int(ink_rows[0])
            x = left + (width-w)//2
            candidate = (x, y, x+w, y+h)
            if fits(row, candidate, 90, visible_only=True):
                return candidate
        return None

    frames = layout['frames']
    heights = list(layout['footerHeights'])
    bands = list(layout['bands'] or [None]*len(frames))
    pending = []
    for index, (row, height) in enumerate(zip(rows, heights, strict=True)):
        if height is not None or row['id'] is None:
            continue
        rect = [frames[index]]
        for size in (180, 90):
            box = place_footers(rect, frame.size, [size])['bands'][0]
            if fits(row, box, size):
                heights[index] = size
                bands[index] = box
                break
        if heights[index] is None:
            pending.append(index)
    if pending and not layout['bands']:
        # Seasonal badges and native mascots can occupy the usual footer line.
        # Try a shared compact line above them before showing an incomplete row.
        compact = place_footers(frames, frame.size, [90 if row['id'] is not None else None for row in rows])
        for fraction in (.035, .025, .028, .055, .075):
            shift = max(1, round(min(rect[3] for rect in frames) * fraction))
            shared = [(box[0], box[1]-shift, box[2], box[3]-shift) if box else None for box in compact['bands']]
            if all(box is None or fits(row, box, 90, visible_only=fraction in (.025, .028))
                   for row, box in zip(rows, shared, strict=True)):
                return dict(compact, bands=shared, evidence='verified-card-interiors', needsFooterProbe=False)
    # Already displayed rows can be present in the captured image on retries.
    # Preserve their verified coordinates and only fit the remaining slots.
    for index in pending:
        # Native bevels can glow in the transparent bottom margin.
        # Keep guarding the whole top margin against native body text.
        for size in (180, 90):
            box = place_footers([frames[index]], frame.size, [size])['bands'][0]
            if fits(rows[index], box, size, trim_bottom=True):
                heights[index], bands[index] = size, box
                break
        else:
            shifted = below_copy(rows[index], box)
            if shifted:
                heights[index], bands[index] = 90, shifted
    return dict(layout, bands=bands if any(bands) else None, footerHeights=heights,
                evidence='verified-card-interiors', needsFooterProbe=any(not bands[i] for i in pending))


class LayoutRetry:
    """At most three retries when the native card frames cannot be located."""
    delays=(.5,1.2,2.5)
    def __init__(self):
        self.signature=None;self.at=None;self.attempt=0
    def due(self,signature,now):
        return signature==self.signature and self.at is not None and now>=self.at
    def record(self,signature,placed,now):
        if signature != self.signature:
            self.attempt, self.at = 0, None
        self.signature = signature
        if not placed and self.at is not None and now < self.at:
            return
        self.at = None
        if not placed and self.attempt<len(self.delays):
            self.at=now+self.delays[self.attempt];self.attempt+=1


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
    pale=((r>135)&(g>105)&(b>55)&(r>b*np.float32(1.14))&(g>b*np.float32(1.05))) | ((a.min(axis=2)>125)&((a.max(axis=2)-a.min(axis=2))<105))
    columns=np.count_nonzero(pale.mean(axis=0)>=.70)
    return columns>=max(2,round(a.shape[1]*.12)) or muted_frame_edge(a[:,:,::-1])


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


def _visible_reroll(sct, rect, frame):
    """Use the native enabled/disabled reroll glyph below a fully covered rail."""
    x,y,w,h=frame
    width,height=max(8,round(w*90/644)),max(5,round(h*36/1054))
    dx,dy=max(3,round(w*.015)),max(2,round(h*.007))
    cx=rect[0]+x+round(w*.513)
    cy=rect[1]+y+round(h*1.084)
    box={'left':cx-width//2-dx,'top':cy-height//2-dy,'width':width+2*dx,'height':height+2*dy}
    grab=cv2.cvtColor(np.asarray(sct.grab(box))[:,:,:3],cv2.COLOR_BGR2GRAY)
    if any(cv2.matchTemplate(grab,template,cv2.TM_CCOEFF_NORMED).max()>=.82
           for template in _reroll_templates(width,height)):
        return True
    # A recommendation flash adds broad light across the reroll. Its native
    # curved arrow keeps sharp left/right edges at the original card position.
    edges = cv2.Sobel(grab, cv2.CV_32F, 1, 0)
    return any(cv2.matchTemplate(edges, template, cv2.TM_CCOEFF_NORMED).max() >= .82
               for template in _reroll_edge_templates(width, height))


def still_visible(sct,rect,layout,occlusions=(),retain=False):
    """Verify native frames outside assistant windows, even behind a detail popup."""
    frames=layout['frames']
    checked=0
    missing=[]
    for frame in frames:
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
    dark=np.max(np.abs(a[:,:3]-(8,12,16)),axis=1)<=4
    runs=np.flatnonzero(np.diff(np.r_[False,dark,False])).reshape(-1,2)
    margin=max(2,round(card_width*.009))
    runs=runs[runs[:,1]-runs[:,0]>=margin]
    if not len(runs):return None
    r,g,b=a[:,0],a[:,1],a[:,2]
    gold=(r>=64)&(r<=205)&(g>=42)&(r>g*1.08)&(g>b*1.16)
    pad=margin+2
    lefts=[l for l,_ in runs if gold[max(0,l-pad):l].any()]
    rights=[r for _,r in runs if gold[r:r+pad].any()]
    fill=np.r_[0,np.cumsum(dark)]
    return next(((int(left),int(right)) for left in lefts for right in reversed(rights)
                 if right-left>=card_width*.45 and fill[right]-fill[left]>(right-left)*.55),None)


def detail_lane(size,frames,read_line):
    """A few horizontal scanlines suffice. All coordinates are viewport-local."""
    width,height=size
    x,y,w,h=frames[0]
    right=frames[-1][0]+frames[-1][2]
    left=max(0,x-w//4);right=min(width,right+w//4)
    def covered(yy):
        return detail_span(read_line(left,yy,right),w) is not None
    if not any(covered(y+round(h*f)) for f in (.82,.94,.70)):
        return None
    # Keep the numbers under their respective cards, in the gap between the
    # reroll buttons and the central choice button. A taller detail can cover
    # that gap too, so wait for the tooltip to clear.
    return 'blocked' if any(covered(round(height*f)) for f in (.733,.745,.757)) else 'below'


def captured_detail_lane(capture, rect, frames):
    l,t,r,b=rect
    def read_line(x,y,right):
        shot=capture.grab({'left':l+x,'top':t+y,'width':right-x,'height':1})
        return np.asarray(shot)[0,:,:3][:,::-1]
    return detail_lane((r-l,b-t),frames,read_line)


def detail_layout(layout):
    _,height=layout['frameSize']
    top=round(height*.735)
    h=max(12,round(height*.023))
    bands=[]
    for x,_,w,_ in layout['frames']:
        width=min(round(w*.78),round(h*329/55))
        left=x+(w-width)//2
        bands.append((left,top,left+width,top+h))
    return dict(layout,bands=bands,detailLane='below')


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
    from card_presets import render as artwork

    bands = layout['bands']
    present = [box for box in bands if box]
    left, top = min(box[0] for box in present), min(box[1] for box in present)
    right, bottom = max(box[2] for box in present), max(box[3] for box in present)
    combined = Image.new('RGBA',(right-left,bottom-top))
    rate_anchors = {}
    for index, (box, row, height) in enumerate(zip(bands, rows, layout['footerHeights'], strict=True)):
        if not box:
            continue
        width, pixels = box[2] - box[0], box[3] - box[1]
        preview = artwork(row, key, compact=height == 90, rank_above=rank_above)
        if 'rate_anchor' in preview.info:
            rate_anchors[index] = preview.info['rate_anchor']
        combined.alpha_composite(preview.resize((width, pixels), Image.Resampling.LANCZOS),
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
        cropped=bool(layout.get('detailLane'))
        strip=reference.crop(tuple(round(v*source_scale) for v in (16,sy+(67 if cropped else 0),345,sy+(122 if cropped else 123))))
        height=round(bw*strip.height/strip.width)
        if height>bh+1:raise ValueError('The card statistics do not fit this space')
        strip=strip.resize((bw,height),Image.Resampling.LANCZOS)
        at=(box[0]-left,box[3]-top-height)
        if cropped:
            combined.paste((7,18,23,237),(at[0],at[1],at[0]+bw,at[1]+height))
        combined.alpha_composite(strip,at)
    return combined,(left,top)
