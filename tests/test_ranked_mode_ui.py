"""Unit tests for the standalone WPF Ranked Mode page, real-screen preview protocol,
desktop backend status/ledger-clear actions, and ARAM/Ranked reset decoupling.
"""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.append(str(ROOT / 'src'))
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))

import build_standalone
import desktop_backend
import ranked_ledger as rl
import ranked_preview as rp

XAML_NS = {'x': 'http://schemas.microsoft.com/winfx/2006/xaml',
           'w': 'http://schemas.microsoft.com/winfx/2006/xaml/presentation'}
X_NAME = '{http://schemas.microsoft.com/winfx/2006/xaml}Name'


def _named_descendants(node: ET.Element) -> set[str]:
    names = set()
    for elem in node.iter():
        val = elem.attrib.get(X_NAME)
        if val:
            names.add(val)
    return names


def _find_by_name(root: ET.Element, target: str) -> ET.Element | None:
    for elem in root.iter():
        if elem.attrib.get(X_NAME) == target:
            return elem
    return None


class WpfRankedModeXamlAndCompileTests(unittest.TestCase):
    def test_xaml_xml_structure_and_ranked_controls_migrated_cleanly(self):
        xaml_path = ROOT / 'desktop' / 'RuneSkin.xaml'
        tree = ET.parse(xaml_path)
        root = tree.getroot()

        all_names = _named_descendants(root)
        # Dual-mode parity sidebar nav, brand header, sub-tabs, quick-entry cards & views
        for name in (
            'CaptionTitle', 'CaptionSubtitle',
            'NavStatus', 'NavRanked', 'NavRankedPreview', 'NavDatabase', 'NavSettings', 'NavDiagnostics',
            'NavDraft', 'NavChoiceLight', 'NavGameBadge', 'NavCardLayoutsTab',
            'PageBreadcrumb', 'SettingsBar', 'DiagnosticsBar',
            'QuickRankedSettings', 'QuickRankedPreview', 'QuickAramDatabase', 'QuickAramSettings',
            'RankedSettingsView', 'RankedPreviewView', 'ResetRanked',
        ):
            self.assertIn(name, all_names, f'Missing XAML element {name}')

        # Verify brand rename & subtitle in XAML header
        cap_title = _find_by_name(root, 'CaptionTitle')
        cap_sub = _find_by_name(root, 'CaptionSubtitle')
        self.assertEqual(cap_title.attrib.get('Text'), '海克斯助手')
        self.assertEqual(cap_sub.attrib.get('Text'), '加入光荣的进化吧')
        self.assertNotIn('海斗小抄', xaml_path.read_text(encoding='utf-8'))

        # All 8 ranked controls must live cleanly inside RankedSettingsView
        ranked_settings_node = _find_by_name(root, 'RankedSettingsView')
        self.assertIsNotNone(ranked_settings_node)
        ranked_settings_names = _named_descendants(ranked_settings_node)
        expected_ranked_controls = {
            'RankedStats', 'RankedSgp', 'RankedJunglerScout', 'RankedBpCounter', 'CounterSrcDual', 'CounterSrcQq101', 'CounterSrcOpgg',
            'RankedBpRunes', 'RankedBpComp', 'RankedMatchupCard', 'RankedSpellStopwatch',
            'RankedLedger', 'RankedAutoUpdate', 'RankedCustomPractice', 'ResetRanked',
        }
        self.assertTrue(expected_ranked_controls <= ranked_settings_names,
                        f'Missing in RankedSettingsView: {expected_ranked_controls - ranked_settings_names}')
        # RankedSpellStopwatch and RankedCustomPractice must strictly default to unchecked in XAML
        sw_node = _find_by_name(ranked_settings_node, 'RankedSpellStopwatch')
        self.assertIsNotNone(sw_node)
        self.assertNotEqual(sw_node.attrib.get('IsChecked'), 'True')
        cp_node = _find_by_name(ranked_settings_node, 'RankedCustomPractice')
        self.assertIsNotNone(cp_node)
        self.assertNotEqual(cp_node.attrib.get('IsChecked'), 'True')
        # Redundant counter description line must be gone
        self.assertNotIn('RankedCounterSourceDesc', ranked_settings_names)

        # DraftGroup must be purely ARAM settings (no ranked controls left behind)
        draft_group = _find_by_name(root, 'DraftGroup')
        self.assertIsNotNone(draft_group)
        draft_names = _named_descendants(draft_group)
        leaked = expected_ranked_controls & draft_names
        self.assertEqual(leaked, set(), f'Ranked controls leaked in DraftGroup: {leaked}')

        # All preview & data controls must live inside RankedPreviewView (no redundant tech cards or DB path)
        status_view = _find_by_name(root, 'StatusView')
        self.assertIsNotNone(status_view)
        self.assertIn('RankedRuntimeDetail', _named_descendants(status_view))

        ranked_preview_node = _find_by_name(root, 'RankedPreviewView')
        self.assertIsNotNone(ranked_preview_node)
        preview_names = _named_descendants(ranked_preview_node)
        expected_preview_controls = {
            'PreviewRankedBp', 'PreviewRankedLoading', 'PreviewRankedIngame', 'PreviewRankedStop',
            'RankedPreviewStatus',
            'RankedDataSummary', 'RankedSyncStatus', 'RankedSyncNow', 'RankedSnapshotStaleWarning',
            'RankedLedgerCount', 'RankedLedgerNote', 'RankedClearLedger',
        }
        self.assertTrue(expected_preview_controls <= preview_names,
                        f'Missing in RankedPreviewView: {expected_preview_controls - preview_names}')
        removed_tech_controls = {
            'RankedLiveStage', 'RankedLiveLcu', 'RankedLiveSnapshot', 'RankedLivePreview',
            'RankedRefreshStatus',
            'RankedCounterPatch', 'RankedRunesPatch', 'RankedInsightsPatch',
            'RankedLedgerPath',
        }
        self.assertEqual(removed_tech_controls & preview_names, set(),
                         f'Legacy technical controls still present: {removed_tech_controls & preview_names}')

        # Verify updated UIPI-friendly Alt+~ copy in RuneSkin.xaml
        self.assertIn('按住 ~ 或 Alt+~ 看对线', xaml_path.read_text(encoding='utf-8'))

        # Player-facing ranked & overview console XAML must be completely free of developer jargon
        ranked_xml_text = '\n'.join(
            ET.tostring(node, encoding='unicode')
            for node in (status_view, ranked_settings_node, ranked_preview_node)
        )
        for forbidden in (
            'LCU', 'OCR', 'Win32', '%LOCALAPPDATA%', 'ranked_ledger.db',
            '黑账本', '热加载', '双源交叉', '快照', 'SQLite', '实屏预览',
        ):
            self.assertNotIn(forbidden, ranked_xml_text,
                             f'Developer jargon leaked into Ranked XAML: {forbidden!r}')

    def test_wpf_xaml_reader_load_instantiation_and_findname(self):
        """Instantiate desktop/RuneSkin.xaml with real WPF XamlReader.Load in an STA PowerShell process."""
        xaml_path = (ROOT / 'desktop' / 'RuneSkin.xaml').resolve()
        pwsh = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        script = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationCore, PresentationFramework, WindowsBase
