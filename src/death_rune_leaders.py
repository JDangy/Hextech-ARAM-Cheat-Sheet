"""Small read-only death recap of the current hero's qualified leaders."""
from functools import lru_cache
import math
from typing import NamedTuple

import panel_tactical as ui
from data_snapshot import regional_window_status, statistics_coverage
from single_line import fit_label
from state_overlay import winrate_for


TIERS = (('prismatic', '棱彩阶'), ('gold', '黄金阶'), ('silver', '白银阶'))


class Rune(NamedTuple):
    id: int
    rank: int
    name: str
    winrate: float | None
    games: int | None
    tier_delta: float | None


def _tier_rows(winrate):
    ranked = winrate.get('topRanked') if isinstance(winrate, dict) else None
    if not isinstance(ranked, dict):
        return ()
    groups = []
    for tier, _ in TIERS:
        rows = []
        group = ranked.get(tier)
        entries = group.get('rows') if isinstance(group, dict) else None
        for entry in entries if isinstance(entries, list) else ():
            if not isinstance(entry, dict):
                continue
            identifier, rank, name = entry.get('id'), entry.get('rank'), entry.get('name')
            if type(identifier) is int and type(rank) is int and rank > 0 and isinstance(name, str) and name.strip():
                games = entry.get('games')
                rate = entry.get('wr')
                delta = entry.get('deltaTierMean')
                rows.append(Rune(identifier, rank, name.strip(),
                                 rate if isinstance(rate,(int,float)) and 0<=rate<=1 else None,
                                 games if type(games) is int and games>0 else None,
                                 delta if type(delta) in (int, float) and math.isfinite(delta) and abs(delta)<=1 else None))
                if len(rows) == 3:
                    break
        groups.append(tuple(rows))
    return tuple(groups)


def _reference_label(winrate, game_build):
    meta = winrate.get('meta') or {}
    window = regional_window_status(meta)
    label = ''
    if window and window['sampleGap']:
        label = {'before':'活动前统计', 'during':'活动期统计', 'mixed':'跨活动累计'}.get(window['sampleScope'],'历史统计')
    elif statistics_coverage(meta, game_build)['status']=='waiting-for-build':
        label = '历史统计'
    if not label:
        return ''
    dates = [str((meta.get('window') or {}).get(key,'') or '')[5:10].replace('-','/')
             for key in ('start','end_exclusive')]
    return label + (' · ' + '–'.join(dates) if all(dates) else '')


@lru_cache(maxsize=32)
def _draw(groups, width, scale, source_label, selected):
    logical_width = width / scale
    left = 52
    cell_width = (logical_width - left - 10) / 3
    icon_size = 24
    heights = [48 + (14 if any(rune.tier_delta is not None for rune in group) else 0)
               for group in groups]
    detail = next((rune for group in groups for rune in group if rune.id==selected),None)
    show_delta = any(rune.tier_delta is not None for group in groups for rune in group)
    height = 15 + sum(heights) + (16 if show_delta or source_label else 0) + (40 if detail else 0)
    panel = ui.Canvas(logical_width, height, scale)
    regions = {}
    y = 7
    if show_delta or source_label:
        if show_delta:
            panel.text(12,y,'同档均值差',10,ui.MUTED,True)
        if source_label:
            panel.text(logical_width-29,y,source_label,10,ui.MUTED,right=True,max_width=logical_width-91)
        y += 16
    for index, ((tier, label), group, row_height) in enumerate(zip(TIERS, groups, heights)):
        if index:
            panel.line(y, x=11, right=logical_width-11)
        panel.text(12,y+(row_height-12)/2,label,12,ui.RARITY[tier],True)
        if not group:
            panel.text(left+10,y+18,'暂无位次',11,ui.MUTED)
        for i, rune in enumerate(group):
            x = left + i * cell_width
            center = x + cell_width/2
            if rune.id==selected:
                panel.rect((x+2,y+3,x+cell_width-2,y+row_height-3),fill=ui.RAISED,outline=ui.RULE,radius=5)
            panel.icon('aug',rune.id,center-icon_size/2,y+5,icon_size)
            name = fit_label(rune.name, cell_width - 5, lambda text: panel.text_width(text, 11, bold=True),
                             rune_id=rune.id)
            panel.text(center-panel.text_width(name,11,bold=True)/2,y+31,name,11,ui.IVORY,True)
            if rune.tier_delta is not None:
                points = round(rune.tier_delta*100, 1)
                value = f'{points:+.1f} PT' if points else '0.0 PT'
                color = ui.POS if points > 0 else ui.NEG if points < 0 else ui.MUTED
                panel.text(center-panel.text_width(value,11,bold=True)/2,
                           y+45,value,11,color,True)
            regions[rune.id] = (panel.s(x),panel.s(y+2),panel.s(x+cell_width),panel.s(y+row_height))
        y += row_height
    if detail:
        panel.line(y+2,x=11,right=logical_width-11)
        panel.text(12,y+9,detail.name,12,ui.IVORY,True,max_width=logical_width-24)
        pieces = [f'同阶第 {detail.rank}']
        if detail.winrate is not None:
            pieces.append(f'持有胜率 {detail.winrate:.1%}')
        if detail.games:
            pieces.append(f'{detail.games:,} 样本')
        panel.text(12,y+26,' · '.join(pieces),11,ui.MUTED,max_width=logical_width-24)
    return panel.finish(), regions


def render_panel(hero_id, *, width, scale=1.0, game_build=None, selected=None):
    """Return the three-tier image and passive mouse regions, in physical pixels."""
    if not hero_id or width < 84 or scale <= 0:
        return None, {}
    try:
        winrate = winrate_for(hero_id)
        groups = _tier_rows(winrate)
    except (OSError, ValueError, KeyError):
        return None, {}
    if not any(groups):
        return None, {}
    scale = max(.45, min(4.0, scale, width / 182))
    return _draw(groups,width,scale,_reference_label(winrate,game_build),selected)


def render(hero_id, *, width, scale=1.0):
    return render_panel(hero_id,width=width,scale=scale)[0]
