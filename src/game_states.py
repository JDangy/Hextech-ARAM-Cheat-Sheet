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
import math
import os
import errno
import http.client
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from perf_runtime import loop_progress, Metrics
from event_journal import EventJournal, progress
from live_feed import LiveFeedHealth, champion_id, champion_index, resolve_champion
from league_draft_log import DraftLog, KIWI_QUEUE_IDS, custom_game_flag, ordinary_aram

URL = 'https://127.0.0.1:2999/liveclientdata/allgamedata'
CLOCK_URL = 'https://127.0.0.1:2999/liveclientdata/gamestats'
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
    if not isinstance(CHAMPS, dict) or any(
            not isinstance(row, dict) or type(row.get('id')) is not int or not 0 < row['id'] < 2**31
            or not isinstance(row.get('zh'), str) or not row['zh'] for row in CHAMPS.values()):
        raise ValueError('Invalid champion index')
    ZH2ID = {v['zh']: v for v in CHAMPS.values()}
except (OSError, ValueError, RecursionError):
    CHAMPS = {}
    ZH2ID = {}      # 中文名 -> {zh, id}，客户端本地化 championName 用
_merge_champion_titles_into_zh2id(CHAMPS, ZH2ID)

_bundled_champs = CHAMPS
_champ_revision = None
_champ_retry_at = 0.


def _refresh_champions():
    import data_snapshot
    global CHAMPS, ZH2ID, _champ_revision, _champ_retry_at
    if _champ_retry_at and time.monotonic() < _champ_retry_at:
        return
    try:
        revision, heroes = data_snapshot.worker_catalog('heroes', _champ_revision)
        _champ_retry_at = 0.
        if revision == _champ_revision:
            return
        heroes = heroes or {}
    except FileNotFoundError:
        return
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        # A locked or incomplete snapshot must not take the state loop down.
        # Keep the last complete index. Bound retries across the loading roster.
        _champ_retry_at = time.monotonic() + 2.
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
    _champ_revision = revision


# ---- LCU 阶段：只用来判断「加载中 / 等待对局数据」，不做任何游戏内操作 ----
import base64
from pathlib import Path
import re
import socket
import stat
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
_PHASE_CACHE = 2.
_PREGAME = ('Lobby', 'Matchmaking', 'ReadyCheck')
_IDLE_GAME_TIMEOUT = .15
_IDLE_RECHECK = 2.
_OPTIONAL_TIMEOUT = .25
LOADING, WAITING = 'loading', 'waiting'


def _record_lcu(outcome):
    metrics = _pt_cache.get('request_metrics')
    if metrics is not None:
        metrics.count('lcu_' + outcome)


class _ReadDeferred(OSError):
    """No packet was sent. This is distinct from an unsuccessful request."""


def _retry_after(error):
    # A numeric delay or an HTTP date. Do not retain the response or log its headers.
    value = str((getattr(error, 'headers', None) or {}).get('Retry-After', '')).strip()
    if value and len(value) <= 128:
        if value.isascii() and value.isdigit():
            return min(86400., float(value))
        try:
            from email.utils import parsedate_to_datetime
            stamp = parsedate_to_datetime(value)
            if stamp.tzinfo is not None:
                return max(0., min(86400., stamp.timestamp() - time.time()))
        except (ValueError, TypeError, OverflowError, OSError, IndexError):
            pass
    return 0.


class _ReadPause:
    """Bounded local backoff per route. The next normal tick rechecks readiness."""
    def __init__(self):
        self.failures = 0
        self.until = 0.

    def waiting(self):
        return self.until > 0. and time.monotonic() < self.until

    def failed(self, error, *, optional=False):
        code = error.code if isinstance(error, urllib.error.HTTPError) else None
        overload = code in (429, 503)
        if not overload and not optional:
            self.clear()
            return
        self.failures = min(4, self.failures + 1)
        # Optional reads get one immediate retry on transient errors. Never
        # turn this into a blind retry after explicit throttling or overload.
        if self.failures > 1 or overload:
            delay = min(4., .5 * 2 ** (self.failures - 1))
            self.until = time.monotonic() + max(delay, _retry_after(error) if overload else 0.)

    def clear(self):
        self.failures = 0
        self.until = 0.


def _lcu_json(stage, req, timeout):
    """Count only explicit HTTP attempts, including transport and parse failures."""
    from contextlib import nullcontext
    metrics = _pt_cache.get('request_metrics')
    # All three session consumers read the same path. Failure of the optional
    # initial list must not delay phase, selection, mode or live-game reads.
    key = 'session' if stage in ('launch', 'champion') else stage
    pauses = _pt_cache.setdefault('route_pauses', {})
    pause = pauses.get(key)
    if pause is not None and pause.waiting():
        raise _ReadDeferred()
    try:
        with (metrics.span('lcu_http_' + stage) if metrics is not None else nullcontext()):
            value = _read_local_json(req, timeout)
    except (OSError, http.client.HTTPException, ValueError, RecursionError) as error:
        # A malformed JSON body also consumed an HTTP attempt. Only optional
        # routes slow down on repeated decode failures.
        if pause is None:
            pause = pauses[key] = _ReadPause()
        pause.failed(error, optional=key in ('choices','flow'))
        raise
    pauses.pop(key, None)
    return value


def _lcu_error(error):
    if isinstance(error, _ReadDeferred):
        return 'backoff'
    if isinstance(error, urllib.error.HTTPError) and error.code in (401, 403, 404, 410, 429, 503):
        return 'http_' + str(error.code)
    if isinstance(getattr(error, 'reason', error), PermissionError):
        return 'denied'
    return _feed_error(error)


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
    kernel.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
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
                0x80000000,
                0x00000001 | 0x00000002 | 0x00000004,
                None,
                3,
                0x80,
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


def _lcu_process_ids():
    """Return client UX PIDs, or None if the process snapshot is unavailable."""
    if os.name != 'nt':
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class Entry(ctypes.Structure):
            _fields_ = [('size', wintypes.DWORD), ('usage', wintypes.DWORD),
                        ('pid', wintypes.DWORD), ('heap', ctypes.c_size_t),
                        ('module', wintypes.DWORD), ('threads', wintypes.DWORD),
                        ('parent', wintypes.DWORD), ('priority', wintypes.LONG),
                        ('flags', wintypes.DWORD), ('exe', wintypes.WCHAR * 260)]

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.CreateToolhelp32Snapshot(2, 0)
        if handle == ctypes.c_void_p(-1).value:
            return None
        try:
            entry = Entry()
            entry.size = ctypes.sizeof(entry)
            ok = kernel.Process32FirstW(handle, ctypes.byref(entry))
            if not ok:
                return None
            found, clients, playing = [], [], False
            ux_parent = None
            kernel.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
            own_session, session = wintypes.DWORD(), wintypes.DWORD()
            if not kernel.ProcessIdToSessionId(os.getpid(), ctypes.byref(own_session)):
                return None
            while ok:
                name = entry.exe.lower()
                # Match the session already used by the client query. A second
                # Windows login must neither block ours nor wake our game feed.
                if name in ('leagueclientux.exe', 'leagueclient.exe', 'league of legends.exe'):
                    if not kernel.ProcessIdToSessionId(entry.pid, ctypes.byref(session)):
                        return None  # uncertain ownership; do not assume it belongs to us
                    if session.value == own_session.value:
                        if name == 'leagueclientux.exe':
                            found.append(entry.pid)
                            ux_parent = entry.parent
                        elif name == 'leagueclient.exe':
                            clients.append(entry.pid)
                        else:
                            playing = True
                ok = kernel.Process32NextW(handle, ctypes.byref(entry))
            if ctypes.get_last_error() not in (0, 18):  # ERROR_NO_MORE_FILES
                return None
            pair = None
            if len(found) == len(clients) == 1 and clients[0] == ux_parent:
                pair = (ux_parent, found[0])
            _pt_cache['client_pair'] = pair
            _pt_cache['league_client_pids'] = tuple(sorted(clients))
            _pt_cache['game_process'] = playing
            return tuple(sorted(found))
        finally:
            kernel.CloseHandle(handle)
    except (OSError, AttributeError, ValueError):
        return None


def _lcu_client_presence(now, *, force=False):
    """Probe cheaply and invalidate a negative result when the client appears."""
    if not force and 0 <= now - _pt_cache.get('process_probe_at', float('-inf')) < LCU_PROCESS_PROBE_INTERVAL:
        return _pt_cache.get('process_probe_ids')
    try:
        ids = _lcu_process_ids()
    except (OSError, RuntimeError):
        ids = None
    _pt_cache['process_probe_at'] = now
    _pt_cache['process_probe_ids'] = ids
    if ids is None:
        for key in ('game_process', 'client_pair', 'league_client_pids'):
            _pt_cache.pop(key, None)
    if (_pt_cache.get('registration_owner') is not None
            and _pt_cache['registration_owner'] != _pt_cache.get('client_pair')):
        _pt_cache.pop('registration_owner', None)
        _pt_cache.update(pt=None, at=0., phase=None, phase_at=0., endpoint_owner=None)
        _forget_draft()
    if ids is not None:
        previous = _pt_cache.get('process_last_ids')
        owner = _pt_cache.get('endpoint_owner')
        if 'endpoint_owner' in _pt_cache and _pt_cache.get('pt') and ids != owner:
            _pt_cache.update(pt=None, at=0., phase=None, phase_at=0., endpoint_owner=None)
            _forget_draft()
        if ids and ids != previous:
            _pt_cache.pop('route_pauses', None)
            _pt_cache['neg_at'] = 0.0
            _pt_cache['wmi_at'] = 0.0
            _pt_cache['ux_log_at'] = 0.0
            _pt_cache['wmi_empty_streak'] = 0
            _pt_cache['lcu_blocked_reason'] = None
            _pt_cache['lcu_probe_status'] = None
            _pt_cache.pop('discovery_failures', None)
            _pt_cache.pop('empty_arguments', None)
            _clear_endpoint_errors()
            _clear_phase_errors()
        elif not ids and not _pt_cache.get('league_client_pids'):
            _pt_cache['wmi_empty_streak'] = 0
            _pt_cache['lcu_blocked_reason'] = None
            _pt_cache['lcu_probe_status'] = None
        _pt_cache['process_last_ids'] = ids
    return ids


def _registered_endpoint(pair):
    """Standard LCU registration for one verified local parent + UX pair only.

    Never scan paths, consult environment/configuration, or log file contents.
    A missing, stale, replaced or inaccessible registration is a normal miss.
    """
    if not pair or os.name != 'nt':
        return None
    import ctypes
    from league_draft_log import _client_path
    pid, ux = pair
    try:
        info = _client_path(pid, with_start=True)
        ui = _client_path(ux)
        if not info or not ui:
            return None
        exe, born = info
        if (exe.name.lower() != 'leagueclient.exe' or ui.name.lower() != 'leagueclientux.exe'
                or exe.parent != ui.parent or not exe.is_absolute()
                or not re.fullmatch('[a-zA-Z]:', exe.drive)
                or ctypes.windll.kernel32.GetDriveTypeW(exe.anchor) != 3
                or exe.parent.resolve(strict=True) != exe.parent):
            return None
        path = exe.with_name('lockfile')
        before = path.lstat()
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                or before.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or before.st_mtime_ns < born or not 1 <= before.st_size <= 512):
            return None
        with path.open('rb') as stream:
            if not os.path.samestat(before, os.fstat(stream.fileno())):
                return None
            record = stream.read(513)
        after = path.lstat()
        if (len(record) != before.st_size or before.st_mtime_ns != after.st_mtime_ns
                or not os.path.samestat(before, after)):
            return None
        match = re.fullmatch(rb'LeagueClient:(\d{1,10}):([1-9]\d{0,4}):([\w-]{1,256}):https(?:\r?\n)?', record)
        if match and match[1] == str(pid).encode() and 1024 <= int(match[2]) <= 65535:
            return match[2].decode('ascii'), match[3].decode('ascii')
    except (OSError, ValueError, AttributeError, RuntimeError):
        pass
    return None


