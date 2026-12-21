"""Confirm client bench positions against the currently reported hero portraits."""

from functools import lru_cache

import numpy as np
from PIL import Image

from panel_tactical import asset_root
from panel_design import icon_path


# Measured on the client's 1527 x 861 selection layout. Coordinates are client
# pixels, excluding the assistant and desktop from the source image.
REFERENCE_WIDTH = 1527
REFERENCE_HEIGHT = 861
FIRST_LEFT = 421
PITCH = 70.36
TOP = 11
SIZE = 60
MAX_BENCH = 10
TIMER_TOP = 82


def footer_boxes(frames, client_height):
    """One line in the verified gap between portrait bottoms and the timer."""
    bottom = TIMER_TOP * client_height // REFERENCE_HEIGHT
    boxes = tuple((x-2, y+h, x+w+2, bottom) for x,y,w,h in frames)
    if (any(l < 0 or b-t < 8 for l,t,r,b in boxes) or
            any(a[2] >= b[0] for a,b in zip(boxes,boxes[1:]))):
        return ()
    return boxes


def _frames(width, height, count):
    x_scale = width / REFERENCE_WIDTH
    y_scale = height / REFERENCE_HEIGHT
    return tuple(((FIRST_LEFT + round(i * PITCH)) * x_scale, TOP * y_scale,
                  SIZE * x_scale, SIZE * y_scale) for i in range(count))


def bench_slots(width, height, strip=None):
    """Locate the ten fixed slots; a cooldown mask does not change their bounds."""
    if height < 700 or abs(width / height - REFERENCE_WIDTH / REFERENCE_HEIGHT) > .025:
        return ()
    frames = _frames(width, height, MAX_BENCH)
    if strip is not None and strip.width == width:
        frames = _native_frames(strip, frames)
    return tuple(tuple(map(round, frame)) for frame in frames)


def _native_frames(image, estimate):
    """Read the thin gray top rules of the ten client tiles, including empty ones."""
    left, top, size, height = estimate[0]
    first = max(0, round(top-height*.09))
    last = min(image.height, round(top+height*.09)+1)
    strip = np.asarray(image.crop((0, first, image.width, last)))
    low, high = strip.min(axis=2), strip.max(axis=2)
    mask = (low >= 36) & (high <= 112) & (high-low <= 16)
    for y, row in enumerate(mask, first):
        edges = np.flatnonzero(np.diff(np.r_[False,row,False])).reshape(-1,2)
        spans = [(int(a),int(b-a)) for a,b in edges if size*.90 <= b-a <= size*1.09]
        hits = [next(((a,w) for a,w in spans if abs(a-x) <= size*.18), None)
                for x,_,_,_ in estimate]
        if sum(hit is not None for hit in hits) < MAX_BENCH-1:
            continue
        # A gold outline can cover one rule. Interpolate only that one slot.
        seen = [(i,hit[0]) for i,hit in enumerate(hits) if hit]
        pitch, start = np.polyfit(*zip(*seen), 1)
        tile = int(np.median([hit[1] for hit in hits if hit]))
        return tuple((hit[0] if hit else round(start+i*pitch), y,
                      hit[1] if hit else tile, tile) for i,hit in enumerate(hits))
    return estimate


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
    Unfamiliar window proportions, missing assets, obscured portraits, and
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
