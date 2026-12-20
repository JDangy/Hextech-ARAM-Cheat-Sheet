"""Play independent PCM cues through the Windows audio mixer."""

import ctypes as c
from ctypes import wintypes as w
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from threading import Event
import wave


class WaveFormat(c.Structure):
    _pack_ = 1
    _fields_ = [('tag', w.WORD), ('channels', w.WORD), ('sample_rate', w.DWORD),
                ('byte_rate', w.DWORD), ('block_align', w.WORD), ('bits', w.WORD),
                ('extra_size', w.WORD)]


class WaveHeader(c.Structure):
    _fields_ = [('data', c.c_void_p), ('size', w.DWORD), ('recorded', w.DWORD),
                ('user', c.c_size_t), ('flags', w.DWORD), ('loops', w.DWORD),
                ('next', c.c_void_p), ('reserved', c.c_size_t)]


WAVE_MAPPER = w.UINT(-1)
WHDR_DONE = 1
WHDR_PREPARED = 2
WHDR_INQUEUE = 16


@lru_cache(maxsize=1)
def _audio_api():
    api = c.WinDLL('winmm')
    signatures = {
        'waveOutOpen': (c.POINTER(w.HANDLE), w.UINT, c.POINTER(WaveFormat),
                        c.c_size_t, c.c_size_t, w.DWORD),
        'waveOutPrepareHeader': (w.HANDLE, c.POINTER(WaveHeader), w.UINT),
        'waveOutWrite': (w.HANDLE, c.POINTER(WaveHeader), w.UINT),
        'waveOutPause': (w.HANDLE,),
        'waveOutRestart': (w.HANDLE,),
        'waveOutUnprepareHeader': (w.HANDLE, c.POINTER(WaveHeader), w.UINT),
        'waveOutReset': (w.HANDLE,),
        'waveOutClose': (w.HANDLE,),
    }
    for name, args in signatures.items():
        function = getattr(api, name)
        function.argtypes = args
        function.restype = w.UINT
    return api


@lru_cache(maxsize=3)
def _read_pcm(path):
    with wave.open(str(path), 'rb') as cue:
        channels, sample_rate, sample_size = cue.getnchannels(), cue.getframerate(), cue.getsampwidth()
        align = channels * sample_size
        fmt = WaveFormat(1, channels, sample_rate, sample_rate * align, align, sample_size * 8, 0)
        return fmt, cue.readframes(cue.getnframes())


def _at_volume(fmt, pcm, volume):
    """Scale only this cue. Neither the cached samples nor the device mixer change."""
    if volume >= 100:
        return pcm
    if fmt.bits != 16:
        raise wave.Error('推荐音效需要 16 位 PCM')
    import numpy as np
    return (np.frombuffer(pcm, dtype='<i2') * (volume / 100.)).astype('<i2').tobytes()


def _check(result, action):
    if result:
        raise OSError(f'{action} (WinMM {result})')


class _Voice:
    def __init__(self, fmt, pcm):
        self.api = _audio_api()
        self.handle = w.HANDLE()
        self.buffer = c.create_string_buffer(pcm, len(pcm))
        self.header = WaveHeader(c.addressof(self.buffer), len(pcm))
        self.header_args = (self.handle, c.byref(self.header), c.sizeof(self.header))
        _check(self.api.waveOutOpen(c.byref(self.handle), WAVE_MAPPER, c.byref(fmt), 0, 0, 0), '打开音频输出')

    def start(self):
        _check(self.api.waveOutPrepareHeader(*self.header_args), '准备音效')
        _check(self.api.waveOutWrite(*self.header_args), '播放音效')

    def pause(self):
        _check(self.api.waveOutPause(self.handle), '暂停音效')

    def resume(self):
        _check(self.api.waveOutRestart(self.handle), '继续音效')

    def close(self, stop=False):
        if stop and self.header.flags & WHDR_INQUEUE:
            _check(self.api.waveOutReset(self.handle), '停止音效')
        if self.header.flags & WHDR_PREPARED:
            _check(self.api.waveOutUnprepareHeader(*self.header_args), '释放音效缓冲')
        _check(self.api.waveOutClose(self.handle), '关闭音频输出')


class ChoiceAudio:
    def __init__(self, log):
        self.log = log
        self.voices = []

    def play(self, path, cancelled=None, volume=100):
        voice = None
        try:
            if volume <= 0 or (cancelled is not None and cancelled.is_set()):
                return
            fmt, pcm = _read_pcm(path)
            voice = _Voice(fmt, _at_volume(fmt, pcm, volume))
            self.voices.append(voice)
            if cancelled is not None and cancelled.is_set():
                self._close(voice, stop=True)
                return
            voice.start()
            self.log(f'推荐音效已提交播放：{path.name}')
        except (OSError, EOFError, wave.Error) as error:
            self.log(f'推荐音效播放失败：{path.name} · {error}')
            if voice:
                self._close(voice, stop=True)

    def _close(self, voice, stop=False):
        try:
            voice.close(stop=stop)
        except OSError as error:
            # Keep the PCM/header alive until the driver releases the buffer.
            self.log('推荐音效清理失败：' + str(error))
        else:
            self.voices.remove(voice)

    def collect(self):
        for voice in self.voices[:]:
            if voice.header.flags & WHDR_DONE:
                self._close(voice)

    def pause(self):
        for voice in self.voices[:]:
            try:
                voice.pause()
            except OSError as error:
                self.log('推荐音效暂停失败：' + str(error))
                # Do not let an unpausable cue continue under a hidden light.
                self._close(voice, stop=True)

    def resume(self):
        for voice in self.voices[:]:
            try:
                voice.resume()
            except OSError as error:
                self.log('推荐音效继续失败：' + str(error))
                # Avoid retaining a paused device forever on driver failure.
                self._close(voice, stop=True)

    def stop(self):
        for voice in self.voices[:]:
            self._close(voice, stop=True)


class QueuedChoiceAudio:
    """Keep driver opens, resets and closes off the window presentation thread."""
    def __init__(self, log):
        self.output = ChoiceAudio(log)
        self.worker = None
        self.batch = None
        self.collection = None

    def play(self, path, *, volume=100):
        if volume <= 0:
            return
        if self.worker is None:
            self.worker = ThreadPoolExecutor(max_workers=1,thread_name_prefix='choice-audio')
        if self.batch is None:
            self.batch = Event()
        self.worker.submit(self.output.play,path,self.batch,volume)

    def collect(self):
        if self.worker and (self.collection is None or self.collection.done()):
            if any(v.header.flags & WHDR_DONE for v in self.output.voices[:]):
                self.collection = self.worker.submit(self.output.collect)

    def pause(self):
        if self.batch:
            self.worker.submit(self.output.pause)

    def resume(self):
        if self.batch:
            self.worker.submit(self.output.resume)

    def stop(self):
        if self.batch:
            # Invalidate even an open already in progress. The serial worker
            # releases previous voices before it touches the following hand.
            self.batch.set()
            self.batch = None
            self.worker.submit(self.output.stop)

    def close(self):
        self.stop()
        if self.worker:
            self.worker.shutdown(wait=True)
            self.worker = None
