# 用客户端海克斯名字表做字典匹配的 OCR: 在整屏中找出能对上名字的海克斯 (不依赖固定坐标)
import sys, json, re, asyncio, difflib
import os
import unicodedata
from collections import defaultdict
from pathlib import Path
from functools import lru_cache
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')
from PIL import Image,ImageDraw,ImageFont
try:
    import winocr
except ModuleNotFoundError:
    sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'vendor'))
    import winocr
import data_snapshot
_BASE_NAMES = [
    entry for entry in json.loads((Path(__file__).resolve().parent.parent/'data/augment-names.json').read_text(encoding='utf-8'))
    if entry.get('mode', 'normal') == 'normal' and (entry.get('name') or '').strip()
]
def norm(s): return re.sub(r'''\s|[！!·:：,，。.'"‘’“”]''', '', s)


def title_key(text):
    return ''.join(unicodedata.normalize('NFKC', text).split())


# Exact labels observed on native 属性锻造器 cards. They are not augment IDs.
STAT_SHARD_NAMES = frozenset({
    '力量碎片', '迅捷碎片', '坚不可摧碎片', '生命值碎片', '攻击力碎片',
    '攻击速度碎片', '护甲碎片', '魔法抗性碎片', '穿甲碎片',
    '法术穿透碎片', '生命值与体型碎片', '全能吸血碎片', '暴击碎片', '法术强度碎片',
})


def stat_shard_title(text):
    name = title_key(text)
    return name if name in STAT_SHARD_NAMES else None


_revision = None
NAMES = []
ordinary_ids = set()


def refresh_catalog():
    """Keep OCR, the recognition gate and recommendation tiers on one batch."""
    global _revision, EXACT, NORMALIZED, NORM, KEYS
    try:
        revision, cards = data_snapshot.worker_catalog('augments', _revision)
        if revision == _revision:
            return
    except FileNotFoundError:
        revision, cards = 'offline', None
        if revision == _revision:
            return
    # A resource publication is a replacement. Event choices have their
    # own pool and are deliberately outside the three-tier statistics feed.
    entries = {entry['id']: entry for entry in _BASE_NAMES
               if cards is None or entry.get('rarity') == 'kEventChoice'}
    tiers = {'silver': 'kSilver', 'gold': 'kGold', 'prismatic': 'kPrismatic'}
    for key, card in (cards or {}).items():
        ident = int(key)
        if not card['enabled'] or not card.get('internal'):
            entries.pop(ident, None)
            continue
        entries[ident] = dict(entries.get(ident, {}), id=ident, name=card['name'],
                              internal=card['internal'], rarity=tiers[card['tier']])
    exact, normalized = defaultdict(dict), defaultdict(dict)
    for entry in entries.values():
        exact[title_key(entry['name'])][entry['id']] = entry
        normalized[norm(entry['name'])][entry['id']] = entry
    EXACT, NORMALIZED = exact, normalized
    NORM = {k: next(iter(v.values())) for k, v in normalized.items() if k and len(v) == 1}
    KEYS = [k for k in normalized if k]
    NAMES[:] = entries.values()
    ordinary_ids.clear()
    ordinary_ids.update(row['id'] for row in NAMES if row.get('rarity') in tiers.values()
                        and not row.get('internal', '').startswith('GoH_'))
    _match_normalized.cache_clear()
    _revision = revision


def match_name(text):
    refresh_catalog()
    key = title_key(text)
    if key in STAT_SHARD_NAMES:
        return None
    exact = EXACT.get(key)
    if exact:
        return (next(iter(exact.values())), 1.0) if len(exact) == 1 else None
    return _match_normalized(norm(text))

@lru_cache(maxsize=512)
def _match_normalized(t):
    # Catalog names can contain one semantic character (e.g. 邦！). Accept
    # exact names before rejecting short noise; single characters never fuzzy-match.
    if t in NORM: return NORM[t], 1.0
    if t in NORMALIZED or len(t) < 2: return None
    if len(t) >= 3:  # 模糊匹配: 4 字以上沿用 0.85; 3 字名字只错一个字也认, 但要求和第二名拉开差距
        best = difflib.get_close_matches(t, KEYS, n=2, cutoff=0.60 if len(t) <= 3 else 0.75)
        if best and best[0] in NORM:
            r0 = difflib.SequenceMatcher(None, t, best[0]).ratio()
            r1 = difflib.SequenceMatcher(None, t, best[1]).ratio() if len(best) > 1 else 0.0
            if ((len(t) >= 4 and r0 >= 0.85)
                    or r0 >= 0.82
                    or (r0 >= 0.75 and r0 - r1 >= 0.10)
                    or (len(t) <= 3 and r0 >= 0.62 and r0 - r1 >= 0.15)):  # 两个字的名字错一个字只有 0.67, 但只要求第二名明显更低
                return NORM[best[0]], round(r0, 2)
    return None
