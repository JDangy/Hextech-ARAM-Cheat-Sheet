"""Exercise one in-match selection through the real scene renderers, without game input."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_playbook_overlay import RecordingPanel, _fixture_payload
import client_playbooks as client
import playbook_overlay as overlay
from route_progress import abbreviated, primary_rune_id


class InGameRouteSync(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(overlay, 'Panel', RecordingPanel))
        self.enterContext(patch.object(overlay, 'cursor_local', return_value=None))
        self.renders = {
            scene: self.enterContext(patch.object(overlay, name, wraps=getattr(overlay, name)))
            for scene, name in [('book', 'render_manual'), ('tab', 'render_tab_banner'),
                                ('pick', 'render_pick_banner'), ('shop', 'render_dock')]}
        self.owner = SimpleNamespace(target_hwnd=17, target_rect=(0, 0, 1920, 1080),
                                     mon={}, log_path=None)
        self.state = dict(heroId=119, state='in_game', gameMode='KIWI')
        self.hud = overlay.PlaybookHUD(self.fail)
        self.hud.sync_state(self.owner, self.state)
        self.hud.shop_anchor = (1310, 180, 1)
        self.assertEqual(len(self.hud.progress.routes), 4)
        self.poll()

    def poll(self, *keys, tab=False, entry=False):
        return self.hud.book.poll(self.hud, True, lambda k: 0x8000 if k in keys else 0,
                                  tab, entry=entry)

    def show(self, scene, expected, click=None):
        if click:
            self.assertIn(click, self.hud.panel.spots)
            self.hud.panel.actions.append(click)
        visit = self.hud.book.visit if scene == 'book' else 0
        self.assertTrue(self.hud.show(self.owner, scene, self.state, False, None, visit=visit))
        self.assertEqual(self.hud.route, expected)
        self.assertEqual(self.renders[scene].call_args.args[1], expected)
        self.assertTrue(self.hud.panel.image.getbbox())

    def selected(self, index, policy='follow'):
        p = self.hud.progress
        self.assertEqual((p.policy, p.main, self.hud.followed), (policy, index, index))
        self.assertEqual(p.pinned, None if policy == 'auto' else index)
        if index is not None:
            route = p.routes[index]
            self.assertEqual(self.hud.status_route(), (abbreviated(route), primary_rune_id(route)))

    def test_only_live_state_authorizes_the_three_panels(self):
        live = dict(self.state, source='lcu2999')
        self.assertTrue(overlay.live_panel_state(live))
        self.assertTrue(overlay.live_panel_state(dict(live,state='death')))
        for override in ({'source':'client-log-gameflow'}, {'source':None}, {'gameMode':'ARAM'},
                         {'state':'waiting'}, {'heroId':None}, {'heroId':True}, {'heroId':0}):
            self.assertFalse(overlay.live_panel_state(dict(live,**override)))

    def test_panel_source_audit_only_on_visible_commit_and_bag_changes(self):
        logs=[]
        self.hud._source_log = logs.append
        self.state.update(source='lcu2999',wall=123.25, inventoryIds=[], riotId='never-log')
        for i, scene in enumerate(('shop','tab','book')):
            with self.subTest(scene=scene):
                self.state.update(inventoryIds=[])
                self.show(scene,0)
                self.show(scene,0)
                self.state.update(inventoryIds=[3006])
                self.show(scene,0)
                self.state.update(inventoryIds=None)
                self.show(scene,0)
                self.assertEqual(len(logs),3*(i+1))
                for line, status in zip(logs[-3:],('空','有效','缺失或无效')):
                    self.assertIn('场景='+scene+' 状态源=2999 状态时间=123.250 英雄=119 装备='+status,line)
                    self.assertNotIn('never-log', line)
        self.hud.hide()
        self.show('shop',0)
        self.assertEqual(len(logs),10)

    def test_tilde_tab_shop_circle_and_pick_share_selection(self):
        self.hud.prime_tab(self.owner)
        self.assertTrue(self.poll(0xC0))
        self.show('book', 0)
        self.show('book', 1, 'route-1')
        self.assertFalse(self.poll())
        self.hud.hide()
        self.selected(1)
        self.poll(tab=True)
        self.show('tab', 1)  # invalidates the previously warmed first route
        self.poll(0x27, tab=True)
        self.show('tab', 2)
        self.selected(2)
        self.poll()
        self.show('shop', 2)
        self.show('shop', 2, 'shop-routes')
        self.show('shop', 0, 'route-0')
        self.selected(0)
        self.assertTrue(self.poll(entry=True))
        self.show('book', 0)
        self.show('book', 2, 'route-2')
        self.assertFalse(self.poll(0x1B))
        self.show('pick', 2)
        self.show('pick', 1, 'prev')
        self.selected(1)
        self.assertTrue(self.poll(entry=True))
        self.show('book', 1)

    def test_lock_survives_explicit_switches_until_auto_is_requested(self):
        # A selection made elsewhere must survive switching manual tabs.
        self.hud.progress.select(1, 'lock')
        self.hud._sync_choice()
        self.show('book', 1)
        self.poll(0x27, tab=True)
        self.show('tab', 2)
        self.selected(2, 'lock')
        self.show('shop', 2)
        self.show('shop', 2, 'shop-routes')
        self.show('shop', 1, 'route-1')
        self.selected(1, 'lock')
        self.show('pick', 1)
        self.show('pick', 2, 'next')
        self.selected(2, 'lock')
        self.show('book', 2)
        self.show('book', 1, 'route-1')
        self.selected(1, 'lock')
        self.state['confirmedAugmentIds'] = [3132]  # exclusive to the home-office build
        self.show('book', 1)
        self.show('shop', 1)
        self.show('shop', 1, 'shop-routes')
        self.show('shop', 0, 'policy-auto')
        self.selected(0, 'auto')
        self.assertEqual(self.hud.progress.route(0)['id'], 'draven-home-office')
        self.show('shop', 0)
        self.show('tab', 0)
        self.state['confirmedAugmentIds'] = []
        self.show('book', 0)
        self.selected(None, 'auto')

    def test_manual_ignores_paging_shortcuts_and_removed_controls(self):
        self.show('book', 0)
        self.show('book', 1, 'route-1')
        obsolete = {'next','prev','policy-auto','policy-lock','policy-follow','follow-route'}
        self.assertFalse(obsolete & self.hud.panel.spots.keys())
        self.hud.panel.actions.extend(['next','route-999','route--1','policy-auto','policy-lock','follow-route'])
        for keys in ((), (0x10, 0x27), (), (0x10, 0x25)):
            self.assertTrue(self.hud.show(self.owner, 'book', self.state, True,
                                          lambda k: 0x8000 if k in keys else 0))
            self.assertFalse({'next', 'prev'} & self.hud.panel.spots.keys())
            self.selected(1)

    def test_queued_tab_click_survives_immediate_release_dismiss_and_switch(self):
        self.assertTrue(self.poll(0xC0))
        self.show('book', 0)
        self.hud.panel.actions.append('route-1')
        self.assertFalse(self.poll())
        self.hud.hide()  # No additional manual render before releasing ~.
        self.selected(1)
        self.show('tab', 1)
        self.assertTrue(self.poll(entry=True))
        self.show('book', 1)
        self.hud.panel.actions.extend(['route-2', 'dismiss', 'route-3'])
        self.assertFalse(self.hud.show(self.owner, 'book', self.state, False, None, visit=self.hud.book.visit))
        self.assertFalse(self.hud.book.pinned)
        self.selected(2)
        self.show('shop', 2)
        self.assertTrue(self.poll(entry=True))
        self.show('book', 2)
        self.hud.panel.actions.append('route-3')
        self.assertFalse(self.poll(tab=True))
        self.show('tab', 3)
        self.selected(3)
        self.show('pick', 3)

    def test_open_manual_repaints_confirmed_runes_and_inventory_without_losing_tab(self):
        self.assertTrue(self.poll(entry=True))
        self.state.update(confirmedAugmentIds=[], inventoryIds=[])
        self.show('book', 0)
        self.show('book', 1, 'route-1')
        panel = self.hud.panel
        first = panel.image.tobytes()
        uploads = panel.uploads
        route = self.hud.progress.route(1)
        rune, item = route['runes'][0]['id'], route['items'][0]['id']
        self.state['held'] = [{'runeId': rune, 'evidence': 'candidate'}]
        self.show('book', 1)
        self.assertEqual(panel.uploads, uploads)
        self.state['confirmedAugmentIds'] = [rune]
        self.show('book', 1)
        self.assertEqual(panel.uploads, uploads + 1)
        self.assertEqual(self.hud.progress.held, {rune})
        with_rune = panel.image.tobytes()
        self.assertNotEqual(with_rune, first)
        self.state['inventoryIds'] = [item]
        self.show('book', 1)
        self.assertEqual(panel.uploads, uploads + 2)
        self.assertEqual(self.hud.progress.inventory, (item,))
        self.assertNotEqual(panel.image.tobytes(), with_rune)
        self.state['inventoryIds'] = []
        self.show('book', 1)
        self.assertEqual(panel.image.tobytes(), with_rune)
        self.state['confirmedAugmentIds'] = []
        self.show('book', 1)
        self.assertEqual(panel.image.tobytes(), first)
        self.selected(1)

    def test_snapshot_reorder_follows_route_id_and_drop_releases_it(self):
        self.show('book', 0)
        self.show('book', 2, 'route-2')
        rows = self.hud.progress.routes
        chosen = rows[2]['id']
        with patch.object(overlay, 'revision', return_value='reorder'), \
                patch.object(overlay, '_champion_routes', return_value=rows[1:]):
            self.show('tab', 1)
            self.selected(1)
            self.assertEqual(self.hud.progress.route(self.hud.route)['id'], chosen)
        with patch.object(overlay, 'revision', return_value='removed'), \
                patch.object(overlay, '_champion_routes', return_value=rows[:2]):
            self.show('book', 0)
            self.selected(None, 'auto')

    def test_new_game_or_changed_hero_drops_previous_choice(self):
        for changed in ('window','game-end','hero'):
            with self.subTest(changed=changed):
                self.show('book', 0)
                self.show('book', 1, 'route-1')
                self.selected(1)
                if changed == 'window':
                    self.owner.target_hwnd += 1
                elif changed == 'game-end':
                    self.hud.identity = None  # overlay.py on game_end, even with a reused window
                else:
                    self.state['heroId'] = 11
                self.show('tab', 0)
                self.selected(None, 'auto')

    def test_no_gear_hides_shop_without_resetting_the_selection(self):
        rows = list(self.hud.progress.routes)
        rows[1] = dict(rows[1], items=[])
        self.hud.progress.routes = rows
        self.show('book', 0)
        self.show('book', 1, 'route-1')
        self.assertFalse(self.hud.show(self.owner, 'shop', self.state, False, None))
        self.assertFalse(self.hud.panel.spots)
        self.show('tab', 1)
        self.selected(1)

    def personal_profile(self):
        profile = Path(self.enterContext(TemporaryDirectory())) / 'personal-playbooks.json'
        self.enterContext(patch.object(client, 'PERSONAL_FILE', profile))
        self.enterContext(patch.dict(os.environ, {'LOL_ASSET_ROOT': str(_fixture_payload()/'dist/assets')}))
        row = dict(id='user-123', heroId=119, title='我的饮血流', runes=[3048],
                   backup=[1134], items=[3072], itemAlternatives=[3031],
                   enabled=True, isDefault=True, how='先回城补饮血剑。')

        def save(**changes):
            profile.write_text(json.dumps(dict(version=1, routes=[dict(row, **changes)])), encoding='utf-8')
            client.personal_revision(119, force=True)

        save()
        return save

    def test_personal_default_on_next_match_and_live_edit_by_id(self):
        save = self.personal_profile()
        self.show('book', 1)  # Saving a new default must not interrupt the current match.
        self.assertEqual(self.hud.progress.route(1)['id'], 'draven-home-office')
        self.assertEqual(self.hud.progress.routes[-1]['kind'], 'stats')
        self.hud.identity = None
        self.show('book', 0)
        self.selected(0)
        self.assertEqual(len(self.hud.progress.routes), 5)
        self.assertEqual(self.hud.progress.route(0)['id'], 'user-123')
        self.assertEqual(self.hud.progress.route(0)['items'][0]['name'], '饮血剑')
        self.assertFalse(self.hud.progress.held)
        self.assertIsNone(self.hud.progress.inventory)
        self.show('tab', 0)
        self.show('pick', 0)
        self.hud.shop_anchor = (1310, 180, 1)
        self.show('shop', 0)
        save(title='改名测试', isDefault=False, items=[])
        self.show('book', 1)
        self.selected(1)
        self.assertEqual(self.hud.progress.route(1)['title'], '改名测试')
        self.hud.shop_anchor = (1310, 180, 1)
        self.assertFalse(self.hud.show(self.owner, 'shop', self.state, False, None))
        save(enabled=False, isDefault=False)
        self.show('tab', 0)
        self.selected(None, 'auto')
        self.assertEqual(len(self.hud.progress.routes), 4)

    def test_real_draft_click_survives_reorder_and_takes_priority_over_default_once(self):
        import overlay as windows
        dock = object.__new__(windows.Shower)
        dock.panel, dock.mode = Mock(), 'draft'
        dock.draft_event = {'draft': {'selfChampionId':119}}
        target = (101,(0,0,1226,692),'client')
        with patch.object(windows, 'Panel', return_value=Mock()) as panel:
            dock.refresh_draft_right(target, dock.draft_event['draft'])
            panel.return_value.take_actions.return_value = ['draft-route-0']
            with patch.object(dock, 'refresh_draft'):
                dock.consume_actions(panel.return_value)
            self.assertEqual(dock.draft_choice.route, 'draven-home-office')
            self.personal_profile()
            dock.refresh_draft_right(target, dock.draft_event['draft'])
            self.assertEqual(dock.draft_route, 1)
        choice = dock.draft_choice
        loading = choice.advance({'heroId':119, 'state':'waiting'}, choice.at+1, 12)
        entering = loading.advance(dict(self.state, t=1.2), choice.at+2, 12)
        self.hud.identity = None
        self.hud.sync_state(self.owner, self.state, draft_choice=entering)
        self.show('book', 1)
        self.selected(1)
        self.assertEqual(self.hud.progress.route(1)['id'], choice.route)
        self.hud.identity = None
        self.show('book', 0)
        self.selected(0)

    def test_draft_choice_cannot_cross_dodge_gap_hero_or_mode_change(self):
        choice = client.DraftChoice(119, 'draven-home-office', 0)
        live = dict(self.state, t=1.2)
        loading = choice.advance(dict(state='loading', heroId=119), 1, 12)
        self.assertIsNone(choice.advance(live, 2, 12))
        self.assertIsNone(choice.advance(dict(state='champ_select', heroId=11), 2, 12))
        self.assertIsNone(choice.advance(dict(state='offline'), 2, 12))
        self.assertIsNone(loading.advance(dict(state='champ_select', heroId=119), 2, 12))
        self.assertIsNone(loading.advance(live, 15, 12))
        self.assertIsNone(loading.advance(dict(live, heroId=11), 2, 12))
        self.assertIsNone(loading.advance(dict(live, gameMode='CLASSIC'), 2, 12))
        self.assertIsNone(loading.advance(dict(live, t=950), 2, 12))


if __name__ == '__main__':
    unittest.main()
