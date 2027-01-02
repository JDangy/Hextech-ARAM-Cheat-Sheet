"""Single-writer JSONL transport for the local detector, advisor and state workers."""
import json
import os
import time


class EventJournal:
    """Never retry old observations. Reopen on the next *current* sample after an I/O error."""
    def __init__(self, path, metrics, *, strict=False):
        self.path = path
        self.metrics = metrics
        self.strict = strict
        self.failures = 0
        self.retry_at = 0.
        self._check_tail = True

    def ready(self):
        return not self.failures or time.monotonic() >= self.retry_at

    def write(self, record):
        if not self.ready():
            return False
        # One physical line, with the same newline convention as text-mode append.
        line = (json.dumps(record, ensure_ascii=False) + os.linesep).encode('utf-8')
        try:
            # Only the first write after launch or failure needs a tail probe.
            # Do not truncate history: a reader may still be at the old offset.
            mode = 'a+b' if self._check_tail else 'ab'
            with open(self.path, mode, buffering=0) as stream:
                if self._check_tail and stream.seek(0, os.SEEK_END):
                    stream.seek(-1, os.SEEK_END)
                    if stream.read(1) != b'\n':
                        # A missing newline is an uncommitted event. Even a complete
                        # JSON object here must not be revived on the next hand.
                        line = b'!\n' + line
                        self.metrics.count('journal_torn_tail')
                if stream.write(line) != len(line):
                    raise OSError('partial event write')
        except OSError:
            if self.strict:
                raise
            self._check_tail = True
            self.failures = min(self.failures + 1, 4)
            self.retry_at = time.monotonic() + .1 * (2 ** (self.failures - 1))
            self.metrics.count('journal_write_failed')
            return False
        if self.failures:
            self.metrics.count('journal_recovered')
            self.failures = 0
        self._check_tail = False
        return True


class DetectorJournal(EventJournal):
    """Keep at most one short-lived close, never titles, statistics or a screenshot."""
    pending_close = None

    def write(self, record):
        kind = record.get('event')
        # A headliner update is orthogonal to card visibility. It must
        # not cancel a close, even if it is the first write to recover.
        if kind in ('choice_observation', 'game_ready', 'game_end'):
            self.pending_close = None
        if super().write(record):
            return True
        if kind == 'game_end' or (kind == 'choice_observation' and record.get('state') == 'NONE'):
            self.pending_close = record, time.monotonic() + 1.
        return False

    def retry_close(self):
        record, deadline = self.pending_close
        if time.monotonic() >= deadline:
            self.pending_close = None
        elif super().write(record):
            self.pending_close = None
            return True
        return False


def progress(message):
    """A redirected diagnostic stream can be unavailable even when IPC is healthy."""
    try:
        print(message, flush=True)
    except OSError:
        pass
