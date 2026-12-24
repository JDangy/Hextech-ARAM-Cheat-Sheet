"""Read the active client's own draft events if gameflow is unavailable.

Only the phase and the same anonymous draft fields used by the overlay survive
a read. Never mirror the log, use a previous process, or infer a local player.
"""
import json
import os
from pathlib import Path
import re
import time


def _client_path(pid):
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32')
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                   ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        buf = ctypes.create_unicode_buffer(32768)
        n = wintypes.DWORD(len(buf))
        if kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(n)):
            return Path(buf.value)
    finally:
        kernel.CloseHandle(handle)


def locate(pid, ux):
    roots = []
    for process in (pid, ux):
        exe = _client_path(process)
        if exe and exe.name.lower() in ('leagueclient.exe', 'leagueclientux.exe'):
            roots += [exe.parent, exe.parent/'Game', exe.parent.parent/'Game']
    if os.environ.get('LOL_GAME_CFG'):
        roots.append(Path(os.environ['LOL_GAME_CFG']).parent.parent)
    if not roots:
        from game_cfg import CANDIDATES
        roots.extend(Path(cfg).parent.parent for cfg in CANDIDATES)
    newest, modified = None, 0
    for root in dict.fromkeys(roots):
        try:
            for file in (root/'Logs'/'LeagueClient Logs').glob(f'*_{pid}_LeagueClient.log'):
                stamp = file.stat().st_mtime
                if stamp > modified:
                    newest, modified = file, stamp
        except OSError:
            continue
    return newest


_PHASE = re.compile(rb"rcp-be-lol-gameflow\| GameflowStateMachine LogStateEntry:\w+ 'Gameflow::([^']+)'")
_GAMEFLOW_PREFIX = b'rcp-be-lol-gameflow|'
_QUEUE_ID_RE = re.compile(rb'(?:"queue"\s*:\s*\{[^{}]{0,256}"id"\s*:\s*|queueId\s*[=:]\s*)(\d+)')
_QUEUE_TYPE_RE = re.compile(rb'"type"\s*:\s*"(RANKED_SOLO_5x5|RANKED_FLEX_SR)"')
_QUEUE_CLEAR_PHASES = frozenset(('None', 'TerminatedInError', 'EndOfGame', 'WaitingForStats'))
_SESSION = b'rcp-be-lol-champ-select| /lol-champ-select/v1/session: '
_DELETE = b'rcp-be-lol-champ-select| Deleting champ select session.'
_TAIL = 512 * 1024


class DraftLog:
    def __init__(self, parse):
        self.parse = parse
        self.reset()

    def reset(self):
        self.path = self.owner = None
        self.offset = self.next_search = 0
        self.phase = self.draft = None
        self.queue_id = None

    def _consume(self, line):
        # Only accept the native module/severity prefix, never quoted text
        # embedded in a message, chat, or another log component.
        prefix = line.split(b'|', 2)
        if len(prefix) != 3 or not prefix[0].replace(b'.', b'', 1).isdigit():
            return
        body = prefix[2].lstrip()
        match = _PHASE.match(body)
        if match:
            self.phase = match[1].split(b'::')[-1].decode('ascii', 'ignore')
            self.draft = None
            if self.phase in _QUEUE_CLEAR_PHASES:
                self.queue_id = None
        elif body.startswith(_GAMEFLOW_PREFIX):
            qm = _QUEUE_ID_RE.search(body)
            if qm:
                try:
                    qid = int(qm.group(1))
                    if qid > 0:
                        self.queue_id = qid
                except ValueError:
                    pass
            else:
                tm = _QUEUE_TYPE_RE.search(body)
                if tm:
                    self.queue_id = 420 if tm.group(1) == b'RANKED_SOLO_5x5' else 440
        elif body.startswith(_DELETE):
            if self.phase == 'ChampSelect':
                self.phase = None
            self.draft = None
        elif self.phase == 'ChampSelect' and body.startswith(_SESSION):
            self.draft = None
            try:
                session = json.loads(body[len(_SESSION):])
                my_team = session.get('myTeam')
                if (session.get('isSpectating') or not isinstance(my_team, list)
                        or not 1 <= len(my_team) <= 5):
                    return
                is_aram = bool(session.get('allowSubsetChampionPicks') and session.get('benchEnabled'))
                data = self.parse(session)
                cells = [m['cellId'] for m in data['team']]
                if (not all(type(v) is int and v >= 0 for v in cells) or len(set(cells)) != len(cells)
                        or sum(m['isSelf'] for m in data['team']) != 1):
                    return
                if is_aram:
                    if data.get('initialSelectionPending'):
                        data['readInitialTitles'] = True
                else:
                    if self.queue_id:
                        data['queueId'] = self.queue_id
                    if self.queue_id in (420, 440):
                        from ranked_counter import parse_bp_session
                        bp = parse_bp_session(session, queue_id=self.queue_id)
                        if bp is not None:
                            data['bp'] = bp
                self.draft = data
            except (ValueError, AttributeError, TypeError, KeyError, RecursionError, OverflowError):
                pass

    def read(self, path, now):
        info = path.stat()
        if not -2 <= now - info.st_mtime <= 90:
            self.offset = 0
            self.phase = self.draft = None
            return
        if info.st_size == self.offset:
            return
        if info.st_size < self.offset or info.st_size-self.offset > _TAIL:
            self.phase = self.draft = None
            self.offset = max(0, info.st_size-_TAIL)
        with path.open('rb') as file:
            file.seek(self.offset)
            block = file.read(_TAIL)
        # A log append may end halfway through a UTF-8 character or JSON value.
        complete = block.rfind(b'\n')+1
        for line in block[:complete].splitlines():
            self._consume(line)
        self.offset += complete

    def poll(self, clients, ux, now=None):
        now = time.time() if now is None else now
        if not clients or len(clients) != 1 or not ux or len(ux) != 1:
            self.reset()
            return
        owner = clients[0], ux[0]
        if self.owner != owner:
            self.reset()
            self.owner = owner
        try:
            if self.path is None and now >= self.next_search:
                self.next_search = now + 3
                self.path = locate(*owner)
            if self.path:
                self.read(self.path, now)
        except (OSError, ValueError, AttributeError):
            self.reset()
            self.next_search = now+3
