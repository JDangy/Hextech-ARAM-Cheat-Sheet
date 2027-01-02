"""Read-only desktop projection of the same local snapshot used by the HUD."""
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys


TIERS = {'prismatic': '棱彩', 'gold': '金色', 'silver': '银色'}
ROLES = {'fighter': '战士', 'mage': '法师', 'assassin': '刺客',
         'tank': '坦克', 'marksman': '射手', 'support': '辅助'}
UNRESOLVED = re.compile(r'@|%i:|[<>{}]|https?://')


def snapshot_beijing(value):
    """Use the same UTC+08:00 cutoff as the data page, independent of the PC time zone."""
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if stamp.utcoffset() is not None:
            return stamp.astimezone(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M')
    except (AttributeError, TypeError, ValueError, OverflowError):
        pass
    return '统计截止时间未知'


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')


def search_words(words):
    return list(dict.fromkeys(w.strip() for w in words if isinstance(w, str) and w.strip()
                              and len(w) <= 80 and w.isprintable() and not UNRESOLVED.search(w)))


def search_index(root, stats, page):
    """Only matching identities supply search words. No statistics come from these sources."""
    heroes = {k: dict(name=v['name'], keywords=[]) for k, v in stats['heroes'].items()}
    runes = {k: dict(name=v['name'], rarity=v['rarity'], keywords=[], tags=[])
             for k, v in stats['augments'].items()}
    for hero in page.get('heroes', []):
        entry = heroes.get(str(hero['id']))
        if entry and entry['name'] == hero['name']:
            entry['keywords'].append(hero.get('en'))
    for aug in page.get('augs', []):
        entry = runes.get(str(aug['id']))
        if entry and (entry['name'], entry['rarity']) == (aug['n'], aug['rar']):
            entry['tags'] = search_words(aug.get('tags') or [])
    # The pinned Tencent hero list contains Chinese nicknames, pinyin and initials.
    manifest = root / 'research/knowledge-db/tencent/manifest.json'
    if manifest.is_file():
        record = json.loads(manifest.read_bytes())['files']['hero_list']
        digest = record['sha256']
        if record['version'] == stats['meta']['patch'] and re.fullmatch('[0-9a-f]{64}', digest):
            raw = (manifest.parent / 'raw/hero_list' / (digest + '.json')).read_bytes()
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError('Hero keyword source does not match its manifest')
            for hero in json.loads(raw)['hero']:
                entry = heroes.get(str(hero['heroId']))
                if entry and entry['name'].replace('·', '') == hero['title'].replace('·', ''):
                    entry['keywords'].extend(hero['keywords'].split(','))
    aliases = root / '项目资料/玩法原始资料/02_index/names/aliases.json'
    if aliases.is_file():
        names = json.loads(aliases.read_bytes())
        for category, target in [('champions', heroes), ('augments', runes)]:
            for word, ref in names.get(category, {}).items():
                entry = target.get(str(ref['id']))
                if entry and entry['name'] == ref['name']:
                    entry['keywords'].append(word)
    for entry in (*heroes.values(), *runes.values()):
        entry['keywords'] = search_words(entry['keywords'])
    return dict(heroes=heroes, runes=runes)


def prepare(root, bundle):
    """Build only. Import a narrow, version-checked text index, never HTML or scripts."""
    data = bundle / 'mvp/data'
    stats = json.loads((data / 'winrate.json').read_bytes())
    meta = stats['meta']
    texts, matched = {}, {}
    source = root / '项目资料/智库原项目/dist/海克斯强化智库.html'
    if source.is_file():
        html = source.read_text(encoding='utf-8')
        start = re.search(r'\bconst\s+D\s*=\s*', html)
        page = json.JSONDecoder().raw_decode(html, start.end())[0] if start else {}
        revision = page.get('publication', {}).get('revision')
        if revision and revision == meta.get('knowledgeBaseRevision') and page['patch']['cn'] == meta['patch']:
            matched = page
            for aug in page['augs']:
                key = str(aug['id'])
                live = stats['augments'].get(key, {})
                if live.get('name') != aug['n'] or live.get('rarity') != aug['rar']:
                    continue
                summary = (aug.get('sum') or '').strip().replace('获得指定20技能急速', '获得 20 技能急速')
                alias = (aug.get('en') or '').strip()
                if summary and not UNRESOLVED.search(summary + alias):
                    texts[key] = [aug['n'], aug['rar'], alias, summary]
    # Always overwrite a stale index in a reused build directory.
    index = dict(patch=meta['patch'], cards=texts, search=search_index(root, stats, matched))
    (data / 'library-text.json').write_bytes(encode(index))
    print('Local library summaries:', len(texts))


def description(key, rune, texts, cards):
    record = texts.get(key)
    if record and record[:2] == [rune['name'], rune['rarity']]:
        return record[2:]
    # No compatible summary. Preserve only complete sentences from the matching
    # game text and never expose placeholders or invent numeric substitutions.
    card = cards.get(key, {})
    if card.get('name') != rune['name']:
        return '', ''
    raw = re.sub(r'<br\s*/?>', ' ', card.get('short') or '')
    raw = re.sub(r'<[^>]*>|%i:[^%]*%', '', raw)
    raw = raw.replace('{{ Item_Keyword_OnHit }}', '攻击特效').replace('{{SpellName}}', '指定')
    return '', ' '.join(s.strip() for s in re.split(r'(?<=[。！？])', raw) if not UNRESOLVED.search(s)).strip()


def route_view(route, missing):
    from route_progress import credit_label

    def ids(key):
        return [x['id'] for x in route.get(key) or ()]

    return dict(Id=route['id'], HeroId=route['heroId'], Title=route['title'],
                Credit=credit_label(route), IsStats=route.get('kind') == 'stats',
                How=route.get('preview') or route.get('summary') or route.get('how') or '',
                Core=ids('runes'), Backup=ids('backup'), Items=ids('items'),
                Alternatives=ids('itemAlternatives'), Archived=bool(missing),
                Warning=('本期未收录' + '、'.join(missing) + '，仅供查阅') if missing else '')


def export(desktop=False):
    import client_playbooks
    import data_snapshot
    from route_progress import held_rate

    read = data_snapshot.read
    data = data_snapshot.DATA
    _, revision, paths, meta = data_snapshot.resolve()
    stats = client_playbooks.route_snapshot()
    overview = read(paths['hero-overview.json'])['rows']
    titles = read(data / 'champion-titles.json')
    champions = read(data / 'game-reference.json')['heroes']
    resources = stats.get('resources', {})
    for cid, row in resources.get('heroes', {}).items():
        champions[cid] = dict(champions.get(cid, {}), **row)
    game = read(data / 'card-contents.json')
    index = data / 'library-text.json'
    text = read(index) if index.is_file() else {}
    texts = text.get('cards', {}) if text.get('patch') == meta['patch'] else {}
    search = text.get('search', {}) if desktop and text.get('patch') == meta['patch'] else {}
    cards = game['cards'] if game['patch'] == meta['patch'] else {}
    heroes, runes, routes, pairs = [], [], [], []
    catalog = dict(stats['augments'])
    # King Me is consumed by its quest, so it has no final held-rate row.
    king = resources.get('augments', {}).get('1337')
    if king and king['enabled'] and king.get('internal') == 'KingMe':
        catalog['1337'] = dict(name=king['name'], rarity=king['tier'])
    totals = {key: [0, 0] for key in catalog}
    for key, hero in overview.items():
        heroes.append(dict(Id=int(key), Name=hero['name'], Title=titles.get(key, ''),
                           Alias=champions.get(key, {}).get('alias', ''), Rank=hero['rank'],
                           Games=hero['games'], Wr=hero['wr']))
        if desktop:
            roles = [c['role'] for c in hero.get('classes', [])] or champions.get(key, {}).get('roles', [])
            entry = search.get('heroes', {}).get(key, {})
            words = entry['keywords'] if entry.get('name') == hero['name'] else []
            # ADC is a search synonym for the marksman filter, not a lane or a separate statistic.
            heroes[-1].update(Roles=[ROLES[r] for r in roles if r in ROLES],
                              Keywords=words + (['ADC'] if 'marksman' in roles else []))
        for rid, row in stats['ha'].get(key, {}).items():
            value = held_rate(row, meta)
            if not value or rid not in totals:
                continue
            wr, games, low = value
            pairs.append([int(key), int(rid), games, wr, int(low)])
            # Aggregate by exact wins and player appearances, never by the
            # unweighted mean of hero-specific win rates.
            totals[rid][0] += games
            totals[rid][1] += row[3] if len(row) > 3 else round(games * wr)
    heroes.sort(key=lambda h: h['Rank'])
    for key, rune in catalog.items():
        alias, summary = description(key, rune, texts, cards)
        summary = resources.get('augments', {}).get(key, {}).get('description') or summary
        games, wins = totals[key]
        runes.append(dict(Id=int(key), Name=rune['name'], Alias=alias, Description=summary,
                          Tier=TIERS[rune['rarity']], Games=games, Wr=wins / games if games else 0))
        if desktop:
            entry = search.get('runes', {}).get(key, {})
            if entry.get('name') == rune['name'] and entry.get('rarity') == rune['rarity']:
                runes[-1].update(Tags=entry['tags'], Keywords=entry['keywords'])
    runes.sort(key=lambda r: (-r['Wr'], -r['Games'], r['Id']))
    for rank, rune in enumerate(runes, 1):
        rune['Rank'] = rank if rune['Games'] else 0

    historical = {}
    items = client_playbooks.equipment_catalog(revision, paths['winrate.json'])
    for hero in heroes:
        cid = hero['Id']
        source, credits = client_playbooks.published_source(cid, stats)
        # The five-slot limit is for the HUD only. JSON, Excel and WPF share all guides.
        current = client_playbooks.visible_routes(cid, source, credits, stats, limit=None)
        # Only older snapshots without a published catalog use the offline archive.
        present = {r['id'] for r in current}
        for row in (() if resources else source):
            if (row['id'] not in present and not row.get('partial') and row.get('kind') != 'stats'
                    and row.get('runes') and not any(str(r['id']) in totals for r in row['runes'])):
                current.append(dict(row, _displayCredit=credits.get(row['id'], '')))
        # Historical references may have been appended after the statistical route.
        current.sort(key=lambda row: row.get('kind') == 'stats')
        for row in current:
            missing = []
            for rune in row['runes'] + (row.get('backup') or []):
                if str(rune['id']) not in totals:
                    missing.append(rune['name'])
                    historical[rune['id']] = dict(Id=rune['id'], Name=rune['name'],
                                                  Tier=TIERS.get(rune.get('tier'), ''))
            routes.append(route_view(row, missing))
    equipment = [dict(Id=key, Name=name) for key, name in items.items()]
    result = dict(Revision=meta.get('knowledgeBaseRevision', ''),
                  Patch=meta['patch'], Snapshot=snapshot_beijing(meta['snapshotAt']),
                  Sequence=meta['sourceSeq'], Threshold=meta['lowSampleThreshold'], Heroes=heroes,
                  Runes=runes, Historical=list(historical.values()), Items=equipment, Routes=routes, Pairs=pairs)
    if desktop:
        if resources:
            result['AssetRevision'] = revision
            result['AssetIds'] = {kind: [int(key) for key in entries]
                                  for kind, entries in resources['icons'].items()}
        result['ValidMatches'] = meta.get('validMatches', 0)
    return result


def desktop_index():
    """Compact the dense pair table for WPF. Keep the public JSON export unchanged."""
    result = export(desktop=True)
    # Five fields per row, little-endian. Keep the original double, even for low samples.
    row = struct.Struct('<iiidB')
    raw = b''.join(row.pack(*values) for values in result.pop('Pairs'))
    result['PairBuffer'] = base64.b64encode(raw).decode('ascii')
    return encode(result)


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '--prepare':
        prepare(Path(sys.argv[2]), Path(sys.argv[3]))
    elif len(sys.argv) == 1 and os.environ.get('LOL_LIBRARY_DESKTOP') == '2':
        sys.stdout.buffer.write(desktop_index())
    elif len(sys.argv) == 1:
        sys.stdout.buffer.write(encode(export(desktop=os.environ.get('LOL_LIBRARY_DESKTOP') == '1')))
    else:
        raise SystemExit('Unexpected library arguments')
