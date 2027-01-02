"""Display arbitration, independent of game input and native windows."""
import json
import os


def panel_scale(mon, rect=None, kind='game', height=342, design_width=430, view=None):
    if kind=='client' and rect:
        # A 720-high client uses a 360-wide dock, matching the native assistant.
        return max(.35,min((rect[3]-rect[1])/720,mon['height']/720))
    width = rect[2]-rect[0] if rect else mon['width']
    available = width*.195 if kind == 'game' else mon['width'] * .22
    if view=='loading' and kind=='game':available=width*.115
    # A side-mounted client sheet uses free desktop height; sizing to the small
    # client window made a two-column guide unreadable on a 4K desktop.
    canvas_height=min(mon['height'],rect[3]-rect[1]) if rect and kind=='game' else mon['height']
    if kind=='client' and rect:
        side=max(rect[0]-mon['left'],mon['left']+mon['width']-rect[2])-12
        if side>=design_width*.5:available=min(available,side)
    vertical = canvas_height * (.72 if height>=700 else .78)
    return max(.5, min(mon['height']/1080, available/design_width, vertical/height))


def draft_rail_layout(mon, rect, scale, folded=False):
    """Fit the complete dock outside the client or use noninteractive ranks."""
    l,t,r,b = rect
    top,left = mon['top'],mon['left']
    # Use the renderer's true limits, especially for narrow clients.
    scale = max(.45, min(4.,scale))
    width,height = round(360*scale),round(720*scale)
    if width<=l-left<=mon['width'] and height<=mon['height']:
        dy = max(top,min(t,top+mon['height']-height))-t
        if folded:
            return 'tab',(-round(88*scale),dy),scale
        return 'left',(-width,dy),scale
    return 'ranks',None,scale


def panel_position(mon, rect, kind, width, height, view=None):
    left, top = mon['left'], mon['top']
    right, bottom = left+mon['width'], top+mon['height']
    l,t,r,b = rect or (left,top,right,bottom)
    gap = max(8, round((r-l)*.014))
    if kind == 'client' and l-left >= width:
        x = l-width
    elif kind == 'client' and right-r >= width:
        x = r
    elif kind=='game' and view=='loading':
        x=l+max(8,round((r-l)*.006))
    else:
        x = r-width-gap
    y = t+round((b-t)*(.04 if height>(b-t)*.6 else .088)) if kind == 'game' else t
    if kind=='game' and view=='loading':y=t+round((b-t)*.15)
    return (max(left+8, min(x, right-width-8)),
            max(top+8, min(y, bottom-height-8)))


