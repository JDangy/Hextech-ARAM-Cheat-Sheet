"""Read the active League installation's display mode without changing any game file."""
import os
from pathlib import Path
import re
import sys

MODES = {0: '独占全屏', 1: '窗口', 2: '无边框'}
_GAME = 'league of legends.exe'
_CLIENTS = ('leagueclient.exe', 'leagueclientux.exe')
_DEFAULTS = ('WeGameApps/英雄联盟', 'WeGameApps/League of Legends', 'WeGameApps/rail_apps/英雄联盟',
             'Riot Games/League of Legends', '腾讯游戏/英雄联盟', '英雄联盟')


def _default_configs():
    if os.name == 'nt':
        import ctypes
        kernel = ctypes.WinDLL('kernel32')
        drives = kernel.GetLogicalDrives()
        for i in range(26):
            drive = f'{chr(65+i)}:\\'
            if drives & (1 << i) and kernel.GetDriveTypeW(drive) == 3:  # DRIVE_FIXED
                for folder in _DEFAULTS:
                    yield str(Path(drive) / folder / 'Game/Config/game.cfg')


# Also used for the draft log search when no client image is readable.
CANDIDATES = tuple(_default_configs())


def _active_images():
    """Only resolve image paths for League processes in the current Windows session."""
    if os.name != 'nt':
        return []
    import ctypes as c
    from ctypes import wintypes as w
    from league_draft_log import _client_path

    class Entry(c.Structure):
        _fields_ = [('size', w.DWORD), ('usage', w.DWORD), ('pid', w.DWORD),
                    ('heap', c.c_size_t), ('module', w.DWORD), ('threads', w.DWORD),
                    ('parent', w.DWORD), ('priority', w.LONG), ('flags', w.DWORD),
                    ('name', w.WCHAR * 260)]

    kernel = c.WinDLL('kernel32', use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = w.HANDLE
    kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = [w.HANDLE, c.POINTER(Entry)]
    kernel.ProcessIdToSessionId.argtypes = [w.DWORD, c.POINTER(w.DWORD)]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    current, session = w.DWORD(), w.DWORD()
    if not kernel.ProcessIdToSessionId(os.getpid(), c.byref(current)):
        return None
    snap = kernel.CreateToolhelp32Snapshot(2, 0)
    if snap == c.c_void_p(-1).value:
        return None
    try:
        entry = Entry(size=c.sizeof(Entry))
        ok = kernel.Process32FirstW(snap, c.byref(entry))
        images = []
        while ok:
            name = entry.name.lower()
            if name in (_GAME, *_CLIENTS):
                if not kernel.ProcessIdToSessionId(entry.pid, c.byref(session)):
                    return None
                if current.value == session.value:
                    path = _client_path(entry.pid)
                    images.append(path if path and path.name.lower() == name else None)
            ok = kernel.Process32NextW(snap, c.byref(entry))
        return images if c.get_last_error() == 18 else None  # ERROR_NO_MORE_FILES
    finally:
        kernel.CloseHandle(snap)


def _config(location):
    """Handle Riot's root client, WeGame's LeagueClient folder and the game itself."""
    path = Path(location)
    if path.name.lower() == _GAME:
        return path.parent / 'Config/game.cfg'
    if path.suffix.lower() == '.exe':
        path = path.parent
    if path.name.lower() == 'leagueclient':
        path = path.parent
    if path.name.lower() != 'game':
        path /= 'Game'
    return path / 'Config/game.cfg'


def _installed_configs():
    if os.name == 'nt':
        import winreg
        sources = (
            (r'Software\LOLHextechAssistant\LeagueIntegration', ('LinkClientImage',)),
            (r'Software\Tencent\LOL', ('InstallPath', 'InstallDir', 'InstallLocation', 'Path', '')),
            (r'Software\Tencent\英雄联盟', ('InstallPath', 'InstallDir', 'InstallLocation', 'Path', '')),
            (r'Software\Microsoft\Windows\CurrentVersion\App Paths\LeagueClient.exe', ('', 'Path')),
        )
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                for key, fields in sources:
                    try:
                        with winreg.OpenKey(hive, key, 0, winreg.KEY_QUERY_VALUE | view) as entry:
                            for field in fields:
                                try:
                                    value = winreg.QueryValueEx(entry, field)[0]
                                except OSError:
                                    continue
                                if isinstance(value, str) and os.path.isabs(value.strip('"')):
                                    yield _config(value.strip('"'))
                    except OSError:
                        continue
        try:
            meta = (Path(os.environ['PROGRAMDATA']) / 'Riot Games/Metadata/league_of_legends.live'
                    / 'league_of_legends.live.product_settings.yaml')
            for line in meta.read_text('utf-8-sig').splitlines():
                if line.strip().startswith('product_install_full_path:'):
                    location = line.split(':', 1)[1].strip().strip('"\'').replace('\\\\', '\\')
                    if os.path.isabs(location):
                        yield _config(location)
                    break
        except (KeyError, OSError, UnicodeError):
            pass
    yield from map(Path, CANDIDATES)


def find_cfg():
    """Avoid guessing a different installation when a client is active or paths conflict."""
    try:
        override = os.environ.get('LOL_GAME_CFG')
        if override:
            return override if Path(override).is_file() else None
        images = _active_images()
        if images is None:
            return None
        if images:
            paths = [p for p in images if p]
            games = [p for p in paths if p.name.lower() == _GAME]
            choices = {_config(p).resolve() for p in games or paths}
        else:
            choices = {p.resolve() for p in _installed_configs()
                       if p.is_file() and (p.parent.parent / 'League of Legends.exe').is_file()}
        if len(choices) == 1:
            cfg = choices.pop()
            if cfg.is_file():
                return str(cfg)
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def read_mode(cfg):
    if not cfg:
        return None
    try:
        data = Path(cfg).read_bytes().removeprefix(b'\xef\xbb\xbf')
    except (OSError, ValueError):
        return None
    modes = re.findall(rb'(?im)^[ \t]*WindowMode[ \t]*=[ \t]*([012])[ \t]*(?:[;#].*)?\r?$', data)
    return int(modes[0]) if len(modes) == 1 else None


def installed_game_build():
    """Read the on-disk game build independently of the statistics source."""
    if os.name != 'nt':
        return None
    import ctypes
    from ctypes import wintypes
    import subprocess

    try:
        config = find_cfg()
        if not config:
            return None
        executable = str(Path(config).parent.parent / 'League of Legends.exe')
        version = ctypes.WinDLL('version', use_last_error=True)
        version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        version.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
        version.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
        size = version.GetFileVersionInfoSizeW(executable, None)
        if not size:
            return None
        buffer = ctypes.create_string_buffer(size)
        fixed, length = ctypes.c_void_p(), wintypes.UINT()
        if not version.GetFileVersionInfoW(executable, 0, size, buffer):
            return None
        if not version.VerQueryValueW(buffer, '\\', ctypes.byref(fixed), ctypes.byref(length)) or length.value < 16:
            return None
        signature, _, high, low = ctypes.cast(fixed, ctypes.POINTER(wintypes.DWORD * 4)).contents
        if signature == 0xFEEF04BD:
            return '.'.join(map(str, (high >> 16, high & 65535, low >> 16, low & 65535)))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


def main():
    if len(sys.argv) != 1:
        print('仅支持查询游戏显示模式。')
        return 2
    mode = read_mode(find_cfg())
    print(MODES.get(mode, '未能确认游戏显示模式'))
    return int(mode is None)


if __name__ == '__main__':
    sys.exit(main())
