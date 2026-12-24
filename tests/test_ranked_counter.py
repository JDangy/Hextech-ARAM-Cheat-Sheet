"""Offline unit tests for ranked counter sources (qq101, opgg, dual cross-validation),
BP lock detection, flex-pick lane inference, and real-time Ban/Pick filtering.
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.append(str(ROOT / 'src'))
if str(ROOT / 'cloud') not in sys.path:
    sys.path.append(str(ROOT / 'cloud'))

import ranked_counter as rc
import ranked_counter_data as rcd
import ranked_counter_sync as sync


class CounterParsersAndFusionTests(unittest.TestCase):
    def test_qq101_js_stripping_basis_points_and_direction(self):
        raw_js = (
            'var CHAMPION_DETAIL_157 = '
            + json.dumps({
                'version': '16.22',
                'list': {
                    'championLane': {
                        'mid': {'lanrate': '7500', 'lanewinrate': '5000', 'lanshowrate': '900', 'gameversion': '16.22'},
                        'top': {'lanrate': '2500', 'lanewinrate': '4900', 'lanshowrate': '300', 'gameversion': '16.22'},
                        'jungle': {'hold3': ''},
                    },
                    'championFight': {
                        'mid': [
                            # Yasuo (157) wins 44.00% vs Pantheon (80) -> Pantheon counter WR = 56.00%
                            {'championid1': '157', 'championid2': '80', 'winrate': '4400', 'igamecnt': '600'},
                            # Yasuo (157) wins 42.00% vs LowSample (99) -> filtered out by min_games=100
                            {'championid1': '157', 'championid2': '99', 'winrate': '4200', 'igamecnt': '40'},
                            # Yasuo (157) wins 53.00% vs Lux (99_2 -> 999) -> counter WR = 47.00%
                            {'championid1': '157', 'championid2': '999', 'winrate': '5300', 'igamecnt': '500'},
                        ],
                    },
                },
            })
            + '; /* |xGv00|abcdef1234567890 */\n'
        )
        parsed_157 = rcd.parse_qq101_champion(157, raw_js)
        self.assertNotIn('jungle', parsed_157['lanes'])
        self.assertAlmostEqual(parsed_157['lanes']['middle']['roleRate'], 0.75, places=4)
        self.assertAlmostEqual(parsed_157['lanes']['top']['roleRate'], 0.25, places=4)

        # M3: Ghost lane present in championFight when championLane had {'hold3': ''} must NOT be resurrected.
        raw_with_ghost = {
            'version': '16.24',
            'list': {
                'championLane': {
                    'mid': {'lanrate': '10000', 'lanewinrate': '5000'},
                    'jungle': {'hold3': ''},
                },
                'championFight': {
                    'mid': [{'championid1': '157', 'championid2': '80', 'winrate': '4500', 'igamecnt': '400'}],
                    'jungle': [{'championid1': '157', 'championid2': '64', 'winrate': '4000', 'igamecnt': '200'}],
                },
            },
        }
        parsed_ghost = rcd.parse_qq101_champion(157, raw_with_ghost)
        self.assertEqual(list(parsed_ghost['lanes'].keys()), ['middle'])

        # Fallback: when championLane is completely empty, championFight lanes are still accepted.
        raw_no_lane_meta = {
            'list': {
                'championLane': {},
                'championFight': {
                    'mid': [{'championid1': '157', 'championid2': '80', 'winrate': '4500', 'igamecnt': '400'}],
                },
            },
        }
        self.assertEqual(list(rcd.parse_qq101_champion(157, raw_no_lane_meta)['lanes'].keys()), ['middle'])

        # Also provide Pantheon (80) with 52% base winrate in mid to verify bias removal.
        parsed_80 = rcd.parse_qq101_champion(80, {
            'list': {'championLane': {'mid': {'lanerate': '10000', 'winrate': '5200'}}, 'championFight': {}},
        })
        snap = rcd.build_qq101_snapshot({157: parsed_157, 80: parsed_80}, min_games=100, top_k=15)
        self.assertEqual(snap['source'], 'qq101')
        self.assertEqual(snap['patch'], '16.22')
        mid_counters = snap['champions']['157']['lanes']['middle']['counters']
        # Low-sample id=99 (40 games) must be excluded.
        self.assertEqual([c['championId'] for c in mid_counters], [80, 999])
        pantheon = mid_counters[0]
        self.assertAlmostEqual(pantheon['counterWinRate'], 0.56, places=4)
        # Delta = 0.56 - 0.52 (Pantheon base) + 0.50 (Yasuo base) - 0.50 = +0.04
        self.assertAlmostEqual(pantheon['delta'], 0.04, places=4)

    def test_opgg_parser_direction_and_base_winrate_bias_removal(self):
        overview_payload = {
            'meta': {'version': '16.22'},
            'data': [
                {
                    'id': 157,  # Target Yasuo, 50% base WR mid
                    'positions': [
                        {'name': 'MID', 'stats': {'win_rate': 0.50, 'role_rate': 0.80, 'pick_rate': 0.09, 'play': 20000}},
                        {'name': 'TOP', 'stats': {'win_rate': 0.49, 'role_rate': 0.20, 'pick_rate': 0.02, 'play': 5000}},
                    ],
                },
                {
                    'id': 84,  # True counter Akali: 49% base WR, wins 54% vs Yasuo -> delta = +5.0%
                    'positions': [{'name': 'MID', 'stats': {'win_rate': 0.49, 'role_rate': 1.0, 'play': 15000}}],
                },
                {
                    'id': 103,  # Globally OP Ahri: 55% base WR, wins 55% vs Yasuo -> delta = 0.0%
                    'positions': [{'name': 'MID', 'stats': {'win_rate': 0.55, 'role_rate': 1.0, 'play': 30000}}],
                },
            ],
        }
        counters_payload = {
            'data': [
                # Target (157) wins 460/1000 vs 84 -> counter (84) wins 540/1000 = 54%
                {'champion_id': 84, 'play': 1000, 'win': 460},
                # Target (157) wins 450/1000 vs 103 -> counter (103) wins 550/1000 = 55%, but 103 base is 55% -> delta 0.0!
                {'champion_id': 103, 'play': 1000, 'win': 450},
                # Too few games (50 < 100) -> excluded
                {'champion_id': 777, 'play': 50, 'win': 10},
            ]
        }
        overview = rcd.parse_opgg_ranked_overview(overview_payload)
        parsed_counters = rcd.parse_opgg_counters_response(157, counters_payload)
        snap = rcd.build_opgg_snapshot(overview, {(157, 'middle'): parsed_counters}, min_games=100)

        counters = snap['champions']['157']['lanes']['middle']['counters']
        # Akali (delta +0.05) MUST rank ahead of Ahri (raw WR 55%, delta 0.00)!
        self.assertEqual([c['championId'] for c in counters], [84, 103])
        self.assertAlmostEqual(counters[0]['counterWinRate'], 0.54, places=4)
        self.assertAlmostEqual(counters[0]['delta'], 0.05, places=4)
        self.assertAlmostEqual(counters[1]['delta'], 0.0, places=4)

    def test_dual_cross_validation_consensus_conflict_fallback_and_role_fusion(self):
        qq_snap = {
            'schemaVersion': 1,
            'source': 'qq101',
            'region': 'cn',
            'tier': 'all',
            'patch': '16.22',
            'minGames': 100,
            'champions': {
                '79': {  # Gragas: flex top/jungle
                    'id': 79,
                    'baseWinRate': 0.50,
                    'lanes': {
                        'top': {
                            'roleRate': 0.60,
                            'winRate': 0.50,
                            'counters': [
                                # Dual consensus (+0.032 qq, +0.028 op)
                                {'championId': 122, 'counterWinRate': 0.532, 'delta': 0.032, 'games': 500},
                                # Directional conflict (+0.050 qq vs -0.040 op) -> MUST be demoted!
                                {'championId': 58, 'counterWinRate': 0.550, 'delta': 0.050, 'games': 500},
                                # QQ101-only fallback (+0.060 qq, missing in opgg) -> ranked below consensus, above conflict
                                {'championId': 86, 'counterWinRate': 0.560, 'delta': 0.060, 'games': 400},
                            ],
                        },
                        'jungle': {'roleRate': 0.40, 'winRate': 0.49, 'counters': []},
                    },
                },
                # Niche hero only present in qq101 -> smooth single-source fallback
                '427': {
                    'id': 427,
                    'baseWinRate': 0.51,
                    'lanes': {
                        'jungle': {
                            'roleRate': 1.0,
                            'winRate': 0.51,
                            'counters': [{'championId': 64, 'counterWinRate': 0.54, 'delta': 0.03, 'games': 200}],
                        }
                    },
                },
            },
        }
        op_snap = {
            'schemaVersion': 1,
            'source': 'opgg',
            'region': 'kr',
            'tier': 'emerald_plus',
            'patch': '16.22',
            'minGames': 100,
            'champions': {
                '79': {
                    'id': 79,
                    'baseWinRate': 0.50,
                    'lanes': {
                        'top': {
                            'roleRate': 0.40,
                            'winRate': 0.50,
                            'counters': [
                                {'championId': 122, 'counterWinRate': 0.528, 'delta': 0.028, 'games': 1200},
                                {'championId': 58, 'counterWinRate': 0.460, 'delta': -0.040, 'games': 1200},
                                # OP.GG-only fallback (+0.045 op)
                                {'championId': 24, 'counterWinRate': 0.545, 'delta': 0.045, 'games': 900},
                            ],
                        },
                        'jungle': {'roleRate': 0.60, 'winRate': 0.50, 'counters': []},
                    },
                },
            },
        }
        dual = rcd.fuse_dual_snapshots(qq_snap, op_snap, top_k=15)
        self.assertEqual(dual['source'], 'dual')
        # Role rate fusion for Gragas: qq (0.60 top / 0.40 jg) x op (0.40 top / 0.60 jg) -> 0.50 / 0.50!
        self.assertAlmostEqual(dual['champions']['79']['lanes']['top']['roleRate'], 0.50, places=4)
        self.assertAlmostEqual(dual['champions']['79']['lanes']['jungle']['roleRate'], 0.50, places=4)

        top_counters = dual['champions']['79']['lanes']['top']['counters']
        # Ordering: 122 (consensus) > 86 (single +0.06) > 24 (single +0.045) > 58 (conflict demoted!)
        self.assertEqual([c['championId'] for c in top_counters], [122, 86, 24, 58])
        self.assertTrue(top_counters[0]['consensus'])
        self.assertEqual(top_counters[0]['confidence'], 'consensus')
        self.assertIn('qq101', top_counters[0]['sources'])
        self.assertIn('opgg', top_counters[0]['sources'])

        self.assertFalse(top_counters[1]['consensus'])
        self.assertEqual(top_counters[1]['confidence'], 'single_source')
        self.assertFalse(top_counters[3]['consensus'])
        self.assertEqual(top_counters[3]['confidence'], 'conflict')

        # Single-source niche champion 427 preserved smoothly.
        ivern_counters = dual['champions']['427']['lanes']['jungle']['counters']
        self.assertEqual(len(ivern_counters), 1)
        self.assertEqual(ivern_counters[0]['championId'], 64)
        self.assertFalse(ivern_counters[0]['consensus'])


class BpLogicAndFlexInferenceTests(unittest.TestCase):
    def _fixture_snapshot(self):
        return {
            'schemaVersion': 1,
            'source': 'dual',
            'champions': {
                # Gragas (79): flex jungle (0.55) / top (0.45)
                '79': {
                    'id': 79,
                    'lanes': {
                        'jungle': {
                            'roleRate': 0.55,
                            'counters': [
                                {'championId': 121, 'counterWinRate': 0.54, 'delta': 0.04, 'games': 800, 'consensus': True},
                                {'championId': 104, 'counterWinRate': 0.53, 'delta': 0.03, 'games': 700, 'consensus': True},
                                {'championId': 64, 'counterWinRate': 0.525, 'delta': 0.025, 'games': 600, 'consensus': False},
                                {'championId': 76, 'counterWinRate': 0.52, 'delta': 0.02, 'games': 500, 'consensus': False},
                            ],
                        },
                        'top': {
                            'roleRate': 0.45,
                            'counters': [
                                {'championId': 122, 'counterWinRate': 0.545, 'delta': 0.045, 'games': 900, 'consensus': True},
                                {'championId': 58, 'counterWinRate': 0.535, 'delta': 0.035, 'games': 800, 'consensus': True},
                                {'championId': 86, 'counterWinRate': 0.525, 'delta': 0.025, 'games': 700, 'consensus': False},
                                {'championId': 24, 'counterWinRate': 0.52, 'delta': 0.02, 'games': 650, 'consensus': False},
                                {'championId': 266, 'counterWinRate': 0.515, 'delta': 0.015, 'games': 600, 'consensus': False},
                            ],
                        },
                    },
                },
                # Lee Sin (64): pure jungle (0.98)
                '64': {
                    'id': 64,
                    'lanes': {
                        'jungle': {
                            'roleRate': 0.98,
                            'counters': [
                                {'championId': 5, 'counterWinRate': 0.54, 'delta': 0.04, 'games': 1000, 'consensus': True},
                                {'championId': 254, 'counterWinRate': 0.53, 'delta': 0.03, 'games': 900, 'consensus': True},
                                {'championId': 11, 'counterWinRate': 0.52, 'delta': 0.02, 'games': 800, 'consensus': False},
                                {'championId': 77, 'counterWinRate': 0.515, 'delta': 0.015, 'games': 700, 'consensus': False},
                            ],
                        },
                    },
                },
                # Thresh (412): pure support (0.99)
                '412': {
                    'id': 412,
                    'lanes': {
                        'utility': {
                            'roleRate': 0.99,
                            'counters': [
                                {'championId': 25, 'counterWinRate': 0.55, 'delta': 0.05, 'games': 1500, 'consensus': True},
                                {'championId': 89, 'counterWinRate': 0.53, 'delta': 0.03, 'games': 1200, 'consensus': True},
                                {'championId': 111, 'counterWinRate': 0.52, 'delta': 0.02, 'games': 1100, 'consensus': False},
                            ],
                        },
                    },
                },
            },
        }

    def test_bp_lock_detection_ignores_hovers_and_collects_bans(self):
        session = {
            'localPlayerCellId': 0,
            'timer': {'phase': 'BAN_PICK'},
            'bans': {'myTeamBans': [122], 'theirTeamBans': [25]},
            'actions': [
                [{'actorCellId': 0, 'type': 'ban', 'championId': 122, 'completed': True},
                 {'actorCellId': 5, 'type': 'ban', 'championId': 58, 'completed': True}],
                [{'actorCellId': 0, 'type': 'pick', 'championId': 79, 'completed': True},
                 {'actorCellId': 1, 'type': 'pick', 'championId': 64, 'completed': False}],  # Hover only!
                [{'actorCellId': 5, 'type': 'pick', 'championId': 79, 'completed': True}],
            ],
            'myTeam': [
                {'cellId': 0, 'championId': 79, 'assignedPosition': 'top'},
                {'cellId': 1, 'championId': 64, 'assignedPosition': 'jungle'},
            ],
            'theirTeam': [
                {'cellId': 5, 'championId': 79},
            ],
        }
        bp = rc.parse_bp_session(session, queue_id=420)
        self.assertTrue(bp['isRanked'])
        self.assertTrue(bp['anonymous'])
        self.assertEqual(bp['bans'], [25, 58, 122])
        self.assertTrue(bp['myTeam'][0]['locked'])
        self.assertFalse(bp['myTeam'][1]['locked'])  # Hover must NOT trigger counter display
        self.assertTrue(bp['theirTeam'][0]['locked'])

    def test_enemy_flex_lane_shifts_dynamically_and_ally_swap_falls_back(self):
        snap = self._fixture_snapshot()

        # Step 1: Enemy locks only Gragas (79) -> defaults to primary lane 'jungle' (0.55), marked flex.
        bp1 = {
            'queueId': 420,
            'isRanked': True,
            'bans': [],
            'myTeam': [
                # Ally assigned 'top' but swapped to pure support Thresh (412) -> falls back to 'utility'!
                {'slot': 0, 'championId': 412, 'locked': True, 'assignedPosition': 'top', 'isSelf': True},
            ],
            'theirTeam': [
                {'slot': 0, 'championId': 79, 'locked': True, 'assignedPosition': None},
            ],
        }
        res1 = rc.compute_bp_counters(bp1, snap)
        self.assertEqual(res1['myTeam'][0]['lane'], 'utility')
        self.assertTrue(res1['myTeam'][0]['showLaneBadge'])
        self.assertEqual([c['championId'] for c in res1['myTeam'][0]['counters']], [25, 89, 111])

        self.assertEqual(res1['theirTeam'][0]['lane'], 'jungle')
        self.assertTrue(res1['theirTeam'][0]['isFlex'])
        self.assertTrue(res1['theirTeam'][0]['showLaneBadge'])
        self.assertEqual(res1['theirTeam'][0]['laneLabel'], '野')

        # Step 2: Enemy now locks Lee Sin (64, 98% jungle) -> Gragas MUST dynamically shift to 'top'!
        bp2 = {
            'queueId': 420,
            'isRanked': True,
            'bans': [122],  # Ban Darius (122)
            'myTeam': [
                {'slot': 0, 'championId': 58, 'locked': True, 'assignedPosition': 'top', 'isSelf': True},  # Renekton picked
            ],
            'theirTeam': [
                {'slot': 0, 'championId': 79, 'locked': True, 'assignedPosition': None},
                {'slot': 1, 'championId': 64, 'locked': True, 'assignedPosition': None},
            ],
        }
        res2 = rc.compute_bp_counters(bp2, snap)
        self.assertEqual(res2['theirTeam'][0]['lane'], 'top')
        self.assertEqual(res2['theirTeam'][0]['laneLabel'], '上')
        self.assertEqual(res2['theirTeam'][1]['lane'], 'jungle')
        self.assertFalse(res2['theirTeam'][1]['isFlex'])
        # Top Gragas counters were [122, 58, 86, 24, 266]; 122 is banned, 58 is picked -> backfill [86, 24, 266]!
        self.assertEqual([c['championId'] for c in res2['theirTeam'][0]['counters']], [86, 24, 266])

    def _flex_constraint_snapshot(self):
        snap = self._fixture_snapshot()
        # Add Pantheon (80): flex support (0.55) / top (0.30) / jungle (0.15)
        snap['champions']['80'] = {
            'id': 80,
            'lanes': {
                'utility': {
                    'roleRate': 0.55,
                    'counters': [
                        {'championId': 25, 'counterWinRate': 0.545, 'delta': 0.045, 'games': 900, 'consensus': True},
                        {'championId': 89, 'counterWinRate': 0.535, 'delta': 0.035, 'games': 800, 'consensus': True},
                        {'championId': 111, 'counterWinRate': 0.525, 'delta': 0.025, 'games': 700, 'consensus': False},
                    ],
                },
                'top': {
                    'roleRate': 0.30,
                    'counters': [
                        {'championId': 54, 'counterWinRate': 0.55, 'delta': 0.05, 'games': 850, 'consensus': True},
                        {'championId': 86, 'counterWinRate': 0.53, 'delta': 0.03, 'games': 700, 'consensus': True},
                        {'championId': 122, 'counterWinRate': 0.52, 'delta': 0.02, 'games': 600, 'consensus': False},
                    ],
                },
                'jungle': {
                    'roleRate': 0.15,
                    'counters': [
                        {'championId': 5, 'counterWinRate': 0.54, 'delta': 0.04, 'games': 500, 'consensus': True},
                    ],
                },
            },
        }
        # Adjust Gragas (79) slightly top-favored (0.52 top / 0.48 jungle) for classic Pantheon+Gragas flex test
        snap['champions']['79']['lanes']['top']['roleRate'] = 0.52
        snap['champions']['79']['lanes']['jungle']['roleRate'] = 0.48
        # Add Yasuo (157) with mid (0.75) / top (0.25) for ally swap tests
        snap['champions']['157'] = {
            'id': 157,
            'lanes': {
                'middle': {
                    'roleRate': 0.75,
                    'counters': [
                        {'championId': 84, 'counterWinRate': 0.54, 'delta': 0.04, 'games': 1000, 'consensus': True},
                    ],
                },
                'top': {
                    'roleRate': 0.25,
                    'counters': [
                        {'championId': 58, 'counterWinRate': 0.55, 'delta': 0.05, 'games': 900, 'consensus': True},
                    ],
                },
            },
        }
        return snap

    def test_manual_lane_override_constraint_propagation_and_auto_revert(self):
        """Manual pin on enemy flex triggers constraint propagation for remaining enemies, and reverts cleanly."""
        snap = self._flex_constraint_snapshot()
        bp = {
            'queueId': 420,
            'isRanked': True,
            'bans': [],
            'myTeam': [
                {'slot': 0, 'cellId': 0, 'championId': 157, 'locked': True, 'assignedPosition': 'middle', 'isSelf': True},
            ],
            'theirTeam': [
                {'slot': 0, 'cellId': 5, 'championId': 80, 'locked': True, 'assignedPosition': None},  # Pantheon
                {'slot': 1, 'cellId': 6, 'championId': 79, 'locked': True, 'assignedPosition': None},  # Gragas
            ],
        }

        # 1. Default auto inference: Pantheon -> utility (0.55), Gragas -> top (0.52).
        auto_res = rc.compute_bp_counters(bp, snap)
        self.assertEqual(auto_res['theirTeam'][0]['lane'], 'utility')
        self.assertFalse(auto_res['theirTeam'][0]['isManualLane'])
        self.assertTrue(auto_res['theirTeam'][0]['isFlexUnpinned'])
        self.assertEqual(auto_res['theirTeam'][0]['autoLane'], 'utility')
        self.assertEqual([c['championId'] for c in auto_res['theirTeam'][0]['counters']], [25, 89, 111])
        self.assertEqual(auto_res['theirTeam'][1]['lane'], 'top')
        self.assertEqual([c['championId'] for c in auto_res['theirTeam'][1]['counters']], [122, 58, 86])
        self.assertEqual(auto_res['theirTeam'][0]['availableLanes'], ['top', 'jungle', 'utility'])

        # 2. User manually locks red-side slot 0 Pantheon -> 'top'.
        #    Gragas MUST automatically propagate to 'jungle' and switch to jungle Top 3 Counters!
        manual = {('theirTeam', 0): (80, 'top')}
        manual_res = rc.compute_bp_counters(bp, snap, manual_lanes=manual)
        p_slot = manual_res['theirTeam'][0]
        g_slot = manual_res['theirTeam'][1]
        self.assertEqual(p_slot['lane'], 'top')
        self.assertTrue(p_slot['isManualLane'])
        self.assertFalse(p_slot['isFlexUnpinned'])
        self.assertEqual(p_slot['autoLane'], 'utility')
        self.assertEqual(p_slot['autoLaneLabel'], '辅')
        self.assertEqual([c['championId'] for c in p_slot['counters']], [54, 86, 122])

        self.assertEqual(g_slot['lane'], 'jungle')
        self.assertFalse(g_slot['isManualLane'])
        self.assertTrue(g_slot['isFlexUnpinned'])
        self.assertEqual([c['championId'] for c in g_slot['counters']], [121, 104, 64])

        # 3. Ally manual lane override (e.g. Yasuo assigned mid, swapped to top in chat).
        manual_ally = {('myTeam', 0): (157, 'top'), ('theirTeam', 0): (80, 'top')}
        ally_res = rc.compute_bp_counters(bp, snap, manual_lanes=manual_ally)
        self.assertEqual(ally_res['myTeam'][0]['lane'], 'top')
        self.assertTrue(ally_res['myTeam'][0]['isManualLane'])
        self.assertEqual(ally_res['myTeam'][0]['autoLane'], 'middle')
        self.assertEqual([c['championId'] for c in ally_res['myTeam'][0]['counters']], [58])

        # 4. Clearing manual override (selecting 'auto') restores automatic assignment immediately.
        reverted = rc.compute_bp_counters(bp, snap, manual_lanes={})
        self.assertEqual(reverted['theirTeam'][0]['lane'], 'utility')
        self.assertEqual(reverted['theirTeam'][1]['lane'], 'top')
        self.assertEqual(reverted['myTeam'][0]['lane'], 'middle')

    def test_manual_lanes_allow_duplicate_lane_and_prune_on_swap_or_new_lobby(self):
        """Respect intentional duplicate manual lanes, and auto-prune on championId/cellId/unlock changes."""
        snap = self._flex_constraint_snapshot()
        bp = {
            'queueId': 420,
            'isRanked': True,
            'bans': [],
            'myTeam': [],
            'theirTeam': [
                {'slot': 0, 'cellId': 5, 'championId': 80, 'locked': True},
                {'slot': 1, 'cellId': 6, 'championId': 79, 'locked': True},
                {'slot': 2, 'cellId': 7, 'championId': 64, 'locked': True},
            ],
        }

        # User intentionally pins BOTH Pantheon and Gragas to 'top' -> both honored!
        dup_manual = {
            ('theirTeam', 0): {'championId': 80, 'lane': 'top', 'cellId': 5},
            ('theirTeam', 1): {'championId': 79, 'lane': 'top', 'cellId': 6},
        }
        res_dup = rc.compute_bp_counters(bp, snap, manual_lanes=dup_manual)
        self.assertEqual(res_dup['theirTeam'][0]['lane'], 'top')
        self.assertTrue(res_dup['theirTeam'][0]['isManualLane'])
        self.assertEqual(res_dup['theirTeam'][1]['lane'], 'top')
        self.assertTrue(res_dup['theirTeam'][1]['isManualLane'])
        self.assertEqual(res_dup['theirTeam'][2]['lane'], 'jungle')

        # Champion swap in slot 0 (80 -> 412) automatically invalidates slot 0's stale manual override!
        bp_swapped = {
            **bp,
            'theirTeam': [
                {'slot': 0, 'cellId': 5, 'championId': 412, 'locked': True},
                {'slot': 1, 'cellId': 6, 'championId': 79, 'locked': True},
                {'slot': 2, 'cellId': 7, 'championId': 64, 'locked': True},
            ],
        }
        pruned_swap = rc.prune_manual_lanes(dup_manual, bp_swapped)
        self.assertNotIn(('theirTeam', 0), pruned_swap)
        self.assertIn(('theirTeam', 1), pruned_swap)
        res_swapped = rc.compute_bp_counters(bp_swapped, snap, manual_lanes=dup_manual)
        self.assertEqual(res_swapped['theirTeam'][0]['lane'], 'utility')
        self.assertFalse(res_swapped['theirTeam'][0]['isManualLane'])
        self.assertEqual(res_swapped['theirTeam'][1]['lane'], 'top')
        self.assertTrue(res_swapped['theirTeam'][1]['isManualLane'])

        # Different lobby cellId (even if same championId by coincidence) prunes stale override.
        bp_new_lobby = {
            **bp,
            'theirTeam': [
                {'slot': 0, 'cellId': 15, 'championId': 80, 'locked': True},
                {'slot': 1, 'cellId': 16, 'championId': 79, 'locked': False},
            ],
        }
        pruned_lobby = rc.prune_manual_lanes(dup_manual, bp_new_lobby)
        self.assertEqual(pruned_lobby, {})

        # Selecting a manual lane without snapshot data falls back safely to primary lane counters.
        no_data_manual = {('theirTeam', 2): (64, 'bottom')}
        res_nodata = rc.compute_bp_counters(bp, snap, manual_lanes=no_data_manual)
        self.assertEqual(res_nodata['theirTeam'][2]['lane'], 'bottom')
        self.assertTrue(res_nodata['theirTeam'][2]['isManualLane'])
        self.assertGreater(len(res_nodata['theirTeam'][2]['counters']), 0)

    def test_sync_checkpoint_cache_and_dual_cli(self):
        calls: list[str] = []

        class _FakeResp:
            def __init__(self, body: str):
                self._buf = io.BytesIO(body.encode('utf-8'))

            def read(self):
                return self._buf.read()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=15):
            url = req.full_url
            calls.append(url)
            if 'api/kr/champions/ranked?' in url or url.endswith('/ranked'):
                return _FakeResp(json.dumps({
                    'meta': {'version': '16.22'},
                    'data': [{'id': 157, 'positions': [{'name': 'MID', 'stats': {'win_rate': 0.5, 'role_rate': 1.0}}]}],
                }))
            if '/157/mid/counters' in url:
                return _FakeResp(json.dumps({'data': [{'champion_id': 84, 'play': 500, 'win': 220}]}))
            if 'champDetail_157.js' in url:
                return _FakeResp(
                    'var CHAMPION_DETAIL_157='
                    + json.dumps({
                        'version': '16.22',
                        'list': {
                            'championLane': {'mid': {'lanerate': '10000', 'winrate': '5000'}},
                            'championFight': {'mid': [{'championid1': '157', 'championid2': '84', 'winrate': '4500', 'igamecnt': '300'}]},
                        },
                    })
                    + ';/* |xGv00|test */'
                )
            raise AssertionError(f'Unexpected URL: {url}')

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / 'cache'
            fetcher = sync.PoliteHttpFetcher(delay=0.0, jitter=0.0, cache_dir=cache_dir, urlopen=fake_urlopen, sleep=lambda _: None)
            snap1 = sync.sync_snapshot('dual', champion_ids=[157], min_games=100, workers=2, fetcher=fetcher)
            self.assertEqual(snap1['source'], 'dual')
            self.assertTrue(snap1['champions']['157']['lanes']['middle']['counters'][0]['consensus'])
            first_call_count = len(calls)
            self.assertEqual(first_call_count, 3)

            # Second run with same cache_dir must hit local checkpoint cache with ZERO HTTP calls!
            snap2 = sync.sync_snapshot('dual', champion_ids=[157], min_games=100, workers=2, fetcher=fetcher)
            self.assertEqual(len(calls), first_call_count)
            self.assertEqual(snap2['champions'], snap1['champions'])

    def test_b4_dual_sync_does_not_truncate_before_conflict_detection(self):
        """B4: Candidate ranked #1 in qq101 (+6%) but #20 in opgg (-5%) must be flagged conflict, not single_source."""
        class _FakeResp:
            def __init__(self, body: str):
                self._buf = io.BytesIO(body.encode('utf-8'))

            def read(self):
                return self._buf.read()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        # Build 20 opponents in opgg: ids 201..218 are positive counters (ranks 1..18),
        # while id 900 is strongly NEGATIVE (-5%, rank #20 — beyond top_k=15!).
        opgg_counters = [
            {'champion_id': 200 + i, 'play': 500, 'win': 230 + i}  # counter WR 50.4%..53.8%
            for i in range(1, 19)
        ] + [
            {'champion_id': 900, 'play': 500, 'win': 275},  # target wins 55% -> counter WR 45% (delta -5%!)
        ]
        # In qq101, id 900 looks like the #1 counter (+6%), while id 201 is also positive (+3%).
        qq_fights = [
            {'championid1': '157', 'championid2': '900', 'winrate': '4400', 'igamecnt': '500'},
            {'championid1': '157', 'championid2': '201', 'winrate': '4700', 'igamecnt': '500'},
        ]

        def fake_urlopen(req, timeout=15):
            url = req.full_url
            if '/champions/ranked?' in url or url.endswith('/ranked'):
                return _FakeResp(json.dumps({
                    'meta': {'version': '16.24'},
                    'data': [{'id': 157, 'positions': [{'name': 'MID', 'stats': {'win_rate': 0.5, 'role_rate': 1.0}}]}],
                }))
            if '/157/mid/counters' in url:
                return _FakeResp(json.dumps({'data': opgg_counters}))
            if 'champDetail_157.js' in url:
                return _FakeResp('var CHAMPION_DETAIL_157=' + json.dumps({
                    'list': {
                        'championLane': {'mid': {'lanrate': '10000', 'lanewinrate': '5000', 'gameversion': '16.24'}},
                        'championFight': {'mid': qq_fights},
                    },
                }) + ';')
            raise AssertionError(url)

        fetcher = sync.PoliteHttpFetcher(delay=0.0, jitter=0.0, urlopen=fake_urlopen, sleep=lambda _: None)
        snap = sync.sync_snapshot('dual', champion_ids=[157], min_games=100, top_k=15, workers=2, fetcher=fetcher)
        counters = snap['champions']['157']['lanes']['middle']['counters']
        self.assertEqual(len(counters), 15)
        # 201 is dual consensus -> must be #1!
        self.assertEqual(counters[0]['championId'], 201)
        self.assertTrue(counters[0]['consensus'])
        # 900 had directional conflict (+6% qq vs -5% opgg): it must NEVER appear as single_source or top counter!
        ids_in_top15 = [c['championId'] for c in counters]
        if 900 in ids_in_top15:
            row900 = next(c for c in counters if c['championId'] == 900)
            self.assertEqual(row900['confidence'], 'conflict')
            self.assertFalse(row900['consensus'])
        else:
            # Demoted completely out of Top 15 by Tier 0 conflict penalty!
            self.assertNotIn(900, ids_in_top15)

    def test_b1_build_standalone_allows_ranked_additions_and_rejects_unknown(self):
        """B1: build_standalone.check_paths() permits ranked_*.py and ranked-counters-*.json additions."""
        import zipfile
        sys.path.insert(0, str(ROOT))
        import build_standalone as bs

        replacements = bs.sources()
        for expected in (
            'mvp/vision/ranked_counter_data.py',
            'mvp/vision/ranked_counter.py',
            'mvp/vision/ranked_stats.py',
            'mvp/vision/ranked_stats_views.py',
            'mvp/vision/ranked_bp_overlay.py',
        ):
            self.assertIn(expected, replacements)

        # Simulate a seed archive containing every non-ranked source file (like release 0.1.88).
        base_files = [name for name in replacements if name not in bs.RANKED_ADDITIONS]
        buf = io.BytesIO()
        manifest = {'files': [{'path': name, 'bytes': 1, 'sha256': '0' * 64} for name in base_files]}
        with zipfile.ZipFile(buf, 'w') as zf:
            zf.writestr('manifest.json', json.dumps(manifest))
            for name in base_files:
                zf.writestr(name, b'x')
        buf.seek(0)
        with zipfile.ZipFile(buf, 'r') as zf:
            _, additions = bs.check_paths(zf, replacements, seed_sha256='0' * 64)
            self.assertTrue(additions <= bs.RANKED_ADDITIONS)
            self.assertIn('mvp/vision/ranked_counter.py', additions)

            # An unrecognized extra file must still be rejected!
            bad_replacements = dict(replacements, **{'mvp/vision/unexpected_extra.py': Path(__file__)})
            with self.assertRaises(ValueError):
                bs.check_paths(zf, bad_replacements, seed_sha256='0' * 64)

    def test_b2_bundled_dual_snapshot_loads_cleanly_and_is_packaged(self):
        """B2: Bundled mvp-src/data/ranked-counters-dual.json loads via default search and is included in build."""
        sys.path.insert(0, str(ROOT))
        import build_standalone as bs

        self.assertIn('mvp/data/ranked-counters-dual.json', bs.sources())
        snap = rcd.load_counter_snapshot('dual')
        self.assertEqual(snap['schemaVersion'], 1)
        self.assertEqual(snap['source'], 'dual')
        self.assertGreaterEqual(len(snap['champions']), 170)
        # Verify Yasuo (157) mid and Gragas (79) top/jungle flex are populated with consensus counters.
        yasuo_mid = snap['champions']['157']['lanes']['middle']
        self.assertGreaterEqual(len(yasuo_mid['counters']), 3)
        self.assertTrue(any(c['consensus'] for c in yasuo_mid['counters'][:3]))
        self.assertTrue(rc.is_flex_champion(79, snap))

    def test_queue_metadata_normalizes_missing_id_from_type(self):
        solo_no_id = rc.queue_metadata({'gameData': {'queue': {'type': 'RANKED_SOLO_5x5', 'gameMode': 'CLASSIC'}}})
        self.assertEqual(solo_no_id['queueId'], 420)
        self.assertTrue(solo_no_id['isRanked'])
        self.assertTrue(solo_no_id['isRankedSolo'])

        flex_no_id = rc.queue_metadata({'gameData': {'queue': {'type': 'RANKED_FLEX_SR', 'gameMode': 'CLASSIC'}}})
        self.assertEqual(flex_no_id['queueId'], 440)
        self.assertTrue(flex_no_id['isRanked'])
        self.assertTrue(flex_no_id['isRankedFlex'])

        normal = rc.queue_metadata({'gameData': {'queue': {'type': 'NORMAL', 'gameMode': 'CLASSIC'}}})
        self.assertIsNone(normal['queueId'])
        self.assertFalse(normal['isRanked'])

    def test_dynamic_champ_select_anonymity_detection(self):
        p1 = '11111111-1111-1111-1111-111111111111'
        p2 = '22222222-2222-2222-2222-222222222222'
        zero = '00000000-0000-0000-0000-000000000000'

        # CN Ranked Solo 420 with public teammates (puuid or summonerId) -> anonymous=False!
        cn_public = {
            'localPlayerCellId': 0,
            'myTeam': [
                {'cellId': 0, 'puuid': p1, 'summonerId': 101, 'nameVisibilityType': 'VISIBLE', 'championId': 157},
                {'cellId': 1, 'puuid': p2, 'summonerId': 102, 'nameVisibilityType': 'VISIBLE', 'championId': 64},
            ],
            'theirTeam': [],
        }
        self.assertFalse(rc.is_champ_select_anonymous(cn_public, queue_id=420))
        self.assertFalse(rc.parse_bp_session(cn_public, queue_id=420)['anonymous'])

        # CN Ranked Solo 420 where teammate only exposes summonerId > 0 and non-HIDDEN visibility -> anonymous=False!
        cn_sid_only = {
            'localPlayerCellId': 0,
            'myTeam': [
                {'cellId': 0, 'puuid': p1, 'championId': 157},
                {'cellId': 1, 'puuid': '', 'summonerId': 202, 'nameVisibilityType': 'VISIBLE', 'championId': 64},
            ],
            'theirTeam': [],
        }
        self.assertFalse(rc.is_champ_select_anonymous(cn_sid_only, queue_id=420))

        # Global / CN Master+ anonymous 420: all non-self teammates HIDDEN -> anonymous=True!
        global_hidden = {
            'localPlayerCellId': 0,
            'myTeam': [
                {'cellId': 0, 'puuid': p1, 'summonerId': 101, 'nameVisibilityType': 'VISIBLE', 'championId': 157},
                {'cellId': 1, 'puuid': p2, 'summonerId': 102, 'nameVisibilityType': 'HIDDEN', 'championId': 64},
                {'cellId': 2, 'puuid': zero, 'summonerId': 0, 'nameVisibilityType': 'HIDDEN', 'championId': 122},
            ],
            'theirTeam': [],
        }
        self.assertTrue(rc.is_champ_select_anonymous(global_hidden, queue_id=420))
        self.assertTrue(rc.parse_bp_session(global_hidden, queue_id=420)['anonymous'])

        # All non-self teammates have zero PUUID and summonerId=0 -> anonymous=True!
        empty_ids = {
            'localPlayerCellId': 0,
            'myTeam': [
                {'cellId': 0, 'puuid': p1, 'summonerId': 101, 'championId': 157},
                {'cellId': 1, 'puuid': zero, 'summonerId': 0, 'championId': 64},
            ],
            'theirTeam': [],
        }
        self.assertTrue(rc.is_champ_select_anonymous(empty_ids, queue_id=420))

        # P1-5: Missing localPlayerCellId (or local player absent from myTeam) must conservatively
        # treat Solo/Duo 420 as anonymous while keeping Flex 440 non-anonymous.
        missing_local = {
            'myTeam': [
                {'cellId': 0, 'puuid': p1, 'summonerId': 101, 'nameVisibilityType': 'VISIBLE', 'championId': 157},
                {'cellId': 1, 'puuid': zero, 'summonerId': 0, 'nameVisibilityType': 'HIDDEN', 'championId': 64},
            ],
            'theirTeam': [],
        }
        self.assertTrue(rc.is_champ_select_anonymous(missing_local, queue_id=420))
        self.assertFalse(rc.is_champ_select_anonymous(missing_local, queue_id=440))


if __name__ == '__main__':
    unittest.main()
