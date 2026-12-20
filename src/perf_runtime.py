"""Small-process defaults and bounded, local-only performance summaries.

No screenshots, OCR text, player names or credentials are recorded. Counters are
aggregated in memory and flushed at most every 15 seconds, not once per frame.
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
    return (info.limit-info.commit)*info.pagesize/1024**2


class CommitBudget:
    """Defer large allocations under system pressure; keep the worker alive."""
    def __init__(self,probe=remaining_commit_mib,clock=time.monotonic,pause=256,resume=384):
        self.probe,self.clock,self.pause,self.resume=probe,clock,pause,resume
        self.next=0.;self.paused=False

    def allow(self):
        now=self.clock()
        if now<self.next:return not self.paused
        self.next=now+.5
        remaining=self.probe()
        if remaining is not None:
            self.paused=remaining<(self.resume if self.paused else self.pause)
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
