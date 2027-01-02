"""Low-frequency Windows process counters shared by the desktop and workbench."""
import argparse
import ctypes as C
from ctypes import wintypes as W
from collections import deque
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
import winreg

import perf_windows as win

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'verification/assistant-monitor'
BRIDGE = ROOT / 'research/display-logic-20261118/card-review/style-gallery/media/assistant-monitor-latest.js'
LOCAL = Path(os.environ['LOCALAPPDATA'])
PLAYER_OUTPUT = LOCAL / 'LOLHextechAssistant/performance'
REQUESTED_EXE = None
BUNDLES = LOCAL / 'HextechRuneAssistant/bundles'
TEMP = Path(os.environ.get('TEMP') or os.environ.get('TMP') or LOCAL/'Temp')
BUNDLE_PARENTS = (BUNDLES, TEMP/'HextechRuneAssistant/bundles', LOCAL/'Hextech', TEMP/'Hextech')
WORKER_IMAGES = {'python.exe': 'python', 'pythonw.exe': 'python', 'node.exe': 'node'}
QUERY_LIMITED = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION, including memory counters
STILL_ACTIVE = 259
LOGS = LOCAL / 'LOLHextechAssistant/run/out'
ROOT_NAME = '海克斯符文助手.exe'
LEGACY_ROOT_NAMES = ('海斗小抄.exe',)
APP_DIR = LOCAL / 'LOLHextechAssistant/app'
DESKTOP_NAME = '海克斯符文助手.exe'
LINK_NAME = '海克斯助手游戏联动.exe'
LINK_KEY = r'Software\LOLHextechAssistant\LeagueIntegration'
KEY = 'LOLHextechAssistant.WorkbenchPerformance'
RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
HANDLE = win.K
WINDOW, ACTIVE, IDLE = 900, 5, 30
CHUNK, BACKUPS = 8 * 1024**2, 3
FIELDS = ('cpuPct', 'privateMiB', 'workingSetMiB', 'readKiBs', 'writeKiBs', 'privateWorkingSetMiB')
CUMULATIVE = ('cpuPct', 'readKiBs', 'writeKiBs')
PROCESSORS = os.cpu_count() or 1
EVENT = 'Local\\' + KEY + '.Stop'
LOCK = 'Local\\' + KEY + '.Instance'
HANDLE.CreateMutexW.argtypes = (C.c_void_p, W.BOOL, W.LPCWSTR)
HANDLE.CreateMutexW.restype = W.HANDLE
HANDLE.CreateEventW.argtypes = (C.c_void_p, W.BOOL, W.BOOL, W.LPCWSTR)
HANDLE.CreateEventW.restype = W.HANDLE
HANDLE.OpenEventW.argtypes = (W.DWORD, W.BOOL, W.LPCWSTR)
HANDLE.OpenEventW.restype = W.HANDLE
HANDLE.WaitForSingleObject.argtypes = (W.HANDLE, W.DWORD)
HANDLE.SetEvent.argtypes = (W.HANDLE,)
NATIVE = C.WinDLL('ntdll')
NATIVE.NtQueryInformationProcess.argtypes = (W.HANDLE, W.ULONG, C.c_void_p, W.ULONG, C.POINTER(W.ULONG))


class UnicodeString(C.Structure):
    _fields_ = [('length', W.USHORT), ('capacity', W.USHORT), ('buffer', C.c_void_p)]


def installed_image(path, name):
    # LeagueLinkSetup installs the pair under app/<ProductVersion> only.
    version = path.parent.name.split('.')
    return (path.name.casefold() == name.casefold() and path.parent.parent == APP_DIR
            and len(version) in (3, 4) and all(v.isascii() and v.isdigit() for v in version))


