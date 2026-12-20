import unittest
from overlay_hotkey import GameHotkey
from overlay_policy import DisplayPolicy

class HotkeyLivePath(unittest.TestCase):
    def test_game_swallowing_native_message_still_gets_one_foreground_edge(self):
        key=GameHotkey(register=lambda *a:1,unregister=lambda *a:1)
        down=lambda vk:0x8000
        self.assertTrue(key.pressed(0,True,1,down))
        self.assertFalse(key.pressed(1,True,1.1,down))
        self.assertFalse(key.pressed(0,True,2,down))
        self.assertFalse(key.pressed(0,False,3,down))
        self.assertTrue(key.pressed(0,True,4,down))

    def test_unmodified_letter_does_not_toggle(self):
        key=GameHotkey(register=lambda *a:1,unregister=lambda *a:1)
        self.assertFalse(key.pressed(0,True,1,lambda vk:0x8000 if vk==ord('K') else 0))

    def test_closed_manual_stays_hidden_during_death_heartbeats(self):
        p=DisplayPolicy();p.update_state({'state':'death','heroId':82},0)
        p.manual=True;self.assertEqual(p.choose(1),'strategy')
        p.manual=False;p.suppressed=True
        for t in range(2,21):
            p.update_state({'state':'death','heroId':82,'respawn':20-t},t)
            self.assertIsNone(p.choose(t))
        p.update_state({'state':'in_game','heroId':82},22)
        p.update_state({'state':'death','heroId':82},23)
        self.assertIsNone(p.choose(23))
