"""Native, event-driven tactical sheets. Drawing only: no network or game input."""
import json
import math
import os
import re
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps
import panel_design as data
from match_headliner import label as headliner_label
from data_snapshot import regional_window_status, statistics_coverage

INK=(9,20,27,252)
RAISED=(13,31,41,255)
RULE=(70,65,46,255)
IVORY=(240,230,210,255)
MUTED=(187,181,164,255)
QUIET=(166,164,148,255)
CYAN=(98,202,211,255)
CREDIT_NAME='#9ed7e2'
CREDIT_PREFIX='#d8d3c3'
BRASS=(200,170,110,255)
POS=(164,214,178,255)
NEG=(235,168,160,255)
RARITY={'silver':(189,208,223,255),'gold':(222,193,129,255),'prismatic':(203,178,230,255)}
# The former paper surface is now the selected inlaid Hextech surface.
PAPER=(15,37,49,255)
PAPER_INK=IVORY
PAPER_MUTED=MUTED
PAPER_POS=POS
PAPER_NEG=NEG
POPUP_WIDTH,POPUP_HEIGHT=360,656
GUIDE_WIDTH=480
CAPTURE_METRICS=[]


def asset_root():return Path(data.ASSETS)


@lru_cache(maxsize=1)
def asset_index():
    path=Path(os.environ.get('LOL_ASSET_INDEX',str(asset_root().parent.parent/'mvp'/'data'/'strategy-assets.json')))
    try:return json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError):return {}


def exact_asset(kind,name):
    row=(asset_index().get(kind) or {}).get(name) or {}
    return row.get('id') if row.get('status')=='unique' else None


def item_strip(canvas, items, x, y, width, *, max_size=32, centered=False):
    """Lay out equipment using its artwork in purchase order."""
    identifiers = [item.get('id') if isinstance(item, dict) else exact_asset('items', item)
                   for item in items]
    identifiers = [identifier for identifier in identifiers if type(identifier) is int and identifier > 0]
    if not identifiers:
        return
    gap = 6
    size = max(1, min(max_size, int((width - gap*(len(identifiers)-1)) / len(identifiers))))
    if centered:
        x += (width - size*len(identifiers) - gap*(len(identifiers)-1))/2
    for identifier in identifiers:
        canvas.icon('item', identifier, x, y, size)
        x += size + gap


@lru_cache(maxsize=1)
def serif_map():
    p=Path(os.environ.get('LOL_FONT_INDEX',str(asset_root()/'font'/'serif-index.json')))
    try:return json.loads(p.read_text(encoding='utf-8'))
    except (OSError,ValueError):return {}


@lru_cache(maxsize=256)
def font_file(path,size):
    try:return ImageFont.truetype(str(path),max(9,size))
    except OSError:return ImageFont.truetype('C:/Windows/Fonts/msyh.ttc',max(9,size))


def font(size,bold=False,numeric=False,text=''):
    if numeric or not re.search(r'[^\x00-\xff]',text):
        native=Path(os.environ.get('LOL_NATIVE_FONT_ROOT',str(asset_root()/'font')))
        name=('BeaufortforLOL-Bold.ttf' if bold else 'BeaufortforLOL-Regular.ttf') if numeric else ('Spiegel_TT_Bold.ttf' if bold else 'Spiegel_TT_Regular.ttf')
        if (native/name).is_file():return font_file(native/name,size)
        return font_file(asset_root()/'font'/f'HankenGrotesk-{600 if bold else 400}.woff2',size)
    return font_file('C:/Windows/Fonts/msyhbd.ttc' if bold else 'C:/Windows/Fonts/msyh.ttc',size)


def draw_credit(draw, center, label, face, name_color=CREDIT_NAME, stroke=1):
    """Align the whole byline once. Tint the handle, including its @ sign."""
    prefix, marker, name = label.partition('@')
    left, top, right, bottom = face.getbbox(label)
    x = center[0] - (left+right)//2
    y = center[1] - (top+bottom)//2
    style = dict(font=face, stroke_width=stroke, stroke_fill='#020a10')
    draw.text((x, y), prefix, fill=CREDIT_PREFIX, **style)
    if marker:
        draw.text((x+round(face.getlength(prefix)), y), marker+name, fill=name_color, **style)


def icon(kind,identifier,size):
    path = data.icon_path(kind, identifier, asset_root()/kind/(str(identifier)+'.png'))
    return _icon(path,identifier,size)


