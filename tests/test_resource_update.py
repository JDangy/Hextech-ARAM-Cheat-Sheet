"""Offline data branch tests. All downloads and activations use isolated directories."""
import base64
import hashlib
import io
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from PIL import Image

ROOT = Path(__file__).resolve().parent
if ROOT.name == 'tests':
    ROOT = ROOT.parent
if not any(Path(entry).name == 'vision' for entry in sys.path if entry):
    sys.path.insert(0, str(ROOT / 'src'))
import client_playbooks
import data_integrity
import data_snapshot as snapshot
import data_update as update
import resource_update as resources


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()


def record(raw):
    return dict(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())


def png():
    stream = io.BytesIO()
    Image.new('RGBA', (16, 16), '#ac5522').save(stream, 'PNG')
    return base64.b64encode(stream.getvalue()).decode('ascii')


def http_body(url, payload):
    response = io.BytesIO(payload)
    response.headers = {'Content-Length': str(len(payload))}
    response.geturl = lambda: url
    return response


class FeedTransport(unittest.TestCase):
    def test_no_retry_for_access_denied_rate_limited_or_not_found(self):
        for code in (401, 403, 404, 407, 429):
            with self.subTest(code=code), patch.object(
                    update.urllib.request, 'urlopen',
                    side_effect=HTTPError('test', code, 'error', {}, io.BytesIO())) as send:
                with self.assertRaises(OSError) as caught:
                    update._player_download(lambda: False)('latest-v2.json')
                if code == 404:
                    self.assertIsInstance(caught.exception, HTTPError)
                else:
                    self.assertEqual(str(caught.exception), f'network: HTTP {code}')
                self.assertEqual(send.call_count, 1)

    def test_timeout_on_both_hosts_and_deadline_stop_requests(self):
        for error in (URLError('TLS EOF'), TimeoutError('timed out')):
            with patch.object(update.urllib.request, 'urlopen', side_effect=error) as send:
                with self.assertRaises(OSError):
                    update._player_download(lambda: False)('latest-v2.json')
                self.assertEqual(send.call_count, 2)
        with patch.object(update.time, 'monotonic', side_effect=[0, 70, 76]), \
                patch.object(update.urllib.request, 'urlopen', side_effect=TimeoutError()) as send:
            with self.assertRaises(TimeoutError):
                update._player_download(lambda: False)('latest-v2.json')
            self.assertEqual(send.call_count, 1)
            self.assertEqual(send.call_args.kwargs['timeout'], 5)

    def test_final_slow_stream_cannot_commit_after_deadline(self):
        # The final API response begins on time but delivers a few bytes per
        # read. No single read takes as long as the socket's inactivity limit.
        class Trickle(io.BytesIO):
            headers = {}

            def read1(self, size):
                clock[0] += 10
                return self.read(1)
        clock = [0]
        raw = b'xxxxxxxxxx'
        response = Trickle(raw)
        response.geturl = lambda: update.PLAYER_API + 'resources.json?ref=data'
        with patch.object(update.time, 'monotonic', side_effect=lambda: clock[0]), \
                patch.object(update.urllib.request, 'urlopen', side_effect=[
                    TimeoutError('timed out'), response]) as send:
            with self.assertRaisesRegex(TimeoutError, 'network: timed out'):
                update._player_download(lambda: False)('resources.json', record(raw))
            self.assertEqual(send.call_count, 2)
            self.assertTrue(response.closed)
            self.assertEqual(clock[0], 80)

    def test_truncated_manifest_does_not_count_as_a_valid_download(self):
        # Simulate a syntactically complete prefix followed by a premature EOF.
        name = 'latest-v2.json'
        first = http_body(update.PLAYER_FEED + name, b'{}')
        first.headers['Content-Length'] = '500'
        second = http_body(update.PLAYER_API + name + '?ref=data', b'{"complete":1}')
        with patch.object(update.urllib.request, 'urlopen', side_effect=[first, second]) as send:
            self.assertEqual(update._player_download(lambda: False)(name), b'{"complete":1}')
            self.assertEqual(send.call_count, 2)
        oversized = http_body(update.PLAYER_FEED + name, b'{}')
        oversized.headers['Content-Length'] = str(update.MAX_FILE + 1)
        with patch.object(update.urllib.request, 'urlopen', return_value=oversized) as send:
            with self.assertRaisesRegex(ValueError, 'Invalid data file size'):
                update._player_download(lambda: False)(name)
            self.assertEqual(send.call_count, 1)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows updater uses msvcrt')
    def test_lock_contention_does_not_claim_success_or_overwrite_status(self):
        import msvcrt
        with TemporaryDirectory() as tmp:
            cache = Path(tmp)
            status = cache / 'status.json'
            previous = b'{"state":"updated"}'
            status.write_bytes(previous)
            lock = cache / 'update.lock'
            lock.write_bytes(b'0')
            with lock.open('r+b') as held, patch.object(sys, 'argv', ['data_update.py', '--cache', tmp]), \
                    patch.object(update, 'run') as run:
                msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
                try:
                    self.assertEqual(update.main(), 75)
                    self.assertEqual(update.main(), 75)
                finally:
                    msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, 1)
                run.assert_not_called()
            self.assertEqual(status.read_bytes(), previous)
            self.assertEqual(lock.read_bytes(), b'0')

    def test_reject_untrusted_redirects_hash_mismatch_and_invalid_paths(self):
        path = 'releases/abc/resources.json'
        for url, raw in ((update.PLAYER_FEED + path, b'bad'),
                         ('https://example.invalid/' + path, b'good'),
                         (update.PLAYER_FEED + 'latest.json', b'good')):
            with patch.object(update.urllib.request, 'urlopen', return_value=http_body(url, raw)) as send:
                with self.assertRaises(ValueError):
                    update._player_download(lambda: False)(path, record(b'good'))
                self.assertEqual(send.call_count, 1)
        with patch.object(update.urllib.request, 'urlopen') as send:
            for bad in ('../bad', 'bad?ref=main', '/bad', '//bad'):
                with self.assertRaises(ValueError):
                    update._player_download(lambda: False)(bad)
            send.assert_not_called()

    def test_big_file_uses_official_raw_bytes_and_pinned_digest(self):
        raw = b'x' * 1_500_000
        name = 'releases/abc/resources.json'
        url = update.PLAYER_API + name + '?ref=data'
        for payload in (raw, b'corrupt'):
            with patch.object(update.urllib.request, 'urlopen', side_effect=[
                    HTTPError('raw', 503, 'error', {}, io.BytesIO()), http_body(url, payload)]) as send:
                download = update._player_download(lambda: False)
                if payload == raw:
                    self.assertEqual(download(name, record(raw)), raw)
                else:
                    with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                        download(name, record(raw))
                self.assertEqual(send.call_count, 2)
                req = send.call_args.args[0]
                self.assertEqual(req.full_url, url)
                self.assertEqual(req.get_header('Accept'), 'application/vnd.github.raw+json')


