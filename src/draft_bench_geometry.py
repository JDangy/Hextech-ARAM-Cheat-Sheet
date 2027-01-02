"""Confirm client bench positions against the currently reported hero portraits."""

from functools import lru_cache

import numpy as np
from PIL import Image

from panel_tactical import asset_root
from panel_design import icon_path


# The native strip is centred on the *client area*. A 1536-wide capture
# has 60 px slots, spaced 70.36 px apart. Do not scale the old absolute
# offset from the cropped 1527-wide screenshot.
REFERENCE_WIDTH = 1536
REFERENCE_HEIGHT = 864
PITCH = 70.36
TOP = 12
SIZE = 60
MAX_BENCH = 10
TIMER_TOP = 82
MIN_RANK_PX = 9
# The widest rank at 9 px takes 14 ink pixels plus a one-pixel outline.
MIN_SLOT = 16


def footer_boxes(frames, client_height):
    """Reserve actual ink space rather than accepting a list of client sizes."""
    if not frames:
        return ()
    bottom = TIMER_TOP * client_height // REFERENCE_HEIGHT
    boxes = []
    for x,y,w,h in frames:
        # A readable three digit rank, a stroke and a gap before the timer.
        if min(w,h) < MIN_SLOT or y < 0:
            return ()
        pad = 0 if w <= 20 else min(2, w//20)
        # On tiny tiles render_bench tucks the number into the portrait.
        # Only the frame and one pixel of space must fit above the timer.
        clearance = 1 if h <= 20 else min(8, max(2, int(h*.13)))
        if x < pad or y+h+clearance > bottom:
            return ()
        boxes.append((x-pad,y+h,x+w+pad,bottom))
    if any(a[2] >= b[0] for a,b in zip(boxes,boxes[1:])):
        return ()
    return tuple(boxes)


def _layout(width, unit):
    # Round once, after applying the pitch. The ten positions do not move
    # when some of the slots are empty.
    size = round(SIZE*unit)
    return tuple((round((width-size)/2 + (i-4.5)*PITCH*unit),
                  round(TOP*unit), size, size) for i in range(MAX_BENCH))


def _rule_frames(pixels, estimate):
    """Use repeated native top rules even on an empty or dimmed bench."""
    _,top,size,_ = estimate[0]
    radius = max(3, round(size*.14))
    first = max(0, top-radius)
    strip = pixels[first:top+radius+1]
    low, high = strip.min(axis=2), strip.max(axis=2)
    mask = (low >= 36) & (high <= 112) & (high-low <= 16)
    for y, row in enumerate(mask, first):
        edges = np.flatnonzero(np.diff(np.r_[False,row,False])).reshape(-1,2)
        spans = [(int(a),int(b-a)) for a,b in edges if abs(b-a-size) <= max(2,size*.08)]
        if len(spans) < 6:
            continue
        hits = [next(((a,w) for a,w in spans if abs(a-x) <= radius), None)
                for x,_,_,_ in estimate]
        seen = [(i,hit[0]) for i,hit in enumerate(hits) if hit]
        if len(seen) < 6:
            continue
        pitch, start = np.polyfit(*zip(*seen), 1)
        tile = int(np.median([hit[1] for hit in hits if hit]))
        if (abs(pitch - (estimate[-1][0]-estimate[0][0])/9) > max(1,size*.03)
                or any(abs(start+i*pitch-x) > 1.5 for i,x in seen)
                or any(abs(hit[1]-tile) > 1 for hit in hits if hit)):
            continue
        # Outer slots can miss the initial radius by a pixel on a scaled
        # client. Prefer a real rim under the same residual and size checks
        # to rounding the fitted line through six or more other slots.
        for i, hit in enumerate(hits):
            if hit is None:
                hits[i] = next(((a, w) for a, w in spans if abs(start+i*pitch-a) <= 1.5
                                and abs(w-tile) <= 1), None)
        return tuple((hit[0] if hit else round(start+i*pitch), y,
                      hit[1] if hit else tile, tile) for i,hit in enumerate(hits))


def _soft_frames(pixels, estimate):
    """Fit paired vertical rims when DPI resampling breaks the thin top rules."""
    _,top,size,_ = estimate[0]
    radius = max(3,round(size*.12))
    x = np.array([f[0] for f in estimate])
    if (x[0] <= radius+1 or x[-1]+size+radius+1 >= pixels.shape[1]
            or pixels.shape[0] < top+size):
        return None
    gray = pixels[:top+size+radius+1].mean(axis=2,dtype=np.float32)
    # Ignore the corners, rank text, and vertical gaps between adjacent faces.
    middle = gray[top+size//5:top+size*3//4]
    line = middle.mean(axis=0)
    spread = middle.std(axis=0)
    edges = np.stack((x,x+size-1),axis=1)
    candidates = edges[:,:,None]+np.arange(-radius,radius+1)
    step = np.array([1,-1])[None,:,None]
    value = line[candidates]
    # A near-neutral rim followed by a dark inset. Use the row as a whole,
    # so a bright face, hover accent or cooldown cannot pull one box aside.
    score = (value-line[candidates+step]+.25*(value-line[candidates-step])
             -.4*spread[candidates]-.46*abs(value-50))
    peak = score.argmax(axis=2)
    levels = score.max(axis=2)
    fitted = edges + peak-radius
    sides = []
    for side in (0,1):
        valid = levels[:,side] >= 5
        indices = np.flatnonzero(valid)
        if len(indices) < 3:
            return None
        values = fitted[indices,side]
        # A robust line through the measured edge pixels, with one shared pitch.
        offsets = values-indices*((x[-1]-x[0])/9)
        good = abs(offsets-np.median(offsets)) <= 1.5
        sides.append((indices[good], values[good]))
    if min(len(i) for i,_ in sides)<2 or sum(len(i) for i,_ in sides)<7:
        return None
    design = np.vstack([np.column_stack((i, np.ones(len(i)), np.full(len(i),side)))
                        for side,(i,_) in enumerate(sides)])
    if np.ptp(design[:,0]) < 5:
        return None
    pitch,left,span = np.linalg.lstsq(design,np.concatenate([v for _,v in sides]),rcond=None)[0]
    if abs(pitch-(x[-1]-x[0])/9) > max(.5,size*.02) or abs(span+1-size)>2:
        return None
    # Top border is a single long high-contrast ridge across the portraits.
    cols = (x[:,None]+np.arange(size//5,size*4//5)).ravel()
    ys = np.arange(max(1,top-radius),top+radius+1)
    levels = np.median(gray[:ys[-1]+2,cols],axis=1)
    ridge = levels[ys] - .5*(levels[ys-1]+levels[ys+1])
    # Bright artwork below the rim and weak resampling halos above it are
    # not native edges. Choose the strongest plausible peak at the top.
    valid = (ys <= top+1) & (levels[ys]-levels[ys-1] >= 1)
    if not valid.any() or ridge[valid].max() < 3:
        return None
    y = int(ys[valid][ridge[valid].argmax()])
    tile = round(span+1)
    # Snap the bottom edge to the shared dark-to-light transition as well.
    borders = np.arange(max(1,y+tile-2),min(len(gray),y+tile+1))
    if len(borders):
        jumps = np.median(gray[borders][:,cols]-gray[borders-1][:,cols],axis=1)
        if jumps.max() >= 8:
            tile = int(borders[jumps.argmax()])-y+1
    return tuple((round(left+i*pitch), y, round(left+i*pitch+span)-round(left+i*pitch)+1,
                  tile) for i in range(MAX_BENCH))


def bench_slots(width, height, strip=None, *, measured_only=False):
    """Measure a real row before considering a proportional fallback."""
    if width <= 0 or height <= 0:
        return ()
    unit = min(width/REFERENCE_WIDTH, height/REFERENCE_HEIGHT)
    estimate = _layout(width,unit)
    if strip is not None and strip.width == width and round(SIZE*height/REFERENCE_HEIGHT) >= MIN_SLOT:
        crop = strip.crop((0,0,width,min(strip.height,round(height*.11))))
        pixels = np.asarray(crop if crop.mode == 'RGB' else crop.convert('RGB'))
        # A narrow viewport can still have a height-scaled centred strip.
        # Apply the minimum to each hypothesis, not the smaller estimate.
        # Equal rounded tile widths can still yield different outer centers.
        # Skip only a genuinely identical geometry, not its independent pitch.
        by_height = _layout(width, height/REFERENCE_HEIGHT)
        layouts = (estimate,) if estimate == by_height else (estimate, by_height)
        # A cropped or DPI-rounded client can be a little wider than 16:9.
        # Then estimate and by_height coincide, even when the real strip
        # still follows the client width. Only try this extra geometry when
        # the numbers clear the timer, and require measured edges as usual.
        if width * REFERENCE_HEIGHT > height * REFERENCE_WIDTH:
            by_width = _layout(width, width/REFERENCE_WIDTH)
            if by_width != estimate and footer_boxes(by_width, height):
                layouts += (by_width,)
        # A soft fit on the first guess can snap to the wrong side of a
        # narrow tile. Check all hypotheses for real horizontal rules first.
        for measure in (_rule_frames, _soft_frames):
            for layout in layouts:
                if layout[0][2] < MIN_SLOT or layout[0][0] < 0:
                    continue
                measured = measure(pixels, layout)
                if measured is not None:
                    return measured
    # Unknown proportions without a measured row should use the sidebar.
    if measured_only or abs(width/height-REFERENCE_WIDTH/REFERENCE_HEIGHT) > .025:
        return ()
    return estimate if footer_boxes(estimate,height) else ()


def _center_patch(image, frame):
    x, y, width, height = frame
    # The assistant's upper and lower labels deliberately sit outside this
    # patch. Interpolate fractional coordinates to keep DPI rounding from
    # shifting the narrow sampling area by a source pixel.
    bounds = (x + width * 9 / 60, y + height * 19 / 60,
              x + width * 51 / 60, y + height * 41 / 60)
    return np.asarray(image.resize((26, 14), Image.Resampling.BILINEAR, box=bounds), dtype=np.float32)


@lru_cache(maxsize=768)
def _reference_patch(path, zoom=1):
    try:
        with Image.open(path) as icon:
            if not 48 <= min(icon.size) <= max(icon.size) <= 4096:
                return None
            w,h = icon.size
            return _center_patch(icon.convert('RGB'), ((w-w/zoom)/2,(h-h/zoom)/2,w/zoom,h/zoom))
    except (OSError, ValueError):
        return None


def _matches(patch, reference):
    delta = np.abs(patch - reference)
    if delta.mean() > 27:
        return False
    # Abandon placement if any quadrant has a substantial color mismatch.
    quadrants = (part for row in np.split(delta, 2) for part in np.split(row, 2, axis=1))
    if any(part.mean() > 36 for part in quadrants):
        return False
    observed = (patch - patch.mean()).ravel()
    known = (reference - reference.mean()).ravel()
    denominator = float(np.linalg.norm(observed) * np.linalg.norm(known))
    return denominator > 0 and float(np.dot(observed, known)) / denominator >= .84


def _empty_patch(patch):
    # Empty native slots contain a dim, almost uniform panel. Requiring these
    # too stops a shorter LCU snapshot from hiding a still-visible last hero.
    return patch.max() <= 52 and np.std(patch, axis=(0, 1)).max() <= 7


def _portrait_matches(patch, path):
    reference = _reference_patch(path)
    if reference is None:
        return False
    if _matches(patch, reference):
        return True
    # The client uses a brighter, tighter face crop for some portraits. Check
    # spatial shape after removing per-channel means, as well as color agreement.
    observed = patch - patch.mean(axis=(0,1))
    for zoom in (1.4,1.75,2.0):
        ref = _reference_patch(path,zoom)
        offset = patch.mean(axis=(0,1)) - ref.mean(axis=(0,1))
        if np.max(np.abs(offset)) > 48:
            continue
        shaped = ref-ref.mean(axis=(0,1))
        magnitude = np.linalg.norm(observed)*np.linalg.norm(shaped)
        if magnitude and float(np.sum(observed*shaped))/magnitude >= .78 and _matches(patch,np.clip(ref+offset,0,255)):
            return True
    return False


def confirmed_bench_frames(image, bench, client_size=None):
    """Return (x, y, width, height) tiles only for a fully confirmed ordered bench.

    The image can be the whole client or a full-width crop starting at its
    top-left, in the latter case passing the uncropped client's dimensions.
    Unmeasurable nonstandard layouts, missing assets, obscured portraits, and
    stale or out-of-order hero arrays all leave placement with the sidebar.
    """
    ids = tuple(bench or ())
    if (not 1 <= len(ids) <= MAX_BENCH or
            any(type(identifier) is not int or not 0 < identifier < 2**31 for identifier in ids) or
            len(set(ids)) != len(ids)):
        return None
    width, height = client_size or image.size
    if width != image.width or image.height > height:
        return None
    if image.mode != 'RGB':
        image = image.convert('RGB')
    frames = bench_slots(width, height, image)
    if not frames:
        return None
    asset_dir = asset_root() / 'hero'
    for index, frame in enumerate(frames):
        x, y, w, h = map(round, frame)
        if x < 0 or x + w > width or y + h > image.height:
            return None
        patch = _center_patch(image, frame)
        if index >= len(ids):
            if not _empty_patch(patch):
                return None
            continue
        portrait = icon_path('hero', ids[index], asset_dir / f'{ids[index]}.png')
        if not _portrait_matches(patch, portrait):
            return None
    return tuple(tuple(map(round, frame)) for frame in frames[:len(ids)])
