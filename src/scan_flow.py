"""Small ROIs only. Stable pages avoid OCR; rerolls bypass the slow recheck."""
from functools import lru_cache
from uuid import uuid4
import cv2
import numpy as np
from PIL import Image,ImageChops
import choice_layout
from overlay_policy import ChoiceOfferVisit


def intersects(a,b):
    return a[0]<b[2] and b[0]<a[2] and a[1]<b[3] and b[1]<a[3]


@lru_cache(maxsize=1)
def _switch_button_detector():
    from button import ButtonDetector
    return ButtonDetector()


def _changed_count_visible(capture, rect, frames, button_open=None):
    if button_open is False:
        return False
    if not any(choice_layout._visible_reroll(capture, rect, frame) for frame in frames):
        return False
    # The three- and four-slot rerolls occupy disjoint positions. Require their
    # native glyph and the open-page blue button when the previous light hides rails.
    return button_open if button_open is not None else _open_button_visible(capture, rect)


def _open_button_visible(capture, rect):
    from button import button_probe
    l,t,r,b = rect
    box, samples = button_probe(r-l,b-t,l,t)
    return _switch_button_detector().similarity_bgra(capture.grab(box), samples) >= .86


def page_frames(capture,rect,preferred=3,occlusions=(),active_count=None, *,
                tail_occlusions=(), button_visible=None, button_score=None):
    # Reuse this tick's opener instead of sampling it again across a fold.
    # The tail check uses rounded .87, retained geometry uses unrounded .86.
    button_open = button_visible if button_score is None else bool(button_score >= .86)
    w,h=rect[2]-rect[0],rect[3]-rect[1]
    counts=sorted(choice_layout.SUPPORTED_COUNTS,key=lambda n:n!=preferred)
    candidates = {}
    for count in counts:
        frames=choice_layout.viewport_frames(w,h,count)
        if frames[0][0]>=0 and frames[-1][0]+frames[-1][2]<=w:
            candidates[count] = frames
    if tail_occlusions:
        # The old recommendation frame can itself look like a native rail
        # after the hand changes. Before using any rail covered by a tail,
        # compare the independent native reroll glyphs at both layouts.
        # Require two matching glyphs and more evidence than the old layout.
        if active_count in candidates and (button_visible if button_visible is not None
                                           else _open_button_visible(capture, rect)):
            if callable(getattr(capture, 'grab', None)):
                # Test both layouts on the very same frame. Their seven
                # reroll buttons occupy a single narrow horizontal strip.
                boxes = [choice_layout.reroll_box(rect, f)
                         for group in candidates.values() for f in group]
                capture = choice_layout.ProbeStrip(capture, boxes)
                current = sum(choice_layout._visible_reroll(capture,rect,frame)
                              for frame in candidates[active_count])
                for count,frames in candidates.items():
                    if count == active_count:
                        continue
                    changed = sum(choice_layout._visible_reroll(capture,rect,frame)
                                  for frame in frames)
                    if changed >= 2 and changed > current:
                        return frames
            # Keep regular UI, hover and bright entry windows excluded.
            for frames in candidates.values():
                if choice_layout.still_visible(capture,rect,{'frames':frames},occlusions):
                    return frames
        occlusions = (*occlusions,*tail_occlusions)
    for count,frames in candidates.items():
        if choice_layout.still_visible(capture,rect,{'frames':frames},occlusions,retain=count==active_count):
            return frames
        if (occlusions and active_count in candidates and count != active_count
                and _changed_count_visible(capture,rect,frames,button_open)):
            return frames
    if active_count in candidates and occlusions:
        # A light window can hide both the rails and the small reroll buttons.
        # Only retain known geometry after checking the other possible card count.
        frames = candidates[active_count]
        l,t,_,_ = rect
        if any(intersects((l+x,t+y,l+x+width,t+y+height), window)
               for x,y,width,height in frames for window in occlusions):
            if (button_open if button_open is not None else _open_button_visible(capture, rect)):
                return frames
    return []


def page_visible(capture,rect):
    return bool(page_frames(capture,rect))


