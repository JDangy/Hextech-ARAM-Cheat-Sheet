"""Bundle resources are read-only; runtime files belong to this Windows user."""
import os
from pathlib import Path
import shutil

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PROBE = Path(os.environ.get('LOL_PROBE') or Path(os.environ.get('LOCALAPPDATA',str(Path.home()))) / 'Temp/lol-probe')
OUT = PROBE/'out'

def node_executable():
    supplied = os.environ.get('LOL_NODE')
    bundled = ROOT/'runtime/node/node.exe'
    return supplied or (str(bundled) if bundled.is_file() else shutil.which('node') or 'node')