class JsonTail:
    """Tail complete JSONL records; retain partial writes until completed."""
    def __init__(self, path, *, from_start=False):
        self.path = path
        self.pos = 0
        self._file = self._seen = None
        self._suffix = b''
        if not from_start:
            try:
                stat = os.stat(path)
            except OSError:
                return
            self._file = stat.st_dev, stat.st_ino
            self.pos = stat.st_size
            self._seen = self._file, self.pos, stat.st_mtime_ns

    def snapshot(self, *, latest=False):
        """Recover a bounded suffix, without consuming concurrent appends."""
        if not self.pos:
            return []
        # Include one preceding byte to distinguish a boundary from the
        # middle of a line, including a cut through a UTF-8 character.
        start = max(0, self.pos - 262144 - 1)
        try:
            with open(self.path, 'rb') as stream:
                stat = os.fstat(stream.fileno())
                if (stat.st_dev, stat.st_ino) != self._file or stat.st_size < self.pos:
                    return []
                stream.seek(start)
                block = stream.read(self.pos - start)
        except OSError:
            return []
        if len(block) != self.pos - start:
            return []
        end = block.rfind(b'\n') + 1
        if end or not start:
            self.pos = start + end
            self._suffix = block[max(0, end-64):end]
        if end != len(block):
            # A close or a different mode may be in flight. Leave the partial
            # line for read() instead of reviving earlier display authority.
            return []
        rows = []
        lines = block.split(b'\n')
        for line in reversed(lines[1 if start else 0:-1]):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except (ValueError, UnicodeError, RecursionError):
                break  # Corruption is a boundary, not permission to go further back.
            if not isinstance(row, dict):
                break
            rows.append(row)
            if latest:
                break
        rows.reverse()
        return rows

    def read(self, *, limit=None):
        records = []
        try:
            stat = os.stat(self.path)
            stamp = (stat.st_dev, stat.st_ino), stat.st_size, stat.st_mtime_ns
            if stamp == self._seen:
                return records
            with open(self.path, 'rb') as stream:
                stat = os.fstat(stream.fileno())
                identity = stat.st_dev, stat.st_ino
                # A replacement can already be larger than the old file.
                # Check a short suffix for truncation and regrowth in place.
                restart = identity != self._file or stat.st_size < self.pos
                if not restart:
                    stream.seek(self.pos - len(self._suffix))
                    restart = stream.read(len(self._suffix)) != self._suffix
                if restart:
                    self.pos = 0
                    self._suffix = b''
                    stream.seek(0)
                self._file = identity
                self._seen = None
                while True:
                    line = stream.readline()
                    if not line or not line.endswith(b'\n'):
                        self._seen = identity, stat.st_size, stat.st_mtime_ns
                        break
                    self.pos = stream.tell()
                    self._suffix = line[-64:]
                    try:
                        value = json.loads(line)
                        if isinstance(value, dict): records.append(value)
                    except (ValueError, UnicodeError, RecursionError):
                        continue
                    if limit is not None and len(records) >= limit:
                        break
        except OSError:
            pass
        return records


