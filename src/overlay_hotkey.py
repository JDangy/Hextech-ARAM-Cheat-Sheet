"""One native Windows hotkey, registered only while the game is foreground.

No keyboard hooks, background thread, injected keys or extra process.
"""
import ctypes
import json
import os
import re

HOTKEY_ID = 0x4858
RANKED_MATCHUP_TILDE_ID = 0x485B
RANKED_MATCHUP_ALT_B_ID = 0x485C
WM_HOTKEY = 0x0312
MOD_NOREPEAT = 0x4000
DEFAULT_KEY = 'Alt+B'
MODS = {'Ctrl': 2, 'Alt': 1, 'Shift': 4}
SPECIAL_KEYS = {'~': 0xC0, '`': 0xC0}


def parse_key(text):
    parts = text.split('+')
    if len(parts) < 2 or len(set(parts)) != len(parts):
        raise ValueError('快捷键需要修饰键与一个字母')
    last = parts[-1]
    if any(x not in MODS for x in parts[:-1]) or (not re.fullmatch('[A-Z]', last) and last not in SPECIAL_KEYS):
        raise ValueError('仅支持 Ctrl/Alt/Shift 加一个英文字母或 ~')
    mask = sum(MODS[x] for x in parts[:-1])
    vk = SPECIAL_KEYS[last] if last in SPECIAL_KEYS else ord(last)
    return mask | MOD_NOREPEAT, vk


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


class RankedMatchupHotkeys:
    """UIPI-piercing RegisterHotKey toggle controller (Alt+~ and Alt+B) for Ranked matchup card.

    Registered strictly while in-game & foreground in Ranked / opt-in Ranked test mode, when ARAM
    hotkeys are disabled. Auto-collapses on Tab open, focus loss, or leaving the match.
    Never intercepts bare `~`.
    """

    def __init__(self, *, register=None, unregister=None):
        self.tilde = GameHotkey('Alt+~', register=register, unregister=unregister, hotkey_id=RANKED_MATCHUP_TILDE_ID)
        self.alt_b = GameHotkey('Alt+B', register=register, unregister=unregister, hotkey_id=RANKED_MATCHUP_ALT_B_ID)
        self.toggled = False
        self._logged = False

    def sync_and_poll(
        self,
        *,
        active,
        focused,
        tab_down,
        hwnd=None,
        pending_ids=(),
        now=None,
        key_state=None,
        log=None,
    ):
        """Sync Win32 RegisterHotKey state and return updated `toggled` bool."""
        if not active or not focused or not hwnd:
            self.tilde.sync(False)
            self.alt_b.sync(False)
            self.toggled = False
            self._logged = False
            return False

        reg_tilde = self.tilde.sync(True, hwnd)
        reg_alt_b = self.alt_b.sync(True, hwnd)
        if not self._logged:
            if callable(log):
                ready = [lbl for lbl, ok in (('Alt+~', reg_tilde), ('Alt+B', reg_alt_b)) if ok]
                if ready:
                    log('排位对线快捷键 ' + ' / '.join(ready) + ' 已就绪')
                else:
                    log('排位对线快捷键 Alt+~ / Alt+B 被占用，未抢占')
            self._logged = True

        if tab_down:
            self.toggled = False
            self.tilde.pressed(0, active=False, now=now, key_state=key_state)
            self.alt_b.pressed(0, active=False, now=now, key_state=key_state)
            return False

        tilde_hits = sum(1 for wp in (pending_ids or ()) if wp == RANKED_MATCHUP_TILDE_ID)
        alt_b_hits = sum(1 for wp in (pending_ids or ()) if wp == RANKED_MATCHUP_ALT_B_ID)
        fired_tilde = self.tilde.pressed(tilde_hits, active=True, now=now, key_state=key_state)
        fired_alt_b = self.alt_b.pressed(alt_b_hits, active=True, now=now, key_state=key_state)
        if fired_tilde or fired_alt_b:
            self.toggled = not self.toggled
            if callable(log):
                via = 'Alt+~' if fired_tilde else 'Alt+B'
                log(f'排位对线快捷键 {via} -> ' + ('展开' if self.toggled else '收起'))
        return self.toggled

    def close(self):
        self.tilde.close()
        self.alt_b.close()
        self.toggled = False
        self._logged = False


class PageHotkey:
    """Native page navigation for a multi-page champion bench only."""
    def __init__(self, direction, register=None, unregister=None):
        if direction not in (-1, 1):
            raise ValueError("Page direction must be -1 or 1")
        self.hotkey_id, self.vk = (0x4859, ord("J")) if direction == -1 else (0x485A, ord("L"))
        self.modifiers = 0x4000 | 0x0002 | 0x0001  # No repeat, Ctrl + Alt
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