def _system_powershell():
    # Even for a Windows-authorized launch, never search the working directory
    # or a user-controlled PATH for the system command interpreter.
    if os.name != 'nt':
        raise OSError('Windows required')
    import ctypes
    folder = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetSystemDirectoryW(folder, len(folder))
    if not 0 < length < len(folder):
        raise OSError('System directory unavailable')
    return os.path.join(folder.value, 'WindowsPowerShell', 'v1.0', 'powershell.exe')


def _discover_endpoint(pair=None, *, registration_only=False):
    """Only the calling state thread may update the cache."""
    if registration_only:
        registered = _registered_endpoint(pair)
        return registered, 'discovery_registered' if registered else 'registration_missing'
    try:
        result = subprocess.run(
            [_system_powershell(), '-NoProfile', '-NonInteractive', '-Command',
             "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
             "try { $sid = [Diagnostics.Process]::GetCurrentProcess().SessionId; "
             "$p = @(Get-CimInstance Win32_Process -Filter \"Name='LeagueClientUx.exe' AND SessionId=$sid\" -ErrorAction Stop); "
             "if ($p.Count -eq 0) { exit 40 }; if ($p.Count -ne 1) { exit 41 }; "
             "if (-not $p[0].CommandLine) { exit 42 }; $p[0].CommandLine } "
             "catch { if ($_.CategoryInfo.Category -eq 'PermissionDenied') { exit 43 }; exit 44 }"],
            # Localized PowerShell diagnostics can use a different code page.
            # Only the ASCII option names and values are consumed.
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            encoding='utf-8', errors='replace', timeout=5,
            creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return None, 'discovery_timeout'
    except PermissionError:
        return None, 'discovery_denied'
    except (OSError, subprocess.SubprocessError):
        return None, 'discovery_failed'
    rc = getattr(result, 'returncode', 0)
    if rc == 42 and pair:
        registered = _registered_endpoint(pair)
        if registered:
            return registered, 'discovery_registered'
    if type(rc) is int and rc != 0:
        return None, {40: 'discovery_no_client', 41: 'discovery_multiple',
                      42: 'discovery_no_arguments', 43: 'discovery_denied'}.get(rc, 'discovery_failed')
    # Never pair the port from one client with another client's token.
    rows = [line for line in (result.stdout or '').splitlines() if line.strip()]
    if len(rows) != 1:
        return None, 'discovery_unavailable'
    if rows[0].count('--app-port=') != 1 or rows[0].count('--remoting-auth-token=') != 1:
        return None, 'discovery_incomplete'
    m = re.search(r'(?:^|[\s"])--app-port=(\d{1,5})(?=[\s"]|$)', rows[0])
    n = re.search(r'(?:^|[\s"])--remoting-auth-token=([\w-]+)(?=[\s"]|$)', rows[0])
    if not (m and n and 0 < int(m.group(1)) <= 65535):
        return None, 'discovery_incomplete'
    return (m.group(1), n.group(1)), 'discovery_ready'


def lcu_port_token(force=False):
    """优先从 LeagueClient `lockfile` 取 (port, token)（零 PowerShell / 兼容 WeGame 提权），
    仅在 `lockfile` 不可用时回退 WMI 命令行及 `LeagueClientUx.log`。凭据只在本进程内存里，不打印不落盘。"""
    with _pt_lock:
        now = time.time()
        if not force and _pt_cache['pt'] and 0 <= now - _pt_cache['at'] < 600:
            return _pt_cache['pt']
        clients = _lcu_client_presence(now, force=force)
        has_client = bool(clients) or bool(_pt_cache.get('league_client_pids'))
        if not has_client:
            _pt_cache['lcu_blocked_reason'] = None
            _pt_cache['lcu_probe_status'] = None
            _pt_cache['wmi_empty_streak'] = 0
        retry_after = LCU_RUNNING_NEG_TTL if has_client else NEG_TTL
        if not force and 0 <= now - _pt_cache['neg_at'] < retry_after:
            return None

        discovered, lockfile_bytes = _inspect_lockfile_candidates(clients)
        outcome = 'discovery_lockfile' if discovered else None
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
                    wmi_probe_error = True
                    out = ''
                if not wmi_probe_error:
                    m = re.search(r'--app-port=(\d+)', out)
                    n = re.search(r'--remoting-auth-token=([\w-]+)', out)
                    if m and n:
                        discovered = (m.group(1), n.group(1))
                        outcome = 'discovery_ready'
                    else:
                        wmi_ran_empty = True

        if discovered is None and has_client:
            ux_ready = force or wmi_ran_empty or wmi_probe_error or (now - _pt_cache.get('ux_log_at', float('-inf')) >= LCU_UX_LOG_COOLDOWN)
            if ux_ready:
                _pt_cache['ux_log_at'] = now
                discovered = _lcu_port_token_from_ux_log(clients)
                if discovered:
                    outcome = 'discovery_ux_log'

        if not discovered:
            if wmi_probe_error:
                _pt_cache['lcu_probe_status'] = 'probe_error'
            elif has_client and wmi_ran_empty:
                streak = int(_pt_cache.get('wmi_empty_streak') or 0) + 1
                _pt_cache['wmi_empty_streak'] = streak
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
        _record_lcu(outcome or 'discovery_ready')
        _pt_cache['lcu_blocked_reason'] = None
        _pt_cache['lcu_probe_status'] = 'ok'
        _pt_cache['wmi_empty_streak'] = 0
        if discovered != _pt_cache['pt']:
            if _pt_cache.get('route_port') != discovered[0]:
                _pt_cache.pop('route_pauses', None)
            _pt_cache['route_port'] = discovered[0]
            _pt_cache.pop('phase_disconnect_port', None)
            _pt_cache.pop('session_disconnect_port', None)
            _clear_phase_errors()
            _forget_draft()
        _pt_cache['pt'] = discovered
        _pt_cache['endpoint_owner'] = clients or None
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
    _draft.pop('queue_id', None)
    _draft.pop('launch_veto', None)
    _champ.update(id=None, name=None, at=0.0)
    _champ.pop('launch_checked', None)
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
        data = _lcu_json('flow', req, timeout)
        _pt_cache.pop('gameflow_timeout_port', None)
        _gameflow.update(data=data if isinstance(data, dict) else None, at=now)
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError, RecursionError) as e:
        _endpoint_failure(port, e, now, 'gameflow')
        _gameflow.update(data=None, at=now)
    return _gameflow['data']


def lcu_lobby_info(min_gap=2.0, timeout=0.8):
    """Strictly read-only local loopback GET /lol-lobby/v2/lobby (cached)."""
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
        data = _lcu_json('lobby', req, timeout)
        _pt_cache.pop('lobby_timeout_port', None)
        _lobby.update(data=data if isinstance(data, dict) else None, at=now)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            _pt_cache.pop('lobby_timeout_port', None)
            _lobby.update(data=None, at=now)
            return None
        _endpoint_failure(port, e, now, 'lobby')
        _lobby.update(data=None, at=now)
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError, RecursionError) as e:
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
    return {
        'queueId': qid,
        'gameMode': gmode,
        'isCustomGame': is_custom if isinstance(is_custom, bool) else None,
        'mapId': mid if (type(mid) is int and mid > 0) else None,
        'isRanked': qid in RANKED_QUEUES,
        'isRankedTest': is_ranked_test_metadata(
            queue_id=qid, game_mode=gmode, is_custom_game=is_custom, map_id=mid,
        ),
    }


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


def _clear_endpoint_errors(stage=None):
    if stage is not None:
        _pt_cache.pop(stage + '_disconnect_port', None)
    if stage is None or stage == _pt_cache.get('refused_stage'):
        for key in ('refused_stage', 'refused_port', 'refused_count', 'rediscover_after'):
            _pt_cache.pop(key, None)


def _clear_phase_errors():
    _pt_cache.pop('phase_retry', None)
    _pt_cache.pop('phase_failures', None)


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
    # Discard a stale loopback connection only after two consecutive losses
    # on the same required route. A final launch check is optional.
    required = stage == 'phase' or (stage == 'session' and _pt_cache.get('phase') == 'ChampSelect')
    lost = (required and not isinstance(error, urllib.error.HTTPError) and
            isinstance(reason, OSError) and
            (isinstance(reason, (ConnectionResetError, ConnectionAbortedError, http.client.RemoteDisconnected))
             or reason.errno in (errno.ECONNRESET, errno.ECONNABORTED, 10053, 10054)
             or getattr(reason, 'winerror', None) in (10053, 10054)))
    lost_key = stage + '_disconnect_port'
    repeated_loss = _pt_cache.pop(lost_key, None) == port and lost
    if lost and not repeated_loss:
        _pt_cache[lost_key] = port
    if not (refused or unauthorized or repeated_timeout or repeated_loss):
        return
    if repeated_loss:
        _record_lcu(stage + '_repeated_disconnect')
    _forget_draft()
    _pt_cache['phase'] = None
    # Always revoke the endpoint. A wait expiring is not evidence the port
    # recovered. Retry once immediately, then wait 5/10/20 s until success.
    repeated = port == _pt_cache.get('refused_port') and stage == _pt_cache.get('refused_stage')
    count = min(4, 1 + _pt_cache.get('refused_count', 0)) if repeated else 1
    delay = LCU_REFUSED_REDISCOVER_INTERVAL * 2 ** (count - 2) if count > 1 else 0.
    _pt_cache.update(pt=None, at=0.0, neg_at=0.0, refused_port=port, refused_stage=stage,
                     refused_count=count, rediscover_after=now + delay)


def _parse_draft(s,initial_choices=None):
    """把 /lol-champ-select/v1/session 压成不含玩家名字的三段结构。"""
    cell = s.get('localPlayerCellId')
    has_local_cell = type(cell) is int and cell >= 0
    team, me = [], None
    for m in s.get('myTeam') or []:
        cid = m.get('championId')
        # Preserve decimal IDs from earlier logs. int(True) and truncating
        # fractions can silently turn malformed sessions into other heroes.
        if isinstance(cid, str) and len(cid) <= 10 and cid.isascii() and cid.isdigit():
            cid = int(cid)
        if type(cid) is not int or not 0 < cid < 2**31:
            cid = None
        item = {'cellId': m.get('cellId'), 'championId': cid,
                'isSelf': has_local_cell and type(m.get('cellId')) is int and m['cellId'] == cell}
        if item['isSelf']:
            if me is not None:
                raise ValueError('ambiguous local player')
            me = item
        team.append(item)
    # Both renderers consume a compact, ordered list. Never shift the next
    # hero into a broken slot. Retain the team and retry on the next session.
    slots = s.get('benchChampions')
    bench = []
    for b in slots if isinstance(slots, list) else ():
        cid = b.get('championId') if isinstance(b, dict) else None
        if type(cid) is not int or not 0 < cid < 2**31 or cid in bench:
            _record_lcu('bench_incomplete')
            bench = []
            break
        bench.append(cid)
    result={'selfChampionId': (me or {}).get('championId'), 'bench': bench, 'team': team}
    if any(isinstance(enemy,dict) and enemy.get('championId') for enemy in s.get('theirTeam') or []):
        result['opponentsVisible'] = True
    if s.get('allowSubsetChampionPicks') is True:
        own_actions=[a for group in s.get('actions',[]) for a in group
                     if has_local_cell and type(a.get('actorCellId')) is int
                     and a['actorCellId']==cell and a.get('type')=='pick']
        pending=not any(a.get('completed') is True for a in own_actions)
        result['initialSelectionPending']=pending
        result['initialChoices']=validate_initial_choices(initial_choices) if pending else []
        if pending:
            result['selfChampionId']=None
            for member in team:
                if member['isSelf']:member['championId']=None
    return result


