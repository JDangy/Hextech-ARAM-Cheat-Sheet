"""Shared, offline Pillow renderer for the existing game overlay.

Real hero statistics and sourced strategies are separate models.
No network, windows, game input, credentials, or model calls are used here.
"""
import data_snapshot
import math
import os
import json
from collections import Counter
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFont

WIDTH, HEIGHT = 360, 438
UI_REVISION = 'hextech-20261115-r5g'
POPUP_HEIGHT = 656
STRATEGY_HEIGHT = 784
BG = (10, 16, 24, 240)
LINE = (45, 56, 68, 255)
TEXT = (238, 239, 233, 255)
SECONDARY = (166, 179, 190, 255)
GOLD = (219, 185, 119, 255)
POSITIVE = (133, 218, 181, 255)
NEGATIVE = (245, 151, 143, 255)
TIERS = {'silver': '银色', 'gold': '金色', 'prismatic': '棱彩'}
RARITY_COLORS = {'silver': (186, 199, 213, 255), 'gold': GOLD,
                 'prismatic': (196, 177, 238, 255)}
STATES = {'popup': '选择海克斯', 'loading': '开局准备', 'death': '玩法回顾', 'strategy': '英雄玩法','draft':'选择英雄'}
DEMO_TITLE = '德莱文的居家办公流'
# These four labels are from the project's existing mock_v2.py, explicitly
# marked as illustrative there. They never influence real recommendations.
DEMO_CORE = ('命运之武器', '珠光手镯', '无尽循环往复', '双刀流')
ASSETS = os.environ.get('LOL_ASSET_ROOT') or os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'dist', 'assets')


def number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def percent(value):
    return f'{value * 100:.1f}%' if number(value) and 0 <= value <= 1 else '—'


def points(value):
    return f'{value * 100:+.1f}' if number(value) and -1 <= value <= 1 else '—'


def games(value):
    if not number(value) or value < 0:
        return '样本待补充'
    if value >= 10000:
        return f'{value / 10000:.1f}万场'
    return f'{int(value):,}场'


@lru_cache(maxsize=1)
def choice_catalog():
    """Compatibility for a fresh UI reading a pre-upgrade queued recommendation."""
    path=os.path.join(os.path.dirname(os.path.dirname(ASSETS)),'mvp','data','augment-names.json')
    try:
        with open(path,encoding='utf-8') as stream:rows=json.load(stream)
        return {r['id']:r for r in rows if isinstance(r,dict) and isinstance(r.get('id'),int)}
    except (OSError,ValueError,TypeError):return {}


def choice_info(identifier):
    item=choice_catalog().get(identifier) or {}
    internal=item.get('internal') or ''
    if internal.startswith('GoH_PentakillAug_'):
        key=internal.removeprefix('GoH_PentakillAug_')
        return {'kind':'theme_ability','poolId':'pentakill','rankScope':'none','abilityKey':key if key in ('Q','W','E','R') else None}
    if item.get('rarity')=='kEventChoice':return {'kind':'event_choice','rankScope':'none'}
    return {}


def missing_winrate_note(row):
    identifier = row.get('id')
    # AramHex excludes King Me from final-holding statistics because completion replaces it.
    if identifier == 1337:
        return '任务完成后换卡 · 未收录选取胜率'
    if identifier in (378, 1237, 1238, 1243):
        return '原符文持有胜率未收录'
    return '暂无胜率' if identifier is not None else '待识别'


def unique_display_winner(rows, eligible):
    # Older payloads excluded low-sample cards from bestIds. Compare the
    # displayed holding rates by physical slot, including measured low samples.
    qualified = []
    for i in eligible:
        row = rows[i]
        rate, games = row.get('wr'), row.get('games')
        if (row.get('measured') and row.get('currentSnapshot') is not False
                and (row.get('choiceContext') or {}).get('rankScope') == 'tier'
                and number(rate) and 0 <= rate <= 1 and number(games) and games > 0):
            # Match panel_design.percent so visually identical cards tie.
            qualified.append((float(f'{rate * 100:.1f}'), i))
    qualified.sort(reverse=True)
    if len(qualified) < 2 or qualified[0][0] == qualified[1][0]:
        return None
    return qualified[0][1]


