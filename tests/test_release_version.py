"""Regression checks for release-number carry and legacy history handling."""
import json
from pathlib import Path
import unittest

from tools.release_version import release_label


class ReleaseVersionTest(unittest.TestCase):
    def test_carries_at_one_hundred_in_each_position(self):
        for number, expected in ((0, '0.0.0'), (1, '0.0.1'), (99, '0.0.99'),
                                 (100, '0.1.0'), (101, '0.1.1'),
                                 (128, '0.1.28'), (129, '0.1.29'),
                                 (9999, '0.99.99'), (10000, '1.0.0')):
            with self.subTest(number=number):
                self.assertEqual(release_label(number), expected)

    def test_rejects_invalid_sequence_numbers(self):
        for number in (-1, True, 1.5, '129', None):
            with self.subTest(number=number), self.assertRaises(ValueError):
                release_label(number)

    def test_existing_history_keeps_legacy_labels_and_next_number_is_contiguous(self):
        history = json.loads((Path(__file__).parent/'release-history.json').read_text(encoding='utf-8'))
        numbered = history['numberedBuilds']
        numbers = [entry['number'] for entry in numbered]
        self.assertEqual(numbers, list(range(numbers[0], numbers[-1] + 1)))
        old_100 = next(entry for entry in numbered if entry['number'] == 100)
        self.assertEqual(old_100['version'], '0.0.100')
        self.assertIn('0.0.100', old_100['path'])


if __name__ == '__main__':
    unittest.main()