_LOG_LOADING_TTL = 30.


class _LiveDraftLog(DraftLog):
    """Bridge only a live launch following a pick already shown by this reader."""

    def _clear_phase(self):
        super()._clear_phase()
        self.shown_hero = self.launch_at = None
        self.launch_kiwi = False

    def _consume(self, line, live_at=None):
        # GameStart, InProgress and session deletion can all arrive in one poll.
        # Inspect the actual edge before DraftLog discards the selection.
        before, draft = self.phase, self.draft
        confirmed = self.kiwi_confirmed
        super()._consume(line, live_at)
        if self.phase == before:
            return
        if (before == 'ChampSelect' and self.phase == 'GameStart' and self.shown_hero
                and (draft or {}).get('selfChampionId') == self.shown_hero):
            self.launch_kiwi = confirmed
            self.launch_at = live_at  # None on a startup tail, truncation or stale append.
        elif (before, self.phase) != ('GameStart', 'InProgress'):
            self.launch_at = None
            self.launch_kiwi = False
        self.shown_hero = None

    def loading_phase(self, now):
        if self.launch_at is None or not 0 <= now - self.launch_at < _LOG_LOADING_TTL:
            self.launch_at = None
            return None
        return {'GameStart': LOADING, 'InProgress': WAITING}.get(self.phase)


_client_log = _LiveDraftLog(_parse_draft)


def validate_initial_choices(value):
    if not isinstance(value,list) or not 2<=len(value)<=3:return []
    if not all(type(v) is int and 0<v<2**31 for v in value):return []
    return value if len(set(value))==len(value) else []


def _kiwi_evidence(*records):
    """True only for explicit mode or a verified queue, False for a conflict."""
    confirmed = False
    queue_id = custom = None
    for record in records:
        if not isinstance(record, dict) or ordinary_aram(record):
            return False
        if any(record.get(key) for key in ('isSpectating', 'isSpectator', 'isCoopVsAI', 'isTutorial')):
            return False
        try:
            value = custom_game_flag(record)
        except ValueError:
            return False
        if value is not None:
            if custom is not None and custom is not value:
                return False
            custom = value
        mode = record.get('gameMode')
        qid = record.get('queueId')
        if mode is not None:
            if mode != 'KIWI':
                return False
            confirmed = True
        if qid is not None:
            if type(qid) is not int or qid < 0 or (queue_id is not None and qid != queue_id):
                return False
            queue_id = qid
    # The mode, queue ID and custom flag can be on different records.
    if queue_id in KIWI_QUEUE_IDS:
        if custom is not None and custom is not (queue_id == 3270):
            return False
        confirmed = True
    return True if confirmed else None


def _flow_kiwi(session, phases, *, selection=None):
    if not isinstance(session, dict) or session.get('phase') not in phases:
        return False
    data = session.get('gameData')
    if not isinstance(data, dict):
        return False
    queue = data.get('queue', {})
    if not isinstance(queue, dict):
        return False
    records = (session, data, queue, {'queueId': queue.get('id')})
    if selection is not None:
        # A future queue still requires a matching ID in this flow response.
        if selection.get('queueId') is not None and not any(r.get('queueId') is not None for r in records):
            return False
        records += (selection,)
    return _kiwi_evidence(*records)


def _gameflow_session(timeout=.6):
    credentials = lcu_port_token()
    if not credentials:
        return None
    port, token = credentials
    auth = base64.b64encode(f'riot:{token}'.encode()).decode()
    req = urllib.request.Request(f'https://127.0.0.1:{port}/lol-gameflow/v1/session',
                                 headers={'Authorization': 'Basic ' + auth})
    try:
        return _lcu_json('flow', req, timeout)
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError, RecursionError) as error:
        _record_lcu('flow_' + _lcu_error(error))
        return None


def _launch_draft(phase):
    """Use only the session already checked for this launch; never poll again."""
    if phase == 'GameStart':
        _draft['phase'] = phase
    return _draft['data']


def lcu_draft(min_gap=1.0, timeout=1.0, *, require_kiwi=False):
    """选人阶段的整份 draft：本人已选 + 替补席 + 队友(只留 cellId/championId)。

    一次响应复用：同一个 min_gap 窗口内多次调用只发一次请求。
    Lobby/None/结束阶段立刻清空，绝不复用上一局；GameStart 沿用同一局的缓存。
    """
    now = time.time()
    ph = lcu_phase()
    if ph in _DRAFT_CLEAR:
        _forget_draft(ph)
        return None
    if ph != 'ChampSelect':
        return _launch_draft(ph)
    if _draft['data'] is not None and 0 <= now - _draft['at'] < min_gap:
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
        raw = _lcu_json('session', req, timeout)
        parsed = _parse_draft(raw)
        _pt_cache.pop('session_timeout_port', None)
        _clear_endpoint_errors('session')
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError, RecursionError, OverflowError) as e:
        _record_lcu('session_' + _lcu_error(e))
        _endpoint_failure(port, e, now, 'session')
        # A missing or malformed session cannot confirm the previously
        # observed player, even if gameflow is still in ChampSelect.
        _forget_draft()
        return None
    confirmed = _kiwi_evidence(raw)
    is_aram = bool(raw.get('allowSubsetChampionPicks') or raw.get('benchEnabled'))
    if is_aram:
        if require_kiwi and confirmed is None:
            flow = _gameflow_session(timeout=_OPTIONAL_TIMEOUT)
            confirmed = _flow_kiwi(flow, ('ChampSelect',), selection=raw) if flow is not None else None
        if (parsed.get('initialSelectionPending') and (not require_kiwi or confirmed is True)
                and sum(m.get('isSelf') is True for m in parsed['team']) == 1):
            try:
                req=urllib.request.Request(f'https://127.0.0.1:{port}/lol-lobby-team-builder/champ-select/v1/subset-champion-list',
                        headers={'Authorization':'Basic '+auth})
                parsed['initialChoices'] = validate_initial_choices(
                    _lcu_json('choices', req, min(timeout, _OPTIONAL_TIMEOUT)))
                _record_lcu('choices_ready' if parsed['initialChoices'] else 'choices_missing')
            except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError, RecursionError) as e:
                _record_lcu('choices_' + _lcu_error(e))
        parsed['kiwiConfirmed'] = confirmed
    else:
        parsed['kiwiConfirmed'] = False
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
    _draft['queue_id'] = parsed.get('queueId') if type(parsed.get('queueId')) is int else (raw.get('queueId') if type(raw.get('queueId')) is int else None)
    _draft['data'], _draft['at'], _draft['phase'] = parsed, now, ph
    return _draft['data']


def lcu_champion(min_gap=1.0, timeout=1.0):
    """选人阶段拿「本人已确定的英雄」，避免加载时不知道玩什么。

    只在 ChampSelect/GameStart 里读 /lol-champ-select/v1/session 的
    localPlayerCellId + myTeam[].championId；Lobby/None 立即清空，
    绝不在新一局复用上一局的英雄。
    """
    now = time.time()
    ph = lcu_phase()
    if ph != 'GameStart':
        _champ.pop('launch_checked', None)
    if ph in _DRAFT_CLEAR:
        _forget_draft(ph)
        return None, None
    if ph not in ('ChampSelect', 'GameStart'):
        return _champ['id'], _champ['name']
    entering = ph == 'GameStart' and _draft.get('phase') == 'ChampSelect'
    if not entering and 0 <= now - _champ['at'] < min_gap:
        return _champ['id'], _champ['name']
    _champ['at'] = now
    if ph == 'GameStart' and _champ.get('launch_checked'):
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
        stage = 'launch' if ph == 'GameStart' else 'champion'
        s = _lcu_json(stage, req, min(timeout, _OPTIONAL_TIMEOUT) if ph == 'GameStart' else timeout)
        final = _parse_draft(s)
        cid = final['selfChampionId']
        _pt_cache.pop('session_timeout_port', None)
        _clear_endpoint_errors('session')
        if ph == 'GameStart':
            # The last swap and launch can happen between consecutive ticks.
            # Publish the hero and anonymous team from a single valid session.
            previous = _draft.get('data') or {}
            previous_cell = next((m['cellId'] for m in previous.get('team', ()) if m.get('isSelf')), None)
            cell = next((m['cellId'] for m in final['team'] if m.get('isSelf')), None)
            qid = _draft.get('queue_id')
            verdict = _kiwi_evidence(s)
            conflict = (verdict is False or previous.get('kiwiConfirmed') is False
                        or (qid is not None and s.get('queueId') not in (None, qid))
                        or (previous_cell is not None and cell is not None and previous_cell != cell))
            if conflict or not cid:
                _forget_draft(ph)
                _champ.update(at=now, launch_checked=conflict)
                _draft['launch_veto'] = conflict
                return None, None
            # Missing mode evidence must still be confirmed by gameflow
            # before a loading row is released to the renderer.
            final['kiwiConfirmed'] = verdict
            _draft.update(data=final, at=now, phase=ph,
                          queue_id=s['queueId'] if s.get('queueId') is not None else qid)
            _champ['launch_checked'] = True
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError, RecursionError, OverflowError) as e:
        _record_lcu(stage + '_' + _lcu_error(e))
        if ph == 'GameStart' and (isinstance(e, (ValueError, TypeError, AttributeError, RecursionError, OverflowError))
                                  or (_draft.get('data') or {}).get('initialSelectionPending')):
            _forget_draft(ph)
            _champ['at'] = now
        if ph == 'GameStart' and isinstance(e, urllib.error.HTTPError) and e.code in (404, 410):
            # Selection is closed. The live feed supplies the next authority.
            _champ['launch_checked'] = True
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


def _detector_lobby(phase, now):
    # Only defer initial scanner imports. A log hint never grants permission
    # to restart the app or to display game data.
    cache = _pt_cache
    ids = cache.get('process_probe_ids') or ()
    age = now - cache.get('process_probe_at', float('-inf'))
    if (cache.get('game_process') is not False or len(ids) != 1
            or not 0 <= age < LCU_PROCESS_PROBE_INTERVAL):
        return False
    if phase == 'Lobby':
        return True
    # DraftLog.poll clears the phase on missing, replaced or stale logs.
    # Require the verified process pair, not just a matching UX PID.
    pair = cache.get('client_pair')
    return bool(phase is None and cache.get('log_phase') == 'Lobby'
                and pair and pair[1] == ids[0] and pair == _client_log.owner
                and _client_log.path is not None and _client_log.phase == 'Lobby')


def _restart_idle(now):
    # A broad lobby indicator can include matchmaking and ready checks.
    # Require a recent direct reply for this exact client, never a log hint.
    cache = _pt_cache
    pair = cache.get('client_pair')
    return bool(cache.get('phase') in ('None', 'Lobby') and pair
                and cache.get('game_process') is False
                and set(cache.get('process_probe_ids') or ()) == {pair[1]}
                and 0 <= now - cache.get('process_probe_at', 0.) < LCU_PROCESS_PROBE_INTERVAL
                and 0 <= now - cache.get('phase_at', 0.) < _PHASE_CACHE)