def worker_bundle(path):
    """Match StandaloneBundle.Prepare, including short paths and the portable ZIP."""
    runtime = WORKER_IMAGES.get(path.name.casefold())
    if not runtime or path.parent.name.casefold() != runtime or path.parent.parent.name.casefold() != 'runtime':
        return None
    home = path.parent.parent.parent
    if REQUESTED_EXE and home == REQUESTED_EXE.parent / '_internal':
        return home
    # The desktop's actual bundled interpreter also covers a custom Windows temp path.
    if ROOT.name == 'mvp' and home == ROOT.parent:
        return home
    name = home.name.casefold()
    if (home.parent in BUNDLE_PARENTS and len(name) == 23 and name.startswith('r6-')
            and all(ch in '0123456789abcdef' for ch in name[3:])):
        return home
    return None


def linked_helper():
    # A running workbench can outlive an update and rebind.
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, LINK_KEY) as key:
            value, kind = winreg.QueryValueEx(key, 'LinkExecutable')
        if kind == winreg.REG_SZ and isinstance(value, str):
            path = Path(value)
            if installed_image(path, LINK_NAME):
                return path
    except OSError:
        pass
    return None


def is_assistant_root_name(name):
    """Match current & legacy assistant executable names (installed or versioned portable EXE)."""
    if not isinstance(name, str) or not name.strip():
        return False
    low = name.strip().casefold()
    if low == ROOT_NAME.casefold() or any(low == legacy.casefold() for legacy in LEGACY_ROOT_NAMES):
        return True
    return low == 'hextechassistant.exe' or (low.startswith('hextechassistant-') and low.endswith('.exe'))


def _is_ranked_like_state(state_row):
    if not isinstance(state_row, dict):
        return False
    if state_row.get('queueId') in (420, 440):
        return True
    try:
        from ranked_counter import is_ranked_test_event
        if not is_ranked_test_event(state_row):
            return False
        settings_path = LOGS.parent / 'settings.json'
        if settings_path.is_file():
            cfg = json.loads(settings_path.read_text('utf-8-sig'))
            return isinstance(cfg, dict) and cfg.get('ranked_custom_practice_enabled') is True
    except Exception:
        pass
    return False


