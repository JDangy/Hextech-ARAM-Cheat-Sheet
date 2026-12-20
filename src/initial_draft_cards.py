"""Put each initial-offer reading on the verified client portrait."""

from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from time import monotonic
from zipfile import BadZipFile

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageOps

from draft_attached import rank_ink
from panel_design import percent
from panel_tactical import asset_root, font
from player_overview import hero_stats


REFERENCE_HEIGHT = 864
CAPTURE_WIDTH = 936
CAPTURE_TOP = 166
CAPTURE_HEIGHT = 474
CARD_WIDTH = 224
CARD_HEIGHT = 362
CARD_TOP = 215
PITCH = 259
# The animated bevel can move the detected edges by a few reference pixels.
BEVEL_TOLERANCE = (4, 4, 4, 7)
PORTRAIT_INDEX = 'initial-portraits-v1.npz'


def capture_box(rect):
    left, top, right, bottom = rect
    unit = (bottom - top) / REFERENCE_HEIGHT
    width = round(CAPTURE_WIDTH * unit)
    if unit < .55 or width > right - left:
        return None
    return dict(left=(left + right - width) // 2, top=top + round(CAPTURE_TOP * unit),
                width=width, height=round(CAPTURE_HEIGHT * unit))


def locate_cards(image, count, *, partial=False):
    """Confirm each slot's bevel independently, including the enlarged hover frame."""
    if count not in (2, 3):
        return ()
    search = np.asarray(image.crop((0,9,image.width,74)).convert('RGB'),dtype=np.int16)
    low,high = search.min(axis=2),search.max(axis=2)
    basis = image.width/2 - (count-1)*PITCH/2
    blue = (search[:,:,2] >= 182) & (search[:,:,1] >= 116) & (search[:,:,2]-search[:,:,0] >= 60)
    warm = (low >= 143) & (high-low <= 78)
    candidates = [None]*count
    for mask, enlarged, dim in (
            (warm,False,False), (blue,True,False),
            ((low >= 102) & (high-low <= 61),False,True),
            ((search[:,:,2] >= 132) & (search[:,:,1] >= 83) & (search[:,:,2]-search[:,:,0] >= 43),True,True)):
        if dim and all(candidates):
            break
        minimum, maximum = (223,261) if enlarged else (196,235)
        for y,row in enumerate(mask,9):
            edges = np.flatnonzero(np.diff(np.r_[False,row,False])).reshape(-1,2)
            for left,right in edges:
                span = right-left
                if not minimum <= span <= maximum:
                    continue
                center = (left+right)/2
                index = round((center-basis)/PITCH)
                if not 0 <= index < count or abs(center-basis-index*PITCH) > 23:
                    continue
                width = int(span + (8 if not enlarged else 4))
                height = round(CARD_HEIGHT*width/CARD_WIDTH)
                expected = CARD_TOP-CAPTURE_TOP-(height-CARD_HEIGHT)/2
                error = abs(y-expected) + .3*abs(center-basis-index*PITCH)
                if error > 22:
                    continue
                score = error-(6 if enlarged else 0)+(26 if dim else 0)
                frame = (round(center-width/2),y-1,width,height)
                if candidates[index] is None or score < candidates[index][0]:
                    candidates[index] = (score,frame)
    if partial or all(candidates):
        return tuple(point[1] if point else None for point in candidates)
    return ()


def _art(image, frame):
    x,y,width,height = frame
    inset = round(width*.058)
    return image.crop((x+inset,y+round(height*.041),x+width-inset,y+round(height*.668))).convert('L')


def _detector():
    return cv2.SIFT_create(nfeatures=300, contrastThreshold=.017)


def _features(detector, image):
    keypoints, descriptors = detector.detectAndCompute(np.asarray(image), None)
    return np.array([point.pt for point in keypoints], dtype=np.float32), descriptors


@lru_cache(maxsize=20)
def _reference(path):
    try:
        with Image.open(path) as source:
            gray = source.convert('L')
            gray.thumbnail((690, 360))
        return _features(_detector(), gray)
    except OSError:
        return None


