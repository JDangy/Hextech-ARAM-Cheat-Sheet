"""Put each initial-offer reading on the verified client portrait."""

from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from time import monotonic, time
from zipfile import BadZipFile

import cv2
import numpy as np
from mss.exception import ScreenShotError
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
    # Normalise the crop as before. The limiting factor is whether the
    # native caption has room for a legible win rate and rank.
    # The reference crop includes spare margins. A narrow landscape window
    # can contain all three card frames even when the margins do not fit.
    if round(.10*CARD_HEIGHT*unit) < 9 or right-left < bottom-top:
        return None
    width = min(width, right-left)
    return dict(left=(left + right - width) // 2, top=top + round(CAPTURE_TOP * unit),
                width=width, height=round(CAPTURE_HEIGHT * unit))


def locate_cards(image, count, *, partial=False):
    """Confirm each slot's bevel independently, including the enlarged hover frame."""
    if count not in (2, 3):
        return ()
    crop = image.crop((0,9,image.width,74))
    search = np.asarray(crop if crop.mode == 'RGB' else crop.convert('RGB'),dtype=np.int16)
    r, g, b = search.transpose(2, 0, 1)
    low = np.minimum(np.minimum(r, g), b)
    high = np.maximum(np.maximum(r, g), b)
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
        # False sentinels pair the two edges within each row. Preserve scan
        # order (including ties) while filtering all short runs in one pass.
        edges = np.flatnonzero(np.diff(mask, axis=1, prepend=False, append=False)).reshape(-1, 2)
        lengths = edges[:, 1] - edges[:, 0]
        for start, end in edges[(lengths >= minimum) & (lengths <= maximum)]:
            y, left = divmod(int(start), mask.shape[1] + 1)
            y += 9
            span = int(end - start)
            center = left + span / 2
            index = round((center-basis)/PITCH)
            if not 0 <= index < count or abs(center-basis-index*PITCH) > 23:
                continue
            width = span + (8 if not enlarged else 4)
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


def _restore_detail(crop):
    from PIL import ImageFilter
    return crop.filter(ImageFilter.UnsharpMask(2,150,2))


def _read_card_title(image, frame, names, compact=False):
    x,y,w,h = frame
    title = image.crop((x+round(.06*w),y+round(.765*h),
                        x+round(.94*w),y+round(.9*h))).convert('L')
    _, peak = title.getextrema()
    if peak < 110:
        return None
    # A dark transition cannot be read. Keep the OCR stack cold until
    # at least one candidate is bright enough for the existing fallback.
    from ocr_cards import ocr_lines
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
    if compact and not matched:
        # At low resolutions, enlarging the strokes *before* thresholding
        # preserves fine character details. Accept an exact name only.
        enlarged = _restore_detail(title).resize((title.width*3,title.height*3), Image.Resampling.LANCZOS)
        threshold = enlarged.getextrema()[1]*.79
        ink = enlarged.point(lambda value: 0 if value >= threshold else 255)
        for line in ocr_lines(ImageOps.expand(ink,border=12,fill=255)):
            title_id = names.get(''.join(line['text'].split()))
            if title_id:
                matched.add(title_id)
    return next(iter(matched)) if len(matched)==1 else None


