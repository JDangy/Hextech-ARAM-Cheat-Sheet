"""Pick ribbon: exercise real rendering and the local Win32 bitmap update."""
import ctypes
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from game_playbook import CardMatch, _champion_routes
from pick_banner import render_pick_banner
from pick_sparkle import PickSparkle
from playbook_overlay import PlaybookHUD
from test_playbook_overlay import RecordingPanel
from win_overlay import Panel


class PickSparkleTests(unittest.TestCase):
    @patch('playbook_overlay.Panel',RecordingPanel)
    @patch('choice_glow_hud.animations_enabled',return_value=True)
    def test_live_light_setting_only_removes_effects_from_existing_banner(self, animations):
        route = _champion_routes(24)[0]
        rows = [dict(r,choiceContext={'kind':'augment'}) for r in route['runes'][:3]]
        offer = {'heroId':24,'slots':[[r['name']] for r in rows],'winrate':{'rows':rows}}
        owner = SimpleNamespace(target_hwnd=17,target_rect=(0,0,1920,1080),mon={},log_path=None)
        hud = PlaybookHUD(self.fail)
        def show(mode):
            hud.apply_settings(hud.settings._replace(choice_effect_mode=mode))
            self.assertTrue(hud.show(owner,'pick',{'heroId':24},False,None,offer=offer))
            self.assertEqual(hud._pick_sparks is not None, mode == 'full')
            return hud.panel.image.tobytes()
        normal = show('full')
        buttons = hud.panel.spots.copy()
        self.assertEqual(show('static'), normal)
        self.assertNotEqual(show('off'), normal)
        self.assertEqual(hud.panel.spots, buttons)
        self.assertEqual(show('full'), normal)

    def test_single_double_backup_and_ineligible(self):
        routes = _champion_routes(24)
        first, second = routes[0]['runes'][:2]
        third = routes[0]['backup'][0]
        for count in (3,4):
            for chosen in ([], [first], [first,second], [first,third]):
                slots = [CardMatch(r['id'], ((0, r is not third),)) for r in chosen]
                slots.append(CardMatch(routes[0]['runes'][3]['id'], ((1,True),)))
                img, controls = render_pick_banner(routes,0,3840,2,None,range(count),slots)
                self.assertEqual({m[0] for m in controls.starred},{r['id'] for r in chosen})
                self.assertFalse(set(controls)-{'prev','next'})
                fx = PickSparkle(img,controls.starred)
                first_frame = fx.frame(1, 0.)
                flash = fx.frame(1, 1.)
                self.assertEqual(len(flash),len(chosen))
                idle = fx.frame(1,3.)
                later = fx.frame(1,3.5)
                replay = fx.frame(2,3.51)
                for a,b,c,d,e in zip(first_frame,flash,idle,later,replay):
                    self.assertTrue(np.array_equal(a[2],e[2]))
                    self.assertFalse(np.array_equal(c[2],d[2]))
                    self.assertGreater(int(b[2].sum()), int(c[2].sum()))
                    self.assertTrue(np.all(b[2][:,:,:3] <= b[2][:,:,3:]))

    @patch('playbook_overlay.Panel',RecordingPanel)
    def test_current_banner_only_and_reduced_motion(self):
        route = _champion_routes(24)[0]
        rows = [dict(r,choiceContext={'kind':'augment'}) for r in route['runes'][:3]]
        offer = {'heroId':24,'slots':[[r['name']] for r in rows],'winrate':{'rows':rows}}
        owner = SimpleNamespace(target_hwnd=17,target_rect=(0,0,1920,1080),mon={},log_path=None)
        hud = PlaybookHUD(self.fail)
        def show(scene='pick'):
            self.assertTrue(hud.show(owner,scene,{'heroId':24},False,None,offer=offer))
        with patch('choice_glow_hud.animations_enabled', return_value=True):
            show()
            panel = hud.panel
            panel.update_playbook_lights = Mock()
            hud.update_pick_sparks(1,now=0)
            show()
            hud.update_pick_sparks(1,now=1)
            self.assertEqual(panel.uploads,1)
            self.assertEqual(panel.update_playbook_lights.call_count,2)
            show('tab')
            hud.update_pick_sparks(1,now=3)
            self.assertEqual(panel.update_playbook_lights.call_count,2)
        with patch('choice_glow_hud.animations_enabled', return_value=False):
            show()
            hud.update_pick_sparks(2,now=4)
            self.assertEqual(panel.update_playbook_lights.call_count,2)

    @patch('win_overlay.foreground',return_value=17)
    def test_bitmap_does_not_move_or_change_controls(self,fg):
        buf = (ctypes.c_ubyte*400)()
        panel = SimpleNamespace(visible=True,disabled=False,backgrounded=False,_hbmp=1,
            _bits=ctypes.cast(buf,ctypes.c_void_p),view_kind='playbook',size=(10,10),
            _bitmap_size=(10,10),target_hwnd=17,_commit_bitmap=Mock())
        Panel.update_playbook_lights(panel,[(2,3,np.full((4,5,4),155,np.uint8))])
        expected = np.zeros((10,10,4),np.uint8)
        expected[3:7,2:7] = 155
        self.assertEqual(bytes(buf),expected.tobytes())
        fg.return_value = 18
        Panel.update_playbook_lights(panel,[(2,3,np.zeros((4,5,4),np.uint8))])
        self.assertEqual(bytes(buf),expected.tobytes())
        panel._commit_bitmap.assert_called_once_with(10,10)


if __name__ == '__main__':
    unittest.main()
