"""Player decisions by phase. Fixed width, bounded pages, authentic local icons."""
import math
from PIL import Image
import panel_design as data
import panel_tactical as ui
from player_overview import hero_stats,class_label,ROLE_LABELS
from single_line import fit_label

WIDTH,HEIGHT=360,720
BENCH_PAGE_SIZE=10

def ready(ev):return (ev.get('strategy') or {}).get('status') not in (None,'placeholder')

def rank_label(stats):
    rank=stats.get('rank')
    return f'第 {rank} 名' if data.number(rank) else '位次待补充'

def rank_value(stats):
    return str(stats['rank']) if data.number(stats.get('rank')) else '—'

def population_label(stats):
    return f"共 {stats['total']} 位" if data.number(stats.get('total')) else '范围待补充'

def pages(ev):
    entries=ev.get('strategies')
    if not isinstance(entries,list):entries=[ev.get('strategy') or {}]
    result=[('overview',ev.get('strategy') or {},None)]
    for guide in entries:
        if not isinstance(guide,dict) or guide.get('status') in (None,'placeholder'):continue
        for route in data.strategy_view(guide)['routes']:
            result.append(('route',guide,route))
    result.append(('stats',{},None))
    return result

def footer(c,ev,page=0,total=1):
    c.line(c.h-67)
    if total>1:
        c.text(20,c.h-53,'Ctrl+Alt+J / L  翻页',10,ui.MUTED)
        c.text(c.w-20,c.h-53,f'{page+1} / {total}',12,ui.BRASS,True,right=True,numeric=True)
    ui.key_hint(c,ev,c.h-31,'展开玩法' if ev.get('state')=='champ_select' else '收起 / 返回')

def tier_rows(c,ev,y,per_tier=2):
    ranked=(ev.get('winrate') or {}).get('topRanked') or {}
    for tier,label in data.TIERS.items():
        group=ranked.get(tier) or {};rows=(group.get('rows') or [])[:per_tier]
        c.text(20,y,label,12,ui.RARITY[tier],True)
        c.text(340,y,'充足样本位次 / 胜率 / 同档差',10,ui.MUTED,True,right=True)
        y+=25
        if not rows:c.text(20,y,'统计待补充',12,ui.MUTED);y+=45
        for row in rows:
            c.icon('aug',row.get('id'),20,y,42)
            c.text(75,y+2,row.get('name') or '待补充',13,ui.IVORY,True,max_width=265)
            rank=f"{row.get('rank','—')}/{group.get('total','—')}"
            c.text(75,y+25,rank,15,ui.BRASS,True,numeric=True)
            c.text(237,y+26,data.percent(row.get('wr')),14,ui.IVORY,True,right=True)
            delta=row.get('deltaTierMean')
            color=ui.POS if data.number(delta) and delta>0 else ui.NEG if data.number(delta) and delta<0 else ui.MUTED
            c.text(340,y+27,data.points(delta)+' PT' if data.number(delta) else '—',12,color,True,right=True)
            y+=57
        y+=13
    return y