def build_portrait_index(directory, destination):
    """Compute features at packaging time, never decode the entire catalog during an offer."""
    from game_status_badge import hero_titles
    heroes = sorted(hero_titles())
    if len(heroes) < 2:
        raise ValueError('Missing draft portrait catalog')
    offsets, points, descriptors = [0], [], []
    for hero in heroes:
        ref = _reference(directory/f'{hero}.jpg')
        if ref is None or ref[1] is None or len(ref[1]) < 12:
            raise ValueError(f'Missing or unreadable draft portrait {hero}')
        points.append(ref[0])
        # SIFT descriptors contain integral bins. Keep them packed until matching.
        descriptors.append(ref[1].astype(np.uint8))
        offsets.append(offsets[-1] + len(ref[0]))
    np.savez(destination, heroes=heroes, offsets=offsets, points=np.concatenate(points),
             descriptors=np.concatenate(descriptors))


def _votes(matcher, observed, reference):
    points, descriptors = observed
    known_points, known_descriptors = reference
    if descriptors is None or known_descriptors is None or len(known_descriptors) < 2:
        return 0
    good = [(a.queryIdx, a.trainIdx) for a, b in matcher.knnMatch(descriptors, known_descriptors, k=2)
            if a.distance < .78 * b.distance]
    if len(good) < 9:
        return 0
    source, target = zip(*good)
    _, inliers = cv2.estimateAffinePartial2D(points[list(source)], known_points[list(target)], None,
                                            cv2.RANSAC, 4, maxIters=500)
    return int(inliers.sum()) if inliers is not None else 0


def identify_cards(art, choices, directory, *, partial=False):
    """Confirm each portrait against the current offer, without assuming card order."""
    refs = {}
    for hero in choices:
        reference = _reference(directory/f'{hero}.jpg')
        if reference is not None:
            refs[hero] = reference
    matcher, detector = cv2.BFMatcher(), _detector()
    confirmed = []
    for crop in art:
        hero = None
        if crop is not None and len(refs) >= 2:
            observed = _features(detector, crop)
            best, second, *_ = sorted(((_votes(matcher, observed, ref), candidate)
                                        for candidate, ref in refs.items()), reverse=True)
            if best[0] >= 9 and best[0] >= 1.55 * second[0] + 3:
                hero = best[1]
        confirmed.append(hero)
    # An ambiguous duplicate cannot confirm either slot.
    result = tuple(hero if hero and confirmed.count(hero)==1 else None for hero in confirmed)
    return result if partial or set(result)==set(choices) else ()


def _read_card_title(image, frame, names):
    from ocr_cards import ocr_lines

    x,y,w,h = frame
    title = image.crop((x+round(.06*w),y+round(.765*h),
                        x+round(.94*w),y+round(.9*h))).convert('L')
    _, peak = title.getextrema()
    if peak < 110:
        return None
    matched = set()
    for ratio in (.71,.85):
        threshold = round(peak*ratio)
        ink = title.point(lambda value: 0 if value >= threshold else 255)
        ink = ink.resize((ink.width*3,ink.height*3), Image.Resampling.LANCZOS)
        lines = ocr_lines(ImageOps.expand(ink,border=12,fill=255))
        for line in lines:
            title_id = names.get(''.join(line['text'].split()))
            if title_id:
                matched.add(title_id)
    return next(iter(matched)) if len(matched)==1 else None


def _match_unreadable(image, frames, missing, catalog):
    """Compare only unmatched cards, and keep the index out of resident caches."""
    with np.load(asset_root()/'splash'/PORTRAIT_INDEX, allow_pickle=False) as data:
        heroes, offsets = data['heroes'].tolist(), data['offsets'].tolist()
        points, descriptors = data['points'], data['descriptors']
    if (len(heroes) < 2 or len(offsets) != len(heroes)+1 or offsets[0] != 0
            or points.shape != (offsets[-1], 2) or descriptors.shape != (offsets[-1], 128)):
        return {}
    matcher, detector = cv2.BFMatcher(), _detector()
    observed = {i: _features(detector, _art(image, frames[i])) for i in missing}
    scores = {i: [] for i in missing}
    for hero, start, end in zip(heroes, offsets[:-1], offsets[1:], strict=True):
        reference = points[start:end], descriptors[start:end].astype(np.float32)
        for i, crop in observed.items():
            scores[i].append((_votes(matcher, crop, reference), hero))
    confirmed = {}
    for i, values in scores.items():
        best, second, *_ = sorted(values, reverse=True)
        if best[1] in catalog and best[0] >= 12 and best[0] >= 1.55 * second[0] + 3:
            confirmed[i] = best[1]
    return confirmed


