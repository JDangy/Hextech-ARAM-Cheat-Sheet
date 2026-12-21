"""Client contract tests. All examples are synthetic, no live data or cache access."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

sys.path.append(str(Path(__file__).resolve().parent / 'src'))
import client_playbooks as client
import data_update
import playbook_equipment as gear
from route_progress import Progress, bought_slots, credit_label, held_rate, primary_rune_id


def slot(number):
    return {'id': number, 'name': f'测试{number}'}


def guide(key='a', core=11, **fields):
    return dict(dict(id=key, heroId=9, hero='示例', title='测试流', runes=[slot(core)],
                     items=[slot(81)], how='说明'), **fields)


def template(key='demo'):
    return guide(key, title='占位', source=dict(stressOnly=True, patch='1.2', seq=7,
                  buildEvidence={'snapshot': '1.2/7'}), runes=[dict(slot(99), description='占位')],
                 itemAlternatives=[slot(82)], summary='占位', how='占位', preview='占位',
                 avoid='占位', steps=['占位'], swaps=['占位'], completionAll=['占位'])


def stats(rows=None, **metadata):
    values = {'11': [10, .6, 0, 6]} if rows is None else rows
    meta = dict(mode='normal', patch='1.2', sourceSeq=7, lowSampleThreshold=10)
    meta.update(metadata)
    return dict(meta=meta, ha={'9': values},
                augments={key: dict(name=f'样例{key}', rarity='gold') for key in values})


def ids(items):
    return [item['id'] for item in items]


class Library(unittest.TestCase):
    def test_v2_retires_missing_cores_optional_slots_and_installed_gear(self):
        snapshot = stats()
        snapshot['resources'] = dict(
            augments={str(i): dict(name=f'当前{i}', tier='gold', internal=f'A{i}', enabled=True)
                      for i in (11, 12)},
            items={'82': dict(name='新版装备')})
        rows = [guide('missing', runes=[slot(11), slot(13)]),
                guide('no-data', runes=[slot(11), slot(12)]),
                guide('live', backup=[slot(12), slot(13)], itemAlternatives=[slot(82)],
                      how='先买测试81，团战打前排，最后拿测试12。', steps=['买测试81。', '留好大招。']),
                template()]
        saved = deepcopy(rows)
        active, statistical = client.visible_routes(9, rows, {}, snapshot)
        self.assertEqual(active['id'], 'live')
        self.assertEqual(active['runes'][0]['name'], '当前11')
        self.assertEqual(active['backup'], [])
        self.assertEqual(active['how'], '团战打前排。')
        self.assertEqual(active['steps'], ['留好大招。'])
        self.assertEqual(active['items'], [])
        self.assertEqual(active['itemAlternatives'], [dict(id=82, name='新版装备')])
        self.assertEqual(statistical['items'], [])
        self.assertEqual(statistical['itemAlternatives'], [])
        with TemporaryDirectory() as tmp:
            (Path(tmp) / '81.png').touch()
            self.assertEqual(client.available_items(snapshot, rows, Path(tmp)), {82: '新版装备'})
            snapshot['resources']['items'].clear()
            self.assertEqual(client.available_items(snapshot, rows, Path(tmp)), {})
        self.assertEqual(rows, saved)

    def test_v2_home_office_does_not_swap_in_a_retired_item(self):
        snapshot = stats({str(i): [10, .6, 0] for i in (1134, 3018)})
        snapshot['resources'] = dict(
            augments={key: dict(name=aug['name'], tier='gold', internal='A'+key, enabled=True)
                      for key, aug in snapshot['augments'].items()},
            items={'6699': dict(name='原装备'), '2512': dict(name='新装备')})
        row = guide('draven-home-office', heroId=119, core=3018, backup=[slot(1134)],
                    items=[slot(6699)])
        result, = client.visible_routes(119, [row], {}, snapshot)
        self.assertEqual(result['swaps'], [{'whenHeld': 3018, 'replace': 6699,
                                            'with': dict(id=2512, name='新装备')}])

    def test_draven_home_office_first_even_when_feed_is_reordered(self):
        rows = [guide(key, heroId=119) for key in ('other', 'second', 'draven-home-office')]
        library = {'heroes': {'119': {'routes': rows}}}
        ordered = client.packaged_library(library, stats())['heroes']['119']['routes']
        self.assertEqual(ids(ordered), ['draven-home-office', 'other', 'second'])
        self.assertEqual(ids(client.visible_routes(119, rows, {}, stats(), limit=1)),
                         ['draven-home-office'])

    def test_only_known_replaced_attachment_yields_to_bundled_guides(self):
        fixture = stats()
        local = [template(), guide('packaged')]
        remote = {'sourceSha256': 'a'*64, 'heroes': {'9': [guide('cached')]}}
        fixture['reviewedPlaybooks'] = remote
        with patch.object(client, '_library', return_value=({'9':(9,local)}, {})), \
             patch.object(client, '_superseded_attachment', return_value='a'*64):
            self.assertEqual(ids(client.published_source(9, fixture)[0]), ['demo','packaged'])
            remote['sourceSha256'] = 'b'*64
            self.assertEqual(ids(client.published_source(9, fixture)[0]), ['demo','cached'])

    def test_desktop_overflow_keeps_hud_order_without_reintroducing_rejected_rows(self):
        rows = [template(), guide('invalid', partial=True)] + [guide(str(i)) for i in range(8)]
        rows += [guide('3'), guide('wrong-hero', heroId=10)]
        hud = client.visible_routes(9, rows, {}, stats())
        full = client.visible_routes(9, rows, {}, stats(), limit=None)
        self.assertEqual(ids(full), [str(i) for i in range(8)] + ['demo'])
        self.assertEqual(ids(hud), ['0', '1', '2', '3', 'demo'])
        self.assertEqual(full[:4] + full[-1:], hud)
        self.assertEqual(hud[-1]['kind'], 'stats')

    def test_capacity_reserves_one_slot_only_if_statistics_are_available(self):
        authors = [guide(str(i)) for i in range(7)]
        for position in (0, 3, len(authors)):
            with self.subTest(template_position=position):
                rows = authors[:position] + [template()] + authors[position:]
                self.assertEqual(ids(client.visible_routes(9, rows, {}, stats({}))),
                                 ['0', '1', '2', '3', '4'])
                self.assertEqual(ids(client.visible_routes(9, rows, {}, stats())),
                                 ['0', '1', '2', '3', 'demo'])
                self.assertEqual(ids(client.visible_routes(9, rows, {}, stats(), limit=None)),
                                 ids(authors) + ['demo'])
        self.assertEqual(ids(client.visible_routes(9, authors, {}, stats())), ids(authors[:5]))
        self.assertEqual(ids(client.visible_routes(9, [template()], {}, stats())), ['demo'])
        self.assertEqual(ids(client.visible_routes(9, [template()], {}, stats({}))), [])

    def test_delivery_removes_nested_fixture_content_and_keeps_runtime_identity(self):
        source = dict(heroes={'9':dict(routes=[template(),guide()])})
        saved = deepcopy(source)
        for snapshot in (stats(),stats({})):
            package = client.packaged_library(source,snapshot)
            self.assertNotIn('占位',str(package))
            self.assertNotIn('stressOnly',str(package))
            self.assertEqual(package['counts']['statisticsRoutes'],1)
            rows = package['heroes']['9']['routes']
            self.assertEqual(ids(rows), ['a','demo'])
            self.assertEqual(rows[0],source['heroes']['9']['routes'][1])
            self.assertEqual(rows[-1]['kind'], 'stats')
            routes = client.visible_routes(9,rows,{},stats())
            self.assertEqual(ids(routes),['a','demo'])
            self.assertEqual(credit_label(routes[-1]),'@百香里_')
            self.assertEqual(ids(routes[-1]['runes']),[11])
        self.assertEqual(source,saved)

    def test_rate_zero_sparse_invalid_and_threshold(self):
        meta = stats()['meta']
        self.assertEqual(held_rate([10, 0, 0, 0], meta), (0, 10, False))
        self.assertEqual(held_rate([9, 1, 0, 9], meta), (1, 9, True))
        self.assertTrue(held_rate([100, .5, 1], meta)[2])
        self.assertTrue(held_rate([100, .5, 0], {})[2])
        for row in (None, [], [0, 0, 0], [True, 1, 0], [2, True, 0], [2, .5, 0, 2],
                    [10, float('nan'), 0], [2, 1.1, 0], [1, 0, 2], [2, 0, 0, -1]):
            with self.subTest(row=row):
                self.assertIsNone(held_rate(row, meta))

    def test_sort_by_rate_games_number_and_skip_ineligible(self):
        snapshot = stats({'4': [10, .6, 0], '2': [10, .6, 0], '9': [20, .6, 0],
                          '7': [10, .7, 0], '5': [10, 0, 0], '6': [9, 1, 0],
                          '8': [100, 1, 1], '02': [10, 1, 0], '3': [10, .9, 0],
                          '1': [10, 1, 0], '12': [10, 1, 0]})
        snapshot['augments']['3']['name'] = ' '
        snapshot['augments']['1']['rarity'] = 'unknown'
        del snapshot['augments']['12']
        result, = client.visible_routes(9, [template()], {}, snapshot)
        self.assertEqual(ids(result['runes']), [7, 9, 2, 4])
        self.assertEqual(ids(result['backup']), [5])

    def test_no_padding_or_stress_prose_and_no_writes(self):
        sample, snapshot = template(), stats()
        saved = deepcopy((sample, snapshot))
        result, = client.visible_routes(9, [sample], {}, snapshot)
        self.assertEqual(result['kind'], 'stats')
        self.assertEqual(result['title'], '高胜率组合')
        self.assertEqual(ids(result['runes']), [11])
        self.assertEqual(result['backup'], [])
        self.assertNotIn('占位', str(result))
        self.assertFalse(any(result.get(k) for k in ('steps', 'how', 'preview', 'avoid', 'summary',
                                                     'swaps', 'completionAll')))
        self.assertEqual((sample, snapshot), saved)

    def test_invalid_snapshot_removes_only_statistical_suggestion(self):
        for snapshot in ({}, stats({}), stats(mode='other'), stats(sourceSeq=None),
                         stats(patch=''), stats(lowSampleThreshold=11), stats(lowSampleThreshold=None)):
            with self.subTest(snapshot=snapshot):
                self.assertEqual(ids(client.visible_routes(9, [template(), guide()], {}, snapshot)), ['a'])

    def test_equipment_and_proof_only_from_the_same_period(self):
        sample = template()
        result, = client.visible_routes(9, [sample], {}, stats())
        self.assertEqual((ids(result['items']), ids(result['itemAlternatives'])), ([81], [82]))
        for snapshot in (stats(patch='1.3'), stats(sourceSeq=8), stats()):
            if snapshot['meta'] == stats()['meta']:
                sample['source']['buildEvidence']['snapshot'] = '1.2/6'
            result, = client.visible_routes(9, [sample], {}, snapshot)
            self.assertFalse(result['items'] or result['itemAlternatives'])
            self.assertNotIn('buildEvidence', result['source'])

    def test_single_core_no_backup_and_oversize_groups(self):
        for name, count in [('runes', 5), ('backup', 9), ('items', 7), ('itemAlternatives', 7)]:
            over = guide('invalid', **{name: [slot(i+1) for i in range(count)]})
            routes = client.visible_routes(9, [over, guide()], {}, {})
            self.assertEqual(ids(routes), ['a'])
            self.assertEqual(routes[0]['backup'], [])
            self.assertEqual(routes[0]['itemAlternatives'], [])

    def test_one_order_for_all_surfaces(self):
        rows = [guide('bad', heroId=8), guide('draft', partial=True), guide('empty', runes=[]),
                guide('b'), guide('b'), template(), guide('a'), template('demo2'),
                guide('c'), guide('d'), guide('e')]
        visible = client.visible_routes(9, rows, {'a': '参考 甲站'}, stats())
        self.assertEqual(ids(visible), ['b', 'a', 'c', 'd', 'demo'])
        self.assertEqual(credit_label(visible[1]), '甲站')
        self.assertEqual(credit_label(visible[0]), '')
        self.assertEqual(credit_label(visible[-1]), '@百香里_')

    def test_legacy_project_credit_preserves_other_video_and_site_authors(self):
        old = '_百香里'
        self.assertEqual(credit_label(guide(kind='stats')), '@百香里_')
        self.assertEqual(credit_label(guide(_displayCredit='出装参考 @'+old)), '@百香里_')
        video = dict(kind='video', scope='reference', bvid='BV1234567890', name=old)
        self.assertEqual(credit_label(guide(sources=[video])), '@百香里_')
        source = dict(credit=dict(kind='reference', bvid=video['bvid'], nickname='＠'+old))
        self.assertEqual(credit_label(guide(source=source)), '@百香里_')
        self.assertEqual(credit_label(guide(sources=[dict(video,name=old+'的朋友')])), '@'+old+'的朋友')
        self.assertEqual(credit_label(guide(sources=[dict(video,kind='site')])), old)

    def test_video_equipment_site_and_invalid_credits(self):
        video = dict(kind='video', scope='reference', bvid='BV1234567890', name='＠甲')
        self.assertEqual(credit_label(guide(sources=[video])), '@甲')
        self.assertEqual(credit_label(guide(sources=[dict(video, scope='equipment')])), '@甲')
        self.assertEqual(credit_label(guide(sources=[dict(kind='site', scope='equipment', name='乙站')])),
                         '乙站')
        for bad in (dict(video, name=''), dict(video, name='甲'*33), dict(video, bvid='bad'),
                    dict(video, name='甲\n乙'), dict(video, scope='unknown')):
            self.assertEqual(credit_label(guide(sources=[bad])), '')

    def test_aliases_share_cache_but_new_revision_recomputes(self):
        for fn in (client._snapshot, client._for_hero):
            fn.cache_clear()
            self.addCleanup(fn.cache_clear)
        record = (9, [template()])
        fake = ({'9': record, '示例': record, 'sample': record}, {})
        with patch.object(client, '_library', return_value=fake), \
             patch.object(client.data_snapshot, 'resolve') as resolve, \
             patch.object(client, '_read', side_effect=[stats(), stats({'12': [12, 1, 0]})]) as read:
            resolve.return_value = ('', 'one', {'winrate.json': 'memory'}, {})
            first = client.champion_routes(9)
            self.assertIs(first, client.champion_routes(' Sample '))
            self.assertIs(first, client.champion_routes('示例'))
            self.assertEqual(ids(first[0]['runes']), [11])
            resolve.return_value = ('', 'two', {'winrate.json': 'memory'}, {})
            self.assertEqual(ids(client.champion_routes(9)[0]['runes']), [12])
            self.assertEqual(read.call_count, 2)


class PersonalLibrary(unittest.TestCase):
    def setUp(self):
        self.file = Path(self.enterContext(TemporaryDirectory())) / 'personal-playbooks.json'
        self.enterContext(patch.object(client, 'PERSONAL_FILE', self.file))
        self.enterContext(patch.object(client, 'personal_revision', client._PersonalStore().revision))
        self.index = {'9': (9, [template(), guide(), guide('b'), guide('c'), guide('d')]),
                      '8': (8, [guide('other', heroId=8)])}
        self.index['sample'] = self.index['9']
        self.enterContext(patch.object(client, '_library', return_value=(self.index, {})))
        self.resolver = self.enterContext(patch.object(client.data_snapshot, 'resolve'))
        self.resolver.return_value = ('', 'private', {'winrate.json': self.file.parent}, {})
        self.snapshot = stats({str(i): [10, .6, 0] for i in range(11, 23)})
        self.snapshot['heroes'] = {'9': {'name': '示例'}}
        self.enterContext(patch.object(client, '_snapshot', return_value=self.snapshot))
        self.enterContext(patch.object(client, 'equipment_catalog', return_value={
            i: '装备'+str(i) for i in range(81, 93)}))
        self.route = dict(id='user-a', heroId=9, enabled=True, isDefault=False, title='我的配装',
                          runes=[11], backup=[12], items=[82,81], itemAlternatives=[86], how='先手开团。')
        self.addCleanup(client._for_hero.cache_clear)

    def save(self, *rows):
        self.file.write_text(json.dumps(dict(version=1, routes=rows), ensure_ascii=False), encoding='utf-8-sig')
        client.personal_revision(9, force=True)
        return client.champion_routes(9)

    def test_on_stage_capacity_priority_and_origin(self):
        saved = deepcopy(self.index)
        rows = [dict(self.route, id=f'user-{i}', isDefault=i==5) for i in range(6)]
        current = self.save(*rows)
        self.assertEqual(ids(current), ['user-5', 'a', 'user-0', 'user-1', 'demo'])
        self.assertEqual(len(json.loads(self.file.read_text('utf-8-sig'))['routes']), 6)
        self.assertEqual(ids(client.champion_routes(8)), ['other'])
        self.assertIs(current, client.champion_routes('Sample'))
        self.assertEqual(self.index, saved)
        self.assertEqual(ids(self.save()), ['a', 'b', 'c', 'd', 'demo'])

    def test_personal_without_author_precedes_stats_or_uses_all_five_slots(self):
        self.index['9'][1][:] = [template()]
        self.assertEqual(ids(self.save(self.route)), ['user-a', 'demo'])
        rows = [dict(self.route, id=f'user-{i}', isDefault=i==5) for i in range(6)]
        self.assertEqual(ids(self.save(*rows)), ['user-5', 'user-0', 'user-1', 'user-2', 'demo'])
        self.snapshot['ha'] = {}
        self.resolver.return_value = ('', 'no-stats', {'winrate.json': self.file.parent}, {})
        self.assertEqual(ids(self.save(*rows)), ['user-5', 'user-0', 'user-1', 'user-2', 'user-3'])

    def test_only_catalogued_ids_never_promote_user_claims_to_evidence(self):
        full = dict(self.route, title='一二三四五六七八九' * 2, how='练' * 120,
                    runes=list(range(11,15)), backup=list(range(15,23)),
                    items=list(range(86,80,-1)), itemAlternatives=list(range(87,93)),
                    _displayCredit='作者', source={'stressOnly': True}, winrate=1,
                    confirmedAugmentIds=[11], completionAll=[[{'runeId':11}]], held=[11])
        current = self.save(full)
        self.assertEqual(ids(current), ['a', 'user-a', 'b', 'c', 'demo'])
        plan = current[1]
        self.assertEqual((plan['hero'], plan['kind'], credit_label(plan)), ('示例', 'personal', '我的套路'))
        self.assertEqual(plan['runes'][0], dict(id=11, name='样例11', tier='gold'))
        self.assertEqual(plan['items'][0], dict(id=86, name='装备86'))
        for key in ('runes', 'backup', 'items', 'itemAlternatives'):
            self.assertEqual(ids(plan[key]), full[key])
        self.assertFalse(set(plan) & {'confirmedAugmentIds','held','completionAll','winrate'})
        self.assertFalse(Progress(current).held)

    def test_drafts_invalid_groups_unknown_and_duplicate_ids_do_not_replace_published(self):
        changes = [dict(enabled=False, isDefault=True), dict(enabled=1), dict(id='demo'), dict(title=' '),
                   dict(title='测'*19), dict(how='测'*121), dict(title='测\0试'), dict(heroId=True),
                   dict(runes=[]), dict(runes=[11,11]), dict(backup=[11]), dict(runes=12), dict(runes=[True]),
                   dict(runes=[99]), dict(backup=[99]), dict(items=[99]), dict(itemAlternatives=[-4])]
        for key, limit in (('runes',4), ('backup',8), ('items',6), ('itemAlternatives',6)):
            changes.append({key: list(range(12 if key in ('runes','backup') else 81,
                                            (12 if key in ('runes','backup') else 81)+limit+1))})
        current = self.save(*[dict(self.route, **change) for change in changes])
        self.assertEqual(ids(current), ['a','b','c','d','demo'])
        self.assertEqual(ids(self.save(self.route, self.route)), ['a','user-a','b','c','demo'])

    def test_profile_updates_revalidate_on_revision_and_io_failure(self):
        self.save(self.route)
        self.assertEqual(self.save(dict(self.route, title='改名'))[1]['title'], '改名')
        self.snapshot['augments'].pop('11')
        self.resolver.return_value = ('', 'new-release', {'winrate.json': self.file.parent}, {})
        self.assertNotIn('user-a', ids(client.champion_routes(9)))
        self.assertIn('user-a', self.file.read_text('utf-8-sig'))
        self.snapshot['augments']['11'] = dict(name='回归', rarity='silver')
        self.resolver.return_value = ('', 'next-release', {'winrate.json': self.file.parent}, {})
        self.assertEqual(client.champion_routes(9)[1]['runes'][0]['name'], '回归')
        for invalid in ('{', '[]', '{"version":2,"routes":[]}', '{"version":1,"routes":{}}'):
            self.file.write_text(invalid)
            client.personal_revision(9, force=True)
            self.assertEqual(ids(client.champion_routes(9)), ['a','b','c','d','demo'])
        self.save(self.route)
        self.file.unlink()
        client.personal_revision(9, force=True)
        self.assertEqual(ids(client.champion_routes(9)), ['a','b','c','d','demo'])

    def test_history_only_when_no_current_core(self):
        rows = [guide('historical', core=99), guide('active', core=11)]
        self.assertEqual(ids(client.visible_routes(9, rows, {}, self.snapshot)), ['active'])
        self.assertEqual(ids(rows), ['historical', 'active'])


class OptionalEquipment(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.icons = Path(work.name)
        self.items = {}
        self.metadata = {}
        self.snapshot = stats(sourceSeq=8, snapshotAt='t', builds=['b'], manifestSha256='f'*64)
        self.snapshot['heroes'] = {'9': {}}
        self.coverage = dict(patch='1.2', updated_this_release=True, end_exclusive='t',
                             builds=['b'], files=list(gear.TABLES))
        self.source = dict(components=dict(equipment_holdings=self.coverage))
        for key in ('3033', '3036', '20', '21', '22', '23', '24', '25', '26'):
            self.items[key] = dict(games=10, wins=7, win_rate=.7, low_sample=False)
            self.metadata[key] = dict(category='complete_equipment', name='测试'+key)
            if key!='20':
                Image.new('RGBA', (3, 3), '#00000000' if key=='21' else 'white').save(self.icons/(key+'.png'))
        self.metadata['22']['category'] = 'other'
        self.items['23']['low_sample'] = True
        self.items['24'].update(games=9, wins=9, win_rate=1)
        self.items['25']['wins'] = 1
        self.items['3033'].update(wins=9, win_rate=.9)
        self.raw = dict(zip(gear.TABLES, (json.dumps(value).encode()
                                         for value in ({'9': self.items}, self.metadata))))
        self.latest = dict(path='patches/1.2/normal', knowledge_base={'revision': 'a'*64},
                           files={k: dict(size=len(v), sha256=hashlib.sha256(v).hexdigest())
                                  for k, v in self.raw.items()})

    def project(self):
        return gear.project(self.latest, self.raw, self.source, self.snapshot, self.icons)

    def test_same_period_real_icons_complete_items_and_conflicts(self):
        self.snapshot['playbookEquipment'] = self.project()
        result, = client.visible_routes(9, [template()], {}, self.snapshot)
        self.assertEqual(ids(result['items']), [3033, 26])
        self.assertEqual(ids(result['itemAlternatives']), [3036])
        self.assertEqual(result['source']['buildEvidence']['snapshot'], '1.2/8')
        for field, value in [('manifestSha256', 'bad'), ('patch', '1.1'), ('seq', 7)]:
            other = deepcopy(self.snapshot)
            other['playbookEquipment'][field] = value
            result, = client.visible_routes(9, [template()], {}, other)
            self.assertFalse(result['items'] or result['itemAlternatives'])

    def test_stale_component_and_corrupt_table_unavailable(self):
        for field, value in [('patch', '1.1'), ('updated_this_release', False),
                             ('end_exclusive', 'old'), ('builds', []), ('files', [])]:
            with patch.dict(self.coverage, {field: value}):
                self.assertIsNone(self.project())
        for name in gear.TABLES:
            with patch.dict(self.raw, {name: b'?' + self.raw[name][1:]}):
                self.assertIsNone(self.project())
            with patch.dict(self.raw, {name: None}):
                self.assertIsNone(self.project())

    def test_pinned_local_release_and_optional_failure(self):
        release = self.icons/'releases'/('a'*64)/self.latest['path']
        release.mkdir(parents=True)
        for name, value in self.raw.items():
            (release/name).write_bytes(value)
        self.assertEqual(data_update.published_equipment(self.latest, str(self.icons)), self.raw)
        (release/gear.TABLES[1]).write_bytes(b'wrong')
        self.assertEqual(data_update.published_equipment(self.latest, str(self.icons)), {})
        self.assertFalse(set(data_update.NAMES).intersection(gear.TABLES))


class MatchProgress(unittest.TestCase):
    def setUp(self):
        self.rules = [{'whenHeld': rid, 'replace': 81, 'with': slot(new)}
                      for rid, new in ((11, 91), (12, 92))]
        self.row = guide(backup=[slot(12)], swaps=self.rules)

    def test_confirmed_only_and_conflicts_keep_original_until_explicit_choice(self):
        p = Progress([self.row])
        p.feed({'held': [{'runeId': 11, 'evidence': 'offered'}]})
        self.assertEqual(ids(p.route(0)['items']), [81])
        p.feed({'confirmedAugmentIds': [12]})
        self.assertEqual(ids(p.route(0)['items']), [92])
        p.feed({'confirmedAugmentIds': [11, 12]})
        self.assertEqual(ids(p.route(0)['items']), [81])
        p.feed({'selectedSwapRuneId': 11})
        self.assertEqual(ids(p.route(0)['items']), [91])
        p.feed({'confirmedAugmentIds': []})
        self.assertEqual(ids(p.route(0)['items']), [81])
        self.assertEqual(ids(self.row['items']), [81])

    def test_duplicate_targets_and_replacement_chains(self):
        p = Progress([dict(self.row, items=[slot(81), slot(81)])])
        p.feed({'confirmedAugmentIds': [11]})
        self.assertEqual(ids(p.route(0)['items']), [81, 81])
        self.assertEqual(bought_slots(p.route(0)['items'], [81]), {0})
        self.assertIsNone(bought_slots(p.route(0)['items'], None))
        self.assertEqual(bought_slots(p.route(0)['items'], []), set())
        rules = [self.rules[0], dict(whenHeld=11, replace=91, **{'with': slot(92)})]
        p = Progress([dict(self.row, swaps=rules)])
        p.feed({'confirmedAugmentIds': [11]})
        self.assertEqual(ids(p.route(0)['items']), [91])

    def test_statistical_core_does_not_steal_author_match(self):
        p = Progress([guide('stats', kind='stats'), self.row, guide('b', 13)])
        p.feed({'confirmedAugmentIds': [11]})
        self.assertEqual(p.main, 1)
        p.feed({'confirmedAugmentIds': [11, 13]})
        self.assertTrue(p.conflict)
        self.assertEqual(p.main, 1)
        p.feed({'confirmedAugmentIds': None})
        self.assertFalse(p.held)
        self.assertIsNone(p.main)

    def test_revision_restores_by_id_and_does_not_lock_another_route(self):
        old = Progress([self.row, guide('b', 13)])
        old.select(0, 'lock')
        old.feed({'confirmedAugmentIds': [11, 12, 13], 'inventoryIds': [81], 'selectedSwapRuneId': 12})
        new = Progress([guide('b', 13), self.row])
        new.restore(old)
        self.assertEqual((new.policy, new.main, new.inventory), ('lock', 1, (81,)))
        self.assertEqual(ids(new.route(1)['items']), [92])
        missing = Progress([guide('b', 13)])
        missing.restore(old)
        self.assertEqual((missing.policy, missing.pinned, missing.held), ('auto', None, {13}))

    def test_completion_requires_all_groups_and_matching_skill_once_per_match(self):
        conditions = [[{'runeId': 11}, {'runeId': 13}], [{'runeId': 12, 'skill': 'W'}]]
        row = dict(self.row, completionAll=conditions, backup=[slot(12), slot(13)], primaryRuneId=12)
        self.assertEqual(primary_rune_id(row), 11)
        p = Progress([row])
        p.feed({'confirmedAugmentIds': [11, 12]})
        self.assertIsNone(p.take_completion())
        def feed(progress, skill, ids):
            progress.feed({'confirmedAugmentIds': ids,
                           'held': [{'runeId': 12, 'skill': skill, 'evidence': 'confirmed'}]})
        feed(p, 'Q', [13, 12])
        self.assertIsNone(p.take_completion())
        feed(p, 'W', [12])
        self.assertIsNone(p.take_completion())
        feed(p, 'W', [13, 12])
        self.assertEqual(p.take_completion(), 11)
        self.assertIsNone(p.take_completion())
        same_match = Progress([row])
        same_match.restore(p)
        self.assertIsNone(same_match.take_completion())
        next_match = Progress([row])
        feed(next_match, 'W', [11, 12])
        self.assertEqual(next_match.take_completion(), 11)

    def test_core_list_or_invalid_group_never_implies_completion(self):
        for groups in (None, [], [[]], [[{'runeId': 11, 'skill': 'P'}]], [{'runeId': 11}]):
            p = Progress([dict(self.row, completionAll=groups)])
            p.feed({'confirmedAugmentIds': [11, 12]})
            self.assertIsNone(p.take_completion())


if __name__ == '__main__':
    unittest.main()
