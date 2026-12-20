"""把一次推荐结果画成一张 RGBA 面板图片 (PIL)

不依赖 Qt / GDI：这里直接画出一张带透明通道的图，交给 win_overlay 用
UpdateLayeredWindow 贴到屏幕上，所以「预览图就是游戏里看到的样子」。
离线也能出图，不用开窗口。

配色取自 dist/海克斯强化智库.html 的暗色主题：
    --bg #0a0e16   --panel #101725   --gold #c8aa6e   --ink #e6e6e3   --muted #9a958a
注意：PIL 在 RGBA 图上画半透明色是「覆盖」不是「混合」，所以半透明部分要先画到独立图层，再 alpha_composite。
"""
import os
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
MVP = os.path.dirname(HERE)
ROOT = os.path.dirname(MVP)
ASSETS = os.path.join(ROOT, 'dist', 'assets')

BG = (10, 14, 22, 236)
GOLD = (200, 170, 110, 255)
GOLD_DIM = (107, 84, 40, 255)
INK = (230, 230, 227, 255)
INK2 = (189, 184, 172, 255)
MUTED = (154, 149, 138, 255)
CYAN = (10, 200, 185, 255)
GREEN = (76, 175, 125, 255)
RED = (224, 112, 95, 255)
FAINT = (120, 116, 108, 255)

TIER = {
    'silver': ('银色', (192, 200, 208)),
    'gold': ('金色', (200, 170, 110)),
    'prismatic': ('棱彩', (178, 124, 232)),
}

W = 660
PAD = 22
HEAD_H = 92
ROW_H = 100
FOOT_H = 42
R = 16

_fonts = {}
_hero_map = None


def font(size, bold=False):
    key = (size, bold)
    f = _fonts.get(key)
    if f is None:
        name = 'msyhbd.ttc' if bold else 'msyh.ttc'
        f = ImageFont.truetype(os.path.join('C:/Windows/Fonts', name), size)
        _fonts[key] = f
    return f


def hero_id_of(name):
    """英雄中文名 -> id（用来找 dist/assets/hero/<id>.png）。"""
    global _hero_map
    if _hero_map is None:
        _hero_map = {}
        try:
            import json
            data = json.load(open(os.path.join(MVP, 'data', 'mvp-data.json'), encoding='utf-8'))
            for h in data.get('heroes', []):
                _hero_map[h['name']] = h['id']
        except Exception:
            _hero_map = {}
    return _hero_map.get(name)


def _rounded_icon(path, size, radius, fallback_text, tint):
    """读一张图标并裁成圆角；文件不存在时画一个带首字的色块顶上。"""
    box = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    try:
        src = Image.open(path).convert('RGBA').resize((size, size), Image.LANCZOS)
        mask = Image.new('L', (size, size), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
        box.paste(src, (0, 0), mask)
    except Exception:
        d = ImageDraw.Draw(box)
        d.rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=(255, 255, 255, 12),
                            outline=(*tint[:3], 90), width=1)
        d.text((size / 2, size / 2), fallback_text[:1], font=font(int(size * 0.38), True),
               fill=(*tint[:3], 190), anchor='mm')
    return box


def _pct(x):
    return f'{x * 100:.1f}%'


