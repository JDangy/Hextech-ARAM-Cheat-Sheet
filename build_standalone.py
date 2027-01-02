"""Offline Windows x64 build. Supply a trusted release for runtimes and artwork."""
import argparse
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import uuid
import zipfile

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from tools.bundle_unpack import Resource

ROOT = Path(__file__).resolve().parent
DESKTOP = ROOT / 'desktop'
BUILD = Path(os.environ['HEXTECH_BUILD_DIR']) if os.environ.get('HEXTECH_BUILD_DIR') else (ROOT / 'build')
MARKER = b'RuneBundle-Zstd-v1'
SEED_086 = '41322a54674a8db9cfb8e5bdee212fe8d104f03a66e0f73168b31d0281c74c97'
RESOURCE_UPDATE = 'mvp/vision/resource_update.py'
UPSTREAM_PORT_ADDITIONS = frozenset({
    'mvp/vision/event_journal.py',
    'mvp/vision/live_feed.py',
    'mvp/vision/route_badge.py',
    'mvp/vision/route_hit_glow.py',
})
RANKED_ADDITIONS = frozenset({
    'mvp/vision/ranked_ui_style.py',
    'mvp/vision/ranked_counter_data.py',
    'mvp/vision/ranked_counter.py',
    'mvp/vision/ranked_stats.py',
    'mvp/vision/ranked_sgp.py',
    'mvp/vision/ranked_jungler_scout.py',
    'mvp/vision/ranked_stats_views.py',
    'mvp/vision/ranked_bp_overlay.py',
    'mvp/vision/ranked_runes.py',
    'mvp/vision/ranked_rune_overlay.py',
    'mvp/vision/ranked_pick_overlay.py',
    'mvp/vision/ranked_insights.py',
    'mvp/vision/ranked_comp_overlay.py',
    'mvp/vision/ranked_matchup_overlay.py',
    'mvp/vision/ranked_ledger.py',
    'mvp/vision/ranked_ban_overlay.py',
    'mvp/vision/ranked_preview.py',
    'mvp/vision/ranked_data_updater.py',
    'mvp/vision/ranked_spell_stopwatch.py',
    'mvp/data/ranked-counters-dual.json',
    'mvp/data/ranked-counters-qq101.json',
    'mvp/data/ranked-counters-opgg.json',
    'mvp/data/ranked-runes-dual.json',
    'mvp/data/ranked-insights-dual.json',
})
RANKED_PERK_ICON_PATTERN = re.compile(r'^mvp/assets/perks/[0-9]+\.png$')
RANKED_SPELL_ICON_PATTERN = re.compile(r'^mvp/assets/spells/[0-9]+\.png$')
PNG_MAGIC = b'\x89PNG\r\n\x1a\n'


def is_ranked_addition(name):
    return (
        name in RANKED_ADDITIONS
        or bool(RANKED_PERK_ICON_PATTERN.fullmatch(name))
        or bool(RANKED_SPELL_ICON_PATTERN.fullmatch(name))
    )
CS = ('RuneDesktop', 'RuneSkin', 'RunePreferences', 'RuneLibraryData',
      'RuneLibrary', 'RuneEditor', 'LeagueTrayRenderer', 'TrayPopupPlacement',
      'StandaloneBundle', 'LeagueAutoStart', 'LeagueClientBinding', 'LeagueLinkSetup',
      'StartupNotification', 'RunePicker', 'AssistantUpdate', 'RuneStar')


def sha(path):
    with path.open('rb') as src:
        return hashlib.file_digest(src, 'sha256').hexdigest()


def sources():
    mapping = {'runtime/python/rune_unpack.py': ROOT / 'tools/bundle_unpack.py'}
    for folder, dest, kinds in (
        ('src', 'mvp/vision', ('.py', '.manifest', '.ps1')),
        ('src/recommendation', 'mvp', ('.js', '.json')),
        ('src/recommendation/data', 'mvp/data', ('.js',)),
        ('mvp-src/data', 'mvp/data', ('.json',)),
        ('mvp-src/assets/perks', 'mvp/assets/perks', ('.png',)),
        ('mvp-src/assets/spells', 'mvp/assets/spells', ('.png',)),
    ):
        root_dir = ROOT / folder
        if not root_dir.is_dir():
            continue
        for p in root_dir.iterdir():
            if p.is_file() and p.suffix in kinds:
                mapping[dest + '/' + p.name] = p
    return mapping


