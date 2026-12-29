"""Resolve an atomic, validated per-user snapshot; embedded files stay read-only."""
import hashlib
import json
import os
import re
import time
from functools import lru_cache
from datetime import datetime
from pathlib import Path

from data_integrity import load_source
from runtime_paths import HERE, PROBE

DATA = HERE.parent / 'data'
CACHE = PROBE / 'data-updates-v2'
FILES = ('winrate.json', 'hero-overview.json')
_resolved = None
_checked = 0.0
_pointer_state = None


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def read_pointer(path):
    # A duplicate key must not silently select another cached publication.
    doc = load_source(Path(path).read_text(encoding='utf-8'))
    # Match the JS reader's structural limit before serialising a cache key.
    stack = [(doc, 1)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, (dict, list)):
            if depth > 128:
                raise ValueError('Excessive snapshot pointer nesting')
            children = item.values() if isinstance(item, dict) else item
            stack.extend((child, depth + 1) for child in children)
    return doc


def stamp(value):
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.utcoffset() is None:
        raise ValueError('A timezone is required')
    return result.timestamp()


def patch_parts(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d+\.\d+', value):
        raise ValueError('Invalid patch version')
    return tuple(map(int, value.split('.')))


def older_snapshot(patch, cutoff, sequence, current):
    # Some feeds start numbering at 1 for a new patch. Never accept an
    # earlier cutoff, or a reset without a strictly newer patch and cutoff.
    new, old = patch_parts(patch), patch_parts(current['patch'])
    now, before = stamp(cutoff), stamp(current['snapshotAt'])
    return (new < old or now < before or
            (sequence < current.get('sourceSeq', 0) and (new == old or now <= before)))


def build_patch(value):
    if isinstance(value, str) and re.fullmatch(r'\d+\.\d+\.\d+\.\d+', value):
        return value.rsplit('.', 2)[0]
    return None


def observed_card_identity(augments, catalog, reference):
    """Portable proof for only the observed normal-mode IDs, ordered numerically."""
    known = {str(card['id']): card for card in catalog if card.get('mode', 'normal') == 'normal'}
    tiers = {'kSilver': 'silver', 'kGold': 'gold', 'kPrismatic': 'prismatic'}
    rows = []
    for identifier in sorted(augments, key=int):
        card = known.get(identifier, {})
        game = reference['augments'].get(identifier, {})
        internal, tier = game.get('internal'), game.get('tier')
        if (not isinstance(internal, str) or not internal or internal != card.get('internal')
                or tier not in tiers.values() or tier != tiers.get(card.get('rarity'), card.get('rarity'))
                or tier != augments[identifier].get('rarity') or card.get('name') != augments[identifier].get('name')):
            raise ValueError('Observed augment identity or tier differs from reviewed catalog: ' + identifier)
        rows.append([identifier, internal, tier])
    encoded = json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return {'schema': 1, 'cards': rows, 'sha256': hashlib.sha256(encoded).hexdigest()}


def statistics_coverage(meta, game_build):
    builds = meta.get('builds')
    builds = [build for build in builds if build_patch(build)] if isinstance(builds, list) else []
    game_patch = build_patch(game_build)
    scope = 'unknown'
    if game_patch and builds:
        if game_build in builds:
            scope = 'exact-build'
        elif any(build_patch(build) == game_patch for build in builds):
            scope = 'same-patch'
        else:
            scope = 'other-patch'
    status = {'exact-build': 'covered', 'unknown': 'unknown'}.get(scope, 'waiting-for-build')
    return {'status': status, 'sampleScope': scope, 'gameBuild': game_build, 'sampleBuilds': builds}


@lru_cache(maxsize=4)
def regional_windows(directory=DATA):
    try:
        policy = read(directory/'data-policy.json')
    except FileNotFoundError:
        return []
    return policy.get('regionalWindows', [])


def regional_window_status(meta, directory=DATA, now=None):
    """Compare the observed publication's window with known national-server events."""
    now = time.time() if now is None else now
    applicable = [event for event in regional_windows(directory)
                  if event['region']=='CN' and event['mode']==meta.get('mode','normal')
                  and event['patch']==meta.get('patch') and stamp(event['start'])<=now]
    if not applicable:
        return None
    event = max(applicable, key=lambda entry: stamp(entry['start']))
    event_start, event_end = stamp(event['start']), stamp(event['endExclusive'])
    window = meta.get('window') or {}
    try:
        start, end = stamp(window['start']), stamp(window['end_exclusive'])
        if end <= event_start:
            scope = 'before'
        elif start >= event_end:
            scope = 'after'
        elif start >= event_start and end <= event_end:
            scope = 'during'
        else:
            scope = 'mixed'
    except (KeyError, TypeError, ValueError, AttributeError):
        scope = 'unknown'
    active = now < event_end
    expected = 'during' if active else 'after'
    return dict(event, active=active, sampleScope=scope, sampleGap=scope!=expected)


def verified(pointer, cache=CACHE, baseline=DATA, *, _catalog=None):
    if not isinstance(pointer, dict):
        raise ValueError('Invalid snapshot descriptor')
    revision = pointer['revision']
    if type(pointer.get('format')) is not int or pointer['format'] not in (1, 2) or not re.fullmatch('[a-f0-9]{64}', revision):
        raise ValueError('Unsupported snapshot descriptor')
    folder = cache / 'versions' / revision
    paths = {name: folder / name for name in FILES}
    for name, path in paths.items():
        content = path.read_bytes()
        expected = pointer['files'][name]
        if len(content) != expected['size'] or hashlib.sha256(content).hexdigest() != expected['sha256']:
            raise ValueError('Snapshot integrity check failed: ' + name)
    baseline_meta = read(baseline / 'winrate.json')['meta']
    data = read(paths['winrate.json'])
    meta = data['meta']
    if pointer['format'] == 2:
        import resource_update
        extra = resource_update.verify_cached(data, folder)
        if type(meta.get('dataChecks')) is not int or meta['dataChecks'] < 5:
            raise ValueError('Unsupported resource snapshot validation')
    elif 'resources' in data or 'resourcesSha256' in meta:
        raise ValueError('A resource snapshot needs a version 2 descriptor')
    if 'reviewedPlaybooks' in data or 'reviewedPlaybooksSha256' in meta:
        from reviewed_playbooks import digest
        guides = data.get('reviewedPlaybooks')
        if (not isinstance(guides, dict) or guides.get('revision') != meta.get('knowledgeBaseRevision')
                or digest(guides) != meta.get('reviewedPlaybooksSha256')):
            raise ValueError('Cached guide projection differs from its statistics publication')
    checks = meta.get('dataChecks')
    if type(checks) is int and checks >= 3:
        patch_parts(meta['patch'])
        builds = meta.get('builds')
        if not isinstance(builds, list) or not builds or any(build_patch(b) != meta['patch'] for b in builds):
            raise ValueError('Cached source builds do not match the source patch')
        if checks >= 4:
            if pointer['format'] == 2:
                identity = observed_card_identity(data['augments'], resource_update.catalog(extra), extra)
            else:
                identity = observed_card_identity(data['augments'], read(baseline / 'augment-names.json'),
                                                  read(baseline / 'game-reference.json'))
            if meta.get('observedCardIdentitySha256') != identity['sha256']:
                raise ValueError('Cached statistics differ from the reviewed observed card identity')
        else:
            for field, file in (('catalogSha256', 'augment-names.json'), ('gameReferenceSha256', 'game-reference.json')):
                if meta.get(field) != hashlib.sha256((baseline / file).read_bytes()).hexdigest():
                    raise ValueError('Cached statistics have no matching catalog validation: ' + file)
    elif meta['patch'] != baseline_meta['patch']:
        build = meta.get('compatibleGameBuild')
        if (patch_parts(meta['patch']) <= patch_parts(baseline_meta['patch'])
                or build_patch(build) != meta['patch'] or build not in meta.get('builds', ())
                or meta.get('catalogSha256') != hashlib.sha256((baseline / 'augment-names.json').read_bytes()).hexdigest()):
            raise ValueError('Cached game patch has no matching catalog validation')
    if older_snapshot(meta['patch'], meta['snapshotAt'], meta.get('sourceSeq', 0), baseline_meta):
        raise ValueError('Cached snapshot is older than the embedded baseline')
    # A prior normalizer may have produced an incomplete or incorrectly
    # attributed cache for exactly the same upstream snapshot.  A freshly
    # validated embedded copy of that snapshot must win over the older check
    # level.  This comparison applies only within the same patch/sequence/time:
    # a genuinely newer publication continues through the normal checks below.
    baseline_checks = baseline_meta.get('dataChecks')
    cache_checks = meta.get('dataChecks')
    same_batch = (meta.get('sourceSeq') == baseline_meta.get('sourceSeq')
                  and stamp(meta['snapshotAt']) == stamp(baseline_meta['snapshotAt']))
    if (same_batch and meta.get('patch') == baseline_meta.get('patch')
            and type(baseline_checks) is int and baseline_checks > 0
            and (type(cache_checks) is not int or cache_checks < baseline_checks)):
        raise ValueError('Cached snapshot has older validation than the embedded baseline')
    embedded_revision = baseline_meta.get('knowledgeBaseRevision')
    if (same_batch and embedded_revision and meta.get('knowledgeBaseRevision') == embedded_revision
            and baseline_meta.get('reviewedPlaybooksSha256') and not meta.get('reviewedPlaybooksSha256')):
        raise ValueError('Cached snapshot lacks the embedded reviewed playbooks')
    if (same_batch and type(baseline_checks) is int and baseline_checks >= 4 and embedded_revision
            and meta.get('knowledgeBaseRevision') != embedded_revision
            and meta.get('validatedAgainstEmbeddedRevision') != embedded_revision):
        raise ValueError('Different revision of the same batch needs validation against the embedded publication')
    if any(meta[k] != pointer[k] for k in ('patch', 'snapshotAt', 'sourceSeq')):
        raise ValueError('Snapshot descriptor does not match data')
    overview = read(paths['hero-overview.json'])
    if any(overview['meta'][k] != meta[k] for k in ('patch', 'snapshotAt', 'sourceSeq')):
        raise ValueError('Hero and augment snapshots differ')
    # Only hand out references after ALL validation has succeeded, including the overview.
    if _catalog is not None and pointer['format'] == 2:
        _catalog.update(extra)
    return revision, paths, meta


def resolve(force=False, *, _catalog=None):
    global _resolved, _checked, _pointer_state
    now = time.monotonic()
    if not force and _resolved is not None and now - _checked < 2:
        return _resolved
    _checked = now
    state=[]
    for name in ('active.json','previous.json'):
        try:
            info=(CACHE/name).stat();state.append((info.st_mtime_ns,info.st_size))
        except OSError:state.append(None)
    if not force and _resolved is not None and state==_pointer_state:return _resolved
    _pointer_state=state
    try:
        pointer = read_pointer(CACHE / 'active.json')
        # Hash only on a changed pointer, not on the render loop.
        signature = json.dumps(pointer, sort_keys=True)
        if not force and _resolved is not None and _resolved[0] == signature:
            return _resolved
        revision, paths, meta = verified(pointer,CACHE,DATA,_catalog=_catalog)
        _resolved = (signature, revision, paths, meta)
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        # A sharing violation can clear without touching either pointer. Retry
        # on the next normal poll instead of pinning the fallback indefinitely.
        if isinstance(error, OSError) and not isinstance(error, FileNotFoundError):
            _pointer_state = None
        try:
            pointer = read_pointer(CACHE / 'previous.json')
            revision, paths, meta = verified(pointer,CACHE,DATA,_catalog=_catalog)
            _resolved = ('previous:' + revision, revision, paths, meta)
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as previous_error:
            if isinstance(previous_error, OSError) and not isinstance(previous_error, FileNotFoundError):
                _pointer_state = None
            paths = {name: DATA / name for name in FILES}
            meta = read(paths['winrate.json'])['meta']
            _resolved = ('embedded', 'embedded:' + meta['snapshotAt'], paths, meta)
    return _resolved


def revision():
    return resolve()[1]


def data_path(name):
    return resolve()[2][name]


@lru_cache(maxsize=2)
def _resources(rev, path):
    return read(path)['resources']


def resources():
    _, rev, paths, meta = resolve()
    return _resources(rev, paths['winrate.json']) if meta.get('resourcesSha256') else {}


def worker_catalog(section, previous):
    """One-shot input to a worker's own index. Don't pin the full icon and item catalog."""
    catalog = {}
    _, rev, paths, meta = resolve(_catalog=catalog)
    if rev == previous or not meta.get('resourcesSha256'):
        return rev, None
    # Another consumer may already have resolved this revision. In that case
    # read it once for this index, keeping the same revision and path together.
    if not catalog:
        catalog = read(paths['winrate.json'])['resources']
    return rev, catalog.get(section)


def asset_path(kind, ident):
    """Return a validated snapshot PNG if present, otherwise the shipped icon path."""
    directories = {'champ': 'hero', 'aug': 'aug', 'item': 'item'}
    key = str(ident)
    if kind not in directories or not re.fullmatch('[1-9][0-9]{0,8}', key):
        raise ValueError('Invalid game asset identifier')
    _, rev, paths, meta = resolve()
    if meta.get('resourcesSha256'):
        path = paths['winrate.json']
        if key in _resources(rev, path)['icons'].get(kind, {}):
            return path.parent / 'assets' / kind / (key + '.png')
    root = Path(os.environ.get('LOL_ASSET_ROOT') or DATA.parent.parent / 'dist/assets')
    return root / directories[kind] / (key + '.png')


@lru_cache(maxsize=4)
def _period_hash(path, mtime_ns, size):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@lru_cache(maxsize=4)
def superseded_period_packs(data_dir):
    try:
        return read(data_dir / 'data-policy.json').get('supersededPeriodPacks', [])
    except (OSError, ValueError):
        return []


def period_revision(patch):
    if not isinstance(patch, str) or not re.fullmatch(r'\d+\.\d+', patch):
        return None
    local = CACHE / 'period-reviews' / (patch + '.json')
    for path in (local, DATA / 'previous-period.json'):
        try:
            stat = path.stat()
            revision = _period_hash(path, stat.st_mtime_ns, stat.st_size)
            if path == local and revision in superseded_period_packs(DATA):
                continue
            return revision
        except FileNotFoundError:
            continue
        except OSError:
            return None
    return None
