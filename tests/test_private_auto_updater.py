"""Unit and loopback integration tests for the Scheme A private GitHub Release auto-updater.

Compiles desktop/*.cs with .NET 4.8 csc.exe /warnaserror+ and exercises AssistantUpdate
against a real local loopback HTTP server:
- Release JSON parsing (vX.Y.Z, draft ignored, uploaded .exe + SHA256SUMS.txt required)
- Two-step 302 redirect download with strict assertion that Authorization is NEVER sent to redirect target
- HTTP 206 Range resume concatenation
- Mandatory SHA256 + PE MZ verification, atomic rename on pass, immediate .part deletion on tamper/missing hash
- Windows DPAPI Protect/Unprotect config persistence (no plaintext token on disk)
- In-match interruption guard & old update cleanup
- Static assertions that build_standalone.py and desktop/ no longer query or link to upstream yuejianli-z releases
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
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))

import build_standalone


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _compile_desktop_assembly(work: Path, version: str = '0.1.116') -> Path:
    system = Path(os.environ['SystemRoot'])
    framework = system / 'Microsoft.NET/Framework64/v4.0.30319'
    metadata = system / 'System32/WinMetadata'
    desktop_dir = ROOT / 'desktop'

    dummy = work / 'dummy.bin'
    dummy.write_bytes(b'123')
    ver_cs = work / 'ReleaseVersion.cs'
    ver_cs.write_text(
        f'[assembly: System.Reflection.AssemblyInformationalVersion("{version}")]\n'
        f'[assembly: System.Reflection.AssemblyFileVersion("{version}.0")]\n',
        encoding='utf-8-sig',
    )
    target = work / 'test-private-updater.exe'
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
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', timeout=60)
    if proc.returncode != 0:
        raise AssertionError(f'csc.exe /warnaserror+ failed:\n{proc.stdout}\n{proc.stderr}')
    return target


class StaticUpstreamBlockTests(unittest.TestCase):
    def test_no_upstream_software_version_check_or_release_links_in_build_and_desktop(self):
        build_src = (ROOT / 'build_standalone.py').read_text(encoding='utf-8')
        self.assertNotIn('yuejianli-z', build_src)
        self.assertNotIn('assistant-latest.json', build_src)
        self.assertNotIn('APP_VERSION_URL', build_src)
        self.assertNotIn('Rune.assistant.update', build_src)
        self.assertIn('System.Security.dll', build_src)

        skin_src = (ROOT / 'desktop' / 'RuneSkin.cs').read_text(encoding='utf-8')
        self.assertIn('ProjectUrl = "https://github.com/JDangy/Hextech-ARAM-Cheat-Sheet"', skin_src)

        desktop_dir = ROOT / 'desktop'
        for path in desktop_dir.iterdir():
            if path.is_file() and path.suffix.lower() in ('.cs', '.xaml', '.cpp', '.manifest'):
                text = path.read_text(encoding='utf-8')
                self.assertNotIn('yuejianli-z', text, f'Upstream URL leaked in {path.name}')
                self.assertNotIn('assistant-latest.json', text, f'Legacy version JSON leaked in {path.name}')
                self.assertNotIn('Rune.assistant.update', text, f'Legacy embedded resource leaked in {path.name}')
                if path.name != 'AssistantUpdate.cs':
                    self.assertNotIn('/releases/latest', text.lower(), f'External browser release link leaked in {path.name}')


class PrivateAutoUpdaterIntegrationTests(unittest.TestCase):
    def test_end_to_end_private_updater_dpapi_redirect_resume_sha256_and_match_guard(self):
        token_secret = 'github_pat_SUPER_SECRET_TEST_TOKEN_987654321'
        exe_payload = b'MZ' + os.urandom(64 * 1024 + 321)
        exe_sha256 = hashlib.sha256(exe_payload).hexdigest()
        exe_name = 'HextechAssistant-0.1.117.exe'
        good_sums = f'{exe_sha256}  {exe_name}\n'.encode('utf-8')
        bad_sums = f'{"0" * 64}  {exe_name}\n'.encode('utf-8')
        missing_sums = f'{exe_sha256}  OtherInstaller-0.1.117.exe\n'.encode('utf-8')

        state = {
            'mode': 'good',  # good | draft | incomplete | bad_sha | missing_sha | err401 | err404 | err429
            'api_requests': [],
            'blob_requests': [],
            'blob_auth_seen': False,
            'range_headers': [],
        }
        lock = threading.Lock()

        class Handler(http.server.BaseHTTPRequestHandler):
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
                auth = self.headers.get('Authorization')
                accept = self.headers.get('Accept', '')
                rng = self.headers.get('Range')
                host = f'http://127.0.0.1:{self.server.server_address[1]}'

                if self.path.startswith('/repos/'):
                    with lock:
                        state['api_requests'].append({
                            'path': self.path,
                            'auth': auth,
                            'accept': accept,
                            'api_ver': self.headers.get('X-GitHub-Api-Version'),
                            'ua': self.headers.get('User-Agent'),
                        })
                        mode = state['mode']

                    if mode == 'err401':
                        self._send(401, b'{"message":"Bad credentials"}')
                        return
                    if mode == 'err404':
                        self._send(404, b'{"message":"Not Found"}')
                        return
                    if mode == 'err429':
                        self._send(429, b'{"message":"rate limit"}')
                        return

                    if auth != f'Bearer {token_secret}':
                        self._send(401, b'{"message":"Unauthorized"}')
                        return

                    if self.path == '/repos/JDangy/hextech-assistant-releases/releases/latest':
                        if mode == 'draft':
                            doc = {'tag_name': 'v0.1.117', 'draft': True, 'prerelease': False, 'assets': []}
                        elif mode == 'incomplete':
                            doc = {
                                'tag_name': 'v0.1.117', 'draft': False, 'prerelease': False,
                                'assets': [
                                    {'id': 1, 'name': exe_name, 'url': f'{host}/repos/JDangy/hextech-assistant-releases/releases/assets/1',
                                     'size': len(exe_payload), 'state': 'starter'},
                                    {'id': 2, 'name': 'SHA256SUMS.txt', 'url': f'{host}/repos/JDangy/hextech-assistant-releases/releases/assets/2',
                                     'size': len(good_sums), 'state': 'uploaded'},
                                ],
                            }
                        else:
                            sums_bytes = bad_sums if mode == 'bad_sha' else missing_sums if mode == 'missing_sha' else good_sums
                            doc = {
                                'tag_name': 'v0.1.117', 'draft': False, 'prerelease': False,
                                'assets': [
                                    {'id': 1, 'name': exe_name, 'url': f'{host}/repos/JDangy/hextech-assistant-releases/releases/assets/1',
                                     'size': len(exe_payload), 'state': 'uploaded'},
                                    {'id': 2, 'name': 'SHA256SUMS.txt', 'url': f'{host}/repos/JDangy/hextech-assistant-releases/releases/assets/2',
                                     'size': len(sums_bytes), 'state': 'uploaded'},
                                ],
                            }
                        self._send(200, json.dumps(doc).encode('utf-8'), {'Content-Type': 'application/json'})
                        return

                    if self.path == '/repos/JDangy/hextech-assistant-releases/releases/assets/1':
                        if accept != 'application/octet-stream':
                            self._send(406, b'bad accept')
                            return
                        self._send(302, b'', {'Location': f'{host}/signed-blob/exe?sig=abc123'})
                        return

                    if self.path == '/repos/JDangy/hextech-assistant-releases/releases/assets/2':
                        if accept != 'application/octet-stream':
                            self._send(406, b'bad accept')
                            return
                        self._send(302, b'', {'Location': f'{host}/signed-blob/sums?sig=xyz789'})
                        return

                    self._send(404, b'not found')
                    return

                if self.path.startswith('/signed-blob/'):
                    with lock:
                        state['blob_requests'].append({
                            'path': self.path,
                            'auth': auth,
                            'range': rng,
                        })
                        if auth is not None:
                            state['blob_auth_seen'] = True
                        if rng:
                            state['range_headers'].append(rng)
                        mode = state['mode']

                    # Strictly enforce zero Authorization header on signed redirect target!
                    if auth is not None:
                        self._send(400, b'Authorization leaked to redirect target!')
                        return

                    if self.path.startswith('/signed-blob/sums'):
                        body = bad_sums if mode == 'bad_sha' else missing_sums if mode == 'missing_sha' else good_sums
                        self._send(200, body, {'Content-Type': 'text/plain'})
                        return

                    if self.path.startswith('/signed-blob/exe'):
                        total = len(exe_payload)
                        if rng:
                            m = re.fullmatch(r'bytes=(\d+)-', rng.strip())
                            if not m:
                                self._send(416, b'')
                                return
                            offset = int(m.group(1))
                            if offset >= total:
                                self._send(416, b'')
                                return
                            chunk = exe_payload[offset:]
                            self._send(206, chunk, {
                                'Content-Type': 'application/octet-stream',
                                'Content-Range': f'bytes {offset}-{total - 1}/{total}',
                            })
                            return
                        self._send(200, exe_payload, {'Content-Type': 'application/octet-stream'})
                        return

                self._send(404, b'unknown')

        server = _ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        with tempfile.TemporaryDirectory(prefix='hx-priv-upd-') as tmp:
            work = Path(tmp)
            exe_asm = _compile_desktop_assembly(work, version='0.1.116')
            pwsh = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'

            # Write test binary prefix for Range resume test
            prefix_len = 20000
            prefix_file = work / 'prefix.bin'
            prefix_file.write_bytes(exe_payload[:prefix_len])

            def run_ps(script: str) -> str:
                proc = subprocess.run(
                    [str(pwsh), '-NoProfile', '-NonInteractive', '-Command', script],
                    env={
                        **os.environ,
                        'HEXTECH_TEST_EXE': str(exe_asm),
                        'HEXTECH_TEST_WORK': str(work),
                        'HEXTECH_API_BASE': f'http://127.0.0.1:{port}',
                        'HEXTECH_TEST_TOKEN': token_secret,
                        'HEXTECH_EXPECTED_SHA': exe_sha256,
                        'HEXTECH_PREFIX_FILE': str(prefix_file),
                    },
                    capture_output=True, text=True, encoding='utf-8', timeout=60,
                )
                self.assertEqual(proc.returncode, 0, f'PowerShell test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}')
                return proc.stdout

            # 1) DPAPI roundtrip + missing token silent skip vs manual prompt + good check + 206 resume + atomic move
            out1 = run_ps(r"""