def check_paths(archive, replacements, seed_sha256):
    names = archive.namelist()
    if len(set(x.casefold() for x in names)) != len(names):
        raise ValueError('Duplicate files in the release archive')
    manifest = json.loads(archive.read('manifest.json'))
    records = {entry['path']: entry for entry in manifest['files']}
    if (len(records) != len(manifest['files']) or set(names) != set(records) | {'manifest.json'}
            or 'manifest.json' in records):
        raise ValueError('Release archive differs from its file manifest')
    for name in records:
        if any(x in ('', '.', '..') for x in name.split('/')) or '\\' in name or ':' in name:
            raise ValueError('Invalid file path in release')
        if name.startswith('mvp/') and not name.startswith('mvp/vendor/'):
            if name.endswith(('.py', '.ps1', '.js', '.manifest')) and name not in replacements:
                raise ValueError('Missing source for ' + name)
    missing = set(replacements) - set(records)
    allowed_exact = set(RANKED_ADDITIONS) | set(UPSTREAM_PORT_ADDITIONS)
    # 0.1.87 adds one Python module to the otherwise compatible 0.1.86 payload.
    if seed_sha256 == SEED_086:
        allowed_exact.add(RESOURCE_UPDATE)
    disallowed = {name for name in missing if name not in allowed_exact and not is_ranked_addition(name)}
    if disallowed:
        raise ValueError('Use the matching release for these sources: ' + ', '.join(sorted(disallowed)))
    return manifest, missing


def rebuild_payload(image, work, seed_sha256):
    # Only use the embedded archive. Never execute the input EXE.
    end = image.rfind(MARKER)
    if end < 22 or image[end - 22:end - 18] != b'PK\x05\x06':
        raise ValueError('No supported runtime archive found')
    directory_size, offset, comment = struct.unpack_from('<IIH', image, end - 10)
    start = end - 22 - directory_size - offset
    if start < 0 or comment != len(MARKER) or image[start:start + 4] != b'PK\x03\x04':
        raise ValueError('Invalid resource archive')
    files = sources()
    payload = work / 'payload.zip'
    with memoryview(image)[start:end + len(MARKER)] as blob, \
            zipfile.ZipFile(Resource(blob)) as src, zipfile.ZipFile(payload, 'x') as dst:
        manifest, additions = check_paths(src, files, seed_sha256)
        dst.comment = MARKER
        for entry in manifest['files']:
            name = entry['path']
            data = src.read(name)
            if len(data) != entry['bytes'] or hashlib.sha256(data).hexdigest() != entry['sha256']:
                raise ValueError('Invalid release file ' + name)
            if name in files:
                data = files[name].read_bytes()
                if name.endswith('.py'):
                    compile(data, name, 'exec')
                elif name.endswith('.json'):
                    json.loads(data)
                elif name.endswith('.png') and not data.startswith(PNG_MAGIC):
                    raise ValueError('Invalid PNG asset ' + name)
                entry.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
            if name == 'resources/logo.ico':
                (work / 'logo.ico').write_bytes(data)
            bootstrap = name.startswith('runtime/python/') and not name.startswith('runtime/python/Lib/')
            mode = zipfile.ZIP_DEFLATED if bootstrap else zipfile.ZIP_ZSTANDARD
            dst.writestr(name, data, mode, compresslevel=9 if bootstrap else 8)
        for name in sorted(additions):
            data = files[name].read_bytes()
            if name.endswith('.py'):
                compile(data, name, 'exec')
            elif name.endswith('.json'):
                json.loads(data)
            elif name.endswith('.png') and not data.startswith(PNG_MAGIC):
                raise ValueError('Invalid PNG asset ' + name)
            manifest['files'].append({'path': name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
            dst.writestr(name, data, zipfile.ZIP_ZSTANDARD, compresslevel=8)
        dst.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2),
                     zipfile.ZIP_ZSTANDARD, compresslevel=8)
    print(f'Packaged {len(files)} source files with {len(manifest["files"])} total resources.')
    (work / 'payload.id').write_text(sha(payload), encoding='ascii')


LEAGUE_LINK_FORBIDDEN_STRINGS = (
    'LOLHextechAssistant',  # BINARY_AUDIT_DENYLIST
    'HextechRuneAssistant',  # BINARY_AUDIT_DENYLIST
    '海克斯符文助手',  # BINARY_AUDIT_DENYLIST
    '海克斯助手游戏联动',  # BINARY_AUDIT_DENYLIST
    '海斗小抄',  # BINARY_AUDIT_DENYLIST
)
LEAGUE_LINK_REQUIRED_STRINGS = (
    r'Local\HextechAssistantJD.LeagueLink.v2',
    r'Local\HextechAssistantJD.LeagueLink.Stop.v2',
    r'Local\HextechAssistantJD.Desktop.v1',
    r'Software\HextechAssistantJD\LeagueIntegration',
    '海克斯助手.exe',
)