def lcu_phase(min_gap=_PHASE_CACHE, timeout=1.0):
    """当前 gameflow 阶段 (ChampSelect/GameStart/InProgress/...)，取不到返回 None。"""
    now = time.time()
    if 0 <= now - _pt_cache['phase_at'] < min_gap:
        return _pt_cache['phase']
    _pt_cache['phase_at'] = now
    pt = lcu_port_token()
    if not pt:
        _pt_cache['phase'] = None
        return None
    # A newly observed draft or ready check gets one early retry. An
    # unchanged log tail must not defeat backoff on every subsequent tick.
    wait = _pt_cache.get('phase_retry', 0.) - now
    if 0 < wait <= 5. and not _pt_cache.pop('retry_on_draft', False):
        _record_lcu('phase_backoff')
        return None
    port, token = pt
    auth = base64.b64encode(f'riot:{token}'.encode()).decode()
    req = urllib.request.Request(
        f'https://127.0.0.1:{port}/lol-gameflow/v1/gameflow-phase',
        headers={'Authorization': 'Basic ' + auth})
    try:
        phase = _lcu_json('phase', req, timeout)
        if not isinstance(phase, str) or not phase:
            raise ValueError('invalid phase')
        if phase == 'ChampSelect' and _draft.get('launch_veto'):
            # The prior launch was rejected. A fresh selection still has to
            # prove its own mode, but must not inherit that launch's veto.
            _forget_draft()
        if phase == 'GameStart' and _pt_cache.get('phase') == 'InProgress':
            _forget_draft()
        _pt_cache['phase'] = phase
        _pt_cache.pop('phase_timeout_port', None)
        _clear_endpoint_errors('phase')
        _clear_phase_errors()
        if _pt_cache['phase'] in _DRAFT_CLEAR:
            _forget_draft(_pt_cache['phase'])
    except Exception as e:
        _record_lcu('phase_' + _lcu_error(e))
        _pt_cache['phase'] = None
        _endpoint_failure(port, e, now, 'phase')
        if (_pt_cache.get('pt') is None or isinstance(e, _ReadDeferred)
                or isinstance(e, urllib.error.HTTPError) and e.code in (429, 503)):
            _clear_phase_errors()  # discovery or a route-specific pause already controls the retry
        else:
            n = min(5, _pt_cache.get('phase_failures', 0) + 1)
            _pt_cache['phase_failures'] = n
            if n >= 2:
                _pt_cache['phase_retry'] = time.time() + min(5., 2. ** (n - 2))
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


def lcu_loading_roster(draft, timeout=.6, *, session=None):
    if not draft or not draft.get('selfChampionId'):
        return None
    if session is None:
        session = _gameflow_session(timeout)
    try:
        return gameflow_roster(session, draft)
    except (AttributeError, TypeError, ValueError, KeyError):
        return None


CONFIRM = 2          # 阵亡确认次数
HEARTBEAT = 5.0      # 心跳间隔（秒）
CHAMP_SELECT = 'champ_select'   # 选人阶段：只报本人，不报队友


# 本机 127.0.0.1 必须直连：系统/环境里的 http(s)_proxy 会把 localhost 也带走，
# 走代理时 2999 与 LCU 都会假失败（表现为「一直 offline」）。
_LOCAL_HOSTS = {'127.0.0.1', 'localhost'}
# 只给本机 Riot 自签证书用：不校验证书，但 URL 由 _local() 卡死在本机回环。
# 此上下文从不使用系统 CA。仅这里免去加载根证书，其他 HTTPS 请求各自正常验证。
_CTX = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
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


def _feed_error(exc):
    reason = getattr(exc, 'reason', exc)
    if isinstance(reason, TimeoutError):
        return 'timeout'
    if isinstance(reason, ConnectionRefusedError) or getattr(reason, 'errno', None) in (errno.ECONNREFUSED, 10061):
        return 'refused'
    if isinstance(exc, urllib.error.HTTPError):
        return 'http_' + str(exc.code) if exc.code in (429, 503) else 'http_error'
    if isinstance(exc, (ValueError, RecursionError)):
        return 'invalid_response'
    return 'transport_error'


def _read_local_json(url, timeout):
    try:
        response = _OPENER.open(_local(url), timeout=timeout)
    except urllib.error.HTTPError as error:
        # HTTPError owns the response stream, before the context manager starts.
        try:
            error.close()
        except (OSError, http.client.HTTPException):
            pass  # Preserve the original status for backoff and diagnostics.
        raise
    with response as stream:
        return json.load(stream)


def fetch(url=URL, timeout=1.2, *, health=None):
    """读一次实时数据。拿不到返回 None（不抛异常，调用方只关心有没有）。"""
    try:
        data = _read_local_json(url, timeout)
        pause = getattr(health, 'read_pause', None)
        if pause is not None:
            pause.clear()
        return data
    except Exception as exc:
        if health is not None:
            health.error = _feed_error(exc)
            pause = getattr(health, 'read_pause', None)
            if pause is not None:
                pause.failed(exc)
                if not health.seen:
                    # An initial wait is not evidence of a disconnect. Keep
                    # its transport category separate from failures after
                    # the first good sample, without logging request details.
                    if health.error in ('http_429', 'http_503'):
                        health.metrics.count('game_api_' + health.error)
                    else:
                        cause = getattr(exc, 'reason', exc)
                        tag = ('tls' if isinstance(cause, ssl.SSLError) else
                               'reset' if isinstance(cause, ConnectionResetError) else
                               _lcu_error(exc))
                        health.metrics.count('game_api_initial_' + tag)
        return None


def _finite_number(value):
    # Very large JSON integers overflow math.isfinite() and round(float(...)).
    return ((type(value) is int and value.bit_length() <= 63) or
            (type(value) is float and math.isfinite(value)))


def _live_packet(raw):
    # A JSON error or an incomplete clock is not proof of a running game.
    # Accept zero during loading, even before the local player is available.
    if not isinstance(raw, dict) or not isinstance(raw.get('gameData'), dict):
        return False
    game = raw['gameData']
    active, players = raw.get('activePlayer'), raw.get('allPlayers')
    if (not _finite_number(game.get('gameTime'))
            or (game.get('gameMode') is not None and not isinstance(game['gameMode'], str))
            or (players is not None and not isinstance(players, list))):
        return False
    return ((active is None or _valid_local_player(active)) and
            all(isinstance(p, dict) for p in players or ()))


def _valid_local_player(player):
    """Only the active player and matched local row supply live gameplay state."""
    if not isinstance(player, dict):
        return False
    for key in ('riotId', 'summonerName', 'riotIdGameName', 'riotIdTagLine',
                'rawChampionName', 'championName'):
        if player.get(key) is not None and not isinstance(player[key], str):
            return False
    return ((player.get('level') is None or type(player['level']) is int)
            and (player.get('isDead') is None or type(player['isDead']) is bool)
            and (player.get('respawnTimer') is None or _finite_number(player['respawnTimer'])))


def live_mode(raw):
    game = raw['gameData']
    mode = game.get('gameMode')
    if mode == 'KIWI' and _kiwi_evidence(game, raw) is not True:
        return None
    return mode


def fetch_player(timeout=.35, *, health=None):
    """Direct loopback transport for standalone detector and advisor tools."""
    raw = fetch(timeout=timeout, health=health)
    return _player_packet(raw, health)


def _matched_packet(raw):
    """One validation and one identity match per packet, including during loading."""
    if not _live_packet(raw):
        return None, None
    player = _local_player(raw)
    if player is not None:
        if not _valid_local_player(player):
            return None, None
        # Only fill absent facts from the *same* packet's active player, and
        # only after an unambiguous match. Never fabricate an alive/zero timer.
        active = raw.get('activePlayer') or {}
        if (player.get('level') is None or player.get('isDead') is None
                or player.get('respawnTimer') is None):
            missing = {key: active[key] for key in ('level', 'isDead', 'respawnTimer')
                       if player.get(key) is None and active.get(key) is not None}
            if missing:
                player = dict(player, **missing)
    return raw, player


def _player_packet(raw, health=None):
    packet, player = _matched_packet(raw)
    if player is not None:
        return packet, player
    if packet is not None and health is not None:
        health.error = 'player_unavailable'
    return None, None


def _riot_identity(p):
    direct = p.get('riotId')
    name, tag = p.get('riotIdGameName'), p.get('riotIdTagLine')
    if isinstance(name, str) and name and isinstance(tag, str) and tag:
        split = f'{name}#{tag}'
        if direct and direct != split:
            return None  # Contradictory fields must not fall back to a name.
        return split
    return direct if isinstance(direct, str) else ''


def _local_player(raw):
    """Match the same unique player for status, inventory and shared feed."""
    active = raw.get('activePlayer') or {}
    identity = _riot_identity(active)
    name = active.get('summonerName')
    if identity is None or (not identity and not name):
        return None
    match = None
    for row in raw.get('allPlayers') or ():
        if identity:
            if _riot_identity(row) != identity:
                continue
        elif row.get('summonerName') != name or _riot_identity(row) is None:
            continue
        if match is not None:
            return None
        match = row
    return match


_indexed_champs = _index = _aliases = None


def _champion_table():
    global _indexed_champs, _index, _aliases
    _refresh_champions()
    # Snapshot updates replace CHAMPS atomically. Keep only the current index.
    if CHAMPS is not _indexed_champs:
        _index = champion_index(dict(id=row['id'], name=row['zh'], alias=key)
                                for key, row in CHAMPS.items())
        _aliases = {row['id']: key for key, row in CHAMPS.items()}
        _indexed_champs = CHAMPS
    return _index


_ranked_champ_cache = (None, {}, {})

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


def _identity(p):
    """一个玩家可用于比对的全部身份串（不含账号密码，只有公开的召唤师信息）。"""
    if not isinstance(p, dict):
        return set()
    ids = set()
    for k in ('riotId', 'summonerName'):
        v = p.get(k)
        if isinstance(v, str) and v.strip():
            ids.add(v.strip().casefold())
    gn, tl = p.get('riotIdGameName'), p.get('riotIdTagLine')
    if isinstance(gn, str) and isinstance(tl, str) and gn.strip() and tl.strip():
        ids.add(f'{gn.strip()}#{tl.strip()}'.casefold())
    return ids


_CHAMP_ALIAS_FIXUPS = {
    'wukong': 'monkeyking',
    'renataglasc': 'renata',
    'nunuwillump': 'nunu',
}


def _champion_key(me):
    """Resolve only the supplied player's fields. No local ID fallback for teammates."""
    index = _champion_table()
    match = resolve_champion(me or {}, index)
    if match:
        cid, name = match
        return _aliases.get(cid), name, cid
    raw_field = (me or {}).get('rawChampionName')
    raw = raw_field if isinstance(raw_field, str) else ''
    en = re.split(r'[_/\\]+', raw.strip())[-1] if raw.strip() else ''
    cn_field = (me or {}).get('championName')
    cn = cn_field.strip() if isinstance(cn_field, str) else ''
    champs_ref = CHAMPS or {}
    zh_ref = ZH2ID or {}
    en_hit = None
    if en:
        norm_en = re.sub(r'[^a-z0-9]', '', en.casefold())
        norm_en = _CHAMP_ALIAS_FIXUPS.get(norm_en, norm_en)
        by_id = {}
        for k, row in champs_ref.items():
            if not isinstance(row, dict) or type(row.get('id')) is not int:
                continue
            norm_k = re.sub(r'[^a-z0-9]', '', str(k).casefold())
            if norm_k == norm_en:
                by_id[row['id']] = (k, row.get('zh'), row['id'])
        if len(by_id) == 1:
            en_hit = next(iter(by_id.values()))
    cn_hit = None
    if cn:
        row = zh_ref.get(cn)
        if isinstance(row, dict) and type(row.get('id')) is int:
            cid = row['id']
            alias = next((k for k, v in champs_ref.items() if isinstance(v, dict) and v.get('id') == cid), None)
            cn_hit = (alias, row.get('zh') or cn, cid)
        else:
            norm_cn_alias = re.sub(r'[^a-z0-9]', '', cn.casefold())
            norm_cn_alias = _CHAMP_ALIAS_FIXUPS.get(norm_cn_alias, norm_cn_alias)
            if norm_cn_alias:
                alias_by_id = {}
                for k, v in champs_ref.items():
                    if not isinstance(v, dict) or type(v.get('id')) is not int:
                        continue
                    if re.sub(r'[^a-z0-9]', '', str(k).casefold()) == norm_cn_alias:
                        alias_by_id[v['id']] = (k, v.get('zh'), v['id'])
                if len(alias_by_id) == 1:
                    cn_hit = next(iter(alias_by_id.values()))
        if cn_hit is None:
            titles = _load_champion_titles_map()
            for cid, title in titles.items():
                if title == cn:
                    alias = next((k for k, v in champs_ref.items() if isinstance(v, dict) and v.get('id') == cid), None)
                    zh = champs_ref[alias].get('zh') if alias and isinstance(champs_ref.get(alias), dict) else cn
                    cn_hit = (alias, zh, cid)
                    break
    if en_hit and cn_hit and en_hit[2] != cn_hit[2]:
        return None, None, None
    if en_hit or cn_hit:
        return en_hit or cn_hit
    ranked_hit = _ranked_champion_fallback(en, cn)
    if ranked_hit is not None:
        return ranked_hit
    for fb_en, fb_meta in _NEW_CHAMPIONS_FALLBACK.items():
        norm_fb = re.sub(r'[^a-z0-9]', '', fb_en.casefold())
        if (en and re.sub(r'[^a-z0-9]', '', en.casefold()) == norm_fb) or (cn and cn == fb_meta['zh']):
            return fb_en, fb_meta['zh'], fb_meta['id']
    return None, None, None


