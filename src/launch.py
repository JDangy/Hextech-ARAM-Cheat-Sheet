"""Start the assistant in the background, checking Windows OCR inside the app."""
import os
import ctypes
import ctypes.wintypes as wt
from pathlib import Path
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DETACHED_PROCESS = 0x00000008
CREATE_NO_WINDOW = 0x08000000
from runtime_paths import OUT
LOCK = str(OUT/'assistant.pid')


def pythonw():
    path = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')
    return path if os.path.exists(path) else sys.executable


def _process_identity(pid):
    """Read-only check on a single handle, even if the PID is recycled mid-query."""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    kernel.GetProcessTimes.argtypes = [wt.HANDLE] + [ctypes.POINTER(wt.FILETIME)] * 4
    kernel.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        if ctypes.get_last_error() == 87:  # ERROR_INVALID_PARAMETER: no such PID
            return None
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        code = wt.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        if code.value != 259:
            return None
        times = [wt.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            raise ctypes.WinError(ctypes.get_last_error())
        path = ctypes.create_unicode_buffer(32768)
        size = wt.DWORD(len(path))
        if not kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        return Path(path.value), (ticks - 116444736000000000) * 100
    finally:
        kernel.CloseHandle(handle)


def _snapshot_image(pid):
    """Look up only the image name. A missing or failed snapshot proves nothing."""
    class Entry(ctypes.Structure):
        _fields_ = [('size', wt.DWORD), ('usage', wt.DWORD), ('pid', wt.DWORD),
                    ('heap', ctypes.c_size_t), ('module', wt.DWORD), ('threads', wt.DWORD),
                    ('parent', wt.DWORD), ('priority', wt.LONG), ('flags', wt.DWORD),
                    ('exe', wt.WCHAR * 260)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wt.HANDLE
    kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(Entry)]
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    snap = kernel.CreateToolhelp32Snapshot(2, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        return None
    try:
        entry = Entry()
        entry.size = ctypes.sizeof(entry)
        ok = kernel.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.pid == pid:
                return entry.exe
            ok = kernel.Process32NextW(snap, ctypes.byref(entry))
        return None
    finally:
        kernel.CloseHandle(snap)


def running_assistant(lock):
    """A legacy integer PID only belongs to the interpreter that predates its file.

    On access errors propagate OSError to the caller. Unknown identity must
    never authorize replacing a possibly live supervisor.
    """
    try:
        with open(lock, 'rb') as stream:
            raw = stream.read(32).strip()
            written_ns = os.fstat(stream.fileno()).st_mtime_ns
    except FileNotFoundError:
        return None
    if not raw.isdigit() or len(raw) > 10 or not 0 < int(raw) <= 0xffffffff:
        return None
    pid = int(raw)
    try:
        identity = _process_identity(pid)
    except OSError as error:
        if getattr(error, 'winerror', None) == 5:
            image = _snapshot_image(pid)
            if (image and image.strip() and len(image) < 259 and
                    image.lower() not in ('python', 'pythonw', 'python.exe', 'pythonw.exe')):
                return None
        raise
    if identity is None:
        return None
    image, created_ns = identity
    if created_ns > written_ns or image.name.lower() not in ('python.exe', 'pythonw.exe'):
        return None
    if image.parent == Path(sys.executable).parent:
        return pid
    # A previous release can still be running from its own extracted runtime.
    if image.parent.name.lower() == 'python' and image.parent.parent.name.lower() == 'runtime':
        script = image.parents[2] / 'mvp' / 'vision' / 'start.py'
        try:
            script.stat()
        except FileNotFoundError:
            return None
        return pid
    return None


def already_running():
    return running_assistant(LOCK)


def background(script, *args):
    return subprocess.Popen([pythonw(), os.path.join(HERE, script), *args],
        cwd=HERE, creationflags=DETACHED_PROCESS | CREATE_NO_WINDOW, close_fds=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def say(text):
    if sys.stdout is not None:
        print(text)


def _launch(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    pid = already_running()
    if pid:
        say(f'助手已经在跑 (进程 {pid})')
        return 0
    if '--prepare' not in argv:
        background('launch.py', '--prepare')
        return 0
    from ocr_setup import prepare_once
    if not prepare_once():
        return 2
    # An instance may have started while the user was installing a component.
    if already_running():
        return 0
    process = background('start.py')
    say(f'已在后台启动助手 (进程 {process.pid})')
    return 0


def main(argv=None):
    try:
        return _launch(argv)
    except OSError as error:
        say(f'无法确认或启动助手，已取消本次启动：{error}')
        return 1


if __name__ == '__main__':
    sys.exit(main())
