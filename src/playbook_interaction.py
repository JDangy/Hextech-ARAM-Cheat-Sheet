"""In-game route controls. React to state changes without consuming game keys."""


# Stable logical input for GuideInput. Resolve the configured VK at the OS boundary.
BOOK_KEY = 0xC0


def normalize_book_key(value):
    """Mirror ShortcutSettings. Never alias e.g. Tab, Escape or a modifier."""
    if type(value) is float and 0 <= value <= 255 and value.is_integer():
        value = int(value)
    if type(value) is int and (0x41 <= value <= 0x5A or 0x30 <= value <= 0x39
                               or 0x70 <= value <= 0x7B or 0xBA <= value <= 0xC0
                               or 0xDB <= value <= 0xDE or value == 0xE2):
        return value
    return BOOK_KEY


class GuideInput:
    def __init__(self):
        self.identity = None
        self.previous = set()
        self.pinned = self.held = False
        self.visit = 0
        self.deferred = False

    @property
    def key_down(self):
        return BOOK_KEY in self.previous

    def close(self):
        self.pinned = self.held = self.deferred = False

    def poll(self, guide, enabled, key_state, tab, entry=False, *, tab_switch=True):
        owner = guide.identity if enabled and key_state and guide.progress.routes else None
        if owner is None:
            self.close()
            self.identity = None
            self.previous.clear()
            return False
        down = {k for k in (BOOK_KEY, 0x1B, 0x25, 0x27, 0x10, 0x11, 0x12, 0x5B, 0x5C)
                if key_state(k) & 0x8000}
        new_owner = self.identity != owner
        if new_owner:
            self.close()
            self.identity = owner
            self.previous = down
            # A hold can begin while routes are loading or the foreground
            # is returning. Confirm it on the next valid sample, once.
            self.deferred = BOOK_KEY in down and 0x1B not in down
        pressed = down - self.previous
        arrows = {0x25, 0x27}
        was_down = bool(self.previous & arrows)
        self.previous = down
        modified = bool(down & {0x11, 0x12, 0x5B, 0x5C})
        if not self.key_down:
            self.held = self.deferred = False
        blocked = modified or 0x1B in down
        if blocked:
            self.deferred = False
        # Tab has priority. Only resume an explicit, still-held request from this
        # foreground visit. A completed tap, Escape or focus loss cancels it.
        if tab and BOOK_KEY in pressed and not blocked and not self.pinned:
            self.deferred = True
        if 0x1B in pressed:
            self.close()
        elif not tab and entry:
            if not self.pinned:
                self.visit += 1
                self.pinned, self.held, self.deferred = True, False, False
        elif not new_owner and not tab and not blocked and (BOOK_KEY in pressed or self.deferred):
            self.deferred = False
            if self.pinned:
                self.close()
            else:
                self.visit += 1
                self.held = True
        count = len(guide.progress.routes)
        if (tab and tab_switch and count > 1 and not modified and 0x10 not in down and
                not was_down and len(down & arrows) == 1):
            guide.step_tab_route(1 if 0x27 in down else -1)
        return not tab and (self.pinned or self.held)
