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
import ctypes.wintypes
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from perf_runtime import loop_progress, configure_threads,Metrics,HEAVY_WORK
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

import cv2
import mss
from runtime_paths import node_executable

import panel_compact
import panel_render
import panel_design
from panel_design import POPUP_HEIGHT, HEIGHT, STRATEGY_HEIGHT
from panel_phase_views import draft_page_count
from live_advisor import ADVICE, STOP
from win_overlay import (DraftWindow, TeamRowsAuto, Panel, _client_fully_covered, choice_visibility_occlusions, find_game,
                         foreground, foreground_target, passive_choice_target, _window_pid, pump, _manual_hold)
from overlay_policy import DisplayPolicy, JsonTail, panel_scale
from overlay_hotkey import GameHotkey, PageHotkey, RankedMatchupHotkeys, read_key
from playbook_interaction import BOOK_KEY
from client_playbooks import champion_routes, personal_revision, DraftChoice
from playbook_overlay import (GamePreferences, PlaybookHUD, ScoreboardProbe, guide_scene, live_panel_state,
                              read_game_settings, scoreboard_visible, wait_ranked_key_edge, wait_tab_edge)
from choice_square_light import DEFAULT_STYLE as CLIP_STYLE
from choice_glow_hud import (ChoiceLights, PRESENT_FRAME_SECONDS, PRESENT_IDLE_SECONDS,
                             recommendations as glow_recommendations, same_confirmed_layout_hand)
from choice_hover import ChoiceHover, game_cursor, hovered_card, surface as hover_surface
from choice_results import current_offer
from game_playbook import other_core_hits
from route_hit_glow import RouteHitGlow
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


