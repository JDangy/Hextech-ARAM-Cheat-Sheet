"""Small-process defaults and bounded, local-only performance summaries.

No screenshots, OCR text, player names or credentials are recorded. Counters are
aggregated in memory at 15-second intervals, with bounded early flushes on
live-feed transitions.
"""
import atexit
from collections import deque
from contextlib import contextmanager
import ctypes
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import time

# Supervisor and workers share only a counter and a short status number per PID.
# No extra polling thread: if the main loop blocks its counter must stop.
def _progress_page(session, pid):
    import mmap
    return mmap.mmap(-1, 4, tagname='Local\\HDCProgress-' + session + '-' + str(pid))


class LoopProgress:
    def __init__(self, session=None, clock=time.monotonic):
        self.clock = clock
        self.session = session
        self.page = None
        self.next = 0.
        self.serial = 0
        self.pending = None
        self.since = 0.
        self.last = 0.
        self.code = 0
        self.seen = False

    def expect(self, code, hand):
        # Called only for a foreground choice with an actual recognized slot.
        now = self.clock()
        key = (code, hand)
        if key != self.pending or now - self.last > 1.5:
            self.pending, self.since = key, now
        self.last, self.seen = now, True
        self.code = code if now - self.since >= 4. else 0

    def tick(self):
        if not self.session:
            return
        if self.pending is not None:
            if not self.seen:
                self.pending, self.code = None, 0
            self.seen = False
        now = self.clock()
        if now < self.next:
            return
        self.next = now + 1.
        try:
            if self.page is None:
                self.page = _progress_page(self.session, os.getpid())
            self.serial = (self.serial % 0xFFFFFF) + 1
            self.page[:] = ((self.serial << 8) | self.code).to_bytes(4, 'little')
        except (OSError, ValueError, TypeError, BufferError, ImportError):
            self.next = now + 10.


loop_progress = LoopProgress(os.environ.get('HD_LOOP_SESSION'))


class ProgressReader:
    def __init__(self, session, factory=_progress_page, clock=time.monotonic):
        self.session, self.factory, self.clock = session, factory, clock
        self.pages = {}

    def read(self, workers):
        now = self.clock()
        active = {w['pid'] for w in workers if w['alive']}
        for pid in list(self.pages):
            if pid not in active:
                self.pages.pop(pid)[0].close()
        issue = 0
        for w in workers:
            pid = w['pid']
            if not w['alive']:
                continue
            try:
                if pid not in self.pages:
                    self.pages[pid] = [self.factory(self.session, pid), 0, now]
                entry = self.pages[pid]
                word = int.from_bytes(entry[0][:], 'little')
            except (OSError, TypeError, BufferError, ValueError, ImportError):
                issue = 5
                continue
            if word != entry[1]:
                entry[1:] = word, now
            if not word:
                if now - entry[2] >= 25:
                    issue = 5
            elif now - entry[2] >= 15:
                return {'检测': 1, '推荐': 2, '面板': 3, '状态': 4}.get(w['name'], 5)
            elif w['name'] == '面板' and word & 255 in (6, 7):
                issue = word & 255
        return issue



class _Performance(ctypes.Structure):
    _fields_=[('cb',wt.DWORD)]+[(n,ctypes.c_size_t) for n in
        ('commit','limit','peak','total','available','cache','kernel','paged','nonpaged','pagesize')]+[
        (n,wt.DWORD) for n in ('handles','processes','threads')]


def remaining_commit_mib():
    if os.name!='nt':return None
    api=ctypes.WinDLL('psapi',use_last_error=True)
    api.GetPerformanceInfo.argtypes=[ctypes.POINTER(_Performance),wt.DWORD]
    info=_Performance();info.cb=ctypes.sizeof(info)
    if not api.GetPerformanceInfo(ctypes.byref(info),info.cb):return None
    return max(0,info.limit-info.commit)*info.pagesize/1024**2


class CommitBudget:
    """Defer large allocations under system pressure; keep the worker alive."""
    def __init__(self,probe=remaining_commit_mib,clock=time.monotonic,pause=256,resume=384):
        self.probe,self.clock,self.pause,self.resume=probe,clock,pause,resume
        self.next=0.;self.paused=False
        self.trim_idle=False

    def recover_scan(self, sleep=time.sleep):
        # Recheck only the local commit counter while suspended. Keep the
        # original half-second outer cadence under sustained pressure.
        for _ in range(5):
            sleep(.1)
            # A full interval elapsed. Refresh even if clock rounding
            # would otherwise return the cached decision for another tick.
            if self.allow(refresh=True):
                return

    def allow(self, *, refresh=False):
        now=self.clock()
        if not refresh and now<self.next:return not self.paused
        try:
            remaining=self.probe()
        except (MemoryError, OSError):
            remaining=None
        if remaining is not None:
            self.paused=remaining<(self.resume if self.paused else self.pause)
            # Shed idle surfaces first. Preserve the existing hard stop and
            # its hysteresis so that ordinary play never loses a feature.
            self.trim_idle=remaining<(1024 if self.trim_idle else 768)
        self.next=now+(.1 if self.trim_idle else .5)
        return not self.paused