class ChoiceOfferVisit:
    """Keep entry playback tied to confirmed cards, independent of visibility and OCR epochs."""
    # Both short paths need a second, independently captured full set of
    # titles. Keep the longer debounce for rolling refreshes and ambiguity.
    FIRST_HAND_SECONDS = .12
    SINGLE_REROLL_SECONDS = .20
    STABLE_SECONDS = .9
    PARTIAL_GRACE = .6
    MAX_EVIDENCE_GAP = 3.
    # A closed panel can be re-detected at the next 1.5 s idle scan.
    # This window affects playback identity only, never visibility or advice.
    REOPEN_SECONDS = 3.

    def __init__(self, log=None):
        self.signature = None
        self.observation = None
        self.generation = 0
        self.closed_hand = None
        self.log = log
        self.evidence_floor = None
        self.interrupted_opening = None
        self.cancel_pending()

    def cancel_pending(self):
        self.first_read = None
        self.reroll_probe = None
        self.pending_signature = self.pending_observation = None
        self.pending_since = self.pending_last = self.pending_gap_at = None
        self.pending_blank_at = None

    def block_pending_until_new_observation(self, stamp):
        self.cancel_pending()
        self.interrupted_opening = None
        self.evidence_floor = stamp

    def note_observation(self, state, offer_id, slots, stamp):
        """Pause an unconfirmed candidate on brief OCR gaps; never infer evidence from time alone."""
        probe, self.reroll_probe = self.reroll_probe, None
        interrupted = self.interrupted_opening
        self._update_pending(state, offer_id, slots, stamp)
        # A slow footer or stats lookup may finish after the second capture.
        # Record the first read *after* revoking any contradictory candidate.
        if (state == 'OPEN' and offer_id and len(slots) in (3, 4)
                and all(len(slot) == 1 and slot[0] for slot in slots)
                and (self.evidence_floor is None or stamp > self.evidence_floor)):
            key = offer_id, tuple(tuple(slot) for slot in slots)
            if probe and probe[0] == stamp and probe[1][0] == key:
                # The same screenshot's final OCR verified the new hand.
                # Retain its *earlier* independent read, never count the
                # provisional gap as a capture or forgive a previous gap.
                self.first_read, self.interrupted_opening = probe[1:]
            if (self.first_read is None or self.first_read[0] != key
                    or stamp-self.first_read[1] > self.MAX_EVIDENCE_GAP):
                self.first_read = key, stamp
        else:
            if (state == 'OPEN' and self.first_read and self.observation
                    and offer_id == self.observation[0] == self.first_read[0][0]
                    and len(slots) == len(self.observation[1]) == len(self.first_read[0][1])
                    and sum(not slot for slot in slots) == 1
                    and all((tuple(slot) == new == old if slot else new != old)
                            for slot,new,old in zip(slots,self.first_read[0][1],self.observation[1]))):
                self.reroll_probe = stamp, self.first_read, interrupted
            self.first_read = None

    def _update_pending(self, state, offer_id, slots, stamp):
        if self.pending_signature is None:
            return
        if self.pending_blank_at is not None and stamp > self.pending_blank_at:
            self.cancel_pending()
            return
        if stamp-self.pending_last > self.MAX_EVIDENCE_GAP:
            self.cancel_pending()
            return
        expected_offer, expected_slots = self.pending_observation
        if (state != 'OPEN' or offer_id != expected_offer or len(slots) != len(expected_slots)
                or any(slot and tuple(slot) != expected for slot, expected in zip(slots, expected_slots))):
            self.cancel_pending()
            return
        if not all(slots):
            # The short first-hand delay is safe only on uninterrupted
            # reads. A recovered hand must meet the full stability window.
            self.interrupted_opening = self.pending_observation
            if not any(slots):
                # The detector can publish a provisional blank followed by a
                # complete read at the exact same capture timestamp. Wait for
                # that same-capture result without treating a true blank as
                # evidence; a later capture must restart the candidate.
                if self.pending_gap_at is None:
                    self.pending_gap_at = stamp
                self.pending_blank_at = stamp
                if stamp-self.pending_gap_at > self.PARTIAL_GRACE:
                    self.cancel_pending()
                return
            if sum(bool(slot) for slot in slots) != len(slots)-1:
                self.cancel_pending()
                return
            if self.pending_gap_at is None:
                self.pending_gap_at = stamp
            elif stamp-self.pending_gap_at > self.PARTIAL_GRACE:
                self.cancel_pending()
            return
        if self.pending_gap_at is not None:
            gap = max(0., stamp-self.pending_gap_at)
            if gap > self.PARTIAL_GRACE or (self.pending_blank_at is not None and stamp != self.pending_blank_at):
                self.cancel_pending()
                return
            self.pending_since += gap
            self.pending_gap_at = None
            self.pending_blank_at = None

    def retire(self, *, closed_at=None, kind=None):
        if closed_at is None:
            self.closed_hand = None
        elif self.signature is not None:
            self.closed_hand = (self.signature, closed_at, kind)
        self.signature = None
        self.observation = None
        self.cancel_pending()
        self.interrupted_opening = None

    def same_owner(self, target, hero):
        return self.signature is not None and self.signature[:2] == (target, hero)

    def _single_reroll(self, signature, current):
        if (not self.observation or not self.same_owner(*signature[:2])
                or self.observation[0] != current[0]
                or len(self.observation[1]) != len(current[1])):
            return False
        # The visible title and the resolved card must change in exactly the
        # same slot. A tier-only correction or a swap is not a single reroll.
        changed = [i for i, (a, b) in enumerate(zip(self.observation[1], current[1])) if a != b]
        if len(changed) != 1:
            return False
        return all((a[0] != b[0] if i == changed[0] else a == b)
                   for i, (a, b) in enumerate(zip(self.signature[2], signature[2])))

    def agrees_with_observation(self, offer_id, slots):
        if self.observation is None or not offer_id:
            return False
        accepted_offer, accepted_slots = self.observation
        return (offer_id == accepted_offer and len(slots) == len(accepted_slots)
                and all(not slot or tuple(slot) == accepted
                        for slot, accepted in zip(slots, accepted_slots)))

    def observe(self, target, hero, offer, rows, observed, *, evidence_time=None, evidence_complete=True):
        slots = offer.get('slots') or ()
        if (not target or hero is None or offer.get('heroId') != hero
                or offer.get('recognizing') or offer.get('choiceComplete') is False
                or len(slots) not in (3, 4) or len(slots) != len(rows) or len(slots) != len(observed)
                or any(len(slot) != 1 or tuple(slot) != tuple(actual)
                       for slot, actual in zip(slots, observed))):
            return None
        cards = []
        for row in rows:
            identifier = row.get('id')
            context = row.get('choiceContext') or {}
            tier = row.get('tier') or context.get('sourceRarity') or context.get('kind')
            if not identifier or not tier or tier == 'unknown':
                return None
            cards.append((identifier, tier))
        signature = (target, hero, tuple(cards))
        if signature != self.signature:
            # The compatibility path is for standalone callers without a
            # detector; the live overlay always supplies real OCR evidence.
            if evidence_time is not None:
                if self.evidence_floor is not None and evidence_time <= self.evidence_floor:
                    return None
                if not evidence_complete or self.pending_gap_at is not None:
                    return None
                current = (offer.get('offerId'), tuple(tuple(slot) for slot in observed))
                single = self._single_reroll(signature, current)
                if self.pending_signature != signature or self.pending_observation != current:
                    self.pending_signature, self.pending_observation = signature, current
                    self.pending_since = self.pending_last = evidence_time
                    self.pending_gap_at = None
                    if ((self.signature is None or single) and self.first_read is not None
                            and self.first_read[0] == current
                            and 0 < evidence_time-self.first_read[1] <= self.MAX_EVIDENCE_GAP):
                        self.pending_since = self.pending_last = self.first_read[1]
                if evidence_time <= self.pending_last:
                    return None
                self.pending_last = evidence_time
                minimum = self.STABLE_SECONDS
                if current != self.interrupted_opening:
                    if self.signature is None:
                        minimum = self.FIRST_HAND_SECONDS
                    elif single:
                        minimum = self.SINGLE_REROLL_SECONDS
                if evidence_time-self.pending_since + 1e-6 < minimum:
                    return None
            previous = self.signature
            # A new offer ID still needs fresh titles, statistics and a
            # full stable read. Only a short gap followed by the exact same
            # ordered cards may reuse the already consumed light/sound visit.
            closed, self.closed_hand = self.closed_hand, None
            resumed = (closed is not None and closed[0] == signature
                       and evidence_time is not None and self.pending_since is not None
                       and 0 <= self.pending_since - closed[1] <= self.REOPEN_SECONDS)
            if not resumed:
                self.generation += 1
            else:
                previous = closed[0]
                if self.log:
                    self.log(f'同组卡片重新展开：复用入场代次={self.generation}')
            self.signature = signature
            self.first_read = None
            if self.log:
                old = previous[2] if previous else ()
                changed = [i+1 for i in range(max(len(old),len(cards)))
                           if (old[i] if i < len(old) else None) != (cards[i] if i < len(cards) else None)]
                self.log(f'推荐牌组确认：代次={self.generation} 时间={evidence_time} 旧={old} 新={tuple(cards)} 变化槽位={changed}')
            self.cancel_pending()
        self.observation = offer.get('offerId'), tuple(tuple(slot) for slot in slots)
        return self.generation


