"""In-game Ranked `~` 1v1 lane matchup solo-kill & playtime power-spike quick-reference card.

Visual & UX contract:
  - Shown ONLY while holding `~` (VK_OEM_3) in Ranked (420/440) in-game. Hidden (0 draw cost) otherwise.
  - Purely click-through (`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`), zero focus stealing.
  - Positioned in the unobstructed right-side mid-upper safe zone (away from center combat,
    bottom-center skill bar, and bottom-right minimap).
  - Compact native Hextech deep-blue & dark-gold card displaying:
      * My portrait vs Enemy portrait + lane badge
      * Lane solo-kill share (QQ 101 `ikillrate`) & overall dual-source matchup delta
      * 1-line tactical conclusion tag (e.g. "对线承压 · 35m+反超")
      * 3-segment playtime winrate curve bars (<25m / 25–35m / 35m+)
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

import panel_design as data

# Logical card dimensions at 1080p (scale = 1.0).
CARD_WIDTH = 344
CARD_HEIGHT = 246

# Hextech palette
HEX_BG = (8, 19, 27, 244)
HEX_CELL_BG = (13, 28, 39, 240)
HEX_BORDER_GOLD = (188, 156, 92, 252)
HEX_INNER_BEVEL = (76, 64, 42, 165)
HEX_RULE = (72, 62, 42, 195)
HEX_AVATAR_BG = (6, 14, 20, 255)

HEX_MY_COLOR = (68, 214, 202, 255)      # Hextech cyan-teal for local player
HEX_MY_BAR_DIM = (42, 146, 140, 225)
HEX_ENEMY_COLOR = (232, 128, 122, 255)  # Warm crimson-coral for lane opponent
HEX_ENEMY_BAR_DIM = (168, 92, 88, 220)
HEX_TRACK_BG = (20, 35, 46, 235)
HEX_MID_TICK = (156, 134, 88, 145)

HEX_IVORY = (240, 230, 210, 255)
HEX_GOLD = (224, 190, 118, 255)
HEX_MUTED = (164, 160, 146, 255)
HEX_POS = (122, 234, 206, 255)
HEX_NEG = (244, 146, 138, 255)


@lru_cache(maxsize=48)
def _font(size: int, bold: bool = False, numeric: bool = False) -> ImageFont.FreeTypeFont:
    name = ('consolab.ttf' if bold else 'consola.ttf') if numeric else ('msyhbd.ttc' if bold else 'msyh.ttc')
    try:
        return ImageFont.truetype(str(Path('C:/Windows/Fonts') / name), max(9, int(size)))
    except OSError:
        return ImageFont.load_default()


def _circle_portrait(champion_id: int | None, size: int) -> Image.Image | None:
    if type(champion_id) is not int or champion_id <= 0 or size < 8:
        return None
    fallback = Path(data.ASSETS) / 'hero' / f'{champion_id}.png'
    path = str(data.icon_path('hero', champion_id, str(fallback)))
    return _circle_portrait_at(champion_id, size, path)


@lru_cache(maxsize=96)
def _circle_portrait_at(champion_id: int, size: int, path: str) -> Image.Image | None:
    try:
        with Image.open(path) as src:
            rgba = src.convert('RGBA')
            inset = max(0, rgba.width // 12)
            if inset and rgba.width > 2 * inset + 4:
                rgba = rgba.crop((inset, inset, rgba.width - inset, rgba.height - inset))
            face = ImageOps.fit(rgba, (size, size), method=Image.Resampling.LANCZOS)
    except (OSError, ValueError):
        return None
    mask = Image.new('L', (size * 2, size * 2), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 2 - 1, size * 2 - 1), fill=255)
    mask = mask.resize((size, size), Image.Resampling.LANCZOS)
    face.putalpha(ImageChops.multiply(face.getchannel('A'), mask))
    return face


def _champion_name(champion_id: int | None) -> str:
    if type(champion_id) is not int or champion_id <= 0:
        return '未匹配'
    try:
        from champion_titles import champion_title
        title = champion_title(champion_id, '')
        if title:
            return title
    except Exception:
        pass
    try:
        import game_states
        for meta in (game_states.CHAMPS or {}).values():
            if isinstance(meta, dict) and meta.get('id') == champion_id and meta.get('zh'):
                return str(meta['zh'])
    except Exception:
        pass
    return f'#{champion_id}'


def _curve_ratio_to_bar_frac(wr: float | None) -> float:
    """Map winrate in [0.42, 0.58] smoothly into [0.14, 0.96] bar width so differences read clearly."""
    if wr is None:
        return 0.0
    clamped = max(0.42, min(0.58, float(wr)))
    return 0.14 + (clamped - 0.42) / 0.16 * 0.82


def compute_matchup_card_anchor(
    viewport_width: int,
    viewport_height: int,
    card_size: tuple[int, int],
) -> tuple[int, int]:
    """Place the card in the right-side upper-middle safe zone (never touching minimap or HUD)."""
    vw = max(1, int(viewport_width))
    vh = max(1, int(viewport_height))
    cw, ch = int(card_size[0]), int(card_size[1])
    margin_r = max(12, round(vw * 0.028))
    x = max(8, vw - cw - margin_r)
    # Keep strictly above bottom-right minimap (~bottom 30% of screen).
    preferred_y = round(vh * 0.24)
    max_y = max(8, round(vh * 0.66) - ch)
    y = max(12, min(preferred_y, max_y))
    return int(x), int(y)


def render_matchup_card(
    card_data: dict[str, Any] | None,
    viewport_width: int,
    viewport_height: int,
) -> tuple[Image.Image, tuple[int, int]] | None:
    """Render the in-game Ranked `~` 1v1 matchup & power-spike card.

    Returns `(image, (anchor_x, anchor_y))` relative to the game viewport, or `None`.
    """
    if not isinstance(card_data, dict) or not card_data.get('myChampionId'):
        return None
    if viewport_width < 640 or viewport_height < 480:
        return None

    scale = max(0.70, min(viewport_height / 1080.0, viewport_width / 1920.0, 2.0))

    def px(v: float) -> int:
        return round(v * scale)

    w = px(CARD_WIDTH)
    h = px(CARD_HEIGHT)
    img = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Outer Hextech frame + inner bevel
    draw.rounded_rectangle(
        (0, 0, w - 1, h - 1),
        radius=max(5, px(8)),
        fill=HEX_BG,
        outline=HEX_BORDER_GOLD,
        width=max(1, px(1.3)),
    )
    draw.rounded_rectangle(
        (px(3), px(3), w - 1 - px(3), h - 1 - px(3)),
        radius=max(4, px(6)),
        outline=HEX_INNER_BEVEL,
        width=1,
    )

    pad = px(13)
    name_font = _font(px(12.5), bold=True)
    lane_font = _font(px(10.5), bold=True)
    label_font = _font(px(10), bold=False)
    metric_font = _font(px(13), bold=True)
    num_font = _font(px(11), bold=True, numeric=True)
    conc_font = _font(px(11.5), bold=True)
    hint_font = _font(px(9.5), bold=False)

    # 1. Header: My portrait + name | VS + lane pill | Enemy name + portrait
    my_id = card_data.get('myChampionId')
    en_id = card_data.get('enemyChampionId')
    avatar_sz = max(24, px(34))
    head_y = px(12)

    # My portrait (left)
    my_ax = pad
    my_ay = head_y
    draw.ellipse((my_ax - 2, my_ay - 2, my_ax + avatar_sz + 1, my_ay + avatar_sz + 1),
                 fill=HEX_AVATAR_BG, outline=HEX_MY_COLOR, width=max(1, px(1.6)))
    my_face = _circle_portrait(my_id, avatar_sz)
    if my_face is not None:
        img.alpha_composite(my_face, (my_ax, my_ay))
    draw.ellipse((my_ax - 2, my_ay - 2, my_ax + avatar_sz + 1, my_ay + avatar_sz + 1),
                 outline=HEX_MY_COLOR, width=max(1, px(1.6)))

    my_name = _champion_name(my_id)
    if len(my_name) > 5:
        my_name = my_name[:4] + '…'
    draw.text((my_ax + avatar_sz + px(8), my_ay + px(3)), my_name, font=name_font, fill=HEX_IVORY)
    draw.text((my_ax + avatar_sz + px(8), my_ay + px(20)), '我方', font=hint_font, fill=HEX_MY_COLOR)

    # Enemy portrait (right)
    en_ax = w - pad - avatar_sz
    en_ay = head_y
    draw.ellipse((en_ax - 2, en_ay - 2, en_ax + avatar_sz + 1, en_ay + avatar_sz + 1),
                 fill=HEX_AVATAR_BG, outline=HEX_ENEMY_COLOR, width=max(1, px(1.6)))
    en_face = _circle_portrait(en_id, avatar_sz)
    if en_face is not None:
        img.alpha_composite(en_face, (en_ax, en_ay))
    else:
        q_w = draw.textlength('?', font=metric_font)
        draw.text((en_ax + (avatar_sz - q_w) / 2, en_ay + px(8)), '?', font=metric_font, fill=HEX_MUTED)
    draw.ellipse((en_ax - 2, en_ay - 2, en_ax + avatar_sz + 1, en_ay + avatar_sz + 1),
                 outline=HEX_ENEMY_COLOR, width=max(1, px(1.6)))

    en_name = _champion_name(en_id) if en_id else '未匹配'
    if len(en_name) > 5:
        en_name = en_name[:4] + '…'
    en_nw = draw.textlength(en_name, font=name_font)
    draw.text((en_ax - px(8) - en_nw, en_ay + px(3)), en_name, font=name_font, fill=HEX_IVORY)
    sub_en = '对位' if en_id else '暂无对位'
    sub_ew = draw.textlength(sub_en, font=hint_font)
    draw.text((en_ax - px(8) - sub_ew, en_ay + px(20)), sub_en, font=hint_font, fill=HEX_ENEMY_COLOR if en_id else HEX_MUTED)

    # Center VS + lane badge
    cx = w // 2
    vs_w = draw.textlength('VS', font=lane_font)
    draw.text((cx - vs_w / 2, head_y + px(2)), 'VS', font=lane_font, fill=HEX_GOLD)
    lane_lbl = str(card_data.get('laneLabel') or '')
    if lane_lbl:
        lw = draw.textlength(lane_lbl, font=lane_font)
        pill_w = round(lw + px(12))
        pill_h = px(16)
        px0 = cx - pill_w // 2
        py0 = head_y + px(19)
        draw.rounded_rectangle(
            (px0, py0, px0 + pill_w - 1, py0 + pill_h - 1),
            radius=px(4),
            fill=(18, 34, 44, 245),
            outline=(140, 114, 66, 220),
            width=1,
        )
        draw.text((cx - lw / 2, py0 + px(1)), lane_lbl, font=lane_font, fill=HEX_GOLD)

    sep1_y = head_y + avatar_sz + px(9)
    draw.line((pad, sep1_y, w - pad, sep1_y), fill=HEX_RULE, width=1)

    # 2. Dual Key Metrics Row: Solo-Kill Rate | Overall Counter Delta
    box_y = sep1_y + px(8)
    box_h = px(44)
    col_gap = px(8)
    col_w = (w - 2 * pad - col_gap) // 2

    solo_rate = card_data.get('soloKillRate')
    solo_games = int(card_data.get('soloKillGames') or 0)
    delta = card_data.get('matchupDelta')

    # Left box: Solo-kill power
    lx0, lx1 = pad, pad + col_w
    draw.rounded_rectangle((lx0, box_y, lx1, box_y + box_h), radius=px(5),
                           fill=HEX_CELL_BG, outline=(74, 88, 96, 175), width=1)
    sk_title = f'对线单杀力 · {solo_games}场' if solo_games > 0 else '对线单杀力'
    draw.text((lx0 + px(8), box_y + px(4)), sk_title, font=label_font, fill=HEX_MUTED)
    if isinstance(solo_rate, (int, float)):
        sr = float(solo_rate)
        if sr >= 0.515:
            sk_txt = f'你占优 {sr * 100:.1f}%'
            sk_col = HEX_POS
        elif sr <= 0.485:
            sk_txt = f'敌方压制 {(1.0 - sr) * 100:.1f}%'
            sk_col = HEX_NEG
        else:
            sk_txt = f'五五开 {sr * 100:.1f}%'
            sk_col = HEX_IVORY
    else:
        sk_txt = '暂无单杀样本'
        sk_col = HEX_MUTED
    draw.text((lx0 + px(8), box_y + px(21)), sk_txt, font=metric_font, fill=sk_col)

    # Right box: Overall matchup delta
    rx0, rx1 = lx1 + col_gap, w - pad
    draw.rounded_rectangle((rx0, box_y, rx1, box_y + box_h), radius=px(5),
                           fill=HEX_CELL_BG, outline=(74, 88, 96, 175), width=1)
    draw.text((rx0 + px(8), box_y + px(4)), '整局克制差 (双源)', font=label_font, fill=HEX_MUTED)
    if isinstance(delta, (int, float)):
        d_pct = float(delta) * 100.0
        d_txt = f'{d_pct:+.1f}%' if abs(d_pct) >= 0.05 else '+0.0%'
        if d_pct >= 0.8:
            d_txt = f'优 {d_txt}'
            d_col = HEX_POS
        elif d_pct <= -0.8:
            d_txt = f'劣 {d_txt}'
            d_col = HEX_NEG
        else:
            d_txt = f'均 {d_txt}'
            d_col = HEX_IVORY
    else:
        d_txt = '暂无克制差'
        d_col = HEX_MUTED
    draw.text((rx0 + px(8), box_y + px(21)), d_txt, font=metric_font, fill=d_col)

    # 3. 1-line tactical conclusion tag
    conc_y = box_y + box_h + px(7)
    conc_h = px(22)
    tone = str(card_data.get('tone') or 'neutral')
    if tone == 'pos':
        c_fill, c_border, c_txt = (12, 38, 42, 236), (48, 178, 166, 220), HEX_POS
    elif tone == 'neg':
        c_fill, c_border, c_txt = (40, 20, 22, 236), (196, 102, 98, 220), HEX_NEG
    else:
        c_fill, c_border, c_txt = (22, 30, 38, 236), (146, 122, 74, 210), HEX_GOLD
    draw.rounded_rectangle((pad, conc_y, w - pad, conc_y + conc_h), radius=px(4),
                           fill=c_fill, outline=c_border, width=1)
    conclusion = str(card_data.get('conclusion') or '')
    cw_txt = draw.textlength(conclusion, font=conc_font)
    draw.text(((w - cw_txt) / 2, conc_y + px(3)), conclusion, font=conc_font, fill=c_txt)

    # 4. 3-segment playtime winrate curve comparison bars (<25m / 25–35m / 35m+)
    curve_top = conc_y + conc_h + px(9)
    draw.text((pad, curve_top), '发力期胜率曲线', font=label_font, fill=HEX_GOLD)
    # Compact right legend: ● 我方  ● 敌方
    leg_en = '敌方'
    leg_my = '我方'
    leg_en_w = draw.textlength(leg_en, font=hint_font)
    leg_my_w = draw.textlength(leg_my, font=hint_font)
    dot_r = max(2, px(3))
    ex_txt = w - pad - leg_en_w
    draw.text((ex_txt, curve_top + px(1)), leg_en, font=hint_font, fill=HEX_MUTED)
    draw.ellipse((ex_txt - px(5) - dot_r * 2, curve_top + px(4), ex_txt - px(5), curve_top + px(4) + dot_r * 2),
                 fill=HEX_ENEMY_COLOR)
    mx_txt = ex_txt - px(16) - dot_r * 2 - leg_my_w
    draw.text((mx_txt, curve_top + px(1)), leg_my, font=hint_font, fill=HEX_MUTED)
    draw.ellipse((mx_txt - px(5) - dot_r * 2, curve_top + px(4), mx_txt - px(5), curve_top + px(4) + dot_r * 2),
                 fill=HEX_MY_COLOR)

    my_curve = card_data.get('myCurve') or {}
    en_curve = card_data.get('enemyCurve') or {}
    rows_spec = (('early', '<25m'), ('mid', '25-35m'), ('late', '35m+'))
    row_start_y = curve_top + px(17)
    row_step = px(21)
    lbl_w = px(48)
    val_w = px(94)
    bar_x0 = pad + lbl_w
    bar_x1 = w - pad - val_w - px(6)
    bar_span = max(30, bar_x1 - bar_x0)
    bar_h = max(3, px(4.5))
    mid_tick_x = bar_x0 + round(bar_span * _curve_ratio_to_bar_frac(0.50))

    for idx, (bkey, blabel) in enumerate(rows_spec):
        ry = row_start_y + idx * row_step
        draw.text((pad, ry + px(1)), blabel, font=num_font, fill=HEX_IVORY)

        my_wr = my_curve.get(bkey)
        en_wr = en_curve.get(bkey)
        my_leads = isinstance(my_wr, (int, float)) and isinstance(en_wr, (int, float)) and my_wr >= en_wr + 0.005
        en_leads = isinstance(my_wr, (int, float)) and isinstance(en_wr, (int, float)) and en_wr >= my_wr + 0.005

        # Top sub-bar: My curve
        by1 = ry + px(2)
        draw.rounded_rectangle((bar_x0, by1, bar_x1, by1 + bar_h), radius=px(2), fill=HEX_TRACK_BG)
        if isinstance(my_wr, (int, float)):
            mw = max(px(4), round(bar_span * _curve_ratio_to_bar_frac(my_wr)))
            draw.rounded_rectangle((bar_x0, by1, bar_x0 + mw, by1 + bar_h), radius=px(2),
                                   fill=HEX_MY_COLOR if not en_leads else HEX_MY_BAR_DIM)

        # Bottom sub-bar: Enemy curve
        by2 = by1 + bar_h + px(2)
        draw.rounded_rectangle((bar_x0, by2, bar_x1, by2 + bar_h), radius=px(2), fill=HEX_TRACK_BG)
        if isinstance(en_wr, (int, float)):
            ew = max(px(4), round(bar_span * _curve_ratio_to_bar_frac(en_wr)))
            draw.rounded_rectangle((bar_x0, by2, bar_x0 + ew, by2 + bar_h), radius=px(2),
                                   fill=HEX_ENEMY_COLOR if not my_leads else HEX_ENEMY_BAR_DIM)

        # Subtle 50% vertical reference hair
        draw.line((mid_tick_x, by1 - 1, mid_tick_x, by2 + bar_h + 1), fill=HEX_MID_TICK, width=1)

        # Right dual percentage readout
        my_s = f'{my_wr * 100:.1f}%' if isinstance(my_wr, (int, float)) else '—'
        en_s = f'{en_wr * 100:.1f}%' if isinstance(en_wr, (int, float)) else '—'
        vx = w - pad - val_w
        draw.text((vx, ry + px(1)), my_s, font=num_font, fill=HEX_POS if my_leads else HEX_IVORY)
        sep_x = vx + draw.textlength(my_s, font=num_font) + px(3)
        draw.text((sep_x, ry + px(1)), '/', font=num_font, fill=HEX_MUTED)
        draw.text((sep_x + px(8), ry + px(1)), en_s, font=num_font,
                  fill=HEX_NEG if en_leads else HEX_MUTED)

    # Subtle bottom-right hint
    hint = '松开 ~ 隐藏'
    hw = draw.textlength(hint, font=hint_font)
    draw.text((w - pad - hw, h - px(14)), hint, font=hint_font, fill=(132, 130, 120, 210))

    anchor = compute_matchup_card_anchor(viewport_width, viewport_height, (w, h))
    return img, anchor


__all__ = [
    'CARD_HEIGHT',
    'CARD_WIDTH',
    'compute_matchup_card_anchor',
    'render_matchup_card',
]
