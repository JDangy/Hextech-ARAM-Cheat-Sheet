"""Versioned game catalog for the data-only player feed. No upstream URL is trusted."""
import base64
import hashlib
import http.client
import io
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from data_integrity import load_source

GLOBAL = 'plugins/rcp-be-lol-game-data/global/'
SOURCES = {
    'kiwi': 'game/maps/modespecificdata/kiwi.bin.json',
    'zh': 'game/zh_cn/data/menu/en_us/lol.stringtable.json',
    'heroes': GLOBAL + 'zh_cn/v1/champion-summary.json',
    'items': GLOBAL + 'zh_cn/v1/items.json',
}
ID = re.compile('[1-9][0-9]{0,8}')
SYMBOL = re.compile('[A-Za-z0-9_]{1,96}')
ROLES = {'mage', 'fighter', 'tank', 'marksman', 'assassin', 'support'}
TIERS = ('silver', 'gold', 'prismatic')
MAX_RESOURCE = 14 * 1024 * 1024
MAX_ICON = 2 * 1024 * 1024
ASSET = re.compile(
    r'game/assets/(?:ux|maps/particles/kiwi)/[a-z0-9_/-]+[.]png|'
    + GLOBAL + r'default/(?:assets/items/[a-z0-9_/-]+|v1/champion-icons/[0-9]+)[.]png')


class StrictOrigin(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('Unexpected resource redirect')


def fetch(patch, path):
    """Only the selected patch, JSON endpoints and canonical game image paths."""
    if (not re.fullmatch('[0-9]{1,3}[.][0-9]{1,3}', patch)
            or (path not in SOURCES.values() and not ASSET.fullmatch(path))):
        raise ValueError('Unexpected resource path')
    limit = MAX_ICON if path.endswith('.png') else 64 * 1024**2
    url = f'https://raw.communitydragon.org/{patch}/{path}'
    request = urllib.request.Request(url, headers={'User-Agent': 'HextechARAM-Catalog/2'})
    timeout = 10 if path.endswith('.png') else 30
    with urllib.request.build_opener(StrictOrigin).open(request, timeout=timeout) as response:
        body = response.read(limit + 1)
    if not 0 < len(body) <= limit:
        raise ValueError('Invalid resource size')
    return body


def text(value, limit=96):
    return (isinstance(value, str) and 0 < len(value) <= limit and value.strip()
            and value.isprintable() and not any(c in value for c in '<>'))


def summary(value):
    # Do not invent runtime parameters or present template syntax as final game text.
    if not isinstance(value, str) or len(value) > 4096 or re.search(r'[@{}%$]', value):
        return ''
    plain = ' '.join(re.sub(r'<[^>]*>', '', value).split())
    return plain if text(plain, 256) else ''


def normalize_icon(raw):
    from PIL import Image
    if not 0 < len(raw) <= MAX_ICON:
        raise ValueError('Invalid image size')
    with Image.open(io.BytesIO(raw), formats=('PNG',)) as image:
        if not (16 <= image.width == image.height <= 2048) or image.is_animated:
            raise ValueError('Expected a square PNG')
        image.load()
        image = image.convert('RGBA')
        if not image.getbbox():
            raise ValueError('Empty image')
        image.thumbnail((64, 64), Image.Resampling.LANCZOS)
        image.info.clear()
        out = io.BytesIO()
        image.save(out, format='PNG')
        return base64.b64encode(out.getvalue()).decode('ascii')


def source_rows(values, key):
    """Duplicate game definitions are ambiguous, even when the first row looks valid."""
    rows = {}
    for row in values:
        if isinstance(row, dict) and ID.fullmatch(identifier := str(row.get(key))):
            rows[identifier] = None if identifier in rows else row
    return rows


def game_sources(patch, download):
    fetched, hashes = {}, {}
    for label, path in SOURCES.items():
        try:
            try:
                raw = download(patch, path)
            except (OSError, http.client.HTTPException):
                # One retry for a transient connection error on a required table.
                # Corrupt payloads still fail validation without a second fetch.
                time.sleep(1)
                raw = download(patch, path)
            data = load_source(raw)
            if label == 'zh':
                data = data.get('entries', data)
                data = {k.lower(): v for k, v in data.items() if isinstance(v, str)}
            elif label == 'kiwi':
                data = source_rows(data.values(), 'AugmentPlatformId')
            elif isinstance(data, list):
                data = source_rows(data, 'id')
            else:
                raise ValueError('Expected game rows')
            if not data:
                raise ValueError('Empty game table')
            hashes[label] = hashlib.sha256(raw).hexdigest()
            fetched[label] = data
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError,
                AttributeError, RecursionError) as exc:
            print(f'Game resource unavailable: {label} ({type(exc).__name__})')
    return fetched, hashes