def _match_unreadable(image, frames, missing, catalog, compact=False):
    """Compare only unmatched cards, and keep the index out of resident caches."""
    detector = _detector()
    observed = {}
    for i in missing:
        crop = _art(image, frames[i])
        features = _features(detector, _restore_detail(crop) if compact else crop)
        # A query descriptor can contribute at most one inlier. A frame
        # with fewer than 12 cannot meet the existing acceptance threshold.
        if features[1] is not None and len(features[1]) >= 12:
            observed[i] = features
    if not observed:
        return {}
    with np.load(asset_root()/'splash'/PORTRAIT_INDEX, allow_pickle=False) as data:
        heroes, offsets = data['heroes'].tolist(), data['offsets'].tolist()
        points, descriptors = data['points'], data['descriptors']
    if (len(heroes) < 2 or len(offsets) != len(heroes)+1 or offsets[0] != 0
            or points.shape != (offsets[-1], 2) or descriptors.shape != (offsets[-1], 128)):
        return {}
    matcher = cv2.BFMatcher()
    def rank(crops):
        scores = {i: [] for i in crops}
        for hero, start, end in zip(heroes, offsets[:-1], offsets[1:], strict=True):
            reference = points[start:end], descriptors[start:end].astype(np.float32)
            for i, crop in crops.items():
                scores[i].append((_votes(matcher, crop, reference), hero))
        return {i: sorted(v, reverse=True)[:2] for i, v in scores.items()}

    confirmed = {}
    scores = rank(observed)
    for i, (best, second) in scores.items():
        if best[1] not in catalog or best[0] < 12:
            continue
        if best[0] >= 1.55 * second[0] + 3:
            confirmed[i] = best[1]
        elif compact and best[0] > 1.55 * second[0]:
            # Sharpening tiny client portraits can also amplify false features.
            # Require the unsharpened crop to win a fresh full-catalog search
            # under the original limits, with the same winning hero.
            raw = _features(detector, _art(image, frames[i]))
            if raw[1] is not None and len(raw[1]) >= 12:
                first, runner = rank({i: raw})[i]
                if first[1] == best[1] and first[0] >= max(12, 1.55 * runner[0] + 3):
                    confirmed[i] = first[1]
    return confirmed


def identify_visible_titles(image, frames, compact=False):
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
                hits[i] = _read_card_title(image, frame, names, compact)
            except (ImportError, OSError, RuntimeError, ValueError):
                continue
    missing = [i for i, frame in enumerate(frames) if frame and hits[i] is None]
    if missing:
        try:
            portraits = _match_unreadable(image, frames, missing, titles, compact)
        except (OSError, EOFError, ValueError, KeyError, BadZipFile, cv2.error):
            portraits = {}
        # A fallback cannot invalidate a confirmed title on a different card.
        reserved = set(hits)
        for i, hero in portraits.items():
            if hero not in reserved:
                hits[i] = hero
    return tuple(cid if cid and hits.count(cid)==1 else None for cid in hits)


def identify_offer(image, frames, choices, directory, compact=False):
    art = tuple(_art(image,frame) if frame else None for frame in frames)
    matched = list(identify_cards(art, choices, directory, partial=True))
    unrecognized = [i for i, frame in enumerate(frames) if frame and matched[i] is None]
    if len(frames) > len(choices) and all(hero in matched for hero in choices):
        # No remaining ID can label an extra slot, even if its title is clear.
        return tuple(matched)
    if compact and unrecognized:
        # Only retry still-visible low-resolution portraits. Retain the same
        # vote margin and never infer the last hero by eliminating the others.
        retry = tuple(_restore_detail(art[i]) for i in unrecognized)
        recovered = identify_cards(retry, choices, directory, partial=True)
        for i, hero in zip(unrecognized, recovered, strict=True):
            if hero and hero not in matched:
                matched[i] = hero
        unrecognized = [i for i in unrecognized if matched[i] is None]
    if not unrecognized or all(hero in matched for hero in choices):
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

    text_hits = []
    for i in unrecognized:
        try:
            text_hits.append((i,_read_card_title(image,frames[i],names,compact)))
        except (ImportError, OSError, RuntimeError, ValueError):
            # A single failed title must not discard other exact matches.
            continue
    for i, hero in text_hits:
        if hero and hero not in matched and sum(key==hero for _,key in text_hits)==1:
            matched[i] = hero
    return tuple(matched)