def identify_visible_titles(image, frames):
    """Without offer IDs, accept exact captions or independently verified portraits."""
    from game_status_badge import hero_titles
    catalog = {}
    titles = hero_titles()
    for hero, label in titles.items():
        if label:
            catalog.setdefault(''.join(label.split()), set()).add(hero)
    names = {s:next(iter(ids)) for s,ids in catalog.items() if len(ids)==1}
    hits = [None] * len(frames)
    for i, frame in enumerate(frames):
        if frame:
            try:
                hits[i] = _read_card_title(image, frame, names)
            except (ImportError, OSError, RuntimeError, ValueError):
                continue
    missing = [i for i, frame in enumerate(frames) if frame and hits[i] is None]
    if missing:
        try:
            portraits = _match_unreadable(image, frames, missing, titles)
        except (OSError, EOFError, ValueError, KeyError, BadZipFile, cv2.error):
            portraits = {}
        # A fallback cannot invalidate a confirmed title on a different card.
        reserved = set(hits)
        for i, hero in portraits.items():
            if hero not in reserved:
                hits[i] = hero
    return tuple(cid if cid and hits.count(cid)==1 else None for cid in hits)


def identify_offer(image, frames, choices, directory):
    art = tuple(_art(image,frame) if frame else None for frame in frames)
    matched = list(identify_cards(art, choices, directory, partial=True))
    unrecognized = [i for i, frame in enumerate(frames) if frame and matched[i] is None]
    if not unrecognized:
        return tuple(matched)

    # The client can use a different portrait from the bundled splash. Match
    # the title printed by the client, restricted to this offer's actual IDs.
    from game_status_badge import hero_titles

    candidates = {}
    titles = hero_titles()
    for hero in choices:
        for name in (titles.get(hero), hero_stats(hero).get('name')):
            if name:
                normalized = ''.join(name.split())
                candidates.setdefault(normalized,set()).add(hero)
    names = {label:next(iter(heroes)) for label,heroes in candidates.items() if len(heroes)==1}
    if not names:
        return tuple(matched)

    try:
        text_hits = [(i,_read_card_title(image,frames[i],names)) for i in unrecognized]
    except (ImportError, OSError, RuntimeError, ValueError):
        # Windows OCR can be unavailable. Keep independently verified portraits.
        return tuple(matched)
    for i, hero in text_hits:
        if hero and hero not in matched and sum(key==hero for _,key in text_hits)==1:
            matched[i] = hero
    return tuple(matched)


def render_readings(frames, choices):
    """Set one line of type directly below each native hero name."""
    places = [(x + round(w*.085), y + round(h*.88), x + round(w*.915), y + round(h*.98))
              for x, y, w, h in frames]
    left, top = min(rect[0] for rect in places), min(rect[1] for rect in places)
    image = Image.new('RGBA', (max(rect[2] for rect in places) - left, max(rect[3] for rect in places) - top))
    draw = ImageDraw.Draw(image)
    for bounds, hero, frame in zip(places, choices, frames, strict=True):
        unit = frame[2]/CARD_WIDTH
        value_face = font(round(20*unit),bold=True)
        rank_face = font(round(30*unit),bold=True)
        total_face = font(round(14*unit),bold=True)
        stroke = max(1,round(unit))
        x, y, right, bottom = (value - (left if i % 2 == 0 else top) for i, value in enumerate(bounds))
        stats = hero_stats(hero)
        color = rank_ink(stats)
        rank, total = stats.get('rank'), stats.get('total')
        ranked = type(rank) is int and rank > 0
        labels = [
            (percent(stats.get('wr')), value_face, color or '#fff2df', 0),
            ('·', total_face, '#b39b79', 10),
            (str(rank) if ranked else '—', rank_face if ranked else value_face, color or '#f0c773', 10),
        ]
        if ranked and type(total) is int and total >= rank:
            labels.append((f'/ {total}', total_face, '#c8b394', 5))
        ink_bounds = [(value_face if face is rank_face else face).getbbox(value, anchor='ls', stroke_width=stroke)
                      for value,face,_,_ in labels]
        ink_top = min(bounds[1] for bounds in ink_bounds)
        ink_bottom = max(bounds[3] for bounds in ink_bounds)
        baseline = round((y + bottom - ink_top - ink_bottom) / 2)
        advances = [face.getlength(value) + round(gap*unit) for value,face,_,gap in labels]
        cursor = (x + right - sum(advances))/2
        for (value,face,color,gap), advance in zip(labels,advances,strict=True):
            draw.text((round(cursor+gap*unit), baseline), value, font=face, fill=color, anchor='ls',
                      stroke_width=stroke, stroke_fill=(14, 15, 23, 220))
            cursor += advance
    return image, (left, top)


