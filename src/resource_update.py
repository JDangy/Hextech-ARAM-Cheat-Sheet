"""Validate the data-only resource attachment of a versioned player publication."""
import base64
import hashlib
import io
import json
import re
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
