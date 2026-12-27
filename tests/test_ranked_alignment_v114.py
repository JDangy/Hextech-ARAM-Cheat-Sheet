"""Comprehensive v0.1.114 regression tests for:
  - Bug 1: Hidden/streamer-mode players on Tab (no missing top row, strict 5-lane alignment,
    2999 live_playerlist supplement without empty-puuid dedup, 4v5 slot preservation, stopwatch sync).
  - Bug 2: Loading screen 5-lane alignment across `loading` & `waiting` phases, premade (`双排`/`3黑`)
    binding preservation, zero overlap/clipping across 6+ resolutions & 125% DPI, hidden+premade guard.
  - Bug 3: BP pick-order swap Mode A (`actions` actorCellId swap) & Mode B (`myTeam` reorder),
    pre-lock swap, position swap (`positionSwaps`), zero-network-delay stats reorder, identity-bound
    manual lane overrides, and `ranked_bp_final_lanes` carryover.
"""
from __future__ import annotations

import io
import json
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / 'src'
if not any(Path(p).name == 'vision' for p in sys.path) and str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def _import_overlay_offline():
    try:
        import overlay as _ov
        return _ov
    except (ModuleNotFoundError, FileNotFoundError):
        pass
    for mod in ('cv2', 'mss', 'mss.exception', 'match_headliner'):
        if mod not in sys.modules:
            m = types.ModuleType(mod)
            if mod == 'cv2':
                m.setNumThreads = lambda *a: None
                m.error = RuntimeError
            elif mod == 'mss.exception':
                m.ScreenShotError = type('ScreenShotError', (Exception,), {})
            elif mod == 'match_headliner':
                m.pick_headliner = lambda *a, **k: None
                m.label = lambda *a, **k: ''
            sys.modules[mod] = m
    import overlay as _ov
    return _ov


import game_states as gs
import ranked_bp_overlay as bp_ov
import ranked_counter as rc
import ranked_insights as ri
import ranked_spell_stopwatch as rss
import ranked_stats as rs
import ranked_stats_views as rsv


def _mk_puuid(idx: int) -> str:
    return f'{idx:08x}-1111-2222-3333-444444444444'


def _mk_player(
    cid: int,
    pos: str | None,
    *,
    status: str = 'ok',
    tier: str = 'EMERALD',
    div: str = 'I',
    lp: int = 62,
    wins: int = 44,
    losses: int = 30,
    kda: float = 3.4,
    is_self: bool = False,
    premade_label: str = '',
    premade_gid: int | None = None,
    item_gold: int | None = None,
    cell_id: int | None = None,
    puuid: str | None = None,
) -> dict:
    if status != 'ok':
        rec = rs.hidden_player_stats(
            puuid=puuid, champion_id=cid, position=pos, is_self=is_self, reason='hidden',
        )
        if premade_label:
            rec['premadeLabel'] = premade_label
            rec['premadeGroupId'] = premade_gid
        if item_gold is not None:
            rec['itemGold'] = item_gold
        if cell_id is not None:
            rec['cellId'] = cell_id
        return rec
    games = wins + losses
    wr = round(wins / games, 4) if games > 0 else None
    rec = {
        'status': 'ok',
        'reason': 'ok',
        'championId': cid,
        'position': pos,
        'puuid': puuid,
        'isSelf': is_self,
        'isBot': False,
        'primaryRank': {
            'tier': tier, 'division': div, 'lp': lp,
            'wins': wins, 'losses': losses, 'lossesKnown': True,
            'games': games, 'winRate': wr,
        },
        'tierLabel': f'{rs.TIER_LABELS_ZH.get(tier, tier)}{div} {lp}LP',
        'recentGames': 20,
        'recentWinRate': wr,
        'kda': kda,
        'champGames': 12,
        'champWinRate': 0.58,
        'streakTag': '',
        'premadeGroupId': premade_gid,
        'premadeLabel': premade_label,
        'premadeSize': 2 if premade_label == '双排' else (3 if premade_label == '3黑' else 0),
        'archetypeTag': None,
        'tiltTag': '',
        'coreTag': '',
        'dataSource': 'sgp',
        'historyPending': False,
    }
    if item_gold is not None:
        rec['itemGold'] = item_gold
    if cell_id is not None:
        rec['cellId'] = cell_id
    return rec


