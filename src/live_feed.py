"""One 2999 reader per desktop session. Only the state worker keeps this
Windows page alive. Readers briefly map it, copy a validated frame, then close.
There is no persistent file, endpoint, or queue of old samples to replay.
"""
from collections import namedtuple
import json
import mmap
import os
import re
import struct
import time
import zlib


ENV = 'LOL_LIVE_FEED'
SIZE = 4096
MAX_AGE = 1.25
_HEADER = struct.Struct('<II')
_BLOCKED = {'gameMode': None}
_LOBBY = {'gameMode': None, 'lobbyIdle': True}


def champion_id(value):
    """Only a championId field is numeric evidence. Reject bool, floats and skin IDs."""
    return value if type(value) is int and 0 < value < 2**31 else None


def _label(value):
    if not isinstance(value, str):
        return ''
    value = value.strip()
    if '_' in value:
        # Either live field can contain a resource key. Never take an
        # arbitrary suffix or treat an unknown resource path as a hero.
        match = re.fullmatch(r'(?:Character_([a-z0-9]+)_Name|game_(?:character_displayname_)?([a-z0-9]+))',
                             value, re.ASCII | re.I)
        if not match:
            return ''
        value = match[1] or match[2]
    if value.isascii():
        return re.sub(r"[ .'-]", '', value.lower())
    return value.replace('·', '').replace('•', '')


ChampionIndex = namedtuple('ChampionIndex', 'labels by_id')


def champion_index(heroes):
    """Compact immutable-by-convention lookups shared by the reader and advisor."""
    from champion_titles import champion_title
    labels, by_id = {}, {}
    for hero in heroes:
        cid = champion_id(hero.get('id'))
        name, alias = hero.get('name'), hero.get('alias')
        if not cid or not isinstance(name, str) or not name:
            continue
        pair = by_id.setdefault(cid, (cid, name))
        for text in (name, alias, hero.get('title'), champion_title(cid, '')):
            label = _label(text)
            if label and labels.setdefault(label, pair) != pair:
                labels[label] = None  # Never choose by table order on a collision.
    return ChampionIndex(labels, by_id)


def resolve_champion(player, index):
    """Return a known (id, display name) or None, never guess between different heroes."""
    labels, by_id = index
    direct = by_id.get(champion_id(player.get('championId')))
    if direct:
        return direct
    raw = labels.get(_label(player.get('rawChampionName')))
    display = labels.get(_label(player.get('championName')))
    if raw and display and raw != display:
        return None
    return raw or display


class LiveFeedHealth:
    """Separate loopback and shared feed counters. No exception text or player fields."""
    def __init__(self, metrics, source='game_api'):
        self.metrics = metrics
        self.source = source
        self._next_flush = {}
        self.reset()

    def reset(self):
        self.seen = self.interrupted = False
        self.mode = self.error = None

    def observe(self, sample):
        edge = None
        relevant = self.mode == 'KIWI'
        if sample is None:
            if self.seen:
                if not self.interrupted:
                    self.metrics.count(self.source + '_lost')
                    edge = 'lost'
                self.interrupted = True
                self.metrics.count(self.source + '_' + (self.error or 'invalid_response'))
            else:
                self.metrics.count(self.source + '_not_ready')
        else:
            mode = sample.get('gameMode')
            relevant = relevant or mode == 'KIWI'
            if self.interrupted:
                self.metrics.count(self.source + '_recovered')
                edge = 'recovered'
            if self.seen and mode != self.mode:
                self.metrics.count(self.source + '_mode_changed')
                edge = edge or 'mode'
            self.mode, self.seen, self.interrupted = mode, True, False
        self.error = None
        # Persist the transition and its reason together, before a feedback
        # snapshot or worker termination. A flapping API cannot flush per tick.
        if relevant and edge:
            now = time.monotonic()
            if now >= self._next_flush.get(edge, 0.):
                self._next_flush[edge] = now + 5.
                self.metrics.flush(force=True)
        return sample


def managed():
    return ENV in os.environ


