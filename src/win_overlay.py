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
import time
from perf_runtime import HEAVY_WORK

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
_sig(u32.SetForegroundWindow, wt.BOOL, wt.HWND)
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
_sig(u32.SetCursor, wt.HANDLE, wt.HANDLE)
_sig(u32.LoadCursorW, wt.HANDLE, wt.HINSTANCE, ctypes.c_void_p)
SYSTEM_ARROW = u32.LoadCursorW(None, 32512)  # shared IDC_ARROW, compare only
_sig(u32.IsWindowVisible, wt.BOOL, wt.HWND)
_sig(u32.IsWindow, wt.BOOL, wt.HWND)
_sig(u32.GetWindow, wt.HWND, wt.HWND, wt.UINT)
_sig(u32.GetWindowLongW, wt.LONG, wt.HWND, ctypes.c_int)
_dwm_cloaked = ctypes.windll.dwmapi.DwmGetWindowAttribute
_sig(_dwm_cloaked, wt.LONG, wt.HWND, wt.DWORD, wt.LPVOID, wt.DWORD)
_sig(u32.FindWindowExW,wt.HWND,wt.HWND,wt.HWND,wt.LPCWSTR,wt.LPCWSTR)

PANEL_TITLE='海斗小抄 · 对局浮层'
GLOW_TITLE='海斗小抄 · 推荐亮边'
TAIL_TITLE='海斗小抄 · 推荐余光'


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
_sig(u32.SwitchToThisWindow, None, wt.HWND, wt.BOOL)
_sig(u32.GetWindowThreadProcessId, wt.DWORD, wt.HWND, ctypes.POINTER(wt.DWORD))
_sig(g32.CreateCompatibleDC, wt.HDC, wt.HDC)
_sig(g32.CreateDIBSection, wt.HBITMAP, wt.HDC, ctypes.POINTER(BITMAPINFO), ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD)
_sig(g32.SelectObject, wt.HGDIOBJ, wt.HDC, wt.HGDIOBJ)
_sig(g32.DeleteObject, wt.BOOL, wt.HGDIOBJ)
_sig(g32.DeleteDC, wt.BOOL, wt.HDC)

_ENUM = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
_sig(u32.EnumWindows, wt.BOOL, _ENUM, wt.LPARAM)