class ResourceValidation(unittest.TestCase):
    def test_only_404_and_missing_local_v2_allow_legacy_manifest(self):
        for error in (FileNotFoundError(), HTTPError('url', 404, 'not found', {}, io.BytesIO())):
            calls = []

            def download(name):
                calls.append(name)
                if name == 'latest-v2.json':
                    raise error
                return b'{"legacy":true}'

            self.assertEqual(update.player_manifest(download), {'legacy': True})
            self.assertEqual(calls, ['latest-v2.json', 'latest.json'])
        for error in (TimeoutError(), HTTPError('url', 500, 'failed', {}, None)):
            if isinstance(error, HTTPError):
                self.addCleanup(error.close)
            with self.assertRaises(type(error)):
                update.player_manifest(lambda name: (_ for _ in ()).throw(error))
        with self.assertRaises(ValueError):
            update.player_manifest(lambda name: b'{}')

    def test_no_untrusted_paths_executable_content_or_oversized_payloads(self):
        for payload in (
            dict(icons={'../x': {}}), dict(items={'../7': {'name': 'x'}}),
            dict(heroes={'1': dict(name='x', alias='../../hero')}),
            dict(icons={'champ': {'1': base64.b64encode(b'not a png').decode()}}),
            dict(icons={'champ': {'1': png() + '!!!'}}), dict(script='unexpected'),
            dict(seq=3), dict(patch='16.23'),
        ):
            obj = dict(schema=1, seq=2, patch='16.24', icons={}, items={}, heroes={'1': {'name':'x'}}, augments={})
            obj.update(payload)
            raw = encoded(obj)
            info = dict(file='resources.json', **record(raw))
            latest = dict(seq=2, patch='16.24', knowledge_base=dict(resources=info))
            with self.subTest(fields=payload.keys()), self.assertRaises(ValueError):
                resources.decode(latest, raw)
        for wrong in (dict(size=resources.MAX_BYTES+1), dict(file='../resources.json')):
            info.update(wrong)
            with self.assertRaises(ValueError):
                resources.descriptor(latest)
        for doc in (b'{"a":1,"a":2}', b'{"a":NaN}'):
            with self.assertRaises(ValueError):
                data_integrity.load_source(doc)


