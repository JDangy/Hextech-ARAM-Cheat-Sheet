"""Produce a separate resource-aware feed, preserving the original player protocol."""
from pathlib import Path
import re

from refresh import (TABLES, assemble, client, digest, encode, guides, load_source,
                     read_seed, require, snapshot, upstream, validate, verified_bytes)

import catalog

V2 = 'latest-v2.json'
RESOURCE = 'resources.json'
# The shipped product explicitly superseded these reviewed libraries. Never resurrect
# one merely because its attachment wrapper acquired a new statistics revision.
RETIRED_GUIDES = {
    '7676810f5ac0bd7c1bf0ec91beab2e9f1373e9bc73050ec33aace01164fa2fad',
    '689461519748c8b996a06327c8d63355a32ea23b1a471c095385c6165cbc38f5',
    'd65fbef800aba1f8180fa105cba4325fef0d4856f0de4cd982a3261a10bcc2cb',
}


def checked_path(feed, member):
    path = feed / member
    require(path.resolve().is_relative_to(feed.resolve()), 'Unexpected feed path')
    return path


def stage(feed, pointer, revision, parts):
    """Only move the pointer after the complete immutable tree is on disk."""
    require(re.fullmatch('[a-f0-9]{64}', revision), 'Invalid release ID')
    for relative, content in parts.items():
        path = checked_path(feed, Path('releases') / revision / relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            require(path.read_bytes() == content, 'Conflicting release directory')
        else:
            with path.open('xb') as stream:
                stream.write(content)
    temp = checked_path(feed, pointer + '.part')
    with temp.open('xb') as stream:
        stream.write(parts['manifest.json'])
    temp.replace(checked_path(feed, pointer))


def previous_resources(feed, legacy, tables):
    """The v1 proof is a fallback for known observations, never a source of new IDs."""
    if not (feed / V2).exists():
        prior = {key: dict(name=tables['augments.json'][key]['name'], tier=tier, internal=name,
                           enabled=True)
                 for key, name, tier in legacy['knowledge_base']['observedCardIdentity']['cards']}
        return legacy, dict(augments=prior, patch=legacy['patch'])
    import resource_update
    raw = checked_path(feed, V2).read_bytes()
    manifest = load_source(raw)
    client.manifest_valid(manifest, {})
    revision = manifest['knowledge_base']['revision']
    require(re.fullmatch('[a-f0-9]{64}', revision), 'Invalid v2 pointer')
    folder = Path('releases') / revision
    require(checked_path(feed, folder / 'manifest.json').read_bytes() == raw, 'Mismatched v2 pointer')
    content = checked_path(feed, folder / RESOURCE).read_bytes()
    resource_update.decode(manifest, content)
    return manifest, load_source(content)


def source_batch(feed, old, download):
    source = download('latest.json')
    m = load_source(source)
    client.manifest_valid(m, {})
    # Allow a new patch to start a fresh statistical window, never permit a rollback.
    same = m == {k: v for k, v in old.items() if k != 'knowledge_base'}
    if not same:
        now, then = snapshot.stamp(m['snapshot_at']), snapshot.stamp(old['snapshot_at'])
        if m['patch'] == old['patch']:
            # A corrected or late component may have the same cutoff. Re-fetch
            # and check every advertised hash before issuing a different revision.
            require((m['seq'] > old['seq'] and now >= then
                     or m['seq'] == old['seq'] and now == then)
                    and snapshot.stamp(m['window']['start']) == snapshot.stamp(old['window']['start'])
                    and m['matches'] >= old['matches'], 'Stale or non-cumulative snapshot')
        else:
            require(snapshot.patch_parts(m['patch']) > snapshot.patch_parts(old['patch'])
                    and now > then, 'Stale or conflicting patch')
    files = {}
    for name in TABLES:
        if name not in m['files'] and name not in client.NAMES:
            continue
        spec = m['files'][name]
        require(type(spec['size']) is int and 0 < spec['size'] <= client.MAX_FILE
                and re.fullmatch('[0-9a-f]{64}', spec['sha256']), 'Invalid table descriptor')
        if same:
            member = Path('releases') / old['knowledge_base']['revision'] / m['path'] / name
            content = checked_path(feed, member).read_bytes()
        else:
            content = download(m['path'] + '/' + name, spec)
        files[name] = verified_bytes(content, spec)
    tables = {name: load_source(raw) for name, raw in files.items()}
    require(tables['meta.json']['license'] == 'CC BY-NC 4.0', 'Unrecognized upstream license')
    require(all(catalog.ID.fullmatch(k) and catalog.text(v['name']) and v['rarity'] in catalog.TIERS
                for k, v in tables['augments.json'].items()), 'Malformed upstream augment')
    return source, m, files, tables


def verify_equipment(m, tables):
    # A previous-patch equipment component is explicitly ignored by the player.
    meta = tables['meta.json']
    coverage = meta.get('components', {}).get('equipment_holdings') or {}
    names = set(client.playbook_equipment.TABLES)
    if not names & tables.keys():
        require(coverage.get('updated_this_release') is not True,
                'Declared equipment tables missing')
        return False
    require(names <= tables.keys(), 'Partial equipment tables')
    if not (coverage.get('updated_this_release') is True and coverage.get('patch') == m['patch']
            and coverage.get('end_exclusive') == m['snapshot_at']
            and set(coverage.get('builds') or ()) == set(meta['builds'])
            and set(client.playbook_equipment.TABLES) <= set(coverage.get('files') or ())):
        return False
    metadata = tables['item_metadata.json']
    groups = tables['hero_item_recommendations.json']
    require(isinstance(metadata, dict) and metadata and isinstance(groups, dict)
            and any(groups.values()), 'Empty or invalid equipment snapshot')
    for cid, rows in groups.items():
        hero = tables['heroes.json'].get(cid)
        require(hero and isinstance(rows, dict), 'Unknown equipment owner')
        for key, row in rows.items():
            client.counted(row)
            require(catalog.ID.fullmatch(key) and key in metadata
                    and row['low_sample'] is (row['games'] < 3000)
                    and row['wins'] <= hero['wins'] and row['games'] - row['wins'] <= hero['games'] - hero['wins'],
                    'Inconsistent equipment observations')
    return True


def retained_guides(legacy, routes, resources, snapshot_data):
    info = legacy['knowledge_base']['reviewed_playbooks']
    if info['library_sha256'] in RETIRED_GUIDES:
        return []
    # Keep reviewed text and author credit verbatim. No rewriting a removed core or item.
    return [row for row in routes if str(row['heroId']) in snapshot_data['heroes']
            and all(str(r['id']) in snapshot_data['augments'] for r in row['runes'] + row['backup'])
            and all(str(r['id']) in resources['items'] for r in row['items'] + row['itemAlternatives'])]


def assemble_v2(source, m, files, tables, legacy, routes, resources, review):
    import resource_update
    content = encode(resources)
    require(len(content) <= catalog.MAX_RESOURCE, 'Resource budget exceeded')
    spec = dict(file=RESOURCE, size=len(content), sha256=digest(content))
    candidate = dict(m, knowledge_base={'resources': spec})
    normalized, _ = resource_update.decode(candidate, content)
    projected, _, count = client.normalize(m, tables, {'meta': {}}, {'meta': {}, 'rows': {}},
                                            resource_update.catalog(normalized), resources=normalized)
    kept = retained_guides(legacy, routes, resources, projected)
    prior = legacy['knowledge_base']
    origin = prior.get('guide_origin', {'revision': prior['revision'], 'seq': legacy['seq'],
                                        'snapshot_at': legacy['snapshot_at']})
    info = prior['reviewed_playbooks'].copy()
    provenance = [origin, prior['report_sha256'], info['library_sha256'], info['index_sha256']] if kept else []
    revision = digest(encode(['cloud/v2', digest(source), spec, review, provenance, digest(encode(kept))]))
    kb = dict(revision=revision, upstream_manifest_sha256=digest(source), validated_rows=count,
              builds=tables['meta.json']['builds'], resources=spec, resource_review=review)
    parts = {m['path'] + '/' + name: raw for name, raw in files.items()}
    if kept:
        doc = dict(schema=guides.SCHEMA, patch=m['patch'], seq=m['seq'], snapshotAt=m['snapshot_at'],
                   revision=revision, reportSha256=prior['report_sha256'],
                   indexSha256=info['index_sha256'], librarySha256=info['library_sha256'], routes=kept)
        body = encode(doc)
        info.update(size=len(body), count=len(kept), sha256=digest(body))
        kb.update(guide_origin=origin, report_sha256=prior['report_sha256'], reviewed_playbooks=info)
        parts[guides.FILE] = body
    result = dict(m, knowledge_base=kb)
    guides.descriptor(result)
    parts.update({RESOURCE: content, 'manifest.json': encode(result)})
    print(f"Checked {m['patch']} #{m['seq']}: {count} observations, "
          f"{len(projected['augments'])}/{len(tables['augments.json'])} ranked IDs, "
          f"{len(resources['augments'])} definitions, {review['missingIcons']} missing PNGs, "
          f"{len(kept)} reviewed guides")
    return revision, parts


def refresh_feeds(feed, *, download=upstream, game=catalog.fetch, check=False):
    legacy, seed, routes = read_seed(feed)
    validate(legacy, seed, legacy, seed)
    prior, previous = previous_resources(feed, legacy, seed)
    source, m, files, tables = source_batch(feed, prior, download)
    current_items = verify_equipment(m, tables)
    last_review = prior['knowledge_base'].get('resource_review', {})
    resource_inputs = tables if current_items else {**tables, 'item_metadata.json': {}}
    resources, review = catalog.build(m, resource_inputs, previous, last_review, download=game)
    revision, parts = assemble_v2(source, m, files, tables, legacy, routes, resources, review)
    changes = {}
    if revision != prior['knowledge_base']['revision']:
        changes[V2] = revision, parts

    # A legacy client cannot consume a new identity. Leave its pointer on its last
    # compatible batch while v2 advances independently.
    if m['seq'] > legacy['seq'] and m['patch'] == legacy['patch'] and current_items:
        try:
            count = validate(m, tables, legacy, seed)
            for key, internal, tier in legacy['knowledge_base']['observedCardIdentity']['cards']:
                card = resources['augments'][key]
                require(card.get('internal') == internal and card['tier'] == tier and card['enabled'],
                        'Resources require a v2 client')
            changes['latest.json'] = assemble(source, m, legacy, routes, files, count)
        except (ValueError, TypeError, KeyError) as exc:
            print(f'Legacy pointer retained ({type(exc).__name__}).')
    require(download('latest.json') == source, 'Upstream changed during download. Retry later')
    if check:
        return {}
    for name, (revision, parts) in changes.items():
        stage(feed, name, revision, parts)
    return {name: revision for name, (revision, _) in changes.items()}
