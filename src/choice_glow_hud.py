"""Keep the default recommendation light anchored to a verified card."""

import ctypes
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from threading import Event

from choice_audio import QueuedChoiceAudio
from choice_native_light import (FX, IDLE_FRAMES,
                                 PRESENT_FRAME_SECONDS, PRESENT_IDLE_SECONDS,
                                 tier_duration, render_entry_upload, render_idle_digit, quest_timing)
from game_playbook import match_offer
from panel_design import unique_display_winner
from win_overlay import Panel
import choice_square_light as square


TIERS = ('silver', 'gold', 'prismatic')
# Event onsets relative to the first visual frame, measured in the source match.
ENTRY_SOUNDS = {'both': ('skill.wav', .316), 'win': ('acquire.wav', .316), 'route': ('stage.wav', .099)}


def _entry_effect(signal, style):
    if style == square.DEFAULT_STYLE:
        # Fixed mapping: win rate -> stage, route core -> acquire, both -> skill.
        # These keys identify source clips; the recommendation signal itself
        # stays unchanged for follow changes, sound de-duplication and replays.
        return {'win': 'route', 'route': 'win', 'both': 'both'}.get(signal, signal)
    return signal
MAX_DETECTION_PAUSE = .60
MAX_DETECTION_LAYOUT_WAIT = .45


def _rank_winner(rows, eligible):
    pools = {}
    for i in eligible:
        row = rows[i]
        rank,total = row.get('rank'),row.get('total')
        if (row.get('ranked') and not row.get('low') and type(rank) is int
                and type(total) is int and 0 < rank <= total):
            pools.setdefault((row['tier'],total),[]).append((rank,i))
    # A singleton cannot establish a comparison. Two competing pools in a
    # four-card hand have no common denominator and no unique overall winner.
    comparable = [sorted(group) for group in pools.values() if len(group)>=2]
    if len(comparable)==1:
        first,second = comparable[0][:2]
        if first[0] < second[0]:
            return first[1]
    return None


def _held_winrate_winner(offer, rows, eligible):
    if offer.get('statisticsCurrent') is False:
        return None
    winrate = offer.get('winrate') or {}
    context = winrate.get('choiceContext') or offer.get('choiceContext') or {}
    if context.get('rankScope') not in ('tier', 'per-candidate-tier'):
        return None
    return unique_display_winner(rows, eligible)


def recommendations(offer, rows, observed, followed_route=None, *, style='tier-motion'):
    slots = offer.get('slots') or ()
    if (offer.get('recognizing') or offer.get('choiceComplete') is False
            or (offer.get('statisticsCurrent') is False and style != square.DEFAULT_STYLE)
            or len(slots) not in (3, 4) or len(rows) != len(slots)
            or len(observed) != len(slots)
            or any(len(slot) != 1 or tuple(slot) != tuple(actual) for slot, actual in zip(slots, observed))):
        return ()
    eligible = [
        i for i, row in enumerate(rows)
        if row.get('id')
        and row.get('tier') in TIERS
        and (row.get('choiceContext') or {}).get('kind') == 'augment'
    ]
    if style == square.DEFAULT_STYLE:
        winner = _held_winrate_winner(offer,rows,eligible)
    elif style in square.LEGACY_STYLES:
        winner = _rank_winner(rows,eligible)
    else:
        best = [i for i, row in enumerate(rows) if row.get('best')]
        winner = best[0] if len(best) == 1 and best[0] in eligible else None
    _, cards = match_offer(offer.get('heroId'), offer, observed)
    selected = []
    for i in eligible:
        routes = cards[i].routes if i < len(cards) and cards[i] else ()
        core = any(is_core and (followed_route is None or followed_route==r) for r,is_core in routes)
        if core or i==winner:
            signal = ('both' if core else 'win') if i==winner else 'route'
            selected.append((i,rows[i]['id'],rows[i]['tier'],signal))
    return tuple(selected)


def animations_enabled():
    enabled = ctypes.c_int(1)
    # SPI_GETCLIENTAREAANIMATION
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
    return bool(enabled.value)


def _same_confirmed_hand(previous, visit):
    # The overlay pairs its confirmed-hand generation with the explicit
    # follow-selection revision. The latter only rearms route recommendations.
    return (isinstance(previous,tuple) and isinstance(visit,tuple)
            and len(previous) == len(visit) == 2 and previous[0] == visit[0])


