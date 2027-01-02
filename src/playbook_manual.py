"""Single landscape reference sheet for the in-game ~ key and the round entry."""

from PIL import Image, ImageDraw

from champion_titles import champion_title
from draft_attached import _strip
from game_playbook import _Buttons, _Section as _PlaybookSection, _chevron, _distinct_runes, _gear_icon, _mark_owned, _wrapped, route_snapshot
from player_overview import hero_stats
from route_progress import bought_slots, credit_label, held_rate, primary_rune_id
from single_line import fit_label
from tab_banner import _name_lines
import panel_tactical as ui


WIDTH, HEIGHT = 1520, 776
GEAR_TOP, LINES_PER_PAGE = 586, 10
GOLD, DIM, TEAL, LINE = '#e9cd94', '#a2b8c1', '#80dec7', '#253f49'
CORE_ICON, BACKUP_ICON = 54, 44
OWNED_TEXT = '#9da9ad'


class _Section(_PlaybookSection):
    def rect(self,box,fill=ui.RAISED,radius=8,outline=None):
        # Square corners use the same inclusive physical edges. A thick outlined
        # polygon would allocate a full-sheet mask even for a small rune row.
        if radius==0 and outline is not None and self.s(1)>1:
            self.draw.rectangle(tuple(map(self.s,box)),fill=fill,outline=outline,width=self.s(1))
            return
        super().rect(box,fill,radius,outline)


def _byline(c, value, room, size):
    """Fit the author in the same tab as the title."""
    if value:
        for fs in range(size, 13, -1):
            face = c.text_font(fs, False, False, value)
            span = face.getlength(value)
            if span <= c.s(room):
                return face, span/2
    return None


def _disc(c, kind, ident, x, y, size, edge=GOLD):
    d = c.s(size)
    pos = c.s(x), c.s(y)
    art = ui.icon(kind, ident, d)
    c.draw.ellipse((pos[0]-2, pos[1]-2, pos[0]+d+1, pos[1]+d+1), fill='#021018', outline=edge,
                   width=max(1,c.s(2)))
    if art is not None:
        mask = Image.new('L', art.size)
        ImageDraw.Draw(mask).ellipse((0, 0, d-1, d-1), fill=255)
        c.image.paste(Image.alpha_composite(Image.new('RGBA',art.size,'#021018'),art), pos, mask)


def _tab_edges(n,scale):
    # Round the two outer edges first. Rounding each half pixel separately can
    # produce alternating widths two pixels apart.
    left,right=round(2*scale),round((WIDTH-2)*scale)
    return [left+round((right-left)*j/n) for j in range(n+1)]