$ErrorActionPreference = 'Stop'
$asm = [System.Reflection.Assembly]::LoadFrom($env:HEXTECH_TEST_EXE)
$upd = $asm.GetType('AssistantUpdate', $true)
$flags = [System.Reflection.BindingFlags]'Static,NonPublic'
$instFlags = [System.Reflection.BindingFlags]'Instance,NonPublic,Public'
function F($o, $n) { $o.GetType().GetField($n, $instFlags).GetValue($o) }

$cfgPath = [string](Join-Path $env:HEXTECH_TEST_WORK 'updater-config.json')
$updDir = [string](Join-Path $env:HEXTECH_TEST_WORK 'updates')
$apiBase = [string]$env:HEXTECH_API_BASE
$tok = [string]$env:HEXTECH_TEST_TOKEN

# Verify default repo switched to public repo and autoCheckOnStartup=false skips check
$defaultRepo = $upd.GetField('DefaultRepo', $flags).GetValue($null)
if ($defaultRepo -ne 'JDangy/Hextech-ARAM-Cheat-Sheet') { throw "Unexpected DefaultRepo: $defaultRepo" }
$saveCfg = $upd.GetMethod('SaveConfig', $flags)
$loadCfg = $upd.GetMethod('LoadConfig', $flags)
$inspect = $upd.GetMethod('Inspect', $flags)

