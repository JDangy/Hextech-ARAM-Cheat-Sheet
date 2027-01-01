"""对局状态识别：只判定状态，不画任何东西。

数据源：本机 2999 的实时对局接口 `https://127.0.0.1:2999/liveclientdata/allgamedata`
（官方 Live Client Data API，只读，不注入、不抢焦点）。

状态
    offline   拿不到数据：没开游戏 / 还在加载 / 接口未就绪（**不冒充已检测**）
    in_game   正常对局
    death     已阵亡，带复活倒计时

事件契约（写 `mvp/out/states.jsonl`，一行一个 JSON）
    {"t": 123.4,              # 对局时间（秒），offline 时为 null
     "wall": 1763200000.1,    # 本机时间戳
     "state": "death",        # offline / in_game / death
     "respawn": 12.0,         # 仅 death，秒；四舍五入到 0.1
     "hero": "Draven",        # 英雄英文名，未知为 null
     "level": 7,              # 英雄等级，未知为 null
     "source": "lcu2999"}     # 数据来源

只在**状态变化**时写事件，另外每 5 秒写一条心跳（state 相同，用于判断新鲜度）。
阵亡需要连续 2 次采样确认（默认 0.4 秒），避免死亡结算瞬间的抖动。
"""
import json
import os
import errno
import http.client
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from perf_runtime import Metrics
from league_draft_log import DraftLog

URL = 'https://127.0.0.1:2999/liveclientdata/allgamedata'
OFFLINE, IN_GAME, DEATH = 'offline', 'in_game', 'death'
_HERE = os.path.dirname(os.path.abspath(__file__))
def _load_champion_titles_map():
    """Return `{cid_int: title_zh}` from bundled `champion-titles.json` without raising."""
    try:
        from champion_titles import _titles
        raw = _titles()
        if isinstance(raw, dict) and raw:
            return {int(k): v for k, v in raw.items() if str(k).isdigit() and isinstance(v, str) and v.strip()}
    except Exception:
        pass
    try:
        with open(os.path.join(_HERE, '..', 'data', 'champion-titles.json'), encoding='utf-8-sig') as _tf:
            raw = json.load(_tf)
        if isinstance(raw, dict):
            return {int(k): v.strip() for k, v in raw.items() if str(k).isdigit() and isinstance(v, str) and v.strip()}
    except (OSError, ValueError):
        pass
    return {}


def _merge_champion_titles_into_zh2id(champs, zh2id):
    """Populate CN champion titles (e.g. '暗裔剑魔' -> 266, '星籁歌姬' -> 147) into ZH2ID without overwriting short names."""
    titles = _load_champion_titles_map()
    if not titles:
        return zh2id
    by_id = {
        meta['id']: meta
        for meta in (champs or {}).values()
        if isinstance(meta, dict) and type(meta.get('id')) is int and meta['id'] > 0
    }
    for cid, title in titles.items():
        if title not in zh2id:
            zh2id[title] = by_id.get(cid, {'zh': title, 'id': cid})
    return zh2id


try:
    with open(os.path.join(_HERE, '..', 'data', 'champion-names.json'), encoding='utf-8') as _f:
        CHAMPS = json.load(_f)          # 英文名 -> {zh, id}
    ZH2ID = {v['zh']: v for v in CHAMPS.values()}
except OSError:
    CHAMPS = {}
    ZH2ID = {}      # 中文名 -> {zh, id}，客户端本地化 championName 用
_merge_champion_titles_into_zh2id(CHAMPS, ZH2ID)

_bundled_champs = CHAMPS
_champ_revision = None


def _refresh_champions():
    import data_snapshot
    global CHAMPS, ZH2ID, _champ_revision
    try:
        revision = data_snapshot.revision()
        if revision == _champ_revision:
            return
        heroes = data_snapshot.resources().get('heroes', {})
    except FileNotFoundError:
        return
    if heroes or _champ_revision is not None:
        updated = dict(_bundled_champs)
        keys = {entry['id']: key for key, entry in updated.items()}
        for key, hero in heroes.items():
            cid = int(key)
            entry = dict(zh=hero['name'], id=cid)
            if cid in keys:
                updated[keys[cid]] = entry
            alias = hero.get('alias') or keys.get(cid) or key
            if alias not in updated or updated[alias]['id'] == cid:
                updated[alias] = entry
        CHAMPS = updated
        ZH2ID = {row['zh']: row for row in updated.values()}
        _merge_champion_titles_into_zh2id(CHAMPS, ZH2ID)
    _champ_revision = revision


# ---- LCU 阶段：只用来判断「加载中 / 等待对局数据」，不做任何游戏内操作 ----
import base64
from pathlib import Path
import re
import socket
import subprocess
import threading

_pt_lock = threading.RLock()
_pt_cache = {'pt': None, 'at': 0.0, 'phase': None, 'phase_at': 0.0, 'neg_at': 0.0}
_NO_WINDOW = 0x08000000          # CREATE_NO_WINDOW：客户端没开时不要每 20 秒弹一次黑框
NEG_TTL = 20.0
LCU_RUNNING_NEG_TTL = 2.0
LCU_WMI_COOLDOWN = 10.0
LCU_ELEVATED_WMI_COOLDOWN = 60.0
LCU_UX_LOG_COOLDOWN = 10.0
LCU_PROCESS_PROBE_INTERVAL = 1.0
LCU_REFUSED_REDISCOVER_INTERVAL = 5.0
SESSION_META_OFFLINE_GRACE_S = 45.0
_LOCKFILE_TOKEN_RE = re.compile(r'^[\w-]+$', re.ASCII)
_UX_LOG_PORT_RE = re.compile(r'--app-port=(\d+)', re.ASCII)
_UX_LOG_TOKEN_RE = re.compile(r'--remoting-auth-token=([\w-]+)', re.ASCII)
_UX_LOG_CHUNK_BYTES = 64 * 1024
# One local poll per 400 ms state tick during a queue/selection. A live game
# still gets the normal 2 s phase cache and 1.2 s read timeout.
_DRAFT_POLL = .35
_PREGAME = ('Lobby', 'Matchmaking', 'ReadyCheck')
_IDLE_GAME_TIMEOUT = .15
LOADING, WAITING = 'loading', 'waiting'


_KERNEL32 = None
_PROCESS_ENTRY_CLS = None


def _get_kernel32():
    """Lazily load and cache kernel32 WinDLL + process/file ctypes signatures."""
    global _KERNEL32, _PROCESS_ENTRY_CLS
    if _KERNEL32 is not None:
        return _KERNEL32, _PROCESS_ENTRY_CLS
    import ctypes
    from ctypes import wintypes

    class _ProcessEntry32W(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('usage', wintypes.DWORD),
                    ('pid', wintypes.DWORD), ('heap', ctypes.c_size_t),
                    ('module', wintypes.DWORD), ('threads', wintypes.DWORD),
                    ('parent', wintypes.DWORD), ('priority', wintypes.LONG),
                    ('flags', wintypes.DWORD), ('exe', wintypes.WCHAR * 260)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry32W)]
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry32W)]
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    ]
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetExitCodeProcess.restype = wintypes.BOOL
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.ReadFile.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
    ]
    kernel.ReadFile.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    _KERNEL32, _PROCESS_ENTRY_CLS = kernel, _ProcessEntry32W
    return kernel, _ProcessEntry32W


def _lcu_process_ids():
    """Return client UX PIDs, or None if the process snapshot is unavailable."""
    if os.name != 'nt':
        return None
    try:
        import ctypes
        kernel, Entry = _get_kernel32()
        handle = kernel.CreateToolhelp32Snapshot(2, 0)
        if handle == ctypes.c_void_p(-1).value:
            return None
        try:
            entry = Entry()
            entry.size = ctypes.sizeof(entry)
            ok = kernel.Process32FirstW(handle, ctypes.byref(entry))
            if not ok:
                return None
            found, clients = [], []
            while ok:
                if entry.exe.lower() == 'leagueclientux.exe':
                    found.append(entry.pid)
                elif entry.exe.lower() == 'leagueclient.exe':
                    clients.append(entry.pid)
                ok = kernel.Process32NextW(handle, ctypes.byref(entry))
            if ctypes.get_last_error() not in (0, 18):  # ERROR_NO_MORE_FILES
                return None
            _pt_cache['league_client_pids'] = tuple(sorted(clients))
            return tuple(sorted(found))
        finally:
            kernel.CloseHandle(handle)
    except (OSError, AttributeError, ValueError):
        return None


def _process_image_path(pid):
    """Read a process's full executable path using PROCESS_QUERY_LIMITED_INFORMATION (works across UAC)."""
    if os.name != 'nt' or type(pid) is not int or pid <= 0:
        return None
    try:
        import ctypes
        from ctypes import wintypes
        kernel, _ = _get_kernel32()
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return Path(buf.value)
        finally:
            kernel.CloseHandle(handle)
    except (OSError, AttributeError, ValueError):
        return None
    return None


def _pid_alive(pid):
    """Check whether `pid` is currently alive without requiring elevation."""
    if type(pid) is not int or pid <= 0:
        return False
    if os.name != 'nt':
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        import ctypes
        from ctypes import wintypes
        kernel, _ = _get_kernel32()
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            # ERROR_ACCESS_DENIED (5) implies the process exists even if inaccessible.
            return ctypes.get_last_error() == 5
        try:
            code = wintypes.DWORD()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == 259)
        finally:
            kernel.CloseHandle(handle)
    except (OSError, AttributeError, ValueError):
        return False


def _tcp_port_open(port, timeout=0.15):
    """Lightweight loopback TCP connect probe to confirm an LCU port is actively listening."""
    if type(port) is not int or not 1 <= port <= 65535:
        return False
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=timeout):
            return True
    except OSError:
        return False


def _read_lockfile_shared(path):
    """Read LCU `lockfile` with Windows full sharing flags (READ|WRITE|DELETE) to avoid PermissionError."""
    p = Path(path)
    if os.name == 'nt':
        try:
            import ctypes
            from ctypes import wintypes
            kernel, _ = _get_kernel32()
            invalid = ctypes.c_void_p(-1).value
            handle = kernel.CreateFileW(
                str(p),
                0x80000000,  # GENERIC_READ
                0x00000001 | 0x00000002 | 0x00000004,  # FILE_SHARE_READ | WRITE | DELETE
                None,
                3,           # OPEN_EXISTING
                0x80,        # FILE_ATTRIBUTE_NORMAL
                None,
            )
            if handle and handle != invalid:
                try:
                    buf = ctypes.create_string_buffer(4096)
                    read_n = wintypes.DWORD(0)
                    if kernel.ReadFile(handle, buf, 4096, ctypes.byref(read_n), None):
                        return buf.raw[:read_n.value].decode('utf-8', 'ignore')
                finally:
                    kernel.CloseHandle(handle)
        except (OSError, AttributeError, ValueError):
            pass
    try:
        with p.open('rb') as stream:
            return stream.read(4096).decode('utf-8', 'ignore')
    except OSError:
        return None


def parse_lockfile_content(text):
    """Parse LCU lockfile string `name:pid:port:password:protocol` with strict validation."""
    if not isinstance(text, str):
        return None
    cleaned = text.strip().lstrip('\ufeff')
    if not cleaned:
        return None
    parts = cleaned.split(':')
    if len(parts) != 5:
        return None
    name, pid_s, port_s, password, protocol = (part.strip() for part in parts)
    if not name or not pid_s.isdigit() or not port_s.isdigit():
        return None
    pid = int(pid_s)
    port = int(port_s)
    if pid <= 0 or not 1 <= port <= 65535:
        return None
    if not password or not _LOCKFILE_TOKEN_RE.fullmatch(password):
        return None
    if protocol.lower() not in ('https', 'http'):
        return None
    return {
        'name': name,
        'pid': pid,
        'port': port,
        'password': password,
        'protocol': protocol.lower(),
    }