class ResourceReplay(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.base = Path(folder) / 'bundle/mvp/data'
        self.cache = Path(folder) / 'profile/data-updates-v2'
        self.feed = Path(folder) / 'feed'
        self.options = dict(cache=self.cache, baseline_dir=self.base, busy=lambda: False,
                            feed=str(self.feed), force=True)
        for attr, value in (('CACHE', self.cache), ('DATA', self.base),
                            ('_resolved', None), ('_checked', 0), ('_pointer_state', None)):
            self.enterContext(patch.object(snapshot, attr, value))
        self.addCleanup(snapshot._resources.cache_clear)
        for name in snapshot.FILES:
            update.atomic(self.base / name, {'meta': dict(patch='16.23', sourceSeq=20,
                          snapshotAt='2026-11-20T08:00:00+08:00'), 'rows': {}})
        # No source-specific files are needed for the synthetic compatibility tests.
        self.latest = dict(patch='16.25', seq=29, schema_version=1, mode='normal',
                           path='patches/16.25/normal', snapshot_at='2026-12-18T01:00:00+08:00',
                           window=dict(start='2026-12-16T01:00:00+08:00',
                                       end_exclusive='2026-12-18T01:00:00+08:00'))
        count = 100000
        counts = dict(valid=count, excluded=0, collected=count, validity_rule=data_integrity.VALID_MATCH)
        self.latest.update(matches=count, matches_detail=counts)
        components = dict(heroes='same-window', augments='same-window',
                          equipment_holdings=dict(updated_this_release=True, patch=self.latest['patch'],
                          end_exclusive=self.latest['snapshot_at'], builds=['16.25.1.2'],
                          files=list(update.playbook_equipment.TABLES)))
        meta = dict(self.latest, matches=counts, components=components, builds=['16.25.1.2'],
                    regions_combined=True, regions=['CN'], augment_exposure=data_integrity.HELD,
                    low_sample_threshold=3000, heroes=100, hero_participations=count*10,
                    license='test', rarity_check=dict(checked_ids=50, mismatches=0))
        champions = {str(i): dict(name='hero'+str(i), games=10000, wins=5000, win_rate=.5)
                     for i in [*range(1, 100), 9999]}
        augments = {str(i): dict(name='card'+str(i), rarity='gold') for i in range(900001, 900051)}
        pairs = {k: {a: dict(games=400, wins=200, win_rate=.5, low_sample=True) for a in augments}
                 for k in champions}
        pairs['9999']['900001'] = dict(games=5000, wins=3400, win_rate=.68, low_sample=False)
        self.raw = dict(zip(update.NAMES, (meta, champions, augments, pairs)))
        self.raw['hero_item_recommendations.json'] = {
            '9999': {'800001': dict(games=4000, wins=2300, win_rate=.575, low_sample=False)}}
        self.raw['item_metadata.json'] = {'800001': dict(name='new item', category='complete_equipment')}
        self.obj = dict(schema=1, patch=self.latest['patch'], seq=self.latest['seq'],
                        heroes={k: dict(name=h['name'], alias='H'+k, roles=['mage']) for k,h in champions.items()},
                        augments={k: dict(name=a['name'], tier=a['rarity'], enabled=True, internal='ARAM_'+k)
                                  for k,a in augments.items()},
                        items={'800001': dict(name='new item')},
                        icons={'aug': {'900001': png()}, 'champ': {'9999': png()}})

    def publish(self):
        data = encoded(self.obj)
        info = dict(file=resources.FILE, **record(data))
        self.latest['knowledge_base'] = dict(revision=info['sha256'], resources=info)
        folder = self.feed / 'releases' / info['sha256']
        tables = folder / self.latest['path']
        tables.mkdir(parents=True, exist_ok=True)
        self.latest['files'] = {}
        for name, obj in self.raw.items():
            raw = encoded(obj)
            self.latest['files'][name] = record(raw)
            (tables / name).write_bytes(raw)
        (folder / 'resources.json').write_bytes(data)
        update.atomic(folder / 'manifest.json', self.latest)
        update.atomic(self.feed / 'latest-v2.json', self.latest)
        return folder

    def check(self, state='updated', **changes):
        result = update.run(**dict(self.options, **changes))
        self.assertEqual(result['state'], state, result.get('error'))
        return result

    def current(self):
        _, rev, paths, _ = snapshot.resolve(force=True)
        self.assertFalse(rev.startswith('embedded'))
        return tuple(snapshot.read(paths[name]) for name in snapshot.FILES)

    def history(self):
        return snapshot.read(self.cache / 'history.json')['rows']

    def test_public_raw_outage_uses_api_for_whole_release_without_retry_storm(self):
        self.publish()
        seen = []

        def respond(req, timeout):
            seen.append(req.full_url)
            if req.full_url.startswith(update.PLAYER_FEED):
                raise URLError('TLS EOF')
            self.assertTrue(req.full_url.startswith(update.PLAYER_API))
            self.assertTrue(req.full_url.endswith('?ref=data'))
            name = req.full_url[len(update.PLAYER_API):-len('?ref=data')]
            return http_body(req.full_url, (self.feed / name).read_bytes())

        with patch.object(update.urllib.request, 'urlopen', side_effect=respond):
            self.check(feed=update.PLAYER_FEED)
            self.assertEqual(len(seen), 10)  # 1 failed raw + 9 API requests
            self.assertEqual(sum(url.startswith(update.PLAYER_FEED) for url in seen), 1)
            self.assertEqual(self.current()[0]['meta']['sourceSeq'], 29)
            seen.clear()
            self.check('current', feed=update.PLAYER_FEED)
            self.assertEqual(len(seen), 2)
            seen.clear()
            self.check('current', force=False, feed=update.PLAYER_FEED)
            self.assertFalse(seen)
        before = (self.cache/'active.json').read_bytes()
        with patch.object(update.urllib.request, 'urlopen', side_effect=URLError('TLS EOF')) as send:
            self.check('kept-previous', feed=update.PLAYER_FEED)
            self.assertEqual(send.call_count, 2)
            self.assertEqual(self.history()[0]['reason'], '安全连接失败')
        self.assertEqual(before, (self.cache/'active.json').read_bytes())

    def test_api_limits_preserve_data_and_report_reason_without_private_info(self):
        self.publish()
        self.check()
        before = (self.cache/'active.json').read_bytes()
        for code in (403, 429):
            with patch.object(update.urllib.request, 'urlopen', side_effect=[
                    URLError('private'), HTTPError('private', code, 'private', {}, io.BytesIO())]) as send:
                result = self.check('kept-previous', feed=update.PLAYER_FEED)
                self.assertEqual(result['error'], f'network: HTTP {code}')
                self.assertEqual(self.history()[0]['reason'], '请求受限')
                self.assertEqual(send.call_count, 2)
                self.check('kept-previous', feed=update.PLAYER_FEED, force=False)
                self.assertEqual(send.call_count, 2)
                self.assertEqual(before, (self.cache/'active.json').read_bytes())

    def test_limited_api_waits_for_reset_but_raw_can_recover_right_away(self):
        self.publish()
        self.check()
        now = int(update.time.time())
        limits = {'X-RateLimit-Remaining':'0', 'X-RateLimit-Reset':str(now + 1800)}
        with patch.object(update.urllib.request, 'urlopen', side_effect=[
                URLError('raw'), HTTPError('api', 403, 'limited', limits, io.BytesIO())]) as send:
            result = self.check('kept-previous', feed=update.PLAYER_FEED)
            self.assertEqual(send.call_count, 2)
            self.assertEqual(result['apiRetryAt'], now + 1801)
        with patch.object(update.urllib.request, 'urlopen', side_effect=URLError('raw')) as send:
            self.check('kept-previous', feed=update.PLAYER_FEED)
            self.assertEqual(send.call_count, 1)
            self.assertEqual(self.history()[0]['reason'], '请求受限')
        def raw(req, timeout):
            self.assertTrue(req.full_url.startswith(update.PLAYER_FEED))
            name = req.full_url[len(update.PLAYER_FEED):]
            return http_body(req.full_url, (self.feed / name).read_bytes())
        with patch.object(update.urllib.request, 'urlopen', side_effect=raw):
            self.check('current', feed=update.PLAYER_FEED)
        # A corrupt date or an expired cooldown must not block future requests.
        for stamp in (now - 1, now + 90000, 'invalid'):
            with patch.object(update, 'fetch_bytes', side_effect=[URLError('raw'), b'ok']) as send:
                self.assertEqual(update._player_download(lambda:False, {'apiRetryAt': stamp})('latest-v2.json'), b'ok')
                self.assertEqual(send.call_count, 2)

    def test_no_extra_requests_when_game_starts_or_feed_is_custom(self):
        def game_started(*args, **kwargs):
            self.busy = True
            raise URLError('connection lost')
        self.busy = False
        with patch.object(update.urllib.request, 'urlopen', side_effect=game_started) as send:
            self.check('deferred-game', feed=update.PLAYER_FEED, busy=lambda: self.busy)
            self.assertEqual(send.call_count, 1)
            send.reset_mock()
            self.check('kept-previous', feed='https://example.invalid/custom/')
            self.assertEqual(send.call_count, 1)
            self.assertTrue(send.call_args.args[0].full_url.startswith('https://example.invalid/custom/'))

    def test_malformed_schedule_and_clock_rollback_recover(self):
        self.publish()
        self.check()
        for bad in (b'[]', b'null', b'{"state":"current","nextCheck":"never"}',
                    b'{"state":"current","nextCheck":1e999}',
                    b'{"state":"updated","nextCheck":4000000000}'):
            (self.cache / 'status.json').write_bytes(bad)
            with self.subTest(bad=bad):
                result = self.check('current', force=False)
                self.assertEqual(result['sourceSeq'], 29)

    def test_missing_or_corrupt_pending_pointer_recovers_without_waiting_an_hour(self):
        self.publish()
        self.check('pending-idle', prepare_only=True)
        pending = self.cache / 'pending.json'
        pending.unlink()
        self.check(force=False)
        self.obj['augments']['900001']['description'] = 'replacement'
        self.publish()
        self.check('pending-idle', prepare_only=True)
        pending.write_text('[]', encoding='utf-8')
        self.check(force=False)
        self.assertFalse(pending.exists())
        self.assertEqual(self.current()[0]['resources']['augments']['900001']['description'], 'replacement')

    def test_failed_recovery_preserves_normal_history_and_active_and_fallback_versions(self):
        self.publish()
        self.check()
        self.obj['augments']['900001']['description'] = 'newer art'
        self.publish()
        self.check()
        original = self.history()
        files = [self.cache / 'active.json', self.cache / 'previous.json']
        files.extend(p for p in (self.cache / 'versions').rglob('*') if p.is_file())
        contents = {p: p.read_bytes() for p in files}
        update.atomic(self.cache / 'pending.json', [])
        with patch.object(update.urllib.request, 'urlopen', side_effect=URLError('TLS EOF')), \
                patch.object(resources, 'prune_snapshots') as prune:
            self.check('kept-previous', feed=update.PLAYER_FEED, force=False)
            prune.assert_not_called()
        self.assertEqual(self.history()[1:], original)
        self.assertEqual({p: p.read_bytes() for p in files}, contents)
        self.assertEqual(self.current()[0]['resources']['augments']['900001']['description'], 'newer art')

    def test_history_actual_checks_only_and_legacy_import(self):
        self.publish()
        first = self.check()
        (self.cache / 'history.json').unlink()
        self.check('updated', force=False)
        self.assertEqual(self.history(), [dict(at=first['checkedAt'], state='updated',
                                             patch='16.25', seq=29, reason='', change='snapshot')])
        self.check('current')
        self.check('current', force=False)
        self.check('current', force=False)
        self.assertEqual([r['state'] for r in self.history()], ['current', 'updated'])
        self.check('deferred-game', busy=lambda: True)
        self.check('deferred-game', busy=lambda: True)
        self.assertEqual([r['state'] for r in self.history()], ['deferred-game', 'current', 'updated'])

    def test_stats_vs_package_history(self):
        # Source digests, not batch labels alone, distinguish corrected statistics.
        data = dict(patch='16.24', snapshotAt='2026-12-23T11:00:00+08:00',sourceSeq=29,
                    sourceFiles={name:dict(sha256='a'*64) for name in update.NAMES})
        self.assertEqual(update._change_kind(data, dict(data,knowledgeBaseRevision='b'*64)), 'metadata')
        changed = dict(data,sourceFiles=dict(data['sourceFiles']))
        changed['sourceFiles']['heroes.json']=dict(sha256='b'*64)
        self.assertEqual(update._change_kind(data,changed),'revision')
        self.assertEqual(update._change_kind(data,dict(data,sourceFiles={})), 'package')
        legacy = dict(state='updated', at='2026-12-23T03:00:00+00:00', patch=data['patch'], seq=29, reason='')
        self.assertEqual(legacy,update._history_row(legacy,stored=True))
        for kind in ('metadata','revision','snapshot','package'):
            record = dict(legacy,change=kind)
            self.assertEqual(record,update._history_row(record,stored=True))
        self.assertNotIn('change',update._history_row(dict(legacy,change='junk'),stored=True))
        self.assertNotIn('change',update._history_row(dict(legacy,state='current',change='metadata'),stored=True))

    def test_history_failure_privacy_and_corruption(self):
        self.cache.mkdir(parents=True)
        (self.cache / 'history.json').write_bytes(b'{bad data')
        private = 'https://example.invalid/private?id=123 C:/Private/file'
        with patch.object(update, 'fetch_bytes', side_effect=TimeoutError('timed out ' + private)):
            self.check('kept-previous')
        row, = self.history()
        self.assertEqual((row['state'], row['reason']), ('error', '检查超时'))
        update.atomic(self.cache / 'history.json', {'rows': [dict(row, reason=private, raw=private), None]})
        self.publish()
        self.check()
        self.assertNotIn('private', json.dumps(self.history()).lower())
        self.assertEqual(self.history()[0]['state'], 'updated')

    def test_history_limit_and_write_failure_do_not_block_checks(self):
        self.cache.mkdir(parents=True)
        for n in range(53):
            event = dict(state='current', checkedAt=f'2026-12-21T12:00:{n:02d}+00:00',
                         installed=dict(patch='16.25', sourceSeq=n+1))
            update._write_history(self.cache, event, True)
        self.assertEqual([row['seq'] for row in self.history()], list(range(53, 3, -1)))
        self.publish()
        with patch.object(update, '_write_history', side_effect=PermissionError()):
            self.check()
            self.check('current')

    def test_new_hero_rune_item_unobserved_ambiguous_and_missing_art(self):
        self.obj['augments']['900002'].pop('internal')
        self.obj['augments']['900003']['enabled'] = False
        del self.obj['augments']['900004']
        self.obj['augments']['900051'] = dict(name='future', internal='FUTURE', enabled=True, tier='gold')
        self.publish()
        self.check()
        self.check('current')
        wr, overview = self.current()
        self.assertEqual(overview['rows']['9999']['classes'][0]['role'], 'mage')
        self.assertIn('900051', snapshot.resources()['augments'])
        self.assertNotIn('900051', wr['augments'])
        self.assertEqual(wr['meta']['excludedAugments'], 3)
        for key in ('900002', '900003', '900004'):
            self.assertNotIn(key, wr['augments'])
            self.assertNotIn(key, wr['ha']['9999'])
        self.assertEqual(snapshot.asset_path('champ', 9999).read_bytes(), base64.b64decode(png()))
        self.assertFalse(snapshot.asset_path('item', 800001).exists())
        route = client_playbooks._stats_route(9999, {'id': 'test'}, wr)
        self.assertEqual((route['runes'][0]['id'], route['items'][0]['id']), (900001, 800001))

    def test_replacement_with_old_name_and_art_does_not_resurrect_recommendations(self):
        # A verified replacement, even with the same patch and cutoff, supersedes
        # the old IDs. An outage or missing half of an item pair must not do so.
        self.publish()
        self.check()
        before = (self.cache/'active.json').read_bytes()
        gear = self.raw.pop('item_metadata.json')
        self.obj['items'].clear()
        self.publish()
        self.check('kept-previous')
        self.assertEqual((self.cache/'active.json').read_bytes(), before)
        self.raw['item_metadata.json'] = gear
        self.obj['augments'].pop('900001')
        self.obj['icons']['aug'].clear()
        self.raw['hero_augments.json']['9999']['900002'] = dict(
            games=5000, wins=3000, win_rate=.6, low_sample=False)
        self.publish()
        self.check()
        wr, _ = self.current()
        self.assertNotIn('900001', wr['augments'])
        self.assertNotIn('900001', wr['ha']['9999'])
        template = dict(id='t', items=[dict(id=800001, name='old')],
                        source=dict(patch='16.25', seq=29, buildEvidence=dict(snapshot='16.25/29')))
        recommended = client_playbooks._stats_route(9999, template, wr)
        self.assertEqual([x['id'] for x in recommended['runes']], [900002])
        self.assertEqual(recommended['items'], [])
        self.assertEqual((self.cache/'previous.json').read_bytes(), before)
        self.obj['items'] = {'800001': dict(name='new item')}
        self.obj['augments']['900001'] = dict(
            name='card900001', tier='gold', enabled=True, internal='ARAM_900001')
        self.publish()
        self.check()
        wr, _ = self.current()
        recovered = client_playbooks._stats_route(9999, template, wr)
        self.assertEqual(recovered['runes'][0]['id'], 900001)
        self.assertEqual(recovered['items'][0]['id'], 800001)

    def test_patch_reset_requires_strictly_newer_patch_and_cutoff(self):
        self.obj['seq'] = self.latest['seq'] = self.raw['meta.json']['seq'] = 1
        self.publish()
        self.check()
        self.assertEqual(self.current()[0]['meta']['sourceSeq'], 1)
        self.check('current')
        current = dict(patch='16.25', sourceSeq=58, snapshotAt=self.latest['snapshot_at'])
        after = '2026-12-19T00:00:00+08:00'
        self.assertTrue(snapshot.older_snapshot('16.24', after, 59, current))
        self.assertTrue(snapshot.older_snapshot('16.25', after, 2, current))
        self.assertTrue(snapshot.older_snapshot('16.26', current['snapshotAt'], 2, current))
        self.assertFalse(snapshot.older_snapshot('17.1', after, 1, current))

    def test_housekeeping_only_after_idle_success(self):
        self.publish()
        with patch.object(resources, 'prune_snapshots', create=True) as prune:
            self.check('deferred-game', busy=lambda: True)
            prune.assert_not_called()
            self.check()
            prune.assert_called_once_with(self.cache)
            prune.side_effect = OSError('locked')
            self.check('current')
            self.assertEqual(prune.call_count, 2)
            (self.feed/'latest-v2.json').write_bytes(b'{}')
            self.check('kept-previous')
            self.assertEqual(prune.call_count, 2)

    def test_deferred_atomic_activation(self):
        self.publish()
        self.check('deferred-game', busy=lambda: True)
        self.assertFalse((self.cache/'active.json').exists())
        staged = self.check('pending-idle', prepare_only=True)
        self.assertFalse((self.cache/'active.json').exists())
        applied = self.check(force=False)
        self.current()
        self.assertEqual([v['state'] for v in self.history()[:2]], ['updated', 'pending-idle'])
        self.assertEqual(applied['checkedAt'], staged['checkedAt'])
        self.assertGreater(self.history()[0]['at'], self.history()[1]['at'])
        self.assertEqual(snapshot.read(self.cache/'active.json')['format'], 2)
        self.assertFalse((self.cache/'pending.json').exists())

    def test_legacy_cache_same_batch_upgrade_without_deleting_previous(self):
        release = self.publish()
        # First install a v1 publication with the same observations, using local
        # recognition metadata as required by legacy clients.
        (self.feed / 'latest-v2.json').rename(self.feed / 'saved-v2.json')
        legacy = dict(self.latest, knowledge_base=dict(revision='b'*64))
        shutil.copytree(release / self.latest['path'], self.feed / 'releases' / ('b'*64) / self.latest['path'])
        update.atomic(self.feed / 'latest.json', legacy)
        update.atomic(self.base / 'augment-names.json', resources.catalog(self.obj))
        art = self.base.parent.parent / 'dist/assets/aug'
        art.mkdir(parents=True)
        icon = base64.b64decode(png())
        reference = {}
        for key, entry in self.obj['augments'].items():
            (art / (key + '.png')).write_bytes(icon)
            reference[key] = dict(entry, packagedIconSha256=hashlib.sha256(icon).hexdigest())
        update.atomic(self.base / 'game-reference.json', {'augments': reference})
        update.atomic(self.base / 'hero-overview.json', {'meta': {}, 'rows': self.obj['heroes']})
        self.check()
        legacy_pointer = snapshot.read(self.cache / 'active.json')
        self.assertEqual(legacy_pointer['format'], 1)
        self.assertNotIn('resources', self.current()[0])
        (self.feed / 'saved-v2.json').rename(self.feed / 'latest-v2.json')
        # First launch of the v2 client must refresh even if the v1 check was recent.
        update.atomic(self.cache / 'status.json', dict(channel='github-v1', nextCheck=4_000_000_000))
        with patch.object(update, 'PLAYER_FEED', str(self.feed)):
            self.check(force=False)
        self.assertEqual(snapshot.read(self.cache / 'active.json')['format'], 2)
        self.assertEqual(snapshot.read(self.cache / 'previous.json'), legacy_pointer)
        self.assertIn('resources', self.current()[0])
        self.check('current')

    def test_corrupt_icon_falls_back_as_a_unit_and_then_embedded(self):
        self.publish()
        self.check()
        self.obj['augments']['900001']['description'] = 'revision two'
        self.publish()
        self.check()
        self.assertEqual(self.current()[0]['resources']['augments']['900001']['description'], 'revision two')
        snapshot.asset_path('aug', 900001).write_bytes(b'corrupt')
        self.assertNotIn('description', self.current()[0]['resources']['augments']['900001'])
        snapshot.asset_path('champ', 9999).write_bytes(b'corrupt')
        self.assertEqual(snapshot.resolve(force=True)[0], 'embedded')
        self.assertEqual(snapshot.resources(), {})
        self.check()
        self.assertEqual(self.current()[0]['resources']['augments']['900001']['description'], 'revision two')

    def test_corrupt_publication_no_fallback_or_partial_activation(self):
        self.publish()
        self.check()
        before = (self.cache / 'active.json').read_bytes()
        self.obj['augments']['900001']['description'] = 'revision two'
        for name in ('manifest.json', 'resources.json', self.latest['path']+'/heroes.json',
                     self.latest['path']+'/item_metadata.json'):
            folder = self.publish()
            (folder / name).write_bytes(b'{}')
            self.check('kept-previous')
            self.assertEqual((self.cache / 'active.json').read_bytes(), before)

    def test_optional_gear_and_guides_can_be_absent(self):
        for name in update.playbook_equipment.TABLES:
            del self.raw[name]
        self.obj['items'].clear()
        self.publish()
        self.check()
        wr, _ = self.current()
        self.assertNotIn('playbookEquipment', wr)
        self.assertNotIn('reviewedPlaybooks', wr)

    def test_real_seq26_cross_patch_does_not_reuse_seq25_equipment(self):
        source = ROOT / 'verification/20261211-seq26-upstream'
        reference = Path(snapshot.__file__).parent.parent / 'data/game-reference.json'
        if not reference.is_file() or snapshot.read(reference)['patch'] != '16.24':
            reference = ROOT / 'standalone-build/payload/mvp/data/game-reference.json'
        if not (source/'upstream-latest.json').is_file() or not reference.is_file():
            self.skipTest('Private frozen #26 source and matching game catalog unavailable')
        self.latest = snapshot.read(source/'upstream-latest.json')
        self.raw = {name: snapshot.read(source/'source'/name) for name in (*update.NAMES, *update.playbook_equipment.TABLES)}
        game = snapshot.read(reference)
        self.obj = dict(schema=1, patch=self.latest['patch'], seq=self.latest['seq'], icons={}, items={},
                        heroes={k: dict(name=v['name']) for k,v in self.raw['heroes.json'].items()},
                        augments={k: dict(name=v['name'], tier=v['rarity'], enabled=True,
                                         internal=game['augments'][k]['internal'])
                                  for k,v in self.raw['augments.json'].items()})
        self.publish()
        self.check()
        wr, overview = self.current()
        self.assertEqual((wr['meta']['sourceSeq'], len(overview['rows']), len(wr['augments']),
                          sum(map(len, wr['ha'].values()))), (26, 173, 238, 24052))
        self.assertNotIn('playbookEquipment', wr)


if __name__ == '__main__':
    unittest.main()