def _audit_league_link_binary(helper_path):
    blob = Path(helper_path).read_bytes()
    for text in LEAGUE_LINK_FORBIDDEN_STRINGS:
        for enc in ('utf-8', 'utf-16-le', 'utf-16-be'):
            if text.encode(enc) in blob:
                raise ValueError(f'LeagueLink binary contains forbidden legacy string {text!r} ({enc})')
    for text in LEAGUE_LINK_REQUIRED_STRINGS:
        if text.encode('utf-16-le') not in blob:
            raise ValueError(f'LeagueLink binary missing required UTF-16LE string {text!r}')


def compile_desktop(work, version):
    zig = os.environ.get('LOL_ZIG') or shutil.which('zig')
    compiler = [zig] if zig else [sys.executable, '-m', 'ziglang']
    helper = work / 'LeagueLink.exe'
    subprocess.run(compiler + ['cc', '-target', 'x86_64-windows-gnu', '-x', 'c++', '-std=c++17',
        '-fno-exceptions', '-fno-rtti', '-Os', '-s', '-municode', '-Wl,/subsystem:windows',
        str(DESKTOP / 'LeagueLink.cpp'), '-o', str(helper), '-ladvapi32', '-lkernel32'], check=True)
    if not 0 < helper.stat().st_size < 1024**2:
        raise ValueError('Unexpected size for LeagueLink.exe')
    _audit_league_link_binary(helper)
    system = Path(os.environ['SystemRoot'])
    framework = system / 'Microsoft.NET/Framework64/v4.0.30319'
    metadata = system / 'System32/WinMetadata'
    references = ['System.Web.Extensions.dll', 'System.Windows.Forms.dll', 'System.Drawing.dll',
                  'System.Runtime.Serialization.dll', 'System.Xaml.dll', 'System.IO.Compression.dll',
                  'System.Security.dll']
    references.extend(str(framework / 'WPF' / (x + '.dll')) for x in
                      ('WindowsBase', 'PresentationCore', 'PresentationFramework', 'WindowsFormsIntegration'))
    references.append(str(framework / 'System.Runtime.dll'))
    references.extend(str(metadata / ('Windows.' + x + '.winmd')) for x in ('UI', 'Data', 'Foundation'))
    version_cs = work / 'ReleaseVersion.cs'
    version_cs.write_text(
        '[assembly: System.Reflection.AssemblyTitle("海克斯助手")]\n'
        '[assembly: System.Reflection.AssemblyProduct("海克斯助手")]\n'
        '[assembly: System.Reflection.AssemblyDescription("Hextech Assistant")]\n'
        '[assembly: System.Reflection.AssemblyCompany("B 站 @百香里_")]\n'
        f'[assembly: System.Reflection.AssemblyInformationalVersion("{version}")]\n'
        f'[assembly: System.Reflection.AssemblyFileVersion("{version}.0")]\n',
        encoding='utf-8-sig')
    target = work / f'HextechAssistant-{version}.exe'
    command = [str(framework / 'csc.exe'), '/nologo', '/nowarn:0649', '/target:winexe',
               '/platform:x64', '/codepage:65001', '/optimize+',
               '/win32manifest:' + str(DESKTOP / 'DesktopApp.manifest'),
               '/win32icon:' + str(work / 'logo.ico'), '/out:' + str(target)]
    for file, alias in ((work / 'payload.zip', 'Rune.payload.zip'), (work / 'payload.id', 'Rune.payload.id'),
                        (helper, 'Rune.league.link'), (DESKTOP / 'RuneSkin.xaml', 'Rune.skin.xaml'),
                        (DESKTOP / 'RuneTray.xaml', 'Rune.tray.xaml')):
        command.append(f'/resource:{file},{alias}')
    command.extend('/reference:' + x for x in references)
    command.extend(str(DESKTOP / (name + '.cs')) for name in CS)
    subprocess.run(command + [str(version_cs)], check=True)
    return target


