"""Only temporary snapshots are created or retired in these tests."""
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

if not any(Path(entry).name == 'vision' for entry in sys.path if entry):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import resource_update as ru


def write(path, doc):
    path.write_text(json.dumps(doc), encoding='utf8')


class SnapshotRetirement(unittest.TestCase):
    def setUp(self):
        self.cache = Path(self.enterContext(TemporaryDirectory())).resolve() / 'profile'
        self.versions = self.cache / 'versions'
        self.versions.mkdir(parents=True)
        self.active = self.make(5, 'active')
        self.previous = self.make(4, 'previous')
        self.staged = self.make(6, 'pending')
        self.expired = self.make(2)

    def make(self, seq, pointer=None, *, version='16.24', day=None):
        revision = hashlib.sha256(str(seq).encode()).hexdigest()
        folder = self.versions / revision
        folder.mkdir()
        stamp = f'2026-12-{day or seq:02d}T00:00:00+08:00'
        meta = {'patch': version, 'sourceSeq': seq, 'snapshotAt': stamp}
        source = {'patch': version, 'seq': seq, 'snapshot_at': stamp}
        for name in ('source-manifest.json', 'source-meta.json'):
            write(folder / name, source)
        icon = folder / 'assets/item/2.png'
        icon.parent.mkdir(parents=True)
        icon.write_bytes(b'icon data')
        data = dict(schema=1, patch=version, seq=seq, heroes={}, augments={},
                    items={'2': {'name': 'item'}},
                    icons={'item': {'2': hashlib.sha256(icon.read_bytes()).hexdigest()}})
        write(folder / 'winrate.json', dict(meta=dict(meta, resourcesSha256=ru.digest(data)), resources=data))
        write(folder / 'hero-overview.json', dict(meta=meta))
        files = {}
        for name in ('winrate.json', 'hero-overview.json'):
            raw = (folder / name).read_bytes()
            files[name] = dict(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        desc = dict(meta, format=2, files=files, revision=revision)
        write(folder / 'descriptor.json', desc)
        if pointer:
            write(self.cache / (pointer + '.json'), desc)
        return folder

    def test_old_only_even_if_pending_is_older(self):
        old_pending = self.make(1, 'pending')
        self.assertEqual(ru.prune_snapshots(self.cache), 1)
        self.assertFalse(self.expired.exists())
        for folder in (self.active, self.previous, self.staged, old_pending):
            self.assertTrue((folder / 'assets/item/2.png').is_file())
        self.assertEqual(ru.prune_snapshots(self.cache), 0)

    def test_sequence_can_restart_only_across_patches(self):
        older = self.make(99, version='16.23', day=1)
        future = self.make(1, version='17.1')
        new_batch = self.make(7, day=1)
        self.assertEqual(ru.prune_snapshots(self.cache), 2)
        self.assertFalse(older.exists())
        self.assertTrue(future.exists())
        self.assertTrue(new_batch.exists())

    def test_bad_pointer_or_changed_pointer_aborts(self):
        pending = self.cache / 'pending.json'
        for pointer in ({}, {'revision': '../bad'}, {'revision': self.expired.name}):
            write(pending, pointer)
            self.assertEqual(ru.prune_snapshots(self.cache), 0)
        pending.unlink()
        original = ru._expired_files

        def changed(folder, active):
            result = original(folder, active)
            pending.write_bytes((folder / 'descriptor.json').read_bytes())
            return result

        with patch.object(ru, '_expired_files', side_effect=changed):
            self.assertEqual(ru.prune_snapshots(self.cache), 0)
        self.assertTrue((self.expired / 'descriptor.json').exists())

    def test_unknown_contents_unmatched_descriptor_and_hardlink(self):
        for name in ('app.exe', 'personal.json', 'assets/item/123.png'):
            path = self.expired / name
            path.write_bytes(b'personal')
            self.assertEqual(ru.prune_snapshots(self.cache), 0)
            self.assertEqual(path.read_bytes(), b'personal')
            path.unlink()
        info = (self.expired / 'descriptor.json').lstat()
        for attrs, links in ((1024, 1), (0, 2)):
            fake = SimpleNamespace(st_mode=info.st_mode, st_file_attributes=attrs, st_nlink=links)
            with patch.object(Path, 'lstat', return_value=fake):
                with self.assertRaises(ValueError):
                    ru._ordinary(self.expired / 'descriptor.json')
        (self.expired / 'descriptor.json').write_bytes((self.previous / 'descriptor.json').read_bytes())
        self.assertEqual(ru.prune_snapshots(self.cache), 0)

    def test_no_reentry_or_failed_deletion_propagation(self):
        with ru._PRUNE_LOCK:
            self.assertEqual(ru.prune_snapshots(self.cache), 0)
        with patch.object(Path, 'unlink', side_effect=PermissionError()):
            self.assertEqual(ru.prune_snapshots(self.cache), 0)
        self.assertTrue(self.expired.is_dir())

    def test_links_are_never_traversed(self):
        saved = self.cache / 'elsewhere'
        self.expired.rename(saved)
        try:
            if sys.platform == 'win32':
                import _winapi
                _winapi.CreateJunction(str(saved), str(self.expired))
                self.addCleanup(self.expired.rmdir)
            else:
                self.expired.symlink_to(saved, target_is_directory=True)
        except OSError as error:
            self.skipTest(str(error))
        self.assertEqual(ru.prune_snapshots(self.cache), 0)
        self.assertTrue((saved / 'descriptor.json').exists())
