"""紧凑版推荐面板 —— 三种形态，默认 render_card。

    render_card    右侧卡片版（默认）：推荐行整行淡金高亮，Δ 是唯一大字
    render_strip   单行条状版：贴在卡片下方那条空带里
    render_compact 三行卡片版（旧，带一句理由）

所有内容画在不透明图层上，最后统一 putalpha(ALPHA)，避免 PIL 直接写半透明像素
导致「洞」和发白的高亮块。

    python panel_compact.py [英雄名]      # 出一张 2x 预览图到 .work/out/
"""
import os
import sys

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
MVP = os.path.dirname(HERE)
ROOT = os.path.dirname(MVP)
ASSETS = os.path.join(ROOT, 'dist', 'assets')

ALPHA = 219
BG = (10, 13, 20, 255)
HL = (34, 33, 30, 255)          # 推荐行底色
CHIP = (42, 39, 33, 255)        # 品质小胶囊底色
HAIR = (48, 50, 57, 255)        # 分隔线
HAIR_SOFT = (38, 40, 46, 255)
GOLD = (200, 170, 110, 255)
GOLD_DIM = (122, 100, 58, 255)
INK = (232, 230, 224, 255)
MUTED = (152, 147, 137, 255)
NEUTRAL = (214, 208, 196, 255)
RED = (192, 85, 77, 255)

TIER_CN = {'silver': '银色', 'gold': '金色', 'prismatic': '棱彩'}

_fonts = {}


def font(size, bold=False):
    key = (size, bold)
    if key not in _fonts:
        name = 'msyhbd.ttc' if bold else 'msyh.ttc'
        _fonts[key] = ImageFont.truetype(os.path.join('C:/Windows/Fonts', name), size)
    return _fonts[key]


