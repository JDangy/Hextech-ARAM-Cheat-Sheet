"""Phase -> small button ROI -> native card edges -> changed name band OCR.

Closing a page never proves an augment was acquired. Death/level events arm
cheap probes; the native button and page edges remain the visual authority.
"""
NODES=(3,7,11,15)
PAGE_CLOSE_PROBES=2
# Longer than the 146 ms tooltip interruption in the Draven collapse replay.
BUTTON_GONE_SECONDS = .20
# In the Draven replay the shared level trailed the first card rails by 420 ms.
# Allow one feed refresh and a fresh page check, never a whole open hand.
LEVEL_LAG_SECONDS = .75


class ScanWindow:
    """Track a game across focus changes without treating a hidden window as readable."""
    def __init__(self, find_game, window_pid, verify_visible):
        self.find_game = find_game
        self.window_pid = window_pid
        self.verify_visible = verify_visible
        self.clear()

    def clear(self):
        self.target = self.pid = None
        self.next_discovery = 0.

    def resolve(self, front, now):
        if front and front[2] == 'game':
            if front != self.target:
                self.target, self.pid = front, self.window_pid(front[0])
            return front
        if self.target and self.verify_visible(self.target, self.pid):
            return self.target
        if now < self.next_discovery:
            return None
        self.next_discovery = now + 1.
        hwnd, bounds = self.find_game()
        if not hwnd or not bounds:
            return None
        candidate, pid = (hwnd, bounds, 'game'), self.window_pid(hwnd)
        if (candidate, pid) == (self.target, self.pid):
            return None  # Its visibility was just checked above.
        self.target, self.pid = candidate, pid
        return self.verify_visible(candidate, pid)

    def still_visible(self, expected, front):
        return (self.target == expected and
                (front == expected or self.verify_visible(expected, self.pid) == expected))


class ScanGate:
    def __init__(self,nodes=NODES,burst_s=3.,bright=.45,bright_hold_s=.45):
        self.nodes,self.burst_s,self.bright,self.bright_hold_s=tuple(nodes),burst_s,bright,bright_hold_s
        self.reset()
    def reset(self):
        self.done=set();self.lv=0;self.seen=False;self.dead=False
        self.acquisition={};self.trigger_until=0.;self.recheck_until=0.
        self.suspend_page()
    @property
    def pending(self):return {n for n in self.nodes if n<=self.lv and n not in self.done}
    def observe(self,now,lv,dead=False):
        joining = not self.seen
        if joining:
            self.seen=True
            self.done.update(n for n in self.nodes if n<lv)
            self.acquisition.update({n:'unknown' for n in self.done})
        first = min(self.nodes)
        crossed = any(self.lv < n <= lv and n not in self.done for n in self.nodes)
        life_changed = dead != self.dead
        opening = self.lv < first <= lv and (not joining or lv == first)
        self.lv,self.dead=lv,dead
        triggered = lv >= first and (joining or crossed or (life_changed and bool(self.pending)))
        if triggered:
            self.trigger_until = max(self.trigger_until, now + (15. if opening else 5.))
        return triggered
    def probe(self,now,sim):
        if self.lv>=min(self.nodes) and sim>=self.bright:self.bright_until=now+self.bright_hold_s
    def button_present(self,now):return now<self.bright_until
    def suspend_page(self):
        # Losing sight of an offer revokes its readings without consuming a level node.
        self.open = False
        self.cur = None
        self._late_node = None
        self.button_seen = self.ordinary_seen = False
        self.interrupt()
        self.bright_until = self.burst_until = 0.

    def interrupt(self):
        self.hidden = self.open
        self.page_misses = 0
        self.missing_since = self.last_missing = None

    def page(self, now, visible, *, button=None, bonus=False):
        """Return a confirmed end only after a previously seen opener disappears.

        A folded hand keeps its identity. Never OCR the scene behind it.
        An unverified hand can be dismissed without spending a level node.
        """
        if visible and not self.open:
            self.burst_until = now + self.burst_s
            self.cur = min(self.pending) if self.pending else None
            self.button_seen = self.button_present(now)
            self.open = True
            if (self.cur is None and self.dead and self.nodes == NODES and
                    self.lv + 1 in NODES and button is False and not self.button_seen):
                self._late_node = (self.lv + 1, now)
        if not self.open:
            return False
        if bonus:
            # A separately identified reward cannot discharge a level offer.
            self.cur = self._late_node = None
        if self._late_node is not None:
            node, start = self._late_node
            if (self.hidden or not visible or not self.dead or self.nodes != NODES or
                    not 0 <= now - start <= LEVEL_LAG_SECONDS or self.lv not in (node-1, node)):
                self._late_node = None
            elif self.lv == node and self.ordinary_seen and node in self.pending:
                # Bind only after another visible frame. Normal close rules still apply.
                self.cur, self._late_node = node, None
        if button is True:
            self.button_seen = True
        if visible or button is not False:
            self.interrupt()
            self.hidden = not visible
            return False
        self.hidden = True
        if self.last_missing is None or now - self.last_missing > .35:
            self.missing_since = now
            self.page_misses = 0
        self.last_missing = now
        self.page_misses += 1
        if self.page_misses < PAGE_CLOSE_PROBES or now - self.missing_since < BUTTON_GONE_SECONDS:
            return False
        confirmed = self.button_seen and self.ordinary_seen
        if confirmed and self.cur is not None:
            self.done.add(self.cur)
            self.acquisition[self.cur] = 'unknown'
        if confirmed:
            self.recheck_until = now + 8.
            if not self.pending:
                self.trigger_until = 0.
        self.suspend_page()
        return confirmed
    def probe_every(self,now):
        if self.open:return .12
        if now < self.trigger_until:return .1
        if self.button_present(now):return .2
        if self.pending:return .25 if self.dead else .5
        return .5 if now < self.recheck_until else 3.

    def frames_due(self, now, last):
        # A tooltip can completely cover the blue button even on the first
        # frame. Verify the rails independently, at least every other fast tick.
        return (self.open or self.button_present(now) or now >= self.trigger_until
                or last is None or now - last >= .2 - 1e-6)

    def mode(self,now):
        if self.open:return 'burst' if now<self.burst_until else 'scan'
        return 'probe' if self.probe_every(now) < 3. else 'idle'
    @staticmethod
    def ocr_every(mode):return .2 if mode in ('scan','burst') else float('inf')
    def after(self,now,state):pass  # OCR misses do not override independently verified page visibility.
