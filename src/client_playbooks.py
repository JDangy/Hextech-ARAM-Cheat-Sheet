"""Read-only projection of shipped and local playbooks for all game surfaces."""
import hashlib
import json
import os
import re
import time
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

import data_snapshot
from data_integrity import load_source
from playbook_equipment import from_snapshot
from route_progress import SWAPS, held_rate
from runtime_paths import PROBE


ROOT = Path(__file__).resolve().parent.parent
MAX_ROUTES = 5
CORE, BACKUP, EQUIPMENT = 4, 8, 6
PERSONAL_FILE = PROBE / 'personal-playbooks.json'

# National 16.24, #28. The package explicitly retires this attachment. The
# cloud rebinds it to each statistics batch, changing the first hash, but the
# reviewed source library (second hash) stays the same. Never infer age from
# guide count, patch, revision or the presence of particular authors.
_REBOUND_LIBRARIES = {
    '862c4d6637461b39a29aef09e6312fc3f7c054d63d8c3dc91fb6c80427966990':
    '7676810f5ac0bd7c1bf0ec91beab2e9f1373e9bc73050ec33aace01164fa2fad',
}

# The 0.1.83 trial feed was produced both from the reviewed input and its
# public copy. Retire only those revisions, not future guides with 216 rows.
_TRIAL_GUIDE_SOURCES = frozenset((
    '689461519748c8b996a06327c8d63355a32ea23b1a471c095385c6165cbc38f5',
    'd65fbef800aba1f8180fa105cba4325fef0d4856f0de4cd982a3261a10bcc2cb',
))
_TRIAL_ATTACHMENT = '90de0edf4359076224b58d54edd5c03a4f6c8bbed39b29c7601123c4d105e1b2'


def _read(path):
    try:
        obj = data_snapshot.read(path)
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


class _LibraryIndex(dict):
    """Tie the replacement marker to the same read and cache lifetime as the routes."""
    __slots__ = ('replacement_marker',)


