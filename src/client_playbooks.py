"""Read-only projection of shipped and local playbooks for all game surfaces."""
import json
import os
import re
import time
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

import data_snapshot
from playbook_equipment import from_snapshot
from route_progress import held_rate
from runtime_paths import PROBE


ROOT = Path(__file__).resolve().parent.parent
MAX_ROUTES = 5
CORE, BACKUP, EQUIPMENT = 4, 8, 6
PERSONAL_FILE = PROBE / 'personal-playbooks.json'


def _read(path):
    try:
        obj = data_snapshot.read(path)
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


@lru_cache(maxsize=1)
def _library():
    library = _read(ROOT / 'data/hero-playbooks.json')
    if library.get('schema') != 'hextech-playbooks/v1':
        return {}, {}
    by_alias = {}
    for cid, hero in (library.get('heroes') or {}).items():
        if not cid.isdecimal() or not isinstance(hero, dict) or not isinstance(hero.get('routes'), list):
            continue
        for alias in (cid, hero.get('name'), hero.get('key')):
            if alias:
                by_alias[str(alias).lower()] = (int(cid), hero['routes'])
    credits = ROOT / 'data/playbook-credits.json'
    return by_alias, _read(credits)


@lru_cache(maxsize=1)
def _snapshot(revision, path):
    return _read(path)


def route_snapshot():
    _, revision, paths, _ = data_snapshot.resolve()
    return _snapshot(revision, paths['winrate.json'])


class _Personal(NamedTuple):
    key: str
    title: str
    how: str
    default: bool
    runes: tuple
    backup: tuple
    items: tuple
    alternatives: tuple


def _personal_rows(document):
    """Keep only enabled plans. Never accept display data, credit or ownership from disk."""
    if (not isinstance(document, dict) or type(document.get('version')) is not int
            or document['version'] != 1 or not isinstance(document.get('routes'), list)):
        return {}
    grouped = {}
    for row in document['routes']:
        if not isinstance(row, dict) or row.get('enabled') is not True:
            continue
        cid, key = row.get('heroId'), row.get('id')
        title, how = row.get('title'), row.get('how') or ''
        if (type(cid) is not int or cid <= 0 or not isinstance(key, str)
                or not re.fullmatch(r'user-[A-Za-z0-9-]{1,64}', key)
                or not isinstance(title, str) or not 1 <= len(title.strip()) <= 18
                or not isinstance(how, str) or len(how) > 120):
            continue
        title, how = ' '.join(title.split()), ' '.join(how.split())
        if not title.isprintable() or not how.isprintable():
            continue
        groups = []
        for field, limit in (('runes', CORE), ('backup', BACKUP), ('items', EQUIPMENT),
                             ('itemAlternatives', EQUIPMENT)):
            values = row.get(field, [])
            if (not isinstance(values, list) or len(values) > limit
                    or any(type(v) is not int or not 0 < v < 2**31 for v in values)):
                break
            groups.append(tuple(values))
        if len(groups) != 4 or not groups[0]:
            continue
        runes = groups[0] + groups[1]
        if len(set(runes)) != len(runes):
            continue
        grouped.setdefault(cid, []).append(_Personal(key, title, how, row.get('isDefault') is True, *groups))
    return {cid: tuple(rows) for cid, rows in grouped.items()}


class _PersonalStore:
    """One metadata check per half second, no repeated JSON parsing in the paint loop."""
    stamp = None
    checked = float('-inf')
    path = None
    rows = None

    def revision(self, cid, force=False):
        now = time.monotonic()
        if force or self.path != PERSONAL_FILE or now - self.checked >= .5:
            self.path, self.checked = PERSONAL_FILE, now
            try:
                info = self.path.stat()
                stamp = (self.path, info.st_mtime_ns, info.st_size, info.st_ino)
                if stamp != self.stamp or force:
                    self.rows = _personal_rows(json.loads(self.path.read_text(encoding='utf-8-sig')))
                    self.stamp = stamp
            except (OSError, ValueError, RecursionError):
                # A removed, unreadable or incomplete profile may never show an old selection.
                self.stamp, self.rows = None, {}
        return self.rows.get(cid, ())


personal_revision = _PersonalStore().revision


class DraftChoice(NamedTuple):
    """One explicit click, scoped to an uninterrupted draft → loading → live transition."""
    hero: int
    route: str
    at: float
    stage: str = 'champ_select'

    def advance(self, event, now, ttl):
        state = event.get('state')
        if event.get('heroId') != self.hero or not 0 <= now - self.at <= ttl:
            return None
        if state == 'champ_select':
            if self.stage != state or (event.get('draft') or {}).get('initialSelectionPending'):
                return None
        elif state in ('loading', 'waiting'):
            if self.stage == 'in_game':
                return None
        elif state == 'in_game' and self.stage != 'champ_select':
            clock = event.get('t')
            if event.get('gameMode') != 'KIWI' or not isinstance(clock, (int, float)) or not 0 <= clock < 60:
                return None
        else:
            return None
        return self._replace(stage=state, at=now)