def _lockfiles_from_root(location):
    """Derive possible `lockfile` paths from a League install root, executable, or Game subdir."""
    try:
        base = Path(str(location).strip().strip('"'))
    except (TypeError, ValueError):
        return []
    if not str(base):
        return []
    if base.suffix.lower() == '.exe':
        base = base.parent
    out = [base / 'lockfile', base / 'LeagueClient' / 'lockfile']
    lower = base.name.lower()
    if lower in ('leagueclient', 'game'):
        out.append(base.parent / 'lockfile')
        out.append(base.parent / 'LeagueClient' / 'lockfile')
    return out


def _registry_lockfile_paths():
    """Read known Tencent/WeGame/Riot/Assistant registry locations for LeagueClient lockfile."""
    if os.name != 'nt':
        return
    try:
        import winreg
    except ImportError:
        return
    sources = (
        (r'Software\LOLHextechAssistant\LeagueIntegration', ('LinkClientImage',)),
        (r'Software\LOLHextechAssistant', ('LinkClientImage', 'InstallPath', 'GameDir')),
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
                            if isinstance(value, str) and os.path.isabs(value.strip().strip('"')):
                                yield from _lockfiles_from_root(value)
                except OSError:
                    continue
    try:
        meta = (Path(os.environ['PROGRAMDATA']) / 'Riot Games/Metadata/league_of_legends.live'
                / 'league_of_legends.live.product_settings.yaml')
        for line in meta.read_text('utf-8-sig').splitlines():
            if line.strip().startswith('product_install_full_path:'):
                location = line.split(':', 1)[1].strip().strip('"\'').replace('\\\\', '\\')
                if os.path.isabs(location):
                    yield from _lockfiles_from_root(location)
                break
    except (KeyError, OSError, UnicodeError):
        pass


def _lcu_lockfile_candidates(client_pids=None, ux_pids=None):
    """Yield deduplicated `(Path, from_env)` lockfile candidates in strict priority order."""
    seen = set()

    def _emit(path, from_env):
        try:
            key = os.path.normcase(os.path.abspath(str(path)))
        except (OSError, ValueError):
            return None
        if key in seen:
            return None
        seen.add(key)
        return Path(path), from_env

    # 1. Explicit environment overrides (highest priority; also used by offline tests).
    env_lockfile = os.environ.get('LOL_LCU_LOCKFILE')
    if env_lockfile:
        item = _emit(env_lockfile, True)
        if item:
            yield item
    env_game_dir = os.environ.get('LOL_GAME_DIR')
    if env_game_dir:
        for candidate in _lockfiles_from_root(env_game_dir):
            item = _emit(candidate, True)
            if item:
                yield item

    # 2. Running LeagueClient.exe / LeagueClientUx.exe process image paths (zero elevation required).
    for pid in (*(client_pids or ()), *(ux_pids or ())):
        exe = _process_image_path(pid)
        if exe and exe.name.lower() in ('leagueclient.exe', 'leagueclientux.exe'):
            for candidate in (
                exe.parent / 'lockfile',
                exe.parent.parent / 'lockfile',
                exe.parent.parent / 'LeagueClient' / 'lockfile',
            ):
                item = _emit(candidate, False)
                if item:
                    yield item

    # 3. Registry & known install paths (Tencent/WeGame/Riot/Assistant + game_cfg.CANDIDATES).
    for candidate in _registry_lockfile_paths():
        item = _emit(candidate, False)
        if item:
            yield item
    try:
        from game_cfg import CANDIDATES
        for cfg in CANDIDATES:
            root = Path(cfg).parent.parent.parent
            for candidate in (root / 'LeagueClient' / 'lockfile', root / 'lockfile'):
                item = _emit(candidate, False)
                if item:
                    yield item
    except Exception:
        pass


def _is_lockfile_live(pid, port, *, active_pids=None, from_env=False):
    """Confirm a lockfile belongs to a live client rather than a stale crash leftover."""
    if active_pids is not None and pid in active_pids:
        return True
    if active_pids is not None and not from_env:
        # Process snapshot succeeded; never allow TCP port reuse alone to validate a non-active PID.
        if not active_pids:
            return False
        if _pid_alive(pid):
            exe = _process_image_path(pid)
            if exe and exe.name.lower() in ('leagueclient.exe', 'leagueclientux.exe'):
                return True
        return False
    if _tcp_port_open(port, timeout=0.15):
        return True
    if _pid_alive(pid):
        if from_env:
            return True
        exe = _process_image_path(pid)
        if exe and exe.name.lower() in ('leagueclient.exe', 'leagueclientux.exe'):
            return True
    return False


def _inspect_lockfile_candidates(ux_pids=None):
    """Discover `(port, token)` from LeagueClient's `lockfile` and report observed file bytes."""
    client_pids = _pt_cache.get('league_client_pids')
    if ux_pids is not None or client_pids is not None:
        active_pids = set(ux_pids or ()) | set(client_pids or ())
    else:
        active_pids = None
    observed_bytes = None
    for path, from_env in _lcu_lockfile_candidates(client_pids=client_pids, ux_pids=ux_pids):
        try:
            if not path.is_file():
                continue
            fsize = path.stat().st_size
        except OSError:
            continue
        raw = _read_lockfile_shared(path)
        if fsize == 0 or not raw.strip():
            observed_bytes = 0
            continue
        if observed_bytes is None:
            observed_bytes = fsize
        parsed = parse_lockfile_content(raw)
        if not parsed:
            continue
        if _is_lockfile_live(parsed['pid'], parsed['port'], active_pids=active_pids, from_env=from_env):
            return (str(parsed['port']), parsed['password']), fsize
    return None, observed_bytes


def _lcu_port_token_from_lockfile(ux_pids=None):
    """Discover `(port, token)` from LeagueClient's `lockfile` with zero PowerShell overhead."""
    discovered, _ = _inspect_lockfile_candidates(ux_pids=ux_pids)
    return discovered


def _ux_log_directories(client_pids=None, ux_pids=None):
    """Yield deduplicated directories that may contain `*_LeagueClientUx.log` files."""
    seen = set()

    def _emit_dir(path):
        try:
            p = Path(path)
            if not p.is_dir():
                return None
            key = os.path.normcase(os.path.abspath(str(p)))
        except (OSError, ValueError):
            return None
        if key in seen:
            return None
        seen.add(key)
        return p

    env_dir = os.environ.get('LOL_UX_LOG_DIR')
    if env_dir:
        d = _emit_dir(env_dir)
        if d:
            yield d

    roots = []
    for path, _ in _lcu_lockfile_candidates(client_pids=client_pids, ux_pids=ux_pids):
        parent = path.parent
        roots.append(parent)
        roots.append(parent.parent)
    try:
        from game_cfg import CANDIDATES
        for cfg in CANDIDATES:
            root = Path(cfg).parent.parent
            roots.append(root)
            roots.append(root.parent)
    except Exception:
        pass
    for root in roots:
        for sub in (
            root / 'Logs' / 'LeagueClient Logs',
            root / 'Logs' / 'LeagueClientUx Logs',
            root / 'LeagueClient' / 'Logs' / 'LeagueClient Logs',
            root / 'LeagueClient' / 'Logs' / 'LeagueClientUx Logs',
        ):
            d = _emit_dir(sub)
            if d:
                yield d


def _verify_lcu_endpoint(port, token, timeout=0.4):
    """Confirm a candidate `(port, token)` responds to local HTTPS LCU without 401/403."""
    try:
        port_num = int(port)
    except (TypeError, ValueError):
        return False
    if not (1 <= port_num <= 65535) or not token or not _LOCKFILE_TOKEN_RE.fullmatch(token):
        return False
    if not _tcp_port_open(port_num, timeout=min(0.15, timeout)):
        return False
    auth = base64.b64encode(f'riot:{token}'.encode('utf-8')).decode('ascii')
    req = urllib.request.Request(
        f'https://127.0.0.1:{port_num}/lol-gameflow/v1/gameflow-phase',
        headers={'Authorization': 'Basic ' + auth},
    )
    try:
        with _OPENER.open(_local(req), timeout=timeout) as resp:
            status = getattr(resp, 'status', 200) or 200
            return 200 <= int(status) < 300
    except urllib.error.HTTPError as err:
        # 404 means HTTPS + Basic auth succeeded on a live LCU without gameflow ready yet; 401/403 is invalid token.
        return int(getattr(err, 'code', 0) or 0) == 404
    except (OSError, http.client.HTTPException, ValueError, TypeError):
        return False


def _extract_port_token_from_ux_log_file(path):
    """Read bounded head+tail bytes from one `LeagueClientUx.log` and extract `(port, token)`."""
    try:
        size = path.stat().st_size
        if size <= 0:
            return None
        with path.open('rb') as f:
            head = f.read(_UX_LOG_CHUNK_BYTES)
            tail = b''
            if size > _UX_LOG_CHUNK_BYTES:
                f.seek(max(0, size - _UX_LOG_CHUNK_BYTES))
                tail = f.read(_UX_LOG_CHUNK_BYTES)
    except OSError:
        return None
    for chunk in (head, tail):
        if not chunk:
            continue
        text = chunk.decode('utf-8', errors='ignore')
        ports = _UX_LOG_PORT_RE.findall(text)
        tokens = _UX_LOG_TOKEN_RE.findall(text)
        if not ports or not tokens:
            continue
        port_s, tok_s = ports[-1], tokens[-1]
        try:
            port_n = int(port_s)
        except ValueError:
            continue
        if 1 <= port_n <= 65535 and _LOCKFILE_TOKEN_RE.fullmatch(tok_s):
            return (str(port_n), tok_s)
    return None


def _lcu_port_token_from_ux_log(ux_pids=None, *, verify_endpoint=True):
    """Fallback zero-elevation discovery from `*_LeagueClientUx.log` (never logs credentials)."""
    client_pids = _pt_cache.get('league_client_pids')
    ux_pid_set = {int(p) for p in (ux_pids or ()) if isinstance(p, int) and p > 0}
    now = time.time()
    candidates = []
    for log_dir in _ux_log_directories(client_pids=client_pids, ux_pids=ux_pids):
        try:
            for item in log_dir.glob('*_LeagueClientUx.log'):
                try:
                    st = item.stat()
                except OSError:
                    continue
                pid_match = False
                parts = item.name.split('_')
                if len(parts) >= 3 and parts[-2].isdigit():
                    pid_match = int(parts[-2]) in ux_pid_set
                if not pid_match and (now - st.st_mtime) > 86400:
                    continue
                candidates.append((1 if pid_match else 0, st.st_mtime, item))
        except OSError:
            continue
    candidates.sort(key=lambda row: (row[0], row[1]), reverse=True)
    for _, _, path in candidates[:3]:
        pt = _extract_port_token_from_ux_log_file(path)
        if not pt:
            continue
        if not verify_endpoint or _verify_lcu_endpoint(pt[0], pt[1]):
            return pt
    return None


def lcu_blocked_reason():
    """Return structured sanitized LCU block reason (e.g. `'elevated_lockfile_empty'`) or `None`."""
    return _pt_cache.get('lcu_blocked_reason')


def lcu_probe_status():
    """Return detailed LCU probe state (`'ok'`, `'client_starting'`, `'elevated_lockfile_empty'`, `'probe_error'`, or `None`)."""
    return _pt_cache.get('lcu_probe_status')


def is_lcu_blocked_elevated(now=None):
    """True when elevated WeGame/0-byte lockfile backoff is active and WMI is in 60s cooldown."""
    if _pt_cache.get('lcu_blocked_reason') != 'elevated_lockfile_empty':
        return False
    ts = time.time() if now is None else float(now)
    return (ts - _pt_cache.get('wmi_at', float('-inf'))) < LCU_ELEVATED_WMI_COOLDOWN


def _lcu_client_presence(now, *, force=False):
    """Probe cheaply and invalidate a negative result when the client appears."""
    if not force and now - _pt_cache.get('process_probe_at', float('-inf')) < LCU_PROCESS_PROBE_INTERVAL:
        return _pt_cache.get('process_probe_ids')
    try:
        ids = _lcu_process_ids()
    except (OSError, RuntimeError):
        ids = None
    _pt_cache['process_probe_at'] = now
    _pt_cache['process_probe_ids'] = ids
    if ids is not None:
        previous = _pt_cache.get('process_last_ids')
        if ids and ids != previous:
            _pt_cache['neg_at'] = 0.0
            _pt_cache['wmi_at'] = 0.0
            _pt_cache['ux_log_at'] = 0.0
            _pt_cache['wmi_empty_streak'] = 0
            _pt_cache['lcu_blocked_reason'] = None
            _pt_cache['lcu_probe_status'] = None
        elif not ids and not _pt_cache.get('league_client_pids'):
            _pt_cache['wmi_empty_streak'] = 0
            _pt_cache['lcu_blocked_reason'] = None
            _pt_cache['lcu_probe_status'] = None
        _pt_cache['process_last_ids'] = ids
    return ids


def lcu_port_token(force=False):
    """优先从 LeagueClient `lockfile` 取 (port, token)（零 PowerShell / 兼容 WeGame 提权），
    仅在 `lockfile` 不可用时回退 WMI 命令行及 `LeagueClientUx.log`。凭据只在本进程内存里，不打印不落盘。"""
    with _pt_lock:
        now = time.time()
        if not force and _pt_cache['pt'] and now - _pt_cache['at'] < 600:
            return _pt_cache['pt']
        clients = _lcu_client_presence(now, force=force)
        has_client = bool(clients) or bool(_pt_cache.get('league_client_pids'))
        if not has_client:
            _pt_cache['lcu_blocked_reason'] = None
            _pt_cache['lcu_probe_status'] = None
            _pt_cache['wmi_empty_streak'] = 0
        retry_after = LCU_RUNNING_NEG_TTL if has_client else NEG_TTL
        if not force and now - _pt_cache['neg_at'] < retry_after:
            return None                  # 客户端存在时较快重试，缺失或未知时维持低开销

        discovered, lockfile_bytes = _inspect_lockfile_candidates(clients)
        wmi_ran_empty = False
        wmi_probe_error = False
        if discovered is None:
            wmi_cooldown = (
                LCU_ELEVATED_WMI_COOLDOWN
                if _pt_cache.get('lcu_blocked_reason') == 'elevated_lockfile_empty'
                else LCU_WMI_COOLDOWN
            )
            wmi_ready = force or (now - _pt_cache.get('wmi_at', float('-inf')) >= wmi_cooldown)
            if wmi_ready:
                _pt_cache['wmi_at'] = now
                try:
                    out = subprocess.run(
                        ['powershell', '-NoProfile', '-Command',
                         "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); Get-CimInstance Win32_Process -Filter \"Name='LeagueClientUx.exe'\" "
                         "| Select-Object -ExpandProperty CommandLine"],
                        capture_output=True, text=True, timeout=5,
                        creationflags=_NO_WINDOW).stdout or ''
                except Exception:
                    # PowerShell/WMI failure must NOT skip low-cost UX log recovery.
                    wmi_probe_error = True
                    out = ''
                if not wmi_probe_error:
                    m = re.search(r'--app-port=(\d+)', out)
                    n = re.search(r'--remoting-auth-token=([\w-]+)', out)
                    if m and n:
                        discovered = (m.group(1), n.group(1))
                    else:
                        wmi_ran_empty = True

        if discovered is None and has_client:
            ux_ready = force or wmi_ran_empty or wmi_probe_error or (now - _pt_cache.get('ux_log_at', float('-inf')) >= LCU_UX_LOG_COOLDOWN)
            if ux_ready:
                _pt_cache['ux_log_at'] = now
                discovered = _lcu_port_token_from_ux_log(clients)

        if not discovered:
            if wmi_probe_error:
                _pt_cache['lcu_probe_status'] = 'probe_error'
            elif has_client and wmi_ran_empty:
                streak = int(_pt_cache.get('wmi_empty_streak') or 0) + 1
                _pt_cache['wmi_empty_streak'] = streak
                # Wait for 2 consecutive empty WMI probes (initial + 10s retry) before declaring
                # elevated_lockfile_empty and escalating to 60s backoff, avoiding false positives during client boot.
                if streak >= 2:
                    _pt_cache['lcu_blocked_reason'] = 'elevated_lockfile_empty'
                    _pt_cache['lcu_probe_status'] = 'elevated_lockfile_empty'
                    log_key = (
                        tuple(sorted(clients or ())),
                        tuple(sorted(_pt_cache.get('league_client_pids') or ())),
                        lockfile_bytes,
                    )
                    if _pt_cache.get('lcu_blocked_logged_key') != log_key:
                        _pt_cache['lcu_blocked_logged_key'] = log_key
                        lf_desc = str(lockfile_bytes) if lockfile_bytes is not None else 'missing'
                        print(
                            f'LCU 连接受限: reason=elevated_lockfile_empty lockfile_bytes={lf_desc} '
                            f'(WMI 探测已退避至 {int(LCU_ELEVATED_WMI_COOLDOWN)}s，改用本地日志与 2999 兜底)',
                            flush=True,
                        )
                else:
                    _pt_cache['lcu_probe_status'] = 'client_starting'
            elif has_client and _pt_cache.get('lcu_probe_status') is None:
                _pt_cache['lcu_probe_status'] = 'client_starting'
            _pt_cache['neg_at'] = now
            if force:
                _pt_cache['pt'] = None
                _pt_cache['at'] = 0.0
            return None
        _pt_cache['lcu_blocked_reason'] = None
        _pt_cache['lcu_probe_status'] = 'ok'
        _pt_cache['wmi_empty_streak'] = 0
        if discovered != _pt_cache['pt']:
            _forget_draft()
        _pt_cache['pt'] = discovered
        _pt_cache['neg_at'] = 0.0
        _pt_cache['at'] = time.time()
        return _pt_cache['pt']


_draft = {'data': None, 'at': 0.0, 'phase': None}
_champ = {'id': None, 'name': None, 'at': 0.0}
_gameflow = {'data': None, 'at': 0.0}
_lobby = {'data': None, 'at': 0.0}
_DRAFT_CLEAR = _PREGAME + ('None', 'TerminatedInError', 'EndOfGame', 'PreEndOfGame', 'WaitingForStats')


def _forget_draft(phase=None):
    _draft.update(data=None, at=0.0, phase=phase)
    _champ.update(id=None, name=None, at=0.0)
    _gameflow.update(data=None, at=0.0)
    _lobby.update(data=None, at=0.0)


def lcu_gameflow_session(min_gap=1.5, timeout=1.0):
    """Strictly read-only GET /lol-gameflow/v1/session (cached)."""
    now = time.time()
    if _gameflow['data'] is not None and now - _gameflow['at'] < min_gap:
        return _gameflow['data']
    pt = lcu_port_token()
    if not pt:
        _gameflow.update(data=None, at=now)
        return None
    port, token = pt
    auth = base64.b64encode(f'riot:{token}'.encode()).decode()
    req = urllib.request.Request(
        f'https://127.0.0.1:{port}/lol-gameflow/v1/session',
        headers={'Authorization': 'Basic ' + auth})
    try:
        with _OPENER.open(_local(req), timeout=timeout) as response:
            data = json.load(response)
        _pt_cache.pop('gameflow_timeout_port', None)
        _gameflow.update(data=data if isinstance(data, dict) else None, at=now)
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError) as e:
        _endpoint_failure(port, e, now, 'gameflow')
        _gameflow.update(data=None, at=now)
    return _gameflow['data']


