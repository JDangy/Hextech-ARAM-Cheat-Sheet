"""一键启动: 等级检测 + 推荐计算 + 屏幕面板 + 状态识别, 四个进程一起看着, 挂了自动重启。

用法:
  双击根目录的 启动助手.bat    (等价于 pythonw mvp/vision/start.py)
  python start.py --stop      停止 (等价于在 out 目录建一个 STOP 文件)

后台监督选卡识别、推荐、面板和对局状态进程。日志写入 out/assistant.log。
"""
import os
import json
import subprocess
import sys
import time
from collections import deque
from perf_runtime import configure_threads
configure_threads()

for _s in (sys.stdout, sys.stderr):      # pythonw 下 stdout 是 None, 不能直接 reconfigure
    if _s is not None:
        try:
            _s.reconfigure(encoding='utf-8')
        except (AttributeError, ValueError):
            pass
HERE = os.path.dirname(os.path.abspath(__file__))
PROBE = os.environ.get('LOL_PROBE') or os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Temp', 'lol-probe')
OUT = os.path.join(PROBE, 'out')
STOP, LOG = os.path.join(OUT, 'STOP'), os.path.join(OUT, 'assistant.log')
LOCK = os.path.join(OUT, 'assistant.pid')
HEALTH = os.path.join(OUT, 'assistant-health.json')
CREATE_NO_WINDOW = 0x08000000
sys.path.insert(0, HERE)

from launch import running_assistant  # noqa: E402


def say(msg):
    """pythonw 下没有 stdout, print 会抛 AttributeError; 所有输出都走这里。"""
    for s in (sys.stdout, sys.__stdout__):
        if s is None:
            continue
        try:
            print(msg, file=s, flush=True)
            return
        except (AttributeError, OSError, ValueError):
            continue


# Supervisor is single-threaded. Keep the most recent diagnostics when
# the reader briefly holds assistant.log, without a timer or an extra file.
_pending_logs = deque(maxlen=24)


def _flush_logs(line=None):
    try:
        with open(LOG, 'a', encoding='utf-8') as f:
            if _pending_logs:
                f.writelines(_pending_logs)
            if line is not None:
                f.write(line + '\n')
    except OSError:
        if line is not None:
            _pending_logs.append(line[:2048] + '\n')
    else:
        _pending_logs.clear()


def log(msg):
    line = f'[{time.strftime("%F %T")}] {msg}'
    say(line)
    _flush_logs(line)


def running_instance():
    return running_assistant(LOCK)


_health_error = None
_progress_reader = None