def title_region(frame, band_height, *, left=0, top=0):
    x, _, width, _ = frame
    return (left+round(x+width*.12), top+round(band_height*.18),
            left+round(x+width*.88), top+round(band_height*.91))


class ChoiceObservation:
    """Publish current card identities, on changes and while titles stay visible."""

    def __init__(self):
        self.offer_id = self.last = self.kind = None
        self.sent_at = 0.
        self.appeared_at = None
        self.confirm_initial = False
        self.confirm_change = False
        self.changed_slot = None
        self.same_frame_recheck = None
        self.last_change_at = None
        self.rechecked_at = self.followup_gap = None
        self.known = []
        self.missing_since = []

    def temporarily_unreadable(self, now):
        """Revoke visible names without treating a covered owner as a closed offer."""
        if self.offer_id is None:
            return None
        return self.emit(now, (None,)*len(self.last), self.kind)

    def emit(self, now, names=None, kind=None):
        if names is None:
            if self.offer_id is None:
                return None
            notice = self._event(now, 'NONE', (None,)*len(self.last), self.kind)
            self.offer_id = self.last = self.kind = None
            return notice
        names = tuple(names)
        if self.offer_id is None or len(names)!=len(self.last) or kind!=self.kind:
            self.offer_id = uuid4().hex
            self.appeared_at = now
            self.confirm_initial = kind != 'stat_shard'
            self.confirm_change = False
            self.changed_slot = None
            self.same_frame_recheck = None
            self.last_change_at = None
            self.rechecked_at = self.followup_gap = None
            self.known = list(names)
            self.missing_since = [None]*len(names)
        else:
            if names == self.last:
                # Forward one already captured title check. No new grab, OCR
                # or stats lookup. Preserve the original heartbeat deadline
                # for multi-slot changes that need the longer debounce.
                interval, since = 1., self.sent_at
                if all(names):
                    if self.confirm_initial:
                        interval = ChoiceOfferVisit.FIRST_HAND_SECONDS
                    elif self.confirm_change:
                        interval = ChoiceOfferVisit.SINGLE_REROLL_SECONDS
                        since = self.last_change_at
                if now-since + 1e-6 < interval:
                    return None
                if all(names):
                    extra = self.confirm_change and not self.confirm_initial
                    self.confirm_initial = self.confirm_change = False
                    if extra and now-self.sent_at < 1.:
                        self.rechecked_at = now
                        return self._event(now, 'OPEN', names, kind)
            else:
                # The glyph check may revoke a title just before OCR verifies
                # it on the same capture. Still publish the gap. Only resume
                # the original one-shot check for the exact same new hand.
                resume, self.same_frame_recheck = self.same_frame_recheck, None
                if (self.confirm_change and names.count(None) == 1
                        and names[self.changed_slot] is None
                        and all(a is None or a == b for a,b in zip(names, self.last))):
                    self.same_frame_recheck = now, self.last
                self.confirm_change = (resume == (now, names) and
                                       now-self.last_change_at < ChoiceOfferVisit.SINGLE_REROLL_SECONDS)
            # The last isolated reroll already had two full reads. A *new*
            # gap on another slot can start the same one-shot path without
            # waiting for the rolling-refresh debounce. Never infer a card
            # from elapsed time, an obscured neighbour or a same-frame gap.
            gap, self.followup_gap = self.followup_gap, None
            if (self.rechecked_at is not None and now > self.rechecked_at
                    and self.sent_at != float('-inf') and names.count(None) == 1
                    and names[self.changed_slot] is not None
                    and all(a is None or a == b for a,b in zip(names, self.last))):
                self.followup_gap = now
            self.rechecked_at = None
            changed = []
            for i, name in enumerate(names):
                if name is None:
                    if self.known[i] is not None and self.missing_since[i] is None:
                        self.missing_since[i] = now
                else:
                    if self.known[i] is not None and name != self.known[i]:
                        changed.append(self.missing_since[i] if self.missing_since[i] is not None else now)
                    self.known[i], self.missing_since[i] = name, None
            if changed:
                self.appeared_at = max(self.appeared_at, min(changed))
                # observe_titles revokes a replaced glyph before the new OCR
                # result (sometimes within the same capture). Require exactly
                # that one gap, unchanged neighbours and no ongoing burst.
                self.confirm_change = (
                    kind != 'stat_shard' and len(changed) == 1 and all(names)
                    and self.last.count(None) == 1
                    and all(a is None or a == b for a, b in zip(self.last, names))
                    and (self.last_change_at is None
                         or now-self.last_change_at >= ChoiceOfferVisit.STABLE_SECONDS
                         or (gap is not None and self.sent_at == gap < now)))
                if self.confirm_change:
                    self.changed_slot = self.last.index(None)
                self.last_change_at = now
        self.last, self.kind, self.sent_at = names, kind, now
        return self._event(now, 'OPEN', names, kind)

    def _event(self, now, state, names, kind):
        captured_at = round(now, 3)
        return {'event':'choice_observation', 'state':state, 'offerId':self.offer_id,
                'slotCount':len(names), 'visible_slots':[[name] if name else [] for name in names],
                'choiceKind':kind, 't':captured_at, 'captured_at':captured_at,
                'appearanceAt':round(self.appeared_at, 3)}


