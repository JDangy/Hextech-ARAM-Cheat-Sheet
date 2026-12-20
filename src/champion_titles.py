"""Champion epithets from Tencent's 16.24 hero_list (heroId → name).

The client champion summary uses name for these labels too. In mvp-data
the equivalent field is title. Keep this lookup independent of win rates.
"""
from functools import lru_cache
import json
from pathlib import Path


_FILE = Path(__file__).resolve().parent.parent / 'data' / 'champion-titles.json'


@lru_cache(maxsize=1)
def _titles():
    try:
        data = json.loads(_FILE.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {key: title.strip() for key, title in data.items()
            if key.isdigit() and isinstance(title, str) and title.strip()}


def champion_title(hero_id, fallback) -> str:
    """Resolve the client ID first. Unknown heroes retain the supplied name."""
    return _titles().get(str(hero_id).strip(), str(fallback or ''))
