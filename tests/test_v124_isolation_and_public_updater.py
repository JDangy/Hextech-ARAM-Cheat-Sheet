"""Verification suite for v0.1.124:
1. Full source & compiled LeagueLink.exe (`Rune.league.link`) binary string isolation audit.
2. Coexistence with upstream 海斗小抄 (LOLHextechAssistant mutex, shortcuts, IsAssistantExecutable).
3. One-time strictly read-only legacy personal data migration (ranked_ledger.db + filtered settings.json).
4. Public zero-token rate-limit-proof GitHub Releases updater (302 web redirect primary, direct SHA256SUMS.txt
   + EXE download, strict 206 resume / bad 206 reset, API fallback without Authorization, no-token eligibility).
5. README.md / README.en.md local link, anchor, and disclosure verification.
"""
from __future__ import annotations

import hashlib
import http.server
import json
import os
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))

import build_standalone

FORBIDDEN_SOURCE_TOKENS = (
    'LOLHextechAssistant',
    'HextechRuneAssistant',
    '海克斯符文助手',
    '海克斯助手游戏联动',
    '海斗小抄.lnk',
    'assistant-latest.json',
    'Rune.assistant.update',
    'hextech-assistant-releases',
)


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _find_zig_exe() -> Path | None:
    env_zig = os.environ.get('LOL_ZIG')
    if env_zig and Path(env_zig).is_file():
        return Path(env_zig)
    found = shutil.which('zig')
    if found:
        return Path(found)
    d_zig = Path(r'D:\Hextech-ARAM-Cheat-Sheet\.build-tools\zig-0.13.0\zig.exe')
    if d_zig.is_file():
        return d_zig
    return None


def _compile_desktop_assembly(work: Path, version: str = '0.1.124') -> Path:
    system = Path(os.environ['SystemRoot'])
    framework = system / 'Microsoft.NET/Framework64/v4.0.30319'
    metadata = system / 'System32/WinMetadata'
    desktop_dir = ROOT / 'desktop'
    dummy = work / 'dummy.bin'
    dummy.write_bytes(b'123')
    ver_cs = work / 'ReleaseVersion.cs'
    ver_cs.write_text(
        '[assembly: System.Reflection.AssemblyTitle("海克斯助手")]\n'
        '[assembly: System.Reflection.AssemblyProduct("海克斯助手")]\n'
        f'[assembly: System.Reflection.AssemblyInformationalVersion("{version}")]\n'
        f'[assembly: System.Reflection.AssemblyFileVersion("{version}.0")]\n',
        encoding='utf-8-sig',
    )
    target = work / f'test-v124-{version}.exe'
    refs = [
        'System.Web.Extensions.dll',
        'System.Windows.Forms.dll',
        'System.Drawing.dll',
        'System.Runtime.Serialization.dll',
        'System.Xaml.dll',
        'System.IO.Compression.dll',
        'System.Security.dll',
        *(str(framework / 'WPF' / (x + '.dll')) for x in (
            'WindowsBase', 'PresentationCore', 'PresentationFramework', 'WindowsFormsIntegration',
        )),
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
        str(ver_cs),
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=60)
    if proc.returncode != 0:
        out = proc.stdout.decode('mbcs', errors='replace')
        err = proc.stderr.decode('mbcs', errors='replace')
        raise AssertionError(f'csc.exe /warnaserror+ failed:\n{out}\n{err}')
    return target


def _github_heading_slugs(md_text: str) -> set[str]:
    slugs: set[str] = set()
    counts: dict[str, int] = {}
    in_fence = False
    for raw_line in md_text.splitlines():
        line = raw_line.strip()
        if line.startswith('```'):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = re.match(r'^#{1,6}\s+(.+?)\s*#*$', raw_line)
        if not m:
            continue
        title = re.sub(r'`([^`]*)`', r'\1', m.group(1))
        title = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', title)
        slug = title.strip().lower()
        slug = re.sub(r'[^\w\-\s\u4e00-\u9fff]', '', slug)
        slug = re.sub(r'\s+', '-', slug).strip('-')
        n = counts.get(slug, 0)
        counts[slug] = n + 1
        slugs.add(slug if n == 0 else f'{slug}-{n}')
    return slugs


