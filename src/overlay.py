"""游戏浮层主循环。选符文时在卡底绘制位次，并在顶部展示英雄玩法。
按住 Tab 或打开计分板时在上方展示玩法。三档符文榜只在选人时展示。
鼠标仅在可操作按钮上响应点击；窗口跟随游戏前台。

用法:
  python overlay.py                 常驻, 等待建议
  python overlay.py --demo 119      用真实数据演示一次 (8 秒后退出)
  python overlay.py --png out.png   把最近一次建议渲染成图片, 不上屏 (离线检查用)
"""
import argparse
import ctypes
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from perf_runtime import configure_threads,Metrics,HEAVY_WORK
from scan_gate import PAGE_CLOSE_PROBES, ScanWindow
configure_threads()
METRICS=Metrics('overlay')

for _s in (sys.stdout, sys.stderr):      # pythonw 下 stdout 是 None
    if _s is not None:
        try:
            _s.reconfigure(encoding='utf-8')
        except (AttributeError, ValueError):
            pass
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)   # 物理像素, 和截屏坐标一致
except Exception:
    pass

import mss
from runtime_paths import node_executable

import panel_compact
import panel_render
import panel_design
from panel_design import POPUP_HEIGHT, HEIGHT, STRATEGY_HEIGHT
from panel_phase_views import draft_page_count
from live_advisor import ADVICE, STOP
from win_overlay import (DraftWindow, Panel, choice_visibility_occlusions, find_game,
                         foreground, foreground_target, passive_choice_target, _window_pid, pump)
from overlay_policy import DisplayPolicy, JsonTail, panel_scale
from overlay_hotkey import GameHotkey, read_key
from client_playbooks import champion_routes, personal_revision, DraftChoice
from playbook_overlay import (GamePreferences, PlaybookHUD, ScoreboardProbe, guide_scene,
                              read_game_settings, scoreboard_visible, wait_tab_edge)
from choice_square_light import DEFAULT_STYLE as CLIP_STYLE
from choice_glow_hud import (ChoiceLights, PRESENT_FRAME_SECONDS, PRESENT_IDLE_SECONDS,
                             recommendations as glow_recommendations, same_confirmed_layout_hand)
from choice_hover import ChoiceHover, game_cursor, hovered_card
from choice_results import current_offer
from loading_card_readings import LoadingReadings
from game_status_badge import GameStatusBadge

OUT = os.path.dirname(ADVICE)
MODE_FLAG = os.path.join(OUT, 'overlay-mode.txt')
SELFCHECK_LOG = os.path.join(OUT, 'overlay.log')
# 面板形态: strip = 单行条状, 贴在卡片下方不遮卡 (默认); compact = 三行卡片;
# rich = 多给场次/选率/英雄平均/档位中位 + 分布条; simple = 只有名字/胜率/排名
STYLE = os.environ.get('LOL_PANEL_STYLE', 'card').strip().lower()
_candidate_cache={}


def fresh_candidate_event(event,hero_id,advise):
    """Recompute an old queued payload once with the installed data contract."""
    slots=event.get('slots') or []
    from data_snapshot import revision,resolve,period_revision
    active=resolve()[3]
    expected=active.get('manifestSha256')
    history=period_revision(active.get('patch'))
    meta=(event.get('winrate') or {}).get('meta') or {}
    if (expected and event.get('heroId')==hero_id and meta.get('manifestSha256')==expected
            and meta.get('periodComparisonVersion')==2 and meta.get('referenceRevision')==history
            and meta.get('rankPolicyVersion')==3
            and meta.get('rankPopulation')=='hero-rarity-non-low-sample-normal-pool-only'
            and meta.get('lowSampleRankPopulation')=='hero-rarity-all-observed-normal-pool'):
        return dict(event)
    try:
        key=(hero_id,json.dumps(slots,ensure_ascii=False),os.stat(advise).st_mtime_ns,revision(),history)
        if key not in _candidate_cache:
            result=subprocess.run([node_executable(),advise],input=json.dumps({'heroId':hero_id,'slots':slots},ensure_ascii=False),
                capture_output=True,text=True,encoding='utf-8',timeout=10,creationflags=0x08000000)
            if result.returncode:raise ValueError('candidate data unavailable')
            _candidate_cache[key]=json.loads(result.stdout)
            if len(_candidate_cache)>16:del _candidate_cache[next(iter(_candidate_cache))]
        out=dict(_candidate_cache[key])
        out.update(hero=event.get('hero') or out.get('heroName'),heroId=hero_id,slots=slots,
                   lv=event.get('lv'),gt=event.get('gt'),choiceReason=event.get('choiceReason'),headliner=event.get('headliner'))
        return dict(out)
    except (OSError,ValueError,subprocess.SubprocessError):
        return dict(event,statisticsCurrent=False)


def draw(ev, scale=1.0):
    if STYLE in ('card', 'side'):
        with METRICS.span('sidebar_render'):
            return panel_compact.render_card(ev, scale=scale)
    if STYLE == 'strip':
        return panel_compact.render_strip(ev, scale=scale)
    if STYLE == 'compact':
        return panel_compact.render_compact(ev, scale=scale)
    if STYLE == 'simple':
        return panel_render.render(ev)
    return panel_render.render_rich(ev)


def game_visible():
    """游戏前台且在屏幕上才贴窗；切到桌面/浏览器/DSH 一律不显示。"""
    try:
        return bool(foreground_target())
    except Exception:
        return False