def normalize(ev, state):
    """Keep every physical slot in order, including partially identified choices."""
    if state not in STATES:
        raise ValueError('Unknown panel state')
    wr = ev.get('winrate') or {}
    hero_info = wr.get('hero') or {}
    hero = ev.get('hero') or ev.get('heroName') or hero_info.get('name') or '英雄待识别'
    ranked = wr.get('topRanked') or {}
    context=ev.get('choiceContext') or wr.get('choiceContext') or {}
    rows = []
    if state == 'popup':
        raw = wr.get('rows') or []
        # Preserve on-screen card order; never conceal an unrecognised slot.
        slots = ev.get('slots') or []
        count=4 if len(slots or raw)==4 else 3
        labels=('左卡','中卡','右卡') if count==3 else ('第1张','第2张','第3张','第4张')
        for i in range(count):
            slot = slots[i] if i < len(slots) else []
            slot_name = Counter(slot).most_common(1)[0][0] if isinstance(slot, list) and slot else None
            if slots:
                row = next((dict(r) for r in raw if slot_name and r.get('name') == slot_name), {})
            else:
                row = dict(raw[i]) if i < len(raw) else {}
            candidate=next((c for c in ev.get('candidates',[]) if c.get('name')==slot_name),{})
            if row.get('id') is None:row['id']=candidate.get('id')
            st = row.get('stat') or {}
            row_context=row.get('choiceContext') or choice_info(row.get('id'))
            name=str(row.get('name') or slot_name or '').strip()
            if not name:name='主题通用' if row_context.get('kind')=='theme_ability' else '待识别'
            rows.append({'id': row.get('id'), 'name': name,'choiceContext':row_context,
                         'label': labels[i],
                         'rank': row.get('rankInTier'), 'total': row.get('tierTotal'),
                         'wr': st.get('wr'), 'delta': st.get('delta'), 'games': st.get('games'),
                         'hold': st.get('hold') if ev.get('statisticsCurrent') is not False else None,
                         'sample': st.get('sample') if ev.get('statisticsCurrent') is not False else None,
                         'currentSnapshot': ev.get('statisticsCurrent') is not False,
                         'deltaTierMean':st.get('deltaTierMean'),'tierMeanWr':st.get('tierMeanWr'),'tier':row.get('tier'),
                         'otherDiff': st.get('otherDiff'),
                         'globalPick': row.get('globalPick') or (ev.get('globalPopularity',{}).get('byId',{}).get(str(row.get('id')))),
                         'low': st.get('low') is True,
                         'best': row.get('id') in (wr.get('bestIds') or [wr.get('best')]) and row.get('id') is not None
                         and st.get('low') is not True})
    else:
        tier = wr.get('tier')
        # No guessed "next tier" when the client has not supplied one.
        if state == 'death' and tier in TIERS and (ranked.get(tier) or {}).get('rows'):
            group = ranked[tier]
            for r in group['rows'][:3]:
                rows.append({**r, 'label': TIERS[tier], 'total': group.get('total')})
        else:
            for tier, label in TIERS.items():
                group = ranked.get(tier) or {}
                r = (group.get('rows') or [{}])[0]
                rows.append({**r, 'label': label, 'total': group.get('total')})
        while len(rows) < 3:
            rows.append({'label': '目标', 'name': '待补充'})
    for row in rows:
        row['name'] = str(row.get('name') or '待补充')
        row['measured'] = (number(row.get('wr')) and 0 <= row['wr'] <= 1
                           and number(row.get('games')) and row['games']>0)
        if state == 'popup' and row['measured'] and ev.get('showCardChampionPortrait') is True:
            row['portraitHeroId'] = ev.get('heroId')
        row['usable'] = row['measured'] and row.get('low') is not True
        if not row['usable']:
            row['best'] = False
        if (not row['measured'] or (row.get('choiceContext') or {}).get('rankScope')=='none'
                or ev.get('statisticsCurrent') is False):
            row['rank']=None;row['total']=None;row['best']=False
        row['ranked'] = (number(row.get('rank')) and number(row.get('total'))
                         and 1<=row['rank']<=row['total'])
    if not context and any((r.get('choiceContext') or {}).get('kind')=='theme_ability' for r in rows):
        context={'kind':'theme_ability','poolId':'pentakill','rankScope':'none'}
    if context.get('rankScope')=='none':
        for row in rows:row['best']=False
    usable = sum(r['usable'] for r in rows)
    measured = sum(r['measured'] for r in rows)
    if state == 'popup':
        if ev.get('statisticsCurrent') is False or ev.get('choiceComplete') is False or ev.get('recognizing'):
            for row in rows:
                row['best'] = False
        elif context.get('rankScope') in ('tier', 'per-candidate-tier'):
            eligible = [i for i, r in enumerate(rows) if r.get('id') and r.get('tier') in TIERS
                        and (r.get('choiceContext') or {}).get('kind') == 'augment']
            winner = unique_display_winner(rows, eligible)
            for i, row in enumerate(rows):
                row['best'] = i == winner
        elif usable < 2:
            for row in rows:
                row['best'] = False
    return {'state': state, 'hero': str(hero), 'heroWr': hero_info.get('wr'),
            'patch': str(wr.get('patch') or ''), 'rows': rows,
            'tier': wr.get('tier') if context.get('kind') not in ('theme_ability','event_choice','mixed') else None,
            'choiceContext':context, 'sourceMeta': wr.get('meta') or {},
            'popularityMeta': wr.get('popularityMeta') or ev.get('globalPopularity',{}).get('meta') or {},
            'dataStatus': '完整数据' if measured == len(rows) else ('部分数据' if measured else '暂无统计'),
            'respawn': ev.get('respawn'), 'waiting': ev.get('state') == 'waiting',
            'demo': {'title': DEMO_TITLE, 'isDemo': True, 'appliesToHero': False,
                     'core': list(DEMO_CORE), 'source': 'existing-design-mock',
                     'candidateNames': [r['name'] for r in rows] if state == 'popup' else []}}