class _JsonResp:
    def __init__(self, payload: dict):
        self.status = 200
        self._buf = io.BytesIO(json.dumps(payload).encode('utf-8'))

    def read(self, *args, **kwargs):
        return self._buf.read(*args, **kwargs)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class Bug1TabHiddenTopAlignmentTests(unittest.TestCase):
    def test_streamer_mode_omitted_blue_top_supplemented_from_2999_with_gold_and_aligned(self):
        """Blue top omitted by gameflow (streamer mode, puuid='') is supplemented from 2999 with 3100g & sits at row 0."""
        # Gameflow only lists 4 Blue players (jungle..utility) and 5 Red players.
        gf_session = {
            'gameData': {
                'queue': {'id': 420, 'type': 'RANKED_SOLO_5x5', 'gameMode': 'CLASSIC'},
                'teamOne': [
                    {'puuid': _mk_puuid(2), 'championId': 64, 'selectedPosition': 'JUNGLE'},
                    {'puuid': _mk_puuid(3), 'championId': 103, 'selectedPosition': 'MIDDLE'},
                    {'puuid': _mk_puuid(4), 'championId': 222, 'selectedPosition': 'BOTTOM'},
                    {'puuid': _mk_puuid(5), 'championId': 412, 'selectedPosition': 'UTILITY'},
                ],
                'teamTwo': [
                    {'puuid': _mk_puuid(6), 'championId': 114, 'selectedPosition': 'TOP'},
                    {'puuid': _mk_puuid(7), 'championId': 234, 'selectedPosition': 'JUNGLE'},
                    {'puuid': _mk_puuid(8), 'championId': 238, 'selectedPosition': 'MIDDLE'},
                    {'puuid': _mk_puuid(9), 'championId': 51, 'selectedPosition': 'BOTTOM'},
                    {'puuid': _mk_puuid(10), 'championId': 111, 'selectedPosition': 'UTILITY'},
                ],
            }
        }
        # 2999 live_playerlist has all 10 players including Blue Top Darius (122) with itemGold=3100.
        live_pl = [
            {'championId': 122, 'team': 'ORDER', 'position': 'TOP', 'items': [{'itemID': 3071, 'count': 1}], 'isBot': False},
            {'championId': 64, 'team': 'ORDER', 'position': 'JUNGLE', 'items': [{'itemID': 3071, 'count': 1}], 'isBot': False},
            {'championId': 103, 'team': 'ORDER', 'position': 'MIDDLE', 'items': [{'itemID': 3071, 'count': 1}], 'isBot': False},
            {'championId': 222, 'team': 'ORDER', 'position': 'BOTTOM', 'items': [{'itemID': 3071, 'count': 1}], 'isBot': False},
            {'championId': 412, 'team': 'ORDER', 'position': 'UTILITY', 'items': [{'itemID': 3071, 'count': 1}], 'isBot': False},
            {'championId': 114, 'team': 'CHAOS', 'position': 'TOP', 'items': [{'itemID': 3071, 'count': 1}], 'isBot': False},
            {'championId': 234, 'team': 'CHAOS', 'position': 'JUNGLE', 'items': [{'itemID': 3071, 'count': 1}], 'isBot': False},
            {'championId': 238, 'team': 'CHAOS', 'position': 'MIDDLE', 'items': [{'itemID': 3071, 'count': 1}], 'isBot': False},
            {'championId': 51, 'team': 'CHAOS', 'position': 'BOTTOM', 'items': [{'itemID': 3071, 'count': 1}], 'isBot': False},
            {'championId': 111, 'team': 'CHAOS', 'position': 'UTILITY', 'items': [{'itemID': 3071, 'count': 1}], 'isBot': False},
        ]
        extracted = rs.extract_gameflow_players(gf_session, live_playerlist=live_pl, self_puuid=_mk_puuid(3))
        self.assertEqual(len(extracted['teamOne']), 5)
        self.assertEqual(len(extracted['teamTwo']), 5)
        self.assertEqual(len(extracted['players']), 10)
        darius_raw = next(p for p in extracted['teamOne'] if p['championId'] == 122)
        self.assertEqual(darius_raw['position'], 'top')
        self.assertIsNone(darius_raw['puuid'])

        # Multiple streamer-mode players with empty puuid must NEVER be deduplicated/merged!
        gf_two_hidden = {
            'gameData': {
                'queue': {'id': 420, 'type': 'RANKED_SOLO_5x5', 'gameMode': 'CLASSIC'},
                'teamOne': [
                    {'puuid': '', 'summonerId': 0, 'championId': 122, 'selectedPosition': ''},
                    {'puuid': '', 'summonerId': 0, 'championId': 64, 'selectedPosition': 'JUNGLE'},
                    {'puuid': _mk_puuid(3), 'championId': 103, 'selectedPosition': 'MIDDLE'},
                    {'puuid': _mk_puuid(4), 'championId': 222, 'selectedPosition': 'BOTTOM'},
                    {'puuid': _mk_puuid(5), 'championId': 412, 'selectedPosition': 'UTILITY'},
                ],
                'teamTwo': gf_session['gameData']['teamTwo'],
            }
        }
        ext2 = rs.extract_gameflow_players(gf_two_hidden, live_playerlist=None)
        self.assertEqual(len(ext2['teamOne']), 5)
        # Lone unknown position (122) with 4 known lanes (jg, mid, bot, sup) lands in slot 0 (top)!
        aligned = rsv.align_team_to_canonical_slots(ext2['teamOne'])
        self.assertEqual([p['championId'] for p in aligned], [122, 64, 103, 222, 412])
        self.assertEqual(aligned[0]['position'], 'top')

        # Render Tab with Blue Top hidden + 3100g vs Red Top 2500g -> row 0 shows 隐藏/暂无, 3.1k, and +0.6k diff!
        blue_team = [
            _mk_player(64, 'jungle', item_gold=2800),
            _mk_player(103, 'middle', is_self=True, item_gold=3400),
            _mk_player(222, 'bottom', item_gold=3200),
            _mk_player(412, 'utility', item_gold=1600),
            _mk_player(122, None, status='hidden', item_gold=3100),  # empty position hidden Top!
        ]
        red_team = [
            _mk_player(114, 'top', item_gold=2500),
            _mk_player(234, 'jungle', item_gold=2900),
            _mk_player(238, 'middle', item_gold=3000),
            _mk_player(51, 'bottom', item_gold=3500),
            _mk_player(111, 'utility', item_gold=1500),
        ]
        item_gold = {
            'orderTotal': 14100,
            'chaosTotal': 13400,
            'byTeamChampion': {
                ('ORDER', 122): 3100, ('ORDER', 64): 2800, ('ORDER', 103): 3400, ('ORDER', 222): 3200, ('ORDER', 412): 1600,
                ('CHAOS', 114): 2500, ('CHAOS', 234): 2900, ('CHAOS', 238): 3000, ('CHAOS', 51): 3500, ('CHAOS', 111): 1500,
            },
        }
        drawn: list[tuple[float, float, str]] = []
        orig_draw = rsv.hx.draw_mixed_text

        def _spy(draw, x, cy, text, size, fill, *args, **kwargs):
            drawn.append((x, cy, text))
            return orig_draw(draw, x, cy, text, size, fill, *args, **kwargs)

        with patch.object(rsv.hx, 'draw_mixed_text', side_effect=_spy):
            res = rsv.render_tab_ranked_board(blue_team, red_team, 1920, 1080, queue_id=420, item_gold=item_gold)
        self.assertIsNotNone(res)
        geo = rsv.tab_ranked_board_geometry(1920, 1080)
        row0_cy = geo['rowStartY'] + geo['rowHeight'] / 2.0
        row0_texts = [t for _, cy, t in drawn if abs(cy - row0_cy) < 4.0]
        self.assertIn('隐藏/暂无', row0_texts)
        self.assertIn('3.1k', row0_texts)
        self.assertIn('2.5k', row0_texts)
        self.assertIn('+0.6k', row0_texts)

    def test_extreme_4v5_missing_blue_top_keeps_all_4_other_lanes_aligned_and_stopwatch_synced(self):
        """Extreme 4v5 (only 4 Blue players: jg..sup): row 0 renders placeholder, rows 1..4 align 1:1 with Red."""
        blue_4 = [
            _mk_player(64, 'jungle', item_gold=2800),
            _mk_player(103, 'middle', is_self=True, item_gold=3400),
            _mk_player(222, 'bottom', item_gold=3200),
            _mk_player(412, 'utility', item_gold=1600),
        ]
        red_5 = [
            _mk_player(114, 'top', item_gold=2600),
            _mk_player(234, 'jungle', item_gold=2900),
            _mk_player(238, 'middle', item_gold=3000),
            _mk_player(51, 'bottom', item_gold=3500),
            _mk_player(111, 'utility', item_gold=1500),
        ]
        aligned_b = rsv.align_team_to_canonical_slots(blue_4)
        self.assertIsNone(aligned_b[0])
        self.assertEqual([p['championId'] for p in aligned_b[1:]], [64, 103, 222, 412])

        item_gold = {
            'orderTotal': 14100,
            'chaosTotal': 13500,
            'byTeamChampion': {
                ('ORDER', 64): 2800, ('ORDER', 103): 3400, ('ORDER', 222): 3200, ('ORDER', 412): 1600,
                ('CHAOS', 114): 2600, ('CHAOS', 234): 2900, ('CHAOS', 238): 3000, ('CHAOS', 51): 3500, ('CHAOS', 111): 1500,
            },
            'byTeamPosition': {('ORDER', 'top'): 3100},
        }
        drawn: list[tuple[float, float, str]] = []
        orig_draw = rsv.hx.draw_mixed_text

        def _spy(draw, x, cy, text, size, fill, *args, **kwargs):
            drawn.append((x, cy, text))
            return orig_draw(draw, x, cy, text, size, fill, *args, **kwargs)

        with patch.object(rsv.hx, 'draw_mixed_text', side_effect=_spy):
            res = rsv.render_tab_ranked_board(blue_4, red_5, 1920, 1080, queue_id=420, item_gold=item_gold)
        self.assertIsNotNone(res)
        geo = rsv.tab_ranked_board_geometry(1920, 1080)
        row0_cy = geo['rowStartY'] + geo['rowHeight'] / 2.0
        row1_cy = geo['rowStartY'] + 1.5 * geo['rowHeight']
        row0_texts = [t for _, cy, t in drawn if abs(cy - row0_cy) < 4.0]
        row1_texts = [t for _, cy, t in drawn if abs(cy - row1_cy) < 4.0]
        # Row 0 gets explicit placeholder + position gold + diff vs Red Top (3.1k vs 2.6k -> +0.5k)
        self.assertIn('隐藏/暂无', row0_texts)
        self.assertIn('3.1k', row0_texts)
        self.assertIn('2.6k', row0_texts)
        self.assertIn('+0.5k', row0_texts)
        # Row 1 aligns Blue Jungle (2.8k) vs Red Jungle (2.9k) -> NOT shifted into Row 0!
        self.assertIn('2.8k', row1_texts)
        self.assertIn('2.9k', row1_texts)

        # Enemy stopwatch rows align 100% 1:1 with canonical 5-lane slots even when enemy team is 4v5 missing Top!
        sw_rows = rss.build_enemy_stopwatch_rows(blue_4, live_playerlist=None, enemy_live_team='ORDER', game_time=600.0)
        self.assertEqual([r['championId'] for r in sw_rows], [None, 64, 103, 222, 412])


