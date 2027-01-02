"""Cold start only. Run in the clean staging directory with the bundled interpreter."""
import hashlib
import json
import mmap
from pathlib import Path
import sys
import zipfile

# The launcher and native helper can place data on either side of the archive.
# Expose only the verified resource to ZipFile, without a second copy on disk.
class Resource:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def tell(self):
        return self.pos

    def seekable(self):
        return True

    def seek(self, offset, whence=0):
        pos = (0, self.pos, len(self.data))[whence] + offset
        if pos < 0:
            raise OSError('negative offset')
        self.pos = pos
        return pos

    def read(self, size=-1):
        start = self.pos
        end = len(self.data) if size < 0 else start + size
        block = self.data[start:end].tobytes()
        self.pos += len(block)
        return block


def extract(archive, root):
    expected = {item['path']: item for item in json.loads(archive.read('manifest.json'))['files']}
    if len(archive.infolist()) != len(expected) + 1:
        raise ValueError('manifest entry count')
    created = set()
    for info in archive.infolist():
        name = info.filename
        if ':' in name or '\\' in name or any(p in ('', '.', '..') for p in name.split('/')):
            raise ValueError('invalid resource path')
        path = root / name
        item = None if name == 'manifest.json' else expected.pop(name)
        if item and item['bytes'] != info.file_size:
            raise ValueError('invalid resource size')
        digest = hashlib.sha256()
        if name.startswith('runtime/python/') and info.compress_type == zipfile.ZIP_DEFLATED and path.is_file():
            # These files are already in use by this interpreter.
            with path.open('rb') as source:
                digest = hashlib.file_digest(source, 'sha256')
        else:
            # Thousands of entries share a handful of directories in this clean staging tree.
            parent = path.parent
            if parent not in created:
                parent.mkdir(parents=True, exist_ok=True)
                created.add(parent)
            with archive.open(info) as source, path.open('xb') as dest:
                while block := source.read(512 * 1024):
                    digest.update(block)
                    dest.write(block)
        if item and digest.hexdigest() != item['sha256']:
            raise ValueError('resource checksum mismatch')
    if expected:
        raise ValueError('incomplete resource set')


def main(exe, length, digest):
    with open(exe, 'rb') as source, mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as image:
        marker = b'RuneBundle-Zstd-v1'
        end = image.rfind(marker) + len(marker)
        if not 0 < length <= end:
            raise ValueError('bundle not found')
        with memoryview(image)[end-length:end] as content:
            if hashlib.sha256(content).hexdigest() != digest:
                raise ValueError('bundle changed during startup')
            with zipfile.ZipFile(Resource(content)) as archive:
                extract(archive, Path(__file__).resolve().parents[2])


if __name__ == '__main__':
    try:
        main(sys.argv[1], int(sys.argv[2]), sys.argv[3])
    except OSError as error:
        if getattr(error, 'winerror', 0) in (225, 226):
            sys.exit(error.winerror)
        if getattr(error, 'winerror', 0) in (39,112) or error.errno == 28:
            sys.exit(112)
        raise