$saveCfg.Invoke($null, [object[]]@('JDangy/hextech-assistant-releases', '', $false, $false, $cfgPath)) | Out-Null
$rAutoOff = $inspect.Invoke($null, [object[]]@('0.1.116', $false, $cfgPath, $apiBase, $true, $null))
if (-not (F $rAutoOff 'SkippedNoToken')) { throw 'Expected SkippedNoToken when autoCheckOnStartup=false' }

# Blank token against private API returns HTTP 401 friendly error (no missing-token block on Inspect)
$saveCfg.Invoke($null, [object[]]@('JDangy/hextech-assistant-releases', '', $false, $true, $cfgPath)) | Out-Null
$rNoTok = $inspect.Invoke($null, [object[]]@('0.1.116', $true, $cfgPath, $apiBase, $true, $null))
if (-not (F $rNoTok 'IsError')) { throw 'Expected IsError on unauthorized private API without token' }
if ((F $rNoTok 'Message') -notlike '*口令*') { throw "Unexpected unauthorized message: $(F $rNoTok 'Message')" }

# DPAPI SaveConfig / LoadConfig roundtrip; disk file must NEVER contain plaintext token
$saveCfg.Invoke($null, [object[]]@('JDangy/hextech-assistant-releases', $tok, $true, $true, $cfgPath)) | Out-Null
$diskText = [System.IO.File]::ReadAllText($cfgPath, [System.Text.Encoding]::UTF8)
if ($diskText.Contains($tok)) { throw 'Plaintext token leaked to updater-config.json!' }
$loaded = $loadCfg.Invoke($null, [object[]]@($cfgPath))
$decrypted = $loaded.GetType().GetMethod('ReadToken', $instFlags).Invoke($loaded, @())
if ($decrypted -ne $tok) { throw 'DPAPI token roundtrip mismatch!' }

