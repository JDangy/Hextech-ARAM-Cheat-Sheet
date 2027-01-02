"""纯 Win32 的分层浮层 (WS_EX_LAYERED + UpdateLayeredWindow)。

面板内容是一张带 alpha 的 PNG, 由 panel_render 用 PIL 画好 —— 所以屏幕上看到的像素和离线预览图
完全一致, 半透明、圆角、图标都能原样显示。

窗口使用 WS_EX_NOACTIVATE | TOOLWINDOW。失焦时可按调用方要求把已显示的面板随游戏降到后台。
正文点击穿透。玩法控件各自使用不激活的小窗口，仅接收控件矩形内的点击。
"""
import ctypes
import ctypes.wintypes as wt
import os
import sys
import threading
import time
from perf_runtime import HEAVY_WORK
from playbook_interaction import BOOK_KEY

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from panel_plan import VisibilityWatch, bg_ratio

u32, g32 = ctypes.windll.user32, ctypes.windll.gdi32
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [('style', wt.UINT), ('lpfnWndProc', WNDPROC), ('cbClsExtra', ctypes.c_int), ('cbWndExtra', ctypes.c_int),
                ('hInstance', wt.HINSTANCE), ('hIcon', wt.HICON), ('hCursor', wt.HANDLE), ('hbrBackground', wt.HBRUSH),
                ('lpszMenuName', wt.LPCWSTR), ('lpszClassName', wt.LPCWSTR)]


class MSG(ctypes.Structure):
    _fields_ = [('hwnd', wt.HWND), ('message', wt.UINT), ('wParam', wt.WPARAM), ('lParam', wt.LPARAM), ('time', wt.DWORD), ('pt', wt.POINT)]


