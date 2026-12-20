"""In-game route controls. Poll edges only, never register or consume game keys."""


class GuideInput:
    def __init__(self):
        self.identity = None
        self.previous = set()
        self.pinned = self.held = False
        self.visit = 0

    def close(self):
        self.pinned = self.held = False

    def poll(self, guide, enabled, key_state, tab, entry=False, *, tab_switch=True):
        owner = guide.identity if enabled and key_state and guide.progress.routes else None
        if owner is None:
            self.close()
            self.identity = None
            self.previous.clear()
            return False
        down = {k for k in (0xC0, 0x1B, 0x25, 0x27, 0x10, 0x11, 0x12, 0x5B, 0x5C)
                if key_state(k) & 0x8000}
        if self.identity != owner:
            self.close()
            self.identity = owner
            self.previous = down
        pressed = down - self.previous
        arrows = {0x25, 0x27}
        was_down = bool(self.previous & arrows)
        self.previous = down
        modified = bool(down & {0x11, 0x12, 0x5B, 0x5C})
        if 0xC0 not in down:
            self.held = False
        if 0x1B in pressed:
            self.close()
        elif not tab and entry:
            self.visit += 1
            self.pinned, self.held = True, False
        elif 0xC0 in pressed and not modified and not tab:
            if self.pinned:
                self.close()
            else:
                self.visit += 1
                self.held = True
        count = len(guide.progress.routes)
        if (tab and tab_switch and count > 1 and not modified and 0x10 not in down and
                not was_down and len(down & arrows) == 1):
            progress = guide.progress
            base = progress.main if progress.main is not None else guide.route
            target = (base + (1 if 0x27 in down else -1)) % count
            progress.select(target, 'lock' if progress.policy == 'lock' else 'follow')
            guide._sync_choice()
        return not tab and (self.pinned or self.held)
