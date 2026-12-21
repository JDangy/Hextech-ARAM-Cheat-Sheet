"""Build a reviewed normal-mode player feed from the public upstream, no private inputs."""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import data_snapshot as snapshot
import data_update as client
import reviewed_playbooks as guides
from data_integrity import load_source

TABLES = client.NAMES + client.playbook_equipment.TABLES
HEX = re.compile('[a-f0-9]{64}')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(content):
    return hashlib.sha256(content).hexdigest()


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':'), allow_nan=False).encode()


def upstream(path, expected=None):
    # No API key. Paths are constructed solely from the reviewed patch and fixed filenames.
    return client.fetch_bytes('https://raw.githubusercontent.com/czgreat/aramhex-data/main/',
                              path, expected)


def verified_bytes(content, spec):
    require(type(spec['size']) is int and 0 < spec['size'] <= client.MAX_FILE
            and len(content) == spec['size'] and digest(content) == spec['sha256'],
            'Invalid source file size or digest')
    return content


def check_manifest(m):
    client.manifest_valid(m, {})
    for name in TABLES:
        spec = m['files'][name]
        require(type(spec['size']) is int and 0 < spec['size'] <= client.MAX_FILE
                and HEX.fullmatch(spec['sha256']), 'Invalid table descriptor')


def read_seed(feed):
    pinned = (feed / 'latest.json').read_bytes()
    current = load_source(pinned)
    check_manifest(current)
    kb = current['knowledge_base']
    require(HEX.fullmatch(kb['revision']), 'Invalid release ID')
    folder = feed / 'releases' / kb['revision']
    require((folder / 'manifest.json').read_bytes() == pinned, 'Mismatched release pointer')
    info = guides.descriptor(current)
    doc = load_source(verified_bytes((folder / guides.FILE).read_bytes(), info))
    routes = doc.pop('routes')
    require(doc == dict(schema=guides.SCHEMA, revision=kb['revision'], patch=current['patch'],
                        seq=current['seq'], snapshotAt=current['snapshot_at'],
                        reportSha256=kb['report_sha256'], indexSha256=info['index_sha256'],
                        librarySha256=info['library_sha256'])
            and isinstance(routes, list) and len(routes) == info['count'],
            'Reviewed guide provenance differs from the active publication')
    tables = {name: load_source(verified_bytes((folder / current['path'] / name).read_bytes(),
                                              current['files'][name])) for name in TABLES}
    return current, tables, routes


def validate(m, tables, old, previous):
    """Apply the player's checks, plus coverage checks on the optional equipment tables."""
    augments = previous['augments.json']
    heroes = previous['heroes.json']
    require(tables['augments.json'] == augments and tables['heroes.json'].keys() == heroes.keys(),
            'Champion or augment pool changed. Review the client catalog before releasing')
    proof = old['knowledge_base']['observedCardIdentity']
    internal = {key: {'internal': name, 'tier': tier} for key, name, tier in proof['cards']}
    catalog = [dict(id=int(k), name=v['name'], rarity=v['rarity'], internal=internal[k]['internal'])
               for k, v in augments.items()]
    require(snapshot.observed_card_identity(augments, catalog, {'augments': internal}) == proof,
            'Unrecognized augment identity')
    raw = tables['meta.json']
    require(raw['license'] == previous['meta.json']['license'] == 'CC BY-NC 4.0',
            'Review upstream license before redistribution')
    _, _, count = client.normalize(m, tables, {'meta': {}}, {'rows': heroes, 'meta': {}}, catalog)
    coverage = raw['components']['equipment_holdings']
    require(coverage['updated_this_release'] is True and coverage['patch'] == m['patch']
            and coverage['end_exclusive'] == m['snapshot_at']
            and set(coverage['builds']) == set(raw['builds'])
            and set(client.playbook_equipment.TABLES) <= set(coverage['files']),
            'Missing or stale equipment statistics')
    items = tables['item_metadata.json']
    groups = tables['hero_item_recommendations.json']
    require(groups.keys() == heroes.keys(), 'Incomplete equipment coverage')
    for key, group in groups.items():
        require(group, 'Empty equipment table')
        hero = tables['heroes.json'][key]
        for item, entry in group.items():
            client.counted(entry)
            require(item in items and item.isdecimal()
                    and items[item]['name'] == previous['item_metadata.json'][item]['name']
                    and entry['low_sample'] is (entry['games'] < 3000)
                    and entry['wins'] <= hero['wins']
                    and entry['games'] - entry['wins'] <= hero['games'] - hero['wins'],
                    'Inconsistent equipment data or unknown item')
    return count