$stream = [System.IO.File]::OpenRead($env:HEXTECH_XAML_PATH)
try {
    $root = [System.Windows.Markup.XamlReader]::Load($stream)
} finally {
    $stream.Dispose()
}
$checks = @{
    'CaptionTitle' = 'System.Windows.Controls.TextBlock'
    'CaptionSubtitle' = 'System.Windows.Controls.TextBlock'
    'NavStatus' = 'System.Windows.Controls.Button'
    'NavRanked' = 'System.Windows.Controls.Button'
    'NavRankedPreview' = 'System.Windows.Controls.Button'
    'NavDatabase' = 'System.Windows.Controls.Button'
    'NavSettings' = 'System.Windows.Controls.Button'
    'NavDiagnostics' = 'System.Windows.Controls.Button'
    'NavCardLayoutsTab' = 'System.Windows.Controls.Button'
    'PageBreadcrumb' = 'System.Windows.Controls.TextBlock'
    'QuickRankedSettings' = 'System.Windows.Controls.Button'
    'QuickRankedPreview' = 'System.Windows.Controls.Button'
    'QuickAramDatabase' = 'System.Windows.Controls.Button'
    'QuickAramSettings' = 'System.Windows.Controls.Button'
    'RankedSettingsView' = 'System.Windows.Controls.StackPanel'
    'RankedPreviewView' = 'System.Windows.Controls.StackPanel'
    'ResetRanked' = 'System.Windows.Controls.Button'
    'RankedStats' = 'System.Windows.Controls.CheckBox'
    'RankedSgp' = 'System.Windows.Controls.CheckBox'
    'RankedJunglerScout' = 'System.Windows.Controls.CheckBox'
    'RankedBpCounter' = 'System.Windows.Controls.CheckBox'
    'CounterSrcDual' = 'System.Windows.Controls.Button'
    'CounterSrcQq101' = 'System.Windows.Controls.Button'
    'CounterSrcOpgg' = 'System.Windows.Controls.Button'
    'RankedBpRunes' = 'System.Windows.Controls.CheckBox'
    'RankedBpComp' = 'System.Windows.Controls.CheckBox'
    'RankedMatchupCard' = 'System.Windows.Controls.CheckBox'
    'RankedSpellStopwatch' = 'System.Windows.Controls.CheckBox'
    'RankedLedger' = 'System.Windows.Controls.CheckBox'
    'RankedAutoUpdate' = 'System.Windows.Controls.CheckBox'
    'RankedCustomPractice' = 'System.Windows.Controls.CheckBox'
    'IdleSubtitle' = 'System.Windows.Controls.TextBlock'
    'RankedRuntimeDetail' = 'System.Windows.Controls.TextBlock'
    'RankedDataSummary' = 'System.Windows.Controls.TextBlock'
    'RankedSyncStatus' = 'System.Windows.Controls.TextBlock'
    'RankedSyncNow' = 'System.Windows.Controls.Button'
    'RankedLedgerCount' = 'System.Windows.Controls.TextBlock'
    'RankedLedgerNote' = 'System.Windows.Controls.TextBlock'
    'RankedClearLedger' = 'System.Windows.Controls.Button'
    'RankedSnapshotStaleWarning' = 'System.Windows.Controls.TextBlock'
    'PreviewRankedBp' = 'System.Windows.Controls.Button'
    'PreviewRankedLoading' = 'System.Windows.Controls.Button'
    'PreviewRankedIngame' = 'System.Windows.Controls.Button'
    'PreviewRankedStop' = 'System.Windows.Controls.Button'
    'RankedPreviewStatus' = 'System.Windows.Controls.TextBlock'
}
foreach ($kv in $checks.GetEnumerator()) {
    $el = $root.FindName($kv.Key)
    if ($null -eq $el) { throw "FindName returned null for $($kv.Key)" }
    if ($el.GetType().FullName -ne $kv.Value) {
        throw "Unexpected type for $($kv.Key): $($el.GetType().FullName) != $($kv.Value)"
    }
}
Write-Output 'XAML_LOAD_OK'
"""
        proc = subprocess.run(
            [str(pwsh), '-NoProfile', '-NonInteractive', '-STA', '-Command', script],
            env={**os.environ, 'HEXTECH_XAML_PATH': str(xaml_path)},
            capture_output=True, text=True, encoding='utf-8', timeout=45,
        )
        self.assertEqual(proc.returncode, 0, f'WPF XamlReader.Load failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}')
        self.assertIn('XAML_LOAD_OK', proc.stdout)
        # P2-5: RuneSkin.xaml must not hardcode a specific snapshot version like 16.24
        self.assertNotIn('16.24', xaml_path.read_text(encoding='utf-8'))

    def test_dotnet_48_csc_warnaserror_compile_and_reset_decoupling(self):
        """Compile all desktop/*.cs with .NET 4.8 csc.exe /warnaserror+ and verify ResetDraft/ResetRanked decoupling."""
        prefs_src = (ROOT / 'desktop' / 'RunePreferences.cs').read_text(encoding='utf-8')
        reset_draft_line = next((ln for ln in prefs_src.splitlines() if 'Button("ResetDraft")' in ln), '')
        reset_ranked_line = next((ln for ln in prefs_src.splitlines() if 'Button("ResetRanked")' in ln), '')
        self.assertTrue(reset_draft_line, 'ResetDraft handler not found')
        self.assertTrue(reset_ranked_line, 'ResetRanked handler not found')
        # ResetDraft must only touch ARAM draft/loading fields, never ranked fields
        self.assertNotIn('ranked', reset_draft_line.lower())
        for aram_field in ('draftRankEnabled', 'team', 'routes', 'loading', 'draftRankFrame'):
            self.assertIn(aram_field, reset_draft_line)
        # ResetRanked must reset all 12 ranked fields (including rankedSgp=true, rankedJunglerScout=true, rankedSpellStopwatch=false & rankedCustomPractice=false)
        for ranked_field in (
            'rankedStats', 'rankedSgp', 'rankedJunglerScout', 'rankedBpCounter', 'rankedBpRunes', 'rankedBpComp',
            'rankedMatchupCard', 'rankedLedger', 'rankedAutoUpdate', 'rankedSpellStopwatch',
            'rankedCustomPractice', 'rankedCounterSource',
        ):
            self.assertIn(ranked_field, reset_ranked_line)
        self.assertIn('s.rankedSpellStopwatch=false', reset_ranked_line)
        self.assertIn('s.rankedCustomPractice=false', reset_ranked_line)
        for aram_field in ('draftRankEnabled', 'draftRankFrame', 's.team', 's.routes', 's.loading', 's.tab', 's.shop'):
            self.assertNotIn(aram_field, reset_ranked_line)

        # Verify all 12 JSON keys remain 100% intact in RuneDesktop.cs
        desktop_src = (ROOT / 'desktop' / 'RuneDesktop.cs').read_text(encoding='utf-8')
        for key in (
            'ranked_stats_enabled', 'ranked_sgp_enabled', 'ranked_jungler_scout_enabled', 'ranked_bp_counter_enabled', 'ranked_bp_runes_enabled',
            'ranked_bp_comp_enabled', 'ranked_matchup_card_enabled', 'ranked_ledger_enabled',
            'ranked_auto_update_enabled', 'ranked_spell_stopwatch_enabled',
            'ranked_custom_practice_enabled', 'ranked_counter_source',
        ):
            self.assertIn(f'"{key}"', desktop_src)

        # Real .NET 4.8 csc.exe /warnaserror+ compilation check
        system = Path(os.environ['SystemRoot'])
        framework = system / 'Microsoft.NET/Framework64/v4.0.30319'
        metadata = system / 'System32/WinMetadata'
        desktop_dir = ROOT / 'desktop'
        with tempfile.TemporaryDirectory(prefix='hx-csc-test-') as tmp:
            work = Path(tmp)
            dummy = work / 'dummy.bin'
            dummy.write_bytes(b'123')
            ver = work / 'ReleaseVersion.cs'
            ver.write_text('[assembly: System.Reflection.AssemblyInformationalVersion("0.1.94")]\n', encoding='utf-8-sig')
            target = work / 'test-desktop.exe'
            refs = [
                'System.Web.Extensions.dll', 'System.Windows.Forms.dll', 'System.Drawing.dll',
                'System.Runtime.Serialization.dll', 'System.Xaml.dll', 'System.IO.Compression.dll',
                'System.Security.dll',
                *(str(framework / 'WPF' / (x + '.dll')) for x in
                  ('WindowsBase', 'PresentationCore', 'PresentationFramework', 'WindowsFormsIntegration')),
                str(framework / 'System.Runtime.dll'),
                *(str(metadata / ('Windows.' + x + '.winmd')) for x in ('UI', 'Data', 'Foundation')),
            ]
            cmd = [
                str(framework / 'csc.exe'), '/nologo', '/warnaserror+', '/nowarn:0649',
                '/target:winexe', '/platform:x64', '/codepage:65001', '/optimize+',
                f'/out:{target}',
                f'/resource:{dummy},Rune.payload.zip',
                f'/resource:{dummy},Rune.payload.id',
                f'/resource:{dummy},Rune.league.link',
                f'/resource:{desktop_dir / "RuneSkin.xaml"},Rune.skin.xaml',
                f'/resource:{desktop_dir / "RuneTray.xaml"},Rune.tray.xaml',
                *('/reference:' + r for r in refs),
                *(str(desktop_dir / (name + '.cs')) for name in build_standalone.CS),
                str(ver),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', timeout=60)
            self.assertEqual(proc.returncode, 0, f'csc.exe /warnaserror+ failed:\n{proc.stdout}\n{proc.stderr}')
            self.assertTrue(target.is_file())

            # Load compiled assembly in PowerShell and assert real ConnectionLabel outputs (420 public vs anonymous, 440, ARAM)
            # plus Program.IsNewerVersion upgrade takeover helper.
            pwsh = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
            verify_script = r"""
$ErrorActionPreference = 'Stop'
$asm = [System.Reflection.Assembly]::LoadFrom($env:HEXTECH_TEST_EXE)
$win = $asm.GetType('AssistantWindow', $true)
$flags = [System.Reflection.BindingFlags]'Static,NonPublic'
$m6 = $win.GetMethod('ConnectionLabel', $flags, $null, @([string],[bool],[bool],[bool],[Nullable[int]],[string]), $null)
if ($null -eq $m6) { throw 'ConnectionLabel(6) not found' }
$m7 = $win.GetMethod('ConnectionLabel', $flags, $null, @([string],[bool],[bool],[bool],[Nullable[int]],[string],[bool]), $null)
if ($null -eq $m7) { throw 'ConnectionLabel(7) not found' }
$m8 = $win.GetMethod('ConnectionLabel', $flags, $null, @([string],[bool],[bool],[bool],[Nullable[int]],[string],[bool],[bool]), $null)
if ($null -eq $m8) { throw 'ConnectionLabel(8) not found' }
$cases6 = @(
    @('champ_select', $true, $true, $false, 420, 'ChampSelect', '单双排 · 选人中'),
    @('champ_select', $true, $true, $false, 440, 'ChampSelect', '灵活排位 · 选人中'),
    @('loading', $true, $true, $true, 420, 'GameStart', '单双排 · 加载中'),
    @('in_game', $true, $true, $true, 420, 'InProgress', '单双排 · 对局中（按 Tab 看战绩，按住 ~ 或 Alt+~ 看对线）'),
    @('offline', $true, $true, $false, 420, 'EndOfGame', '单双排 · 结算中'),
    @('offline', $true, $true, $false, 440, 'Lobby', '灵活排位 · 排位房间中'),
    @('offline', $true, $true, $false, 420, 'Matchmaking', '单双排 · 匹配队列中'),
    @('champ_select', $true, $true, $false, $null, 'ChampSelect', '英雄选择中'),
    @('in_game', $true, $true, $true, 450, 'InProgress', '对局中'),
    @('offline', $true, $true, $false, $null, 'Lobby', '客户端已打开，未进入对局'),
    @('offline', $false, $false, $false, $null, $null, '英雄联盟客户端未打开')
)
foreach ($c in $cases6) {
    $q = if ($null -eq $c[4]) { $null } else { [Nullable[int]][int]$c[4] }
    $actual = $m6.Invoke($null, @($c[0], $c[1], $c[2], $c[3], $q, $c[5]))
    if ($actual -ne $c[6]) { throw "Mismatch(6): expected '$($c[6])' got '$actual'" }
}
$cases7 = @(
    @('champ_select', $true, $true, $false, 420, 'ChampSelect', $false, '单双排 · 选人中'),
    @('champ_select', $true, $true, $false, 420, 'ChampSelect', $true, '单双排 · 选人中（匿名局）'),
    @('champ_select', $true, $true, $false, 440, 'ChampSelect', $false, '灵活排位 · 选人中'),
    @('champ_select', $true, $true, $false, 440, 'ChampSelect', $true, '灵活排位 · 选人中（匿名局）')
)
foreach ($c in $cases7) {
    $q = [Nullable[int]][int]$c[4]
    $actual = $m7.Invoke($null, @($c[0], $c[1], $c[2], $c[3], $q, $c[5], $c[6]))
    if ($actual -ne $c[7]) { throw "Mismatch(7): expected '$($c[7])' got '$actual'" }
}
$endOff = $m8.Invoke($null, @('offline', $true, $true, $false, [Nullable[int]]420, 'EndOfGame', $false, $false))
if ($endOff -ne '单双排 · 结算中') { throw "Mismatch(8 ledger off): got '$endOff'" }
$endOn = $m8.Invoke($null, @('offline', $true, $true, $false, [Nullable[int]]420, 'EndOfGame', $false, $true))
if ($endOn -ne '单双排 · 结算中') { throw "Mismatch(8 ledger on): got '$endOn'" }
# ConnectionLabel(12): Practice Tool & Custom SR opt-in test labels (default off; rejects KIWI/ARAM/mapId=12)
$m12 = $win.GetMethod('ConnectionLabel', $flags, $null, @(
    [string],[bool],[bool],[bool],[Nullable[int]],[string],[bool],[bool],[bool],[string],[Nullable[bool]],[Nullable[int]]
), $null)
if ($null -eq $m12) { throw 'ConnectionLabel(12) not found' }
$cases12 = @(
    # Toggle OFF -> identical to normal labels
    @('champ_select', $true, $true, $false, 3140, 'ChampSelect', $false, $true, $false, 'PRACTICETOOL', $true, 11, '英雄选择中'),
    @('in_game', $true, $true, $true, 0, 'InProgress', $false, $true, $false, 'CLASSIC', $true, 11, '对局中'),
    # Toggle ON -> Practice Tool & Custom SR labels (including Lobby!)
    @('offline', $true, $true, $false, 3140, 'Lobby', $false, $true, $true, 'PRACTICETOOL', $true, 11, '训练模式（排位测试）· 房间中'),
    @('offline', $true, $true, $false, -1, 'Lobby', $false, $true, $true, 'CLASSIC', $true, 11, '自定义峡谷（排位测试）· 房间中'),
    @('champ_select', $true, $true, $false, 3140, 'ChampSelect', $false, $true, $true, 'PRACTICETOOL', $true, 11, '训练模式（排位测试）· 选人中'),
    @('in_game', $true, $true, $true, 3140, 'InProgress', $false, $true, $true, 'PRACTICETOOL', $true, 11, '训练模式（排位测试）· 对局中'),
    @('loading', $true, $true, $true, 3140, 'GameStart', $false, $true, $true, 'PRACTICETOOL', $true, 11, '训练模式（排位测试）· 加载中'),
    @('in_game', $true, $true, $true, 0, 'InProgress', $false, $true, $true, 'CLASSIC', $true, 11, '自定义峡谷（排位测试）· 对局中'),
    @('champ_select', $true, $true, $false, 0, 'ChampSelect', $false, $true, $true, 'CLASSIC', $true, 11, '自定义峡谷（排位测试）· 选人中'),
    # Toggle ON -> strictly reject KIWI / ARAM / mapId=12 even if isCustomGame=true
    @('in_game', $true, $true, $true, 0, 'InProgress', $false, $true, $true, 'KIWI', $true, 12, '对局中'),
    @('in_game', $true, $true, $true, 0, 'InProgress', $false, $true, $true, 'ARAM', $true, 12, '对局中'),
    @('in_game', $true, $true, $true, 400, 'InProgress', $false, $true, $true, 'CLASSIC', $false, 11, '对局中')
)
foreach ($c in $cases12) {
    $q = if ($null -eq $c[4]) { $null } else { [Nullable[int]][int]$c[4] }
    $ic = if ($null -eq $c[10]) { $null } else { [Nullable[bool]][bool]$c[10] }
    $mp = if ($null -eq $c[11]) { $null } else { [Nullable[int]][int]$c[11] }
    $actual = $m12.Invoke($null, @($c[0], $c[1], $c[2], $c[3], $q, $c[5], $c[6], $c[7], $c[8], $c[9], $ic, $mp))
    if ($actual -ne $c[12]) { throw "Mismatch(12): expected '$($c[12])' got '$actual'" }
}
# RankedRuntimeDetailText: clean player-facing status without LCU/snapshot jargon; silent in lobby or non-ranked
$rtDetail = $win.GetMethod('RankedRuntimeDetailText', $flags, $null, @([string],[Nullable[int]],[string],[bool],[bool],[string],[string],[bool]), $null)
if ($null -eq $rtDetail) { throw 'RankedRuntimeDetailText not found' }
$dPv = $rtDetail.Invoke($null, @('bp', $null, 'offline', $true, $false, 'Lobby', '16.24', $false))
if ($dPv -ne '正在预览选人界面（按 Esc 关闭）') { throw "Unexpected preview detail: '$dPv'" }
$dLive = $rtDetail.Invoke($null, @($null, [Nullable[int]]420, 'champ_select', $true, $false, 'ChampSelect', '16.24', $false))
if ($dLive -ne '排位数据 16.24 已就绪') { throw "Unexpected live detail: '$dLive'" }
$dStale = $rtDetail.Invoke($null, @($null, [Nullable[int]]420, 'in_game', $true, $true, 'InProgress', '16.24', $true))
if ($dStale -ne '排位数据待更新，可前往「排位模式」刷新') { throw "Unexpected stale detail: '$dStale'" }
$dLobby = $rtDetail.Invoke($null, @($null, [Nullable[int]]420, 'offline', $true, $false, 'Lobby', '16.24', $false))
if ($null -ne $dLobby) { throw "Lobby detail should be null, got '$dLobby'" }
$dAram = $rtDetail.Invoke($null, @($null, [Nullable[int]]450, 'in_game', $true, $true, 'InProgress', '16.24', $false))
if ($null -ne $dAram) { throw "Non-ranked detail should be null, got '$dAram'" }
# FormatRankedSyncSummary: clean player-facing wording without developer jargon
$syncType = $asm.GetType('RankedSyncStatus', $true)
$fmtSync = $win.GetMethod('FormatRankedSyncSummary', $flags, $null, @($syncType, [string]), $null)
if ($null -eq $fmtSync) { throw 'FormatRankedSyncSummary not found' }
$instFlags = [System.Reflection.BindingFlags]'Instance,NonPublic,Public'
$sRun = [Activator]::CreateInstance($syncType, $instFlags, $null, @(), $null)
$sRun.state = 'running'; $sRun.completed = 45; $sRun.total = 100
$gotRun = $fmtSync.Invoke($null, @($sRun, '16.24'))
if ($gotRun -ne '正在更新排位数据（45%）…') { throw "Unexpected running sync text: '$gotRun'" }
$sDeg = [Activator]::CreateInstance($syncType, $instFlags, $null, @(), $null)
$sDeg.state = 'skipped_degraded'
$gotDeg = $fmtSync.Invoke($null, @($sDeg, '16.24'))
if ($gotDeg -ne '暂时无法连接数据源，继续使用现有数据') { throw "Unexpected degraded sync text: '$gotDeg'" }
# P2-5: ExtractTopLevelSnapshotPatch skips nested sources.qq101.patch and extracts top-level patch
$extPatch = $win.GetMethod('ExtractTopLevelSnapshotPatch', $flags, $null, @([string]), $null)
if ($null -eq $extPatch) { throw 'ExtractTopLevelSnapshotPatch not found' }
$sampleJson = '{"sources":{"qq101":{"patch":"15.1"}},"patch":"16.24","champions":{}}'
$gotPatch = $extPatch.Invoke($null, @($sampleJson))
if ($gotPatch -ne '16.24') { throw "Expected top-level patch 16.24, got '$gotPatch'" }
# P2-4: IsOwnedHelperPath accepts older version helper and rejects foreign or newer paths
$linkType = $asm.GetType('LeagueAutoStart', $true)
$ownedHelper = $linkType.GetMethod('IsOwnedHelperPath', $flags, $null, @([string],[string]), $null)
if ($null -eq $ownedHelper) { throw 'LeagueAutoStart.IsOwnedHelperPath not found' }
$curH = 'C:\Users\u\AppData\Local\HextechAssistantJD\app\0.1.95\海克斯助手联动.exe'
$oldH = 'C:\Users\u\AppData\Local\HextechAssistantJD\app\0.1.94\海克斯助手联动.exe'
$newH = 'C:\Users\u\AppData\Local\HextechAssistantJD\app\0.1.99\海克斯助手联动.exe'
$badH = 'C:\Evil\0.1.94\海克斯助手联动.exe'
$upstreamH = 'C:\Users\u\AppData\Local\HextechAssistantJD\app\0.1.94\海克斯助手游戏联动.exe'
if (-not $ownedHelper.Invoke($null, @($oldH, $curH))) { throw 'Older helper should be owned' }
if ($ownedHelper.Invoke($null, @($newH, $curH))) { throw 'Newer helper should not be owned' }
if ($ownedHelper.Invoke($null, @($badH, $curH))) { throw 'Foreign helper should not be owned' }
if ($ownedHelper.Invoke($null, @($upstreamH, $curH))) { throw 'Upstream helper name should not be owned' }
$prog = $asm.GetType('Program', $true)
$isNewer = $prog.GetMethod('IsNewerVersion', $flags, $null, @([string],[string]), $null)
if ($null -eq $isNewer) { throw 'Program.IsNewerVersion not found' }
if (-not $isNewer.Invoke($null, @('0.1.94', '0.1.90'))) { throw '0.1.94 should be newer than 0.1.90' }
if ($isNewer.Invoke($null, @('0.1.94', '0.1.94'))) { throw '0.1.94 should not be newer than 0.1.94' }
if ($isNewer.Invoke($null, @('0.1.90', '0.1.94'))) { throw '0.1.90 should not be newer than 0.1.94' }
# Instantiate real LeagueSkin in STA and verify all dual-mode nav transitions & quick-entry links
$dummyBundle = Join-Path ([System.IO.Path]::GetDirectoryName($env:HEXTECH_TEST_EXE)) 'dummy-bundle'
$fontDir = Join-Path $dummyBundle 'resources\desktop'
[System.IO.Directory]::CreateDirectory($fontDir) | Out-Null
[System.IO.File]::WriteAllBytes((Join-Path $fontDir 'DesktopUI-Regular.ttf'), [byte[]]@(0))
$prog.GetField('Bundle', [System.Reflection.BindingFlags]'Static,NonPublic').SetValue($null, $dummyBundle)
$skinType = $asm.GetType('LeagueSkin', $true)
$skin = [Activator]::CreateInstance($skinType, [System.Reflection.BindingFlags]'Instance,NonPublic', $null, @(), $null)
$view = $skinType.GetField('View', [System.Reflection.BindingFlags]'Instance,NonPublic').GetValue($skin)
$showPage = $skinType.GetMethod('ShowPage', [System.Reflection.BindingFlags]'Instance,NonPublic')
$curProp = $skinType.GetProperty('CurrentPage', [System.Reflection.BindingFlags]'Instance,NonPublic')
if ($curProp.GetValue($skin, $null) -ne 'status') { throw 'Initial page should be status' }
# Verify quick-entry buttons jump directly to target pages
$clickEvent = [System.Windows.Controls.Button]::ClickEvent
$view.FindName('QuickRankedSettings').RaiseEvent([System.Windows.RoutedEventArgs]::new($clickEvent))
if ($curProp.GetValue($skin, $null) -ne 'ranked-settings') { throw 'QuickRankedSettings did not open ranked-settings' }
if ($view.FindName('NavRanked').Tag -ne 'selected') { throw 'NavRanked should be selected' }
if ($view.FindName('PageBreadcrumb').Text -notlike '*排位设置*') { throw 'Breadcrumb mismatch on ranked-settings' }
$view.FindName('QuickRankedPreview').RaiseEvent([System.Windows.RoutedEventArgs]::new($clickEvent))
if ($curProp.GetValue($skin, $null) -ne 'ranked-preview') { throw 'QuickRankedPreview did not open ranked-preview' }
if ($view.FindName('NavRankedPreview').Tag -ne 'selected') { throw 'NavRankedPreview should be selected' }
$view.FindName('QuickAramSettings').RaiseEvent([System.Windows.RoutedEventArgs]::new($clickEvent))
if ($curProp.GetValue($skin, $null) -ne 'draft') { throw 'QuickAramSettings did not open draft' }
if ($view.FindName('SettingsBar').Visibility -ne [System.Windows.Visibility]::Visible) { throw 'SettingsBar should be visible on draft' }
if ($view.FindName('PageBreadcrumb').Visibility -ne [System.Windows.Visibility]::Collapsed) { throw 'Breadcrumb should be collapsed on tabbed page' }
$showPage.Invoke($skin, @('choice-light'))
if ($curProp.GetValue($skin, $null) -ne 'choice-light') { throw 'choice-light failed' }
$showPage.Invoke($skin, @('game-badge'))
if ($curProp.GetValue($skin, $null) -ne 'game-badge') { throw 'game-badge failed' }
$showPage.Invoke($skin, @('autolaunch'))
if ($view.FindName('DiagnosticsBar').Visibility -ne [System.Windows.Visibility]::Visible) { throw 'DiagnosticsBar should be visible on autolaunch' }
$showPage.Invoke($skin, @('ocr'))
$showPage.Invoke($skin, @('data'))
$showPage.Invoke($skin, @('performance'))
$showPage.Invoke($skin, @('status'))
if ($view.FindName('NavStatus').Tag -ne 'selected') { throw 'NavStatus should be selected on return' }
# ShortcutSettings serialization/deserialization roundtrip for ranked_spell_stopwatch_enabled & ranked_custom_practice_enabled (both default false!)
$settingsType = $asm.GetType('ShortcutSettings', $true)
$loadMethod = $settingsType.GetMethod('Load', $flags)
$saveMethod = $settingsType.GetMethod('Save', [System.Reflection.BindingFlags]'Instance,NonPublic')
$swField = $settingsType.GetField('rankedSpellStopwatch', [System.Reflection.BindingFlags]'Instance,NonPublic')
$cpField = $settingsType.GetField('rankedCustomPractice', [System.Reflection.BindingFlags]'Instance,NonPublic')
$sgpField = $settingsType.GetField('rankedSgp', [System.Reflection.BindingFlags]'Instance,NonPublic')
$tmpSettings = [string](Join-Path ([System.IO.Path]::GetDirectoryName($env:HEXTECH_TEST_EXE)) 'settings-roundtrip.json')
$defObj = $loadMethod.Invoke($null, [object[]]@($tmpSettings))
if ($swField.GetValue($defObj) -ne $false) { throw 'ShortcutSettings.rankedSpellStopwatch must default to false' }
if ($cpField.GetValue($defObj) -ne $false) { throw 'ShortcutSettings.rankedCustomPractice must default to false' }
if ($sgpField.GetValue($defObj) -ne $true) { throw 'ShortcutSettings.rankedSgp must default to true' }
$swField.SetValue($defObj, $true)
$cpField.SetValue($defObj, $true)
$sgpField.SetValue($defObj, $false)
$saveMethod.Invoke($defObj, [object[]]@($tmpSettings))
$rawJson = [System.IO.File]::ReadAllText($tmpSettings, [System.Text.Encoding]::UTF8)
if ($rawJson -notlike '*"ranked_spell_stopwatch_enabled":true*') { throw "Missing true key in saved JSON: $rawJson" }
if ($rawJson -notlike '*"ranked_custom_practice_enabled":true*') { throw "Missing ranked_custom_practice_enabled true key in saved JSON: $rawJson" }
if ($rawJson -notlike '*"ranked_sgp_enabled":false*') { throw "Missing ranked_sgp_enabled false key in saved JSON: $rawJson" }
$reloaded = $loadMethod.Invoke($null, [object[]]@($tmpSettings))
if ($swField.GetValue($reloaded) -ne $true) { throw 'Reloaded rankedSpellStopwatch should be true' }
if ($cpField.GetValue($reloaded) -ne $true) { throw 'Reloaded rankedCustomPractice should be true' }
if ($sgpField.GetValue($reloaded) -ne $false) { throw 'Reloaded rankedSgp should be false' }
$swField.SetValue($reloaded, $false)
$cpField.SetValue($reloaded, $false)
$sgpField.SetValue($reloaded, $true)
$saveMethod.Invoke($reloaded, [object[]]@($tmpSettings))
$reloadedOff = $loadMethod.Invoke($null, [object[]]@($tmpSettings))
if ($swField.GetValue($reloadedOff) -ne $false) { throw 'Reloaded rankedSpellStopwatch should be false after reset' }
if ($cpField.GetValue($reloadedOff) -ne $false) { throw 'Reloaded rankedCustomPractice should be false after reset' }
if ($sgpField.GetValue($reloadedOff) -ne $true) { throw 'Reloaded rankedSgp should be true after reset' }
Write-Output 'CONN_LABELS_OK'
"""
            vproc = subprocess.run(
                [str(pwsh), '-NoProfile', '-NonInteractive', '-STA', '-Command', verify_script],
                env={**os.environ, 'HEXTECH_TEST_EXE': str(target)},
                capture_output=True, text=True, encoding='utf-8', timeout=30,
            )
            self.assertEqual(vproc.returncode, 0, f'ConnectionLabel check failed:\n{vproc.stdout}\n{vproc.stderr}')
            self.assertIn('CONN_LABELS_OK', vproc.stdout)


class _FakePanel:
    _seq = 0

    def __init__(self, mon, log_path=None, over_game=True, *, decorative=False):
        _FakePanel._seq += 1
        self.hwnd = 5000 + _FakePanel._seq
        self.mon = mon
        self.log_path = log_path
        self.over_game = over_game
        self.decorative = decorative
        self.target_hwnd = None
        self.target_rect = None
        self.target_kind = None
        self.view_kind = None
        self.inline_anchor = None
        self.visible = False
        self.desired = False
        self.last_image = None
        self.last_hotspots = None
        self.actions: list[str] = []
        self.kept_above: list[int] = []
        self.closed = False

    def show_image(self, image, persistent=False, *, hotspots=None):
        self.last_image = image
        self.last_hotspots = hotspots
        self.visible = True
        self.desired = True
        return True

    def show_decoration(self, image):
        self.last_image = image
        self.visible = True
        self.desired = True
        return True

    def hide(self):
        self.visible = False
        self.desired = False

    def close(self):
        self.hide()
        self.closed = True

    def tick(self, allow_background=False):
        pass

    def take_actions(self):
        out, self.actions = list(self.actions), []
        return out

    def keep_above(self, other_hwnd):
        self.kept_above.append(other_hwnd)


class RankedPreviewProtocolAndControllerTests(unittest.TestCase):
    def test_preview_request_write_read_ttl_expiry_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'ranked_preview.json'
            rp.write_preview_request('bp', ttl_seconds=60, path=p, now=1000.0, token='tok1')
            self.assertTrue(p.is_file())
            req = rp.read_preview_request(p, now=1030.0)
            self.assertIsNotNone(req)
            self.assertEqual(req['scene'], 'bp')
            self.assertEqual(req['token'], 'tok1')
            self.assertEqual(req['expiresAt'], 1060.0)

            # Expired at TTL -> returns None and deletes file
            self.assertIsNone(rp.read_preview_request(p, now=1060.0))
            self.assertFalse(p.exists())

            # Writing 'none' clears file cleanly
            rp.write_preview_request('loading', path=p, now=2000.0)
            self.assertTrue(p.exists())
            rp.write_preview_request('none', path=p, now=2001.0)
            self.assertFalse(p.exists())

            # Invalid JSON or invalid scene is cleaned up safely
            p.write_text('{bad json', encoding='utf-8')
            self.assertIsNone(rp.read_preview_request(p, now=2002.0))
            self.assertFalse(p.exists())

            p.write_text(json.dumps({'scene': 'unknown', 'createdAt': 2000.0, 'expiresAt': 2060.0}), encoding='utf-8')
            self.assertIsNone(rp.read_preview_request(p, now=2005.0))
            self.assertFalse(p.exists())

    def test_live_match_mutual_exclusion_blocks_and_clears_preview(self):
        for st in ('champ_select', 'loading', 'waiting', 'in_game', 'death'):
            self.assertTrue(rp.is_live_match_blocking_preview({'state': st}, True))
        self.assertTrue(rp.is_live_match_blocking_preview({'state': 'offline'}, False, game_present=True))
        self.assertFalse(rp.is_live_match_blocking_preview({'state': 'offline'}, True, game_present=False))
        self.assertFalse(rp.is_live_match_blocking_preview({'state': 'in_game'}, False, game_present=False))

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'ranked_preview.json'
            mon = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080, 'is_primary': True}
            ctrl = rp.RankedPreviewController([mon], panel_factory=_FakePanel, path=p)
            settings = Mock(ranked_counter_source='dual', ranked_ledger_enabled=True)
            rp.write_preview_request('loading', path=p, now=100.0)
            self.assertTrue(ctrl.tick(
                settings=settings, state={'state': 'offline'}, state_fresh=True,
                now=101.0, key_state=lambda vk: 0,
            ))
            self.assertTrue(ctrl.active)
            self.assertTrue(ctrl.loading_top.visible)

            # Entering a real match immediately hides preview & removes ranked_preview.json!
            self.assertFalse(ctrl.tick(
                settings=settings, state={'state': 'champ_select'}, state_fresh=True,
                now=102.0, key_state=lambda vk: 0,
            ))
            self.assertFalse(ctrl.active)
            self.assertFalse(ctrl.loading_top.visible)
            self.assertFalse(p.exists())
            ctrl.close()

    def test_preview_controller_renders_all_three_scenes_interactive_and_esc_dismiss(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'ranked_preview.json'
            mon = {'left': 0, 'top': 0, 'width': 2560, 'height': 1440, 'is_primary': True}
            ctrl = rp.RankedPreviewController([mon], panel_factory=_FakePanel, path=p)
            settings = Mock(ranked_counter_source='dual', ranked_ledger_enabled=True)

            # 1) BP scene (virtual 1280x720 centered box when LeagueClientUx not open)
            rp.write_preview_request('bp', path=p, now=1000.0, token='bp1')
            self.assertTrue(ctrl.tick(
                settings=settings, state={'state': 'offline'}, state_fresh=True,
                client_target=None, now=1001.0, key_state=lambda vk: 0, cursor_pos=(0, 0),
            ))
            self.assertEqual(ctrl.active_scene, 'bp')
            for attr in ('bp_left', 'bp_right', 'bp_dropdown', 'bp_runes', 'bp_top'):
                panel = getattr(ctrl, attr)
                self.assertIsNotNone(panel, f'Expected {attr} panel to be created')
                self.assertTrue(panel.visible, f'Expected {attr} panel to be visible')
                self.assertFalse(panel.over_game)
                self.assertGreater(panel.last_image.width, 40)
                self.assertGreater(panel.last_image.height, 20)

            # Interactive lane dropdown click + rune page switch work cleanly
            ctrl.bp_dropdown.actions.append('lane-select:middle')
            ctrl.bp_runes.actions.append('rune-page:1')
            self.assertTrue(ctrl.tick(
                settings=settings, state={'state': 'offline'}, state_fresh=True,
                client_target=None, now=1002.0, key_state=lambda vk: 0, cursor_pos=(0, 0),
            ))
            self.assertEqual(ctrl._manual_lanes[('theirTeam', 0)]['lane'], 'middle')
            self.assertEqual(ctrl._rune_index, 1)
            self.assertFalse(ctrl.bp_dropdown.visible)

            # 2) BP scene attached to a real open LeagueClientUx rect
            live_client = (8888, (400, 200, 1680, 920), 'client')
            self.assertTrue(ctrl.tick(
                settings=settings, state={'state': 'offline'}, state_fresh=True,
                client_target=live_client, now=1003.0, key_state=lambda vk: 0, cursor_pos=(0, 0),
            ))
            self.assertEqual(ctrl.bp_left.target_hwnd, 8888)
            self.assertEqual(ctrl.bp_left.target_rect, (400, 200, 1680, 920))

            # 3) Loading scene (10-player frameless rows)
            rp.write_preview_request('loading', path=p, now=1004.0, token='load1')
            self.assertTrue(ctrl.tick(
                settings=settings, state={'state': 'offline'}, state_fresh=True,
                now=1005.0, key_state=lambda vk: 0,
            ))
            self.assertEqual(ctrl.active_scene, 'loading')
            self.assertFalse(ctrl.bp_left.visible)
            self.assertTrue(ctrl.loading_top.visible)
            self.assertTrue(ctrl.loading_bot.visible)
            self.assertGreater(ctrl.loading_top.last_image.width, 800)

            # 4) Ingame scene (Tab ranked board + ~ 1v1 matchup card simultaneously)
            rp.write_preview_request('ingame', path=p, now=1006.0, token='ig1')
            self.assertTrue(ctrl.tick(
                settings=settings, state={'state': 'offline'}, state_fresh=True,
                now=1007.0, key_state=lambda vk: 0,
            ))
            self.assertEqual(ctrl.active_scene, 'ingame')
            self.assertFalse(ctrl.loading_top.visible)
            self.assertTrue(ctrl.ingame_tab.visible)
            self.assertTrue(ctrl.ingame_matchup.visible)
            self.assertGreater(ctrl.ingame_tab.last_image.width, 1000)
            self.assertGreater(ctrl.ingame_matchup.last_image.width, 280)

            # 5) Esc key immediately dismisses preview and deletes ranked_preview.json
            self.assertFalse(ctrl.tick(
                settings=settings, state={'state': 'offline'}, state_fresh=True,
                now=1008.0, key_state=lambda vk: 0x8000 if vk == 0x1B else 0,
            ))
            self.assertFalse(ctrl.active)
            self.assertFalse(ctrl.ingame_tab.visible)
            self.assertFalse(ctrl.ingame_matchup.visible)
            self.assertFalse(p.exists())
            ctrl.close()
            self.assertIsNone(ctrl.ingame_tab)

    def test_overlay_main_wires_ranked_preview_and_closes_in_finally(self):
        src = (ROOT / 'src' / 'overlay.py').read_text(encoding='utf-8')
        self.assertIn('mvp/vision/ranked_preview.py', build_standalone.RANKED_ADDITIONS)
        tree = ast.parse(src)
        main_fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        try_nodes = [n for n in ast.walk(main_fn) if isinstance(n, ast.Try) and n.finalbody]
        self.assertTrue(try_nodes)
        finally_calls = {
            (n.func.value.id, n.func.attr)
            for t in try_nodes
            for n in ast.walk(ast.Module(body=t.finalbody, type_ignores=[]))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and isinstance(n.func.value, ast.Name)
        }
        self.assertIn(('ranked_preview', 'close'), finally_calls)
        self.assertIn(('ranked_updater', 'stop'), finally_calls)


class DesktopBackendRankedStatusAndLedgerClearTests(unittest.TestCase):
    def test_ranked_data_status_reads_1624_snapshots_and_clear_ledger_invalidates_cache(self):
        puuid = '11111111-2222-3333-4444-555555555555'
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'ranked_ledger.db'
            # Empty / missing DB state
            status = desktop_backend.ranked_data_status(db_path=db)
            self.assertTrue(status['ready'])
            self.assertTrue(status['counter']['exists'])
            self.assertEqual(status['counter']['patch'], '16.24')
            self.assertGreaterEqual(status['counter']['champions'], 160)
            self.assertGreater(status['counter']['consensus'], 0)
            self.assertTrue(status['runes']['exists'])
            self.assertGreaterEqual(status['runes']['champions'], 160)
            self.assertGreater(status['runes']['pages'], 500)
            self.assertGreater(status['runes']['icons'], 50)
            self.assertTrue(status['insights']['exists'])
            self.assertGreater(status['insights']['soloKills'], 1000)
            self.assertGreater(status['insights']['itemPrices'], 100)
            self.assertFalse(status['ledger']['exists'])
            self.assertEqual(status['ledger']['games'], 0)

            # Safe clear when DB does not exist yet
            res_empty = desktop_backend.clear_ranked_ledger(db_path=db)
            self.assertTrue(res_empty['ready'])
            self.assertFalse(res_empty['existed'])
            self.assertEqual(res_empty['cleared'], 0)

            # Populate 3 rows, verify status & service cache, then clear and verify cache refresh
            store = rl.RankedLedgerStore(db)
            recs = [
                {
                    'game_id': 7000 + i, 'puuid': puuid, 'queue_id': 420,
                    'game_creation': 1710000000000 + i * 1000, 'game_duration': 1800,
                    'patch': '16.24', 'my_champion_id': 122, 'my_lane': 'top',
                    'enemy_champion_id': 114, 'win': 0,
                    'gold_diff_14': -550.0, 'cs_diff_14': -12.0, 'xp_diff_14': -220.0,
                    'kills_14': 0, 'deaths_14': 2, 'assists_14': 0, 'enemy_deaths_14': 0,
                    'lane_score_14': rl.compute_lane_score_14(-550.0, -12.0, -220.0),
                    'metric_source': rl.METRIC_TIMELINE_FRAMES_14,
                }
                for i in range(3)
            ]
            self.assertEqual(store.upsert_records(recs), 3)

            svc = rl.RankedLedgerService(store=store)
            svc.set_local_puuid(puuid)
            self.assertEqual(len(svc.cached_window_rows()), 3)

            status_filled = desktop_backend.ranked_data_status(db_path=db)
            self.assertTrue(status_filled['ledger']['exists'])
            self.assertEqual(status_filled['ledger']['games'], 3)

            res_clear = desktop_backend.clear_ranked_ledger(db_path=db)
            self.assertTrue(res_clear['ready'])
            self.assertTrue(res_clear['existed'])
            self.assertEqual(res_clear['cleared'], 3)
            self.assertEqual(res_clear['games'], 0)
            self.assertTrue(db.is_file(), 'Clearing ledger must delete rows safely without unlinking the DB file')

            # Service cache automatically picks up the cleared DB outside live match
            self.assertEqual(svc.cached_window_rows(), [])
            svc.close()


class RankedLiveStatusTrackingTests(unittest.TestCase):
    def test_game_states_resolve_queue_id_across_ranked_lifecycle_and_non_ranked(self):
        import game_states as gs

        # 1) Ranked Lobby (420)
        qid, last_rk = gs.resolve_queue_id_for_state(gs.OFFLINE, 'Lobby', None, lambda: {'queueId': 420})
        self.assertEqual((qid, last_rk), (420, 420))

        # 2) Ranked In-Game (420)
        qid, last_rk = gs.resolve_queue_id_for_state(gs.IN_GAME, 'InProgress', last_rk, lambda: {'queueId': 420})
        self.assertEqual((qid, last_rk), (420, 420))

        # 3) Ranked EndOfGame when client already cleared session queueId -> preserves 420 for settlement display!
        qid, last_rk = gs.resolve_queue_id_for_state(gs.OFFLINE, 'EndOfGame', last_rk, lambda: {'queueId': None})
        self.assertEqual((qid, last_rk), (420, 420))

        # 4) Ranked Flex (440) PreEndOfGame with explicit 440
        qid, last_rk = gs.resolve_queue_id_for_state(gs.OFFLINE, 'PreEndOfGame', 440, lambda: {'queueId': 440})
        self.assertEqual((qid, last_rk), (440, 440))

        # 5) Return to non-ranked ARAM Lobby (450) -> clears last_ranked_queue_id and emits 450 cleanly
        qid, last_rk = gs.resolve_queue_id_for_state(gs.OFFLINE, 'Lobby', 440, lambda: {'queueId': 450})
        self.assertEqual((qid, last_rk), (450, None))

        # 6) Idle None phase -> zero LCU queue query
        called = []
        qid, last_rk = gs.resolve_queue_id_for_state(gs.OFFLINE, 'None', 420, lambda: called.append(1) or {})
        self.assertEqual(called, [])
        self.assertEqual((qid, last_rk), (None, None))

    def test_assistant_monitor_skips_slot_card_phase_in_ranked(self):
        src = (ROOT / 'src' / 'assistant_monitor.py').read_text(encoding='utf-8')
        self.assertIn("state_row.get('queueId') in (420, 440)", src)
        self.assertIn('not is_ranked', src)

    def test_opt3_ranked_data_status_staleness_detection(self):
        from datetime import datetime, timezone
        import desktop_backend

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'empty.db'
            # 1) Installed client ahead of snapshot patch -> stale (behind_client)
            st_behind = desktop_backend.ranked_data_status(
                db_path=db,
                installed_build_fn=lambda: '16.25.700.1234',
                now_utc=datetime(2026, 4, 20, 0, 0, tzinfo=timezone.utc),
            )
            self.assertTrue(st_behind['stale'])
            self.assertEqual(st_behind['staleReason'], 'behind_client')
            self.assertEqual(st_behind['installedPatch'], '16.25')
            self.assertIn('16.25', st_behind['staleMessage'])

            # 2) Same patch but snapshot > 21 days old -> stale (expired_age)
            st_age = desktop_backend.ranked_data_status(
                db_path=db,
                installed_build_fn=lambda: st_behind['snapshotPatch'] + '.100.1',
                now_utc=datetime(2027, 6, 1, 0, 0, tzinfo=timezone.utc),
            )
            self.assertTrue(st_age['stale'])
            self.assertEqual(st_age['staleReason'], 'expired_age')
            self.assertGreater(st_age['snapshotAgeDays'], 21)
            self.assertIn('天', st_age['staleMessage'])

            # 3) Matching patch & fresh generatedAt -> not stale
            gen_raw = st_behind['counter'].get('generatedAt')
            gen_dt = datetime.fromisoformat(gen_raw.replace('Z', '+00:00')) if gen_raw else datetime(2026, 4, 15, tzinfo=timezone.utc)
            st_fresh = desktop_backend.ranked_data_status(
                db_path=db,
                installed_build_fn=lambda: st_behind['snapshotPatch'] + '.100.1',
                now_utc=gen_dt,
            )
            self.assertFalse(st_fresh['stale'])
            self.assertEqual(st_fresh['staleReason'], '')
            self.assertEqual(st_fresh['staleMessage'], '')


if __name__ == '__main__':
    unittest.main()