def verify(work, target):
    # Exercise the loader twice, without starting the assistant or installing the helper.
    pwsh = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    # Use a short temporary parent when the checkout path is deep so Windows MAX_PATH
    # does not truncate nested Python site-packages paths during cold unpack checks.
    short_tmp = None
    if len(str(work)) > 72:
        short_tmp = Path(tempfile.mkdtemp(prefix='hx-'))
        parent = short_tmp / 'c'
    else:
        parent = work / 'cache'
    try:
        raw = subprocess.check_output([str(pwsh), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File',
                                       str(ROOT / 'tests/verify_bundle.ps1'), '-Exe', str(target),
                                       '-Parent', str(parent)], timeout=180)
        digest = (work / 'payload.id').read_text(encoding='ascii')
        cache = parent / ('r6-' + digest[:20])
        if json.loads(raw)['directory'] != cache.name or (cache / '.complete').read_text('utf8') != digest:
            raise ValueError('Unexpected extracted runtime')
        for name, src in sources().items():
            if sha(cache / name) != sha(src):
                raise ValueError('Unpacked source does not match ' + name)
        ver_out = subprocess.check_output(
            [str(pwsh), '-NoProfile', '-NonInteractive', '-Command',
             f'[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; '
             f'$v=(Get-Item -LiteralPath "{target}").VersionInfo; '
             f'[Console]::Out.Write(($v.ProductName + "|" + $v.ProductVersion + "|" + $v.FileVersion))'],
            timeout=30,
        ).decode('utf-8', errors='replace').strip()
        expected_ver = target.stem.split('-', 1)[-1]
        parts = ver_out.split('|')
        if len(parts) != 3 or parts[0] != '海克斯助手' or parts[1] != expected_ver or parts[2] != f'{expected_ver}.0':
            raise ValueError(f'Built EXE metadata mismatch: got {ver_out!r}, expected 海克斯助手|{expected_ver}|{expected_ver}.0')
        manifest_path = cache / 'manifest.json'
        if not manifest_path.is_file():
            raise ValueError('Extracted runtime missing manifest.json')
        manifest_doc = json.loads(manifest_path.read_text(encoding='utf-8'))
        manifest_files = {entry['path']: entry for entry in manifest_doc.get('files', [])}
        for name in sources():
            if name not in manifest_files:
                raise ValueError('Manifest missing source entry ' + name)
        print('Extracted source and EXE metadata checks passed.', flush=True)
        env = {k:v for k, v in os.environ.items() if not k.upper().startswith(('LOL_', 'PYTHON', 'NODE_'))}
        env.update(LOL_PROBE=str(parent / 'profile'), LOL_ASSET_ROOT=str(cache / 'dist/assets'),
                   LOL_STATISTICS_FEED=str(parent / 'offline'),
                   LOL_NODE=str(cache / 'runtime/node/node.exe'),
                   LOL_BUTTON_TEMPLATE=str(cache / 'resources/海克斯强化按钮.png'),
                   TEMP=str(parent), TMP=str(parent))
        subprocess.run([str(cache / 'runtime/python/python.exe'), '-B', '-X', 'utf8',
                        str(ROOT / 'tests/run.py'), str(cache)], cwd=cache, env=env, check=True, timeout=240)
    finally:
        if short_tmp is not None:
            shutil.rmtree(short_tmp, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed', required=True, type=Path, help='Trusted release EXE from this tag or v0.1.87')
    parser.add_argument('--sha256', required=True, help='Expected SHA-256 from this release')
    parser.add_argument('--version', required=True, help='Explicit release version, e.g. 0.1.122 (no silent default)')
    parser.add_argument('--check', action='store_true', help='Check unpacking and run offline tests')
    opts = parser.parse_args()
    if sys.platform != 'win32' or sys.version_info[:2] != (3, 14):
        parser.error('Use 64-bit Python 3.14 on Windows.')
    if not re.fullmatch(r'[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}', opts.version):
        parser.error('Version must be numeric, e.g. 0.1.88')
    if not re.fullmatch(r'[0-9a-fA-F]{64}', opts.sha256):
        parser.error('Expected SHA-256 is not valid')
    BUILD.mkdir(exist_ok=True)
    output = BUILD / f'HextechAssistant-{opts.version}.exe'
    if output.resolve() == opts.seed.resolve():
        parser.error('Keep the input EXE outside the output path')
    work = BUILD / ('tmp-' + uuid.uuid4().hex)
    work.mkdir()
    try:
        with opts.seed.open('rb') as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as image:
            seed_sha256 = hashlib.sha256(image).hexdigest()
            if seed_sha256 != opts.sha256.lower():
                parser.error('Input EXE checksum mismatch')
            rebuild_payload(image, work, seed_sha256)
        target = compile_desktop(work, opts.version)
        if opts.check:
            verify(work, target)
        os.replace(target, output)
        print(f'{sha(output)}  {output}')
    finally:
        if work.resolve().parent == BUILD.resolve() and work.name.startswith('tmp-'):
            shutil.rmtree(work)


if __name__ == '__main__':
    main()