def assemble(source, m, previous, routes, files, count):
    """Rebind the existing reviewed guide content, never import new text from upstream."""
    prior = previous['knowledge_base']
    info = prior['reviewed_playbooks'].copy()
    # These three hashes describe the human review, not a regenerated local HTML report.
    origin = prior.get('guide_origin', {'revision': prior['revision'], 'seq': previous['seq'],
                                        'snapshot_at': previous['snapshot_at']})
    revision = digest(encode(['cloud/v1', digest(source), prior['observedCardIdentity']['sha256'],
                              origin, prior['report_sha256'], info['index_sha256'],
                              info['library_sha256'], digest(encode(routes))]))
    doc = dict(schema=guides.SCHEMA, patch=m['patch'], seq=m['seq'], snapshotAt=m['snapshot_at'],
               revision=revision, reportSha256=prior['report_sha256'],
               indexSha256=info['index_sha256'], librarySha256=info['library_sha256'], routes=routes)
    body = encode(doc)
    info.update(size=len(body), sha256=digest(body))
    kb = dict(revision=revision, upstream_manifest_sha256=digest(source), validated_rows=count,
              builds=load_source(files['meta.json'])['builds'],
              observedCardIdentity=prior['observedCardIdentity'], guide_origin=origin,
              report_sha256=prior['report_sha256'], reviewed_playbooks=info)
    latest = dict(m, knowledge_base=kb)
    guides.descriptor(latest)
    parts = {m['path'] + '/' + name: files[name] for name in TABLES}
    parts.update({guides.FILE: body, 'manifest.json': encode(latest)})
    return revision, parts


def refresh(feed, *, download=upstream, check=False):
    old, seed, routes = read_seed(feed)
    validate(old, seed, old, seed)
    source = download('latest.json')
    m = load_source(source)
    check_manifest(m)
    previous = {key: value for key, value in old.items() if key != 'knowledge_base'}
    require(m.keys() == previous.keys() and m['patch'] == old['patch'],
            'New patch or manifest schema needs review')
    if m == previous:
        print(f"Already current: {m['patch']} #{m['seq']} at {m['snapshot_at']}")
        return None
    require(m['seq'] > old['seq'] and snapshot.stamp(m['snapshot_at']) > snapshot.stamp(old['snapshot_at'])
            and snapshot.stamp(m['window']['start']) == snapshot.stamp(old['window']['start'])
            and m['matches'] >= old['matches'],
            'Stale, conflicting or non-cumulative snapshot')
    files = {name: verified_bytes(download(m['path'] + '/' + name, m['files'][name]),
                                  m['files'][name]) for name in TABLES}
    tables = {key: load_source(value) for key, value in files.items()}
    count = validate(m, tables, old, seed)
    revision, parts = assemble(source, m, old, routes, files, count)
    require(source == download('latest.json'), 'Upstream changed during download. Retry later')
    print(f"Validated {m['patch']} #{m['seq']}: {count} hero/augment rows, {len(routes)} guides")
    if check:
        return None
    # Immutable paths. Only a successful fast-forward push exposes this whole batch to players.
    folder = feed / 'releases' / revision
    for relative, content in parts.items():
        target = folder / relative
        require(target.resolve().is_relative_to(feed.resolve()), 'Unexpected output path')
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            require(target.read_bytes() == content, 'Conflicting release directory')
        else:
            target.write_bytes(content)
    pointer = feed / 'latest.json.part'
    pointer.write_bytes(parts['manifest.json'])
    pointer.replace(feed / 'latest.json')
    staged, checked, staged_routes = read_seed(feed)
    require(staged['knowledge_base']['revision'] == revision and checked == tables
            and routes == staged_routes, 'Staged files do not match input')
    return revision


def main():
    from publish import refresh_feeds
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--feed', type=Path, required=True, help='Checked-out data branch')
    parser.add_argument('--check', action='store_true', help='Validate only, do not change the checkout')
    parser.add_argument('--output', type=Path, help='Optional GitHub Actions step output file')
    args = parser.parse_args()
    revisions = refresh_feeds(args.feed.resolve(), check=args.check)
    if args.output and revisions:
        with args.output.open('a', encoding='utf-8') as f:
            for pointer, revision in revisions.items():
                key = 'revision' if pointer == 'latest.json' else 'revision_v2'
                print(key + '=' + revision, file=f)


if __name__ == '__main__':
    main()
