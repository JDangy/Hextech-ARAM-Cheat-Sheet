"""Validate the data-only resource attachment of a versioned player publication."""
import base64
import hashlib
import io
import json
import re
import stat
import threading
from datetime import datetime
from pathlib import Path

from data_integrity import load_source

FILE = 'resources.json'
MAX_BYTES = 14 * 1024 * 1024
MAX_ICON = 256 * 1024
KINDS = {'aug': 'augments', 'champ': 'heroes', 'item': 'items'}
ID = re.compile(r'[1-9][0-9]{0,8}')
IDENTITY = re.compile(r'[A-Za-z0-9_]{1,96}')
SHA256 = re.compile(r'[0-9a-f]{64}')
ROLES = {'mage', 'fighter', 'tank', 'marksman', 'assassin', 'support'}
TIERS = {'silver', 'gold', 'prismatic'}


def require(ok, reason):
    if not ok:
        raise ValueError('Invalid resource attachment: ' + reason)


def descriptor(latest):
    publication = latest.get('knowledge_base') or {}
    if 'resources' not in publication:
        return None
    info = publication['resources']
    require(isinstance(info, dict) and set(info) == {'file', 'size', 'sha256'}
            and info['file'] == FILE and type(info['size']) is int and 0 < info['size'] <= MAX_BYTES
            and isinstance(info['sha256'], str) and SHA256.fullmatch(info['sha256']), 'descriptor')
    return info


def digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(',', ':'), allow_nan=False).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _label(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit and value.strip()
            and value.isprintable() and '<' not in value and '>' not in value)


def _metadata(obj, patch, seq):
    require(isinstance(obj, dict)
            and set(obj) == {'schema', 'patch', 'seq', 'heroes', 'augments', 'items', 'icons'}
            and type(obj['schema']) is int and obj['schema'] == 1
            and obj['patch'] == patch and type(obj['seq']) is int and obj['seq'] == seq,
            'schema or batch mismatch')
    for table, maximum in (('heroes', 500), ('augments', 3000), ('items', 8000)):
        records = obj[table]
        require(isinstance(records, dict) and len(records) <= maximum, table)
        for key, row in records.items():
            require(ID.fullmatch(key) and isinstance(row, dict) and _label(row.get('name'), 128),
                    table + ' name or ID')
            if table == 'heroes':
                roles = row.get('roles', [])
                require(set(row) <= {'name', 'alias', 'roles'}
                        and ('alias' not in row or IDENTITY.fullmatch(row['alias']))
                        and isinstance(roles, list) and len(set(roles)) == len(roles)
                        and set(roles) <= ROLES, 'champion ' + key)
            elif table == 'augments':
                require(set(row) <= {'name', 'tier', 'internal', 'enabled', 'description', 'reason'}
                        and row.get('tier') in TIERS and type(row.get('enabled')) is bool
                        and ('internal' not in row or IDENTITY.fullmatch(row['internal']))
                        and (row.get('description', '') == '' or _label(row['description'], 1024))
                        and ('reason' not in row or re.fullmatch('[a-z0-9-]{1,64}', row['reason'])),
                        'augment ' + key)
            else:
                require(set(row) == {'name'}, 'item ' + key)
    for table, field in (('heroes', 'alias'), ('augments', 'internal')):
        names = [row[field].lower() for row in obj[table].values() if field in row]
        require(len(names) == len(set(names)), 'duplicate ' + field)
    icons = obj['icons']
    require(isinstance(icons, dict) and set(icons) <= KINDS.keys(), 'icon categories')
    for kind, rows in icons.items():
        require(isinstance(rows, dict) and rows.keys() <= obj[KINDS[kind]].keys(), 'icon owners')