class NameSchedule:
    def __init__(self):self.clear()
    def clear(self):
        self.pixels=None;self.next=0.;self.complete=False;self.attempts=0;self.key=None;self.streak=0
        self.verified_titles={}
        self.captured_titles={}
        self.known_names={}
        self.visible_names=[]
        self.covered = frozenset()

    def observe_titles(self, band, frames, offset=0, covered=()):
        """Report only verified title shapes currently visible in this capture."""
        self.captured_titles = {}
        previous_names = self.visible_names
        revealed = self.covered.difference(covered)
        self.covered = frozenset(covered)
        self.visible_names = [None]*len(frames)
        replaced = []
        for index, frame in enumerate(frames):
            if index in covered:
                continue
            patch = band.crop(title_region(frame, band.height, left=-offset)).convert('L')
            ink = _title_ink(patch)
            if ink is None:
                continue
            self.captured_titles[index] = ink
            previous = self.verified_titles.get(index)
            if previous is not None:
                difference = _title_difference(previous, ink)
                if difference <= .06:
                    self.visible_names[index] = self.known_names.get(index)
                elif difference > .19:
                    replaced.append(index)
                    del self.verified_titles[index]
                    self.known_names.pop(index, None)
        uncertain = any(previous and not new and index in self.captured_titles
                        for index, (previous, new) in enumerate(zip(previous_names, self.visible_names)))
        # A previously covered title can be new even if the downscaled
        # fingerprint barely changes. Never wait out a masked audit on reveal.
        if replaced or uncertain or any(i < len(frames) and not self.visible_names[i] for i in revealed):
            self.next=0.
            self.complete=False
            self.attempts=0
            self.key=None
            self.streak=0
        return replaced

    def visible_verified(self):
        return bool(self.visible_names) and all(name or i in self.covered
                                               for i, name in enumerate(self.visible_names))

    def still_current(self, band, frames, offset, covered):
        """Compare a finished OCR job with titles captured immediately before publication."""
        for index, frame in enumerate(frames):
            before = self.captured_titles.get(index)
            after = None
            if index not in covered:
                patch = band.crop(title_region(frame, band.height, left=-offset)).convert('L')
                after = _title_ink(patch)
            if (before is None) != (after is None):
                return False
            if before is not None and _title_difference(before, after) > .06:
                return False
        return True

    def due(self,band,now):
        # The animated bevel and the map also cross this horizontal band. When
        # every title still matches its verified glyphs, those pixels carry no
        # new identity. Keep the scheduled audit and the immediate reroll path.
        if self.complete and self.visible_names and all(self.visible_names):
            return now >= self.next
        pixels=band.convert('L').resize((192,12),Image.Resampling.BILINEAR)
        changed=self.pixels is None
        if self.pixels is not None:
            diff=ImageChops.difference(pixels,self.pixels)
            hist=diff.histogram();changed=sum(hist[18:])>192*12*.004
        if changed:
            self.attempts=0;self.complete=False
        if changed or now>=self.next:
            self.pixels=pixels
            return True
        return False
    def recognized(self,now,complete,duration,key=None,exact=False,*,verified_slots=()):
        self.streak=self.streak+1 if key==self.key else 1;self.key=key
        self.complete=complete and (exact or self.streak>=2);self.attempts+=1
        interval=2.0 if self.complete else (.2 if self.attempts<=3 else .75)
        # Keep the complete-page cooldown. For an outstanding verification vote,
        # the OCR work already counts toward the retry interval.
        self.next = now + (max(interval, duration*1.2) if self.complete else max(0., interval-duration, duration*.2))
        verified=set(verified_slots)
        if key and (exact or self.streak>=2):
            verified.update(i for i, names in enumerate(key) if len(names)==1)
        for index in verified:
            if index in self.captured_titles and key and len(key[index]) == 1:
                self.verified_titles[index] = self.captured_titles[index]
                self.known_names[index] = key[index][0]
                self.visible_names[index] = key[index][0]
        if self.covered and self.visible_verified():
            # A masked slot cannot become readable until the next shape
            # check. Audit its verified neighbours at the normal full rate.
            self.next = now + max(2., duration*1.2)

    def forget_identities(self):
        self.verified_titles.clear()
        self.known_names.clear()
        self.visible_names = [None]*len(self.visible_names)
        self.key, self.streak = None, 0