def _launch_champion(sm, confirmed):
    """Take the last validated local slot, never a hover, lobby log or stale draft."""
    draft = _draft.get('data')
    direct = sm.state == CHAMP_SELECT and _pt_cache.get('phase') in ('GameStart', 'InProgress')
    if not direct and (sm.phase not in (LOADING, WAITING) or sm.draft is not draft):
        return None
    if (not draft or _draft.get('launch_veto') or draft.get('initialSelectionPending')
            or draft.get('kiwiConfirmed') is False
            or not (confirmed or draft.get('kiwiConfirmed') is True)):
        return None
    cid = champion_id(draft.get('selfChampionId'))
    own = [p.get('championId') for p in draft.get('team', ()) if p.get('isSelf') is True]
    if not cid or own != [cid] or cid != sm.known_hero[0] or cid != (sm.draft or {}).get('selfChampionId'):
        return None
    roster = sm.loading_roster
    if roster and cid not in roster.get('allies', ()):
        return None
    return cid


class _MatchChampion:
    """One validated hero per live owner. No wall-clock or cross-match persistence."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.cid = self.pending = self.owner = self.clock = self.level = self.last = None

    def sample(self, packet, player, sm, launching, confirmed, now, metrics):
        if packet is None:
            return None  # No frame published during an interruption.
        game = packet.get('gameData', {})
        if game.get('gameMode') != 'KIWI' or live_mode(packet) != 'KIWI':
            self.reset()
            return _sample_from_match(packet, player)
        clock = game['gameTime']
        if self.last is not None and (clock < self.clock - 8 or not 0 <= now - self.last <= 2.5):
            self.reset()
        if launching:
            # The state loop retires the draft after its first live packet.
            # That packet can be missing the player list. Don't publish the
            # handoff until a unique local row actually exists.
            self.pending = _launch_champion(sm, confirmed)
        if self.pending:
            self.last, self.clock = now, clock
        if player is None or type(player.get('level')) is not int:
            return _sample_from_match(packet, player)
        owner = _riot_identity(player) or player.get('summonerName')
        if self.cid and (owner != self.owner or player['level'] < self.level):
            self.reset()
        self.owner, self.clock, self.level, self.last = owner, clock, player['level'], now
        index = _champion_table()
        current = champion_id(player.get('championId'))
        if current in index.by_id:
            cid, source = current, 'live'
        elif self.cid in index.by_id:
            cid, source = self.cid, 'cached'
        elif self.pending in index.by_id:
            cid, source = self.pending, 'launch'
        else:
            cid, source = None, 'names'
        self.pending = None
        # Use the number directly. No name parsing or player copy on a cache hit.
        match = index.by_id.get(cid) or resolve_champion(player, index)
        hero = (_aliases.get(match[0]), match[1], match[0]) if match else (None, None, None)
        sample = _sample_from_match(packet, player, hero=hero, mode=game['gameMode'])
        resolved = sample.get('heroId')
        if resolved and resolved != self.cid:
            metrics.count('live_champion_' + source)
        self.cid = resolved
        return sample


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
    当时的 events 中也未观察到海克斯事件。目前无已验证的完整强化列表来源。
    即使 fullRunes 将来有内容，那也是常规符文（基石/系别/碎片），不是海克斯强化，
    不能当已选强化用。所以 complete 恒为 False，直到有别的可信来源。
    """
    fr = (active or {}).get('fullRunes')
    fr_empty = not (isinstance(fr, dict) and any(fr.values()))
    pr = (me or {}).get('runes')
    return {'complete': False, 'known': [], 'source': 'lcu2999',
            'evidence': 'activePlayer.fullRunes=%s; allPlayers[].runes=%s; 未验证完整海克斯列表'
                        % ('{}' if fr_empty else 'non-empty(常规符文, 非海克斯)', 'null' if pr is None else 'set')}