def _publish_health(path, data):
    temp = path + '.tmp'
    with open(temp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(temp, path)


def write_health(procs, state='running'):
    """One normal write. If another reader pins the primary, publish independently."""
    global _health_error
    if _pending_logs:
        _flush_logs()
    try:
        data = {'pid': os.getpid(), 'wall': time.time(), 'state': state,
                'workers': [{'name': name, 'pid': p.pid, 'alive': p.poll() is None}
                            for name, p in procs.items()]}
    except OSError as error:
        # An inconclusive process poll is never proof of life or a reason to respawn.
        code = getattr(error, 'winerror', None) or error.errno or -1
        if _health_error != ('poll', code):
            log(f'后台状态查询失败，系统错误码 {code}，下次心跳重试')
            _health_error = ('poll', code)
        return
    try:
        if _progress_reader is not None and state == 'running':
            try:
                data['progress'] = _progress_reader.read(data['workers'])
            except Exception:
                data['progress'] = 5  # Diagnostics must never interrupt supervision.
        _publish_health(HEALTH, data)
    except OSError as error:
        code = getattr(error, 'winerror', None) or error.errno or -1
        alt = None
        try:
            _publish_health(HEALTH + '.alt', data)
        except OSError as second:
            alt = getattr(second, 'winerror', None) or second.errno or -1
        if _health_error != (code, alt):
            status = '备用记录已写入' if alt is None else f'备用记录也未写入，错误码 {alt}'
            log(f'后台状态写入失败，系统错误码 {code}，{status}，下次心跳重试')
            _health_error = (code, alt)
    else:
        if _health_error is not None:
            log('后台状态写入已恢复')
            _health_error = None



def _sharing_conflict(path, error):
    # CPython's CRT open() can collapse sharing violations and ACL denials
    # into errno 13. Verify the exact existing file without changing it.
    if getattr(error, 'filename', None) != path:
        return False
    code = getattr(error, 'winerror', None)
    destination = getattr(error, 'filename2', None)
    if destination is not None:
        if (path, destination) != (LOCK + '.tmp', LOCK):
            return False
        if code in (32, 33):
            return True
        # MoveFileEx reports ACCESS_DENIED when a reader of the old PID
        # omitted FILE_SHARE_DELETE. Confirm a sharing conflict without
        # truncating or deleting either file. A real access denial is final.
        return (os.name == 'nt' and code == 5
                and _locked_for(LOCK, 0x00010000))  # DELETE access only
    if code is not None:
        return code in (32, 33)
    if os.name != 'nt' or not isinstance(error, PermissionError) or error.errno != 13:
        return False
    access = {LOCK: 0x80000000, LOCK+'.guard': 0xc0000000, LOCK+'.tmp': 0x40000000}
    return path in access and _locked_for(path, access[path])


def _locked_for(path, access):
    import ctypes as c
    from ctypes import wintypes as w
    k = c.WinDLL('kernel32', use_last_error=True)
    k.CreateFileW.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
    k.CreateFileW.restype = w.HANDLE
    k.CloseHandle.argtypes = (w.HANDLE,)
    # SHARE_READ|WRITE|DELETE, OPEN_EXISTING, OPEN_REPARSE_POINT.
    h = k.CreateFileW(path, access, 7, None, 3, 0x00200000, None)
    if h == w.HANDLE(-1).value:
        return c.get_last_error() in (32, 33)
    k.CloseHandle(h)
    return False


def _stop_pending():
    try:
        os.stat(STOP)
    except FileNotFoundError:
        return False
    except OSError:
        pass
    return True


def _preflight(path, attempt):
    # Only transient file sharing, never retry the exclusive byte-range lock.
    # No new stop request may be mistaken for a stale flag during this wait.
    for index, delay in enumerate((.04, .08, .12, 0)):
        try:
            return attempt(index > 0)
        except OSError as error:
            if not delay or not _sharing_conflict(path, error) or _stop_pending():
                raise
            time.sleep(delay)
            if _stop_pending():
                raise


def _prepare_pid(retry):
    if retry:
        # An older release may not participate in the current guard protocol.
        try:
            old = running_instance()
        except OSError as error:
            log(f'无法确认上一个助手的进程身份，已取消本次启动：{error}')
            return 23
        if old:
            log(f'助手已经在运行 (进程 {old})，取消重复启动')
            return 21
    with open(LOCK + '.tmp', 'w', encoding='ascii') as stream:
        stream.write(str(os.getpid()))
    # Share the same retry budget for opening, writing and committing.
    # Every retry rechecks the older supervisor before touching its PID.
    os.replace(LOCK + '.tmp', LOCK)
    return 0


def main():
    if '--stop' in sys.argv:
        try:
            open(STOP, 'w').close()
        except OSError as error:
            say(f'无法写入停止标记：{error}')
            return 1
        say('已让助手停止 (out/STOP), 几秒内会全部退出')
        return 0
    try:
        os.makedirs(OUT, exist_ok=True)
    except OSError as error:
        log(f'运行目录不可用：{error}')
        return 26
    # Serialize the PID check and keep the guard until every worker has exited.
    # Windows drops the lock when this handle closes, including after a crash.
    import msvcrt
    try:
        handle = _preflight(LOCK + '.guard', lambda _: open(LOCK + '.guard', 'a+b'))
    except OSError as error:
        log(f'无法打开助手进程锁：{error}')
        return 22
    with handle as guard:
        try:
            guard.seek(0)
            msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            log(f'助手进程锁正被占用或无法访问，已取消本次启动：{error}')
            return 22
        try:
            old = _preflight(LOCK, lambda _: running_instance())
        except OSError as error:
            log(f'无法确认上一个助手的进程身份，已取消本次启动：{error}')
            return 23
        if old:
            log(f'助手已经在运行 (进程 {old})，取消重复启动')
            return 21
        try:
            return _run()
        except OSError as error:
            # Only map known, fatal preflight failures at the process boundary.
            code = getattr(error, 'startup_exit_code', None)
            if code not in (24, 25):
                raise
            return code


def _spawn(name, cmd, feed_env):
    # The diagnostic file is optional. Never redirect to a console or a
    # pipe nobody drains, and never retry Popen just because close failed.
    try:
        sink = open(os.path.join(OUT, f'{name}-err.log'), 'ab', buffering=0)
    except OSError as error:
        log(f'{name} 错误日志不可写，转为静默运行：{error}')
        sink = subprocess.DEVNULL
    try:
        return subprocess.Popen(cmd, creationflags=CREATE_NO_WINDOW, cwd=HERE,
                                env=feed_env if name != '面板' else (
                                    dict(os.environ, HD_LOOP_SESSION=feed_env['HD_LOOP_SESSION'])
                                    if feed_env and 'HD_LOOP_SESSION' in feed_env else None),
                                stdin=subprocess.DEVNULL, stdout=sink, stderr=sink)
    finally:
        if sink != subprocess.DEVNULL:
            try:
                sink.close()
            except OSError:
                pass


def _stop_workers(procs):
    write_health(procs, 'stopping')
    try:
        open(STOP, 'w').close()
    except OSError as error:
        log(f'无法写入停止标记，直接关闭子进程：{error}')
    for name, p in procs.items():
        try:
            if p.poll() is None:
                p.terminate()
        except OSError as error:
            log(f'{name} 结束请求失败：{error}')

    # The desktop waits five seconds for the supervisor. Share each deadline
    # across all owned processes, including workers which deny termination.
    pending = procs
    for escalate, budget in ((True, 3.), (False, 1.)):
        deadline = time.monotonic() + budget
        remaining = {}
        for name, p in pending.items():
            try:
                p.wait(timeout=max(0., deadline-time.monotonic()))
            except (subprocess.TimeoutExpired, OSError):
                remaining[name] = p
        pending = remaining
        if not pending:
            break
        if escalate:
            for name, p in pending.items():
                try:
                    p.kill()
                except OSError as error:
                    log(f'{name} 强制结束失败：{error}')
    write_health(procs, 'stopping' if pending else 'stopped')
    log('助手已停止' if not pending else '未确认退出：' + '、'.join(pending))


_JSONL_ROTATE_MAX_BYTES = 2 * 1024 * 1024


def rotate_jsonl_on_startup(path, max_bytes=_JSONL_ROTATE_MAX_BYTES):
    """Rotate oversized append-only JSONL logs to `.previous.jsonl` before workers start."""
    try:
        if os.path.isfile(path) and os.path.getsize(path) > max_bytes:
            base, _ = os.path.splitext(path)
            os.replace(path, base + '.previous.jsonl')
            return True
    except OSError:
        pass
    return False


def _run():
    # Readers can attach before the first append. Prepare empty journals
    # when possible, but leave recovery to the individual writers on failure.
    for name in ('slot-log.jsonl', 'advice.jsonl', 'states.jsonl'):
        p = os.path.join(OUT, name)
        rotate_jsonl_on_startup(p)
        if not os.path.exists(p):
            try:
                open(p, 'a', encoding='utf-8').close()
            except OSError as error:
                log(f'{name} 暂时无法创建，等待对应进程重试：{error}')
    try:
        if os.path.exists(STOP):
            os.remove(STOP)
    except FileNotFoundError:
        pass
    except OSError as error:
        log(f'停止标记无法清除：{error}')
        error.startup_exit_code = 24
        raise
    try:
        failed = _preflight(LOCK + '.tmp', _prepare_pid)
        if failed:
            return failed
    except OSError as error:
        log(f'助手启动记录无法写入：{error}')
        error.startup_exit_code = 25
        raise
    log('助手启动')

    # Keep the same channel for worker restarts, never across desktop runs.
    import live_feed
    from perf_runtime import ProgressReader
    global _progress_reader
    session = os.urandom(16).hex()
    _progress_reader = ProgressReader(session)
    feed_env = dict(os.environ, **{live_feed.ENV: os.urandom(16).hex()})
    feed_env['HD_LOOP_SESSION'] = session
    jobs = [
        ('检测', [sys.executable, os.path.join(HERE, 'watch_slots.py')]),
        ('推荐', [sys.executable, os.path.join(HERE, 'live_advisor.py')]),
        ('面板', [sys.executable, os.path.join(HERE, 'overlay.py')]),
        ('状态', [sys.executable, os.path.join(HERE, 'game_states.py'), '--out', os.path.join(OUT, 'states.jsonl')]),
    ]
    procs = {}
    started, retry_at, delays = {}, {}, {}

    def defer(name, reason, initial):
        delay = min(8., max(initial, 2. * delays.get(name, 0.)))
        delays[name] = delay
        retry_at[name] = time.monotonic() + delay
        log(f'{name} {reason}，{delay:g} 秒后重试')

    try:
        while not os.path.exists(STOP):
            for name, cmd in jobs:
                p = procs.get(name)
                if p is not None:
                    try:
                        code = p.poll()
                    except OSError:
                        continue  # Never replace a worker of unknown liveness.
                    if code is not None:
                        del procs[name]
                        if time.monotonic() - started.pop(name) >= 10.:
                            delays.pop(name, None)
                        defer(name, f'进程退出 (返回码 {code})', 1.)
                    continue
                if name in retry_at:
                    if time.monotonic() < retry_at[name]:
                        continue
                    del retry_at[name]
                if os.path.exists(STOP):
                    return 0  # finally still closes every child already started
                try:
                    procs[name] = _spawn(name, cmd, feed_env)
                except OSError as e:
                    # Fail closed on an explicit Windows malware block. Do not
                    # relaunch other components or try a different program path.
                    if getattr(e, 'winerror', None) in (225, 226):
                        log(f'{name} 启动被安全软件阻止，停止自动重试 (Windows {e.winerror})')
                        return e.winerror
                    # One early retry only for a transient CreateProcess
                    # sharing conflict. Other workers never wait on it.
                    quick = name not in delays and getattr(e, 'winerror', None) in (32, 33)
                    defer(name, f'启动失败：{e}', .12 if quick else 2.)
                else:
                    started[name] = time.monotonic()
                    log(f'{name} 已启动 (进程 {procs[name].pid})')
            write_health(procs)
            # Normal operation still polls every two seconds. Only a
            # pending restart can wake this loop earlier.
            wait = min(2., min(retry_at.values()) - time.monotonic()) if retry_at else 2.
            if wait > 0:
                time.sleep(wait)
    except KeyboardInterrupt:
        log('收到 Ctrl+C')
    finally:
        try:
            _stop_workers(procs)
        finally:
            try:
                os.remove(LOCK)
            except OSError:
                pass
    return 0


if __name__ == '__main__':
    sys.exit(main())