def guide_sheet(ev,scale=1):
    c=ui.Canvas(WIDTH,HEIGHT,scale);ui.header(c,ev,'英雄玩法',art=True)
    all_pages=pages(ev);page=int(ev.get('pageIndex') or 0)%len(all_pages)
    kind,guide,route=all_pages[page]
    if kind=='stats':
        c.display(20,99,'各档海克斯参考',20,ui.BRASS,max_width=320)
        c.text(20,134,'按同档持有胜率排名，可比的上期人次计入样本',11,ui.MUTED)
        tier_rows(c,ev,173)
    elif kind=='route':
        c.wrap(20,99,route.get('name') or '装备路线',19,ui.IVORY,width=320,lines=2,line_height=25,bold=True)
        ui.source_line(c,guide,156)
        c.text(20,188,'核心装备',12,ui.BRASS,True)
        ui.item_strip(c,(route.get('items') or [])[:6],20,218,320)
        optional=route.get('itemsOptional') or []
        if optional:
            c.text(20,278,'备选装备',12,ui.BRASS,True)
            ui.item_strip(c,optional[:3],20,305,320,max_size=26)
    else:
        hero,_=ui.hero_identity(ev)
        if ready(ev):
            c.wrap(20,99,ui.clean_strategy_title(guide,hero),19,ui.IVORY,width=320,lines=2,line_height=25,bold=True)
            ui.source_line(c,guide,158)
            c.text(20,191,'核心海克斯',12,ui.BRASS,True)
            core=[r for r in guide.get('core',[]) if isinstance(r,dict) and r.get('kind')!='item' and r.get('matchStatus')!='unresolved']
            for i,row in enumerate(core[:3]):
                yy=221+i*61;name=row.get('canonicalName') or row.get('name') or '待补充'
                c.icon('aug',row.get('augmentId') or row.get('id') or ui.exact_asset('augments',name),20,yy,48)
                c.text(81,yy+5,name,15,ui.IVORY,True,max_width=250)
                c.text(81,yy+29,data.TIERS.get(row.get('tier'),'品阶待核'),11,ui.RARITY.get(row.get('tier'),ui.MUTED))
            c.text(20,421,'实战要点',12,ui.BRASS,True)
            y=451
            for note in (guide.get('ops') or [])[:3]:
                y+=c.wrap(20,y,note,13,ui.MUTED,width=320,lines=2,line_height=19)+12
            unresolved=data.strategy_view(guide)['unresolved']
            if unresolved:c.text(20,619,'未核实：'+'、'.join(unresolved),11,ui.BRASS,max_width=320)
        else:
            c.display(20,101,'先看海克斯数据参考',20,ui.BRASS,max_width=320)
            c.text(20,137,'玩法资料待补充，已有统计继续可用',11,ui.MUTED)
            tier_rows(c,ev,176)
    footer(c,ev,page,len(all_pages));return c.finish()

def draft_page_count(draft):
    if draft.get('initialSelectionPending'):
        return 1
    count = sum(1 for hero in draft.get('bench') or () if hero)
    return max(1, math.ceil(count / BENCH_PAGE_SIZE))


