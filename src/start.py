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


def log(msg):
    line = f'[{time.strftime("%F %T")}] {msg}'
    say(line)
    try:
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except OSError:
        pass


def running_instance():
    return running_assistant(LOCK)


def write_health(procs, state='running'):
    """Atomic status consumed by the visible desktop controller."""
    try:
        data = {'pid': os.getpid(), 'wall': time.time(), 'state': state,
                'workers': [{'name': name, 'pid': p.pid, 'alive': p.poll() is None}
                            for name, p in procs.items()]}
        temp = HEALTH + '.tmp'
        with open(temp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(temp, HEALTH)
    except OSError:
        pass


def main():
    if '--stop' in sys.argv:
        open(STOP, 'w').close()
        say('已让助手停止 (out/STOP), 几秒内会全部退出')
        return 0
    os.makedirs(OUT, exist_ok=True)
    # Serialize the PID check and keep the guard until every worker has exited.
    # Windows drops the lock when this handle closes, including after a crash.
    import msvcrt
    with open(LOCK + '.guard', 'a+b') as guard:
        guard.seek(0)
        try:
            msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            say(f'助手进程锁正被占用或无法访问，已取消本次启动：{error}')
            return 1
        try:
            old = running_instance()
        except OSError as error:
            log(f'无法确认上一个助手的进程身份，已取消本次启动：{error}')
            return 1
        if old:
            say(f'助手已经在运行 (进程 {old})。要停止: python start.py --stop')
            return 0
        return _run()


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
    for name in ('slot-log.jsonl', 'advice.jsonl', 'states.jsonl'):   # 两个下游进程都是「追加/从末尾读」, 文件不存在会直接退出
        p = os.path.join(OUT, name)
        rotate_jsonl_on_startup(p)
        if not os.path.exists(p):
            open(p, 'a', encoding='utf-8').close()
    if os.path.exists(STOP):
        os.remove(STOP)               # 上次的停止文件会立刻把新进程停掉, 先清掉
    with open(LOCK + '.tmp', 'w', encoding='ascii') as stream:
        stream.write(str(os.getpid()))
    os.replace(LOCK + '.tmp', LOCK)
    log('助手启动')

    jobs = [
        ('检测', [sys.executable, os.path.join(HERE, 'watch_slots.py')]),
        ('推荐', [sys.executable, os.path.join(HERE, 'live_advisor.py')]),
        ('面板', [sys.executable, os.path.join(HERE, 'overlay.py')]),
        ('状态', [sys.executable, os.path.join(HERE, 'game_states.py'), '--out', os.path.join(OUT, 'states.jsonl')]),
    ]
    procs = {}
    try:
        while not os.path.exists(STOP):
            for name, cmd in jobs:
                p = procs.get(name)
                if p is not None and p.poll() is None:
                    continue
                if p is not None:
                    log(f'{name} 进程退出了 (返回码 {p.returncode}), 重新启动')
                    time.sleep(1.0)
                    if os.path.exists(STOP):
                        break
                try:
                    # 子进程的 stdout/stderr 落到单独文件: pythonw 下没有控制台, 崩了也能查
                    errlog = open(os.path.join(OUT, f'{name}-err.log'), 'ab', buffering=0)
                    procs[name] = subprocess.Popen(cmd, creationflags=CREATE_NO_WINDOW, cwd=HERE,
                                                   stdin=subprocess.DEVNULL, stdout=errlog, stderr=errlog)
                    log(f'{name} 已启动 (进程 {procs[name].pid})')
                except OSError as e:
                    log(f'{name} 启动失败: {e}')
            write_health(procs)
            time.sleep(2.0)
    except KeyboardInterrupt:
        log('收到 Ctrl+C')
    finally:
        write_health(procs, 'stopping')
        open(STOP, 'w').close()
        for name, p in procs.items():
            if p.poll() is None:
                p.terminate()
        for p in procs.values():
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=3)
        write_health(procs, 'stopped')
        log('助手已停止')
        try:
            os.remove(LOCK)
        except OSError:
            pass
    return 0


if __name__ == '__main__':
    sys.exit(main())