class Bug2LoadingAlignmentAndDuoBadgeTests(unittest.TestCase):
    def test_loading_and_waiting_strictly_align_top_to_utility_and_preserve_duo_bindings(self):
        """Hidden Top with None position and post-swap 2999 allPlayers never shift cards or duo tags."""
        # Mid (103) and Bot (222) share 3 same-team games -> duo; Top (122) is hidden with position=None!
        team_raw = [
            _mk_player(222, 'bottom', premade_label='双排', premade_gid=1),
            _mk_player(122, None, status='hidden'),
            _mk_player(412, 'utility'),
            _mk_player(103, 'middle', is_self=True, premade_label='双排', premade_gid=1),
            _mk_player(64, 'jungle'),
        ]
        # Shared canonical aligner places hidden Top in slot 0 and keeps Mid/Bot duo tags at slots 2 & 3!
        ordered = rsv.order_loading_team_players(team_raw)
        self.assertEqual([p['championId'] for p in ordered], [122, 64, 103, 222, 412])
        self.assertEqual(ordered[0]['status'], 'hidden')
        self.assertEqual(ordered[2]['premadeLabel'], '双排')
        self.assertEqual(ordered[3]['premadeLabel'], '双排')
        self.assertEqual(ordered[1]['premadeLabel'], '')
        self.assertEqual(ordered[4]['premadeLabel'], '')

        # Extreme 4v5 (missing Top completely) keeps slots 1..4 pinned without left-shifting!
        team_4 = [p for p in team_raw if p['championId'] != 122]
        ordered_4 = rsv.order_loading_team_players(team_4)
        self.assertIsNone(ordered_4[0])
        self.assertEqual([p['championId'] for p in ordered_4[1:]], [64, 103, 222, 412])
        self.assertEqual(ordered_4[2]['premadeLabel'], '双排')
        self.assertEqual(ordered_4[3]['premadeLabel'], '双排')

        # game_states._loading_roster sorts Ranked (non-KIWI) cardRows by canonical position!
        live_scrambled = [
            {'championId': 222, 'rawChampionName': 'game_character_displayname_Jinx', 'team': 'ORDER', 'position': 'BOTTOM'},
            {'championId': 122, 'rawChampionName': 'game_character_displayname_Darius', 'team': 'ORDER', 'position': 'TOP'},
            {'championId': 412, 'rawChampionName': 'game_character_displayname_Thresh', 'team': 'ORDER', 'position': 'UTILITY'},
            {'championId': 103, 'rawChampionName': 'game_character_displayname_Ahri', 'team': 'ORDER', 'position': 'MIDDLE'},
            {'championId': 64, 'rawChampionName': 'game_character_displayname_LeeSin', 'team': 'ORDER', 'position': 'JUNGLE'},
            {'championId': 51, 'rawChampionName': 'game_character_displayname_Caitlyn', 'team': 'CHAOS', 'position': 'BOTTOM'},
            {'championId': 114, 'rawChampionName': 'game_character_displayname_Fiora', 'team': 'CHAOS', 'position': 'TOP'},
            {'championId': 111, 'rawChampionName': 'game_character_displayname_Nautilus', 'team': 'CHAOS', 'position': 'UTILITY'},
            {'championId': 238, 'rawChampionName': 'game_character_displayname_Zed', 'team': 'CHAOS', 'position': 'MIDDLE'},
            {'championId': 234, 'rawChampionName': 'game_character_displayname_Viego', 'team': 'CHAOS', 'position': 'JUNGLE'},
        ]
        roster = gs._loading_roster(live_scrambled, live_scrambled[3], own_first=False)
        self.assertEqual(roster['cardRows'][0], [122, 64, 103, 222, 412])
        self.assertEqual(roster['cardRows'][1], [114, 234, 238, 51, 111])

    def test_loading_duo_and_trio_pills_zero_overlap_and_zero_overflow_across_resolutions(self):
        """Across 1280x720..2560x1440, 21:9, 16:10, and 125% DPI, [• 双排]/[• 3黑] never overlap or clip."""
        stress_team = [
            # Hidden player WITH premade label edge case
            _mk_player(122, 'top', status='hidden', premade_label='双排', premade_gid=1),
            # Long tier + high LP + recent 25 games + duo badge
            {
                **_mk_player(64, 'jungle', tier='CHALLENGER', div='', lp=1245, wins=15, losses=10,
                             premade_label='双排', premade_gid=1),
                'primaryRank': {'tier': 'CHALLENGER', 'division': '', 'lp': 1245, 'wins': 15, 'losses': None, 'lossesKnown': False, 'games': 0, 'winRate': None},
                'recentGames': 25,
                'recentWinRate': 0.64,
            },
            # Emerald I + 74 games + 3-stack
            _mk_player(103, 'middle', tier='EMERALD', div='I', lp=98, wins=44, losses=30,
                       is_self=True, premade_label='3黑', premade_gid=2),
            # Diamond IV + 112 games + 3-stack
            _mk_player(222, 'bottom', tier='DIAMOND', div='IV', lp=88, wins=62, losses=50,
                       premade_label='3黑', premade_gid=2),
            # Grandmaster + 3-stack
            _mk_player(412, 'utility', tier='GRANDMASTER', div='', lp=650, wins=80, losses=60,
                       premade_label='3黑', premade_gid=2),
        ]

        resolutions = (
            (1280, 720),
            (1536, 864),   # 1920x1080 @ 125% DPI logical
            (1600, 900),
            (1920, 1080),
            (2048, 1152),  # 2560x1440 @ 125% DPI logical
            (2560, 1440),
            (2560, 1080),  # 21:9 ultrawide
            (1920, 1200),  # 16:10
        )
        orig_draw = rsv.hx.draw_mixed_text
        orig_pill = rsv._draw_tab_premade_pill

        for width, height in resolutions:
            slots = rsv.loading_slot_rects(width, height, 0)
            band_w = slots[0]['band'][2] - slots[0]['band'][0]
            # Track per-cell Line 1 text spans and premade pill spans inside each cell (0..cell.width)
            cell_pills: dict[int, tuple[float, float, str, int]] = {}
            cell_texts: dict[int, list[tuple[float, float, float, str]]] = {}

            def _spy_pill(img, x0, cy, w, h, label, gid, fsz, sc, **kw):
                cell_pills[id(img)] = (x0, x0 + w, label, img.width)
                return orig_pill(img, x0, cy, w, h, label, gid, fsz, sc, **kw)

            def _spy_draw(draw, x, cy, text, size, fill, *args, **kwargs):
                w = orig_draw(draw, x, cy, text, size, fill, *args, **kwargs)
                im = getattr(draw, '_image', None)
                if im is not None and abs(im.width - band_w) <= 2:
                    sw = int(kwargs.get('stroke_width', 0) or 0)
                    align = kwargs.get('align', 'left')
                    if align == 'right':
                        x0, x1 = x - w - sw, x + sw
                    elif align == 'center':
                        x0, x1 = x - w / 2.0 - sw, x + w / 2.0 + sw
                    else:
                        x0, x1 = x - sw, x + w + sw
                    cell_texts.setdefault(id(im), []).append((cy, x0, x1, text))
                return w

            with patch.object(rsv, '_draw_tab_premade_pill', side_effect=_spy_pill), \
                 patch.object(rsv.hx, 'draw_mixed_text', side_effect=_spy_draw):
                rendered = rsv.render_loading_ranked_row(stress_team, width, height, 0)

            self.assertIsNotNone(rendered, f'{width}x{height}')
            self.assertEqual(len(cell_pills), 5, f'All 5 premade pills must render at {width}x{height}')
            for cid_img, (px0, px1, plbl, cell_w) in cell_pills.items():
                self.assertLessEqual(px1, cell_w, f'Pill {plbl} overflowed right edge at {width}x{height}: {px1} > {cell_w}')
                # Check all left Line-1 text items (same row, excluding the pill label itself)
                texts = cell_texts.get(cid_img, [])
                pill_ys = [cy for cy, tx0, tx1, txt in texts if txt == plbl and tx0 >= px0 - 2.0]
                self.assertTrue(pill_ys, f'Missing pill text {plbl} at {width}x{height}')
                p_cy = pill_ys[0]
                left_line1 = [
                    (tx0, tx1, txt) for cy, tx0, tx1, txt in texts
                    if abs(cy - p_cy) < 3.0 and txt != plbl
                ]
                self.assertTrue(left_line1, f'Missing left line1 text beside {plbl} at {width}x{height}')
                max_left_x1 = max(tx1 for _, tx1, _ in left_line1)
                self.assertLess(
                    max_left_x1, px0,
                    f'Overlap between Line1 ({left_line1}) and pill {plbl} ({px0:.1f}..{px1:.1f}) at {width}x{height}',
                )


