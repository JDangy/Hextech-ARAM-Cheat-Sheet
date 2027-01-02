"""Read the active client's own draft events if gameflow is unavailable.

Only the phase, queue evidence and anonymous draft fields survive a read.
Never mirror the log, use a previous process, or infer a local player.
"""
import json
import os
from pathlib import Path
import re
import time


def _client_path(pid, *, with_start=False):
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
        if not kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(n)):
            return None
        if not with_start:
            return Path(buf.value)
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        times = [wintypes.FILETIME() for _ in range(4)]
        if kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
            return Path(buf.value), (created - 116444736000000000) * 100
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
_QUEUE = b'rcp-be-lol-gameflow| UpdateQueueData: '
_CREATE = b'rcp-be-lol-champ-select| Creating champ select session.'
_SESSION = b'rcp-be-lol-champ-select| /lol-champ-select/v1/session: '
_DELETE = b'rcp-be-lol-champ-select| Deleting champ select session.'
_QUEUE_PREFIXES = (b'rcp-be-lol-gameflow|', b'rcp-be-lol-lobby|', b'rcp-be-lol-matchmaking|')
_QUEUE_ID_RE = re.compile(rb'(?:"queueId"\s*:\s*|\bqueueId\s*[=:]\s*)(\d+)')
_QUEUE_OBJ_RE = re.compile(rb'"queue"\s*:\s*\{')
_DIRECT_ID_RE = re.compile(rb'"id"\s*:\s*(\d+)')
_QUEUE_TYPE_RE = re.compile(rb'"(?:queueType|type)"\s*:\s*"(RANKED_SOLO_5x5|RANKED_FLEX_SR)"')
_GAME_MODE_RE = re.compile(rb'"gameMode"\s*:\s*"([A-Za-z0-9_]+)"')
_IS_CUSTOM_RE = re.compile(rb'"isCustomGame"\s*:\s*(true|false)')
_MAP_ID_RE = re.compile(rb'"mapId"\s*:\s*(\d+)')
_MAP_OBJ_ID_RE = re.compile(rb'"map"\s*:\s*\{[^{}]{0,240}"id"\s*:\s*(\d+)')
_CATALOG_MARKERS = (
    b'"queues"',
    b'"availablequeues"',
    b'"queueids"',
    b'/lol-game-queues/',
    b'game-queues',
    b'queue-config',
    b'eligibility',
    b'telemetry',
)
_QUEUE_CLEAR_PHASES = frozenset(('None', 'TerminatedInError', 'EndOfGame', 'WaitingForStats'))
_ACTIVE_SESSION_PHASES = frozenset(('Lobby', 'Matchmaking', 'ReadyCheck', 'ChampSelect', 'GameStart', 'InProgress'))
_TAIL = 512 * 1024
_QUEUE_LOOKBACK = 4 * 1024 * 1024
_PREVIEW_SECONDS = 6.
# Observed top-level session.queueId for matchmade and custom KIWI.
# Neither mapId nor the nested gameTypeConfig.id identifies this mode.
KIWI_QUEUE_IDS = frozenset((2400, 3270))
ARAM_QUEUE_ID = 450
_DISALLOWED_RANKED_MODES = frozenset((
    'KIWI', 'ARAM', 'CHERRY', 'ARENA', 'TFT', 'ONEFORALL', 'URF', 'ULTBOOK', 'BRAWL', 'STRAWBERRY',
))
_PREDECESSORS = {
    'Matchmaking': ('Lobby', 'ReadyCheck'),  # a failed ready check can requeue
    'ReadyCheck': ('Lobby', 'Matchmaking'),
    'ChampSelect': ('Lobby', 'Matchmaking', 'ReadyCheck'),
}


def _is_catalog_or_telemetry_line(body):
    low = body.lower()
    if any(marker in low for marker in _CATALOG_MARKERS):
        return True
    pipe_idx = body.find(b'|')
    after = body[pipe_idx + 1:].lstrip() if pipe_idx >= 0 else body.lstrip()
    if after.startswith(b'['):
        return True
    colon_idx = after.find(b':')
    if 0 <= colon_idx < 80 and after[colon_idx + 1:].lstrip().startswith(b'['):
        return True
    return False


