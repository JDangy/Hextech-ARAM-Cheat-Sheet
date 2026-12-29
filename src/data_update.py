"""Small stdlib-only updater. Never runs OCR, captures screens, or restarts helpers.

Public data is observational, version-cumulative and may mix game builds. This
module preserves that provenance; it cannot reconstruct a post-hotfix sample.
"""
import argparse
import contextlib
import hashlib
import http.client
import json
import math
import os
import re
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from data_snapshot import (CACHE, DATA, FILES, build_patch, observed_card_identity, read, read_pointer, regional_window_status,
                           stamp, statistics_coverage, verified, older_snapshot)
from data_integrity import check_held, check_resources, check_totals, load_source
import playbook_equipment
import reviewed_playbooks
from runtime_paths import OUT

SOURCE = 'https://github.com/czgreat/aramhex-data'
BASE = 'https://raw.githubusercontent.com/czgreat/aramhex-data/main/'
NAMES = ('meta.json', 'heroes.json', 'augments.json', 'hero_augments.json')
MAX_FILE = 16 * 1024 * 1024
PLAYER_FEED = 'https://raw.githubusercontent.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/data/'
PLAYER_API = 'https://api.github.com/repos/yuejianli-z/Hextech-ARAM-Cheat-Sheet/contents/'
PLAYER_CHANNEL = 'github-v2'
INTERVAL = 3600
RETRY = 15 * 60
LOCK_BUSY = 75  # Do not mask Python startup or argparse failures (exit 2).
# Older caches of the same batch did not include checked equipment projections.
DATA_CHECKS = 5


def installed_game_build():
    """Read the on-disk game build independently of the statistics source."""
    if os.name != 'nt':
        return None
    import ctypes
    from ctypes import wintypes
    from game_cfg import find_cfg

    try:
        config = find_cfg()
        if not config:
            return None
        executable = str(Path(config).parent.parent / 'League of Legends.exe')
        version = ctypes.WinDLL('version', use_last_error=True)
        version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        version.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
        version.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
        size = version.GetFileVersionInfoSizeW(executable, None)
        if not size:
            return None
        buffer = ctypes.create_string_buffer(size)
        fixed, length = ctypes.c_void_p(), wintypes.UINT()
        if not version.GetFileVersionInfoW(executable, 0, size, buffer):
            return None
        if not version.VerQueryValueW(buffer, '\\', ctypes.byref(fixed), ctypes.byref(length)) or length.value < 16:
            return None
        signature, _, high, low = ctypes.cast(fixed, ctypes.POINTER(wintypes.DWORD * 4)).contents
        if signature == 0xFEEF04BD:
            return '.'.join(map(str, (high >> 16, high & 65535, low >> 16, low & 65535)))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


