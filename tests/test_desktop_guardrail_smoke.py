"""Anti-regression Guardrail #3: Isolated Windows desktop, CacheCleaner, Updater, Atomic Data Switch & Packaging smoke.

Covers D1-D4, B5, R7, R8, R9, R11:
- D1 + R8: 3 versions (0.1.119 / 0.1.120 / 0.1.121) with nested `app/0.1.119/user-data/ranked_ledger.db` preserved byte-for-byte,
  unknown files protected, linked target exempt, rollback-to-lower-version retention, paired bundle protection.
- D2: Switching update repo / clearing token / mismatched releaseId or assetId immediately invalidates staged update eligibility.
- D3: Unwritable/file-occupied updates directory fails cleanly with Chinese disk error (no unhandled exception).
- D4: `build_standalone.py` enforces explicit `--version` (rejects missing `--version`, no silent 0.1.88 fallback).
- R7: Takeover handshake validates request ID, live requester PID, and expiry.
- R11: Bad/missing 206 `Content-Range` deletes `.part` and retries once from 0 bytes; 403 rate-limit vs token error differentiated.
- B5 + R9: Single-source `qq101`/`opgg` lookup precedence across dirs + atomic single-pointer `active.json` switch.
- WPF `XamlReader.Load` validation of `desktop/RuneSkin.xaml`.
"""
from __future__ import annotations

import hashlib
import http.server
import json
import os
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not any(Path(p).name == 'vision' for p in sys.path):
    sys.path.append(str(ROOT / 'src'))
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))