@lru_cache(maxsize=64)
def font(size, bold=False, numeric=False):
    name = ('consolab.ttf' if bold else 'consola.ttf') if numeric else ('msyhbd.ttc' if bold else 'msyh.ttc')
    return ImageFont.truetype(os.path.join('C:/Windows/Fonts', name), max(9, size))


def icon_path(kind, identifier, fallback):
    if kind in ('aug', 'item', 'hero'):
        try:
            if data_snapshot.resources():
                return data_snapshot.asset_path('champ' if kind == 'hero' else kind, identifier)
        except (OSError, ValueError):
            pass
    return fallback


def augment_icon(identifier, size):
    path = icon_path('aug', identifier, os.path.join(ASSETS, 'aug', f'{identifier}.png'))
    return _augment_icon(identifier, size, path)


@lru_cache(maxsize=64)
def _augment_icon(identifier, size, path):
    if not isinstance(identifier, int) or isinstance(identifier, bool) or not 0 < identifier < 2**31:
        return None
    try:
        with Image.open(path) as source:
            if max(source.size) > 2048:
                return None
            icon = source.convert('RGBA').resize((size, size), Image.Resampling.LANCZOS)
        mask = Image.new('L', icon.size)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, size-1, size-1), radius=max(2, size//6), fill=255)
        icon.putalpha(ImageChops.multiply(icon.getchannel('A'),mask))
        return icon
    except (OSError, ValueError):
        return None


augment_icon.cache_clear = _augment_icon.cache_clear


def global_pick_text(row):
    item = row.get('globalPick')
    if not isinstance(item, dict) or item.get('scope') != 'global':
        return '跨英雄选取：未匹配'
    rate = item.get('pickRate')
    if not number(rate) or not 0 <= rate <= 100:
        return '跨英雄选取：未匹配'
    rank = item.get('pickRateRank',item.get('rank'))
    tail = f' · 热度 #{int(rank)}' if number(rank) and rank >= 1 else ''
    return f'跨英雄选取 {rate:.1f}%'+tail+'（非强弱）'

def strategy_view(guide):
    """Rendering model: unresolved labels never enter a resolved recommendation."""
    unresolved = {x.get('name') for x in guide.get('unresolved',[]) if isinstance(x,dict)}
    def resolved(items):
        result=[]
        for item in items or []:
            row=dict(item) if isinstance(item,dict) else {'name':str(item)}
            if row.get('matchStatus')=='unresolved' or row.get('name') in unresolved:
                unresolved.add(row.get('name'));continue
            if row.get('kind')=='item':continue
            label=TIERS.get(row.get('tier'))
            result.append((label+' · ' if label else '')+str(row.get('canonicalName') or row.get('name') or '待核'))
        return result
    build=guide.get('build') or {}
    routes=[r for r in (build.get('routes') or []) if isinstance(r,dict)]
    if not routes and build:
        routes=[{'name':'装备参考','items':build.get('common') or build.get('items') or [],'itemsOptional':list((build.get('slot3') or {}).values())}]
    return {'core':resolved(guide.get('core',[])), 'subs':resolved(guide.get('subs',[])),
            'routes':routes,'unresolved':sorted(x for x in unresolved if x)}

def layout_spec(state, ev):
    from panel_phase_views import size_for
    return size_for(state, ev)


def render(ev, state='popup', scale=1.0):
    from panel_tactical import choice
    from panel_phase_views import death_sheet,loading_sheet,guide_sheet,draft_sheet
    if state == 'popup': return choice(ev, scale)
    if state == 'loading': return loading_sheet(ev, scale)
    if state == 'death': return death_sheet(ev, scale)
    if state == 'strategy': return guide_sheet(ev, scale)
    if state == 'draft':return draft_sheet(ev,scale)
    raise ValueError('Unknown panel state')


def render_strategy(ev, scale=1.0, automatic=False):
    return render(ev, 'death' if automatic else 'strategy', scale)