def render_readings(frames, choices):
    """Set one line of type directly below each native hero name."""
    places = [(x + round(w*.085), y + round(h*.88), x + round(w*.915), y + round(h*.98))
              for x, y, w, h in frames]
    left, top = min(rect[0] for rect in places), min(rect[1] for rect in places)
    extent = [0, 0, max(rect[2] for rect in places)-left, max(rect[3] for rect in places)-top]
    runs = []
    for bounds, hero, frame in zip(places, choices, frames, strict=True):
        unit = frame[2]/CARD_WIDTH
        value_face = font(max(9,round(20*unit)),bold=True)
        rank_face = font(max(9,round(30*unit)),bold=True)
        total_face = font(max(9,round(14*unit)),bold=True)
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
        if len(labels) == 4 and sum(face.getlength(value)+round(gap*unit)
                                    for value,face,_,gap in labels)+2*stroke > right-x:
            labels.pop()  # Keep the actual win rate and rank on compact cards.
        ink_bounds = [face.getbbox(value, anchor='ls', stroke_width=stroke)
                      for value,face,_,_ in labels]
        ink_top = min(bounds[1] for bounds in ink_bounds)
        ink_bottom = max(bounds[3] for bounds in ink_bounds)
        baseline = round((y + bottom - ink_top - ink_bottom) / 2)
        advances = [face.getlength(value) + round(gap*unit) for value,face,_,gap in labels]
        cursor = (x + right - sum(advances))/2
        for (value,face,color,gap), advance, ink in zip(labels,advances,ink_bounds,strict=True):
            # At the minimum font size a three-digit rank may reach past
            # the nominal inset. Extend only the transparent surface. Never
            # move or rescale the text, and stay inside the native card.
            start = round(cursor+gap*unit)
            fx,fy,fw,fh = frame
            extent[0] = min(extent[0], max(fx-left, start+ink[0]))
            extent[1] = min(extent[1], max(fy-top, baseline+ink[1]))
            extent[2] = max(extent[2], min(fx+fw-left, start+ink[2]))
            extent[3] = max(extent[3], min(fy+fh-top, baseline+ink[3]))
            runs.append((start,baseline,value,face,color,stroke))
            cursor += advance
    dx, dy, right, bottom = extent
    image = Image.new('RGBA', (right-dx,bottom-dy))
    draw = ImageDraw.Draw(image)
    for start, baseline, value, face, color, stroke in runs:
        draw.text((start-dx, baseline-dy), value, font=face, fill=color, anchor='ls',
                  stroke_width=stroke, stroke_fill=(14, 15, 23, 220))
    return image, (left+dx, top+dy)


