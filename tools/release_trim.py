"""Exclude only optional components tested with the Windows x64 release.

Filtering the archive list leaves the dependency cache and past releases alone.
"""
from pathlib import Path

_SITE = Path('runtime/python/Lib/site-packages')
_AVIF = _SITE/'PIL/_avif.cp314-win_amd64.pyd'
_CASCADES = frozenset(
    _SITE/'cv2/data'/f'haarcascade_{name}.xml'
    for name in (
        'eye', 'eye_tree_eyeglasses', 'frontalcatface', 'frontalcatface_extended',
        'frontalface_alt', 'frontalface_alt2', 'frontalface_alt_tree', 'frontalface_default',
        'fullbody', 'lefteye_2splits', 'license_plate_rus_16stages', 'lowerbody',
        'profileface', 'righteye_2splits', 'russian_plate_number', 'smile', 'upperbody',
    )
)


def trim_payload(payload, files):
    """Return the shipping files and an audit summary. Fail closed on new dependencies."""
    kept, removed = [], []
    for path in files:
        name = path.relative_to(payload)
        if name == _AVIF or name in _CASCADES:
            removed.append(path)
            continue
        kept.append(path)
        if name.parts[0] == 'runtime':
            continue
        if name.suffix.lower() in {'.py', '.js', '.ps1', '.json'}:
            data = path.read_bytes().lower()
            if any(term in data for term in (b'avif', b'haarcascade', b'cascadeclassifier', b'cv2.data')):
                raise ValueError(f'Review optional runtime dependencies referenced by {name}')
        # A renamed AVIF must not slip through under a .png or .jpg suffix.
        with path.open('rb') as source:
            header = source.read(12)
        if name.suffix.lower() in {'.avif', '.avifs'} or (
                header[4:8] == b'ftyp' and header[8:12] in {b'avif', b'avis', b'mif1', b'msf1'}):
            raise ValueError(f'AVIF input requires the full image runtime: {name}')
    return kept, {
        'removedCount': len(removed),
        'removedBytes': sum(f.stat().st_size for f in removed),
        'removedFiles': sorted(f.relative_to(payload).as_posix() for f in removed),
    }