class Bug3BpPickOrderAndSwapSyncTests(unittest.TestCase):
    def _make_mode_a_session(self, *, swapped: bool, locked: bool, pos_swapped: bool = False) -> dict:
        """Mode A: myTeam array stays [cell 0..4], actions[].actorCellId swaps 1st pick (cell 0) <-> 4th pick (cell 3)."""
        p0_pos = 'middle' if pos_swapped else 'top'
        p2_pos = 'top' if pos_swapped else 'middle'
        # Use flex champion Yone (777) on cell 0 and Yasuo (157) on cell 2 so positionSwap top<->middle is valid!
        my_team = [
            {'cellId': 0, 'championId': 777 if locked else 0, 'assignedPosition': p0_pos, 'puuid': _mk_puuid(1)},
            {'cellId': 1, 'championId': 64 if locked else 0, 'assignedPosition': 'jungle', 'puuid': _mk_puuid(2)},
            {'cellId': 2, 'championId': 157 if locked else 0, 'assignedPosition': p2_pos, 'puuid': _mk_puuid(3)},
            {'cellId': 3, 'championId': 222 if locked else 0, 'assignedPosition': 'bottom', 'puuid': _mk_puuid(4)},
            {'cellId': 4, 'championId': 412 if locked else 0, 'assignedPosition': 'utility', 'puuid': _mk_puuid(5)},
        ]
        their_team = [
            {'cellId': 5, 'championId': 114 if locked else 0, 'assignedPosition': ''},
            {'cellId': 6, 'championId': 234 if locked else 0, 'assignedPosition': ''},
            {'cellId': 7, 'championId': 238 if locked else 0, 'assignedPosition': ''},
            {'cellId': 8, 'championId': 51 if locked else 0, 'assignedPosition': ''},
            {'cellId': 9, 'championId': 111 if locked else 0, 'assignedPosition': ''},
        ]
        first_actor = 3 if swapped else 0
        fourth_actor = 0 if swapped else 3
        first_cid = 222 if (swapped and locked) else (777 if locked else 0)
        fourth_cid = 777 if (swapped and locked) else (222 if locked else 0)
        actions = [
            [{'type': 'pick', 'actorCellId': first_actor, 'championId': first_cid, 'completed': locked, 'pickTurn': 1}],
            [
                {'type': 'pick', 'actorCellId': 5, 'championId': 114 if locked else 0, 'completed': locked, 'pickTurn': 2},
                {'type': 'pick', 'actorCellId': 6, 'championId': 234 if locked else 0, 'completed': locked, 'pickTurn': 2},
            ],
            [
                {'type': 'pick', 'actorCellId': 1, 'championId': 64 if locked else 0, 'completed': locked, 'pickTurn': 3},
                {'type': 'pick', 'actorCellId': 2, 'championId': 157 if locked else 0, 'completed': locked, 'pickTurn': 3},
            ],
            [
                {'type': 'pick', 'actorCellId': 7, 'championId': 238 if locked else 0, 'completed': locked, 'pickTurn': 4},
                {'type': 'pick', 'actorCellId': 8, 'championId': 51 if locked else 0, 'completed': locked, 'pickTurn': 4},
            ],
            [
                {'type': 'pick', 'actorCellId': fourth_actor, 'championId': fourth_cid, 'completed': locked, 'pickTurn': 5},
                {'type': 'pick', 'actorCellId': 4, 'championId': 412 if locked else 0, 'completed': locked, 'pickTurn': 5},
            ],
            [{'type': 'pick', 'actorCellId': 9, 'championId': 111 if locked else 0, 'completed': locked, 'pickTurn': 6}],
        ]
        return {
            'localPlayerCellId': 0,
            'timer': {'phase': 'BAN_PICK'},
            'myTeam': my_team,
            'theirTeam': their_team,
            'actions': actions,
            'bans': {'myTeamBans': [], 'theirTeamBans': []},
        }

    def test_mode_a_and_mode_b_pick_order_swap_and_prelock_event_detection(self):
        """Mode A (actions swap) & Mode B (myTeam reorder) produce exact 1-5 visual order; pre-lock swap fires event."""
        sess_before = self._make_mode_a_session(swapped=False, locked=False)
        sess_after = self._make_mode_a_session(swapped=True, locked=False)

        bp_before = rc.parse_bp_session(sess_before, queue_id=420)
        bp_after = rc.parse_bp_session(sess_after, queue_id=420)
        self.assertEqual([s['cellId'] for s in bp_before['myTeam']], [0, 1, 2, 3, 4])
        self.assertEqual([s['cellId'] for s in bp_after['myTeam']], [3, 1, 2, 0, 4])
        self.assertEqual([s['slot'] for s in bp_after['myTeam']], [0, 1, 2, 3, 4])
        self.assertEqual([s['pickOrder'] for s in bp_after['myTeam']], [0, 1, 2, 3, 4])
        # Local player moved visually from 1st pick (slot 0) to 4th pick (slot 3)!
        self.assertTrue(bp_after['myTeam'][3]['isSelf'])
        self.assertFalse(bp_after['myTeam'][0]['isSelf'])
        self.assertEqual(bp_after['myTeam'][0]['assignedPosition'], 'bottom')
        self.assertEqual(bp_after['myTeam'][3]['assignedPosition'], 'top')

        # Mode B (no actions, myTeam array itself reordered + champs swapped)
        mode_b = {
            'localPlayerCellId': 0,
            'timer': {'phase': 'FINALIZATION'},
            'myTeam': [
                {'cellId': 3, 'championId': 222, 'assignedPosition': 'bottom'},
                {'cellId': 1, 'championId': 64, 'assignedPosition': 'jungle'},
                {'cellId': 2, 'championId': 103, 'assignedPosition': 'middle'},
                {'cellId': 0, 'championId': 122, 'assignedPosition': 'top'},
                {'cellId': 4, 'championId': 412, 'assignedPosition': 'utility'},
            ],
            'theirTeam': [],
            'actions': [],
        }
        bp_b = rc.parse_bp_session(mode_b, queue_id=420)
        self.assertEqual([s['cellId'] for s in bp_b['myTeam']], [3, 1, 2, 0, 4])
        self.assertEqual([s['championId'] for s in bp_b['myTeam']], [222, 64, 103, 122, 412])

        # ChampSelectTracker emits a fresh event even when pre-lock players only swapped pick order!
        tracker = gs.ChampSelectTracker()
        p1 = {
            'state': 'champ_select', 'heroId': None, 'hero': None, 'source': 'lcu-champ-select',
            'draft': {'team': [{'cellId': i, 'championId': None, 'isSelf': i == 0} for i in range(5)], 'bp': bp_before},
        }
        p2 = {
            'state': 'champ_select', 'heroId': None, 'hero': None, 'source': 'lcu-champ-select',
            'draft': {'team': [{'cellId': i, 'championId': None, 'isSelf': i == 0} for i in range(5)], 'bp': bp_after},
        }
        with patch.object(gs, 'champ_select_payload', side_effect=[p1, p1, p2]):
            self.assertIsNotNone(tracker.poll(100.0))
            self.assertIsNone(tracker.poll(100.4))       # identical -> deduplicated
            ev_swapped = tracker.poll(100.8)
            self.assertIsNotNone(ev_swapped)            # pick-order swap -> emitted immediately!

    def test_zero_network_delay_stats_reorder_manual_lane_tracking_and_final_lanes(self):
        """Swapping pick order reorders teammate stats with 0 extra LCU requests, migrates manual lane, and updates final lanes."""
        sess_before = self._make_mode_a_session(swapped=False, locked=True)
        sess_after = self._make_mode_a_session(swapped=True, locked=True)
        sess_pos_swap = self._make_mode_a_session(swapped=True, locked=True, pos_swapped=True)

        tiers_by_puuid = {
            _mk_puuid(1): ('DIAMOND', 'II', 40),
            _mk_puuid(2): ('EMERALD', 'I', 60),
            _mk_puuid(3): ('PLATINUM', 'I', 80),
            _mk_puuid(4): ('MASTER', '', 210),
            _mk_puuid(5): ('GOLD', 'II', 15),
        }
        call_count = 0

        class _FakeOpener:
            def open(self, req, timeout=1.5):
                nonlocal call_count
                call_count += 1
                url = req.full_url
                if '/lol-champ-select/v1/session' in url:
                    return _JsonResp(sess_before)
                if '/lol-ranked/v1/ranked-stats/' in url:
                    p = url.rsplit('/', 1)[-1]
                    t, d, lp = tiers_by_puuid[p]
                    return _JsonResp({'queueMap': {'RANKED_SOLO_5x5': {'tier': t, 'division': d, 'leaguePoints': lp, 'wins': 30, 'losses': 20}}})
                if '/lol-match-history/' in url:
                    return _JsonResp({'games': {'games': []}})
                raise AssertionError(f'Unexpected url: {url}')

        client = rs.LocalRankedClient(
            port_token_fn=lambda: ('12345', 'tok'),
            opener=_FakeOpener(),
            jitter_range=(0.0, 0.0),
            sgp_enabled=False,
        )
        svc = rs.RankedStatsService(client=client)
        try:
            # Initial fetch populates _snapshot with original 1-5 order [cell 0..4].
            bp_before = rc.parse_bp_session(sess_before, queue_id=420)
            snap0 = client.query_champ_select(session=sess_before, queue_id=420)
            with svc._lock:
                svc._snapshot = snap0
                svc._active_key = ('champ_select', 420, 'init')
            calls_before_swap = call_count
            self.assertEqual([a['cellId'] for a in snap0['allies']], [0, 1, 2, 3, 4])
            self.assertEqual(snap0['allies'][0]['tierLabel'], '钻石II 40LP')
            self.assertEqual(snap0['allies'][3]['tierLabel'], '大师 210LP')

            # Now swap 1st pick (cell 0) <-> 4th pick (cell 3) -> request_champ_select returns IMMEDIATELY with 0 extra LCU calls!
            bp_after = rc.parse_bp_session(sess_after, queue_id=420)
            snap_swapped = svc.request_champ_select(
                420,
                ('swapped_sig',),
                anonymous=False,
                bp_team=bp_after['myTeam'],
            )
            self.assertIsNotNone(snap_swapped)
            self.assertEqual(call_count, calls_before_swap, 'Swap must trigger ZERO extra LCU requests!')
            self.assertEqual([a['cellId'] for a in snap_swapped['allies']], [3, 1, 2, 0, 4])
            self.assertEqual(snap_swapped['allies'][0]['tierLabel'], '大师 210LP')
            self.assertEqual(snap_swapped['allies'][3]['tierLabel'], '钻石II 40LP')
            self.assertTrue(snap_swapped['allies'][3]['isSelf'])

            # Manual lane override bound to cell 0 (Yone, originally slot 0, baseAssignedPosition='top')
            # follows cell 0 to slot 3 after pick-order swap!
            manual = {
                ('myTeam', 0): {
                    'championId': 777,
                    'lane': 'jungle',
                    'cellId': 0,
                    'baseAssignedPosition': 'top',
                }
            }
            pruned_after_pick_swap = rc.prune_manual_lanes(manual, bp_after)
            self.assertIn(('myTeam', 3), pruned_after_pick_swap)
            self.assertNotIn(('myTeam', 0), pruned_after_pick_swap)
            self.assertEqual(pruned_after_pick_swap[('myTeam', 3)]['lane'], 'jungle')

            # When LCU positionSwaps changes cell 0's assignedPosition from 'top' -> 'middle',
            # stale manual override automatically clears so official 'middle' takes effect!
            bp_pos_swap = rc.parse_bp_session(sess_pos_swap, queue_id=420)
            pruned_after_pos_swap = rc.prune_manual_lanes(pruned_after_pick_swap, bp_pos_swap)
            self.assertEqual(pruned_after_pos_swap, {})
            counters_pos = rc.compute_bp_counters(bp_pos_swap, manual_lanes=pruned_after_pos_swap)
            self.assertEqual(counters_pos['myTeam'][3]['championId'], 777)
            self.assertEqual(counters_pos['myTeam'][3]['lane'], 'middle')

            # End-to-end overlay.Shower.refresh_ranked_bp does NOT reset stats or manual lanes on pick-order swap
            # and updates ranked_bp_final_lanes cleanly!
            overlay = _import_overlay_offline()
            sh = object.__new__(overlay.Shower)
            sh.panel = None
            sh.mons = [{'left': 0, 'top': 0, 'width': 1920, 'height': 1080}]
            sh.last_idx = 0
            sh.visit = 1
            sh.settings = SimpleNamespace(
                ranked_bp_counter_enabled=True,
                ranked_bp_runes_enabled=False,
                ranked_bp_comp_enabled=False,
                ranked_ledger_enabled=False,
                ranked_stats_enabled=True,
                ranked_counter_source='dual',
                ranked_custom_practice_enabled=False,
            )
            sh.ranked_stats = svc
            sh.ranked_bp_manual_lanes = dict(manual)
            sh.ranked_bp_left = MagicMock(visible=False, desired=False)
            sh.ranked_bp_left.show_image.return_value = True
            sh.ranked_bp_right = MagicMock(visible=False, desired=False)
            sh.ranked_bp_right.show_image.return_value = True
            target = (100, (320, 180, 1600, 900), 'client')

            # First frame before swap
            with svc._lock:
                svc._snapshot = snap0
                svc._active_key = ('champ_select', 420, 'init')
            ev_before = {'state': 'champ_select', 'queueId': 420, 'draft': {'bp': bp_before}}
            sh.refresh_ranked_bp(target, ev_before, True, force=True)
            self.assertEqual(sh.ranked_bp_final_lanes['myChampionId'], 777)
            self.assertEqual(sh.ranked_bp_final_lanes['myLane'], 'jungle')

            # Second frame after pick-order swap: manual override migrated to slot 3, 0 extra LCU calls!
            ev_after = {'state': 'champ_select', 'queueId': 420, 'draft': {'bp': bp_after}}
            with patch.object(sh, 'reset_ranked_stats', side_effect=AssertionError('Must NOT reset stats on swap!')):
                sh.refresh_ranked_bp(target, ev_after, True, force=False)
            self.assertIn(('myTeam', 3), sh.ranked_bp_manual_lanes)
            self.assertEqual(call_count, calls_before_swap)

            # Third frame after positionSwap: manual override cleared, final_lanes updated to 'middle'!
            ev_pos = {'state': 'champ_select', 'queueId': 420, 'draft': {'bp': bp_pos_swap}}
            sh.refresh_ranked_bp(target, ev_pos, True, force=False)
            self.assertEqual(sh.ranked_bp_manual_lanes, {})
            self.assertEqual(sh.ranked_bp_final_lanes['myChampionId'], 777)
            self.assertEqual(sh.ranked_bp_final_lanes['myLane'], 'middle')
        finally:
            svc.close()


if __name__ == '__main__':
    unittest.main()