class InitialDraftCards:
    """Identify changed artwork off the overlay thread, and cache confirmed art."""

    def __init__(self, log=None):
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='initial-pick')
        self.future = None
        self.future_offer = None
        self.log = log
        self._focused = self._scan_start = None
        self._reported = set()
        self.reset()

    def _trace(self, stage, detail='', *, once=True):
        if not self.log or (once and stage in self._reported):
            return
        self._reported.add(stage)
        elapsed = (f' 扫描后={round((monotonic()-self._scan_start)*1000)}ms'
                   if self._scan_start is not None else '')
        self.log(f'初选卡 {stage} 时间={time():.3f}{elapsed}{detail}')

    def note_focus(self, focused):
        # Keep this edge detector across resets. A background preview can
        # call reset on every tick until focus returns.
        if focused != self._focused:
            self._focused = focused
            self._trace('前台' if focused else '失焦', once=False)

    def note_presented(self, attached):
        # Only record the first failure and first successful upload per batch.
        self._trace('提交成功' if attached else '提交未成功')

    def reset(self):
        if self._scan_start is not None:
            self._trace('重置')
        self._scan_start = None
        self._reported.clear()
        self._clear_readings()

    def _clear_readings(self):
        # A failed grab must revoke readings immediately. Keep the diagnostics
        # for this batch so repeated failures do not produce a log per frame.
        self.scope = self.scene = self.painted = None
        self.offer = object()
        self.heroes = ()
        self.last_counts = None
        self.started_at = self.frames_at = None
        self.next_probe = self.next_identify = 0.
        self.early_read_used = self.early_read_pending = False
        self.missed_frames = 0

    def _missed_scene(self, now, *, allow_hover):
        self.missed_frames += 1
        if allow_hover and self.missed_frames == 1:
            return False
        self._clear_readings()
        self.next_probe = now + .14
        return True

    def close(self):
        self.worker.shutdown(wait=False, cancel_futures=True)

    def find(self, target, choices, capture, *, now=None, read_titles=False, release_capture=None):
        now = monotonic() if now is None else now
        read_titles = read_titles and not choices
        if not read_titles and len(choices) not in (2, 3):
            if self._scan_start is None:
                self._scan_start = monotonic()
            self._trace('等待候选信息')
            self._clear_readings()
            return None
        scope = (target, tuple(sorted(choices)))
        if scope != self.scope:
            if self.scope is not None:
                self.reset()
            if self._scan_start is None:
                self._scan_start = monotonic()
            self.scope = scope
            self.started_at = now
            self._trace('开始扫描', ' 方式=' + ('标题' if read_titles else '原画'))
        if self.future and self.future.done():
            try:
                if self.offer is self.future_offer:
                    incoming = self.future.result()
                    matched_any = any(incoming)
                    self._trace('收到识别结果' if matched_any else '识别未命中',
                                f' 提交后={round((monotonic()-self._submitted_at)*1000)}ms')
                    if read_titles and not self.early_read_used and not all(incoming):
                        # The initial animation can expose a bevel before the title.
                        # Use the next scheduled fresh crop once. Do not poll
                        # faster or replace the normal retry cadence on later misses.
                        self.early_read_used = self.early_read_pending = True
                    if matched_any:
                        previous = self.heroes or (None,)*len(incoming)
                        known = set(incoming)-{None}
                        self.heroes = tuple(new or (old if old not in known else None)
                                            for old,new in zip(previous,incoming,strict=True))
                        self.painted = None
                        if read_titles:
                            # The title worker may have finished after the offer closed.
                            self.next_probe = now
            except (ValueError, RuntimeError, cv2.error):
                self._trace('识别失败')
            finally:
                self.future = None
        if now >= self.next_probe:
            self.next_probe = now + .14
            box = capture_box(target[1])
            image = None
            try:
                shot = capture().grab(box) if box else None
                if shot is not None:
                    # Decode MSS BGRX directly. A short buffer during display
                    # reconfiguration is just as unusable as a failed grab.
                    raw = getattr(shot, 'raw', None)
                    if isinstance(raw, (bytes, bytearray, memoryview)):
                        image = Image.frombytes('RGB', shot.size, raw, 'raw', 'BGRX')
                    else:
                        image = Image.frombytes('RGB', shot.size, shot.rgb)
                    # Do not stretch a stale image across a changed display.
                    if isinstance(shot.size, tuple) and shot.size != (box['width'], box['height']):
                        raise ValueError('initial card capture size changed')
                    expected = round(CAPTURE_WIDTH*((target[1][3]-target[1][1])/REFERENCE_HEIGHT))
                    if box['width'] < expected:
                        # Restore the missing margins in memory, never sample
                        # outside the client. Use the virtual origin on output.
                        extra = expected - box['width']
                        offset = (extra+1)//2
                        image = ImageOps.expand(image, border=(offset, 0, extra-offset, 0))
                        box = dict(box, width=expected, left=box['left']-offset)
                    if image.size != (CAPTURE_WIDTH, CAPTURE_HEIGHT):
                        image = image.resize((CAPTURE_WIDTH, CAPTURE_HEIGHT), Image.Resampling.BILINEAR)
            except (ScreenShotError, OSError, RuntimeError, ValueError, MemoryError):
                if release_capture is not None:
                    try:
                        release_capture()
                    except (ScreenShotError, OSError, RuntimeError):
                        pass  # The owner already detached the stale handle.
                self._trace('截图失效')
                self._missed_scene(now, allow_hover=False)
                return None
            if image is None:
                self._trace('未取得画面')
                if self._missed_scene(now, allow_hover=not read_titles):
                    return None
            else:
                if read_titles:
                    # Two distinct positions on the three-card grid are
                    # enough to read those two titles. A covered third slot
                    # stays blank. One isolated bevel never opens this path.
                    triple = locate_cards(image, 3, partial=True)
                    frames = triple if sum(map(bool, triple)) >= 2 else locate_cards(image, 2)
                    if not frames or (self.scene and len(self.scene[0])!=len(frames)):
                        self._trace('卡框丢失' if self.scene else '等待稳定卡框')
                        self.scene = self.painted = None
                        self.heroes = ()
                        self.offer = object()
                        self.frames_at = self.last_counts = None
                        self.next_identify = 0.
                        self.early_read_used = self.early_read_pending = False
                        return None
                else:
                    count = len(self.scene[0]) if self.scene else len(choices)
                    frames = locate_cards(image, count, partial=True)
                    if not self.scene and frames and not any(frames):
                        # An incomplete subset can be a valid pair on a
                        # three-slot screen. Confirm two other bevels on this
                        # same shot. Only the reported IDs can earn labels.
                        alternate = locate_cards(image, 5-count, partial=True)
                        if sum(map(bool, alternate)) >= 2:
                            frames = alternate
                    if not any(frames):
                        self._trace('等待稳定卡框')
                        if self._missed_scene(now, allow_hover=True):
                            return None
                    else:
                        self.missed_frames = 0
                # Hover can change the geometry or obscure a bevel mid-transition.
                # The already verified per-offer order and last frame survive a missed probe.
                stable_frames = frames
                if frames and self.scene and box == self.scene[1]:
                    stable_frames = tuple(
                        None if read_titles and new is None else
                        old if new is None or (old and all(
                            abs(a-b) <= tolerance
                            for a,b,tolerance in zip(old,new,BEVEL_TOLERANCE,strict=True)
                        )) else new
                        for old,new in zip(self.scene[0],frames,strict=True)
                    )
                if any(stable_frames) and self.scene != (stable_frames,box):
                    self.scene, self.painted = (stable_frames,box), None
                    if self.frames_at is None:
                        self.frames_at = now
                if read_titles and self.heroes and not all(frames):
                    # Do not show, infer or repeatedly OCR an obscured slot.
                    # A returning slot must earn a fresh identification.
                    self.heroes = tuple(hero if frame else None
                                        for hero, frame in zip(self.heroes,frames,strict=True))
                pending_slots = any(frame and (not self.heroes or self.heroes[i] is None)
                                    for i, frame in enumerate(frames))
                # A visible extra slot has no authorized candidate left.
                # Retry only when new IDs arrive or a known slot is unresolved.
                if (pending_slots and not self.future
                        and (not choices or not all(hero in self.heroes for hero in choices))
                        and (self.early_read_pending or now >= self.next_identify)):
                    if now >= self.next_identify:
                        self.next_identify = now + .55
                    self.early_read_pending = False
                    self.future_offer = self.offer
                    self._submitted_at = monotonic()
                    compact = box['width'] < CAPTURE_WIDTH*.6
                    if read_titles:
                        self.future = self.worker.submit(identify_visible_titles, image, frames, compact)
                    else:
                        self.future = self.worker.submit(identify_offer, image, frames, choices,
                                                         asset_root()/'splash', compact)
                    self._trace('等待标题识别' if read_titles else '等待原画匹配')
        counts = (sum(frame is not None for frame in self.scene[0]) if self.scene else 0,
                  sum(hero is not None for hero in self.heroes))
        if self.log and counts != self.last_counts and any(counts):
            count = len(self.scene[0]) if self.scene else len(choices)
            timing = (f'，等待卡框 {round((self.frames_at-self.started_at)*1000)}ms'
                      f'，定位后 {round((now-self.frames_at)*1000)}ms' if self.frames_at is not None else '')
            self.log(f'初选卡定位 {counts[0]}/{count}，英雄对位 {counts[1]}/{count}{timing} 时间={time():.3f}')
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
