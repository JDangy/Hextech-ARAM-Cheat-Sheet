"""One sequential Windows OCR engine/event loop per calling thread.

The engine is the same Windows zh-Hans-CN component used by winocr. Reuse its
language model and explicitly release each bitmap; do not retain OCR images.
"""
import atexit
import asyncio
import threading

_local=threading.local()


class WindowsOCR:
    def __init__(self):
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.globalization import Language
        self.engine=OcrEngine.try_create_from_language(Language('zh-Hans-CN'))
        if self.engine is None:raise RuntimeError('Windows 简体中文 OCR 尚未安装')
        self.runner=asyncio.Runner()
        atexit.register(self.close)

    async def _recognize(self,image):
        from winrt.windows.storage.streams import DataWriter
        from winrt.windows.graphics.imaging import SoftwareBitmap,BitmapPixelFormat
        writer=DataWriter()
        try:
            rgba=image if image.mode=='RGBA' else image.convert('RGBA')
            writer.write_bytes(rgba.tobytes())
            bitmap=SoftwareBitmap.create_copy_from_buffer(writer.detach_buffer(),
                BitmapPixelFormat.RGBA8,rgba.width,rgba.height)
        finally:
            writer.close()
        try:return await self.engine.recognize_async(bitmap)
        finally:bitmap.close()

    def recognize(self,image):
        return self.runner.run(self._recognize(image))

    def close(self):
        self.runner.close()


def recognize(image):
    reader=getattr(_local,'reader',None)
    if reader is None:
        reader=_local.reader=WindowsOCR()
    return reader.recognize(image)