def lcu_lobby_info(min_gap=2.0, timeout=0.8):
    """Strictly read-only local loopback GET /lol-lobby/v2/lobby (cached).

    HTTP 404 (not in a lobby) returns None silently without triggering credential rediscovery.
    """
    now = time.time()
    if _lobby['at'] > 0.0 and now - _lobby['at'] < min_gap:
        return _lobby['data']
    pt = lcu_port_token()
    if not pt:
        _lobby.update(data=None, at=now)
        return None
    port, token = pt
    auth = base64.b64encode(f'riot:{token}'.encode()).decode()
    req = urllib.request.Request(
        f'https://127.0.0.1:{port}/lol-lobby/v2/lobby',
        headers={'Authorization': 'Basic ' + auth})
    try:
        with _OPENER.open(_local(req), timeout=timeout) as response:
            data = json.load(response)
        _pt_cache.pop('lobby_timeout_port', None)
        _lobby.update(data=data if isinstance(data, dict) else None, at=now)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            _pt_cache.pop('lobby_timeout_port', None)
            _lobby.update(data=None, at=now)
            return None
        _endpoint_failure(port, e, now, 'lobby')
        _lobby.update(data=None, at=now)
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError) as e:
        _endpoint_failure(port, e, now, 'lobby')
        _lobby.update(data=None, at=now)
    return _lobby['data']


def _log_queue_info():
    """Return local LeagueClient.log queue/mode metadata when LCU HTTP is unavailable."""
    from ranked_counter import RANKED_QUEUES, is_ranked_test_metadata
    qid = _client_log.queue_id
    gmode = _client_log.game_mode
    is_custom = _client_log.is_custom_game
    mid = _client_log.map_id
    if qid is None and not gmode and is_custom is None and mid is None:
        return {}
    info = {
        'queueId': qid,
        'gameMode': gmode,
        'isCustomGame': is_custom if isinstance(is_custom, bool) else None,
        'mapId': mid if (type(mid) is int and mid > 0) else None,
        'isRanked': qid in RANKED_QUEUES,
        'isRankedTest': is_ranked_test_metadata(
            queue_id=qid, game_mode=gmode, is_custom_game=is_custom, map_id=mid,
        ),
    }
    return info


def lcu_queue_info(min_gap=1.5, timeout=1.0):
    """Return normalized queue/mode metadata from local read-only gameflow (+ lobby fallback)."""
    from ranked_counter import queue_metadata
    session = lcu_gameflow_session(min_gap=min_gap, timeout=timeout)
    info = queue_metadata(session)
    phase = _pt_cache.get('phase')
    needs_lobby = (
        session is None
        or (not info.get('isRanked') and not info.get('isRankedTest')
            and (phase in _PREGAME or info.get('queueId') in (None, 0, -1)))
    )
    if needs_lobby:
        lobby = lcu_lobby_info(min_gap=max(min_gap, 2.0) if min_gap > 0 else 0.0, timeout=min(timeout, 0.8))
        if lobby is not None:
            info = queue_metadata(session, lobby_session=lobby)
    if (info.get('queueId') is None and not info.get('gameMode')
            and info.get('isCustomGame') is None and phase is None):
        log_info = _log_queue_info()
        if log_info:
            return log_info
    return info


