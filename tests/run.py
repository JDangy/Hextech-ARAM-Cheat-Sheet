"""Run the public release tests against a fresh, isolated runtime."""
from pathlib import Path
import sys
import unittest

tests = Path(__file__).resolve().parent
payload = Path(sys.argv[1]).resolve()
sys.path[:0] = [str(payload / 'mvp/vision'), str(tests), str(tests.parent)]

# Raw player screenshots, videos and old deployment records are not distributed.
PRIVATE_FIXTURES = {
    'test_missing_offer_ids_and_partial_nami_caption_use_real_card_portraits',
    'test_reported_kayle_portrait_mismatch_keeps_all_three_card_readings',
    'test_dim_native_cards_and_one_unreadable_slot_keep_confirmed_readings',
    'test_sona_offer_and_badge_survive_repeated_light_over_the_left_rail',
    'test_native_card_count_survives_the_light_and_expires_on_gameplay',
    'test_real_continuous_light_does_not_fake_old_card_count',
    'test_rank_sweep_stays_on_rank_numeral_in_native_three_and_four_card_replays',
    'test_recorded_kiwi_frame_finds_ten_cards_and_repositions_local_player',
    'test_real_loading_capture_only_paints_two_card_rows_and_retires_them',
    'test_existing_history_keeps_legacy_labels_and_next_number_is_contiguous',
}


def filtered(group):
    for test in group:
        if isinstance(test, unittest.TestSuite):
            yield from filtered(test)
        else:
            name = test.id()
            if '.ArchivedChoiceAtlasTest.' in name:
                continue  # the legacy atlas renderer is not in current releases
            if '.ScoreboardRecognition.' in name or name.rsplit('.', 1)[-1] in PRIVATE_FIXTURES:
                cls = type(test)
                method = test._testMethodName
                setattr(cls, method, unittest.skip('private replay or history')(getattr(cls, method)))
            yield test


suite = unittest.defaultTestLoader.discover(str(tests), pattern='test_*.py')
result = unittest.TextTestRunner(verbosity=1).run(unittest.TestSuite(filtered(suite)))
sys.exit(0 if result.wasSuccessful() else 1)
