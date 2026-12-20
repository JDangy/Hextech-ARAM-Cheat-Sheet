"""Cross-check the offline title table against the project's hero roster."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

# Preserve the packaged vision path when the release verifier supplies one.
sys.path.append(str(Path(__file__).resolve().parent / 'src'))
import champion_titles as titles


class ChampionTitles(unittest.TestCase):
    def test_complete_roster(self):
        path = titles._FILE.with_name('mvp-data.json')
        champions = json.loads(path.read_text(encoding='utf-8-sig'))['heroes']
        expected = {str(row['id']): row['title'] for row in champions}
        self.assertEqual(len(expected), 173)
        self.assertEqual(titles._titles(), expected)

    def test_title_takes_precedence_over_name(self):
        for ident, name, title in (
            (904, '亚恒', '不落魔锋'), (79, '古拉加斯', '酒桶'),
            (23, '泰达米尔', '蛮族之王'), (157, '亚索', '疾风剑豪'),
            (103, '阿狸', '九尾妖狐'), (119, '德莱文', '荣耀行刑官'),
        ):
            with self.subTest(id=ident):
                self.assertEqual(titles.champion_title(ident, name), title)
                self.assertEqual(titles.champion_title(str(ident), ''), title)

    def test_unknown_ids_keep_name(self):
        for ident in (None, '', 0, -1, 99999, 'not-an-id', True):
            self.assertEqual(titles.champion_title(ident, '原名'), '原名')
        self.assertEqual(titles.champion_title(None, None), '')

    def test_missing_or_invalid_title_data(self):
        self.addCleanup(titles._titles.cache_clear)
        for raw in (OSError(), 'bad JSON', '[]', '{"904":"  "}', '{"904":null}'):
            with self.subTest(raw=raw), patch.object(Path, 'read_text', side_effect=[raw]) as read:
                titles._titles.cache_clear()
                self.assertEqual(titles.champion_title(904, '亚恒'), '亚恒')
                self.assertEqual(titles.champion_title(904, '亚恒'), '亚恒')
                read.assert_called_once()


if __name__ == '__main__':
    unittest.main()