def _endpoint_failure(port, error, now, stage):
    """Handle an expired local endpoint without rediscovering on every tick.

    Windows may report a silent old loopback port as a timeout. Require two
    consecutive failures on the same request before discarding a cached port.
    """
    reason = getattr(error, 'reason', error)
    timeout_key = stage + '_timeout_port'
    repeated_timeout = isinstance(reason, TimeoutError) and _pt_cache.get(timeout_key) == port
    _pt_cache[timeout_key] = port if isinstance(reason, TimeoutError) else None
    refused = (isinstance(reason, ConnectionRefusedError) or
               isinstance(reason, OSError) and
               (reason.errno in (errno.ECONNREFUSED, 10061) or getattr(reason, 'winerror', None) == 10061))
    unauthorized = isinstance(error, urllib.error.HTTPError) and error.code in (401, 403)
    if not (refused or unauthorized or repeated_timeout):
        return
    _forget_draft()
    _pt_cache['phase'] = None
    if (port != _pt_cache.get('refused_port') or
            now - _pt_cache.get('refused_at', 0.0) >= LCU_REFUSED_REDISCOVER_INTERVAL):
        # Preserve the negative-cache throttle when no client is running, but
        # an earlier negative result must not suppress this first rediscovery.
        _pt_cache.update(pt=None, at=0.0, neg_at=0.0, wmi_at=0.0, refused_port=port, refused_at=now)


def _parse_draft(s,initial_choices=None):
    """把 /lol-champ-select/v1/session 压成不含玩家名字的三段结构。"""
    cell = s.get('localPlayerCellId')
    has_local_cell = type(cell) is int and cell >= 0
    team, me = [], None
    for m in s.get('myTeam') or []:
        cid = m.get('championId')
        try:
            cid = int(cid) if cid else None
        except (TypeError, ValueError):
            cid = None
        item = {'cellId': m.get('cellId'), 'championId': cid if cid and cid > 0 else None,
                'isSelf': has_local_cell and type(m.get('cellId')) is int and m['cellId'] == cell}
        if item['isSelf']:
            me = item
        team.append(item)
    bench = []
    for b in s.get('benchChampions') or []:
        try:
            if b.get('championId'):
                bench.append(int(b['championId']))
        except (TypeError, ValueError):
            pass
    result={'selfChampionId': (me or {}).get('championId'), 'bench': bench, 'team': team}
    if any(isinstance(enemy,dict) and enemy.get('championId') for enemy in s.get('theirTeam') or []):
        result['opponentsVisible'] = True
    if s.get('allowSubsetChampionPicks') is True:
        own_actions=[a for group in s.get('actions',[]) for a in group
                     if has_local_cell and a.get('actorCellId')==cell and a.get('type')=='pick']
        pending=not any(a.get('completed') is True for a in own_actions)
        result['initialSelectionPending']=pending
        result['initialChoices']=validate_initial_choices(initial_choices) if pending else []
        if pending:
            result['selfChampionId']=None
            for member in team:
                if member['isSelf']:member['championId']=None
    return result


_client_log = DraftLog(_parse_draft)


def validate_initial_choices(value):
    if not isinstance(value,list) or not 2<=len(value)<=3:return []
    if not all(type(v) is int and 0<v<2**31 for v in value):return []
    return value if len(set(value))==len(value) else []


def lcu_draft(min_gap=1.0, timeout=1.0):
    """选人阶段的整份 draft：本人已选 + 替补席 + 队友(只留 cellId/championId)。

    一次响应复用：同一个 min_gap 窗口内多次调用只发一次请求。
    Lobby/None/结束阶段立刻清空，绝不复用上一局；GameStart 沿用同一局的缓存。
    """
    now = time.time()
    ph = lcu_phase()
    if ph in _DRAFT_CLEAR:
        _forget_draft(ph)
        return None
    if ph == 'GameStart':
        _draft['phase'] = ph
        return _draft['data']
    if ph != 'ChampSelect':
        return _draft['data']
    if _draft['data'] is not None and now - _draft['at'] < min_gap:
        return _draft['data']
    pt = lcu_port_token()
    if not pt:
        _forget_draft()
        return None
    port, token = pt
    auth = base64.b64encode(('riot:' + token).encode()).decode()
    req = urllib.request.Request(
        f'https://127.0.0.1:{port}/lol-champ-select/v1/session',
        headers={'Authorization': 'Basic ' + auth})
    try:
        with _OPENER.open(_local(req), timeout=timeout) as r:
            raw = json.load(r)
        parsed = _parse_draft(raw)
        _pt_cache.pop('session_timeout_port', None)
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError) as e:
        _endpoint_failure(port, e, now, 'session')
        # A missing or malformed session cannot confirm the previously
        # observed player, even if gameflow is still in ChampSelect.
        _forget_draft()
        return None
    if parsed.get('initialSelectionPending'):
        # The initial ARAM Champion Cards are a distinct API, not bench heroes
        # or the temporarily assigned champion behind the selection modal.
        try:
            req=urllib.request.Request(f'https://127.0.0.1:{port}/lol-lobby-team-builder/champ-select/v1/subset-champion-list',
                    headers={'Authorization':'Basic '+auth})
            with _OPENER.open(_local(req),timeout=timeout) as response:choices=json.load(response)
            parsed=_parse_draft(raw,choices)
            _pt_cache.pop('choices_timeout_port', None)
        except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError) as e:
            _endpoint_failure(port, e, now, 'choices')
            # Keep a truthful pending state instead of the background hero.
    if not raw.get('allowSubsetChampionPicks') and not raw.get('benchEnabled'):
        qinfo = lcu_queue_info(min_gap=1.5, timeout=timeout)
        if qinfo.get('queueId') is not None:
            parsed['queueId'] = qinfo['queueId']
        if qinfo.get('gameMode'):
            parsed['gameMode'] = qinfo['gameMode']
        if isinstance(qinfo.get('isCustomGame'), bool):
            parsed['isCustomGame'] = qinfo['isCustomGame']
        if type(qinfo.get('mapId')) is int and qinfo['mapId'] > 0:
            parsed['mapId'] = qinfo['mapId']
        if qinfo.get('isRankedTest') is True:
            parsed['isRankedTest'] = True
        if qinfo.get('isRanked') or qinfo.get('isRankedTest'):
            from ranked_counter import parse_bp_session
            bp = parse_bp_session(
                raw,
                queue_id=qinfo.get('queueId'),
                is_ranked_test=bool(qinfo.get('isRankedTest')),
                game_mode=qinfo.get('gameMode'),
                is_custom_game=qinfo.get('isCustomGame'),
                map_id=qinfo.get('mapId'),
            )
            if bp is not None:
                parsed['bp'] = bp
    _draft['data'], _draft['at'], _draft['phase'] = parsed, now, ph
    return _draft['data']


def lcu_champion(min_gap=1.0, timeout=1.0):
    """选人阶段拿「本人已确定的英雄」，避免加载时不知道玩什么。

    只在 ChampSelect/GameStart 里读 /lol-champ-select/v1/session 的
    localPlayerCellId + myTeam[].championId；Lobby/None 立即清空，
    绝不在新一局复用上一局的英雄。
    """
    now = time.time()
    if now - _champ['at'] < min_gap:
        return _champ['id'], _champ['name']
    _champ['at'] = now
    ph = lcu_phase()
    if ph in _DRAFT_CLEAR:
        _forget_draft(ph)
        return None, None
    if ph not in ('ChampSelect', 'GameStart'):
        return _champ['id'], _champ['name']
    pt = lcu_port_token()
    if not pt:
        return _champ['id'], _champ['name']
    port, token = pt
    auth = base64.b64encode(('riot:' + token).encode()).decode()
    req = urllib.request.Request(
        f'https://127.0.0.1:{port}/lol-champ-select/v1/session',
        headers={'Authorization': 'Basic ' + auth})
    try:
        with _OPENER.open(_local(req), timeout=timeout) as r:
            s = json.load(r)
        cid = _parse_draft(s)['selfChampionId']
        _pt_cache.pop('session_timeout_port', None)
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError) as e:
        _endpoint_failure(port, e, now, 'session')
        return _champ['id'], _champ['name']
    if not cid:
        _champ['id'] = _champ['name'] = None
    if cid:
        name = None
        _refresh_champions()
        for en, meta in CHAMPS.items():
            if meta.get('id') == cid:
                name = meta.get('zh')
                break
        _champ['id'], _champ['name'] = cid, name
    return _champ['id'], _champ['name']


def lcu_phase(min_gap=2.0, timeout=1.0):
    """当前 gameflow 阶段 (ChampSelect/GameStart/InProgress/...)，取不到返回 None。"""
    now = time.time()
    if now - _pt_cache['phase_at'] < min_gap:
        return _pt_cache['phase']
    _pt_cache['phase_at'] = now
    pt = lcu_port_token()
    if not pt:
        _pt_cache['phase'] = None
        return None
    port, token = pt
    auth = base64.b64encode(f'riot:{token}'.encode()).decode()
    req = urllib.request.Request(
        f'https://127.0.0.1:{port}/lol-gameflow/v1/gameflow-phase',
        headers={'Authorization': 'Basic ' + auth})
    try:
        with _OPENER.open(_local(req), timeout=timeout) as r:
            _pt_cache['phase'] = json.load(r)
        _pt_cache.pop('phase_timeout_port', None)
        if _pt_cache['phase'] in _DRAFT_CLEAR:
            _forget_draft(_pt_cache['phase'])
    except Exception as e:
        _pt_cache['phase'] = None
        _endpoint_failure(port, e, now, 'phase')
    return _pt_cache['phase']


def _extract_official_member_lanes(members):
    """Extract `{championId: canonical_lane}` from official gameflow/live member rows."""
    if not isinstance(members, list):
        return {}
    try:
        from ranked_counter_data import normalize_lane
    except Exception:
        return {}
    lanes = {}
    for member in members:
        if not isinstance(member, dict):
            continue
        cid = member.get('championId')
        if type(cid) is not int or cid <= 0:
            cid = _champion_key(member)[2]
        if type(cid) is not int or cid <= 0:
            continue
        raw_pos = member.get('position') or member.get('selectedPosition') or member.get('assignedPosition')
        lane = normalize_lane(raw_pos)
        if lane:
            lanes[cid] = lane
    return lanes


def gameflow_roster(session, draft):
    """Use gameflow's disclosed champion IDs only after matching the confirmed draft side."""
    if not isinstance(session, dict) or session.get('phase') not in ('GameStart','InProgress') or not draft:
        return None
    own = draft.get('selfChampionId')
    expected = {player['championId'] for player in draft.get('team', []) if player.get('championId')}
    if not own or own not in expected:
        return None
    data = session.get('gameData') or {}
    raw_teams = [list((data.get(key) or ())[:5]) for key in ('teamOne', 'teamTwo')]
    teams = [[player.get('championId') if isinstance(player, dict) else None for player in raw_team]
             for raw_team in raw_teams]
    if any(len(team) != 5 or any(type(cid) is not int or cid <= 0 for cid in team) for team in teams):
        return None
    candidates = [i for i, team in enumerate(teams) if expected.issubset(team)]
    if len(candidates) == 1:
        index, = candidates
        out = {'allies': teams[index], 'enemies': teams[1 - index]}
        ally_lanes = _extract_official_member_lanes(raw_teams[index])
        enemy_lanes = _extract_official_member_lanes(raw_teams[1 - index])
        if ally_lanes:
            out['allyLanes'] = ally_lanes
        if enemy_lanes:
            out['enemyLanes'] = enemy_lanes
        if ally_lanes or enemy_lanes:
            out['laneSource'] = 'gameflow'
        return out
    return None


def lcu_loading_roster(draft, timeout=.6):
    if not draft or not draft.get('selfChampionId'):
        return None
    credentials = lcu_port_token()
    if not credentials:
        return None
    port, token = credentials
    auth = base64.b64encode(f'riot:{token}'.encode()).decode()
    req = urllib.request.Request(f'https://127.0.0.1:{port}/lol-gameflow/v1/session',
                                 headers={'Authorization': 'Basic ' + auth})
    try:
        with _OPENER.open(_local(req), timeout=timeout) as response:
            return gameflow_roster(json.load(response), draft)
    except (OSError, ValueError, AttributeError, TypeError):
        return None


CONFIRM = 2          # 阵亡确认次数
HEARTBEAT = 5.0      # 心跳间隔（秒）
CHAMP_SELECT = 'champ_select'   # 选人阶段：只报本人，不报队友