def _extract_queue_id_from_queue_obj(body):
    """Extract top-level `id` or `type` from a JSON `"queue": {...}` object, skipping nested objects like `gameTypeConfig`."""
    fallback_type = None
    found_ids = set()
    for match in _QUEUE_OBJ_RE.finditer(body):
        start = match.end()
        limit = min(len(body), start + 4096)
        depth = 1
        in_str = False
        esc = False
        top_chunks = []
        chunk_start = start
        i = start
        while i < limit and depth > 0:
            ch = body[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == 92:  # '\\'
                    esc = True
                elif ch == 34:  # '"'
                    in_str = False
            else:
                if ch == 34:  # '"'
                    in_str = True
                elif ch == 123:  # '{'
                    if depth == 1:
                        top_chunks.append(body[chunk_start:i])
                    depth += 1
                elif ch == 125:  # '}'
                    depth -= 1
                    if depth == 1:
                        chunk_start = i + 1
                    elif depth == 0:
                        top_chunks.append(body[chunk_start:i])
                        break
            i += 1
        if depth == 1 and chunk_start < limit:
            top_chunks.append(body[chunk_start:limit])
        top_level = b' '.join(top_chunks)
        idm = _DIRECT_ID_RE.search(top_level)
        if idm:
            try:
                qid = int(idm.group(1))
                if qid > 0:
                    found_ids.add(qid)
            except ValueError:
                pass
        if fallback_type is None:
            tm = _QUEUE_TYPE_RE.search(top_level)
            if tm:
                fallback_type = 420 if tm.group(1) == b'RANKED_SOLO_5x5' else 440
    if len(found_ids) == 1:
        return next(iter(found_ids))
    if len(found_ids) > 1:
        return None
    return fallback_type


def _extract_queue_id(body):
    """Extract positive queueId from active room/matchmaking/gameflow lines, ignoring catalog/telemetry lists."""
    if _is_catalog_or_telemetry_line(body):
        return None
    qids = set()
    for raw in _QUEUE_ID_RE.findall(body):
        try:
            qid = int(raw)
            if qid > 0:
                qids.add(qid)
        except ValueError:
            pass
    if len(qids) == 1:
        return next(iter(qids))
    if len(qids) > 1:
        return None
    obj_qid = _extract_queue_id_from_queue_obj(body)
    if obj_qid:
        return obj_qid
    types = set(_QUEUE_TYPE_RE.findall(body))
    if len(types) == 1:
        return 420 if next(iter(types)) == b'RANKED_SOLO_5x5' else 440
    return None


def _extract_session_meta_fields(body):
    """Extract optional `(gameMode, isCustomGame, mapId)` from active session/lobby/gameflow log lines."""
    if _is_catalog_or_telemetry_line(body):
        return None, None, None
    gmode = None
    is_custom = None
    map_id = None
    gm = _GAME_MODE_RE.search(body)
    if gm:
        gmode = gm.group(1).decode('ascii', 'ignore').strip() or None
    cm = _IS_CUSTOM_RE.search(body)
    if cm:
        is_custom = cm.group(1) == b'true'
    mm = _MAP_ID_RE.search(body) or _MAP_OBJ_ID_RE.search(body)
    if mm:
        try:
            mid = int(mm.group(1))
            if mid > 0:
                map_id = mid
        except ValueError:
            pass
    return gmode, is_custom, map_id


def ordinary_aram(record):
    # Only queue identifiers count. Never treat a session, map or game type ID as a queue.
    queue = record.get('queue')
    return (record.get('queueId') == ARAM_QUEUE_ID or isinstance(queue, dict)
            and (queue.get('id') == ARAM_QUEUE_ID or queue.get('queueId') == ARAM_QUEUE_ID))


def _excluded(record):
    # Only explicit facts about the active session. The client also advertises
    # spectatorEnabled and isBotHonoringAllowed in normal KIWI matchmaking.
    return (ordinary_aram(record) or record.get('gameMode') not in (None, 'KIWI') or
            any(record.get(k) for k in ('isSpectating', 'isSpectator', 'isCoopVsAI', 'isTutorial')))


def custom_game_flag(record):
    """Missing is unknown. Conflicting or malformed flags cannot authorize a draft."""
    value = record.get('isCustomGame')
    alternate = record.get('isCustom')
    if value is None:
        value = alternate
    if value is not None and (type(value) is not bool or
                              (alternate is not None and alternate is not value)):
        raise ValueError('invalid custom game evidence')
    return value


class DraftLog:
    def __init__(self, parse):
        self.parse = parse
        self.reset()

    def reset(self):
        self.path = self.owner = None
        self.phase_event = None
        self.offset = self.next_search = 0
        self.queue_id = None
        self.game_mode = None
        self.is_custom_game = None
        self.map_id = None
        self._clear_phase()

    def _clear_phase(self):
        self.phase = self.draft = None
        self.last_session = None
        self.selection_at = self.session_at = None
        self.kiwi_queue = self.creating = False
        self.awaiting_create_until = None
        self._clear_mode()

    def clear_draft(self):
        """Clear transient draft/phase during pregame (Lobby/Matchmaking/ReadyCheck) without dropping queue_id."""
        self.phase = None
        self.draft = None
        self.last_session = None
        self.selection_at = self.session_at = None
        self.creating = False
        self.awaiting_create_until = None
        self._clear_mode()

    def _clear_mode(self):
        self._queue_id = self._custom = None
        self._session_id = self._session_custom = None
        self._queue_kiwi = self._session_kiwi = self._denied = False

    def _record_meta(self, qid, gmode, is_custom, map_id):
        if gmode:
            if gmode.upper() in _DISALLOWED_RANKED_MODES and qid is None and self.queue_id in (420, 440):
                self.queue_id = None
            self.game_mode = gmode
        if qid:
            self.queue_id = qid
        if is_custom is not None:
            self.is_custom_game = is_custom
        if map_id is not None:
            if map_id != 11 and qid is None and self.queue_id in (420, 440):
                self.queue_id = None
            self.map_id = map_id

    @property
    def kiwi_rejected(self):
        return self.phase == 'ChampSelect' and self._denied

    @property
    def kiwi_confirmed(self):
        return (self.phase == 'ChampSelect' and not self._denied
                and (self._queue_kiwi or self._session_kiwi))

    def _check_selection(self, qid, custom):
        # Once selection starts, retain constraints across partial updates.
        # These fields can veto a mismatch but never confirm a later pick.
        if self._session_id is None:
            self._session_id = self._queue_id
        if self._session_custom is None:
            self._session_custom = self._custom
        if qid is not None:
            if type(qid) is not int or self._session_id not in (None, qid):
                self._denied = True
                return
            self._session_id = qid
        if custom is not None:
            if self._session_custom is not None and custom is not self._session_custom:
                self._denied = True
            self._session_custom = custom
        if (self._session_id in KIWI_QUEUE_IDS and self._session_custom is not None
                and self._session_custom is not (self._session_id == 3270)):
            self._denied = True

    def _queue_update(self, queue):
        qid = queue.get('id')
        try:
            custom = custom_game_flag(queue)
        except ValueError:
            self._denied = True
            custom = None
        # Changing queues in the same lobby does not necessarily re-enter Lobby.
        # Never clear a conflict on a re-announcement of the same queue, a
        # partial event, or a change during ready check / champion selection.
        if (self.phase in ('Lobby', 'Matchmaking') and self._queue_id is not None
                and self._queue_id > 0 and type(qid) is int and qid != self._queue_id
                and qid in KIWI_QUEUE_IDS and queue.get('gameMode') == 'KIWI'
                and custom is (qid == 3270) and not _excluded(queue)):
            self._clear_mode()
        if self.phase == 'ChampSelect':
            self._check_selection(qid, custom)
        if (qid == ARAM_QUEUE_ID or _excluded(queue)
                or (qid is not None and type(qid) is not int)
                or (qid in KIWI_QUEUE_IDS and custom is not None and custom is not (qid == 3270))):
            self._denied = True
        self._queue_kiwi = queue.get('gameMode') == 'KIWI'
        self._queue_id = qid if type(qid) is int else None
        self._custom = custom if type(custom) is bool else None

    def _check_session_mode(self, session):
        qid = session.get('queueId')
        try:
            custom = custom_game_flag(session)
        except ValueError:
            self._denied = True
            return False
        known = type(qid) is int and qid in KIWI_QUEUE_IDS
        # Do not inherit a different lobby's mode. A new queue number can still
        # work when a matching queue event explicitly identifies it as KIWI.
        self._check_selection(qid, custom)
        if _excluded(session) or (qid is not None and not known and qid != self._queue_id):
            self._denied = True
        return known

    def _preview(self, until):
        self.draft = dict(initialSelectionPending=True, readInitialTitles=True,
                          initialPreview=True, initialPreviewUntil=until)
        self.awaiting_create_until = None

    def _attach_queue_bp(self, data, session):
        if self.queue_id is not None:
            data['queueId'] = self.queue_id
        if self.game_mode:
            data['gameMode'] = self.game_mode
        if isinstance(self.is_custom_game, bool):
            data['isCustomGame'] = self.is_custom_game
        if type(self.map_id) is int and self.map_id > 0:
            data['mapId'] = self.map_id
        from ranked_counter import RANKED_QUEUES, is_ranked_test_metadata, parse_bp_session
        if self.queue_id in RANKED_QUEUES:
            bp = parse_bp_session(
                session,
                queue_id=self.queue_id,
                game_mode=self.game_mode,
                is_custom_game=self.is_custom_game,
                map_id=self.map_id,
            )
            if bp is not None:
                data['bp'] = bp
        elif is_ranked_test_metadata(
            queue_id=self.queue_id,
            game_mode=self.game_mode,
            is_custom_game=self.is_custom_game,
            map_id=self.map_id,
        ):
            data['isRankedTest'] = True
            bp = parse_bp_session(
                session,
                queue_id=self.queue_id,
                is_ranked_test=True,
                game_mode=self.game_mode,
                is_custom_game=self.is_custom_game,
                map_id=self.map_id,
            )
            if bp is not None:
                data['bp'] = bp

    def _backscan_session_meta(self, path, tail_start):
        """Scan up to 4MB before the 512KB tail to recover the latest queue/mode metadata on large logs."""
        scan_start = max(0, tail_start - _QUEUE_LOOKBACK)
        length = tail_start - scan_start
        if length <= 0:
            return None, None, None, None
        with path.open('rb') as file:
            file.seek(scan_start)
            chunk = file.read(length)
        lines = chunk.splitlines()
        if scan_start > 0 and lines:
            lines = lines[1:]
        found_qid = None
        found_mode = None
        found_custom = None
        found_map = None
        for line in lines:
            prefix = line.split(b'|', 2)
            if len(prefix) != 3 or not prefix[0].replace(b'.', b'', 1).isdigit():
                continue
            body = prefix[2].lstrip()
            match = _PHASE.match(body)
            if match:
                phase = match[1].split(b'::')[-1].decode('ascii', 'ignore')
                if phase in _QUEUE_CLEAR_PHASES:
                    found_qid = found_mode = found_custom = found_map = None
            elif body.startswith(_QUEUE_PREFIXES):
                qid = _extract_queue_id(body)
                gmode, is_custom, map_id = _extract_session_meta_fields(body)
                if gmode:
                    if gmode.upper() in _DISALLOWED_RANKED_MODES and qid is None and found_qid in (420, 440):
                        found_qid = None
                    found_mode = gmode
                if qid:
                    found_qid = qid
                if is_custom is not None:
                    found_custom = is_custom
                if map_id is not None:
                    if map_id != 11 and qid is None and found_qid in (420, 440):
                        found_qid = None
                    found_map = map_id
        return found_qid, found_mode, found_custom, found_map

    def _backscan_queue_id(self, path, tail_start):
        """Scan up to 4MB before the 512KB tail to recover the latest queue_id on large logs."""
        qid, _, _, _ = self._backscan_session_meta(path, tail_start)
        return qid

    def _consume(self, line, live_at=None):
        # Only accept the native module/severity prefix, never quoted text
        # embedded in a message, chat, or another log component.
        prefix = line.split(b'|', 2)
        if (len(prefix) != 3 or prefix[1].strip() not in (b'ALWAYS', b'OKAY')
                or not prefix[0].replace(b'.', b'', 1).isdigit()):
            return False
        body = prefix[2].lstrip()
        match = _PHASE.match(body)
        if match:
            previous = self.phase
            self.phase = match[1].split(b'::')[-1].decode('ascii', 'ignore')
            self.phase_event = self.phase if live_at is not None else None
            if previous not in _PREDECESSORS.get(self.phase, ()):
                self._clear_mode()
            self.draft = None
            self.last_session = None
            self.session_at = None
            self.selection_at = live_at if self.phase == 'ChampSelect' else None
            self.awaiting_create_until = None
            if (self.phase == 'ChampSelect' and previous == 'ReadyCheck'
                    and self.kiwi_queue and live_at is not None):
                self.awaiting_create_until = live_at + _PREVIEW_SECONDS
                if self.creating:
                    self._preview(self.awaiting_create_until)
            self.creating = False
            if not (live_at is not None and (previous, self.phase) in (
                    ('Matchmaking', 'ReadyCheck'), ('ReadyCheck', 'Matchmaking'))):
                self.kiwi_queue = False
            if self.phase in _QUEUE_CLEAR_PHASES:
                self.queue_id = None
                self.game_mode = None
                self.is_custom_game = None
                self.map_id = None
                return True
        elif body.startswith(_QUEUE):
            self.phase_event = None
            can_confirm = self.phase == 'Matchmaking' or (self.phase == 'ReadyCheck' and self.kiwi_queue)
            self.kiwi_queue = self.creating = False
            self.awaiting_create_until = None
            if self.draft and self.draft.get('initialPreview'):
                self.draft = None
            if self.phase in ('Lobby', 'Matchmaking', 'ReadyCheck', 'ChampSelect'):
                try:
                    queue = json.loads(body[len(_QUEUE):])
                except (ValueError, RecursionError):
                    queue = None
                qdict = queue if isinstance(queue, dict) else {}
                self._queue_update(qdict)
                self.kiwi_queue = (can_confirm and live_at is not None and self._queue_kiwi
                                   and not self._denied and self._custom is False)
                qid = qdict.get('id') if (type(qdict.get('id')) is int and qdict['id'] > 0) else _extract_queue_id(body)
                gmode, is_custom, map_id = _extract_session_meta_fields(body)
                if not gmode and isinstance(qdict.get('gameMode'), str) and qdict['gameMode'].strip():
                    gmode = qdict['gameMode'].strip()
                if is_custom is None and isinstance(qdict.get('isCustomGame'), bool):
                    is_custom = qdict['isCustomGame']
                if map_id is None and type(qdict.get('mapId')) is int and qdict['mapId'] > 0:
                    map_id = qdict['mapId']
                self._record_meta(qid, gmode, is_custom, map_id)
            else:
                qid = _extract_queue_id(body)
                gmode, is_custom, map_id = _extract_session_meta_fields(body)
                self._record_meta(qid, gmode, is_custom, map_id)
        elif body == _CREATE:
            self.phase_event = None
            self.creating = self.phase == 'ReadyCheck' and self.kiwi_queue and live_at is not None
            if (self.phase == 'ChampSelect' and self.awaiting_create_until is not None
                    and live_at is not None and live_at < self.awaiting_create_until):
                self._preview(self.awaiting_create_until)
        elif body.startswith(_QUEUE_PREFIXES):
            qid = _extract_queue_id(body)
            gmode, is_custom, map_id = _extract_session_meta_fields(body)
            self._record_meta(qid, gmode, is_custom, map_id)
        elif body.startswith(_DELETE):
            self.phase_event = None
            self._clear_mode()
            if self.phase == 'ChampSelect':
                self.phase = None
            self.draft = None
            self.last_session = None
            self.selection_at = self.session_at = None
            self.kiwi_queue = self.creating = False
            self.awaiting_create_until = None
        elif self.phase == 'ChampSelect' and body.startswith(_SESSION):
            self.phase_event = None
            self.draft = None
            self.last_session = None
            self.session_at = None
            self._session_kiwi = False
            self.awaiting_create_until = None
            try:
                session = json.loads(body[len(_SESSION):])
                my_team = session.get('myTeam')
                if (session.get('isSpectating') or not isinstance(my_team, list)
                        or not 1 <= len(my_team) <= 5):
                    if session.get('isSpectating'):
                        self._denied = True
                    return False
                is_aram = bool(session.get('allowSubsetChampionPicks') or session.get('benchEnabled'))
                if is_aram:
                    known_kiwi = self._check_session_mode(session)
                    if not session.get('allowSubsetChampionPicks') or not session.get('benchEnabled'):
                        # Keep draft without BP for ARAM bench-only sessions, never confirm KIWI.
                        known_kiwi = False
                else:
                    known_kiwi = False
                data = self.parse(session)
                cells = [m['cellId'] for m in data['team']]
                if (not all(type(v) is int and v >= 0 for v in cells) or len(set(cells)) != len(cells)
                        or sum(m['isSelf'] for m in data['team']) != 1):
                    return False
                if is_aram:
                    if data.get('initialSelectionPending'):
                        data['readInitialTitles'] = True
                    self._session_kiwi = known_kiwi
                else:
                    self.last_session = session
                    self._attach_queue_bp(data, session)
                self.draft = data
                self.session_at = live_at
            except (ValueError, AttributeError, TypeError, KeyError, RecursionError, OverflowError):
                pass
        return False

    def read(self, path, now):
        self.phase_event = None
        info = path.stat()
        if not -2 <= now - info.st_mtime <= 90:
            self.offset = 0
            self._clear_phase()
            return
        if self.draft and self.draft.get('initialPreview') and now >= self.draft['initialPreviewUntil']:
            self.draft = None
        if info.st_size == self.offset:
            return
        # Never replay an early preview from a startup tail or a replaced log.
        live_at = now if self.offset and abs(now - info.st_mtime) <= 2 else None
        jumped = False
        if info.st_size < self.offset or info.st_size-self.offset > _TAIL:
            self._clear_phase()
            live_at = None
            self.offset = max(0, info.st_size-_TAIL)
            jumped = True
        tail_start = self.offset
        with path.open('rb') as file:
            file.seek(self.offset)
            block = file.read(_TAIL)
        # A log append may end halfway through a UTF-8 character or JSON value.
        complete = block.rfind(b'\n')+1
        cleared_at_end = False
        for line in block[:complete].splitlines():
            if self._consume(line, live_at):
                cleared_at_end = True
            elif self.phase in _ACTIVE_SESSION_PHASES:
                cleared_at_end = False
        if jumped and self.queue_id is None and not cleared_at_end and tail_start > 0:
            rec_qid, rec_mode, rec_custom, rec_map = self._backscan_session_meta(path, tail_start)
            if rec_qid is not None or rec_mode is not None or rec_custom is not None:
                if self.queue_id is None and rec_qid is not None:
                    self.queue_id = rec_qid
                if self.game_mode is None and rec_mode is not None:
                    self.game_mode = rec_mode
                if self.is_custom_game is None and rec_custom is not None:
                    self.is_custom_game = rec_custom
                if self.map_id is None and rec_map is not None:
                    self.map_id = rec_map
                if self.phase == 'ChampSelect' and self.draft is not None and self.last_session is not None:
                    self._attach_queue_bp(self.draft, self.last_session)
        self.offset += complete
        if self.offset != info.st_size or abs(now - info.st_mtime) > .4:
            self.phase_event = None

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
            # Keep only the PID pair. Otherwise the next poll sees a new
            # owner, clears the delay and repeats the failed directory scan.
            self.owner = owner
            self.next_search = now + 3