class IsolationSourceAndBinaryTests(unittest.TestCase):
    def test_source_scan_zero_legacy_runtime_leaks(self):
        scan_files: list[Path] = [ROOT / 'build_standalone.py']
        for sub in ('desktop', 'src', 'tools'):
            base = ROOT / sub
            if not base.is_dir():
                continue
            for p in base.rglob('*'):
                if p.is_file() and p.suffix.lower() in ('.cs', '.cpp', '.h', '.py', '.xaml', '.manifest', '.ps1'):
                    if '__pycache__' not in p.parts:
                        scan_files.append(p)

        violations: list[str] = []
        for path in scan_files:
            text = path.read_text(encoding='utf-8-sig', errors='strict')
            rel = path.relative_to(ROOT).as_posix()
            for lineno, line in enumerate(text.splitlines(), 1):
                if rel == 'desktop/RuneDesktop.cs' and 'LEGACY_READONLY_MIGRATION_ONLY' in line:
                    continue
                if rel == 'build_standalone.py' and 'BINARY_AUDIT_DENYLIST' in line:
                    continue
                for tok in FORBIDDEN_SOURCE_TOKENS:
                    if tok in line:
                        violations.append(f'{rel}:{lineno}: contains {tok!r}: {line.strip()}')
        self.assertEqual(violations, [], 'Legacy runtime identifier leaks found:\n' + '\n'.join(violations))

    def test_league_link_binary_string_audit(self):
        zig = _find_zig_exe()
        if zig is None:
            self.skipTest('zig.exe not available in this environment')
        with tempfile.TemporaryDirectory(prefix='hx-link-audit-') as tmp:
            helper = Path(tmp) / 'LeagueLink.exe'
            subprocess.run(
                [
                    str(zig), 'cc', '-target', 'x86_64-windows-gnu', '-x', 'c++', '-std=c++17',
                    '-fno-exceptions', '-fno-rtti', '-Os', '-s', '-municode', '-Wl,/subsystem:windows',
                    str(ROOT / 'desktop' / 'LeagueLink.cpp'), '-o', str(helper), '-ladvapi32', '-lkernel32',
                ],
                check=True,
                timeout=120,
            )
            build_standalone._audit_league_link_binary(helper)
            raw = helper.read_bytes()
            for forbidden in build_standalone.LEAGUE_LINK_FORBIDDEN_STRINGS:
                for enc in ('utf-8', 'utf-16-le', 'utf-16-be'):
                    self.assertNotIn(forbidden.encode(enc), raw, f'{forbidden!r} ({enc}) leaked into LeagueLink.exe')
            for required in build_standalone.LEAGUE_LINK_REQUIRED_STRINGS:
                self.assertIn(required.encode('utf-16-le'), raw, f'Missing {required!r} in LeagueLink.exe')