class OfferSignal:
    """Optional local wake-up. A detector must never consume an advisor signal."""
    def __init__(self, *, enabled=True, detector=False):
        self.handle = None
        token = os.environ.get(ENV, '')
        if enabled and os.name == 'nt' and re.fullmatch('[a-f0-9]{32}', token):
            try:
                import _winapi
                self.api = _winapi
                # Auto-reset. Multiple writes can coalesce; the reader drains
                # all complete records even when it receives just one signal.
                prefix = 'Local\\HextechPrepare-' if detector else 'Local\\HextechOffer-'
                self.handle = self.api.CreateEventW(0, False, False, prefix + token)
            except (ImportError, AttributeError, TypeError, OSError, MemoryError):
                pass

    def close(self):
        if self.handle is not None:
            handle, self.handle = self.handle, None
            try:
                self.api.CloseHandle(handle)
            except OSError:
                pass

    def notify(self):
        if self.handle is not None:
            try:
                self.api.SetEvent(self.handle)
            except (OSError, AttributeError):
                self.close()

    def wait(self, seconds):
        if self.handle is not None:
            try:
                result = self.api.WaitForSingleObject(self.handle, round(1000 * seconds))
                if result in (self.api.WAIT_OBJECT_0, self.api.WAIT_TIMEOUT):
                    return result == self.api.WAIT_OBJECT_0
            except (OSError, AttributeError):
                pass
            self.close()
        # Standalone or unavailable Windows synchronization. Keep the
        # original heartbeat and stop-check deadlines.
        time.sleep(seconds)


def _open():
    token = os.environ.get(ENV, '')
    if not re.fullmatch('[a-f0-9]{32}', token):
        raise ValueError('invalid live feed')
    return mmap.mmap(-1, SIZE, tagname='Local\\HextechLive-' + token)


def _load(page):
    # Reject a torn read, including a same-length overwrite.
    for _ in range(2):
        header = page[:_HEADER.size]
        n, crc = _HEADER.unpack(header)
        if not 0 < n <= SIZE - _HEADER.size:
            continue
        body = page[_HEADER.size:_HEADER.size+n]
        if header == page[:_HEADER.size] and zlib.crc32(body) == crc:
            stamp, frame = json.loads(body)
            if 0 <= time.monotonic() - stamp <= MAX_AGE:
                return frame
    return None


def read():
    try:
        with _open() as page:
            return _load(page)
    except (OSError, MemoryError, ValueError, TypeError, RecursionError):
        return None


def _game_absent():
    """One startup snapshot. Partial or unavailable enumeration must not delay a live game."""
    try:
        from perf_windows import C, K, Entry
        handle = K.CreateToolhelp32Snapshot(2, 0)
        if handle == C.c_void_p(-1).value:
            return False
        try:
            entry = Entry()
            entry.size = C.sizeof(entry)
            if not K.Process32FirstW(handle, C.byref(entry)):
                return False
            while True:
                if entry.name.lower() == 'league of legends.exe':
                    return False
                if not K.Process32NextW(handle, C.byref(entry)):
                    return C.get_last_error() == 18  # ERROR_NO_MORE_FILES
        finally:
            K.CloseHandle(handle)
    except (ImportError, AttributeError, OSError, ValueError, MemoryError):
        return False


def wait_for_detector(stop):
    """Only a fresh lobby heartbeat may keep an initial, game-free launch cold."""
    if os.name != 'nt' or not managed() or not _game_absent():
        return True
    from perf_runtime import loop_progress
    signal = OfferSignal(detector=True)
    try:
        deadline = time.monotonic() + 3.
        confirmed = False
        while not os.path.exists(stop):
            # Only the detector running this lobby wait can attest its own progress.
            loop_progress.tick()
            if signal.handle is None:
                return True
            frame = read()
            if frame == _LOBBY:
                confirmed = True
            elif confirmed or frame is not None or time.monotonic() >= deadline:
                return True
            if signal.wait(.5):
                return not os.path.exists(stop)
        return False
    finally:
        signal.close()


def _spells(player):
    # held.js consumes only these generated augment identifiers.
    spells = player.get('summonerSpells')
    if not isinstance(spells, dict):
        return []
    names = []
    for spell in spells.values():
        name = spell.get('rawDisplayName') if isinstance(spell, dict) else None
        if (isinstance(name, str) and len(name) <= 180
                and re.fullmatch(r'\w*Augment_\w+_DisplayName', name, re.ASCII)):
            names.append(name)
            if len(names) == 4:
                break
    return names


