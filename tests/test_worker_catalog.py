"""Read-only local transport and one-shot catalog regression checks."""
import hashlib
import json
import ssl
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

import data_snapshot as snapshot
import game_states as states
import resource_update


class WorkerCatalog(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache, self.base = root / 'cache', root / 'base'
        self.base.mkdir()
        self.meta = dict(patch='16.24', snapshotAt='2026-12-23T11:00:00+08:00', sourceSeq=29)
        (self.base / 'winrate.json').write_text(json.dumps(dict(meta=self.meta)), encoding='utf-8')
        for key, value in zip(('DATA','CACHE','_resolved','_checked','_pointer_state'),
                              (self.base, self.cache, None, 0, None)):
            self.enterContext(patch.object(snapshot, key, value))
        self.addCleanup(snapshot._resources.cache_clear)

    def publish(self, digit, target='active.json', bad_overview=False):
        revision = digit * 64
        folder = self.cache / 'versions' / revision
        folder.mkdir(parents=True)
        heroes = {'9999': dict(name='hero'+digit, alias='Canon'+digit)}
        cards = {'900001': dict(name='card'+digit, tier='gold', enabled=True, internal='TEST1')}
        extra = dict(schema=1, patch='16.24', seq=29, heroes=heroes, augments=cards, items={}, icons={})
        rates = {'900001': dict(name='card'+digit, rarity='gold')}
        proof = snapshot.observed_card_identity(rates, resource_update.catalog(extra), extra)
        meta = dict(self.meta, dataChecks=5, builds=['16.24.1.2'], resourcesSha256=resource_update.digest(extra),
                    observedCardIdentitySha256=proof['sha256'])
        data = dict(meta=meta, heroes=heroes, augments=rates, resources=extra)
        overview = dict(meta=dict(self.meta, sourceSeq=30) if bad_overview else self.meta)
        files = {}
        for name, obj in [('winrate.json',data), ('hero-overview.json',overview)]:
            raw = json.dumps(obj).encode('utf-8')
            files[name] = dict(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
            (folder / name).write_bytes(raw)
        pointer = dict(self.meta, format=2, revision=revision, files=files)
        (self.cache / target).write_text(json.dumps(pointer), encoding='utf-8')
        return folder

    def test_first_read_reuses_verified_catalog_without_pinning_other_tables(self):
        folder = self.publish('a')
        with patch.object(snapshot, 'read', wraps=snapshot.read) as read, \
                patch.object(snapshot, '_resources', side_effect=AssertionError('full catalog retained')):
            rev, heroes = snapshot.worker_catalog('heroes', None)
            self.assertEqual(heroes['9999']['name'], 'heroa')
            self.assertEqual(snapshot.worker_catalog('heroes', rev), (rev, None))
            self.assertEqual(sum(call.args[0] == folder/'winrate.json' for call in read.call_args_list), 1)
        self.assertEqual(snapshot.resources()['heroes'], heroes)

    def test_resolved_revision_without_local_index_reads_once(self):
        self.publish('a')
        rev = snapshot.revision()
        with patch.object(snapshot, 'read', wraps=snapshot.read) as read:
            new, cards = snapshot.worker_catalog('augments', None)
            self.assertEqual(new, rev)
            self.assertEqual(cards['900001']['name'], 'carda')
            self.assertEqual(snapshot.worker_catalog('augments', new), (new, None))
            self.assertEqual(read.call_count, 1)

    def test_late_failure_cannot_expose_invalid_catalog(self):
        self.publish('a', bad_overview=True)
        self.publish('b', 'previous.json')
        rev, cards = snapshot.worker_catalog('augments', None)
        self.assertEqual((rev, cards['900001']['name']), ('b'*64, 'cardb'))

    def test_reload_and_embedded_fallback_restore_champion_names(self):
        self.publish('a')
        with patch.multiple(states, CHAMPS={}, ZH2ID={}, _champ_revision=None, _bundled_champs={}):
            states._refresh_champions()
            self.assertEqual(states.CHAMPS['Canona']['zh'], 'heroa')
            self.publish('b')
            snapshot._checked, snapshot._pointer_state = 0, None
            states._refresh_champions()
            self.assertEqual(states.ZH2ID, {'herob':dict(id=9999, zh='herob')})
            (self.cache/'active.json').unlink()
            snapshot._checked = 0
            states._refresh_champions()
            self.assertEqual((states.CHAMPS, states.ZH2ID), ({}, {}))


class LocalTransport(unittest.TestCase):
    def test_loopback_only_without_unused_system_roots(self):
        self.assertEqual(states._CTX.protocol, ssl.PROTOCOL_TLS_CLIENT)
        self.assertEqual(states._CTX.cert_store_stats()['x509'], 0)
        self.assertFalse(states._CTX.check_hostname)
        self.assertEqual(states._CTX.verify_mode, ssl.CERT_NONE)
        self.assertEqual(states._local(states.URL), states.URL)
        self.assertEqual(states._local('https://localhost/a'), 'https://localhost/a')
        for url in ('http://localhost/a', 'https://user@localhost/a', 'https://localhost.example/a'):
            with self.assertRaises(ValueError):
                states._local(url)
        redirects = [x for x in states._OPENER.handlers if isinstance(x, urllib.request.HTTPRedirectHandler)]
        self.assertEqual(len(redirects), 1)
        self.assertIsNone(redirects[0].redirect_request(None, None, 302, '', {}, 'https://example.com/'))
        self.assertFalse(any(isinstance(x, urllib.request.ProxyHandler) and x.proxies
                             for x in states._OPENER.handlers))