class DesktopIsolationAndPublicUpdaterTests(unittest.TestCase):
    _tmpdir: tempfile.TemporaryDirectory[str] | None = None
    _work: Path | None = None
    _exe_asm: Path | None = None
    _pwsh: Path | None = None

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory(prefix='hx-v124-dt-')
        cls._work = Path(cls._tmpdir.name)
        cls._exe_asm = _compile_desktop_assembly(cls._work, version='0.1.124')
        cls._pwsh = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._tmpdir is not None:
            cls._tmpdir.cleanup()

    def _run_ps(self, script: str, extra_env: dict[str, str] | None = None) -> str:
        env = {
            **os.environ,
            'HEXTECH_TEST_EXE': str(self._exe_asm),
            'HEXTECH_WORK': str(self._work),
        }
        if extra_env:
            env.update(extra_env)
        proc = subprocess.run(
            [str(self._pwsh), '-NoProfile', '-NonInteractive', '-Command', script],
            env=env,
            capture_output=True,
            text=True,
            encoding='utf-8',
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, f'PowerShell failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}')
        return proc.stdout

    def test_upstream_coexistence_mutex_shortcuts_and_exe_identity(self):
        out = self._run_ps(r"""
$ErrorActionPreference = 'Stop'
$asm = [System.Reflection.Assembly]::LoadFrom($env:HEXTECH_TEST_EXE)
$prog = $asm.GetType('Program', $true)
$las = $asm.GetType('LeagueAutoStart', $true)
$sFlags = [System.Reflection.BindingFlags]'Static,NonPublic'

# 1) Holding upstream mutex MUST NOT block acquiring HextechAssistantJD mutex
$firstUp = $false
$firstJd = $false
$mUp = New-Object System.Threading.Mutex($true, 'Local\LOLHextechAssistant.Desktop.v1', [ref]$firstUp)
try {
    if (-not $firstUp) { throw 'Failed to create upstream simulation mutex' }
    $mJd = New-Object System.Threading.Mutex($true, 'Local\HextechAssistantJD.Desktop.v1', [ref]$firstJd)
    try {
        if (-not $firstJd) { throw 'HextechAssistantJD mutex collided with upstream mutex!' }
    } finally {
        if ($firstJd) { $mJd.ReleaseMutex() }
        $mJd.Dispose()
    }
} finally {
    if ($firstUp) { $mUp.ReleaseMutex() }
    $mUp.Dispose()
}

# 2) Shortcuts: UpdateShortcut creates ONLY 海克斯助手.lnk and leaves 海斗小抄.lnk / 海克斯符文助手.lnk untouched byte-for-byte
$lnkDir = Join-Path $env:HEXTECH_WORK 'coexist-shortcuts'
$appVerDir = Join-Path $env:HEXTECH_WORK 'HextechAssistantJD\app\0.1.124'
New-Item -ItemType Directory -Force -Path $lnkDir, $appVerDir | Out-Null
$installedExe = Join-Path $appVerDir '海克斯助手.exe'
[System.IO.File]::WriteAllBytes($installedExe, [byte[]](0x4D, 0x5A, 0x90, 0x00))

$up1 = Join-Path $lnkDir '海斗小抄.lnk'
$up2 = Join-Path $lnkDir '海克斯符文助手.lnk'
$b1 = [byte[]](10, 20, 30, 40, 50)
$b2 = [byte[]](60, 70, 80, 90, 100)
[System.IO.File]::WriteAllBytes($up1, $b1)
[System.IO.File]::WriteAllBytes($up2, $b2)

$updShortcut = $las.GetMethod('UpdateShortcut', $sFlags)
$updShortcut.Invoke($null, [object[]]@([string]$lnkDir, [string]$installedExe, $false, $true)) | Out-Null

$ours = Join-Path $lnkDir '海克斯助手.lnk'
if (-not (Test-Path $ours)) { throw 'Missing 海克斯助手.lnk' }
if ([Convert]::ToBase64String([System.IO.File]::ReadAllBytes($up1)) -ne [Convert]::ToBase64String($b1)) { throw '海斗小抄.lnk was modified!' }
if ([Convert]::ToBase64String([System.IO.File]::ReadAllBytes($up2)) -ne [Convert]::ToBase64String($b2)) { throw '海克斯符文助手.lnk was modified!' }

# 3) IsAssistantExecutable rejects upstream exe name and accepts 海克斯助手.exe
$isAsst = $prog.GetMethod('IsAssistantExecutable', $sFlags)
if ($isAsst.Invoke($null, [object[]]@('C:\App\海克斯符文助手.exe'))) { throw 'Upstream exe name must be rejected' }
if (-not $isAsst.Invoke($null, [object[]]@('C:\App\海克斯助手.exe'))) { throw 'Own exe name must be accepted' }
if (-not $isAsst.Invoke($null, [object[]]@($env:HEXTECH_TEST_EXE))) { throw 'Own ProductName=海克斯助手 exe must be accepted' }

Write-Output 'COEXIST_OK'
""")
        self.assertIn('COEXIST_OK', out)

    def test_one_time_readonly_legacy_migration(self):
        out = self._run_ps(r"""
$ErrorActionPreference = 'Stop'
$asm = [System.Reflection.Assembly]::LoadFrom($env:HEXTECH_TEST_EXE)
$mig = $asm.GetType('LegacyProfileMigration', $true)
$sFlags = [System.Reflection.BindingFlags]'Static,NonPublic'
$tryMig = $mig.GetMethod('TryMigrateReadOnly', $sFlags)

function HashOf($p) {
    return [BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash([System.IO.File]::ReadAllBytes($p)))
}

# Case A: Full modified legacy dir -> copies DB & filtered settings (NO updater/repo/token), writes sentinel, zero mutation to legacy, idempotent second call
$caseA = Join-Path $env:HEXTECH_WORK 'mig-a'
$legA = Join-Path $caseA 'legacy'
$tgtA = Join-Path $caseA 'target'
New-Item -ItemType Directory -Force -Path $legA | Out-Null

$dbBytes = [byte[]](0x53,0x51,0x4C,0x69,0x74,0x65,0x20,0x66,0x6F,0x72,0x6D,0x61,0x74,0x20,0x33,0x00,0x01,0x02,0x03,0x04)
$walBytes = [byte[]](0x37,0x7F,0x06,0x82,0x11,0x22,0x33,0x44)
[System.IO.File]::WriteAllBytes((Join-Path $legA 'ranked_ledger.db'), $dbBytes)
[System.IO.File]::WriteAllBytes((Join-Path $legA 'ranked_ledger.db-wal'), $walBytes)
$settingsJson = '{"language":"zh-CN","ranked_stats_enabled":true,"ranked_counter_source":"opgg","ranked_spell_stopwatch_enabled":false,"updaterRepo":"JDangy/hextech-assistant-releases","tokenProtected":"AAAA_SECRET_CIPHER","autoCheckOnStartup":false,"repo":"JDangy/hextech-assistant-releases","draft_rank_enabled":true}'
[System.IO.File]::WriteAllText((Join-Path $legA 'settings.json'), $settingsJson, [System.Text.Encoding]::UTF8)
[System.IO.File]::WriteAllText((Join-Path $legA 'updater-config.json'), '{"repo":"JDangy/hextech-assistant-releases","tokenProtected":"OLD"}', [System.Text.Encoding]::UTF8)

$beforeHashes = @{}
Get-ChildItem -LiteralPath $legA -File | ForEach-Object { $beforeHashes[$_.Name] = HashOf $_.FullName }

$r1 = $tryMig.Invoke($null, [object[]]@([string]$tgtA, [string]$legA))
if ($r1 -ne 'migrated') { throw "Case A expected migrated, got $r1" }
if (-not (Test-Path (Join-Path $tgtA '.migrated_from_legacy'))) { throw 'Missing sentinel file' }
if ((HashOf (Join-Path $tgtA 'ranked_ledger.db')) -ne $beforeHashes['ranked_ledger.db']) { throw 'Ledger DB hash mismatch' }
if ((HashOf (Join-Path $tgtA 'ranked_ledger.db-wal')) -ne $beforeHashes['ranked_ledger.db-wal']) { throw 'Ledger WAL hash mismatch' }
if (Test-Path (Join-Path $tgtA 'updater-config.json')) { throw 'updater-config.json must NOT be migrated' }

$migratedSettings = [System.IO.File]::ReadAllText((Join-Path $tgtA 'settings.json'), [System.Text.Encoding]::UTF8)
if ($migratedSettings -notlike '*ranked_counter_source*') { throw 'Missing ranked_counter_source' }
if ($migratedSettings -notlike '*opgg*') { throw 'Missing opgg value' }
if ($migratedSettings -notlike '*draft_rank_enabled*') { throw 'Missing draft_rank_enabled' }
foreach ($bad in @('hextech-assistant-releases', 'tokenProtected', 'AAAA_SECRET_CIPHER', 'updaterRepo', 'autoCheckOnStartup')) {
    if ($migratedSettings.Contains($bad)) { throw "Sensitive/legacy updater key leaked: $bad" }
}

# Verify legacy directory is 100% byte-for-byte untouched
$afterNames = @(Get-ChildItem -LiteralPath $legA -File | ForEach-Object { $_.Name })
if ($afterNames.Count -ne $beforeHashes.Count) { throw 'Legacy directory file count changed!' }
foreach ($name in $beforeHashes.Keys) {
    if ((HashOf (Join-Path $legA $name)) -ne $beforeHashes[$name]) { throw "Legacy file modified: $name" }
}

# Second invocation must be strict no-op (even if target ledger deleted while sentinel remains)
[System.IO.File]::Delete((Join-Path $tgtA 'ranked_ledger.db'))
$r2 = $tryMig.Invoke($null, [object[]]@([string]$tgtA, [string]$legA))
if ($r2 -ne 'skipped_initialized') { throw "Second migration must be skipped, got $r2" }
if (Test-Path (Join-Path $tgtA 'ranked_ledger.db')) { throw 'Second migration re-copied DB despite sentinel!' }

# Case B: Vanilla upstream legacy dir (no ranked_ledger.db, no ranked_* keys) -> skipped cleanly
$caseB = Join-Path $env:HEXTECH_WORK 'mig-b'
$legB = Join-Path $caseB 'legacy'
$tgtB = Join-Path $caseB 'target'
New-Item -ItemType Directory -Force -Path $legB | Out-Null
[System.IO.File]::WriteAllText((Join-Path $legB 'settings.json'), '{"language":"zh-CN","draft_rank_enabled":true}', [System.Text.Encoding]::UTF8)
$rB = $tryMig.Invoke($null, [object[]]@([string]$tgtB, [string]$legB))
if ($rB -ne 'skipped_no_mod_evidence') { throw "Case B expected skipped_no_mod_evidence, got $rB" }
if (Test-Path $tgtB) { throw 'Case B must not create target directory' }

# Case C: Target already initialized with settings.json -> skipped without overwriting
$caseC = Join-Path $env:HEXTECH_WORK 'mig-c'
$tgtC = Join-Path $caseC 'target'
New-Item -ItemType Directory -Force -Path $tgtC | Out-Null
[System.IO.File]::WriteAllText((Join-Path $tgtC 'settings.json'), '{"existing":true}', [System.Text.Encoding]::UTF8)
$rC = $tryMig.Invoke($null, [object[]]@([string]$tgtC, [string]$legA))
if ($rC -ne 'skipped_initialized') { throw "Case C expected skipped_initialized, got $rC" }
if ([System.IO.File]::ReadAllText((Join-Path $tgtC 'settings.json')) -ne '{"existing":true}') { throw 'Case C overwrote existing settings!' }

Write-Output 'MIGRATION_OK'
""")
        self.assertIn('MIGRATION_OK', out)

    def test_public_zero_token_web_redirect_updater_and_api_fallback(self):
        exe_payload = b'MZ' + os.urandom(48 * 1024 + 77)
        exe_sha = hashlib.sha256(exe_payload).hexdigest()
        exe_name = 'HextechAssistant-0.1.125.exe'
        sums_body = f'{exe_sha}  {exe_name}\n'.encode('utf-8')
        prefix_len = 16384

        state = {
            'mode': 'web_good',  # web_good | web_no_release | web_500_fallback
            'api_hits': 0,
            'auth_seen': False,
            'bad_206_sent': False,
            'range_seen': False,
        }
        lock = threading.Lock()

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _send(self, code: int, body: bytes = b'', headers: dict[str, str] | None = None):
                self.send_response(code)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def do_GET(self):
                host = f'http://127.0.0.1:{self.server.server_address[1]}'
                with lock:
                    if self.headers.get('Authorization'):
                        state['auth_seen'] = True
                    mode = state['mode']

                if self.path == '/JDangy/Hextech-ARAM-Cheat-Sheet/releases/latest':
                    if mode == 'web_no_release':
                        self._send(302, b'', {'Location': '/JDangy/Hextech-ARAM-Cheat-Sheet/releases'})
                        return
                    if mode == 'web_500_fallback':
                        self._send(500, b'error')
                        return
                    self._send(302, b'', {'Location': '/JDangy/Hextech-ARAM-Cheat-Sheet/releases/tag/v0.1.125'})
                    return

                if self.path == '/JDangy/Hextech-ARAM-Cheat-Sheet/releases/download/v0.1.125/SHA256SUMS.txt':
                    self._send(302, b'', {'Location': f'{host}/cdn/sums'})
                    return

                if self.path == f'/JDangy/Hextech-ARAM-Cheat-Sheet/releases/download/v0.1.125/{exe_name}':
                    self._send(302, b'', {'Location': f'{host}/cdn/exe'})
                    return

                if self.path == '/cdn/sums':
                    self._send(200, sums_body, {'Content-Type': 'text/plain'})
                    return

                if self.path == '/cdn/exe':
                    rng = self.headers.get('Range')
                    with lock:
                        if rng:
                            state['range_seen'] = True
                        if mode == 'web_good_bad206' and rng and not state['bad_206_sent']:
                            state['bad_206_sent'] = True
                            send_bad_206 = True
                        else:
                            send_bad_206 = False
                    if send_bad_206:
                        self._send(206, exe_payload[10:], {'Content-Range': f'bytes 999-{len(exe_payload) - 1}/{len(exe_payload)}'})
                        return
                    if rng:
                        m = re.fullmatch(r'bytes=(\d+)-', rng.strip())
                        if m:
                            offset = int(m.group(1))
                            chunk = exe_payload[offset:]
                            self._send(206, chunk, {
                                'Content-Type': 'application/octet-stream',
                                'Content-Range': f'bytes {offset}-{len(exe_payload) - 1}/{len(exe_payload)}',
                            })
                            return
                    self._send(200, exe_payload, {'Content-Type': 'application/octet-stream'})
                    return

                if self.path == '/repos/JDangy/Hextech-ARAM-Cheat-Sheet/releases/latest':
                    with lock:
                        state['api_hits'] += 1
                    doc = {
                        'id': 9101, 'tag_name': 'v0.1.125', 'draft': False, 'prerelease': False,
                        'assets': [
                            {'id': 9201, 'name': exe_name, 'url': f'{host}/repos/JDangy/Hextech-ARAM-Cheat-Sheet/releases/assets/9201', 'size': len(exe_payload), 'state': 'uploaded'},
                            {'id': 9202, 'name': 'SHA256SUMS.txt', 'url': f'{host}/repos/JDangy/Hextech-ARAM-Cheat-Sheet/releases/assets/9202', 'size': len(sums_body), 'state': 'uploaded'},
                        ],
                    }
                    self._send(200, json.dumps(doc).encode('utf-8'), {'Content-Type': 'application/json'})
                    return

                self._send(404, b'')

        server = _ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        prefix_file = self._work / 'pub-prefix.bin'
        prefix_file.write_bytes(exe_payload[:prefix_len])
        base = f'http://127.0.0.1:{port}'

        # 1) Primary zero-token web 302 redirect + 206 Range resume + SHA256 verification (0 API hits, 0 auth headers)
        out1 = self._run_ps(
            r"""
$ErrorActionPreference = 'Stop'
$asm = [System.Reflection.Assembly]::LoadFrom($env:HEXTECH_TEST_EXE)
$upd = $asm.GetType('AssistantUpdate', $true)
$sFlags = [System.Reflection.BindingFlags]'Static,NonPublic'
$iFlags = [System.Reflection.BindingFlags]'Instance,NonPublic,Public'
function F($o, $n) { $o.GetType().GetField($n, $iFlags).GetValue($o) }

$cfgPath = [string](Join-Path $env:HEXTECH_WORK 'pub-missing-cfg.json')
$updDir = [string](Join-Path $env:HEXTECH_WORK 'pub-updates')
New-Item -ItemType Directory -Force -Path $updDir | Out-Null
[System.IO.File]::Copy($env:HEXTECH_PREFIX, (Join-Path $updDir 'HextechAssistant-0.1.125.exe.part'), $true)

$ins = $upd.GetMethod('InspectWithBases', $sFlags).Invoke($null, [object[]]@('0.1.124', $true, $cfgPath, $env:HEXTECH_BASE, $env:HEXTECH_BASE, $true, $null))
$avail = F $ins 'Available'
if ($null -eq $avail -or $avail.ToString() -ne '0.1.125') { throw "Expected 0.1.125, got $(F $ins 'Message')" }
$rel = F $ins 'Release'
if (-not (F $rel 'IsPublicWeb')) { throw 'Expected IsPublicWeb=true' }

$dl = $upd.GetMethod('DownloadAndVerify', $sFlags).Invoke($null, [object[]]@($rel, $null, $updDir, $null, [System.Threading.CancellationToken]::None, $true, 10))
if (-not (F $dl 'Succeeded')) { throw "Public download failed: $(F $dl 'Message')" }
if ((F $dl 'Sha256') -ne $env:HEXTECH_SHA) { throw 'Public SHA256 mismatch' }

$elig = $upd.GetMethod('IsStagedUpdateEligible', $sFlags)
if (-not $elig.Invoke($null, [object[]]@($dl, 'JDangy/Hextech-ARAM-Cheat-Sheet', $false, $rel))) { throw 'Public staged update must be eligible without token!' }
if ($elig.Invoke($null, [object[]]@($dl, 'Other/Repo', $false, $null))) { throw 'Repo switch must invalidate public staged update!' }
Write-Output 'PUBLIC_WEB_OK'
""",
            {'HEXTECH_BASE': base, 'HEXTECH_SHA': exe_sha, 'HEXTECH_PREFIX': str(prefix_file)},
        )
        self.assertIn('PUBLIC_WEB_OK', out1)
        self.assertEqual(state['api_hits'], 0, 'Primary public web path must NOT consume REST API quota!')
        self.assertFalse(state['auth_seen'], 'Public web path must NEVER send Authorization header!')
        self.assertTrue(state['range_seen'], 'Expected Range resume request!')

        # 2) Bad 206 Content-Range on public web path -> resets to 0 once and succeeds
        with lock:
            state['mode'] = 'web_good_bad206'
        out_bad206 = self._run_ps(
            r"""
$ErrorActionPreference = 'Stop'
$asm = [System.Reflection.Assembly]::LoadFrom($env:HEXTECH_TEST_EXE)
$upd = $asm.GetType('AssistantUpdate', $true)
$sFlags = [System.Reflection.BindingFlags]'Static,NonPublic'
$iFlags = [System.Reflection.BindingFlags]'Instance,NonPublic,Public'
function F($o, $n) { $o.GetType().GetField($n, $iFlags).GetValue($o) }
$updDir = [string](Join-Path $env:HEXTECH_WORK 'pub-updates-bad206')
New-Item -ItemType Directory -Force -Path $updDir | Out-Null
[System.IO.File]::WriteAllBytes((Join-Path $updDir 'HextechAssistant-0.1.125.exe.part'), [byte[]](1..100))
$ins = $upd.GetMethod('InspectWithBases', $sFlags).Invoke($null, [object[]]@('0.1.124', $true, [string](Join-Path $env:HEXTECH_WORK 'pub-missing-cfg.json'), $env:HEXTECH_BASE, $env:HEXTECH_BASE, $true, $null))
$dl = $upd.GetMethod('DownloadAndVerify', $sFlags).Invoke($null, [object[]]@((F $ins 'Release'), $null, $updDir, $null, [System.Threading.CancellationToken]::None, $true, 10))
if (-not (F $dl 'Succeeded')) { throw "Bad 206 recovery failed: $(F $dl 'Message')" }
Write-Output 'PUBLIC_BAD206_OK'
""",
            {'HEXTECH_BASE': base},
        )
        self.assertIn('PUBLIC_BAD206_OK', out_bad206)
        self.assertTrue(state['bad_206_sent'])
        self.assertEqual(state['api_hits'], 0)

        # 3) No published release redirect (/releases) -> zero API calls, clean Chinese message
        with lock:
            state['mode'] = 'web_no_release'
        out_none = self._run_ps(
            r"""
$ErrorActionPreference = 'Stop'
$asm = [System.Reflection.Assembly]::LoadFrom($env:HEXTECH_TEST_EXE)
$upd = $asm.GetType('AssistantUpdate', $true)
$sFlags = [System.Reflection.BindingFlags]'Static,NonPublic'
$iFlags = [System.Reflection.BindingFlags]'Instance,NonPublic,Public'
$ins = $upd.GetMethod('InspectWithBases', $sFlags).Invoke($null, [object[]]@('0.1.124', $true, [string](Join-Path $env:HEXTECH_WORK 'pub-missing-cfg.json'), $env:HEXTECH_BASE, $env:HEXTECH_BASE, $true, $null))
Write-Output ($ins.GetType().GetField('Message', $iFlags).GetValue($ins))
""",
            {'HEXTECH_BASE': base},
        )
        self.assertIn('暂无', out_none)
        self.assertEqual(state['api_hits'], 0)

        # 4) Web redirect HTTP 500 -> automatic fallback to unauthenticated REST API
        with lock:
            state['mode'] = 'web_500_fallback'
        out_fb = self._run_ps(
            r"""
$ErrorActionPreference = 'Stop'
$asm = [System.Reflection.Assembly]::LoadFrom($env:HEXTECH_TEST_EXE)
$upd = $asm.GetType('AssistantUpdate', $true)
$sFlags = [System.Reflection.BindingFlags]'Static,NonPublic'
$iFlags = [System.Reflection.BindingFlags]'Instance,NonPublic,Public'
$ins = $upd.GetMethod('InspectWithBases', $sFlags).Invoke($null, [object[]]@('0.1.124', $true, [string](Join-Path $env:HEXTECH_WORK 'pub-missing-cfg.json'), $env:HEXTECH_BASE, $env:HEXTECH_BASE, $true, $null))
$avail = $ins.GetType().GetField('Available', $iFlags).GetValue($ins)
if ($null -eq $avail -or $avail.ToString() -ne '0.1.125') { throw 'API fallback failed' }
Write-Output 'API_FALLBACK_OK'
""",
            {'HEXTECH_BASE': base},
        )
        self.assertIn('API_FALLBACK_OK', out_fb)
        self.assertEqual(state['api_hits'], 1)
        self.assertFalse(state['auth_seen'], 'Unauthenticated fallback must NOT send Authorization header!')