class Publisher:
    def __init__(self):
        self.page = None
        self.retry_at = 0.
        self.session = None
        self.interrupted = False
        self.recovery = 0
        self._write(None)
        self._prepare = OfferSignal(detector=True)
        self._prepared = False

    def close(self):
        self._prepare.close()
        if self.page is not None and not self.page.closed:
            self.page[:] = bytes(SIZE)
            self.page.close()

    def _write(self, frame, received=None):
        stamp = time.monotonic() if received is None else received
        if self.page is None:
            # A failed Windows allocation must not take down champion select
            # or the mode gate. Keep the live readers idle until a fresh tick.
            now = time.monotonic()
            if now < self.retry_at:
                return
            try:
                self.page = _open()
            except (OSError, MemoryError):
                self.retry_at = now + 1.
                return
        body = json.dumps([stamp, frame], separators=(',', ':')).encode()
        packet = _HEADER.pack(len(body), zlib.crc32(body)) + body
        self.page[:] = packet.ljust(SIZE, b'\0') if len(packet) <= SIZE else bytes(SIZE)

    def prepare_detector(self):
        if not self._prepared:
            # Keep a pending notification alive if the state worker wins
            # the cold-start race and the detector has not opened it yet.
            self._prepare.notify()
            self._prepared = True

    def end(self, *, lobby=False):
        self.session = None
        self._write(_LOBBY if lobby else _BLOCKED)

    def update(self, sample, player, received=None):
        if sample is not None and sample['gameMode'] != 'KIWI':
            self.end()
            return
        if (sample is None or not player or type(player.get('level')) is not int
                or type(player.get('isDead')) is not bool
                or type(player.get('respawnTimer')) not in (int, float)):
            # A short outage preserves the visit, never the player's last frame.
            self.interrupted = True
            self._write(None)
            return
        alias = player.get('rawChampionName')
        name = player.get('championName')
        cid = champion_id(sample.get('heroId'))
        champion = f'id:{cid}' if cid else alias or name
        now = time.monotonic() if received is None else received
        gt, level = sample['t'], player['level']
        if (not self.session or champion != self.champion or gt < self.gt - 8
                or level < self.level or now - self.last > 2.5):
            self.session = os.urandom(12).hex()
            self.recovery = 0
        elif self.interrupted or now - self.last > MAX_AGE:
            # The overlay may have withdrawn its pick even when a busy OCR
            # reader missed the blank frame. Revalidate once per interruption.
            self.recovery += 1
        self.interrupted = False
        self.champion, self.gt, self.level, self.last = champion, gt, level, now
        self.loading_ok = (level == 1 and not player['isDead'] and player['respawnTimer'] == 0
                           and 0 < gt < .1 and bool(champion))
        self._write(dict(gameMode='KIWI', liveSession=self.session,
                         liveRecovery=self.recovery,
                         gt=round(gt), lv=level, dead=player['isDead'],
                         resp=round(player['respawnTimer'], 1),
                         championId=cid, rawChampionName=alias, championName=name,
                         spells=_spells(player)), now)

    def refresh_loading(self, clock, received):
        """Keep detector warm on the same frozen clock, never authorize live advice."""
        if (not self.session or self.interrupted or not self.loading_ok
                or clock != self.gt or not 0 <= received - self.last <= MAX_AGE):
            return False
        self.last = received
        self._write(dict(gameMode='KIWI', liveSession=self.session,
                         liveRecovery=self.recovery, loadingOnly=True,
                         gt=0, lv=1, dead=False, resp=0,
                         rawChampionName=self.champion, championName=None, spells=[]), received)
        return True


def detector_state():
    frame = read()
    if frame == _LOBBY:
        return {'gameMode': None}  # Keep the idle marker private to the startup gate.
    if not frame or frame.get('gameMode') != 'KIWI':
        return frame
    raw = frame.pop('rawChampionName', None)
    cid = champion_id(frame.get('championId'))
    name = frame.pop('championName', None)
    champion = f'id:{cid}' if cid else raw or name
    del frame['spells']
    frame['champion'] = champion
    return frame


def advisor_state(session, recovery=None):
    frame = read()
    if (not session or not frame or frame.get('gameMode') != 'KIWI' or frame.get('loadingOnly')
            or session != frame['liveSession']
            or (recovery is not None and recovery != frame['liveRecovery'])):
        return None
    # Share the resolved champion number, never the player's account identity.
    player = dict(riotId='local', championName=frame.get('championName'),
                  rawChampionName=frame.get('rawChampionName'),
                  summonerSpells={str(i): {'rawDisplayName': name}
                                  for i, name in enumerate(frame['spells'])})
    if cid := champion_id(frame.get('championId')):
        player['championId'] = cid
    return dict(activePlayer={'riotId':'local'}, allPlayers=[player])