# Invalid repo rejected
$badRepoRejected = $false
try { $saveCfg.Invoke($null, [object[]]@('../evil/repo', $tok, $true, $true, $cfgPath)) | Out-Null } catch { $badRepoRejected = $true }
if (-not $badRepoRejected) { throw 'Invalid repo must be rejected' }

# Online inspect -> discovers 0.1.117
$res = $inspect.Invoke($null, [object[]]@('0.1.116', $true, $cfgPath, $apiBase, $true, $null))
$avail = F $res 'Available'
if ($null -eq $avail -or $avail.ToString() -ne '0.1.117') { throw "Expected 0.1.117, got $(F $res 'Message')" }

# Pre-seed .part with first 20000 bytes to test 206 Range resume + SHA256 + atomic move
New-Item -ItemType Directory -Force -Path $updDir | Out-Null
$partPath = [string](Join-Path $updDir 'HextechAssistant-0.1.117.exe.part')
[System.IO.File]::Copy($env:HEXTECH_PREFIX_FILE, $partPath, $true)

$dlMethod = $upd.GetMethod('DownloadAndVerify', $flags)
$dl = $dlMethod.Invoke($null, [object[]]@((F $res 'Release'), $tok, $updDir, $null, [System.Threading.CancellationToken]::None, $true, 20))
if (-not (F $dl 'Succeeded')) { throw "DownloadAndVerify failed: $(F $dl 'Message')" }
if ((F $dl 'Sha256') -ne $env:HEXTECH_EXPECTED_SHA) { throw "SHA256 mismatch: $(F $dl 'Sha256')" }
if (Test-Path $partPath) { throw '.part file should be atomically moved' }
$finalExe = [string](Join-Path $updDir 'HextechAssistant-0.1.117.exe')
if (-not (Test-Path $finalExe)) { throw 'Final verified EXE missing' }

# CleanupOldUpdates removes <= current and preserves newer + unrelated files
[System.IO.File]::WriteAllBytes((Join-Path $updDir 'HextechAssistant-0.1.115.exe'), @(1,2,3))
[System.IO.File]::WriteAllBytes((Join-Path $updDir 'HextechAssistant-0.1.116.exe.part'), @(1,2,3))
[System.IO.File]::WriteAllText((Join-Path $updDir 'keep.txt'), 'keep')
$cleanup = $upd.GetMethod('CleanupOldUpdates', $flags)
$removed = $cleanup.Invoke($null, [object[]]@('0.1.116', $updDir))
if ($removed -ne 2) { throw "Expected 2 old updates removed, got $removed" }
if (Test-Path (Join-Path $updDir 'HextechAssistant-0.1.115.exe')) { throw '0.1.115 should be removed' }
if (Test-Path (Join-Path $updDir 'HextechAssistant-0.1.116.exe.part')) { throw '0.1.116.part should be removed' }
if (-not (Test-Path $finalExe)) { throw '0.1.117 newer installer must be preserved' }
if (-not (Test-Path (Join-Path $updDir 'keep.txt'))) { throw 'Unrelated file must be preserved' }

# In-match guard tests
$isMatch = $upd.GetMethod('IsMatchActive', $flags)
$statesFile = [string](Join-Path $env:HEXTECH_TEST_WORK 'states.jsonl')
$nowUnix = [double]([DateTime]::UtcNow - [DateTime]'1970-01-01').TotalSeconds
if (-not $isMatch.Invoke($null, [object[]]@($true, $statesFile, $nowUnix, [double]0))) { throw 'gamePresent=true must block restart' }
foreach ($st in @('champ_select', 'loading', 'waiting', 'in_game', 'death')) {
    [System.IO.File]::WriteAllText($statesFile, "{`"state`":`"$st`",`"wall`":$($nowUnix - 2)}`n")
    if (-not $isMatch.Invoke($null, [object[]]@($false, $statesFile, $nowUnix, [double]0))) { throw "State $st must block restart" }
}
[System.IO.File]::WriteAllText($statesFile, "{`"state`":`"offline`",`"wall`":$($nowUnix - 2)}`n")
if ($isMatch.Invoke($null, [object[]]@($false, $statesFile, $nowUnix, [double]0))) { throw 'offline should allow restart' }
[System.IO.File]::WriteAllText($statesFile, "{`"state`":`"in_game`",`"wall`":$($nowUnix - 120)}`n")
if ($isMatch.Invoke($null, [object[]]@($false, $statesFile, $nowUnix, [double]0))) { throw 'stale state should allow restart' }