def _header(c, p, index, route, stats, held, buttons):
    hero = route['heroId']
    c.rect((2, 2, WIDTH-3, 117), '#071c27', 0)
    splash = _strip(hero, c.s(795), c.s(115), True, False)
    if splash:
        c.image.alpha_composite(splash, (c.s(657), c.s(2)))
    _disc(c, 'hero', hero, 31, 19, 80)
    title = champion_title(hero, route.get('hero',''))
    c.display(134,24,title,32,ui.IVORY,max_width=218)
    c.text(134,74,f"{route.get('hero','')}　·　{len(p.routes)} 套玩法",18,DIM,max_width=220)
    wr, games = stats.get('wr'), stats.get('games')
    values = [('英雄胜率',f'{wr:.1%}' if wr is not None else '—'),
              ('胜率位次',f"{stats['rank']} / {stats['total']}" if stats.get('rank') and stats.get('total') else '—'),
              ('登场场次',f'{games/10000:.1f} 万场' if games and games>=10000 else f'{games:,} 场' if games else '—')]
    for j,(label,value) in enumerate(values):
        x=372+169*j
        c.rect((x,30,x+1,88),LINE,0)
        c.text(x+28,31,label,17,DIM)
        c.text(x+28,58,value,26,TEAL if j==0 else GOLD,True,numeric=j<2)
    c.text(1438,49,'松开 ~ 收起' if held else '~ 或 Esc 收起',19,ui.IVORY,right=True)
    ui.dismiss_glyph(c.image,tuple(c.s(v) for v in (1452,35,1499,82)))
    buttons['dismiss']=(1452,35,1499,82)
    c.rect((2,118,WIDTH-3,213),'#02111b',0)
    n=len(p.routes)
    # Share adjacent edges with the hit map, including at fractional DPI.
    edges=[v/c.scale for v in _tab_edges(n,c.scale)]
    for j,entry in enumerate(p.routes):
        x,right=edges[j:j+2]
        current=j==index
        if current:
            c.rect((x,119,right-1,212),'#182e38',0)
            c.rect((x,210,right-1,213),GOLD,0)
        if j:
            c.rect((x,120,x+1,212),LINE,0)
        room=right-x-84
        credit=credit_label(entry)
        face=_byline(c,credit,room,16)
        if credit and not face:
            credit=fit_label(credit,room,lambda text:c.text_width(text,14))
            face=_byline(c,credit,room,14)
        title=' '.join((entry.get('title') or '').split())
        size=21
        while size>17 and c.text_width(title,size,True)>room:
            size-=1
        title=fit_label(title,room,lambda text:c.text_width(text,size,True))
        font=c.text_font(size,True,False,title)
        title_h=font.getbbox(title,anchor='lt')[3]/c.scale
        text_w=max(c.text_width(title,size,True),2*face[1]/c.scale if face else 0)
        icon_x=(x+right-58-text_w)/2
        _disc(c,'aug',primary_rune_id(entry),icon_x,143.5,45)
        center=icon_x+58+text_w/2
        credit_h=0
        if face:
            _,top,_,bottom=face[0].getbbox(credit)
            credit_h=(bottom-top)/c.scale
        line_top=166-(title_h+(7+credit_h if face else 0))/2
        c.text(center-c.text_width(title,size,True)/2,line_top,title,size,GOLD if current else ui.IVORY,True)
        if face:
            ui.draw_credit(c.draw,(c.s(center),c.s(line_top+title_h+7+credit_h/2)),credit,face[0])
        buttons['route-'+str(j)]=(x,120,right,214)
    for y in (118,214):
        c.rect((2,y,WIDTH-3,y+1),'#766341',0)
    c.rect((819,216,820,HEIGHT-3),LINE,0)


def _heading(c,x,y,title,right,hint=''):
    c.display(x,y,title,23,GOLD)
    end=right
    if hint:
        c.text(right,y+4,hint,16,DIM,right=True)
        end-=c.text_width(hint,16)+16
    start=x+max(len(title)*23,c.text_width(title,23,True))+15
    if end>start:
        c.draw.line((c.s(start),c.s(y+12),c.s(end),c.s(y+12)),fill='#534d38',width=max(1,c.s(1)))


def _section(c, x, y, right, name, key, buttons, hint='', *, paging=False):
    _heading(c,x,y,name,1270 if paging else right-40,hint)
    ui.dismiss_glyph(c.image, tuple(c.s(v) for v in (right-28,y-2,right,y+26)))
    buttons['dismiss-'+key]=(right-28,y-2,right,y+26)


def _reading(c, right, center, rate, base):
    """Stack the rate and its difference so the name never competes with PT."""
    if rate is None:
        c.text(right,center-8,'暂无数据',16,DIM,right=True)
        return '暂无样本'
    wr,games,low=rate
    c.text(right,center-21,f'{wr:.1%}',21,'#e4ecea',True,right=True)
    note=f'{wr:.1%} · {games:,} 场'
    if low or base is None:
        c.text(right,center+5,'样本少' if low else '—',15,ui.BRASS if low else DIM,right=True)
        return note+(' · 样本不足' if low else '')
    delta=round((wr-base)*100,1)
    number=f'{delta:+.1f}' if delta else '0.0'
    color=TEAL if delta>0 else '#ff9a89' if delta<0 else DIM
    c.text(right-c.text_width('PT',14,True)-4,center+5,number,17,color,True,right=True)
    c.text(right,center+7,'PT',14,color,True,right=True)
    return note+f' · 较英雄平均 {number} PT'