class _SameRim:
    """One provisional display only. Never advance the accepted hand or start a clip."""
    def __init__(self):
        self.key = self.gap = self.ready = None

    def observe(self, event):
        if not self.key:
            return
        t, slots = event['t'], event.get('visible_slots') or ()
        if (event['state'] != 'OPEN' or len(slots) != self.key[7]
                or event.get('offerId') != self.key[3] or event.get('choiceKind') != self.key[6]
                or (event.get('liveSession'), event.get('liveRecovery')) != self.key[:2]
                or not 0 < t-self.at <= 1.25):
            self.key = None
            return
        names = tuple(s[0] if len(s) == 1 else None for s in slots)
        self.at = t
        if self.gap is None and names == self.names:
            return
        if self.ready is not None and self.ready[1] not in self.used:
            self.key = None
            return
        if self.gap is None and names.count(None) == 1 and sum(map(len, slots)) == len(slots)-1:
            i = names.index(None)
            if (i != self.item[0] and i not in self.used and
                    all(a == b for j,(a,b) in enumerate(zip(names,self.names)) if j != i)):
                self.gap, self.ready = (t, i), None
                return
        if self.gap is not None and all(names):
            start,i = self.gap
            if (.12 <= t-start <= .6 and len(set(names)) == len(names)
                    and all((a != b) == (j == i) for j,(a,b) in enumerate(zip(names,self.names)))):
                self.ready, self.gap = (t, i, names), None
                return
        self.key = None

    def admit(self, policy, glow, key, offer, rows, choices, visit, now):
        if not self.key and visit is None:
            return False
        admitted = policy.recommendation_visit
        if (visit is not None and self.key and self.key == key and self.ready is None
                and self.gap is None and self.at == policy.window_at and choices == (self.item,)):
            return False
        if (not key or key[-1] != 'full' or key[6] == 'stat_shard' or not key[0] or key[1] is None
                or not key[4] or not key[5] or key != glow.offer_key or not policy.choice_evidence_complete
                or not policy.matches_hand(offer) or offer.get('heroId') != key[5]
                or (offer.get('liveSession'), offer.get('liveRecovery')) != key[:2]
                or not admitted.same_owner(*key[4:6]) or not admitted.observation
                or admitted.observation[0] != key[3]
                or not offer.get('choiceComplete') or offer.get('recognizing')
                or offer.get('statisticsCurrent') is False or offer.get('slots') != policy.window_slots):
            self.key = None
            return False
        if (len(choices) != 1 or choices[0][3] != 'win' or glow.delivered != {choices[0]}
                or len(rows) != key[7] or len(rows) not in (3,4)):
            self.key = None
            return False
        item = choices[0]
        cards = tuple((r.get('id'), r.get('tier')) for r in rows)
        if (not 0 <= item[0] < len(cards) or cards[item[0]] != item[1:3]
                or len(set(c[0] for c in cards)) != len(cards)
                or any(not c or tier not in ('silver','gold','prismatic') for c,tier in cards)):
            self.key = None
            return False
        if visit is not None:
            self.key, self.item, self.cards, self.at = key, item, cards, policy.window_at
            self.names = tuple(s[0] for s in policy.window_slots)
            self.used, self.gap, self.ready = set(), None, None
            self.floor = admitted.evidence_floor
            return False
        if key != self.key or item != self.item or glow.entry_items or not glow.sound_visit:
            self.key = None
            return False
        if not self.ready or self.gap is not None:
            return False
        t,i,names = self.ready
        if (not 0 <= now-self.at <= 1.25 or (i not in self.used and now-t > .5)
                or offer.get('capturedAt') != t
                or tuple(s[0] for s in policy.window_slots) != names
                or self.floor != admitted.evidence_floor):
            self.key = None
            return False
        if i not in self.used:
            if (self.cards[i][0] == cards[i][0] or any(a != b for j,(a,b) in
                    enumerate(zip(self.cards,cards)) if j != i)):
                self.key = None
                return False
            self.used.add(i)
            self.names, self.cards = names, cards
        return cards == self.cards