def render(ev):
    """ev: advise.js 的结果（含 winrate / candidates / cards / hero / lv）。返回 RGBA Image。"""
    wr = ev.get('winrate') or {}
    rows = [r for r in (wr.get('rows') or []) if r.get('stat')][:3]
    tier = wr.get('tier') or 'gold'
    tier_name, tier_rgb = TIER.get(tier, (tier, (200, 170, 110)))
    hero = ev.get('hero') or (wr.get('hero') or {}).get('name') or '?'
    lv = ev.get('lv')
    patch = wr.get('patch') or ''
    best_id = wr.get('best')
    labels = {c['name']: c.get('label') for c in (ev.get('cards') or []) if c.get('name')}

    h = HEAD_H + max(1, len(rows)) * ROW_H + FOOT_H + 8
    img = Image.new('RGBA', (W, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 卡片底 + 金边 + 顶部高光
    d.rounded_rectangle([0, 0, W - 1, h - 1], radius=R, fill=BG, outline=GOLD_DIM, width=2)
    d.rounded_rectangle([R, 0, W - R, 3], radius=2, fill=GOLD)

    # ---- 半透明元素先画在独立图层，再混合 ----
    ov = Image.new('RGBA', (W, h), (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)
    y = HEAD_H + 4
    for r in rows:
        is_best = r.get('id') == best_id
        od.rounded_rectangle([PAD - 6, y + 4, W - PAD + 6, y + ROW_H - 4], radius=12,
                             fill=(200, 170, 110, 30) if is_best else (255, 255, 255, 12))
        if is_best:
            od.rounded_rectangle([PAD - 6, y + 4, PAD - 1, y + ROW_H - 4], radius=2, fill=GOLD)
        y += ROW_H
    od.line([PAD, HEAD_H - 1, W - PAD, HEAD_H - 1], fill=(255, 255, 255, 20), width=1)
    # 档位胶囊
    hero_w = d.textlength(hero, font=font(30, True))
    chip_x = PAD + 56 + 14 + hero_w + 12
    chip_w = d.textlength(tier_name, font=font(19, True)) + 22
    od.rounded_rectangle([chip_x, HEAD_H / 2 - 25, chip_x + chip_w, HEAD_H / 2 + 3], radius=14,
                         fill=(*tier_rgb, 44), outline=(*tier_rgb, 140), width=1)
    img.alpha_composite(ov)

    # ---- 头部 ----
    hid = hero_id_of(hero)
    hero_icon = _rounded_icon(os.path.join(ASSETS, 'hero', f'{hid}.png'), 56, 14, hero, GOLD)
    img.alpha_composite(hero_icon, (PAD, (HEAD_H - 56) // 2))
    x = PAD + 56 + 14
    d.text((x, HEAD_H / 2 - 12), hero, font=font(30, True), fill=INK, anchor='ls')
    d.text((chip_x + chip_w / 2, HEAD_H / 2 - 10), tier_name, font=font(19, True),
           fill=(*tier_rgb, 255), anchor='mm')
    if lv:
        d.text((chip_x + chip_w + 12, HEAD_H / 2 - 10), f'Lv{lv}', font=font(19), fill=MUTED, anchor='lm')
    if patch:
        d.text((W - PAD, HEAD_H / 2 - 10), f'国服 {patch}', font=font(18), fill=MUTED, anchor='rm')

    # ---- 三张候选卡 ----
    y = HEAD_H + 4
    for r in rows:
        st = r.get('stat') or {}
        is_best = r.get('id') == best_id
        icon = _rounded_icon(os.path.join(ASSETS, 'aug', f"{r.get('id')}.png"), 68, 10,
                             r.get('name') or '?', tier_rgb)
        img.alpha_composite(icon, (PAD + 2, y + (ROW_H - 68) // 2))
        tx = PAD + 2 + 68 + 14
        nm = r.get('name') or '?'
        nx = tx
        if is_best:
            d.text((nx, y + ROW_H / 2 - 12), '★', font=font(26, True), fill=GOLD, anchor='ls')
            nx += 30
        room = W - PAD - 10 - 150 - nx          # 右边数字大约占 150px
        while d.textlength(nm, font=font(29, True)) > room and len(nm) > 2:
            nm = nm[:-2] + '…'
        d.text((nx, y + ROW_H / 2 - 12), nm, font=font(29, True), fill=INK, anchor='ls')
        sub = labels.get(r.get('name')) or ''
        if is_best:
            d.text((tx, y + ROW_H / 2 + 24), ('推荐 · ' + sub) if sub else '推荐', font=font(17),
                   fill=CYAN, anchor='ls')
        elif sub and sub != '无匹配':
            d.text((tx, y + ROW_H / 2 + 24), sub, font=font(17), fill=GOLD, anchor='ls')
        # 右侧数字
        rx = W - PAD - 10
        if st.get('low'):
            d.text((rx, y + ROW_H / 2 - 4), '样本少', font=font(24, True), fill=MUTED, anchor='rs')
            d.text((rx, y + ROW_H / 2 + 28), '仅供参考', font=font(17), fill=FAINT, anchor='rs')
        else:
            delta = st.get('delta') or 0.0
            col = GREEN if delta > 0.002 else (RED if delta < -0.002 else INK2)
            d.text((rx, y + ROW_H / 2 - 8), _pct(st.get('wr', 0)), font=font(34, True), fill=col, anchor='rs')
            meta = f"{delta * 100:+.1f}"
            if r.get('rankInTier'):
                meta += f" · #{r['rankInTier']}/{r.get('tierTotal', '?')}"
            d.text((rx, y + ROW_H / 2 + 28), meta, font=font(18), fill=MUTED, anchor='rs')
        y += ROW_H

    # ---- 脚注 ----
    d.text((PAD, h - FOOT_H / 2 + 2), '数字为相对该英雄平均的百分点 · #为本档排名', font=font(16),
           fill=FAINT, anchor='lm')
    return img


# ---------------------------------------------------------------- 数据加强版

WR_JSON = os.path.join(MVP, 'data', 'winrate.json')
_wr = None


def _wrdata():
    """懒加载 winrate.json：用来算「选率」「档内中位」这类只靠单条建议拿不到的数字。"""
    global _wr
    if _wr is None:
        import json
        try:
            _wr = json.load(open(WR_JSON, encoding='utf-8'))
        except Exception:
            _wr = {}
    return _wr


def _tier_median(hero_id, tier):
    """该英雄这一档所有强化的胜率中位数（剔除样本少的）。"""
    data = _wrdata()
    ha = (data.get('ha') or {}).get(str(hero_id)) or {}
    augs = data.get('augments') or {}
    vals = []
    for aid, st in ha.items():
        if not st or len(st) < 3 or st[2]:
            continue
        if (augs.get(aid) or {}).get('rarity') != tier:
            continue
        vals.append(st[1])
    if not vals:
        return None
    vals.sort()
    return vals[len(vals) // 2]


_pick_cache = {}


def _tier_pick(hero_id, tier):
    """该英雄这一档里，每个强化的选率名次 + 选率；用来给「选率」也配上「位次 / 样本多少」。"""
    key = (str(hero_id), tier)
    if key in _pick_cache:
        return _pick_cache[key]
    data = _wrdata()
    ha = (data.get('ha') or {}).get(str(hero_id)) or {}
    augs = data.get('augments') or {}
    hg = _hero_games(hero_id) or 0
    arr = []
    for aid, st in ha.items():
        if not st or len(st) < 3 or st[2]:
            continue
        if (augs.get(aid) or {}).get('rarity') != tier:
            continue
        arr.append((st[0], aid))
    arr.sort(reverse=True)
    total = len(arr)
    out = {
        'rank': {aid: i + 1 for i, (g, aid) in enumerate(arr)},
        'total': total,
        'median_games': arr[total // 2][0] if arr else 0,
        'hg': hg,
    }
    _pick_cache[key] = out
    return out


def _hero_games(hero_id):
    data = _wrdata()
    return ((data.get('heroes') or {}).get(str(hero_id)) or {}).get('games')


_ag_stats = None


def _aug_global():
    """把这档强化在「所有英雄」上的场次加权胜率合起来：判断它到底是通用强，还是只在这个英雄身上强。"""
    global _ag_stats
    if _ag_stats is not None:
        return _ag_stats
    data = _wrdata()
    acc = {}
    for hid, ha in (data.get('ha') or {}).items():
        for aid, st in ha.items():
            if not st or len(st) < 3 or st[2]:
                continue
            g, w = st[0], st[1]
            a = acc.get(aid)
            if a is None:
                acc[aid] = [g, g * w]
            else:
                a[0] += g
                a[1] += g * w
    out = {}
    for aid, (g, gw) in acc.items():
        if g >= 20000:
            out[aid] = (g, gw / g)
    _ag_stats = out
    return out


def _wan(n):
    if not n:
        return '?'
    return f'{n / 10000:.1f}万' if n >= 10000 else str(n)


def _ci95(games, wr):
    """胜率的 95% 置信区间半宽（百分点）。样本越大越窄；用来提醒「这个数字有多稳」。"""
    try:
        n = float(games)
        p = float(wr)
    except (TypeError, ValueError):
        return None
    if n <= 0 or not (0 < p < 1):
        return None
    return 1.96 * (p * (1 - p) / n) ** 0.5 * 100


RICH_W = int(os.environ.get('LOL_PANEL_W', '800'))          # 卡面像素宽（变窄是为了不压住第三张卡）
RICH_K = float(os.environ.get('LOL_PANEL_SCALE', '1.36'))   # 字号/图标缩放，和宽度解耦：改宽度不会把字改小


def render_rich(ev, hero_id=None):
    """信息加强版：每行两列指标（胜率/选率，各带「差多少」和档内位次）+ 分布条；几何按 RICH_W 等比放大。"""
    wr = ev.get('winrate') or {}
    # 同一个海克斯不会在一组候选里出现两次；OCR 误读成同名时宁可少一行，也不能显示重复项
    rows, _seen = [], set()
    for r in (wr.get('rows') or []):
        if not r.get('stat') or r.get('id') in _seen:
            continue
        _seen.add(r.get('id'))
        rows.append(r)
    rows = rows[:3]
    tier = wr.get('tier') or 'gold'
    tier_name, tier_rgb = TIER.get(tier, (tier, (200, 170, 110)))
    hero = ev.get('hero') or (wr.get('hero') or {}).get('name') or '?'
    lv = ev.get('lv')
    patch = wr.get('patch') or ''
    best_id = wr.get('best')
    labels = {c['name']: c.get('label') for c in (ev.get('cards') or []) if c.get('name')}
    hid = hero_id or hero_id_of(hero)
    hg = _hero_games(hid) if hid else None
    med = _tier_median(hid, tier) if hid else None
    hwr = (wr.get('hero') or {}).get('wr')
    pk = _tier_pick(hid, tier) if hid else None

    K = RICH_K

    def s(v):
        return int(round(v * K))

    def f(v, bold=False):
        return font(s(v), bold)

    W = RICH_W
    PAD = s(22)
    HEAD_H = s(94)
    ROW = s(120)
    FOOT_H = s(46)
    R = s(16)
    h = HEAD_H + max(1, len(rows)) * ROW + FOOT_H + s(10)
    img = Image.new('RGBA', (W, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, W - 1, h - 1], radius=R, fill=BG, outline=GOLD_DIM, width=2)
    d.rounded_rectangle([R, 0, W - R, s(3)], radius=2, fill=GOLD)

    ov = Image.new('RGBA', (W, h), (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)
    y = HEAD_H + s(4)
    for r in rows:
        is_best = r.get('id') == best_id
        od.rounded_rectangle([PAD - s(6), y + s(4), W - PAD + s(6), y + ROW - s(4)], radius=s(12),
                             fill=(200, 170, 110, 30) if is_best else (255, 255, 255, 12))
        if is_best:
            od.rounded_rectangle([PAD - s(6), y + s(4), PAD - s(1), y + ROW - s(4)], radius=2, fill=GOLD)
        y += ROW
    od.line([PAD, HEAD_H - 1, W - PAD, HEAD_H - 1], fill=(255, 255, 255, 20), width=1)
    hero_w = d.textlength(hero, font=f(30, True))
    chip_x = PAD + s(56) + s(14) + hero_w + s(12)
    chip_w = d.textlength(tier_name, font=f(19, True)) + s(22)
    od.rounded_rectangle([chip_x, HEAD_H / 2 - s(25), chip_x + chip_w, HEAD_H / 2 + s(3)], radius=s(14),
                         fill=(*tier_rgb, 44), outline=(*tier_rgb, 140), width=1)
    img.alpha_composite(ov)

    # 头部
    hero_icon = _rounded_icon(os.path.join(ASSETS, 'hero', '%s.png' % hid), s(56), s(14), hero, GOLD)
    img.alpha_composite(hero_icon, (PAD, int((HEAD_H - s(56)) / 2)))
    d.text((PAD + s(70), HEAD_H / 2 - s(12)), hero, font=f(30, True), fill=INK, anchor='ls')
    d.text((chip_x + chip_w / 2, HEAD_H / 2 - s(10)), tier_name, font=f(19, True),
           fill=(*tier_rgb, 255), anchor='mm')
    if lv:
        lv_txt = 'Lv%s' % lv
        lv_x = chip_x + chip_w + s(12)
        d.text((lv_x, HEAD_H / 2 - s(10)), lv_txt, font=f(19), fill=MUTED, anchor='lm')
        pick_i = {3: 1, 7: 2, 11: 3, 15: 4}.get(lv)
        if pick_i:
            px_x = lv_x + d.textlength(lv_txt, font=f(19)) + s(10)
            right = W - PAD - s(6)
            if patch:
                right -= max(0, d.textlength('国服 %s' % patch, font=f(18)) + s(14))
            if hwr:
                right -= max(0, d.textlength('该英雄平均 %d%%' % round(hwr * 100), font=f(16)) + s(10))
            tag = '第%s次/4' % pick_i
            # 名字长的时候这里会顶到右边的「该英雄平均」，宁可这次不显示，也不要叠字
            if px_x + d.textlength(tag, font=f(15)) <= right:
                d.text((px_x, HEAD_H / 2 - s(10)), tag, font=f(15), fill=FAINT, anchor='lm')
    if patch:
        d.text((W - PAD, HEAD_H / 2 - s(24)), '国服 %s' % patch, font=f(18), fill=MUTED, anchor='rs')
    if hwr:
        d.text((W - PAD, HEAD_H / 2 + s(2)), '该英雄平均 %.1f%%' % (hwr * 100), font=f(16), fill=FAINT, anchor='rs')

    # 三行共用一条横轴：范围按本组数据自适应，这样三张卡的差距一眼能看出来
    vals = [(x.get('stat') or {}).get('wr') for x in rows if not (x.get('stat') or {}).get('low')]
    vals = [v for v in vals if v]
    if hwr:
        vals.append(hwr)
    if vals:
        lo, hi = min(vals) - 0.015, max(vals) + 0.015
        if hi - lo < 0.06:
            mid = (hi + lo) / 2
            lo, hi = mid - 0.03, mid + 0.03
    else:
        lo, hi = 0.44, 0.60

    # 行：左边名字/场次/分布条，右边两列数字——胜率、选率，各自带差值与本档位次
    y = HEAD_H + s(4)
    for r in rows:
        st = r.get('stat') or {}
        is_best = r.get('id') == best_id
        icon = _rounded_icon(os.path.join(ASSETS, 'aug', '%s.png' % r.get('id')), s(64), s(10),
                             r.get('name') or '?', tier_rgb)
        img.alpha_composite(icon, (PAD + s(2), y + s(28)))
        tx = PAD + s(2) + s(64) + s(14)
        xa = W - PAD - s(196)          # 胜率列中心
        xb = W - PAD - s(60)           # 选率列中心
        nm = r.get('name') or '?'
        nx = tx
        if is_best:
            d.text((nx, y + s(42)), '★', font=f(22, True), fill=GOLD, anchor='ls')
            nx += s(26)
        # 名字长就逐级缩字号，实在放不下再省略号——强化名本身是信息，尽量不要剪
        room = xa - s(60) - nx
        nsize = 27
        for cand in (27, 24, 21, 19):
            if d.textlength(nm, font=f(cand, True)) <= room:
                nsize = cand
                break
        else:
            while d.textlength(nm, font=f(19, True)) > room and len(nm) > 3:
                nm = nm[:-2] + '…'
            nsize = 19
        d.text((nx, y + s(42)), nm, font=f(nsize, True), fill=INK, anchor='ls')

        # 第二行：场次（+ 套路标签 + 全英雄表现）
        bits = []
        games = st.get('games')
        if games:
            bits.append('%s场' % _wan(games))
        sub = labels.get(r.get('name')) or ''
        if is_best and sub and sub != '无匹配':
            bits.append(sub)
        ag = _aug_global().get(str(r.get('id')))
        if ag and ag[0] >= 20000:
            cand = ' · '.join(bits + ['全英雄 %.1f%%' % (ag[1] * 100)])
            if d.textlength(cand, font=f(16)) <= xa - s(60) - tx:
                bits.append('全英雄 %.1f%%' % (ag[1] * 100))
        line2 = ' · '.join(bits)
        d.text((tx, y + s(72)), line2, font=f(16), fill=MUTED, anchor='ls')
        # 冷门强 / 热门偏弱：一个是「没人选但真强」，一个是「大家都在选但其实不强」
        if hg and games and not st.get('low'):
            pr_now = games / hg
            tag = None
            if pr_now < 0.03 and (st.get('delta') or 0) > 0.02:
                tag = ('冷门强', CYAN)
            elif pr_now > 0.15 and (st.get('delta') or 0) < -0.01:
                tag = ('热门偏弱', RED)
            if tag:
                tx2 = tx + d.textlength(line2, font=f(16)) + s(10)
                if tx2 + d.textlength(tag[0], font=f(15)) < xa - s(60):
                    d.text((tx2, y + s(72)), tag[0], font=f(15), fill=tag[1], anchor='ls')

        # 第三行：分布条（横轴按本组自适应；竖线 = 英雄平均）
        bx0, bx1 = tx, min(tx + s(230), xa - s(70))
        by = y + s(94)
        bh = s(7)

        def px(v):
            v = min(max(v, lo), hi)
            return bx0 + (v - lo) / (hi - lo) * (bx1 - bx0)

        od2 = ImageDraw.Draw(img)
        od2.rounded_rectangle([bx0, by, bx1, by + bh], radius=s(3), fill=(255, 255, 255, 16))
        if hwr:
            od2.line([px(hwr), by - s(3), px(hwr), by + bh + s(3)], fill=(*INK2[:3], 120), width=s(1) or 1)
        wv = st.get('wr')
        if wv and not st.get('low'):
            dv = st.get('delta') or 0.0
            col = GREEN if dv > 0.002 else (RED if dv < -0.002 else INK2)
            od2.rounded_rectangle([bx0, by, max(px(wv), bx0 + s(4)), by + bh], radius=s(3), fill=(*col[:3], 225))
            # 置信区间：样本小的时候误差棒会明显变长, 看起来就「虚」
            ci = _ci95(games, wv)
            if ci and ci >= 0.25:
                a = px(wv - ci / 100.0)
                b = px(wv + ci / 100.0)
                od2.line([a, by + bh / 2, b, by + bh / 2], fill=(*col[:3], 150), width=max(1, s(2)))
                od2.line([a, by - s(2), a, by + bh + s(2)], fill=(*col[:3], 150), width=1)
                od2.line([b, by - s(2), b, by + bh + s(2)], fill=(*col[:3], 150), width=1)
            od2.ellipse([px(wv) - s(4), by - 1, px(wv) + s(4), by + bh + 1], fill=(*col[:3], 255))

        # 右列一：胜率 = 数值 + 「差多少 / 本档第几」
        d.text((xa, y + s(26)), '胜率', font=f(13), fill=FAINT, anchor='mm')
        if st.get('low'):
            d.text((xa, y + s(58)), '样本少', font=f(17, True), fill=MUTED, anchor='mm')
            d.text((xa, y + s(86)), '仅供参考', font=f(13), fill=FAINT, anchor='mm')
        else:
            delta = st.get('delta') or 0.0
            col = GREEN if delta > 0.002 else (RED if delta < -0.002 else INK2)
            d.text((xa, y + s(58)), _pct(st.get('wr', 0)), font=f(28, True), fill=col, anchor='mm')
            sub1 = '%.1fpt' % (delta * 100)
            if sub1[0] not in '+-':
                sub1 = '+' + sub1
            if r.get('rankInTier'):
                sub1 += ' · #%s/%s' % (r['rankInTier'], r.get('tierTotal', '?'))
            ci = _ci95(games, st.get('wr'))
            if ci and ci >= 0.25:                      # 样本够大时不显示, 免得满屏 ±0.1
                cand = sub1 + ' ±%.1f' % ci
                if d.textlength(cand, font=f(15)) <= s(134):
                    sub1 = cand
            d.text((xa, y + s(88)), sub1, font=f(15), fill=MUTED, anchor='mm')

        # 右列二：选率 = 数值 + 「差多少 / 本档第几」
        d.text((xb, y + s(26)), '选率', font=f(13), fill=FAINT, anchor='mm')
        if hg and games:
            pr = games / hg
            d.text((xb, y + s(58)), '%.1f%%' % (pr * 100), font=f(24, True), fill=INK, anchor='mm')
            sub2 = ''
            if pk and pk.get('hg'):
                sub2 = '%+.1fpt' % ((pr - pk['median_games'] / pk['hg']) * 100)
                rk = (pk.get('rank') or {}).get(str(r.get('id')))
                if rk:
                    sub2 += ' · #%s/%s' % (rk, pk.get('total', '?'))
            d.text((xb, y + s(88)), sub2 or '—', font=f(15), fill=MUTED, anchor='mm')
        else:
            d.text((xb, y + s(58)), '—', font=f(24, True), fill=FAINT, anchor='mm')
            d.text((xb, y + s(88)), '—', font=f(15), fill=FAINT, anchor='mm')
        y += ROW

    # 脚注：按优先级排好，放不下就从末尾（最不重要的）往前丢，绝不截半个字
    foot = []
    best_row = None
    for r in rows:
        if r.get('id') == best_id:
            best_row = r
            break
    if best_row:
        sb = best_row.get('stat') or {}
        why = '★ %s' % (best_row.get('name') or '?')
        if best_row.get('rankInTier'):
            why += ' 本档 #%s/%s' % (best_row['rankInTier'], best_row.get('tierTotal', '?'))
        if sb.get('delta') is not None and not sb.get('low'):
            why += ' · 比平均 %+.1fpt' % ((sb.get('delta') or 0) * 100)
        foot.append(why)
        # 三张都低于平均时，别让 ★ 看起来像「好选择」
        if not sb.get('low') and (sb.get('delta') or 0) < -0.005 and len(rows) >= 2:
            bad = all(((r.get('stat') or {}).get('delta') or 0) < 0
                      for r in rows if not (r.get('stat') or {}).get('low'))
            if bad:
                foot.append('这组都低于该英雄平均, 按打法需要选')
        if sb.get('games'):
            foot.append('%s场' % _wan(sb['games']))
    if med:
        foot.append('%s中位 %.1f%%' % (tier_name, med * 100))
    # 头两名差得还没误差大时，明说——免得为了 0.1pt 纠结
    ords = [r for r in rows if (r.get('stat') or {}).get('wr')]
    if len(ords) >= 2:
        a, b = ords[0], ords[1]
        sa, sb2 = a.get('stat') or {}, b.get('stat') or {}
        if not sa.get('low') and not sb2.get('low'):
            gap = abs((sa.get('wr') or 0) - (sb2.get('wr') or 0)) * 100
            tol = ((_ci95(sa.get('games'), sa.get('wr')) or 0) +
                   (_ci95(sb2.get('games'), sb2.get('wr')) or 0)) / 2
            if tol and gap < tol:
                foot.append('前两名差 %.1fpt, 在误差内' % gap)
    foot.append('观察统计, 非因果')
    room = W - 2 * PAD
    while foot and d.textlength(' · '.join(foot), font=f(13)) > room:
        foot.pop()
    d.text((PAD, h - FOOT_H / 2 + s(2)), ' · '.join(foot), font=f(13), fill=FAINT, anchor='lm')
    return img


def render_bytes(ev):
    import io
    b = io.BytesIO()
    render(ev).save(b, format='PNG')
    return b.getvalue()