_k32 = ctypes.WinDLL('kernel32', use_last_error=True)
_sig(_k32.OpenProcess, wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
_sig(_k32.CloseHandle, wt.BOOL, wt.HANDLE)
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
    if (hwnd and u32.GetClientRect(hwnd, ctypes.byref(rect)) and rect.right >= 500 and rect.bottom >= 300
            and u32.ClientToScreen(hwnd, ctypes.byref(origin))):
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
    if rect.right-rect.left < 500 or rect.bottom-rect.top < 300:
        return None
    cls = ctypes.create_unicode_buffer(128)
    u32.GetClassNameW(hwnd, cls, 128)
    if cls.value == 'RiotWindowClass':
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

    def _update_game_cursor(self, control=None):
        """Sample only over the game. Restore only for our own foreground game buttons."""
        owner = self._painted_owner
        if (not self.visible or self.disabled or self.backgrounded or self.hidden_by_focus
                or not self.over_game or getattr(self, 'target_kind', None) != 'game'
                or not owner or not owner[1] or owner[0] != self.game
                or getattr(self, 'target_hwnd', None) != self.game or foreground() != self.game
                or u32.IsIconic(self.game) or _window_pid(self.game) != owner[1]):
            self._game_cursor = None
            return False
        info = CURSORINFO()
        info.cbSize = ctypes.sizeof(info)
        if not u32.GetCursorInfo(ctypes.byref(info)):
            self._game_cursor = None
            return True
        hit = u32.WindowFromPoint(info.ptScreenPos)
        if foreground() != self.game:
            self._game_cursor = None
            return False
        if info.flags != CURSOR_SHOWING or not info.hCursor:
            # A game drawing its own pointer keeps the OS cursor hidden. Only
            # learn this directly over the game, never from a suppressed input.
            if info.flags == 0 and hit == self.game:
                self._game_cursor = (owner, None)
            elif (info.flags != 0 or hit not in self._controls
                  or self._game_cursor != (owner, None)):
                self._game_cursor = None
            return True
        sample = self._game_cursor
        if hit == self.game:
            # A newly exposed game window may still report the previous
            # thread's arrow. Don't replace this game's last good sample.
            if info.hCursor != SYSTEM_ARROW or not sample or sample[0] != owner:
                self._game_cursor = (owner, info.hCursor)
        elif hit not in self._controls:
            # The passive artwork has no button of its own. Keep the sample
            # across a redraw or transfer between panels of the same game.
            peer = next((p for p in _panels if (hit == p.hwnd or hit in p._controls)
                         and p.visible and p.preserve_game_cursor and not p.backgrounded
                         and not p.hidden_by_focus and not p.disabled
                         and p._painted_owner == owner), None)
            if peer is None:
                self._game_cursor = None
            elif peer._game_cursor and peer._game_cursor[0] == owner:
                self._game_cursor = peer._game_cursor
        elif sample and sample[0] == owner:
            # A stationary pointer may get reset without a new WM_SETCURSOR.
            # Repair only the system arrow on our own live game hit window.
            reset = control is None and info.hCursor == SYSTEM_ARROW and sample[1] != info.hCursor
            if control == hit or reset:
                u32.SetCursor(sample[1])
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
        print(line, flush=True)
        if self.log_path:
            try:
                with open(self.log_path, 'a', encoding='utf-8') as f:
                    f.write(line + '\n')
            except OSError:
                pass

    # ---- 画面 ----
    def _upload(self, img):
        """把 RGBA 图按 ULW_ALPHA 要求 (预乘 alpha) 传到分层窗口。"""
        upload_started=time.perf_counter()
        w, h = img.size
        from layer_pixels import LayerPixels, premultiplied_bgra
        def pixels():
            if isinstance(img, LayerPixels):
                return img.bgra
            if getattr(self, 'decorative_alpha', None) is not None:
                # One native conversion for the frequently updated alpha layer.
                rgba = img if img.mode == 'RGBA' else img.convert('RGBA')
                return rgba.convert('RGBa').tobytes('raw', 'BGRa')
            return premultiplied_bgra(img)
        # Telemetry is owned by the overlay worker, not this reusable window.
        import sys
        metrics=getattr(sys.modules.get('overlay'),'METRICS',None)
        if metrics is None:metrics=getattr(sys.modules.get('__main__'),'METRICS',None)
        if metrics is not None:
            with metrics.span('pixels_premultiply'):data=pixels()
        else:data=pixels()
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
        ctypes.memmove(self._bits,data,len(data))
        self._commit_bitmap(w, h)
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
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, getattr(self, 'decorative_alpha', 255), AC_SRC_ALPHA)
        pt_dst = wt.POINT(self.pos[0], self.pos[1])
        sz = wt.SIZE(w, h)
        pt_src = wt.POINT(0, 0)
        hdc = u32.GetDC(None)
        try:
            ok = u32.UpdateLayeredWindow(self.hwnd, hdc, ctypes.byref(pt_dst), ctypes.byref(sz),
                                         self._memdc, ctypes.byref(pt_src), 0, ctypes.byref(blend), ULW_ALPHA)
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
        # Make this a window policy, including decorative panels with a real
        # button. Passive pixels and League's out-of-game client stay untouched.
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
            # 我们从不抢焦点 (没有 SetForegroundWindow), 所以这里变的是用户自己切走了; 不拦, 只记一笔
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

    def _restore(self, fg_before):
        if self.game:
            u32.ShowWindow(self.game, 9)
            u32.SwitchToThisWindow(self.game, True)
            u32.SetForegroundWindow(self.game)
        elif fg_before:
            u32.SetForegroundWindow(fg_before)
        self.hide()
        self.disabled = True

    def _check_visible(self, now):
        """盖在游戏上时每秒看一眼: 面板真的画出来了吗。连续两次看不到就停用, 不反复弹。"""
        # Draft bench readings are transparent lettering over the native portraits.
        # They deliberately have no solid panel background to sample.
        view_kind = getattr(self, 'view_kind', None) or ''
        if (view_kind in ('status', 'draft-bench', 'draft-right', 'inline', 'choice-ranks',
                          'loading-reading')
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
                from PIL import Image
                im = Image.frombytes('RGB', sh.size, sh.bgra, 'raw', 'BGRX').resize((48, 32))
                ratio = bg_ratio(list(im.getdata()), BG)
        except Exception as e:
            self._log(f'自检失败 (不影响显示): {e}')
            return
        if getattr(self, '_logged_at', None) != self.shown_at:
            self._logged_at = self.shown_at
            self._log(f'面板显示自检，底色匹配率 {ratio:.2f}')
        if self.watch.feed(ratio) == 'lost':
            self._log(f'面板画面上看不到 (底色占比 {ratio:.2f}), 停用叠加层')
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
                if not self._present_foreground():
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
        if now - self.last_top >= KEEP_TOP_S:
            self.last_top = now
            # Static loading rows and settled ranked/decorative overlays are siblings.
            # Do not continually call SetWindowPos when already visible, TOPMOST, and above the game.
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
        self._hide_controls()
        if self.visible:
            u32.ShowWindow(self.hwnd, 0)
        self.visible = False
        self.desired = False
        self.hidden_by_focus = False
        self.backgrounded = False

    def close(self):
        self.hide()
        for hwnd in list(self._controls):
            del self._controls[hwnd]
            u32.DestroyWindow(hwnd)
        if self.hwnd:
            u32.DestroyWindow(self.hwnd)
            self.hwnd = None
        if self._hbmp:
            if self._stock_bitmap and self._memdc:g32.SelectObject(self._memdc,self._stock_bitmap)
            g32.DeleteObject(self._hbmp)
        if self._memdc:
            g32.DeleteDC(self._memdc)
        self._hbmp = self._memdc = None
        self._bits=self._stock_bitmap=self._bitmap_size=None
        if self._sct is not None:
            self._sct.close();self._sct=None
        if self in _panels:_panels.remove(self)


def pump(seconds):
    """没有面板可见时也要转消息循环 (窗口过程需要)。"""
    end = time.time() + seconds
    msg = MSG()
    while time.time() < end:
        while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))
        time.sleep(0.03)