def log(msg):
    line = f'[{time.strftime("%F %T")}] {msg}'
    print(line, flush=True)
    try:
        with open(SELFCHECK_LOG, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except OSError:
        pass


def display_allowed():
    """只有确认独占全屏时停用浮层。配置不可读时仍尝试显示。"""
    try:
        import game_cfg
        cfg = game_cfg.find_cfg()
        mode = game_cfg.read_mode(cfg) if cfg else None
        return mode != 0, mode
    except Exception:
        return True, None


def monitors():
    with mss.mss() as sct:
        return [dict(m) for m in sct.monitors[1:]]


def monitor_of_game(mons):
    _, rect = find_game()
    if not rect:
        return None
    cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
    for i, m in enumerate(mons):
        if m['left'] <= cx < m['left'] + m['width'] and m['top'] <= cy < m['top'] + m['height']:
            return i
    return None


_UNBOUND = object()


def choice_exit_pixels(capture, rect, frames, pressed):
    """Fast visual hide only. The detector independently watches the blue opener."""
    import numpy as np
    from PIL import Image
    from scan_flow import _title_ink

    # The chosen card may animate for another half second. Only sample
    # the title strip of the other cards, without reading text.
    left = rect[0] + frames[0][0]
    right = rect[0] + frames[-1][0] + frames[-1][2]
    top = rect[1] + min(y + round(h*.44) for _, y, _, h in frames)
    bottom = rect[1] + max(y + round(h*.515) for _, y, _, h in frames)
    if not (rect[0] <= left < right <= rect[2] and rect[1] <= top < bottom <= rect[3]):
        return False
    pixels = np.asarray(capture.grab(dict(left=left, top=top, width=right-left, height=bottom-top)))
    if pixels.shape[:2] != (bottom-top, right-left) or np.ptp(pixels[::12, ::12, 1]) < 24:
        return False  # Blank or incomplete capture is not evidence of dismissal.

    for i, (x, y, w, h) in enumerate(frames):
        if i == pressed:
            continue
        x += rect[0]-left
        y += rect[1]-top
        band = pixels[y+round(h*.44):y+round(h*.515), x+round(w*.12):x+round(w*.88), :3]
        if _title_ink(Image.fromarray(band[:, :, ::-1]).convert('L')) is not None:
            return False
    return True


def probe_choice_exit(target, frames, pressed, cancelled):
    """A card press only arms a bounded visual check. Never infer a held rune."""
    misses = 0
    try:
        with mss.MSS() as capture:
            for _ in range(8):
                if (cancelled.is_set() or foreground_target() != target
                        or ctypes.windll.user32.GetAsyncKeyState(0x09) & 0x8000):
                    return False
                gone = choice_exit_pixels(capture, target[1], frames, pressed)
                misses = misses + 1 if gone else 0
                if misses >= PAGE_CLOSE_PROBES:
                    return foreground_target() == target
                if cancelled.wait(.024):
                    break
    except (OSError, ValueError, RuntimeError, mss.exception.ScreenShotError):
        pass
    return False


def probe_choice_visibility(rect, frames, occlusions, inspect_lane, tail_occlusions=()):
    import choice_layout
    started = time.perf_counter()
    # The capture owns its GDI DC on the worker thread. A capture error
    # carries no evidence that the cards disappeared.
    try:
        with mss.MSS() as capture:
            if tail_occlusions:
                from scan_flow import page_frames
                found = page_frames(capture, rect, len(frames), occlusions, active_count=len(frames),
                                    tail_occlusions=tail_occlusions)
                present = len(found) == len(frames)
            else:
                present = choice_layout.still_visible(capture, rect, {'frames':frames}, occlusions, retain=True)
                if not present and occlusions:
                    from scan_flow import page_frames
                    found = page_frames(capture, rect, len(frames), occlusions, active_count=len(frames))
                    present = len(found) == len(frames)
            lane = choice_layout.captured_detail_lane(capture, rect, frames) if present and inspect_lane else None
        return present, lane, time.perf_counter()-started
    except (OSError, ValueError, RuntimeError, mss.exception.ScreenShotError):
        return None


def _is_ranked_event(ev):
    """True strictly for Ranked Solo/Duo (420) or Ranked Flex (440)."""
    if not isinstance(ev, dict):
        return False
    if ev.get('queueId') in (420, 440):
        return True
    draft = ev.get('draft')
    if isinstance(draft, dict):
        if draft.get('queueId') in (420, 440):
            return True
        bp = draft.get('bp')
        if isinstance(bp, dict) and bp.get('isRanked'):
            return True
    return False


class Shower:
    # Direct previews use the foreground. The live loop binds one verified owner per frame.
    frame_target = _UNBOUND
    settings = GamePreferences()
    draft_choice = None
    draft_route_ids = ()

    def owner_visible(self):
        return game_visible() if self.frame_target is _UNBOUND else bool(self.frame_target)

    def __init__(self, force_monitor=None):
        self.mons = monitors()
        self.primary = next((i for i, m in enumerate(self.mons) if m.get('is_primary')), 0)
        self.force = force_monitor
        self.panel = None
        self.last_idx = None
        self.mode = None
        self.choice_probe=None
        self.choice_probe_at=0
        self.choice_probe_misses=0
        self.choice_suspended=False
        self.choice_redraw=False
        self.choice_detail_lane=None
        self.comparison_panel=None
        self._choice_capture=None
        self._choice_probe_worker = self._pending_choice_probe = None
        self._exit_worker = self._exit_job = None
        self._card_button_down = False
        self.choice_layout_key = None
        self.measured_choice = None
        self.choice_glow = ChoiceLights(log)
        self.choice_hover = ChoiceHover(log)
        self.choice_glow_input = None
        self.guide_probe_key = None
        self.guide_probe_at = 0
        self.guide_frames = None
        self.loading_event = None
        self.loading_hero_table = None
        self.loading_readings = LoadingReadings(log)
        self.draft_event = self.draft_panel = self.draft_frames = None
        self.draft_layout = self.draft_painted = None
        self.draft_slot_layout = None
        self.draft_art = None
        self.draft_right = self.draft_right_key = None
        self.draft_route = 0
        self.draft_bench_open = False
        self.ranked_stats = None
        self.ranked_bp_left = self.ranked_bp_right = None
        self.ranked_bp_key = None
        self.ranked_loading_windows = [None, None]
        self.ranked_loading_key = None
        self.ranked_tab_panel = None
        self.ranked_tab_key = None
        self.visit = None
        self.dismissed_views = {}

    def paint_panel(self,panel,image,hotspots=None,*,retained=False):
        from PIL import Image, ImageDraw
        from panel_tactical import dismiss_glyph

        view=panel.view_kind
        if view in self.dismissed_views and self.dismissed_views[view]==self.visit:
            panel.hide()
            return False
        panel.display_visit=self.visit
        rect=getattr(panel,'target_rect',None)
        scale=(rect[3]-rect[1])/1080 if rect else 1
        size=max(14,min(image.height,round(24*scale)))
        if view == 'draft':
            image=image.copy()
            close_left = image.width-size-3
            bounds=(close_left,2,close_left+size,size+2)
        else:
            # Preserve the existing layout's text. The button sits in its own
            # short tab at the upper right of the rendered module.
            face=Image.new('RGBA',(image.width+size,image.height))
            face.alpha_composite(image)
            bounds=(image.width,0,face.width,size)
            ImageDraw.Draw(face).rounded_rectangle((image.width,1,face.width-1,size-1),
                                                  radius=max(2,size//6),fill=(16,24,35,255),
                                                  outline=(113,101,77,255))
            image=face
        dismiss_glyph(image,bounds)
        if retained:
            return panel.update_retained_image(image)
        return panel.show_image(image,hotspots={**(hotspots or {}),'dismiss':bounds})

    def consume_actions(self,panel):
        actions = panel.take_actions()
        if 'dismiss' in actions:
            self.dismissed_views[panel.view_kind]=panel.display_visit
            panel.hide()
            if panel.view_kind == 'inline' and self.mode == 'pick' and self.panel:
                self.panel.hide()
            if panel.view_kind == 'draft':
                self.hide_draft()
        elif actions and self.mode == 'draft' and self.draft_event:
            key=actions[-1]
            if key.startswith('draft-route-'):
                index = int(key.removeprefix('draft-route-'))
                hero = (self.draft_event.get('draft') or {}).get('selfChampionId')
                if (not self.draft_right_key or self.draft_right_key[0] != hero
                        or not 0 <= index < len(self.draft_route_ids)):
                    return
                self.draft_route = index
                self.draft_choice = DraftChoice(hero, self.draft_route_ids[index], time.time())
            elif key == 'draft-bench-toggle':
                self.draft_bench_open=not getattr(self,'draft_bench_open',False)
            else:
                return
            self.refresh_draft(force=True)

    def guide_choice_frames(self, panel, count, epoch):
        from scan_flow import page_frames
        key = (panel.target_hwnd, tuple(panel.target_rect), count, epoch)
        now = time.monotonic()
        if key != self.guide_probe_key or now >= self.guide_probe_at:
            try:
                active = len(self.guide_frames) if key == self.guide_probe_key and self.guide_frames else None
                occlusions, tails = choice_visibility_occlusions()
                self.guide_frames = page_frames(self.choice_capture(), panel.target_rect, preferred=count,
                                                occlusions=occlusions, active_count=active, tail_occlusions=tails)
            except (OSError, ValueError, RuntimeError):
                self.guide_frames = None
            self.guide_probe_key, self.guide_probe_at = key, now+.22
        return self.guide_frames

    def choice_capture(self):
        if self._choice_capture is None:self._choice_capture=mss.mss()
        return self._choice_capture

    def reroll_layout(self, geometry_key, rect, heights):
        """Reuse only card positions from this offer, after checking its live rails."""
        if not self.measured_choice or self.measured_choice[0] != geometry_key:
            return None
        import choice_layout
        frames = self.measured_choice[1]
        capture = self.choice_capture()
        with METRICS.span('reroll_geometry_probe'):
            occlusions, tails = choice_visibility_occlusions()
            if tails:
                from scan_flow import page_frames
                visible = len(page_frames(capture, rect, len(frames), occlusions, active_count=len(frames),
                                          tail_occlusions=tails)) == len(frames)
            else:
                visible = choice_layout.still_visible(capture, rect, {'frames': frames}, occlusions, retain=True)
            if not visible:
                return None
            self.choice_detail_lane = choice_layout.captured_detail_lane(capture, rect, frames)
            return choice_layout.place_footers(frames, (rect[2]-rect[0], rect[3]-rect[1]), heights)

    def close_capture(self):
        self.cancel_exit_probe()
        if self._exit_worker is not None:
            self._exit_worker.shutdown(cancel_futures=True)
            self._exit_worker = None
        if self._choice_probe_worker is not None:
            self._choice_probe_worker.shutdown(cancel_futures=True)
            self._choice_probe_worker = self._pending_choice_probe = None
        if self._choice_capture is not None:
            self._choice_capture.close();self._choice_capture=None
        stats_svc = getattr(self, 'ranked_stats', None)
        if stats_svc is not None:
            stats_svc.close()
            self.ranked_stats = None

    def panel_for(self):
        target = foreground_target() if self.frame_target is _UNBOUND else self.frame_target
        idx = self.force
        if target and self.force is None:
            _, rect, _ = target
            cx,cy = (rect[0]+rect[2])/2,(rect[1]+rect[3])/2
            idx = next((i for i,m in enumerate(self.mons) if m['left'] <= cx < m['left']+m['width'] and m['top'] <= cy < m['top']+m['height']), idx)
        elif not target and idx is None:
            idx = monitor_of_game(self.mons)
        if idx is None:
            idx = self.primary
        if self.panel is None:
            self.panel = Panel(self.mons[idx], log_path=SELFCHECK_LOG)
            log(f'面板窗口已创建: 屏幕 {idx + 1} ({self.mons[idx]["width"]}x{self.mons[idx]["height"]})')
        elif idx != self.last_idx:
            self.panel.mon = self.mons[idx]
            log(f'游戏换了屏幕, 面板改到屏幕 {idx + 1}')
        self.last_idx = idx
        if target:
            self.panel.target_hwnd, self.panel.target_rect, self.panel.target_kind = target
        return self.panel

    def scale(self, height=342, width=430, view=None):
        mon = self.mons[self.last_idx or 0]
        return panel_scale(mon, getattr(self.panel, 'target_rect', None),
                           getattr(self.panel, 'target_kind', 'game'), height, width,view)

    def content_scale(self, state, event):
        width, height = panel_design.layout_spec(state, event)
        return self.scale(height, width,state)

    def show(self, ev, *, retry_footer=False, resume_choice_entry=False):
        if not self.owner_visible():
            return False
        p = self.panel_for()
        count=4 if len(ev.get('slots') or [])==4 else 3
        self.inline_placed=False
        p.inline_anchor=None
        mini=getattr(self,'comparison_panel',None)
        if getattr(p,'target_kind',None)=='game':
            try:
                from PIL import Image
                import choice_layout
                l,t,r,b=p.target_rect
                proposal=choice_layout.viewport_frames(r-l,b-t,count)
                from card_presets import footer_height, official_cards, selected as card_style
                style = card_style()
                headliner = ev.get('headliner') or {}
                build = headliner.get('gameBuild')
                rows = panel_design.normalize(ev, 'popup')['rows']
                self.choice_glow_input = (ev, rows)
                observed = 'choiceComplete' in ev
                heights = tuple(footer_height(row['id'], build) for row in rows)
                measure_live = (build not in official_cards()['reviewedBuilds'] and
                                any(h is None and row['id'] is not None for h, row in zip(heights, rows)))
                key = (ev.get('offerId'), p.target_hwnd, tuple(p.target_rect), build, heights, style,
                       ev.get('heroId'), ev.get('showCardChampionPortrait'),
                       tuple(tuple(slot) for slot in ev.get('slots') or ()))
                same_cards = self.mode == 'pick' and key == self.choice_layout_key
                if same_cards and self.choice_suspended:
                    return False
                previous = self.choice_probe if same_cards else None
                geometry_key = (ev.get('offerId'), p.target_hwnd, tuple(p.target_rect), count)
                if previous is None:
                    if not resume_choice_entry:
                        if self.mode == 'pick' and same_confirmed_layout_hand(self.choice_layout_key, key):
                            self.choice_glow.keep_during_layout()
                        else:
                            self.choice_glow.hide()
                    self.choice_hover.hide()
                    self.choice_probe_misses = 0
                    self.choice_suspended=False
                    self.choice_detail_lane=None
                if not same_cards and (p.visible or (mini and mini.visible)):
                    if mini: mini.hide()
                    p.hide()
                    try:
                        ctypes.windll.dwmapi.DwmFlush()
                    except (OSError, AttributeError):
                        pass
                measure_again = (previous and previous.get('needsFooterProbe') and not self.choice_detail_lane
                                 and (retry_footer or self.choice_redraw))
                if previous and ('footerHeights' in previous or self.choice_detail_lane) and not measure_again:
                    layout = previous
                elif not measure_live and geometry_key[0] and (layout := self.reroll_layout(geometry_key, p.target_rect, heights)):
                    METRICS.count('reroll_geometry_reused')
                else:
                    with METRICS.span('card_frame_capture'):
                        grab = self.choice_capture().grab({'left':l,'top':t,'width':r-l,'height':b-t})
                        frame = Image.frombytes('RGB', grab.size, grab.rgb)
                    with METRICS.span('card_locate'):
                        layout = choice_layout.locate(frame, expected_count=count, footer_heights=heights)
                        if geometry_key[0] and layout and layout.get('footerHeights'):
                            self.measured_choice = geometry_key, layout['frames']
                        frames = layout['frames'] if layout else proposal
                        self.choice_detail_lane=choice_layout.detail_lane(frame.size,frames,
                            lambda x,y,right: frame.crop((x,y,right,y+1)))
                        if layout and measure_live:
                            if self.choice_detail_lane:
                                layout['needsFooterProbe'] = True
                            else:
                                if measure_again and previous['frames'] == frames:
                                    layout = previous  # Preserve per-card offsets and scale while probing the gaps.
                                layout = choice_layout.fit_live_footers(frame, layout, rows, style)
                        elif self.choice_detail_lane and layout is None:
                            layout={'frames':proposal,'frameSize':list(frame.size),'bands':None}
                self.choice_probe=layout
                self.choice_layout_key = key
                self.choice_redraw=False
                if layout and self.choice_detail_lane == 'below':
                    layout=choice_layout.detail_layout(layout)
                elif self.choice_detail_lane == 'blocked':
                    layout=None
                if observed and layout and layout.get('bands'):
                    bands = [band if row['id'] is not None else None for band, row in zip(layout['bands'], rows)]
                    layout = dict(layout, bands=bands if any(bands) else None)
                if self.choice_probe is None:
                    log('原生卡内部位置尚未确认')
                if layout and self.owner_visible():
                    if layout.get('bands'):
                        with METRICS.span('inline_render'):
                            if self.choice_detail_lane:
                                image,anchor=choice_layout.render(ev,layout)
                            else:
                                image,anchor=choice_layout.render_presets(layout,rows,style,rank_above=True)
                        if mini is None:
                            mini=Panel(p.mon,log_path=SELFCHECK_LOG)
                            self.comparison_panel=mini
                        mini.mon=p.mon;mini.target_hwnd=p.target_hwnd;mini.target_rect=p.target_rect;mini.target_kind=p.target_kind
                        mini.inline_anchor=anchor;mini.view_kind='inline'
                        self.inline_placed=bool(mini.show_image(image) and mini.visible)
                        if self.inline_placed:
                            text_at = time.time()
                    elif mini:
                        mini.hide()
                    ranks = None if self.choice_detail_lane else choice_layout.render_ranks(layout, rows)
                    if ranks:
                        digits, p.inline_anchor = ranks
                        p.view_kind = 'choice-ranks'
                        p.show_image(digits, persistent=True)
                    else:
                        p.hide()
                    self.mode='pick'
                    if self.inline_placed:
                        log(f"选卡统计：{count} 张，卡底档位={layout.get('footerHeights')}，"
                            f"详情显示位置={self.choice_detail_lane} 牌组={ev.get('offerId')} "
                            f"卡={[row['id'] for row in rows]} 文字提交时间={text_at:.3f}")
                    return True
            except (OSError,ValueError,ImportError,RuntimeError) as e:
                log('卡内位置未确认：'+type(e).__name__)
        if mini: mini.hide()
        p.hide()
        self.mode = 'pick'
        wr = ev.get('winrate') or {}
        log(f"显示面板: {ev.get('hero')} Lv{ev.get('lv')} {wr.get('tier')} "
            f"{[r['name'] for r in (wr.get('rows') or [])]}")
        return True

    def show_strategy(self, ev):
        if not self.owner_visible():
            return False
        mini=getattr(self,'comparison_panel',None)
        if mini:mini.hide()
        import panel_design
        if self.mode == 'draft': self.hide_draft()
        p = self.panel_for()
        p.inline_anchor=None
        p.view_kind='strategy'
        scale=self.content_scale('strategy',ev)
        if ev.get('choiceSlotCount') and getattr(p,'target_rect',None):
            from choice_layout import viewport_frames
            l,t,r,b=p.target_rect
            last,_,card_width,_=viewport_frames(r-l,b-t,ev['choiceSlotCount'])[-1]
            gap=max(8,round((r-l)*.014))
            gutter=r-l-last-card_width-2*gap
            if gutter<360*.45:
                self.hide()
                return True
            scale=min(scale,gutter/360)
        self.paint_panel(p,panel_design.render_strategy(ev, scale=scale))
        self.mode = 'strategy'
        return True

    def show_draft(self,ev):
        if not self.owner_visible():return False
        mini=getattr(self,'comparison_panel',None)
        if mini:mini.hide()
        p=self.panel_for();p.view_kind='draft'
        if p.target_kind != 'client':
            self.hide()
            return True
        self.draft_event=ev
        self.mode='draft'
        self.refresh_draft(force=True)
        return True

    def hide_draft_right(self):
        panel=getattr(self,'draft_right',None)
        if panel is not None and panel.desired:
            panel.hide()
        self.draft_right_key=None

    def refresh_draft_right(self, target, draft):
        from draft_sheet_views import render_right
        from data_snapshot import revision
        hero=draft.get('selfChampionId')
        if (not self.settings.draft_routes_enabled or not hero or draft.get('initialSelectionPending')
                or draft.get('opponentsVisible')):
            self.hide_draft_right()
            return
        l,t,r,b=target[1]
        scale=min((r-l)/1226,(b-t)/692)
        if scale < .45:
            self.hide_draft_right()
            return
        previous=getattr(self,'draft_right_key',None)
        version = revision(), personal_revision(hero)
        if previous is None or previous[0] != hero or previous[3:] != version:
            self.draft_route_ids = tuple(r['id'] for r in champion_routes(hero))
            choice = self.draft_choice
            if choice and (choice.hero != hero or choice.route not in self.draft_route_ids):
                choice = self.draft_choice = None
            self.draft_route = self.draft_route_ids.index(choice.route) if choice else 0
        key=(hero,target,getattr(self,'draft_route',0),*version)
        if previous==key and (self.draft_right_empty or self.draft_right.desired):
            return
        result=render_right(hero,key[2],scale)
        if not result:
            self.hide_draft_right()
            self.draft_right_key=key
            self.draft_right_empty=True
            return
        self.draft_right_empty=False
        image,controls=result
        if getattr(self,'draft_right',None) is None:
            self.draft_right=Panel(self.panel.mon,log_path=SELFCHECK_LOG)
        panel=self.draft_right
        panel.mon=self.panel.mon
        panel.target_hwnd,panel.target_rect,panel.target_kind=target
        panel.view_kind='draft-right'
        panel.inline_anchor=(r-l-image.width,round(34*scale))
        if panel.show_image(image,hotspots=controls):
            self.draft_right_key=key

    def _ranked_stats_service(self):
        svc = getattr(self, 'ranked_stats', None)
        if svc is None:
            from ranked_stats import RankedStatsService
            svc = self.ranked_stats = RankedStatsService()
        return svc

    def hide_ranked_bp(self):
        for attr in ('ranked_bp_left', 'ranked_bp_right'):
            panel = getattr(self, attr, None)
            if panel is not None and panel.desired:
                panel.hide()
        self.ranked_bp_key = None

    def hide_ranked_tab(self):
        panel = getattr(self, 'ranked_tab_panel', None)
        if panel is not None and panel.desired:
            panel.hide()
        self.ranked_tab_key = None

    def clear_ranked_loading(self):
        for window in getattr(self, 'ranked_loading_windows', ()) or ():
            if window is not None and window.desired:
                window.hide()
        self.ranked_loading_key = None

    def refresh_ranked_bp(self, target, ev, focused, *, force=False):
        """Render click-through outer Counter strips (and Flex teammate stats) in Ranked BP."""
        from ranked_bp_overlay import compute_strip_geometry, render_bp_counter_strip
        from ranked_counter import compute_bp_counters

        p = self.panel
        if p is not None and p.desired:
            p.hide()
        self.hide_draft_right()
        if getattr(self, 'draft_panel', None) and self.draft_panel.desired:
            self.draft_panel.hide()

        bp = (ev.get('draft') or {}).get('bp')
        if not focused or not target or target[2] != 'client' or not isinstance(bp, dict) or not bp.get('isRanked'):
            self.hide_ranked_bp()
            return

        bp_enabled = getattr(self.settings, 'ranked_bp_counter_enabled', True)
        stats_enabled = getattr(self.settings, 'ranked_stats_enabled', True) and not bp.get('anonymous')
        if not bp_enabled and not stats_enabled:
            self.hide_ranked_bp()
            return

        source = getattr(self.settings, 'ranked_counter_source', 'dual')
        counters = compute_bp_counters(bp, source=source) if bp_enabled else {
            'active': False, 'myTeam': [], 'theirTeam': [], 'source': source,
        }
        allies_stats = None
        if stats_enabled:
            sig = (bp.get('queueId'), tuple((s.get('cellId'), s.get('championId')) for s in bp.get('myTeam') or ()))
            snapshot = self._ranked_stats_service().request_champ_select(bp.get('queueId'), sig)
            if snapshot and snapshot.get('phase') == 'champ_select' and not snapshot.get('anonymous'):
                allies_stats = snapshot.get('allies')

        mon = p.mon if p is not None else self.mons[self.last_idx or 0]
        mon_rect = (mon['left'], mon['top'], mon['width'], mon['height'])
        stats_sig = tuple(
            (s.get('status'), s.get('tierLabel'), s.get('recentWinRate'), s.get('streakTag'))
            for s in (allies_stats or ())
        )
        key = (
            target, mon_rect, bp.get('queueId'), bp_enabled, stats_enabled, source,
            tuple(bp.get('bans') or ()),
            tuple((s.get('slot'), s.get('championId'), s.get('locked'), s.get('assignedPosition'))
                  for s in bp.get('myTeam') or ()),
            tuple((s.get('slot'), s.get('championId'), s.get('locked'))
                  for s in bp.get('theirTeam') or ()),
            stats_sig,
        )
        if not force and key == getattr(self, 'ranked_bp_key', None):
            return

        left_geo = compute_strip_geometry(mon, target[1], 'left', has_stats_header=bool(allies_stats))
        right_geo = compute_strip_geometry(mon, target[1], 'right', has_stats_header=False)
        left_img = render_bp_counter_strip(counters.get('myTeam') or [], left_geo, teammate_stats=allies_stats)
        right_img = render_bp_counter_strip(counters.get('theirTeam') or [], right_geo)

        for attr, view_name, img, geo in (
            ('ranked_bp_left', 'ranked-bp-left', left_img, left_geo),
            ('ranked_bp_right', 'ranked-bp-right', right_img, right_geo),
        ):
            panel = getattr(self, attr, None)
            if img is None:
                if panel is not None and panel.desired:
                    panel.hide()
                continue
            if panel is None:
                panel = Panel(mon, log_path=SELFCHECK_LOG, decorative=True)
                setattr(self, attr, panel)
            panel.mon = mon
            panel.target_hwnd, panel.target_rect, panel.target_kind = target
            panel.view_kind = view_name
            panel.inline_anchor = geo['anchor']
            panel.show_decoration(img)
        self.ranked_bp_key = key

    def refresh_ranked_loading(self, owner, ev, *, force=False):
        from ranked_stats_views import render_loading_ranked_row

        if not _is_ranked_event(ev) or not getattr(self.settings, 'ranked_stats_enabled', True):
            self.clear_ranked_loading()
            return
        rect = getattr(owner, 'target_rect', None)
        if not rect or rect[2] <= rect[0] or rect[3] <= rect[1]:
            self.clear_ranked_loading()
            return
        sig = (owner.target_hwnd, ev.get('queueId'), ev.get('heroId'))
        snapshot = self._ranked_stats_service().request_match(sig, self_champion_id=ev.get('heroId'))
        if not snapshot or snapshot.get('phase') != 'match':
            return
        teams = (snapshot.get('teamOne') or [], snapshot.get('teamTwo') or [])
        if not any(teams):
            return
        card_rows = (ev.get('loadingRoster') or {}).get('cardRows') or ()
        card_rows_sig = tuple(tuple(row) for row in card_rows) if len(card_rows) == 2 else ()
        stats_sig = tuple(
            tuple((p.get('championId'), p.get('position'), p.get('status'), p.get('tierLabel'), p.get('recentWinRate')) for p in side)
            for side in teams
        )
        key = (owner.target_hwnd, tuple(rect), card_rows_sig, stats_sig)
        if not force and key == getattr(self, 'ranked_loading_key', None):
            return
        width, height = rect[2] - rect[0], rect[3] - rect[1]
        windows = getattr(self, 'ranked_loading_windows', None)
        if windows is None:
            windows = self.ranked_loading_windows = [None, None]
        for idx, team in enumerate(teams):
            row_ids = list(card_rows[idx]) if len(card_rows) == 2 and len(card_rows[idx]) == 5 else None
            rendered = render_loading_ranked_row(team, width, height, idx, card_row=row_ids)
            window = windows[idx]
            if rendered is None:
                if window is not None and window.desired:
                    window.hide()
                continue
            image, anchor = rendered
            if window is None:
                window = windows[idx] = Panel(owner.mon, log_path=SELFCHECK_LOG, decorative=True)
            window.mon = owner.mon
            window.target_hwnd, window.target_rect, window.target_kind = owner.target_hwnd, rect, 'game'
            window.view_kind = 'ranked-loading'
            window.inline_anchor = anchor
            window.show_decoration(image)
        self.ranked_loading_key = key

    def refresh_ranked_tab(self, owner, state, focused, tab_held, *, fresh=True):
        from ranked_stats_views import render_tab_ranked_board

        if (not focused or not tab_held or not fresh
                or not getattr(self.settings, 'ranked_stats_enabled', True)
                or not _is_ranked_event(state)
                or state.get('state') not in ('in_game', 'death')):
            self.hide_ranked_tab()
            return
        rect = getattr(owner, 'target_rect', None)
        if not rect or rect[2] <= rect[0] or rect[3] <= rect[1]:
            self.hide_ranked_tab()
            return
        sig = (owner.target_hwnd, state.get('queueId'), state.get('heroId'))
        snapshot = self._ranked_stats_service().request_match(sig, self_champion_id=state.get('heroId'))
        if not snapshot or snapshot.get('phase') != 'match':
            return
        team_one = snapshot.get('teamOne') or []
        team_two = snapshot.get('teamTwo') or []
        if not team_one and not team_two:
            return
        stats_sig = tuple(
            tuple((p.get('championId'), p.get('status'), p.get('tierLabel'), p.get('recentWinRate')) for p in side)
            for side in (team_one, team_two)
        )
        key = (owner.target_hwnd, tuple(rect), state.get('queueId'), stats_sig)
        panel = getattr(self, 'ranked_tab_panel', None)
        if key == getattr(self, 'ranked_tab_key', None) and panel is not None and panel.visible:
            return
        rendered = render_tab_ranked_board(
            team_one, team_two, rect[2] - rect[0], rect[3] - rect[1],
            queue_id=state.get('queueId') or snapshot.get('queueId'),
        )
        if rendered is None:
            self.hide_ranked_tab()
            return
        image, anchor = rendered
        if panel is None:
            panel = self.ranked_tab_panel = Panel(owner.mon, log_path=SELFCHECK_LOG, decorative=True)
        panel.mon = owner.mon
        panel.target_hwnd, panel.target_rect, panel.target_kind = owner.target_hwnd, rect, 'game'
        panel.view_kind = 'ranked-tab'
        panel.inline_anchor = anchor
        if panel.show_decoration(image):
            self.ranked_tab_key = key

    def draft_rail_event(self, event):
        return {**event,'draftBenchOpen':getattr(self,'draft_bench_open',False)}

    def hide_draft(self):
        if self.mode == 'draft' and self.panel is not None and self.panel.desired:
            self.panel.hide()
        self.hide_draft_right()
        self.hide_ranked_bp()
        panel = getattr(self, 'draft_panel', None)
        if panel is not None and panel.desired:
            panel.hide()
        initial_cards = getattr(self, 'draft_initial', None)
        if initial_cards is not None:
            initial_cards.reset()
        self.draft_event = self.draft_frames = None
        self.draft_layout = self.draft_painted = None
        self.draft_slot_layout = None
        self.draft_art = None

    def refresh_initial_draft(self, owner, target, draft, now, focused):
        from initial_draft_cards import InitialDraftCards

        if getattr(self, 'draft_initial', None) is None:
            self.draft_initial = InitialDraftCards(log)
        cards = self.draft_initial
        choices = tuple(draft.get('initialChoices') or ())
        if focused:
            readings = cards.find(target, choices, self.choice_capture, now=now,
                                  read_titles=draft.get('readInitialTitles') is True)
        elif cards.scope == (target, tuple(sorted(choices))):
            readings = cards.painted
        else:
            cards.reset()
            readings = None
        self.draft_layout = self.draft_frames = self.draft_painted = self.draft_art = None
        if readings:
            if self.draft_panel is None:
                self.draft_panel = Panel(owner.mon, log_path=SELFCHECK_LOG, decorative=True)
            panel = self.draft_panel
            panel.mon = owner.mon
            panel.target_hwnd, panel.target_rect, panel.target_kind = target
            panel.view_kind = 'draft-bench'
            image, anchor = readings
            if getattr(panel, 'initial_card_image', None) is not image or not panel.visible:
                panel.inline_anchor = anchor
                attached = panel.show_decoration(image)
                panel.initial_card_image = image if attached else None
        elif self.draft_panel and self.draft_panel.desired:
            self.draft_panel.hide()

    def refresh_draft(self, *, force=False):
        from PIL import Image
        from draft_attached import bench_can_attach, bench_leader, render_bench, render_rail
        from draft_bench_geometry import bench_slots

        p = self.panel
        ev = self.draft_event
        if not ev or self.dismissed_views.get('draft', object()) == self.visit:
            self.hide_draft()
            return
        target = foreground_target() if self.frame_target is _UNBOUND else self.frame_target
        if not target or target[0] != p.target_hwnd or target[2] != 'client':
            if self.draft_panel and self.draft_panel.desired:
                self.draft_panel.hide()
            self.hide_draft_right()
            self.hide_ranked_bp()
            self.draft_frames = self.draft_painted = None
            initial_cards = getattr(self, 'draft_initial', None)
            if initial_cards is not None:
                initial_cards.reset()
            return
        now = time.monotonic()
        focused = self.frame_target is _UNBOUND or target[0] == foreground()
        draft = ev.get('draft') or {}
        bp = draft.get('bp')
        if isinstance(bp, dict) and bp.get('isRanked'):
            self.refresh_ranked_bp(target, ev, focused, force=force)
            return
        self.hide_ranked_bp()
        if draft.get('initialSelectionPending'):
            if p.desired:
                p.hide()
            self.hide_draft_right()
            self.refresh_initial_draft(p, target, draft, now, focused)
            return
        if not draft.get('selfChampionId'):
            self.hide_draft()
            return
        initial_cards = getattr(self, 'draft_initial', None)
        if initial_cards is not None and initial_cards.scope is not None:
            if self.draft_panel and self.draft_panel.desired:
                self.draft_panel.hide()
            initial_cards.reset()
        rank_enabled = self.settings.draft_rank_enabled
        frame_width = self.settings.draft_rank_frame_width if self.settings.draft_rank_frame else 0
        bench = tuple(draft.get('bench') or ()) if rank_enabled or frame_width else ()
        l,t,r,b = target[1]
        width,height = r-l,b-t
        p.target_rect = target[1]
        scale = self.content_scale('draft',ev)
        rail_width = round(360*scale)
        safe_rail = (abs(round(720*scale)-height) <= 1
                     and l-p.mon['left'] >= rail_width
                     and p.mon['top'] <= t and b <= p.mon['top']+p.mon['height']
                     and r <= p.mon['left']+p.mon['width'])
        self.refresh_draft_right(target,draft)
        # Only calibrate the chrome when the viewport changes. The session
        # supplies the ordered hero IDs whether their tiles are dimmed or not.
        viewport = (target[0], width, height)
        cached = self.draft_slot_layout
        if bench and (not cached or cached[0] != viewport or (focused and not cached[2])):
            frames = bench_slots(width,height)
            if focused and frames and HEAVY_WORK.allow():
                try:
                    shot = self.choice_capture().grab(
                        {'left':l,'top':t,'width':width,'height':max(1,round(height*.10))})
                    strip = Image.frombytes('RGB',shot.size,shot.rgb)
                    measured = bench_slots(width,height,strip)
                    if measured and bench_can_attach(measured,height):
                        frames = measured
                except (OSError,ValueError,RuntimeError):
                    pass
            cached = self.draft_slot_layout = (viewport,frames,focused)
        frames = cached[1][:len(bench)] if bench else ()
        self.draft_frames = frames if len(frames) == len(bench) and bench_can_attach(frames,height) else None
        attached = bool(self.draft_frames)
        # A disabled corner rank must not reappear in the rail on narrow clients.
        fallback = bench if rank_enabled and not attached else ()
        layout = (bool(fallback),safe_rail,target,scale)
        if not self.settings.draft_team_enabled:
            # Keep the bench and route panel attached to the same client.
            if p.desired:
                p.hide()
            self.draft_layout = None
        elif force or layout != self.draft_layout or not p.desired:
            p.inline_anchor = (-rail_width,0) if safe_rail else None
            from draft_sheet_views import rune_controls
            displayed=self.draft_rail_event(ev)
            image=render_rail(displayed,scale,bench_fallback=fallback)
            controls=rune_controls(scale,bench=bool(fallback))
            self.paint_panel(p,image,controls)
            self.draft_layout = layout
        if not attached:
            if self.draft_panel and self.draft_panel.desired:
                self.draft_panel.hide()
            self.draft_painted = None
            return
        leader = bench_leader(bench)
        key = (bench,self.draft_frames,leader,height,rank_enabled,frame_width)
        if (force or key != self.draft_painted or not self.draft_panel
                or not self.draft_panel.desired or self.draft_panel.target_rect != target[1]):
            if self.draft_panel is None:
                self.draft_panel = Panel(p.mon,log_path=SELFCHECK_LOG,decorative=True)
            panel = self.draft_panel
            panel.mon = p.mon
            panel.target_hwnd,panel.target_rect,panel.target_kind = target
            panel.view_kind = 'draft-bench'
            if not self.draft_art or self.draft_art[0] != key:
                self.draft_art = (key, *render_bench(bench,self.draft_frames,leader,height,
                                                     rank_enabled=rank_enabled,frame_width=frame_width))
            panel.initial_card_image = None
            _, image, anchor = self.draft_art
            panel.inline_anchor = anchor
            if panel.show_decoration(image):
                self.draft_painted = key

    def show_loading(self, ev):
        """Attach historical readings to confirmed loading cards."""
        is_ranked_mode = _is_ranked_event(ev)
        if is_ranked_mode:
            if not getattr(self.settings, 'ranked_stats_enabled', True):
                self.clear_loading()
                return True
        elif not self.settings.loading_stats_enabled:
            self.clear_loading()
            return True
        if not self.owner_visible():
            return False
        if self.mode != 'loading':
            self.hide()
        owner = self.panel_for()
        self.mode = 'loading'
        rect = getattr(owner, 'target_rect', None)
        if getattr(owner, 'target_kind', None) != 'game' or not rect or rect[2] <= rect[0] or rect[3] <= rect[1]:
            self.clear_loading()
            return True
        self.loading_event = ev
        if is_ranked_mode:
            if getattr(self, 'loading_readings', None):
                self.loading_readings.hide()
            self.refresh_ranked_loading(owner, ev, force=True)
            return True
        self.clear_ranked_loading()
        if not self.settings.loading_stats_enabled:
            if getattr(self, 'loading_readings', None):
                self.loading_readings.hide()
            return True
        from player_overview import snapshot
        self.loading_hero_table = snapshot().get('rows') or {}
        self.loading_readings.refresh(owner, ev, self.choice_capture, Panel, time.monotonic(),
                                      force=True, table=self.loading_hero_table)
        return True

    def clear_loading(self):
        if getattr(self, 'loading_readings', None):
            self.loading_readings.hide()
        self.clear_ranked_loading()
        self.loading_event = self.loading_hero_table = None

    def hide(self, *, suspend_choice_entry=False, detector_evidence_at=None):
        self.cancel_exit_probe()
        self.hide_draft()
        self.clear_loading()
        self.hide_ranked_tab()
        mini=getattr(self,'comparison_panel',None)
        if mini:mini.hide()
        if self.panel is not None:
            self.panel.hide()
        self.choice_probe = None
        self.choice_probe_misses = 0
        self.choice_suspended = False
        self.choice_redraw = False
        self.choice_detail_lane = None
        self.choice_layout_key = None
        glow = getattr(self, 'choice_glow', None)
        if glow:
            if suspend_choice_entry:
                glow.suspend_detection(evidence_at=detector_evidence_at)
            else:
                glow.hide()
        hover = getattr(self, 'choice_hover', None)
        if hover:hover.hide()
        self.choice_glow_input = None
        self.mode = None

    def retain_background(self, policy, now, guide):
        stage = policy.state.get('state')
        fresh = now - policy.state_at <= policy.STATE_TTL
        if self.mode == 'pick' and policy.retain_choice(now):
            for glow in self.choice_glow.slots:
                glow.hide_digit()
            panels = (self.panel, self.comparison_panel, *(glow.panel for glow in self.choice_glow.slots), guide.panel)
        elif (self.mode == 'draft' and self.draft_event and stage == 'champ_select'
              and fresh and self.panel.target_kind == 'client'):
            self.consume_actions(self.panel)
            if not self.draft_event or self.dismissed_views.get('draft', object()) == self.visit:
                return False
            right=getattr(self,'draft_right',None)
            if right and right.visible:self.consume_actions(right)
            panels = (self.panel, self.draft_panel, right)
        elif (self.mode == 'loading' and fresh and stage in ('loading', 'waiting')
              and self.panel.target_kind == 'game' and self.loading_event
              and self.loading_event.get('loadingRoster') == policy.state.get('loadingRoster')
              and self.loading_event.get('heroId') == policy.state.get('heroId')):
            panels = self.loading_readings.windows
        elif (fresh and self.mode == 'strategy' and self.panel.target_kind == 'game'
              and self.visit and self.visit[1] == policy.state.get('heroId') and policy.window != 'OPEN'
              and stage == 'in_game' and policy.manual):
            panels = (self.panel,)
        else:
            return False
        target = self.panel.target_hwnd
        visible = False
        for panel in panels:
            if panel is not None and panel.visible and panel.target_hwnd == target:
                if self.mode != 'draft' and (panel is self.panel or panel is self.comparison_panel):
                    self.consume_actions(panel)
                    if not panel.visible:
                        continue
                panel.tick(allow_background=True)
                visible = visible or panel.visible
        if visible and self.mode == 'draft':
            return self.refresh_retained_draft(policy.state)
        return visible

    def refresh_retained_draft(self, state):
        """Refresh confirmed LCU rows on the already placed bitmap, without a screen probe."""
        from draft_attached import render_rail
        from state_overlay import build_strategy_event

        old = self.draft_event
        previous, current = old.get('draft') or {}, state.get('draft') or {}
        hero_changed = old.get('heroId') != state.get('heroId')
        if not hero_changed and previous == current:
            return True
        initial = current.get('initialSelectionPending')
        fields = ('initialChoices', 'initialSelectionPending') if initial else ('bench', 'initialSelectionPending')
        if any(previous.get(key) != current.get(key) for key in fields):
            if self.draft_panel and self.draft_panel.desired:
                self.draft_panel.hide()
            self.draft_frames = self.draft_painted = self.draft_art = None
            if getattr(self, 'draft_initial', None):
                self.draft_initial.reset()
        p = self.panel
        if initial:
            if p.desired:
                p.hide()
            self.hide_draft_right()
            self.draft_event = {**old, 'draft': current}
            return bool(self.draft_panel and self.draft_panel.visible)
        if not current.get('selfChampionId'):
            self.hide_draft()
            return False
        if not self.settings.draft_team_enabled:
            if p.desired:
                p.hide()
            self.draft_event = {**old, 'draft': current, 'heroId': state.get('heroId')}
            if p.target_rect:
                self.refresh_draft_right((p.target_hwnd,p.target_rect,'client'),current)
            return bool((self.draft_panel and self.draft_panel.visible)
                        or (self.draft_right and self.draft_right.visible))
        if not p.visible:
            return bool(self.draft_panel and self.draft_panel.visible)
        if not p.backgrounded:
            return True  # Focus returned during tick. The foreground path handles this update.
        if hero_changed:
            ev = {**old, **build_strategy_event(state), 'pageIndex': 0}
        else:
            ev = dict(old)
        ev['draft'] = current
        scale = self.content_scale('draft',ev)
        bench = current.get('bench') or ()
        if not self.settings.draft_rank_enabled or (self.draft_panel and self.draft_panel.visible):
            bench = ()
        image = render_rail(self.draft_rail_event(ev), scale, bench_fallback=bench)
        if not self.paint_panel(p, image, retained=True):
            return False
        self.draft_event = ev
        if p.target_rect:
            self.refresh_draft_right((p.target_hwnd,p.target_rect,'client'),current)
        return True

    def cancel_exit_probe(self):
        if getattr(self, '_exit_job', None):
            self._exit_job[1].set()
            self._exit_job = None

    def suspend_choice_panels(self):
        self.panel.hide()
        self.choice_glow.hide()
        self.choice_hover.hide()
        self.choice_suspended = True
        if self.comparison_panel:
            self.comparison_panel.hide()

    def tick_choice_press(self, target, keys, now):
        layout = self.choice_probe
        if (not keys or not target or target[2] != 'game' or self.mode != 'pick'
                or self.choice_suspended or not layout or len(layout['frames']) not in (3, 4)
                or (self.panel.target_hwnd, self.panel.target_rect) != target[:2]):
            self.cancel_exit_probe()
            self._card_button_down = False
            return
        down = bool(keys(0x01) & 0x8000)
        pressed = down and not self._card_button_down
        self._card_button_down = down
        if self._exit_job:
            result, _, old_layout, visit, owner, started = self._exit_job
            if old_layout is not layout or visit != self.visit or owner != target or now-started > .5:
                self.cancel_exit_probe()
            elif result.done():
                self._exit_job = None
                if result.result():
                    # A normal probe taken before the click must not revive the
                    # old hand. Leave recognition, offer identity and audio dedup intact.
                    self._pending_choice_probe = None
                    self.choice_probe_at = now
                    self.choice_probe_misses = 0
                    self.suspend_choice_panels()
                    METRICS.record('choice_press_to_hide', now-started)
                    log(f'卡面按下后连续确认其余标题消失，已暂时撤框，耗时 {round((now-started)*1000)} ms')
                    return
        if pressed and self._exit_job is None and HEAVY_WORK.allow():
            frames = tuple(layout['frames'])
            lane = hovered_card(frames, game_cursor(target[1]))
            if lane is None:
                return
            if self._exit_worker is None:
                self._exit_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='choice-exit')
            cancelled = Event()
            job = self._exit_worker.submit(probe_choice_exit, target, frames, lane, cancelled)
            self._exit_job = (job, cancelled, layout, self.visit, target, now)

    def tick_choice_visibility(self):
        panel = self.panel
        layout = self.choice_probe
        visit = self.visit
        target = (panel.target_hwnd, panel.target_rect)
        if self._pending_choice_probe:
            future, old_layout, old_visit, old_target, inspect_lane = self._pending_choice_probe
            if not future.done():
                return
            self._pending_choice_probe = None
            if old_layout is layout and old_visit == visit and old_target == target:
                result = future.result()
                if result is not None:
                    present, lane, elapsed = result
                    METRICS.record('card_visible_probe',elapsed)
                    self.choice_probe_misses = 0 if present else self.choice_probe_misses + 1
                    if present:
                        if self.choice_suspended:
                            self.choice_suspended = False
                            self.choice_redraw = True
                        if inspect_lane and lane != self.choice_detail_lane:
                            self.choice_detail_lane = lane
                            self.choice_redraw = True
                    elif self.choice_probe_misses >= PAGE_CLOSE_PROBES and not self.choice_suspended:
                        self.suspend_choice_panels()
                        log('连续确认原生选卡框消失，候选数据已隐藏')
        now = time.monotonic()
        if now-self.choice_probe_at <= .18 or not target[1]:
            return
        self.choice_probe_at = now
        if self._choice_probe_worker is None:
            self._choice_probe_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='choice-probe')
        inspect_lane = bool(self.choice_layout_key)
        occlusions, tails = choice_visibility_occlusions()
        future = self._choice_probe_worker.submit(probe_choice_visibility, target[1],
            tuple(layout['frames']), occlusions, inspect_lane, tails)
        self._pending_choice_probe = (future, layout, visit, target, inspect_lane)

    def tick(self, focused=True):
        METRICS.flush()
        if self.panel is not None:
            if HEAVY_WORK.allow() and self.mode=='pick' and self.choice_probe:
                self.tick_choice_visibility()
            self.panel.tick(allow_background=not focused)
            if focused or (self.mode in ('draft','strategy') and self.panel.target_kind == 'client'):
                self.consume_actions(self.panel)
            if self.mode == 'loading' and self.loading_event and self.panel.target_kind == 'game':
                if _is_ranked_event(self.loading_event):
                    self.refresh_ranked_loading(self.panel, self.loading_event)
                    for window in getattr(self, 'ranked_loading_windows', ()) or ():
                        if window and window.desired:
                            window.tick(allow_background=not focused)
                else:
                    self.loading_readings.refresh(self.panel, self.loading_event, self.choice_capture,
                                                  Panel, time.monotonic(), table=self.loading_hero_table)
                    for window in self.loading_readings.windows:
                        if window and window.desired:
                            window.tick(allow_background=not focused)
            if self.mode == 'draft' and self.draft_event:
                if self.draft_panel and self.draft_panel.desired:
                    self.draft_panel.tick(allow_background=not focused)
                right=getattr(self,'draft_right',None)
                if right and right.desired:
                    right.tick(allow_background=not focused)
                    self.consume_actions(right)
                for attr in ('ranked_bp_left', 'ranked_bp_right'):
                    bp_win = getattr(self, attr, None)
                    if bp_win and bp_win.desired:
                        bp_win.tick(allow_background=False)
                self.refresh_draft()
            tab_win = getattr(self, 'ranked_tab_panel', None)
            if tab_win and tab_win.desired:
                tab_win.tick(allow_background=False)
            mini=getattr(self,'comparison_panel',None)
            if mini:
                mini.tick(allow_background=not focused)
                if focused:
                    self.consume_actions(mini)
        else:
            pump(0.02)


