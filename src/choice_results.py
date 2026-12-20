"""Keep computed choice statistics anchored to the titles confirmed on screen."""
from collections import Counter


def _name(slot):
    if isinstance(slot, (list, tuple)) and len(slot) == 1 and isinstance(slot[0], str):
        return slot[0] or None
    return None


def current_offer(event, slots, *, complete=False):
    """Render current names by physical slot without recomputing comparisons."""
    result = dict(event or {})
    actual = [_name(slot) for slot in slots]
    previous = [_name(slot) for slot in result.get('slots') or ()]
    actual_counts = Counter(actual)
    previous_counts = Counter(previous)
    retained = [
        name if (name and len(previous) == len(actual)
                 and name == previous[index]
                 and actual_counts[name] == previous_counts[name] == 1) else None
        for index, name in enumerate(actual)
    ]
    complete = bool(complete and len(retained) in (3, 4) and all(retained))
    allowed = {name for name in retained if name}
    result['slots'] = [[name] if name else [] for name in retained]
    result['choiceComplete'] = complete

    for field in ('candidates', 'cards'):
        if field in result:
            result[field] = [row for row in result[field] or () if row.get('name') in allowed]
    if 'unresolved' in result:
        result['unresolved'] = [name for name in result['unresolved'] or () if name in allowed]

    rows = []
    winrate = result.get('winrate')
    if winrate is not None:
        winrate = dict(winrate)
        rows = [row for row in winrate.get('rows') or () if row.get('name') in allowed]
        winrate['rows'] = rows
        if not complete:
            winrate.update(best=None, bestIds=[], choiceContext={}, tier=None)
        result['winrate'] = winrate

    if popularity := result.get('globalPopularity'):
        ids = {str(row['id']) for row in (*rows, *(result.get('candidates') or ())) if row.get('id') is not None}
        result['globalPopularity'] = {
            **popularity,
            'byId': {key: value for key, value in (popularity.get('byId') or {}).items() if str(key) in ids},
        }
    if not complete:
        result.update(pick=None, note='', cards=[], marks=[], choiceContext={})
    return result
