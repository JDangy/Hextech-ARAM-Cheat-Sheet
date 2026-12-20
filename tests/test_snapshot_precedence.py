"""Python and Node must agree on snapshot precedence after an upgrade."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
# Candidate release checks prepend its extracted mvp/vision directory.  Keep
# it first so this regression exercises the shipped modules rather than src.
if not any(Path(entry).name == 'vision' for entry in sys.path if entry):
    sys.path.insert(0, str(ROOT / 'src'))
import data_snapshot as snapshot


class SnapshotPrecedenceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.app = self.root / 'mvp'
        self.base = self.app / 'data'
        self.cache = self.root / 'profile' / 'data-updates-v2'
        self.base.mkdir(parents=True)
        self.cache.mkdir(parents=True)
        runtime_node = Path(snapshot.__file__).resolve().parent.parent / 'data-snapshot.js'
        node_source = runtime_node if runtime_node.is_file() else ROOT / 'mvp-src/data-snapshot.js'
        shutil.copy2(node_source, self.app / 'data-snapshot.js')
        # The candidate release-check deliberately restricts PATH to Windows
        # system folders; use the same Node executable shipped in the EXE.
        bundled_node = Path(snapshot.__file__).resolve().parents[2] / 'runtime/node/node.exe'
        self.node = str(bundled_node) if bundled_node.is_file() else (shutil.which('node') or 'node')
        self.write_pair(self.base, seq=24, checks=2, marker='embedded', kb='valid-24')

    @staticmethod
    def write_pair(folder, *, seq, checks, marker, kb):
        folder.mkdir(parents=True, exist_ok=True)
        stamp = '2026-12-01T18:00:00+08:00' if seq == 24 else '2026-12-02T18:00:00+08:00'
        meta = dict(patch='16.23', snapshotAt=stamp, sourceSeq=seq, knowledgeBaseRevision=kb,
                    marker=marker)
        if checks is not None:
            meta['dataChecks'] = checks
        winrate = dict(meta=meta, heroes={}, augments={}, ha={})
        overview = dict(meta=dict(meta), rows={})
        for name, obj in [('winrate.json', winrate), ('hero-overview.json', overview)]:
            (folder / name).write_text(json.dumps(obj), encoding='utf-8')
        return meta

    def write_pointer(self, name, *, seq, checks, marker, kb, digit):
        revision = digit * 64
        folder = self.cache / 'versions' / revision
        meta = self.write_pair(folder, seq=seq, checks=checks, marker=marker, kb=kb)
        files = {}
        for file in snapshot.FILES:
            raw = (folder / file).read_bytes()
            files[file] = dict(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        pointer = dict(format=1, revision=revision, patch=meta['patch'],
                       snapshotAt=meta['snapshotAt'], sourceSeq=meta['sourceSeq'], files=files)
        (self.cache / name).write_text(json.dumps(pointer), encoding='utf-8')
        return pointer

    def selected(self):
        # resolve() also caches its result for the next two seconds. Never
        # leave the following UI test pointing into this temporary profile.
        with (patch.object(snapshot, 'DATA', self.base), patch.object(snapshot, 'CACHE', self.cache),
              patch.object(snapshot, '_resolved', None), patch.object(snapshot, '_checked', 0),
              patch.object(snapshot, '_pointer_state', None)):
            py = snapshot.resolve(force=True)[3]
        env = dict(os.environ, LOL_PROBE=str(self.root / 'profile'))
        script = 'console.log(JSON.stringify(require(' + json.dumps(str(self.app/'data-snapshot.js')) + ').select().meta))'
        result = subprocess.run([self.node, '-e', script], env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        js = json.loads(result.stdout)
        return py, js

    def test_same_snapshot_lower_validation_and_wrong_provenance_use_embedded(self):
        pointer = self.write_pointer('active.json', seq=24, checks=1, marker='stale', kb='old-22', digit='a')
        with self.assertRaisesRegex(ValueError, 'older validation'):
            snapshot.verified(pointer, self.cache, self.base)
        for meta in self.selected():
            self.assertEqual((meta['marker'], meta['knowledgeBaseRevision'], meta['dataChecks']),
                             ('embedded', 'valid-24', 2))

    def test_missing_or_malformed_checks_are_not_same_batch_upgrades(self):
        for checks in (None, True, '2'):
            with self.subTest(checks=checks):
                self.write_pointer('active.json', seq=24, checks=checks, marker='stale', kb='old-22', digit='b')
                for meta in self.selected():
                    self.assertEqual(meta['marker'], 'embedded')

    def test_higher_sequence_verified_cache_is_not_rejected(self):
        self.write_pointer('active.json', seq=25, checks=2, marker='newer', kb='valid-25', digit='c')
        for meta in self.selected():
            self.assertEqual((meta['sourceSeq'], meta['marker']), (25, 'newer'))

    def test_stale_active_falls_back_to_valid_newer_previous(self):
        self.write_pointer('active.json', seq=24, checks=1, marker='stale', kb='old-22', digit='d')
        self.write_pointer('previous.json', seq=25, checks=2, marker='previous', kb='valid-25', digit='e')
        for meta in self.selected():
            self.assertEqual((meta['sourceSeq'], meta['marker']), (25, 'previous'))

    def test_equal_validation_remains_eligible(self):
        self.write_pointer('active.json', seq=24, checks=2, marker='equal', kb='valid-24', digit='f')
        for meta in self.selected():
            self.assertEqual(meta['marker'], 'equal')

    def test_guide_free_cache_cannot_hide_reviewed_guides_in_an_updated_exe(self):
        path = self.base / 'winrate.json'
        embedded = json.loads(path.read_bytes())
        embedded['meta']['reviewedPlaybooksSha256'] = 'a'*64
        path.write_text(json.dumps(embedded), encoding='utf-8')
        self.write_pointer('active.json', seq=24, checks=2, marker='old', kb='valid-24', digit='f')
        for meta in self.selected():
            self.assertEqual(meta['marker'], 'embedded')


if __name__ == '__main__':
    unittest.main()