class ReadmeLinksAndDisclosureTests(unittest.TestCase):
    def test_readme_local_links_anchors_and_disclosures(self):
        for fname in ('README.md', 'README.en.md'):
            md_path = ROOT / fname
            text = md_path.read_text(encoding='utf-8')
            slugs = _github_heading_slugs(text)
            for m in re.finditer(r'!?\[[^\]]*\]\(([^)]+)\)', text):
                href = m.group(1).strip()
                if href.startswith(('http://', 'https://', 'mailto:')):
                    continue
                if href.startswith('#'):
                    anchor = unquote(href[1:]).lower()
                    self.assertIn(anchor, slugs, f'{fname}: broken anchor {href!r} (available: {sorted(slugs)})')
                else:
                    file_part, _, frag = href.partition('#')
                    target = (md_path.parent / file_part).resolve()
                    self.assertTrue(target.exists(), f'{fname}: broken local link {href!r} -> {target}')
                    if frag and target.suffix.lower() == '.md':
                        other_slugs = _github_heading_slugs(target.read_text(encoding='utf-8'))
                        self.assertIn(unquote(frag).lower(), other_slugs, f'{fname}: broken cross-doc anchor {href!r}')

            # Required public free test release links & attribution
            self.assertIn('https://github.com/JDangy/Hextech-ARAM-Cheat-Sheet/releases/latest', text)
            self.assertIn('https://github.com/yuejianli-z/Hextech-ARAM-Cheat-Sheet/issues/4', text)
            self.assertIn('czgreat/aramhex-data', text)
            self.assertIn('THIRD_PARTY.md', text)
            self.assertIn('LICENSE', text)

        zh = (ROOT / 'README.md').read_text(encoding='utf-8')
        en = (ROOT / 'README.en.md').read_text(encoding='utf-8')
        for stale in ('只公开源码不发修改版安装包', '不提供修改版公开安装包下载', '勿另行分发安装包'):
            self.assertNotIn(stale, zh)
        for stale in ('source only, no modified installers', 'do not redistribute the executable'):
            self.assertNotIn(stale, en)


if __name__ == '__main__':
    unittest.main()
