"""Optional, pointer-only cool rim on an observed native augment card."""
import ctypes
from ctypes import wintypes
from functools import lru_cache

from PIL import Image

from choice_glow_hud import animations_enabled
from choice_native_light import FX
from layer_pixels import LayerPixels
from win_overlay import Panel, u32


def hovered_card(frames, point):
    if point is None:
        return None
    for index, (left, top, width, height) in enumerate(frames):
        x, y = point[0]-left, point[1]-top
        if 0 <= x < width and 0 <= y < height:
            # The photographed outer lip has rounded corners with radius ~7% of its width.
            radius = min(width*.07, height/2)
            dx = max(radius-x, x-(width-1-radius), 0)
            dy = max(radius-y, y-(height-1-radius), 0)
            if dx*dx + dy*dy <= radius*radius:
                return index
    return None


def game_cursor(rect):
    position = wintypes.POINT()
    if u32.GetCursorPos(ctypes.byref(position)):
        return position.x-rect[0], position.y-rect[1]
    return None


@lru_cache(maxsize=2)
def surface(width, height):
    with Image.open(FX/'hover-blue.png') as texture:
        rim = texture.resize((width, height), Image.Resampling.LANCZOS)
    return LayerPixels(rim.size, rim.convert('RGBa').tobytes('raw', 'BGRa'))


class ChoiceHover:
    def __init__(self, log):
        self.log = log
        self.panel = None
        self.target = self.drawn = None
        self.started = 0.
        self.transitioning = self.failed = False

    def update(self, owner, frames, visit, selected, now):
        index = hovered_card(frames, game_cursor(owner.target_rect))
        if index is None or self.failed:
            self.hide()
            return
        frame = tuple(frames[index])
        target = (owner.target_hwnd, tuple(owner.target_rect), visit, index, frame)
        if self.target != target:
            self.target = target
            self.started = now if animations_enabled() else now-1
        progress = max(0., min(1., (now-self.started)/.12))
        self.transitioning = progress < 1.
        # The narrow cold cut stays legible on a recommended card while its
        # own tier-colored outer rim and ranking light remain dominant.
        strength = 148 if any(item[0] == index for item in selected) else 240
        alpha = round(strength*(.16+.84*(1-(1-progress)**2)))
        key = target, alpha
        if key == self.drawn:
            return
        try:
            if self.panel is None:
                self.panel = Panel(owner.mon, log_path=owner.log_path, decorative=True)
            self.panel.mon = owner.mon
            self.panel.target_hwnd, self.panel.target_rect = owner.target_hwnd, owner.target_rect
            self.panel.target_kind = 'game'
            self.panel.inline_anchor = frame[:2]
            self.panel.decorative_alpha = alpha
            if self.panel.show_decoration(surface(*frame[2:])):
                self.drawn = key
        except (OSError, ValueError, RuntimeError) as error:
            self.close()
            self.failed = True
            self.log('悬停卡边显示失败：'+str(error))

    def hide(self):
        if self.panel and self.panel.desired:
            self.panel.hide()
        self.target = self.drawn = None
        self.transitioning = False

    def close(self):
        self.hide()
        if self.panel:
            self.panel.close()
            self.panel = None