@lru_cache(maxsize=1)
def _library():
    library = _read(ROOT / 'data/hero-playbooks.json')
    by_alias = _LibraryIndex()
    by_alias.replacement_marker = library.get('supersededGuideSourceSha256')
    if library.get('schema') != 'hextech-playbooks/v1':
        return by_alias, {}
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
    snapshot = _read(path)
    reviewed = snapshot.get('reviewedPlaybooks')
    if reviewed and 'librarySha256' not in reviewed:
        # Older clients retained provenance only in the sibling manifest.
        # Verify its binding once per cached snapshot, never once per hero.
        manifest = _read(Path(path).with_name('source-manifest.json'))
        encoded = json.dumps(manifest, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        if manifest and hashlib.sha256(encoded.encode('utf-8')).hexdigest() == snapshot['meta'].get('manifestSha256'):
            kb = manifest.get('knowledge_base') or {}
            info = kb.get('reviewed_playbooks') or {}
            if kb.get('revision') == reviewed.get('revision') and info.get('sha256') == reviewed.get('sourceSha256'):
                snapshot['_legacyGuideLibrarySha256'] = info.get('library_sha256')
    return snapshot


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
                    self.rows = _personal_rows(load_source(self.path.read_text(encoding='utf-8-sig')))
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
    resources = snapshot.get('resources')
    for row in rows:
        for field in ('items', 'itemAlternatives'):
            for slot in row.get(field) or ():
                if not isinstance(slot, dict):
                    continue
                ident, name = slot.get('id'), slot.get('name')
                if type(ident) is not int or ident in items:
                    continue
                if resources is not None:
                    # Old build slots and installed icons never prove current availability.
                    entry = resources['items'].get(str(ident))
                    if entry:
                        items[ident] = entry['name']
                elif isinstance(name, str) and name and (icons / f'{ident}.png').is_file():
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
        if len(own) == MAX_ROUTES:
            break
    if not own:
        return published
    # Preserve the first published guide unless the player set an explicit default.
    # Personal plans can fill the remaining guide slots, never the fallback slot.
    first = [own.pop(0)] if own[0]['isDefault'] else []
    guides = [row for row in published if row.get('kind') != 'stats']
    fallback = next((row for row in published if row.get('kind') == 'stats'), None)
    return _with_fallback(first + guides[:1] + own + guides[1:], fallback, MAX_ROUTES)


def _with_fallback(guides, fallback, limit):
    """Cap the HUD independently of the full library, reserving its last slot."""
    if not fallback or limit == 0:
        return guides[:limit]
    return (guides if limit is None else guides[:limit - 1]) + [fallback]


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
    elif same and 'playbookEquipment' not in snapshot and 'resources' not in snapshot:
        selected = template
        source['buildEvidence'] = evidence
    else:
        selected = {}
    return dict(id=template['id'], heroId=cid, hero=template.get('hero', ''), kind='stats',
                source=source, title='高胜率组合', partial=False, runes=runes[:CORE],
                backup=runes[CORE:], items=selected.get('items') or [],
                itemAlternatives=selected.get('itemAlternatives') or [],
                summary='', preview='', how='', avoid='', steps=[])


def _route_priority(row):
    # Preserve editorial order for ties. Explicit personal selections are applied later.
    if row.get('kind') == 'stats':
        return 2
    return 0 if row.get('heroId') == 119 and row.get('id') == 'draven-home-office' else 1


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
        routes.sort(key=_route_priority)
        heroes[cid] = dict(hero, routes=routes)
    counts = dict(library.get('counts', {}), stressFixtures=0, statisticsRoutes=total)
    return dict(library, heroes=heroes, counts=counts)


def _current_text(text, retired):
    """Drop only clauses naming a retired slot of this guide. Keep the source intact."""
    if not text or not any(name in text for name in retired):
        return text
    parts = re.findall(r'[^，。！？；\n]+[，。！？；\n]*', text)
    kept = ''.join(part for part in parts if not any(name in part for name in retired)).strip()
    if re.fullmatch(r'（[^）]*）', kept):
        return ''
    kept = re.sub(r'[，；](?=（[^）]*）$)', '。', kept)
    return kept.rstrip('，；') + ('。' if kept.endswith(('，', '；')) else '')


def _current_guide(row, snapshot):
    """Project a saved guide onto the active batch without modifying the original."""
    resources = snapshot['resources']
    definitions, items = resources['augments'], resources['items']
    current = dict(row)
    for field in ('runes', 'backup'):
        current[field] = []
        for slot in row.get(field) or ():
            key = str(slot.get('id')) if isinstance(slot, dict) else ''
            entry = definitions.get(key)
            if (key not in snapshot['augments'] or not entry
                    or not entry['enabled'] or not entry.get('internal')):
                if field == 'runes':
                    return None
                continue
            current[field].append(dict(slot, name=entry['name'], tier=entry['tier']))
    for field in ('items', 'itemAlternatives'):
        current[field] = [dict(slot, name=items[str(slot['id'])]['name'])
                          for slot in row.get(field) or ()
                          if isinstance(slot, dict) and str(slot.get('id')) in items]
    retired = set()
    for field in ('backup', 'items', 'itemAlternatives'):
        live = {slot['id'] for slot in current[field]}
        for slot in row.get(field) or ():
            if isinstance(slot, dict) and slot.get('id') not in live:
                name = slot.get('name')
                if isinstance(name, str) and len(name.strip()) >= 2:
                    retired.add(name)
    if retired:
        for field in ('summary', 'preview', 'how', 'avoid'):
            current[field] = _current_text(row.get(field), retired)
        current['steps'] = list(filter(None, (_current_text(step, retired) for step in row.get('steps') or ())))
    # Supplying explicit rules suppresses the legacy shop's built-in substitutions.
    rules = row.get('swaps')
    if rules is None and row['id'] == 'draven-home-office':
        if '6699' not in items or any(str(iid) not in items or items[str(iid)]['name'] != name
                                      for iid, name in SWAPS.values()):
            rules = [{'whenHeld': rid, 'replace': 6699, 'with': {'id': iid}}
                     for rid, (iid, _) in SWAPS.items()]
    if rules is not None:
        current['swaps'] = []
        for rule in rules:
            replacement = rule.get('with') if isinstance(rule, dict) else None
            key = str(replacement.get('id')) if isinstance(replacement, dict) else ''
            if key in items and str(rule.get('replace')) in items:
                current['swaps'].append({**rule, 'with': dict(replacement, name=items[key]['name'])})
    return current


def visible_routes(cid, rows, credits, snapshot, *, limit=MAX_ROUTES):
    """Share validation and ordering. Only the desktop library can page past the HUD."""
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
            if 'resources' in snapshot:
                row = _current_guide(row, snapshot)
                if row is None:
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
    if cid == 119:
        authors.sort(key=_route_priority)
    return _with_fallback(authors, stats, limit)


def _superseded_attachment(index):
    """An offline guide revision can replace a specific, already cached attachment."""
    value = getattr(index, 'replacement_marker', None)
    return value if isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value) else None


