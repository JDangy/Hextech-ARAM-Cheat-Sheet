"""One sequential Windows OCR engine/event loop per calling thread.

The engine is the same Windows zh-Hans-CN component used by winocr. Reuse its
language model and explicitly release each bitmap; do not retain OCR images.
"""
import atexit
import asyncio
import threading

_local=threading.local()


def _bitmap(image):
    """Give Windows the same RGBA bytes without keeping two staging copies."""
    from winrt.windows.graphics.imaging import SoftwareBitmap,BitmapPixelFormat
    if image.mode in ('RGB','RGBA'):
        pixels = image.tobytes('raw','RGBA')
    else:
        pixels = image.convert('RGBA').tobytes()
    try:
        # The bundled PyWinRT accepts a readable buffer. Windows owns its copy
        # once this returns, so the bytes can be freed before OCR starts.
        return SoftwareBitmap.create_copy_from_buffer(
            pixels,BitmapPixelFormat.RGBA8,image.width,image.height)
    except TypeError:
        # Compatibility for older projections requiring a WinRT IBuffer.
        from winrt.windows.storage.streams import DataWriter
        writer=DataWriter()
        try:
            writer.write_bytes(pixels)
            return SoftwareBitmap.create_copy_from_buffer(
                writer.detach_buffer(),BitmapPixelFormat.RGBA8,image.width,image.height)
        finally:
            writer.close()


class WindowsOCR:
    def __init__(self):
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.globalization import Language
        self.engine=OcrEngine.try_create_from_language(Language('zh-Hans-CN'))
        if self.engine is None:raise RuntimeError('Windows 简体中文 OCR 尚未安装')
        self.runner=asyncio.Runner()
        self._owner=threading.get_ident()

    async def _recognize(self,image):
        bitmap = _bitmap(image)
        try:return await self.engine.recognize_async(bitmap)
        finally:bitmap.close()

    def recognize(self,image):
        return self.runner.run(self._recognize(image))

    def close(self):
        if self.runner is None or threading.get_ident() != self._owner:
            return
        runner,self.runner=self.runner,None
        try:runner.close()
        finally:self.engine=None


class _ThreadCleanup:
    """Owned only by the thread-local slot, never by the reader or its tasks."""
    __slots__=('reader',)

    def __init__(self,reader):
        self.reader=reader

    def close(self):
        reader,self.reader=self.reader,None
        if reader is not None:
            reader.close()

    __del__=close


def _remember(reader):
    # A failed future may retain the reader via a traceback. Its cleanup
    # token must still die on the worker when that thread's locals are cleared.
    _local.cleanup=_ThreadCleanup(reader)
    _local.reader=reader
    return reader


def _close_current():
    cleanup=getattr(_local,'cleanup',None)
    if cleanup is not None:
        del _local.cleanup, _local.reader
        cleanup.close()


# Main-thread shutdown runs before Python tears down asyncio. Do not register
# bound reader methods here: they would keep every past draft worker alive.
atexit.register(_close_current)


def recognize(image):
    reader=getattr(_local,'reader',None)
    if reader is None:
        reader=_remember(WindowsOCR())
    return reader.recognize(image)


def warm_up():
    """Load WinRT and exercise the calling thread's engine on synthetic text."""
    if getattr(_local, 'reader', None) is not None:
        return
    from PIL import Image, ImageDraw
    with Image.new('RGB', (192, 48), 'black') as sample:
        ImageDraw.Draw(sample).text((8, 6), '123 456 789', fill='white', font_size=24)
        reader = WindowsOCR()
        try:
            reader.recognize(sample)
        except Exception:
            # Let the first real read try a new engine after a failed warmup.
            reader.close()
            raise
        _remember(reader)