def draft_sheet(ev,scale=1):
    c=ui.Canvas(WIDTH,HEIGHT,scale);draft=ev.get('draft') or {}
    if draft.get('initialSelectionPending'):
        ui.header(c,dict(ev,heroId=None,hero='初始英雄候选',winrate=None),'选择一个英雄 · 整体胜率参考')
        choices=draft.get('initialChoices') or []
        if not choices:c.text(20,115,'正在读取可选英雄',17,ui.MUTED)
        for index,identifier in enumerate(choices[:3]):
            y=108+index*163;s=hero_stats(identifier)
            c.icon('hero',identifier,20,y,52)
            c.text(87,y+1,s.get('name') or '待收录',19,ui.IVORY,True,max_width=245)
            c.text(87,y+30,class_label(s) or '分类待补充',11,ui.MUTED,max_width=230)
            c.text(20,y+67,data.percent(s.get('wr')),31,ui.IVORY,True)
            c.text(340,y+67,rank_value(s),31,ui.BRASS,True,right=True,numeric=True)
            c.text(20,y+105,'整体胜率',11,ui.MUTED)
            c.text(340,y+105,'全英雄位次',11,ui.MUTED,right=True)
            c.text(20,y+130,data.games(s.get('games')),10,ui.MUTED)
            c.text(340,y+130,population_label(s),10,ui.QUIET,right=True)
            c.line(y+151)
        c.text(20,622,'位次越小，整体胜率排名越靠前',10,ui.MUTED)
        footer(c,ev);return c.finish()
    own=draft.get('selfChampionId') or ev.get('heroId');stats=hero_stats(own)
    header=dict(ev,heroId=own,hero=stats.get('name') or ev.get('hero'))
    roles=stats.get('classes') or []
    subtitle='选择英雄 · 海克斯大乱斗'
    if roles:
        role=roles[0]
        subtitle=ROLE_LABELS.get(role['role'],role['role'])+f"第 {role['rank']} 名（共 {role['total']} 位）· 按整体胜率"
    ui.header(c,header,subtitle,art=True,art_height=64)
    c.text(20,75,data.percent(stats.get('wr')),30,ui.IVORY,True)
    c.text(340,75,rank_value(stats),30,ui.BRASS,True,right=True,numeric=True)
    c.text(20,108,'整体胜率 · '+data.games(stats.get('games')),11,ui.MUTED)
    c.text(340,108,'全英雄位次 · '+population_label(stats),11,ui.MUTED,right=True)
    c.line(130)

    compact = c.scale < .6
    c.text(20,141,'队伍已选',14,ui.BRASS,True)
    c.text(340,137 if compact else 144,'头像旁为全英雄位次',10,ui.MUTED,True,right=True)
    team=(draft.get('team') or [])[:5]
    portrait_size = 26 if compact else 32
    for i,member in enumerate(team):
        x=20+i*65
        identifier=member.get('championId')
        is_self=member.get('isSelf',False)
        c.text(x+63,162,f'{i+1}楼',10,ui.BRASS if is_self else ui.QUIET,right=True)
        if identifier:
            s=hero_stats(identifier)
            c.icon('hero',identifier,x,162,portrait_size)
            c.text(x+63,179,rank_value(s),15,ui.BRASS,True,right=True,numeric=True)
            c.text(x,198,s.get('name') or '待收录',11,ui.IVORY,True,max_width=61)
            c.text(x,221 if compact else 217,data.percent(s.get('wr')),14,ui.BRASS if is_self else ui.IVORY,True)
        else:
            c.rect((x,162,x+portrait_size-1,161+portrait_size),fill=ui.RAISED,radius=3,outline=ui.RULE)
            c.text(x,198,'待选',11,ui.QUIET)
    if not team:c.text(20,175,'等待客户端确认队伍',13,ui.MUTED)
    c.line(236)

    bench=[identifier for identifier in draft.get('bench') or () if identifier]
    from draft_attached import bench_leader
    first = bench_leader(bench)
    total=draft_page_count(draft)
    page=int(ev.get('pageIndex') or 0)%total
    start=page*BENCH_PAGE_SIZE
    c.text(20,249,'备选席',14,ui.BRASS,True)
    if bench:c.text(74,252,f'{len(bench)} 位 · 从左到右',10,ui.MUTED)
    c.text(250,251,'胜率',11,ui.MUTED,True,right=True)
    c.text(340,251,'全英雄位次',11,ui.MUTED,True,right=True)
    for i,identifier in enumerate(bench[start:start+BENCH_PAGE_SIZE]):
        y=280+i*39;s=hero_stats(identifier)
        if identifier == first:
            c.rect((15,y-2,345,y+35),fill=(35,31,21,255),outline=ui.BRASS,radius=6)
        c.text(31,y+11,f'{start+i+1:02d}',11,ui.MUTED,right=True,numeric=True)
        c.icon('hero',identifier,39,y,32)
        c.text(80,y+1,s.get('name') or '待收录',14,ui.IVORY,True,max_width=119)
        c.text(80,y+21,class_label(s) or '分类待补充',10,ui.MUTED,max_width=119)
        c.text(250,y+2,data.percent(s.get('wr')),18,ui.IVORY,True,right=True)
        c.text(340,y+2,rank_value(s),21,ui.BRASS,True,right=True,numeric=True)
        c.text(340,y+23,population_label(s),10,ui.QUIET,right=True)
    if not bench:c.text(20,281,'当前没有可用的备选英雄',13,ui.MUTED)
    c.line(676)
    ui.key_hint(c,ev,686,'展开玩法')
    if total>1:c.text(340,692,f'{page+1} / {total}  ·  Ctrl+Alt+J / L 翻页',10,ui.MUTED,right=True)
    return c.finish()

def pending_superfan_reward(ev):
    level=ev.get('level')
    return (ev.get('headliner') or {}).get('id')=='superfans' and isinstance(level,(int,float)) and 15<=level<21


def death_sheet(ev,scale=1):
    level=ev.get('level');post=isinstance(level,(int,float)) and level>=15
    complete=(ev.get('heldCoverage') or {}).get('ordinarySelectionsComplete') is True
    if (post or complete) and not pending_superfan_reward(ev) and ready(ev):return guide_sheet(ev,scale)
    if (post or complete) and not pending_superfan_reward(ev):
        ui.CAPTURE_METRICS.append({'size':[1,1],'bounds':[]})
        if len(ui.CAPTURE_METRICS)>24:del ui.CAPTURE_METRICS[:-24]
        return Image.new('RGBA',(1,1),(0,0,0,0))
    c=ui.Canvas(WIDTH,HEIGHT,scale);ui.header(c,ev,'阵亡 · 后续选择参考')
    upcoming=next((n for n in (3,7,11,15) if not isinstance(level,(int,float)) or n>level),None)
    c.display(20,103,'每档两个备选',20,ui.BRASS,max_width=320)
    hint='21级 · 超级粉丝额外强化' if pending_superfan_reward(ev) else f'下一普通节点 {upcoming}级 · 下一档品阶未知' if upcoming else '领取进度未确认'
    c.text(20,139,hint,11,ui.MUTED,max_width=320)
    tier_rows(c,ev,177,2)
    footer(c,ev);return c.finish()