def demo_event(hero_id):
    """用真实推荐入口 + 真实胜率数据造一次事件 (候选名字随手挑)。"""
    mvp = os.path.dirname(HERE)
    slots = [['命运之武器'], ['缩小射线'], ['珠光手镯']]
    inp = {'heroId': hero_id, 'slots': slots, 'liveData': None, 'riotId': None}
    p = subprocess.run([node_executable(), os.path.join(mvp, 'advise.js')], input=json.dumps(inp, ensure_ascii=False),
                       creationflags=0x08000000, capture_output=True, text=True, encoding='utf-8', timeout=20)
    if p.returncode != 0:
        raise SystemExit('advise.js 失败: ' + (p.stderr or '')[-500:])
    res = json.loads(p.stdout)
    res.update({'gt': 273, 'lv': 7, 'hero': res.get('heroName'), 'slots': slots})
    return res


def last_event(advice=ADVICE):
    ev = None
    try:
        with open(advice, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get('winrate'):
                    ev = e
    except OSError:
        pass
    return ev


def tail_event(advice=ADVICE):
    """文件里最后一条事件 (用来判断「现在是不是正开着一个选卡界面」)。"""
    last = None
    line = ''
    try:
        with open(advice, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    last = json.loads(line)
                except ValueError:
                    continue
    except OSError:
        return None
    return last


def start_offset():
    """启动位置 = 文件末尾。只处理启动之后写进来的建议; 绝不回放历史对局, 否则一启动就把上一局的面板贴到屏幕上。"""
    try:
        return os.path.getsize(ADVICE)
    except OSError:
        return 0


def recent_records(path):
    try:
        with open(path, 'rb') as stream:
            stream.seek(max(0, os.path.getsize(path) - 262144))
            for line in stream:
                try:
                    item = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(item, dict):
                    yield item
    except OSError:
        return


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--demo', type=int)
    ap.add_argument('--seconds', type=float, default=6.0, help='演示时显示几秒 (默认 6)')
    ap.add_argument('--png', help='把最近一次建议渲染成图片后退出')
    ap.add_argument('--monitor', type=int, default=0, help='显示器编号 (1=第一块屏); 默认跟着游戏')
    a = ap.parse_args()

    if a.png:
        ev = last_event()
        if not ev:
            raise SystemExit('advice.jsonl 里还没有带胜率的建议')
        img = draw(ev)
        img.save(a.png)
        print(f'已写出 {a.png} {img.size}', flush=True)
        return

    log('界面已加载: '+panel_design.UI_REVISION+' / '+os.path.abspath(panel_design.__file__))
    ok, mode = display_allowed()
    log('游戏显示模式：' + {0:'独占全屏，请在游戏中切换无边框', 1:'窗口', 2:'无边框'}.get(mode, '未确认，尝试显示'))
    forced = (a.monitor - 1) if a.monitor else None
    sh = Shower(forced)

    if a.demo is not None:
        sh.show(demo_event(a.demo))
        end = time.time() + a.seconds
        while time.time() < end:
            sh.tick()
            time.sleep(0.02)
        if sh.panel:
            sh.panel.close()
        sh.close_capture()
        return

    import state_overlay as st_mod
    policy = DisplayPolicy(log=log)
    advice_tail, state_tail = JsonTail(ADVICE), JsonTail(st_mod.STATES)
    detector_path = os.path.join(os.path.dirname(ADVICE), 'slot-log.jsonl')
    detector_tail = JsonTail(detector_path)
    from runtime_paths import PROBE
    hotkey_config = PROBE/'settings.json'
    guide = PlaybookHUD(log)
    status_badge = GameStatusBadge()
    game_window = ScanWindow(find_game, _window_pid, passive_choice_target)
    draft_window = DraftWindow()
    settings = sh.settings
    hotkey = GameHotkey(read_key(hotkey_config))
    next_hotkey_check = 0
    previous_page=GameHotkey('Ctrl+Alt+J',hotkey_id=0x4859)
    next_page=GameHotkey('Ctrl+Alt+L',hotkey_id=0x485A)
    page_index=0
    page_context=None
    last_tab = False
    scoreboard = ScoreboardProbe()
    tab_visit = 0
    state_visit = 0
    last_state = None
    manual_visit = 0
    now = time.time()
    state = tail_event(st_mod.STATES)
    if state and now - (state.get('wall') or 0) < 15:
        policy.update_state(state, state.get('wall') or now)
        last_state = policy.state.get('state')
    # A restart may resume only a fresh visual snapshot and statistics for its page.
    last_observation = None
    for record in recent_records(detector_path):
        if record.get('event') == 'choice_observation':
            last_observation = record
    if last_observation:
        policy.observe_choice(last_observation)
        if policy.offer_id and now-policy.window_at <= policy.OBSERVATION_TTL:
            for event in recent_records(ADVICE):
                policy.advice(event, now)
    last_signature = None
    previously_focused = False
    from choice_layout import LayoutRetry
    from data_snapshot import revision as data_revision,period_revision,resolve
    layout_retry=LayoutRetry()
    hotkey_logged = False
    mode_allowed, next_mode_check = ok, 0
    glow_deadline = None

    def sync_observations():
        for observation in detector_tail.read():
            was_gap = policy.choice_detection_gap
            invalidated = policy.observe_choice(observation)
            recovered = (was_gap and not policy.choice_detection_gap and not invalidated
                         and sh.choice_glow.detection_pause_at is not None)
            hide_choice = (invalidated and
                           (sh.mode in ('pick', 'playbook-pending') or sh.choice_glow.detection_pause_at is not None))
            if not recovered and not hide_choice:
                continue
            # A blocking render can leave both updates queued for the same tick.
            # Qualify by detector time while preserving the actual display clock.
            observed_at = time.monotonic() - max(0., time.time()-observation['t'])
            if recovered:
                sh.choice_glow.confirm_detection_recovery(evidence_at=observed_at)
            if hide_choice:
                sh.hide(suspend_choice_entry=policy.choice_detection_gap, detector_evidence_at=observed_at)
                guide.hide()

    def hold_detection_gap(target, focused, tab_down, now):
        if sh.choice_glow.detection_pause_at is None:
            return False
        if (not focused or not target or target[2] != 'game' or tab_down or not mode_allowed
                or policy.suppressed or policy.window != 'OPEN' or now-policy.window_at > policy.OBSERVATION_TTL
                or not policy.recommendation_visit.same_owner(target[0], policy.state.get('heroId'))):
            sh.choice_glow.hide()
            return False
        if not policy.choice_detection_gap:
            return False
        sh.choice_glow.suspend_detection()
        return sh.choice_glow.detection_pause_at is not None

    try:
        while not os.path.exists(STOP):
            tick_started = time.monotonic()
            sync_observations()
            if sh.panel is not None and sh.panel.disabled:
                log('面板显示自检失败，退出等待托管恢复')
                break
            now = time.time()
            if now >= next_hotkey_check:
                next_hotkey_check = now + 1
                configured = read_key(hotkey_config)
                settings = sh.settings = read_game_settings(hotkey_config)
                guide.apply_settings(settings)
                if sh.loading_event:
                    if _is_ranked_event(sh.loading_event):
                        if not settings.ranked_stats_enabled:
                            sh.clear_loading()
                    elif not settings.loading_stats_enabled:
                        sh.clear_loading()
                if configured != hotkey.label:
                    hotkey.close()
                    hotkey = GameHotkey(configured)
                    hotkey_logged = False
                    policy.revision += 1
            for event in advice_tail.read():
                previous_pick = policy.pick
                policy.advice(event, now)
                if previous_pick is not None and policy.pick is None and sh.mode == 'pick':
                    sh.hide()
                    guide.hide()
                if event.get('event') == 'game_end':
                    guide.identity = None
                    sh.draft_choice = None
                    status_badge.ended_at = now
            for event in state_tail.read():
                policy.update_state(event, now)
                if sh.draft_choice:
                    sh.draft_choice = sh.draft_choice.advance(event, now, policy.STATE_TTL)
                state_kind = policy.state.get('state')
                if state_kind != last_state:
                    if {state_kind, last_state} != {'loading', 'waiting'}:
                        state_visit += 1
                    if last_state == 'champ_select' and sh.mode == 'draft':
                        sh.hide()
                    last_state = state_kind
            front = foreground_target()
            in_match = policy.state.get('state') in ('loading', 'in_game', 'death')
            if policy.state.get('state') == 'champ_select' and now-policy.state_at <= policy.STATE_TTL:
                target = draft_window.resolve(front, tick_started)
            else:
                target = (front if front and front[2] == 'client' and not in_match
                          else game_window.resolve(front, tick_started))
            sh.frame_target = target
            focused = bool(target and target == front)
            if not focused or not settings.card_hover_blue_edge:
                sh.choice_hover.hide()
            focus_returned = focused and not previously_focused
            previously_focused = focused
            if target and target[2] == 'game' and now >= next_mode_check:
                mode_allowed = display_allowed()[0]
                next_mode_check = now+10
            key_state = ctypes.windll.user32.GetAsyncKeyState if focused else None
            held_tab = bool(focused and key_state(0x09) & 0x8000)
            live_route = (target and target[2] == 'game' and mode_allowed
                          and policy.state.get('state') in ('in_game', 'death')
                          and policy.state.get('gameMode') == 'KIWI'
                          and now-policy.state_at <= policy.STATE_TTL)
            tab_down = scoreboard.poll(target, live_route and focused and settings.tab_strip_enabled
                                       and not policy.suppressed, held_tab, sh.choice_capture, tick_started)
            tab_detected = time.monotonic() if tab_down and not last_tab else None
            sh.tick_choice_press(target, None if tab_down else key_state, tick_started)
            if not focused or tab_down:
                policy.recommendation_visit.block_pending_until_new_observation(now)
            if live_route:
                guide.sync_state(sh.panel_for(), policy.state, draft_choice=sh.draft_choice)
                sh.draft_choice = None
            if not live_route or not focused or policy.suppressed:
                guide.invalidate_tab()
            status_badge.set_route(guide.status_route() if live_route else None)
            status_badge.update(target, policy, now, mode_allowed, focused=focused,
                                progress=guide.progress if live_route and not tab_down and not policy.pick else None)
            book_open = guide.book.poll(
                guide, live_route and focused and not policy.suppressed, key_state, tab_down,
                status_badge.take_book_click(), tab_switch=settings.tab_strip_enabled)
            if hold_detection_gap(target, focused, tab_down or book_open, now):
                last_signature = None
                time.sleep(.04)
                continue
            if target:
                # I6: Resolve active monitor BEFORE tick() so cross-monitor drag updates p.mon first.
                p = sh.panel_for()
                sh.tick(focused)
                if guide.panel:
                    guide.panel.tick(allow_background=not focused)
                if target[2] == 'game' and mode_allowed:
                    state_fresh = now - policy.state_at <= policy.STATE_TTL
                    sh.refresh_ranked_tab(p, policy.state, focused, held_tab, fresh=state_fresh)
                else:
                    sh.hide_ranked_tab()
            if focused and not tab_down:
                registered = hotkey.sync(True, p.hwnd)
                paging=(sh.mode=='strategy' or
                        (sh.mode=='draft' and settings.draft_team_enabled
                         and draft_page_count(policy.state.get('draft') or {})>1))
                previous_page.sync(paging,p.hwnd)
                next_page.sync(paging,p.hwnd)
                if not hotkey_logged:
                    log('玩法快捷键 '+hotkey.label+(' 已就绪' if registered else ' 被占用，未抢占'))
                    hotkey_logged = True
                if hotkey.pressed(p.take_hotkey(),active=True):
                    guide.book.close()
                    book_open = False
                    if policy.manual:
                        policy.manual=False;policy.suppressed=True
                    else:
                        policy.manual=True;policy.suppressed=False
                        manual_visit+=1
                    policy.revision += 1
                    log('快捷键已接收 -> '+('展开' if policy.manual else '收起'))
                step=p.take_navigation()
                if step and paging:
                    page_index+=step
                    policy.revision+=1
            else:
                hotkey.sync(False)
                previous_page.sync(False)
                next_page.sync(False)
                hotkey_logged = False
                if tab_down:
                    p.take_hotkey()
                    p.take_navigation()
                else:
                    last_tab = False
            if not target:
                if sh.mode:
                    sh.hide()
                guide.hide()
                last_signature = None
                pump(.02)
                time.sleep(.10)
                continue
            offer_ttl = policy.OBSERVATION_TTL if policy.native_tracking else policy.STATE_TTL
            current_pick=policy.window=='OPEN' and now-policy.window_at<=offer_ttl
            if (current_pick or (policy.state.get('state')=='death' and now-policy.state_at<=policy.STATE_TTL)) and policy.manual:
                policy.manual=False
            mode = policy.choose(now)
            is_ranked_loading = _is_ranked_event(policy.state)
            if mode == 'loading' and ((is_ranked_loading and not settings.ranked_stats_enabled)
                                      or (not is_ranked_loading and not settings.loading_stats_enabled)):
                mode = None
            view_offer = policy.pick
            if policy.native_tracking and mode in ('pick', 'recognizing'):
                hero = policy.state.get('heroId')
                same_hero = view_offer and hero is not None and view_offer.get('heroId') == hero
                view_offer = current_offer(view_offer if same_hero else None, policy.window_slots, complete=True)
                if policy.choice_kind == 'stat_shard' or not any(policy.window_slots):
                    mode = None
                elif not any(view_offer['slots']):
                    mode = 'recognizing'
            if tab_down and not last_tab:
                tab_visit+=1
            last_tab=tab_down
            scene=guide_scene(mode, tab_down, policy.state, now-policy.state_at <= policy.STATE_TTL,
                              target[2]=='game', policy.suppressed)
            if (scene=='pick' and not current_pick) or (scene=='tab' and not settings.tab_strip_enabled):
                scene=None
            if book_open:
                scene = 'book'
            if tab_down or book_open:
                mode=None
            if target[2]=='client' and mode in ('pick','recognizing'):
                mode=None
            context=(mode,policy.state.get('heroId'),policy.epoch)
            if context!=page_context:
                page_index=0;page_context=context
            if target[2] == 'game' and not mode_allowed:
                mode = scene = None
            if tab_detected is not None and target[2]=='game' and scene != 'tab':
                log(f'计分板未显示推荐：英雄={policy.state.get("heroId")} 开关={settings.tab_strip_enabled} '
                    f'对局有效={bool(live_route)} 暂停={policy.suppressed} 套路={len(guide.progress.routes)}')
            tab_ready = (settings.tab_strip_enabled and live_route and focused
                         and not policy.suppressed and bool(guide.progress.routes))
            if mode != 'pick':
                sh.choice_glow.hide()
                sh.choice_hover.hide()
            if mode != 'loading' and sh.mode == 'loading':
                sh.clear_loading()
            if mode != 'champ_select' and sh.draft_event:
                sh.hide_draft()
            if (live_route and focused and mode is None and not tab_down and not book_open and not current_pick
                    and not policy.suppressed and guide.detect_shop(p, policy.state, sh.choice_capture, now)):
                scene = 'shop'
            if not scene:
                guide.hide()
                if policy.state.get('state') not in ('in_game','death'):
                    guide.identity=None
            if scene in ('tab', 'shop', 'book'):
                if sh.mode and sh.mode!='playbook-tab':
                    sh.hide()
                visit = guide.book.visit if scene == 'book' else tab_visit
                if guide.show(p, scene, policy.state, settings.shift_paging, key_state,visit=visit,interactive=focused and scene!='tab',
                              tab_active=lambda: foreground()==target[0] and (
                                  key_state(0x09) & 0x8000 or (not held_tab and scoreboard_visible(sh.choice_capture,target[1])))):
                    sh.mode='playbook-tab'
                    last_signature=None
                    if scene == 'tab' and tab_detected is not None:
                        METRICS.record('tab_detected_to_shown', time.monotonic() - tab_detected)
                        log(f'计分板推荐已显示：英雄={policy.state.get("heroId")} 触发={"Tab" if held_tab else "计分板画面"}')
                    if tab_ready:
                        wait_tab_edge(.04, key_state, held_tab)
                    else:
                        time.sleep(.04)
                    continue
                if scene == 'tab' and tab_detected is not None:
                    log(f'计分板推荐未贴出：英雄={policy.state.get("heroId")} 前台={foreground()==target[0]} '
                        f'面板停用={bool(guide.panel and guide.panel.disabled)}')
                guide.hide()
                mode=None
            if mode=='recognizing' and policy.native_tracking and not scene:
                mode = None
            if scene=='pick' and mode=='recognizing' and (
                    policy.native_tracking or policy.offer_changed_at is not None or not any(policy.window_slots)):
                if sh.mode and sh.mode!='playbook-pending':
                    sh.hide()
                count=4 if len(policy.window_slots)==4 else 3
                frames=sh.guide_choice_frames(p,count,policy.epoch)
                if frames:
                    guide.show(p,'pick',policy.state,settings.shift_paging,key_state,frames,visit=policy.epoch,
                               interactive=focused,get_capture=sh.choice_capture)
                else:
                    guide.hide()
                sh.mode='playbook-pending'
                last_signature=None
                time.sleep(.04)
                continue
            if mode is None:
                if sh.mode: sh.hide()
                last_signature = None
                delay = .04 if current_pick else .12
                if tab_ready:
                    if not current_pick and not tab_down and HEAVY_WORK.allow():
                        guide.prime_tab(p)
                    wait_tab_edge(delay, key_state, held_tab)
                else:
                    time.sleep(delay)
                continue
            hero_id = policy.state.get('heroId')
            module_visit=policy.epoch if mode in ('pick','recognizing') else manual_visit if mode=='strategy' else state_visit
            phase='pick' if mode in ('pick','recognizing') else mode
            sh.visit=(target[0],None if mode in ('loading','champ_select') else hero_id,phase,module_visit)
            update_file = os.path.join(st_mod.UPDATES, str(hero_id)+'.json')
            try:
                strategy_version = os.stat(update_file).st_mtime_ns
            except OSError:
                strategy_version = None
            geometry=(target[1][2]-target[1][0],target[1][3]-target[1][1],sh.last_idx)
            signature = (mode, scene, policy.revision, hero_id, strategy_version, target[0],geometry,page_index,data_revision(),
                         period_revision(resolve()[3].get('patch')), mode == 'pick' and settings.champion_portrait_on_cards)
            retry_key=(mode,hero_id,json.dumps((view_offer or {}).get('slots') or [],ensure_ascii=False),target[0],geometry)
            frame_retry_due = mode == 'pick' and layout_retry.due(retry_key, time.monotonic())
            if signature != last_signature or (mode == 'pick' and (sh.choice_redraw or frame_retry_due or focus_returned)):
                if not HEAVY_WORK.allow():
                    sh.choice_hover.hide()
                    METRICS.count('render_deferred_low_commit')
                    time.sleep(.1)
                    continue
                if mode in ('pick','recognizing'):
                    event = dict(view_offer) if mode=='pick' and policy.native_tracking else (
                        fresh_candidate_event(view_offer,hero_id,st_mod.ADVISE) if mode=='pick' else {
                        'hero':policy.state.get('hero'),'slots':policy.window_slots,
                        'winrate':st_mod.winrate_for(hero_id),'recognizing':True})
                    event['headliner']=policy.headliner
                    event['hotkeyLabel'] = hotkey.label
                    event['showCardChampionPortrait'] = (settings.champion_portrait_on_cards and hero_id is not None
                                                         and event.get('heroId') == hero_id)
                    if mode=='recognizing' and policy.window_slots and not any(policy.window_slots):
                        sh.hide()
                        shown=True
                    else:
                        resume_choice_entry = (sh.choice_glow.detection_pause_at is not None
                                               and event.get('choiceComplete') is True
                                               and policy.recommendation_visit.agrees_with_observation(
                                                   event.get('offerId'), event.get('slots') or ()))
                        shown = sh.show(event, retry_footer=frame_retry_due, resume_choice_entry=resume_choice_entry)
                else:
                    event = st_mod.build_strategy_event(policy.state)
                    event['headliner']=policy.headliner
                    event['hotkeyLabel'] = hotkey.label
                    event['pageIndex']=page_index
                    if mode == 'strategy' and policy.pick is not None:
                        event['currentChoices'] = view_offer
                    if mode=='strategy' and policy.window=='OPEN' and len(policy.window_slots) in (3,4):
                        event['choiceSlotCount']=len(policy.window_slots)
                    if mode == 'loading': shown = sh.show_loading(event)
                    elif mode == 'champ_select':shown=sh.show_draft(event)
                    else: shown = sh.show_strategy(event)
                if shown:
                    last_signature = signature
                    if mode == 'pick':
                        dismissed = sh.dismissed_views.get('inline') == sh.visit
                        all_placed = sh.inline_placed and not (sh.choice_probe or {}).get('needsFooterProbe')
                        layout_retry.record(retry_key, all_placed or dismissed, time.monotonic())
                    log('显示状态 -> '+mode)
            if scene=='pick' and sh.mode=='pick' and not sh.choice_suspended:
                frames=(sh.choice_probe or {}).get('frames') or []
                if not frames:
                    from choice_layout import viewport_frames
                    frames=viewport_frames(*geometry[:2],4 if len(policy.window_slots)==4 else 3)
                guide.show(p, scene, policy.state, settings.shift_paging, key_state, frames,visit=policy.epoch,
                           offer=view_offer, observed=policy.window_slots,interactive=focused,get_capture=sh.choice_capture)
            else:
                guide.hide()
            if mode == 'pick':
                # Capturing/placing a footer can outlast a reroll. Revoke the
                # previous choice before sending the first rim to the compositor.
                sync_observations()
                if sh.choice_glow.detection_pause_at is not None:
                    still_focused = foreground_target() == target
                    tab_now = bool(still_focused and ctypes.windll.user32.GetAsyncKeyState(0x09) & 0x8000)
                    if not still_focused or tab_now:
                        sh.choice_glow.hide()
                        sh.choice_hover.hide()
                        last_signature = None
                        continue
                    if hold_detection_gap(target, still_focused, tab_now, time.time()):
                        last_signature = None
                        time.sleep(.04)
                        continue
            layout = sh.choice_probe or {}
            if (mode=='pick' and current_pick and sh.mode=='pick' and not sh.choice_suspended
                    and sh.dismissed_views.get('inline') != sh.visit and not sh.choice_detail_lane
                    and layout.get('frames') and sh.choice_glow_input
                    and HEAVY_WORK.allow()):
                offer, rows = sh.choice_glow_input
                offer_visit = policy.recommendation_visit.observe(
                    target[0], policy.state.get('heroId'), offer, rows, policy.window_slots,
                    evidence_time=policy.window_at, evidence_complete=policy.choice_evidence_complete)
                choices = glow_recommendations(dict(offer, guideHeld=tuple(guide.progress.held)),
                                               rows, policy.window_slots, guide.followed, style=CLIP_STYLE)
                if focused and settings.choice_effect_mode == 'full' and policy.choice_evidence_complete:
                    sh.choice_glow.prewarm(choices)
                selected = choices if offer_visit is not None else ()
                if offer_visit is not None:
                    visit = (offer_visit, guide.follow_revision)
                    with METRICS.span('choice_light_presentation'):
                        sh.choice_glow.show(p, layout, selected, visit, rows, interactive=focused,
                                            style=CLIP_STYLE, sound=settings.recommendation_sound,
                                            effect_mode=settings.choice_effect_mode, volume=settings.recommendation_volume)
                        sh.choice_glow.keep_text_above(p,sh.comparison_panel,guide.panel)
                        if focused:
                            guide.update_pick_sparks(visit)
                else:
                    sh.choice_glow.hide()
                if settings.card_hover_blue_edge and focused:
                    hover_visit = (policy.epoch, offer.get('offerId'), tuple(tuple(slot) for slot in policy.window_slots))
                    lit_cards = () if settings.choice_effect_mode == 'off' else selected
                    sh.choice_hover.update(p, layout['frames'], hover_visit, lit_cards, tick_started)
            else:
                sh.choice_glow.hide()
                sh.choice_hover.hide()
            hover_tracking = mode == 'pick' and focused and settings.card_hover_blue_edge
            banner_tracking = mode == 'pick' and focused and guide._pick_sparks is not None
            if mode == 'pick' and (hover_tracking or banner_tracking or any(
                    glow.drawn or glow.playing or glow.idle_playing for glow in sh.choice_glow.slots)):
                # Rendering and the Win32 upload are part of the frame budget.
                frame_budget = .08
                if focused and any(glow.playing for glow in sh.choice_glow.slots):
                    frame_budget = PRESENT_FRAME_SECONDS
                elif focused and any(glow.idle_playing for glow in sh.choice_glow.slots):
                    frame_budget = PRESENT_IDLE_SECONDS
                elif hover_tracking:
                    frame_budget = PRESENT_FRAME_SECONDS if sh.choice_hover.transitioning else .032
                elif banner_tracking or (focused and settings.choice_effect_mode == 'full'):
                    frame_budget = 1/32
                frame_work = time.monotonic() - tick_started
                if frame_work > frame_budget:
                    METRICS.count('choice_light_over_budget')
                if frame_budget == .08:
                    glow_deadline = None
                    time.sleep(max(0.,frame_budget-frame_work))
                elif sh.choice_glow.wait_first(frame_budget-frame_work):
                    glow_deadline = None
                else:
                    # Correct small timer overshoots, but never schedule a
                    # burst of shortened ticks after a long upload or reflow.
                    if glow_deadline is None or abs(tick_started-glow_deadline) > .25*frame_budget:
                        glow_deadline = tick_started
                    glow_deadline += frame_budget
                    time.sleep(max(0.,glow_deadline-time.monotonic()))
            else:
                glow_deadline = None
                time.sleep((.016 if focused else .08) if target[2]=='client' else .04)
    finally:
        status_badge.close()
        guide.close()
        hotkey.close()
        previous_page.close()
        next_page.close()
        sh.hide()
        sh.close_capture()
        sh.choice_glow.close()
        sh.choice_hover.close()
        sh.loading_readings.close()
        if getattr(sh, 'draft_initial', None):
            sh.draft_initial.close()
        if sh.panel: sh.panel.close()
        if sh.draft_panel: sh.draft_panel.close()
        if getattr(sh,'draft_right',None): sh.draft_right.close()
        if getattr(sh,'comparison_panel',None):sh.comparison_panel.close()
        for attr in ('ranked_bp_left', 'ranked_bp_right', 'ranked_tab_panel'):
            win = getattr(sh, attr, None)
            if win is not None:
                win.close()
        for win in getattr(sh, 'ranked_loading_windows', ()) or ():
            if win is not None:
                win.close()


if __name__ == '__main__':
    main()