def atomic(path, value):
    atomic_bytes(path, json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8'))


def atomic_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + str(os.getpid()) + '.part')
    try:
        with temporary.open('wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        with contextlib.suppress(OSError):
            temporary.unlink()


def fetch(relative, expected=None):
    return fetch_bytes(BASE, relative, expected)


def statistics_feed():
    return os.environ.get('LOL_STATISTICS_FEED') or str(
        Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'LOLHextechAssistant' / 'statistics-feed')


def player_feed():
    """Release clients use the public data branch, independently of the editor's PC."""
    return os.environ.get('LOL_STATISTICS_FEED') or PLAYER_FEED


def player_manifest(download):
    """A legacy fallback is only valid when this endpoint has never been published."""
    try:
        raw = download('latest-v2.json')
    except FileNotFoundError:
        pass
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        exc.close()
    else:
        import resource_update
        latest = load_source(raw)
        if not resource_update.descriptor(latest):
            raise ValueError('Missing resources from version 2 manifest')
        return latest
    return load_source(download('latest.json'))


def curator_feed():
    """Resolve the local curator export. The maintenance publisher still uses statistics_feed()."""
    standard = statistics_feed()
    if os.environ.get('LOL_STATISTICS_FEED'):
        return standard
    root = Path(standard).parent / 'player-library'
    try:
        pin = load_source((root/'current.json').read_bytes())
        key = pin['manifest']
        if pin.get('schema') != 1 or not re.fullmatch('[a-f0-9]{64}', key):
            raise ValueError('Invalid player library pointer')
        folder = root / key
        content = (folder/'latest.json').read_bytes()
        if hashlib.sha256(content).hexdigest() != key:
            raise ValueError('Unexpected player library manifest')
        latest = load_source(content)
        if not reviewed_playbooks.descriptor(latest):
            raise ValueError('Missing player guides')
        # Never combine an older curated report with a different statistics batch.
        # The local player release must pass the full checks in run() before use.
        if (Path(standard)/'latest.json').exists():
            source = load_source((Path(standard)/'latest.json').read_bytes())
            if source['knowledge_base']['revision'] != latest['knowledge_base']['revision']:
                return standard
        return str(folder)
    except (OSError, ValueError, KeyError, TypeError):
        return standard


def _optional_equipment(latest, download, prefix, *, strict=False):
    """Only accept the pair listed by this pinned manifest, never block core statistics."""
    tables = {}
    try:
        for name in playbook_equipment.TABLES:
            info = latest['files'].get(name)
            if strict and name not in latest['files']:
                continue
            if (not isinstance(info, dict) or type(info.get('size')) is not int
                    or not 0 < info['size'] <= MAX_FILE
                    or not re.fullmatch('[a-f0-9]{64}', info.get('sha256', ''))):
                if strict:
                    raise ValueError('Invalid equipment descriptor: ' + name)
                return {}
            tables[name] = download(prefix + latest['path'] + '/' + name, info)
    except (OSError, KeyError, TypeError, ValueError):
        if strict:
            raise
        return {}
    if strict and tables and len(tables) != len(playbook_equipment.TABLES):
        raise ValueError('Incomplete equipment manifest')
    return tables


def published_equipment(latest, feed):
    revision = latest.get('knowledge_base', {}).get('revision', '')
    if not re.fullmatch('[a-f0-9]{64}', revision):
        return {}
    return _optional_equipment(latest, lambda name, info: fetch_bytes(feed, name, info),
                               'releases/' + revision + '/')


def _check_deadline(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError('network: timed out')
    return remaining


def fetch_bytes(base, relative, expected=None, *, api=False, timeout=15, deadline=None):
    if not re.fullmatch(r'[A-Za-z0-9_./-]+', relative) or '..' in relative or relative.startswith('/'):
        raise ValueError('Unsafe source path')
    if base.startswith('https://'):
        base = base.rstrip('/') + '/'
        headers = {'User-Agent': 'HextechRuneAssistant-Data/1'}
        url = base + relative
        if api:
            if base != PLAYER_FEED:
                raise ValueError('Unexpected data feed')
            # The default API media type wraps small files in JSON. Use raw bytes
            # for every file, including the multi-MiB resource table.
            headers['Accept'] = 'application/vnd.github.raw+json'
            url = PLAYER_API + relative + '?ref=data'
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            actual = response.geturl()
            valid = actual == url if base == PLAYER_FEED else actual.startswith(base)
            if not valid:
                raise ValueError('Unexpected download redirect')
            if deadline is None:
                content = response.read(MAX_FILE + 1)
            else:
                declared = response.headers.get('Content-Length')
                if declared is not None:
                    if not declared.isascii() or not declared.isdecimal() or int(declared) > MAX_FILE:
                        raise ValueError('Invalid data file size')
                    declared = int(declared)
                # A socket timeout only bounds inactivity. read1 yields between
                # underlying reads so a slow trickle cannot run past the job.
                content = bytearray()
                while len(content) <= MAX_FILE:
                    _check_deadline(deadline)
                    chunk = response.read1(min(65536, MAX_FILE + 1 - len(content)))
                    if not chunk:
                        break
                    content.extend(chunk)
                _check_deadline(deadline)
                if declared is not None and len(content) != declared:
                    raise ConnectionError('Incomplete network response')
                content = bytes(content)
    else:
        root = Path(base)
        if not root.is_absolute() or '://' in base:
            raise ValueError('Statistics feed must be an absolute directory or HTTPS URL')
        with (root / relative).open('rb') as stream:
            content = stream.read(MAX_FILE + 1)
    if len(content) > MAX_FILE:
        raise ValueError('Data file exceeds size limit')
    if expected and (len(content) != expected['size'] or hashlib.sha256(content).hexdigest() != expected['sha256']):
        raise ValueError('Source size/hash mismatch: ' + relative)
    return content


class _GameStarted(Exception):
    pass


def _network_error(error):
    # No proxy address, credentials, absolute file path or signed URL in status.
    if isinstance(error, urllib.error.HTTPError):
        return OSError('network: HTTP ' + str(error.code))
    reason = getattr(error, 'reason', error)
    if isinstance(reason, TimeoutError) or 'timed out' in str(reason).lower():
        return TimeoutError('network: timed out')
    if isinstance(reason, ssl.SSLError) or 'tls' in str(reason).lower():
        return OSError('network: TLS')
    return OSError('network: disconnected')


def _api_retry_at(error):
    """Respect GitHub's wait hints without disabling the independent Raw feed."""
    headers = error.headers or {}
    if error.code != 429 and not (error.code == 403 and
            (headers.get('X-RateLimit-Remaining') == '0' or headers.get('Retry-After'))):
        return 0
    now = time.time()
    until = now + 60
    for key, base in (('Retry-After', now), ('X-RateLimit-Reset', 0)):
        if key == 'X-RateLimit-Reset' and headers.get('X-RateLimit-Remaining') != '0':
            continue
        delay = headers.get(key, '')
        if isinstance(delay, str) and re.fullmatch('[0-9]{1,12}', delay):
            until = max(until, base + int(delay) + 1)
    return min(now + INTERVAL + 60, until)


def _player_download(busy, state=None):
    """Switch origins at most once per sync. Never retry an invalid publication."""
    api = False
    if state is None:
        state = {}
    until = state.get('apiRetryAt')
    if type(until) not in (int, float) or not time.time() < until <= time.time() + INTERVAL + 60:
        state.pop('apiRetryAt', None)
    # The desktop terminates the helper at 100 s. Reserve time for validation
    # and the atomic status write, even when the transport fails mid-release.
    deadline = time.monotonic() + 75

    def download(name, expected=None):
        nonlocal api
        while True:
            if busy():
                raise _GameStarted
            if api and time.time() < state.get('apiRetryAt', 0):
                raise OSError('network: API cooldown')
            remaining = _check_deadline(deadline)
            try:
                return fetch_bytes(PLAYER_FEED, name, expected, api=api,
                                   timeout=min(15, remaining), deadline=deadline)
            except urllib.error.HTTPError as error:
                error.close()
                if api:
                    retry = _api_retry_at(error)
                    if retry:
                        state['apiRetryAt'] = retry
                # Preserve the 404-only legacy rule. Do not retry rate limits,
                # access denials or bad requests on a different host.
                if error.code == 404 and name == 'latest-v2.json':
                    raise
                if api or error.code not in (408, 500, 502, 503, 504):
                    raise _network_error(error) from error
            except (OSError, http.client.HTTPException) as error:
                if api:
                    raise _network_error(error) from error
            api = True

    return download


def manifest_valid(latest, baseline, game_build=None):
    if latest.get('schema_version') != 1 or latest.get('mode') != 'normal':
        raise ValueError('Unsupported source schema or game mode')
    patch = latest.get('patch', '')
    if not re.fullmatch(r'\d+\.\d+', patch) or latest.get('path') != 'patches/' + patch + '/normal':
        raise ValueError('Unsupported source path')
    if type(latest.get('seq')) is not int or latest['seq'] <= 0:
        raise ValueError('Invalid source sequence')
    window = latest['window']
    if not stamp(window['start']) < stamp(window['end_exclusive']) == stamp(latest['snapshot_at']):
        raise ValueError('Invalid or inconsistent statistical window')
    if window.get('periods') is not None:
        raise ValueError('Disjoint source windows require a schema update')
    if stamp(latest['snapshot_at']) > time.time() + 86400:
        raise ValueError('Snapshot cutoff is in the future')
    for name in NAMES:
        expected = latest['files'][name]
        if type(expected.get('size')) is not int or not 0 < expected['size'] <= MAX_FILE:
            raise ValueError('Invalid source file size')
        if not re.fullmatch('[a-f0-9]{64}', expected.get('sha256', '')):
            raise ValueError('Invalid source digest')


def counted(row):
    games, wins, rate = row['games'], row['wins'], row['win_rate']
    if type(games) is not int or games <= 0 or type(wins) is not int or not 0 <= wins <= games:
        raise ValueError('Invalid observation counts')
    if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not math.isfinite(rate) or not 0 <= rate <= 1:
        raise ValueError('Invalid win rate')
    if abs(rate - wins / games) > 0.000001:
        raise ValueError('Win rate does not agree with counts')


def normalize(latest, raw, baseline, overview, catalog, game_build=None, *, resources=None):
    manifest_valid(latest, baseline, game_build)
    meta, heroes, augments, pairs = (raw[name] for name in NAMES)
    for key in ('schema_version', 'patch', 'mode', 'snapshot_at', 'window'):
        if meta.get(key) != latest.get(key):
            raise ValueError('Source metadata differs from manifest: ' + key)
    builds = meta.get('builds')
    if (meta.get('low_sample_threshold') != 3000 or not isinstance(builds, list) or not builds
            or any(build_patch(build) != latest['patch'] for build in builds)):
        raise ValueError('Unsupported sample threshold or missing build provenance')
    matches = meta['matches']['valid']
    if type(matches) is not int or matches <= 0 or matches != latest['matches']:
        raise ValueError('Invalid total match count')
    if not 100 <= len(heroes) <= 400 or not 50 <= len(augments) <= 2000:
        raise ValueError('Unexpected dataset population')
    normal = [row for row in catalog if row.get('mode', 'normal') == 'normal']
    known = {str(row['id']): row for row in normal}
    if len(known) != len(normal):
        raise ValueError('Duplicate normal-mode ID in the recognition catalog')
    rarity = {'kSilver': 'silver', 'kGold': 'gold', 'kPrismatic': 'prismatic'}
    excluded = set()
    for identifier, row in augments.items():
        reference = known.get(identifier)
        if resources is not None and (not reference or reference['name'] != row.get('name')
                                      or reference['rarity'] != row.get('rarity')):
            # Validate all source totals below, but never rank a disabled, missing
            # or ambiguous card. An unobserved card remains in the resource list.
            excluded.add(identifier)
            continue
        if reference is None or rarity.get(reference.get('rarity'), reference.get('rarity')) != row.get('rarity'):
            raise ValueError('Recognition catalog is incompatible with augment ' + identifier)
        if reference['name'] != row['name']:
            raise ValueError('Recognition catalog has a different name for augment ' + identifier)
    roster = overview['rows'] if resources is None else resources['heroes']
    for identifier, row in heroes.items():
        if identifier not in roster:
            raise ValueError('New champion requires a compatible recognition catalog')
        if roster[identifier]['name'] != row['name']:
            raise ValueError('Recognition catalog has a different name for champion ' + identifier)
        counted(row)
    check_totals(latest, meta, heroes, augments)
    # Individual cards can be unobserved. An entire champion missing from
    # this all-player table needs review even if the total row count is high.
    if not isinstance(pairs, dict):
        raise ValueError('Invalid hero/augment table')
    for identifier in heroes:
        detail = pairs.get(identifier)
        if not isinstance(detail, dict) or not detail:
            raise ValueError('Missing or empty augment statistics for champion ' + identifier)
    rows = 0
    for identifier, values in pairs.items():
        if identifier not in heroes:
            raise ValueError('Unknown champion in augment statistics')
        for augment, row in values.items():
            if augment not in augments:
                raise ValueError('Unknown augment in statistics')
            counted(row)
            if type(row['low_sample']) is not bool or row['low_sample'] != (row['games'] < 3000):
                raise ValueError('Inconsistent low-sample flag')
            rows += 1
        check_held(identifier, heroes[identifier], values)
    if rows < 1000:
        raise ValueError('Incomplete hero/augment snapshot')
    # A new source snapshot must not inherit release-specific provenance from
    # the older embedded baseline.  Preserve only the explanatory definition;
    # every source, time, build and publication field below is freshly derived.
    provenance = {k: baseline['meta'][k] for k in ('note',) if k in baseline['meta']}
    provenance.update(source=SOURCE, license=meta['license'], patch=latest['patch'],
                      snapshotAt=latest['snapshot_at'], validMatches=matches,
                      window=meta['window'], builds=meta['builds'], regions=meta.get('regions', []),
                      sourceSeq=latest['seq'], sourcePath=latest['path'], sourceSchema=1,
                      balanceScope='version-cumulative-mixed-builds' if len(meta['builds']) > 1 else 'single-build',
                      mode='normal', band='all', lowSampleThreshold=3000,
                      limitations=meta.get('limitations'), exposure=meta.get('augment_exposure'),
                      sourceFiles={name: latest['files'][name] for name in NAMES})
    if 'knowledge_base' in latest:
        provenance['knowledgeBaseRevision'] = latest['knowledge_base']['revision']
    if resources is not None:
        if len(excluded) == len(augments):
            raise ValueError('No compatible observed augment identities')
        provenance['excludedAugments'] = len(excluded)
        if excluded:
            augments = {k: v for k, v in augments.items() if k not in excluded}
            pairs = {k: {a: r for a, r in values.items() if a not in excluded} for k, values in pairs.items()}
    wr = {'meta': provenance,
          'heroes': {k: {'name': r['name'], 'wr': r['win_rate'], 'games': r['games']} for k, r in heroes.items()},
          'augments': {k: {'name': r['name'], 'rarity': r['rarity']} for k, r in augments.items()},
          'ha': {k: {a: [r['games'], r['win_rate'], int(r['low_sample']), r['wins']]
                     for a, r in values.items()} for k, values in pairs.items()}}
    if resources is not None:
        roles = {k: value.get('roles', []) for k, value in roster.items()}
    else:
        roles = {k: [r['role'] for r in value.get('classes', [])] for k, value in roster.items()}
    display = {}
    for identifier, row in wr['heroes'].items():
        classes = []
        for role in roles.get(identifier, []):
            peers = [r for k, r in wr['heroes'].items() if role in roles.get(k, [])]
            classes.append({'role': role, 'rank': 1 + sum(r['wr'] > row['wr'] for r in peers), 'total': len(peers)})
        display[identifier] = dict(id=int(identifier), name=roster[identifier]['name'], wr=row['wr'], games=row['games'],
                                   rank=1 + sum(r['wr'] > row['wr'] for r in wr['heroes'].values()), total=len(heroes), classes=classes)
    # Only ranking-method descriptions are static; carrying old overview
    # metadata wholesale can falsely attach the previous publication/build.
    ometa = {k: overview['meta'][k] for k in ('rankScope', 'classRankBasis', 'roleConditionedWrAvailable')
             if k in overview['meta']}
    ometa.update({k: provenance[k] for k in ('source', 'license', 'patch', 'snapshotAt', 'window', 'builds', 'sourceSeq', 'balanceScope')})
    if 'knowledgeBaseRevision' in provenance:
        ometa['knowledgeBaseRevision'] = provenance['knowledgeBaseRevision']
    return wr, {'meta': ometa, 'rows': display}, rows


def game_busy(output=OUT):
    """Conservative idle guard. Unknown/unreadable state defers activation."""
    try:
        state_path = output / 'states.jsonl'
        try:
            source = state_path.open('rb')
        except FileNotFoundError:
            source = None  # Standalone updater before the first desktop run.
        if source is not None:
            with source:
                length = source.seek(0, 2)
                start = max(0, length - 16384 - 1)
                source.seek(start)
                tail = source.read(length - start)
            # Do not switch data on the strength of a torn idle record, or
            # a valid-looking suffix whose start is outside the read window.
            if len(tail) != length - start or not tail.endswith(b'\n'):
                return True
            boundary = tail.rfind(b'\n', 0, len(tail)-1)
            if boundary < 0 and (start or len(tail) > 16384):
                return True
            state = json.loads(tail[boundary+1:])
            if (not isinstance(state, dict) or not isinstance(state.get('state'), str)
                    or type(state.get('wall')) not in (int, float) or not math.isfinite(state['wall'])):
                return True
            if time.time() - state['wall'] < 30 and state['state'] in ('champ_select', 'loading', 'waiting', 'in_game', 'death'):
                return True
        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes
            class Entry(ctypes.Structure):
                _fields_ = [('size', wintypes.DWORD), ('usage', wintypes.DWORD), ('pid', wintypes.DWORD),
                            ('heap', ctypes.c_size_t), ('module', wintypes.DWORD), ('threads', wintypes.DWORD),
                            ('parent', wintypes.DWORD), ('priority', wintypes.LONG), ('flags', wintypes.DWORD),
                            ('exe', wintypes.WCHAR * 260)]
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
            kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.CreateToolhelp32Snapshot(2, 0)
            if handle == ctypes.c_void_p(-1).value:
                return True
            try:
                entry = Entry(); entry.size = ctypes.sizeof(entry)
                ok = kernel.Process32FirstW(handle, ctypes.byref(entry))
                if not ok:
                    return True
                while ok:
                    if entry.exe.lower() == 'league of legends.exe':
                        return True
                    ok = kernel.Process32NextW(handle, ctypes.byref(entry))
            finally:
                kernel.CloseHandle(handle)
        return False
    except (OSError, ValueError, KeyError, IndexError, TypeError, RecursionError, OverflowError):
        return True


def publish(latest, raw_bytes, cache=CACHE, baseline_dir=DATA, game_build=None, *, _consume=False):
    # Only run() transfers ownership of its temporary downloads. External
    # publishers can reuse their input map, including on validation failure.
    if not _consume:
        raw_bytes = dict(raw_bytes)
    # Only the embedded provenance is used below; do not retain all champion
    # and augment rows alongside the downloaded batch.
    baseline = {'meta': read(baseline_dir / 'winrate.json')['meta']}
    overview = read(baseline_dir / 'hero-overview.json')
    resources, images = None, {}
    if 'resources' in latest.get('knowledge_base', {}):
        import resource_update
        resources, images = resource_update.decode(latest, raw_bytes.pop(resource_update.FILE, None))
        catalog = resource_update.catalog(resources)
        reference = resources
    else:
        catalog = read(baseline_dir / 'augment-names.json')
        reference = read(baseline_dir / 'game-reference.json')
    raw = {}
    for name in NAMES:
        content = raw_bytes.pop(name); expected = latest['files'][name]
        if len(content) != expected['size'] or hashlib.sha256(content).hexdigest() != expected['sha256']:
            raise ValueError('Source integrity failed: ' + name)
        raw[name] = load_source(content)
        del content
    wr, overview, rows = normalize(latest, raw, baseline, overview, catalog, game_build, resources=resources)
    # The equipment projection and source audit need only the metadata.
    source_meta = raw['meta.json']
    del raw
    if resources is None:
        check_resources(wr['augments'], {str(c['id']): c for c in catalog if c.get('mode', 'normal') == 'normal'},
                        baseline_dir)
    else:
        wr['resources'] = resources
        wr['meta']['resourcesSha256'] = resource_update.digest(resources)
    digest = hashlib.sha256(json.dumps(latest, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')).hexdigest()
    identity = observed_card_identity(wr['augments'], catalog, reference)
    publication = latest.get('knowledge_base', {})
    has_proof = 'observedCardIdentity' in publication
    if has_proof and publication['observedCardIdentity'] != identity:
        raise ValueError('Observed augment identities differ from the knowledge-base publication')
    wr['meta'].update(manifestSha256=digest, dataChecks=DATA_CHECKS, observedCardIdentitySha256=identity['sha256'],
                      identityScope=('published-resources' if resources is not None
                                     else 'knowledge-base-reviewed' if has_proof else 'local-catalog-only'))
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError, ImportError, RecursionError):
        equipment = playbook_equipment.project(latest, raw_bytes, source_meta, wr,
                                               baseline_dir.parent.parent / 'dist/assets/item')
        if equipment:
            wr['playbookEquipment'] = equipment
    if reviewed_playbooks.descriptor(latest):
        if not has_proof and resources is None:
            raise ValueError('Guide publication needs reviewed card identities')
        wr['reviewedPlaybooks'] = reviewed_playbooks.project(
            latest, raw_bytes.get(reviewed_playbooks.FILE), wr, baseline_dir)
        wr['meta']['reviewedPlaybooksSha256'] = reviewed_playbooks.digest(wr['reviewedPlaybooks'])
    raw_bytes.clear()
    # Two revisions of the same source batch have no inherent order. Record
    # which embedded publication was present when this feed revision was verified.
    base_meta = baseline['meta']
    base_revision = ''
    if (latest['seq'] == base_meta.get('sourceSeq') and stamp(latest['snapshot_at']) == stamp(base_meta['snapshotAt'])
            and base_meta.get('knowledgeBaseRevision') and base_meta['knowledgeBaseRevision'] != publication.get('revision')):
        base_revision = base_meta['knowledgeBaseRevision']
        wr['meta']['validatedAgainstEmbeddedRevision'] = base_revision
    material = f"{digest}:data-checks-{DATA_CHECKS}:{identity['sha256']}:{base_revision}"
    if resources is not None:
        material += ':resources:' + wr['meta']['resourcesSha256']
    if 'playbookEquipment' in wr:
        material += ':' + hashlib.sha256(json.dumps(wr['playbookEquipment'], sort_keys=True).encode()).hexdigest()
    if 'reviewedPlaybooks' in wr:
        material += ':' + wr['meta']['reviewedPlaybooksSha256']
    revision = hashlib.sha256(material.encode('ascii')).hexdigest()
    folder = cache / 'versions' / revision
    folder.mkdir(parents=True, exist_ok=True)
    if (folder / 'descriptor.json').exists():
        try:
            descriptor = read_pointer(folder / 'descriptor.json')
            saved_revision, _, _ = verified(descriptor, cache, baseline_dir)
            if saved_revision != revision:
                raise ValueError('Mismatched cached publication path')
            return descriptor
        except (OSError, ValueError, KeyError, TypeError):
            # A corrupt version can still be referenced by another reader. Rebuild
            # under a fresh key and switch only after the entire copy verifies.
            revision = hashlib.sha256(revision.encode('ascii') + os.urandom(16)).hexdigest()
            folder = cache / 'versions' / revision
            folder.mkdir(parents=True)
    descriptor = dict(format=2 if resources is not None else 1, revision=revision,
                      snapshotAt=latest['snapshot_at'], sourceSeq=latest['seq'],
                      patch=latest['patch'], window=latest['window'], files={}, validatedRows=rows)
    for name, data in images.items():
        atomic_bytes(folder / name, data)
    images.clear()
    for name, value in zip(FILES, (wr, overview)):
        atomic(folder / name, value)
        content = (folder / name).read_bytes()
        descriptor['files'][name] = {'size': len(content), 'sha256': hashlib.sha256(content).hexdigest()}
    del wr, overview
    atomic(folder / 'source-manifest.json', latest)
    atomic(folder / 'source-meta.json', source_meta)
    atomic(folder / 'descriptor.json', descriptor)
    verified(descriptor, cache, baseline_dir)
    return descriptor


def _change_kind(current, incoming):
    # Same sample time can still contain corrected statistics. Compare the pinned
    # upstream files, not the wrapper revision which also covers resource review.
    if any(current.get(key) != incoming.get(key) for key in ('patch', 'snapshotAt', 'sourceSeq')):
        return 'snapshot'
    left, right = current.get('sourceFiles'), incoming.get('sourceFiles')
    if not all(isinstance(table, dict) and all(
            isinstance(table.get(name), dict) and
            re.fullmatch('[a-f0-9]{64}', str(table[name].get('sha256', '')))
            for name in NAMES) for table in (left, right)):
        return 'package'
    return 'metadata' if all(left[k]['sha256'] == right[k]['sha256'] for k in NAMES) else 'revision'


def _installed(cache, baseline_dir, *, embedded=None, fallback=False):
    # A locked active publication permits a read-only fallback, never a downgrade.
    for name in ('active.json', 'previous.json'):
        try:
            saved = read_pointer(cache / name)
            revision, _, meta = verified(saved, cache, baseline_dir)
            return revision, meta, saved, name
        except (FileNotFoundError, ValueError, KeyError, TypeError, RecursionError):
            pass
        except OSError:
            if not fallback:
                raise
    if embedded is None:
        embedded = read(baseline_dir / 'winrate.json')['meta']
    key = hashlib.sha256(json.dumps(embedded, sort_keys=True).encode()).hexdigest()
    return key, embedded, None, 'embedded'


def activate(descriptor, cache=CACHE, baseline_dir=DATA, busy=game_busy, game_build=None, *, report=None, staged=False):
    _, _, meta = verified(descriptor, cache, baseline_dir)
    if meta.get('dataChecks') != DATA_CHECKS:
        raise ValueError('Staged data needs revalidation before activation')
    revision, current, pointer, _ = _installed(cache, baseline_dir)
    if older_snapshot(meta['patch'], meta['snapshotAt'], meta.get('sourceSeq', 0), current):
        if staged:
            return 'superseded'
        raise ValueError('Refusing an older snapshot')
    if (current.get('reviewedPlaybooksSha256') and not meta.get('reviewedPlaybooksSha256')
            and current.get('knowledgeBaseRevision') == meta.get('knowledgeBaseRevision')):
        raise ValueError('Same publication is missing its reviewed playbooks')
    if pointer and descriptor['revision'] == pointer['revision']:
        return 'current'
    if staged:
        # Same-batch revisions are unordered. Only an explicitly staged change
        # from this exact base can replace it without checking the feed again.
        descriptor = descriptor.copy()
        origin = descriptor.pop('preparedAgainst', None)
        if (meta['patch'] == current['patch'] and meta.get('sourceSeq') == current.get('sourceSeq')
                and stamp(meta['snapshotAt']) == stamp(current['snapshotAt']) and origin != revision):
            return 'superseded'
    if busy():
        atomic(cache / 'pending.json', dict(descriptor, preparedAgainst=revision))
        return 'pending-idle'
    change = _change_kind(current, meta)
    previous = cache / 'previous.json'
    if pointer:
        try:
            saved_previous = previous.read_bytes()
        except FileNotFoundError:
            saved_previous = None
        atomic(previous, pointer)
    # One commit point publishes both tables. Never modify the active version files.
    try:
        atomic(cache / 'active.json', descriptor)
    except OSError:
        # An open reader may permit verification but deny replacement on Windows.
        # Restore the previous pointer while update.lock still excludes other writers.
        if pointer:
            if saved_previous is None:
                previous.unlink(missing_ok=True)
            else:
                atomic_bytes(previous, saved_previous)
        raise
    if report is not None:
        report['change'] = change
    with contextlib.suppress(OSError):
        (cache / 'pending.json').unlink()
    return 'updated'


def _retire_idle(cache, busy):
    # A housekeeping failure must not turn a successful sync into an error.
    with contextlib.suppress(Exception):
        if not busy():
            from resource_update import prune_snapshots
            prune_snapshots(cache)


_HISTORY_REASONS = {
    'current': '', 'updated': '', 'pending-idle': '已下载，等待空闲时启用',
    'deferred-game': '游戏中暂缓检查', 'error': '检查失败，保留原数据',
}
_FAILURE_KINDS = (
    (('timed out', 'timeout'), '检查超时'),
    (('network: tls',), '安全连接失败'),
    (('network: http 403', 'network: http 429', 'network: api cooldown'), '请求受限'),
    (('older', 'downgrade'), '更新源版本较旧'),
    (('hash', 'digest', 'integrity', 'mismatch'), '数据校验失败'),
    (('urlopen', 'connection', 'http error', 'network', 'tls', 'ssl', 'incompleteread'), '网络连接失败'),
    (('invalid', 'unsupported', 'incompatible'), '数据格式不兼容'),
)


def _history_row(status, *, stored=False):
    if not isinstance(status, dict):
        return None
    code = status.get('state')
    if code == 'kept-previous':
        code = 'error'
    if not isinstance(code, str) or code not in _HISTORY_REASONS:
        return None
    at = status.get('at' if stored else 'checkedAt')
    if not isinstance(at, str) or len(at) > 48:
        return None
    try:
        at = datetime.fromtimestamp(stamp(at), timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        return None
    source = status if stored else status.get('upstream' if code == 'pending-idle' else 'installed')
    if not isinstance(source, dict):
        return None
    patch, seq = source.get('patch'), source.get('seq', source.get('sourceSeq'))
    if not isinstance(patch, str) or not re.fullmatch(r'[0-9]{1,4}\.[0-9]{1,4}', patch):
        return None
    if type(seq) is not int or not 0 < seq <= 2147483647:
        return None
    reason = _HISTORY_REASONS[code]
    if code == 'error':
        detail = str(status.get('error', '')).casefold() if not stored else ''
        for words, label in _FAILURE_KINDS:
            if status.get('reason') == label or any(w in detail for w in words):
                reason = label
                break
    return dict(at=at, state=code, patch=patch, seq=seq, reason=reason)


def _write_history(cache, status, record):
    path = cache / 'history.json'
    if not record and path.is_file():
        return
    rows = []
    with contextlib.suppress(OSError, ValueError, RecursionError):
        if path.stat().st_size <= 128 * 1024:
            data = read(path)
            if isinstance(data, dict) and isinstance(data.get('rows'), list):
                rows = [r for entry in data['rows'][:50] if (r := _history_row(entry, stored=True))]
    if not rows:
        with contextlib.suppress(OSError, ValueError, RecursionError):
            prior = read(cache / 'status.json')
            # A deferral carries the timestamp of a different, earlier check.
            if isinstance(prior, dict) and prior.get('state') != 'deferred-game':
                inherited = _history_row(prior)
                if inherited:
                    rows.append(inherited)
    if record:
        event = status
        # A pending release can be activated locally long after the actual
        # network check. Date the event without overwriting the cloud timestamp.
        if status.get('state') == 'deferred-game' or (
                rows and rows[0]['state'] == 'pending-idle' and
                status.get('state') in ('updated', 'current') and rows[0]['at'] == status.get('checkedAt')):
            event = dict(status, checkedAt=datetime.now(timezone.utc).isoformat())
        row = _history_row(event)
        if row and (not rows or row != rows[0]):
            rows.insert(0, row)
    if rows:
        atomic(path, {'rows': rows[:50]})


def save_status(state,cache,baseline_dir,game_build, *, record=False, expected_revision=None):
    revision, meta, _, source = _installed(cache, baseline_dir, fallback=True)
    if state.get('state') in ('current', 'updated'):
        # Check the actual readback before writing either success or history.
        # Legacy checks lack a revision. Never migrate those from a fallback.
        if expected_revision is None:
            previous = state.get('installed')
            matches = (isinstance(previous, dict) and
                       all(previous.get(k) == meta.get(k) for k in ('patch','sourceSeq','snapshotAt')) and
                       (previous.get('revision') == revision or
                        ('revision' not in previous and source == 'active.json')))
        else:
            matches = expected_revision == revision
        if not matches:
            state.update(state='kept-previous', nextCheck=0, error='Installed snapshot differs from checked revision')
    if state.get('state') != 'updated':
        state.pop('change', None)
    state['installed']={k:meta.get(k) for k in ('patch','sourceSeq','snapshotAt','window','balanceScope')}
    state['installed']['revision'] = revision
    coverage=statistics_coverage(meta,game_build)
    state['statisticsCoverage']=coverage
    event=regional_window_status(meta,baseline_dir)
    state['regionalWindow']=event
    missing_samples = coverage['status']=='waiting-for-build' or (event and event['sampleGap'])
    if missing_samples and state.get('state') in ('current','updated'):
        state['nextCheck']=min(state['nextCheck'],time.time()+RETRY)
    # The diagnostic log is optional. Neither malformed history nor write
    # failures may turn a successfully applied publication into a failed update.
    with contextlib.suppress(Exception):
        _write_history(cache, state, record)
    atomic(cache/'status.json',state)
    return state


def _cached_status(cache):
    # A malformed file or a wall-clock correction must not permanently disable
    # checks. The actual installed data has independent, verified pointers.
    try:
        state = load_source((cache / 'status.json').read_bytes())
        if not isinstance(state, dict):
            return {}
        due = state.get('nextCheck', 0)
        if type(due) not in (int, float) or not 0 <= due <= time.time() + INTERVAL:
            return {}
        if state.get('state') not in ('current', 'updated', 'pending-idle', 'deferred-game', 'kept-previous'):
            return {}
        if state.get('state') == 'pending-idle' and not (cache / 'pending.json').exists():
            state['nextCheck'] = 0
        return state
    except (OSError, ValueError, RecursionError):
        return {}


def run(cache=CACHE, baseline_dir=DATA, download=None, busy=game_busy, force=False,
        prepare_only=False, game_build=None, feed=None):
    cache.mkdir(parents=True, exist_ok=True)
    state = _cached_status(cache)
    if game_build:
        from match_headliner import rule_pack
        modes=rule_pack(game_build,cache)
        state['headlinerRules']={'gameBuild':game_build,'patch':modes['patch'],
            'status':'reviewed' if game_build in modes['reviewedBuilds'] else 'needs-review',
            'headlinerCount':len(modes['headliners'])}
    # Do not fetch while playing, and don't repeatedly parse/download unchanged data.
    public_feed = download is None and (feed or player_feed()) == PLAYER_FEED
    build_changed = state.get('gameBuild') != game_build or (public_feed and state.get('channel') != PLAYER_CHANNEL)
    if busy():
        # Nothing was due. Preserve the last check result and the existing schedule.
        if not force and not build_changed and time.time() < state.get('nextCheck', 0):
            return save_status(state,cache,baseline_dir,game_build)
        result=dict(state,state='deferred-game',error=None)
        return save_status(result,cache,baseline_dir,game_build, record=state.get('state') != 'deferred-game')
    state['gameBuild'] = game_build
    if public_feed:
        state['channel'] = PLAYER_CHANNEL
    else:
        state.pop('channel', None)
    activated = False
    expected_revision = None
    if not prepare_only and (cache / 'pending.json').exists():
        try:
            pending = read_pointer(cache / 'pending.json')
            result = activate(pending, cache, baseline_dir, busy, game_build, report=state, staged=True)
            if result in ('current', 'superseded'):
                # Leftovers are not new activations. A delete-denying reader
                # must not block the next due feed check or create extra events.
                with contextlib.suppress(OSError):
                    (cache / 'pending.json').unlink()
                if state.get('state') == 'pending-idle':
                    state['nextCheck'] = 0
            elif result == 'updated':
                state.update(state=result, error=None)
                activated = True
                expected_revision = pending['revision']
                if build_changed:
                    state['nextCheck'] = 0
                else:
                    state.setdefault('nextCheck', 0)
                _retire_idle(cache, busy)
            else:
                state.update(state=result, error=None)
        except (FileNotFoundError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            with contextlib.suppress(OSError):
                (cache / 'pending.json').unlink(missing_ok=True)
            state['nextCheck'] = 0
        except OSError as error:
            # Keep a staged publication on sharing violations and failed commits.
            # The next idle attempt can activate it even without the feed.
            state.update(state='kept-previous', checkedAt=datetime.now(timezone.utc).isoformat(),
                         nextCheck=time.time() + RETRY, error=str(error)[:300])
            return save_status(state,cache,baseline_dir,game_build,record=True)
    # A completed local activation stands on its own. A due network check runs
    # on the next poll, and cannot relabel this commit as "kept previous".
    if not force and (activated or (not build_changed and time.time() < state.get('nextCheck', 0))):
        return save_status(state,cache,baseline_dir,game_build,record=activated,expected_revision=expected_revision)
    try:
        read_feed = download is None
        if read_feed:
            base = feed or player_feed()
            if public_feed and base.startswith('https://'):
                download = _player_download(busy, state)
            else:
                download = lambda name, expected=None: fetch_bytes(base, name, expected)
        latest = player_manifest(download) if read_feed else load_source(download('latest.json'))
        resource_info = None
        if 'resources' in latest.get('knowledge_base', {}):
            import resource_update
            resource_info = resource_update.descriptor(latest)
        release_path = ''
        if read_feed:
            revision = latest.get('knowledge_base', {}).get('revision', '')
            if not re.fullmatch('[a-f0-9]{64}', revision):
                raise ValueError('Invalid knowledge-base release revision')
            release_path = 'releases/' + revision + '/'
        state['upstream'] = {k:latest.get(k) for k in ('patch','seq','snapshot_at')}
        baseline = {'meta': read(baseline_dir / 'winrate.json')['meta']}
        manifest_valid(latest, baseline, game_build)
        expected_revision, current, _, _ = _installed(cache, baseline_dir, embedded=baseline['meta'])
        if older_snapshot(latest['patch'], latest['snapshot_at'], latest['seq'], current):
            raise ValueError('Upstream snapshot is older; keeping installed data')
        if current.get('resourcesSha256') and not resource_info:
            raise ValueError('Cannot downgrade the current resource publication')
        digest = hashlib.sha256(json.dumps(latest, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')).hexdigest()
        if current.get('manifestSha256') == digest and (current is baseline['meta'] or current.get('dataChecks') == DATA_CHECKS):
            result = 'current'
        else:
            raw = {}
            for name in NAMES:
                if not public_feed and (not read_feed or base.startswith('https://')) and busy():
                    state.update(state='deferred-game', nextCheck=0, error=None)
                    return save_status(state, cache, baseline_dir, game_build, record=True)
                raw[name] = download(release_path + latest['path'] + '/' + name, latest['files'][name])
            equipment = _optional_equipment(latest, download, release_path, strict=bool(resource_info))
            if public_feed and not resource_info and len(equipment) != len(playbook_equipment.TABLES):
                raise ValueError('Incomplete equipment data in GitHub release')
            raw.update(equipment)
            del equipment
            info = reviewed_playbooks.descriptor(latest)
            if public_feed and not resource_info and not info:
                raise ValueError('Missing reviewed guides in GitHub release')
            if info or resource_info:
                if load_source(download(release_path + 'manifest.json')) != latest:
                    raise ValueError('Release manifest changed before download')
            if resource_info:
                if busy():
                    state.update(state='deferred-game', nextCheck=0, error=None)
                    return save_status(state, cache, baseline_dir, game_build, record=True)
                raw[resource_update.FILE] = download(release_path + resource_update.FILE, resource_info)
            if info:
                raw[reviewed_playbooks.FILE] = download(release_path + reviewed_playbooks.FILE, info)
            descriptor = publish(latest, raw, cache, baseline_dir, game_build, _consume=True)
            expected_revision = descriptor['revision']
            result = activate(descriptor, cache, baseline_dir, (lambda: True) if prepare_only else busy, game_build, report=state)
        if result in ('updated', 'current') and not prepare_only:
            _retire_idle(cache, busy)
        state.update(state=result, checkedAt=datetime.now(timezone.utc).isoformat(), nextCheck=time.time() + INTERVAL,
                     snapshotAt=latest['snapshot_at'], sourceSeq=latest['seq'], window=latest['window'], error=None)
    except _GameStarted:
        state.update(state='deferred-game', nextCheck=0, error=None)
    except Exception as error:
        state.update(state='kept-previous', checkedAt=datetime.now(timezone.utc).isoformat(),
                     nextCheck=time.time() + RETRY, error=str(error)[:300])
    return save_status(state,cache,baseline_dir,game_build,record=True,expected_revision=expected_revision)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--cache', type=Path, default=CACHE)
    parser.add_argument('--baseline', type=Path, default=DATA)
    parser.add_argument('--force', action='store_true')
    parser.add_argument('--feed', help='Published statistics directory or HTTPS base URL')
    parser.add_argument('--prepare-only', action='store_true', help='Validate and stage without activating a running app')
    args = parser.parse_args()
    # A kernel-held lock cannot be stranded by a crash or an interrupted update.
    import msvcrt
    args.cache.mkdir(parents=True, exist_ok=True)
    with (args.cache / 'update.lock').open('a+b') as lock:
        if lock.tell() == 0:
            lock.write(b'0')
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            # The desktop must not display another process's previous success
            # as this invocation's result. It retries an occupied lock later.
            return LOCK_BUSY
        result = run(args.cache, args.baseline, force=args.force, prepare_only=args.prepare_only,
                     game_build=installed_game_build(), feed=args.feed)
        print(json.dumps(result, ensure_ascii=False))
        return 1 if result.get('error') else 0


if __name__ == '__main__':
    raise SystemExit(main())