def loading_targets(c,ev,y=375,per_tier=3):
    """Small ordered shortlists; the advisor already filters and ranks each tier."""
    ranked=(ev.get('winrate') or {}).get('topRanked') or {}
    for tier,label in data.TIERS.items():
        rows=((ranked.get(tier) or {}).get('rows') or [])[:per_tier]
        c.text(20,y,label,12,ui.RARITY[tier],True)
        if tier=='silver':c.text(340,y,'同档差',10,ui.MUTED,right=True)
        if not rows:c.text(20,y+22,'统计待补充',12,ui.MUTED)
        for index,row in enumerate(rows):
            yy=y+20+index*22
            c.icon('aug',row.get('id'),20,yy,18)
            unlock=(row.get('availability') or {}).get('kind')=='progression-unlock'
            delta=row.get('deltaTierMean')
            color=ui.POS if data.number(delta) and delta>0 else ui.NEG if data.number(delta) and delta<0 else ui.MUTED
            value=data.points(delta)+'pt' if data.number(delta) else '—'
            space=340-47-c.text_width(value,12,bold=True)-10
            if unlock:
                space-=c.text_width('需解锁',10)+8
            name=fit_label(row.get('name') or '待补充',space,lambda label: c.text_width(label,12,bold=True),
                           rune_id=row.get('id'))
            c.text(47,yy+2,name,12,ui.IVORY,True)
            if unlock:
                c.text(47+c.text_width(name,12,bold=True)+8,yy+3,'需解锁',10,ui.MUTED)
            c.text(340,yy+2,value,12,color,True,right=True)
        y+=90
    return y


def loading_sheet(ev,scale=1):
    if not ui.hero_identity(ev)[1]:return ui.loading_sheet(ev,scale)
    c=ui.Canvas(WIDTH,HEIGHT,scale);ui.header(c,ev,'加载 · 本局开局准备',art=True)
    stats=hero_stats(ev.get('heroId'))
    c.text(20,102,data.percent(stats.get('wr')),32,ui.IVORY,True)
    c.text(340,108,f"全英雄 {stats.get('rank','—')}/{stats.get('total','—')}",12,ui.BRASS,right=True)
    event=ui.regional_sample(ev)
    label='历史整体胜率' if event and event['sampleGap'] else '海斗整体胜率'
    c.text(20,146,label+' · '+data.games(stats.get('games')),11,ui.MUTED,max_width=320)
    if event and event['active'] and event.get('openingTier')=='prismatic':
        c.text(20,165,'国服活动首轮棱彩 · 命令行除外',11,ui.BRASS,max_width=320)
    if ready(ev):
        guide=ev.get('strategy') or {}
        title=fit_label(ui.clean_strategy_title(guide,ui.hero_identity(ev)[0]),320,
                        lambda label: c.text_width(label,17,True))
        c.text(20,190,title,17,ui.IVORY,True)
        y=225
        for note in (guide.get('ops') or [])[:2]:y+=c.wrap(20,y,note,13,ui.MUTED,lines=2,line_height=19)+15
        ui.source_line(c,guide,349)
    else:
        c.text(20,193,'玩法资料待补充',16,ui.BRASS,True)
        c.wrap(20,228,'先看各档统计，进入对局后可按键查看完整参考。',13,ui.MUTED,lines=2)
    loading_targets(c,ev)
    footer(c,ev);return c.finish()

def size_for(mode,ev):
    if mode=='draft':return WIDTH,HEIGHT
    if mode=='strategy':return WIDTH,HEIGHT
    if mode=='death':
        level=ev.get('level')
        if ((isinstance(level,(int,float)) and level>=15) or (ev.get('heldCoverage') or {}).get('ordinarySelectionsComplete')) and not ready(ev) and not pending_superfan_reward(ev):return 1,1
        return WIDTH,HEIGHT
    if mode=='loading':return (WIDTH,HEIGHT) if ui.hero_identity(ev)[1] else (WIDTH,112)
    return ui.size_for(mode,ev)
