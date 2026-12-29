"""Comprehensive tests for v0.1.115 enhancements:
1. Old C-drive runtime cache auto-slimming & manual cleaner whitelist/retention/protected-file safety.
2. Pure-local read-only Ranked Ledger Dashboard (`summarize_ledger_dashboard`) & desktop backend bridge.
3. In-game `~` / `Alt+~` matchup card live phase highlighting, tempo guidance, visible equipment gold diff & phase-bucketed cache keys.
4. Opt-in manual stopwatch corner residual countdown strip (default off, Tab-exclusive, ascending sort, <20s warm-gold highlight, click-through).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.append(str(ROOT / 'src'))
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))

import build_standalone
import desktop_backend
import ranked_insights as ri
import ranked_ledger as rl
import ranked_matchup_overlay as rmo
import ranked_preview as rp
import ranked_spell_stopwatch as rsw

X_NAME = '{http://schemas.microsoft.com/winfx/2006/xaml}Name'


def _find_by_name(root: ET.Element, target: str) -> ET.Element | None:
    for elem in root.iter():
        if elem.attrib.get(X_NAME) == target:
            return elem
    return None


def _make_record(
    game_id: int,
    *,
    puuid: str = 'player-puuid-v115',
    my_champ: int = 122,
    enemy_champ: int = 114,
    lane: str = 'top',
    win: int = 1,
    gold_diff_14: float = 400.0,
    cs_diff_14: float = 12.0,
    xp_diff_14: float = 300.0,
    kills_14: int = 2,
    deaths_14: int = 1,
    enemy_deaths_14: int = 2,
    game_creation: int = 1_740_000_000_000,
    metric_source: str = rl.METRIC_TIMELINE_FRAMES_14,
) -> dict:
    return {
        'game_id': game_id,
        'puuid': puuid,
        'queue_id': 420,
        'game_creation': game_creation + game_id * 1000,
        'game_duration': 1800,
        'patch': '16.24',
        'my_champion_id': my_champ,
        'my_lane': lane,
        'enemy_champion_id': enemy_champ,
        'win': win,
        'gold_diff_14': gold_diff_14,
        'cs_diff_14': cs_diff_14,
        'xp_diff_14': xp_diff_14,
        'kills_14': kills_14,
        'deaths_14': deaths_14,
        'assists_14': 1,
        'enemy_deaths_14': enemy_deaths_14,
        'lane_score_14': rl.compute_lane_score_14(
            gold_diff_14, cs_diff_14, xp_diff_14,
            deaths_14=deaths_14, enemy_deaths_14=enemy_deaths_14, has_14m_events=True,
        ),
        'metric_source': metric_source,
    }


class Module1CacheCleanerTests(unittest.TestCase):
    def test_cache_cleaner_whitelist_retention_protected_paths_and_locked_skip(self):
        """Compile real desktop/*.cs with /warnaserror+ and test CacheCleaner.Inspect & Clean on real directories."""
        system = Path(os.environ['SystemRoot'])
        framework = system / 'Microsoft.NET/Framework64/v4.0.30319'
        metadata = system / 'System32/WinMetadata'
        desktop_dir = ROOT / 'desktop'
        pwsh = system / 'System32/WindowsPowerShell/v1.0/powershell.exe'

        with tempfile.TemporaryDirectory(prefix='hx-v115-cache-') as tmp:
            work = Path(tmp)
            dummy = work / 'dummy.bin'
            dummy.write_bytes(b'123')
            ver = work / 'ReleaseVersion.cs'
            ver.write_text('[assembly: System.Reflection.AssemblyInformationalVersion("0.1.115")]\n', encoding='utf-8-sig')
            target = work / 'test-v115-desktop.exe'
            refs = [
                'System.Web.Extensions.dll', 'System.Windows.Forms.dll', 'System.Drawing.dll',
                'System.Runtime.Serialization.dll', 'System.Xaml.dll', 'System.IO.Compression.dll',
                *(str(framework / 'WPF' / (x + '.dll')) for x in
                  ('WindowsBase', 'PresentationCore', 'PresentationFramework', 'WindowsFormsIntegration')),
                str(framework / 'System.Runtime.dll'),
                *(str(metadata / ('Windows.' + x + '.winmd')) for x in ('UI', 'Data', 'Foundation')),
            ]
            cmd = [
                str(framework / 'csc.exe'), '/nologo', '/warnaserror+', '/nowarn:0649',
                '/target:winexe', '/platform:x64', '/codepage:65001', '/optimize+',
                f'/out:{target}',
                f'/resource:{dummy},Rune.assistant.update',
                f'/resource:{dummy},Rune.payload.zip',
                f'/resource:{dummy},Rune.payload.id',
                f'/resource:{dummy},Rune.league.link',
                f'/resource:{desktop_dir / "RuneSkin.xaml"},Rune.skin.xaml',
                f'/resource:{desktop_dir / "RuneTray.xaml"},Rune.tray.xaml',
                *('/reference:' + r for r in refs),
                *(str(desktop_dir / (name + '.cs')) for name in build_standalone.CS),
                str(ver),
            ]
            cproc = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', timeout=60)
            self.assertEqual(cproc.returncode, 0, f'csc.exe /warnaserror+ failed:\n{cproc.stdout}\n{cproc.stderr}')

            script = r"""
$ErrorActionPreference = 'Stop'
$asm = [System.Reflection.Assembly]::LoadFrom($env:HEXTECH_TEST_EXE)
$cleaner = $asm.GetType('CacheCleaner', $true)
$flags = [System.Reflection.BindingFlags]'Static,NonPublic'
$inspect = $cleaner.GetMethod('Inspect', $flags)
$clean = $cleaner.GetMethod('Clean', $flags)
if ($null -eq $inspect -or $null -eq $clean) { throw 'CacheCleaner methods missing' }

$root = Join-Path $env:HEXTECH_TEST_WORK 'sim'
$appRoot = Join-Path $root 'LOLHextechAssistant\app'
$runDir = Join-Path $root 'LOLHextechAssistant\run'
$bundlesRoot = Join-Path $root 'HextechRuneAssistant\bundles'
New-Item -ItemType Directory -Force -Path $appRoot, $runDir, $bundlesRoot | Out-Null

# Protected files outside whitelist & inside run/
[System.IO.File]::WriteAllText((Join-Path $runDir 'settings.json'), '{}')
[System.IO.File]::WriteAllText((Join-Path $runDir 'desktop.log'), 'log')
[System.IO.File]::WriteAllText((Join-Path $runDir 'ranked_ledger.db'), 'db')
[System.IO.File]::WriteAllText((Join-Path $appRoot 'notes.txt'), 'keep')
New-Item -ItemType Directory -Force -Path (Join-Path $appRoot 'run') | Out-Null
[System.IO.File]::WriteAllText((Join-Path $appRoot 'run\keep.txt'), 'keep')
New-Item -ItemType Directory -Force -Path (Join-Path $appRoot 'custom-folder') | Out-Null
[System.IO.File]::WriteAllText((Join-Path $appRoot 'custom-folder\keep.txt'), 'keep')

# Version dirs: 0.1.115 (current), 0.1.114 (rollback keep), 0.1.113 (delete), 0.1.112 (locked -> skip)
foreach ($v in @('0.1.115', '0.1.114', '0.1.113', '0.1.112')) {
    $d = Join-Path $appRoot $v
    New-Item -ItemType Directory -Force -Path $d | Out-Null
    [System.IO.File]::WriteAllBytes((Join-Path $d 'payload.bin'), (New-Object byte[] 131072))
}

# Bundle dirs: current, rollback (newer mtime), old (older mtime -> delete), foreign folder (ignore)
$bCur = Join-Path $bundlesRoot 'r6-aaaaaaaaaaaaaaaaaaaa'
$bRoll = Join-Path $bundlesRoot 'r6-bbbbbbbbbbbbbbbbbbbb'
$bOld = Join-Path $bundlesRoot 'r6-cccccccccccccccccccc'
$bForeign = Join-Path $bundlesRoot 'custom-not-r6'
foreach ($b in @($bCur, $bRoll, $bOld, $bForeign)) {
    New-Item -ItemType Directory -Force -Path $b | Out-Null
    [System.IO.File]::WriteAllBytes((Join-Path $b 'data.bin'), (New-Object byte[] 262144))
}
[System.IO.Directory]::SetLastWriteTimeUtc($bOld, (Get-Date).ToUniversalTime().AddDays(-10))
[System.IO.Directory]::SetLastWriteTimeUtc($bRoll, (Get-Date).ToUniversalTime().AddDays(-1))
[System.IO.Directory]::SetLastWriteTimeUtc($bCur, (Get-Date).ToUniversalTime())

$curAppDir = [string](Join-Path $appRoot '0.1.115')
$ins = $inspect.Invoke($null, [object[]]@([string]$appRoot, [string]$bundlesRoot, [string]$curAppDir, [string]'0.1.115', [string]$bCur))
if ($ins.CandidateDirs -ne 3) { throw "Expected 3 candidate dirs (0.1.113, 0.1.112, bOld), got $($ins.CandidateDirs)" }
if ($ins.ReclaimableBytes -ne (131072 + 131072 + 262144)) { throw "Unexpected reclaimable bytes: $($ins.ReclaimableBytes)" }

# Hold an exclusive file handle inside 0.1.112 to verify silent skip on IOException
$lockStream = [System.IO.File]::Open((Join-Path $appRoot '0.1.112\payload.bin'), [System.IO.FileMode]::Open, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
try {
    $res = $clean.Invoke($null, [object[]]@([string]$appRoot, [string]$bundlesRoot, [string]$curAppDir, [string]'0.1.115', [string]$bCur))
} finally {
    $lockStream.Dispose()
}

if ($res.RemovedDirs -ne 2) { throw "Expected 2 removed dirs, got $($res.RemovedDirs)" }
if ($res.SkippedDirs -ne 1) { throw "Expected 1 skipped dir, got $($res.SkippedDirs)" }
if ($res.FreedBytes -ne (131072 + 262144)) { throw "Expected freed bytes 393216, got $($res.FreedBytes)" }

# Verify kept & protected directories still exist
foreach ($mustExist in @(
    $curAppDir,
    (Join-Path $appRoot '0.1.114'),
    (Join-Path $appRoot '0.1.112'),
    (Join-Path $appRoot 'run\keep.txt'),
    (Join-Path $appRoot 'custom-folder\keep.txt'),
    (Join-Path $appRoot 'notes.txt'),
    (Join-Path $runDir 'settings.json'),
    (Join-Path $runDir 'desktop.log'),
    (Join-Path $runDir 'ranked_ledger.db'),
    $bCur,
    $bRoll,
    $bForeign
)) {
    if (-not (Test-Path $mustExist)) { throw "Protected/kept path unexpectedly removed: $mustExist" }
}
# Verify old candidates were actually deleted
foreach ($mustGone in @((Join-Path $appRoot '0.1.113'), $bOld)) {
    if (Test-Path $mustGone) { throw "Old cache dir should have been removed: $mustGone" }
}
Write-Output 'CACHE_CLEANER_OK'
"""
            rproc = subprocess.run(
                [str(pwsh), '-NoProfile', '-NonInteractive', '-Command', script],
                env={**os.environ, 'HEXTECH_TEST_EXE': str(target), 'HEXTECH_TEST_WORK': str(work)},
                capture_output=True, text=True, encoding='utf-8', timeout=45,
            )
            self.assertEqual(rproc.returncode, 0, f'CacheCleaner test failed:\n{rproc.stdout}\n{rproc.stderr}')
            self.assertIn('CACHE_CLEANER_OK', rproc.stdout)

    def test_xaml_has_cache_cleaner_and_ledger_view_without_jargon(self):
        xaml_path = ROOT / 'desktop' / 'RuneSkin.xaml'
        root = ET.parse(xaml_path).getroot()
        for name in (
            'NavRankedLedger', 'RankedLedgerView', 'RankedLedgerRefresh',
            'RankedLedgerEmptyState', 'RankedLedgerContent',
            'LedgerStatGames', 'LedgerStatWinRate', 'LedgerStatGold14', 'LedgerStatKd14',
            'LedgerTrendStrip', 'LedgerNemesisList', 'LedgerPreyList', 'LedgerLaneBars',
            'CacheCleanerSummary', 'CacheCleanerFeedback', 'CleanOldCacheButton',
        ):
            self.assertIsNotNone(_find_by_name(root, name), f'Missing XAML element {name}')

        ledger_xml = ET.tostring(_find_by_name(root, 'RankedLedgerView'), encoding='unicode')
        auto_xml = ET.tostring(_find_by_name(root, 'AutoLaunchView'), encoding='unicode')
        for forbidden in ('.db', 'SQLite', 'sqlite', '%LOCALAPPDATA%', 'LCU', 'ranked_ledger'):
            self.assertNotIn(forbidden, ledger_xml)
            self.assertNotIn(forbidden, auto_xml)


class Module2LedgerDashboardTests(unittest.TestCase):
    def test_empty_and_nonexistent_db_returns_graceful_empty_without_creating_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing_db = Path(tmp) / 'does_not_exist.db'
            dash = rl.summarize_ledger_dashboard(missing_db)
            self.assertTrue(dash['ready'])
            self.assertTrue(dash['empty'])
            self.assertEqual(dash['overview']['totalGames'], 0)
            self.assertEqual(dash['recentMatches'], [])
            self.assertEqual(dash['nemesisTop5'], [])
            self.assertEqual(dash['preyTop5'], [])
            self.assertEqual(len(dash['laneBreakdown']), 5)
            self.assertFalse(missing_db.exists(), 'Read-only summary must NEVER create a DB file')

            # Existing DB with empty table
            empty_db = Path(tmp) / 'empty.db'
            store = rl.RankedLedgerStore(empty_db)
            store.ensure_schema()
            dash2 = desktop_backend.ranked_ledger_dashboard(empty_db)
            self.assertTrue(dash2['ready'])
            self.assertTrue(dash2['empty'])
            self.assertEqual(dash2['overview']['totalGames'], 0)

    def test_multi_game_aggregation_nemesis_prey_ranking_and_five_lanes(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'ledger.db'
            store = rl.RankedLedgerStore(db)
            records = [
                # Nemesis candidates (negative 14m gold diff)
                _make_record(1, lane='top', my_champ=122, enemy_champ=114, win=0, gold_diff_14=-900, cs_diff_14=-20, kills_14=0, deaths_14=3),
                _make_record(2, lane='top', my_champ=122, enemy_champ=114, win=0, gold_diff_14=-700, cs_diff_14=-16, kills_14=1, deaths_14=2),
                _make_record(3, lane='top', my_champ=122, enemy_champ=24, win=0, gold_diff_14=-550, cs_diff_14=-12, kills_14=0, deaths_14=2),
                _make_record(4, lane='middle', my_champ=103, enemy_champ=238, win=1, gold_diff_14=-420, cs_diff_14=-8, kills_14=1, deaths_14=2),
                _make_record(5, lane='jungle', my_champ=64, enemy_champ=234, win=0, gold_diff_14=-300, cs_diff_14=-6, kills_14=1, deaths_14=1),
                _make_record(6, lane='bottom', my_champ=222, enemy_champ=51, win=0, gold_diff_14=-200, cs_diff_14=-5, kills_14=0, deaths_14=1),
                _make_record(7, lane='utility', my_champ=412, enemy_champ=111, win=1, gold_diff_14=-100, cs_diff_14=-2, kills_14=0, deaths_14=1),
                # Prey candidates (positive 14m gold diff)
                _make_record(8, lane='top', my_champ=122, enemy_champ=10, win=1, gold_diff_14=1100, cs_diff_14=26, kills_14=3, deaths_14=0),
                _make_record(9, lane='top', my_champ=122, enemy_champ=10, win=1, gold_diff_14=900, cs_diff_14=22, kills_14=2, deaths_14=0),
                _make_record(10, lane='middle', my_champ=103, enemy_champ=3, win=1, gold_diff_14=750, cs_diff_14=18, kills_14=2, deaths_14=1),
                _make_record(11, lane='jungle', my_champ=64, enemy_champ=154, win=1, gold_diff_14=600, cs_diff_14=12, kills_14=3, deaths_14=0),
                _make_record(12, lane='bottom', my_champ=222, enemy_champ=81, win=1, gold_diff_14=450, cs_diff_14=10, kills_14=2, deaths_14=1),
                _make_record(13, lane='utility', my_champ=412, enemy_champ=117, win=1, gold_diff_14=320, cs_diff_14=4, kills_14=1, deaths_14=0),
                _make_record(14, lane='top', my_champ=122, enemy_champ=86, win=1, gold_diff_14=210, cs_diff_14=5, kills_14=1, deaths_14=0),
            ]
            self.assertEqual(store.upsert_records(records), 14)

            dash = desktop_backend.ranked_ledger_dashboard(db, limit_recent=10)
            self.assertTrue(dash['ready'])
            self.assertFalse(dash['empty'])
            ov = dash['overview']
            self.assertEqual(ov['totalGames'], 14)
            self.assertEqual(ov['wins'], 9)
            self.assertEqual(ov['losses'], 5)
            self.assertAlmostEqual(ov['winRate'], 9 / 14, places=3)
            self.assertEqual(len(dash['recentMatches']), 10)
            self.assertEqual(dash['recentMatches'][0]['gameId'], 14)  # newest first

            # Nemesis Top 5 sorted ascending (worst gold diff first)
            nemesis = dash['nemesisTop5']
            self.assertEqual(len(nemesis), 5)
            self.assertEqual(nemesis[0]['championId'], 114)
            self.assertEqual(nemesis[0]['avgGoldDiff14'], -800)
            self.assertEqual([n['avgGoldDiff14'] for n in nemesis], sorted(n['avgGoldDiff14'] for n in nemesis))
            self.assertTrue(all(n['avgGoldDiff14'] < 0 for n in nemesis))

            # Prey Top 5 sorted descending (best gold diff first)
            prey = dash['preyTop5']
            self.assertEqual(len(prey), 5)
            self.assertEqual(prey[0]['championId'], 10)
            self.assertEqual(prey[0]['avgGoldDiff14'], 1000)
            self.assertEqual([p['avgGoldDiff14'] for p in prey], sorted((p['avgGoldDiff14'] for p in prey), reverse=True))
            self.assertTrue(all(p['avgGoldDiff14'] > 0 for p in prey))

            # All 5 canonical lanes present with accurate counts
            lanes = {row['lane']: row for row in dash['laneBreakdown']}
            self.assertEqual(list(lanes.keys()), ['top', 'jungle', 'middle', 'bottom', 'utility'])
            self.assertEqual(lanes['top']['games'], 6)
            self.assertEqual(lanes['jungle']['games'], 2)
            self.assertEqual(lanes['middle']['games'], 2)
            self.assertEqual(lanes['bottom']['games'], 2)
            self.assertEqual(lanes['utility']['games'], 2)
            self.assertEqual(lanes['jungle']['avgGoldDiff14'], 150)  # (-300 + 600) / 2


class Module3MatchupLiveProgressTests(unittest.TestCase):
    def test_phase_bucketing_tempo_copy_and_cache_key_stability(self):
        # Phase boundaries: <25m -> 0, 25-35m -> 1, 35m+ -> 2, None/invalid -> None
        self.assertIsNone(rmo.resolve_live_curve_phase(None))
        self.assertIsNone(rmo.resolve_live_curve_phase(-10.0))
        self.assertEqual(rmo.resolve_live_curve_phase(0.0), 0)
        self.assertEqual(rmo.resolve_live_curve_phase(1499.9), 0)
        self.assertEqual(rmo.resolve_live_curve_phase(1500.0), 1)
        self.assertEqual(rmo.resolve_live_curve_phase(2099.9), 1)
        self.assertEqual(rmo.resolve_live_curve_phase(2100.0), 2)
        self.assertEqual(rmo.resolve_live_curve_phase(2600.0), 2)

        # Tempo copy: strong / even / weak
        my_curve = {'early': 0.545, 'mid': 0.502, 'late': 0.470}
        en_curve = {'early': 0.485, 'mid': 0.500, 'late': 0.555}
        self.assertEqual(rmo.live_phase_tempo_advice(0, my_curve, en_curve), ('当前强势期 · 主动寻战', 'pos'))
        self.assertEqual(rmo.live_phase_tempo_advice(1, my_curve, en_curve), ('当前均势期 · 看细节换血', 'neutral'))
        self.assertEqual(rmo.live_phase_tempo_advice(2, my_curve, en_curve), ('当前弱势期 · 稳发育避战', 'neg'))
        self.assertIsNone(rmo.live_phase_tempo_advice(None, my_curve, en_curve))

        # Cache key must NOT jitter across raw seconds within the same phase & gold bucket!
        gold_a = {'kind': 'solo', 'myGold': 5210, 'enemyGold': 4020, 'diff': 1190}
        gold_b = {'kind': 'solo', 'myGold': 5240, 'enemyGold': 3980, 'diff': 1260}
        k1 = rmo.matchup_live_cache_key(601.0, gold_a)
        k2 = rmo.matchup_live_cache_key(1488.0, gold_b)
        self.assertEqual(k1, k2, 'Cache key must stay stable across seconds in the same phase and 100g bucket')
        # Crossing phase boundary changes cache key
        k3 = rmo.matchup_live_cache_key(1510.0, gold_b)
        self.assertNotEqual(k2, k3)
        # Significant equipment purchase (>= 100g bucket change) changes cache key
        gold_c = {'kind': 'solo', 'myGold': 5600, 'enemyGold': 3980, 'diff': 1620}
        k4 = rmo.matchup_live_cache_key(1510.0, gold_c)
        self.assertNotEqual(k3, k4)

    def test_solo_and_bot_duo_visible_gold_extraction_never_fabricates_zero(self):
        solo_card = ri.build_matchup_card_data(122, 10, 'top')
        self.assertIsNone(rmo.extract_matchup_item_gold(solo_card, None))
        # Missing enemy gold -> must return None (never fabricate 0)
        partial_gold = {'byTeamChampion': {('ORDER', 122): 5200}, 'byChampionId': {122: 5200}}
        self.assertIsNone(rmo.extract_matchup_item_gold(solo_card, partial_gold, my_team='teamOne'))

        full_gold = rp.build_preview_loading_snapshot()['itemGold']
        solo_ext = rmo.extract_matchup_item_gold(solo_card, full_gold, my_team='teamOne')
        self.assertEqual(solo_ext, {'kind': 'solo', 'myGold': 5200, 'enemyGold': 4000, 'diff': 1200})

        img_solo, _ = rmo.render_matchup_card(
            solo_card, 1920, 1080, live_game_time=1080.0, live_item_gold=full_gold, my_team='teamOne',
        )
        self.assertEqual(img_solo.width, rmo.CARD_WIDTH)
        self.assertGreater(img_solo.height, rmo.CARD_HEIGHT)

        # Bot duo extraction & rendering
        duo_card = {
            'kind': 'bot_duo',
            'myChampionId': 222,
            'myLane': 'bottom',
            'allyAdcId': 222,
            'allySupportId': 412,
            'enemyAdcId': 51,
            'enemySupportId': 111,
            'adcMatchup': ri.build_matchup_card_data(222, 51, 'bottom'),
            'supportMatchup': ri.build_matchup_card_data(412, 111, 'utility'),
        }
        duo_ext = rmo.extract_matchup_item_gold(duo_card, full_gold, my_team='teamOne')
        self.assertEqual(duo_ext['adc'], {'myGold': 5400, 'enemyGold': 3800, 'diff': 1600})
        self.assertEqual(duo_ext['support'], {'myGold': 3200, 'enemyGold': 2500, 'diff': 700})
        self.assertEqual(duo_ext['duoTotal'], {'myGold': 8600, 'enemyGold': 6300, 'diff': 2300})

        img_duo, _ = rmo.render_matchup_card(
            duo_card, 1920, 1080, live_game_time=1680.0, live_item_gold=full_gold, my_team='teamOne',
        )
        self.assertEqual(img_duo.width, rmo.BOT_DUO_CARD_WIDTH)
        self.assertGreaterEqual(img_duo.height, rmo.BOT_DUO_CARD_HEIGHT)


class Module4CornerStopwatchStripTests(unittest.TestCase):
    def test_default_off_visibility_sorting_urgent_highlight_expiry_and_click_through_panel(self):
        # Verify default-off contract in desktop settings & Python preferences
        desktop_src = (ROOT / 'desktop' / 'RuneDesktop.cs').read_text(encoding='utf-8')
        self.assertIn('ExplicitlyEnabled(root["ranked_spell_stopwatch_enabled"])', desktop_src)

        snap = rp.build_preview_loading_snapshot()
        rows = rsw.build_enemy_stopwatch_rows(snap['teamTwo'], None, enemy_live_team='CHAOS', game_time=900.0)
        sw = rsw.RankedSpellStopwatch()
        sw.set_timer_for_preview(0, 'D', 248.0, 273.0, game_time=900.0, mono=100.0)
        sw.set_timer_for_preview(1, 'R', 86.0, 100.0, game_time=900.0, mono=100.0)
        sw.set_timer_for_preview(3, 'D', 14.0, 300.0, game_time=900.0, mono=100.0)
        sw.set_timer_for_preview(2, 'F', 20.5, 180.0, game_time=900.0, mono=100.0)

        enriched = sw.apply_to_rows(rows, game_time=900.0, mono=100.0)
        entries = rsw.collect_corner_stopwatch_entries(enriched)

        # Strictly ascending by remaining seconds
        self.assertEqual([e['displaySec'] for e in entries], [14, 21, 86, 248])
        # Strict <20s warm-gold urgent threshold
        self.assertTrue(entries[0]['urgent'])
        self.assertFalse(entries[1]['urgent'])
        self.assertFalse(entries[2]['urgent'])
        self.assertFalse(entries[3]['urgent'])

        # Visibility gate: ONLY when enabled=True AND tab_held=False AND entries non-empty
        self.assertFalse(rsw.should_show_corner_stopwatch(enabled=False, tab_held=False, entries=entries))
        self.assertFalse(rsw.should_show_corner_stopwatch(enabled=True, tab_held=True, entries=entries))
        self.assertFalse(rsw.should_show_corner_stopwatch(enabled=True, tab_held=False, entries=[]))
        self.assertTrue(rsw.should_show_corner_stopwatch(enabled=True, tab_held=False, entries=entries))

        # Pure seconds formatting across all durations (never m:ss / never contains ':')
        for secs, expected in ((14.0, '14s'), (59.2, '60s'), (86.0, '86s'), (248.0, '248s'), (300.0, '300s')):
            lbl = rsw.format_corner_remaining(secs)
            self.assertEqual(lbl, expected)
            self.assertNotIn(':', lbl)
        for e in entries:
            self.assertNotIn(':', e['timeLabel'])
            self.assertTrue(e['timeLabel'].endswith('s'))

        # Group into orbital avatar nodes: D+F+R for the same enemy hero ALWAYS merge into 1 orb (no split),
        # with summoners (D/F) strictly LEFT and ultimate (R) strictly RIGHT.
        sw_multi = rsw.RankedSpellStopwatch()
        sw_multi.set_timer_for_preview(3, 'D', 14.0, 300.0, game_time=900.0, mono=100.0)   # Caitlyn Flash
        sw_multi.set_timer_for_preview(3, 'R', 42.0, 90.0, game_time=900.0, mono=100.0)    # Caitlyn R
        sw_multi.set_timer_for_preview(3, 'F', 248.0, 300.0, game_time=900.0, mono=100.0)  # Caitlyn 3-digit 248s
        sw_multi.set_timer_for_preview(2, 'F', 300.0, 300.0, game_time=900.0, mono=100.0)  # Jayce 3-digit 300s
        multi_entries = rsw.collect_corner_stopwatch_entries(sw_multi.apply_to_rows(rows, game_time=900.0, mono=100.0))
        self.assertTrue(all(':' not in e['timeLabel'] for e in multi_entries))
        nodes = rsw.group_corner_stopwatch_nodes(multi_entries)
        self.assertEqual(len(nodes), 2, 'All 3 spells (D+F+R) on Caitlyn must merge onto 1 single orb')
        self.assertEqual([n['rowIndex'] for n in nodes], [3, 2])
        self.assertEqual([s['slot'] for s in nodes[0]['summoners']], ['D', 'F'])
        self.assertEqual(nodes[0]['summoners'][1]['timeLabel'], '248s')
        self.assertEqual(nodes[0]['ultimate']['slot'], 'R')
        self.assertEqual([s['slot'] for s in nodes[1]['summoners']], ['F'])
        self.assertEqual(nodes[1]['summoners'][0]['timeLabel'], '300s')
        self.assertIsNone(nodes[1]['ultimate'])
        self.assertEqual([n['minRemaining'] for n in nodes], sorted(n['minRemaining'] for n in nodes))
        self.assertTrue(nodes[0]['urgent'])
        self.assertFalse(nodes[1]['urgent'])

        # 3-digit 248s / 300s D+F+R multi-spell render succeeds cleanly on BOTH left and right docks
        for dock in ('right', 'left'):
            multi_img, (mx, my) = rsw.render_corner_stopwatch_strip(multi_entries, 1920, 1080, side=dock)
            self.assertLessEqual(multi_img.width, 136)
            expected_mx = 8 if dock == 'left' else (1920 - multi_img.width - 8)
            self.assertEqual(mx, expected_mx)
            self.assertGreaterEqual(my, round(1080 * 0.08))
            self.assertLess(my + multi_img.height, round(1080 * 0.68))

        # Single-wing width <= 96px on BOTH edges; single node height <= 48px
        left_only = [e for e in multi_entries if e['slot'] in ('D', 'F')]
        right_only = [e for e in multi_entries if e['slot'] == 'R']
        for dock in ('right', 'left'):
            s_im, (sx, sy) = rsw.render_corner_stopwatch_strip(left_only, 1920, 1080, side=dock)
            u_im, (ux, uy) = rsw.render_corner_stopwatch_strip(right_only, 1920, 1080, side=dock)
            self.assertLessEqual(s_im.width, 96)
            self.assertLessEqual(u_im.width, 96)
            self.assertLessEqual(u_im.height, 52)  # 1 node <= 48px + 4px pad
            self.assertEqual(sx, 8 if dock == 'left' else (1920 - s_im.width - 8))
            self.assertEqual(ux, 8 if dock == 'left' else (1920 - u_im.width - 8))
            for im in (s_im, u_im):
                for cx, cy in ((0, 0), (im.width - 1, 0), (0, im.height - 1), (im.width - 1, im.height - 1)):
                    self.assertEqual(im.getpixel((cx, cy))[3], 0, f'Corner ({cx},{cy}) must be transparent')

        # Verify mirrored inner/outer pixel placement:
        # side='right' (Red own): summoners on LEFT (inner), R on RIGHT (outer)
        # side='left'  (Blue own): R on LEFT (outer), summoners on RIGHT (inner)
        def _band_opaque(im, x0, x1):
            return sum(1 for y in range(im.height) for x in range(x0, x1) if im.getpixel((x, y))[3] >= 120)

        summ_r_dock, _ = rsw.render_corner_stopwatch_strip([left_only[-1]], 1920, 1080, side='right')
        ult_r_dock, _ = rsw.render_corner_stopwatch_strip(right_only, 1920, 1080, side='right')
        self.assertGreater(_band_opaque(summ_r_dock, 0, 26), 40, 'side=right: summoner pill must occupy LEFT (inner)')
        self.assertGreater(_band_opaque(ult_r_dock, ult_r_dock.width - 26, ult_r_dock.width), 40, 'side=right: R pill must occupy RIGHT (outer)')

        summ_l_dock, _ = rsw.render_corner_stopwatch_strip([left_only[-1]], 1920, 1080, side='left')
        ult_l_dock, _ = rsw.render_corner_stopwatch_strip(right_only, 1920, 1080, side='left')
        self.assertGreater(_band_opaque(summ_l_dock, summ_l_dock.width - 26, summ_l_dock.width), 40, 'side=left: summoner pill must occupy RIGHT (inner)')
        self.assertGreater(_band_opaque(ult_l_dock, 0, 26), 40, 'side=left: R pill must occupy LEFT (outer)')

        # Own team side determines docking edge: own Blue (enemy_side='right') -> left edge; own Red (enemy_side='left') -> right edge
        self.assertEqual(rsw.resolve_corner_stopwatch_side('right'), 'left')
        self.assertEqual(rsw.resolve_corner_stopwatch_side('left'), 'right')

        # Render preview mix (Caitlyn D+F+R 14s/112s/42s + Jayce 48s + Viego 86s) -> width <= 136px
        preview_entries = rp.build_preview_corner_stopwatch_entries()
        self.assertTrue(all(':' not in e['timeLabel'] for e in preview_entries))
        preview_labels = [e['timeLabel'] for e in preview_entries]
        for expected_lbl in ('14s', '42s', '48s', '86s', '112s'):
            self.assertIn(expected_lbl, preview_labels)
        preview_nodes = rsw.group_corner_stopwatch_nodes(preview_entries)
        self.assertEqual(len(preview_nodes), 3)
        self.assertEqual(len(preview_nodes[0]['summoners']), 2)
        self.assertIsNotNone(preview_nodes[0]['ultimate'])
        p_rendered = rsw.render_corner_stopwatch_strip(
            preview_entries, 1920, 1080, side=rsw.resolve_corner_stopwatch_side('left'),
        )
        p_rendered_left = rsw.render_corner_stopwatch_strip(
            preview_entries, 1920, 1080, side=rsw.resolve_corner_stopwatch_side('right'),
        )
        self.assertIsNotNone(p_rendered)
        self.assertIsNotNone(p_rendered_left)
        p_img, (px_a, py_a) = p_rendered
        p_img_l, (px_l, py_l) = p_rendered_left
        # Same compact dimensions, strictly mirrored content (pixels differ because wings mirror)
        self.assertEqual(p_img.size, p_img_l.size)
        self.assertNotEqual(p_img.tobytes(), p_img_l.tobytes())
        self.assertLessEqual(p_img.width, 136)
        self.assertLessEqual(p_img.height, 175)
        self.assertEqual(px_a, 1920 - p_img.width - 8)
        self.assertEqual(px_l, 8)
        self.assertEqual(py_a, py_l)
        self.assertLess(py_a + p_img.height, round(1080 * 0.68))

        # Verify left/right edge safe-zone docking across 720p / 1080p / 1440p (avoids top-left target, chat, HUD, minimap)
        for vw, vh in ((1280, 720), (1920, 1080), (2560, 1440)):
            sc = max(0.7, min(vh / 1080.0, vw / 1920.0, 2.0))
            inset = max(4, round(rsw.CORNER_RIGHT_INSET_PX * sc))
            im_l, (ax_l, ay_l) = rsw.render_corner_stopwatch_strip(preview_entries, vw, vh, side='left')
            im_r, (ax_r, ay_r) = rsw.render_corner_stopwatch_strip(preview_entries, vw, vh, side='right')
            self.assertEqual(ax_l, inset)
            self.assertEqual(ax_r, vw - im_r.width - inset)
            self.assertEqual(ay_l, ay_r)
            self.assertGreaterEqual(ay_l, round(vh * 0.08))
            self.assertLess(ay_l + im_l.height, round(vh * 0.68))
            self.assertEqual(im_l.size, im_r.size)
            self.assertNotEqual(im_l.tobytes(), im_r.tobytes())

        for cx, cy in ((0, 0), (p_img.width - 1, 0), (0, p_img.height - 1), (p_img.width - 1, p_img.height - 1)):
            self.assertEqual(p_img.getpixel((cx, cy))[3], 0, f'Dual-wing strip corner ({cx},{cy}) must be transparent')
        # Verify warm-gold (#F5C451 / #FFD666) pixels exist for the <20s urgent orb
        gold_pixels = sum(
            1 for r, g, b, a in p_img.getdata()
            if a >= 160 and r >= 220 and 165 <= g <= 235 and b <= 135
        )
        self.assertGreater(gold_pixels, 40, 'Urgent <20s orb must render warm-gold progress ring and highlight')

        # All timers expired -> empty entries -> auto-hide
        expired_enriched = sw.apply_to_rows(rows, game_time=1200.0, mono=400.0)
        expired_entries = rsw.collect_corner_stopwatch_entries(expired_enriched)
        self.assertEqual(expired_entries, [])
        self.assertFalse(rsw.should_show_corner_stopwatch(enabled=True, tab_held=False, entries=expired_entries))
        self.assertIsNone(rsw.render_corner_stopwatch_strip(expired_entries, 1920, 1080))

        # Verify overlay.py creates corner strip as pure click-through decorative Panel and tracks corner_side in key
        overlay_src = (ROOT / 'src' / 'overlay.py').read_text(encoding='utf-8')
        self.assertIn('self.ranked_corner_timers_panel = Panel(owner.mon, log_path=SELFCHECK_LOG, decorative=True)', overlay_src)
        self.assertIn('corner_side = resolve_corner_stopwatch_side(enemy_side)', overlay_src)
        self.assertIn('key = (owner.target_hwnd, tuple(rect), corner_side, entry_sig)', overlay_src)
        self.assertIn('render_corner_stopwatch_strip(entries, rect[2] - rect[0], rect[3] - rect[1], side=corner_side)', overlay_src)
        win_src = (ROOT / 'src' / 'win_overlay.py').read_text(encoding='utf-8')
        self.assertIn('WS_EX_NOACTIVATE', win_src)
        self.assertIn('WS_EX_TRANSPARENT', win_src)


if __name__ == '__main__':
    unittest.main()