@lru_cache(maxsize=1)
def equipment_catalog(revision, path):
    """Use the same item names and installed art as the offline editor."""
    icons = Path(os.environ.get('LOL_ASSET_ROOT') or ROOT.parent / 'dist/assets') / 'item'
    source = (r for alias, (_, routes) in _library()[0].items() if alias.isdecimal() for r in routes)
    return available_items(_snapshot(revision, path), source, icons)


def available_items(snapshot, source, icons):
    table = (snapshot.get('playbookEquipment') or {}).get('heroes') or {}
    rows = list(table.values())
    rows.extend(source)
    items = {}
    for row in rows:
        for field in ('items', 'itemAlternatives'):
            for slot in row.get(field) or ():
                if not isinstance(slot, dict):
                    continue
                ident, name = slot.get('id'), slot.get('name')
                if (type(ident) is int and ident not in items and isinstance(name, str) and name
                        and (icons / f'{ident}.png').is_file()):
                    items[ident] = name
    return items


def _with_personal(cid, published, plans, revision, path):
    snapshot = _snapshot(revision, path)
    catalog = snapshot.get('augments') or {}
    hero = (snapshot.get('heroes') or {}).get(str(cid), {}).get('name', '')
    seen = {row['id'] for row in published}
    own = []
    for plan in sorted(plans, key=lambda plan: not plan.default):
        if plan.key in seen:
            continue
        runes = []
        for ident in plan.runes + plan.backup:
            aug = catalog.get(str(ident))
            if (not isinstance(aug, dict) or not aug.get('name')
                    or aug.get('rarity') not in ('silver', 'gold', 'prismatic')):
                break
            runes.append(dict(id=ident, name=aug['name'], tier=aug['rarity']))
        if len(runes) != len(plan.runes) + len(plan.backup):
            continue
        equipment = equipment_catalog(revision, path) if plan.items or plan.alternatives else {}
        if any(i not in equipment for i in plan.items + plan.alternatives):
            continue
        seen.add(plan.key)
        own.append(dict(id=plan.key, heroId=cid, hero=hero, kind='personal', title=plan.title,
                        source={}, _displayCredit='我的套路', isDefault=plan.default,
                        runes=runes[:len(plan.runes)], backup=runes[len(plan.runes):],
                        items=[dict(id=i, name=equipment[i]) for i in plan.items],
                        itemAlternatives=[dict(id=i, name=equipment[i]) for i in plan.alternatives],
                        how=plan.how, summary=plan.how, preview='', steps=[], avoid=''))
        if len(own) == MAX_ROUTES - 1:
            break
    if not own:
        return published
    # Reserve the usual first entry, normally the statistical recommendation.
    # An explicit default alone may move ahead of it. Never truncate the source file.
    first = [own.pop(0)] if own[0]['isDefault'] else []
    return (first + published[:1] + own + published[1:])[:MAX_ROUTES]


def _stats_route(cid, template, snapshot):
    meta = snapshot.get('meta') or {}
    if meta.get('mode') != 'normal' or not meta.get('patch') or not meta.get('sourceSeq'):
        return None
    catalog = snapshot.get('augments') or {}
    ranked = []
    for key, row in (snapshot.get('ha') or {}).get(str(cid), {}).items():
        rate = held_rate(row, meta)
        aug = catalog.get(key)
        if (not rate or rate[2] or not isinstance(aug, dict) or not isinstance(key,str)
                or not key.isdecimal() or len(key) > 10 or int(key) <= 0 or str(int(key)) != key
                or not isinstance(aug.get('name'), str) or not aug['name'].strip()
                or aug.get('rarity') not in ('silver', 'gold', 'prismatic')):
            continue
        ranked.append((-rate[0], -rate[1], int(key)))
    if not ranked:
        return None
    runes = []
    for _, _, rid in sorted(ranked)[:CORE + BACKUP]:
        aug = catalog[str(rid)]
        runes.append(dict(id=rid, name=aug['name'], tier=aug['rarity']))
    # A statistical list is not authored advice. Do not pass through stress
    # descriptions, example paragraphs, completion rules or sample swaps.
    original = template.get('source') or {}
    evidence = original.get('buildEvidence') or {}
    same = (original.get('patch') == meta['patch'] and original.get('seq') == meta['sourceSeq']
            and evidence.get('snapshot') == f"{meta['patch']}/{meta['sourceSeq']}")
    source = dict(patch=meta['patch'], seq=meta['sourceSeq'])
    selected = from_snapshot(cid, snapshot)
    if selected:
        source['buildEvidence'] = dict(snapshot=f"{meta['patch']}/{meta['sourceSeq']}",
                                       manifestSha256=meta['manifestSha256'])
    elif same and 'playbookEquipment' not in snapshot:
        selected = template
        source['buildEvidence'] = evidence
    else:
        selected = {}
    return dict(id=template['id'], heroId=cid, hero=template.get('hero', ''), kind='stats',
                source=source, title='高胜率组合', partial=False, runes=runes[:CORE],
                backup=runes[CORE:], items=selected.get('items') or [],
                itemAlternatives=selected.get('itemAlternatives') or [],
                summary='', preview='', how='', avoid='', steps=[])