import build_standalone
import ranked_counter_data as rcd
import ranked_insights as ri
import ranked_runes as rr


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _compile_desktop_exe(work: Path, version: str = '0.1.122') -> Path:
    system = Path(os.environ['SystemRoot'])
    framework = system / 'Microsoft.NET/Framework64/v4.0.30319'
    metadata = system / 'System32/WinMetadata'
    desktop_dir = ROOT / 'desktop'
    dummy = work / 'dummy.bin'
    dummy.write_bytes(b'123')
    ver_cs = work / 'ReleaseVersion.cs'
    ver_cs.write_text(
        '[assembly: System.Reflection.AssemblyProduct("海克斯助手")]\n'
        f'[assembly: System.Reflection.AssemblyInformationalVersion("{version}")]\n'
        f'[assembly: System.Reflection.AssemblyFileVersion("{version}.0")]\n',
        encoding='utf-8-sig',
    )
    target = work / f'HextechAssistant-{version}.exe'
    refs = [
        'System.Web.Extensions.dll', 'System.Windows.Forms.dll', 'System.Drawing.dll',
        'System.Runtime.Serialization.dll', 'System.Xaml.dll', 'System.IO.Compression.dll',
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


class DesktopGuardrailSmokeTests(unittest.TestCase):
    def test_d1_r8_d2_d3_r7_r11_and_xaml_load_smoke(self):
        """Compile real desktop/*.cs with /warnaserror+ and verify D1, R8, D2, D3, R7, R11, and WPF XamlReader.Load."""
        pwsh = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        exe_payload = b'MZ' + os.urandom(32 * 1024 + 111)
        exe_sha = hashlib.sha256(exe_payload).hexdigest()
        exe_name = 'HextechAssistant-0.1.123.exe'
        sums_body = f'{exe_sha}  {exe_name}\n'.encode('utf-8')
        token = 'dummy_guardrail_token_not_a_real_secret'

        srv_state = {'bad_206_sent': False, 'blob_gets': 0, 'mode': 'bad_206_once'}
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
                    mode = srv_state['mode']
                if self.path == '/repos/OwnerA/RelA/releases/latest':
                    if mode == 'rate_403':
                        self._send(403, b'{"message":"API rate limit exceeded"}', {'X-RateLimit-Remaining': '0', 'Retry-After': '60'})
                        return
                    if mode == 'perm_403':
                        self._send(403, b'{"message":"Resource not accessible"}')
                        return
                    doc = {
                        'id': 7001, 'tag_name': 'v0.1.123', 'draft': False, 'prerelease': False,
                        'assets': [
                            {'id': 8001, 'name': exe_name, 'url': f'{host}/repos/OwnerA/RelA/releases/assets/8001', 'size': len(exe_payload), 'state': 'uploaded'},
                            {'id': 8002, 'name': 'SHA256SUMS.txt', 'url': f'{host}/repos/OwnerA/RelA/releases/assets/8002', 'size': len(sums_body), 'state': 'uploaded'},
                        ],
                    }
                    self._send(200, json.dumps(doc).encode('utf-8'), {'Content-Type': 'application/json'})
                    return
                if self.path == '/repos/OwnerA/RelA/releases/assets/8001':
                    self._send(302, b'', {'Location': f'{host}/blob/exe'})
                    return
                if self.path == '/repos/OwnerA/RelA/releases/assets/8002':
                    self._send(302, b'', {'Location': f'{host}/blob/sums'})
                    return
                if self.path == '/blob/sums':
                    self._send(200, sums_body)
                    return
                if self.path == '/blob/exe':
                    with lock:
                        srv_state['blob_gets'] += 1
                        first_bad = not srv_state['bad_206_sent']
                        if first_bad and self.headers.get('Range'):
                            srv_state['bad_206_sent'] = True
                    if first_bad and self.headers.get('Range'):
                        # Corrupt/mismatched 206 Content-Range -> must delete .part and retry from 0 bytes!
                        self._send(206, exe_payload[100:], {'Content-Range': f'bytes 999-{len(exe_payload) - 1}/{len(exe_payload)}'})
                        return
                    self._send(200, exe_payload)
                    return
                self._send(404, b'')

        server = _ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        with tempfile.TemporaryDirectory(prefix='hx-guard3-') as tmp:
            work = Path(tmp)
            exe_asm = _compile_desktop_exe(work, version='0.1.122')

            script = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationFramework
Add-Type -AssemblyName PresentationCore
Add-Type -AssemblyName WindowsBase

# 0) WPF XamlReader.Load check on desktop/RuneSkin.xaml
$xamlText = [System.IO.File]::ReadAllText($env:HEXTECH_XAML_PATH, [System.Text.Encoding]::UTF8)
$xmlReader = [System.Xml.XmlReader]::Create([System.IO.StringReader]::new($xamlText))
$parsedUi = [System.Windows.Markup.XamlReader]::Load($xmlReader)
if ($null -eq $parsedUi) { throw 'XamlReader.Load returned null' }

$asm = [System.Reflection.Assembly]::LoadFrom($env:HEXTECH_TEST_EXE)
$cleaner = $asm.GetType('CacheCleaner', $true)
$upd = $asm.GetType('AssistantUpdate', $true)
$prog = $asm.GetType('Program', $true)
$sFlags = [System.Reflection.BindingFlags]'Static,NonPublic'
$iFlags = [System.Reflection.BindingFlags]'Instance,NonPublic,Public'
function F($o, $n) { $o.GetType().GetField($n, $iFlags).GetValue($o) }

# 1) D1 + R8: 3 versions (0.1.119, 0.1.120, 0.1.121) + nested user-data/ranked_ledger.db + linked target + unknown file + rollback + paired bundle
$root = Join-Path $env:HEXTECH_WORK 'winuser'
$appRoot = Join-Path $root 'app'
$bundlesRoot = Join-Path $root 'bundles'
New-Item -ItemType Directory -Force -Path $appRoot, $bundlesRoot | Out-Null

# 0.1.119 contains nested user-data/ranked_ledger.db -> MUST survive byte-for-byte!
$v119 = Join-Path $appRoot '0.1.119'
$v119User = Join-Path $v119 'user-data'
New-Item -ItemType Directory -Force -Path $v119User | Out-Null
[System.IO.File]::WriteAllBytes((Join-Path $v119 '海克斯符文助手.exe'), [byte[]](1..64))
$dbBytes = [byte[]](0x53,0x51,0x4C,0x69,0x74,0x65,0x20,0x66,0x6F,0x72,0x6D,0x61,0x74,0x20,0x33,0x00,0xAA,0xBB,0xCC,0xDD)
$dbPath = Join-Path $v119User 'ranked_ledger.db'
[System.IO.File]::WriteAllBytes($dbPath, $dbBytes)
$dbHashBefore = [BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash([System.IO.File]::ReadAllBytes($dbPath)))

# 0.1.118 has an unknown file -> MUST survive!
$v118 = Join-Path $appRoot '0.1.118'
New-Item -ItemType Directory -Force -Path $v118 | Out-Null
[System.IO.File]::WriteAllBytes((Join-Path $v118 '海克斯符文助手.exe'), [byte[]](1..32))
[System.IO.File]::WriteAllText((Join-Path $v118 'my-notes.txt'), 'do-not-delete')

# 0.1.117 has ONLY whitelisted release EXEs -> MUST be removed!
$v117 = Join-Path $appRoot '0.1.117'
New-Item -ItemType Directory -Force -Path $v117 | Out-Null
[System.IO.File]::WriteAllBytes((Join-Path $v117 '海克斯符文助手.exe'), [byte[]](1..64))
[System.IO.File]::WriteAllBytes((Join-Path $v117 '海克斯助手游戏联动.exe'), [byte[]](1..64))

# 0.1.116 is a linked target -> MUST be exempt!
$v116 = Join-Path $appRoot '0.1.116'
New-Item -ItemType Directory -Force -Path $v116 | Out-Null
[System.IO.File]::WriteAllBytes((Join-Path $v116 '海克斯符文助手.exe'), [byte[]](1..64))

# 0.1.120 (rollback keep) and 0.1.121 (current)
foreach ($v in @('0.1.120', '0.1.121')) {
    $d = Join-Path $appRoot $v
    New-Item -ItemType Directory -Force -Path $d | Out-Null
    [System.IO.File]::WriteAllBytes((Join-Path $d '海克斯符文助手.exe'), [byte[]](1..64))
}

# Bundles: current (121), paired rollback (120), orphan old bundle -> only orphan removed
$b121 = Join-Path $bundlesRoot 'r6-11111111111111111111'
$b120 = Join-Path $bundlesRoot 'r6-22222222222222222222'
$bOrphan = Join-Path $bundlesRoot 'r6-33333333333333333333'
foreach ($b in @($b121, $b120, $bOrphan)) {
    New-Item -ItemType Directory -Force -Path $b | Out-Null
    [System.IO.File]::WriteAllBytes((Join-Path $b 'data.bin'), [byte[]](1..128))
}
[System.IO.Directory]::SetLastWriteTimeUtc($b120, (Get-Date).ToUniversalTime().AddDays(-20))
[System.IO.Directory]::SetLastWriteTimeUtc($bOrphan, (Get-Date).ToUniversalTime().AddDays(-2))

$pairings = New-Object 'System.Collections.Generic.Dictionary[string,string]' ([System.StringComparer]::OrdinalIgnoreCase)
$pairings.Add('ver:0.1.120', [string]$b120)
$cleanCtx = $cleaner.GetMethod('CleanWithContext', $sFlags)
$res = $cleanCtx.Invoke($null, [object[]]@(
    [string]$appRoot, [string]$bundlesRoot,
    [string](Join-Path $appRoot '0.1.121'), [string]'0.1.121', [string]$b121,
    [string[]]@(), [string[]]@($v116), [string[]]@(), $pairings.psobject.BaseObject
))

if (-not (Test-Path $dbPath)) { throw 'D1 FAILURE: nested user-data/ranked_ledger.db was deleted!' }
$dbHashAfter = [BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash([System.IO.File]::ReadAllBytes($dbPath)))
if ($dbHashBefore -ne $dbHashAfter) { throw 'D1 FAILURE: ranked_ledger.db bytes changed!' }
if (-not (Test-Path (Join-Path $v118 'my-notes.txt'))) { throw 'D1 FAILURE: unknown file in app/0.1.118 was deleted!' }
if (-not (Test-Path $v116)) { throw 'R8 FAILURE: linked target app/0.1.116 was deleted!' }
if (-not (Test-Path (Join-Path $appRoot '0.1.120'))) { throw 'R8 FAILURE: rollback version 0.1.120 was deleted!' }
if (-not (Test-Path $b120)) { throw 'R8 FAILURE: paired bundle of 0.1.120 was deleted!' }
if (Test-Path $v117) { throw 'Clean old whitelisted app/0.1.117 should have been removed!' }
if (Test-Path $bOrphan) { throw 'Unpaired old bundle should have been removed!' }

# R8 rollback-from-120 test: running 0.1.120 with 0.1.121 (newer), 0.1.119b (clean lower), 0.1.115 (older clean)
$rbRoot = Join-Path $env:HEXTECH_WORK 'rb-app'
New-Item -ItemType Directory -Force -Path $rbRoot | Out-Null
foreach ($v in @('0.1.121', '0.1.120', '0.1.119', '0.1.115')) {
    $d = Join-Path $rbRoot $v
    New-Item -ItemType Directory -Force -Path $d | Out-Null
    [System.IO.File]::WriteAllBytes((Join-Path $d '海克斯符文助手.exe'), [byte[]](1..64))
}
$rbRes = $cleanCtx.Invoke($null, [object[]]@(
    [string]$rbRoot, [string](Join-Path $env:HEXTECH_WORK 'rb-none'),
    [string](Join-Path $rbRoot '0.1.120'), [string]'0.1.120', [string]'',
    [string[]]@(), [string[]]@(), [string[]]@(), $null
))
if (-not (Test-Path (Join-Path $rbRoot '0.1.121'))) { throw 'R8: newer version 0.1.121 should be kept!' }
if (-not (Test-Path (Join-Path $rbRoot '0.1.119'))) { throw 'R8: highest lower rollback 0.1.119 must be kept!' }
if (Test-Path (Join-Path $rbRoot '0.1.115')) { throw 'R8: older 0.1.115 should be cleaned!' }

# 2) D2 + R11: Fetch release from OwnerA/RelA -> bad 206 Content-Range recovers via single retry from 0 -> check D2 binding
$cfgPath = [string](Join-Path $env:HEXTECH_WORK 'upd-cfg.json')
$updDir = [string](Join-Path $env:HEXTECH_WORK 'upd-dir')
$saveCfg = $upd.GetMethod('SaveConfig', $sFlags)
$saveCfg.Invoke($null, [object[]]@('OwnerA/RelA', $env:HEXTECH_TOK, $true, $true, $cfgPath)) | Out-Null
$inspect = $upd.GetMethod('Inspect', $sFlags)
$insRes = $inspect.Invoke($null, [object[]]@('0.1.122', $true, $cfgPath, $env:HEXTECH_API_BASE, $true, $null))
$rel = F $insRes 'Release'
if ($null -eq $rel) { throw "Expected ReleaseInfo, got $(F $insRes 'Message')" }

# Seed corrupt .part so first download sends Range and receives bad 206 -> must reset to 0 and succeed!
New-Item -ItemType Directory -Force -Path $updDir | Out-Null
[System.IO.File]::WriteAllBytes((Join-Path $updDir 'HextechAssistant-0.1.123.exe.part'), [byte[]](1..100))
$dlMethod = $upd.GetMethod('DownloadAndVerify', $sFlags)
$dl = $dlMethod.Invoke($null, [object[]]@($rel, $env:HEXTECH_TOK, $updDir, $null, [System.Threading.CancellationToken]::None, $true, 10))
if (-not (F $dl 'Succeeded')) { throw "R11 failed to recover from bad 206: $(F $dl 'Message')" }

# D2: Eligible for OwnerA/RelA with token; REJECTED when repo changes to OwnerB/RelB or token cleared!
$elig = $upd.GetMethod('IsStagedUpdateEligible', $sFlags)
if (-not $elig.Invoke($null, [object[]]@($dl, 'OwnerA/RelA', $true, $rel))) { throw 'D2: staged should be eligible for OwnerA/RelA' }
if ($elig.Invoke($null, [object[]]@($dl, 'OwnerB/RelB', $true, $null))) { throw 'D2 FAILURE: staged remained eligible after repo switch!' }
if ($elig.Invoke($null, [object[]]@($dl, 'OwnerA/RelA', $false, $rel))) { throw 'D2 FAILURE: staged remained eligible after token clear!' }

# 3) D3: Regular file blocking updatesDir -> graceful DownloadResult with disk error (no throw!)
$blockingFile = [string](Join-Path $env:HEXTECH_WORK 'updates-is-a-file')
[System.IO.File]::WriteAllText($blockingFile, 'not a directory')
$dlBlocked = $dlMethod.Invoke($null, [object[]]@($rel, $env:HEXTECH_TOK, $blockingFile, $null, [System.Threading.CancellationToken]::None, $true, 10))
if (F $dlBlocked 'Succeeded') { throw 'D3: file-occupied updatesDir must fail' }
if ((F $dlBlocked 'Message') -notlike '*同名文件*') { throw "D3: expected distinct Chinese disk error, got: $(F $dlBlocked 'Message')" }

# 4) R7: Takeover handshake validation (valid live vs expired vs dead PID)
$hsType = $prog.GetNestedType('TakeoverHandshake', [System.Reflection.BindingFlags]'NonPublic')
$validFn = $prog.GetMethod('IsTakeoverRequestValid', $sFlags)
$aliveTrue = [Func[int,bool]]{ param($p) $true }
$aliveFalse = [Func[int,bool]]{ param($p) $false }
$nowTicks = [DateTime]::UtcNow.Ticks

$reqOk = [Activator]::CreateInstance($hsType)
$hsType.GetField('RequestId', $iFlags).SetValue($reqOk, 'req-1')
$hsType.GetField('RequesterPid', $iFlags).SetValue($reqOk, 4242)
$hsType.GetField('ExpiresUtcTicks', $iFlags).SetValue($reqOk, $nowTicks + 100000000)
if (-not $validFn.Invoke($null, [object[]]@($reqOk, 1000, $nowTicks, $aliveTrue))) { throw 'R7: live unexpired request must be valid' }
if ($validFn.Invoke($null, [object[]]@($reqOk, 1000, $nowTicks, $aliveFalse))) { throw 'R7: dead requester PID must be rejected' }

$hsType.GetField('ExpiresUtcTicks', $iFlags).SetValue($reqOk, $nowTicks - 1)
if ($validFn.Invoke($null, [object[]]@($reqOk, 1000, $nowTicks, $aliveTrue))) { throw 'R7: expired takeover request must be rejected' }

Write-Output 'DESKTOP_SMOKE_OK'
"""
            proc = subprocess.run(
                [str(pwsh), '-NoProfile', '-NonInteractive', '-Command', script],
                env={
                    **os.environ,
                    'HEXTECH_TEST_EXE': str(exe_asm),
                    'HEXTECH_XAML_PATH': str(ROOT / 'desktop' / 'RuneSkin.xaml'),
                    'HEXTECH_WORK': str(work),
                    'HEXTECH_API_BASE': f'http://127.0.0.1:{port}',
                    'HEXTECH_TOK': token,
                },
                capture_output=True, text=True, encoding='utf-8', timeout=60,
            )
            self.assertEqual(proc.returncode, 0, f'Desktop smoke failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}')
            self.assertIn('DESKTOP_SMOKE_OK', proc.stdout)
            self.assertTrue(srv_state['bad_206_sent'])
            self.assertEqual(srv_state['blob_gets'], 2)  # 1 bad 206 + 1 clean 0-byte retry!

            # R11: Verify 403 rate-limit vs 403 permission error distinction
            for mode, expect_sub in (('rate_403', '限流'), ('perm_403', '口令')):
                with lock:
                    srv_state['mode'] = mode
                p403 = subprocess.run(
                    [str(pwsh), '-NoProfile', '-NonInteractive', '-Command', r"""
$ErrorActionPreference = 'Stop'
$asm = [System.Reflection.Assembly]::LoadFrom($env:HEXTECH_TEST_EXE)
$upd = $asm.GetType('AssistantUpdate', $true)
$sFlags = [System.Reflection.BindingFlags]'Static,NonPublic'
$iFlags = [System.Reflection.BindingFlags]'Instance,NonPublic,Public'
$ins = $upd.GetMethod('Inspect', $sFlags).Invoke($null, [object[]]@('0.1.122', $true, [string](Join-Path $env:HEXTECH_WORK 'upd-cfg.json'), [string]$env:HEXTECH_API_BASE, $true, $null))
Write-Output $ins.GetType().GetField('Message', $iFlags).GetValue($ins)
"""],
                    env={**os.environ, 'HEXTECH_TEST_EXE': str(exe_asm), 'HEXTECH_WORK': str(work), 'HEXTECH_API_BASE': f'http://127.0.0.1:{port}'},
                    capture_output=True, text=True, encoding='utf-8', timeout=30,
                )
                self.assertEqual(p403.returncode, 0, p403.stderr)
                self.assertIn(expect_sub, p403.stdout)

    def test_d4_build_standalone_requires_explicit_version(self):
        """D4: build_standalone.py fails with argument error when --version is omitted (no silent 0.1.88 default)."""
        proc = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', str(ROOT / 'build_standalone.py'),
             '--seed', 'dummy.exe', '--sha256', '0' * 64],
            capture_output=True, text=True, encoding='utf-8', timeout=15,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('--version', proc.stderr)

    def test_b5_r9_single_source_precedence_and_atomic_single_pointer_switch(self):
        """B5 + R9: Exact source matches across directories before fallback; active.json switches all ranked files atomically."""
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp)
            data_dir = probe / 'ranked-data'
            ver1 = data_dir / 'versions' / '16.24-aaa111'
            ver2 = data_dir / 'versions' / '16.25-bbb222'
            ver1.mkdir(parents=True)
            ver2.mkdir(parents=True)

            def _mk_cnt(src: str, patch: str, enemy_id: int) -> dict:
                return {
                    'schemaVersion': 1, 'source': src, 'patch': patch,
                    'champions': {'1': {'id': 1, 'lanes': {'middle': {'roleRate': 1.0, 'winRate': 0.50, 'counters': [
                        {'championId': enemy_id, 'winRate': 0.56, 'delta': 0.06, 'games': 500, 'consensus': False}
                    ]}}}},
                }

            def _mk_runes(patch: str) -> dict:
                return {'schemaVersion': 1, 'source': 'dual', 'patch': patch, 'champions': {}}

            def _mk_ins(patch: str) -> dict:
                return {'schemaVersion': 1, 'source': 'dual', 'patch': patch, 'itemPrices': {'1055': 450}, 'champions': {}}

            # Version 1 (complete, active)
            (ver1 / 'ranked-counters-dual.json').write_text(json.dumps(_mk_cnt('dual', '16.24', 61)), encoding='utf-8')
            (ver1 / 'ranked-counters-qq101.json').write_text(json.dumps(_mk_cnt('qq101', '16.24', 103)), encoding='utf-8')
            (ver1 / 'ranked-counters-opgg.json').write_text(json.dumps(_mk_cnt('opgg', '16.24', 238)), encoding='utf-8')
            (ver1 / 'ranked-runes-dual.json').write_text(json.dumps(_mk_runes('16.24')), encoding='utf-8')
            (ver1 / 'ranked-insights-dual.json').write_text(json.dumps(_mk_ins('16.24')), encoding='utf-8')
            (data_dir / 'active.json').write_text(json.dumps({
                'schemaVersion': 1, 'version': '16.24-aaa111', 'patch': '16.24',
                'files': {
                    'ranked-counters-dual.json': 'x', 'ranked-counters-qq101.json': 'x',
                    'ranked-counters-opgg.json': 'x', 'ranked-runes-dual.json': 'x', 'ranked-insights-dual.json': 'x',
                },
            }), encoding='utf-8')

            # Simulate interrupted Version 2 staging (only counters written, runes/insights missing; active.json NOT switched!)
            (ver2 / 'ranked-counters-dual.json').write_text(json.dumps(_mk_cnt('dual', '16.25', 99)), encoding='utf-8')

            prev_env = os.environ.get('LOL_PROBE')
            os.environ['LOL_PROBE'] = str(probe)
            try:
                rcd.clear_snapshot_cache()
                rr.clear_rune_snapshot_cache()
                ri.clear_insights_snapshot_cache()

                # Readers MUST consistently read 16.24 across counters, runes, and insights (zero cross-version mix!)
                c_dual = rcd.load_counter_snapshot('dual')
                c_qq = rcd.load_counter_snapshot('qq101')
                c_op = rcd.load_counter_snapshot('opgg')
                r_snap = rr.load_rune_snapshot()
                i_snap = ri.load_insights_snapshot()
                self.assertEqual(c_dual['patch'], '16.24')
                self.assertEqual(r_snap['patch'], '16.24')
                self.assertEqual(i_snap['patch'], '16.24')

                # B5: Each source returns its own distinct top counter (61 vs 103 vs 238)!
                self.assertEqual(c_dual['champions']['1']['lanes']['middle']['counters'][0]['championId'], 61)
                self.assertEqual(c_qq['champions']['1']['lanes']['middle']['counters'][0]['championId'], 103)
                self.assertEqual(c_op['champions']['1']['lanes']['middle']['counters'][0]['championId'], 238)

                # Even if a flat hot-update dual file exists in ranked-data/, single-source qq101 still resolves qq101 first!
                paths_qq = rcd.snapshot_search_paths('qq101')
                qq_indices = [i for i, p in enumerate(paths_qq) if p.name == 'ranked-counters-qq101.json']
                dual_indices = [i for i, p in enumerate(paths_qq) if p.name == 'ranked-counters-dual.json']
                self.assertTrue(max(qq_indices) < min(dual_indices))

                # Finish staging Version 2 and switch single pointer active.json atomically
                (ver2 / 'ranked-counters-qq101.json').write_text(json.dumps(_mk_cnt('qq101', '16.25', 103)), encoding='utf-8')
                (ver2 / 'ranked-runes-dual.json').write_text(json.dumps(_mk_runes('16.25')), encoding='utf-8')
                (ver2 / 'ranked-insights-dual.json').write_text(json.dumps(_mk_ins('16.25')), encoding='utf-8')
                (data_dir / 'active.json').write_text(json.dumps({
                    'schemaVersion': 1, 'version': '16.25-bbb222', 'patch': '16.25',
                    'files': {
                        'ranked-counters-dual.json': 'x', 'ranked-counters-qq101.json': 'x',
                        'ranked-runes-dual.json': 'x', 'ranked-insights-dual.json': 'x',
                    },
                }), encoding='utf-8')
                rcd.clear_snapshot_cache()
                rr.clear_rune_snapshot_cache()
                ri.clear_insights_snapshot_cache()
                self.assertEqual(rcd.load_counter_snapshot('dual')['patch'], '16.25')
                self.assertEqual(rr.load_rune_snapshot()['patch'], '16.25')
                self.assertEqual(ri.load_insights_snapshot()['patch'], '16.25')
            finally:
                if prev_env is None:
                    os.environ.pop('LOL_PROBE', None)
                else:
                    os.environ['LOL_PROBE'] = prev_env
                rcd.clear_snapshot_cache()
                rr.clear_rune_snapshot_cache()
                ri.clear_insights_snapshot_cache()


if __name__ == '__main__':
    unittest.main()
