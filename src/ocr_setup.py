"""Check Windows Chinese OCR and offer an in-app official-component install.

The normal path is read-only. Windows servicing can only be requested by the
setup dialog's explicit Install action. No OCR model or package is downloaded
by the assistant, and the rest of the app never needs elevation.
"""
import ctypes
import ctypes.wintypes as wt
import json
from pathlib import Path
import subprocess
from dataclasses import dataclass

HERE = Path(__file__).resolve().parent
CREATE_NO_WINDOW = 0x08000000


@dataclass(frozen=True)
class Probe:
    state: str
    languages: tuple = ()

    @property
    def ready(self):
        return self.state == 'ready'


def powershell():
    """Use the Windows-owned binary, never a program found on PATH."""
    buffer = ctypes.create_unicode_buffer(32768)
    count = ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer))
    if not count or count >= len(buffer):
        raise OSError('Windows system directory unavailable')
    path = Path(buffer.value) / 'WindowsPowerShell/v1.0/powershell.exe'
    if not path.is_file():
        raise OSError('Windows PowerShell unavailable')
    return str(path)


def script_arguments(name, *extra):
    if name not in ('ocr_probe.ps1', 'ocr_install.ps1'):
        raise ValueError('Unknown OCR helper')
    script = HERE / name
    if not script.is_file():
        raise FileNotFoundError(script)
    return ['-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden',
            '-ExecutionPolicy', 'Bypass', '-File', str(script), *extra]


def probe_ocr(run=subprocess.run):
    try:
        result = run([powershell(), *script_arguments('ocr_probe.ps1')],
                     stdin=subprocess.DEVNULL, capture_output=True,
                     encoding='utf-8-sig', timeout=20,
                     creationflags=CREATE_NO_WINDOW)
        data = json.loads(result.stdout)
        if result.returncode or not isinstance(data, dict) or type(data.get('ready')) is not bool:
            return Probe('error')
        languages = data.get('languages') or []
        if not isinstance(languages, list) or not all(isinstance(v, str) for v in languages):
            return Probe('error')
        return Probe('ready' if data['ready'] else 'missing', tuple(languages))
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return Probe('error')


class SHELLEXECUTEINFO(ctypes.Structure):
    _fields_ = [('cbSize', wt.DWORD), ('fMask', wt.ULONG), ('hwnd', wt.HWND),
                ('lpVerb', wt.LPCWSTR), ('lpFile', wt.LPCWSTR), ('lpParameters', wt.LPCWSTR),
                ('lpDirectory', wt.LPCWSTR), ('nShow', ctypes.c_int), ('hInstApp', wt.HINSTANCE),
                ('lpIDList', wt.LPVOID), ('lpClass', wt.LPCWSTR), ('hkeyClass', wt.HKEY),
                ('dwHotKey', wt.DWORD), ('hIcon', wt.HANDLE), ('hProcess', wt.HANDLE)]


def install_windows_ocr(owner=None):
    """Run one fixed Windows component helper after a user click; wait off UI thread.

    Return codes: 0 finished, 1223 cancelled UAC, 3010 restart needed,
    12 access denied, 20 failed, 21 download/source failed, 22 policy blocked.
    Never kill a Windows servicing process or restart the machine.
    """
    shell = ctypes.WinDLL('shell32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    ole = ctypes.OleDLL('ole32')
    shell.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFO)]
    shell.ShellExecuteExW.restype = wt.BOOL
    kernel.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    kernel.WaitForSingleObject.restype = wt.DWORD
    kernel.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
    kernel.GetExitCodeProcess.restype = wt.BOOL
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    kernel.CloseHandle.restype = wt.BOOL
    initialized = False
    handle = None
    try:
        try:
            initialized = ole.CoInitializeEx(None, 2 | 4) in (0, 1)
        except OSError:
            pass
        info = SHELLEXECUTEINFO()
        info.cbSize = ctypes.sizeof(info)
        info.fMask = 0x00000040 | 0x00000100 | 0x00000400  # process handle, noasync, no shell error UI
        info.hwnd = owner
        info.lpVerb = 'runas'
        info.lpFile = powershell()
        info.lpParameters = subprocess.list2cmdline(script_arguments('ocr_install.ps1'))
        info.lpDirectory = str(HERE)
        info.nShow = 0
        if not shell.ShellExecuteExW(ctypes.byref(info)):
            error = ctypes.get_last_error()
            return 1223 if error == 1223 else 12 if error == 5 else 20
        handle = info.hProcess
        if not handle:
            return 20
        if kernel.WaitForSingleObject(handle, 0xFFFFFFFF) != 0:
            return 20
        code = wt.DWORD()
        return int(code.value) if kernel.GetExitCodeProcess(handle, ctypes.byref(code)) else 20
    except (OSError, ValueError):
        return 20
    finally:
        if handle:
            kernel.CloseHandle(handle)
        if initialized:
            ole.CoUninitialize()


def installation_result(code, result):
    # Actual engine availability wins over an exit code, and a successful
    # helper exit never substitutes for a second engine-creation check.
    if result.ready:
        return 'ready'
    return {1223:'cancelled', 3010:'restart', 12:'denied', 21:'download',
            22:'policy'}.get(code, 'failed')


def ensure_ocr_ready(check=probe_ocr, show=None):
    result = check()
    if result.ready:
        return True
    if show is None:
        from ocr_setup_ui import show_setup
        show = show_setup
    return bool(show(result, check=check))


def prepare_once():
    """One setup window per user session even after repeated double-clicks."""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [wt.LPVOID, wt.BOOL, wt.LPCWSTR]
    kernel.CreateMutexW.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    handle = kernel.CreateMutexW(None, False, 'Local\\LOLHextechAssistant.OcrSetup.v1')
    if not handle:
        return False
    existing = ctypes.get_last_error() == 183
    try:
        return False if existing else ensure_ocr_ready()
    finally:
        kernel.CloseHandle(handle)
