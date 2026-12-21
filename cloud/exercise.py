"""Offline safety checks or an isolated N-1 -> real upstream N -> Windows updater rehearsal.

Never modifies the seed checkout. Neither the Windows executable nor Python code from
the download is run. The corresponding modules in the source checkout must match.
"""
import argparse
from datetime import datetime, timedelta
import mmap
import os
from pathlib import Path
import re
import tempfile
import zipfile

from refresh import (TABLES, assemble, client, digest, encode, guides, load_source, read_seed,
                     refresh, require, snapshot)
from publish import V2, refresh_feeds


def extract_client(exe, root):
    marker = b'RuneBundle-Zstd-v1'
    with exe.open('rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as image:
        end = image.rfind(marker)
        require(end >= 22 and image[end-22:end-18] == b'PK\x05\x06', 'Invalid EXE container')
        # Feed ZipFile only the embedded resource, never the following PE sections.
        archive = root / 'client.zip'
        with archive.open('xb') as dst:
            with memoryview(image)[:end + len(marker)] as resource:
                dst.write(resource)
    with zipfile.ZipFile(archive) as z:
        require(z.comment == marker and len(z.namelist()) == len(set(z.namelist())), 'Invalid bundle')
        expected = {item['path']: item for item in load_source(z.read('manifest.json'))['files']}
        modules = ['data_snapshot', 'data_integrity', 'runtime_paths', 'data_update',
                   'client_playbooks', 'playbook_equipment', 'reviewed_playbooks', 'route_progress',
                   'resource_update']
        for mod in modules:
            packaged = z.read('mvp/vision/' + mod + '.py').replace(b'\r\n', b'\n')
            source = (Path(client.__file__).parent / (mod + '.py')).read_bytes().replace(b'\r\n', b'\n')
            require(source == packaged, 'Client source mismatch: ' + mod)
        size = 0
        for item in z.infolist():
            name = item.filename
            if not re.fullmatch(r'mvp/data/[a-z0-9-]+\.json|dist/assets/(aug|item)/[0-9]+\.png', name):
                continue
            size += item.file_size
            require(size <= 256 * 1024**2 and expected[name]['bytes'] == item.file_size, 'Asset size')
            body = z.read(item)
            require(digest(body) == expected[name]['sha256'], 'Asset checksum')
            target = root / name
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_bytes(body)
    print(f'Verified {len(modules)} updater modules and extracted only JSON and PNG assets')
    return root / 'mvp/data'


def fixture(feed, mirror):
    """Move the clock and sequence back only inside a throwaway fixture. Keep all statistics."""
    m, tables, routes = read_seed(feed)
    require(m['seq'] > 1, 'Cannot simulate an earlier batch before the first batch')
    kb = m['knowledge_base']
    source = {k: v for k, v in m.items() if k != 'knowledge_base'}
    folder = feed / 'releases' / kb['revision'] / m['path']
    data = {name: (folder / name).read_bytes() for name in TABLES}
    old = load_source(encode(source))
    old['seq'] -= 1
    stamp = (datetime.fromisoformat(old['snapshot_at']) - timedelta(seconds=1)).isoformat()
    old['snapshot_at'] = old['window']['end_exclusive'] = stamp
    meta = tables['meta.json']
    meta['window'] = old['window']
    meta['snapshot_at'] = meta['components']['equipment_holdings']['end_exclusive'] = stamp
    modified = dict(data, **{'meta.json': encode(meta)})
    old['files']['meta.json'].update(sha256=digest(modified['meta.json']), size=len(modified['meta.json']))
    rev, parts = assemble(encode(old), old, m, routes, modified, kb['validated_rows'])
    for name, content in parts.items():
        p = mirror / 'releases' / rev / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
    (mirror / 'latest.json').write_bytes(parts['manifest.json'])
    return source, data, old


def exercise_producer(feed, mirror, live):
    source, data, old = fixture(feed, mirror)

    def local(name, expected=None):
        return encode(source) if name == 'latest.json' else data[name.rsplit('/', 1)[1]]

    pin = (mirror / 'latest.json').read_bytes()
    for bad in (dict(old, seq=old['seq'] - 1), dict(source, seq=old['seq']),
                dict(source, patch='99.99', path='patches/99.99/normal'), source):
        def broken(name, expected=None):
            return encode(bad) if name == 'latest.json' else b'broken'

        try:
            refresh(mirror, download=broken)
        except ValueError:
            require((mirror / 'latest.json').read_bytes() == pin, 'Failed update altered active data')
        else:
            raise AssertionError('Untrusted upstream accepted')
    if live:
        revisions = refresh_feeds(mirror)
        require(V2 in revisions and (mirror / V2).is_file(), 'Version 2 rehearsal did not advance')
        return old
    fetch = local
    require(refresh(mirror, download=fetch, check=True) is None
            and (mirror / 'latest.json').read_bytes() == pin, 'Read-only check changed data')
    revision = refresh(mirror, download=fetch)
    latest, tables, routes = read_seed(mirror)
    require(revision == latest['knowledge_base']['revision'] and latest['seq'] > old['seq'],
            'Seed did not advance')
    require(refresh(mirror, download=fetch) is None, 'Repeated update changed data')
    if latest['seq'] == source['seq']:
        require(all(load_source(data[k]) == v for k, v in tables.items()), 'Statistics changed')
    print(f"Isolated rehearsal #{old['seq']} -> #{latest['seq']}: past, conflicting, "
          f"cross-patch and damaged inputs rejected. Unchanged data skipped. Guides: {len(routes)}")
    return old


def exercise_player(cache, baseline, mirror, old, address=None):
    v2 = (mirror / V2).is_file()
    if v2:
        latest = load_source((mirror / V2).read_bytes())
        folder = mirror / 'releases' / latest['knowledge_base']['revision'] / latest['path']
        tables = {name: load_source((folder / name).read_bytes()) for name in client.NAMES}
    else:
        latest, tables, _ = read_seed(mirror)
    guide_count = (guides.descriptor(latest) or {}).get('count', 0)
    # Reproduce an older player installation inside this private temporary copy.
    wr = snapshot.read(baseline / 'winrate.json')
    wr['meta'].update(sourceSeq=old['seq'], snapshotAt=old['snapshot_at'], manifestSha256='0' * 64)
    client.atomic(baseline / 'winrate.json', wr)
    if address:
        # Exercise the *shipped default*, not a caller-supplied override that could hide a bad URL.
        os.environ.pop('LOL_STATISTICS_FEED', None)
        require(client.player_feed().rstrip('/') == address.rstrip('/'), 'Unexpected EXE feed URL')

    def run(busy=False, force=False):
        return client.run(cache=cache, baseline_dir=baseline, feed=None if address else str(mirror),
                          force=force, busy=lambda: busy)

    require(run(True)['state'] == 'deferred-game', 'Update was not deferred in-game')
    state = run()
    require(state['state'] == 'updated', str(state.get('error', 'No activation')))
    pin = (cache / 'active.json').read_bytes()
    _, paths, meta = snapshot.verified(load_source(pin), cache, baseline)
    data = snapshot.read(paths['winrate.json'])
    require(meta['sourceSeq'] == latest['seq'] and meta['snapshotAt'] == latest['snapshot_at']
            and meta['knowledgeBaseRevision'] == latest['knowledge_base']['revision'],
            'Player installed a different batch')
    require(len(data['heroes']) == len(tables['heroes.json'])
            and len(data['augments']) + meta.get('excludedAugments', 0) == len(tables['augments.json'])
            and (bool(meta.get('resourcesSha256')) if v2 else data['playbookEquipment']['heroes'])
            and sum(map(len, data.get('reviewedPlaybooks', {}).get('heroes', {}).values())) == guide_count,
            'Incomplete client update')
    require(run()['checkedAt'] == state['checkedAt'], 'Unnecessary poll before the next check')
    status = snapshot.read(cache / 'status.json')
    status['nextCheck'] = 0
    client.atomic(cache / 'status.json', status)
    require(run()['state'] == 'current', 'Scheduled recheck was not idempotent')
    if not address:
        (mirror / (V2 if v2 else 'latest.json')).write_bytes(b'{')
        require(run(force=True)['state'] == 'kept-previous' and (cache / 'active.json').read_bytes() == pin,
                'Broken publication damaged the installed data')
    print(f"Player activated {meta['patch']} #{meta['sourceSeq']} with {len(data['heroes'])} heroes, "
          f"{len(data['augments'])} augments and {guide_count} attached guides. Recheck: current.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--feed', type=Path, required=True)
    parser.add_argument('--live', action='store_true', help='Read the real upstream over HTTPS')
    parser.add_argument('--exe', type=Path, help='Also test the player updater using Release assets')
    parser.add_argument('--public-base', help='Additionally read the live public data branch')
    args = parser.parse_args()
    if not args.exe and not args.live and read_seed(args.feed)[0]['seq'] == 1:
        print("First publication validated. No prior sequence for an offline rehearsal.")
        return
    if args.public_base:
        require(args.exe and re.fullmatch(
            r'https://raw\.githubusercontent\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+/data/?',
            args.public_base), 'Expected Release EXE and a public data-branch base')
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        os.environ['LOL_PROBE'] = str(work / 'profile')
        mirror = work / 'isolated-feed'
        old = exercise_producer(args.feed, mirror, args.live)
        if args.exe:
            baseline = extract_client(args.exe, work)
            exercise_player(work / 'cache', baseline, mirror, old)
            if args.public_base:
                exercise_player(work / 'public-cache', baseline, args.feed, old, args.public_base)


if __name__ == '__main__':
    main()