def _runes(c, p, route, stats, snapshot, topics, buttons, tips):
    core, backup = _distinct_runes(route)
    readings = snapshot.get('ha', {}).get(str(route['heroId']), {})
    base = stats.get('wr')
    if type(base) not in (float,int) or not 0 <= base <= 1 or not stats.get('games'):
        base = None
    if not core and not backup:
        return
    _section(c,30,238,790,'核心符文','runes',buttons,'持有胜率与英雄平均之差　1 PT = 1 个百分点')
    if backup:
        _heading(c,30,448,'备选符文',789)
    for rows,is_core in ((core[:4],True),(backup[:8],False)):
        for i,rune in enumerate(rows):
            x = 30+(i%2)*386
            y = 277+i//2*81 if is_core else 485+i//2*68
            h = 74 if is_core else 64
            center=y+h/2
            rid=rune['id']
            owned=rid in p.held
            if is_core:
                c.rect((x,y,x+373,y+h),'#0b202b' if not owned else '#0c1b24',0,LINE)
            else:
                c.draw.line((c.s(x),c.s(y+h),c.s(x+373),c.s(y+h)),fill=LINE,width=max(1,c.s(1)))
            d=CORE_ICON if is_core else BACKUP_ICON
            tier=rune.get('tier')
            left=x+12 if is_core else x+17
            top=center-d/2
            _disc(c,'aug',rid,left,top,d,ui.RARITY.get(tier,ui.BRASS))
            if owned:
                _mark_owned(c,left,top,d,circle=True,grayed=True)
            start=x+80
            if rid in topics:
                _chevron(c,start+3,center,1,TEAL,6)
                buttons['insight-'+str(rid)]=(x,y,x+373,y+h)
                start+=16
            room=x+260-start
            size=21 if is_core else 19
            label=rune['name']
            while size>16 and c.text_width(label,size,True)>room:
                size-=1
            lines=None
            if is_core and c.text_width(label,size,True)>room:
                try:
                    lines=_name_lines(label,18,room,True)
                except ValueError:
                    pass
            tint=OWNED_TEXT if owned else ui.IVORY
            if lines:
                for j,line in enumerate(lines):
                    c.text(start,center-22+j*26,line,18,tint,True)
            else:
                name=fit_label(label,room,lambda text:c.text_width(text,size,True),rune_id=rid)
                kind={'gold':'金色','prismatic':'棱彩','silver':'银色'}.get(tier,'') if is_core else ''
                height=c.text_font(size,True,False,name).getbbox(name,anchor='lt')[3]/c.scale
                c.text(start,center-(height+(23 if kind else 0))/2,name,size,tint,True)
                if kind:
                    c.text(start,center+6,kind,15,OWNED_TEXT if owned else ui.RARITY[tier])
            rate=held_rate(readings.get(str(rid)),snapshot.get('meta',{}))
            detail=_reading(c,x+359,center,rate,base)
            if owned:
                detail='已持有 · '+detail
            tips.append(((x,y,x+373,y+h),label,detail,rune.get('description') or ''))


def _paragraph_pages(c, paragraphs, size=21):
    """Keep a complete step together whenever it fits in the body."""
    pages=[[]]
    for paragraph in paragraphs:
        lines=_wrapped(paragraph,636,size,c.scale)
        color='#f0b986' if paragraph.startswith(('不适用时机','限制　')) else ui.IVORY
        if pages[-1] and len(pages[-1])+len(lines)>LINES_PER_PAGE:
            pages.append([])
        for line in lines:
            if len(pages[-1])>=LINES_PER_PAGE:
                pages.append([])
            pages[-1].append((line,color,size))
    return pages