def _energy(glyph):
    return sum(value*count for value, count in enumerate(glyph.histogram()))


@lru_cache(maxsize=8)
def _title_kernel(height):
    diameter = max(3, round(height / 3) // 2 * 2 + 1)
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (diameter, diameter))


@lru_cache(maxsize=64)
def _title_levels(floor, light):
    # Cache only the grayscale transfer curve, never a title or its pixels.
    return bytes(max(0, min(255, round(255*(value-floor)/(light-floor)))) for value in range(256))


def _title_ink(patch):
    # Remove broad changes in illumination while retaining the title strokes.
    ink = cv2.morphologyEx(np.asarray(patch), cv2.MORPH_TOPHAT, _title_kernel(patch.height))
    patch = Image.fromarray(ink)
    hist = patch.histogram()
    pixels = patch.width*patch.height
    dark = patch.getextrema()[0]
    top_pixels = 0
    for light in range(255, -1, -1):
        top_pixels += hist[light]
        if top_pixels >= pixels*.01:
            break
    if light < 125 or light-dark < 85:
        return None
    # Normalize the visible glyphs to ignore tint and antialiasing changes
    # from the game highlighting a card on hover.
    floor = dark+round((light-dark)*.10)
    scaled = cv2.LUT(ink, np.frombuffer(_title_levels(floor, light), dtype=np.uint8))
    energy = int(cv2.sumElems(scaled)[0])
    return (Image.fromarray(scaled), energy) if 18*255 <= energy <= pixels*255*.4 else None


def _title_difference(previous, current):
    before, old_count = previous
    after, new_count = current
    total = old_count+new_count
    def distance(aligned):
        delta = ImageChops.difference(before, aligned)
        global_difference = _energy(delta)/total
        if global_difference == 0 or global_difference > .19:
            return global_difference
        # One changed character can occupy less than 6% of a long title.
        # Overlapping character-sized intervals retain local evidence while
        # ignoring nearly empty margins and small antialiasing differences.
        bins = max(2, round(before.width / max(4, before.height*.30)))
        def column_ink(image):
            return image.resize((bins, 1), Image.Resampling.BOX).tobytes()
        old, new, diff = (column_ink(image) for image in (before, aligned, delta))
        score = global_difference
        for i in range(1,bins):
            ink = old[i-1]+old[i]+new[i-1]+new[i]
            if ink >= 64:
                score = max(score, (diff[i-1]+diff[i])/(2*ink))
        return score
    difference = distance(after)
    if difference <= .06:
        return difference
    # Tiny shifts from a card's hover animation do not change its identity.
    for dx, dy in ((-1,0), (1,0), (0,-1), (0,1), (-1,-1), (-1,1), (1,-1), (1,1)):
        difference = min(difference, distance(ImageChops.offset(after, dx, dy)))
        if difference <= .06:
            break
    return difference
