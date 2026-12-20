"""Windows-native first-run OCR dialog. No terminal or bundled UI runtime."""
import ctypes
import ctypes.wintypes as wt
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from ocr_setup import probe_ocr, install_windows_ocr, installation_result

INSTALL, CHECK, SETTINGS, CANCEL = 100, 101, 102, 2
WM_USER = 0x400
TDN_CREATED, TDN_BUTTON_CLICKED, TDN_TIMER = 0, 2, 4
TD_CALLBACK = ctypes.WINFUNCTYPE(ctypes.c_long, wt.HWND, wt.UINT, wt.WPARAM,
                                wt.LPARAM, ctypes.c_ssize_t)


class TaskButton(ctypes.Structure):
    _pack_ = 1  # Windows SDK CommCtrl.h wraps Task Dialog declarations in pshpack1.h.
    _fields_ = [('id', ctypes.c_int), ('text', wt.LPCWSTR)]


class TaskConfig(ctypes.Structure):
    _pack_ = 1
    _fields_ = [('cbSize', wt.UINT), ('owner', wt.HWND), ('instance', wt.HINSTANCE),
                ('flags', wt.UINT), ('commonButtons', wt.UINT), ('title', wt.LPCWSTR),
                ('icon', wt.LPCWSTR), ('instruction', wt.LPCWSTR), ('content', wt.LPCWSTR),
                ('buttonCount', wt.UINT), ('buttons', ctypes.POINTER(TaskButton)),
                ('defaultButton', ctypes.c_int), ('radioCount', wt.UINT),
                ('radios', ctypes.POINTER(TaskButton)), ('defaultRadio', ctypes.c_int),
                ('verification', wt.LPCWSTR), ('expanded', wt.LPCWSTR),
                ('expandedControl', wt.LPCWSTR), ('collapsedControl', wt.LPCWSTR),
                ('footerIcon', wt.LPCWSTR), ('footer', wt.LPCWSTR),
                ('callback', TD_CALLBACK), ('data', ctypes.c_ssize_t), ('width', wt.UINT)]


class ActCtx(ctypes.Structure):
    _fields_ = [('size', wt.ULONG), ('flags', wt.DWORD), ('source', wt.LPCWSTR),
                ('architecture', wt.USHORT), ('lang', wt.USHORT), ('directory', wt.LPCWSTR),
                ('resource', wt.LPCWSTR), ('application', wt.LPCWSTR), ('module', wt.HMODULE)]


@contextmanager
def common_controls():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateActCtxW.argtypes = [ctypes.POINTER(ActCtx)]
    kernel.CreateActCtxW.restype = wt.HANDLE
    kernel.ActivateActCtx.argtypes = [wt.HANDLE, ctypes.POINTER(ctypes.c_size_t)]
    kernel.ActivateActCtx.restype = wt.BOOL
    kernel.DeactivateActCtx.argtypes = [wt.DWORD, ctypes.c_size_t]
    kernel.ReleaseActCtx.argtypes = [wt.HANDLE]
    config = ActCtx()
    config.size = ctypes.sizeof(config)
    config.source = str(Path(__file__).with_name('ocr_setup.manifest'))
    handle = kernel.CreateActCtxW(ctypes.byref(config))
    if not handle or handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    cookie = ctypes.c_size_t()
    activated = False
    try:
        activated = bool(kernel.ActivateActCtx(handle, ctypes.byref(cookie)))
        if not activated:
            raise ctypes.WinError(ctypes.get_last_error())
        yield
    finally:
        if activated:
            kernel.DeactivateActCtx(0, cookie)
        kernel.ReleaseActCtx(handle)


SCREENS = {
    'missing': ('启用中文识别',
        '助手需要 Windows 的简体中文文字识别功能。\n\n点击“安装并继续”后，Windows 会请求管理员确认并联网下载。完成后将自动继续启动。'),
    'error': ('暂时无法检查中文识别',
        '系统没有返回可用的检测结果。可以重新检测，或打开 Windows 语言设置查看简体中文组件。'),
    'cancelled': ('安装尚未开始',
        '你取消了 Windows 的管理员确认。点击“安装并继续”可以重试，也可以退出助手，稍后再安装。'),
    'denied': ('Windows 未允许安装',
        '安装中文识别组件需要管理员确认。可以重试，或打开 Windows 语言设置完成安装。'),
    'download': ('Windows 下载未完成',
        '请确认网络可用，再点击“安装并继续”重试。也可以打开 Windows 语言设置安装简体中文文字识别。'),
    'policy': ('Windows 更新来源受到限制',
        '系统策略阻止了组件下载。可以打开 Windows 语言设置查看；单位管理的电脑可能需要联系管理员。'),
    'restart': ('Windows 需要重启后完成安装',
        '助手不会自动重启电脑。请保存工作并自行重启，之后重新打开助手即可自动检查。'),
    'failed': ('中文识别尚未就绪',
        'Windows 未能完成组件安装。可以重试，或打开 Windows 语言设置检查简体中文文字识别。'),
}