def root_role(handle):
    # Query only positively identified assistant launchers. Never persist arguments.
    size = W.ULONG()
    NATIVE.NtQueryInformationProcess(handle, 60, None, 0, C.byref(size))
    if not 0 < size.value <= 131072:
        return '桌面或监听器'
    buf = C.create_string_buffer(size.value)
    if NATIVE.NtQueryInformationProcess(handle, 60, buf, len(buf), C.byref(size)) != 0:
        return '桌面或监听器'
    arg = UnicodeString.from_buffer(buf)
    if not arg.buffer or not C.addressof(buf) <= arg.buffer <= C.addressof(buf)+len(buf)-arg.length:
        return '桌面或监听器'
    args = C.wstring_at(arg.buffer, arg.length // 2).lower().split()
    if '--playbook' in args:
        return '玩法键'
    if '--watch-league' in args:
        return '启动监听'
    return '桌面（自动）' if '--league-auto-start' in args or '--league-client' in args else '桌面（手动）'


def stamp():
    return dt.datetime.now().astimezone().isoformat(timespec='seconds')


def pack(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(data, encoding='utf-8')
    for attempt in range(3):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if attempt == 2:
                raise
            time.sleep(.025)


def last_line(path, max_age=55):
    try:
        if abs(time.time()-path.stat().st_mtime) > max_age:
            return {}
        with path.open('rb') as f:
            length = f.seek(0, 2)
            size = 2048
            while True:
                f.seek(max(0, length-size))
                lines = f.read().splitlines()
                if length <= size or len(lines) >= 3 or size >= 65536:
                    break
                size *= 2
        for line in reversed(lines[-2:]):
            try:
                return json.loads(line)
            except ValueError:
                pass
    except OSError:
        pass
    return {}


def health():
    try:
        data = json.loads((LOGS/'assistant-health.json').read_text('utf-8-sig'))
        wall = float(data['wall'])
        if data.get('state') == 'running' and abs(time.time()-wall) <= 55:
            workers = {w['pid']: w['name'] for w in data['workers'] if w['alive'] is True}
            workers[data['pid']] = '监督器'
            if all(type(pid) is int and 0 < pid <= 0xffffffff for pid in workers):
                return round(wall * 1e7) + 116444736000000000, data['pid'], workers
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        pass
    return 0, None, {}


class MemoryEx2(win.Memory):
    # PROCESS_MEMORY_COUNTERS_EX2 appends these two fields to the EX layout.
    _fields_ = [('private_rss', C.c_size_t), ('shared_commit', C.c_uint64)]


def memory_usage(handle):
    # Older Windows builds may accept the larger buffer but only write the EX
    # prefix. An unwritten field must not turn into a measured zero.
    m = MemoryEx2()
    m.cb = C.sizeof(m)
    m.private_rss = C.c_size_t(-1).value
    if not win.P.GetProcessMemoryInfo(handle, C.byref(m), m.cb):
        m = win.Memory()
        m.cb = C.sizeof(m)
        if not win.P.GetProcessMemoryInfo(handle, C.byref(m), m.cb):
            return None, None, None
    private_rss = None
    if isinstance(m, MemoryEx2) and m.cb >= C.sizeof(m) and m.private_rss <= m.rss:
        private_rss = m.private_rss / 1024**2
    return m.private / 1024**2, m.rss / 1024**2, private_rss


def process_times(handle):
    a, b, k, u = (W.FILETIME() for _ in range(4))
    if not HANDLE.GetProcessTimes(handle, C.byref(a), C.byref(b), C.byref(k), C.byref(u)):
        return None
    return win.ticks(a), (win.ticks(k)+win.ticks(u))/1e7


def counters(handle, times):
    if not times:
        return None
    commit, rss, private_rss = memory_usage(handle)
    io = win.IO()
    got_io = HANDLE.GetProcessIoCounters(handle, C.byref(io))
    return (*times, commit, rss, io.read_bytes if got_io else None, io.write_bytes if got_io else None, private_rss)


def values(now, before, elapsed):
    result = dict.fromkeys(FIELDS)
    if now:
        result.update(privateMiB=now[2], workingSetMiB=now[3], privateWorkingSetMiB=now[6] if len(now)>6 else None)
        if before and now[0] == before[0] and 0 < elapsed < 90:
            for key, idx, scale in [('cpuPct', 1, 100/PROCESSORS), ('readKiBs', 4, 1/1024), ('writeKiBs', 5, 1/1024)]:
                if now[idx] is not None and before[idx] is not None and now[idx] >= before[idx]:
                    result[key] = (now[idx]-before[idx])*scale/elapsed
    return {k: round(v, 3) if v is not None else None for k,v in result.items()}


def combined(rows, incomplete=False):
    return {k: round(sum(r[k] for r in rows), 3) if not incomplete and all(r[k] is not None for r in rows) else None for k in FIELDS}


class Collector:
    def __init__(self):
        self.prior = {}
        self.cached_roots = {}
        try:
            self.builds = json.loads((OUTPUT/'build-fingerprints.json').read_text('utf-8'))
            if not isinstance(self.builds,dict):
                self.builds = {}
        except (OSError,ValueError):
            self.builds = {}
        self.last_mono = None
        self.self_prior = None
        self.stage_cache = {}

    def root_build(self, path):
        # A given file is read once per path/size/mtime, independent of process restarts.
        try:
            s = path.stat()
            key = f'{path}|{s.st_size}|{s.st_mtime_ns}'
            if key not in self.builds:
                with path.open('rb') as file:
                    self.builds[key] = hashlib.file_digest(file, 'sha256').hexdigest()[:8].upper()
                if len(self.builds)>32:
                    del self.builds[next(iter(self.builds))]
                atomic(OUTPUT/'build-fingerprints.json', pack(self.builds))
            return self.builds[key]
        except OSError:
            return '未知'

    def sample(self):
        now, wall = time.monotonic(), time.time()
        elapsed = now - self.last_mono if self.last_mono is not None else 0
        self.last_mono = now
        snap = win.processes()
        names = {p['name'].lower() for p in snap.values()}
        health_time, supervisor, workers = health()
        owned_health = False
        nodes = {}
        unavailable = []
        helper = linked_helper()
        # The downloaded file can be renamed. Only trust the exact path supplied
        # by the desktop, the installed copy, or a known local workbench build.
        launchers = {path for path in (REQUESTED_EXE, helper) if path}
        if not REQUESTED_EXE and ROOT.name != 'mvp':
            launchers.update(ROOT / folder / ROOT_NAME for folder in ('release', 'standalone-preview-build'))
        root_names = {path.name.casefold() for path in launchers} | {ROOT_NAME.casefold(), DESKTOP_NAME.casefold(), LINK_NAME.casefold()} | {n.casefold() for n in LEGACY_ROOT_NAMES}
        roots = {
            pid for pid, p in snap.items()
            if is_assistant_root_name(p['name']) or p['name'].casefold() in root_names
        }
        # Visit the live trees before attempting to recover orphaned workers.
        frontier = list(self.prior.keys() & snap.keys())
        if supervisor in snap:
            frontier.append(supervisor)
        frontier.extend(roots)
        children = {}
        for p in snap.values():
            if p['name'].casefold() in WORKER_IMAGES:
                children.setdefault(p['parent'], []).append(p['pid'])
        visited = set()
        while frontier:
            pid = frontier.pop()
            if pid in visited or pid == os.getpid():
                continue
            visited.add(pid)
            name = snap[pid]['name'].casefold()
            if pid not in roots and name not in WORKER_IMAGES:
                continue
            # Never reopen a PID between verification and sampling. An exited
            # worker can hand its number to another program at any time.
            handle = HANDLE.OpenProcess(QUERY_LIMITED, False, pid)
            if not handle:
                if pid in roots or pid in self.prior or pid in workers:
                    unavailable.append(pid)
                continue
            try:
                path = Path(win.path_for(handle))
                if not path.is_absolute():
                    if pid in roots or pid in self.prior or pid in workers:
                        unavailable.append(pid)
                    continue
                if path.name.casefold() != name:
                    continue
                root = pid in roots and (path in launchers or is_assistant_root_name(path.name) or installed_image(path, DESKTOP_NAME) or installed_image(path, LINK_NAME))
                bundle = None if root else worker_bundle(path)
                if not root and not bundle:
                    continue
                times = process_times(handle)
                status = W.DWORD()
                if not times or times[0] <= 0 or not HANDLE.GetExitCodeProcess(handle, C.byref(status)):
                    unavailable.append(pid)
                    continue
                if status.value != STILL_ACTIVE:
                    continue
                created = times[0]
                old = self.prior.get(pid)
                if old and (old['path'] != path or old['raw'][0] != created):
                    old = None
                parent_id = snap[pid]['parent']
                parent = nodes.get(parent_id)
                from_parent = (parent and parent['raw'][0] <= created
                               and (parent['root'] or parent['bundle'] == bundle))
                from_health = (not root and pid in workers and created <= health_time
                               and name in ('python.exe', 'pythonw.exe')
                               and (pid == supervisor or parent_id == supervisor and from_parent))
                if not (root or from_parent or old or from_health):
                    continue
                raw = counters(handle, times)
                if root:
                    cache_key = (pid, created, path)
                    if cache_key not in self.cached_roots:
                        role = root_role(handle)
                        if name == LINK_NAME.casefold() and role != '玩法键':
                            role = '启动监听' if role == '桌面（手动）' else '联动或玩法键'
                        self.cached_roots[cache_key] = (role, self.root_build(path))
                    role, build = self.cached_roots[cache_key]
                else:
                    role = old['role'] if old else '内部组件'
                    if from_health:
                        role = workers[pid]
                        owned_health = True
                    # Only inherit through a verified parent. A surviving orphan
                    # keeps its previous build until its process identity changes.
                    build = old['build'] if old else '资源包 '+bundle.name
                    if from_parent:
                        build = parent['build']
                nodes[pid] = dict(raw=raw, role=role, build=build, path=path, root=root, bundle=bundle)
                frontier.extend(children.get(pid, ()))
            finally:
                HANDLE.CloseHandle(handle)
        roles = []
        for pid, node in sorted(nodes.items()):
            old = self.prior.get(pid)
            rates = values(node['raw'], old['raw'] if old and old['path'] == node['path'] else None, elapsed)
            roles.append(dict(pid=pid, role=node['role'], build=node['build'], **rates))
        departed = sorted(pid for pid,old in self.prior.items()
                          if pid not in nodes or old['raw'][0] != nodes[pid]['raw'][0] or old['path'] != nodes[pid]['path'])
        self.prior = nodes
        active_roots = {(pid,n['raw'][0],n['path']) for pid,n in nodes.items() if n['root']}
        self.cached_roots = {k:v for k,v in self.cached_roots.items() if k in active_roots}
        # Counts at t describe currently live processes. Short-lived processes between polls can be missed.
        monitor_handle = HANDLE.OpenProcess(QUERY_LIMITED, False, os.getpid())
        try:
            raw_self = counters(monitor_handle, process_times(monitor_handle)) if monitor_handle else None
        finally:
            if monitor_handle:
                HANDLE.CloseHandle(monitor_handle)
        own = values(raw_self, self.self_prior, elapsed)
        self.self_prior = raw_self
        state_row = last_line(LOGS/'states.jsonl', 12) if owned_health else {}
        state = state_row.get('state') if isinstance(state_row, dict) else None
        is_ranked = isinstance(state_row, dict) and (
            state_row.get('queueId') in (420, 440) or _is_ranked_like_state(state_row)
        )
        if 'league of legends.exe' in names:
            phase = {'death':'阵亡','loading':'加载','waiting':'加载'}.get(state, '对局')
            if owned_health and not is_ranked and last_line(LOGS/'slot-log.jsonl', 2).get('page_visible') is True:
                phase = '选卡'
        elif names & {'leagueclient.exe','leagueclientux.exe'}:
            phase = {'champ_select':'选人','loading':'加载','waiting':'加载'}.get(state, '联盟客户端')
        else:
            phase = '联盟未运行' if snap else '阶段未知'
        active = any(r['role'] != '启动监听' for r in roles) or phase in ('对局','加载','阵亡')
        recent_stages = []
        for source in ('advisor','detection','overlay','state') if owned_health else ():
            path = LOGS/('performance-'+source+'.jsonl')
            try:
                mtime = path.stat().st_mtime_ns
            except OSError:
                continue
            if abs(time.time()-mtime/1e9) > 55:
                continue
            if source not in self.stage_cache or self.stage_cache[source][0] != mtime:
                self.stage_cache[source] = (mtime, last_line(path))
            info = self.stage_cache[source][1]
            item = nodes.get(info.get('pid'))
            if not item or info.get('wall',0) < item['raw'][0]/1e7-11644473600:
                continue
            for name, stage in info.get('stages',{}).items():
                recent_stages.append(dict(role=item['role'],pid=info['pid'],build=item['build'],stage=name,count=stage.get('count'),meanMs=stage.get('meanMs'),
                                          p95Ms=stage.get('recentP95Ms'),maxMs=stage.get('maxMs'),wall=info['wall']))
        current = combined(roles, bool(unavailable) or not snap)
        if departed:
            # CPU / IO of a process that finished between two polls is unknown for this interval.
            current.update(dict.fromkeys(CUMULATIVE))
        return dict(wall=wall, sampledAt=stamp(), phase=phase, intervalSeconds=ACTIVE if active else IDLE,
                    seconds=round(elapsed,3), current=current, monitor=own, departedPids=departed,
                    roles=roles, unavailablePids=unavailable, snapshotAvailable=bool(snap),
                    stages=sorted(recent_stages,key=lambda x:x['maxMs'] or 0,reverse=True))


def summarize(rows, lower):
    # Time-weighted quantiles. A rate represents the preceding interval. Sleep gaps carry no weight.
    out = {}
    for key in FIELDS:
        points, changes = [], []
        prev = None
        peak = peak_at = peak_wall = None
        for r in rows:
            value = r['current'].get(key)  # Pre-EX2 history contains no private working set.
            duration = min(r['seconds'], max(0, r['wall']-lower))
            # The initial memory reading is an instantaneous measurement. It
            # counts towards the peak but carries no weight in the time average.
            first = key not in CUMULATIVE and r['seconds'] == 0 and r['wall'] >= lower
            if value is None or not first and (not 0 < r['seconds'] < 90 or duration <= 0):
                prev = None
                continue
            if peak is None or value > peak or (value == peak and r['wall'] >= peak_wall):
                peak, peak_at, peak_wall = value, r.get('sampledAt'), r['wall']
            if first:
                prev = None
                continue
            points.append((value, duration))
            if prev and abs(r['wall']-r['seconds']-prev[0]) < 2:
                changes.append(abs(value-prev[1]))
            prev = (r['wall'], value)
        ordered = sorted(points)
        weight = sum(w for v,w in points)
        if not ordered:
            out[key] = dict(mean=None, p95=None, peak=peak, peakAt=peak_at, jitter=None)
        else:
            accum = 0
            for q95, w in ordered:
                accum += w
                if accum >= .95*weight:
                    break
            out[key] = dict(mean=round(sum(v*w for v,w in points)/weight,3),p95=q95,peak=peak,peakAt=peak_at,
                            jitter=round(statistics.fmean(changes),3) if changes else None)
        out[key].update(samples=len(points), coverageSeconds=round(weight,1))
    return out


def tail_rows(path, cutoff):
    try:
        with path.open('rb') as f:
            offset=max(0,f.seek(0,2)-4*1024**2)
            f.seek(offset)
            if offset:
                f.readline()
            for line in f:
                try:
                    r=json.loads(line)
                    if r['wall']>=cutoff:
                        yield r
                except (ValueError,KeyError,TypeError):
                    continue
    except FileNotFoundError:
        return


def append(row, name='samples', limit=CHUNK):
    p=OUTPUT/(name+'.jsonl')
    line=(pack(row)+'\n').encode('utf-8')
    if p.exists() and p.stat().st_size+len(line)>limit:
        for i in range(BACKUPS,0,-1):
            old=p if i==1 else OUTPUT/f'{name}.{i-1}.jsonl'
            if old.exists():
                old.replace(OUTPUT/f'{name}.{i}.jsonl')
    with p.open('ab') as f:
        f.write(line)


def publish(report):
    raw=pack(report)
    atomic(OUTPUT/'latest.json',raw)
    if BRIDGE is not None:
        atomic(BRIDGE,'window.HextechPerfReading?.('+raw.replace('<','\\u003c')+');\n')
    if PLAYER_OUTPUT != OUTPUT:
        atomic(PLAYER_OUTPUT/'latest.json',raw)


def run():
    mutex=HANDLE.CreateMutexW(None,False,LOCK)
    if not mutex:
        raise C.WinError(C.get_last_error())
    if C.get_last_error()==183:
        HANDLE.CloseHandle(mutex)
        return
    stop=HANDLE.CreateEventW(None,True,False,EVENT)
    if not stop:
        raise C.WinError(C.get_last_error())
    OUTPUT.mkdir(parents=True,exist_ok=True)
    start=time.time()
    history=deque(r for f in ('samples.1.jsonl','samples.jsonl') for r in tail_rows(OUTPUT/f,start-WINDOW))
    collector=Collector()
    report={}
    seen_stages=set()
    try:
        while True:
            started=time.monotonic()
            delay=ACTIVE
            try:
                row=collector.sample()
                # Keep full per-role counters in bounded disk history; only totals are held for rolling stats.
                record={k:v for k,v in row.items() if k!='stages'}
                append(record)
                current_stages={(s['pid'],s['wall']) for s in row['stages']}
                new_stages=[s for s in row['stages'] if (s['pid'],s['wall']) not in seen_stages]
                if new_stages:
                    append(dict(sampledAt=row['sampledAt'],phase=row['phase'],stages=new_stages),'stages',1024**2)
                seen_stages=current_stages
                history.append(record)
                lower=row['wall']-WINDOW
                while history and history[0]['wall']<lower:
                    history.popleft()
                stats=summarize(history,lower)
                phase_stats=[]
                for phase in sorted({r['phase'] for r in history}):
                    samples=[r for r in history if r['phase']==phase]
                    sub=summarize(samples,lower)
                    phase_stats.append(dict(phase=phase,samples=len(samples),coverageSeconds=sub['privateMiB']['coverageSeconds'],stats=sub))
                report=dict(schema=1,running=True,monitorPid=os.getpid(),windowSeconds=WINDOW,samples=len(history),
                            logicalProcessors=PROCESSORS,
                            coverageSeconds=stats['privateMiB']['coverageSeconds'],stats=stats,phaseStats=phase_stats,**row)
                publish(report)
                delay=row['intervalSeconds']
            except (OSError,ValueError,KeyError,TypeError) as exc:
                # Replace stale 'running' values with a timestamped error without filling disk.
                atomic(OUTPUT/'error.json',pack(dict(sampledAt=stamp(),error=type(exc).__name__,message=str(exc)[:300])))
            if HANDLE.WaitForSingleObject(stop,max(0,round((delay-(time.monotonic()-started))*1000)))==0:
                break
    finally:
        if report:
            report.update(running=False,stoppedAt=stamp())
            publish(report)
        HANDLE.CloseHandle(stop)
        HANDLE.CloseHandle(mutex)


def cli():
    global OUTPUT, BRIDGE, REQUESTED_EXE, LOGS
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['player','run','start','restart','stop','install','uninstall','status'])
    parser.add_argument('--assistant-exe',type=Path)
    args=parser.parse_args()
    action=args.action
    if action=='player':
        OUTPUT=PLAYER_OUTPUT
        BRIDGE=None
        REQUESTED_EXE=args.assistant_exe
        if os.environ.get('LOL_PROBE'):
            LOGS=Path(os.environ['LOL_PROBE'])/'out'
        run()
        return
    pythonw=Path(sys.executable).with_name('pythonw.exe')
    command=[str(pythonw),str(Path(__file__).resolve()),'run']
    if action=='run':
        run()
        return
    if action in ('install','uninstall'):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,RUN_KEY,0,winreg.KEY_SET_VALUE|winreg.KEY_QUERY_VALUE) as k:
            if action=='install':
                if not pythonw.is_file():
                    raise FileNotFoundError(pythonw)
                winreg.SetValueEx(k,KEY,0,winreg.REG_SZ,subprocess.list2cmdline(command))
            else:
                try:
                    winreg.DeleteValue(k,KEY)
                except FileNotFoundError:
                    pass
    if action in ('stop','uninstall','restart'):
        event=HANDLE.OpenEventW(2,False,EVENT)
        if event:
            HANDLE.SetEvent(event)
            HANDLE.CloseHandle(event)
            deadline=time.monotonic()+10
            while event := HANDLE.OpenEventW(2,False,EVENT):
                HANDLE.CloseHandle(event)
                if time.monotonic() > deadline:
                    raise TimeoutError('采集器正在写入最后一条快照')
                time.sleep(.1)
    if action in ('start','install','restart'):
        subprocess.Popen(command,creationflags=subprocess.DETACHED_PROCESS,
                         close_fds=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    if action=='status':
        print((OUTPUT/'latest.json').read_text('utf-8') if (OUTPUT/'latest.json').is_file() else '尚无采样')


if __name__=='__main__':
    cli()

