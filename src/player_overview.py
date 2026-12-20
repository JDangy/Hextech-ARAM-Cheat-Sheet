"""Small local hero snapshot, no network or per-frame source parsing."""
import json
import os
from functools import lru_cache
from pathlib import Path
import panel_design

ROLE_LABELS={'tank':'坦克','fighter':'战士','mage':'法师','marksman':'射手','support':'辅助','assassin':'刺客'}

@lru_cache(maxsize=2)
def _snapshot(revision):
    from data_snapshot import data_path
    default=data_path('hero-overview.json')
    try:return json.loads(Path(os.environ.get('LOL_HERO_OVERVIEW',str(default))).read_text(encoding='utf-8'))
    except (OSError,ValueError):return {'rows':{},'meta':{}}

def snapshot():
    from data_snapshot import revision
    return _snapshot(revision())

def hero_stats(identifier):return (snapshot().get('rows') or {}).get(str(identifier)) or {}

def class_label(row):
    return ' / '.join(ROLE_LABELS.get(r.get('role'),r.get('role','')) for r in (row.get('classes') or [])[:2])
