"""The assistant can report a mode but cannot edit, restore or back up game.cfg."""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.append(str(Path(__file__).parent / 'src'))
import game_cfg


class ReadOnlyMode(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.cfg = self.install('国服 游戏', 0)
        self.other = self.install('另一个', 2)
        for p in (patch.dict(os.environ, LOL_GAME_CFG=''),
                  patch.object(game_cfg, '_installed_configs', return_value=[self.other]),
                  patch.object(game_cfg, '_active_images', return_value=[])):
            p.start()
            self.addCleanup(p.stop)

    def install(self, name, mode):
        game = self.root / name / 'Game'
        cfg = game / 'Config' / 'game.cfg'
        cfg.parent.mkdir(parents=True)
        cfg.write_bytes(f'[General]\r\nWindowMode={mode}\r\n'.encode())
        (game/'League of Legends.exe').touch()
        return cfg

    def test_active_game_overrides_client_and_old_install(self):
        game_cfg._active_images.return_value = [self.other.parents[2]/'LeagueClient.exe',
                                                self.cfg.parents[1]/'League of Legends.exe']
        self.assertEqual(game_cfg.find_cfg(), str(self.cfg))
        game_cfg._installed_configs.assert_not_called()

    def test_client_layouts_resolve_to_the_same_installation(self):
        for exe in ('LeagueClient/LeagueClient.exe', 'LeagueClient/LeagueClientUx.exe', 'LeagueClient.exe'):
            with self.subTest(exe=exe):
                game_cfg._active_images.return_value = [self.cfg.parents[2]/exe]
                self.assertEqual(game_cfg.find_cfg(), str(self.cfg))

    def test_unavailable_active_config_does_not_use_unrelated_install(self):
        for images in (None, [None], [self.root/'无配置'/'LeagueClient.exe']):
            game_cfg._active_images.return_value = images
            self.assertIsNone(game_cfg.find_cfg())
        game_cfg._active_images.side_effect = PermissionError
        self.assertIsNone(game_cfg.find_cfg())
        game_cfg._installed_configs.assert_not_called()

    def test_multiple_active_installations_are_ambiguous(self):
        game_cfg._active_images.return_value = [p.parents[2]/'LeagueClient.exe' for p in (self.cfg,self.other)]
        self.assertIsNone(game_cfg.find_cfg())

    def test_idle_requires_one_distinct_install_and_ignores_orphaned_files(self):
        self.assertEqual(game_cfg.find_cfg(), str(self.other))
        game_cfg._installed_configs.return_value = [self.cfg,self.other,self.cfg]
        self.assertIsNone(game_cfg.find_cfg())
        (self.other.parents[1]/'League of Legends.exe').unlink()
        self.assertEqual(game_cfg.find_cfg(), str(self.cfg))

    def test_explicit_fixture_is_isolated_even_when_missing(self):
        os.environ['LOL_GAME_CFG'] = str(self.cfg)
        self.assertEqual(game_cfg.find_cfg(), str(self.cfg))
        os.environ['LOL_GAME_CFG'] = str(self.root/'missing.cfg')
        self.assertIsNone(game_cfg.find_cfg())
        game_cfg._active_images.assert_not_called()

    def test_modes_and_unknown_values(self):
        for raw, expected in ((b'WindowMode=0\r\n', 0), (b'[General]\n  WindowMode = 1 ; test', 1),
                              (b'\xef\xbb\xbfWindowMode=2', 2), (b'WindowMode=23', None),
                              (b'#WindowMode=1', None), (b'WindowMode=1\nWindowMode=0', None)):
            with self.subTest(raw=raw):
                self.cfg.write_bytes(raw)
                self.assertEqual(game_cfg.read_mode(self.cfg), expected)
        with patch.object(Path, 'read_bytes', side_effect=PermissionError):
            self.assertIsNone(game_cfg.read_mode(self.cfg))
        self.assertIsNone(game_cfg.read_mode(None))

    def test_no_write_or_restore_on_repeated_queries_or_old_cli(self):
        os.environ['LOL_GAME_CFG'] = str(self.cfg)
        backup = self.cfg.with_suffix('.cfg.before-borderless.bak')
        backup.write_bytes(b'WindowMode=1\n')
        def contents():
            return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.cfg.parent.iterdir()}
        before = contents()
        for args, code in (([], 0), (['--set','2'], 2), (['--restore'], 2), ([], 0)):
            with patch.object(sys,'argv',['game_cfg.py',*args]), redirect_stdout(io.StringIO()):
                self.assertEqual(game_cfg.main(), code)
        self.assertEqual(contents(), before)
        self.assertFalse(hasattr(game_cfg, 'set_mode') or hasattr(game_cfg, 'restore'))

    def test_supervisor_no_longer_touches_game_configuration(self):
        source = Path(game_cfg.__file__).with_name('start.py').read_text(encoding='utf-8-sig')
        for marker in ('game_cfg', 'game.cfg', 'WindowMode', 'ensure_borderless'):
            self.assertNotIn(marker, source)


if __name__ == '__main__':
    unittest.main()