def _task_dialog(instruction, content, buttons, *, progress=None, observe=None):
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user.SendMessageW.restype = ctypes.c_ssize_t
    finished = [False]

    @TD_CALLBACK
    def callback(hwnd, message, wparam, lparam, data):
        try:
            if message == TDN_CREATED and progress:
                user.SendMessageW(hwnd, WM_USER+107, 1, 30)
                user.SendMessageW(hwnd, WM_USER+111, CANCEL, 0)
            if message == TDN_TIMER:
                if observe:
                    observe(hwnd, int(wparam))
                if progress and progress.done():
                    finished[0] = True
                    user.SendMessageW(hwnd, WM_USER+111, CANCEL, 1)
                    user.SendMessageW(hwnd, WM_USER+102, CANCEL, 0)
            if message == TDN_BUTTON_CLICKED and progress and not finished[0]:
                return 1  # Windows servicing is not terminated mid-install.
        except Exception:
            # A failing optional preview observer cannot escape a native callback.
            if progress and progress.done():
                finished[0] = True
                user.SendMessageW(hwnd, WM_USER+111, CANCEL, 1)
                user.SendMessageW(hwnd, WM_USER+102, CANCEL, 0)
        return 0

    array = (TaskButton * len(buttons))(*(TaskButton(i, text) for i, text in buttons))
    config = TaskConfig()
    config.cbSize = ctypes.sizeof(config)
    config.flags = 0x0008 | 0x0010 | 0x0800 | 0x8000
    if observe:
        config.flags |= 0x00010000  # Visual verification must not force foreground.
    if progress:
        config.flags |= 0x0400
    config.commonButtons = 0x0008  # Localized Cancel button, Escape and close.
    config.title = '海克斯大乱斗助手'
    config.instruction, config.content = instruction, content
    config.buttons = array
    config.buttonCount = len(buttons)
    config.defaultButton = buttons[0][0] if buttons else CANCEL
    config.footer = ('安装由 Windows 处理；助手不会自动重启电脑。' if progress
                     else '使用 Windows 自带的识别功能，无需另外下载识别软件。')
    config.callback = callback
    config.width = 310
    pressed = ctypes.c_int()
    with common_controls():
        controls = ctypes.WinDLL('comctl32', use_last_error=True)
        controls.TaskDialogIndirect.argtypes = [ctypes.POINTER(TaskConfig), ctypes.POINTER(ctypes.c_int),
                                               ctypes.c_void_p, ctypes.c_void_p]
        controls.TaskDialogIndirect.restype = ctypes.c_long
        hr = controls.TaskDialogIndirect(ctypes.byref(config), ctypes.byref(pressed), None, None)
        if hr < 0:
            raise OSError(f'Task dialog failed: {hr & 0xffffffff:08X}')
    return pressed.value


def open_language_settings():
    shell = ctypes.WinDLL('shell32', use_last_error=True)
    shell.ShellExecuteW.argtypes = [wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, ctypes.c_int]
    shell.ShellExecuteW.restype = ctypes.c_ssize_t
    return shell.ShellExecuteW(None, 'open', 'ms-settings:regionlanguage', None, None, 1) > 32


def perform_install(check=probe_ocr, install=install_windows_ocr):
    before = check()
    if before.ready:
        return 'ready', before
    if before.state != 'missing':
        return 'error', before
    code = install()
    after = check()
    return installation_result(code, after), after


def show_setup(initial, *, check=probe_ocr, install=install_windows_ocr, dialog=_task_dialog,
               settings=open_language_settings):
    status, result = initial.state, initial
    if result.ready:
        return True
    try:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix='windows-ocr') as worker:
            while not result.ready:
                instruction, content = SCREENS.get(status, SCREENS['error'])
                buttons = []
                if status not in ('error', 'restart', 'policy'):
                    buttons.append((INSTALL, '安装并继续\n由 Windows 下载所需组件'))
                buttons.extend([(CHECK, '重新检测'), (SETTINGS, '打开 Windows 语言设置')])
                action = dialog(instruction, content, buttons)
                if action == CANCEL:
                    return False
                if action == SETTINGS:
                    if not settings():
                        status = 'error'
                    # Return to the assistant and choose Recheck after Settings.
                    continue
                if action not in (INSTALL, CHECK):
                    return False
                if action == INSTALL:
                    if not any(i == INSTALL for i, text in buttons):
                        return False
                    future = worker.submit(perform_install, check, install)
                    dialog('Windows 正在安装中文识别',
                           'Windows 可能会请求管理员确认，并联网下载所需组件。\n\n'
                           '这可能需要几分钟。你可以最小化此窗口，完成后助手会自动继续。', [], progress=future)
                    status, result = future.result()
                else:
                    future = worker.submit(check)
                    dialog('正在检查中文识别', '正在确认 Windows 中文识别是否可用，请稍候。', [], progress=future)
                    result = future.result()
                    status = result.state
            return True
    except (OSError, RuntimeError, ValueError):
        ctypes.windll.user32.MessageBoxW(None,
            '暂时无法完成中文识别检查。请稍后重新打开助手，或在 Windows 语言设置中检查简体中文组件。',
            '海克斯大乱斗助手', 0x10)
        return False
