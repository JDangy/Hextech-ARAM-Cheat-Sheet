"""Optional completed-item recommendations for a single published snapshot."""
import hashlib
import math

from data_integrity import load_source


TABLES = ('hero_item_recommendations.json', 'item_metadata.json')
SEPARATE = (
    {3033, 3036, 3071, 3302, 6694}, {3135, 3137}, {3003, 3004, 3119},
    {3053, 6673}, {3074, 3748, 6631, 6698}, {3068, 6664}, {3078, 3100, 6662},
)


def _icons(metadata, directory):
    from PIL import Image
    items = {}
    for key, row in metadata.items():
        if (not isinstance(row, dict) or row.get('category') != 'complete_equipment'
                or not isinstance(key, str) or not key.isdecimal() or len(key) > 9
                or not int(key) or str(int(key)) != key):
            continue
        name = row.get('name')
        if not isinstance(name, str) or not name.strip() or not name.isprintable():
            continue
        try:
            with Image.open(directory / (key+'.png')) as icon:
                if max(icon.size) <= 4096 and icon.convert('RGBA').getbbox():
                    items[int(key)] = name.strip()
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
    return items


def _score(games, wins, highest):
    # Existing Wilson lower bound with a popularity term, not a build win rate.
    rate, z = wins/games, 1.96
    bound = (rate + z*z/(2*games) - z*math.sqrt((rate*(1-rate)+z*z/(4*games))/games)) / (1+z*z/games)
    return bound + .02 * math.log(games / highest)


def _pick(rows, eligible, threshold):
    pool = {}
    for item in eligible:
        row = rows.get(str(item))
        if not isinstance(row, dict) or row.get('low_sample') is not False:
            continue
        games, wins, rate = row.get('games'), row.get('wins'), row.get('win_rate')
        if (type(games) is int and games >= threshold and type(wins) is int and 0 <= wins <= games
                and type(rate) in (int, float) and 0 <= rate <= 1 and abs(wins/games-rate) <= 1e-6):
            pool[item] = games, wins
    highest = max((games for games, _ in pool.values()), default=0)
    order = sorted(pool, key=lambda i: (-_score(*pool[i], highest), -pool[i][0], i))
    main = []
    for item in order:
        if any(item in group and group.intersection(main) for group in SEPARATE):
            continue
        main.append(item)
        if len(main) == 6:
            break
    other = [item for item in order if item not in main][:6]
    return [[dict(id=i, name=eligible[i]) for i in group] for group in (main, other)]


def project(latest, raw_bytes, source_meta, wr, directory):
    """Only the updater/builder reads optional raw tables. Never read prior batches."""
    meta = wr['meta']
    coverage = source_meta.get('components', {}).get('equipment_holdings')
    if (not isinstance(coverage, dict) or coverage.get('updated_this_release') is not True
            or coverage.get('patch') != meta['patch'] or coverage.get('end_exclusive') != meta['snapshotAt']
            or set(coverage.get('builds') or ()) != set(meta['builds'])
            or not set(TABLES).issubset(coverage.get('files') or ())):
        return None
    tables = []
    for name in TABLES:
        raw = raw_bytes.get(name)
        info = latest['files'].get(name)
        if (not isinstance(raw, bytes) or not isinstance(info, dict) or len(raw) != info.get('size')
                or hashlib.sha256(raw).hexdigest() != info.get('sha256')):
            return None
        table = load_source(raw)
        if not isinstance(table, dict):
            return None
        tables.append(table)
    records, metadata = tables
    if 'resources' in wr:
        # A missing illustration should not suppress an otherwise usable labelled item.
        eligible = {int(key): item['name'] for key, item in wr['resources']['items'].items()
                    if isinstance(metadata.get(key), dict)
                    and metadata[key].get('category') == 'complete_equipment'
                    and metadata[key].get('name') == item['name']}
    else:
        eligible = _icons(metadata, directory)
    heroes = {}
    for key in wr['heroes']:
        if isinstance(records.get(key), dict):
            main, other = _pick(records[key], eligible, meta['lowSampleThreshold'])
            if main:
                heroes[key] = dict(items=main, itemAlternatives=other)
    if heroes:
        return dict(patch=meta['patch'], seq=meta['sourceSeq'], manifestSha256=meta['manifestSha256'],
                    heroes=heroes)


def from_snapshot(cid, snapshot):
    table, meta = snapshot.get('playbookEquipment'), snapshot['meta']
    if (not isinstance(table, dict) or not meta.get('manifestSha256')
            or table.get('patch') != meta['patch'] or table.get('seq') != meta['sourceSeq']
            or table.get('manifestSha256') != meta['manifestSha256']):
        return None
    return table.get('heroes', {}).get(str(cid))