class DisplayPolicy:
    PICK_TTL = 40
    STATE_TTL = 12
    OBSERVATION_TTL = 3
    BACKGROUND_CHOICE_TTL = 20
    PARTIAL_OCR_GRACE = .60
    # A detector pass may publish a provisional all-blank result before its
    # verified titles from the very same capture. Keep a confirmed hand only
    # briefly so this intermediate event cannot flicker an already shown rim.
    BLANK_OCR_GRACE = .12

    def __init__(self, log=None):
        self.pick = None
        self.pick_at = 0
        self.close_at = None
        self.state = {}
        self.state_at = 0
        self.manual = False
        self.suppressed = False
        self.revision = 0
        self.epoch = 0
        self.window = None
        self.window_at = 0
        self.window_slots = []
        self.offer_changed_at = None
        self.headliner = None
        self.native_tracking = False
        self.offer_id = None
        self.live_session = self.live_recovery = None
        self.choice_kind = None
        self.appearance_at = None
        self.recommendation_visit = ChoiceOfferVisit(log)
        self.same_rim = _SameRim()
        self.choice_detection_gap = False
        self.choice_partial_at = None
        self.choice_blank_at = None
        self.choice_evidence_complete = False

    def observe_choice(self, event):
        """Accept visual evidence directly from the detector, ahead of statistics."""
        if event.get('event') != 'choice_observation':
            return False
        state, stamp = event.get('state'), event.get('t')
        if state not in ('OPEN', 'NONE') or not isinstance(stamp, (int, float)):
            return False
        if self.native_tracking and stamp < self.window_at:
            return False
        offer_id = event.get('offerId') if state == 'OPEN' else None
        slots = event.get('visible_slots') or []
        if state == 'OPEN' and (not offer_id or len(slots) not in (3, 4)):
            return False
        self.same_rim.observe(event)
        self.recommendation_visit.note_observation(state, offer_id, slots, stamp)
        self.choice_evidence_complete = state == 'OPEN' and all(slots)
        kind = event.get('choiceKind')
        if state == 'NONE' and event.get('confirmedClose') is True:
            self.recommendation_visit.retire(closed_at=stamp, kind=self.choice_kind)
        elif state == 'OPEN':
            closed = self.recommendation_visit.closed_hand
            if closed and (kind != closed[2] or kind == 'stat_shard'):
                self.recommendation_visit.closed_hand = None
        session, recovery = event.get('liveSession'), event.get('liveRecovery')
        new_page = (not self.native_tracking or self.offer_id != offer_id or self.window != state
                    or (session is not None and self.live_session is not None and session != self.live_session))
        if new_page or session is not None:
            self.live_session = session
        if new_page or recovery is not None:
            self.live_recovery = recovery
        retired = new_page or (kind == 'stat_shard' and kind != self.choice_kind)
        same_hand = (not new_page and state == 'OPEN' and kind == self.choice_kind and kind != 'stat_shard'
                     and self.recommendation_visit.agrees_with_observation(offer_id, slots))
        # One temporarily unreadable title should not tear down a verified
        # hand while its other titles still agree. Bound the grace from the
        # first missing observation, even when no more detector events arrive.
        partial = same_hand and sum(bool(slot) for slot in slots) == len(slots)-1
        # A pressure suspension is explicit, unlike an intermittent OCR
        # miss. Mask slots at once, retaining statistics only for a later
        # fresh, matching offer and position in this same game.
        suspended = event.get('sourceUnavailable') and event.get('sourceUnavailableReason') == 'low-commit'
        blank = same_hand and not any(slots) and not suspended
        if blank and self.choice_blank_at is None:
            self.choice_blank_at = stamp
        elif not blank:
            self.choice_blank_at = None
        if partial and self.choice_partial_at is None:
            self.choice_partial_at = stamp
        elif not partial:
            self.choice_partial_at = None
        keep_confirmed = ((partial and stamp-self.choice_partial_at <= self.PARTIAL_OCR_GRACE)
                          or (blank and stamp-self.choice_blank_at <= self.BLANK_OCR_GRACE))
        if keep_confirmed:
            # Statistics can already show a reroll while the light still awaits
            # its second read. Never restore titles from that older light.
            previous = self.window_slots
            keep_confirmed = (len(previous) == len(slots)
                              and all(len(old) == 1 and (not new or new == old)
                                      for old, new in zip(previous, slots))
                              and ((self.pick or {}).get('slots') == previous
                                   or self.recommendation_visit.agrees_with_observation(offer_id, previous)))
        effective_slots = self.window_slots if keep_confirmed else slots
        changed = new_page or self.window_slots != effective_slots or self.choice_kind != kind
        # A contradictory name must cancel a pause even if the last observation was all blank.
        invalidated = (retired or (self.choice_detection_gap and not same_hand)
                       or any(old and old != new for old, new in zip(self.window_slots, effective_slots)))
        self.choice_detection_gap = same_hand and not all(slots) and not keep_confirmed
        self.native_tracking = True
        self.window, self.window_at = state, stamp
        self.offer_id, self.choice_kind, self.window_slots = offer_id, kind, effective_slots
        appearance = event.get('appearanceAt')
        if isinstance(appearance, (int, float)) and 0 <= appearance <= stamp:
            self.appearance_at = appearance
        elif new_page:
            self.appearance_at = stamp
        if 'headliner' in event and self.headliner != event['headliner']:
            self.headliner = event['headliner']
            changed = True
        if retired:
            self.pick = self.close_at = self.offer_changed_at = None
            self.pick_at = 0
            if state == 'OPEN':
                self.epoch += 1
                self.manual = self.suppressed = False
        if changed:
            self.revision += 1
        return invalidated

    def matches_hand(self, event):
        # Earlier replies have only the per-hand UUID. Where the producer
        # supplies a session or recovery token, the detector must agree.
        return (self.window == 'OPEN' and event.get('offerId') == self.offer_id
                and (event.get('liveSession') is None or event['liveSession'] == self.live_session)
                and (event.get('liveRecovery') is None or event['liveRecovery'] == self.live_recovery))

    def advice(self, event, now):
        if event.get('event') == 'game_end':
            self.recommendation_visit.retire()
            self.choice_detection_gap = False
            self.choice_partial_at = self.choice_blank_at = None
        if self.native_tracking:
            # A delayed worker reply has no authority over what is on screen.
            stamp = event.get('capturedAt')
            if (self.matches_hand(event) and self.choice_kind != 'stat_shard'
                    and isinstance(stamp, (int, float)) and stamp >= self.pick_at
                    and (event.get('winrate') or (event.get('slots') and 'candidates' in event))):
                self.pick, self.pick_at = event, stamp
                self.revision += 1
            return
        if event.get('headliner') is not None and event['headliner']!=self.headliner:
            self.headliner=event['headliner']
            self.revision+=1
        if event.get('event') == 'choice_state':
            state = event.get('state')
            previous = self.window
            count_changed=bool(self.window_slots) and len(self.window_slots)!=len(event.get('slots') or [])
            partial_changed=not self.pick and self.window_slots!=(event.get('slots') or [])
            self.window_at = now
            self.window_slots = event.get('slots') or []
            if state != self.window or count_changed or partial_changed:
                self.window = state
                self.revision += 1
            if state == 'OPEN':
                changed_at = event.get('offerChangedAt')
                if previous != 'OPEN' or count_changed:
                    self.offer_changed_at = None
                if isinstance(changed_at, (int, float)):
                    self.offer_changed_at = max(changed_at, self.offer_changed_at or changed_at)
                if self.pick and (count_changed or self.stale_offer(self.pick)
                                  or (self.window_slots and len(self.pick.get('slots') or []) not in (0,len(self.window_slots)))):
                    self.pick = None
                    self.revision += 1
                if previous != 'OPEN':
                    # 新的显示窗口（含暂收后重开）：清掉上一个窗口遗留的手动展开。
                    # 这不代表新的领取机会 —— reroll 仍算同一个窗口，不动 manual。
                    self.epoch += 1
                    self.manual = False
                    self.suppressed = False
                self.close_at = None
            elif state == 'NONE':
                self.offer_changed_at = None
                self.pick = self.close_at = None
        elif event.get('event') in ('close', 'game_end'):
            self.close_at = now + 1
            if event.get('event') == 'game_end':
                self.headliner=None
                self.pick = None
                self.window = None
                self.offer_changed_at = None
                self.manual = False
        elif event.get('winrate') or (event.get('slots') and 'candidates' in event):
            if self.stale_offer(event):
                return
            if self.pick is None:
                # 上一窗口的推荐已被清掉，此刻先来一条新推荐：旧的手动展开作废。
                self.manual = False
            self.pick, self.pick_at = event, now
            self.close_at = None
            self.revision += 1

    def stale_offer(self, event):
        captured = event.get('capturedAt')
        return self.offer_changed_at is not None and (
            not isinstance(captured, (int, float)) or captured < self.offer_changed_at)

    @classmethod
    def confirmed_kiwi(cls, event, now):
        """Only the state worker can authorize a mode. Reading an old row does not renew it."""
        if not isinstance(event, dict) or event.get('gameMode') != 'KIWI':
            return False
        stamp = event.get('wall')
        return (event.get('state') in ('champ_select', 'loading', 'waiting', 'in_game', 'death')
                and type(stamp) in (float, int) and now-cls.STATE_TTL <= stamp <= now+.001)

    def clear_choice(self, now):
        self.recommendation_visit.retire()
        self.choice_detection_gap = self.choice_evidence_complete = False
        self.choice_partial_at = self.choice_blank_at = self.appearance_at = None
        self.headliner = self.pick = self.close_at = None
        self.pick_at = 0
        self.manual = False
        self.window = self.offer_changed_at = None
        self.window_slots = []
        self.offer_id = self.choice_kind = None
        self.live_session = self.live_recovery = None
        if self.native_tracking:
            self.window_at = max(self.window_at, now)

    def update_state(self, event, now):
        old = self.state
        state = event.get('state')
        # Never carry an old match into a new champion selection/game.
        new_game = (state in ('champ_select','loading') and old.get('state') not in ('champ_select','loading','waiting'))
        current_t, previous_t = event.get('t'), old.get('t')
        reset_time = (isinstance(current_t, (int,float)) and isinstance(previous_t, (int,float))
                      and current_t < previous_t-10)
        current_window = self.window == 'OPEN' and now-self.window_at <= self.STATE_TTL
        if (state == 'offline' and not current_window) or new_game or reset_time:
            self.clear_choice(now)
        self.state, self.state_at = event, now
        if state != old.get('state'):self.suppressed=False
        if ((state, event.get('heroId')) != (old.get('state'), old.get('heroId'))
            or event.get('queueId') != old.get('queueId')
            or event.get('gameMode') != old.get('gameMode')
            or event.get('draft') != old.get('draft') or event.get('level') != old.get('level')
            or event.get('loadingRoster') != old.get('loadingRoster')
            or event.get('inventoryIds') != old.get('inventoryIds')
            or event.get('confirmedAugmentIds') != old.get('confirmedAugmentIds')
            or event.get('held') != old.get('held')
            or event.get('selectedSwapRuneId') != old.get('selectedSwapRuneId')
            or event.get('heldCoverage') != old.get('heldCoverage')):
            self.revision += 1

    def retain_choice(self, now):
        return (self.window == 'OPEN' and self.pick is not None and self.close_at is None
                and (self.choice_partial_at is None or now-self.choice_partial_at <= self.PARTIAL_OCR_GRACE)
                and (self.choice_blank_at is None or now-self.choice_blank_at <= self.BLANK_OCR_GRACE)
                and self.choice_kind != 'stat_shard' and now-self.window_at <= self.BACKGROUND_CHOICE_TTL
                and now-self.state_at <= self.STATE_TTL and self.state.get('state') in ('in_game', 'death'))

    def choose(self, now, active=True):
        if not active:
            self.manual = False
            return None
        if self.choice_partial_at is not None and now-self.choice_partial_at > self.PARTIAL_OCR_GRACE:
            return None
        if self.choice_blank_at is not None and now-self.choice_blank_at > self.BLANK_OCR_GRACE:
            return None
        if self.close_at is not None and now >= self.close_at:
            self.pick = None
            self.close_at = None
        window_live = self.window == 'OPEN' and now-self.window_at <= (
            self.OBSERVATION_TTL if self.native_tracking else self.STATE_TTL)
        if self.pick and not window_live and now-self.pick_at > self.PICK_TTL:
            self.pick = None
        if self.manual:
            return 'strategy'
        if self.suppressed:return None
        if self.window == 'OPEN' and not window_live:
            # A stale detector cannot confirm an open choice.
            return None
        # A live augment choice can still appear while waiting to respawn.
        if self.pick and (window_live or (self.window is None and not self.native_tracking)):
            return 'pick'
        if window_live:
            return 'recognizing'
        st = self.state.get('state')
        if now-self.state_at > self.STATE_TTL:
            return None
        if st == 'champ_select':
            return 'champ_select'
        if st in ('loading','waiting'):
            return 'loading'
        # Death remains a game state for choices and Tab. It opens no overlay.
        return None