def _insights(route, records, patch, meta):
    """Only consume reviewed records supplied by the client, never review files."""
    if not records or not patch or patch!=meta.get('patch') or meta.get('mode')!='normal':
        return {}
    scopes={'rune':(None,None),'heroRune':(route['heroId'],None),
            'routeRune':(route['heroId'],route['id'])}
    runes={r['id']:r['name'] for group in _distinct_runes(route) for r in group}
    candidates={}
    for row in records:
        if not isinstance(row,dict) or row.get('schema')!='hextech-rune-insight/v1':
            continue
        rid,topic,scope=row.get('runeId'),row.get('topic'),row.get('scope')
        if (not row.get('id') or type(rid) is not int or rid not in runes or not isinstance(topic,str) or not topic.strip()
                or not isinstance(scope,str) or scopes.get(scope)!=(row.get('heroId'),row.get('routeId'))
                or row.get('mode')!='normal' or row.get('patch')!=patch
                or row.get('status') not in ('verified','conflict')):
            continue
        candidates.setdefault((rid,topic),{}).setdefault(scope,[]).append(row)
    result={}
    for (rid,_),groups in candidates.items():
        scope=next(s for s in reversed(scopes) if s in groups)
        rows=groups[scope]
        first=rows[0]
        # Conflicting route-specific advice cannot fall back to a generic claim.
        if any(r['status']!='verified' or not isinstance(r.get('review'),dict)
               or not all(r['review'].get(k) for k in ('reviewer','date','basis'))
               or not isinstance(r.get('evidence'),list) or not r['evidence']
               or any(r.get(k)!=first.get(k) for k in ('conditions','limits','conclusion'))
               for r in rows):
            continue
        if (not _valid_text(first.get('conclusion'),40) or not _valid_text(first.get('detail'),160)
                or any(not isinstance(first.get(k),list) or not all(_valid_text(s,100) for s in first[k])
                       for k in ('conditions','limits'))):
            continue
        sources=[e for r in rows for e in r['evidence']]
        if not all(isinstance(e,dict) and _valid_text(e.get('author'),32)
                   and ((e.get('kind')=='video' and e.get('bvid') and e.get('url') and e.get('at'))
                        or (e.get('kind')=='document' and e.get('locator') and (e.get('url') or e.get('archive'))))
                   for e in sources):
            continue
        label={'rune':'通用','heroRune':'本英雄','routeRune':'本套路'}[scope]
        parts=[f"{runes[rid]}　·　{label}　·　{patch}"]
        parts.extend('条件　'+s for s in first['conditions'])
        parts.append(first['conclusion'])
        parts.extend('限制　'+s for s in first['limits'])
        parts.extend(dict.fromkeys('来源　@'+e['author'].lstrip('@＠') for e in sources))
        parts.append(first['detail'])
        result.setdefault(rid,[]).append(parts)
    return result


def _valid_text(text,limit):
    return isinstance(text,str) and 0<len(text.strip())<=limit and text.isprintable()


def _topic_pages(c,topics):
    """Keep scope, conditions, conclusion, exceptions and attribution together."""
    pages={}
    for rid,entries in topics.items():
        for entry in entries:
            for size in (21,19,18):
                first=_paragraph_pages(c,entry[:-1],size)
                if len(first)==1:
                    detail=_paragraph_pages(c,entry[-1:],size)[0]
                    if len(first[0])+len(detail)<=LINES_PER_PAGE:
                        first[0].extend(detail)
                    else:
                        first.extend(_paragraph_pages(c,(entry[0],entry[-1]),size))
                    pages.setdefault(rid,[]).extend(first)
                    break
            # A condition too long to fit even at the minimum size stays off the HUD.
    return pages


def _tactics(c, route, buttons, page, topics):
    if topics:
        pages=topics
        _section(c,850,238,1490,'符文洞察','play',buttons,paging=len(pages)>1)
        buttons['insight-back']=buttons.pop('dismiss-play')
    else:
        how=route.get('how') or route.get('summary')
        avoid=route.get('avoid')
        steps=[s for s in dict.fromkeys(route.get('steps') or ()) if s and s!=how
               and not s.startswith('备选符文：') and not (avoid and s.endswith(avoid))]
        paragraphs=[text for text in (how,'不适用时机　'+avoid if avoid else '') if text]
        paragraphs.extend(f'{i}. {text}' for i,text in enumerate(steps,1))
        if not paragraphs:
            return
        pages=_paragraph_pages(c,paragraphs)
        _section(c,850,238,1490,'玩法思路','play',buttons,paging=len(pages)>1)
    buttons.detail_pages=len(pages)
    page %= buttons.detail_pages
    for j,(text,color,size) in enumerate(pages[page]):
        c.text(850,282+j*30,text,size,color)
    if buttons.detail_pages>1:
        c.centered(1365,244,f'{page+1} / {buttons.detail_pages}',18,DIM)
        for x,direction,key in ((1305,-1,'detail-prev'),(1425,1,'detail-next')):
            _chevron(c,x,254,direction,GOLD,8)
            buttons[key]=(x-18,234,x+18,273)