def _loading_roster(players, me, *, own_first=False, local_id=None):
    own_team = me.get('team')
    if own_team not in ('ORDER', 'CHAOS'):
        return None
    teams = {'allies': [], 'enemies': []}
    ally_members, enemy_members = [], []
    owner = _riot_identity(me)
    for player in players:
        team = player.get('team')
        if team in ('ORDER', 'CHAOS'):
            side = 'allies' if team == own_team else 'enemies'
            if len(teams[side]) < 5:
                same = (player is me or (owner and owner == _riot_identity(player))
                        or (not owner and me.get('summonerName')
                            and me.get('summonerName') == player.get('summonerName')))
                cid_val = local_id if local_id and same else _champion_key(player)[2]
                if cid_val is None and type(player.get('championId')) is int and player['championId'] > 0:
                    cid_val = player['championId']
                teams[side].append(cid_val)
                (ally_members if side == 'allies' else enemy_members).append(player)
    columns = {side: row for side, row in teams.items() if len(row) == 5}
    if own_first and 'allies' in columns:
        allies = columns['allies']
        loading_first = local_id or _champion_key(me)[2]
        if loading_first and allies.count(loading_first) == 1:
            columns['allies'] = teams['allies'] = [
                loading_first, *(hero for hero in allies if hero != loading_first)
            ]
            teams['localCardRow'] = 0 if own_team == 'ORDER' else 1
        else:
            del columns['allies']
    elif not own_first:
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
    英雄：优先使用本人已知编号，缺失时同时匹配本地化名称和资源键。
    """
    return _sample_from_match(*_matched_packet(raw))


def _sample_from_match(raw, me, *, hero=None, mode=None):
    if raw is None:
        return None
    active = raw.get('activePlayer') or {}
    players = raw.get('allPlayers') or []
    # 匹配不到就是 unknown（不退回第一个玩家）
    me = me or {}

    game = raw.get('gameData') or {}
    if mode is None:
        mode = live_mode(raw)
    champ_en, champ_zh, champ_id = _champion_key(me) if hero is None else hero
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
        'gameMode': mode,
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
        roster = _loading_roster(players, me, own_first=sample['gameMode'] == 'KIWI', local_id=champ_id)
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
        self._last_clock = None

    def feed(self, s):
        """s = sample_of(...) 的结果或 None。返回事件列表 [(kind, payload)]。"""
        events = []
        if s is None and self.phase in (LOADING, WAITING):
            self._dead_hits = 0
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

        clock = s.get('t')
        # Match Publisher.update's rollback boundary if the reader slept
        # through the lobby. An explicit draft/loading transition takes priority.
        if (self.state in (IN_GAME, DEATH) and self._last_clock is not None
                and isinstance(clock, (int, float)) and clock < self._last_clock - 8):
            self.state, self._dead_hits = OFFLINE, 0
            self.draft = self.loading_roster = None
            self._loading_column_conflicts.clear()
        self._last_clock = clock if isinstance(clock, (int, float)) else None
        # A final swap may happen after the last selection read. The live
        # player owns the identity, including while the roster is incomplete.
        if self.draft and s.get('heroId') and self.draft.get('selfChampionId') != s['heroId']:
            self.draft = self.loading_roster = None
            self._loading_column_conflicts.clear()

        # The live API can answer while the loading screen still owns the game:
        # observed gameTime stayed at 0.0278 for ten seconds. Readable != started.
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


def _poll_draft_log():
    ux = _lcu_client_presence(time.time())
    _client_log.poll(_pt_cache.get('league_client_pids'), ux)
    # A direct veto supersedes the rest of that selection. A newly observed
    # phase boundary may arrive in the same log read as the next selection.
    if _client_log.phase in _PREGAME or _client_log.selection_at is not None:
        _pt_cache.pop('draft_veto', None)


def _live_draft_session():
    # The ordinary log-only reader can attach mid-game. When the API has
    # already answered, only a new session event can supersede its answer.
    stamp = _client_log.session_at
    return (_client_log.kiwi_confirmed and _client_log.draft is not None
            and stamp is not None and 0 <= time.time() - stamp < 12.)


def champ_select_payload(now=None):
    """选人阶段的事件：本人英雄（LCU 的 localPlayerCellId -> myTeam[].championId）。

    换英雄立刻变；取不到就是 None（unknown 占位），绝不拿队友顶替。不在选人阶段返回 None。
    """
    # The ordinary two-second gameflow cache can miss most of a short pick.
    # The state worker is independent of foreground focus.
    previous = _pt_cache.get('phase')
    previous_log = _pt_cache.get('log_phase')
    fast = previous in _PREGAME or previous in (None, 'None', 'ChampSelect')
    gap = _DRAFT_POLL if fast else _PHASE_CACHE
    if previous == 'Lobby' and previous_log in (None, 'Lobby'):
        gap = .75  # Quiet lobby only. Queue, ready check and draft stay fast.
    phase = lcu_phase(min_gap=gap)
    # Quiet lobby polls can reuse the phase across the one-second process
    # snapshot deadline. Refresh only the local snapshot when due, also
    # covering slow replies. A changed client may invalidate this phase.
    if phase in _PREGAME and _pt_cache.get('lookup_pool') is not None:
        _lcu_client_presence(time.time())
        phase = _pt_cache['phase']
    source = 'lcu-champ-select'
    _pt_cache['log_phase'] = None
    _pt_cache.pop('retry_on_draft', None)
    if phase == 'ChampSelect':
        d = lcu_draft(min_gap=_DRAFT_POLL, require_kiwi=True)
        confirmed = (d or {}).get('kiwiConfirmed')
        if d is not None:
            _record_lcu('session_ready' if confirmed is True else
                        'session_excluded' if confirmed is False else 'session_unconfirmed')
            _client_log.reset()
            if confirmed is not None:
                _pt_cache['draft_veto'] = confirmed is False
        else:
            _poll_draft_log()
            if not _pt_cache.get('draft_veto') and _live_draft_session():
                d, confirmed = _client_log.draft, True
                _client_log.shown_hero = d.get('selfChampionId')
                source = 'client-log-champ-select'
            elif _client_log.phase == 'ChampSelect' and _client_log.draft and getattr(_client_log, 'last_session', None) is not None:
                d = dict(_client_log.draft)
                confirmed = False
                source = 'client-log-champ-select'
                if 'bp' not in d:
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
            else:
                _client_log.shown_hero = None
        _pt_cache['draft_require_live'] = True
    elif phase is None:
        _poll_draft_log()
        _pt_cache['log_phase'] = _client_log.phase
        if _client_log.phase in _DRAFT_CLEAR:
            _forget_draft(_client_log.phase)
        if _client_log.phase in ('ReadyCheck', 'ChampSelect') and _client_log.phase != previous_log:
            _pt_cache['retry_on_draft'] = True
        if _client_log.phase != 'ChampSelect':
            _pt_cache.pop('draft_lookup', None)
        if _client_log.phase != 'ChampSelect' or not _client_log.draft:
            return None
        d_cand = _client_log.draft
        is_ranked_log_draft = bool(
            'bp' in d_cand
            or d_cand.get('queueId') in (420, 440)
            or d_cand.get('isRankedTest') is True
            or getattr(_client_log, 'last_session', None) is not None
        )
        if is_ranked_log_draft:
            d = d_cand
            confirmed = False
            source = 'client-log-champ-select'
        else:
            preview = _client_log.selection_at is not None and d_cand.get('initialPreview')
            if _pt_cache.get('draft_veto') or (_pt_cache.get('draft_require_live')
                                               and not preview and not _live_draft_session()):
                _client_log.shown_hero = None
                return None
            d = d_cand
            confirmed = _client_log.kiwi_confirmed
            _client_log.shown_hero = d.get('selfChampionId')
            source = 'client-log-champ-select'
    else:
        _pt_cache.pop('draft_veto', None)
        _pt_cache['draft_require_live'] = True
        if phase in ('Lobby', 'Matchmaking', 'ReadyCheck'):
            if previous != phase:
                _client_log.clear_draft()
                _poll_draft_log()
                if _client_log.phase not in _PREGAME:
                    _client_log._clear_phase()
        else:
            _client_log.reset()
        return None
    cid = (d or {}).get('selfChampionId')
    cname = None
    if cid is not None:
        entry = _champion_table().by_id.get(champion_id(cid))
        if entry:
            cname = entry[1]
    ps = {'state': CHAMP_SELECT, 't': None, 'wall': round(now if now is not None else time.time(), 3),
          'hero': cname, 'heroId': cid, 'level': None, 'respawn': None,
          'source': source}
    is_ranked_draft = bool(
        isinstance(d, dict) and (
            'bp' in d or d.get('queueId') in (420, 440) or d.get('isRankedTest') is True
        )
    )
    if confirmed is True:
        ps['gameMode'] = 'KIWI'
    if d is not None:
        drop_keys = ('kiwiConfirmed',) if is_ranked_draft else ('kiwiConfirmed', 'queueId')
        ps['draft'] = {k: v for k, v in d.items() if k not in drop_keys}
        if is_ranked_draft:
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
        elif (source == 'lcu-champ-select' and confirmed is True
                and d.get('initialSelectionPending') and not d.get('initialChoices')
                and sum(m.get('isSelf') is True for m in d.get('team', ())) == 1):
            ps['draft']['readInitialTitles'] = True
    _champ.update(id=cid, name=cname, at=ps['wall'])
    _champ.pop('launch_checked', None)
    return ps


class ChampSelectTracker:
    """只在「换了英雄」或「刚进选人」时放行一次，避免同一英雄刷屏。

    离开选人阶段会清空，下次进来重新发。
    """

    def __init__(self):
        self.key = None
        self.draft = None
        self.source = None
        self.mode = None

    def poll(self, now=None):
        p = champ_select_payload(now)
        if p is None:
            self.key = None
            self.draft = None
            self.mode = None
            return None
        self.mode = p.get('gameMode')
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
        key = (p['heroId'], p['hero'], self.mode,
               d.get('initialPreviewUntil'), d.get('readInitialTitles'),
               d.get('initialSelectionPending'), d.get('opponentsVisible'), tuple(d.get('initialChoices') or ()),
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
_DISALLOWED_TEST_MODES_GS = frozenset((
    'KIWI', 'ARAM', 'CHERRY', 'ARENA', 'TFT', 'ONEFORALL', 'URF', 'ULTBOOK', 'BRAWL', 'STRAWBERRY',
))


def resolve_queue_id_for_state(sm_state, lcu_phase_value, last_ranked_queue_id, fetch_queue_info):
    """Resolve active queueId with zero extra in-game polling and EndOfGame continuity."""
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
        active_qid = last_ranked_queue_id
    elif lcu_phase_value in ('None',) + _PREGAME and active_qid not in (420, 440):
        last_ranked_queue_id = None
    return active_qid, last_ranked_queue_id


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
    """Resolve active session metadata with zero extra in-game polling and EndOfGame continuity."""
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
        within_grace = (
            offline_since is None
            or now is None
            or (float(now) - float(offline_since)) <= float(offline_grace_s)
        )
        next_last = dict(prev) if within_grace else None
    else:
        next_last = None

    return active, next_last


def _apply_session_metadata(payload, meta):
    """Attach LCU session metadata onto an event payload without clobbering richer 2999 values."""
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
    import live_feed
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing, nullcontext
    # Fresh LCU endpoints are discovered off the state loop. A slow CIM
    # query must not stall log progress or a mid-game 2999 reconnect.
    managed = live_feed.managed()
    with (closing(live_feed.Publisher()) if managed else nullcontext()) as feed, \
            (ThreadPoolExecutor(max_workers=1) if managed else nullcontext()) as pool:
        if pool is not None:
            _pt_cache['lookup_pool'] = pool
        try:
            return _run_state(out_path, interval, heartbeat, max_ticks, feed)
        finally:
            for key in ('lookup_pool', 'discovery', 'pending_pair', 'request_metrics', 'route_pauses', 'route_port'):
                _pt_cache.pop(key, None)
            if _pt_cache.pop('registration_owner', None):
                _pt_cache.update(pt=None, at=0., phase=None, phase_at=0., endpoint_owner=None)
                _forget_draft()


def _lobby_summary(value):
    """Display-only. Keep neither member objects nor strings supplied by players."""
    if not isinstance(value, dict):
        return None
    members, config = value.get('members'), value.get('gameConfig')
    if (not isinstance(members, list) or not 1 <= len(members) <= 10
            or not all(isinstance(row, dict) for row in members) or not isinstance(config, dict)):
        return None
    limit = config.get('maxLobbySize')
    if limit is not None and (type(limit) is not int or limit < len(members)):
        return None
    mode = config.get('gameMode')
    if not isinstance(mode, str) or value.get('gameMode', mode) != mode:
        return None
    qid = config.get('queueId', value.get('queueId'))
    if (value.get('queueId', qid) != qid
            or qid is not None and (type(qid) is not int or qid < 0)):
        return None
    if qid in KIWI_QUEUE_IDS or mode == 'KIWI':
        if ((qid not in (0, None) and qid not in KIWI_QUEUE_IDS)
                or _kiwi_evidence(value, config) is not True):
            return None
    if qid == 450 and mode != 'ARAM':
        return None
    label = {'KIWI': '海克斯大乱斗', 'ARAM': '极地大乱斗', 'CLASSIC': '召唤师峡谷',
             'CHERRY': '斗魂竞技场', 'URF': '无限火力', 'TFT': '云顶之弈',
             'PRACTICETOOL': '训练模式'}.get(mode)
    return (len(members), label) if label else None


def _read_party(credentials):
    # Only the existing discovery worker calls this. No cache, metrics or
    # journal mutation from that thread, including on a failed request.
    started = time.monotonic()
    try:
        port, token = credentials
        auth = base64.b64encode(f'riot:{token}'.encode()).decode()
        req = urllib.request.Request(f'https://127.0.0.1:{port}/lol-lobby/v2/lobby',
                                     headers={'Authorization': 'Basic ' + auth})
        summary = _lobby_summary(_read_local_json(req, timeout=.2))
        outcome, retry = ('ok' if summary else 'empty'), 0.
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError, RecursionError) as exc:
        summary, outcome, retry = None, _lcu_error(exc), _retry_after(exc)
    return summary, outcome, retry, time.monotonic() - started


class _LobbyDisplay:
    """Optional home-page metadata, never an input to overlay/launch decisions."""

    def __init__(self):
        self.key = self.job = self.summary = None
        self.next_read = self.expires = self.retry_until = 0.
        self.job_owner = self.retry_owner = None
        self.edge_after = 0.
        self.discard = False

    def poll(self, idle, phase):
        cache = _pt_cache
        pair = cache.get('client_pair')
        wall = time.time()
        if (not idle or not pair or cache.get('game_process') is not False
                or cache.get('process_probe_ids') != (pair[1],)
                or not 0 <= wall-cache.get('process_probe_at', 0.) < LCU_PROCESS_PROBE_INTERVAL):
            visible = None
        elif phase is None:
            # A verified local log may name the phase, never supply credentials.
            visible = cache.get('log_phase')
            if (_client_log.owner != pair or _client_log.path is None
                    or _client_log.phase != visible):
                visible = None
        else:
            visible = phase if 0 <= wall-cache.get('phase_at', 0.) < _PHASE_CACHE else None
        fields = {'lobbyPhase': visible} if visible in _PREGAME else {}
        pool, pt = cache.get('lookup_pool'), cache.get('pt')
        key = None
        age = wall - cache.get('at', 0.)
        if (fields and phase in ('Lobby', 'Matchmaking') and pool is not None and pt
                and cache.get('endpoint_owner') == (pair[1],) and 0 <= age < 600):
            key = pair, phase, pt
        if key != self.key:
            # On a verified queue/cancel boundary, get a fresh room instead
            # of displaying the previous roster or waiting a full idle cycle.
            # Limit early refresh to once in 10 s, at least 2 s after a send.
            if (key and self.key and key[0] == self.key[0] and key[2] == self.key[2]
                    and hasattr(self, 'sent') and time.monotonic() >= self.edge_after):
                self.next_read = min(self.next_read, self.sent + 2.)
                self.edge_after = time.monotonic() + 10.
            self.key, self.summary = key, None
            if self.job is not None:
                # A cancelled queued job never sent a request. A running or
                # finished one must still be counted, even on a phase change.
                if self.job.cancel():
                    self.job = None
                else:
                    self.discard = True
        now = time.monotonic()
        if self.job is not None and self.job.done():
            job, self.job = self.job, None
            try:
                summary, outcome, retry, duration = job.result()
            except Exception:
                summary, outcome, retry, duration = None, 'failed', 0., 0.
            metrics = cache.get('request_metrics')
            if metrics is not None:
                metrics.record('lcu_http_lobby', duration)
            _record_lcu('lobby_' + outcome)
            fresh = 0 <= now - self.sent < 1.5
            if not self.discard:
                self.summary = summary if fresh else None
                self.expires = self.sent + 12.
            if not summary or not fresh:
                self.retry_owner = self.job_owner
                self.retry_until = now + max(30., retry)
        if not key:
            return fields
        if now >= self.expires:
            self.summary = None
        # During normal endpoint renewal keep only an already validated
        # summary within its original TTL. Never send reads during discovery.
        owner = pair, pt[0]
        if (self.job is None and now >= self.next_read and age < 590
                and not cache.get('discovery')
                and (owner != self.retry_owner or now >= self.retry_until)
                and not any(pause.waiting() for pause in cache.get('route_pauses', {}).values())):
            self.sent, self.next_read = now, now + 10.
            self.job_owner, self.discard = owner, False
            try:
                self.job = pool.submit(_read_party, pt)
            except RuntimeError:
                self.summary = None
        if self.summary:
            fields.update(partySize=self.summary[0], lobbyMode=self.summary[1])
        return fields


class _IdleLiveProbe:
    """Only slow the idle fallback. Never rate-limit active or loading reads."""
    def __init__(self):
        self.last_hint = None
        self.next_probe = 0.

    def due(self, phase, idle, now):
        if not idle:
            self.last_hint = None
            return True
        hint = phase or _pt_cache.get('log_phase')
        if hint not in ('GameStart', 'InProgress'):
            # In post-game the managed worker refreshes phase and process
            # together every 2 s. Reuse a negative snapshot for that cycle.
            age = now - _pt_cache.get('process_probe_at', float('-inf'))
            seen = _pt_cache.get('game_process')
            if (seen is False and phase in _DRAFT_CLEAR and phase not in _PREGAME
                    and phase != 'None' and _pt_cache.get('lookup_pool') is not None
                    and 0 <= age < _IDLE_RECHECK):
                self.last_hint = None
                return False
            if seen is not None and 0 <= age < LCU_PROCESS_PROBE_INTERVAL:
                self.last_hint = None
                return seen
        if phase in _PREGAME:
            self.last_hint = None
            return False
        if hint is None and _pt_cache.get('process_probe_ids', ()) is None:
            hint = 'None'  # degraded snapshot + no phase: periodic midgame rescue
        if hint not in _DRAFT_CLEAR:
            self.last_hint = None
            return True
        # If the phase may be stale (log fallback, idle or post-game), probe
        # once immediately, then periodically until we get better evidence.
        if (hint == self.last_hint and 0 < self.next_probe - now <= _IDLE_RECHECK):
            return False
        self.last_hint = hint
        self.next_probe = now + _IDLE_RECHECK
        return True


def _full_teams(rows):
    return (isinstance(rows, (tuple, list)) and len(rows) == 2
            and all(isinstance(row, (tuple, list)) and len(row) == 5
                    and all(type(cid) is int and cid > 0 for cid in row) for row in rows))


class _LoadingReads:
    """One confirmed KIWI draft only. Never pace a live match or its recovery."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.begin = self.next = None
        self.first_try = None
        self.empty = 0
        self.seen = False
        self.probe_at = None
        self.frozen = None
        self.full_at = None
        self.clock_disabled = False

    def wait_before_first(self, state, mode, phase, now):
        if phase not in ('GameStart', 'InProgress') or _draft.get('launch_veto'):
            self.reset()
            return False
        if self.begin is None:
            if state != CHAMP_SELECT or mode != 'KIWI':
                return False
            self.begin = now
        if self.seen or now < self.begin:
            self.reset()
            return False
        # Reuse the existing process snapshot. A missing or stale observation
        # cannot suppress a mid-game startup. No additional discovery calls.
        if (self.first_try is None and _pt_cache.get('game_process') is False
                and _pt_cache.get('process_probe_ids') is not None
                and 0 <= time.time() - _pt_cache.get('process_probe_at', -1e10) < _PHASE_CACHE
                and now - self.begin < 3.2):
            return True
        return self.next is not None and 0 < self.next - now <= 2.

    def observed(self, sample, has_player, now, sent):
        if self.begin is None:
            return
        if sample is None:
            if self.seen:
                self.reset()  # actual loss: enter the original recovery path
                return
            if self.first_try is None:
                self.first_try = sent
            # Charge a slow reply to this interval. Don't add a second
            # wait after a timeout. Back off further only on a long stall.
            self.next = sent + (.75 if sent - self.first_try < 12. else 1.95)
            return
        clock = sample.get('t')
        if (sample.get('gameMode') != 'KIWI' or sample.get('isDead')
                or not _finite_number(clock) or not 0 <= clock < 1):
            self.reset()
            return
        self.seen = True
        self.probe_at = now
        self.frozen = None
        if not has_player:
            self.empty += 1
            # Clock 0 without a player can persist throughout a failed launch.
            # The publisher invalidated the frame on this actual observation.
            self.next = now + (1.95 if self.empty >= 6 else 1.55 if self.empty >= 3 else .75)
        else:
            self.empty = 0
            # Incomplete positions still get every tick. When all ten are
            # present skip only one tick, within the shared frame's 1.25s TTL.
            rows = (sample.get('loadingRoster') or {}).get('cardRows')
            self.next = now + .75 if _full_teams(rows) else None
            if (self.next is not None and sample.get('level') == 1
                    and sample.get('respawn') == 0 and 0 < clock < .1):
                self.frozen = clock
                self.full_at = now

    def can_use_clock(self, now):
        # A fresh, fully populated loading frame only. The heartbeat still
        # reads all players, even if the game clock never starts.
        return (self.frozen is not None and not self.clock_disabled
                and 0 <= now - self.full_at < HEARTBEAT and 0 <= now - self.probe_at < 1.2
                and _pt_cache.get('phase') in ('GameStart', 'InProgress')
                and not _draft.get('launch_veto'))

    def hold_loading(self, data, feed, received):
        clock = data.get('gameTime') if isinstance(data, dict) else None
        if (not _finite_number(clock) or data.get('gameMode') != 'KIWI'
                or _kiwi_evidence(data) is not True
                or clock != self.frozen or not self.can_use_clock(received)
                or not feed.refresh_loading(clock, received)):
            # A changed clock needs a full read on this same tick. Do not
            # alternate endpoints on an unsupported client or an ambiguous handoff.
            self.clock_disabled = True
            return False
        self.probe_at = received
        self.next = received + .75
        return True

    def pause_clock(self, now):
        # Keep this confirmed draft eligible for full-response pacing after
        # Retry-After. Starting over in WAITING would lose the draft entry.
        begin = self.begin
        self.reset()
        self.begin, self.first_try = begin, now
        self.clock_disabled = True

    def skip_waiting_tick(self, now):
        return (self.seen and self.next is not None and self.probe_at <= now < self.next
                and _pt_cache.get('phase') in ('GameStart', 'InProgress'))