def published_source(cid, snapshot):
    """One public source for the player library and the HUD, excluding personal plans."""
    index, credits = _library()
    rows = index.get(str(cid), (None, []))[1]
    champion = snapshot.get('resources', {}).get('heroes', {}).get(str(cid))
    if not rows and champion:
        rows = [dict(id='stats-' + str(cid), heroId=cid, hero=champion['name'], kind='stats')]
    reviewed = snapshot.get('reviewedPlaybooks')
    # Never prefer a stale attachment just because the user already has an
    # update cache. Keep its statistics, and allow every newer guide source.
    if reviewed is None:
        return rows, credits
    retired = _superseded_attachment(index)
    library = reviewed.get('librarySha256') or snapshot.get('_legacyGuideLibrarySha256')
    if retired and (reviewed.get('sourceSha256') == retired
                    or (library and library == _REBOUND_LIBRARIES.get(retired))):
        return rows, credits
    if retired in _REBOUND_LIBRARIES and (library in _TRIAL_GUIDE_SOURCES
                                          or reviewed.get('sourceSha256') == _TRIAL_ATTACHMENT):
        return rows, credits
    # Recompute statistical suggestions from this snapshot. The publication
    # contains reviewed guides only and cannot supply its own win rates.
    templates = [row for row in rows if row.get('kind') == 'stats' or (row.get('source') or {}).get('stressOnly')]
    active = reviewed['heroes'].get(str(cid), [])
    if 'resources' in snapshot:
        return templates + active, {}
    active_ids = {row['id'] for row in active}
    historical = [row for row in rows if row not in templates and row['id'] not in active_ids
                  and not any(str(r['id']) in snapshot['augments'] for r in row.get('runes') or [])]
    return templates + active + historical, {}


@lru_cache(maxsize=256)
def _for_hero(cid, revision, path, plans=()):
    snapshot = _snapshot(revision, path)
    if 'resources' in snapshot and str(cid) not in snapshot['heroes']:
        return []
    rows, credits = published_source(cid, snapshot)
    published = visible_routes(cid, rows, credits, snapshot)
    return _with_personal(cid, published, plans, revision, path) if plans else published


def champion_routes(hero):
    match = _library()[0].get(str(hero).strip().lower())
    if not match:
        query = str(hero).strip().lower()
        if not query:
            return ()
        try:
            heroes = data_snapshot.resources().get('heroes', {})
        except FileNotFoundError:
            return ()
        ids = [int(k) for k, row in heroes.items()
               if query in (k, row['name'].lower(), row.get('alias', '').lower())]
        if len(ids) != 1:
            return ()
        cid = ids[0]
    else:
        cid = match[0]
    _, revision, paths, _ = data_snapshot.resolve()
    return _for_hero(cid, revision, paths['winrate.json'], personal_revision(cid))