# 本机 127.0.0.1 必须直连：系统/环境里的 http(s)_proxy 会把 localhost 也带走，
# 走代理时 2999 与 LCU 都会假失败（表现为「一直 offline」）。
_LOCAL_HOSTS = {'127.0.0.1', 'localhost'}
# 只给本机 Riot 自签证书用：不校验证书，但 URL 由 _local() 卡死在本机回环。
_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """本机 API 不该有 302；一旦有，绝不跟过去——否则 Authorization 会被带到别的主机。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None          # 让 urllib 抛 HTTPError，而不是换站重发


_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),                      # 不吃 http(s)_proxy
    urllib.request.HTTPSHandler(context=_CTX),            # 本机证书放行
    _NoRedirect(),                                        # 302 一律不跟
)


def _local(u):
    """只放行 https + 本机回环 + 不带 userinfo 的 URL；Request 原样返回，保留 Authorization 头。"""
    url = getattr(u, 'full_url', None) or u
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() != 'https':
        raise ValueError('refusing non-https url: ' + parts.scheme)
    if parts.username or parts.password:
        raise ValueError('refusing url with userinfo')
    host = parts.hostname or ''
    if host not in _LOCAL_HOSTS:
        raise ValueError('refusing non-local url: ' + host)
    return u


def fetch(url=URL, timeout=1.2):
    """读一次实时数据。拿不到返回 None（不抛异常，调用方只关心有没有）。"""
    try:
        with _OPENER.open(_local(url), timeout=timeout) as r:
            return json.load(r)
    except Exception:
        return None


def _identity(p):
    """一个玩家可用于比对的全部身份串（不含账号密码，只有公开的召唤师信息）。"""
    if not isinstance(p, dict):
        return set()
    ids = set()
    for k in ('riotId', 'summonerName'):
        v = p.get(k)
        if isinstance(v, str) and v.strip():
            ids.add(v.strip().casefold())
    # 「名字#TAG」拼一份，防止某些版本只给分段字段；
    # 只用裸的 riotIdGameName 会把同名不同标签的陌生人认成自己，所以不单独放进去。
    gn, tl = p.get('riotIdGameName'), p.get('riotIdTagLine')
    if isinstance(gn, str) and isinstance(tl, str) and gn.strip() and tl.strip():
        ids.add(f'{gn.strip()}#{tl.strip()}'.casefold())
    return ids


_ranked_champ_cache = (None, {}, {})

# Lightweight fallback for newest champions when running outside the unpacked seed bundle.
_NEW_CHAMPIONS_FALLBACK = {
    'Ambessa': {'zh': '安蓓萨', 'id': 799},
    'Mel': {'zh': '梅尔', 'id': 800},
    'Yunara': {'zh': '芸阿娜', 'id': 804},
    'Zaahen': {'zh': '亚恒', 'id': 904},
}


def _ranked_champion_fallback(en, cn):
    """Fallback champion lookup from loaded Route 2 ranked-insights snapshot for newly released champions."""
    global _ranked_champ_cache
    try:
        import ranked_data_updater as rdu
        import ranked_insights as ri
        rev = rdu.cache_revision()
        snap = ri.load_insights_snapshot()
    except Exception:
        return None
    cache_key = (rev, id(snap))
    cached_key, by_alias, by_zh = _ranked_champ_cache
    if cached_key != cache_key:
        table = ri.get_champion_name_table(snapshot=snap)
        by_alias = {}
        by_zh = {}
        for cid, meta in table.items():
            alias_raw = meta.get('alias') or ''
            zh_raw = meta.get('zh') or ''
            entry = (alias_raw or None, zh_raw or None, cid)
            if alias_raw:
                norm_a = re.sub(r'[^a-z0-9]', '', alias_raw.casefold())
                if norm_a:
                    by_alias[norm_a] = entry
            if zh_raw:
                by_zh[zh_raw.strip().casefold()] = entry
        _ranked_champ_cache = (cache_key, by_alias, by_zh)
    if not by_alias and not by_zh:
        return None
    if en:
        norm_en = re.sub(r'[^a-z0-9]', '', en.casefold())
        if norm_en in by_alias:
            return by_alias[norm_en]
    if cn:
        norm_cn_alias = re.sub(r'[^a-z0-9]', '', cn.casefold())
        if norm_cn_alias and norm_cn_alias in by_alias:
            return by_alias[norm_cn_alias]
        cn_key = cn.strip().casefold()
        if cn_key in by_zh:
            return by_zh[cn_key]
    return None


_CHAMPION_ALIAS_CANONICAL = {
    'wukong': 'monkeyking',
    'renataglasc': 'renata',
    'nunuwillump': 'nunu',
    'nunuandwillump': 'nunu',
}


def _champion_key(me):
    """把玩家身上的英雄字段解析成 (英文键, 中文名, id)。

    客户端本地化时 championName 是「斯莫德」或称号「暗裔剑魔」，rawChampionName 才是
    `game_character_displayname_Smolder`（或 `Characters/Aatrox`）；先用后者做英文键，
    再用中文短名与 `champion-titles.json` 称号反查兜底。
    """
    _refresh_champions()
    raw = (me or {}).get('rawChampionName') or ''
    en = re.split(r'[_/\\]+', raw.strip())[-1] if isinstance(raw, str) and raw.strip() else ''
    if en in CHAMPS:
        return en, CHAMPS[en]['zh'], CHAMPS[en]['id']

    def alias(value):
        norm = re.sub(r'[^a-z0-9]', '', value.casefold())
        return _CHAMPION_ALIAS_CANONICAL.get(norm, norm)

    def _match_champs_unique_id(text):
        norm = alias(text)
        if not norm:
            return None
        matches = [(key, value) for key, value in CHAMPS.items() if alias(key) == norm]
        if not matches:
            return None
        unique_ids = {meta.get('id') for _, meta in matches if isinstance(meta, dict) and meta.get('id') is not None}
        if len(unique_ids) == 1:
            key, meta = matches[0]
            return key, meta['zh'], meta['id']
        return None

    if en:
        hit = _match_champs_unique_id(en)
        if hit is not None:
            return hit
    cn = ((me or {}).get('championName') or '').strip()
    if cn in CHAMPS:                       # 英文客户端
        return cn, CHAMPS[cn]['zh'], CHAMPS[cn]['id']
    if cn:
        hit = _match_champs_unique_id(cn)
        if hit is not None:
            return hit
    if cn in ZH2ID:                        # 中文客户端短名或称号兜底
        return None, ZH2ID[cn]['zh'], ZH2ID[cn]['id']
    if cn:
        titles = _load_champion_titles_map()
        if titles:
            for t_cid, t_zh in titles.items():
                if t_zh == cn:
                    by_id_meta = next(
                        (meta for meta in CHAMPS.values() if isinstance(meta, dict) and meta.get('id') == t_cid),
                        None,
                    )
                    return None, (by_id_meta['zh'] if by_id_meta else t_zh), t_cid
    ranked_hit = _ranked_champion_fallback(en, cn)
    if ranked_hit is not None:
        return ranked_hit
    for fb_en, fb_meta in _NEW_CHAMPIONS_FALLBACK.items():
        if (en and alias(en) == alias(fb_en)) or (cn and (alias(cn) == alias(fb_en) or cn == fb_meta['zh'])):
            return fb_en, fb_meta['zh'], fb_meta['id']
    return (en or cn or None), None, None



def _inventory_ids(me):
    """Only the positively matched player. Missing or malformed is not an empty bag."""
    rows = me.get('items')
    if not isinstance(rows, list):
        return None
    result = []
    for row in rows:
        if not isinstance(row, dict):
            return None
        ident, count = row.get('itemID'), row.get('count', 1)
        if type(ident) is not int or ident <= 0 or type(count) is not int or not 1 <= count <= 99:
            return None
        result.extend([ident] * count)
    return result


def _held_coverage(active, me):
    """海克斯清单的可得性说明（只报事实，不猜）。

    2999 的 activePlayer.fullRunes 实测是空对象 {}，allPlayers[].runes 为 null，
    events 里也没有海克斯相关事件，因此**没有任何字段能给出「本局已选 4 张」**。
    即使 fullRunes 将来有内容，那也是常规符文（基石/系别/碎片），不是海克斯强化，
    不能当已选强化用。所以 complete 恒为 False，直到有别的可信来源。
    """
    fr = (active or {}).get('fullRunes')
    fr_empty = not (isinstance(fr, dict) and any(fr.values()))
    pr = (me or {}).get('runes')
    return {'complete': False, 'known': [], 'source': 'lcu2999',
            'evidence': 'activePlayer.fullRunes=%s; allPlayers[].runes=%s; 2999 无 augment 字段'
                        % ('{}' if fr_empty else 'non-empty(常规符文, 非海克斯)', 'null' if pr is None else 'set')}


def _loading_roster(players, me, *, own_first=False):
    own_team = me.get('team')
    if own_team not in ('ORDER', 'CHAOS'):
        return None
    teams = {'allies': [], 'enemies': []}
    ally_members, enemy_members = [], []
    for player in players:
        team = player.get('team')
        if team in ('ORDER', 'CHAOS'):
            side = 'allies' if team == own_team else 'enemies'
            if len(teams[side]) < 5:
                cid_val = _champion_key(player)[2]
                if cid_val is None and type(player.get('championId')) is int and player['championId'] > 0:
                    cid_val = player['championId']
                teams[side].append(cid_val)
                (ally_members if side == 'allies' else enemy_members).append(player)
    # Live Client groups the physical loading rows by ORDER (top) and CHAOS
    # (bottom). Keep that order separate from the sidebars' local-player sides.
    # LCU's gameflow roster exposes membership before the cards have a column order.
    columns = {side: row for side, row in teams.items() if len(row) == 5}
    if own_first and 'allies' in columns:
        allies = columns['allies']
        loading_first = _champion_key(me)[2]
        # Give the local hero a stable position in the event's input row,
        # even when the API moves that entry into gameplay order. In KIWI
        # this is only a canonical order: the loading HUD reads the native
        # gold name to place the local card at its physical column.
        if loading_first and allies.count(loading_first) == 1:
            columns['allies'] = teams['allies'] = [
                loading_first, *(hero for hero in allies if hero != loading_first)
            ]
            teams['localCardRow'] = 0 if own_team == 'ORDER' else 1
        else:
            del columns['allies']
    elif not own_first:
        # Summoner's Rift / Ranked loading cards are physically arranged left-to-right
        # in canonical lane order (TOP, JUNGLE, MIDDLE, BOTTOM, UTILITY). Sort by
        # live 2999 `position` when available so post-swap `allPlayers` lobby order
        # never scrambles the loading-screen columns!
        try:
            from ranked_counter_data import CANONICAL_LANES, normalize_lane
        except Exception:
            CANONICAL_LANES, normalize_lane = None, None
        if CANONICAL_LANES and normalize_lane:
            lane_idx_map = {ln: i for i, ln in enumerate(CANONICAL_LANES)}
            for side, members_list in (('allies', ally_members), ('enemies', enemy_members)):
                if side not in columns or len(members_list) != 5:
                    continue
                pos_list = [normalize_lane(m.get('position')) for m in members_list]
                known = [p for p in pos_list if p in lane_idx_map]
                if len(known) >= 3:
                    slots = [None] * 5
                    unassigned = []
                    for cid_val, pos_val in zip(columns[side], pos_list):
                        if pos_val in lane_idx_map and slots[lane_idx_map[pos_val]] is None:
                            slots[lane_idx_map[pos_val]] = cid_val
                        else:
                            unassigned.append(cid_val)
                    empty_idx = [i for i in range(5) if slots[i] is None]
                    for cid_val, target_i in zip(unassigned, empty_idx):
                        slots[target_i] = cid_val
                    columns[side] = slots
    if columns:
        sides = ('allies', 'enemies') if own_team == 'ORDER' else ('enemies', 'allies')
        teams['cardRows'] = [columns.get(side, [None] * 5) for side in sides]
    ally_lanes = _extract_official_member_lanes(ally_members)
    enemy_lanes = _extract_official_member_lanes(enemy_members)
    if ally_lanes:
        teams['allyLanes'] = ally_lanes
    if enemy_lanes:
        teams['enemyLanes'] = enemy_lanes
    if ally_lanes or enemy_lanes:
        teams['laneSource'] = 'live_2999'
    return teams


def _fill_one_loading_slot(row, prior_teams):
    if len(row) != 5 or row.count(None) != 1:
        return row
    present = set(row) - {None}
    if len(present) != 4:
        return row
    # A full roster from this match can identify the sole missing member.
    # Its list order conveys no information about loading-screen columns.
    missing = set()
    for team in prior_teams:
        members = set(team)
        if len(members) == 5 and None not in members and present < members:
            missing.update(members - present)
    if len(missing) != 1:
        return row
    hero, = missing
    return [hero if cid is None else cid for cid in row]


def _merge_loading_rows(prior, current, conflicts):
    rows = []
    for line, (old_row, new_row) in enumerate(zip(prior, current, strict=True)):
        row = []
        for column, (old, new) in enumerate(zip(old_row, new_row, strict=True)):
            if old is not None and new is not None and old != new:
                conflicts.add((line, column))
            row.append(new if new is not None else old)
        # A hero appearing elsewhere while their old slot is unreadable is
        # also a conflict. Avoid painting their reading twice.
        for column, hero in enumerate(row):
            if hero is not None and row.count(hero) > 1:
                conflicts.add((line, column))
        rows.append([hero if (line, column) not in conflicts else None
                     for column, hero in enumerate(row)])
    return rows


def sample_of(raw):
    """从 allgamedata 里抽最小样本。

    身份：只用 activePlayer 的 riotId / (riotIdGameName#riotIdTagLine) / summonerName
    去 allPlayers 里严格比对；**匹配不到就是 unknown，绝不拿 allPlayers[0] 冒充本人**。
    英雄：activePlayer 不带 championName，所以取本人那条的 rawChampionName 解析。
    """
    if not raw:
        return None
    active = raw.get('activePlayer') or {}
    players = raw.get('allPlayers') or []
    mine = _identity(active)
    me = None
    if mine:
        for p in players:
            if _identity(p) & mine:
                me = p
                break
    # 匹配不到就是 unknown（不退回第一个玩家）
    me = me or {}

    game = raw.get('gameData') or {}
    champ_en, champ_zh, champ_id = _champion_key(me)
    level = me.get('level') or active.get('level')
    is_dead = me.get('isDead')
    if is_dead is None:
        is_dead = active.get('isDead')
    respawn = me.get('respawnTimer')
    if respawn is None:
        respawn = active.get('respawnTimer')
    raw_map = game.get('mapNumber')
    if type(raw_map) is not int or raw_map <= 0:
        raw_map = game.get('mapId')
    map_id = raw_map if type(raw_map) is int and raw_map > 0 else None
    my_team_raw = str(me.get('team') or '').upper()
    my_team = my_team_raw if my_team_raw in ('ORDER', 'CHAOS') else None
    sample = {
        't': game.get('gameTime'),
        'gameMode': game.get('gameMode'),
        'mapId': map_id,
        'hero': champ_zh,                 # 中文名；解析不到为 None（unknown）
        'heroId': champ_id,
        'heroEn': champ_en,
        'myTeam': my_team,
        'level': level,
        'isDead': bool(is_dead),
        'respawn': respawn,
        'inventoryIds': _inventory_ids(me),
        'heldCoverage': _held_coverage(active, me),
    }
    if isinstance(sample['t'], (int, float)) and 0 <= sample['t'] < 1:
        roster = _loading_roster(players, me, own_first=sample['gameMode'] == 'KIWI')
        if roster:
            sample['loadingRoster'] = roster
    return sample


class StateMachine:
    """纯状态机：喂样本，出事件。不发请求、不写文件，方便测试。"""

    def __init__(self):
        self.state = OFFLINE
        self._dead_hits = 0
        self.phase = None          # loading / waiting（LCU 阶段给的旁证），None 表示没有
        self.known_hero = (None, None)   # (championId, 中文名)，选人阶段由 LCU 确认
        self.draft = None                # 本局已确认的 draft（只限同一局；离开即清）
        self.loading_roster = None
        self._loading_column_conflicts = set()

    def feed(self, s):
        """s = sample_of(...) 的结果或 None。返回事件列表 [(kind, payload)]。"""
        events = []
        if s is None and self.phase in (LOADING, WAITING):
            if self.phase == WAITING and self.state in (IN_GAME, DEATH):
                return events
            # 2999 还没就绪, 但客户端阶段说对局正在进行: 只标「加载中/等待数据」, 不冒充已识别
            cid, cname = self.known_hero or (None, None)
            payload = {'state': self.phase, 't': None, 'hero': cname, 'heroId': cid}
            if self.draft:
                payload['draft'] = self.draft
            if self.loading_roster:
                payload['loadingRoster'] = self.loading_roster
            if self.state != self.phase:
                self.state = self.phase
                events.append(('state', payload))
            else:
                events.append(('tick', payload))
            return events

        if s is None:
            self._dead_hits = 0
            if self.state != OFFLINE:
                self.state = OFFLINE
                events.append(('state', {'state': OFFLINE, 't': None}))
            return events

        # The live API can answer while the loading screen still owns the game:
        # observed gameTime stayed at 0.0278 for ten seconds. Readable != started.
        clock=s.get('t')
        if (not s.get('isDead') and isinstance(clock,(int,float)) and 0<=clock<1
                and self.state in (OFFLINE,CHAMP_SELECT,LOADING,WAITING)):
            payload={'state':WAITING,'t':clock,'hero':s.get('hero'),'heroId':s.get('heroId'),
                     'level':s.get('level'),'gameMode':s.get('gameMode')}
            if s.get('myTeam') in ('ORDER', 'CHAOS'):
                payload['myTeam'] = s['myTeam']
            if type(s.get('mapId')) is int and s['mapId'] > 0:
                payload['mapId'] = s['mapId']
            if self.draft:payload['draft']=self.draft
            roster = s.get('loadingRoster')
            previous = self.loading_roster or {}
            previous_rows = previous.get('cardRows')
            current_rows = (roster or {}).get('cardRows')
            if current_rows:
                sides = ('allies', 'enemies')
                prior_teams = tuple(previous.get(side, ()) for side in sides)
                roster = dict(roster, **{side: _fill_one_loading_slot(roster[side], (members,))
                                         for side, members in zip(sides, prior_teams, strict=True)})
                if previous_rows:
                    current_rows = _merge_loading_rows(previous_rows, current_rows,
                                                       self._loading_column_conflicts)
                else:
                    self._loading_column_conflicts.clear()
                    current_rows = [_fill_one_loading_slot(row, prior_teams) for row in current_rows]
                roster['cardRows'] = current_rows
                for lane_key in ('allyLanes', 'enemyLanes'):
                    merged_lanes = dict(previous.get(lane_key) or {})
                    merged_lanes.update(roster.get(lane_key) or {})
                    if merged_lanes:
                        roster[lane_key] = merged_lanes
                if not roster.get('laneSource') and previous.get('laneSource'):
                    roster['laneSource'] = previous['laneSource']
                self.loading_roster = roster
            elif roster and not previous_rows:
                self.loading_roster = roster
            if self.loading_roster:
                payload['loadingRoster'] = self.loading_roster
            kind='tick' if self.state==WAITING else 'state'
            self.state=WAITING
            return [(kind,payload)]

        if s['isDead']:
            self._dead_hits += 1
        else:
            self._dead_hits = 0

        want = DEATH if self._dead_hits >= CONFIRM else IN_GAME
        payload = {'state': want, 't': s.get('t'), 'hero': s.get('hero'), 'heroId': s.get('heroId'),
                   'level': s.get('level'), 'gameMode': s.get('gameMode')}
        if s.get('myTeam') in ('ORDER', 'CHAOS'):
            payload['myTeam'] = s['myTeam']
        if type(s.get('mapId')) is int and s['mapId'] > 0:
            payload['mapId'] = s['mapId']
        if self.draft:
            payload['draft'] = self.draft
        if 'inventoryIds' in s:
            payload['inventoryIds'] = s['inventoryIds']
        if s.get('heldCoverage') is not None:
            payload['heldCoverage'] = s.get('heldCoverage')
        if want == DEATH:
            r = s.get('respawn')
            payload['respawn'] = round(float(r), 1) if isinstance(r, (int, float)) else None
        if want != self.state:
            self.state = want
            events.append(('state', payload))
        else:
            events.append(('tick', payload))
        return events


def champ_select_payload(now=None):
    """选人阶段的事件：本人英雄（LCU 的 localPlayerCellId -> myTeam[].championId）。

    换英雄立刻变；取不到就是 None（unknown 占位），绝不拿队友顶替。不在选人阶段返回 None。
    """
    # The ordinary two-second gameflow cache can miss most of a short pick.
    # The state worker is independent of foreground focus.
    previous = _pt_cache.get('phase')
    fast = previous in _PREGAME or previous in (None, 'None', 'ChampSelect')
    phase = lcu_phase(min_gap=_DRAFT_POLL if fast else 2.0)
    source = 'lcu-champ-select'
    _pt_cache['log_phase'] = None
    if phase == 'ChampSelect':
        d = lcu_draft(min_gap=_DRAFT_POLL)
        if d is None:
            # Transient LCU timeout fallback: reuse client log only when live LCU draft failed.
            ux = _lcu_client_presence(time.time())
            _client_log.poll(_pt_cache.get('league_client_pids'), ux)
            _pt_cache['log_phase'] = _client_log.phase
            if _client_log.phase == 'ChampSelect' and _client_log.draft:
                d = dict(_client_log.draft)
                source = 'client-log-champ-select'
                if 'bp' not in d and _client_log.last_session is not None:
                    raw_sess = _client_log.last_session
                    if not raw_sess.get('allowSubsetChampionPicks') and not raw_sess.get('benchEnabled'):
                        qinfo = lcu_queue_info(min_gap=1.5, timeout=0.6)
                        if qinfo.get('queueId') is not None:
                            d['queueId'] = qinfo['queueId']
                        if qinfo.get('gameMode'):
                            d['gameMode'] = qinfo['gameMode']
                        if isinstance(qinfo.get('isCustomGame'), bool):
                            d['isCustomGame'] = qinfo['isCustomGame']
                        if type(qinfo.get('mapId')) is int and qinfo['mapId'] > 0:
                            d['mapId'] = qinfo['mapId']
                        if qinfo.get('isRanked') or qinfo.get('isRankedTest'):
                            from ranked_counter import parse_bp_session
                            bp = parse_bp_session(
                                raw_sess,
                                queue_id=qinfo.get('queueId'),
                                is_ranked_test=bool(qinfo.get('isRankedTest')),
                                game_mode=qinfo.get('gameMode'),
                                is_custom_game=qinfo.get('isCustomGame'),
                                map_id=qinfo.get('mapId'),
                            )
                            if bp is not None:
                                d['bp'] = bp
    elif phase is None:
        ux = _lcu_client_presence(time.time())
        _client_log.poll(_pt_cache.get('league_client_pids'), ux)
        _pt_cache['log_phase'] = _client_log.phase
        if _client_log.phase != 'ChampSelect' or not _client_log.draft:
            return None
        d = _client_log.draft
        source = 'client-log-champ-select'
    elif phase in _PREGAME:
        _client_log.clear_draft()
        return None
    else:
        _client_log.reset()
        return None
    cid = (d or {}).get('selfChampionId')
    cname = None
    _refresh_champions()
    for _en, _meta in CHAMPS.items():
        if cid is not None and _meta.get('id') == cid:
            cname = _meta.get('zh')
            break
    ps = {'state': CHAMP_SELECT, 't': None, 'wall': round(now if now is not None else time.time(), 3),
          'hero': cname, 'heroId': cid, 'level': None, 'respawn': None,
          'source': source}
    if d is not None:
        ps['draft'] = d
        if d.get('queueId') is not None:
            ps['queueId'] = d['queueId']
        if d.get('gameMode'):
            ps['gameMode'] = d['gameMode']
        if isinstance(d.get('isCustomGame'), bool):
            ps['isCustomGame'] = d['isCustomGame']
        if type(d.get('mapId')) is int and d['mapId'] > 0:
            ps['mapId'] = d['mapId']
        if d.get('isRankedTest') is True:
            ps['isRankedTest'] = True
        bp = d.get('bp')
        if isinstance(bp, dict) and 'anonymous' in bp:
            ps['draftAnonymous'] = bool(bp['anonymous'])
        if isinstance(bp, dict) and bp.get('isRankedTest') is True:
            ps['isRankedTest'] = True
    _champ.update(id=cid, name=cname, at=ps['wall'])
    return ps


class ChampSelectTracker:
    """只在「换了英雄」或「刚进选人」时放行一次，避免同一英雄刷屏。

    离开选人阶段会清空，下次进来重新发。
    """

    def __init__(self):
        self.key = None
        self.draft = None
        self.source = None

    def poll(self, now=None):
        p = champ_select_payload(now)
        if p is None:
            self.key = None
            self.draft = None
            return None
        self.draft = p.get('draft')
        self.source = p['source']
        d = p.get('draft') or {}
        bp = d.get('bp')
        bp_key = None
        if isinstance(bp, dict):
            bp_key = (
                bp.get('queueId'),
                bp.get('isRanked'),
                bp.get('isRankedTest'),
                bp.get('anonymous'),
                bp.get('hasPendingBans'),
                tuple(bp.get('bans') or ()),
                tuple((s.get('slot'), s.get('cellId'), s.get('pickOrder'), s.get('championId'), s.get('locked'), s.get('assignedPosition'))
                      for s in (bp.get('myTeam') or ())),
                tuple((s.get('slot'), s.get('cellId'), s.get('pickOrder'), s.get('championId'), s.get('locked'))
                      for s in (bp.get('theirTeam') or ())),
            )
        key = (p['heroId'], p['hero'],
               d.get('initialSelectionPending'),d.get('opponentsVisible'),tuple(d.get('initialChoices') or ()),
               tuple(d.get('bench') or ()),
               tuple((t.get('cellId'), t.get('championId'), t.get('isSelf')) for t in (d.get('team') or ())),
               d.get('queueId'),
               d.get('gameMode'),
               d.get('isCustomGame'),
               d.get('mapId'),
               bp_key,
               self.source)
        if key == self.key:
            return None
        self.key = key
        return p


_QUEUE_TRACKED_PHASES = _PREGAME + ('ChampSelect', 'GameStart', 'InProgress', 'PreEndOfGame', 'EndOfGame', 'WaitingForStats')
_ENDGAME_PHASES = ('PreEndOfGame', 'EndOfGame', 'WaitingForStats')


def resolve_queue_id_for_state(sm_state, lcu_phase_value, last_ranked_queue_id, fetch_queue_info):
    """Resolve active queueId with zero extra in-game polling and EndOfGame continuity.

    Returns (active_queue_id, updated_last_ranked_queue_id).
    """
    active_qid = None
    should_query = sm_state in (LOADING, WAITING, IN_GAME, DEATH) or lcu_phase_value in _QUEUE_TRACKED_PHASES
    if should_query:
        qinfo = fetch_queue_info() or {}
        qid = qinfo.get('queueId')
        if isinstance(qid, int) and qid > 0:
            active_qid = qid
    if active_qid in (420, 440):
        last_ranked_queue_id = active_qid
    elif lcu_phase_value in _ENDGAME_PHASES and active_qid is None and last_ranked_queue_id in (420, 440):
        # Client often clears gameflow queueId right at EndOfGame; preserve last ranked queue for settlement display.
        active_qid = last_ranked_queue_id
    elif lcu_phase_value in ('None',) + _PREGAME and active_qid not in (420, 440):
        last_ranked_queue_id = None
    return active_qid, last_ranked_queue_id


_DISALLOWED_TEST_MODES_GS = frozenset((
    'KIWI', 'ARAM', 'CHERRY', 'ARENA', 'TFT', 'ONEFORALL', 'URF', 'ULTBOOK', 'BRAWL', 'STRAWBERRY',
))


def resolve_session_metadata_for_state(
    sm_state,
    lcu_phase_value,
    last_meta,
    fetch_queue_info,
    *,
    now=None,
    offline_since=None,
    offline_grace_s=SESSION_META_OFFLINE_GRACE_S,
):
    """Resolve active session metadata (`queueId`, `gameMode`, `isCustomGame`, `mapId`, `isRankedTest`)
    with zero extra in-game polling and continuity across 2999 live & EndOfGame phases.

    Distinguishes Python `None` (LCU unavailable / transient gap -> grace-preserved) from
    explicit `'None'` / `'TerminatedInError'` (confirmed idle lobby -> immediately cleared).

    Returns (active_meta_dict, updated_last_meta_dict_or_none).
    """
    from ranked_counter import is_ranked_test_metadata

    prev = dict(last_meta) if isinstance(last_meta, dict) else {}
    in_match_state = sm_state in (LOADING, WAITING, IN_GAME, DEATH)
    should_query = in_match_state or lcu_phase_value in _QUEUE_TRACKED_PHASES
    active = {'queueId': None, 'gameMode': None, 'isCustomGame': None, 'mapId': None, 'isRankedTest': None}

    if should_query:
        qinfo = fetch_queue_info() or {}
        if isinstance(qinfo, dict):
            qid = qinfo.get('queueId')
            if type(qid) is int and qid >= -1:
                active['queueId'] = qid
            gmode = qinfo.get('gameMode')
            if isinstance(gmode, str) and gmode.strip():
                active['gameMode'] = gmode.strip()
            if isinstance(qinfo.get('isCustomGame'), bool):
                active['isCustomGame'] = qinfo['isCustomGame']
            mid = qinfo.get('mapId')
            if type(mid) is int and mid > 0:
                active['mapId'] = mid
            if isinstance(qinfo.get('isRankedTest'), bool):
                active['isRankedTest'] = qinfo['isRankedTest']
            elif is_ranked_test_metadata(
                queue_id=active['queueId'],
                game_mode=active['gameMode'],
                is_custom_game=active['isCustomGame'],
                map_id=active['mapId'],
            ):
                active['isRankedTest'] = True

    def _finalize_merged(base, incoming):
        merged = dict(base)
        for k in ('queueId', 'gameMode', 'isCustomGame', 'mapId', 'isRankedTest'):
            v = incoming.get(k)
            if v is not None:
                merged[k] = v
        prev_mode = str(base.get('gameMode') or '').strip().upper()
        inc_mode = str(incoming.get('gameMode') or '').strip().upper()
        inc_map = incoming.get('mapId')
        eff_map = merged.get('mapId')
        eff_qid = merged.get('queueId')
        explicit_non_sr = (
            inc_mode in _DISALLOWED_TEST_MODES_GS
            or (type(inc_map) is int and inc_map != 11)
        )
        non_sr = (
            explicit_non_sr
            or (type(eff_map) is int and eff_map != 11)
            or (type(eff_qid) is int and eff_qid > 0 and eff_qid != 3140)
        )
        if explicit_non_sr:
            # Explicit KIWI/ARAM/CHERRY or non-SR map cuts off stale ranked carryover (420/440).
            merged['isRankedTest'] = False
            if incoming.get('queueId') is None and merged.get('queueId') in (420, 440):
                merged['queueId'] = None
            if incoming.get('isCustomGame') is None:
                merged['isCustomGame'] = None
        elif non_sr:
            merged['isRankedTest'] = False
        else:
            if prev_mode == 'PRACTICETOOL' and inc_mode == 'CLASSIC':
                merged['gameMode'] = 'PRACTICETOOL'
            if is_ranked_test_metadata(
                queue_id=eff_qid,
                game_mode=merged.get('gameMode'),
                is_custom_game=merged.get('isCustomGame'),
                map_id=eff_map,
            ):
                merged['isRankedTest'] = True
            elif base.get('isRankedTest') is True and merged.get('isCustomGame') is not False:
                merged['isRankedTest'] = True
        return {k: merged.get(k) for k in ('queueId', 'gameMode', 'isCustomGame', 'mapId', 'isRankedTest')}

    has_live_signal = any(active.get(k) is not None for k in ('queueId', 'gameMode', 'isCustomGame', 'mapId'))
    if in_match_state or lcu_phase_value in ('ChampSelect', 'GameStart', 'InProgress'):
        if has_live_signal:
            active = _finalize_merged(prev, active)
            next_last = dict(active)
        elif prev:
            active = {k: prev.get(k) for k in ('queueId', 'gameMode', 'isCustomGame', 'mapId', 'isRankedTest')}
            next_last = dict(prev)
        else:
            next_last = None
    elif lcu_phase_value in _ENDGAME_PHASES:
        active = _finalize_merged(prev, active)
        next_last = dict(active) if any(active.get(k) is not None for k in ('queueId', 'gameMode', 'isCustomGame', 'mapId')) else None
    elif lcu_phase_value in _PREGAME:
        # Returning to lobby clears any previous match's sticky PRACTICETOOL / isRankedTest state.
        if active['isRankedTest'] is None and has_live_signal:
            if is_ranked_test_metadata(
                queue_id=active['queueId'],
                game_mode=active['gameMode'],
                is_custom_game=active['isCustomGame'],
                map_id=active['mapId'],
            ):
                active['isRankedTest'] = True
        next_last = dict(active) if has_live_signal else None
    elif lcu_phase_value is None and sm_state == OFFLINE and prev:
        # LCU unavailable or transient handoff between ChampSelect and 2999:
        # keep last_meta within the grace window instead of wiping queueId=420/440.
        within_grace = (
            offline_since is None
            or now is None
            or (float(now) - float(offline_since)) <= float(offline_grace_s)
        )
        next_last = dict(prev) if within_grace else None
    else:
        # Explicit 'None' / 'TerminatedInError' / expired offline grace -> clear sticky session metadata.
        next_last = None

    return active, next_last


def _apply_session_metadata(payload, meta):
    """Attach LCU session metadata onto an event payload without clobbering richer 2999 values.

    Preserves LCU `PRACTICETOOL` against 2999's generic `'CLASSIC'` and propagates `isRankedTest: True`
    while strictly clearing/blocking it on non-SR modes (`KIWI`/`ARAM`/`mapId != 11`).
    """
    if not isinstance(meta, dict):
        return payload
    out = dict(payload)
    raw_out_mode = str(out.get('gameMode') or '').strip().upper()
    raw_out_map = out.get('mapId')
    is_non_sr = (
        raw_out_mode in _DISALLOWED_TEST_MODES_GS
        or (type(raw_out_map) is int and raw_out_map != 11)
    )
    if is_non_sr:
        # Never carry over stale SR ranked queue (420/440) or nested ranked draft signals into KIWI/ARAM/CHERRY.
        if out.get('queueId') in (420, 440):
            out.pop('queueId', None)
        out.pop('isRankedTest', None)
        if isinstance(out.get('draft'), dict):
            cleaned_draft = dict(out['draft'])
            if cleaned_draft.get('queueId') in (420, 440):
                cleaned_draft.pop('queueId', None)
            if isinstance(cleaned_draft.get('bp'), dict):
                cleaned_bp = dict(cleaned_draft['bp'])
                cleaned_bp['isRanked'] = False
                cleaned_bp.pop('isRankedTest', None)
                cleaned_draft['bp'] = cleaned_bp
            cleaned_draft.pop('isRankedTest', None)
            out['draft'] = cleaned_draft
        return out
    if meta.get('queueId') is not None and 'queueId' not in out:
        out['queueId'] = meta['queueId']
    if isinstance(meta.get('isCustomGame'), bool) and 'isCustomGame' not in out:
        out['isCustomGame'] = meta['isCustomGame']
    if type(meta.get('mapId')) is int and meta['mapId'] > 0 and out.get('mapId') is None:
        out['mapId'] = meta['mapId']
    meta_mode = str(meta.get('gameMode') or '').strip()
    if meta_mode:
        if not out.get('gameMode'):
            out['gameMode'] = meta_mode
        elif meta_mode.upper() == 'PRACTICETOOL' and raw_out_mode == 'CLASSIC' and not is_non_sr:
            out['gameMode'] = 'PRACTICETOOL'
    eff_qid = out.get('queueId') if type(out.get('queueId')) is int else None
    eff_map = out.get('mapId') if type(out.get('mapId')) is int else None
    eff_mode = str(out.get('gameMode') or '').strip().upper()
    eff_non_sr = (
        is_non_sr
        or eff_mode in _DISALLOWED_TEST_MODES_GS
        or (eff_map is not None and eff_map != 11)
        or (eff_qid is not None and eff_qid > 0 and eff_qid != 3140)
    )
    if eff_non_sr:
        out.pop('isRankedTest', None)
    elif meta.get('isRankedTest') is True and out.get('isCustomGame') is not False:
        out['isRankedTest'] = True
    return out


JSONL_ROTATE_MAX_BYTES = 2 * 1024 * 1024


def rotate_jsonl_if_oversized(path, max_bytes=JSONL_ROTATE_MAX_BYTES):
    """Rotate an append-only JSONL file to `.previous.jsonl` at startup when exceeding `max_bytes`."""
    try:
        p = Path(path)
        if p.is_file() and p.stat().st_size > max_bytes:
            backup = p.with_suffix('.previous.jsonl')
            os.replace(p, backup)
            return True
    except OSError:
        pass
    return False


def run(out_path=None, interval=0.4, heartbeat=HEARTBEAT, max_ticks=None):
    metrics=Metrics('state')
    out_path = out_path or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                        'out', 'states.jsonl')
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    rotate_jsonl_if_oversized(out_path)
    sm = StateMachine()
    cst = ChampSelectTracker()
    ticks = 0
    last_write = 0.0
    last_state = None
    last_mode = None
    last_roster = None
    last_inventory = None
    last_lcu_phase = None
    last_queue_id = None
    last_custom = None
    last_map_id = None
    last_ranked_test = None
    last_lcu_blocked = None
    last_session_meta = None
    offline_meta_since = None
    next_roster_poll = 0.0
    print(f'状态识别已启动 -> {out_path}', flush=True)

    def emit(payload, confirmed_lobby=False):
        nonlocal last_write, last_state, last_mode, last_roster, last_inventory
        nonlocal last_lcu_phase, last_queue_id, last_custom, last_map_id, last_ranked_test, last_lcu_blocked
        if payload.get('state') == OFFLINE and not _pt_cache.get('phase') and not _pt_cache.get('log_phase'):
            payload = dict(payload, draftUnavailable=True)
        if confirmed_lobby:
            payload = dict(payload, lobbyConfirmed=True)
        eff_ph = _pt_cache.get('phase') or _pt_cache.get('log_phase')
        if eff_ph and 'lcuPhase' not in payload:
            payload = dict(payload, lcuPhase=eff_ph)
        blocked_reason = lcu_blocked_reason()
        if blocked_reason and 'lcuBlockedReason' not in payload:
            payload = dict(payload, lcuBlockedReason=blocked_reason)
        with open(out_path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(payload, ensure_ascii=False) + '\n')
        last_write, last_state = payload.get('wall') or time.time(), payload.get('state')
        last_mode = payload.get('gameMode')
        last_roster = payload.get('loadingRoster')
        last_inventory = payload.get('inventoryIds')
        last_lcu_phase = payload.get('lcuPhase')
        last_queue_id = payload.get('queueId')
        last_custom = payload.get('isCustomGame')
        last_map_id = payload.get('mapId')
        last_ranked_test = payload.get('isRankedTest')
        last_lcu_blocked = payload.get('lcuBlockedReason')

    while True:
        metrics.flush()
        if max_ticks is not None and ticks >= max_ticks:
            return
        ticks += 1
        now = time.time()

        # 选人优先：换英雄要立刻发，不能等 state 变化
        with metrics.span('lcu_poll'):
            cs = cst.poll(now)
        if cs:
            # Publish the completion time, including slow endpoint discovery.
            cs['wall'] = round(time.time(), 3)
            cs_meta = {
                'queueId': cs.get('queueId'),
                'gameMode': cs.get('gameMode'),
                'isCustomGame': cs.get('isCustomGame') if isinstance(cs.get('isCustomGame'), bool) else None,
                'mapId': cs.get('mapId'),
                'isRankedTest': True if cs.get('isRankedTest') is True else None,
            }
            if any(v is not None for v in cs_meta.values()):
                last_session_meta = cs_meta
            offline_meta_since = None
            emit(cs)
            sm.state = cs['state']
            sm.known_hero = (cs.get('heroId'), cs.get('hero'))
            sm.draft = cs.get('draft')
            sm.loading_roster, next_roster_poll = None, 0.0
            print(f"选人 -> {cs.get('hero') or 'unknown'} (heroId={cs.get('heroId')})", flush=True)
            time.sleep(interval)
            continue
        if cst.key is not None:
            if now-last_write >= heartbeat:
                hb = {'state': CHAMP_SELECT, 't': None, 'wall': round(now, 3),
                      'heroId': cst.key[0], 'hero': cst.key[1],
                      'level': None, 'source': cst.source}
                if cst.draft:
                    hb['draft'] = cst.draft
                    if cst.draft.get('queueId') is not None:
                        hb['queueId'] = cst.draft['queueId']
                    if cst.draft.get('gameMode'):
                        hb['gameMode'] = cst.draft['gameMode']
                    if isinstance(cst.draft.get('isCustomGame'), bool):
                        hb['isCustomGame'] = cst.draft['isCustomGame']
                    if type(cst.draft.get('mapId')) is int and cst.draft['mapId'] > 0:
                        hb['mapId'] = cst.draft['mapId']
                    if cst.draft.get('isRankedTest') is True:
                        hb['isRankedTest'] = True
                    bp_hb = cst.draft.get('bp')
                    if isinstance(bp_hb, dict) and 'anonymous' in bp_hb:
                        hb['draftAnonymous'] = bool(bp_hb['anonymous'])
                    if isinstance(bp_hb, dict) and bp_hb.get('isRankedTest') is True:
                        hb['isRankedTest'] = True
                emit(hb)
            # 还在选人、英雄没换：不落盘，也绝不能往下走去 fetch 发一条 offline
            time.sleep(interval)
            continue

        # cst.poll already queried gameflow. A positive lobby/queue reading
        # while idle rules out an active match, so do not block that worker
        # on port 2999. Unknown phases still probe for mid-game startup.
        ph = _pt_cache.get('phase')
        effective_phase = ph or _pt_cache.get('log_phase')
        idle = sm.state in (OFFLINE, CHAMP_SELECT)
        if idle and effective_phase in _PREGAME:
            metrics.count('pregame_skipped_game_api')
            s = None
        else:
            with metrics.span('game_api'):
                quick = idle and effective_phase in (None, 'None')
                s = sample_of(fetch(timeout=_IDLE_GAME_TIMEOUT) if quick else fetch())
        confirmed_lobby = False
        if s is None:
            confirmed_lobby = effective_phase in _PREGAME or effective_phase in ('EndOfGame', 'PreEndOfGame', 'WaitingForStats')
            sm.phase = LOADING if effective_phase == 'GameStart' else (WAITING if effective_phase == 'InProgress' else None)
            if sm.phase:
                lcu_hero = lcu_champion()
                if lcu_hero != (None, None) or not (sm.known_hero and sm.known_hero != (None, None)):
                    sm.known_hero = lcu_hero
                lcu_d = lcu_draft()
                if lcu_d is not None:
                    sm.draft = lcu_d
            else:
                sm.known_hero = (None, None)
                sm.draft = None
            if not sm.phase:
                sm.loading_roster, next_roster_poll = None, 0.0
            elif now >= next_roster_poll and sm.loading_roster is None:
                sm.loading_roster = lcu_loading_roster(sm.draft)
                next_roster_poll = now + 2
        else:
            sm.phase = None
            if not isinstance(s.get('t'), (int,float)) or s['t'] >= 1:
                sm.loading_roster, next_roster_poll = None, 0.0
        evs = sm.feed(s)
        if sm.state == OFFLINE and effective_phase is None and last_session_meta:
            if offline_meta_since is None:
                offline_meta_since = now
        else:
            offline_meta_since = None
        wrote = False
        active_meta, last_session_meta = resolve_session_metadata_for_state(
            sm.state, effective_phase, last_session_meta,
            lambda: lcu_queue_info(min_gap=5.0, timeout=0.6),
            now=now,
            offline_since=offline_meta_since,
        )
        if last_session_meta is None:
            offline_meta_since = None
        phase_or_queue_changed = (
            (effective_phase != last_lcu_phase)
            or (active_meta.get('queueId') != last_queue_id)
            or (active_meta.get('isCustomGame') != last_custom)
            or (active_meta.get('mapId') != last_map_id)
            or (active_meta.get('gameMode') and active_meta.get('gameMode') != last_mode)
            or ((True if active_meta.get('isRankedTest') is True else None) != last_ranked_test)
            or (lcu_blocked_reason() != last_lcu_blocked)
        )
        for kind, payload in evs:
            fresh = (now - last_write) >= heartbeat
            if (kind == 'state' or fresh or phase_or_queue_changed or payload.get('state') != last_state
                    or payload.get('gameMode') != last_mode
                    or payload.get('inventoryIds') != last_inventory
                    or payload.get('loadingRoster') != last_roster):
                payload = _apply_session_metadata(dict(payload, wall=round(now, 3), source='lcu2999'), active_meta)
                emit(payload, confirmed_lobby)
                wrote = True
                if kind == 'state':
                    print(f"状态 -> {payload['state']}" + (f" (复活 {payload.get('respawn')}s)"
                                                          if payload.get('respawn') else ''), flush=True)
        # 没有事件时也按心跳或 LCU 阶段/队列切换写一行，让下游能实时看到排位大厅/结算状态
        if not wrote and ((now - last_write) >= heartbeat or phase_or_queue_changed):
            payload = _apply_session_metadata(
                {'state': sm.state, 't': None, 'wall': round(now, 3), 'source': 'lcu2999'},
                active_meta,
            )
            if last_mode and sm.state != OFFLINE and not payload.get('gameMode'):
                payload['gameMode'] = last_mode
            emit(payload, confirmed_lobby)
        time.sleep(interval)


def main(out_path=None, interval=0.4, heartbeat=HEARTBEAT, max_ticks=None):
    return run(out_path, interval, heartbeat, max_ticks)


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default=None)
    ap.add_argument('--interval', type=float, default=0.4)
    ap.add_argument('--max-ticks', type=int, default=None, help=argparse.SUPPRESS)
    a = ap.parse_args()
    main(a.out, a.interval, max_ticks=a.max_ticks)

