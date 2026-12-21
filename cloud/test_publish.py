"""Offline two-channel regressions against an unmodified checked-out data branch."""
import argparse
import io
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timezone

from PIL import Image

from exercise import exercise_player, fixture
from refresh import TABLES, digest, encode, load_source, read_seed
import catalog
import publish


class Rehearsal(unittest.TestCase):
    seed = Path(__file__).resolve().parents[1] / 'feed'

    def setUp(self):
        if not (self.seed / 'latest.json').is_file():
            self.skipTest('Run with --feed pointing to a data branch checkout')
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.feed = Path(folder.name)
        self.source, raw, self.old = fixture(self.seed, self.feed)
        self.original = (self.feed / 'latest.json').read_bytes()
        self.tables = {name: load_source(content) for name, content in raw.items()}
        self.raw = raw
        m, seed, self.routes = read_seed(self.seed)
        self.legacy = m
        self.observed = self.tables['augments.json']
        self.kiwi, self.zh = {}, {}
        self.hero_rows = [dict(id=int(k), description=v['name'], alias='Champ' + k, roles=['mage'])
                          for k, v in seed['heroes.json'].items()]
        self.item_rows = [dict(id=int(k), name=v['name']) for k, v in seed['item_metadata.json'].items()]
        self.images = {}
        self.fetched = []
        for key, internal, tier in m['knowledge_base']['observedCardIdentity']['cards']:
            self.card(key, self.observed[key]['name'], internal, tier)
        self.first, self.second, self.third, self.fourth = list(self.observed)[:4]

    def card(self, key, name, internal, tier, enabled=True):
        self.kiwi[key] = dict(AugmentPlatformId=int(key), AugmentNameId=internal,
                              NameTra='Label' + key, rarity=catalog.TIERS.index(tier), Enabled=enabled)
        self.zh['label' + key] = name

    def sync(self):
        for name in self.raw:
            content = self.raw[name] = encode(self.tables[name])
            self.source['files'][name].update(size=len(content), sha256=digest(content))

    def game(self, patch, path):
        self.assertEqual(patch, self.source['patch'])
        self.fetched.append(path)
        if path == catalog.SOURCES['kiwi']:
            return encode(self.kiwi)
        if path == catalog.SOURCES['heroes']:
            return encode(self.hero_rows)
        if path == catalog.SOURCES['zh']:
            return encode({'entries': self.zh})
        if path == catalog.SOURCES['items']:
            return encode(self.item_rows)
        if path in self.images:
            return self.images[path]
        raise FileNotFoundError(path)

    def download(self, path, spec=None):
        if path == 'latest.json':
            return encode(self.source)
        return self.raw[path.rsplit('/', 1)[1]]

    def run_check(self, **kwargs):
        return publish.refresh_feeds(self.feed, download=self.download, game=self.game, **kwargs)

    def active(self):
        return publish.previous_resources(self.feed, *read_seed(self.feed)[:2])

    def test_two_pointers_are_independent_and_retries_are_idempotent(self):
        # #26 and #28 represented the same start as .401000 and .401 respectively.
        start = datetime.fromisoformat(self.source['window']['start'])
        stamp = start.astimezone(timezone.utc).isoformat(timespec='microseconds')
        self.source['window']['start'] = self.tables['meta.json']['window']['start'] = stamp
        self.sync()
        self.assertFalse(self.run_check(check=True))
        self.assertFalse((self.feed / publish.V2).exists())
        self.assertEqual((self.feed / 'latest.json').read_bytes(), self.original)
        self.assertEqual(set(self.run_check()), {'latest.json', publish.V2})
        current, catalog_data = self.active()
        self.assertEqual(current['seq'], self.source['seq'])
        self.assertEqual(len(catalog_data['heroes']), len(self.hero_rows))
        if self.legacy['knowledge_base']['reviewed_playbooks']['library_sha256'] in publish.RETIRED_GUIDES:
            self.assertNotIn('reviewed_playbooks', current['knowledge_base'])
        self.assertFalse(self.run_check())

    def test_patch_card_pool_champions_and_equipment(self):
        meta = self.tables['meta.json']
        major, minor = map(int, self.source['patch'].split('.'))
        patch = f'{major}.{minor+1}'
        self.source.update(patch=patch, path=f'patches/{patch}/normal')
        meta.update(patch=patch, builds=[patch + '.1.1'])
        meta['components']['equipment_holdings'].update(patch=patch, builds=meta['builds'])
        # Rename IDs in the fixture only. Preserve all real wins, losses and game counts.
        new = '999997'
        self.observed[new] = dict(self.observed.pop(self.first), name='新增符文')
        self.card(new, '新增符文', 'NewAugment', self.observed[new]['rarity'])
        for group in self.tables['hero_augments.json'].values():
            if self.first in group:
                group[new] = group.pop(self.first)
        self.assertIn(self.first, self.kiwi)  # definition still present, but no current observations
        tier = 'gold' if self.observed[self.second]['rarity'] != 'gold' else 'silver'
        self.observed[self.second]['rarity'] = tier
        self.kiwi[self.second]['rarity'] = catalog.TIERS.index(tier)
        self.kiwi[self.third]['Enabled'] = False
        self.kiwi[self.fourth]['AugmentNameId'] = 'NewInternalName'
        self.card('999998', '尚无统计', 'NoObservation', 'silver')
        old = next(iter(self.tables['heroes.json']))
        for table in ('heroes.json', 'hero_augments.json', 'hero_item_recommendations.json'):
            self.tables[table]['999996'] = self.tables[table].pop(old)
        self.tables['heroes.json']['999996']['name'] = '新英雄'
        self.hero_rows.append(dict(id=999996, description='新英雄', alias='NewHero', roles=['support']))
        self.tables['item_metadata.json']['999995'] = dict(name='新装备', category='complete_equipment')
        self.item_rows.append(dict(id=999995, name='新装备'))
        group = next(iter(self.tables['hero_item_recommendations.json'].values()))
        group['999995'] = group.pop(next(iter(group)))
        self.sync()
        self.assertEqual(set(self.run_check()), {publish.V2})
        self.assertEqual((self.feed / 'latest.json').read_bytes(), self.original)
        m, res = self.active()
        self.assertEqual(m['patch'], patch)
        self.assertFalse(res['augments'][self.first]['enabled'])
        self.assertEqual(res['augments'][self.second]['tier'], tier)
        self.assertFalse(res['augments'][self.third]['enabled'])
        self.assertEqual(res['augments'][self.fourth]['internal'], 'NewInternalName')
        self.assertEqual(res['augments'][new]['internal'], 'NewAugment')
        self.assertFalse(res['augments']['999998']['enabled'])
        self.assertEqual(res['heroes']['999996']['alias'], 'NewHero')
        self.assertEqual(res['items']['999995']['name'], '新装备')
        del self.kiwi[self.first]
        self.assertEqual(set(self.run_check()), {publish.V2})
        self.assertFalse(self.active()[1]['augments'][self.first]['enabled'])

    def test_local_conflict_missing_image_and_recovery(self):
        self.zh['label' + self.first] = '异名冲突'
        self.kiwi['duplicate'] = self.kiwi[self.third]
        self.kiwi[self.second]['AugmentLargeIconPath'] = 'assets/ux/good.tex'
        self.kiwi[self.fourth]['AugmentLargeIconPath'] = 'assets/ux/../../unsafe.tex'
        self.images['game/assets/ux/good.png'] = b'corrupt png'
        self.assertEqual(set(self.run_check()), {publish.V2})
        original, data = self.active()
        self.assertNotIn('internal', data['augments'][self.first])
        self.assertNotIn('internal', data['augments'][self.third])
        self.assertIn('internal', data['augments'][self.second])
        self.assertNotIn(self.second, data['icons']['aug'])
        self.assertFalse(any('..' in p for p in self.fetched))
        out = io.BytesIO()
        Image.new('RGBA', (96, 96), 'blue').save(out, format='PNG')
        self.images['game/assets/ux/good.png'] = out.getvalue()
        self.assertEqual(set(self.run_check()), {publish.V2})
        new, data = self.active()
        self.assertIn(self.second, data['icons']['aug'])
        self.assertNotEqual(original['knowledge_base']['revision'], new['knowledge_base']['revision'])
        self.fetched.clear()
        self.assertFalse(self.run_check())
        self.assertNotIn('game/assets/ux/good.png', self.fetched)

    def test_invalid_statistics_and_unstable_source_preserve_both_pointers(self):
        self.raw['heroes.json'] += b' '
        with self.assertRaises(ValueError):
            self.run_check()
        self.sync()
        self.tables['meta.json']['license'] = 'unreviewed'
        self.sync()
        with self.assertRaises(ValueError):
            self.run_check()
        self.tables['meta.json']['license'] = 'CC BY-NC 4.0'
        self.sync()
        hits = []
        def changing(name, spec=None):
            if name == 'latest.json':
                hits.append(1)
                if len(hits) > 1:
                    return b'{}'
            return self.download(name, spec)
        with self.assertRaises(ValueError):
            publish.refresh_feeds(self.feed, download=changing, game=self.game)
        self.assertEqual((self.feed / 'latest.json').read_bytes(), self.original)
        self.assertFalse((self.feed / publish.V2).exists())

    def test_equipment_is_optional_but_its_advertised_bytes_are_checked(self):
        self.raw[TABLES[-1]] += b' '
        with self.assertRaises(ValueError):
            self.run_check()
        for name in TABLES[-2:]:
            self.raw.pop(name)
            self.source['files'].pop(name)
        with self.assertRaisesRegex(ValueError, 'Declared equipment'):
            self.run_check()
        self.tables['meta.json']['components'].pop('equipment_holdings')
        self.sync()
        self.assertEqual(set(self.run_check()), {publish.V2})
        self.assertFalse(self.active()[1]['items'])

    def test_same_batch_correction_retires_unobserved_cards_and_items_then_restores_them(self):
        self.card('1337', '尊我为王', 'KingMe', 'prismatic')
        self.run_check()
        before, resources = self.active()
        self.assertTrue(resources['augments'][self.first]['enabled'])
        item = next(iter(next(iter(self.tables['hero_item_recommendations.json'].values()))))
        self.assertIn(item, resources['items'])
        for name, key in (('hero_augments.json', self.first), ('hero_item_recommendations.json', item)):
            for group in self.tables[name].values():
                group.pop(key, None)
        self.sync()
        self.assertEqual(set(self.run_check()), {publish.V2})
        revised, resources = self.active()
        self.assertEqual(revised['seq'], before['seq'])
        self.assertEqual(revised['snapshot_at'], before['snapshot_at'])
        self.assertNotEqual(revised['knowledge_base']['revision'], before['knowledge_base']['revision'])
        self.assertNotIn(item, resources['items'])
        self.assertNotIn('internal', resources['augments'][self.first])
        self.assertFalse(resources['augments'][self.first]['enabled'])
        self.assertTrue(resources['augments']['1337']['enabled'])
        self.assertFalse(self.run_check())
        _, tables, _ = read_seed(self.seed)
        for name in ('hero_augments.json', 'hero_item_recommendations.json'):
            self.tables[name] = tables[name]
        self.sync()
        self.assertEqual(set(self.run_check()), {publish.V2})
        self.assertEqual(self.active()[1], self.first_resources(before))

    def first_resources(self, m):
        return load_source((self.feed / 'releases' / m['knowledge_base']['revision']
                            / 'resources.json').read_bytes())

    def test_matching_patch_increments_can_restart_at_one_but_not_roll_back(self):
        major, minor = map(int, self.source['patch'].split('.'))
        patch = f'{major}.{minor + 1}'
        self.source.update(patch=patch, path=f'patches/{patch}/normal', seq=1)
        meta = self.tables['meta.json']
        meta.update(patch=patch, builds=[patch + '.1.1'])
        meta['components']['equipment_holdings'].update(patch=patch, builds=meta['builds'])
        self.sync()
        self.assertEqual(set(self.run_check()), {publish.V2})
        pin = (self.feed / publish.V2).read_bytes()
        self.source.update(patch=self.old['patch'], path=self.old['path'], seq=self.old['seq'])
        with self.assertRaisesRegex(ValueError, 'Stale'):
            self.run_check()
        self.assertEqual(pin, (self.feed / publish.V2).read_bytes())

    def test_once_interrupted_game_table_download_is_retried(self):
        attempts = []

        def retry(patch, path):
            if path == catalog.SOURCES['zh']:
                attempts.append(path)
                if len(attempts) == 1:
                    raise TimeoutError()
            return self.game(patch, path)

        self.assertIn(publish.V2, publish.refresh_feeds(self.feed, download=self.download, game=retry))
        self.assertEqual(len(attempts), 2)

    def test_partial_outage_never_activates_a_mass_removal(self):
        self.run_check()
        pin = (self.feed / publish.V2).read_bytes()
        self.source['seq'] += 1
        saved = self.kiwi
        for broken in ({}, {self.first: self.kiwi[self.first]}):
            self.kiwi = broken
            with self.assertRaisesRegex(ValueError, 'Incomplete game'):
                self.run_check()
        self.kiwi = saved
        self.tables['hero_item_recommendations.json'] = {}
        self.sync()
        with self.assertRaisesRegex(ValueError, 'equipment'):
            self.run_check()
        self.assertEqual(pin, (self.feed / publish.V2).read_bytes())

    def test_client_activates_with_a_conflict_and_keeps_last_good_cache(self):
        self.zh['label' + self.first] = '新的同号符文'
        self.assertEqual(set(self.run_check()), {publish.V2})
        # In this synthetic installation the retired cloud library is superseded by
        # the built-in one. The updater must accept a publication with no attachment.
        if self.legacy['knowledge_base']['reviewed_playbooks']['library_sha256'] not in publish.RETIRED_GUIDES:
            self.skipTest('A real guide-equipped installation is needed for this seed')
        baseline = self.feed / 'player/mvp/data'
        baseline.mkdir(parents=True)
        (baseline / 'winrate.json').write_bytes(encode({'meta': {'patch': self.old['patch']}}))
        (baseline / 'hero-overview.json').write_bytes(encode({'meta': {}, 'rows': {}}))
        exercise_player(self.feed / 'cache', baseline, self.feed, self.old)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--feed', type=Path, required=True)
    Rehearsal.seed = parser.parse_args().feed.resolve()
    if not (Rehearsal.seed / 'latest.json').is_file():
        parser.error('Missing data branch seed')
    unittest.main(argv=['test_publish'], verbosity=2)