Write-Output 'PHASE1_OK'
""")
            self.assertIn('PHASE1_OK', out1)
            # Hard security assertions on recorded HTTP requests
            self.assertFalse(state['blob_auth_seen'], 'CRITICAL: Authorization header leaked to redirect target!')
            self.assertTrue(any(r == f'bytes={prefix_len}-' for r in state['range_headers']),
                            f'Expected Range resume header bytes={prefix_len}-, got {state["range_headers"]}')
            self.assertTrue(any(r['auth'] == f'Bearer {token_secret}' and r['api_ver'] == '2022-11-28'
                                for r in state['api_requests']))

            # 2) Tampered SHA256 & missing SHA256 entry -> immediate .part deletion and failure
            for bad_mode in ('bad_sha', 'missing_sha'):
                with lock:
                    state['mode'] = bad_mode
                out_bad = run_ps(r"""
$ErrorActionPreference = 'Stop'
$asm = [System.Reflection.Assembly]::LoadFrom($env:HEXTECH_TEST_EXE)
$upd = $asm.GetType('AssistantUpdate', $true)
$flags = [System.Reflection.BindingFlags]'Static,NonPublic'
$instFlags = [System.Reflection.BindingFlags]'Instance,NonPublic,Public'
function F($o, $n) { $o.GetType().GetField($n, $instFlags).GetValue($o) }
$cfgPath = [string](Join-Path $env:HEXTECH_TEST_WORK 'updater-config.json')
$badDir = [string](Join-Path $env:HEXTECH_TEST_WORK ('updates-bad-' + [Guid]::NewGuid().ToString('N')))
$apiBase = [string]$env:HEXTECH_API_BASE
$tok = [string]$env:HEXTECH_TEST_TOKEN
$inspect = $upd.GetMethod('Inspect', $flags)
$res = $inspect.Invoke($null, [object[]]@('0.1.116', $true, $cfgPath, $apiBase, $true, $null))
$dlMethod = $upd.GetMethod('DownloadAndVerify', $flags)
$dl = $dlMethod.Invoke($null, [object[]]@((F $res 'Release'), $tok, $badDir, $null, [System.Threading.CancellationToken]::None, $true, 10))
if (F $dl 'Succeeded') { throw 'Tampered/missing SHA256 MUST fail!' }
if (Test-Path (Join-Path $badDir 'HextechAssistant-0.1.117.exe.part')) { throw '.part file was NOT deleted on SHA256 failure!' }
if (Test-Path (Join-Path $badDir 'HextechAssistant-0.1.117.exe')) { throw 'Final EXE must NOT exist on SHA256 failure!' }
if ((F $dl 'Message').Contains($tok)) { throw 'Token leaked in error message!' }
Write-Output 'BAD_SHA_REJECTED_OK'
""")
                self.assertIn('BAD_SHA_REJECTED_OK', out_bad)
            self.assertFalse(state['blob_auth_seen'], 'Authorization header leaked during SHA failure path!')

            # 3) Draft release ignored, incomplete assets rejected, HTTP 401/404/429 friendly Chinese errors
            for mode, expect_substr in (
                ('draft', '暂无'),
                ('incomplete', '上传'),
                ('err401', '口令无效'),
                ('err404', '未找到'),
                ('err429', '请求受限'),
            ):
                with lock:
                    state['mode'] = mode
                out_edge = run_ps(r"""
$ErrorActionPreference = 'Stop'
$asm = [System.Reflection.Assembly]::LoadFrom($env:HEXTECH_TEST_EXE)
$upd = $asm.GetType('AssistantUpdate', $true)
$flags = [System.Reflection.BindingFlags]'Static,NonPublic'
$instFlags = [System.Reflection.BindingFlags]'Instance,NonPublic,Public'
function F($o, $n) { $o.GetType().GetField($n, $instFlags).GetValue($o) }
$cfgPath = [string](Join-Path $env:HEXTECH_TEST_WORK 'updater-config.json')
$apiBase = [string]$env:HEXTECH_API_BASE
$inspect = $upd.GetMethod('Inspect', $flags)
$res = $inspect.Invoke($null, [object[]]@('0.1.116', $true, $cfgPath, $apiBase, $true, $null))
if ($null -ne (F $res 'Available')) { throw "Expected null Available, got $(F $res 'Available')" }
if ((F $res 'Message').Contains($env:HEXTECH_TEST_TOKEN)) { throw 'Token leaked in failure message!' }
Write-Output ("MSG=" + (F $res 'Message'))
""")
                self.assertIn(expect_substr, out_edge, f'Mode {mode}: expected {expect_substr!r} in {out_edge!r}')


if __name__ == '__main__':
    unittest.main()