def _png(encoded):
    from PIL import Image
    require(isinstance(encoded, str) and len(encoded) <= 4 * ((MAX_ICON + 2) // 3), 'icon size')
    data = base64.b64decode(encoded, validate=True)
    require(len(data) <= MAX_ICON and data[:8] == b'\x89PNG\r\n\x1a\n'
            and data[-12:] == bytes.fromhex('0000000049454e44ae426082'), 'PNG framing')
    with Image.open(io.BytesIO(data), formats=['PNG']) as image:
        require(max(image.size) <= 512 and not image.is_animated, 'PNG dimensions')
        image.verify()
    with Image.open(io.BytesIO(data), formats=['PNG']) as image:
        image.load()
        require(image.convert('RGBA').getbbox(), 'empty icon')
        return data, image.width * image.height


def decode(latest, raw):
    info = descriptor(latest)
    require(info and isinstance(raw, bytes) and len(raw) == info['size']
            and hashlib.sha256(raw).hexdigest() == info['sha256'], 'size or hash mismatch')
    obj = load_source(raw)
    _metadata(obj, latest['patch'], latest['seq'])
    images = {}
    pixels = 0
    for kind, rows in obj['icons'].items():
        for key, encoded in rows.items():
            data, area = _png(encoded)
            pixels += area
            require(pixels <= 64 * 1024 * 1024, 'total decoded pixels')
            rows[key] = hashlib.sha256(data).hexdigest()
            images[Path('assets') / kind / (key + '.png')] = data
    return obj, images


def catalog(resources):
    return [dict(id=int(key), name=entry['name'], internal=entry['internal'], rarity=entry['tier'])
            for key, entry in resources['augments'].items()
            if entry.get('internal') and entry['enabled']]


def verify_cached(data, folder):
    meta, resources = data['meta'], data.get('resources')
    require(digest(resources) == meta.get('resourcesSha256'), 'catalog hash mismatch')
    _metadata(resources, meta['patch'], meta['sourceSeq'])
    for kind, rows in resources['icons'].items():
        for key, checksum in rows.items():
            path = folder / 'assets' / kind / (key + '.png')
            require(path.stat().st_size <= MAX_ICON and hashlib.sha256(path.read_bytes()).hexdigest() == checksum,
                    'cached icon hash mismatch')
    for key, row in data['heroes'].items():
        require(resources['heroes'][key]['name'] == row['name'], 'champion identity mismatch')
    return resources


# Called at idle under the updater's process-wide update.lock. Refuse partial
# publications and any directory that also contains unrelated user files.
_PRUNE_LOCK = threading.Lock()
_TABLES = ('winrate.json', 'hero-overview.json')
_SOURCE = ('source-manifest.json', 'source-meta.json')


def _ordinary(path, directory=False):
    info = path.lstat()
    require(not getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            and (stat.S_ISDIR(info.st_mode) if directory else
                 stat.S_ISREG(info.st_mode) and info.st_nlink == 1), 'unsafe cache path')
    return info


def _snapshot_json(path, limit=65536, record=None):
    require(0 < _ordinary(path).st_size <= limit, 'snapshot file size')
    raw = path.read_bytes()
    if record is not None:
        require(len(raw) == record['size'] and hashlib.sha256(raw).hexdigest() == record['sha256'],
                'snapshot file mismatch')
    doc = load_source(raw)
    require(isinstance(doc, dict), 'snapshot document')
    return doc


def _snapshot_time(doc):
    stamp = datetime.fromisoformat(doc['snapshotAt'].replace('Z', '+00:00'))
    require(stamp.utcoffset() is not None, 'snapshot time')
    return stamp


def _snapshot_descriptor(folder):
    _ordinary(folder, True)
    doc = _snapshot_json(folder / 'descriptor.json')
    require(SHA256.fullmatch(folder.name) and doc['revision'] == folder.name
            and type(doc['format']) is int and doc['format'] in (1, 2)
            and type(doc['sourceSeq']) is int and doc['sourceSeq'] >= 0
            and re.fullmatch(r'[0-9]+\.[0-9]+', doc['patch'])
            and set(doc['files']) == set(_TABLES), 'snapshot descriptor')
    _snapshot_time(doc)
    for name in _TABLES:
        record = doc['files'][name]
        require(type(record['size']) is int and record['size'] > 0
                and SHA256.fullmatch(record['sha256'])
                and _ordinary(folder / name).st_size == record['size'], 'snapshot table')
    return doc


def _protected(cache):
    _ordinary(cache, True)
    _ordinary(cache / 'versions', True)
    pointers = {}
    for name in ('active', 'previous', 'pending'):
        path = cache / (name + '.json')
        try:
            path.lstat()
        except FileNotFoundError:
            if name == 'active':
                raise
            continue
        doc = _snapshot_json(path)
        descriptor = dict(doc)
        if name == 'pending' and 'preparedAgainst' in descriptor:
            require(SHA256.fullmatch(descriptor.pop('preparedAgainst')), 'invalid staging base')
        require(SHA256.fullmatch(doc['revision'])
                and descriptor == _snapshot_descriptor(cache / 'versions' / doc['revision']),
                'cache pointer mismatch')
        pointers[name] = doc
    return pointers


def _expired_files(folder, active):
    doc = _snapshot_descriptor(folder)
    patch = tuple(map(int, doc['patch'].split('.')))
    current = tuple(map(int, active['patch'].split('.')))
    require((patch < current or (patch == current and doc['sourceSeq'] <= active['sourceSeq']))
            and _snapshot_time(doc) <= _snapshot_time(active), 'newer publication')
    files = [folder / name for name in _TABLES + _SOURCE]
    files.append(folder / 'descriptor.json')
    for path in files[2:4]:
        source = _snapshot_json(path, MAX_BYTES)
        require(source['patch'] == doc['patch'] and source['snapshot_at'] == doc['snapshotAt'],
                'source metadata')
    for path in files[:2]:
        table = _snapshot_json(path, 64 * 1024 * 1024, doc['files'][path.name])
        require(all(doc[k] == table['meta'][k] for k in ('sourceSeq', 'patch', 'snapshotAt')),
                'table metadata')
        if path.name == 'winrate.json':
            resources = table.get('resources')
            if doc['format'] == 2:
                _metadata(resources, doc['patch'], doc['sourceSeq'])
                require(digest(resources) == table['meta']['resourcesSha256'], 'resources')
    # The only permissible subdirectories are those implied by the validated
    # icon index. Enumerate one level at a time, never following links.
    dirs = [folder]
    if doc['format'] == 2:
        for kind, rows in resources['icons'].items():
            if not rows:
                continue
            assets = folder / 'assets'
            if assets not in dirs:
                _ordinary(assets, True)
                dirs.append(assets)
            group = assets / kind
            _ordinary(group, True)
            dirs.append(group)
            for key, checksum in rows.items():
                path = group / (key + '.png')
                require(_ordinary(path).st_size <= MAX_ICON
                        and hashlib.sha256(path.read_bytes()).hexdigest() == checksum, 'icon')
                files.append(path)
    expected = {p: set() for p in dirs}
    for path in files + dirs[1:]:
        expected[path.parent].add(path.name)
    for path in dirs:
        require({p.name for p in path.iterdir()} == expected[path], 'unexpected snapshot contents')
    return files, dirs


def prune_snapshots(cache):
    """Best-effort retirement of obsolete complete snapshots under update.lock."""
    if not _PRUNE_LOCK.acquire(blocking=False):
        return 0
    removed = 0
    try:
        cache = Path(cache).absolute()
        for parent in cache.parents:
            _ordinary(parent, True)
        pointers = _protected(cache)
        keep = {p['revision'] for p in pointers.values()}
        for folder in list((cache / 'versions').iterdir()):
            if not SHA256.fullmatch(folder.name) or folder.name in keep:
                continue
            try:
                files, dirs = _expired_files(folder, pointers['active'])
                if pointers != _protected(cache):
                    break
                # Never recursively remove the tree. New or unexpected files
                # prevent rmdir and are not part of the deletion list.
                for path in dirs:
                    _ordinary(path, True)
                for path in files:
                    _ordinary(path)
                    path.unlink()
                for path in reversed(dirs):
                    path.rmdir()
                removed += 1
            except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
                continue
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        pass
    finally:
        _PRUNE_LOCK.release()
    return removed