@lru_cache(maxsize=160)
def _icon(path,identifier,size):
    if not isinstance(identifier,int) or isinstance(identifier,bool) or not 0<identifier<2**31:return None
    try:
        with Image.open(path) as source:
            if max(source.size)>4096:return None
            image=ImageOps.fit(source.convert('RGBA'),(size,size),method=Image.Resampling.LANCZOS)
        mask=Image.new('L',(size,size));ImageDraw.Draw(mask).rounded_rectangle((0,0,size-1,size-1),radius=max(3,size//7),fill=255)
        # Preserve the PNG's alpha: hidden RGB in transparent texels is not art.
        image.putalpha(ImageChops.multiply(image.getchannel('A'),mask));return image
    except (OSError,ValueError):return None


icon.cache_clear = _icon.cache_clear


@lru_cache(maxsize=20)
def splash(identifier,width,height):
    if not isinstance(identifier,int) or isinstance(identifier,bool):return None
    try:
        with Image.open(asset_root()/'splash'/(str(identifier)+'.jpg')) as source:
            image=ImageOps.fit(source.convert('RGBA'),(width,height),method=Image.Resampling.LANCZOS,centering=(.58,.35))
        # A reading veil over genuine art, not decorative blur/glow.
        veil=Image.new('RGBA',image.size);d=ImageDraw.Draw(veil)
        for x in range(width):
            alpha=round(250-(x/max(1,width-1))*155)
            d.line((x,0,x,height),fill=(*INK[:3],alpha))
        return Image.alpha_composite(image,veil)
    except OSError:return None


class Canvas:
    def __init__(self,width,height,scale):
        self.w,self.h=width,height
        self.scale=max(.45,min(float(scale),4))
        self.image=Image.new('RGBA',(self.s(width),self.s(height)),(0,0,0,0))
        self.draw=ImageDraw.Draw(self.image)
        self.draw.polygon(self.corners((0,0,width-1,height-1),10),fill=INK,outline=BRASS,width=max(1,self.s(1)))
        self.draw.polygon(self.corners((3,3,width-4,height-4),8),outline=RULE,width=max(1,self.s(1)))
        self.bounds=[]

    def s(self,x):return round(x*self.scale)

    def corners(self,box,cut=6):
        l,t,r,b=box;cut=min(cut,(r-l)/3,(b-t)/3)
        return [(self.s(x),self.s(y)) for x,y in ((l+cut,t),(r-cut,t),(r,t+cut),(r,b-cut),(r-cut,b),(l+cut,b),(l,b-cut),(l,t+cut))]

    def rect(self,box,fill=RAISED,radius=8,outline=None):
        self.draw.polygon(self.corners(box,min(6,radius)),fill=fill,outline=outline,width=max(1,self.s(1)))

    def line(self,y,x=20,right=None):
        self.draw.line((self.s(x),self.s(y),self.s(self.w-20 if right is None else right),self.s(y)),fill=RULE,width=max(1,self.s(1)))

    def text_font(self,size,bold,numeric,value):
        return font(self.s(size),bold,numeric,value)

    def text_width(self,text,size,bold=False,numeric=False):
        f=self.text_font(size,bold,numeric,str(text));return self.draw.textlength(str(text),font=f)/self.scale

    def text(self,x,y,text,size=12,color=IVORY,bold=False,right=False,max_width=None,numeric=False,*,stroke=0,stroke_fill=None):
        value=str(text if text is not None else '—')[:512]
        f=self.text_font(size,bold,numeric,value)
        if max_width:
            while len(value)>1 and self.draw.textlength(value,font=f)>self.s(max_width):value=value[:-2]+'…'
        px=self.s(x)-(self.draw.textlength(value,font=f) if right else 0)
        weight=self.s(stroke)
        self.draw.text((px,self.s(y)),value,font=f,fill=color,anchor='lt',stroke_width=weight,stroke_fill=stroke_fill)
        box=self.draw.textbbox((px,self.s(y)),value,font=f,anchor='lt',stroke_width=weight)
        self.bounds.append({'text':value,'box':[round(a/self.scale,2) for a in box]})
        return value

    def display(self,x,y,text,size=20,color=IVORY,max_width=None):
        value=str(text or '英雄待识别')[:96];mapping=serif_map()
        if any(ord(ch)>255 and str(ord(ch)) not in mapping for ch in value):
            return self.text(x,y,value,size,color,True,max_width=max_width)
        limit=self.w-20 if max_width is None else x+max_width
        for ch in value:
            path=asset_root()/'font'/mapping.get(str(ord(ch)),'HankenGrotesk-600.woff2')
            f=font_file(path,self.s(size));advance=self.draw.textlength(ch,font=f)/self.scale
            if x+advance>limit:
                self.text(x,y,'…',size,color);break
            self.draw.text((self.s(x),self.s(y)),ch,font=f,fill=color,anchor='lt')
            x+=advance

    def wrap(self,x,y,value,size=14,color=MUTED,width=None,lines=2,line_height=None,bold=False):
        value=str(value or '待补充')[:1600];width=width or self.w-x-20;line_height=line_height or size+6
        chunks=re.findall(r'[a-zA-Z0-9][a-zA-Z0-9 +:%./#-]*|.',value)
        result=[];row=''
        for token in chunks:
            # Long unbroken values still fit instead of drawing outside the panel.
            for ch in token:
                if self.text_width(row+ch,size,bold)>width and row:
                    carry=''
                    if ch in '，。；：！？、）》】」』…%％' or row[-1] in '（《【「『':
                        carry=row[-1];row=row[:-1]
                    if row:result.append(row)
                    row=carry
                row+=ch
        if row:result.append(row)
        if len(result)>lines:
            result=result[:lines]
            while result[-1] and self.text_width(result[-1]+'…',size,bold)>width:result[-1]=result[-1][:-1]
            result[-1]+='…'
        for i,line in enumerate(result):self.text(x,y+i*line_height,line,size,color,bold,max_width=width)
        return len(result)*line_height

    def icon(self,kind,identifier,x,y,size):
        image=icon(kind,identifier,self.s(size))
        if image is not None:self.image.alpha_composite(image,(self.s(x),self.s(y)))
        else:
            self.rect((x,y,x+size,y+size),fill=RAISED,radius=6,outline=RULE)
            self.draw.line((self.s(x+size*.32),self.s(y+size*.5),self.s(x+size*.68),self.s(y+size*.5)),fill=MUTED,width=max(1,self.s(1)))

    def finish(self):
        # Reapply an outer mask so splash imagery retains transparent corners.
        mask=Image.new('L',self.image.size);ImageDraw.Draw(mask).polygon(self.corners((0,0,self.w-1,self.h-1),10),fill=255)
        self.image.putalpha(Image.composite(self.image.getchannel('A'),Image.new('L',self.image.size),mask))
        CAPTURE_METRICS.append({'size':[self.w,self.h],'bounds':self.bounds})
        if len(CAPTURE_METRICS)>24:del CAPTURE_METRICS[:-24]
        return self.image


@lru_cache(maxsize=1)
def hero_ids():
    try:
        source=json.loads((asset_root().parent.parent/'mvp'/'data'/'champion-names.json').read_text(encoding='utf-8'))
        return {r['zh']:r['id'] for r in source.values()}
    except (OSError,ValueError):return {}


def hero_identity(ev):
    wr=ev.get('winrate') or {}
    name=ev.get('hero') or ev.get('heroName') or (wr.get('hero') or {}).get('name') or '英雄待识别'
    identifier=ev.get('heroId') or hero_ids().get(name)
    return name,identifier


def header(c,ev,mode,art=False,art_height=122):
    name,identifier=hero_identity(ev)
    if art:
        artwork=splash(identifier,c.s(c.w//2),c.s(art_height))
        if artwork:c.image.alpha_composite(artwork,(c.s(c.w//2),0))
    c.icon('hero',identifier,20,20,42)
    c.display(74,19,name,22,max_width=c.w-150)
    current=headliner_label(ev.get('headliner'))
    if ev.get('choiceReason')=='kda_bonus':mode='K/DA · 集卡奖励'
    elif current:mode=current+' · '+mode
    c.text(74,49,mode,12,MUTED,max_width=c.w-88)
    return name,identifier


def dismiss_glyph(image, bounds):
    """Paint the small dismiss mark inside the same rectangle used for input."""
    left,top,right,bottom = bounds
    center_x,center_y = (left+right)//2,(top+bottom)//2
    s = max(2, (bottom-top)//6)
    draw = ImageDraw.Draw(image)
    for direction in (-1,1):
        draw.line((center_x-s,center_y-direction*s,center_x+s,center_y+direction*s),
                  fill=IVORY,width=max(1,s//2))


def key_hint(c,ev,y,text='展开玩法'):
    label=ev.get('hotkeyLabel','Ctrl+Alt+K')
    width=c.text_width(label,11,True)+16
    c.rect((20,y,20+width,y+23),fill=RAISED,radius=4)
    c.text(28,y+5,label,11,IVORY,True)
    c.text(28+width,y+5,text,11,MUTED,max_width=c.w-width-50)


def older_build_sample(ev):
    meta=(ev.get('winrate') or {}).get('meta') or {}
    build=(ev.get('headliner') or {}).get('gameBuild')
    return statistics_coverage(meta,build)['status']=='waiting-for-build'


def regional_sample(ev):
    wr=ev.get('winrate') or {}
    meta=dict(wr.get('meta') or {})
    meta.setdefault('patch',wr.get('patch'))
    return regional_window_status(meta)


def sample_scope_text(ev):
    event=regional_sample(ev)
    theme=(ev.get('headliner') or {}).get('id')
    if event and event['active'] and theme in event.get('excludedHeadliners',()):
        return '本局首轮棱彩例外'
    if event and event['sampleGap']:
        return '待活动期样本' if event['active'] else '待活动后样本'
    return '待本机构建样本' if older_build_sample(ev) else '英雄全主题统计'


def provenance(c,ev,y):
    wr=ev.get('winrate') or {};meta=wr.get('meta') or {}
    stamp=str(meta.get('snapshotAt') or '')[5:10].replace('-','/')
    start=str((meta.get('window') or {}).get('start') or '')[5:10].replace('-','/')
    period=(start+'–'+stamp) if start and stamp else stamp
    label='版本累计·含热修' if meta.get('balanceScope')=='version-cumulative-mixed-builds' else '本期'
    previous_build=older_build_sample(ev)
    if previous_build:label='历史样本'
    event=regional_sample(ev)
    if event:
        label={'before':'活动前样本','mixed':'跨活动累计','during':'活动样本','after':'活动后样本'}.get(event['sampleScope'],label)
    note=label+'  '+str(wr.get('patch') or '版本待核')+(' / '+period if period else '')
    for row in wr.get('rows') or ():
        sample=(row.get('stat') or {}).get('sample') or {}
        if sample.get('previousGames') and ev.get('statisticsCurrent') is not False:
            window=sample.get('previousWindow') or {}
            dates=[str(window.get(k) or '')[5:10].replace('-','/') for k in ('start','end_exclusive')]
            note+=(' · 合用上期 ' if previous_build else ' · 可比上期 ')+sample['previousPatch']+' / '+'–'.join(dates)
            break
    c.text(20,y,note,10,QUIET,max_width=c.w-40)


def verdict(model):
    context=model.get('choiceContext') or {}
    if context.get('kind')=='theme_ability':return '五杀乐队 · 技能强化','历史样本未按主题与等级分层，不排跨池位次'
    if context.get('kind')=='event_choice':return '特殊事件选择','按本次事件的选项判断，不放入银金棱彩榜'
    if context.get('mixed') and context.get('kind')!='augment':return '候选来自不同选择池','只显示各自统计，不混入普通品阶榜'
    rows=model['rows'];usable=[r for r in rows if r['usable']]
    best=[r['label'].replace('卡','') for r in rows if r.get('best')]
    if any(r['ranked'] and r.get('low') for r in rows):
        return '各自档内位次' if context.get('mixed') else '同档位次','! 表示样本较少，位次可能波动'
    if not any(r['ranked'] for r in rows):
        return '位次待补充','等待可比较的持有记录'
    if len(usable)<2:
        return '同档位次','按本英雄同品阶持有胜率排序'
    suffix='卡' if len(rows)==3 else ''
    if len(best)>1:title='、'.join(best)+suffix+'数据并列'
    elif best:title=best[0]+suffix+'数据较高'
    else:title='各张卡的统计'
    if len(usable)==len(rows) and all(data.number(r.get('deltaTierMean')) and r['deltaTierMean']<0 for r in usable):
        return title,'本次候选均低于各自同档均值'
    return title,'各自档内位次 / 持有胜率 / 同档差'


def held_count(value):
    return f'{value:,}人次'


def sample_detail(row):
    sample=row.get('sample') or {}
    if sample.get('previousGames'):
        return f"本期 {sample['currentGames']:,} + 上期 {sample['previousGames']:,}"
    return {'card-changed':'符文已调整 · 取本期','hero-changed':'英雄已调整 · 取本期',
            'no-prior-record':'上期无记录 · 取本期','outside-reviewed-window':'取本期',
            'missing-wins':'取本期'}.get(sample.get('reason'),'')


def draw_card_stats(c,row,y):
    if row.get('id') is not None:
        c.icon('aug',row['id'],160,y+20,40)
    if not row['measured']:
        caption=data.missing_winrate_note(row)
        c.text(180-c.text_width(caption,15)/2,y+86,caption,15,MUTED)
        return

    # The native detail popup leaves only the bottom 55 px of this row visible.
    ability=(row.get('choiceContext') or {}).get('abilityKey')
    main=str(int(row['rank'])) if row['ranked'] else ability or '—'
    denominator='/ '+str(int(row['total'])) if row['ranked'] else ''
    warning='!' if row.get('low') else ''
    main_width=c.text_width(main,34,True,True)
    suffix_width=c.text_width(denominator,16,numeric=True)+4 if denominator else 0
    warning_width=c.text_width(warning,15,True,True)+3 if warning else 0
    left=180-(main_width+suffix_width+warning_width)/2
    c.text(left,y+72,main,34,BRASS if row.get('best') else IVORY,True,numeric=True)
    if denominator:
        c.text(left+main_width+4,y+86,denominator,16,MUTED,numeric=True)
    if warning:
        c.text(left+main_width+suffix_width+3,y+76,warning,15,BRASS,True,numeric=True)

    rate_x = 30
    portrait = icon('hero', row.get('portraitHeroId'), c.s(21)) if row.get('portraitHeroId') else None
    if portrait is not None:
        c.image.alpha_composite(portrait, (c.s(rate_x), c.s(y+81)))
        rate_x += 25
    c.text(rate_x,y+85,data.percent(row['wr']),17,IVORY,numeric=True)
    games=row['games']
    count=held_count(games) if games<10000 else f'{games/10000:.2f}'.rstrip('0').rstrip('.')+'万人次'
    c.text(330,y+86,count,14,MUTED,right=True)


def draw_choice_row(c,row,y=0,theme=False,mixed=False,tied=False,low_peers=False):
    best=bool(row.get('best'))
    fg,sub=(PAPER_INK,PAPER_MUTED) if best else (IVORY,MUTED)
    c.rect((16,y,344,y+122),fill=PAPER if best else RAISED,radius=12,outline=BRASS if best else RULE)
    label=row['label']+(' · '+{'silver':'银','gold':'金','prismatic':'彩'}.get(row.get('tier'),'') if mixed else '')
    c.text(32,y+15,label,11,fg,True)
    if best:c.text(72,y+16,('充足样本并列' if tied else '充足样本中较高') if low_peers else ('数据并列' if tied else '候选中较高'),10,sub)
    source=row.get('sample') or {}
    prefix='合计 ' if source.get('previousGames') else '本期 ' if source else ''
    sample=prefix+held_count(row['games']) if row.get('games') else '暂无样本'
    if row.get('low'):sample+=' · 低样本'
    c.text(251,y+16,sample,10,sub,right=True)
    detail=sample_detail(row)
    if detail:c.text(251,y+29,detail,9,sub,right=True,max_width=200)
    c.icon('aug',row.get('id'),272,y+14,56)
    c.text(32,y+40,row['name'],15,fg,True,max_width=223)
    if row['ranked'] or (theme and row['measured'] and row['games']>=30):
        if theme:
            key=(row.get('choiceContext') or {}).get('abilityKey')
            c.text(32,y+70,key or '—',30,BRASS,True,numeric=True)
            c.text(65,y+88,'技能强化',10,sub)
            c.text(225,y+79,data.percent(row['wr']),20,fg,True,right=True,numeric=True)
            c.text(225,y+105,'历史持有胜率',10,sub,right=True)
            c.text(328,y+86,'不跨池排名',10,sub,right=True)
            return
        rank,total=row.get('rank'),row.get('total')
        numerator=str(int(rank))
        c.text(32,y+70,numerator,32,BRASS if best else fg,True,numeric=True)
        dx=c.text_width(numerator,32,True,True)
        denominator='/ '+str(int(total))
        c.text(38+dx,y+85,denominator,14,sub,numeric=True)
        if row.get('low'):
            c.text(42+dx+c.text_width(denominator,14,numeric=True),y+78,'!',15,BRASS,True,numeric=True)
        c.text(206,y+79,data.percent(row['wr']),20,fg,True,right=True,numeric=True)
        c.text(206,y+105,'持有胜率',10,sub,right=True)
        if row.get('low'):return
        delta=row.get('deltaTierMean')
        color=(PAPER_POS if best else POS) if data.number(delta) and delta>0 else (PAPER_NEG if best else NEG) if data.number(delta) and delta<0 else sub
        c.text(328,y+79,data.points(delta),20,color,True,right=True,numeric=True)
        c.text(328,y+105,'同档均值差 pt',10,sub,right=True)
    else:
        c.text(32,y+70,'—',32,sub,True,numeric=True)
        caption='暂无档内位次' if row['measured'] else '无持有记录' if row.get('id') else '等候识别'
        c.text(32,y+105,caption,10,sub)
        if row['measured']:
            c.text(206,y+79,data.percent(row['wr']),20,fg,True,right=True,numeric=True)
            c.text(206,y+105,'持有胜率' if row.get('currentSnapshot',True) else '快照持有胜率',10,sub,right=True)


def choice(ev,scale=1,embedded=False):
    model=data.normalize(ev,'popup');height=656+136*(len(model['rows'])-3);c=Canvas(360,height,scale)
    if embedded:
        c.image=Image.new('RGBA',c.image.size,(0,0,0,0));c.draw=ImageDraw.Draw(c.image)
        for i,row in enumerate(model['rows']):
            draw_card_stats(c,row,177+i*136)
        return c.finish()
    name,_=header(c,ev,'正在辨认候选' if ev.get('recognizing') else '选择海克斯',art=True)
    theme=(model.get('choiceContext') or {}).get('kind')=='theme_ability'
    tier=model.get('tier');tier_label='主题强化' if theme else '混合品阶' if (model.get('choiceContext') or {}).get('mixed') else data.TIERS.get(tier,'候选')
    c.text(340,27,tier_label,11,RARITY.get(tier,MUTED),True,right=True)
    c.text(20,79,'本次技能选择' if theme else '本期英雄整体胜率 '+data.percent(model.get('heroWr')),12,MUTED)
    c.line(101)
    title,detail=verdict(model)
    c.text(20,112,title,16,BRASS,True,max_width=320)
    c.text(20,137,detail,11,MUTED,max_width=320)
    for i,row in enumerate(model['rows']):
        draw_choice_row(c,row,177+i*136,theme,(model.get('choiceContext') or {}).get('mixed'),sum(r.get('best',False) for r in model['rows'])>1,any(r.get('low') for r in model['rows']))
    key_hint(c,ev,height-54,'查看'+name+'的玩法')
    provenance(c,ev,height-18)
    return c.finish()


def leaders(c,ev,y,columns=False):
    ranked=(ev.get('winrate') or {}).get('topRanked') or {}
    if columns:
        gap=12;cell=(c.w-40-2*gap)/3
        for i,(tier,label) in enumerate(data.TIERS.items()):
            x=20+i*(cell+gap);group=ranked.get(tier) or {};rows=group.get('rows') or []
            c.text(x,y,label,12,RARITY[tier],True)
            for j,row in enumerate(rows[:3]):
                yy=y+27+j*35
                c.text(x,yy,row.get('name') or '待补充',12,IVORY,j==0,max_width=cell)
                caption=str(row.get('rank','—'))+'/'+str(group.get('total','—'))+' · '+data.percent(row.get('wr'))+' · '+data.points(row.get('delta'))
                c.text(x,yy+17,caption,10,MUTED,numeric=True,max_width=cell)
            if not rows:c.text(x,y+31,'统计待补充',12,MUTED,max_width=cell)
        return 143
    for i,(tier,label) in enumerate(data.TIERS.items()):
        yy=y+i*49;group=ranked.get(tier) or {};rows=group.get('rows') or []
        c.text(20,yy,label,11,RARITY[tier],True)
        row=rows[0] if rows else {}
        c.icon('aug',row.get('id'),65,yy-4,27)
        c.text(103,yy,row.get('name') or '统计待补充',13,IVORY,True,max_width=c.w-180)
        c.text(c.w-20,yy,data.percent(row.get('wr')),14,IVORY,True,right=True,numeric=True)
        tail=f"{row.get('rank','—')}/{group.get('total','—')} · "+data.points(row.get('delta'))+' · '+data.games(row.get('games')) if rows else '不编造排名'
        c.text(103,yy+21,tail,10,MUTED,max_width=c.w-125)
    return 147


def clean_strategy_title(guide,hero):
    title=guide.get('name') or '玩法资料待补充'
    return re.sub('^'+re.escape(hero)+r'\s*[·：:]\s*','',title)


def core_augments(c,guide,y,limit=3):
    known=data.strategy_view(guide)['core']
    raw=[x for x in guide.get('core',[]) if isinstance(x,dict) and x.get('kind')!='item' and x.get('matchStatus')!='unresolved']
    if not known:c.text(20,y+3,'还没有已核实的核心海克斯',13,MUTED);return 44
    cell=(c.w-40)/min(limit,len(known))
    for i,row in enumerate(raw[:limit]):
        x=20+i*cell;identifier=row.get('augmentId') or row.get('id') or exact_asset('augments',row.get('canonicalName') or row.get('name'))
        c.icon('aug',identifier,x,y,32)
        c.text(x+41,y+1,row.get('canonicalName') or row.get('name'),13,IVORY,True,max_width=cell-48)
        tier=row.get('tier');c.text(x+41,y+22,data.TIERS.get(tier,'视频来源'),10,RARITY.get(tier,MUTED),max_width=cell-48)
    return 48


def source_line(c,guide,y):
    source=guide.get('source') or {}
    stamp=str(source.get('publishedAt') or source.get('analyzed_at') or '')[:10]
    text='视频资料'+(' / '+stamp if stamp else '')
    text+=' / 版本待核' if source.get('videoVersion') in (None,'unknown') else ' / 未实局验证'
    c.text(20,y,text,11,BRASS,max_width=c.w-40)


def size_for(mode,ev):
    hero,identifier=hero_identity(ev);guide=ev.get('strategy') or {}
    ready=guide.get('status') not in (None,'placeholder')
    if mode=='popup':return 360,792 if len(ev.get('slots') or (ev.get('winrate') or {}).get('rows') or [])==4 else 656
    if mode=='loading':return (480,438) if identifier else (360,112)
    if mode=='death':return (360,616) if ready else (360,568)
    if not identifier:return 360,224
    if not ready:return 480,448
    routes=data.strategy_view(guide)['routes']
    count=min(6,max([len(r.get('items') or []) for r in routes[:2]] or [0]))
    return 480,(913 if ev.get('choiceContext') else 784)+max(0,count-4)*28


def guide_sheet(ev,scale=1):
    w,h=size_for('strategy',ev);c=Canvas(w,h,scale)
    prep=ev.get('state')=='champ_select'
    hero,identifier=header(c,ev,'选英雄 · 先想好这局怎么玩' if prep else '英雄玩法',art=True)
    guide=ev.get('strategy') or {};ready=guide.get('status') not in (None,'placeholder')
    if not identifier:
        c.wrap(20,99,'等确认你的英雄，再给对应的玩法',18,IVORY,lines=2,bold=True)
        c.text(20,166,'不沿用上局英雄，也不拿队友替代',12,MUTED)
        key_hint(c,ev,190,'收起');return c.finish()
    if not ready:
        c.display(20,101,'先看这位英雄的三档目标',20,max_width=w-40)
        leaders(c,ev,153,True)
        c.line(310)
        c.text(20,333,'玩法资料还在补充',16,IVORY,True)
        c.wrap(20,363,'上方统计可用；装备和操作没有依据的部分不硬填。',13,MUTED,lines=2)
        key_hint(c,ev,h-38,'收起');return c.finish()
    c.wrap(20,92,clean_strategy_title(guide,hero),20,IVORY,width=w-40,lines=2,line_height=26,bold=True)
    source_line(c,guide,149)
    core_augments(c,guide,179,3)
    y=242
    context=ev.get('choiceContext')
    if context:
        model=data.normalize(context,'popup');c.text(20,y,'当前候选 · 档内位次',13,IVORY,True)
        meta=(context.get('globalPopularity') or {}).get('meta') or {}
        stamp=str(meta.get('statsDate') or '')[5:10].replace('-','/')
        scope='ARAM Mayhem '+str(meta.get('patch') or '版本待核')+(' / '+stamp if stamp else '')+' · 选取'
        c.text(w-20,y,scope,10,QUIET,right=True,max_width=235)
        cell=(w-40)/len(model['rows'])
        for i,row in enumerate(model['rows']):
            x=20+i*cell
            c.text(x,y+25,row['label']+' '+row['name'],12,MUTED,max_width=cell-8)
            label=f"{row['rank']}/{row['total']}" + (' !' if row.get('low') else '') if row['ranked'] else '—'
            c.text(x,y+47,label,17,IVORY,True,numeric=True,max_width=cell-8)
            detail=(data.percent(row.get('wr'))+' · '+('低样本' if row.get('low') else data.points(row.get('delta')))) if row['measured'] else '无持有记录'
            c.text(x,y+70,detail,11,MUTED,max_width=cell-8)
            pick=row.get('globalPick') or {};rate=pick.get('pickRate')
            c.text(x,y+90,('跨英雄选取 '+f'{rate:.1f}%') if data.number(rate) else '跨英雄选取未匹配',10,QUIET,max_width=cell-8)
        c.line(y+116);y+=129
    view=data.strategy_view(guide);routes=view['routes']
    cell=(w-64)/2
    for i in range(2):
        x=20+i*(cell+24);route=routes[i] if i<len(routes) else {}
        if not route:
            c.text(x,y,'使用前留意',15,IVORY,True)
            caveats=guide.get('caveats') or []
            for j,note in enumerate(caveats[:2]):
                c.wrap(x,y+46+j*76,note,12,BRASS if j==0 else MUTED,width=cell,lines=3,line_height=18)
            if not caveats:c.wrap(x,y+46,'没有足够资料，暂不扩写另一条出装路线。',12,MUTED,width=cell,lines=3)
            continue
        c.rect((x-8,y-10,x+cell+4,y+163),fill=PAPER,radius=12,outline=BRASS)
        c.wrap(x,y,route.get('name') or '装备参考',15,PAPER_INK,width=cell-7,lines=2,line_height=21,bold=True)
        c.text(x,y+46,'核心装备',10,PAPER_MUTED)
        item_strip(c, (route.get('items') or [])[:6], x, y+66, cell-7)
        optional = route.get('itemsOptional') or []
        if optional:
            c.text(x,y+109,'备选装备',10,PAPER_MUTED)
            item_strip(c, optional, x, y+128, cell-7, max_size=26)
    y+=188
    c.text(20,y,'各档数据参考',14,IVORY,True)
    c.text(w-20,y,'位次 / 胜率 / 较基准百分点',10,MUTED,right=True)
    leaders(c,ev,y+31,True)
    y+=166
    ops=guide.get('ops') or []
    if ops:c.wrap(20,y,'；'.join(str(v) for v in ops[:2]),13,MUTED,lines=2,line_height=19)
    unresolved=view['unresolved']
    if unresolved:c.text(20,h-81,'未核实：'+ '、'.join(unresolved)+'，不列入推荐',11,BRASS,max_width=w-40)
    provenance(c,ev,h-64)
    key_hint(c,ev,h-38,'收起玩法');return c.finish()


def death_sheet(ev,scale=1):
    w,h=size_for('death',ev);c=Canvas(w,h,scale)
    hero,_=header(c,ev,'玩法速览 · 复活后自动收起')
    guide=ev.get('strategy') or {};ready=guide.get('status') not in (None,'placeholder')
    c.line(87)
    c.display(20,105,'各档海克斯参考',20,BRASS,max_width=320)
    c.text(20,138,'档内位次 · Δ 为较英雄基准百分点',11,MUTED)
    ranked=(ev.get('winrate') or {}).get('topRanked') or {}
    for i,(tier,label) in enumerate(data.TIERS.items()):
        y=164+i*104;group=ranked.get(tier) or {};rows=group.get('rows') or [];row=rows[0] if rows else {}
        c.rect((16,y,344,y+94),fill=RAISED,radius=6,outline=RULE)
        c.text(24,y+9,label,10,RARITY[tier],True)
        c.icon('aug',row.get('id'),24,y+27,56)
        c.text(94,y+15,row.get('name') or '统计待补充',14,IVORY,True,max_width=230)
        rank=f"{row.get('rank','—')}/{group.get('total','—')}" if rows else '—'
        c.text(94,y+44,rank,23,BRASS,True,numeric=True)
        c.text(328,y+46,data.percent(row.get('wr')),20,IVORY,True,right=True,numeric=True)
        c.text(94,y+77,data.games(row.get('games')),10,MUTED)
        delta=row.get('delta');color=POS if data.number(delta) and delta>0 else NEG if data.number(delta) and delta<0 else MUTED
        c.text(328,y+77,'Δ '+data.points(delta),11,color,right=True)
    if ready:
        ops=guide.get('ops') or []
        c.wrap(20,490,ops[0] if ops else clean_strategy_title(guide,hero),13,MUTED,lines=2,line_height=19)
        source_line(c,guide,544)
    else:c.text(20,490,'玩法资料待补充，统计照常可用',11,MUTED,max_width=w-40)
    key_hint(c,ev,h-38,'展开装备与操作');return c.finish()


def loading_sheet(ev,scale=1):
    w,h=size_for('loading',ev);c=Canvas(w,h,scale)
    if not hero_identity(ev)[1]:
        c.display(20,23,'等待对局数据',20,max_width=w-40)
        c.text(20,66,'识别到你的英雄后自动显示对应内容',12,MUTED)
        return c.finish()
    hero,identifier=header(c,ev,'等待对局数据…' if ev.get('state')=='waiting' else '开局准备')
    c.display(20,96,'这局先留意这些海克斯',20,max_width=w-40)
    leaders(c,ev,145)
    c.line(307)
    guide=ev.get('strategy') or {}
    title=clean_strategy_title(guide,hero) if guide.get('status') not in (None,'placeholder') else '玩法资料待补充'
    c.wrap(20,326,title,15,IVORY,lines=2,line_height=21,bold=True)
    key_hint(c,ev,383,'查看核心、装备与操作')
    provenance(c,ev,419);return c.finish()