def _augment(row, stats, old, strings, complete):
    name = strings.get(str(row.get('NameTra')).lower(), '')
    tier = row.get('rarity', 0)
    tier = TIERS[tier] if type(tier) is int and 0 <= tier < len(TIERS) else None
    internal = row.get('AugmentNameId')
    if not text(name):
        name = ''
    if not stats and not name and not old:
        return None  # e.g. the intentionally blank 3176 theme placeholder
    if not row:
        if old and (not stats or (old['name'], old['tier']) == (stats['name'], stats['rarity'])):
            if complete and not stats:
                return dict(old, enabled=False, reason='absent-in-game-and-statistics')
            if not complete or not stats:
                return old.copy()
        return dict(name=stats['name'], tier=stats['rarity'], enabled=True, reason='missing-definition')
    if stats and ((name and name != stats['name']) or tier != stats['rarity']):
        return dict(name=stats['name'], tier=stats['rarity'], enabled=row.get('Enabled') is not False,
                    reason='identity-conflict')
    if not stats and tier is None:
        return dict(old, reason='unknown-tier') if old else None
    card = dict(name=name or (stats or old)['name'], tier=tier, enabled=row.get('Enabled') is not False)
    if (not isinstance(internal, str) or not SYMBOL.fullmatch(internal)
            or type(row.get('Enabled', True)) is not bool):
        card['reason'] = 'missing-internal'
    elif not name and (not old or (old.get('internal'), old['name']) != (internal, card['name'])):
        card['reason'] = 'unverified-localization'
    else:
        card['internal'] = internal
        desc = summary(strings.get(str(row.get('DescriptionTra')).lower()))
        if desc:
            card['description'] = desc
    return card


