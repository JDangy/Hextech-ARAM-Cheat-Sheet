"""One native Windows hotkey, registered only while the game is foreground.

No keyboard hooks, background thread, injected keys or extra process.
"""
import ctypes
import json
import os
import re

HOTKEY_ID = 0x4858
WM_HOTKEY = 0x0312
MOD_NOREPEAT = 0x4000
DEFAULT_KEY = 'Alt+B'
MODS = {'Ctrl': 2, 'Alt': 1, 'Shift': 4}


def parse_key(text):
    parts = text.split('+')
    if len(parts) < 2 or len(set(parts)) != len(parts):
        raise ValueError('快捷键需要修饰键与一个字母')
    if any(x not in MODS for x in parts[:-1]) or not re.fullmatch('[A-Z]', parts[-1]):
        raise ValueError('仅支持 Ctrl/Alt/Shift 加一个英文字母')
    mask = sum(MODS[x] for x in parts[:-1])
    return mask | MOD_NOREPEAT, ord(parts[-1])


def read_key(config_path):
    try:
        with open(config_path, encoding='utf-8-sig') as stream:
            value = json.load(stream).get('toggleStrategy', DEFAULT_KEY)
        parse_key(value)
        return value
    except (OSError, ValueError, TypeError, AttributeError):
        return DEFAULT_KEY


class GameHotkey:
    def __init__(self, label=DEFAULT_KEY, register=None, unregister=None, hotkey_id=HOTKEY_ID):
        self.label = label
        self.hotkey_id=hotkey_id
        self.modifiers, self.vk = parse_key(label)
        if register is None or unregister is None:
            user = ctypes.WinDLL('user32', use_last_error=True)
            user.RegisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
            user.RegisterHotKey.restype = ctypes.c_int
            user.UnregisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int]
            user.UnregisterHotKey.restype = ctypes.c_int
            register, unregister = user.RegisterHotKey, user.UnregisterHotKey
        self.register = register
        self.unregister = unregister
        self.hwnd = None
        self.registered = False
        self.failed = False
        self._down=False
        self._last_press=-10.0

    def sync(self, active, hwnd=None):
        if not active:
            self.close()
            self.failed = False
            return False
        if self.registered and self.hwnd == hwnd:
            return True
        if self.failed or not hwnd:
            return False
        self.close()
        self.hwnd = hwnd
        self.registered = bool(self.register(hwnd, self.hotkey_id, self.modifiers, self.vk))
        self.failed = not self.registered
        return self.registered

    def close(self):
        if self.registered:
            self.unregister(self.hwnd, self.hotkey_id)
        self.hwnd = None
        self.registered = False

    def pressed(self,native_count=0,active=False,now=None,key_state=None):
        """Foreground-only rising edge fallback for games swallowing WM_HOTKEY."""
        import time
        now=time.monotonic() if now is None else now
        if not active:
            self._down=False
            return False
        if self.failed:return False
        if key_state is None:key_state=ctypes.windll.user32.GetAsyncKeyState
        keys=[self.vk]+[vk for name,vk in (('Ctrl',0x11),('Alt',0x12),('Shift',0x10)) if name in self.label.split('+')[:-1]]
        down=all(key_state(key)&0x8000 for key in keys)
        edge=down and not self._down
        self._down=down
        if (native_count or edge) and now-self._last_press>.35:
            self._last_press=now
            return True
        return False


class StrategyToggle:
    """User expansion wins over automatic tips until closed or focus leaves."""
    def __init__(self):
        self.expanded = False

    def toggle(self, game_active):
        self.expanded = (not self.expanded) if game_active else False
        return self.expanded

    def leave(self):
        self.expanded = False