def _equipment(c, p, route, buttons, tips):
    gear=route.get('items') or ()
    other=route.get('itemAlternatives') or ()
    if not gear and not other:
        return
    # A single copy earns one check, even if it also appears among alternatives.
    gear,other=gear[:6],other[:6]
    slots=bought_slots([*gear,*other],p.inventory)
    hint='' if slots is None or not gear else f'已购 {sum(i<len(gear) for i in slots)} / {len(gear)}'
    _section(c,850,GEAR_TOP,1490,'装备参考','items',buttons,hint)
    for row,items in enumerate((gear,other)):
        if not items:
            continue
        y=GEAR_TOP+36+row*67
        c.text(850,y+17,'备选装备' if row else '核心装备',18,DIM)
        for j,item in enumerate(items):
            x=950+j*68
            if ui.icon('item',item['id'],c.s(55)) is not None:
                _gear_icon(c,item,x,y,55)
            else:
                # Preserve the slot and readable name when only artwork is missing.
                for k,line in enumerate(_wrapped(item['name'],53,16,c.scale)[:2]):
                    c.centered(x+27,y+6+k*20,line,16,ui.IVORY)
            slot=j+(len(gear) if row else 0)
            owned=slots is not None and slot in slots
            if owned:
                _mark_owned(c,x,y,55,grayed=True)
            note='背包未确认' if slots is None else '已购' if owned else '未购'
            tips.append(((x,y,x+55,y+55),item['name'],note,''))


def render_manual(progress, index, width, limit, *, page=0, hidden=(), held=False, hover=None,
                  insight=None, insight_patch=None):
    route=progress.route(index)
    stats=hero_stats(route['heroId'])
    snapshot=route_snapshot()
    topics={} if 'play' in hidden or 'runes' in hidden else _insights(
        route,progress.insights,insight_patch,snapshot.get('meta',{}))
    scale=min(width/WIDTH,limit/HEIGHT)
    # At 1080p draw at the target pixel size. Keep the supersampled path
    # for smaller viewports where the helper text needs subpixel detail.
    c=_Section(WIDTH,HEIGHT,scale if scale>=.94 else 1)
    topics=_topic_pages(c,topics)
    c.rect((0,0,WIDTH-1,HEIGHT-1),'#04151f',0,'#ad9054')
    buttons=_Buttons()
    tips=[]
    _header(c,progress,index,route,stats,held,buttons)
    if 'runes' not in hidden:
        _runes(c,progress,route,stats,snapshot,topics,buttons,tips)
    if 'items' not in hidden:
        _equipment(c,progress,route,buttons,tips)
    if 'play' not in hidden:
        _tactics(c,route,buttons,page,topics.get(insight))
    if insight not in topics and hover is not None and 0<=hover<len(tips):
        (x,y,_,_),name,note,desc=tips[hover]
        lines=_wrapped(note,460,18,c.scale)+(_wrapped(desc,460,18,c.scale) if desc else [])
        h=56+26*len(lines)
        x=min(x,WIDTH-510)
        y=max(5,y-h-7)
        c.rect((x,y,x+500,y+h),'#01101b',0,ui.BRASS)
        c.text(x+18,y+12,name,20,GOLD,True,max_width=465)
        for j,line in enumerate(lines):
            c.text(x+18,y+47+26*j,line,18,DIM)
    def physical(box):
        return tuple(round(v*scale) for v in box)
    for key in buttons:
        buttons[key]=physical(buttons[key])
    # Small sheets are rendered at 1x and downsampled. Partition hit targets
    # directly at the final resolution so the scaled edges still meet.
    if scale!=c.scale:
        edges=_tab_edges(len(progress.routes),scale)
        for j,(left,right) in enumerate(zip(edges,edges[1:])):
            key='route-'+str(j)
            _,top,_,bottom=buttons[key]
            buttons[key]=(left,top,right,bottom)
    buttons.tips=[physical(tip[0]) for tip in tips]
    size=(round(WIDTH*scale),round(HEIGHT*scale))
    image=c.image if c.image.size==size else c.image.resize(size,Image.Resampling.LANCZOS)
    image.info['playbook_manual']=True
    return image,buttons