def same_confirmed_layout_hand(previous, current):
    """A geometry change is safe to preserve only for the same known offer."""
    if not (isinstance(previous, tuple) and isinstance(current, tuple)
            and len(previous) == len(current) == 9):
        return False
    old_offer, old_owner, old_hero, old_slots = previous[0], previous[1], previous[6], previous[8]
    slots = current[8]
    return (old_offer is not None and old_hero is not None and old_owner is not None
            and old_offer == current[0] and old_owner == current[1] and old_hero == current[6]
            and old_slots == slots and len(slots) in (3, 4)
            and all(len(slot) == 1 and slot[0] for slot in slots))


class ChoiceGlow:
    def __init__(self, log):
        self.log = log
        self.panel = None
        self.digit_panel = self.digit_drawn = None
        self.tail_image = self.tail_began = self.tail_alpha = None
        self.tail_cycle = self.tail_cycle_future = None
        self.tail_next = None
        self.slot = 0
        self.tail_cancel = None
        self.tail_cycle_started = False
        self.key = self.drawn = None
        self.began = 0.
        self.animate = True
        self.disabled = False
        self.playing = False
        self.idle_playing = False
        self.worker = None
        self.pending = None
        self.buffer = deque()
        self.entry_frame = None
        self.raised = False
        self.upload_retry = False

    def _cancel_square(self):
        if self.pending:
            self.pending[2].cancel()
            self.pending = None
        while self.buffer:
            self.buffer.popleft()[2].cancel()

    def hide_digit(self):
        if self.digit_panel and self.digit_panel.desired:
            self.digit_panel.hide()
        self.digit_drawn = None
        self.idle_playing = False

    def _hide_entry(self):
        self._cancel_square()
        if self.tail_cancel:
            self.tail_cancel.set()
        self.tail_cancel = None
        if self.tail_cycle_future:
            self.tail_cycle_future.cancel()
        self.tail_cycle = self.tail_cycle_future = None
        if self.tail_next:
            self.tail_next[1].cancel()
        self.tail_next = None
        self.tail_cycle_started = False
        if self.panel and self.panel.desired:
            self.panel.hide()
        self.drawn = None
        self.raised = False
        self.upload_retry = False
        self.playing = False
        self.tail_image = self.tail_began = self.tail_alpha = None

    def hide(self):
        self._hide_entry()
        self.hide_digit()

    def close(self):
        self._hide_entry()
        if self.worker:
            self.worker.shutdown(wait=False,cancel_futures=True)
            self.worker = None
        if self.digit_panel:
            self.digit_panel.close()
            self.digit_panel = None
        if self.panel:
            self.panel.close()
            self.panel = None

    @staticmethod
    def _present(panel,owner,anchor,image,opacity=255):
        panel.mon = owner.mon
        panel.target_hwnd, panel.target_rect, panel.target_kind = owner.target_hwnd, owner.target_rect, 'game'
        panel.inline_anchor = anchor
        panel.decorative_alpha = opacity
        return panel.show_decoration(image)

    def _show_idle_digit(self, owner, frame, tier, signal, rank, phase, context):
        self.idle_playing = True
        key = (context, rank, phase)
        if key == self.digit_drawn:
            return
        x,y,width,height = frame
        glyph,(gx,gy) = render_idle_digit(width,height,signal,phase,rank,tier=tier)
        if self.digit_panel is None:
            self.digit_panel = Panel(owner.mon,log_path=owner.log_path,decorative=True)
        if self._present(self.digit_panel,owner,(x+gx,y+gy),glyph):
            self.digit_panel.keep_above(getattr(owner,'hwnd',None))
            self.digit_drawn = key

    def _show_square(self, owner, frame, signal, style, now, interactive, allow_entry, tier='gold'):
        x,y,w,h = frame
        self.hide_digit()
        if style == square.DEFAULT_STYLE:
            if not interactive:
                self.hide()
                return False
            return self._show_stream(owner,frame,signal,now,allow_entry and self.animate,tier)
        animate = interactive and self.animate
        effect = _entry_effect(signal, style)
        _,count = square.CLIPS[effect]
        elapsed = 0. if self.began is None else max(0.,now-self.began)
        end = count*PRESENT_FRAME_SECONDS
        identity = (self.key,frame,owner.target_rect,interactive)
        if ((self.pending and self.pending[0] != identity)
                or (self.drawn and self.drawn[0] != identity)):
            self.hide()
        if self.pending and self.pending[2].done():
            _, index, future = self.pending
            self.pending = None
            try:
                pixels,dx,dy = future.result()
            except Exception as error:
                raise RuntimeError('解码原幅贴框失败：'+str(error)) from error
            if self.panel is None:
                self.panel = Panel(owner.mon,log_path=owner.log_path,decorative=True)
            if self._present(self.panel,owner,(x+dx,y+dy),pixels):
                self.drawn = (identity,index)
                if self.began is None and interactive:
                    self.began = time.monotonic()
        elapsed = 0. if self.began is None else max(0.,now-self.began)
        entering = animate and elapsed < end
        index = (min(count-1,1+int(elapsed/PRESENT_FRAME_SECONDS))
                 if animate and self.began is not None else (0 if animate else count-1))
        if self.pending is None and self.drawn != (identity,index):
            rw = owner.target_rect[2]-owner.target_rect[0]
            rh = owner.target_rect[3]-owner.target_rect[1]
            bounds = (-x,-y,rw-x,rh-y)
            if self.worker is None:
                self.worker = ThreadPoolExecutor(max_workers=1,thread_name_prefix='choice-light')
            future = self.worker.submit(square.render,w,h,effect,index,protect=style=='square-native',
                                        bounds=bounds,extend=False,tier=None)
            self.pending = (identity,index,future)
        self.playing = self.pending is not None or entering
        return interactive and (not self.animate or self.playing) and self.began is not None

    def _show_stream(self, owner, frame, signal, now, animate, tier):
        """Decode sequentially, without charging hidden time or decoder stalls to the viewer."""
        x,y,w,h = frame
        effect = _entry_effect(signal, square.DEFAULT_STYLE)
        count = square.entry_frame_count(effect)
        identity = self.key,frame,owner.target_rect
        if ((self.buffer and self.buffer[0][0] != identity)
                or (self.drawn and self.drawn[0] != identity)
                or (not animate and self.buffer and self.buffer[0][1] is not None)):
            self.hide()
        if self.worker is None:
            self.worker = ThreadPoolExecutor(max_workers=1,thread_name_prefix='choice-light')
        rw = owner.target_rect[2]-owner.target_rect[0]
        rh = owner.target_rect[3]-owner.target_rect[1]
        bounds = (-x,-y,rw-x,rh-y)
        if not animate and self.tail_image is None:
            if not self.buffer:
                task = self.worker.submit(square.render_tail,w,h,effect,bounds=bounds,tier=tier,slot=self.slot)
                self.buffer.append((identity,None,task))
            if self.buffer[0][2].done():
                self.tail_image = self.buffer.popleft()[2].result()
        if self.tail_image is not None:
            self._show_square_tail(owner,identity,x,y,w,h,count,effect,now,tier)
            self.playing = False
            return False
        self.playing = True
        if not animate:
            return False
        # Never advance before the compositor accepts the initial frame. After
        # an OCR/layout pause first restore the exact sample that was visible.
        restarting = self.drawn is None
        previous = self.entry_frame if self.entry_frame is not None else square.ENTRY_START[effect]
        elapsed = 0. if restarting else (now-self.began)/PRESENT_FRAME_SECONDS - previous
        # Leave a wide one-frame band around 60 Hz. Rounding an absolute
        # timestamp at a single boundary makes small timer jitter alternate
        # between a held and a double step on the last slot of a 4K upload.
        late = elapsed > 2.5
        advance = 0 if elapsed < .5 else 2 if 1.85 <= elapsed <= 2.5 else 1
        due = previous + advance
        if self.buffer and self.buffer[0][1] <= due and self.buffer[0][2].done():
            while len(self.buffer)>1 and self.buffer[1][1]<=due and self.buffer[1][2].done():
                self.buffer.popleft()
            _,index,task = self.buffer[0]
            try:
                pixels,dx,dy = task.result()
            except Exception as error:
                raise RuntimeError('解码推荐动效失败：'+str(error)) from error
            if self.panel is None:
                self.panel = Panel(owner.mon,log_path=owner.log_path,decorative=True)
            if index != count-1:
                self.panel.set_choice_tail(False)
            self.upload_retry = not self._present(self.panel,owner,(x+dx,y+dy),pixels)
            if self.upload_retry:
                return False
            self.buffer.popleft()
            self.raised = restarting or index==count-1
            self.drawn = (identity,index)
            self.entry_frame = index
            if restarting or late or index<due:
                # All slots use the same presentation tick. Only commit that
                # timestamp after the window has actually accepted the frame.
                self.began = now-index*PRESENT_FRAME_SECONDS
            if index==count-1:
                self.panel.set_choice_tail(True)
                self.tail_image = pixels,dx,dy
                self._show_square_tail(owner,identity,x,y,w,h,count,effect,now,tier)
                self.playing = False
                return False
        # At 4K each full frame is ~9 MiB. Limit in-flight work to two
        # frames there and three at smaller sizes. One decoder per slot.
        ahead = 2 if w*h > 400000 else 3
        next_index = (self.buffer[-1][1]+1 if self.buffer else
                      previous if self.drawn is None else self.entry_frame+1)
        while len(self.buffer)<ahead and next_index<count:
            task = self.worker.submit(square.render,w,h,effect,next_index,protect=False,
                                      bounds=bounds,extend=True,tier=tier,slot=self.slot)
            self.buffer.append((identity,next_index,task))
            next_index += 1
        return self.drawn is not None

    def _show_square_tail(self, owner, identity, x, y, w, h, count, effect, now, tier):
        # The last entry image is also idle sample 0. Stream on the existing
        # serial worker, never decoding on the window thread or caching a loop.
        if self.animate and not self.tail_cycle_started:
            rw = owner.target_rect[2]-owner.target_rect[0]
            rh = owner.target_rect[3]-owner.target_rect[1]
            self.tail_cancel = Event()
            self.tail_cycle_future = self.worker.submit(
                square.render_tail_cycle,w,h,effect,bounds=(-x,-y,rw-x,rh-y),tier=tier,
                cancel_event=self.tail_cancel,initial=self.tail_image,slot=self.slot)
            self.tail_cycle_started = True
        if self.drawn == (identity,count-1):
            self.drawn = (identity,None)
            self.tail_alpha = 0
        sample = self.tail_image
        phase = 0
        if self.tail_cycle_future and self.tail_cycle_future.done():
            try:
                self.tail_cycle = self.tail_cycle_future.result()
                self.tail_began = now
            except Exception as error:
                self.log('选卡持续光准备失败：'+str(error))
            self.tail_cycle_future = None
        if self.tail_cycle is not None:
            steps = square.tail_step(now-self.tail_began)
            if self.tail_next is not None:
                due,task = self.tail_next
                if steps<due or not task.done():
                    return
                try:
                    sample = task.result()
                except Exception as error:
                    self.log('选卡持续光解码失败：'+str(error))
                    self.tail_cycle = self.tail_next = None
                    return
                phase = due % len(self.tail_cycle)
                self.tail_next = None
            next_step = steps+1
            self.tail_next = (next_step,self.worker.submit(
                self.tail_cycle.__getitem__,next_step % len(self.tail_cycle)))
        if self.drawn == (identity,None) and self.tail_alpha == phase:
            return
        pixels,dx,dy = sample
        if self.panel is None:
            self.panel = Panel(owner.mon,log_path=owner.log_path,decorative=True)
        if self._present(self.panel,owner,(x+dx,y+dy),pixels):
            self.panel.set_choice_tail(True)
            self.raised = True
            self.drawn = (identity,None)
            self.tail_alpha = phase

    def show(self, owner, frames, selected, visit, *, interactive=True, rank=None, now=None,
             style='tier-motion', allow_entry=True, static=False):
        if not selected or owner.target_kind != 'game':
            self.hide()
            return
        if self.disabled:
            # A decoder or window-upload failure should not be retried on
            # every render tick, but it must not permanently mute this slot.
            # Give a subsequent confirmed visit (or a new game window) one
            # fresh attempt; a persistent error will disable that visit again.
            failed_owner = self.key[0] if self.key else None
            failed_visit = self.key[1] if self.key else None
            if owner.target_hwnd == failed_owner and visit == failed_visit:
                self.hide()
                return
            self.disabled = False
        index, _, tier, signal = selected
        self.slot = index
        x, y, width, height = frame = frames[index]
        now = time.monotonic() if now is None else now
        key = (owner.target_hwnd, visit, selected, static, style)
        if key != self.key:
            if style in square.STYLES or (self.key and self.key[-1] in square.STYLES):
                self.hide()
            self.key, self.began = key, None
            self.entry_frame = None
            self.animate = not static and animations_enabled()
        try:
            if style in square.STYLES:
                return self._show_square(owner,frame,signal,style,now,interactive,allow_entry,tier)
            self.playing = False
            phase = None
            idle = None
            clip = signal
            timing = quest_timing() if style=='quest-rim' else None
            count = timing['signals'][signal]['frames'] if timing else tier_duration(signal)
            if interactive and self.animate:
                elapsed = 0. if self.began is None else max(0.,now-self.began)
                end = count*PRESENT_FRAME_SECONDS
                if elapsed < end:
                    phase = min(count-1,int(elapsed/PRESENT_FRAME_SECONDS))
                    self.playing = True
                else:
                    if timing:
                        clip = 'idle'
                        phase = (timing['idleOffset']+int((elapsed-end)/PRESENT_FRAME_SECONDS))%timing['idleFrames']
                        self.playing = True
                    if rank:
                        idle = (int((elapsed-end)/PRESENT_IDLE_SECONDS)/4)%IDLE_FRAMES
            if idle is None:
                self.hide_digit()
            draw_key = (key, frame, owner.target_rect, clip, phase, rank)
            if draw_key != self.drawn:
                clearance = max(1, round((owner.target_rect[3]-owner.target_rect[1])*.004))
                index = count-1 if phase is None else phase
                numerator = rank if phase is not None and clip!='idle' else None
                image, pad, above = render_entry_upload(width,height,tier,clip,index,numerator,clearance,style=style)
                if self.panel is None:
                    self.panel = Panel(owner.mon,log_path=owner.log_path,decorative=True)
                if not self._present(self.panel,owner,(x-pad,y-above),image):
                    return
                if phase is not None and self.began is None:
                    self.began = time.monotonic()
                self.drawn = draw_key
            if idle is not None:
                self._show_idle_digit(owner,frame,tier,signal,rank,idle,draw_key)
            # Windows can reduce visual motion while the user keeps audio on.
            return interactive and (not self.animate or (self.playing and clip != 'idle' and self.began is not None))
        except (OSError, ValueError, RuntimeError) as error:
            self.close()
            self.disabled = True
            self.log('选卡框光启动失败：' + str(error))