def _run_state(out_path, interval, heartbeat, max_ticks, feed):
    metrics=Metrics('state')
    _pt_cache['request_metrics'] = metrics
    health=LiveFeedHealth(metrics)
    health.read_pause = _ReadPause()
    idle_probe = _IdleLiveProbe()
    champion = _MatchChampion()
    loading_reads = _LoadingReads() if feed is not None else None

    def read_live(**options):
        nonlocal resumed_frame
        if health.read_pause.waiting():
            # The initial failure already withdrew the previous live frame.
            # A skipped read must not count as another HTTP call or lost edge.
            metrics.count('game_api_backoff')
            return None
        pacing = loading_reads is not None and loading_reads.begin is not None
        sent = time.monotonic() if pacing else None
        with metrics.span('game_api'):
            raw = fetch(health=health, **options)
            received = time.monotonic()
            if feed is None:
                sample = sample_of(raw)
            else:
                packet, player = _matched_packet(raw)
                sample = champion.sample(packet, player, sm, not checked_live and cst.key is None,
                                         loading_kiwi, received, metrics)
                if not sample or sample['gameMode'] != 'KIWI':
                    player = None
                elif player is None:
                    metrics.count('live_identity_unavailable')
                elif any(player.get(k) is None for k in ('level', 'isDead', 'respawnTimer')):
                    metrics.count('live_fields_unavailable')
                if player is not None:
                    # A 200 response with no inventory is not an empty bag.
                    # Reuse the one matched packet, even while panels are closed.
                    if sample.get('inventoryIds') is None:
                        metrics.count('live_inventory_unavailable')
                    if not sample.get('heroId'):
                        metrics.count('live_hero_unavailable')
                # If both channels resume together, publish only one recovery
                # edge after the mode record. Never delay a mode revocation.
                if journal.failures and feed.interrupted and sample and sample['gameMode'] == 'KIWI':
                    resumed_frame = sample, player, received
                else:
                    feed.update(sample, player, received)
        if pacing:
            loading_reads.observed(sample, player is not None, received, sent)
        # Edge-triggered flushes must include the HTTP attempt that caused them.
        return health.observe(sample)

    out_path = out_path or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                        'out', 'states.jsonl')
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    rotate_jsonl_if_oversized(out_path)
    journal = EventJournal(out_path, metrics)
    sm = StateMachine()
    cst = ChampSelectTracker()
    ticks = 0
    last_write = 0.0
    last_state = None
    last_mode = None
    last_roster = None
    last_inventory = last_level = None
    last_hero = None
    last_draft = None
    last_lcu_phase = None
    last_queue_id = None
    last_custom = None
    last_map_id = None
    last_ranked_test = None
    last_lcu_blocked = None
    last_session_meta = None
    offline_meta_since = None
    next_roster_poll = 0.0
    roster_query = None
    loading_kiwi = False
    loading_ranked = False
    live_last_tick = False
    next_draft_rescue = 0.
    progress(f'状态识别已启动 -> {out_path}')

    last_idle = False
    lobby_display = _LobbyDisplay()
    lobby_fields = last_lobby_fields = {}

    def emit(payload, confirmed_lobby=False):
        nonlocal last_idle, last_lobby_fields
        nonlocal last_write, last_state, last_mode, last_roster, last_inventory, last_level, last_hero, last_draft
        nonlocal last_lcu_phase, last_queue_id, last_custom, last_map_id, last_ranked_test, last_lcu_blocked
        if payload.get('state') == OFFLINE and not _pt_cache.get('phase') and not _pt_cache.get('log_phase'):
            payload = dict(payload, draftUnavailable=True)
        shown = lobby_fields if confirmed_lobby and payload.get('state') == OFFLINE else {}
        if confirmed_lobby:
            payload = dict(payload, lobbyConfirmed=True, **shown)
        idle = payload.get('state') == OFFLINE and _restart_idle(time.time())
        if idle:
            payload = dict(payload, lobbyIdle=True)
        eff_ph = _pt_cache.get('phase') or _pt_cache.get('log_phase')
        if eff_ph and 'lcuPhase' not in payload:
            payload = dict(payload, lcuPhase=eff_ph)
        blocked_reason = lcu_blocked_reason()
        if blocked_reason and 'lcuBlockedReason' not in payload:
            payload = dict(payload, lcuBlockedReason=blocked_reason)
        recovering = journal.failures
        if not journal.write(payload):
            return
        if (recovering and feed is not None and payload.get('gameMode') == 'KIWI'
                and payload.get('state') in (IN_GAME, DEATH)):
            feed.interrupted = True
        last_idle = idle
        last_lobby_fields = shown
        last_write, last_state = payload.get('wall') or time.time(), payload.get('state')
        last_mode = payload.get('gameMode')
        last_roster = payload.get('loadingRoster')
        last_inventory = payload.get('inventoryIds')
        last_level = payload.get('level')
        last_hero, last_draft = payload.get('heroId'), payload.get('draft')
        last_lcu_phase = payload.get('lcuPhase')
        last_queue_id = payload.get('queueId')
        last_custom = payload.get('isCustomGame')
        last_map_id = payload.get('mapId')
        last_ranked_test = payload.get('isRankedTest')
        last_lcu_blocked = payload.get('lcuBlockedReason')

    while True:
        loop_progress.tick()
        metrics.flush()
        if max_ticks is not None and ticks >= max_ticks:
            return
        ticks += 1
        resumed_frame = None
        now = time.time()

        # Do not publish a fake failure, reset a phase, or replay a stale
        # frame on a scheduled gap. Progress and journal repair take priority.
        if (live_last_tick and loading_reads is not None and sm.state == WAITING
                and not journal.failures and 0 <= now - last_write < heartbeat):
            probe = time.monotonic()
            if loading_reads.skip_waiting_tick(probe):
                metrics.count('loading_frame_reused')
                time.sleep(interval)
                continue
            if (loading_reads.can_use_clock(probe) and not sm._loading_column_conflicts
                    and not health.interrupted
                    and not feed.interrupted and not health.read_pause.waiting()):
                with metrics.span('game_api_clock'):
                    data = fetch(url=CLOCK_URL, timeout=.25, health=health)
                if loading_reads.hold_loading(data, feed, time.monotonic()):
                    # A clock-only tick refreshes the validated live session too.
                    champion.last = loading_reads.probe_at
                    metrics.count('loading_clock_only')
                    time.sleep(interval)
                    continue
                if health.read_pause.waiting():
                    # Do not bypass a 429/503. Withdraw the frame just like
                    # a failed full read, then let normal recovery take over.
                    metrics.count('loading_clock_' + (health.error or 'throttled'))
                    health.error = None  # An optional failure is not a full-feed disconnect.
                    received = time.monotonic()
                    loading_reads.pause_clock(received)
                    feed.update(None, None, received)
                else:
                    metrics.count('loading_clock_' + (health.error or 'recheck'))
                    health.error = None  # The full read owns the health edge.

        # Once the game API is live, polling champ select can repeatedly
        # launch PowerShell while the client is unavailable. A missing sample
        # must return to client discovery on this tick, without a second fetch.
        checked_live = live_last_tick
        s = None
        if checked_live:
            s = read_live()
        if s is not None:
            metrics.count('live_skipped_draft_poll')
            cs = None
        else:
            if checked_live:
                # The very first missed live frame can already be a new draft.
                # Do not reuse an old InProgress phase for another two seconds.
                _pt_cache['phase_at'] = 0.
            live_last_tick = False
            with metrics.span('lcu_poll'):
                cs = cst.poll(now)
        # A stale ChampSelect hint (including a session 404 or a log tail)
        # must not monopolise the loop after the game executable appears.
        # Only an actual 2999 packet may replace it, never a process name.
        if cst.key is not None and not checked_live:
            probe_time = time.monotonic()
            snapshot_failed = _pt_cache.get('process_probe_ids', ()) is None
            if ((_pt_cache.get('game_process') is True or snapshot_failed)
                    and probe_time >= next_draft_rescue):
                next_draft_rescue = probe_time + (_IDLE_RECHECK if snapshot_failed else 1.)
                metrics.count('draft_game_probe')
                s = read_live(timeout=_IDLE_GAME_TIMEOUT)
                if s is not None:
                    metrics.count('draft_game_rescued')
                    cst = ChampSelectTracker()
                    cs = None
                    sm.draft = None
        else:
            next_draft_rescue = 0.

        # A positive pregame reading rules out 2999 while idle. Unknown
        # phases keep their normal mid-game rescue.
        ph = _pt_cache.get('phase')
        # Wake the scanner before any further game/roster lookup. This is
        # preparation only. The scanner still requires a live KIWI frame.
        if feed is not None and (s is not None or cst.key is not None
                or _pt_cache.get('game_process') is True
                or (ph or _pt_cache.get('log_phase')) in (
                    'Matchmaking', 'ReadyCheck', 'ChampSelect', 'GameStart', 'InProgress')):
            feed.prepare_detector()
        if cs is None and cst.key is None and not checked_live and s is None:
            idle = sm.state in (OFFLINE, CHAMP_SELECT)
            if not idle_probe.due(ph, idle, time.time()):
                metrics.count('pregame_skipped_game_api')
            elif (loading_reads is not None and sm.state in (CHAMP_SELECT, LOADING, WAITING)
                  and loading_reads.wait_before_first(sm.state, last_mode, ph, time.monotonic())):
                metrics.count('loading_probe_deferred')
            else:
                quick = idle and ph in (None, 'None')
                s = read_live(timeout=_IDLE_GAME_TIMEOUT if quick else 1.2)
        # Either the 2999 miss or the final launch lookup can span the
        # phase-cache deadline. Resolve that edge once via the normal draft
        # gate. A new pick must never enter an unguarded loading lookup.
        launch_hero = None
        if cst.key is None and s is None and ph in ('GameStart', 'InProgress'):
            expires = _pt_cache.get('phase_at', 0.) + _PHASE_CACHE
            if ph == 'GameStart' and time.time() < expires:
                launch_hero = lcu_champion()
            if now < expires <= time.time():
                with metrics.span('lcu_poll'):
                    cs = cst.poll(time.time())
            # A failed final session can also invalidate the endpoint.
            ph = _pt_cache.get('phase')
        lobby_fields = lobby_display.poll(s is None and cst.key is None and cs is None, ph)
        if cs:
            champion.reset()
            if loading_reads is not None:
                loading_reads.reset()
            idle_probe.last_hint = None
            health.read_pause.clear()
            health.reset()
            if feed is not None:
                feed.end()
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
            loading_kiwi = False
            loading_ranked = False
            sm.state = cs['state']
            sm._dead_hits = 0
            sm.known_hero = (cs.get('heroId'), cs.get('hero'))
            sm.draft = cs.get('draft')
            sm.loading_roster, next_roster_poll = None, 0.0
            roster_query = None
            progress(f"选人 -> {cs.get('hero') or 'unknown'} (heroId={cs.get('heroId')})")
            time.sleep(interval)
            continue
        if cst.key is not None:
            if journal.failures or now-last_write >= heartbeat:
                hb = {'state': CHAMP_SELECT, 't': None, 'wall': round(now, 3),
                      'heroId': cst.key[0], 'hero': cst.key[1],
                      'level': None, 'source': cst.source}
                if cst.mode == 'KIWI':
                    hb['gameMode'] = cst.mode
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
            time.sleep(interval)
            continue

        live_last_tick = s is not None
        if live_last_tick:
            idle_probe.last_hint = None
        confirmed_lobby = False
        source = 'lcu2999'
        log_loading = None
        if (s is None and ph is None and sm.state in (CHAMP_SELECT, LOADING, WAITING)
                and sm.known_hero[0]):
            log_loading = _client_log.loading_phase(time.time())
        if log_loading:
            # Retain only our confirmed hero. The draft is not a loading roster.
            source = 'client-log-gameflow'
            sm.phase, sm.draft = log_loading, None
            loading_kiwi = _client_log.launch_kiwi
            sm.loading_roster, next_roster_poll = None, 0.0
        elif s is None:
            lobby_phase = ph or _pt_cache.get('log_phase')
            confirmed_lobby = lobby_phase in _PREGAME or lobby_phase in ('EndOfGame', 'PreEndOfGame', 'WaitingForStats')
            if confirmed_lobby or ph in _DRAFT_CLEAR or ph in ('ChampSelect', 'GameStart'):
                champion.reset()
            if confirmed_lobby:
                if _pt_cache.get('game_process') is False:
                    health.read_pause.clear()
                health.reset()
                if feed is not None:
                    feed.end(lobby=_detector_lobby(ph, time.time()))
            if ph == 'InProgress' and sm.state in (IN_GAME, DEATH):
                # The client can remain InProgress through a 2999 interruption.
                # Revoke the prior mode immediately, without replaying a loading
                # roster or issuing extra champion/draft requests while waiting.
                sm._dead_hits = 0
                if journal.failures or last_state != WAITING or now-last_write >= heartbeat:
                    emit({'state': WAITING, 't': None, 'wall': round(time.time(), 3), 'source': source})
                time.sleep(interval)
                continue
            effective_sm_phase = ph or _pt_cache.get('log_phase')
            sm.phase = LOADING if effective_sm_phase == 'GameStart' else (WAITING if effective_sm_phase == 'InProgress' else None)
            if effective_sm_phase == 'GameStart':
                sm.known_hero = launch_hero or lcu_champion()
                if sm.known_hero == (None, None) and sm.draft and sm.draft.get('selfChampionId'):
                    cid_d = sm.draft.get('selfChampionId')
                    entry_d = _champion_table().by_id.get(champion_id(cid_d))
                    sm.known_hero = (cid_d, entry_d[1] if entry_d else None)
            elif effective_sm_phase == 'InProgress':
                # The selection endpoint has closed. Do not let a second
                # phase read open a new draft inside this waiting event.
                _champ.pop('launch_checked', None)
                sm.known_hero = _champ['id'], _champ['name']
            else:
                sm.known_hero = None, None
            sm.draft = _launch_draft(ph) if sm.phase else None
            # The client's team list identifies membership, never physical
            # columns. Stop fetching it once it is complete for this draft.
            query = (sm.known_hero[0], sm.draft, _draft.get('queue_id'),
                     _pt_cache.get('client_pair'), (_pt_cache.get('pt') or (None,))[0],
                     bool(_draft.get('launch_veto')))
            if not sm.phase:
                loading_kiwi = False
                loading_ranked = False
                sm.loading_roster, next_roster_poll = None, 0.0
                roster_query = None
            elif (query == roster_query and (loading_kiwi or loading_ranked) and sm.loading_roster
                  and _full_teams([sm.loading_roster.get(side) for side in ('allies', 'enemies')])):
                metrics.count('loading_roster_reused')
            elif now >= next_roster_poll or roster_query != query:
                from copy import deepcopy
                roster_query = deepcopy(query)
                eligible = (not _draft.get('launch_veto')
                            and (sm.draft or {}).get('kiwiConfirmed') is not False)
                draft_qid = (sm.draft or {}).get('queueId') or _draft.get('queue_id')
                draft_ranked = bool(
                    draft_qid in (420, 440)
                    or (sm.draft or {}).get('isRankedTest') is True
                    or (last_session_meta and (
                        last_session_meta.get('queueId') in (420, 440)
                        or last_session_meta.get('isRankedTest') is True
                    ))
                )
                flow = _gameflow_session() if (eligible or draft_ranked) and _pt_cache.get('pt') else None
                loading_kiwi = eligible and _flow_kiwi(flow, ('GameStart','InProgress')) is True
                if loading_kiwi and _draft.get('queue_id') is not None:
                    game = flow['gameData']
                    queue = game.get('queue', {})
                    ids = (flow.get('queueId'), game.get('queueId'), queue.get('queueId'), queue.get('id'))
                    loading_kiwi = all(qid == _draft['queue_id'] for qid in ids if qid is not None)
                loading_ranked = bool(not loading_kiwi and draft_ranked)
                if not loading_kiwi and not loading_ranked and isinstance(flow, dict):
                    from ranked_counter import queue_metadata as _qmeta
                    _qm = _qmeta(flow)
                    loading_ranked = bool(_qm.get('isRanked') or _qm.get('isRankedTest'))
                sm.loading_roster = lcu_loading_roster(sm.draft, session=flow) if (loading_kiwi or loading_ranked) else None
                next_roster_poll = now + 2
        else:
            _client_log.launch_at = None
            roster_query = None
            loading_kiwi = False
            loading_ranked = False
            sm.phase = None
            if not checked_live:
                _forget_draft()
            if not isinstance(s.get('t'), (int,float)) or s['t'] >= 1:
                sm.loading_roster, next_roster_poll = None, 0.0
        evs = sm.feed(s)
        effective_phase = ph or _pt_cache.get('log_phase')
        if sm.state == OFFLINE and effective_phase is None and last_session_meta:
            if offline_meta_since is None:
                offline_meta_since = now
        else:
            offline_meta_since = None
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
        wrote = False
        for kind, payload in evs:
            if s is None and sm.phase and loading_kiwi and payload.get('state') in (LOADING, WAITING):
                payload['gameMode'] = 'KIWI'
            fresh = journal.failures or (now - last_write) >= heartbeat
            if (kind == 'state' or fresh or phase_or_queue_changed or payload.get('state') != last_state or payload.get('gameMode') != last_mode
                    or payload.get('state') in (LOADING, WAITING)
                    and (payload.get('heroId') != last_hero or payload.get('draft') != last_draft)
                    or (payload.get('state') in (IN_GAME, DEATH)
                        and (payload.get('heroId') != last_hero or payload.get('level') != last_level))
                    or payload.get('inventoryIds') != last_inventory
                    or payload.get('loadingRoster') != last_roster):
                payload = _apply_session_metadata(dict(payload, wall=round(now, 3), source=source), active_meta)
                emit(payload, confirmed_lobby)
                wrote = True
                if kind == 'state':
                    progress(f"状态 -> {payload['state']}" + (f" (复活 {payload.get('respawn')}s)"
                                                             if payload.get('respawn') else ''))
        if not wrote and (journal.failures or (now - last_write) >= heartbeat
                          or phase_or_queue_changed
                          or (sm.state == OFFLINE and lobby_fields != last_lobby_fields)
                          or (last_idle and not _restart_idle(time.time()))):
            payload = _apply_session_metadata(
                {'state': sm.state, 't': None, 'wall': round(now, 3), 'source': source},
                active_meta,
            )
            if last_mode and sm.state != OFFLINE and not payload.get('gameMode'):
                payload['gameMode'] = last_mode
            emit(payload, confirmed_lobby)
        if resumed_frame and journal.failures:
            # Still no disk recovery. Keep the live channel moving this tick.
            feed.update(*resumed_frame)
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