HEAVY_WORK=CommitBudget()


def configure_threads():
    # Must run before importing NumPy/OpenCV, including direct worker entrypoints.
    for key in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS',
                'NUMEXPR_NUM_THREADS','OPENCV_FOR_THREADS_NUM'):
        os.environ[key]='1'


def process_memory():
    if os.name!='nt':return {}
    from ctypes import wintypes as w
    class Memory(ctypes.Structure):
        _fields_=[('cb',w.DWORD),('faults',w.DWORD)]+[(n,ctypes.c_size_t) for n in
            ('peakRss','rss','peakPaged','paged','peakNonPaged','nonPaged','commit','peakCommit','private')]
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    psapi=ctypes.WinDLL('psapi',use_last_error=True)
    kernel.GetCurrentProcess.restype=w.HANDLE
    psapi.GetProcessMemoryInfo.argtypes=[w.HANDLE,ctypes.POINTER(Memory),w.DWORD]
    m=Memory();m.cb=ctypes.sizeof(m)
    if not psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(),ctypes.byref(m),m.cb):return {}
    return {'privateMiB':round(m.private/1024**2,2),'rssMiB':round(m.rss/1024**2,2),
            'peakPrivateMiB':round(m.peakCommit/1024**2,2),'peakRssMiB':round(m.peakRss/1024**2,2)}


class Metrics:
    MAX_BYTES=1024*1024
    def __init__(self,role,folder=None,enabled=None,clock=time.monotonic):
        self.enabled=(os.environ.get('LOL_PERF','1')!='0') if enabled is None else enabled
        from runtime_paths import OUT
        self.path=Path(folder or OUT)/('performance-'+role+'.jsonl')
        self.clock=clock;self.last=clock();self.cpu=time.process_time()
        self.stages={};self.counts={}
        if self.enabled:atexit.register(self.flush,True)

    def count(self,name,amount=1):
        if not self.enabled:return
        if name not in self.counts and len(self.counts)>=64:return
        self.counts[name]=self.counts.get(name,0)+amount

    def close(self):
        self.flush(True)
        atexit.unregister(self.flush)

    def record(self,name,seconds):
        if not self.enabled:return
        if name not in self.stages and len(self.stages)>=64:return
        row=self.stages.setdefault(name,{'count':0,'totalMs':0.,'maxMs':0.,'recent':deque(maxlen=128)})
        ms=seconds*1000;row['count']+=1;row['totalMs']+=ms
        row['maxMs']=max(row['maxMs'],ms);row['recent'].append(ms)

    @contextmanager
    def span(self,name):
        if not self.enabled:
            yield;return
        start=time.perf_counter()
        try:yield
        finally:self.record(name,time.perf_counter()-start)

    def flush(self,force=False):
        if not self.enabled:return
        now=self.clock();elapsed=now-self.last
        if not force and elapsed<15:return
        cpu=time.process_time()
        report={'wall':round(time.time(),3),'pid':os.getpid(),'seconds':round(elapsed,3),
                'cpuCorePercent':round((cpu-self.cpu)/max(elapsed,.001)*100,3),
                'memory':process_memory(),'counters':dict(self.counts),'stages':{}}
        remaining=remaining_commit_mib()
        report['systemCommitRemainingMiB']=round(remaining,2) if remaining is not None else None
        for name,row in self.stages.items():
            recent=sorted(row['recent'])
            report['stages'][name]={'count':row['count'],'meanMs':round(row['totalMs']/row['count'],3),
                'maxMs':round(row['maxMs'],3),'recentP95Ms':round(recent[min(len(recent)-1,int(len(recent)*.95))],3)}
        try:
            self.path.parent.mkdir(parents=True,exist_ok=True)
            if self.path.exists() and self.path.stat().st_size>=self.MAX_BYTES:
                self.path.replace(self.path.with_suffix('.previous.jsonl'))
            with self.path.open('a',encoding='utf-8') as stream:
                stream.write(json.dumps(report,separators=(',',':'))+'\n')
        except (OSError,MemoryError):
            pass  # Diagnostics must never prevent recognition or display.
        self.last,self.cpu=now,cpu;self.stages.clear();self.counts.clear()
