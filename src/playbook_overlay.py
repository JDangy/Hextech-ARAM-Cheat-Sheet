"""Place the read-only game guide; only explicit guide controls receive input."""
import json
import time
from typing import NamedTuple

from choice_layout import viewport_frames
from client_playbooks import personal_revision
from choice_square_light import DEFAULT_STYLE
from game_playbook import match_offer, offer_rune_ids, render, route_count, _champion_routes
from pick_banner import PICK_BOTTOM, PICK_GAP, render_pick_banner
from pick_sparkle import PickSparkle
from tab_banner import render_tab_banner, tab_banner_area
from route_progress import Progress, abbreviated, SWAPS, primary_rune_id
from shop_dock import render_dock
from playbook_interaction import GuideInput
from playbook_manual import render_manual
from data_snapshot import build_patch, revision
from shop_probe import locate_shop, shop_tooltip
from win_overlay import Panel, cursor_local, foreground, foreground_target, visible_panel_rects
from mss.exception import ScreenShotError
import cv2
import numpy as np
from PIL import Image


class GamePreferences(NamedTuple):
    """One immutable snapshot shared by the windows for a whole tick."""
    shift_paging: bool = True
    champion_portrait_on_cards: bool = False
    card_hover_blue_edge: bool = False
    recommendation_sound: bool = True
    draft_team_enabled: bool = True
    draft_routes_enabled: bool = True
    loading_stats_enabled: bool = True
    tab_strip_enabled: bool = True
    shop_panel_enabled: bool = True
    choice_effect_mode: str = 'full'
    recommendation_volume: int = 100
    draft_rank_enabled: bool = True
    draft_rank_frame: bool = False
    draft_rank_frame_width: int = 2
    ranked_stats_enabled: bool = True
    ranked_sgp_enabled: bool = True
    ranked_jungler_scout_enabled: bool = True
    ranked_bp_counter_enabled: bool = True
    ranked_bp_runes_enabled: bool = True
    ranked_bp_comp_enabled: bool = True
    ranked_matchup_card_enabled: bool = True
    ranked_ledger_enabled: bool = True
    ranked_auto_update_enabled: bool = True
    ranked_spell_stopwatch_enabled: bool = False
    ranked_custom_practice_enabled: bool = False
    ranked_counter_source: str = 'dual'


def read_game_settings(path):
    try:
        config = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        config = {}
    if not isinstance(config, dict):
        config = {}
    effect = config.get('choice_effect_mode')
    volume = config.get('recommendation_volume')
    width = config.get('draft_rank_frame_width')
    counter_source = config.get('ranked_counter_source')
    return GamePreferences(
        shift_paging=config.get('playbookShiftArrows') is not False,
        champion_portrait_on_cards=config.get('champion_portrait_on_cards') is True,
        card_hover_blue_edge=config.get('card_hover_blue_edge') is True,
        recommendation_sound=config.get('recommendation_sound') is not False,
        draft_team_enabled=config.get('draft_team_enabled') is not False,
        draft_rank_enabled=config.get('draft_rank_enabled') is not False,
        draft_rank_frame=config.get('draft_rank_frame') is True,
        draft_rank_frame_width=width if type(width) is int and 1 <= width <= 5 else 2,
        draft_routes_enabled=config.get('draft_routes_enabled') is not False,
        loading_stats_enabled=config.get('loading_stats_enabled') is not False,
        tab_strip_enabled=config.get('tab_strip_enabled') is not False,
        shop_panel_enabled=config.get('shop_panel_enabled') is not False,
        choice_effect_mode=effect if effect in ('full', 'static', 'off') else 'full',
        recommendation_volume=volume if type(volume) is int and 0 <= volume <= 100 else 100,
        ranked_stats_enabled=config.get('ranked_stats_enabled') is not False,
        ranked_sgp_enabled=config.get('ranked_sgp_enabled') is not False,
        ranked_jungler_scout_enabled=config.get('ranked_jungler_scout_enabled') is not False,
        ranked_bp_counter_enabled=config.get('ranked_bp_counter_enabled') is not False,
        ranked_bp_runes_enabled=config.get('ranked_bp_runes_enabled') is not False,
        ranked_bp_comp_enabled=config.get('ranked_bp_comp_enabled') is not False,
        ranked_matchup_card_enabled=config.get('ranked_matchup_card_enabled') is not False,
        ranked_ledger_enabled=config.get('ranked_ledger_enabled') is not False,
        ranked_auto_update_enabled=config.get('ranked_auto_update_enabled') is not False,
        ranked_spell_stopwatch_enabled=config.get('ranked_spell_stopwatch_enabled') is True,
        ranked_custom_practice_enabled=config.get('ranked_custom_practice_enabled') is True,
        ranked_counter_source=counter_source if counter_source in ('dual', 'qq101', 'opgg') else 'dual')


