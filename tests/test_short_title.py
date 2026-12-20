import unittest
from unittest.mock import patch
from PIL import Image,ImageDraw
import ocr_cards

class ShortTitle(unittest.TestCase):
    def image(self):
        image=Image.new('RGB',(660,97),(8,17,23))
        ImageDraw.Draw(image).rectangle((290,30,380,65),fill='white')
        return image

    def test_synthetic_prefix_without_a_real_title_cannot_become_a_card(self):
        with patch.object(ocr_cards,'ocr_lines',return_value=[{'text':'强化符文'}]):
            self.assertEqual(ocr_cards.recover_short_title(self.image()),[])

    def test_disagreeing_exact_titles_are_not_used(self):
        with patch.object(ocr_cards,'ocr_lines',side_effect=[[{'text':'强化符文溢流'}],[{'text':'强化符文惊惧'}]]):
            self.assertEqual(ocr_cards.recover_short_title(self.image()),[])

    def test_a_typo_does_not_trigger_two_character_fuzzy_matching(self):
        with patch.object(ocr_cards,'ocr_lines',return_value=[{'text':'强化符文益流'}]):
            self.assertEqual(ocr_cards.recover_short_title(self.image()),[])

    def test_two_exact_agreeing_reads_return_the_catalog_card(self):
        with patch.object(ocr_cards,'ocr_lines',return_value=[{'text':'强化符文溢流'}]):
            result=ocr_cards.recover_short_title(self.image())
        self.assertEqual([r['id'] for r in result],[1311])

    def test_every_nonempty_catalog_title_remains_exactly_matchable(self):
        for entry in ocr_cards.NAMES:
            if not ocr_cards.norm(entry['name']):continue
            with self.subTest(name=entry['name']):
                # Several catalog IDs share a title; this check concerns the
                # recognizer accepting title text, not disambiguating those IDs.
                matched,score=ocr_cards.match_name(entry['name'])
                self.assertEqual(ocr_cards.norm(matched['name']),ocr_cards.norm(entry['name']))
                self.assertEqual(score,1.)

    def test_one_character_catalog_name_and_ocr_punctuation_are_exact(self):
        for value in ('邦！','邦!','邦',"邦'",'邦’','邦"'):
            with self.subTest(text=value):
                entry,score=ocr_cards.match_name(value)
                self.assertEqual(entry['id'],2111)
                self.assertEqual(score,1.)

    def test_short_unknown_text_is_never_fuzzy_matched_to_bonk(self):
        for value in ('','！','那','帮','邦击','强化符文邦'):
            with self.subTest(text=value):
                self.assertIsNone(ocr_cards.match_name(value))

    def test_one_glyph_recovery_requires_two_agreeing_exact_reads(self):
        image=Image.new('RGB',(660,97),(8,17,23))
        ImageDraw.Draw(image).rectangle((310,30,342,65),fill='white')
        with patch.object(ocr_cards,'ocr_lines',return_value=[{'text':'强化符文邦！'}]) as ocr:
            result=ocr_cards.recover_short_title(image)
        self.assertEqual([r['id'] for r in result],[2111])
        self.assertEqual(ocr.call_count,2)

    def test_disagreeing_one_character_recovery_is_rejected(self):
        with patch.object(ocr_cards,'ocr_lines',side_effect=[[{'text':'强化符文邦！'}],[{'text':'强化符文溢流'}]]):
            self.assertEqual(ocr_cards.recover_short_title(self.image()),[])

if __name__=='__main__':unittest.main()