def _icon(path, size, radius, fallback, tint):
    box = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    try:
        src = Image.open(path).convert('RGBA').resize((size, size), Image.LANCZOS)
        mask = Image.new('L', (size, size), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
        box.paste(src, (0, 0), mask)
    except Exception:
        d = ImageDraw.Draw(box)
        d.rounded_rectangle([0, 0, size - 1, size - 1], radius=radius,
                            fill=(26, 27, 32, 255), outline=(*tint[:3], 255), width=1)
        d.text((size / 2, size / 2), (fallback or '?')[:1], font=font(int(size * 0.42), True),
               fill=(*tint[:3], 255), anchor='mm')
    return box


def _stat(row):
    st = row.get('stat') or {}
    v = st.get('delta')
    if v is None:
        v = st.get('wr')
    return v


def _fmt(v):
    if v is None:
        return '—'
    return f'{v * 100:+.1f}' if abs(v) < 1 else f'{v:+.1f}'


def _games(n):
    if not n:
        return ''
    if n >= 10000:
        return f'{n / 10000:.1f}万场'
    return f'{n}场'


def _mark(row, best_id):
    """(奖章, 颜色, 是否推荐)。负收益一律 x，绝不出现「★ 负数」。"""
    val = _stat(row) or 0
    if row.get('id') == best_id and val >= 0:
        return '★', GOLD, True
    if val >= 0:
        return '○', NEUTRAL, False
    return '×', RED, False


def _render_card_before_1115(ev, scale=1.0):
    """右侧表格版（默认）。同一字段成列，横向可比；第一位是「位次」。

        布里茨 [金色]                    基准 46.9%
        位次          档内 55      Δ胜率      场次
        ★  3/55   珠光护手        +3.6   24.4万
        ○ 12/55   王冠之重        +2.0    9.5万
        × 41/55   大腕            -1.4   48.8万
    """
    s = max(1.0, float(scale))
    def S(v):
        return int(round(v * s))

    W, PAD, HEAD, ROW, R = S(430), S(14), S(66), S(46), S(10)
    # 列（右对齐点）
    C_RANK, C_TOTAL, C_NAME, C_DELTA, C_GAMES = S(228), S(232), S(60), S(340), S(416)

    wr = ev.get('winrate') or {}
    rows = [r for r in (wr.get('rows') or []) if r.get('stat')]
    rows.sort(key=lambda r: -(_stat(r) or 0))
    rows = rows[:3]
    best_id = wr.get('best')
    tier = TIER_CN.get(wr.get('tier') or '', '')
    hero = ev.get('hero') or (wr.get('hero') or {}).get('name') or '?'
    hero_wr = (wr.get('hero') or {}).get('wr')
    total = next((r.get('tierTotal') for r in rows if r.get('tierTotal')), None)

    H = HEAD + max(1, len(rows)) * ROW + S(8)
    img = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, W - 1, H - 1], radius=R, fill=BG, outline=GOLD_DIM, width=1)

    # 标题行
    f_hero = font(S(16), True)
    d.text((PAD + S(2), S(22)), hero, font=f_hero, fill=INK, anchor='lm')
    if tier:
        tx = PAD + S(2) + d.textlength(hero, font=f_hero) + S(8)
        tw = d.textlength(tier, font=font(S(10)))
        d.rounded_rectangle([tx, S(13), tx + tw + S(9), S(30)], radius=S(4), fill=CHIP, outline=GOLD_DIM, width=1)
        d.text((tx + S(4), S(21)), tier, font=font(S(10)), fill=GOLD, anchor='lm')
    if hero_wr:
        d.text((W - PAD, S(21)), f'基准 {hero_wr * 100:.1f}%', font=font(S(10)), fill=MUTED, anchor='rm')

    # 列名
    fy = S(46)
    d.line([PAD, HEAD - S(10), W - PAD, HEAD - S(10)], fill=HAIR, width=1)
    d.text((C_RANK, fy), '位次', font=font(S(9)), fill=(*MUTED[:3], 255), anchor='rm')
    d.text((C_DELTA, fy), 'Δ胜率', font=font(S(9)), fill=(*MUTED[:3], 255), anchor='rm')
    d.text((C_GAMES, fy), '场次', font=font(S(9)), fill=(*MUTED[:3], 255), anchor='rm')

    y = HEAD
    if not rows:
        d.text((W / 2, y + ROW / 2), '三张卡都没有样本', font=font(S(12)), fill=MUTED, anchor='mm')
        img.putalpha(ALPHA)
        return img

    for i, row in enumerate(rows):
        name = row.get('name') or '?'
        st = row.get('stat') or {}
        mark, col, is_best = _mark(row, best_id)
        if is_best:
            d.rounded_rectangle([S(3), y + S(2), W - S(4), y + ROW - S(2)], radius=S(6), fill=HL)
            d.rounded_rectangle([S(3), y + S(2), S(5), y + ROW - S(2)], radius=S(1), fill=GOLD)

        d.text((PAD + S(2), y + ROW / 2), mark, font=font(S(11), True), fill=col, anchor='lm')
        img.alpha_composite(_icon(os.path.join(ASSETS, 'aug', f"{row.get('id')}.png"), S(24), S(6), name, col),
                            (PAD + S(16), y + (ROW - S(24)) // 2))

        rank = row.get('rankInTier')
        if rank:
            d.text((C_RANK, y + ROW / 2), str(rank), font=font(S(17), True),
                   fill=(GOLD if rank <= 3 else (col if is_best else INK)), anchor='rm')
            if total:
                d.text((C_TOTAL + S(2), y + ROW / 2 + S(6)), f'/{total}', font=font(S(9)), fill=MUTED, anchor='ls')
        else:
            d.text((C_RANK, y + ROW / 2), '—', font=font(S(14)), fill=MUTED, anchor='rm')

        d.text((C_NAME, y + ROW / 2), name, font=font(S(14), True),
               fill=INK if is_best else (208, 204, 197, 255), anchor='lm')
        d.text((C_DELTA, y + ROW / 2), _fmt(_stat(row)), font=font(S(15), True), fill=col, anchor='rm')
        if st.get('games'):
            g = st['games']
            d.text((C_GAMES, y + ROW / 2), f'{g / 10000:.1f}万' if g >= 10000 else str(g),
                   font=font(S(10)), fill=MUTED, anchor='rm')

        y += ROW
        if i < len(rows) - 1:
            d.line([C_NAME, y - S(1), W - PAD, y - S(1)], fill=HAIR_SOFT, width=1)

    img.putalpha(ALPHA)
    return img


def render_card(ev, scale=1.0):
    """Shared state renderer; retain other existing presentation choices."""
    from panel_design import render
    return render(ev, state="popup", scale=scale)


def render_strip(ev, scale=1.0):
    """单行条状版：贴在卡片下方、技能栏上方的空带里，三格并排。"""
    s = max(1.0, float(scale))
    def S(v):
        return int(round(v * s))

    W, PAD, H = S(900), S(16), S(58)
    wr = ev.get('winrate') or {}
    rows = [r for r in (wr.get('rows') or []) if r.get('stat')]
    rows.sort(key=lambda r: -(_stat(r) or 0))
    rows = rows[:3]
    best_id = wr.get('best')

    img = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    r = S(8)
    d.rounded_rectangle([0, 0, W - 1, H - 1], radius=r, fill=BG, outline=GOLD_DIM, width=1)
    d.rounded_rectangle([r, 0, W - r, S(2)], radius=S(1), fill=GOLD)

    if not rows:
        d.text((W / 2, H / 2), '本轮三张卡都没有样本', font=font(S(13)), fill=MUTED, anchor='mm')
        img.putalpha(ALPHA)
        return img

    chip = (W - 2 * PAD) // max(1, len(rows))
    for i, row in enumerate(rows):
        x0 = PAD + i * chip
        mark, col, _ = _mark(row, best_id)
        name = row.get('name') or '?'
        d.text((x0, H / 2), mark, font=font(S(14), True), fill=col, anchor='lm')
        img.alpha_composite(_icon(os.path.join(ASSETS, 'aug', f"{row.get('id')}.png"), S(26), S(6), name, col),
                            (x0 + S(15), (H - S(26)) // 2))
        d.text((x0 + S(48), H / 2), name, font=font(S(14), True), fill=INK, anchor='lm')
        d.text((x0 + chip - S(8), H / 2), _fmt(_stat(row)), font=font(S(14), True), fill=col, anchor='rm')
        if i:
            d.line([x0 - S(2), S(10), x0 - S(2), H - S(10)], fill=HAIR_SOFT, width=1)

    img.putalpha(ALPHA)
    return img


def render_compact(ev, scale=1.0):
    """三行卡片版（旧形态）：每行多一句理由。"""
    s = max(1.0, float(scale))
    def S(v):
        return int(round(v * s))

    W, PAD, HEAD, ROW, R = S(660), S(20), S(52), S(74), S(12)
    wr = ev.get('winrate') or {}
    rows = [r for r in (wr.get('rows') or []) if r.get('stat')]
    rows.sort(key=lambda r: -(_stat(r) or 0))
    rows = rows[:3]
    tier = TIER_CN.get(wr.get('tier') or '', '')
    hero = ev.get('hero') or (wr.get('hero') or {}).get('name') or '?'
    patch = wr.get('patch') or ''
    best_id = wr.get('best')
    labels = {c['name']: c.get('label') for c in (ev.get('cards') or []) if c.get('name')}

    h = HEAD + max(1, len(rows)) * ROW + S(10)
    img = Image.new('RGBA', (W, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, W - 1, h - 1], radius=R, fill=BG, outline=GOLD_DIM, width=1)

    d.text((PAD, HEAD / 2), hero, font=font(S(21), True), fill=INK, anchor='lm')
    hx = PAD + d.textlength(hero, font=font(S(21), True)) + S(10)
    if tier:
        d.text((hx, HEAD / 2 + S(1)), tier, font=font(S(13)), fill=GOLD, anchor='lm')
    right = ' '.join(x for x in (f'Lv{ev["lv"]}' if ev.get('lv') else '', f'国服 {patch}' if patch else '') if x)
    if right:
        d.text((W - PAD, HEAD / 2), right, font=font(S(12)), fill=MUTED, anchor='rm')
    d.line([PAD, HEAD, W - PAD, HEAD], fill=HAIR, width=1)

    y = HEAD + S(6)
    for r in rows:
        name = r.get('name') or '?'
        mark, col, _ = _mark(r, best_id)
        d.text((PAD + S(2), y + S(24)), mark, font=font(S(17), True), fill=col, anchor='lm')
        img.alpha_composite(_icon(os.path.join(ASSETS, 'aug', f"{r.get('id')}.png"), S(40), S(8), name, col),
                            (PAD + S(28), y + S(6)))
        d.text((PAD + S(82), y + S(24)), name, font=font(S(19), True), fill=INK, anchor='lm')
        d.text((W - PAD, y + S(24)), _fmt(_stat(r)), font=font(S(19), True), fill=col, anchor='rm')
        reason = labels.get(name) or (r.get('label') or '')
        if reason and reason not in ('无匹配', '—', '-'):
            d.text((PAD + S(82), y + S(50)), reason, font=font(S(12)), fill=MUTED, anchor='lm')
        y += ROW
        if r is not rows[-1]:
            d.line([PAD + S(82), y - S(3), W - PAD, y - S(3)], fill=HAIR_SOFT, width=1)

    img.putalpha(ALPHA)
    return img


def _demo(hero='德莱文'):
    return {
        'hero': hero, 'lv': 11,
        'cards': [{'name': '珠光护手', 'label': '技能可暴击，和 R 是乘法'},
                  {'name': '王冠之重', 'label': '叠层转额外AD，配无穷饥渴转冷却'},
                  {'name': '大腕', 'label': '攻速基数低，转化不划算'}],
        'winrate': {
            'tier': 'prismatic', 'patch': '26.22', 'best': 1048,
            'hero': {'name': hero, 'wr': 0.5086},
            'rows': [
                {'id': 1048, 'name': '珠光护手', 'stat': {'games': 243630, 'wr': 0.5444, 'delta': 0.0358},
                 'rankInTier': 3, 'tierTotal': 55},
                {'id': 3132, 'name': '王冠之重', 'stat': {'games': 95402, 'wr': 0.5282, 'delta': 0.0196},
                 'rankInTier': 12, 'tierTotal': 55},
                {'id': 3018, 'name': '大腕', 'stat': {'games': 487690, 'wr': 0.4947, 'delta': -0.0139},
                 'rankInTier': 41, 'tierTotal': 55},
            ],
        },
    }


if __name__ == '__main__':
    ev = _demo(sys.argv[1] if len(sys.argv) > 1 else '德莱文')
    out_dir = os.path.join(os.getcwd(), 'out')
    os.makedirs(out_dir, exist_ok=True)
    for name, fn in (('card', render_card), ('strip', render_strip), ('compact', render_compact)):
        img = fn(ev, scale=2.0)
        p = os.path.join(out_dir, f'panel-{name}-2x.png')
        img.save(p)
        print('saved', p, img.size)