class CURSORINFO(ctypes.Structure):
    _fields_ = [('cbSize', wt.DWORD), ('flags', wt.DWORD),
                ('hCursor', wt.HANDLE), ('ptScreenPos', wt.POINT)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [('BlendOp', ctypes.c_byte), ('BlendFlags', ctypes.c_byte), ('SourceConstantAlpha', ctypes.c_byte), ('AlphaFormat', ctypes.c_byte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [('biSize', wt.DWORD), ('biWidth', wt.LONG), ('biHeight', wt.LONG), ('biPlanes', wt.WORD),
                ('biBitCount', wt.WORD), ('biCompression', wt.DWORD), ('biSizeImage', wt.DWORD),
                ('biXPelsPerMeter', wt.LONG), ('biYPelsPerMeter', wt.LONG), ('biClrUsed', wt.DWORD), ('biClrImportant', wt.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [('bmiHeader', BITMAPINFOHEADER), ('bmiColors', wt.DWORD * 3)]


def _sig(fn, restype, *argtypes):
    fn.restype, fn.argtypes = restype, list(argtypes)


_sig(u32.DefWindowProcW, LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_sig(u32.RegisterClassW, wt.ATOM, ctypes.POINTER(WNDCLASSW))
_sig(u32.CreateWindowExW, wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
     ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID)
_sig(u32.SetWindowPos, wt.BOOL, wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT)
_sig(u32.SetWindowTextW, wt.BOOL, wt.HWND, wt.LPCWSTR)
_sig(u32.ShowWindow, wt.BOOL, wt.HWND, ctypes.c_int)
_sig(u32.SetLayeredWindowAttributes, wt.BOOL, wt.HWND, wt.COLORREF, wt.BYTE, wt.DWORD)
_sig(g32.CreateEllipticRgn, wt.HANDLE, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int)
_sig(u32.SetWindowRgn, ctypes.c_int, wt.HWND, wt.HANDLE, wt.BOOL)
_sig(u32.SetCapture, wt.HWND, wt.HWND)
_sig(u32.ReleaseCapture, wt.BOOL)
_sig(u32.GetCapture, wt.HWND)
_sig(u32.PeekMessageW, wt.BOOL, ctypes.POINTER(MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT)
_sig(u32.TranslateMessage, wt.BOOL, ctypes.POINTER(MSG))
_sig(u32.DispatchMessageW, LRESULT, ctypes.POINTER(MSG))
_sig(u32.DestroyWindow, wt.BOOL, wt.HWND)
_sig(u32.GetForegroundWindow, wt.HWND)
_sig(u32.GetDC, wt.HDC, wt.HWND)
_sig(u32.ReleaseDC, ctypes.c_int, wt.HWND, wt.HDC)
_sig(u32.UpdateLayeredWindow, wt.BOOL, wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT), ctypes.POINTER(wt.SIZE),
     wt.HDC, ctypes.POINTER(wt.POINT), wt.COLORREF, ctypes.POINTER(BLENDFUNCTION), wt.DWORD)
_sig(u32.IsIconic, wt.BOOL, wt.HWND)
_sig(u32.GetClassNameW, ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
_sig(u32.GetWindowRect, wt.BOOL, wt.HWND, ctypes.POINTER(wt.RECT))
_sig(u32.GetClientRect, wt.BOOL, wt.HWND, ctypes.POINTER(wt.RECT))
_sig(u32.ClientToScreen, wt.BOOL, wt.HWND, ctypes.POINTER(wt.POINT))
_sig(u32.GetCursorPos, wt.BOOL, ctypes.POINTER(wt.POINT))
_sig(u32.GetCursorInfo, wt.BOOL, ctypes.POINTER(CURSORINFO))
_sig(u32.WindowFromPoint, wt.HWND, wt.POINT)
_sig(u32.IsChild, wt.BOOL, wt.HWND, wt.HWND)
_sig(u32.GetCursor, wt.HANDLE)
_sig(u32.SetCursor, wt.HANDLE, wt.HANDLE)
_sig(u32.CopyImage, wt.HANDLE, wt.HANDLE, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT)
_sig(u32.DestroyCursor, wt.BOOL, wt.HANDLE)
_sig(u32.IsWindowVisible, wt.BOOL, wt.HWND)
_sig(u32.IsWindow, wt.BOOL, wt.HWND)
_sig(u32.GetWindow, wt.HWND, wt.HWND, wt.UINT)
_sig(u32.GetWindowLongW, wt.LONG, wt.HWND, ctypes.c_int)
_dwm_cloaked = ctypes.windll.dwmapi.DwmGetWindowAttribute
_sig(_dwm_cloaked, wt.LONG, wt.HWND, wt.DWORD, wt.LPVOID, wt.DWORD)
_sig(u32.FindWindowExW,wt.HWND,wt.HWND,wt.HWND,wt.LPCWSTR,wt.LPCWSTR)

PANEL_TITLE='海克斯助手 · 对局浮层'
GLOW_TITLE='海克斯助手 · 推荐亮边'
TAIL_TITLE='海克斯助手 · 推荐余光'


def cursor_local(panel):
    """Translate the screen cursor to a visible panel's physical pixel coordinates."""
    if not panel.visible or getattr(panel, 'backgrounded', False):
        return None
    point = wt.POINT()
    if u32.GetCursorPos(ctypes.byref(point)):
        return point.x - panel.pos[0], point.y - panel.pos[1]
    return None


def _visible_panel_rects(titles):
    rectangles = []
    for title in titles:
        hwnd = None
        while hwnd := u32.FindWindowExW(None, hwnd, None, title):
            bounds = wt.RECT()
            if u32.IsWindowVisible(hwnd) and u32.GetWindowRect(hwnd, ctypes.byref(bounds)):
                rectangles.append((bounds.left, bounds.top, bounds.right, bounds.bottom))
    return rectangles


def visible_panel_rects(*, include_decoration=True):
    """Only look up this assistant's named overlay windows on the current desktop."""
    titles = (PANEL_TITLE, GLOW_TITLE, TAIL_TITLE) if include_decoration else (PANEL_TITLE,)
    return _visible_panel_rects(titles)


def choice_visibility_occlusions():
    """Separate weak tails from the windows that can cover native rail evidence."""
    return _visible_panel_rects((PANEL_TITLE, GLOW_TITLE)), _visible_panel_rects((TAIL_TITLE,))
_sig(u32.GetWindowThreadProcessId, wt.DWORD, wt.HWND, ctypes.POINTER(wt.DWORD))
_sig(g32.CreateCompatibleDC, wt.HDC, wt.HDC)
_sig(g32.CreateDIBSection, wt.HBITMAP, wt.HDC, ctypes.POINTER(BITMAPINFO), ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD)
_sig(g32.SelectObject, wt.HGDIOBJ, wt.HDC, wt.HGDIOBJ)
_sig(g32.DeleteObject, wt.BOOL, wt.HGDIOBJ)
_sig(g32.DeleteDC, wt.BOOL, wt.HDC)
_sig(u32.GetWindowDC, wt.HDC, wt.HWND)
_sig(g32.BitBlt, wt.BOOL, wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
     wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD)
_sig(g32.GdiFlush, wt.BOOL)

_ENUM = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
_sig(u32.EnumWindows, wt.BOOL, _ENUM, wt.LPARAM)

_k32 = ctypes.WinDLL('kernel32', use_last_error=True)
_sig(_k32.OpenProcess, wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
_sig(_k32.CloseHandle, wt.BOOL, wt.HANDLE)
_sig(_k32.CreateEventW, wt.HANDLE, ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR)
_sig(_k32.QueryFullProcessImageNameW, wt.BOOL, wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD))
PROCESS_QUERY_LIMITED_INFORMATION, ERROR_ACCESS_DENIED = 0x1000, 5

WS_POPUP = 0x80000000
WS_EX_TOPMOST, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x8, 0x80, 0x08000000
WS_EX_LAYERED, WS_EX_TRANSPARENT = 0x80000, 0x20
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x2, 0x10, 0x40
HWND_TOPMOST = wt.HWND(-1)
HWND_NOTOPMOST = wt.HWND(-2)
SWP_NOZORDER, SWP_HIDEWINDOW, SWP_NOOWNERZORDER = 0x4, 0x80, 0x200
LAYER_FLAGS = SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_NOOWNERZORDER
GWL_EXSTYLE, GW_HWNDNEXT, GW_HWNDPREV, DWMWA_CLOAKED = -20, 2, 3, 14
DWMWA_EXTENDED_FRAME_BOUNDS = 9
WM_MOUSEACTIVATE, MA_NOACTIVATE = 0x0021, 3
WM_SETCURSOR, CURSOR_SHOWING = 0x0020, 1
WM_NCHITTEST, HTTRANSPARENT = 0x0084, -1
HTCLIENT, LWA_ALPHA = 1, 0x02
WM_LBUTTONDOWN, WM_LBUTTONUP, WM_CAPTURECHANGED = 0x0201, 0x0202, 0x0215
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
ULW_ALPHA, AC_SRC_ALPHA, AC_SRC_OVER = 0x02, 0x01, 0x00
KEEP_TOP_S, GUARD_S = 0.5, 2.0
MAX_SHOW_S = 0.0          # 0 = 不自动收起; 只有 close/game_end (选完了) 才消失
BG = (9, 20, 27)
RANKED_GAME_INTERACTIVE_VIEWS = ('ranked-tab-timers',)
RANKED_BP_PERSISTENT_VIEWS = (
    'ranked-bp-left',
    'ranked-bp-right',
    'ranked-bp-runes',
    'ranked-bp-picks',
    'ranked-bp-comp',
    'ranked-bp-bans',
)
RANKED_BP_VIEWS = (
    'ranked-bp-left',
    'ranked-bp-right',
    'ranked-bp-dropdown',
    'ranked-bp-runes',
    'ranked-bp-rune-tip',
    'ranked-bp-picks',
    'ranked-bp-pick-tip',
    'ranked-bp-comp',
    'ranked-bp-bans',
)
_class_seq = [0]
_panels = []


# All Panel instances share a single Windows UI thread. Keep at most the
# currently selected private copy alive. Never destroy a game-owned cursor.
_button_copy = None


def _release_button_copy():
    global _button_copy
    if _button_copy and u32.GetCursor() != _button_copy[2]:
        u32.DestroyCursor(_button_copy[2])
        _button_copy = None


def _button_cursor(owner, native):
    if native and _button_copy and _button_copy[:2] == (owner, native):
        return _button_copy[2]
    return native


def _cursor_target_active(owner, control, inside=None):
    info = CURSORINFO()
    info.cbSize = ctypes.sizeof(info)
    return (u32.GetCursorInfo(ctypes.byref(info))
            and info.flags in (0, CURSOR_SHOWING)
            and (not info.flags or info.hCursor)
            and u32.WindowFromPoint(info.ptScreenPos) == control
            and (inside is None or inside(owner[0], info.ptScreenPos))
            and not u32.IsIconic(owner[0])
            and foreground() == owner[0] and _window_pid(owner[0]) == owner[1])


def _use_button_cursor(owner, native, control, *, allow_copy=True, inside=None):
    """Apply a sampled game cursor and verify the result, not the return value."""
    global _button_copy
    target = _button_cursor(owner, native)
    u32.SetCursor(target)
    if u32.GetCursor() == target:
        _release_button_copy()
        return 'direct' if target == native else 'reused'
    if not native or not allow_copy:
        return 'unavailable'
    if target != native:
        # A previously selected private copy may no longer be accepted.
        # Recheck the sampled handle before allocating a replacement. Keep
        # the old copy until we know a different cursor was selected.
        if not _cursor_target_active(owner, control, inside):
            return 'left'
        u32.SetCursor(native)
        if u32.GetCursor() == native:
            _release_button_copy()
            return 'direct'
    # A foreign HCURSOR may be observable but rejected by SetCursor (1402).
    # CopyImage preserves the game's cursor dimensions, animation and hotspot.
    copy = u32.CopyImage(native, 2, 0, 0, 0)  # IMAGE_CURSOR, native size, independent
    if not copy or copy == native or (_button_copy and copy == _button_copy[2]):
        return 'unavailable'
    try:
        if not _cursor_target_active(owner, control, inside):
            return 'left'
        u32.SetCursor(copy)
        if u32.GetCursor() != copy:
            return 'unavailable'
        _release_button_copy()
        _button_copy = (owner, native, copy)
        copy = None
        return 'copied'
    finally:
        if copy:
            u32.DestroyCursor(copy)


# The panel never takes keyboard focus. While the manual is usable in a
# foreground match, supplement the usual held key check with WM_INPUT.
# No hotkey reservation, legacy input suppression, hook or input forwarding.
WM_INPUT = 0x00FF
_RID_INPUT, _RIDEV_INPUTSINK, _RIDEV_REMOVE = 0x10000003, 0x100, 1


class _RawDevice(ctypes.Structure):
    _fields_ = [('page', wt.USHORT), ('usage', wt.USHORT), ('flags', wt.DWORD), ('target', wt.HWND)]


class _RawHeader(ctypes.Structure):
    _fields_ = [('kind', wt.DWORD), ('size', wt.DWORD), ('device', wt.HANDLE), ('wp', wt.WPARAM)]


class _KeyPacket(ctypes.Structure):
    _fields_ = [('header', _RawHeader), ('scan', wt.USHORT), ('flags', wt.USHORT),
                ('reserved', wt.USHORT), ('vk', wt.USHORT), ('message', wt.UINT), ('extra', wt.DWORD)]


class _KeyBuffer(_KeyPacket):
    # The header and RAWKEYBOARD prefix have a fixed layout. Allow a bounded
    # trailer, never allocate based on a device-supplied length.
    _fields_ = [('padding', ctypes.c_ubyte * 64)]


_sig(u32.RegisterRawInputDevices, wt.BOOL, ctypes.POINTER(_RawDevice), wt.UINT, wt.UINT)
_sig(u32.GetRawInputData, wt.UINT, wt.HANDLE, wt.UINT, wt.LPVOID, ctypes.POINTER(wt.UINT), wt.UINT)


class PlaybookSession:
    """Two aligned x64 words. The native side can report only this shortcut."""
    def __init__(self):
        self.words = self.wake = None
        self.owner = self.sequence = self.block_sequence = None
        self.needs_up = self.last_down = False
        self.last_wake = None
        self.live = False
        key = os.environ.get('HEXTECH_JD_PLAYBOOK_SESSION', '')
        if len(key) != 32 or any(c not in '0123456789abcdef' for c in key):
            return
        name = 'Local\\HextechAssistantJD.Playbook.' + key
        k = self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        _sig(k.OpenFileMappingW, wt.HANDLE, wt.DWORD, wt.BOOL, wt.LPCWSTR)
        _sig(k.MapViewOfFile, ctypes.c_void_p, wt.HANDLE, wt.DWORD, wt.DWORD, wt.DWORD, ctypes.c_size_t)
        _sig(k.CloseHandle, wt.BOOL, wt.HANDLE)
        _sig(k.OpenEventW, wt.HANDLE, wt.DWORD, wt.BOOL, wt.LPCWSTR)
        _sig(k.SetEvent, wt.BOOL, wt.HANDLE)
        _sig(k.GetTickCount, wt.DWORD)
        _sig(k.UnmapViewOfFile, wt.BOOL, ctypes.c_void_p)
        shared = k.OpenFileMappingW(6, False, name)
        if not shared:
            return
        try:
            addr = k.MapViewOfFile(shared, 6, 0, 0, 16)
        finally:
            k.CloseHandle(shared)
        if not addr:
            return
        self.wake = k.OpenEventW(2, False, name+'.wake')
        if not self.wake:
            k.UnmapViewOfFile(addr)
            return
        self.words = (ctypes.c_uint64 * 2).from_address(addr)

    def reset(self):
        if self.words is not None and self.owner is not None:
            self.words[0] = 0
            self.words[1] = 0
            self.kernel.SetEvent(self.wake)
        if self.last_down:
            self.needs_up = True
        self.owner = self.sequence = self.last_wake = self.block_sequence = None
        self.live = self.last_down = False

    def close(self):
        if self.words is not None:
            self.reset()
            self.kernel.UnmapViewOfFile(ctypes.addressof(self.words))
            self.kernel.CloseHandle(self.wake)
            self.wake = self.words = None

    def sample(self, pid, hwnd):
        if self.words is None:
            return None, False
        if (pid, hwnd) != self.owner:
            self.reset()
            self.owner = (pid, hwnd)
            self.words[1] = 0
        now = self.kernel.GetTickCount()
        self.words[0] = (pid << 32) | now
        reply = self.words[1]
        if reply >> 32 != pid or ((now - (reply & 0xfffffff0)) & 0xffffffff) > 120:
            if self.last_wake is None or (now-self.last_wake) & 0xffffffff >= 200:
                self.kernel.SetEvent(self.wake)
                self.last_wake = now
            if self.live and self.last_down:
                self.block_sequence = self.sequence
            self.live = False
            return None, False
        seq = reply & 14
        changed = self.sequence is not None and self.sequence != seq
        self.sequence = seq
        self.live = True
        down = bool(reply & 1)
        if not down:
            self.block_sequence = None
            self.needs_up = False
        elif changed:
            self.block_sequence = None
        self.last_down = down and not self.needs_up and self.block_sequence != seq
        return self.last_down, changed


class ManualHold:
    """One transient bit for the playbook. Bound to the panel's UI thread."""
    def __init__(self):
        self.receiver = self.game = self.pid = None
        self.down = self.released = False
        self.retry_at = 0.
        self.report = None
        self.book_vk = BOOK_KEY
        self.session = PlaybookSession()
        self.presses = self.frames = self.raw_presses = self.poll_hits = 0
        self.raw_book_key = False
        self._reset_signal()

    def set_book_key(self, vk, book):
        if self.book_vk == vk:
            return
        # Drop stale raw, polled and helper edges without disturbing a pinned
        # manual, Tab navigation or the existing passive input subscription.
        self.session.reset()
        self.session.needs_up = False
        self.down = self.released = self.raw_book_key = False
        self._reset_signal()
        book.previous.discard(BOOK_KEY)
        book.held = book.deferred = False
        self.book_vk = vk

    def _reset_signal(self):
        self.poll_confirmed = self.poll_low = False
        self.observed = False
        self.makes = self.breaks = self.channels = 0
        self.decision = None
        self.edge_times = []

    def observe(self, down, channel):
        # UI thread only. Merge auto-repeat and duplicate poll/raw observations.
        # No IO, key codes, packet payloads or unrelated key state in the log.
        if self.observed != down:
            self.observed = down
            self.channels |= channel
            # Local receipt time, not hardware key time. Retain only the latest
            # foreground playbook transitions until the next render decision.
            if len(self.edge_times) == 16:
                del self.edge_times[0]
            self.edge_times.append((time.time_ns() // 1_000_000, down))
            if down:
                self.presses += 1
                self.makes += 1
            else:
                self.breaks += 1

    @staticmethod
    def _register(hwnd):
        dev = _RawDevice(1, 6, _RIDEV_INPUTSINK if hwnd else _RIDEV_REMOVE, hwnd)
        return u32.RegisterRawInputDevices(ctypes.byref(dev), 1, ctypes.sizeof(dev))

    def close(self, *, retry=False):
        if not retry:
            self.session.reset()
        self.down = self.released = False
        if not retry:
            self._reset_signal()
        self.game = self.pid = None
        self.raw_book_key = False
        self.retry_at = 0.
        if self.receiver and self._register(None):
            self.receiver = None

    def sync(self, receiver, game):
        if not receiver or not game or foreground() != game:
            self.close()
            return False
        if self.receiver == receiver and self.game == game:
            # HWNDs can be recycled without another raw input packet.
            if _window_pid(game) == self.pid:
                return True
            self.close()
            return False
        if time.monotonic() < self.retry_at:
            return False
        # Re-attempting registration does not interrupt polling. Keep the
        # observed edge so one long hold isn't counted again every 5 seconds.
        self.close(retry=bool(self.retry_at))
        pid = _window_pid(game)
        if self.receiver or not pid or not self._register(receiver):
            self.retry_at = time.monotonic() + 5
            return False
        self.receiver, self.game, self.pid = receiver, game, pid
        return True

    def receive(self, hwnd, handle):
        if hwnd != self.receiver or not self.game:
            return
        if foreground() != self.game or _window_pid(self.game) != self.pid:
            self.close()
            return
        data = _KeyBuffer()
        size = wt.UINT(ctypes.sizeof(data))
        n = u32.GetRawInputData(handle, _RID_INPUT, ctypes.byref(data),
                                ctypes.byref(size), ctypes.sizeof(_RawHeader))
        if (ctypes.sizeof(_KeyPacket) <= n <= ctypes.sizeof(data)
                and data.header.size == n and data.header.kind == 1
                and not (data.flags & 6) and data.vk != 255
                and (data.vk == self.book_vk or (self.book_vk == BOOK_KEY and data.scan == 0x29))):
            # Preserve a physical break across same-frame key repeats.
            # Never queue a completed tap or treat repeated makes as edges.
            if (self.down or self.observed) and data.flags & 1:
                self.released = True
            if not self.down or data.flags & 1:
                self.poll_confirmed = self.poll_low = False
            self.raw_book_key = data.vk == self.book_vk
            if not self.down and not data.flags & 1:
                self.raw_presses += 1
            self.down = not bool(data.flags & 1)
            self.observe(self.down, 1)

    def key_state(self, key):
        if key == BOOK_KEY and self.game:
            # Drain only our own input messages even during wait_tab_edge.
            # No frame render, extra thread, or polling of unrelated keys.
            msg = MSG()
            while self.game and u32.PeekMessageW(ctypes.byref(msg), self.receiver, WM_INPUT, WM_INPUT, 1):
                u32.DispatchMessageW(ctypes.byref(msg))
            if not self.game or foreground() != self.game:
                self.close()
                return 0
            if self.down:
                # wait_tab_edge can read the hold before the next sync.
                if _window_pid(self.game) != self.pid:
                    self.close()
                    return 0
                # Repair a lost raw break only if polling independently
                # confirmed this hold. A permanently unavailable poll, a
                # non-US physical key or one low sample cannot cancel it.
                if not self.raw_book_key:
                    return 0x8000
                if u32.GetAsyncKeyState(self.book_vk) & 0x8000:
                    self.poll_hits += 1
                    self.poll_confirmed, self.poll_low = True, False
                elif self.poll_confirmed:
                    if self.poll_low:
                        self.down = self.poll_confirmed = self.poll_low = False
                        self.released = True
                        self.observe(False, 2)
                        return 0
                    self.poll_low = True
                return 0x8000
        value = u32.GetAsyncKeyState(self.book_vk if key == BOOK_KEY else key)
        if key == BOOK_KEY and value & 0x8000:
            self.poll_hits += 1
        return value


_manual_hold = ManualHold()


def _playbook_samples(image):
    """Use solid, dark surface pixels from the uploaded bitmap, skipping gaps and glyph edges."""
    width, height = image.size
    pixels = image.load()
    samples = []
    dx, dy = max(2, width // 64), max(2, height // 24)
    for y in range(dy // 2, height - 1, dy):
        for x in range(dx // 2, width - 1, dx):
            red, green, blue, alpha = pixels[x, y]
            if alpha != 255 or max(red, green, blue) > 75:
                continue
            # A nearby matching pixel rejects single dark strokes within icons/type.
            neighbor = pixels[x + 1, y + 1]
            if (neighbor[3] == 255 and abs(red-neighbor[0]) <= 2
                    and abs(green-neighbor[1]) <= 2 and abs(blue-neighbor[2]) <= 2):
                samples.append(((y * width + x) * 4, red, green, blue))
    return samples


def _playbook_visible_ratio(bgra, samples):
    matching = sum(1 for i, r, g, b in samples
                   if abs(bgra[i] - b) <= 8 and abs(bgra[i+1] - g) <= 8 and abs(bgra[i+2] - r) <= 8)
    return matching / len(samples)


def _visibility_sample(shot):
    """Resize directly from BGRX, preserving the exact RGB filter without full-size copies."""
    from PIL import Image
    raw = getattr(shot, 'raw', None)
    if raw is None:
        raw = shot.bgra
    view = Image.frombuffer('RGBX', shot.size, raw, 'raw', 'RGBX', 0, 1)
    small = view.resize((48, 32))
    return Image.frombytes('RGB', small.size, small.tobytes(), 'raw', 'BGRX')


def foreground():
    return u32.GetForegroundWindow()


def window_bounds(hwnd):
    rect=wt.RECT()
    if not hwnd or not u32.GetWindowRect(hwnd,ctypes.byref(rect)):return None
    if rect.right<=rect.left or rect.bottom<=rect.top:return None
    return rect.left,rect.top,rect.right,rect.bottom


def _window_pid(hwnd):
    pid = wt.DWORD()
    return pid.value if hwnd and u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) else 0


def _owner_bounds(hwnd, kind):
    if kind != 'client':
        return window_bounds(hwnd)
    rect, origin = wt.RECT(), wt.POINT()
    if not hwnd or not u32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    if rect.right <= 0 or rect.bottom <= 0:
        return None
    if rect.right < 500 or rect.bottom < 300:
        # Below the historic size filter, accept the actual compact lobby,
        # not a tooltip, helper window or zero-sized surface of the same PID.
        cls = ctypes.create_unicode_buffer(128)
        u32.GetClassNameW(hwnd, cls, len(cls))
        if cls.value != 'RCLIENT' or rect.right <= rect.bottom:
            return None
    if u32.ClientToScreen(hwnd, ctypes.byref(origin)):
        return origin.x, origin.y, origin.x + rect.right, origin.y + rect.bottom


def _is_league_client_pid(pid):
    handle = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        name = ctypes.create_unicode_buffer(32768)
        length = wt.DWORD(len(name))
        return bool(_k32.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(length))
                    and os.path.basename(name.value).lower() in ('leagueclientux.exe', 'leagueclientuxrender.exe'))
    finally:
        _k32.CloseHandle(handle)


def _client_fully_covered(hwnd, bounds):
    """True if an opaque, visible normal window above `hwnd` completely covers `bounds`."""
    if not hwnd or not bounds:
        return False
    bl, bt, br, bb = bounds
    if br <= bl or bb <= bt:
        return False
    own_hwnds = {p.hwnd for p in _panels if p.hwnd}
    for p in _panels:
        own_hwnds.update(p._controls)
    seen = {hwnd}
    cur = u32.GetWindow(hwnd, GW_HWNDPREV)
    steps = 0
    while cur and cur not in seen and steps < 256:
        seen.add(cur)
        steps += 1
        if cur not in own_hwnds and u32.IsWindowVisible(cur) and not u32.IsIconic(cur):
            ex = u32.GetWindowLongW(cur, GWL_EXSTYLE)
            if not (ex & (WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_LAYERED)):
                if _is_cloaked(cur) is False:
                    cls = ctypes.create_unicode_buffer(80)
                    u32.GetClassNameW(cur, cls, len(cls))
                    if cls.value not in ('Progman', 'WorkerW', 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd'):
                        rect = _visible_bounds(cur)
                        if rect and rect[0] <= bl and rect[1] <= bt and rect[2] >= br and rect[3] >= bb:
                            return True
        cur = u32.GetWindow(cur, GW_HWNDPREV)
    return False


def passive_draft_target(target, pid):
    """The sidebar uses LCU data. Other apps may cover any part of the client."""
    if not target or target[2] != 'client' or not pid:
        return None
    hwnd = target[0]
    if (not u32.IsWindowVisible(hwnd) or u32.IsIconic(hwnd) or _window_pid(hwnd) != pid
            or _is_cloaked(hwnd) is not False):
        return None
    bounds = _owner_bounds(hwnd, 'client')
    if bounds:
        return hwnd, bounds, 'client'


class TeamRowsAuto:
    """Expose the temporary narrow-client fallback, never a saved preference."""
    name = r'Local\HextechAssistantJD.TeamRowsAuto'

    def __init__(self):
        self.handle = None
        self.active = False

    def set(self, active):
        if active == self.active:
            return
        # One best-effort notification per edge, including on access denial.
        self.active = active
        try:
            if active:
                self.handle = _k32.CreateEventW(None, True, True, self.name)
            elif self.handle:
                handle, self.handle = self.handle, None
                _k32.CloseHandle(handle)
        except OSError:
            pass


class DraftWindow:
    def __init__(self):
        self.target = self.pid = None
        self.next_search = 0.

    def resolve(self, front, now):
        if front and front[2] == 'client':
            self.target, self.pid = front, _window_pid(front[0])
            return front
        valid = passive_draft_target(self.target, self.pid)
        if valid:
            self.target = valid
            return valid
        if now < self.next_search:
            return None
        self.next_search = now + 1.
        # The live lobby uses RCLIENT for its main window and for a few hidden helpers.
        # Look up this class only. No process enumeration or client screen capture.
        hwnd = None
        while hwnd := u32.FindWindowExW(None, hwnd, 'RCLIENT', None):
            pid = _window_pid(hwnd)
            valid = passive_draft_target((hwnd, None, 'client'), pid)
            if valid and _is_league_client_pid(pid):
                self.target, self.pid = valid, pid
                return valid
        return None


def _topmost(hwnd):
    return bool(u32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST)


def _visible_bounds(hwnd):
    # Maximized windows have invisible resize borders extending onto adjacent displays.
    frame = wt.RECT()
    if (not _dwm_cloaked(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(frame), ctypes.sizeof(frame))
            and frame.right > frame.left and frame.bottom > frame.top):
        return frame.left, frame.top, frame.right, frame.bottom
    return window_bounds(hwnd)


def _intersects(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _foreground_elsewhere(bounds, panel_bounds=None):
    front = foreground()
    if front:
        cls = ctypes.create_unicode_buffer(80)
        u32.GetClassNameW(front, cls, len(cls))
        if cls.value in ('Progman', 'WorkerW'):
            # The desktop spans multiple screens. Its bounding box is not an
            # occluder; the window stack above the game determines visibility.
            return True
    other = _visible_bounds(front) if front else None
    return bool(other and not _intersects(bounds, other)
                and (not panel_bounds or not _intersects(panel_bounds, other)))


def _is_cloaked(hwnd):
    cloaked = wt.DWORD()
    if _dwm_cloaked(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)):
        return None
    return bool(cloaked.value)


def passive_choice_target(last_target, last_pid):
    """Validate the same visible match owner and rule out another window above it."""
    if not last_target or not last_pid:
        return None
    hwnd, bounds, kind = last_target
    if (kind != 'game' or not u32.IsWindowVisible(hwnd) or u32.IsIconic(hwnd) or
            _window_pid(hwnd) != last_pid or window_bounds(hwnd) != bounds or
            _is_cloaked(hwnd) is not False or not _foreground_elsewhere(bounds)):
        return None
    window = u32.GetWindow(hwnd, GW_HWNDPREV)
    seen = set()
    while window:
        if window in seen:  # Z order changed during traversal; retry next poll.
            return None
        seen.add(window)
        if u32.IsWindowVisible(window) and not u32.IsIconic(window):
            box = _visible_bounds(window)
            if not box:
                return None
            if _intersects(bounds, box) and _is_cloaked(window) is not True:
                name = ctypes.create_unicode_buffer(80)
                u32.GetClassNameW(window, name, len(name))
                if not name.value.startswith(f'HexPanel{_window_pid(window)}_'):
                    return None
        window = u32.GetWindow(window, GW_HWNDPREV)
    return last_target


def foreground_target():
    """Only the actual foreground game or League client may own this overlay."""
    hwnd = foreground()
    if not hwnd or u32.IsIconic(hwnd) or not u32.IsWindowVisible(hwnd):
        return None
    rect = wt.RECT()
    if not u32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    bounds = (rect.left, rect.top, rect.right, rect.bottom)
    cls = ctypes.create_unicode_buffer(128)
    u32.GetClassNameW(hwnd, cls, 128)
    if cls.value == 'RiotWindowClass':
        if rect.right-rect.left < 500 or rect.bottom-rect.top < 300:
            return None
        return hwnd, bounds, 'game'
    if _is_league_client_pid(_window_pid(hwnd)):
        client_bounds = _owner_bounds(hwnd, 'client')
        if client_bounds:
            return hwnd, client_bounds, 'client'
    return None


def pid_alive(pid):
    """这个窗口的进程还活着吗。11-14 实测: 游戏进程已结束但「League of Legends (TM) Client」窗口还挂在桌面上。"""
    h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if h:
        _k32.CloseHandle(h)
        return True
    return ctypes.get_last_error() == ERROR_ACCESS_DENIED


def find_game():
    """找英雄联盟对局窗口 (类名 RiotWindowClass)。返回 (hwnd, (l, t, r, b)); 没有就 (None, None)。"""
    found = []

    def cb(h, _):
        if u32.IsWindowVisible(h) or u32.IsIconic(h):
            buf = ctypes.create_unicode_buffer(64)
            u32.GetClassNameW(h, buf, 64)
            if buf.value == 'RiotWindowClass':
                pid = wt.DWORD()
                u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                if not pid_alive(pid.value):
                    return True
                r = wt.RECT()
                u32.GetWindowRect(h, ctypes.byref(r))
                if r.right - r.left > 500:
                    found.append((h, (r.left, r.top, r.right, r.bottom)))
        return True
    u32.EnumWindows(_ENUM(cb), 0)
    return found[0] if found else (None, None)


_glow_uploads = threading.local()


class CardLayoutCapture:
    """Read one layout snapshot without duplicating the GDI bitmap into a bytearray.

    Only for the synchronous, full-layout paths in overlay. Keep the MSS path
    for any unsupported capture or GDI failure. Each call owns its own bitmap:
    a later grab cannot invalidate a previous NumPy, PIL or memoryview reader.
    """
    def __init__(self, fallback):
        self.fallback = fallback

    def grab(self, box):
        try:
            return self._read(box)
        except (OSError, ValueError, MemoryError, OverflowError):
            return self.fallback.grab(box)

    @staticmethod
    def _read(box):
        from types import SimpleNamespace
        from weakref import finalize
        w, h = box['width'], box['height']
        if w <= 0 or h <= 0 or w*h > 8192*8192:
            raise ValueError('Invalid card capture size')
        surface = SimpleNamespace(_memdc=None, _hbmp=None)
        src = u32.GetWindowDC(None)
        if not src:
            raise OSError('GetWindowDC failed')
        try:
            # Same top-down 32-bit DIB, capture flags and native coordinates
            # as the MSS Windows backend. No screen read after this call.
            surface._memdc = g32.CreateCompatibleDC(src)
            if not surface._memdc:
                raise OSError('CreateCompatibleDC failed')
            Panel._ensure_bitmap(surface, w, h)
            try:
                if not surface._bits.value:
                    raise OSError('Missing bitmap storage')
                if not g32.BitBlt(surface._memdc, 0, 0, w, h, src,
                                  box['left'], box['top'], 0x00CC0020 | 0x40000000):
                    raise OSError('BitBlt failed')
                if not g32.GdiFlush():
                    raise OSError('GdiFlush failed')
            finally:
                g32.SelectObject(surface._memdc, surface._stock_bitmap)
            pixels = (ctypes.c_ubyte * (w*h*4)).from_address(surface._bits.value)
            # Retain ownership on the actual buffer exporter, not this shot.
            # np.frombuffer() keeps it alive even after the shot disappears.
            finalize(pixels, g32.DeleteObject, surface._hbmp)
            surface._hbmp = None
            return SimpleNamespace(raw=memoryview(pixels).cast('B').toreadonly(), size=(w,h))
        finally:
            if surface._memdc:
                g32.DeleteDC(surface._memdc)
            if surface._hbmp:
                g32.DeleteObject(surface._hbmp)
            u32.ReleaseDC(None, src)


class _GlowSurface:
    """A full-frame scratch DIB, never a retained window image or a decoder destination."""
    def __init__(self, pool, size):
        self.pool = pool
        self._memdc = self._hbmp = self._bits = self._stock_bitmap = self._bitmap_size = None
        self.users = 0
        self.writing = False
        try:
            Panel._ensure_bitmap(self, *size)
        except BaseException:
            if self._memdc:
                g32.DeleteDC(self._memdc)
            raise

    @classmethod
    def acquire(cls, panel, size):
        pool = getattr(_glow_uploads, 'pool', None)
        if pool is None:
            pool = _glow_uploads.pool = {}
        current = getattr(panel, '_glow_surface', None)
        if current and current.pool is not pool:
            raise RuntimeError('光效上传必须在原窗口线程执行')
        target = pool.get(size)
        if target and target.writing:
            raise RuntimeError('光效上传尚未完成')
        if current is not target or target is None:
            if current or panel._hbmp:
                panel._free_bitmap()
            if target is None:
                target = pool[size] = cls(pool, size)
            target.users += 1
            panel._glow_surface = target
        return target

    def release(self):
        if self.pool is not getattr(_glow_uploads, 'pool', None):
            raise RuntimeError('光效上传必须在原窗口线程释放')
        self.users -= 1
        if not self.users and not self.writing:
            self.close()

    def close(self):
        del self.pool[self._bitmap_size]
        g32.SelectObject(self._memdc, self._stock_bitmap)
        g32.DeleteDC(self._memdc)
        g32.DeleteObject(self._hbmp)
        self._memdc = self._hbmp = self._bits = self._stock_bitmap = self._bitmap_size = None


class Panel:
    """一块一直存在、平时隐藏的分层窗口; show_image() 换图并贴到屏幕右上角。"""

    _interactive = False
    _on_click = None
    _pressed_button = None
    _pressed_action = None

    def __init__(self, mon, log_path=None, over_game=True, *, decorative=False, interactive=False, on_click=None):
        self.mon = mon
        self.log_path = log_path
        self.over_game = over_game
        self._interactive = bool(interactive)
        self._on_click = on_click
        self.hwnd = None
        self.visible = False
        self.disabled = False
        self.desired = False          # True = 现在应该有一块面板; 只有 close/选完 才置回 False
        self.hidden_by_focus = False  # 前台被别人占了, 先收起来, 回到游戏再贴回来
        self.backgrounded = False
        self._painted_owner = None
        self._painted_bounds = None
        self.persistent = False
        self._fg = None
        self.shown_at = self.last_top = 0.0
        self.size = (10, 10)
        self.pos = (0, 0)
        self.game = None
        self.watch, self._sct = VisibilityWatch(), None
        self._playbook_samples = []
        self.last_check = 0.0
        self._memdc = self._hbmp = self._bits = None
        self._stock_bitmap = None
        self._bitmap_size = None
        self._glow_surface = None
        self._controls = {}   # HWND -> (action, local pixel rectangle)
        self._interactive_hotspots = {}  # action -> (l, t, r, b) for direct non-activating interactive window
        self.preserve_game_cursor = False
        self._game_cursor = None
        self._pressed = None
        self._pressed_button = None
        self._pressed_action = None
        self._actions = []
        self._click_events = []
        self._choice_tail = False
        self._proc = WNDPROC(self._wndproc)
        _class_seq[0] += 1
        self._cls = f'HexPanel{os.getpid()}_{_class_seq[0]}'
        wc = WNDCLASSW()
        wc.lpfnWndProc, wc.lpszClassName = self._proc, self._cls
        if not u32.RegisterClassW(ctypes.byref(wc)):
            raise OSError('RegisterClassW 失败')
        ex = (WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_LAYERED)
        if not self._interactive:
            ex |= WS_EX_TRANSPARENT
        title = GLOW_TITLE if decorative else PANEL_TITLE
        self.hwnd = u32.CreateWindowExW(ex, self._cls, title, WS_POPUP, 0, 0, 10, 10, None, None, None, None)
        if not self.hwnd:
            raise OSError('CreateWindowExW 失败')
        _panels.append(self)

    def set_choice_tail(self, enabled):
        if enabled == self._choice_tail:
            return
        if not u32.SetWindowTextW(self.hwnd, TAIL_TITLE if enabled else GLOW_TITLE):
            raise OSError('无法更新推荐光层窗口')
        self._choice_tail = enabled

    def _cursor_peers(self, owner):
        # Panels are on one UI thread. Never retain a global cursor across
        # games, client restarts, hidden panels, or foreground changes.
        for p in _panels:
            if (p is not self and p.visible and not p.disabled and not p.backgrounded
                    and not p.hidden_by_focus and p._painted_owner == owner
                    and getattr(p, 'target_kind', None) == self.target_kind
                    and getattr(p, 'target_hwnd', None) == owner[0]):
                yield p

    @staticmethod
    def _inside_client(hwnd, point):
        rect, origin = wt.RECT(), wt.POINT()
        return (u32.GetClientRect(hwnd, ctypes.byref(rect))
                and u32.ClientToScreen(hwnd, ctypes.byref(origin))
                and 0 <= point.x - origin.x < rect.right
                and 0 <= point.y - origin.y < rect.bottom)

    def _share_cursor(self, owner, sample):
        # Keep active buttons on this game in sync even when their ticks
        # straddle a cursor change. No cross-game or desktop cursor cache.
        self._game_cursor = sample
        for panel in self._cursor_peers(owner):
            if panel.preserve_game_cursor:
                panel._game_cursor = sample

    def _update_game_cursor(self, control=None, *, sample_only=False):
        """Mirror only an observed game pointer. Never choose a replacement."""
        owner = self._painted_owner
        if (not self.preserve_game_cursor or self.disabled or not self.over_game
                or (not sample_only and (not self.visible or self.backgrounded or self.hidden_by_focus))
                or getattr(self, 'target_kind', None) != 'game'
                or not owner or not owner[1] or owner[0] != self.game
                or getattr(self, 'target_hwnd', None) != self.game):
            self._game_cursor = None
            return False
        if foreground() != self.game or u32.IsIconic(self.game) or _window_pid(self.game) != owner[1]:
            # A peer may receive WM_SETCURSOR before its next visibility tick.
            self._share_cursor(owner, None)
            return False
        info = CURSORINFO()
        info.cbSize = ctypes.sizeof(info)
        if not u32.GetCursorInfo(ctypes.byref(info)):
            self._share_cursor(owner, None)
            return True
        hit = u32.WindowFromPoint(info.ptScreenPos)
        if foreground() != self.game:
            self._share_cursor(owner, None)
            return False
        if info.flags not in (0, CURSOR_SHOWING) or (info.flags and not info.hCursor):
            self._share_cursor(owner, None)
            return True
        if control is not None and hit != control:
            return True  # stale WM_SETCURSOR after a move or a redraw

        if hit in self._controls:
            if sample_only:
                return True
            if not self._inside_client(self.game, info.ptScreenPos):
                self._share_cursor(owner, None)
                return True
            sample = self._game_cursor
            if not sample or sample[0] != owner:
                sample = next((p._game_cursor for p in self._cursor_peers(owner)
                               if p.preserve_game_cursor and p._game_cursor
                               and p._game_cursor[0] == owner), None)
                self._game_cursor = sample
            # GetCursorInfo reports the *global* cursor. During WM_SETCURSOR
            # it may still be the game's while this thread has a desktop
            # pointer (or none). An overlay transition cannot invalidate a
            # sample taken on the actual game window, including a native hide.
            if sample is None:
                return True
            native = sample[1]
            target = _button_cursor(owner, native)
            if (u32.GetCursor() != target
                    or (info.flags == CURSOR_SHOWING and info.hCursor != target)):
                # The control can lose the mouse while reading the local handle.
                # Check the immediate application as well as the copy fallback.
                if not _cursor_target_active(owner, hit, self._inside_client):
                    if foreground() != self.game or u32.IsIconic(self.game) or _window_pid(self.game) != owner[1]:
                        self._share_cursor(owner, None)
                        return False
                    return True
                # WM_SETCURSOR can arrive on every mouse move. Throttle
                # failed or repeated allocations, never a working cursor.
                retry = getattr(self, '_cursor_copy_retry', None)
                allow_copy = (not retry or retry[:2] != (owner, native)
                              or time.monotonic() >= retry[2])
                result = _use_button_cursor(owner, native, hit, allow_copy=allow_copy, inside=self._inside_client)
                if allow_copy and (result == 'unavailable' or (result == 'copied' and target != native)):
                    self._cursor_copy_retry = (owner, native, time.monotonic() + .25)
                if result in ('copied', 'unavailable') and getattr(self, 'log_path', None):
                    if getattr(self, '_cursor_report', None) != (owner, result):
                        self._cursor_report = (owner, result)
                        self._log('游戏光标副本已启用' if result == 'copied' else '游戏光标未能应用')
            return True

        if hit == self.game or (hit and u32.IsChild(self.game, hit) and _window_pid(hit) == owner[1]):
            if not self._inside_client(hit, info.ptScreenPos) or foreground() != self.game:
                self._share_cursor(owner, None)
                return True
            # Both stock and custom handles are valid when chosen by the game.
            if _button_copy and info.hCursor == _button_copy[2]:
                return True  # transition back to the game, never learn our own copy
            sample = (owner, info.hCursor if info.flags == CURSOR_SHOWING else None)
            if self._game_cursor != sample:
                self._share_cursor(owner, sample)
            return True
        if hit != self.hwnd:
            peer = next((p for p in self._cursor_peers(owner)
                         if hit == p.hwnd or hit in p._controls), None)
            if peer is None:
                self._share_cursor(owner, None)
            elif peer.preserve_game_cursor and peer._game_cursor and peer._game_cursor[0] == owner:
                self._game_cursor = peer._game_cursor
        return True

    def hit_test_local(self, x, y):
        """Return matching interactive hotspot action name for local `(x, y)` pixels, or None."""
        hotspots = getattr(self, '_interactive_hotspots', None) or {}
        for action, (left, top, right, bottom) in hotspots.items():
            if left <= x < right and top <= y < bottom:
                return action
        return None

    def _emit_click(self, button, action):
        events = getattr(self, '_click_events', None)
        if events is None:
            events = self._click_events = []
        events.append((button, action))
        if button == 'left':
            self._actions.append(action)
        cb = getattr(self, '_on_click', None)
        if callable(cb):
            try:
                cb(action, button)
            except Exception:
                pass

    # ---- 消息 ----
    def _wndproc(self, hwnd, msg, wp, lp):
        if msg == WM_INPUT:
            _manual_hold.receive(hwnd, lp)
            return u32.DefWindowProcW(hwnd, msg, wp, lp)
        if hwnd in self._controls:
            if (msg == WM_SETCURSOR and self.preserve_game_cursor and wp == hwnd
                    and (lp & 0xffff) == HTCLIENT and self._update_game_cursor(hwnd)):
                return 1
            if msg == WM_MOUSEACTIVATE:
                return MA_NOACTIVATE
            if msg == WM_NCHITTEST:
                return HTCLIENT if self._accepts_clicks() else HTTRANSPARENT
            if msg == WM_LBUTTONDOWN:
                if self._accepts_clicks():
                    self._pressed = hwnd
                    self._pressed_button = 'left'
                    u32.SetCapture(hwnd)
                return 0
            if msg == WM_LBUTTONUP:
                pressed = self._pressed == hwnd and getattr(self, '_pressed_button', None) in (None, 'left')
                self._cancel_press()
                action, (left, top, right, bottom) = self._controls[hwnd]
                x = ctypes.c_short(lp & 0xffff).value
                y = ctypes.c_short((lp >> 16) & 0xffff).value
                if pressed and 0 <= x < right-left and 0 <= y < bottom-top and self._accepts_clicks():
                    # Capture delivers button-up outside the circular input region, too.
                    if action == 'open-book':
                        w, h = right-left, bottom-top
                        if ((2*x+1-w)/w)**2 + ((2*y+1-h)/h)**2 > 1:
                            return 0
                    self._emit_click('left', action)
                return 0
            if msg == WM_RBUTTONDOWN:
                if self._accepts_clicks():
                    self._pressed = hwnd
                    self._pressed_button = 'right'
                    u32.SetCapture(hwnd)
                return 0
            if msg == WM_RBUTTONUP:
                pressed = self._pressed == hwnd and self._pressed_button == 'right'
                self._cancel_press()
                action, (left, top, right, bottom) = self._controls[hwnd]
                x = ctypes.c_short(lp & 0xffff).value
                y = ctypes.c_short((lp >> 16) & 0xffff).value
                if pressed and 0 <= x < right-left and 0 <= y < bottom-top and self._accepts_clicks():
                    self._emit_click('right', action)
                return 0
            if msg == WM_CAPTURECHANGED:
                if self._pressed == hwnd:
                    self._pressed = None
                    self._pressed_button = None
                    self._pressed_action = None
                return 0
            return u32.DefWindowProcW(hwnd, msg, wp, lp)
        if msg == 0x0312 and wp == 0x4858:
            self.hotkey_pending = getattr(self, 'hotkey_pending', 0) + 1
            return 0
        if msg == 0x0312 and wp in (0x4859,0x485A):
            self.navigation_pending=getattr(self,'navigation_pending',0)+(1 if wp==0x485A else -1)
            return 0
        if msg == 0x0312 and wp in (0x485B, 0x485C):
            pending = getattr(self, 'ranked_matchup_hotkeys_pending', None)
            if pending is None:
                pending = self.ranked_matchup_hotkeys_pending = []
            pending.append(int(wp))
            return 0
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE
        if getattr(self, '_interactive', False) and hwnd == self.hwnd:
            if (msg == WM_SETCURSOR and self.preserve_game_cursor and wp == hwnd
                    and (lp & 0xffff) == HTCLIENT and self._update_game_cursor(hwnd)):
                return 1
            if msg == WM_NCHITTEST:
                if not self._accepts_clicks() or not getattr(self, '_interactive_hotspots', None):
                    return HTTRANSPARENT
                sx = ctypes.c_short(lp & 0xffff).value
                sy = ctypes.c_short((lp >> 16) & 0xffff).value
                lx, ly = sx - self.pos[0], sy - self.pos[1]
                return HTCLIENT if self.hit_test_local(lx, ly) is not None else HTTRANSPARENT
            if msg in (WM_LBUTTONDOWN, WM_RBUTTONDOWN):
                if self._accepts_clicks():
                    x = ctypes.c_short(lp & 0xffff).value
                    y = ctypes.c_short((lp >> 16) & 0xffff).value
                    act = self.hit_test_local(x, y)
                    if act is not None:
                        self._pressed = hwnd
                        self._pressed_button = 'left' if msg == WM_LBUTTONDOWN else 'right'
                        self._pressed_action = act
                        u32.SetCapture(hwnd)
                return 0
            if msg in (WM_LBUTTONUP, WM_RBUTTONUP):
                btn = 'left' if msg == WM_LBUTTONUP else 'right'
                pressed = (self._pressed == hwnd and self._pressed_button == btn)
                orig_action = self._pressed_action
                self._cancel_press()
                if pressed and orig_action is not None and self._accepts_clicks():
                    x = ctypes.c_short(lp & 0xffff).value
                    y = ctypes.c_short((lp >> 16) & 0xffff).value
                    if self.hit_test_local(x, y) == orig_action:
                        self._emit_click(btn, orig_action)
                return 0
            if msg == WM_CAPTURECHANGED:
                if self._pressed == hwnd:
                    self._pressed = None
                    self._pressed_button = None
                    self._pressed_action = None
                return 0
            return u32.DefWindowProcW(hwnd, msg, wp, lp)
        if msg == WM_NCHITTEST:
            return HTTRANSPARENT
        return u32.DefWindowProcW(hwnd, msg, wp, lp)

    def take_hotkey(self):
        pending = getattr(self, 'hotkey_pending', 0)
        self.hotkey_pending = 0
        return pending

    def take_navigation(self):
        pending=getattr(self,'navigation_pending',0)
        self.navigation_pending=0
        return pending

    def take_ranked_matchup_hotkey(self):
        """Drain pending Ranked matchup WM_HOTKEY IDs (0x485B Alt+~, 0x485C Alt+B)."""
        pending = getattr(self, 'ranked_matchup_hotkeys_pending', None)
        if not pending:
            return []
        self.ranked_matchup_hotkeys_pending = []
        return pending

    def take_actions(self):
        """Drain clicks on this panel, after tick() has pumped its thread messages."""
        pending, self._actions = self._actions, []
        if not pending or not self._accepts_clicks():
            return []
        return pending

    def take_click_events(self):
        """Drain `(button, action)` left/right click events on this panel."""
        events = getattr(self, '_click_events', None)
        if not events:
            return []
        pending, self._click_events = events, []
        self._actions.clear()
        if not pending or not self._accepts_clicks():
            return []
        return pending

    def owns_hwnd(self, hwnd):
        """True if `hwnd` is this panel window or one of its interactive hotspot controls."""
        return bool(hwnd and (hwnd == self.hwnd or hwnd in self._controls))

    def _focus_matches_game(self, fg):
        if not self.game or not fg:
            return False
        if fg == self.game:
            return True
        if getattr(self, 'target_kind', None) == 'client' and getattr(self, 'view_kind', None) in RANKED_BP_VIEWS:
            return any(
                p.visible and p.game == self.game and p.owns_hwnd(fg)
                for p in _panels
                if getattr(p, 'view_kind', None) in RANKED_BP_VIEWS
            )
        if getattr(self, 'target_kind', None) == 'game':
            return any(
                p.visible and p.game == self.game and p.owns_hwnd(fg)
                for p in _panels
                if getattr(p, 'view_kind', None) in RANKED_GAME_INTERACTIVE_VIEWS
            )
        return False

    def _accepts_clicks(self):
        if not self.visible:
            return False
        if self.backgrounded:
            return self._background_draft_controls()
        return not self.over_game or (self.game and self._focus_matches_game(foreground()))

    def _background_draft_controls(self):
        return getattr(self,'target_kind',None) == 'client' and getattr(self,'view_kind',None) in (
            'draft', 'draft-right', 'strategy', 'ranked-bp-left', 'ranked-bp-right', 'ranked-bp-runes', 'ranked-bp-picks'
        )

    def _cancel_press(self):
        pressed, self._pressed = self._pressed, None
        self._pressed_button = None
        self._pressed_action = None
        if pressed and u32.GetCapture() == pressed:
            u32.ReleaseCapture()

    def _hide_controls(self):
        self._cancel_press()
        self._actions.clear()
        events = getattr(self, '_click_events', None)
        if events is not None:
            events.clear()
        for hwnd in self._controls:
            u32.ShowWindow(hwnd, 0)

    def _position_controls(self):
        if not self.visible or (self.backgrounded and not self._background_draft_controls()):
            return
        for hwnd, (_, (left, top, right, bottom)) in self._controls.items():
            after, flags = HWND_TOPMOST, SWP_NOACTIVATE | SWP_SHOWWINDOW | SWP_NOOWNERZORDER
            if self.backgrounded:
                if not _topmost(self.hwnd) and _topmost(hwnd):
                    u32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, LAYER_FLAGS | SWP_HIDEWINDOW)
                above = u32.GetWindow(self.hwnd, GW_HWNDPREV)
                if above == hwnd:
                    after, flags = None, flags | SWP_NOZORDER
                else:
                    after = above if above and (not _topmost(above) or _topmost(self.hwnd)) else None
            if not u32.SetWindowPos(hwnd, after, self.pos[0]+left, self.pos[1]+top,
                                    right-left, bottom-top, flags):
                u32.ShowWindow(hwnd, 0)

    def _set_controls(self, hotspots):
        width, height = self.size
        regions = {}
        for action, rect in (hotspots or {}).items():
            left, top, right, bottom = map(int, rect)
            left, top = max(0, left), max(0, top)
            right, bottom = min(width, right), min(height, bottom)
            if left < right and top < bottom:
                regions[action] = left, top, right, bottom
        if getattr(self, '_interactive', False):
            self._interactive_hotspots = regions
            return
        for hwnd, (action, old_rect) in list(self._controls.items()):
            if action not in regions or (action == 'open-book' and regions[action] != old_rect):
                if self._pressed == hwnd:
                    self._cancel_press()
                del self._controls[hwnd]
                u32.DestroyWindow(hwnd)
            else:
                rect = regions.pop(action)
                if rect != old_rect and self._pressed == hwnd:
                    self._cancel_press()
                self._controls[hwnd] = action, rect
        for action, rect in regions.items():
            # An owned, fully transparent layered window passes clicks through at
            # alpha 0. Alpha 1 keeps only this button hit-testable without focus.
            ex = WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
            if not self.backgrounded or _topmost(self.hwnd):
                ex |= WS_EX_TOPMOST
            hwnd = u32.CreateWindowExW(ex, self._cls, '', WS_POPUP, 0, 0, 1, 1,
                                       self.hwnd, None, None, None)
            if not hwnd:
                raise OSError('无法创建玩法点击区域')
            if not u32.SetLayeredWindowAttributes(hwnd, 0, 1, LWA_ALPHA):
                u32.DestroyWindow(hwnd)
                raise OSError('无法显示玩法点击区域')
            if action == 'open-book':
                # Win32 hit-tests the region before dispatch, so transparent corners
                # pass through even when the game belongs to another process.
                l, t, r, b = rect
                region = g32.CreateEllipticRgn(0, 0, r-l, b-t)
                if not region or not u32.SetWindowRgn(hwnd, region, False):
                    if region:
                        g32.DeleteObject(region)
                    u32.DestroyWindow(hwnd)
                    raise OSError('无法创建圆形手册入口')
                # On success Windows owns the region and releases it with hwnd.
            self._controls[hwnd] = action, rect
        self._position_controls()

    def _log(self, msg):
        line = time.strftime('%F %T') + ' ' + msg
        try:
            print(line, flush=True)
        except (OSError, ValueError):
            pass
        if self.log_path:
            try:
                with open(self.log_path, 'a', encoding='utf-8') as f:
                    f.write(line + '\n')
            except OSError:
                pass

    # ---- 画面 ----
    def _ensure_bitmap(self, w, h):
        bi = BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.bmiHeader.biWidth, bi.bmiHeader.biHeight = w, -h   # 负高度 = 自上而下
        bi.bmiHeader.biPlanes, bi.bmiHeader.biBitCount = 1, 32
        if self._memdc is None:
            self._memdc = g32.CreateCompatibleDC(None)
            if not self._memdc:raise OSError('CreateCompatibleDC 失败')
        if self._hbmp is None or self._bitmap_size!=(w,h):
            bits=ctypes.c_void_p()
            bitmap=g32.CreateDIBSection(self._memdc,ctypes.byref(bi),0,ctypes.byref(bits),None,0)
            if not bitmap:raise OSError('CreateDIBSection 失败')
            previous=g32.SelectObject(self._memdc,bitmap)
            if not previous or previous==ctypes.c_void_p(-1).value:
                g32.DeleteObject(bitmap)
                raise OSError('SelectObject 失败')
            if self._hbmp is not None:
                # Release after deselecting, as required by the GDI contract;
                # do not rely on the OS deferring deletion of a selected object.
                g32.DeleteObject(self._hbmp)
            else:self._stock_bitmap=previous
            self._hbmp,self._bits,self._bitmap_size=bitmap,bits,(w,h)

    def _upload(self, img):
        """把 RGBA 图按 ULW_ALPHA 要求 (预乘 alpha) 传到分层窗口。"""
        upload_started=time.perf_counter()
        w, h = img.size
        from layer_pixels import LayerPixels, InsetLayer, write_layer
        decorative = getattr(self, 'decorative_alpha', None) is not None
        # Telemetry is owned by the overlay worker, not this reusable window.
        metrics=getattr(sys.modules.get('overlay'),'METRICS',None)
        if metrics is None:metrics=getattr(sys.modules.get('__main__'),'METRICS',None)
        if (decorative and getattr(self, '_stream_glow', False) and isinstance(img, (LayerPixels, InsetLayer))
                and getattr(self, 'view_kind', None) is None):
            dest = _GlowSurface.acquire(self, (w,h))
            dest.writing = True
        else:
            if getattr(self, '_glow_surface', None):
                self._free_bitmap()
            Panel._ensure_bitmap(self, w, h)
            dest = self
        try:
            if metrics is not None:
                with metrics.span('pixels_premultiply'):write_layer(dest._bits,img,decorative)
            else:write_layer(dest._bits,img,decorative)
            self._commit_bitmap(w, h)
            # UpdateLayeredWindow has copied the complete image. Static card
            # surfaces are never patched in place (unlike playbook lights).
            # Keep the DC for the next upload, not its full-size source DIB.
            if (dest is self and not decorative and
                    getattr(self, 'view_kind', None) in ('inline', 'choice-ranks') and
                    w*h >= 131072):
                self._free_bitmap()
        finally:
            if dest is not self:
                dest.writing = False
                if not dest.users:
                    dest.close()
        self._playbook_samples = _playbook_samples(img) if getattr(self, 'view_kind', None) == 'playbook' else []
        if metrics is not None:metrics.record('window_upload',time.perf_counter()-upload_started)

    def update_playbook_lights(self, patches):
        """Refresh only the stars in the existing top banner's DIB, retaining its controls."""
        if (not self.visible or self.disabled or self.backgrounded or not self._hbmp or
                self.view_kind != 'playbook' or self.size != self._bitmap_size or
                foreground() != self.target_hwnd):
            return
        import numpy as np
        w, h = self.size
        buffer = (ctypes.c_uint8 * (w*h*4)).from_address(self._bits.value)
        pixels = np.frombuffer(buffer, dtype=np.uint8).reshape(h,w,4)
        for x, y, tile in patches:
            th, tw, _ = tile.shape
            pixels[y:y+th, x:x+tw] = tile
        self._commit_bitmap(w, h)

    def _commit_bitmap(self, w, h):
        source = getattr(self, '_glow_surface', None) or self
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, getattr(self, 'decorative_alpha', 255), AC_SRC_ALPHA)
        pt_dst = wt.POINT(self.pos[0], self.pos[1])
        sz = wt.SIZE(w, h)
        pt_src = wt.POINT(0, 0)
        hdc = u32.GetDC(None)
        try:
            ok = u32.UpdateLayeredWindow(self.hwnd, hdc, ctypes.byref(pt_dst), ctypes.byref(sz),
                                         source._memdc, ctypes.byref(pt_src), 0, ctypes.byref(blend), ULW_ALPHA)
        finally:
            u32.ReleaseDC(None, hdc)
        if not ok:
            raise OSError('UpdateLayeredWindow 失败')

    def place(self, w, h):
        """贴在三张卡右边的空档: 竖条窄面板, 不压卡、不压技能栏、不压小地图。

        1080p 下卡区右边到屏幕右缘有 ~460px 空档, 340 宽刚好塞进去;
        纵向从卡片上沿开始, 和卡片第一行对齐。
        """
        anchor=getattr(self,'inline_anchor',None)
        if anchor is not None and (getattr(self,'target_kind','game')=='game'
                                   or getattr(self,'view_kind',None) in ('draft','draft-bench','draft-right',
                                                                         *RANKED_BP_VIEWS)):
            rect=getattr(self,'target_rect',None)
            if rect:return rect[0]+anchor[0],rect[1]+anchor[1]
        from overlay_policy import panel_position
        return panel_position(self.mon, getattr(self, 'target_rect', None),
                              getattr(self, 'target_kind', 'game'), w, h,getattr(self,'view_kind',None))

    def follow_target(self, now=None):
        """Move the existing bitmap with its verified owner; never redraw or activate."""
        now=time.time() if now is None else now
        if getattr(self, 'backgrounded', False): return False
        bounds=_owner_bounds(getattr(self,'target_hwnd',None), getattr(self,'target_kind',None))
        if not bounds:return False
        previous = getattr(self, '_painted_bounds', None)
        if (previous and getattr(self,'view_kind',None)=='draft'
                and (bounds[2]-bounds[0],bounds[3]-bounds[1]) != (previous[2]-previous[0],previous[3]-previous[1])):
            # Never carry a larger rank bitmap or stale buttons across a DPI
            # change. The owner repaints against the new client on this tick.
            self.hide()
            return False
        if previous and (bounds[2]-bounds[0],bounds[3]-bounds[1]) == (previous[2]-previous[0],previous[3]-previous[1]):
            self._painted_bounds = bounds
        self.target_rect=bounds
        pos=self.place(*self.size)
        if pos==self.pos:return False
        self.pos=pos
        u32.SetWindowPos(self.hwnd,HWND_TOPMOST,pos[0],pos[1],0,0,SWP_NOSIZE|SWP_NOACTIVATE)
        if getattr(self, '_controls', None) and self.visible:
            self._cancel_press()
            self._position_controls()
        self.last_check=now+.5
        self.watch.reset()
        return True

    def show_decoration(self, image):
        """Upload a decorative frame without changing the player's foreground window."""
        if foreground() != self.target_hwnd:
            if self.backgrounded and self.pos == self.place(*image.size) and self.update_retained_image(image):
                return True
            return self.show_image(image, persistent=True) and self.visible
        if (self.visible and not self.backgrounded and self.game == self.target_hwnd
                and self.size == image.size and not self._controls):
            self.pos = self.place(*image.size)
            self._upload(image)
            return (_topmost(self.hwnd) and self._above_game()) or self._present_foreground()
        return self.show_image(image, persistent=True) and self.visible

    def _present_foreground(self):
        # Keep the bitmap pending until Win32 actually promotes the layered window.
        if self.over_game and self.game and not self._focus_matches_game(foreground()):
            return False
        if (not u32.SetWindowPos(self.hwnd, HWND_TOPMOST, *self.pos, *self.size,
                                SWP_NOACTIVATE | SWP_NOOWNERZORDER | SWP_SHOWWINDOW)
                or not _topmost(self.hwnd) or not u32.IsWindowVisible(self.hwnd)):
            return False
        return self._above_game()

    def keep_above(self, other):
        """Restore the small numerator above its backing text after a HUD refresh."""
        if not other or (self.over_game and foreground() != self.target_hwnd and not self._focus_matches_game(foreground())):
            return
        window = u32.GetWindow(self.hwnd, 3)  # GW_HWNDPREV
        seen = set()
        while window and window not in seen and _topmost(window):
            if window == other:
                self._present_foreground()
                return
            seen.add(window)
            window = u32.GetWindow(window, 3)

    def _above_game(self):
        if self.game and _topmost(self.game):
            window = u32.GetWindow(self.hwnd, GW_HWNDNEXT)
            seen = set()
            while window and window not in seen and _topmost(window):
                if window == self.game:
                    return True
                seen.add(window)
                window = u32.GetWindow(window, GW_HWNDNEXT)
            return False
        return True

    def show_image(self, img, persistent=False, *, hotspots=None):
        if self.disabled:
            return False
        fg_before = foreground()
        previous_owner = self._painted_owner
        self.game = (getattr(self, 'target_hwnd', None) or find_game()[0]) if self.over_game else None
        self.backgrounded = False
        self._painted_owner = (self.game, _window_pid(self.game)) if self.game else None
        # Only live in-game buttons mirror the game. Lobby controls keep
        # ordinary Windows dispatch and never read or restore game samples.
        self.preserve_game_cursor = bool(self.over_game and hotspots
                                         and getattr(self, 'target_kind', None) == 'game')
        if (not self.preserve_game_cursor or self.game != fg_before
                or (self._game_cursor and self._game_cursor[0] != self._painted_owner)):
            self._game_cursor = None
        self._painted_bounds = getattr(self, 'target_rect', None) or window_bounds(self.game)
        passive = bool(self.over_game and self.game and not self._focus_matches_game(fg_before))
        if passive and not self._passive_game_visible():
            self.hide()
            return False
        old_pos = self.pos
        self.size = img.size
        self.pos = self.place(*img.size)
        # A tooltip or hover redraw must not tear down a live button or cancel its click.
        stable_buttons = (bool(hotspots) and self.visible and not passive
                          and previous_owner == self._painted_owner and old_pos == self.pos and self._controls
                          and dict(self._controls.values()) == hotspots)
        # Read before retiring the old buttons. During the gap Windows can
        # hit the game while still reporting the arrow from the old control.
        sampled_before_hide = (self.preserve_game_cursor and self.visible and not passive
                               and bool(self._controls) and not stable_buttons
                               and previous_owner == self._painted_owner)
        if sampled_before_hide:
            self._update_game_cursor()
        elif (self.preserve_game_cursor and not passive and not stable_buttons
              and self._game_cursor is None):
            # On first show the transparent bitmap can already be the hit by
            # the time it is promoted. Observe the game before painting too.
            self._update_game_cursor(sample_only=True)
        if self._controls and not stable_buttons:
            self._hide_controls()
        self._upload(img)
        self.hidden_by_focus = bool(self.over_game and self.game and not self._focus_matches_game(foreground()))
        if self.hidden_by_focus:
            # Focus can change while a bitmap is painted. Revalidate immediately
            # before showing it behind the user's active application.
            self.visible = True
            if not self._passive_game_visible():
                self.hide()
                return False
            if (not self._retain_background(self.game)
                    or not u32.SetWindowPos(self.hwnd, None, 0, 0, 0, 0,
                                           LAYER_FLAGS | SWP_NOZORDER | SWP_SHOWWINDOW)):
                if persistent and getattr(self, 'view_kind', None) in RANKED_BP_PERSISTENT_VIEWS:
                    # UIPI can reject non-elevated Z-ordering against an elevated client while unfocused.
                    # Keep the persistent panel pending so focus return immediately promotes it via HWND_TOPMOST.
                    u32.ShowWindow(self.hwnd, 0)
                    self.visible = False
                    self.backgrounded = False
                    self.hidden_by_focus = True
                    self.persistent = True
                    self._fg = fg_before
                    self.desired = True
                    now = time.time()
                    self.shown_at, self.last_top = now, now
                    self.last_check = now + 0.8
                    self.watch.reset()
                    return True
                self.hide()
                return False
            self.hidden_by_focus = False
        elif not self._present_foreground():
            u32.ShowWindow(self.hwnd, 0)
            self.hide()
            return False
        now = time.time()
        self.visible, self.persistent, self._fg = not self.hidden_by_focus, persistent, fg_before
        if self.preserve_game_cursor and not sampled_before_hide:
            self._update_game_cursor()  # also when a visible passive panel becomes interactive
        if self._controls or hotspots:
            try:
                self._set_controls(hotspots)
            except OSError as err:
                self._set_controls(None)
                self._log(f'玩法按钮创建失败：{err}')
        self.desired = True
        self.shown_at, self.last_top = now, now
        self.last_check = now + 0.8
        self.watch.reset()
        if self.over_game and foreground() != fg_before:
            # 用户在绘制过程中切走，仅记录焦点变化。
            self._log('显示面板时前台已经不是游戏了 (用户自己切走了), 等在回到游戏时再贴上去')
        return True

    def _passive_game_visible(self):
        view_kind = getattr(self, 'view_kind', None)
        if (getattr(self,'target_kind',None) == 'client' and
                view_kind in ('draft','draft-bench','draft-right','strategy', *RANKED_BP_PERSISTENT_VIEWS) and self._painted_owner):
            target = (self.game, self._painted_bounds, 'client')
            if passive_draft_target(target, self._painted_owner[1]) != target:
                return False
            if view_kind in RANKED_BP_PERSISTENT_VIEWS and _client_fully_covered(self.game, self._painted_bounds):
                return False
            return True
        if getattr(self, 'target_kind', None) != 'game' or not self._painted_owner:
            return False
        return bool(passive_choice_target((self.game, self._painted_bounds, 'game'), self._painted_owner[1]))

    def _check_visible(self, now):
        """盖在游戏上时每秒看一眼: 面板真的画出来了吗。连续两次看不到就停用, 不反复弹。"""
        # Team ranks are sparse lettering over the five animated client portraits.
        # Sampling this rectangle would score the portraits and restart every overlay.
        # Keep owner, focus, bounds and z-order checks in tick for all layouts.
        view_kind = getattr(self, 'view_kind', None) or ''
        if (view_kind == 'draft'
                and getattr(self, 'draft_rail_slot', None) == 'ranks'):
            return
        if (view_kind in ('status', 'draft-bench', 'draft-right', 'inline', 'choice-ranks', 'loading-reading')
                or str(view_kind).startswith('ranked-')
                or not self.over_game
                or self.disabled or now < self.last_check or not HEAVY_WORK.allow()):
            return
        self.last_check = now + 1.0
        is_playbook = getattr(self, 'view_kind', None) == 'playbook'
        if is_playbook and not self._playbook_samples:
            return
        try:
            if self._sct is None:
                import mss
                self._sct = mss.mss()
            x, y = self.pos
            w, h = self.size
            sh = self._sct.grab({'left': x, 'top': y, 'width': w, 'height': h})
            if is_playbook:
                ratio = _playbook_visible_ratio(sh.raw, self._playbook_samples)
            else:
                im = _visibility_sample(sh)
                ratio = bg_ratio(list(im.getdata()), BG)
        except Exception as e:
            self._log(f'自检失败 (不影响显示): {e}')
            return
        if getattr(self, '_logged_at', None) != self.shown_at:
            self._logged_at = self.shown_at
            self._log(f'面板显示自检，底色匹配率 {ratio:.2f}')
        if self.watch.feed(ratio) == 'lost':
            view = getattr(self, 'view_kind', None)
            slot = getattr(self, 'draft_rail_slot', None) if view == 'draft' else None
            self._log(f'面板画面上看不到 (底色占比 {ratio:.2f}), 停用叠加层 视图={view} 布局={slot}')
            self.hide()
            self.disabled = True

    def _retain_background(self, game):
        """Keep the uploaded bitmap immediately above its own normal-window group."""
        self._game_cursor = None
        if not self.visible:
            return False
        if (getattr(self, 'target_hwnd', None) != game or not u32.IsWindow(game) or
                not self._painted_owner or not self._painted_owner[1] or
                (game, _window_pid(game)) != self._painted_owner):
            self.hide()
            return False
        if not u32.IsWindowVisible(game) or u32.IsIconic(game):
            return False
        if not self._painted_bounds or _owner_bounds(game, getattr(self,'target_kind',None)) != self._painted_bounds:
            self.hide()
            return False
        if _is_cloaked(game) is not False:
            return False
        if (getattr(self, 'target_kind', None) == 'client'
                and getattr(self, 'view_kind', None) in RANKED_BP_PERSISTENT_VIEWS
                and _client_fully_covered(game, self._painted_bounds)):
            return False
        owner_on_top = _topmost(game)
        if owner_on_top and getattr(self,'target_kind',None) != 'client':
            x, y = self.pos
            w, h = self.size
            if not _foreground_elsewhere(self._painted_bounds, (x, y, x+w, y+h)):
                return False
        entering = not self.backgrounded
        if entering:
            self._hide_controls()
            self.backgrounded = True
            self.hotkey_pending = self.navigation_pending = 0
            self.ranked_matchup_hotkeys_pending = []
        demoted = not owner_on_top and _topmost(self.hwnd)
        if demoted and not u32.SetWindowPos(self.hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, LAYER_FLAGS | SWP_HIDEWINDOW):
            self.backgrounded = False
            return False

        # Other retained panels may sit between this one and the game. Leave a settled
        # stack alone rather than moving each panel ahead of its sibling on every tick.
        siblings = {p.hwnd for p in _panels if p.visible and p.backgrounded and p.game == game}
        neighbors = {h for p in _panels if p.game == game for h in p._controls}
        first = candidate = u32.GetWindow(game, GW_HWNDPREV)
        for _ in range(len(siblings) + len(neighbors) + 1):
            if candidate == self.hwnd:
                if demoted:
                    if not u32.SetWindowPos(self.hwnd, None, 0, 0, 0, 0, LAYER_FLAGS | SWP_NOZORDER | SWP_SHOWWINDOW):
                        self.backgrounded = False
                        return False
                if entering and self._controls and self._background_draft_controls():
                    self._position_controls()
                return True
            if candidate not in siblings and candidate not in neighbors:
                break
            candidate = u32.GetWindow(candidate, GW_HWNDPREV)
        # Stay immediately above the owner, below unrelated covering windows.
        if owner_on_top:
            after = first or HWND_TOPMOST
        else:
            after = first if first and not _topmost(first) else None
        if not u32.SetWindowPos(self.hwnd, after, 0, 0, 0, 0, LAYER_FLAGS | (SWP_SHOWWINDOW if demoted else 0)):
            self.backgrounded = False
            return False
        settled = bool(_topmost(self.hwnd)) == owner_on_top
        if not settled:
            self.backgrounded = False
            return False
        if self._controls and self._background_draft_controls():
            self._position_controls()
        return True

    def update_retained_image(self, image):
        """Swap pixels in the existing passive window without raising it or enabling its controls."""
        if (not self.backgrounded or not self.desired or image.size != self.size or
                foreground() == self.game or not self._retain_background(self.game)):
            return False
        self._upload(image)
        return True

    def tick(self, allow_background=False):
        msg = MSG()
        while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))
        if not self.desired or self.disabled:
            return
        now = time.time()
        if self.over_game:
            game = self.game or find_game()[0]
            fg = foreground()
            # 只要没选完就一直挂着: 别人挡在前面时先收起来 (不让面板压着别人的窗口), 回到游戏立刻贴回去
            if game and (not self._focus_matches_game(fg) or u32.IsIconic(game)):
                if self.preserve_game_cursor and self._painted_owner:
                    self._share_cursor(self._painted_owner, None)
                else:
                    self._game_cursor = None
                if allow_background and self._retain_background(game):
                    return
                if self.visible:
                    self._hide_controls()
                    if allow_background and _topmost(self.hwnd):
                        u32.SetWindowPos(self.hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, LAYER_FLAGS | SWP_HIDEWINDOW)
                    u32.ShowWindow(self.hwnd, 0)
                    self.visible, self.hidden_by_focus = False, True
                self.backgrounded = False
                return
            if self.backgrounded or (self.hidden_by_focus and not self.visible):
                if self.backgrounded and _owner_bounds(game, getattr(self,'target_kind',None)) != self._painted_bounds:
                    self.hide()
                    return
                if self.preserve_game_cursor:
                    self._update_game_cursor(sample_only=True)
                if not self._present_foreground():
                    self._game_cursor = None
                    return  # Keep the painted bitmap pending until the next tick.
                self.backgrounded = False
                self.visible, self.hidden_by_focus = True, False
                if self.preserve_game_cursor:
                    self._update_game_cursor()
                self._position_controls()
                self.last_check = now + 0.5
                self.watch.reset()
                self._log('回到游戏, 面板重新贴上')
        if self.preserve_game_cursor:
            self._update_game_cursor()
        self.follow_target(now)
        if not self.desired:
            return
        if now - self.last_top >= KEEP_TOP_S:
            self.last_top = now
            # A settled badge, loading row, or ranked overlay does not need to be promoted
            # above its siblings again every half second.
            vk = getattr(self, 'view_kind', None) or ''
            is_settled_kind = (
                vk == 'loading-reading'
                or vk.startswith('ranked-')
                or vk in ('status', 'draft-bench', 'draft-right', 'inline', 'choice-ranks')
            )
            settled = (is_settled_kind
                       and self.visible and u32.IsWindowVisible(self.hwnd)
                       and _topmost(self.hwnd) and self._above_game())
            if not settled and not self._present_foreground():
                self._game_cursor = None
                u32.ShowWindow(self.hwnd, 0)
                self._hide_controls()
                self.visible, self.hidden_by_focus = False, True
                return
        self._check_visible(now)
        if MAX_SHOW_S and now - self.shown_at > MAX_SHOW_S:
            self.hide()

    def hide(self):
        self.preserve_game_cursor = False
        self._game_cursor = None
        self._cursor_copy_retry = None
        self._hide_controls()
        if self.visible:
            u32.ShowWindow(self.hwnd, 0)
        self.visible = False
        self.desired = False
        self.hidden_by_focus = False
        self.backgrounded = False
        # An explicitly dismissed panel is always repainted on its next show.
        # Focus/background transitions keep desired=True and retain their DIB.
        if (getattr(self, '_glow_surface', None)
                or (getattr(self,'_hbmp',None) and self._bitmap_size[0]*self._bitmap_size[1] >= 131072)):
            self._free_bitmap()
        if getattr(self,'_sct',None) is not None:
            self._sct.close()
            self._sct=None

    def _free_bitmap(self):
        if getattr(self, '_glow_surface', None):
            self._glow_surface.release()
            self._glow_surface = None
        if self._hbmp:
            if self._stock_bitmap and self._memdc:g32.SelectObject(self._memdc,self._stock_bitmap)
            g32.DeleteObject(self._hbmp)
        self._hbmp=self._bits=self._stock_bitmap=self._bitmap_size=None

    def close(self):
        if self.hwnd and _manual_hold.receiver == self.hwnd:
            _manual_hold.close()
        self.hide()
        for hwnd in list(self._controls):
            del self._controls[hwnd]
            u32.DestroyWindow(hwnd)
        if self.hwnd:
            u32.DestroyWindow(self.hwnd)
            self.hwnd = None
        self._free_bitmap()
        if self._memdc:
            g32.DeleteDC(self._memdc)
        self._memdc = None
        if self in _panels:_panels.remove(self)
        _release_button_copy()


def pump(seconds):
    """没有面板可见时也要转消息循环 (窗口过程需要)。"""
    end = time.time() + seconds
    msg = MSG()
    while time.time() < end:
        while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))
        time.sleep(0.03)