class ChoiceLights:
    def __init__(self, log):
        self.log = log
        self.slots = [ChoiceGlow(log) for _ in range(4)]
        self.audio = QueuedChoiceAudio(log)
        self.sound_visit = None
        self.volume = 100
        self.sounded = set()
        self.entry_items = set()
        self.pending_initial_entry = False
        self.pending_follow_change = False
        self.presented_entries = set()
        self.detection_pause_at = None
        self.detection_pause_used = 0.
        self.detection_gap_at = None
        self.detection_confirmed_at = None
        self.layout_pause_at = None
        self.warmer = None
        self.warmed = set()

    def prewarm(self, choices):
        """Only warm the style/tier pairs seen in this match, never all variants."""
        for slot,_,tier,signal in choices:
            pair = _entry_effect(signal,square.DEFAULT_STYLE), tier, slot
            if pair in self.warmed:
                continue
            if self.warmer is None:
                self.warmer = ThreadPoolExecutor(max_workers=1,thread_name_prefix='choice-prewarm')
            self.warmed.add(pair)
            self.warmer.submit(square.prewarm,*pair)

    def wait_first(self, timeout):
        """Wake the UI as soon as one initial frame is ready, at most one tick."""
        starts = [slot.buffer[0][2] for slot in self.slots
                  if slot.buffer and slot.drawn is None and not slot.upload_retry]
        if starts:
            wait(starts,timeout=max(0.,timeout),return_when=FIRST_COMPLETED)
        return bool(starts)

    def keep_text_above(self, *panels):
        """A fresh or resized layered window initially sits above the whole HUD."""
        for slot in self.slots:
            if not slot.raised or slot.drawn is None or not slot.panel:
                continue
            for panel in panels:
                if panel and panel.visible:
                    panel.keep_above(slot.panel.hwnd)
            slot.raised = False

    def show(self, owner, layout, choices, visit, rows, interactive, style='tier-motion', sound=True,
             *, allow_entry=True, effect_mode='full', volume=100):
        active = {item[0]:item for item in choices}
        now = time.monotonic()
        fixed = style == square.DEFAULT_STYLE
        instant = effect_mode in ('static', 'off')
        sound = sound and volume > 0
        if volume != self.volume:
            self.volume = volume
            self.audio.stop()
        new_visit = visit != self.sound_visit
        layout_paused_at = self.layout_pause_at
        self.layout_pause_at = None
        if layout_paused_at is not None and not new_visit and interactive and allow_entry and active:
            # A confirmed same-hand re-layout hides the windows temporarily.
            # Freeze the admitted entry instead of allowing unseen frames and
            # their accompanying sound to run out behind the hidden window.
            paused = max(0., now-layout_paused_at)
            remaining = self.entry_items.intersection(active.values())
            for item in remaining:
                glow = self.slots[item[0]]
                if glow.began is not None:
                    glow.began += paused
            if sound and remaining and len(remaining) == len(self.entry_items):
                self.audio.resume()
            else:
                # A changed recommendation or muted setting must never resume
                # the old cue merely because an unrelated card is present.
                self.audio.stop()
        paused_at = self.detection_pause_at
        pause_expired = False
        if fixed and not new_visit and paused_at is not None:
            pause_expired = self._detection_pause_expired(now)
            if self.detection_confirmed_at is None and not pause_expired:
                self.detection_pause_used += max(0.,now-self.detection_gap_at)
        self._clear_detection_pause()
        if new_visit:
            follow_changed = fixed and _same_confirmed_hand(self.sound_visit,visit)
            self.sound_visit = visit
            self.sounded.clear()
            self.entry_items.clear()
            self.presented_entries.clear()
            self.detection_pause_used = 0.
            self.pending_initial_entry = fixed
            self.pending_follow_change = follow_changed
            if fixed:
                self.log(f'推荐入场检查：候选={len(active)} 可交互={interactive} 允许入场={allow_entry} 套路切换={follow_changed}')
            if fixed and interactive and allow_entry:
                self.entry_items.update(item for item in active.values()
                                        if not follow_changed or item[3] != 'win')
                if active and (not follow_changed or self.entry_items):
                    self.pending_initial_entry = False
                    self.log(f'推荐入场已准许：候选={len(active)} 入场={len(self.entry_items)}')
        elif fixed:
            original_entries = len(self.entry_items)
            # Same-hand recovery or a statistics update can restore the weak
            # tail after the admitted entry is no longer playing.
            if interactive and allow_entry:
                if self.pending_initial_entry and active:
                    self.entry_items.update(item for item in active.values()
                                            if not self.pending_follow_change or item[3] != 'win')
                    if not self.pending_follow_change or self.entry_items:
                        self.pending_initial_entry = False
                        self.log(f'推荐入场已准许：候选={len(active)} 入场={len(self.entry_items)}')
                else:
                    self.entry_items.intersection_update(active.values())
            else:
                self.entry_items.clear()
            if paused_at is not None:
                paused = max(0.,now-paused_at)
                if pause_expired:
                    self.entry_items.clear()
                    self.audio.stop()
                elif self.entry_items:
                    # Only resume the entry that was actually admitted. An
                    # unconfirmed title or subsequent stats refresh cannot add
                    # an entry, and already played audio remains consumed.
                    for item in self.entry_items:
                        glow = self.slots[item[0]]
                        if glow.began is not None:
                            glow.began += paused
                    if sound and len(self.entry_items) == original_entries:
                        self.audio.resume()
                    else:
                        self.audio.stop()
                else:
                    self.audio.stop()
        if new_visit or not interactive or not sound or not active or (fixed and not allow_entry):
            self.audio.stop()
        else:
            self.audio.collect()
        for i, glow in enumerate(self.slots):
            item = active.get(i)
            if not item:
                glow.hide()
                continue
            row = rows[i]
            rank = (row['rank'],row['total']) if row.get('ranked') and (not fixed or row.get('measured')) else None
            can_enter = not fixed or item in self.entry_items
            if effect_mode == 'off':
                glow.hide()
                entering = False
            else:
                entering = glow.show(owner,layout['frames'],item,visit,interactive=interactive,rank=rank,now=now,
                                     style=style,allow_entry=can_enter,static=effect_mode == 'static')
            if fixed and can_enter and entering and item not in self.presented_entries:
                self.presented_entries.add(item)
                self.log(f'推荐入场帧已提交窗口：位置={i + 1} 卡={item[1]} 信号={item[3]} 片段={_entry_effect(item[3], style)} '
                         f'帧={glow.entry_frame} 提交时间={time.time():.3f}')
            if fixed and can_enter and (instant or not glow.playing):
                self.entry_items.discard(item)
            sound_key = item[1] if fixed else item
            if not can_enter or not (instant or entering) or not interactive or sound_key in self.sounded:
                continue
            filename, delay = ENTRY_SOUNDS[_entry_effect(item[3], style)]
            # Static and audio-only alerts have no timeline. Admit the cue once
            # for the same verified recommendation that would start an entry.
            if sound and not instant:
                if fixed and isinstance(glow.entry_frame,int):
                    if glow.entry_frame*PRESENT_FRAME_SECONDS < delay:
                        continue
                elif glow.began is not None and now < glow.began+delay:
                    continue
            self.sounded.add(sound_key)
            if sound:
                if fixed:
                    self.log(f'推荐音效请求：位置={i + 1} 卡={item[1]} 文件={filename}')
                self.audio.play(FX / 'audio' / filename, volume=volume)

    def _clear_detection_pause(self):
        self.detection_pause_at = self.detection_gap_at = self.detection_confirmed_at = None

    def _finish_layout_pause(self, now):
        if self.layout_pause_at is None:
            return
        paused = max(0., now-self.layout_pause_at)
        self.layout_pause_at = None
        for item in self.entry_items:
            glow = self.slots[item[0]]
            if glow.began is not None:
                glow.began += paused

    def keep_during_layout(self):
        """Hide overlays for an internal same-hand re-layout without consuming entry."""
        self._clear_detection_pause()
        if self.entry_items and self.layout_pause_at is None:
            self.layout_pause_at = time.monotonic()
            self.audio.pause()
        for glow in self.slots:
            glow.hide()

    def _detection_pause_expired(self, now, evidence_at=None):
        if now-self.detection_pause_at > MAX_DETECTION_PAUSE+MAX_DETECTION_LAYOUT_WAIT:
            return True
        if self.detection_confirmed_at is not None:
            return now-self.detection_confirmed_at > MAX_DETECTION_LAYOUT_WAIT
        evidence = now if evidence_at is None else min(now,evidence_at)
        return self.detection_pause_used+max(0.,evidence-self.detection_gap_at) > MAX_DETECTION_PAUSE

    def suspend_detection(self, *, now=None, evidence_at=None):
        """Hide the light during a brief loss of evidence for the same hand."""
        if not self.entry_items:
            self.hide()
            return
        now = time.monotonic() if now is None else now
        # If a layout pause changes into an OCR pause, charge each interval
        # exactly once. The existing OCR recovery path owns the later gap.
        was_paused = self.layout_pause_at is not None
        self._finish_layout_pause(now)
        evidence = now if evidence_at is None else min(now,evidence_at)
        if self.detection_pause_at is None:
            self.detection_pause_at = now
            self.detection_gap_at = evidence
            if not was_paused:
                self.audio.pause()
            for glow in self.slots:
                glow.hide()
        if self._detection_pause_expired(now,evidence):
            self.hide()
        elif self.detection_confirmed_at is not None:
            # The card was confirmed again, then briefly lost before layout
            # was ready. Keep the already charged evidence gap.
            self.detection_gap_at = evidence
            self.detection_confirmed_at = None

    def confirm_detection_recovery(self, *, now=None, evidence_at=None):
        """Allow a bounded layout upload after the same titles are verified."""
        if self.detection_pause_at is None or self.detection_confirmed_at is not None:
            return
        now = time.monotonic() if now is None else now
        evidence = now if evidence_at is None else min(now,evidence_at)
        if self._detection_pause_expired(now,evidence):
            self.hide()
            return
        self.detection_pause_used += max(0.,evidence-self.detection_gap_at)
        self.detection_confirmed_at = now

    def hide(self):
        self.audio.stop()
        self.layout_pause_at = None
        self._clear_detection_pause()
        self.entry_items.clear()
        for glow in self.slots: glow.hide()

    def close(self):
        self.audio.close()
        if self.warmer is not None:
            self.warmer.shutdown(wait=False,cancel_futures=True)
            self.warmer = None
        for glow in self.slots: glow.close()
