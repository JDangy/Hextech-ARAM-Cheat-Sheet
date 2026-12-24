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


def panel_position(mon, rect, kind, width, height, view=None):
    left, top = mon['left'], mon['top']
    right, bottom = left+mon['width'], top+mon['height']
    l,t,r,b = rect or (left,top,right,bottom)
    gap = max(8, round((r-l)*.014))
    if kind == 'client' and l-left >= width:
        x = l-width
    elif kind == 'client' and view == 'draft':
        x = l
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
    def __init__(self, path):
        self.path = path
        self.pos = os.path.getsize(path) if os.path.exists(path) else 0

    def read(self):
        try:
            size=os.path.getsize(self.path)
            if size < self.pos:
                self.pos = 0
            if size==self.pos:return []
            records = []
            with open(self.path, 'rb') as stream:
                stream.seek(self.pos)
                while True:
                    line = stream.readline()
                    if not line or not line.endswith(b'\n'):
                        break
                    self.pos = stream.tell()
                    try:
                        value = json.loads(line)
                        if isinstance(value, dict): records.append(value)
                    except (ValueError, UnicodeError):
                        continue
            return records
        except OSError:
            return []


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
        self.pending_signature = self.pending_observation = None
        self.pending_since = self.pending_last = self.pending_gap_at = None
        self.pending_blank_at = None

    def block_pending_until_new_observation(self, stamp):
        self.cancel_pending()
        self.interrupted_opening = None
        self.evidence_floor = stamp

    def note_observation(self, state, offer_id, slots, stamp):
        """Pause an unconfirmed candidate on brief OCR gaps; never infer evidence from time alone."""
        self._update_pending(state, offer_id, slots, stamp)
        # A slow footer or stats lookup may finish after the second capture.
        # Record the first read *after* revoking any contradictory candidate.
        if (state == 'OPEN' and offer_id and len(slots) in (3, 4)
                and all(len(slot) == 1 and slot[0] for slot in slots)
                and (self.evidence_floor is None or stamp > self.evidence_floor)):
            key = offer_id, tuple(tuple(slot) for slot in slots)
            if (self.first_read is None or self.first_read[0] != key
                    or stamp-self.first_read[1] > self.MAX_EVIDENCE_GAP):
                self.first_read = key, stamp
        else:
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
        self.choice_kind = None
        self.appearance_at = None
        self.recommendation_visit = ChoiceOfferVisit(log)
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
        self.recommendation_visit.note_observation(state, offer_id, slots, stamp)
        self.choice_evidence_complete = state == 'OPEN' and all(slots)
        kind = event.get('choiceKind')
        if state == 'NONE' and event.get('confirmedClose') is True:
            self.recommendation_visit.retire(closed_at=stamp, kind=self.choice_kind)
        elif state == 'OPEN':
            closed = self.recommendation_visit.closed_hand
            if closed and (kind != closed[2] or kind == 'stat_shard'):
                self.recommendation_visit.closed_hand = None
        new_page = (not self.native_tracking or self.offer_id != offer_id or self.window != state)
        retired = new_page or (kind == 'stat_shard' and kind != self.choice_kind)
        same_hand = (not new_page and state == 'OPEN' and kind == self.choice_kind and kind != 'stat_shard'
                     and self.recommendation_visit.agrees_with_observation(offer_id, slots))
        # One temporarily unreadable title should not tear down a verified
        # hand while its other titles still agree. Bound the grace from the
        # first missing observation, even when no more detector events arrive.
        partial = same_hand and sum(bool(slot) for slot in slots) == len(slots)-1
        blank = same_hand and not any(slots)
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
        effective_slots = ([list(slot) for slot in self.recommendation_visit.observation[1]]
                           if keep_confirmed else slots)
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

    def advice(self, event, now):
        if event.get('event') == 'game_end':
            self.recommendation_visit.retire()
            self.choice_detection_gap = False
            self.choice_partial_at = self.choice_blank_at = None
        if self.native_tracking:
            # A delayed worker reply has no authority over what is on screen.
            stamp = event.get('capturedAt')
            if (self.window == 'OPEN' and self.choice_kind != 'stat_shard'
                    and event.get('offerId') == self.offer_id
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
            self.recommendation_visit.retire()
            self.choice_detection_gap = False
            self.choice_partial_at = None
            self.choice_blank_at = None
            self.headliner=None
            self.pick = None
            self.manual = False
            self.window = None
            self.offer_changed_at = None
            self.offer_id = self.choice_kind = None
            if self.native_tracking:
                self.window_at = max(self.window_at, now)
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