def _input_clock(ms):
    return time.strftime("%T", time.localtime(ms // 1000)) + f".{ms % 1000:03d}"


def log(msg):
    if msg.startswith(("玩法键 ", "玩法手册", "计分板推荐", "计分板未显示")):
        msg += " 记录时刻=" + _input_clock(time.time_ns() // 1_000_000)
    line = f'[{time.strftime("%F %T")}] {msg}'
    try:
        print(line, flush=True)
    except OSError:
        pass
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


def _capture_rgb(shot):
    """Decode MSS's native BGRX buffer directly, skipping its RGB staging copy."""
    from PIL import Image
    raw = getattr(shot, 'raw', None)
    if isinstance(raw, (bytearray, bytes, memoryview)):
        return Image.frombytes('RGB', shot.size, raw, 'raw', 'BGRX')
    return Image.frombytes('RGB', shot.size, shot.rgb)


def _card_frame(shot):
    """Keep the native full capture for exact local RGB crops and the rail thumbnail."""
    import choice_layout
    import numpy as np
    raw = getattr(shot, 'raw', None)
    w, h = shot.size
    if isinstance(raw, (bytes, bytearray, memoryview)) and memoryview(raw).nbytes == w*h*4:
        return choice_layout.CardSample((w, h), (0, 0), np.frombuffer(raw, np.uint8).reshape(h, w, 4))
    return _capture_rgb(shot)


def _record_footer(retry, key, shower, dismissed, started):
    layout = shower.choice_probe or {}
    lane = shower.choice_detail_lane
    placed = shower.inline_placed and not layout.get('needsFooterProbe')
    probe = bool(layout.get('needsFooterProbe') and not lane)
    rows = shower.choice_glow_input[1] if shower.choice_glow_input else ()
    bands = layout.get('bands') or ()
    missing = [i+1 for i, row in enumerate(rows) if row['id'] is not None and
               (not shower.inline_placed or (not lane and (i >= len(bands) or not bands[i])))]
    diagnostic = retry.record(key, placed or dismissed, time.monotonic(),
                              footer=probe, started=started, missing_count=len(missing))
    layout.pop('_footerEarlyLine', None)
    layout.pop('_footerCleared', None)
    if (not dismissed and probe and diagnostic and diagnostic['attempt']==2
            and diagnostic['nextMs']==400 and missing):
        from choice_layout import shared_footer_witness
        sample = shared_footer_witness(layout)
        if sample:
            layout['_footerEarlyLine'] = sample
    if dismissed or not layout.get('needsFooterProbe'):
        layout.pop('_footerRechecks', None)
    elif probe and diagnostic and diagnostic['nextMs'] is None and layout.get('_footerWitnesses'):
        layout['_footerRechecks'] = len(layout['_footerWitnesses']) + 1
    if not diagnostic or dismissed:
        return
    reason = ('detail' if lane else 'frame_missing' if not layout else
              'compact_recheck' if probe and layout.get('_compactChecks') else
              'no_safe_gap' if probe else 'ready' if placed else 'upload')
    diagnostic.update(at=round(time.time(), 3), count=len(rows), missing=missing, reason=reason)
    log('卡底补位 ' + json.dumps(diagnostic, separators=(',', ':')))


def _read_card_layout(capture, rect, count, heights, rows, style, measure_live, retry=None, *, visible=False):
    """Use one partial read on verified geometry. Re-evaluate the whole scene on fallback."""
    import choice_layout
    if type(capture) is mss.MSS:
        from win_overlay import CardLayoutCapture
        capture = CardLayoutCapture(capture)
    l, t, r, b = rect
    for partial in (True, False):
        with METRICS.span('card_sample_capture' if partial else 'card_frame_capture'):
            if partial:
                frame = choice_layout.capture_card_sample(capture, rect, count)
                if frame is None:
                    continue
            else:
                frame = _card_frame(capture.grab(dict(left=l, top=t, width=r-l, height=b-t)))
        try:
            with METRICS.span('card_locate'):
                layout = choice_layout.locate(frame, expected_count=count, footer_heights=heights)
                if partial and layout is None:
                    METRICS.count('card_sample_fallback')
                    continue
                frames = layout['frames'] if layout else choice_layout.viewport_frames(r-l, b-t, count)
                lane = choice_layout.detail_lane(frame.size, frames,
                    lambda x, y, right: frame.crop((x, y, right, y+1)))
                if layout and measure_live:
                    if lane:
                        layout['needsFooterProbe'] = True
                    else:
                        if retry and retry['frames'] == frames:
                            layout = retry
                        checks = layout.get('_compactChecks', 0)
                        promote = checks > 0
                        layout = choice_layout.fit_live_footers(
                            frame, layout, rows, style, revisit=promote, visible=visible)
                        if not layout['needsFooterProbe'] and any(
                                h == 90 and i in layout.get('_fullSizeBlocked', {})
                                for i,h in enumerate(layout['footerHeights'], 1)):
                            checks = checks-1 if promote else 3
                            layout['_compactChecks'] = checks
                            layout['needsFooterProbe'] = checks > 0
                        else:
                            layout.pop('_compactChecks', None)
                elif lane and layout is None:
                    layout = dict(frames=frames, frameSize=list(frame.size), bands=None)
                return layout, lane
        except choice_layout.OutsideCardSample:
            if not partial:
                raise
            METRICS.count('card_sample_fallback')
        finally:
            del frame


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


def probe_choice_visibility(rect, frames, occlusions, inspect_lane, tail_occlusions=(), witness=None):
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
            if present and inspect_lane and witness:
                lane, cleared = choice_layout.captured_detail_lane(capture, rect, frames, witness)
                return present, lane, time.perf_counter()-started, cleared
            lane = choice_layout.captured_detail_lane(capture, rect, frames) if present and inspect_lane else None
        return present, lane, time.perf_counter()-started
    except (OSError, ValueError, RuntimeError, mss.exception.ScreenShotError):
        return None


RANKED_PANEL_ATTRS = (
    'ranked_bp_left', 'ranked_bp_right', 'ranked_bp_dropdown', 'ranked_bp_runes',
    'ranked_bp_rune_tip', 'ranked_bp_picks', 'ranked_bp_pick_tip',
    'ranked_bp_comp', 'ranked_bp_bans',
    'ranked_tab_panel', 'ranked_tab_timers_panel', 'ranked_corner_timers_panel', 'ranked_matchup_panel',
)


_NON_SR_VETO_MODES = frozenset((
    'KIWI', 'ARAM', 'CHERRY', 'ARENA', 'TFT', 'ONEFORALL', 'URF', 'ULTBOOK', 'BRAWL', 'STRAWBERRY',
))


def _is_ranked_event(ev):
    """True strictly for Ranked Solo/Duo (420) or Ranked Flex (440).

    Explicit non-SR gameMode (`KIWI`/`ARAM`/`CHERRY`...) or `mapId != 11` vetoes any stale
    carried-over root or nested `queueId=420/440` or `draft.bp.isRanked` flag.
    """
    if not isinstance(ev, dict):
        return False
    mode_u = str(ev.get('gameMode') or '').strip().upper()
    map_id = ev.get('mapId')
    if mode_u in _NON_SR_VETO_MODES or (type(map_id) is int and map_id != 11):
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


def _is_ranked_test_event(ev):
    """True for Summoner's Rift Custom or Practice Tool (opt-in test gate; strictly excludes KIWI/ARAM/mapId=12)."""
    from ranked_counter import is_ranked_test_event
    return is_ranked_test_event(ev)


def _is_ranked_mode_active(ev, settings=None):
    """True for real Ranked (420/440) or, when opt-in test toggle is enabled, SR Custom / Practice Tool."""
    if _is_ranked_event(ev):
        return True
    if settings is not None and getattr(settings, 'ranked_custom_practice_enabled', False):
        return _is_ranked_test_event(ev)
    return False


def _is_non_kiwi_match_event(ev, settings=None):
    """True when Ranked (420/440), opt-in Ranked test mode, or any non-KIWI in-match/loading state.

    Guarantees hard hibernation of mss screen capture, OpenCV template/edge probes,
    Windows OCR, and choice-light animations so Ranked FPS never degrades.
    """
    if not isinstance(ev, dict):
        return False
    if _is_ranked_mode_active(ev, settings):
        return True
    mode = ev.get('gameMode')
    state = ev.get('state')
    if state in ('loading', 'waiting', 'in_game', 'death') and mode not in (None, '', 'KIWI'):
        return True
    return False


def _aram_hotkey_allowed(capture_dormant, state, settings=None):
    """Disable ARAM gameplay/paging hotkeys whenever in Ranked, opt-in test mode, or non-KIWI dormant mode."""
    return not capture_dormant and not _is_ranked_mode_active(state, settings)


def _should_skip_strategy_build(mode, state, settings=None):
    """Skip synchronous `node advise.js` subprocess in Ranked / opt-in test ChampSelect and Loading."""
    return mode in ('loading', 'champ_select') and _is_ranked_mode_active(state, settings)


_IS_ADMIN_CACHE = None
_GAME_UIPI_CACHE = {}


def _is_process_elevated():
    global _IS_ADMIN_CACHE
    if _IS_ADMIN_CACHE is not None:
        return _IS_ADMIN_CACHE
    if os.name != 'nt':
        _IS_ADMIN_CACHE = False
        return False
    try:
        _IS_ADMIN_CACHE = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        _IS_ADMIN_CACHE = False
    return _IS_ADMIN_CACHE


def _game_pid_uipi_blocked(hwnd):
    """True when the target game PID runs at higher integrity than this process (WeGame UIPI)."""
    if os.name != 'nt' or not hwnd:
        return False
    pid = _window_pid(hwnd)
    if not pid:
        return False
    cached = _GAME_UIPI_CACHE.get(pid)
    if cached is not None:
        return cached
    if len(_GAME_UIPI_CACHE) > 32:
        _GAME_UIPI_CACHE.clear()
    try:
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [ctypes.wintypes.DWORD, ctypes.wintypes.BOOL, ctypes.wintypes.DWORD]
        kernel.OpenProcess.restype = ctypes.wintypes.HANDLE
        kernel.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
        handle = kernel.OpenProcess(0x0400, False, pid)  # PROCESS_QUERY_INFORMATION
        if handle:
            kernel.CloseHandle(handle)
            blocked = False
        else:
            blocked = ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED -> elevated target
    except Exception:
        blocked = False
    _GAME_UIPI_CACHE[pid] = blocked
    return blocked


def _is_ranked_uipi_fallback_needed(target, state, *, is_admin=None, native_tab_seen=False, compat_probe=False):
    """Enable Ranked ScoreboardProbe ONLY under WeGame UIPI elevation block or explicit compat opt-in."""
    if compat_probe or os.environ.get('LOL_RANKED_TAB_PROBE') == '1':
        return True
    if native_tab_seen:
        return False
    admin = _is_process_elevated() if is_admin is None else bool(is_admin)
    if admin:
        return False
    if isinstance(state, dict) and state.get('lcuBlockedReason') == 'elevated_lockfile_empty':
        return True
    if target and target[2] == 'game' and _game_pid_uipi_blocked(target[0]):
        return True
    return False


def _ranked_tab_probe_allowed(
    target,
    state,
    *,
    fresh,
    focused,
    mode_allowed,
    suppressed,
    settings,
    require_uipi=False,
    uipi_fallback=False,
    compat_probe=False,
):
    """Allow the lightweight 120x36 ScoreboardProbe in Ranked / test mode (gated by UIPI fallback in live loop)."""
    eligible = bool(
        target and target[2] == 'game' and focused and mode_allowed and fresh and not suppressed
        and (
            getattr(settings, 'ranked_stats_enabled', True)
            or getattr(settings, 'ranked_spell_stopwatch_enabled', False)
        )
        and _is_ranked_mode_active(state, settings)
        and state.get('state') in ('in_game', 'death')
    )
    if not eligible:
        return False
    if require_uipi:
        return bool(compat_probe or uipi_fallback)
    return True


class Shower:
    # Direct previews use the foreground. The live loop binds one verified owner per frame.
    frame_target = _UNBOUND
    settings = GamePreferences()
    draft_choice = None
    draft_route_ids = ()
    draft_auto_rows = None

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
        self.route_light = RouteHitGlow(log, report=log)
        self.route_hits = {}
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
        self.ranked_jungler_scout = None
        self.ranked_ledger = None
        self.ranked_bp_left = self.ranked_bp_right = self.ranked_bp_dropdown = None
        self.ranked_bp_runes = None
        self.ranked_bp_rune_tip = None
        self.ranked_bp_picks = None
        self.ranked_bp_pick_tip = None
        self.ranked_bp_comp = None
        self.ranked_bp_bans = None
        self.ranked_bp_key = None
        self.ranked_bp_dropdown_key = None
        self.ranked_bp_runes_key = None
        self.ranked_bp_rune_tip_key = None
        self.ranked_bp_picks_key = None
        self.ranked_bp_pick_tip_key = None
        self.ranked_bp_comp_key = None
        self.ranked_bp_bans_key = None
        self.ranked_bp_rune_index = 0
        self.ranked_bp_rune_context = None
        self.ranked_bp_rune_bar_meta = None
        self.ranked_bp_rune_hover = None
        self.ranked_bp_pick_bar_meta = None
        self.ranked_bp_pick_hover = None
        self.ranked_bp_manual_lanes = {}
        self.ranked_bp_final_lanes = None
        self.ranked_loading_roster_cache = None
        self.ranked_bp_open_menu = None
        self.ranked_bp_hover_item = None
        self.ranked_bp_hover_btn = None
        self.ranked_bp_strip_meta = {}
        self.ranked_bp_dropdown_meta = None
        self.ranked_bp_session_sig = None
        self._ranked_bp_covered = False
        self._ranked_bp_eval_cache = None
        self._ranked_bp_work_area_cache = None
        self._bp_menu_just_opened = False
        self._bp_prev_keys = (False, False, False)
        self.ranked_loading_windows = [None, None]
        self.ranked_loading_scout_window = None
        self.ranked_loading_key = None
        self.ranked_tab_panel = None
        self.ranked_tab_key = None
        self._ranked_tab_render_cache = None
        self.ranked_tab_timers_panel = None
        self.ranked_tab_timers_key = None
        self.ranked_tab_timers_hover = None
        self._ranked_tab_timers_meta = None
        self.ranked_corner_timers_panel = None
        self.ranked_corner_timers_key = None
        self._ranked_stopwatch_roster = None
        self.ranked_spell_stopwatch = None
        self.ranked_matchup_panel = None
        self.ranked_matchup_key = None
        self._ranked_matchup_render_cache = None
        self.capture_dormant = False
        self.visit = None
        self.dismissed_views = {}

    def sync_capture_dormancy(self, ev):
        """Hibernate all screen grabs, OpenCV probes, OCR, and choice animations in Ranked / non-KIWI."""
        dormant = _is_non_kiwi_match_event(ev, getattr(self, 'settings', None))
        was_dormant = getattr(self, 'capture_dormant', False)
        self.capture_dormant = dormant
        if dormant and not was_dormant:
            self.cancel_exit_probe()
            self._pending_choice_probe = None
            self.choice_probe = None
            glow = getattr(self, 'choice_glow', None)
            if glow is not None:
                glow.hide()
            hover = getattr(self, 'choice_hover', None)
            if hover is not None:
                hover.hide()
            readings = getattr(self, 'loading_readings', None)
            if readings is not None:
                readings.hide()
            if getattr(self, '_choice_capture', None) is not None:
                try:
                    self._choice_capture.close()
                except Exception:
                    pass
                self._choice_capture = None
        return dormant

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
        if (actions and panel.view_kind=='draft' and self.mode=='draft'
                and ('dismiss' in actions or 'draft-team-open' in actions)):
            if panel.display_visit != self.visit or not self.draft_event:
                return
            self.draft_rail_choice = (self.visit, 'fold' if 'dismiss' in actions else 'open')
            self.refresh_draft(force=True)
            return
        if 'dismiss' in actions:
            self.dismissed_views[panel.view_kind]=panel.display_visit
            panel.hide()
            if panel.view_kind == 'inline' and self.mode == 'pick' and self.panel:
                if self.choice_probe:
                    self.choice_probe.pop('_footerRechecks', None)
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
        if getattr(self, 'capture_dormant', False):
            return None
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
        if getattr(self, 'capture_dormant', False):
            return None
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
        self.release_capture()
        scout_svc = getattr(self, 'ranked_jungler_scout', None)
        if scout_svc is not None:
            scout_svc.close()
            self.ranked_jungler_scout = None
        stats_svc = getattr(self, 'ranked_stats', None)
        if stats_svc is not None:
            stats_svc.close()
            self.ranked_stats = None
        ledger_svc = getattr(self, 'ranked_ledger', None)
        if ledger_svc is not None:
            ledger_svc.close()
            self.ranked_ledger = None

    def release_capture(self):
        """Drop the main thread's screen buffer without stopping the workers."""
        if self._choice_capture is not None:
            capture, self._choice_capture = self._choice_capture, None
            capture.close()

    def shed_surfaces(self, guide, *, critical):
        if critical:
            self.hide()
            guide.hide()
            guide.shop_anchor = guide.probe = guide.shop_tooltip = None
            guide.next_probe = 0
            if self._pending_choice_probe is not None:
                self._pending_choice_probe[0].cancel()
                self._pending_choice_probe = None
            self.measured_choice = self.guide_frames = self.guide_probe_key = None
            self.choice_probe_at = self.guide_probe_at = 0
        if not guide.context or guide.context[1] != 'tab':
            guide.invalidate_tab()
        if critical or self.mode != 'pick':
            hover_surface.cache_clear()
            panel_design.augment_icon.cache_clear()
        self.release_capture()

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

    def show(self, ev, *, retry_footer=False, resume_choice_entry=False, retry_only=False, route_hits=None):
        if getattr(self, 'capture_dormant', False) or _is_non_kiwi_match_event(ev, getattr(self, 'settings', None)):
            return False
        if not self.owner_visible():
            return False
        p = self.panel_for()
        count=4 if len(ev.get('slots') or [])==4 else 3
        was_placed = getattr(self, 'inline_placed', False)
        self.inline_placed=False
        mini=getattr(self,'comparison_panel',None)
        if getattr(p,'target_kind',None)=='game':
            try:
                import choice_layout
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
                    if getattr(self, 'route_light', None):
                        self.route_light.hide()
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
                    try:
                        layout, self.choice_detail_lane = _read_card_layout(
                            self.choice_capture(), p.target_rect, count, heights, rows, style,
                            measure_live, previous if measure_again else None,
                            visible=bool(was_placed and mini and mini.visible))
                    finally:
                        if self.frame_target is not _UNBOUND:
                            self.release_capture()
                    if geometry_key[0] and layout and layout.get('footerHeights'):
                        self.measured_choice = geometry_key, layout['frames']
                self.choice_probe=layout
                self.choice_layout_key = key
                self.choice_redraw=False
                if (retry_only and measure_again and layout and not self.choice_detail_lane
                        and (layout.get('needsFooterProbe') or previous.get('_compactChecks'))
                        and layout['frames'] == previous['frames']
                        and layout.get('bands') == previous.get('bands')
                        and (not layout.get('bands') or (was_placed and mini and mini.visible))
                        and p.visible and self.owner_visible()):
                    previous['_footerWitnesses'] = layout.get('_footerWitnesses', ())
                    previous['needsFooterProbe'] = layout['needsFooterProbe']
                    previous['_compactChecks'] = layout.get('_compactChecks', 0)
                    self.choice_probe = previous
                    self.inline_placed = was_placed
                    return True
                p.inline_anchor=None
                self.route_hits = {}
                if layout:
                    layout.pop('routeBadgeCenters', None)
                if self.choice_detail_lane:
                    layout=None
                if observed and layout and layout.get('bands'):
                    bands = [band if row['id'] is not None else None for band, row in zip(layout['bands'], rows)]
                    layout = dict(layout, bands=bands if any(bands) else None)
                if self.choice_probe is None:
                    log('原生卡内部位置尚未确认')
                if layout and self.owner_visible():
                    if layout.get('bands'):
                        with METRICS.span('inline_render'):
                            image,anchor=choice_layout.render_presets(layout,rows,style,rank_above=True)
                            if route_hits:
                                image, anchor = self.add_route_badges(layout, rows, route_hits, image, anchor)
                        if mini is None:
                            mini=Panel(p.mon,log_path=SELFCHECK_LOG)
                            self.comparison_panel=mini
                        mini.mon=p.mon;mini.target_hwnd=p.target_hwnd;mini.target_rect=p.target_rect;mini.target_kind=p.target_kind
                        mini.inline_anchor=anchor;mini.view_kind='inline'
                        self.inline_placed=bool(mini.show_image(image) and mini.visible)
                        if self.inline_placed:
                            text_at = time.time()
                        del image
                    elif mini:
                        mini.hide()
                    ranks = choice_layout.render_ranks(layout, rows)
                    if ranks:
                        digits, p.inline_anchor = ranks
                        p.view_kind = 'choice-ranks'
                        p.show_image(digits, persistent=True)
                    else:
                        p.hide()
                    self.mode='pick'
                    if self.inline_placed:
                        obstacles = layout.get('_fullSizeBlocked')
                        fit_note = f"原尺寸受阻={obstacles} " if obstacles and not self.choice_detail_lane else ""
                        log(f"选卡统计：{count} 张，卡底档位={layout.get('footerHeights')}，"
                            f"详情显示位置={self.choice_detail_lane} {fit_note}牌组={ev.get('offerId')} "
                            f"卡={[row['id'] for row in rows]} 文字提交时间={text_at:.3f}")
                    return True
            except (OSError,ValueError,ImportError,RuntimeError) as e:
                log('卡内位置未确认：'+type(e).__name__)
                self.choice_probe = self.choice_layout_key = None
                self.inline_placed = False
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

    def add_route_badges(self, layout, rows, hits, image, anchor):
        confirmed = {i: group for i, group in hits.items()
                     if 0 <= i < len(rows) and group and rows[i].get('id') == group[0]['cardId']}
        try:
            from route_badge import render_badges
            with METRICS.span('route_badges'):
                rendered = render_badges(layout, rows, confirmed, image, anchor)
            centers = layout.get('routeBadgeCenters', {})
            if centers:
                self.choice_probe['routeBadgeCenters'] = centers
                self.route_hits = {i: confirmed[i] for i in centers}
                log('其他套路核心命中：'+str({i+1: (hits[i][0]['cardId'], [r['id'] for r in hits[i]])
                                        for i in centers}))
            return rendered
        except (ImportError, OSError, ValueError, RuntimeError, KeyError, IndexError, TypeError, cv2.error) as exc:
            log('跳过套路角标：'+type(exc).__name__)
            return image, anchor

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
        if scale <= 0:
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
        mon = self.panel.mon
        outside = larger = None
        if scale*12 < 6 and isinstance(mon,dict) and mon.get('left',0)+mon.get('width',0) > r:
            larger = render_right(hero,key[2],.75)
            if (larger and r+larger[0].width <= mon['left']+mon['width']
                    and larger[0].height <= mon['height']):
                outside = (r-l, max(mon['top'],min(t,mon['top']+mon['height']-larger[0].height))-t)
        result = larger if outside is not None else render_right(hero,key[2],scale)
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
        panel.inline_anchor=outside or (r-l-image.width,round(34*scale))
        if panel.show_image(image,hotspots=controls):
            self.draft_right_key=key

    def _ranked_stats_service(self):
        svc = getattr(self, 'ranked_stats', None)
        if svc is None:
            from ranked_stats import LocalRankedClient, RankedStatsService
            client = LocalRankedClient(
                log_fn=log,
                sgp_enabled=lambda: bool(getattr(self.settings, 'ranked_sgp_enabled', True)),
            )
            svc = self.ranked_stats = RankedStatsService(client=client)
        return svc

    def _ranked_jungler_scout_service(self):
        svc = getattr(self, 'ranked_jungler_scout', None)
        if svc is None:
            from ranked_jungler_scout import JunglerScoutService
            svc = self.ranked_jungler_scout = JunglerScoutService(
                sgp_client_fn=lambda: self._ranked_stats_service().client._get_sgp_client(),
                enabled_fn=lambda: bool(
                    getattr(self.settings, 'ranked_sgp_enabled', True)
                    and getattr(self.settings, 'ranked_jungler_scout_enabled', True)
                ),
                log_fn=log,
            )
        return svc

    def _request_jungler_scout(self, match_sig, state, match_snap, team_one, team_two, resolved, live_pl):
        enabled = bool(
            getattr(self.settings, 'ranked_sgp_enabled', True)
            and getattr(self.settings, 'ranked_jungler_scout_enabled', True)
        )
        if not enabled:
            svc = getattr(self, 'ranked_jungler_scout', None)
            if svc is not None:
                svc.reset()
            return None
        if not isinstance(match_snap, dict) or match_snap.get('phase') != 'match':
            return None
        svc = self._ranked_jungler_scout_service()
        qid = match_snap.get('queueId') if match_snap.get('queueId') is not None else (state.get('queueId') if isinstance(state, dict) else None)
        return svc.request_scout(
            match_sig,
            team_one=team_one or [],
            team_two=team_two or [],
            queue_id=qid,
            my_champion_id=state.get('heroId') if isinstance(state, dict) else None,
            my_team=resolved.get('myTeam') if isinstance(resolved, dict) else None,
            live_playerlist=live_pl,
        )

    def reset_ranked_stats(self):
        svc = getattr(self, 'ranked_stats', None)
        if svc is not None:
            svc.reset()
        scout_svc = getattr(self, 'ranked_jungler_scout', None)
        if scout_svc is not None:
            scout_svc.reset()
        ledger_svc = getattr(self, 'ranked_ledger', None)
        if ledger_svc is not None and hasattr(ledger_svc, 'mark_identity_stale'):
            ledger_svc.mark_identity_stale()
        scout_win = getattr(self, 'ranked_loading_scout_window', None)
        if scout_win is not None and scout_win.desired:
            scout_win.hide()
        self.ranked_loading_roster_cache = None
        self._ranked_tab_render_cache = None
        self._ranked_matchup_render_cache = None

    def _ranked_ledger_service(self):
        svc = getattr(self, 'ranked_ledger', None)
        if svc is None:
            from ranked_ledger import RankedLedgerService
            from ranked_stats import LocalRankedClient
            # Isolate background ledger sync from real-time stats semaphore & backoff state,
            # while dynamically respecting the user's `ranked_sgp_enabled` preference on every batch.
            client = LocalRankedClient(
                max_workers=1,
                sgp_enabled=lambda: bool(getattr(self.settings, 'ranked_sgp_enabled', True)),
            )
            svc = self.ranked_ledger = RankedLedgerService(client=client)
        return svc

    def sync_ranked_ledger_phase(self, state):
        """Notify the pure-local 14m ledger of current LCU phase (zero I/O in InProgress/GameStart)."""
        if not isinstance(state, dict):
            return 'noop'
        st = state.get('state')
        lcu_phase = state.get('lcuPhase')
        if st in ('in_game', 'death'):
            effective_phase = 'InProgress'
        elif st in ('loading', 'waiting'):
            effective_phase = 'GameStart'
        elif st == 'champ_select':
            effective_phase = 'ChampSelect'
        else:
            effective_phase = lcu_phase
        if not effective_phase:
            return 'noop'
        enabled = getattr(self.settings, 'ranked_ledger_enabled', True)
        if not enabled and getattr(self, 'ranked_ledger', None) is None:
            return 'skipped_disabled'
        return self._ranked_ledger_service().on_phase_update(
            effective_phase,
            enabled=enabled,
            queue_id=state.get('queueId'),
            game_mode=state.get('gameMode'),
            is_custom_game=state.get('isCustomGame'),
        )

    def _bp_is_ranked_active(self, ev, bp):
        if not isinstance(bp, dict):
            return False
        if bp.get('isRanked'):
            return True
        if getattr(self.settings, 'ranked_custom_practice_enabled', False):
            return bool(bp.get('isRankedTest')) or _is_ranked_test_event(ev)
        return False

    def ranked_bp_hwnds(self):
        """Return all live Win32 HWNDs belonging to Ranked BP strips, lane dropdown, rune bar, and late-pick bar."""
        hwnds = set()
        for attr in (
            'ranked_bp_left', 'ranked_bp_right', 'ranked_bp_dropdown',
            'ranked_bp_runes', 'ranked_bp_picks', 'ranked_bp_pick_tip',
        ):
            panel = getattr(self, attr, None)
            if panel is None:
                continue
            hwnd = getattr(panel, 'hwnd', None)
            if hwnd:
                hwnds.add(hwnd)
            controls = getattr(panel, '_controls', None)
            if isinstance(controls, dict):
                hwnds.update(h for h in controls if h)
        return hwnds

    def is_ranked_bp_focused(self, target, fg=None):
        """True when LeagueClientUx or one of our own Ranked BP strips/dropdown holds focus."""
        if not target or target[2] != 'client':
            return False
        fg_hwnd = foreground() if fg is None else fg
        if not fg_hwnd:
            return False
        if fg_hwnd == target[0]:
            return True
        return fg_hwnd in self.ranked_bp_hwnds()

    def is_ranked_game_overlay_focused(self, target, fg=None):
        """True when the game or our non-activating in-game stopwatch companion strip holds focus."""
        if not target or target[2] != 'game':
            return False
        fg_hwnd = foreground() if fg is None else fg
        if not fg_hwnd:
            return False
        if fg_hwnd == target[0]:
            return True
        timers = getattr(self, 'ranked_tab_timers_panel', None)
        return bool(timers is not None and timers.visible and timers.owns_hwnd(fg_hwnd))

    def close_ranked_bp_dropdown(self):
        dd = getattr(self, 'ranked_bp_dropdown', None)
        if dd is not None and dd.desired:
            dd.hide()
        had_open = getattr(self, 'ranked_bp_open_menu', None) is not None
        self.ranked_bp_open_menu = None
        self.ranked_bp_hover_item = None
        self.ranked_bp_dropdown_key = None
        self.ranked_bp_dropdown_meta = None
        if had_open:
            self.ranked_bp_key = None

    def hide_ranked_bp_rune_tip(self):
        panel = getattr(self, 'ranked_bp_rune_tip', None)
        if panel is not None and panel.desired:
            panel.hide()
        self.ranked_bp_rune_tip_key = None

    def hide_ranked_bp_runes(self, *, reset_selection=False):
        self.hide_ranked_bp_rune_tip()
        panel = getattr(self, 'ranked_bp_runes', None)
        if panel is not None and panel.desired:
            panel.hide()
        self.ranked_bp_runes_key = None
        self.ranked_bp_rune_bar_meta = None
        self.ranked_bp_rune_hover = None
        if reset_selection:
            self.ranked_bp_rune_index = 0
            self.ranked_bp_rune_context = None

    def hide_ranked_bp_pick_tip(self):
        panel = getattr(self, 'ranked_bp_pick_tip', None)
        if panel is not None and panel.desired:
            panel.hide()
        self.ranked_bp_pick_tip_key = None

    def hide_ranked_bp_picks(self):
        self.hide_ranked_bp_pick_tip()
        panel = getattr(self, 'ranked_bp_picks', None)
        if panel is not None and panel.desired:
            panel.hide()
        self.ranked_bp_picks_key = None
        self.ranked_bp_pick_bar_meta = None
        self.ranked_bp_pick_hover = None

    def hide_ranked_bp_comp(self):
        panel = getattr(self, 'ranked_bp_comp', None)
        if panel is not None and panel.desired:
            panel.hide()
        self.ranked_bp_comp_key = None

    def hide_ranked_bp_bans(self):
        panel = getattr(self, 'ranked_bp_bans', None)
        if panel is not None and panel.desired:
            panel.hide()
        self.ranked_bp_bans_key = None

    def hide_ranked_bp(self, *, clear_manual=False):
        self.close_ranked_bp_dropdown()
        self.hide_ranked_bp_runes(reset_selection=clear_manual)
        self.hide_ranked_bp_picks()
        self.hide_ranked_bp_comp()
        self.hide_ranked_bp_bans()
        for attr in ('ranked_bp_left', 'ranked_bp_right'):
            panel = getattr(self, attr, None)
            if panel is not None and panel.desired:
                panel.hide()
        self.ranked_bp_key = None
        self.ranked_bp_hover_btn = None
        self.ranked_bp_strip_meta = {}
        self._ranked_bp_covered = False
        self._ranked_bp_eval_cache = None
        self._bp_menu_just_opened = False
        if clear_manual:
            manual = getattr(self, 'ranked_bp_manual_lanes', None)
            if isinstance(manual, dict):
                manual.clear()
            else:
                self.ranked_bp_manual_lanes = {}
            self.ranked_bp_session_sig = None

    def consume_ranked_bp_actions(self, target=None, focused=True):
        """Process clicks from Ranked BP lane buttons and dropdown options. Returns True if state changed."""
        from ranked_counter_data import CANONICAL_LANES

        changed = False
        strip_meta = getattr(self, 'ranked_bp_strip_meta', None) or {}
        if not isinstance(getattr(self, 'ranked_bp_manual_lanes', None), dict):
            self.ranked_bp_manual_lanes = {}

        # Handle dropdown selection first so picking an option closes cleanly.
        dd = getattr(self, 'ranked_bp_dropdown', None)
        if dd is not None and dd.visible:
            for action in dd.take_actions():
                if not isinstance(action, str):
                    continue
                if action.startswith('lane-select:'):
                    choice = action.removeprefix('lane-select:')
                    menu = getattr(self, 'ranked_bp_open_menu', None)
                    if isinstance(menu, dict):
                        side_k = menu['side']
                        key = (side_k, int(menu['slot']))
                        menu_cell = menu.get('cellId')
                        if choice == 'auto':
                            self.ranked_bp_manual_lanes.pop(key, None)
                            if menu_cell is not None:
                                for mk in [
                                    k for k, v in list(self.ranked_bp_manual_lanes.items())
                                    if isinstance(k, tuple) and len(k) == 2 and k[0] == side_k
                                    and isinstance(v, dict) and v.get('cellId') == menu_cell
                                ]:
                                    self.ranked_bp_manual_lanes.pop(mk, None)
                        elif choice in CANONICAL_LANES:
                            entry = {
                                'championId': int(menu['championId']),
                                'lane': choice,
                                'cellId': menu_cell,
                            }
                            if menu.get('assignedPosition') is not None:
                                entry['baseAssignedPosition'] = menu['assignedPosition']
                            self.ranked_bp_manual_lanes[key] = entry
                    self.close_ranked_bp_dropdown()
                    self.ranked_bp_key = None
                    changed = True

        # Handle trigger button clicks on both left and right strips.
        for attr in ('ranked_bp_left', 'ranked_bp_right'):
            panel = getattr(self, attr, None)
            if panel is None or not panel.visible:
                continue
            for action in panel.take_actions():
                if not isinstance(action, str) or not action.startswith('lane-btn:'):
                    continue
                parts = action.split(':')
                if len(parts) != 3 or not parts[2].isdigit():
                    continue
                side_name, slot_idx = parts[1], int(parts[2])
                cur_open = getattr(self, 'ranked_bp_open_menu', None)
                if cur_open and cur_open.get('side') == side_name and cur_open.get('slot') == slot_idx:
                    self.close_ranked_bp_dropdown()
                    changed = True
                    continue
                side_info = strip_meta.get(side_name) or {}
                slots = side_info.get('slots') or ()
                slot = slots[slot_idx] if 0 <= slot_idx < len(slots) else None
                if slot and slot.get('locked') and slot.get('championId'):
                    self.ranked_bp_open_menu = {
                        'side': side_name,
                        'slot': slot_idx,
                        'championId': int(slot['championId']),
                        'cellId': slot.get('cellId'),
                        'assignedPosition': slot.get('assignedPosition'),
                    }
                    self.ranked_bp_hover_item = None
                    self.ranked_bp_dropdown_key = None
                    self.ranked_bp_key = None
                    if not focused and target and target[0]:
                        try:
                            ctypes.windll.user32.SetForegroundWindow(target[0])
                        except Exception:
                            pass
                        self._bp_menu_just_opened = True
                    changed = True

        # Handle page switcher clicks (1 / 2 / 3) on the bottom recommended rune bar.
        rune_panel = getattr(self, 'ranked_bp_runes', None)
        if rune_panel is not None and rune_panel.visible:
            for action in rune_panel.take_actions():
                if not isinstance(action, str) or not action.startswith('rune-page:'):
                    continue
                raw_idx = action.removeprefix('rune-page:')
                if raw_idx.isdigit():
                    new_idx = int(raw_idx)
                    if new_idx != getattr(self, 'ranked_bp_rune_index', 0):
                        self.ranked_bp_rune_index = new_idx
                        self.ranked_bp_runes_key = None
                        changed = True
        return changed

    def poll_ranked_bp_dropdown(self, focused, *, key_state=None, cursor_pos=None):
        """Handle hover highlights, Esc dismissal, and outside-click dismissal for Ranked BP dropdown."""
        from ranked_bp_overlay import hit_test_dropdown_row

        if key_state is None:
            key_state = ctypes.windll.user32.GetAsyncKeyState
        l_down = bool(key_state(0x01) & 0x8000)
        r_down = bool(key_state(0x02) & 0x8000)
        esc_down = bool(key_state(0x1B) & 0x8000)
        prev_l, prev_r, prev_esc = getattr(self, '_bp_prev_keys', (False, False, False))
        self._bp_prev_keys = (l_down, r_down, esc_down)
        l_edge = l_down and not prev_l
        r_edge = r_down and not prev_r
        esc_edge = esc_down and not prev_esc

        menu = getattr(self, 'ranked_bp_open_menu', None)
        if not focused:
            changed_unfocused = False
            if menu is not None:
                self.close_ranked_bp_dropdown()
                changed_unfocused = True
            if getattr(self, 'ranked_bp_hover_btn', None) is not None:
                self.ranked_bp_hover_btn = None
                changed_unfocused = True
            if getattr(self, 'ranked_bp_rune_hover', None) is not None:
                self.ranked_bp_rune_hover = None
                self.hide_ranked_bp_rune_tip()
                changed_unfocused = True
            if getattr(self, 'ranked_bp_pick_hover', None) is not None:
                self.ranked_bp_pick_hover = None
                self.hide_ranked_bp_pick_tip()
                changed_unfocused = True
            return changed_unfocused

        if cursor_pos is None:
            pt = ctypes.wintypes.POINT()
            if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
                cursor_pos = (pt.x, pt.y)

        changed = False
        strip_meta = getattr(self, 'ranked_bp_strip_meta', None) or {}

        def _cursor_in_any_trigger(pos):
            if pos is None:
                return None
            cx, cy = pos
            for sname, sinfo in strip_meta.items():
                geo = sinfo.get('geo')
                if not geo:
                    continue
                sx, sy = geo['x'], geo['y']
                for act, (bl, bt, br, bb) in (sinfo.get('hotspots') or {}).items():
                    if sx + bl <= cx < sx + br and sy + bt <= cy < sy + bb:
                        parts = act.split(':')
                        if len(parts) == 3 and parts[2].isdigit():
                            return (sname, int(parts[2]))
            return None

        if menu is not None:
            if esc_edge:
                self.close_ranked_bp_dropdown()
                return True

            dd_meta = getattr(self, 'ranked_bp_dropdown_meta', None)
            inside_dd = False
            new_hover = None
            if dd_meta and cursor_pos is not None:
                dgeo = dd_meta['geo']
                lx = cursor_pos[0] - dgeo['x']
                ly = cursor_pos[1] - dgeo['y']
                if 0 <= lx < dgeo['width'] and 0 <= ly < dgeo['height']:
                    inside_dd = True
                    new_hover = hit_test_dropdown_row(dd_meta.get('rows'), lx, ly)

            if new_hover != getattr(self, 'ranked_bp_hover_item', None):
                self.ranked_bp_hover_item = new_hover
                changed = True

            if not inside_dd:
                if r_edge:
                    self.close_ranked_bp_dropdown()
                    return True
                if l_edge and _cursor_in_any_trigger(cursor_pos) is None:
                    self.close_ranked_bp_dropdown()
                    return True

        # Track subtle hover state on strip lane buttons.
        hovered_btn = _cursor_in_any_trigger(cursor_pos)
        if hovered_btn != getattr(self, 'ranked_bp_hover_btn', None):
            self.ranked_bp_hover_btn = hovered_btn
            changed = True

        # Track hover on the minimalist bottom rune capsule & its 1/2/3 page switcher dots.
        new_rune_hover = None
        rune_meta = getattr(self, 'ranked_bp_rune_bar_meta', None)
        rune_panel = getattr(self, 'ranked_bp_runes', None)
        if (isinstance(rune_meta, dict) and cursor_pos is not None
                and rune_panel is not None and rune_panel.visible):
            rgeo = rune_meta.get('geo')
            if isinstance(rgeo, dict):
                rx = cursor_pos[0] - int(rgeo['x'])
                ry = cursor_pos[1] - int(rgeo['y'])
                if 0 <= rx < int(rgeo['width']) and 0 <= ry < int(rgeo['height']):
                    new_rune_hover = 'bar'
                    for act, (hl, ht, hr, hb) in (rune_meta.get('hotspots') or {}).items():
                        if act.startswith('rune-page:') and hl <= rx < hr and ht <= ry < hb:
                            raw_i = act.removeprefix('rune-page:')
                            if raw_i.isdigit():
                                new_rune_hover = int(raw_i)
                                break
        if new_rune_hover != getattr(self, 'ranked_bp_rune_hover', None):
            self.ranked_bp_rune_hover = new_rune_hover
            if new_rune_hover is None:
                self.hide_ranked_bp_rune_tip()
            changed = True

        # Track hover over the bottom late-pick recommendation portraits (0/1/2).
        new_pick_hover = None
        pick_meta = getattr(self, 'ranked_bp_pick_bar_meta', None)
        pick_panel = getattr(self, 'ranked_bp_picks', None)
        if (isinstance(pick_meta, dict) and cursor_pos is not None
                and pick_panel is not None and pick_panel.visible):
            pgeo = pick_meta.get('geo')
            if isinstance(pgeo, dict):
                px_local = cursor_pos[0] - int(pgeo['x'])
                py_local = cursor_pos[1] - int(pgeo['y'])
                if 0 <= px_local < int(pgeo['width']) and 0 <= py_local < int(pgeo['height']):
                    for act, (hl, ht, hr, hb) in (pick_meta.get('hotspots') or {}).items():
                        if act.startswith('pick-cand:') and hl <= px_local < hr and ht <= py_local < hb:
                            raw_i = act.removeprefix('pick-cand:')
                            if raw_i.isdigit():
                                new_pick_hover = int(raw_i)
                                break
        if new_pick_hover != getattr(self, 'ranked_bp_pick_hover', None):
            self.ranked_bp_pick_hover = new_pick_hover
            if new_pick_hover is None:
                self.hide_ranked_bp_pick_tip()
            changed = True
        return changed

    def _refresh_ranked_bp_dropdown(self, target, mon, *, force=False):
        from ranked_bp_overlay import compute_dropdown_geometry, dropdown_dimensions, render_lane_dropdown

        menu = getattr(self, 'ranked_bp_open_menu', None)
        if not isinstance(menu, dict):
            dd = getattr(self, 'ranked_bp_dropdown', None)
            if dd is not None and dd.desired:
                dd.hide()
            self.ranked_bp_dropdown_key = None
            self.ranked_bp_dropdown_meta = None
            return

        side_name = menu.get('side')
        slot_idx = int(menu.get('slot', -1))
        side_info = (getattr(self, 'ranked_bp_strip_meta', None) or {}).get(side_name) or {}
        slots = side_info.get('slots') or ()
        strip_geo = side_info.get('geo')
        hotspots = side_info.get('hotspots') or {}
        btn_rect = hotspots.get(f'lane-btn:{side_name}:{slot_idx}')
        slot = slots[slot_idx] if 0 <= slot_idx < len(slots) else None

        if (not slot or not slot.get('locked') or slot.get('championId') != menu.get('championId')
                or not strip_geo or not btn_rect):
            self.close_ranked_bp_dropdown()
            return

        scale = float(strip_geo['scale'])
        hover_key = getattr(self, 'ranked_bp_hover_item', None)
        dd_size = dropdown_dimensions(scale)
        dd_geo = compute_dropdown_geometry(mon, strip_geo, btn_rect, dd_size, client_rect=target[1])

        dd_key = (
            target, (mon['left'], mon['top'], mon['width'], mon['height']),
            side_name, slot_idx, slot.get('championId'), slot.get('lane'),
            slot.get('autoLane'), bool(slot.get('isManualLane')),
            tuple(slot.get('availableLanes') or ()),
            hover_key, dd_geo['x'], dd_geo['y'],
        )
        dd_panel = getattr(self, 'ranked_bp_dropdown', None)
        if not force and dd_key == getattr(self, 'ranked_bp_dropdown_key', None) and dd_panel and dd_panel.visible:
            self._keep_ranked_bp_popups_above()
            return

        dd_img, dd_hotspots, dd_rows = render_lane_dropdown(slot, scale, hover_key=hover_key)
        if dd_panel is None:
            dd_panel = self.ranked_bp_dropdown = Panel(mon, log_path=SELFCHECK_LOG)
        dd_panel.mon = mon
        dd_panel.target_hwnd, dd_panel.target_rect, dd_panel.target_kind = target
        dd_panel.view_kind = 'ranked-bp-dropdown'
        dd_panel.inline_anchor = dd_geo['anchor']
        dd_panel.show_image(dd_img, persistent=True, hotspots=dd_hotspots)
        for attr in ('ranked_bp_left', 'ranked_bp_right'):
            peer = getattr(self, attr, None)
            if peer is not None and peer.visible and getattr(peer, 'hwnd', None):
                dd_panel.keep_above(peer.hwnd)
        self.ranked_bp_dropdown_key = dd_key
        self.ranked_bp_dropdown_meta = {'geo': dd_geo, 'hotspots': dd_hotspots, 'rows': dd_rows}

    def _keep_ranked_bp_popups_above(self):
        dd_panel = getattr(self, 'ranked_bp_dropdown', None)
        if dd_panel is not None and dd_panel.visible and getattr(dd_panel, 'hwnd', None):
            for attr in ('ranked_bp_left', 'ranked_bp_right'):
                peer = getattr(self, attr, None)
                if peer is not None and peer.visible and getattr(peer, 'hwnd', None):
                    dd_panel.keep_above(peer.hwnd)
        tip_panel = getattr(self, 'ranked_bp_rune_tip', None)
        rune_panel = getattr(self, 'ranked_bp_runes', None)
        if (tip_panel is not None and tip_panel.visible and getattr(tip_panel, 'hwnd', None)
                and rune_panel is not None and rune_panel.visible and getattr(rune_panel, 'hwnd', None)):
            tip_panel.keep_above(rune_panel.hwnd)
        pick_tip = getattr(self, 'ranked_bp_pick_tip', None)
        pick_panel = getattr(self, 'ranked_bp_picks', None)
        if (pick_tip is not None and pick_tip.visible and getattr(pick_tip, 'hwnd', None)
                and pick_panel is not None and pick_panel.visible and getattr(pick_panel, 'hwnd', None)):
            pick_tip.keep_above(pick_panel.hwnd)

    def close_ranked_panels(self):
        for attr in RANKED_PANEL_ATTRS:
            win = getattr(self, attr, None)
            if win is not None:
                win.close()
        for win in getattr(self, 'ranked_loading_windows', ()) or ():
            if win is not None:
                win.close()
        scout_win = getattr(self, 'ranked_loading_scout_window', None)
        if scout_win is not None:
            scout_win.close()

    def hide_ranked_tab_timers(self):
        panel = getattr(self, 'ranked_tab_timers_panel', None)
        if panel is not None and panel.desired:
            panel.hide()
        self.ranked_tab_timers_key = None
        self.ranked_tab_timers_hover = None
        self._ranked_tab_timers_meta = None

    def hide_ranked_corner_timers(self):
        panel = getattr(self, 'ranked_corner_timers_panel', None)
        if panel is not None and panel.desired:
            panel.hide()
        self.ranked_corner_timers_key = None

    def clear_ranked_stopwatch(self):
        self.hide_ranked_tab_timers()
        self.hide_ranked_corner_timers()
        self._ranked_stopwatch_roster = None
        sw = getattr(self, 'ranked_spell_stopwatch', None)
        if sw is not None:
            sw.sync_match(None, active=False)

    def hide_ranked_tab(self):
        self.hide_ranked_tab_timers()
        panel = getattr(self, 'ranked_tab_panel', None)
        if panel is not None and panel.desired:
            panel.hide()
        self.ranked_tab_key = None

    def hide_ranked_matchup(self):
        panel = getattr(self, 'ranked_matchup_panel', None)
        if panel is not None and panel.desired:
            panel.hide()
        self.ranked_matchup_key = None

    def clear_ranked_loading(self):
        for window in getattr(self, 'ranked_loading_windows', ()) or ():
            if window is not None and window.desired:
                window.hide()
        scout_win = getattr(self, 'ranked_loading_scout_window', None)
        if scout_win is not None and scout_win.desired:
            scout_win.hide()
        self.ranked_loading_key = None

    def _cached_work_area(self, mon):
        from ranked_comp_overlay import monitor_work_area
        mon_rect = (mon['left'], mon['top'], mon['width'], mon['height'])
        now = time.monotonic()
        cached = getattr(self, '_ranked_bp_work_area_cache', None)
        if cached is not None and cached[0] == mon_rect and now - cached[1] < 2.0:
            return cached[2]
        work_area = monitor_work_area(mon)
        self._ranked_bp_work_area_cache = (mon_rect, now, work_area)
        return work_area

    def _refresh_ranked_bp_top_edge(self, target, mon, bp, my_slots, their_slots, *,
                                    force=False, focused=True, analysis=None):
        """Coordinate the top-outside centered slot: Comp Health Pills XOR Personal Nemesis Bans.

        Strict mutual exclusion guarantees the top edge NEVER stacks two rows.
        """
        from ranked_ban_overlay import (
            compute_ban_bar_geometry,
            render_personal_ban_bar,
            should_show_personal_bans,
        )
        from ranked_comp_overlay import compute_comp_bar_geometry, render_bp_comp_pills
        from ranked_insights import analyze_bp_comp

        comp_enabled = getattr(self.settings, 'ranked_bp_comp_enabled', True)
        ledger_enabled = getattr(self.settings, 'ranked_ledger_enabled', True)
        if analysis is None:
            analysis = analyze_bp_comp(my_slots, their_slots) if comp_enabled else {'active': False, 'pills': []}

        cl, ct, cr, cb = target[1]
        scale = max(0.45, min((cb - ct) / 720.0, 2.5))
        work_area = self._cached_work_area(mon)
        work_rect = (work_area['left'], work_area['top'], work_area['width'], work_area['height'])
        mon_rect = (mon['left'], mon['top'], mon['width'], mon['height'])

        if comp_enabled and analysis.get('active'):
            # Comp health pills take priority once triggered -> immediately yield/hide Ban capsule!
            self.hide_ranked_bp_bans()
            pills_sig = tuple((p.get('kind'), p.get('tone'), p.get('text')) for p in (analysis.get('pills') or ()))
            comp_key = (target, mon_rect, work_rect, pills_sig)
            panel = getattr(self, 'ranked_bp_comp', None)
            panel_ready = panel is not None and (
                panel.visible or (not focused and getattr(panel, 'hidden_by_focus', False))
            )
            if not force and comp_key == getattr(self, 'ranked_bp_comp_key', None) and panel_ready:
                return
            img = render_bp_comp_pills(analysis, scale=scale)
            if img is None:
                self.hide_ranked_bp_comp()
                return
            geo = compute_comp_bar_geometry(mon, target[1], img.size, work_area=work_area)
            if panel is None:
                panel = self.ranked_bp_comp = Panel(mon, log_path=SELFCHECK_LOG, decorative=True)
            panel.mon = mon
            panel.target_hwnd, panel.target_rect, panel.target_kind = target
            panel.view_kind = 'ranked-bp-comp'
            panel.inline_anchor = geo['anchor']
            if panel.show_decoration(img):
                self.ranked_bp_comp_key = comp_key
            else:
                self.ranked_bp_comp_key = None
            return

        # Comp pills inactive -> hide comp panel and check if personal ban capsule qualifies.
        self.hide_ranked_bp_comp()
        if not should_show_personal_bans(bp, analysis, ledger_enabled=ledger_enabled, comp_enabled=comp_enabled):
            self.hide_ranked_bp_bans()
            return

        self_lane = self._ranked_bp_self_lane(bp, my_slots)
        if not self_lane:
            self.hide_ranked_bp_bans()
            return

        ledger = self._ranked_ledger_service()
        ledger.ensure_local_puuid_async()
        personal_bans = ledger.query_personal_bans(
            self_lane,
            bp.get('bans') or (),
            limit=3,
            min_games=3,
        )
        if not personal_bans:
            self.hide_ranked_bp_bans()
            return

        bans_sig = tuple(
            (b['championId'], b['avgGoldDiff14'], b['games']) for b in personal_bans
        )
        bans_key = (target, mon_rect, work_rect, self_lane, bans_sig)
        ban_panel = getattr(self, 'ranked_bp_bans', None)
        ban_ready = ban_panel is not None and (
            ban_panel.visible or (not focused and getattr(ban_panel, 'hidden_by_focus', False))
        )
        if not force and bans_key == getattr(self, 'ranked_bp_bans_key', None) and ban_ready:
            return
        img = render_personal_ban_bar(personal_bans, self_lane, scale=scale)
        if img is None:
            self.hide_ranked_bp_bans()
            return
        geo = compute_ban_bar_geometry(mon, target[1], img.size, work_area=work_area)
        if ban_panel is None:
            ban_panel = self.ranked_bp_bans = Panel(mon, log_path=SELFCHECK_LOG, decorative=True)
        ban_panel.mon = mon
        ban_panel.target_hwnd, ban_panel.target_rect, ban_panel.target_kind = target
        ban_panel.view_kind = 'ranked-bp-bans'
        ban_panel.inline_anchor = geo['anchor']
        if ban_panel.show_decoration(img):
            self.ranked_bp_bans_key = bans_key
        else:
            self.ranked_bp_bans_key = None

    @staticmethod
    def _ranked_bp_self_lane(bp, my_slots):
        self_locked = next((s for s in (my_slots or ()) if isinstance(s, dict) and s.get('isSelf') and s.get('lane')), None)
        if self_locked:
            return self_locked.get('lane')
        raw_self = next((s for s in (bp.get('myTeam') or ()) if isinstance(s, dict) and s.get('isSelf')), None)
        if raw_self and raw_self.get('assignedPosition'):
            return raw_self.get('assignedPosition')
        return None

    def _refresh_ranked_bp_rune_tip(self, target, mon, work_area, *, force=False):
        from ranked_rune_overlay import compute_rune_tooltip_geometry, render_rune_hover_tooltip
        from ranked_runes import get_champion_base_winrate

        hover = getattr(self, 'ranked_bp_rune_hover', None)
        meta = getattr(self, 'ranked_bp_rune_bar_meta', None)
        rune_panel = getattr(self, 'ranked_bp_runes', None)
        if hover is None or not isinstance(meta, dict) or rune_panel is None or not rune_panel.visible:
            self.hide_ranked_bp_rune_tip()
            return

        pages = meta.get('pages') or ()
        if not pages:
            self.hide_ranked_bp_rune_tip()
            return
        active_idx = int(getattr(self, 'ranked_bp_rune_index', 0))
        tip_idx = hover if (isinstance(hover, int) and 0 <= hover < len(pages)) else active_idx
        if not (0 <= tip_idx < len(pages)):
            self.hide_ranked_bp_rune_tip()
            return

        champ_id = meta.get('champ_id')
        lane = meta.get('lane')
        bar_geo = meta['geo']
        scale = float(bar_geo.get('scale', 1.0))
        base_wr = get_champion_base_winrate(champ_id, lane)
        work_rect = (work_area['left'], work_area['top'], work_area['width'], work_area['height'])
        mon_rect = (mon['left'], mon['top'], mon['width'], mon['height'])
        tip_key = (target, mon_rect, work_rect, champ_id, lane, tip_idx, base_wr, bar_geo['x'], bar_geo['y'])

        tip_panel = getattr(self, 'ranked_bp_rune_tip', None)
        if not force and tip_key == getattr(self, 'ranked_bp_rune_tip_key', None) and tip_panel is not None and tip_panel.visible:
            if getattr(rune_panel, 'hwnd', None):
                tip_panel.keep_above(rune_panel.hwnd)
            return

        tip_img = render_rune_hover_tooltip(pages, tip_idx, base_winrate=base_wr, scale=scale)
        if tip_img is None:
            self.hide_ranked_bp_rune_tip()
            return
        tip_geo = compute_rune_tooltip_geometry(mon, bar_geo, tip_img.size, target[1], work_area=work_area)
        if tip_panel is None:
            tip_panel = self.ranked_bp_rune_tip = Panel(mon, log_path=SELFCHECK_LOG, decorative=True)
        tip_panel.mon = mon
        tip_panel.target_hwnd, tip_panel.target_rect, tip_panel.target_kind = target
        tip_panel.view_kind = 'ranked-bp-rune-tip'
        tip_panel.inline_anchor = tip_geo['anchor']
        tip_panel.show_decoration(tip_img)
        if getattr(rune_panel, 'hwnd', None):
            tip_panel.keep_above(rune_panel.hwnd)
        self.ranked_bp_rune_tip_key = tip_key

    def _refresh_ranked_bp_pick_tip(self, target, mon, work_area, *, force=False):
        from ranked_pick_overlay import compute_late_pick_tooltip_geometry, render_late_pick_hover_tooltip

        hover = getattr(self, 'ranked_bp_pick_hover', None)
        meta = getattr(self, 'ranked_bp_pick_bar_meta', None)
        pick_panel = getattr(self, 'ranked_bp_picks', None)
        if (not isinstance(hover, int) or not isinstance(meta, dict)
                or pick_panel is None or not pick_panel.visible):
            self.hide_ranked_bp_pick_tip()
            return
        recs = meta.get('recommendations') or ()
        if not (0 <= hover < len(recs)):
            self.hide_ranked_bp_pick_tip()
            return

        rec = recs[hover]
        bar_geo = meta['geo']
        scale = float(bar_geo.get('scale', 1.0))
        work_rect = (work_area['left'], work_area['top'], work_area['width'], work_area['height'])
        mon_rect = (mon['left'], mon['top'], mon['width'], mon['height'])
        tip_key = (
            target, mon_rect, work_rect, hover, rec.get('championId'),
            rec.get('matchupDelta'), rec.get('synergyDelta'), tuple(rec.get('compTags') or ()),
            bar_geo['x'], bar_geo['y'],
        )
        tip_panel = getattr(self, 'ranked_bp_pick_tip', None)
        if not force and tip_key == getattr(self, 'ranked_bp_pick_tip_key', None) and tip_panel is not None and tip_panel.visible:
            if getattr(pick_panel, 'hwnd', None):
                tip_panel.keep_above(pick_panel.hwnd)
            return

        tip_img = render_late_pick_hover_tooltip(rec, scale=scale)
        if tip_img is None:
            self.hide_ranked_bp_pick_tip()
            return
        tip_geo = compute_late_pick_tooltip_geometry(mon, bar_geo, tip_img.size, target[1], work_area=work_area)
        if tip_panel is None:
            tip_panel = self.ranked_bp_pick_tip = Panel(mon, log_path=SELFCHECK_LOG, decorative=True)
        tip_panel.mon = mon
        tip_panel.target_hwnd, tip_panel.target_rect, tip_panel.target_kind = target
        tip_panel.view_kind = 'ranked-bp-pick-tip'
        tip_panel.inline_anchor = tip_geo['anchor']
        tip_panel.show_decoration(tip_img)
        if getattr(pick_panel, 'hwnd', None):
            tip_panel.keep_above(pick_panel.hwnd)
        self.ranked_bp_pick_tip_key = tip_key

    def _refresh_ranked_bp_picks(self, target, mon, late_picks, *, force=False, focused=True):
        from ranked_pick_overlay import compute_late_pick_bar_geometry, render_late_pick_bar

        if (not getattr(self.settings, 'ranked_bp_counter_enabled', True)
                or not isinstance(late_picks, dict) or not late_picks.get('active')):
            self.hide_ranked_bp_picks()
            return

        recs = late_picks.get('recommendations') or []
        if not recs:
            self.hide_ranked_bp_picks()
            return

        cl, ct, cr, cb = target[1]
        scale = max(0.45, min((cb - ct) / 720.0, 2.5))
        work_area = self._cached_work_area(mon)
        work_rect = (work_area['left'], work_area['top'], work_area['width'], work_area['height'])
        mon_rect = (mon['left'], mon['top'], mon['width'], mon['height'])
        hover_raw = getattr(self, 'ranked_bp_pick_hover', None)
        hover_idx = hover_raw if isinstance(hover_raw, int) and 0 <= hover_raw < len(recs) else None
        recs_sig = tuple(
            (r.get('championId'), r.get('weightedDelta'), r.get('matchupDelta'),
             r.get('synergyDelta'), tuple(r.get('compTags') or ()))
            for r in recs
        )
        picks_key = (target, mon_rect, work_rect, late_picks.get('lane'), recs_sig, hover_idx)

        panel = getattr(self, 'ranked_bp_picks', None)
        panel_ready = panel is not None and (
            panel.visible or (not focused and getattr(panel, 'hidden_by_focus', False))
        )
        if not force and picks_key == getattr(self, 'ranked_bp_picks_key', None) and panel_ready:
            self._refresh_ranked_bp_pick_tip(target, mon, work_area, force=False)
            return

        rendered = render_late_pick_bar(late_picks, scale=scale, hover_index=hover_idx)
        if rendered is None:
            self.hide_ranked_bp_picks()
            return
        img, spots = rendered
        geo = compute_late_pick_bar_geometry(mon, target[1], img.size, work_area=work_area)
        if panel is None:
            panel = self.ranked_bp_picks = Panel(mon, log_path=SELFCHECK_LOG, decorative=True)
        panel.mon = mon
        panel.target_hwnd, panel.target_rect, panel.target_kind = target
        panel.view_kind = 'ranked-bp-picks'
        panel.inline_anchor = geo['anchor']
        if panel.show_decoration(img):
            self.ranked_bp_picks_key = picks_key
        else:
            self.ranked_bp_picks_key = None
        self.ranked_bp_pick_bar_meta = {
            'geo': geo,
            'hotspots': spots,
            'recommendations': recs,
            'lane': late_picks.get('lane'),
        }
        self._refresh_ranked_bp_pick_tip(target, mon, work_area, force=force)

    def _refresh_ranked_bp_runes(self, target, mon, my_slots, *, force=False, focused=True, pages_cache=None, late_picks=None):
        from ranked_rune_overlay import compute_rune_bar_geometry, render_rune_bar
        from ranked_runes import get_recommended_runes

        self_slot = next((s for s in (my_slots or ()) if isinstance(s, dict) and s.get('isSelf')), None)
        self_locked = bool(self_slot and self_slot.get('locked') and self_slot.get('championId'))

        # Strict mutual exclusion on the bottom-outside slot:
        #   - Local player NOT locked -> hide rune bar immediately, show late-pick Top 3 if eligible.
        #   - Local player LOCKED     -> hide late-pick bar immediately, show rune bar.
        if not self_locked:
            self.hide_ranked_bp_runes(reset_selection=True)
            self._refresh_ranked_bp_picks(target, mon, late_picks, force=force, focused=focused)
            return

        self.hide_ranked_bp_picks()
        if not getattr(self.settings, 'ranked_bp_runes_enabled', True):
            self.hide_ranked_bp_runes(reset_selection=False)
            return

        champ_id = int(self_slot['championId'])
        lane = self_slot.get('lane')
        ctx = (champ_id, lane)
        if ctx != getattr(self, 'ranked_bp_rune_context', None):
            self.ranked_bp_rune_context = ctx
            self.ranked_bp_rune_index = 0
            self.ranked_bp_runes_key = None
            self.ranked_bp_rune_tip_key = None

        if pages_cache is not None and ctx in pages_cache:
            pages = pages_cache[ctx]
        else:
            pages = get_recommended_runes(champ_id, lane)
            if pages_cache is not None:
                pages_cache[ctx] = pages
        if not pages:
            self.hide_ranked_bp_runes(reset_selection=False)
            return

        idx = int(getattr(self, 'ranked_bp_rune_index', 0))
        if not 0 <= idx < len(pages):
            idx = self.ranked_bp_rune_index = 0

        cl, ct, cr, cb = target[1]
        scale = max(0.45, min((cb - ct) / 720.0, 2.5))
        work_area = self._cached_work_area(mon)
        work_rect = (work_area['left'], work_area['top'], work_area['width'], work_area['height'])
        mon_rect = (mon['left'], mon['top'], mon['width'], mon['height'])
        from ranked_data_updater import cache_revision as ranked_data_revision

        hover_raw = getattr(self, 'ranked_bp_rune_hover', None)
        hover_dot = hover_raw if isinstance(hover_raw, int) else None
        runes_key = (target, mon_rect, work_rect, champ_id, lane, idx, len(pages), hover_dot, ranked_data_revision())

        panel = getattr(self, 'ranked_bp_runes', None)
        panel_ready = panel is not None and (
            panel.visible or (not focused and getattr(panel, 'hidden_by_focus', False))
        )
        if not force and runes_key == getattr(self, 'ranked_bp_runes_key', None) and panel_ready:
            self._refresh_ranked_bp_rune_tip(target, mon, work_area, force=False)
            return

        rendered = render_rune_bar(pages, active_index=idx, scale=scale, hover_index=hover_dot)
        if rendered is None:
            self.hide_ranked_bp_runes(reset_selection=False)
            return
        img, spots = rendered
        geo = compute_rune_bar_geometry(mon, target[1], img.size, work_area=work_area)
        if panel is None:
            panel = self.ranked_bp_runes = Panel(mon, log_path=SELFCHECK_LOG)
        panel.mon = mon
        panel.target_hwnd, panel.target_rect, panel.target_kind = target
        panel.view_kind = 'ranked-bp-runes'
        panel.inline_anchor = geo['anchor']
        if panel.show_image(img, persistent=True, hotspots=spots or None):
            self.ranked_bp_runes_key = runes_key
        else:
            self.ranked_bp_runes_key = None
        self.ranked_bp_rune_bar_meta = {
            'geo': geo,
            'hotspots': spots,
            'pages': pages,
            'champ_id': champ_id,
            'lane': lane,
        }
        self._refresh_ranked_bp_rune_tip(target, mon, work_area, force=force)

    def refresh_ranked_bp(self, target, ev, focused, *, force=False):
        """Render interactive non-activating outer Counter strips, lane dropdown, and bottom rune/late-pick bar."""
        from ranked_bp_overlay import compute_strip_geometry, render_bp_counter_strip
        from ranked_counter import (
            compute_bp_counters,
            compute_bp_late_pick_recommendations,
            prune_manual_lanes,
        )
        from ranked_data_updater import cache_revision as ranked_data_revision
        from ranked_insights import analyze_bp_comp

        p = self.panel
        if p is not None and p.desired:
            p.hide()
        self.hide_draft_right()
        if getattr(self, 'draft_panel', None) and self.draft_panel.desired:
            self.draft_panel.hide()

        bp = (ev.get('draft') or {}).get('bp')
        if not isinstance(bp, dict) or not self._bp_is_ranked_active(ev, bp):
            self.hide_ranked_bp(clear_manual=True)
            return

        # Detect new BP lobby / phase reset so manual overrides never leak across games.
        # Use unordered frozensets of cellIds so in-lobby pick-order swaps NEVER reset stats or manual lanes!
        my_cells = frozenset(s.get('cellId') for s in (bp.get('myTeam') or ()) if s.get('cellId') is not None)
        their_cells = frozenset(s.get('cellId') for s in (bp.get('theirTeam') or ()) if s.get('cellId') is not None)
        session_sig = (getattr(self, 'visit', None), bp.get('queueId'), my_cells, their_cells)
        prev_sig = getattr(self, 'ranked_bp_session_sig', None)
        if prev_sig is not None and prev_sig != session_sig:
            if isinstance(getattr(self, 'ranked_bp_manual_lanes', None), dict):
                self.ranked_bp_manual_lanes.clear()
            else:
                self.ranked_bp_manual_lanes = {}
            self.close_ranked_bp_dropdown()
            self.hide_ranked_bp_runes(reset_selection=True)
            self.hide_ranked_bp_picks()
            self._ranked_bp_eval_cache = None
            self.reset_ranked_stats()
        self.ranked_bp_session_sig = session_sig

        # Automatically prune overrides whose slot unlocked or swapped championId.
        raw_manual = getattr(self, 'ranked_bp_manual_lanes', None)
        manual_lanes = prune_manual_lanes(raw_manual, bp) if isinstance(raw_manual, dict) else {}
        self.ranked_bp_manual_lanes = manual_lanes

        if not target or target[2] != 'client':
            self.hide_ranked_bp(clear_manual=False)
            return

        if not focused:
            if _client_fully_covered(target[0], target[1]):
                self._ranked_bp_covered = True
                self.close_ranked_bp_dropdown()
                self.ranked_bp_hover_btn = None
                self.ranked_bp_rune_hover = None
                self.hide_ranked_bp_rune_tip()
                self.ranked_bp_pick_hover = None
                self.hide_ranked_bp_pick_tip()
                return
            # Keep the 4-side Ranked BP strips/runes/picks/top-edge attached in background when
            # LeagueClientUx is still visible; only collapse transient popups & hover states.
            self.close_ranked_bp_dropdown()
            self.ranked_bp_hover_btn = None
            self.ranked_bp_rune_hover = None
            self.hide_ranked_bp_rune_tip()
            self.ranked_bp_pick_hover = None
            self.hide_ranked_bp_pick_tip()

        if getattr(self, '_ranked_bp_covered', False):
            self._ranked_bp_covered = False
            force = True

        bp_enabled = getattr(self.settings, 'ranked_bp_counter_enabled', True)
        runes_enabled = getattr(self.settings, 'ranked_bp_runes_enabled', True)
        comp_enabled = getattr(self.settings, 'ranked_bp_comp_enabled', True)
        ledger_enabled = getattr(self.settings, 'ranked_ledger_enabled', True)
        stats_enabled = getattr(self.settings, 'ranked_stats_enabled', True) and not bp.get('anonymous')
        if not bp_enabled and not stats_enabled and not runes_enabled and not comp_enabled and not ledger_enabled:
            self.hide_ranked_bp(clear_manual=False)
            return

        source = getattr(self.settings, 'ranked_counter_source', 'dual')
        manual_sig = tuple(sorted(
            (side, idx, entry['championId'], entry['lane'])
            for (side, idx), entry in manual_lanes.items()
        ))
        bp_my_sig = tuple(
            (s.get('slot'), s.get('cellId'), s.get('championId'), s.get('locked'),
             bool(s.get('isSelf')), s.get('assignedPosition'))
            for s in (bp.get('myTeam') or ())
        )
        bp_their_sig = tuple(
            (s.get('slot'), s.get('cellId'), s.get('championId'), s.get('locked'))
            for s in (bp.get('theirTeam') or ())
        )
        bans_sig = tuple(bp.get('bans') or ())
        ledger_version = None
        if ledger_enabled and (bp_enabled or comp_enabled):
            ledger_svc = self._ranked_ledger_service()
            ledger_svc.ensure_local_puuid_async()
            ledger_version = ledger_svc.cache_version() if hasattr(ledger_svc, 'cache_version') else None

        eval_key = (
            bp.get('queueId'), source, bp_enabled, runes_enabled, comp_enabled, ledger_enabled,
            bans_sig, bp_my_sig, bp_their_sig, manual_sig, ledger_version, ranked_data_revision(),
        )
        eval_cache = getattr(self, '_ranked_bp_eval_cache', None)
        if eval_cache is not None and eval_cache[0] == eval_key:
            _, counters, comp_analysis, personal_matchup_sig, runes_cache, late_picks = eval_cache
        else:
            counters = (
                compute_bp_counters(bp, source=source, manual_lanes=manual_lanes)
                if (bp_enabled or runes_enabled or comp_enabled or ledger_enabled) else {
                    'active': False, 'myTeam': [], 'theirTeam': [], 'source': source,
                }
            )
            _my_c = counters.get('myTeam') or []
            _their_c = counters.get('theirTeam') or []
            _self_slot = next((s for s in _my_c if isinstance(s, dict) and s.get('isSelf') and s.get('locked')), None)
            _ally_lanes = {
                int(s['championId']): s['lane']
                for s in _my_c
                if isinstance(s, dict) and s.get('locked') and s.get('championId') and s.get('lane')
            }
            _enemy_lanes = {
                int(s['championId']): s['lane']
                for s in _their_c
                if isinstance(s, dict) and s.get('locked') and s.get('championId') and s.get('lane')
            }
            if _self_slot or _ally_lanes or _enemy_lanes:
                self.ranked_bp_final_lanes = {
                    'myChampionId': int(_self_slot['championId']) if (_self_slot and _self_slot.get('championId')) else None,
                    'myLane': _self_slot.get('lane') if _self_slot else None,
                    'allyLanes': _ally_lanes,
                    'enemyLanes': _enemy_lanes,
                }

            # Attach local 14m personal matchup micro-tags onto matching-lane enemy slots (strictly >= 3 games).
            personal_matchup_sig = ()
            if bp_enabled and ledger_enabled:
                self_lane_eff = self._ranked_bp_self_lane(bp, _my_c)
                self_champ_eff = int(_self_slot['championId']) if (_self_slot and _self_slot.get('championId')) else None
                if self_lane_eff:
                    ledger = self._ranked_ledger_service()
                    pm_entries = []
                    for eslot in _their_c:
                        if not isinstance(eslot, dict) or not eslot.get('locked') or not eslot.get('championId'):
                            continue
                        if eslot.get('lane') == self_lane_eff:
                            pm = ledger.query_personal_matchup(
                                self_lane_eff,
                                eslot['championId'],
                                my_champ_id=self_champ_eff,
                                min_games=3,
                            )
                            if pm is not None:
                                eslot['personalMatchup'] = pm
                                pm_entries.append((eslot.get('slot'), pm['championId'], pm['tag'], pm['tone']))
                    personal_matchup_sig = tuple(pm_entries)

            comp_analysis = analyze_bp_comp(_my_c, _their_c) if comp_enabled else {'active': False, 'pills': []}
            late_picks = (
                compute_bp_late_pick_recommendations(
                    bp, source=source, manual_lanes=manual_lanes, precomputed_counters=counters,
                    allow_test=bool(getattr(self.settings, 'ranked_custom_practice_enabled', False)),
                )
                if bp_enabled else {'active': False, 'recommendations': []}
            )
            runes_cache = {}
            self._ranked_bp_eval_cache = (eval_key, counters, comp_analysis, personal_matchup_sig, runes_cache, late_picks)

        allies_stats = None
        if stats_enabled:
            bp_my_team = bp.get('myTeam') or ()
            sig = (
                bp.get('queueId'),
                tuple((s.get('slot'), s.get('cellId'), s.get('championId'), s.get('assignedPosition')) for s in bp_my_team),
            )
            snapshot = self._ranked_stats_service().request_champ_select(
                bp.get('queueId'), sig, anonymous=bool(bp.get('anonymous')),
                bp_team=list(bp_my_team),
            )
            if snapshot and snapshot.get('phase') == 'champ_select' and not snapshot.get('anonymous'):
                raw_allies = snapshot.get('allies')
                if isinstance(raw_allies, list) and raw_allies and bp_my_team:
                    # Strictly align teammate_stats[idx] to bp['myTeam'][idx] by cellId whenever available.
                    by_cell = {
                        r['cellId']: r
                        for r in raw_allies
                        if isinstance(r, dict) and type(r.get('cellId')) is int
                    }
                    if by_cell and all(
                        isinstance(s, dict) and type(s.get('cellId')) is int and s['cellId'] in by_cell
                        for s in bp_my_team
                    ):
                        allies_stats = [by_cell[s['cellId']] for s in bp_my_team]
                    else:
                        allies_stats = raw_allies
                else:
                    allies_stats = raw_allies

        # Track open dropdown across pick-order swaps by cellId; auto-close if slot unlocked or swapped champ.
        open_menu = getattr(self, 'ranked_bp_open_menu', None)
        if isinstance(open_menu, dict):
            side_slots = counters.get(open_menu.get('side')) or ()
            s_idx = int(open_menu.get('slot', -1))
            cur_slot = side_slots[s_idx] if 0 <= s_idx < len(side_slots) else None
            m_cell = open_menu.get('cellId')
            if (not cur_slot or cur_slot.get('championId') != open_menu.get('championId')) and type(m_cell) is int:
                relocated = next(
                    (
                        (i, s) for i, s in enumerate(side_slots)
                        if isinstance(s, dict) and s.get('cellId') == m_cell
                    ),
                    None,
                )
                if relocated is not None:
                    open_menu['slot'], cur_slot = relocated
            if not cur_slot or not cur_slot.get('locked') or cur_slot.get('championId') != open_menu.get('championId'):
                self.close_ranked_bp_dropdown()
                open_menu = None

        mon = p.mon if p is not None else self.mons[self.last_idx or 0]
        mon_rect = (mon['left'], mon['top'], mon['width'], mon['height'])
        from ranked_stats import resolve_display_winrate
        stats_sig = tuple(
            (
                s.get('cellId'), s.get('status'), s.get('tierLabel'), resolve_display_winrate(s),
                s.get('kda'), s.get('streakTag'), s.get('premadeGroupId'), s.get('premadeLabel'),
                s.get('archetypeTag'), s.get('tiltTag'), s.get('coreTag'), s.get('dataSource'),
                bool(s.get('historyPending')),
            )
            for s in (allies_stats or ())
        )
        open_sig = (open_menu['side'], open_menu['slot']) if isinstance(open_menu, dict) else None
        hover_btn = getattr(self, 'ranked_bp_hover_btn', None)
        key = (
            target, mon_rect, bp.get('queueId'), bp_enabled, stats_enabled, source,
            bans_sig,
            tuple((s.get('slot'), s.get('cellId'), s.get('pickOrder'), s.get('championId'), s.get('locked'), s.get('assignedPosition'))
                  for s in bp.get('myTeam') or ()),
            tuple((s.get('slot'), s.get('cellId'), s.get('pickOrder'), s.get('championId'), s.get('locked'))
                  for s in bp.get('theirTeam') or ()),
            stats_sig, manual_sig, open_sig, hover_btn, personal_matchup_sig,
            ranked_data_revision(),
        )
        panels_need_restore = any(
            getattr(panel, 'desired', False)
            and not getattr(panel, 'visible', False)
            and (focused or not getattr(panel, 'hidden_by_focus', False))
            for panel in (getattr(self, 'ranked_bp_left', None), getattr(self, 'ranked_bp_right', None))
            if panel is not None
        )
        if not force and not panels_need_restore and key == getattr(self, 'ranked_bp_key', None):
            self._refresh_ranked_bp_dropdown(target, mon, force=False)
            self._refresh_ranked_bp_runes(target, mon, counters.get('myTeam') or [],
                                          force=False, focused=focused, pages_cache=runes_cache,
                                          late_picks=late_picks)
            self._refresh_ranked_bp_top_edge(target, mon, bp, counters.get('myTeam') or [],
                                             counters.get('theirTeam') or [],
                                             force=False, focused=focused, analysis=comp_analysis)
            return

        left_geo = compute_strip_geometry(mon, target[1], 'left', has_stats_header=bool(allies_stats))
        right_geo = compute_strip_geometry(mon, target[1], 'right', has_stats_header=False)
        left_active = open_menu['slot'] if (open_menu and open_menu['side'] == 'myTeam') else None
        right_active = open_menu['slot'] if (open_menu and open_menu['side'] == 'theirTeam') else None
        left_hover = hover_btn[1] if (hover_btn and hover_btn[0] == 'myTeam') else None
        right_hover = hover_btn[1] if (hover_btn and hover_btn[0] == 'theirTeam') else None

        left_slots = (counters.get('myTeam') or []) if bp_enabled else []
        right_slots = (counters.get('theirTeam') or []) if bp_enabled else []
        left_res = render_bp_counter_strip(
            left_slots, left_geo, teammate_stats=allies_stats,
            active_slot=left_active, hover_slot=left_hover, return_hotspots=True,
        )
        right_res = render_bp_counter_strip(
            right_slots, right_geo,
            active_slot=right_active, hover_slot=right_hover, return_hotspots=True,
        )
        left_img, left_spots = left_res if left_res is not None else (None, {})
        right_img, right_spots = right_res if right_res is not None else (None, {})

        self.ranked_bp_strip_meta = {
            'myTeam': {'geo': left_geo, 'hotspots': left_spots, 'slots': left_slots},
            'theirTeam': {'geo': right_geo, 'hotspots': right_spots, 'slots': right_slots},
        }

        strips_ok = True
        for attr, view_name, img, spots, geo in (
            ('ranked_bp_left', 'ranked-bp-left', left_img, left_spots, left_geo),
            ('ranked_bp_right', 'ranked-bp-right', right_img, right_spots, right_geo),
        ):
            panel = getattr(self, attr, None)
            if img is None:
                if panel is not None and panel.desired:
                    panel.hide()
                continue
            if panel is None:
                panel = Panel(mon, log_path=SELFCHECK_LOG)
                setattr(self, attr, panel)
            panel.mon = mon
            panel.target_hwnd, panel.target_rect, panel.target_kind = target
            panel.view_kind = view_name
            panel.inline_anchor = geo['anchor']
            if not panel.show_image(img, persistent=True, hotspots=spots or None):
                strips_ok = False
        self.ranked_bp_key = key if strips_ok else None
        self._refresh_ranked_bp_dropdown(target, mon, force=True)
        self._refresh_ranked_bp_runes(target, mon, counters.get('myTeam') or [],
                                      force=force, focused=focused, pages_cache=runes_cache,
                                      late_picks=late_picks)
        self._refresh_ranked_bp_top_edge(target, mon, bp, counters.get('myTeam') or [],
                                         counters.get('theirTeam') or [],
                                         force=force, focused=focused, analysis=comp_analysis)
        bp_shown = []
        for label, attr in (
            ('left', 'ranked_bp_left'),
            ('right', 'ranked_bp_right'),
            ('runes', 'ranked_bp_runes'),
            ('picks', 'ranked_bp_picks'),
            ('comp', 'ranked_bp_comp'),
            ('ban', 'ranked_bp_ban'),
        ):
            pnl = getattr(self, attr, None)
            if pnl is not None and getattr(pnl, 'desired', False):
                raw_pos = getattr(pnl, 'pos', None)
                raw_sz = getattr(pnl, 'size', None)
                pos = tuple(raw_pos) if isinstance(raw_pos, (tuple, list)) and len(raw_pos) == 2 else None
                sz = tuple(raw_sz) if isinstance(raw_sz, (tuple, list)) and len(raw_sz) == 2 else None
                vis = bool(getattr(pnl, 'visible', False))
                bp_shown.append((label, pos, sz, vis))
        diag_sig = (bp.get('queueId'), tuple(target[1]), bool(strips_ok), tuple(bp_shown))
        if diag_sig != getattr(self, '_ranked_bp_diag_sig', None):
            self._ranked_bp_diag_sig = diag_sig
            if bp_shown:
                desc = ', '.join(
                    f'{lbl}({pos[0]},{pos[1]} {sz[0]}x{sz[1]}{"" if vis else " pending"})'
                    if pos and sz else lbl
                    for lbl, pos, sz, vis in bp_shown
                )
                log(f'排位BP已刷新：queueId={bp.get("queueId")} rect={tuple(target[1])} strips_ok={strips_ok} 面板=[{desc}]')
            else:
                reason = 'BP克制开关关闭' if not bp_enabled else ('尚无已锁英雄且无队友战绩' if not allies_stats else '无可显示内容')
                log(f'排位BP未贴出：queueId={bp.get("queueId")} rect={tuple(target[1])} 原因={reason}')

    def _resolve_match_lanes(self, state, match_snap, live_pl):
        from ranked_insights import resolve_authoritative_match_lanes

        hero_id = state.get('heroId') if isinstance(state, dict) else None
        my_team = state.get('myTeam') if isinstance(state, dict) else None
        bp_lanes = getattr(self, 'ranked_bp_final_lanes', None)
        if isinstance(bp_lanes, dict) and hero_id and bp_lanes.get('myChampionId') not in (None, hero_id):
            bp_lanes = None
        loading_roster = (state.get('loadingRoster') if isinstance(state, dict) else None) or getattr(
            self, 'ranked_loading_roster_cache', None
        )
        return resolve_authoritative_match_lanes(
            hero_id,
            live_playerlist=live_pl,
            match_snapshot=match_snap,
            loading_roster=loading_roster,
            bp_lanes=bp_lanes,
            my_team=my_team,
        )

    def refresh_ranked_loading(self, owner, ev, *, force=False):
        from ranked_insights import apply_authoritative_lanes_to_teams
        from ranked_stats import (
            resolve_display_winrate,
            supplement_teams_from_live_playerlist,
            supplement_teams_from_loading_roster,
        )
        from ranked_stats_views import (
            LOADING_LAYOUT_VERSION,
            order_team_players_by_lane,
            render_loading_jungler_scout_bar,
            render_loading_ranked_row,
        )

        if not _is_ranked_mode_active(ev, getattr(self, 'settings', None)) or not getattr(self.settings, 'ranked_stats_enabled', True):
            self.clear_ranked_loading()
            return
        if isinstance(ev.get('loadingRoster'), dict):
            self.ranked_loading_roster_cache = ev['loadingRoster']
        rect = getattr(owner, 'target_rect', None)
        if not rect or rect[2] <= rect[0] or rect[3] <= rect[1]:
            self.clear_ranked_loading()
            return
        svc = self._ranked_stats_service()
        sig = (owner.target_hwnd, ev.get('queueId'), ev.get('heroId'), ev.get('gameMode'), ev.get('isCustomGame'))
        snapshot = svc.request_match(sig, self_champion_id=ev.get('heroId'))
        if not snapshot or snapshot.get('phase') != 'match':
            return
        live_pl = svc.current_live_playerlist()
        resolved = self._resolve_match_lanes(ev, snapshot, live_pl)
        team_one = list(snapshot.get('teamOne') or [])
        team_two = list(snapshot.get('teamTwo') or [])
        if isinstance(live_pl, list) and live_pl:
            team_one, team_two = supplement_teams_from_live_playerlist(
                team_one, team_two, live_pl, self_champion_id=ev.get('heroId'),
            )
        loading_roster = ev.get('loadingRoster') or getattr(self, 'ranked_loading_roster_cache', None)
        if isinstance(loading_roster, dict):
            team_one, team_two = supplement_teams_from_loading_roster(
                team_one, team_two, loading_roster,
                my_team=resolved.get('myTeam') if isinstance(resolved, dict) else None,
            )
        team_one, team_two = apply_authoritative_lanes_to_teams(team_one, team_two, resolved)
        t1_lmap = resolved.get('teamOneLanesByChamp') if isinstance(resolved, dict) else None
        t2_lmap = resolved.get('teamTwoLanesByChamp') if isinstance(resolved, dict) else None
        team_one_aligned = order_team_players_by_lane(team_one, lane_map=t1_lmap)
        team_two_aligned = order_team_players_by_lane(team_two, lane_map=t2_lmap)
        teams = (team_one_aligned, team_two_aligned)
        if not any(any(p is not None for p in side) for side in teams):
            return
        all_rows = [row for side in teams for row in side if isinstance(row, dict)]
        if (ev.get('lcuBlockedReason') == 'elevated_lockfile_empty'
                and all_rows
                and all(row.get('status') == 'hidden' for row in all_rows)):
            self.clear_ranked_loading()
            return
        scout_snap = self._request_jungler_scout(
            sig, ev, snapshot,
            [p for p in team_one_aligned if isinstance(p, dict)],
            [p for p in team_two_aligned if isinstance(p, dict)],
            resolved, live_pl,
        )
        scout_sig = (
            scout_snap.get('version'),
            scout_snap.get('status'),
            scout_snap.get('detailsSampleCount'),
            scout_snap.get('summarySampleCount'),
        ) if isinstance(scout_snap, dict) else None
        card_rows = (ev.get('loadingRoster') or {}).get('cardRows') or ()
        eff_qid = ev.get('queueId') if ev.get('queueId') is not None else snapshot.get('queueId')
        is_ranked_q = eff_qid in (420, 440)
        card_rows_sig = tuple(tuple(row) for row in card_rows) if len(card_rows) == 2 else ()
        stats_sig = tuple(
            tuple((
                (
                    p.get('championId'), p.get('position'), p.get('status'), p.get('tierLabel'),
                    bool(p.get('isSelf')), bool(p.get('isBot')),
                    resolve_display_winrate(p), p.get('kda'), p.get('champGames'), p.get('champWinRate'),
                    p.get('streakTag'), p.get('premadeGroupId'), p.get('premadeLabel'),
                    p.get('archetypeTag'), p.get('tiltTag'), p.get('coreTag'),
                    p.get('dataSource'), bool(p.get('historyPending')),
                ) if isinstance(p, dict) else None
            ) for p in side)
            for side in teams
        )
        key = (LOADING_LAYOUT_VERSION, owner.target_hwnd, tuple(rect), card_rows_sig, stats_sig, scout_sig)
        if not force and key == getattr(self, 'ranked_loading_key', None):
            return
        width, height = rect[2] - rect[0], rect[3] - rect[1]
        windows = getattr(self, 'ranked_loading_windows', None)
        if windows is None:
            windows = self.ranked_loading_windows = [None, None]
        for idx, team in enumerate(teams):
            has_canonical_lanes = sum(
                1 for p in team if isinstance(p, dict) and p.get('position') in ('top', 'jungle', 'middle', 'bottom', 'utility')
            ) >= 3
            # In Ranked (420/440), physical loading cards are strictly TOP..UTILITY left-to-right;
            # never let an unsorted card_row scramble canonical 5-slot alignment!
            row_ids = (
                None if (is_ranked_q and has_canonical_lanes)
                else (list(card_rows[idx]) if len(card_rows) == 2 and len(card_rows[idx]) == 5 else None)
            )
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

        scout_rendered = render_loading_jungler_scout_bar(scout_snap, width, height) if isinstance(scout_snap, dict) else None
        scout_win = getattr(self, 'ranked_loading_scout_window', None)
        if scout_rendered is None:
            if scout_win is not None and scout_win.desired:
                scout_win.hide()
        else:
            s_img, s_anchor = scout_rendered
            if scout_win is None:
                scout_win = self.ranked_loading_scout_window = Panel(owner.mon, log_path=SELFCHECK_LOG, decorative=True)
            scout_win.mon = owner.mon
            scout_win.target_hwnd, scout_win.target_rect, scout_win.target_kind = owner.target_hwnd, rect, 'game'
            scout_win.view_kind = 'ranked-loading-scout'
            scout_win.inline_anchor = s_anchor
            scout_win.show_decoration(s_img)

        self.ranked_loading_key = key

    @staticmethod
    def _effective_game_time(state):
        if not isinstance(state, dict):
            return None
        t = state.get('t')
        if not isinstance(t, (int, float)) or isinstance(t, bool) or t < 0:
            return None
        wall = state.get('wall')
        if isinstance(wall, (int, float)) and not isinstance(wall, bool) and wall > 0:
            return float(t) + min(6.0, max(0.0, time.time() - float(wall)))
        return float(t)

    def _refresh_ranked_tab_timers(self, owner, state, team_one, team_two, resolved, live_pl, rect, *, cursor_pos=None):
        from ranked_spell_stopwatch import (
            RankedSpellStopwatch,
            SLOTS,
            build_enemy_stopwatch_rows,
            resolve_enemy_side,
        )
        from ranked_stats_views import render_tab_stopwatch_strip

        if not getattr(self.settings, 'ranked_spell_stopwatch_enabled', False):
            self.hide_ranked_tab_timers()
            return

        sw = getattr(self, 'ranked_spell_stopwatch', None)
        if sw is None:
            sw = self.ranked_spell_stopwatch = RankedSpellStopwatch()

        enemy_key, enemy_live_team, dock_side = resolve_enemy_side(
            team_one,
            team_two,
            my_team=resolved.get('myTeam') if isinstance(resolved, dict) else None,
            my_champion_id=state.get('heroId'),
        )
        enemy_team = team_two if enemy_key == 'teamTwo' else team_one
        if not enemy_team or not any(isinstance(p, dict) for p in enemy_team):
            self.hide_ranked_tab_timers()
            return

        match_key = (owner.target_hwnd, state.get('queueId'), state.get('heroId'), enemy_key)
        sw.sync_match(match_key, active=True)
        self._ranked_stopwatch_roster = (list(enemy_team), enemy_live_team, dock_side)

        gt = self._effective_game_time(state)
        mono_now = time.monotonic()
        enemy_rows = build_enemy_stopwatch_rows(
            enemy_team,
            live_pl,
            enemy_live_team=enemy_live_team,
            game_time=gt,
            sticky_spells=sw.sticky_spells,
            diag_log=log,
            diag_seen=sw.diag_seen,
        )

        # Layout identity signature: bump layout_gen whenever row identities or ordering change
        # so delayed clicks from a prior layout are safely discarded instead of hitting the wrong champion.
        layout_identity_sig = tuple(
            (r.get('rowIndex'), r.get('playerKey'), r.get('championId'))
            for r in enemy_rows
        )
        cur_layout_gen = int(getattr(self, '_ranked_tab_timers_layout_gen', 0) or 0)
        if cur_layout_gen <= 0 or getattr(self, '_ranked_tab_timers_layout_sig', None) != layout_identity_sig:
            cur_layout_gen += 1
            self._ranked_tab_timers_layout_gen = cur_layout_gen
            self._ranked_tab_timers_layout_sig = layout_identity_sig

        # Index current clickable slots by stable playerKey so clicks bind to identity, not row index.
        row_by_player_key = {
            r['playerKey']: r
            for r in enemy_rows
            if isinstance(r, dict) and isinstance(r.get('playerKey'), str) and r['playerKey']
        }

        # Drain left/right click events from the non-activating companion window.
        panel = getattr(self, 'ranked_tab_timers_panel', None)
        clicked = False
        if panel is not None and panel.visible:
            for btn, action in panel.take_click_events():
                if not isinstance(action, str):
                    continue
                if action.startswith('timer-id:'):
                    parts = action.split(':', 4)
                    if len(parts) != 5 or not parts[1].isdigit() or parts[2] not in SLOTS or not parts[3].isdigit():
                        continue
                    ev_gen, slot_name, ev_spell_id, ev_pkey = int(parts[1]), parts[2], int(parts[3]), parts[4]
                    # Reject clicks emitted under a stale layout generation or ambiguous player identity.
                    if ev_gen != cur_layout_gen or not ev_pkey:
                        continue
                    row_match = row_by_player_key.get(ev_pkey)
                    if not isinstance(row_match, dict):
                        continue
                    spec = (row_match.get('slots') or {}).get(slot_name) or {}
                    cur_spell_id = int(spec.get('spellId') or 0) if slot_name in ('D', 'F') else 0
                    if spec.get('clickable') and cur_spell_id == ev_spell_id:
                        if sw.handle_click(
                            int(row_match.get('rowIndex', 0)),
                            slot_name,
                            btn,
                            spec.get('effectiveCd'),
                            player_key=ev_pkey,
                            enemy_team=row_match.get('enemyTeam'),
                            spell_id=spec.get('spellId'),
                            game_time=gt,
                            mono=mono_now,
                        ):
                            clicked = True
                elif action.startswith('timer:'):
                    # Legacy format fallback (only when unambiguous identity is present).
                    parts = action.split(':')
                    if len(parts) != 3 or not parts[1].isdigit() or parts[2] not in SLOTS:
                        continue
                    r_idx, slot_name = int(parts[1]), parts[2]
                    if 0 <= r_idx < len(enemy_rows):
                        row_match = enemy_rows[r_idx]
                        pkey = row_match.get('playerKey')
                        spec = (row_match.get('slots') or {}).get(slot_name) or {}
                        if spec.get('clickable') and isinstance(pkey, str) and pkey:
                            if sw.handle_click(
                                r_idx,
                                slot_name,
                                btn,
                                spec.get('effectiveCd'),
                                player_key=pkey,
                                enemy_team=row_match.get('enemyTeam'),
                                spell_id=spec.get('spellId'),
                                game_time=gt,
                                mono=mono_now,
                            ):
                                clicked = True

        # Track subtle warm-gold hover ring over clickable buttons.
        hover_action = None
        meta = getattr(self, '_ranked_tab_timers_meta', None)
        if panel is not None and panel.visible and isinstance(meta, dict):
            cpos = cursor_pos
            if cpos is None:
                pt = ctypes.wintypes.POINT()
                if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
                    cpos = (pt.x, pt.y)
            if cpos is not None:
                lx = cpos[0] - panel.pos[0]
                ly = cpos[1] - panel.pos[1]
                for act, (hl, ht, hr, hb) in (meta.get('hotspots') or {}).items():
                    if hl <= lx < hr and ht <= ly < hb:
                        hover_action = act
                        break
        self.ranked_tab_timers_hover = hover_action

        rows_sig = tuple(
            (
                r.get('championId'),
                r.get('playerKey'),
                tuple(
                    (
                        s_name,
                        (r['slots'][s_name].get('spellId')),
                        (r['slots'][s_name].get('status')),
                        (r['slots'][s_name].get('effectiveCd')),
                    )
                    for s_name in SLOTS
                ),
            )
            for r in enemy_rows
        )
        from ranked_data_updater import cache_revision as ranked_data_revision

        tick_sig = sw.render_tick_signature(game_time=gt, mono=mono_now)
        key = (owner.target_hwnd, tuple(rect), dock_side, cur_layout_gen, rows_sig, tick_sig, hover_action, ranked_data_revision())
        tab_panel = getattr(self, 'ranked_tab_panel', None)
        if not clicked and key == getattr(self, 'ranked_tab_timers_key', None) and panel is not None and panel.visible:
            if tab_panel is not None and tab_panel.visible and getattr(tab_panel, 'hwnd', None):
                panel.keep_above(tab_panel.hwnd)
            return

        enriched_rows = sw.apply_to_rows(enemy_rows, game_time=gt, mono=mono_now)
        rendered = render_tab_stopwatch_strip(
            enriched_rows,
            rect[2] - rect[0],
            rect[3] - rect[1],
            dock_side=dock_side,
            hover_action=hover_action,
            layout_gen=cur_layout_gen,
        )
        if rendered is None:
            self.hide_ranked_tab_timers()
            return

        image, anchor, hotspots = rendered
        if panel is None:
            panel = self.ranked_tab_timers_panel = Panel(owner.mon, log_path=SELFCHECK_LOG, interactive=True)
        panel.mon = owner.mon
        panel.target_hwnd, panel.target_rect, panel.target_kind = owner.target_hwnd, rect, 'game'
        panel.view_kind = 'ranked-tab-timers'
        panel.inline_anchor = anchor
        if panel.show_image(image, persistent=True, hotspots=hotspots or None):
            self.ranked_tab_timers_key = key
            self._ranked_tab_timers_meta = {'anchor': anchor, 'hotspots': hotspots, 'dockSide': dock_side}
            if tab_panel is not None and tab_panel.visible and getattr(tab_panel, 'hwnd', None):
                panel.keep_above(tab_panel.hwnd)
        else:
            self.ranked_tab_timers_key = None

    def prewarm_ranked_match(self, owner, state, *, fresh=True):
        """Background-prewarm match roster & live item gold so the very first Tab press renders immediately."""
        if not fresh or not isinstance(state, dict):
            return False
        if not _is_ranked_mode_active(state, getattr(self, 'settings', None)):
            return False
        st = state.get('state')
        if st not in ('loading', 'waiting', 'in_game', 'death'):
            return False
        stats_on = bool(getattr(self.settings, 'ranked_stats_enabled', True))
        matchup_on = bool(getattr(self.settings, 'ranked_matchup_card_enabled', True))
        sw_on = bool(getattr(self.settings, 'ranked_spell_stopwatch_enabled', False))
        if not (stats_on or matchup_on or sw_on):
            return False
        svc = self._ranked_stats_service()
        # Stopwatch-only mode: poll ONLY local 2999 live roster; NEVER trigger 10-player history HTTP!
        if not stats_on and not matchup_on:
            if st in ('in_game', 'death'):
                svc.request_live_item_gold(min_interval=3.0)
            return True
        hwnd = getattr(owner, 'target_hwnd', None) if owner is not None else None
        sig = (hwnd, state.get('queueId'), state.get('heroId'), state.get('gameMode'), state.get('isCustomGame'))
        snap = svc.request_match(sig, self_champion_id=state.get('heroId'))
        if st in ('in_game', 'death'):
            svc.request_live_item_gold(min_interval=3.0 if sw_on else 10.0)
        if isinstance(snap, dict) and snap.get('phase') == 'match':
            from ranked_insights import apply_authoritative_lanes_to_teams
            live_pl = svc.current_live_playerlist()
            resolved = self._resolve_match_lanes(state, snap, live_pl)
            t1, t2 = apply_authoritative_lanes_to_teams(
                snap.get('teamOne') or [], snap.get('teamTwo') or [], resolved
            )
            self._request_jungler_scout(sig, state, snap, t1, t2, resolved, live_pl)
        return True

    def refresh_ranked_tab(self, owner, state, focused, tab_held, *, fresh=True, trigger='Tab'):
        from ranked_data_updater import cache_revision as ranked_data_revision
        from ranked_insights import apply_authoritative_lanes_to_teams
        from ranked_stats import (
            attach_live_item_gold,
            resolve_display_winrate,
            supplement_teams_from_live_playerlist,
        )
        from ranked_stats_views import order_team_players_by_lane, render_tab_ranked_board

        stats_on = bool(getattr(self.settings, 'ranked_stats_enabled', True))
        stopwatch_on = bool(getattr(self.settings, 'ranked_spell_stopwatch_enabled', False))

        if (not focused or not tab_held or not fresh
                or not (stats_on or stopwatch_on)
                or not _is_ranked_mode_active(state, getattr(self, 'settings', None))
                or state.get('state') not in ('in_game', 'death')):
            self.hide_ranked_tab()
            return
        rect = getattr(owner, 'target_rect', None)
        if not rect or rect[2] <= rect[0] or rect[3] <= rect[1]:
            self.hide_ranked_tab()
            return
        svc = self._ranked_stats_service()
        # Stopwatch-only mode (`ranked_stats_enabled=False` & `ranked_spell_stopwatch_enabled=True`):
        # render & allow clicks on the manual stopwatch using ONLY local 2999 live roster (zero 10-player HTTP!).
        if not stats_on:
            tab_panel = getattr(self, 'ranked_tab_panel', None)
            if tab_panel is not None and tab_panel.desired:
                tab_panel.hide()
            self.ranked_tab_key = None
            svc.request_live_item_gold(min_interval=1.5)
            live_pl = svc.current_live_playerlist()
            if not isinstance(live_pl, list) or not live_pl:
                self.hide_ranked_tab_timers()
                return
            team_one, team_two = supplement_teams_from_live_playerlist(
                [], [], live_pl, self_champion_id=state.get('heroId'),
            )
            resolved = self._resolve_match_lanes(state, None, live_pl)
            team_one, team_two = apply_authoritative_lanes_to_teams(team_one, team_two, resolved)
            t1_lmap = resolved.get('teamOneLanesByChamp') if isinstance(resolved, dict) else None
            t2_lmap = resolved.get('teamTwoLanesByChamp') if isinstance(resolved, dict) else None
            team_one = order_team_players_by_lane(team_one, lane_map=t1_lmap)
            team_two = order_team_players_by_lane(team_two, lane_map=t2_lmap)
            self._refresh_ranked_tab_timers(owner, state, team_one, team_two, resolved, live_pl, rect)
            return

        sig = (owner.target_hwnd, state.get('queueId'), state.get('heroId'), state.get('gameMode'), state.get('isCustomGame'))
        snapshot = svc.request_match(sig, self_champion_id=state.get('heroId'))
        item_gold = svc.request_live_item_gold(min_interval=1.5)
        if not snapshot or snapshot.get('phase') != 'match':
            return
        if item_gold is None and isinstance(snapshot.get('itemGold'), dict):
            item_gold = snapshot.get('itemGold')
        live_pl = svc.current_live_playerlist()
        resolved = self._resolve_match_lanes(state, snapshot, live_pl)
        team_one = list(snapshot.get('teamOne') or [])
        team_two = list(snapshot.get('teamTwo') or [])
        if isinstance(live_pl, list) and live_pl:
            team_one, team_two = supplement_teams_from_live_playerlist(
                team_one, team_two, live_pl, self_champion_id=state.get('heroId'),
            )
        team_one, team_two = apply_authoritative_lanes_to_teams(team_one, team_two, resolved)
        if isinstance(item_gold, dict) or (isinstance(live_pl, list) and live_pl):
            team_one, team_two, item_gold = attach_live_item_gold(
                team_one, team_two, live_playerlist=live_pl, item_gold=item_gold,
            )
        t1_lmap = resolved.get('teamOneLanesByChamp') if isinstance(resolved, dict) else None
        t2_lmap = resolved.get('teamTwoLanesByChamp') if isinstance(resolved, dict) else None
        team_one = order_team_players_by_lane(team_one, lane_map=t1_lmap)
        team_two = order_team_players_by_lane(team_two, lane_map=t2_lmap)
        if not any(isinstance(p, dict) for p in team_one) and not any(isinstance(p, dict) for p in team_two):
            return
        stats_sig = tuple(
            tuple((
                (
                    p.get('championId'), p.get('position'), bool(p.get('isSelf')), p.get('status'), p.get('tierLabel'),
                    resolve_display_winrate(p), p.get('kda'), p.get('champGames'), p.get('champWinRate'),
                    p.get('streakTag'), p.get('premadeGroupId'), p.get('premadeLabel'), p.get('archetypeTag'),
                    p.get('tiltTag'), p.get('coreTag'), p.get('dataSource'),
                    bool(p.get('historyPending')), p.get('itemGold'),
                ) if isinstance(p, dict) else None
            ) for p in side)
            for side in (team_one, team_two)
        )
        gold_sig = (
            (
                item_gold.get('orderTotal'),
                item_gold.get('chaosTotal'),
                tuple(sorted((item_gold.get('byChampionId') or {}).items())),
                tuple(sorted((item_gold.get('byTeamChampion') or {}).items())),
                tuple(sorted((item_gold.get('byTeamPosition') or {}).items())),
            )
            if isinstance(item_gold, dict) else None
        )
        eff_qid = state.get('queueId') if state.get('queueId') is not None else snapshot.get('queueId')
        key = (owner.target_hwnd, tuple(rect), eff_qid, stats_sig, gold_sig, stopwatch_on, ranked_data_revision())
        panel = getattr(self, 'ranked_tab_panel', None)
        was_visible = bool(panel is not None and panel.visible)
        if key != getattr(self, 'ranked_tab_key', None) or panel is None or not panel.visible:
            cached = getattr(self, '_ranked_tab_render_cache', None)
            if isinstance(cached, tuple) and len(cached) == 4 and cached[0] == key and cached[1] == sig:
                image, anchor = cached[2], cached[3]
            else:
                rendered = render_tab_ranked_board(
                    team_one, team_two, rect[2] - rect[0], rect[3] - rect[1],
                    queue_id=eff_qid,
                    item_gold=item_gold,
                    with_stopwatch=stopwatch_on,
                )
                if rendered is None:
                    self.hide_ranked_tab()
                    return
                image, anchor = rendered
                try:
                    from layer_pixels import premultiplied_bgra
                    image._premultiplied_bgra = premultiplied_bgra(image)
                except Exception:
                    pass
                self._ranked_tab_render_cache = (key, sig, image, anchor)
            if panel is None:
                panel = self.ranked_tab_panel = Panel(owner.mon, log_path=SELFCHECK_LOG, decorative=True)
            panel.mon = owner.mon
            panel.target_hwnd, panel.target_rect, panel.target_kind = owner.target_hwnd, rect, 'game'
            panel.view_kind = 'ranked-tab'
            panel.inline_anchor = anchor
            if panel.show_decoration(image):
                self.ranked_tab_key = key
                if not was_visible:
                    mode_tag = eff_qid if eff_qid is not None else (state.get('gameMode') or 'unknown')
                    b_cnt = sum(1 for p in team_one if isinstance(p, dict))
                    r_cnt = sum(1 for p in team_two if isinstance(p, dict))
                    log(f'排位计分板已显示：队列={mode_tag} 触发={trigger} 队伍=蓝{b_cnt}/红{r_cnt}')

        # Opt-in companion manual stopwatch strip: zero creation & zero click interception when disabled!
        if getattr(self.settings, 'ranked_spell_stopwatch_enabled', False):
            self._refresh_ranked_tab_timers(owner, state, team_one, team_two, resolved, live_pl, rect)
        else:
            self.hide_ranked_tab_timers()

    def refresh_ranked_corner_timers(self, owner, state, focused, tab_held, *, fresh=True):
        """Show click-through right-edge residual countdown strip when stopwatch is ON, Tab is NOT held, and >=1 timer > 0."""
        from ranked_spell_stopwatch import (
            CORNER_URGENT_REMAINING_S,
            build_enemy_stopwatch_rows,
            collect_corner_stopwatch_entries,
            render_corner_stopwatch_strip,
            resolve_corner_stopwatch_side,
            should_show_corner_stopwatch,
        )

        enabled = bool(getattr(self.settings, 'ranked_spell_stopwatch_enabled', False))
        if (not enabled or not focused or tab_held or not fresh
                or not _is_ranked_mode_active(state, getattr(self, 'settings', None))
                or state.get('state') not in ('in_game', 'death')):
            self.hide_ranked_corner_timers()
            return
        rect = getattr(owner, 'target_rect', None)
        if not rect or rect[2] <= rect[0] or rect[3] <= rect[1]:
            self.hide_ranked_corner_timers()
            return
        sw = getattr(self, 'ranked_spell_stopwatch', None)
        if sw is None:
            self.hide_ranked_corner_timers()
            return
        gt = self._effective_game_time(state)
        mono_now = time.monotonic()
        if not sw.has_active_timers(game_time=gt, mono=mono_now):
            self.hide_ranked_corner_timers()
            return
        roster = getattr(self, '_ranked_stopwatch_roster', None)
        if not roster:
            self.hide_ranked_corner_timers()
            return
        enemy_team, enemy_live_team = roster[0], roster[1]
        enemy_side = roster[2] if len(roster) >= 3 else ('left' if str(enemy_live_team or '').upper() == 'ORDER' else 'right')
        corner_side = resolve_corner_stopwatch_side(enemy_side)
        svc = self._ranked_stats_service()
        live_pl = svc.current_live_playerlist()
        enemy_rows = build_enemy_stopwatch_rows(
            enemy_team,
            live_pl,
            enemy_live_team=enemy_live_team,
            game_time=gt,
            sticky_spells=sw.sticky_spells,
        )
        enriched_rows = sw.apply_to_rows(enemy_rows, game_time=gt, mono=mono_now)
        entries = collect_corner_stopwatch_entries(enriched_rows)
        if not should_show_corner_stopwatch(enabled=enabled, tab_held=tab_held, entries=entries):
            self.hide_ranked_corner_timers()
            return

        entry_sig = tuple(
            (e['rowIndex'], e['slot'], e['championId'], e['spellId'], e['displaySec'], e['remaining'] < CORNER_URGENT_REMAINING_S)
            for e in entries
        )
        key = (owner.target_hwnd, tuple(rect), corner_side, entry_sig)
        panel = getattr(self, 'ranked_corner_timers_panel', None)
        if key == getattr(self, 'ranked_corner_timers_key', None) and panel is not None and panel.visible:
            return
        rendered = render_corner_stopwatch_strip(entries, rect[2] - rect[0], rect[3] - rect[1], side=corner_side)
        if rendered is None:
            self.hide_ranked_corner_timers()
            return
        image, anchor = rendered
        if panel is None:
            # Pure click-through decorative layered window (WS_EX_TRANSPARENT | WS_EX_NOACTIVATE).
            panel = self.ranked_corner_timers_panel = Panel(owner.mon, log_path=SELFCHECK_LOG, decorative=True)
        panel.mon = owner.mon
        panel.target_hwnd, panel.target_rect, panel.target_kind = owner.target_hwnd, rect, 'game'
        panel.view_kind = 'ranked-corner-timers'
        panel.inline_anchor = anchor
        if panel.show_decoration(image):
            self.ranked_corner_timers_key = key
        else:
            self.ranked_corner_timers_key = None

    def refresh_ranked_matchup(self, owner, state, focused, tilde_held, *, fresh=True):
        """Show compact solo 1v1 or bot-duo panoramic matchup card when holding `~` or toggled via Alt+~ / Alt+B."""
        from ranked_data_updater import cache_revision as ranked_data_revision
        from ranked_insights import build_ranked_matchup_card
        from ranked_matchup_overlay import (
            extract_matchup_item_gold,
            matchup_live_cache_key,
            render_matchup_card,
        )

        if (not focused or not tilde_held or not fresh
                or not getattr(self.settings, 'ranked_matchup_card_enabled', True)
                or not _is_ranked_mode_active(state, getattr(self, 'settings', None))
                or state.get('state') not in ('in_game', 'death')
                or not state.get('heroId')):
            self.hide_ranked_matchup()
            return
        rect = getattr(owner, 'target_rect', None)
        if not rect or rect[2] <= rect[0] or rect[3] <= rect[1]:
            self.hide_ranked_matchup()
            return
        hero_id = int(state['heroId'])
        svc = self._ranked_stats_service()
        item_gold = svc.request_live_item_gold(min_interval=1.5)
        live_pl = svc.current_live_playerlist()
        match_snap = svc.current()
        match_sig = (owner.target_hwnd, state.get('queueId'), hero_id, state.get('gameMode'), state.get('isCustomGame'))
        if not match_snap or match_snap.get('phase') != 'match':
            match_snap = svc.request_match(match_sig, self_champion_id=hero_id)
        if item_gold is None and isinstance(match_snap, dict) and isinstance(match_snap.get('itemGold'), dict):
            item_gold = match_snap.get('itemGold')
        resolved = self._resolve_match_lanes(state, match_snap, live_pl)
        scout_snap = None
        if isinstance(match_snap, dict) and match_snap.get('phase') == 'match':
            from ranked_insights import apply_authoritative_lanes_to_teams
            t1_scout, t2_scout = apply_authoritative_lanes_to_teams(
                match_snap.get('teamOne') or [], match_snap.get('teamTwo') or [], resolved
            )
            scout_snap = self._request_jungler_scout(match_sig, state, match_snap, t1_scout, t2_scout, resolved, live_pl)
        scout_sig = (
            scout_snap.get('version'),
            scout_snap.get('status'),
            scout_snap.get('detailsSampleCount'),
            scout_snap.get('summarySampleCount'),
        ) if isinstance(scout_snap, dict) else None
        my_lane = resolved.get('myLane')
        my_team = resolved.get('myTeam')
        allies_by_lane = resolved.get('alliesByLane') or {}
        enemies_by_lane = resolved.get('enemiesByLane') or {}
        data_rev = ranked_data_revision()
        gt = self._effective_game_time(state)
        is_test_mode = (not _is_ranked_event(state)) and _is_ranked_test_event(state)
        is_practice_no_enemy = is_test_mode and len(resolved.get('enemyChampions') or ()) == 0
        is_1v1_practice = (
            len(resolved.get('allyChampions') or ()) <= 1
            and len(resolved.get('enemyChampions') or ()) <= 1
            and not resolved.get('authoritative')
        )
        if is_practice_no_enemy:
            mode_label = (
                '训练模式'
                if (str(state.get('gameMode') or '').upper() == 'PRACTICETOOL' or state.get('queueId') == 3140)
                else '自定义测试'
            )
            live_gold = None
            key = (owner.target_hwnd, tuple(rect), 'practice_no_enemy', hero_id, my_lane, mode_label, data_rev)
        elif my_lane in ('bottom', 'utility') and not is_1v1_practice:
            mode_label = '训练模式'
            ally_adc = allies_by_lane.get('bottom') or (hero_id if my_lane == 'bottom' else None)
            ally_sup = allies_by_lane.get('utility') or (hero_id if my_lane == 'utility' else None)
            enemy_adc = enemies_by_lane.get('bottom')
            enemy_sup = enemies_by_lane.get('utility')
            live_gold = extract_matchup_item_gold(
                {
                    'kind': 'bot_duo',
                    'allyAdcId': ally_adc,
                    'allySupportId': ally_sup,
                    'enemyAdcId': enemy_adc,
                    'enemySupportId': enemy_sup,
                },
                item_gold,
                my_team=my_team,
            )
            live_sig = matchup_live_cache_key(gt, live_gold)
            key = (
                owner.target_hwnd, tuple(rect), 'bot_duo', hero_id, my_lane,
                ally_adc, ally_sup, enemy_adc, enemy_sup,
                data_rev, scout_sig, live_sig,
            )
        else:
            mode_label = '训练模式'
            enemy_cid = resolved.get('enemyChampionId')
            live_gold = extract_matchup_item_gold(
                {'kind': 'solo', 'myChampionId': hero_id, 'enemyChampionId': enemy_cid},
                item_gold,
                my_team=my_team,
            )
            live_sig = matchup_live_cache_key(gt, live_gold)
            key = (owner.target_hwnd, tuple(rect), 'solo', hero_id, enemy_cid, my_lane, data_rev, scout_sig, live_sig)
        panel = getattr(self, 'ranked_matchup_panel', None)
        if key == getattr(self, 'ranked_matchup_key', None) and panel is not None and panel.visible:
            return
        cached = getattr(self, '_ranked_matchup_render_cache', None)
        if isinstance(cached, tuple) and len(cached) == 4 and cached[0] == key and cached[1] == match_sig:
            image, anchor = cached[2], cached[3]
        else:
            card_data = build_ranked_matchup_card(
                hero_id,
                resolved_lanes=resolved,
                practice_test=is_test_mode,
                practice_mode_label=mode_label,
            )
            if live_gold is None and isinstance(card_data, dict):
                live_gold = extract_matchup_item_gold(card_data, item_gold, my_team=my_team)
            rendered = render_matchup_card(
                card_data,
                rect[2] - rect[0],
                rect[3] - rect[1],
                jungler_scout=scout_snap,
                live_game_time=gt,
                live_item_gold=live_gold,
                my_team=my_team,
            )
            if rendered is None:
                self.hide_ranked_matchup()
                return
            image, anchor = rendered
            try:
                from layer_pixels import premultiplied_bgra
                image._premultiplied_bgra = premultiplied_bgra(image)
            except Exception:
                pass
            self._ranked_matchup_render_cache = (key, match_sig, image, anchor)
        if panel is None:
            panel = self.ranked_matchup_panel = Panel(owner.mon, log_path=SELFCHECK_LOG, decorative=True)
        panel.mon = owner.mon
        panel.target_hwnd, panel.target_rect, panel.target_kind = owner.target_hwnd, rect, 'game'
        panel.view_kind = 'ranked-matchup-card'
        panel.inline_anchor = anchor
        if panel.show_decoration(image):
            self.ranked_matchup_key = key

    def draft_rail_event(self, event):
        return {**event,'draftBenchOpen':getattr(self,'draft_bench_open',False)}

    def hide_draft(self):
        if self.draft_auto_rows:
            self.draft_auto_rows.set(False)
        if self.mode == 'draft' and self.panel is not None and self.panel.desired:
            self.panel.hide()
        self.hide_draft_right()
        self.hide_ranked_bp(clear_manual=True)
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

    def release_draft_assets(self):
        reader = getattr(self, 'draft_initial', None)
        if reader is not None:
            self.draft_initial = None
            reader.close()
        for name in ('draft_panel', 'draft_right'):
            panel = getattr(self, name, None)
            if panel is not None:
                panel.close()
                setattr(self, name, None)
        self.draft_right_key = self.draft_art = self.draft_painted = None
        panel = getattr(self, 'panel', None)
        if (getattr(panel, 'view_kind', None) == 'draft'
                and not panel.desired and not panel.visible):
            panel._free_bitmap()
        for name, caches in (
            ('draft_attached', ('_strip', '_portrait_at')),
            ('draft_bench_geometry', ('_reference_patch',)),
            ('initial_draft_cards', ('_reference',)),
            ('draft_sheet_views', ('_medal_face',)),
        ):
            module = sys.modules.get(name)
            if module is not None:
                for key in caches:
                    getattr(module, key).cache_clear()

    def release_match_assets(self):
        from perf_runtime import process_memory
        start = time.monotonic()
        before = process_memory().get('privateMiB')
        self.cancel_exit_probe()
        self._pending_choice_probe = None
        self._card_button_down = False
        self.measured_choice = self.guide_frames = self.guide_probe_key = None
        self.choice_probe_at = self.guide_probe_at = 0
        for attr in ('_choice_probe_worker', '_exit_worker'):
            pool = getattr(self, attr)
            if pool is not None:
                setattr(self, attr, None)
                pool.shutdown(wait=False, cancel_futures=True)
        dropped = []
        for name, keys in (
                ('tab_banner', ('_backdrop_mask', '_portrait_mask')),
                ('draft_attached', ('_strip', '_portrait_at')),
                ('panel_tactical', ('_icon', 'splash')),
                ('panel_design', ('_augment_icon',)),
                ('choice_hover', ('surface',)),
                ('game_status_badge', ('_entry_image', '_status_row', 'hud_image')),
                ('game_status_badge_engraved', ('render_engraved', 'engraved_signal_overlay')),
                ('death_rune_leaders', ('_draw',))):
            module = sys.modules.get(name)
            if module is None:
                continue
            for key in keys:
                cached = getattr(module, key, None)
                if not hasattr(cached, 'cache_clear'):
                    continue
                count = cached.cache_info().currsize
                if count:
                    cached.cache_clear()
                    dropped.append(f'{name}.{key}={count}')
        after = process_memory().get('privateMiB')
        duration = time.monotonic() - start
        METRICS.record('match_assets_release', duration)
        log(f'退局清理 面板私有提交MiB={before}->{after} 耗时ms={duration*1000:.2f} '
            f'图像缓存项 {",".join(dropped) or "0"}')

    def refresh_initial_draft(self, owner, target, draft, now, focused):
        from initial_draft_cards import InitialDraftCards

        if getattr(self, 'draft_initial', None) is None:
            self.draft_initial = InitialDraftCards(log)
        cards = self.draft_initial
        cards.note_focus(focused)
        choices = tuple(draft.get('initialChoices') or ())
        if draft.get('initialPreview') and (not focused or time.time() >= draft.get('initialPreviewUntil', 0)):
            cards.reset()
            readings = None
        elif focused:
            readings = cards.find(target, choices, self.choice_capture, now=now,
                                  read_titles=draft.get('readInitialTitles') is True,
                                  release_capture=self.release_capture)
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
                cards.note_presented(attached)
                panel.initial_card_image = image if attached else None
        elif self.draft_panel and self.draft_panel.desired:
            self.draft_panel.hide()

    def _bench_layout(self, target, focused, now):
        from draft_bench_geometry import bench_slots, footer_boxes
        l,t,r,b = target[1]
        w,h = r-l,b-t
        viewport = (target[0],w,h)
        cached = self.draft_slot_layout
        if not cached or cached[0] != viewport:
            cached = (viewport,bench_slots(w,h),0,0.)
        _,frames,attempt,due = cached
        if attempt == -1:
            return frames
        if not focused:
            self.draft_slot_layout = (viewport,frames,0,0.)
            return frames
        if now >= due and HEAVY_WORK.allow():
            try:
                shot = self.choice_capture().grab(
                    {'left':l,'top':t,'width':w,'height':max(1,round(h*.10))})
                measured = bench_slots(w,h,_capture_rgb(shot),measured_only=True)
            except (OSError, ValueError, RuntimeError, MemoryError, mss.exception.ScreenShotError):
                measured = ()
                if getattr(self, '_choice_capture', None) is not None:
                    try:
                        self.release_capture()
                    except (OSError, RuntimeError, mss.exception.ScreenShotError):
                        pass
            if measured and footer_boxes(measured,h):
                self.draft_slot_layout = (viewport,measured,-1,0.)
                return measured
            if measured:
                frames = ()
            delays = (.18,.55,1.20)
            due = now+delays[attempt] if attempt < len(delays) else float('inf')
            cached = (viewport,frames,attempt+1,due)
        self.draft_slot_layout = cached
        return frames

    def refresh_draft(self, *, force=False, focused_override=False):
        from draft_attached import bench_can_attach, bench_leader, render_bench, render_rail, render_team_tab, render_team_ranks
        from overlay_policy import draft_rail_layout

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
        focused = bool(focused_override or self.frame_target is _UNBOUND or self.is_ranked_bp_focused(target))
        draft = ev.get('draft') or {}
        bp = draft.get('bp')
        if isinstance(bp, dict) and self._bp_is_ranked_active(ev, bp):
            self.refresh_ranked_bp(target, ev, focused, force=force)
            return
        self.hide_ranked_bp(clear_manual=True)
        l,t,r,b = target[1]
        width,height = r-l,b-t
        candidates = draft.get('bench') or ()

        def note_bench(status):
            state = (width, height, len(candidates), status)
            if state != getattr(self, '_bench_diagnostic', None):
                self._bench_diagnostic = state
                log(f'draft-bench size={width}x{height} count={len(candidates)} status={status}')

        if draft.get('initialSelectionPending'):
            note_bench('initial')
            if self.draft_auto_rows:
                self.draft_auto_rows.set(False)
            if p.desired:
                p.hide()
            self.hide_draft_right()
            self.refresh_initial_draft(p, target, draft, now, focused)
            return
        if not draft.get('selfChampionId'):
            note_bench('pending')
            self.hide_draft()
            return
        initial_cards = getattr(self, 'draft_initial', None)
        if initial_cards is not None and initial_cards.scope is not None:
            if self.draft_panel and self.draft_panel.desired:
                self.draft_panel.hide()
            initial_cards.reset()
        rank_enabled = self.settings.draft_rank_enabled
        frame_width = self.settings.draft_rank_frame_width if self.settings.draft_rank_frame else 0
        bench = tuple(candidates) if rank_enabled or frame_width else ()
        p.target_rect = target[1]
        scale = self.content_scale('draft',ev)
        choice = getattr(self,'draft_rail_choice',None)
        preference = choice[1] if choice and choice[0]==self.visit else None
        if not self.settings.draft_team_enabled or self.settings.draft_team_on_rows:
            slot = 'ranks' if self.settings.draft_team_enabled else 'hidden'
            anchor = None
            self.draft_rail_choice = None
        else:
            slot,anchor,scale = draft_rail_layout(p.mon,target[1],scale,preference=='fold')
        self.refresh_draft_right(target,draft)
        if self.draft_auto_rows:
            self.draft_auto_rows.set(slot=='ranks' and not self.settings.draft_team_on_rows)
        self.draft_rail_slot=slot
        p.draft_rail_slot=slot
        self.draft_rail_scale=scale
        frames = self._bench_layout(target,focused,now)[:len(bench)] if bench else ()
        self.draft_frames = frames if len(frames) == len(bench) and bench_can_attach(frames,height) else None
        attached = bool(self.draft_frames)
        fallback = bench if rank_enabled and not attached else ()
        order = tuple(m.get('championId') if isinstance(m,dict) else None
                      for m in (draft.get('team') or ())) if slot=='ranks' else ()
        layout = (bool(fallback),slot,anchor,target,scale,order)
        if slot=='hidden':
            if p.desired:
                p.hide()
            self.draft_layout = None
        elif force or layout != self.draft_layout or (not p.desired and not (
                slot=='ranks' and getattr(p,'inline_anchor',None) is None)):
            p.inline_anchor = anchor
            if slot=='ranks':
                rendered=render_team_ranks(ev,width,height)
                if rendered is None:
                    if p.desired:
                        p.hide()
                    p.inline_anchor=None
                    shown=True
                else:
                    image,p.inline_anchor=rendered
                    p.display_visit=self.visit
                    shown=p.show_image(image,hotspots={})
            elif slot=='tab':
                image=render_team_tab(scale)
                p.display_visit=self.visit
                shown=p.show_image(image,hotspots={'draft-team-open':(0,0,*image.size)})
            else:
                from draft_sheet_views import rune_controls
                displayed=self.draft_rail_event(ev)
                image=render_rail(displayed,scale,bench_fallback=fallback)
                controls=rune_controls(scale,bench=bool(fallback))
                shown=self.paint_panel(p,image,controls)
            self.draft_layout = layout if shown else None
        if not attached:
            note_bench('none' if not candidates else 'disabled' if not bench else 'unsafe')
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
                self._bench_has_pixels = self.draft_art[1].getbbox() is not None
            panel.initial_card_image = None
            _, image, anchor = self.draft_art
            panel.inline_anchor = anchor
            self.draft_painted = key if panel.show_decoration(image) else None
        if not self._bench_has_pixels:
            note_bench('nodata')
        else:
            note_bench('ok' if self.draft_painted and self.draft_panel.visible else 'hidden')

    def show_loading(self, ev):
        """Attach historical readings to confirmed loading cards."""
        settings = getattr(self, 'settings', None)
        is_ranked_mode = _is_ranked_mode_active(ev, settings)
        is_non_kiwi = _is_non_kiwi_match_event(ev, settings)
        if is_ranked_mode:
            if not getattr(self.settings, 'ranked_stats_enabled', True):
                self.clear_loading()
                return True
        elif is_non_kiwi:
            self.clear_loading()
            return False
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
        self.hide_ranked_matchup()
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
        self.route_hits = {}
        if getattr(self, 'route_light', None):
            self.route_light.hide()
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
            panels = (
                self.panel, self.draft_panel, right,
                getattr(self, 'ranked_bp_left', None),
                getattr(self, 'ranked_bp_right', None),
                getattr(self, 'ranked_bp_runes', None),
                getattr(self, 'ranked_bp_picks', None),
                getattr(self, 'ranked_bp_comp', None),
                getattr(self, 'ranked_bp_bans', None),
            )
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
        if previous.get('initialPreview') or current.get('initialPreview'):
            self.hide_draft()
            return False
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
        slot=getattr(self,'draft_rail_slot',None)
        if not self.settings.draft_team_enabled or slot in ('tab','hidden'):
            if p.desired and (not self.settings.draft_team_enabled or slot=='hidden'):
                p.hide()
            self.draft_event = {**old, 'draft': current, 'heroId': state.get('heroId')}
            if hero_changed and slot=='tab':
                self.draft_event.update(build_strategy_event(state),draft=current,pageIndex=0)
            if p.target_rect:
                self.refresh_draft_right((p.target_hwnd,p.target_rect,'client'),current)
            return bool((slot=='tab' and p.visible) or (self.draft_panel and self.draft_panel.visible)
                        or (self.draft_right and self.draft_right.visible))
        if slot=='ranks':
            from draft_attached import render_team_ranks
            ev = {**old,'draft':current,'heroId':state.get('heroId')}
            if hero_changed:
                ev.update(build_strategy_event(state),draft=current,pageIndex=0)
            self.draft_event=ev
            if p.target_rect:
                l,t,r,b=p.target_rect
                updated=render_team_ranks(ev,r-l,b-t)
                if updated and p.visible and p.backgrounded and updated[1]==p.inline_anchor:
                    if not p.update_retained_image(updated[0]):
                        p.hide()
                elif p.backgrounded or not updated:
                    p.hide()
                self.refresh_draft_right((p.target_hwnd,p.target_rect,'client'),current)
            self.draft_layout=None
            return bool(p.visible or (self.draft_panel and self.draft_panel.visible)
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
        scale = getattr(self,'draft_rail_scale',None) or self.content_scale('draft',ev)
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
        if getattr(self, 'route_light', None):
            self.route_light.hide()
        self.choice_glow.hide()
        self.choice_hover.hide()
        self.choice_suspended = True
        if self.comparison_panel:
            self.comparison_panel.hide()

    def tick_choice_press(self, target, keys, now):
        if getattr(self, 'capture_dormant', False):
            self.cancel_exit_probe()
            self._card_button_down = False
            return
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

    def tick_choice_visibility(self, focused=True):
        if getattr(self, 'capture_dormant', False):
            self._pending_choice_probe = None
            return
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
                    present, lane, elapsed = result[:3]
                    METRICS.record('card_visible_probe',elapsed)
                    self.choice_probe_misses = 0 if present else self.choice_probe_misses + 1
                    if present:
                        if self.choice_suspended:
                            self.choice_suspended = False
                            self.choice_redraw = True
                        if inspect_lane and lane != self.choice_detail_lane:
                            self.choice_detail_lane = lane
                            self.choice_redraw = True
                        if (len(result) > 3 and result[3] and focused and not lane
                                and not self.choice_redraw):
                            if layout.pop('_footerEarlyLine', None):
                                layout['_footerCleared'] = True
                            elif layout.get('_footerRechecks'):
                                layout['_footerRechecks'] -= 1
                                self.choice_redraw = True
                                METRICS.count('footer_clear_recheck')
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
        witness = None
        if (focused and inspect_lane and not self.choice_suspended and not self.choice_redraw
                and not self.choice_detail_lane):
            if layout.get('_footerRechecks'):
                from choice_layout import next_footer_witness
                witness = next_footer_witness(layout)
            else:
                witness = layout.get('_footerEarlyLine')
        future = self._choice_probe_worker.submit(probe_choice_visibility, target[1],
            tuple(layout['frames']), occlusions, inspect_lane, tails, witness)
        self._pending_choice_probe = (future, layout, visit, target, inspect_lane)

    def tick(self, focused=True):
        METRICS.flush()
        if self.panel is not None:
            if not getattr(self, 'capture_dormant', False) and HEAVY_WORK.allow() and self.mode=='pick' and self.choice_probe:
                self.tick_choice_visibility(focused)
            self.panel.tick(allow_background=not focused)
            if focused or (self.mode in ('draft','strategy') and self.panel.target_kind == 'client'):
                self.consume_actions(self.panel)
            if self.mode == 'loading' and self.loading_event and self.panel.target_kind == 'game':
                settings = getattr(self, 'settings', None)
                if _is_ranked_mode_active(self.loading_event, settings):
                    self.refresh_ranked_loading(self.panel, self.loading_event)
                    for window in getattr(self, 'ranked_loading_windows', ()) or ():
                        if window and window.desired:
                            window.tick(allow_background=not focused)
                    scout_win = getattr(self, 'ranked_loading_scout_window', None)
                    if scout_win and scout_win.desired:
                        scout_win.tick(allow_background=not focused)
                elif not _is_non_kiwi_match_event(self.loading_event, settings) and not getattr(self, 'capture_dormant', False):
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
                for attr in (
                    'ranked_bp_left', 'ranked_bp_right',
                    'ranked_bp_runes', 'ranked_bp_picks', 'ranked_bp_comp', 'ranked_bp_bans',
                ):
                    bp_win = getattr(self, attr, None)
                    if bp_win and bp_win.desired:
                        bp_win.tick(allow_background=not focused)
                for attr in ('ranked_bp_dropdown', 'ranked_bp_rune_tip', 'ranked_bp_pick_tip'):
                    bp_win = getattr(self, attr, None)
                    if bp_win and bp_win.desired:
                        bp_win.tick(allow_background=False)
                self._keep_ranked_bp_popups_above()
                bp_target = foreground_target() if self.frame_target is _UNBOUND else self.frame_target
                bp_changed = self.consume_ranked_bp_actions(target=bp_target, focused=focused)
                just_opened = bool(getattr(self, '_bp_menu_just_opened', False))
                self._bp_menu_just_opened = False
                effective_focused = focused or just_opened
                bp_changed = self.poll_ranked_bp_dropdown(effective_focused) or bp_changed
                self.refresh_draft(force=bp_changed, focused_override=just_opened)
            for attr in ('ranked_tab_panel', 'ranked_tab_timers_panel', 'ranked_corner_timers_panel', 'ranked_matchup_panel'):
                ranked_win = getattr(self, attr, None)
                if ranked_win and ranked_win.desired:
                    ranked_win.tick(allow_background=False)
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
        with open(advice, 'rb') as f:
            for line in f:
                if not line.endswith(b'\n'):
                    break
                try:
                    e = json.loads(line)
                except (ValueError, UnicodeError, RecursionError):
                    continue
                if isinstance(e, dict) and e.get('winrate'):
                    ev = e
    except OSError:
        pass
    return ev


def tail_event(advice=ADVICE):
    """文件里最后一条完整事件（bounded suffix + 末尾坏行/半行 fail-closed，避免重启复活旧对局）。"""
    tail = advice if isinstance(advice, JsonTail) else JsonTail(advice)
    rows = tail.snapshot(latest=True)
    return rows[-1] if rows else None


def start_offset():
    """启动位置 = 文件末尾。只处理启动之后写进来的建议; 绝不回放历史对局, 否则一启动就把上一局的面板贴到屏幕上。"""
    try:
        return os.path.getsize(ADVICE)
    except OSError:
        return 0


def recent_records(path):
    tail = path if isinstance(path, JsonTail) else JsonTail(path)
    yield from tail.snapshot()


def _resume_overlay(policy, state_tail, detector_tail, advice_tail):
    """Resume a fresh KIWI hand or a fresh Ranked / lobby state."""
    state = tail_event(state_tail)
    now = time.time()
    if not state:
        return
    if not policy.confirmed_kiwi(state, now):
        wall = state.get('wall')
        is_ranked_or_lobby = (
            state.get('queueId') in (420, 440)
            or state.get('isRankedTest') is True
            or state.get('gameMode') == 'CLASSIC'
            or state.get('state') in ('offline', 'champ_select')
        )
        if is_ranked_or_lobby and type(wall) in (int, float) and 0 <= now - wall < 15:
            policy.update_state(state, wall)
        return
    policy.update_state(state, state['wall'])
    if state['state'] not in ('in_game', 'death'):
        return
    latest = None
    for record in recent_records(detector_tail):
        kind = record.get('event')
        if kind == 'game_end':
            latest = None
            stamp = record.get('t')
            if type(stamp) in (int, float) and stamp >= policy.state_at:
                policy.update_state({}, now)
                return
        elif kind == 'game_ready' or record.get('gameMode') not in (None, 'KIWI'):
            latest = None
        elif kind == 'choice_observation':
            latest = record
    if not latest or latest.get('gameMode') != 'KIWI' or latest.get('state') != 'OPEN':
        return
    if state.get('liveSession') is not None and state['liveSession'] != latest.get('liveSession'):
        return
    stamp, slots = latest.get('t'), latest.get('visible_slots')
    now = time.time()
    if (type(stamp) not in (int, float) or not now-policy.OBSERVATION_TTL <= stamp <= now+.001
            or not isinstance(slots, list) or len(slots) not in (3, 4)
            or any(not isinstance(s, list) or len(s) > 1 or (s and not isinstance(s[0], str)) for s in slots)):
        return
    policy.observe_choice(latest)
    if policy.offer_id:
        for event in recent_records(advice_tail):
            if (event.get('event') == 'game_end' and type(event.get('ts')) in (int, float)
                    and event['ts'] >= max(stamp, policy.state_at)):
                policy.clear_choice(now)
                policy.update_state({}, now)
                return
            captured = event.get('capturedAt')
            if ((state.get('heroId') is None or event.get('heroId') == state['heroId'])
                    and type(captured) in (int, float) and 0 <= captured <= stamp):
                policy.advice(event, now)


def _manual_report(book, tab, baseline, was_pinned):
    signal = _manual_hold
    signal.frames += 1
    if signal.report and signal.frames % 400 == 0:
        signal.report(f'玩法键 前台采样={signal.frames} 窗口按下={signal.raw_presses} '
                      f'轮询命中采样={signal.poll_hits} 累计按下={signal.presses}')
    if not signal.report or not (signal.observed or signal.makes or signal.breaks):
        return
    if not book.key_down:
        reason = '采样前已松开' if signal.makes else '已松开'
    elif book.previous.intersection((0x11, 0x12, 0x5B, 0x5C, 0x1B)) and not book.held:
        reason = '组合或取消'
    elif baseline:
        reason = '前台或对局切换，等待松开'
    elif tab:
        reason = '计分板优先'
    elif book.pinned:
        reason = '圆标已固定'
    elif was_pinned:
        reason = '关闭固定面板'
    elif book.held:
        reason = '请求显示'
    elif book.deferred:
        reason = '等待确认'
    else:
        reason = '等待重新按下'
    if signal.makes or signal.breaks or (reason != signal.decision and reason == '请求显示'):
        channel = ('延续', '窗口', '轮询', '双路', '独立组件', '窗口与组件', '轮询与组件', '多路')[signal.channels]
        edges = ",".join(("按" if down else "松") + _input_clock(ms)
                         for ms, down in signal.edge_times)
        timing = (" 收到=" + edges) if edges else ""
        signal.report(f'玩法键 累计按下={signal.presses} 按下={signal.makes} 松开={signal.breaks} '
                      f'来源={channel} 处理={reason} 访问={book.visit}{timing}')
        signal.decision = reason
    signal.edge_times.clear()
    signal.makes = signal.breaks = signal.channels = 0


def _manual_input(guide, window, receiver, game, key_state, tab, entry, *, tab_switch, rearm):
    bound = _manual_hold.sync(receiver, game)
    if foreground() != game:
        return None
    pid = _manual_hold.pid if bound else _window_pid(game)
    if not pid or pid != window.pid:
        window.clear()
        return None
    def book_value(value, raw_up=False):
        session = _manual_hold.session
        if session.words is not None and foreground() == game and _window_pid(game) == pid:
            was_held = session.live and session.last_down
            down, changed = session.sample(pid, game)
            if raw_up:
                if down:
                    session.block_sequence = session.sequence
                    session.last_down = False
                _manual_hold.observe(False, 1)
                return 0
            if _manual_hold.down and not _manual_hold.raw_book_key:
                return value
            if down is not None:
                if changed and down and was_held and book.key_down and not (value & 0x8000):
                    book.previous.discard(BOOK_KEY)
                    book.held = book.deferred = False
                    _manual_hold.observe(False, 4)
                _manual_hold.observe(down, 4)
                return 0x8000 if down else 0
        _manual_hold.observe(bool(value & 0x8000), 2)
        return value
    if bound:
        def key_state(key):
            value = _manual_hold.key_state(key) if _manual_hold.game == game else 0
            raw_up = False
            if key == BOOK_KEY and _manual_hold.game == game and _manual_hold.released:
                _manual_hold.released = False
                if _manual_hold.down:
                    book.previous.discard(BOOK_KEY)
                    book.held = book.deferred = False
                else:
                    value = 0
                    raw_up = True
            if key == BOOK_KEY and _manual_hold.game == game:
                return book_value(value, raw_up)
            return value
    else:
        poll = key_state
        def key_state(key):
            value = poll(_manual_hold.book_vk if key == BOOK_KEY else key)
            if key == BOOK_KEY:
                if value & 0x8000:
                    _manual_hold.poll_hits += 1
                return book_value(value)
            return value
    book = guide.book
    was_pinned = book.pinned
    fresh = book.identity is None
    changed = book.identity is not None and book.identity != guide.identity
    opened = book.poll(guide, True, key_state, tab, entry, tab_switch=tab_switch)
    if rearm or changed:
        book.deferred = False
    if foreground() != game or (bound and _manual_hold.game != game):
        return None
    _manual_report(book, tab, changed or (rearm and fresh), was_pinned)
    return bound, key_state, opened


class MatchAssets:
    """An expired heartbeat hides the HUD but does not imply a finished match."""
    def __init__(self, state):
        self.pending = state.get('state') in ('in_game', 'death')

    def observe(self, event, now, sh):
        if not self.pending or sh.mode is not None or not isinstance(event, dict):
            return
        stamp = event.get('wall')
        if type(stamp) not in (float, int) or not now-DisplayPolicy.STATE_TTL <= stamp <= now+.001:
            return
        lobby = event.get('state') == 'offline' and event.get('lobbyConfirmed') is True
        draft = event.get('state') == 'champ_select' and event.get('gameMode') == 'KIWI'
        if lobby or draft:
            self.pending = False
            sh.release_match_assets()


def _prepare_light_video(lights, policy, settings, target, focused, mode_allowed, level, now):
    if (not lights.decoder_requested and not level and focused and mode_allowed
            and target and target[2] == 'game' and not policy.suppressed
            and policy.window != 'OPEN' and settings.choice_effect_mode == 'full'
            and policy.state.get('state') in ('loading', 'in_game', 'death')
            and policy.confirmed_kiwi(policy.state, now)):
        lights.prepare_video()


def _manual_wait(guide, game, bound, delay, key_state, held_tab, tab_ready):
    def active():
        return foreground() == game and (not bound or _manual_hold.game == game)
    if bound and guide.book.key_down:
        read = key_state
        def key_state(key):
            value = read(key)
            return 0 if key == BOOK_KEY and not guide.book.key_down else value
    edge = wait_tab_edge(delay, key_state, held_tab, book_down=guide.book.key_down,
                         check_tab=tab_ready, active=active)
    lost = edge is False or (edge == 'book_released' and not active())
    if lost:
        _manual_hold.close()
        guide.book.poll(guide, False, None, False)
        guide.hide()
    elif edge == 'book_released':
        guide.book.previous.discard(BOOK_KEY)
        guide.book.held = guide.book.deferred = False
    return lost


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
    settings_path = hotkey_config
    guide = PlaybookHUD(log, source_log=log)
    _manual_hold.report = log
    reported_book_visit = 0
    manual_signal_ready = None
    manual_rearm = False
    failed_book_visit = 0
    status_badge = GameStatusBadge()
    game_window = ScanWindow(find_game, _window_pid, passive_choice_target)
    draft_window = DraftWindow()
    sh.draft_auto_rows = TeamRowsAuto()
    from ranked_preview import RankedPreviewController
    ranked_preview = RankedPreviewController(sh.mons, primary=sh.primary, log_path=SELFCHECK_LOG, log=log)
    from ranked_data_updater import RankedAutoUpdateScheduler
    ranked_updater = RankedAutoUpdateScheduler(probe_dir=PROBE, log_fn=log)
    settings = sh.settings
    _manual_hold.set_book_key(settings.book_key, guide.book)
    hotkey = GameHotkey(read_key(hotkey_config))
    ranked_matchup_hk = RankedMatchupHotkeys()
    next_hotkey_check = 0
    settings_stat_cache = None
    native_tab_seen_hwnd = None
    previous_page = PageHotkey(-1)
    next_page = PageHotkey(1)
    page_index = 0
    page_context = None
    last_tab = False
    pending_tab_since = None
    scoreboard = ScoreboardProbe()
    tab_visit = 0
    state_visit = 0
    manual_visit = 0
    _resume_overlay(policy, state_tail, detector_tail, advice_tail)
    match_assets = MatchAssets(policy.state)
    last_state = policy.state.get('state')
    last_signature = None
    previously_focused = False
    from choice_layout import LayoutRetry
    from data_snapshot import revision as data_revision, period_revision, resolve
    layout_retry = LayoutRetry()
    hotkey_logged = False
    mode_allowed, next_mode_check = ok, 0
    glow_deadline = None
    memory_level = 0

    def sync_observations():
        for observation in detector_tail.read():
            if observation.get('gameMode') not in (None, 'KIWI'):
                withdraw_kiwi(time.time())
                return
            if observation.get('event') == 'game_end':
                if withdraw_kiwi(time.time(), ended_at=observation.get('t')):
                    return
                continue
            if observation.get('event') != 'choice_observation':
                continue
            stamp = observation.get('t')
            if type(stamp) not in (int, float) or not 0 <= stamp <= time.time() + .01:
                continue
            if observation.get('state') == 'OPEN':
                slots = observation.get('visible_slots')
                if (not isinstance(slots, list) or len(slots) not in (3, 4)
                        or any(not isinstance(s, list) or len(s) > 1 or (s and not isinstance(s[0], str))
                               for s in slots)):
                    continue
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

    def withdraw_kiwi(now, *, ended_at=None, clear_state=False):
        nonlocal last_signature, previously_focused, last_tab, page_context, last_state
        nonlocal scoreboard, draft_window, manual_rearm, pending_tab_since
        if clear_state and not policy.state:
            return False
        # A delayed end can retire an earlier hand but cannot revoke a newer
        # state or consume a later queued offer.
        if type(ended_at) in (int, float) and 0 < ended_at < policy.state_at:
            if policy.window is not None and policy.window_at <= ended_at:
                policy.clear_choice(ended_at)
                sh.hide()
                guide.hide()
            return False
        if type(ended_at) in (int, float) and 0 < ended_at < now:
            now = ended_at
        policy.clear_choice(now)
        if clear_state:
            policy.update_state({}, now)
            last_state = None
        sh.hide()
        sh.release_capture()
        sh.draft_choice = None
        if clear_state:
            game_window.clear()
            draft_window = DraftWindow()
        guide.identity = None
        guide.shop_anchor = guide.probe = guide.shop_tooltip = None
        guide.next_probe = 0
        if guide.book.identity is not None:
            manual_rearm = True
        _manual_hold.close()
        guide.book.poll(guide, False, None, False)
        guide.invalidate_tab()
        guide.hide()
        status_badge.set_route(None)
        if clear_state:
            status_badge.update(None, policy, now, False)
        previous_page.sync(False)
        next_page.sync(False)
        scoreboard = ScoreboardProbe()
        last_signature = page_context = None
        previously_focused = last_tab = False
        pending_tab_since = None
        return True

    def sync_mode():
        nonlocal state_visit, last_state
        events = state_tail.read()
        now = time.time()
        withdrawn = False
        was_kiwi = bool(policy.state and policy.confirmed_kiwi(policy.state, now))
        if policy.state and policy.state.get('gameMode') == 'KIWI' and not was_kiwi:
            withdrawn = withdraw_kiwi(now)
        for event in events:
            if policy.confirmed_kiwi(event, now):
                if not was_kiwi:
                    # R1: Entering KIWI must retire stale Ranked overlays and caches.
                    sh.clear_ranked_stopwatch()
                    sh.hide_ranked_tab()
                    sh.hide_ranked_matchup()
                    sh.hide_ranked_corner_timers()
                    sh.ranked_loading_roster_cache = None
                    sh.ranked_bp_final_lanes = None
                    sh.reset_ranked_stats()
                    was_kiwi = True
                if (policy.state.get('state') in ('in_game', 'death')
                        and event['state'] not in ('in_game', 'death')):
                    withdrawn = withdraw_kiwi(now) or withdrawn
                if event['state'] in ('in_game', 'death'):
                    if withdrawn and policy.native_tracking:
                        policy.window_at = event['wall']
                        withdrawn = False
                    match_assets.pending = True
                elif event['state'] == 'champ_select':
                    match_assets.observe(event, now, sh)
                previous_pending = bool((policy.state.get('draft') or {}).get('initialSelectionPending'))
                policy.update_state(event, event['wall'])
                if (not previous_pending and policy.state.get('state') == 'champ_select'
                        and (policy.state.get('draft') or {}).get('initialSelectionPending')):
                    source = '日志' if policy.state.get('source') == 'client-log-champ-select' else '接口'
                    log(f'初选卡 收到候选阶段 时间={time.time():.3f} 来源={source}')
                if sh.draft_choice:
                    sh.draft_choice = sh.draft_choice.advance(event, now, policy.STATE_TTL)
                state_kind = policy.state.get('state')
                if state_kind != last_state:
                    if {state_kind, last_state} != {'loading', 'waiting'}:
                        state_visit += 1
                    if last_state == 'champ_select' and sh.mode == 'draft':
                        sh.hide()
                    if state_kind in ('in_game', 'death') and last_state not in ('in_game', 'death'):
                        sh.release_draft_assets()
                    last_state = state_kind
                continue
            # Non-KIWI / Ranked / lobby / offline branch: preserve all Ranked state logic.
            if was_kiwi or sh.mode in ('pick', 'playbook-pending', 'playbook-tab'):
                withdrawn = withdraw_kiwi(now) or withdrawn
                was_kiwi = False
            match_assets.observe(event, now, sh)
            policy.update_state(event, event.get('wall') or now)
            if isinstance(event.get('loadingRoster'), dict):
                sh.ranked_loading_roster_cache = event['loadingRoster']
            elif event.get('state') in ('offline', 'champ_select'):
                sh.ranked_loading_roster_cache = None
            if event.get('state') not in ('in_game', 'death'):
                sh.clear_ranked_stopwatch()
            sh.sync_ranked_ledger_phase(policy.state)
            if sh.draft_choice:
                sh.draft_choice = sh.draft_choice.advance(event, now, policy.STATE_TTL)
            state_kind = policy.state.get('state')
            confirmed_idle_phase = event.get('lobbyConfirmed') is True or event.get('lcuPhase') in (
                'Lobby', 'Matchmaking', 'ReadyCheck', 'EndOfGame', 'PreEndOfGame',
                'WaitingForStats', 'None', 'TerminatedInError',
            )
            if state_kind == 'offline' and not confirmed_idle_phase:
                if getattr(sh, '_ranked_offline_since', None) is None:
                    sh._ranked_offline_since = now
            else:
                sh._ranked_offline_since = None
            offline_expired = (
                state_kind == 'offline'
                and (
                    confirmed_idle_phase
                    or (getattr(sh, '_ranked_offline_since', None) is not None
                        and now - sh._ranked_offline_since > 45.0)
                )
            )
            if state_kind != last_state:
                if {state_kind, last_state} != {'loading', 'waiting'}:
                    state_visit += 1
                if state_kind == 'champ_select' or offline_expired:
                    sh.reset_ranked_stats()
                if offline_expired:
                    sh.ranked_bp_final_lanes = None
                if last_state == 'champ_select' and sh.mode == 'draft':
                    sh.hide()
                last_state = state_kind
            elif offline_expired and getattr(sh, 'ranked_bp_final_lanes', None) is not None:
                sh.reset_ranked_stats()
                sh.ranked_bp_final_lanes = None
        return bool(events)

    try:
        while not os.path.exists(STOP):
            loop_progress.tick()
            tick_started = time.monotonic()
            sh.choice_glow.trim_idle(tick_started)
            sync_mode()
            now = time.time()
            live_match = bool(
                policy.state.get('state') in ('in_game', 'death')
                and policy.confirmed_kiwi(policy.state, now)
            )
            if live_match:
                sync_observations()
            else:
                detector_tail.read()
            if sh.panel is not None and sh.panel.disabled:
                log('面板显示自检失败，退出等待托管恢复')
                break
            if now >= next_hotkey_check:
                next_hotkey_check = now + 1
                try:
                    st_cfg = settings_path.stat()
                    cfg_sig = (st_cfg.st_mtime_ns, st_cfg.st_size)
                except OSError:
                    cfg_sig = None
                if cfg_sig != settings_stat_cache:
                    settings_stat_cache = cfg_sig
                    configured = read_key(settings_path)
                    settings = sh.settings = read_game_settings(settings_path)
                    _manual_hold.set_book_key(settings.book_key, guide.book)
                    guide.apply_settings(settings)
                    if sh.loading_event:
                        if _is_ranked_mode_active(sh.loading_event, settings):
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
                if event.get('event') == 'game_end':
                    guide.identity = None
                    sh.draft_choice = None
                    sh.ranked_bp_final_lanes = None
                    sh.ranked_loading_roster_cache = None
                    sh.clear_ranked_stopwatch()
                    sh.reset_ranked_stats()
                    if live_match and withdraw_kiwi(now, ended_at=event.get('ts'), clear_state=True):
                        status_badge.ended_at = policy.state_at
                        live_match = False
                    else:
                        status_badge.ended_at = now
                    continue
                if not live_match or not policy.state:
                    continue
                if event.get('event') != 'headliner':
                    captured = event.get('capturedAt')
                    if type(captured) not in (int, float) or not 0 <= captured <= time.time() + .01:
                        continue
                    if not policy.native_tracking or (event.get('offerId') and not policy.matches_hand(event)):
                        sync_observations()
                        if not policy.state or not policy.native_tracking:
                            continue
                previous_pick = policy.pick
                policy.advice(event, now)
                if previous_pick is not None and policy.pick is None and sh.mode == 'pick':
                    sh.hide()
                    guide.hide()
            if not policy.state:
                front = foreground_target()
                preview_client = None
                if ranked_preview.active or ranked_preview._path.exists():
                    preview_client = (front if front and front[2] == 'client'
                                      else draft_window.resolve(front, tick_started))
                preview_active = ranked_preview.tick(
                    settings=settings,
                    state=policy.state,
                    state_fresh=False,
                    game_present=bool(front and front[2] == 'game'),
                    client_target=preview_client,
                    now=now,
                )
                ranked_updater.tick(
                    state=policy.state,
                    state_fresh=False,
                    settings=settings,
                    game_present=bool(front and front[2] == 'game'),
                    now=tick_started,
                )
                pump(.02)
                time.sleep(.02 if preview_active else .06)
                continue
            front = foreground_target()
            allowed = HEAVY_WORK.allow()
            level = 2 if not allowed else int(HEAVY_WORK.trim_idle)
            if level > memory_level:
                sh.shed_surfaces(guide, critical=not allowed)
                METRICS.count('pressure_withdraw' if not allowed else 'pressure_trim')
                if not allowed:
                    status_badge.update(None, policy, now, False)
                    previous_page.sync(False)
                    next_page.sync(False)
                    last_signature = glow_deadline = None
                    previously_focused = last_tab = False
                    scoreboard = ScoreboardProbe()
                    layout_retry = LayoutRetry()
            if allowed and memory_level == 2:
                METRICS.count('pressure_resume')
            memory_level = level
            if not allowed:
                _manual_hold.close()
                guide.book.poll(guide, False, None, False)
                manual_rearm = True
                METRICS.count('render_deferred_low_commit')
                pump(.02)
                time.sleep(.08)
                continue
            in_match = policy.state.get('state') in ('loading', 'waiting', 'in_game', 'death')
            if (
                not in_match
                and policy.state.get('lcuPhase') in ('None', 'Lobby')
                and now - getattr(sh, '_ranked_ledger_idle_poll_at', 0.0) >= 30.0
            ):
                sh._ranked_ledger_idle_poll_at = now
                sh.sync_ranked_ledger_phase(policy.state)
            if policy.state.get('state') == 'champ_select' and now-policy.state_at <= policy.STATE_TTL:
                target = draft_window.resolve(front, tick_started)
            else:
                target = (front if front and front[2] == 'client' and not in_match
                          else game_window.resolve(front, tick_started))
            sh.frame_target = target
            focused = bool(
                target and (
                    target == front
                    or sh.is_ranked_bp_focused(target)
                    or sh.is_ranked_game_overlay_focused(target)
                )
            )
            if not focused and sh.route_light.active:
                sh.route_light.hide()
            if (not focused and getattr(sh, 'draft_initial', None)
                    and policy.state.get('state') == 'champ_select'
                    and (policy.state.get('draft') or {}).get('initialSelectionPending')):
                sh.draft_initial.note_focus(False)
            if not focused or not settings.card_hover_blue_edge:
                sh.choice_hover.hide()
            focus_returned = focused and not previously_focused
            previously_focused = focused
            if target and target[2] == 'game' and now >= next_mode_check:
                mode_allowed = display_allowed()[0]
                next_mode_check = now+10
            key_state = ctypes.windll.user32.GetAsyncKeyState if focused else None
            # A client-side Tab press must not suppress the champion-select HUD.
            held_tab = bool(focused and target[2] == 'game' and key_state(0x09) & 0x8000)
            if held_tab and target and target[2] == 'game':
                native_tab_seen_hwnd = target[0]
            held_tilde = bool(
                focused and target[2] == 'game' and not held_tab
                and (key_state(0xC0) & 0x8000)
                and not any(key_state(k) & 0x8000 for k in (0x11, 0x12, 0x5B, 0x5C))
            )
            capture_dormant = sh.sync_capture_dormancy(policy.state)
            state_fresh_now = now - policy.state_at <= policy.STATE_TTL
            preview_client = None
            if (not in_match and not (target and target[2] == 'game')
                    and (ranked_preview.active or ranked_preview._path.exists())):
                preview_client = (target if target and target[2] == 'client'
                                  else draft_window.resolve(front, tick_started))
            preview_active = ranked_preview.tick(
                settings=settings,
                state=policy.state,
                state_fresh=state_fresh_now,
                game_present=bool(target and target[2] == 'game'),
                client_target=preview_client,
                now=now,
            )
            ranked_updater.tick(
                state=policy.state,
                state_fresh=state_fresh_now,
                settings=settings,
                game_present=bool(target and target[2] == 'game'),
                now=tick_started,
            )
            live_route = (not capture_dormant and target and target[2] == 'game' and mode_allowed
                          and live_panel_state(policy.state)
                          and now-policy.state_at <= policy.STATE_TTL)
            if not capture_dormant:
                _prepare_light_video(sh.choice_glow, policy, settings, target, focused, mode_allowed, level, now)
            ranked_tab_eligible = _ranked_tab_probe_allowed(
                target, policy.state,
                fresh=state_fresh_now, focused=focused, mode_allowed=mode_allowed,
                suppressed=policy.suppressed, settings=settings,
            )
            ranked_uipi_needed = (
                _is_ranked_uipi_fallback_needed(
                    target, policy.state,
                    native_tab_seen=bool(target and native_tab_seen_hwnd == target[0]),
                )
                if ranked_tab_eligible else False
            )
            ranked_tab_probe_ok = _ranked_tab_probe_allowed(
                target, policy.state,
                fresh=state_fresh_now, focused=focused, mode_allowed=mode_allowed,
                suppressed=policy.suppressed, settings=settings,
                require_uipi=True, uipi_fallback=ranked_uipi_needed,
            )
            tab_probe_ok = (
                ranked_tab_probe_ok if capture_dormant
                else (live_route and focused and settings.tab_strip_enabled and not policy.suppressed)
            )
            hud_capture = sh.choice_capture
            if (not capture_dormant and tab_probe_ok and not held_tab
                    and tick_started >= scoreboard.next_check
                    and settings.shop_panel_enabled and now >= guide.next_probe
                    and not guide.shop_anchor and not policy.pick and not policy.manual
                    and guide.progress.routes):
                hud_capture = scoreboard.joint_capture(sh.choice_capture, target[1])
            tab_down = scoreboard.poll(
                target, tab_probe_ok, held_tab, hud_capture, tick_started,
                closed_interval=.250 if capture_dormant else .115,
                open_interval=.10 if capture_dormant else 0.0,
            )
            tab_detected = time.monotonic() if live_route and tab_down and not last_tab else None
            if not live_route or not tab_down or not last_tab:
                pending_tab_since = tab_detected
            if not capture_dormant:
                sh.tick_choice_press(target, None if tab_down else key_state, tick_started)
            if not focused or tab_down:
                policy.recommendation_visit.block_pending_until_new_observation(now)
            if live_route:
                guide.sync_state(sh.panel_for(), policy.state, draft_choice=sh.draft_choice)
                sh.draft_choice = None
            if not live_route or not focused or policy.suppressed:
                guide.invalidate_tab()
            status_badge.set_route(guide.status_route() if live_route else None)
            status_badge.update(
                target, policy, now, mode_allowed, focused=focused,
                progress=guide.progress if live_route and not tab_down and not policy.pick else None,
                show_entry=(policy.state.get('gameMode') == 'KIWI' and not capture_dormant),
            )
            manual_ready = bool(live_route and focused and guide.progress.routes and sh.panel is not None)
            entry = status_badge.take_book_click()
            if manual_ready:
                sample = _manual_input(guide, game_window, sh.panel.hwnd, target[0], key_state,
                                       tab_down, entry, tab_switch=settings.tab_strip_enabled and not policy.suppressed,
                                       rearm=manual_rearm)
                if sample is None:
                    _manual_hold.close()
                    guide.book.poll(guide, False, None, False)
                    manual_rearm = True
                    manual_ready = book_open = False
                    if foreground() != target[0]:
                        guide.hide()
                        time.sleep(.04)
                        continue
                else:
                    bound, key_state, book_open = sample
                    manual_rearm = False
                    if bound != manual_signal_ready:
                        manual_signal_ready = bound
                        log('玩法手册输入就绪：轮询和窗口事件' if bound else '玩法手册输入：仅轮询')
            else:
                if live_match and not focused:
                    manual_rearm = True
                _manual_hold.close()
                book_open = guide.book.poll(guide, False, None, False)
            if hold_detection_gap(target, focused, tab_down or book_open, now):
                last_signature = None
                time.sleep(.04)
                continue
            aram_hotkey_ok = _aram_hotkey_allowed(capture_dormant, policy.state, settings)
            if not aram_hotkey_ok and policy.manual:
                policy.manual = False
            ranked_matchup_active = bool(
                target and target[2] == 'game' and mode_allowed and state_fresh_now
                and _is_ranked_mode_active(policy.state, settings)
                and policy.state.get('state') in ('in_game', 'death')
                and getattr(settings, 'ranked_matchup_card_enabled', True)
            )
            show_ranked_matchup = False
            if target:
                # Resolve active monitor BEFORE tick() so cross-monitor drag updates p.mon first.
                p = sh.panel_for()
                sh.tick(focused)
                if guide.panel:
                    guide.panel.tick(allow_background=not focused)
                # Ensure ARAM Alt+B is unregistered BEFORE Ranked Alt+B / Alt+~ registers (zero conflict).
                if not (focused and not tab_down and aram_hotkey_ok):
                    hotkey.sync(False)
                    previous_page.sync(False)
                    next_page.sync(False)
                    hotkey_logged = False
                    if tab_down or not aram_hotkey_ok:
                        p.take_hotkey()
                        p.take_navigation()
                ranked_matchup_toggled = ranked_matchup_hk.sync_and_poll(
                    active=ranked_matchup_active,
                    focused=focused,
                    tab_down=tab_down,
                    hwnd=p.hwnd,
                    pending_ids=p.take_ranked_matchup_hotkey(),
                    now=tick_started,
                    key_state=key_state,
                    log=log,
                )
                show_ranked_matchup = (held_tilde or ranked_matchup_toggled) and not tab_down
                if target[2] == 'game' and mode_allowed:
                    state_fresh = now - policy.state_at <= policy.STATE_TTL
                    sh.prewarm_ranked_match(p, policy.state, fresh=state_fresh)
                    sh.refresh_ranked_tab(
                        p, policy.state, focused, tab_down, fresh=state_fresh,
                        trigger='Tab' if held_tab else '计分板画面',
                    )
                    sh.refresh_ranked_matchup(p, policy.state, focused, show_ranked_matchup, fresh=state_fresh)
                    sh.refresh_ranked_corner_timers(p, policy.state, focused, tab_down, fresh=state_fresh)
                else:
                    sh.hide_ranked_tab()
                    sh.hide_ranked_matchup()
                    sh.hide_ranked_corner_timers()
            else:
                ranked_matchup_hk.sync_and_poll(active=False, focused=False, tab_down=False)
            if focused and not tab_down and aram_hotkey_ok:
                registered = hotkey.sync(True, p.hwnd)
                paging = (sh.mode == 'strategy' or
                          (sh.mode == 'draft' and settings.draft_team_enabled
                           and getattr(sh, 'draft_rail_slot', None) not in ('hidden', 'tab', 'ranks')
                           and draft_page_count(policy.state.get('draft') or {}) > 1))
                previous_page.sync(paging, p.hwnd)
                next_page.sync(paging, p.hwnd)
                if not hotkey_logged:
                    log('玩法快捷键 '+hotkey.label+(' 已就绪' if registered else ' 被占用，未抢占'))
                    hotkey_logged = True
                if hotkey.pressed(p.take_hotkey(), active=True):
                    _manual_hold.close()
                    guide.book.close()
                    book_open = False
                    if policy.manual:
                        policy.manual = False
                        policy.suppressed = True
                    else:
                        policy.manual = True
                        policy.suppressed = False
                        manual_visit += 1
                    policy.revision += 1
                    log('快捷键已接收 -> '+('展开' if policy.manual else '收起'))
                step = p.take_navigation()
                if step and paging:
                    page_index += step
                    policy.revision += 1
            else:
                hotkey.sync(False)
                previous_page.sync(False)
                next_page.sync(False)
                hotkey_logged = False
                if tab_down and target:
                    p.take_navigation()
                elif not tab_down:
                    last_tab = False
            if not target:
                if sh.mode:
                    sh.hide()
                sh.hide_ranked_tab()
                sh.hide_ranked_matchup()
                sh.hide_ranked_corner_timers()
                guide.hide()
                last_signature = None
                pump(.02)
                time.sleep(.02 if preview_active else .10)
                continue
            offer_ttl = policy.OBSERVATION_TTL if policy.native_tracking else policy.STATE_TTL
            current_pick = policy.window == 'OPEN' and now-policy.window_at <= offer_ttl
            if (current_pick or (policy.state.get('state') == 'death' and now-policy.state_at <= policy.STATE_TTL)) and policy.manual:
                policy.manual = False
            mode = policy.choose(now)
            if (capture_dormant or _is_ranked_mode_active(policy.state, settings)) and mode in ('pick', 'recognizing', 'strategy'):
                mode = None
            is_ranked_loading = _is_ranked_mode_active(policy.state, settings)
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
            if tab_down and not last_tab and live_route:
                tab_visit += 1
            last_tab = bool(tab_down and live_route) if not capture_dormant else bool(tab_down)
            scene = guide_scene(mode, tab_down, policy.state, now-policy.state_at <= policy.STATE_TTL,
                                target[2] == 'game', policy.suppressed)
            if ((scene == 'pick' and not current_pick)
                    or (scene == 'tab' and (not live_route or not settings.tab_strip_enabled))):
                scene = None
            if book_open:
                scene = 'book'
            if tab_down or book_open:
                mode = None
            if target[2] == 'client' and mode in ('pick', 'recognizing'):
                mode = None
            context = (mode, policy.state.get('heroId'), policy.epoch)
            if context != page_context:
                page_index = 0
                page_context = context
            if target[2] == 'game' and not mode_allowed:
                mode = scene = None
            if (tab_detected is not None and target[2] == 'game' and scene != 'tab'
                    and not capture_dormant and not _is_ranked_mode_active(policy.state, settings)):
                log(f'计分板未显示推荐：英雄={policy.state.get("heroId")} 开关={settings.tab_strip_enabled} '
                    f'对局有效={bool(live_route)} 暂停={policy.suppressed} 套路={len(guide.progress.routes)}')
            tab_ready = (settings.tab_strip_enabled and live_route and focused
                         and not policy.suppressed and bool(guide.progress.routes))
            if mode != 'pick':
                if sh.route_light.active:
                    sh.route_light.hide()
                sh.choice_glow.hide()
                sh.choice_hover.hide()
            if mode != 'loading' and sh.mode == 'loading':
                sh.clear_loading()
            if mode != 'champ_select' and sh.draft_event:
                sh.hide_draft()
            if (live_route and focused and mode is None and not tab_down and not book_open and not current_pick
                    and not policy.suppressed and guide.detect_shop(p, policy.state, hud_capture, now)):
                scene = 'shop'
            if not scene:
                guide.hide()
                if policy.state.get('state') not in ('in_game', 'death'):
                    guide.identity = None
            if scene in ('tab', 'shop', 'book'):
                if sh.mode and sh.mode != 'playbook-tab':
                    sh.hide()
                visit = guide.book.visit if scene == 'book' else tab_visit
                if guide.show(p, scene, policy.state, settings.shift_paging, key_state, visit=visit, interactive=focused,
                              tab_active=lambda: foreground() == target[0] and (
                                  key_state(0x09) & 0x8000 or (not held_tab and scoreboard_visible(sh.choice_capture, target[1])))):
                    sh.mode = 'playbook-tab'
                    last_signature = None
                    if scene == 'tab' and pending_tab_since is not None:
                        METRICS.record('tab_detected_to_shown', time.monotonic() - pending_tab_since)
                        pending_tab_since = None
                        log(f'计分板推荐已显示：英雄={policy.state.get("heroId")} 触发={"Tab" if held_tab else "计分板画面"}')
                    if scene == 'book' and reported_book_visit != visit:
                        reported_book_visit = visit
                        log(f'玩法手册已显示：入口={"圆标" if guide.book.pinned else "按住"} 访问={visit}')
                    if manual_ready:
                        manual_rearm = _manual_wait(guide, target[0], bound, .04, key_state, held_tab, tab_ready)
                    elif tab_ready:
                        wait_tab_edge(.04, key_state, held_tab)
                    else:
                        time.sleep(.04)
                    continue
                if scene == 'book' and failed_book_visit != visit and (guide.book.held or guide.book.pinned):
                    failed_book_visit = visit
                    log(f'玩法手册未显示：访问={visit} 前台={foreground()==target[0]} '
                        f'面板停用={bool(guide.panel and guide.panel.disabled)}')
                if scene == 'tab' and tab_detected is not None:
                    log(f'计分板推荐未贴出：英雄={policy.state.get("heroId")} 前台={foreground()==target[0]} '
                        f'面板停用={bool(guide.panel and guide.panel.disabled)}')
                guide.hide()
                mode = None
            if (mode == 'recognizing' and policy.native_tracking
                    and current_pick and live_match and focused and policy.choice_kind != 'stat_shard'
                    and any(policy.window_slots)):
                loop_progress.expect(6, (policy.epoch, policy.offer_id, policy.window_slots))
            if mode == 'recognizing' and policy.native_tracking and not scene:
                mode = None
            if scene == 'pick' and mode == 'recognizing' and (
                    policy.native_tracking or policy.offer_changed_at is not None or not any(policy.window_slots)):
                if sh.mode and sh.mode != 'playbook-pending':
                    sh.hide()
                count = 4 if len(policy.window_slots) == 4 else 3
                frames = sh.guide_choice_frames(p, count, policy.epoch)
                if frames:
                    guide.show(p, 'pick', policy.state, settings.shift_paging, key_state, frames, visit=policy.epoch,
                               interactive=focused, get_capture=sh.choice_capture)
                else:
                    guide.hide()
                sh.mode = 'playbook-pending'
                last_signature = None
                time.sleep(.04)
                continue
            if mode is None:
                if sh.mode:
                    sh.hide()
                last_signature = None
                ranked_live_focus = focused and (ranked_tab_eligible or ranked_matchup_active)
                delay = (.02 if preview_active else
                         (.04 if (current_pick or (ranked_live_focus and (tab_down or show_ranked_matchup)))
                          else (.06 if ranked_live_focus else .12)))
                if manual_ready:
                    if (scene == 'tab' and tab_detected is not None and tab_ready
                            and not (guide.panel and guide.panel.disabled)):
                        delay = .010
                    elif guide.book.deferred and not tab_down:
                        delay = .010
                    elif tab_ready and not current_pick and not tab_down and HEAVY_WORK.allow():
                        guide.prime_tab(p)
                    manual_rearm = _manual_wait(guide, target[0], bound, delay, key_state, held_tab, tab_ready)
                elif tab_ready:
                    if not current_pick and not tab_down and HEAVY_WORK.allow():
                        guide.prime_tab(p)
                    wait_tab_edge(delay, key_state, held_tab)
                elif ranked_live_focus and not preview_active and key_state is not None:
                    wait_ranked_key_edge(delay, key_state, held_tab, held_tilde)
                else:
                    time.sleep(delay)
                continue
            hero_id = policy.state.get('heroId')
            module_visit = policy.epoch if mode in ('pick', 'recognizing') else manual_visit if mode == 'strategy' else state_visit
            phase = 'pick' if mode in ('pick', 'recognizing') else mode
            sh.visit = (target[0], None if mode in ('loading', 'champ_select') else hero_id, phase, module_visit)
            update_file = os.path.join(st_mod.UPDATES, str(hero_id)+'.json')
            try:
                strategy_version = os.stat(update_file).st_mtime_ns
            except OSError:
                strategy_version = None
            geometry = (target[1][2]-target[1][0], target[1][3]-target[1][1], sh.last_idx)
            signature = (mode, scene, policy.revision, hero_id, strategy_version, target[0], geometry, page_index, data_revision(),
                         period_revision(resolve()[3].get('patch')), mode == 'pick' and settings.champion_portrait_on_cards)
            if mode == 'pick':
                route_selection = guide.follow_revision, guide.route
                signature += (route_selection, guide.progress.held,
                              getattr(guide, '_route_revision', None), policy.window_slots, bool(live_route))
            retry_key = (mode, hero_id, json.dumps((view_offer or {}).get('slots') or [], ensure_ascii=False), target[0], geometry,
                         policy.epoch, (view_offer or {}).get('offerId'), tuple(target[1]))
            if (mode == 'pick' and sh.choice_probe and sh.choice_probe.pop('_footerCleared', False)
                    and signature == last_signature and not sh.choice_detail_lane
                    and not sh.choice_suspended and not sh.choice_redraw and not focus_returned
                    and layout_retry.advance_on_clear(retry_key, time.monotonic())):
                METRICS.count('footer_recheck_advanced')
            frame_retry_due = mode == 'pick' and layout_retry.due(retry_key, time.monotonic())
            if signature != last_signature or (mode == 'pick' and (sh.choice_redraw or frame_retry_due or focus_returned)):
                if not HEAVY_WORK.allow():
                    sh.choice_hover.hide()
                    METRICS.count('render_deferred_low_commit')
                    time.sleep(.1)
                    continue
                if mode in ('pick', 'recognizing'):
                    event = dict(view_offer) if mode == 'pick' and policy.native_tracking else (
                        fresh_candidate_event(view_offer, hero_id, st_mod.ADVISE) if mode == 'pick' else {
                        'hero': policy.state.get('hero'), 'slots': policy.window_slots,
                        'winrate': st_mod.winrate_for(hero_id), 'recognizing': True})
                    event['headliner'] = policy.headliner
                    event['hotkeyLabel'] = hotkey.label
                    event['showCardChampionPortrait'] = (settings.champion_portrait_on_cards and hero_id is not None
                                                         and event.get('heroId') == hero_id)
                    if mode == 'recognizing' and policy.window_slots and not any(policy.window_slots):
                        sh.hide()
                        shown = True
                    else:
                        resume_choice_entry = (sh.choice_glow.detection_pause_at is not None
                                               and event.get('choiceComplete') is True
                                               and policy.recommendation_visit.agrees_with_observation(
                                                   event.get('offerId'), event.get('slots') or ()))
                        footer_started = time.monotonic()
                        route_hits = None
                        if mode == 'pick' and live_route and policy.native_tracking:
                            route_hits = other_core_hits(hero_id, event, policy.window_slots,
                                                         guide.progress.routes, guide.route, guide.progress.held)
                        shown = sh.show(event, retry_footer=frame_retry_due, resume_choice_entry=resume_choice_entry,
                                        route_hits=route_hits,
                                        retry_only=frame_retry_due and signature == last_signature
                                        and not sh.choice_redraw and not focus_returned)
                else:
                    if _should_skip_strategy_build(mode, policy.state, settings):
                        event = dict(policy.state)
                    else:
                        event = st_mod.build_strategy_event(policy.state)
                    event['headliner'] = policy.headliner
                    event['hotkeyLabel'] = hotkey.label
                    event['pageIndex'] = page_index
                    if mode == 'strategy' and policy.pick is not None:
                        event['currentChoices'] = view_offer
                    if mode == 'strategy' and policy.window == 'OPEN' and len(policy.window_slots) in (3, 4):
                        event['choiceSlotCount'] = len(policy.window_slots)
                    if mode == 'loading':
                        shown = sh.show_loading(event)
                    elif mode == 'champ_select':
                        shown = sh.show_draft(event)
                    else:
                        shown = sh.show_strategy(event)
                if shown:
                    last_signature = signature
                    if mode == 'pick':
                        dismissed = sh.dismissed_views.get('inline') == sh.visit
                        _record_footer(layout_retry, retry_key, sh, dismissed, footer_started)
                    log('显示状态 -> '+mode)
            if scene == 'pick' and sh.mode == 'pick' and not sh.choice_suspended:
                frames = (sh.choice_probe or {}).get('frames') or []
                if not frames:
                    from choice_layout import viewport_frames
                    frames = viewport_frames(*geometry[:2], 4 if len(policy.window_slots) == 4 else 3)
                guide.show(p, scene, policy.state, settings.shift_paging, key_state, frames, visit=policy.epoch,
                           offer=view_offer, observed=policy.window_slots, interactive=focused, get_capture=sh.choice_capture)
            else:
                guide.hide()
            if mode == 'pick':
                # Recheck after a potentially slow layout before any sound or glow.
                if sync_mode() or not policy.state:
                    continue
                # Capturing/placing a footer can outlast a reroll. Revoke the
                # previous choice before sending the first rim to the compositor.
                sync_observations()
                if not policy.state:
                    continue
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
            if (mode == 'pick' and current_pick and focused and not sh.choice_suspended
                    and sh.dismissed_views.get('inline') != sh.visit and (not getattr(sh, "inline_placed", False)
                    or not getattr(sh.comparison_panel, "visible", False))
                    and not sh.choice_detail_lane and policy.native_tracking and any(policy.window_slots)):
                loop_progress.expect(7, (policy.epoch, policy.offer_id, policy.window_slots))
            layout = sh.choice_probe or {}
            if (mode == 'pick' and current_pick and sh.mode == 'pick' and not sh.choice_suspended
                    and sh.dismissed_views.get('inline') != sh.visit and not sh.choice_detail_lane
                    and layout.get('frames') and sh.choice_glow_input
                    and HEAVY_WORK.allow()):
                offer, rows = sh.choice_glow_input
                offer_visit = policy.recommendation_visit.observe(
                    target[0], policy.state.get('heroId'), offer, rows, policy.window_slots,
                    evidence_time=policy.window_at, evidence_complete=policy.choice_evidence_complete)
                choices = glow_recommendations(dict(offer, guideHeld=tuple(guide.progress.held)),
                                               rows, policy.window_slots, guide.route, style=CLIP_STYLE,
                                               live_routes=guide.progress.routes if live_route and policy.native_tracking else None)
                offer_key = ((policy.live_session, policy.live_recovery, policy.epoch, policy.offer_id,
                              target[0], policy.state.get('heroId'), policy.choice_kind,
                              len(policy.window_slots), guide.follow_revision, settings.choice_effect_mode)
                             if policy.native_tracking and policy.offer_id else None)
                if focused and settings.choice_effect_mode == 'full' and policy.choice_evidence_complete:
                    sh.choice_glow.prewarm(choices, hand=(offer_key, choices), offer_key=offer_key)
                selected = choices if offer_visit is not None else ()
                rim = policy.same_rim
                if not focused or not policy.choice_evidence_complete and rim.gap is None:
                    rim.key = None
                elif (policy.choice_evidence_complete and offer.get('choiceComplete')
                      and sh.inline_placed and not layout.get('needsFooterProbe')
                      and len(layout.get('bands') or ()) == len(rows) and all(layout['bands'])
                      and rim.admit(policy, sh.choice_glow, offer_key, offer, rows,
                                    choices, offer_visit, time.time())):
                    selected = choices
                    sh.choice_glow.show(p, layout, selected, sh.choice_glow.sound_visit, rows,
                                        interactive=True, style=CLIP_STYLE, sound=False, allow_entry=False,
                                        effect_mode='full', volume=settings.recommendation_volume,
                                        offer_key=offer_key)
                    sh.choice_glow.keep_text_above(p, sh.comparison_panel, guide.panel)
                if offer_visit is not None:
                    visit = (offer_visit, guide.follow_revision)
                    route_ready = None
                    if (policy.native_tracking and policy.choice_evidence_complete
                            and offer.get('choiceComplete') and signature == last_signature
                            and (guide.follow_revision, guide.route) == route_selection):
                        route_ready = bool(live_route and guide.progress.routes)
                    with METRICS.span('choice_light_presentation'):
                        sh.choice_glow.show(p, layout, selected, visit, rows, interactive=focused,
                                            style=CLIP_STYLE, sound=settings.recommendation_sound,
                                            effect_mode=settings.choice_effect_mode, volume=settings.recommendation_volume,
                                            offer_key=offer_key, route_ready=route_ready)
                        sh.choice_glow.keep_text_above(p, sh.comparison_panel, guide.panel)
                        if focused:
                            guide.update_pick_sparks(visit)
                elif not selected:
                    sh.choice_glow.hide()
                if (focused and offer_visit is not None and sh.inline_placed
                        and sh.comparison_panel and sh.comparison_panel.visible
                        and policy.choice_evidence_complete and signature == last_signature
                        and (guide.follow_revision, guide.route) == route_selection):
                    sh.route_light.sync(sh.comparison_panel, target[1], layout, sh.route_hits,
                                        {row[0]: row[3] for row in selected},
                                        (policy.live_session, policy.live_recovery, policy.epoch, offer.get('offerId')),
                                        time.monotonic(), allow_entry=settings.choice_effect_mode == 'full',
                                        lights=sh.choice_glow.slots)
                elif sh.route_light.active:
                    sh.route_light.hide()
                if settings.card_hover_blue_edge and focused:
                    hover_visit = (policy.epoch, offer.get('offerId'), tuple(tuple(slot) for slot in policy.window_slots))
                    lit_cards = () if settings.choice_effect_mode == 'off' else selected
                    sh.choice_hover.update(p, layout['frames'], hover_visit, lit_cards, tick_started)
            else:
                if sh.route_light.active:
                    sh.route_light.hide()
                sh.choice_glow.hide()
                sh.choice_hover.hide()
            hover_tracking = mode == 'pick' and focused and settings.card_hover_blue_edge
            banner_tracking = mode == 'pick' and focused and guide._pick_sparks is not None
            if mode == 'pick' and (hover_tracking or banner_tracking or sh.route_light.active or any(
                    glow.drawn or glow.playing or glow.idle_playing for glow in sh.choice_glow.slots)):
                frame_budget = .08
                if focused and (sh.route_light.active or any(glow.playing for glow in sh.choice_glow.slots)):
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
                    time.sleep(max(0., frame_budget-frame_work))
                elif sh.choice_glow.wait_first(frame_budget-frame_work):
                    glow_deadline = None
                else:
                    if glow_deadline is None or abs(tick_started-glow_deadline) > .25*frame_budget:
                        glow_deadline = tick_started
                    glow_deadline += frame_budget
                    time.sleep(max(0., glow_deadline-time.monotonic()))
            else:
                glow_deadline = None
                time.sleep((.016 if focused else .08) if target[2] == 'client' else .04)
    finally:
        _manual_hold.close()
        _manual_hold.session.close()
        status_badge.close()
        guide.close()
        hotkey.close()
        ranked_matchup_hk.close()
        previous_page.close()
        next_page.close()
        sh.hide()
        sh.close_capture()
        sh.choice_glow.close()
        sh.route_light.close()
        sh.choice_hover.close()
        sh.loading_readings.close()
        if getattr(sh, 'draft_initial', None):
            sh.draft_initial.close()
        if sh.panel: sh.panel.close()
        if sh.draft_panel: sh.draft_panel.close()
        if getattr(sh, 'draft_right', None): sh.draft_right.close()
        if getattr(sh, 'comparison_panel', None): sh.comparison_panel.close()
        sh.close_ranked_panels()
        ranked_preview.close()
        ranked_updater.stop()


if __name__ == '__main__':
    main()