async def _ocr(img): return await winocr.recognize_pil(img, 'zh-Hans-CN')
def ocr_lines(img):
    from ocr_runtime import recognize
    res = recognize(img); out = []
    for line in res.lines:
        text = ''.join(w.text for w in line.words)
        if not text.strip(): continue
        r = line.words[0].bounding_rect
        out.append({'text': text, 'x': round(r.x), 'y': round(r.y), 'w': round(r.width), 'h': round(r.height)})
    return out

refresh_catalog()


def recover_short_title(image):
    refresh_catalog()
    """Add known OCR context; require two exact, agreeing catalog matches.

    Used only after normal per-slot reads failed. Synthetic context is stripped
    before matching; one- and two-character names require catalog equality.
    """
    w,h=image.size
    roi=image.crop((round(w*.28),0,round(w*.72),h)).convert('RGB')
    mask=roi.convert('L').point(lambda v:255 if v>180 else 0)
    box=mask.getbbox()
    if not box:return []
    # A sliver of the rank above can double the measured glyph height. Only
    # separate it across a large empty gap. Keep normal strokes and full rails.
    if box[1]==0 and h>=24:
        edge=h//16
        top=mask.crop((0,0,mask.width,edge)).getbbox()
        body=mask.crop((0,edge,mask.width,h)).getbbox()
        if (top[2]-top[0]<mask.width*.75 and body and h*.30<=body[1]+edge<=h*.50
                and body[3]-body[1]>=h*.25):
            box=(body[0],body[1]+edge,body[2],body[3]+edge)
            # Suppress the animated rank glow around the recovered glyphs.
            roi=mask.convert('RGB')
    x0,y0,x1,y1=box
    if y1-y0<8 or not .6<(x1-x0)/(y1-y0)<3.6:return []
    margin=max(4,round((y1-y0)*.2))
    crop=roi.crop((max(0,x0-margin),max(0,y0-margin),min(roi.width,x1+margin),min(h,y1+margin)))
    normal=34/(y1-y0)
    normalized=crop.resize((max(1,round(crop.width*normal)),max(1,round(crop.height*normal))),Image.Resampling.LANCZOS)
    prefix='强化符文'
    font_path=Path(os.environ.get('WINDIR','C:/Windows'))/'Fonts/msyhbd.ttc'
    observed=set()
    for source,size in ((crop,max(14,round((y1-y0)*1.1))),(normalized,42)):
        votes=[]
        for scale in (1,2):
            font=ImageFont.truetype(str(font_path),size*scale)
            prefix_width=round(font.getlength(prefix))+16*scale
            content=source.resize((source.width*scale,source.height*scale),Image.Resampling.LANCZOS)
            canvas=Image.new('RGB',(prefix_width+content.width+32*scale,max(content.height,size*scale)+48*scale),(8,17,23))
            draw=ImageDraw.Draw(canvas);draw.text((8*scale,24*scale),prefix,font=font,fill='white',anchor='lt')
            canvas.paste(content,(prefix_width,20*scale))
            matches=set()
            for line in ocr_lines(canvas):
                value=norm(line['text']).removeprefix(prefix)
                if value in NORM and len(value) in (1,2):matches.add(value)
            votes.append(matches);observed.update(matches)
        if len(observed)>1:return []
        agreed=votes[0]&votes[1]
        if len(agreed)==1:
            name=next(iter(agreed));entry=NORM[name]
            return [{'id':entry['id'],'name':entry['name'],'rarity':entry['rarity'],
                     'score':1.0,'ocr':name,'x':w*.28+(x0+x1)/2,'y':y0,'recovery':'exact-context-agreement'}]
    return []
def find_augments(img, lines=None):
    lines = lines if lines is not None else ocr_lines(img)
    hits = []
    for l in lines:
        m = match_name(l['text'])
        if m: hits.append({'id': m[0]['id'], 'name': m[0]['name'], 'rarity': m[0]['rarity'], 'score': m[1], 'ocr': l['text'], 'x': l['x'], 'y': l['y']})
    # 同一张牌重复命中时保留更可信的位置，其余卡槽走重读。
    best = {}
    for h in hits:
        k = h['id']
        if k not in best or h['score'] > best[k]['score']:
            best[k] = h
    return [h for h in hits if best.get(h['id']) is h]
def card_row(hits, tol=60):
    """同一行 (y 相差不超过 tol) 且不同海克斯 >= 2 的命中, 视为候选卡组。返回按 x 排序的列表; 没有则返回 []"""
    best = []
    for h in hits:
        row = {}
        for g in hits:
            if abs(g['y'] - h['y']) <= tol: row.setdefault(g['id'], g)
        row = sorted(row.values(), key=lambda g: g['x'])
        if len(row) > len(best): best = row
    return best if len(best) >= 2 else []
if __name__ == '__main__':
    img = Image.open(sys.argv[1]).convert('RGB')
    lines = ocr_lines(img); hits = find_augments(img, lines)
    print(json.dumps({'hits': hits, 'cardRow': card_row(hits)}, ensure_ascii=False, indent=1))