class InitialDraftCards:
    """Identify changed artwork off the overlay thread, and cache confirmed art."""

    def __init__(self, log=None):
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='initial-pick')
        self.future = None
        self.future_offer = None
        self.log = log
        self.reset()

    def reset(self):
        self.scope = self.scene = self.painted = None
        self.offer = object()
        self.heroes = ()
        self.last_counts = None
        self.next_probe = self.next_identify = 0.

    def close(self):
        self.worker.shutdown(wait=False, cancel_futures=True)

    def find(self, target, choices, capture, *, now=None, read_titles=False):
        now = monotonic() if now is None else now
        read_titles = read_titles and not choices
        if not read_titles and len(choices) not in (2, 3):
            self.reset()
            return None
        scope = (target, tuple(sorted(choices)))
        if scope != self.scope:
            self.reset()
            self.scope = scope
        if self.future and self.future.done():
            try:
                if self.offer is self.future_offer:
                    incoming = self.future.result()
                    if any(incoming):
                        previous = self.heroes or (None,)*len(incoming)
                        known = set(incoming)-{None}
                        self.heroes = tuple(new or (old if old not in known else None)
                                            for old,new in zip(previous,incoming,strict=True))
                        self.painted = None
            except (ValueError, RuntimeError, cv2.error):
                pass
            finally:
                self.future = None
        if now >= self.next_probe:
            self.next_probe = now + .14
            box = capture_box(target[1])
            try:
                shot = capture().grab(box) if box else None
            except (OSError, RuntimeError, ValueError):
                shot = None
            if shot is not None:
                image = Image.frombytes('RGB', shot.size, shot.rgb).resize((CAPTURE_WIDTH, CAPTURE_HEIGHT),
                                                                           Image.Resampling.BILINEAR)
                if read_titles:
                    frames = locate_cards(image, 3) or locate_cards(image, 2)
                    if not frames or (self.scene and len(self.scene[0])!=len(frames)):
                        self.scene = self.painted = None
                        self.heroes = ()
                        self.offer = object()
                        return None
                else:
                    frames = locate_cards(image, len(choices), partial=True)
                # Hover can change the geometry or obscure a bevel mid-transition.
                # The already verified per-offer order and last frame survive a missed probe.
                stable_frames = frames
                if frames and self.scene and box == self.scene[1]:
                    stable_frames = tuple(
                        old if new is None or (old and all(
                            abs(a-b) <= tolerance
                            for a,b,tolerance in zip(old,new,BEVEL_TOLERANCE,strict=True)
                        )) else new
                        for old,new in zip(self.scene[0],frames,strict=True)
                    )
                if any(stable_frames) and self.scene != (stable_frames,box):
                    self.scene, self.painted = (stable_frames,box), None
                pending_slots = sum(hero is not None for hero in self.heroes) < len(frames)
                if any(frames) and pending_slots and not self.future and now >= self.next_identify:
                    self.next_identify = now+.55
                    self.future_offer = self.offer
                    if read_titles:
                        self.future = self.worker.submit(identify_visible_titles, image, frames)
                    else:
                        self.future = self.worker.submit(identify_offer, image, frames, choices, asset_root()/'splash')
        counts = (sum(frame is not None for frame in self.scene[0]) if self.scene else 0,
                  sum(hero is not None for hero in self.heroes))
        if self.log and counts != self.last_counts:
            count = len(choices) or counts[0]
            self.log(f'初选卡定位 {counts[0]}/{count}，英雄对位 {counts[1]}/{count}')
            self.last_counts = counts
        if not self.scene or not self.heroes:
            return None
        if self.painted is None:
            frames, box = self.scene
            sx, sy = box['width']/CAPTURE_WIDTH, box['height']/CAPTURE_HEIGHT
            left, top = box['left']-target[1][0], box['top']-target[1][1]
            matched = [(frame,hero) for frame,hero in zip(frames,self.heroes,strict=True) if frame and hero]
            if not matched:
                return None
            placed, heroes = zip(*matched)
            mapped = tuple((left+round(x*sx), top+round(y*sy), round(w*sx), round(h*sy))
                           for x,y,w,h in placed)
            self.painted = render_readings(mapped, heroes)
        return self.painted