def build(manifest, tables, previous, prior_review, *, download=fetch):
    patch = manifest['patch']
    sources, hashes = game_sources(patch, download)
    observed = tables['augments.json']
    raw = sources.get('kiwi', {})
    old = previous.get('augments', {})
    # Statistics determine eligibility, game tables confirm identity. A valid
    # but truncated CDN response must not retire most of a working catalog.
    strings = sources.get('zh', {})
    items = tables.get('item_metadata.json', {})
    heroes = tables['heroes.json']
    localized = sum(bool(text(strings.get(str((raw.get(key) or {}).get('NameTra')).lower())))
                    for key in observed)
    if (not observed or localized < len(observed) * .95
            or sum(bool(sources.get('heroes', {}).get(k)) for k in heroes) < len(heroes) * .95
            or sum(bool(sources.get('items', {}).get(k)) for k in items) < len(items) * .95):
        raise ValueError('Incomplete game resource tables. Keeping the verified catalog.')
    played = {key for group in tables['hero_augments.json'].values() for key in group}
    equipped = {key for group in tables.get('hero_item_recommendations.json', {}).values()
                for key in group}
    same_patch = previous.get('patch') == patch
    assets, icons = {}, {group: {} for group in ('aug', 'item', 'champ')}
    result = dict(schema=1, patch=patch, seq=manifest['seq'], augments={}, heroes={}, items={}, icons=icons)

    def image(group, identifier, path):
        if not ASSET.fullmatch(path):
            return
        # Reuse only previously normalized images from this patch and the same data source.
        prior = previous.get('icons', {}).get(group, {}).get(identifier)
        source = {'aug': 'kiwi', 'item': 'items', 'champ': 'heroes'}[group]
        if prior and same_patch and prior_review.get('sources', {}).get(source) == hashes.get(source):
            icons[group][identifier] = prior
        else:
            assets.setdefault(path, []).append((group, identifier))

    for key in sorted(raw.keys() | old.keys() | observed.keys()):
        if not ID.fullmatch(key):
            raise ValueError('Invalid augment identifier')
        entry = raw.get(key) or {}
        card = _augment(entry, observed.get(key), old.get(key), strings, key not in raw)
        if not card:
            continue
        if key in raw and raw[key] is None:
            card.pop('internal', None)
            card['reason'] = 'duplicate-definition'
        # Retain a minimal disabled entry so older clients also evict their
        # built-in copy. An old symbol must not collide with a reissued ID.
        # King Me is replaced at completion and is visible for OCR only.
        recognition_only = (key == '1337' and card.get('internal') == 'KingMe'
                            and key not in observed and entry)
        if not card['enabled'] or key not in raw or (
                not recognition_only and (key not in observed or key not in played)):
            reason = ('missing-definition' if key not in raw else
                      'disabled' if entry.get('Enabled') is False else 'no-samples')
            card = dict(name=card['name'], tier=card['tier'], enabled=False, reason=reason)
        result['augments'][key] = card
        path = str(entry.get('AugmentLargeIconPath', '')).lower()
        if card['enabled'] and card.get('internal') and path.endswith('.tex'):
            image('aug', key, 'game/' + path[:-4] + '.png')

    for key, row in tables['heroes.json'].items():
        if not ID.fullmatch(key) or not text(row['name']):
            raise ValueError('Invalid champion identity')
        entry = sources.get('heroes', {}).get(key) or {}
        hero = result['heroes'][key] = {'name': row['name']}
        if str(entry.get('description', '')).replace('·', '') != row['name'].replace('·', ''):
            continue
        alias, roles = entry.get('alias'), entry.get('roles')
        if isinstance(alias, str) and SYMBOL.fullmatch(alias):
            hero['alias'] = alias
        if isinstance(roles, list) and all(isinstance(role, str) and role in ROLES for role in roles):
            hero['roles'] = list(dict.fromkeys(roles))
        image('champ', key, GLOBAL + 'default/v1/champion-icons/' + key + '.png')

    for key, row in items.items():
        if not ID.fullmatch(key) or not isinstance(row, dict) or not text(row.get('name')):
            continue
        entry = sources.get('items', {}).get(key) or {}
        if entry.get('name') != row['name'] or (
                row.get('category') == 'complete_equipment' and key not in equipped):
            continue
        result['items'][key] = {'name': row['name']}
        path = str(entry.get('iconPath', '')).lower()
        if path.startswith('/lol-game-data/assets/assets/items/'):
            image('item', key, GLOBAL + 'default/' + path.removeprefix('/lol-game-data/assets/'))

    def get_image(path):
        from PIL import Image
        try:
            return normalize_icon(download(patch, path))
        except (OSError, http.client.HTTPException, ValueError, TypeError, SyntaxError,
                Image.DecompressionBombError):
            return None

    if len(result['augments']) > 2000 or len(result['items']) > 3000 or len(assets) > 4000:
        raise ValueError('Unreasonable game catalog size')
    # Assets are optional. A CDN outage must not consume the complete Actions time budget.
    encoded_size = sum(len(value) for group in icons.values() for value in group.values())
    paths = list(assets)
    deadline = time.monotonic() + 300
    with ThreadPoolExecutor(max_workers=10) as worker:
        for offset in range(0, len(paths), 40):
            if time.monotonic() >= deadline:
                break
            chunk = paths[offset:offset+40]
            for path, value in zip(chunk, worker.map(get_image, chunk)):
                if not value:
                    continue
                for group, key in assets[path]:
                    if encoded_size + len(value) <= MAX_RESOURCE - 1024**2:
                        icons[group][key] = value
                        encoded_size += len(value)
    review = dict(sources=hashes, complete=True, missingIcons=sum(
        key not in icons[group] for slots in assets.values() for group, key in slots))
    return result, review