def packaged_library(library, snapshot):
    """Keep editing fixtures out of distribution, including their nested copy.

    Keep the same route IDs so a saved selection survives an update. When a
    hero lacks any qualified rows, keep just a key for future snapshots.
    """
    heroes = {}
    total = 0
    for cid, hero in library['heroes'].items():
        routes = []
        for row in hero['routes']:
            if row.get('kind') == 'stats' or (row.get('source') or {}).get('stressOnly'):
                total += 1
                row = _stats_route(int(cid), row, snapshot) or dict(
                    kind='stats', id=row['id'], heroId=int(cid), hero=row.get('hero', ''))
            routes.append(row)
        heroes[cid] = dict(hero, routes=routes)
    counts = dict(library.get('counts', {}), stressFixtures=0, statisticsRoutes=total)
    return dict(library, heroes=heroes, counts=counts)


def visible_routes(cid, rows, credits, snapshot):
    """Choose one stable order before any page renders or resolves a click."""
    stats = None
    authors = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        rid = row.get('id')
        if not isinstance(rid,str) or not rid.strip() or rid in seen or row.get('heroId') != cid or row.get('partial'):
            continue
        source = row.get('source') or {}
        if not isinstance(source,dict):
            continue
        if row.get('kind') == 'stats' or source.get('stressOnly'):
            if stats is None:
                stats = _stats_route(cid, row, snapshot)
        else:
            # An absent optional group is empty on screen. Never interpret an
            # unassigned inventory as the first six items of a suggested build.
            if not row.get('runes') or any(not isinstance(row.get(key) or (), (tuple,list))
                    or len(row.get(key) or ()) > limit for key, limit in
                    (('runes', CORE), ('backup', BACKUP), ('items', EQUIPMENT),
                     ('itemAlternatives', EQUIPMENT))):
                continue
            catalog = snapshot.get('augments')
            if catalog and not any(isinstance(rune, dict) and str(rune.get('id')) in catalog
                                   for rune in row['runes']):
                # Archived plans with no current core are for reference only.
                continue
            # Never turn a storage format or a hero's unrelated video into an author.
            view = dict(row, _displayCredit=credits.get(rid, ''))
            for key in ('backup', 'items', 'itemAlternatives', 'steps'):
                view[key] = row.get(key) or []
            for key in ('summary', 'preview', 'how', 'avoid'):
                view[key] = row.get(key) or ''
            authors.append(view)
        seen.add(rid)
    return (([stats] if stats else []) + authors)[:MAX_ROUTES]


def published_source(cid, snapshot):
    """One public source for the player library and the HUD, excluding personal plans."""
    index, credits = _library()
    rows = index.get(str(cid), (None, []))[1]
    reviewed = snapshot.get('reviewedPlaybooks')
    if reviewed is None:
        return rows, credits
    # Recompute statistical suggestions from this snapshot. The publication
    # contains reviewed guides only and cannot supply its own win rates.
    templates = [row for row in rows if row.get('kind') == 'stats' or (row.get('source') or {}).get('stressOnly')]
    active = reviewed['heroes'].get(str(cid), [])
    active_ids = {row['id'] for row in active}
    historical = [row for row in rows if row not in templates and row['id'] not in active_ids
                  and not any(str(r['id']) in snapshot['augments'] for r in row.get('runes') or [])]
    return templates + active + historical, {}


@lru_cache(maxsize=256)
def _for_hero(cid, revision, path, plans=()):
    snapshot = _snapshot(revision, path)
    rows, credits = published_source(cid, snapshot)
    published = visible_routes(cid, rows, credits, snapshot)
    return _with_personal(cid, published, plans, revision, path) if plans else published


def champion_routes(hero):
    match = _library()[0].get(str(hero).strip().lower())
    if not match:
        return ()
    _, revision, paths, _ = data_snapshot.resolve()
    return _for_hero(match[0], revision, paths['winrate.json'], personal_revision(match[0]))
