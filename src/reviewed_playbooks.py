"""Validate the optional, data-only guide attachment of a statistics release."""
import hashlib
import json
import re

from client_playbooks import CORE, BACKUP, EQUIPMENT, available_items
from data_integrity import load_source
from route_progress import credit_label


FILE = 'reviewed-playbooks.json'
SCHEMA = 'hextech-reviewed-playbooks/v1'
MAX_BYTES = 4 * 1024 * 1024


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError('Invalid reviewed playbooks: ' + message)


def descriptor(latest):
    publication = latest.get('knowledge_base') or {}
    if 'reviewed_playbooks' not in publication:
        return None
    info = publication['reviewed_playbooks']
    require(isinstance(info, dict) and info.get('schema') == SCHEMA
            and type(info.get('size')) is int and 0 < info['size'] <= MAX_BYTES
            and type(info.get('count')) is int and info['count'] > 0, 'descriptor')
    for key in ('sha256', 'index_sha256', 'library_sha256'):
        require(re.fullmatch('[a-f0-9]{64}', info.get(key, '')), key)
    return info


def _text(value, limit, required=False):
    require(isinstance(value, str) and len(value) <= limit and value.isprintable()
            and (not required or value.strip()) and '<' not in value
            and not re.search(r'(?:https?://|javascript:|data:|file:)', value, re.I), 'text')
    return value


def _slots(values, limit, catalog, rune=False):
    require(isinstance(values, list) and len(values) <= limit, 'slot count')
    result = []
    for entry in values:
        require(isinstance(entry, dict) and set(entry) == ({'id', 'description'} if rune else {'id'}), 'slot')
        key = entry['id']
        require(type(key) is int and key > 0, 'slot ID')
        if rune:
            aug = catalog.get(str(key))
            require(aug and aug.get('rarity') in ('gold', 'silver', 'prismatic'), 'unknown rune')
            result.append(dict(id=key, name=aug['name'], tier=aug['rarity'],
                               description=_text(entry['description'], 256)))
        else:
            require(key in catalog, 'unsupported item')
            result.append(dict(id=key, name=catalog[key]))
    return result


def check_identity(cid, key, seen):
    """Validate one owner-bound entry. Multi-hero reviews have one row per owner."""
    require(type(cid) is int and cid > 0 and isinstance(key, str), 'route identity')
    review = re.fullmatch(fr'(N-R[0-9]{{3}})(?:-{cid})?', key)
    if review:
        original = review.group(1)
        require(original != 'N-R000', 'route identity')
    else:
        require(re.fullmatch(fr'dsh-{cid}-[1-9][0-9]{{0,5}}', key)
                or (cid == 119 and key == 'draven-home-office'), 'route identity')
        original = key
    # Single-owner IDs are globally unique. Only expanded IDs may share a review.
    owners = seen.setdefault(original, set())
    if key == original:
        require(not owners, 'duplicate route identity')
        owners.add(None)
    else:
        require(None not in owners and cid not in owners, 'duplicate route identity')
        owners.add(cid)


def _route(row, snapshot, equipment, seen=None):
    fields = {'id','title','heroId','runes','backup','items','itemAlternatives','summary','preview',
              'how','avoid','steps','credit','publicEquipment'}
    require(isinstance(row, dict) and set(row) == fields, 'unexpected route fields')
    cid, key = row['heroId'], row['id']
    check_identity(cid, key, {} if seen is None else seen)
    require(str(cid) in snapshot['heroes'], 'route identity')
    source = {}
    require(type(row['publicEquipment']) is bool, 'item provenance')
    if row['publicEquipment']:
        source['publicEquipment'] = True
    credit = row['credit']
    if credit is not None:
        require(isinstance(credit, dict) and set(credit) == {'nickname', 'bvid', 'kind'}
                and isinstance(credit['nickname'], str)
                and re.fullmatch(r'[\u3400-\u9fffA-Za-z0-9_·-]{1,32}', credit['nickname'])
                and credit_label({'source': {'credit': credit}}) == '@' + credit['nickname'], 'attribution')
        source['credit'] = credit
    route = dict(id=key, title=_text(row['title'], 18, True), partial=False, heroId=cid, source=source,
                 hero=snapshot['heroes'][str(cid)]['name'], summary=_text(row['summary'], 256),
                 preview=_text(row['preview'], 128), how=_text(row['how'], 1024, True),
                 avoid=_text(row['avoid'], 512))
    require(isinstance(row['steps'], list) and len(row['steps']) <= 32, 'steps')
    route['steps'] = [_text(step, 512) for step in row['steps']]
    for field, limit in (('runes', CORE), ('backup', BACKUP)):
        route[field] = _slots(row[field], limit, snapshot['augments'], True)
    for field in ('items', 'itemAlternatives'):
        route[field] = _slots(row[field], EQUIPMENT, equipment)
    for first, second in (('runes', 'backup'), ('items', 'itemAlternatives')):
        combined = route[first] + route[second]
        require(route[first] and len({slot['id'] for slot in combined}) == len(combined), 'duplicate or empty slots')
    require(len(route['runes']) + len(route['backup']) >= 2, 'missing supporting rune')
    if key == 'draven-home-office':
        for rune in route['runes'] + route['backup']:
            if rune['id'] == 3123:
                rune['spellIcon'], rune['spellName'] = True, '冷血追命'
    return route


def project(latest, raw, snapshot, baseline):
    """Build a new read-only projection. A declared attachment is all-or-nothing."""
    info = descriptor(latest)
    require(info and isinstance(raw, bytes) and len(raw) == info['size']
            and hashlib.sha256(raw).hexdigest() == info['sha256'], 'size or digest')
    publication = latest['knowledge_base']
    document = load_source(raw)
    rows = document.pop('routes')
    require(document == dict(schema=SCHEMA, revision=publication['revision'], patch=latest['patch'],
                             seq=latest['seq'], snapshotAt=latest['snapshot_at'],
                             reportSha256=publication['report_sha256'], indexSha256=info['index_sha256'],
                             librarySha256=info['library_sha256']), 'batch mismatch')
    # MAX_BYTES bounds the whole attachment. Only the HUD limits visible guides.
    require(isinstance(rows, list) and len(rows) == info['count'], 'route count')
    if 'resources' in snapshot:
        heroes = snapshot['resources']['heroes']
        items = {int(k): row['name'] for k, row in snapshot['resources']['items'].items()}
    else:
        library = load_source((baseline/'hero-playbooks.json').read_bytes())
        require(library.get('schema') == 'hextech-playbooks/v1', 'incompatible library')
        heroes = library['heroes']
        items = available_items(snapshot, (r for h in heroes.values() for r in h['routes']),
                                baseline.parent.parent/'dist/assets/item')
    output, seen = {}, {}
    for row in rows:
        route = _route(row, snapshot, items, seen)
        key = str(route['heroId'])
        require(key in heroes and heroes[key]['name'] == route['hero'], 'unknown owner')
        output.setdefault(key, []).append(route)
    return dict(heroes=output, revision=publication['revision'], sourceSha256=info['sha256'],
                librarySha256=info['library_sha256'])