def read_game_preferences(path, *, with_audio=False):
    # Keep the tuple layout for existing callers. Legacy badge preferences are ignored.
    settings = read_game_settings(path)
    display = (settings.shift_paging, DEFAULT_STYLE, settings.champion_portrait_on_cards,
               settings.card_hover_blue_edge, 'score')
    return display + (settings.recommendation_sound,) if with_audio else display


def read_overlay_preferences(path):
    return read_game_preferences(path)[:4]


def overlay_preferences(path):
    return read_overlay_preferences(path)[:2]


def card_appearance_preferences(path):
    return read_overlay_preferences(path)[2:]


def preferences(path):
    return overlay_preferences(path)[0]


def guide_scene(mode, tab, state, fresh, game_target, suppressed):
    if (not game_target or suppressed or not fresh
            or state.get('queueId') in (420, 440)
            or state.get('gameMode') != 'KIWI'):
        return None
    if state.get('state') not in ('death', 'in_game') or not route_count(state.get('heroId')):
        return None
    if tab:
        return 'tab'
    if mode in ('pick', 'recognizing'):
        return 'pick'
    return None


def scoreboard_box(rect):
    """Small native divider below the score, outside our own banner and the player rows."""
    l, t, r, b = rect
    z = (b-t)/2160
    half = round(120*z)
    return dict(left=(l+r)//2-half, top=t+round(580*z), width=2*half, height=round(72*z))


def scoreboard_visible(get_capture, rect):
    """Check both gold rails, the dark band and the downward centre marker."""
    if rect[3]-rect[1] < 600 or rect[2]-rect[0] < 800:
        return False
    box = scoreboard_box(rect)
    try:
        frame = np.asarray(get_capture().grab(box))
        if frame.ndim != 3 or frame.shape[:2] != (box['height'], box['width']) or frame.shape[2] < 3:
            return False
        b, g, r = cv2.resize(frame, (120,36), interpolation=cv2.INTER_LINEAR)[:,:,:3].astype(np.int16).transpose(2,0,1)
    except (OSError, ValueError, RuntimeError, ScreenShotError, cv2.error):
        return False
    gold = (r>88) & (r-b>24) & (g>60) & (g-b>9)
    rails = gold[13:19]
    if not ((rails[:,:43].mean(axis=1)>.72) & (rails[:,-43:].mean(axis=1)>.72)).any():
        return False
    band = (r<48) & (b>r+9) & (b<85) & (g>r+4)
    marker = gold[24:33,54:66]
    return bool(band[2:11].mean()>.74 and marker.mean()>.20
            and gold[24:33,:40].mean()<.12 and gold[24:33,-40:].mean()<.12)


class ScoreboardProbe:
    """Keep held Tab immediate. Also follow a scoreboard opened with a toggle or remapped key."""
    def __init__(self):
        self.target = None
        self.next_check = 0.
        self._last_visible = False

    def poll(self, target, enabled, held, get_capture, now, *, closed_interval=.115, open_interval=.10):
        if not enabled or held:
            self.target = None
            self._last_visible = False
            return held
        if self.target == target and now < self.next_check:
            return self._last_visible
        self.target = target
        visible = scoreboard_visible(get_capture, target[1])
        self._last_visible = visible
        self.next_check = now + (open_interval if visible else closed_interval)
        return visible


def wait_tab_edge(delay, key_state, down):
    """Wake the normal overlay loop on a Tab transition, without running it at 100 Hz."""
    deadline = time.monotonic() + delay
    while (left := deadline - time.monotonic()) > 0:
        if bool(key_state(0x09) & 0x8000) != down:
            return
        time.sleep(min(.010, left))


def wait_ranked_key_edge(delay, key_state, tab_down, tilde_down):
    """Wake the focused Ranked overlay loop immediately on Tab (0x09) or tilde (0xC0) transitions."""
    deadline = time.monotonic() + delay
    while (left := deadline - time.monotonic()) > 0:
        if (bool(key_state(0x09) & 0x8000) != tab_down
                or bool(key_state(0xC0) & 0x8000) != tilde_down):
            return
        time.sleep(min(.010, left))


class ShiftPaging:
    def __init__(self):
        self.held = False
        self.armed = False

    def poll(self, enabled, key_state):
        if not enabled:
            self.armed = self.held = False
            return None
        down = lambda key: bool(key_state(key) & 0x8000)
        left, right = down(0x25), down(0x27)
        pressed = left or right
        edge = self.armed and pressed and not self.held
        self.held, self.armed = pressed, True
        if edge and left != right and down(0x10) and not any(down(k) for k in (0x11, 0x12, 0x5B, 0x5C)):
            return 'prev' if left else 'next'
        return None


def frame_for(scene, size, frames=()):
    """Return the top lane within the game viewport, in physical pixels."""
    w, h = size
    if w < 480 or h < 330:
        return None
    if scene == 'pick':
        frames = frames or viewport_frames(w, h)
        if len(frames) not in (3, 4):
            return None
        # Cards leave the entire top lane free. Scale down on shorter captures
        # and leave a gap above the actual card lips even when they move.
        scale = h / 1080
        limit = min(round(PICK_BOTTOM * scale), min(f[1] for f in frames) - round(PICK_GAP * scale))
        span = 1800 if len(frames) == 4 else 1432
        width = min(w, round(span * scale))
        if limit < 78 or width < .45 * span:
            return None
        x = (w - width) // 2
        columns = tuple((left-x, card_width) for left,_,card_width,_ in frames)
        return 'pick-strip', x, 0, width, limit, columns
    if scene == 'book':
        width = min(round(1520*h/1080), round(w * .94))
        return 'rail', (w-width)//2, round(.07*h), width, round(.86*h), ()
    if scene != 'tab':
        return None
    return tab_banner_area(w, h)


def _pick_samples(owner, get_capture, x, width, frames):
    """Read only the strips above and below the native tips, before showing our banner."""
    if get_capture is None or not frames or not owner.target_hwnd or getattr(owner, 'target_kind', None) != 'game':
        return None
    try:
        target = (owner.target_hwnd, tuple(owner.target_rect), 'game')
        left, top, right, bottom = target[1]
        if x < 0 or width <= 0 or left + x + width > right:
            return None
        left += x
        z = (bottom - top) / 1080
        lip = min(f[1] for f in frames)
        bands = [(top + round(a*z), top + min(round(b*z), lip))
                 for a, b in ((46, 78), (176, 191))]
        if any(start >= end for start, end in bands) or foreground_target() != target:
            return None
        for l, t, r, b in visible_panel_rects():
            if l < left + width and left < r and any(t < end and start < b for start, end in bands):
                return None
        capture = get_capture()
        samples = []
        for start, end in bands:
            if foreground_target() != target:
                return None
            shot = capture.grab(dict(left=left, top=start, width=width, height=end-start))
            if shot.size != (width, end-start):
                return None
            samples.append(Image.frombytes('RGB', shot.size, shot.rgb))
        return tuple(samples) if foreground_target() == target else None
    except Exception:
        # Sampling is cosmetic. A lost capture must never interrupt the choice UI.
        return None


class PlaybookHUD:
    settings = GamePreferences()

    def __init__(self, log, *, insights=()):
        self.log = log
        self._insights = insights
        self._route_revision = None
        self.panel = None
        self.context = None
        self.identity = None
        self.signature = None
        self.route = 0
        self.followed = None
        self.follow_revision = 0
        self.route_visit = None
        self._tab_frame = None
        self._ambient_visit = self._ambient_samples = None
        self._pick_sparks = None
        self.expanded = False
        self.detail_page = 0
        self.detail_pages = 1
        self._book_insight = None
        self._book_tips = ()
        self.keys = ShiftPaging()
        self.book = GuideInput()
        self.hover_rect = None
        self.entered = None
        self.last_inside = None
        self.ignore_hover = False
        self.dismissed = {}
        self.progress = Progress()
        self.shop_anchor = self.probe = self.drawer = None
        self.shop_tooltip = None
        self.next_probe = 0
        self._shop_regions = {}
        self._shop_over = None

    def sync_state(self,owner,state, *, draft_choice=None):
        hero=state.get('heroId')
        key=(owner.target_hwnd,hero)
        current_revision = revision(), personal_revision(hero)
        if self.identity!=key or current_revision != self._route_revision:
            previous = self.progress if self.identity == key else None
            self.hide()
            self._tab_frame = None
            self._ambient_visit = self._ambient_samples = None
            self.identity=key
            self._route_revision=current_revision
            self.route=0
            self.followed=self.route_visit=None
            self.progress=Progress(_champion_routes(hero), insights=self._insights)
            routes = self.progress.routes
            if previous is not None:
                # A refresh can move a guide or add/remove the trailing fallback.
                # Keep an explicit choice by stable ID, never by old screen slot.
                self.progress.restore(previous)
                # Setting a new default in the desktop applies to the next visit.
                # Keep the current guide in a running game too.
                if (previous.main is None and previous.routes and routes
                        and routes[0].get('isDefault') and previous.routes[0]['id'] != routes[0]['id']):
                    keep = next((i for i, row in enumerate(routes)
                                 if row['id'] == previous.routes[0]['id']), None)
                    if keep is not None:
                        self.progress.select(keep, 'follow')
                self._sync_choice()
                self.follow_revision += 1
            elif routes:
                selected = 0 if routes[0].get('isDefault') else None
                if draft_choice and draft_choice.hero == hero and draft_choice.stage == 'in_game':
                    selected = next((i for i, row in enumerate(routes)
                                     if row['id'] == draft_choice.route), selected)
                if selected is not None:
                    self._select_route(selected)
            self.dismissed.clear()
            self.shop_anchor=self.probe=self.shop_tooltip=None
            self.next_probe=0
        before=self.progress.signature
        self.progress.feed(state)
        if before!=self.progress.signature:
            self._sync_choice()

    def _sync_choice(self):
        main=self.progress.main
        if self.followed!=main:
            self.followed=main
            self.follow_revision+=1
            self.route=main if main is not None else 0
            self.drawer=None

    def _select_route(self, index):
        self.route = index
        self.progress.select(index, 'lock' if self.progress.policy == 'lock' else 'follow')
        self._sync_choice()
        self.drawer = None

    def _take_book_actions(self):
        """Commit tab clicks in order, even if close was in the same message batch."""
        controls = []
        for action in self.panel.take_actions():
            if action == 'dismiss':
                return ['dismiss']
            if action.startswith('route-'):
                value = action.removeprefix('route-')
                if value.isdecimal() and int(value) < len(self.progress.routes):
                    self._select_route(int(value))
                    self.detail_page = 0
                    self._book_insight = None
            elif action.startswith(('dismiss-', 'insight-', 'detail-')):
                controls.append(action)
        return controls

    def invalidate_tab(self):
        self._tab_frame = None
        if self.context and self.context[1] == 'tab':
            self.hide()

    def apply_settings(self, settings):
        self.settings = settings
        if not settings.tab_strip_enabled:
            self.invalidate_tab()
        if not settings.shop_panel_enabled:
            # A fresh opening after re-enabling must observe the shop twice again.
            self.shop_anchor = self.probe = self.shop_tooltip = None
            self.next_probe = 0
            if self.context and self.context[1] == 'shop':
                self.hide()

    def _tab_image(self, index, area, scale):
        # Visits affect input state, never the read-only scoreboard pixels.
        key = (self.identity, index, self.progress.signature, area, scale)
        if self._tab_frame is None or self._tab_frame[0] != key:
            _, _, _, width, limit, columns = area
            result = render_tab_banner(self.progress, index, width, limit, columns, scale)
            self._tab_frame = key, result
        return self._tab_frame[1]

    def prime_tab(self, owner):
        """Prepare just the current route while idle. Never create or show a window."""
        if (not self.settings.tab_strip_enabled or not self.progress.routes or not self.identity
                or (self.panel and self.panel.disabled)):
            return
        l, t, r, b = owner.target_rect
        area = frame_for('tab', (r-l, b-t))
        if area:
            index = self.followed if self.followed is not None else self.route
            try:
                self._tab_image(index, area, min((b-t)/1080, 4))
            except (OSError, ValueError):
                # Let show() report a render failure only if Tab is actually used.
                self._tab_frame = None

    def status_route(self):
        if self.identity is None or not self.progress.routes:
            return None
        selected=self.progress.main
        if selected is None and len(self.progress.routes)>1:
            return '随发牌',None
        route=self.progress.routes[selected or 0]
        return abbreviated(route),primary_rune_id(route)

    def detect_shop(self,owner,state,get_capture,now):
        if (not self.settings.shop_panel_enabled
                or state.get('queueId') in (420, 440)
                or state.get('gameMode')!='KIWI'
                or state.get('state') not in ('in_game','death')
                or not route_count(state.get('heroId')) or not owner.target_hwnd
                or foreground()!=owner.target_hwnd):
            self.shop_anchor=self.probe=self.shop_tooltip=None
            return False
        self.sync_state(owner,state)
        target=tuple(owner.target_rect)
        if self.next_probe>now and self.probe and self.probe[0]==target:
            return self.shop_anchor is not None
        try:
            capture=get_capture()
            anchor=locate_shop(capture,target)
            tooltip=shop_tooltip(capture,target,anchor) if anchor and self.probe==(target,anchor) else None
        except (ValueError,RuntimeError,ScreenShotError,cv2.error,OSError):
            anchor=tooltip=None
        probe=(target,anchor)
        # Require two positive observations. A miss immediately withdraws.
        self.shop_anchor=anchor if self.probe==probe else None
        self.shop_tooltip=tooltip
        self.probe=probe
        self.next_probe=now+(.032 if anchor else .22)
        return self.shop_anchor is not None

    def hide(self):
        self._pick_sparks = None
        if self.identity is None:
            self._ambient_visit = self._ambient_samples = None
        if self.panel and self.panel.desired:
            # Releasing ~ or opening Tab can hide the manual before its next
            # show(). The native panel discards queued clicks when hidden.
            if (self.context and self.context[:2] == (self.identity, 'book')
                    and self.context[-1] and self.panel.visible and not self.panel.disabled):
                self._take_book_actions()
            self.panel.hide()
        self.context = self.signature = None
        self._shop_regions = {}
        self._shop_over = None
        self.drawer=None
        self.expanded = False
        self.detail_page = 0
        self._book_insight = None
        self._book_tips = ()
        self.hover_rect = self.entered = self.last_inside = None
        self.ignore_hover = False
        self.keys.poll(False, None)

    def close(self):
        self._tab_frame = None
        self._pick_sparks = None
        self._ambient_visit = self._ambient_samples = None
        if self.panel:
            self.panel.close()

    def update_pick_sparks(self, visit, *, now=None):
        if self._pick_sparks is None or not self.panel.visible:
            return
        patches = self._pick_sparks.frame(visit, time.monotonic() if now is None else now)
        if patches:
            try:
                self.panel.update_playbook_lights(patches)
            except OSError as ex:
                self._pick_sparks = None
                self.log('顶部符文星光暂时停用：' + str(ex))

    def _shop_label_at_cursor(self, panel):
        pos = cursor_local(panel)
        if pos is None:
            self._shop_over = None
            return None
        x, y = pos
        hit = next((key for key, (l, t, r, b) in self._shop_regions.items()
                    if l <= x < r and t <= y < b), None)
        if hit is None:
            self._shop_over = None
            return None
        now = time.monotonic()
        if self._shop_over is None or self._shop_over[0] != hit:
            self._shop_over = (hit, now)
        return hit if now - self._shop_over[1] >= .16 else None

    def preview_at_cursor(self, panel):
        if not self.hover_rect:
            return False
        position = cursor_local(panel)
        if position is None:
            return False
        x, y = position
        left, top, right, bottom = self.hover_rect
        now = time.monotonic()
        if not (left <= x < right and top <= y < bottom):
            self.entered = None
            self.ignore_hover = False
            return self.last_inside is not None and now - self.last_inside < .15
        if self.entered is None:
            self.entered = now
        staying_open = self.last_inside is not None and now - self.last_inside < .15
        if not self.ignore_hover and (staying_open or now-self.entered >= .16):
            self.last_inside = now
            return True
        return False

    def show(self, owner, scene, state, shortcuts, key_state, frames=(), *, visit=0,
             offer=None, observed=(), interactive=True, get_capture=None, tab_active=None):
        if ((scene == 'tab' and not self.settings.tab_strip_enabled)
                or (scene == 'shop' and not self.settings.shop_panel_enabled)):
            self.hide()
            return False
        if scene=='tab':
            interactive=False
        if self.panel and self.panel.disabled:
            return False
        hero = state.get('heroId')
        self.sync_state(owner,state)
        identity=self.identity
        progress=self.progress
        if not progress.routes:
            self.hide()
            return False
        l, t, r, b = owner.target_rect
        tooltip = None
        if scene=='shop':
            if not self.shop_anchor:
                self.hide()
                return False
            edge,top,z=self.shop_anchor
            dock_top = top+round(43*z)
            area=('shop',edge,dock_top,r-l-edge,b-t-dock_top,())
            if self.shop_tooltip:
                tooltip = tuple(y-dock_top for y in self.shop_tooltip)
        else:
            area = frame_for(scene, (r-l, b-t), frames)
        if not area:
            self.hide()
            return False
        layout, x, y, width, limit, columns = area
        visit_key = (identity,visit)
        if scene == 'pick' and self._ambient_visit != visit_key:
            # Observe visibility before hide() changes it. Cache misses too, so
            # OCR updates, route changes and focus changes cannot trigger grabs.
            self._ambient_visit = visit_key
            self._ambient_samples = None
            if interactive and not (self.panel and (self.panel.visible or self.panel.desired)):
                self._ambient_samples = _pick_samples(owner, get_capture, x, width, frames)
        context = (identity, scene, area, visit, interactive)
        route_visit = (scene, visit)
        if self.route_visit != route_visit:
            if self.followed is not None:
                self.route = self.followed
            self.route_visit = route_visit
        if self.context != context:
            self.hide()
            self.context = context
            if scene == 'book':
                self.expanded = True
        panel = self.panel
        visible = bool(panel and panel.visible and not panel.disabled)
        clicks = []
        if visible and interactive:
            clicks = self._take_book_actions() if scene == 'book' else panel.take_actions()
        saved_visit, hidden = self.dismissed.get(scene,(None,set()))
        if saved_visit != visit_key:
            hidden = set()
            self.dismissed[scene] = (visit_key,hidden)
        for action in clicks:
            if action.startswith('dismiss-'):
                hidden.add(action.removeprefix('dismiss-'))
            elif action=='dismiss':
                if scene == 'book':
                    self.book.close()
                    self.hide()
                    return False
                hidden.add('all')
        if 'all' in hidden or {'runes','items','play'} <= hidden:
            self.hide()
            return True
        if scene != 'pick' and 'play' in hidden:
            self.expanded = False
            self.hover_rect = None
        count = len(progress.routes)
        matches, slot_matches, offer_ids = (), (), ()
        if (scene=='pick' and offer and not offer.get('recognizing') and offer.get('choiceComplete') is not False
                and len(offer.get('slots') or ())==len(columns) and all(len(s)==1 for s in offer['slots'])):
            offer_ids = offer_rune_ids(hero, offer, observed)
            matches, slot_matches = match_offer(hero,offer,observed, routes=progress.routes)
        if slot_matches:
            slot_matches=tuple(m if m and m.rune_id not in progress.held else None for m in slot_matches)
            present={i for m in slot_matches if m for i,_ in m.routes}
            matches=[row for row in matches if row[0] in present]
        match_actions = {'next-match': [index for index,_,_ in matches]}
        insight_patch=None
        if scene=='book' and progress.insights and state.get('gameMode')=='KIWI':
            insight_patch=build_patch(state.get('gameBuild') or (state.get('headliner') or {}).get('gameBuild'))
        step = self.keys.poll(scene != 'book' and interactive and visible and shortcuts and count > 1, key_state)
        for action in clicks + ([step] if step else []):
            if action in ('prev', 'next'):
                if scene == 'book':
                    continue
                next_route = (self.route + (1 if action == 'next' else -1)) % count
            elif action.startswith('route-') and scene in ('shop','pick'):
                next_route=int(action.split('-')[1])
            elif indices := match_actions.get(action):
                position = indices.index(self.route) + 1 if self.route in indices else 0
                next_route = indices[position % len(indices)]
            else:
                next_route = None
            if next_route is not None:
                if not 0<=next_route<count:
                    continue
                if scene in ('shop','pick'):
                    self._select_route(next_route)
                else:
                    self.route = next_route
                self.expanded = scene == 'book'
                self.detail_page = 0
                self._book_insight = None
                self.entered = self.last_inside = None
            elif scene=='book' and action.startswith('insight-'):
                rune=action.removeprefix('insight-')
                if rune=='back' and self._book_insight:
                    self.detail_page=self._book_insight[2]
                    self._book_insight=None
                elif rune.isdecimal() and insight_patch:
                    previous=self._book_insight[2] if self._book_insight else self.detail_page
                    self._book_insight=(self.route,int(rune),previous,insight_patch)
                    self.detail_page=0
            elif action == 'follow-route':
                progress.select(self.route,'auto' if progress.pinned==self.route else 'follow')
                self._sync_choice()
            elif action.startswith('policy-'):
                progress.select(self.route,action[7:])
                self._sync_choice()
                self.route=progress.main if progress.main is not None else 0
                self.drawer=None
            elif scene=='tab' and action.startswith('held-'):
                progress.mark(int(action[5:]))
                self._sync_choice()
            elif (action=='swap' and scene=='shop' and SWAPS.keys()<=progress.held
                  and progress.routes[self.route]['id']=='draven-home-office'
                  and progress.routes[self.route].get('swaps') is None):
                progress.branch=3018 if progress.branch==1134 else 1134
                self.drawer=None
            elif scene=='shop':
                to='routes' if action=='shop-routes' else action if action.startswith('gear-') else None
                self.drawer=None if self.drawer==to else to
            elif action == 'detail':
                self.expanded = not self.expanded
                self.detail_page = 0
                self.ignore_hover = not self.expanded
                self.last_inside = None
            elif action in ('detail-prev','detail-next'):
                self.detail_page=(self.detail_page+(1 if action=='detail-next' else -1)) % self.detail_pages
        shop_label = None
        if scene == 'shop' and visible and interactive and not self.drawer and not clicks:
            shop_label = self._shop_label_at_cursor(panel)
        else:
            self._shop_over = None
        hovering = False
        book_hover = None
        if self._book_insight:
            route,_,previous,patch=self._book_insight
            if route!=self.route or patch!=insight_patch or 'runes' in hidden:
                self.detail_page=previous if route==self.route else 0
                self._book_insight=None
        if scene == 'book' and visible and interactive and not clicks:
            pos = cursor_local(panel)
            if pos:
                book_hover = next((i for i,(l1,t1,r1,b1) in enumerate(getattr(self,'_book_tips',()))
                                   if l1<=pos[0]<r1 and t1<=pos[1]<b1),None)
        show_details = self.expanded or hovering
        if not show_details:
            self.detail_page=0
        effect = self.settings.choice_effect_mode if scene == 'pick' else None
        signature = (context, offer_ids, self.route, show_details, self.expanded, self.detail_page, effect,
                     frozenset(hidden), slot_matches, self.followed, progress.signature, self.drawer, shop_label,
                     book_hover, tooltip, self._book_insight, insight_patch)
        if signature == self.signature:
            return visible
        scale = min((b-t)/1080, 4)
        try:
            for attempt in range(4):
                if scene=='tab':
                    # Tab belongs to the scoreboard. Only the pick header follows the deal.
                    image,spots=self._tab_image(self.route,area,scale)
                    break
                if scene=='pick':
                    image,spots=render_pick_banner(progress.routes,self.route,width,scale,limit,columns,
                                                   slot_matches,progress,offer_ids=offer_ids,
                                                   ambient_samples=self._ambient_samples, show_lights=effect != 'off')
                    break
                if scene=='shop':
                    if not progress.routes[self.route].get('items'):
                        # No confirmed build for this route or snapshot. Do not
                        # leave the previous route's rail or mouse regions up.
                        self.hide()
                        return False
                    image,spots=render_dock(progress,self.route,self.drawer,z,width,hover=shop_label,tooltip=tooltip)
                    if image.width>width or image.height>limit:
                        raise ValueError('Shop outside client area')
                    break
                if scene == 'book':
                    image,spots=render_manual(progress,self.route,width,limit,page=self.detail_page,
                                             hidden=hidden,held=self.book.held,hover=book_hover,
                                             insight=self._book_insight[1] if self._book_insight else None,
                                             insight_patch=insight_patch)
                    self._book_tips=spots.tips
                    break
                image, spots = render(hero, self.route, show_details, width=width, scale=scale,
                                      layout=layout, columns=columns, height_limit=limit, detail_page=self.detail_page,
                                      hover_open=hovering and not self.expanded,hidden=hidden,
                                      slot_matches=slot_matches,hit_count=len(matches),
                                      following=progress.pinned == self.route if scene=='pick' else None,progress=progress)
                if image.height <= limit:
                    break
                scale *= min(.96, (limit-1)/image.height)
            else:
                raise ValueError('Panel exceeds available height')
        except (OSError, ValueError) as ex:
            self.hide()
            self.context, self.signature = context, signature
            self.log('当前空间无法显示玩法面板：' + str(ex))
            return False
        if panel is None:
            self.panel = panel = Panel(owner.mon, log_path=owner.log_path)
        panel.mon = owner.mon
        panel.target_hwnd, panel.target_rect, panel.target_kind = owner.target_hwnd, owner.target_rect, 'game'
        anchor = (x + (width-image.width)//2, y + limit-image.height) if scene=='pick' else (x,y)
        if scene == 'book':
            anchor = (x, y+(limit-image.height)//2)
        panel.inline_anchor, panel.view_kind = anchor, 'playbook'
        self._pick_sparks = None
        if scene == 'tab' and tab_active is not None and not tab_active():
            self.hide()
            return False
        if panel.show_image(image, hotspots=spots if interactive else {}):
            if effect == 'full' and interactive and getattr(spots,'starred',()):
                from choice_glow_hud import animations_enabled
                if animations_enabled():
                    self._pick_sparks = PickSparkle(image, spots.starred)
            if scene == 'shop' and interactive:
                self._shop_regions = spots.shop_regions
            self.hover_rect=spots.hover_rect
            self.detail_pages=spots.detail_pages
            self.signature = signature
            return panel.visible
        return False
