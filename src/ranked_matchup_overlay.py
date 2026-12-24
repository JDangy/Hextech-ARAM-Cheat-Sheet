"""In-game Ranked `~` 1v1 lane matchup solo-kill & playtime power-spike quick-reference card.

Visual & UX contract:
  - Shown ONLY while holding `~` (VK_OEM_3) in Ranked (420/440) in-game. Hidden (0 draw cost) otherwise.
  - Purely click-through (`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`), zero focus stealing.
  - Positioned in the unobstructed right-side mid-upper safe zone (away from center combat,
    bottom-center skill bar, and bottom-right minimap).
  - Native Hextech playbook aesthetic (`docs/images/playbook.png`):
      * 45-degree chamfered obsidian gradient plate with 1px metallic gold gradient border,
        recessed dark inner groove, and top/bottom micro-diamond nodes
      * ZERO nested inner boxes ("去套娃"): generous whitespace + tapered metallic hairlines +
        oversized Beaufort numeric contrast (`62.7%` vs `-1.1%`)
      * Subtle horizontally-feathered tactical conclusion ribbon (no hard inner box)
      * Sleek recessed Hextech dual-tone luminous playtime power-spike tracks (<25m / 25-35m / 35m+)
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageOps

import panel_design as data
import ranked_ui_style as hx

# Logical card dimensions at 1080p (scale = 1.0).
CARD_WIDTH = 362
CARD_HEIGHT = 266

# Restrained Hextech palette tokens
HEX_MY_COLOR = hx.SEM_TEAL               # #2BC4B3 restrained Hextech teal for local player
HEX_MY_BAR_LEFT = (18, 92, 90)
HEX_MY_BAR_RIGHT = (48, 200, 184)
HEX_MY_BAR_DIM_L = (16, 62, 64)
HEX_MY_BAR_DIM_R = (38, 128, 124)
HEX_MY_TIP = (176, 240, 232)

HEX_ENEMY_COLOR = hx.SEM_NEG             # #D96868 restrained muted crimson for opponent
HEX_ENEMY_BAR_LEFT = (104, 42, 44)
HEX_ENEMY_BAR_RIGHT = (212, 102, 98)
HEX_ENEMY_BAR_DIM_L = (72, 34, 36)
HEX_ENEMY_BAR_DIM_R = (146, 76, 74)
HEX_ENEMY_TIP = (242, 178, 172)

HEX_TRACK_BG = (11, 21, 33, 232)
HEX_MID_TICK = (186, 156, 94, 175)

HEX_IVORY = hx.TEXT_IVORY
HEX_GOLD = (223, 192, 122, 255)
HEX_MUTED = hx.TEXT_MUTED
HEX_POS = hx.SEM_POS
HEX_NEG = hx.SEM_NEG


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
    mask = Image.new('L', (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    mask = mask.resize((size, size), Image.Resampling.BOX)
    face.putalpha(ImageChops.multiply(face.getchannel('A'), mask))
    return face


_HERO_SHORT_NAMES = {
    20: '努努',
    136: '龙王',
    888: '烈娜塔',
}


@lru_cache(maxsize=1)
def _bundled_champion_names() -> dict[int, str]:
    """Load concise champion names (`id -> zh`) from bundled `champion-names.json`."""
    import json
    candidates = (
        Path(__file__).resolve().parent.parent / 'data' / 'champion-names.json',
        Path(data.ASSETS).parent.parent / 'mvp' / 'data' / 'champion-names.json',
    )
    for path in candidates:
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if isinstance(raw, dict):
            mapping = {
                int(meta['id']): str(meta['zh']).strip()
                for meta in raw.values()
                if isinstance(meta, dict) and isinstance(meta.get('id'), int) and str(meta.get('zh') or '').strip()
            }
            if mapping:
                return mapping
    return {}


def _champion_name(champion_id: int | None) -> str:
    """Resolve concise champion name (e.g. `德莱厄斯`, `凯尔`) before long epithets (`诺克萨斯之手`)."""
    if type(champion_id) is not int or champion_id <= 0:
        return '未匹配'
    if champion_id in _HERO_SHORT_NAMES:
        return _HERO_SHORT_NAMES[champion_id]
    try:
        import game_states
        for meta in (game_states.CHAMPS or {}).values():
            if isinstance(meta, dict) and meta.get('id') == champion_id and meta.get('zh'):
                name = str(meta['zh']).strip()
                if name:
                    return name
    except Exception:
        pass
    bundled = _bundled_champion_names().get(champion_id)
    if bundled:
        return bundled
    try:
        from champion_titles import champion_title
        title = champion_title(champion_id, '')
        if title:
            return title
    except Exception:
        pass
    return f'#{champion_id}'


def _fit_header_name(name: str, max_width: float, base_size: int) -> tuple[str, int]:
    """Keep concise & up-to-6-char Chinese names intact by stepping down font size before ellipsizing."""
    min_sz = max(9, base_size - 3)
    for sz in range(base_size, min_sz - 1, -1):
        if hx.measure_mixed(name, sz, bold=True) <= max_width:
            return name, sz
    return hx.fit_mixed_text(name, max_width, min_sz, bold=True), min_sz


def _curve_ratio_to_bar_frac(wr: float | None) -> float:
    """Map winrate in [0.42, 0.58] smoothly into [0.14, 0.96] bar width so differences read clearly."""
    if wr is None:
        return 0.0
    clamped = max(0.42, min(0.58, float(wr)))
    return 0.14 + (clamped - 0.42) / 0.16 * 0.82


def _draw_feathered_ribbon(
    image: Image.Image,
    x0: int,
    y0: int,
    width: int,
    height: int,
    rgb: tuple[int, int, int],
    max_alpha: int = 58,
) -> None:
    """Soft horizontally-feathered translucent ribbon (no hard inner box walls)."""
    w = max(8, int(width))
    h = max(4, int(height))
    u = np.linspace(0.0, 1.0, w, dtype=np.float32)
    fade = np.maximum(0.0, np.sin(u * np.pi)) ** 0.75
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[:, :, 0] = rgb[0]
    arr[:, :, 1] = rgb[1]
    arr[:, :, 2] = rgb[2]
    arr[:, :, 3] = np.rint(np.clip(fade * max_alpha, 0, 255)).astype(np.uint8)[None, :]
    image.alpha_composite(Image.fromarray(arr, mode='RGBA'), (int(x0), int(y0)))


def compute_matchup_card_anchor(
    viewport_width: int,
    viewport_height: int,
    card_size: tuple[int, int],
) -> tuple[int, int]:
    """Place the card in the right-side upper-middle safe zone (never touching minimap or HUD)."""
    vw = max(1, int(viewport_width))
    vh = max(1, int(viewport_height))
    cw, ch = int(card_size[0]), int(card_size[1])
    margin_r = max(12, round(vw * 0.026))
    x = max(8, vw - cw - margin_r)
    preferred_y = round(vh * 0.24)
    max_y = max(8, round(vh * 0.66) - ch)
    y = max(12, min(preferred_y, max_y))
    return int(x), int(y)


def render_matchup_card(
    card_data: dict[str, Any] | None,
    viewport_width: int,
    viewport_height: int,
) -> tuple[Image.Image, tuple[int, int]] | None:
    """Render the in-game Ranked `~` 1v1 matchup & power-spike card (de-nested Hextech craft).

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
    cut = max(6, px(8.5))

    # 45-degree chamfered obsidian metallic plate (top & bottom subtle diamond nodes)
    img = hx.render_chamfer_plaque(
        w,
        h,
        cut,
        fill_top=hx.OBSIDIAN_TOP,
        fill_bot=hx.OBSIDIAN_BOT,
        fill_alpha=244,
        border_top=hx.GOLD_SPECULAR,
        border_mid=hx.GOLD_MAIN,
        border_bot=hx.GOLD_SHADOW,
        border_alpha=250,
        border_width=max(1, px(1.2)),
        inner_groove=True,
        top_sheen=True,
        diamond_top=True,
        diamond_bottom=True,
    ).copy()
    draw = ImageDraw.Draw(img)

    pad = px(16)
    name_sz = max(10, px(13.2))
    lane_sz = max(9, px(10.4))
    label_sz = max(9, px(10.4))
    hero_num_sz = max(15, px(23.5))
    sub_tag_sz = max(9, px(11.2))
    num_sz = max(9, px(11.2))
    conc_sz = max(10, px(12.2))
    hint_sz = max(8, px(9.4))

    # 1. Header: My portrait + name | VS + chamfered lane plaque | Enemy name + portrait
    my_id = card_data.get('myChampionId')
    en_id = card_data.get('enemyChampionId')
    avatar_sz = max(26, px(36))
    ring_w = max(2, round(1.8 * scale))
    head_y = px(15)

    my_ax = pad
    my_ay = head_y
    hx.composite_metallic_circle(
        img, my_ax, my_ay, avatar_sz, _circle_portrait(my_id, avatar_sz),
        preset='ally', ring_width=ring_w,
    )
    en_ax = w - pad - avatar_sz
    en_ay = head_y
    hx.composite_metallic_circle(
        img, en_ax, en_ay, avatar_sz, _circle_portrait(en_id, avatar_sz),
        preset='enemy', ring_width=ring_w,
        fallback_text='?' if not en_id else '',
        fallback_color=HEX_MUTED,
    )
    draw = ImageDraw.Draw(img)

    cx = w // 2
    lane_lbl = str(card_data.get('laneLabel') or '')
    pill_w = max(px(28), round(hx.measure_mixed(lane_lbl, lane_sz, bold=True) + px(14))) if lane_lbl else px(24)
    center_half = max(px(16), pill_w // 2 + px(6))

    my_name_raw = str(card_data.get('myChampionName') or '').strip() or _champion_name(my_id)
    my_name_x = my_ax + avatar_sz + px(9)
    my_avail_w = max(px(40), (cx - center_half) - my_name_x)
    my_name, my_name_sz = _fit_header_name(my_name_raw, my_avail_w, name_sz)
    hx.draw_mixed_text(
        draw, my_name_x, my_ay + px(11), my_name, my_name_sz, HEX_IVORY,
        bold=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )
    hx.draw_mixed_text(
        draw, my_name_x, my_ay + px(27), '我方', hint_sz, HEX_MY_COLOR,
        bold=True,
    )

    en_name_raw = (str(card_data.get('enemyChampionName') or '').strip() or _champion_name(en_id)) if en_id else '未匹配'
    en_name_x = en_ax - px(9)
    en_avail_w = max(px(40), en_name_x - (cx + center_half))
    en_name, en_name_sz = _fit_header_name(en_name_raw, en_avail_w, name_sz)
    hx.draw_mixed_text(
        draw, en_name_x, en_ay + px(11), en_name, en_name_sz, HEX_IVORY,
        bold=True, align='right', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )
    sub_en = '对位' if en_id else '暂无对位'
    hx.draw_mixed_text(
        draw, en_name_x, en_ay + px(27), sub_en, hint_sz,
        HEX_ENEMY_COLOR if en_id else HEX_MUTED, bold=True, align='right',
    )

    hx.draw_mixed_text(
        draw, cx, head_y + px(8), 'VS', max(10, px(12.0)), HEX_GOLD,
        bold=True, numeric_ascii=True, align='center',
    )
    if lane_lbl:
        pill_h = px(17)
        px0 = cx - pill_w // 2
        py0 = head_y + px(19)
        lane_plaque = hx.render_chamfer_plaque(
            pill_w, pill_h, max(2, px(3.2)),
            fill_top=(14, 26, 38), fill_bot=(7, 15, 24), fill_alpha=240,
            border_top=hx.GOLD_BRIGHT, border_mid=(168, 134, 72), border_bot=hx.GOLD_SHADOW,
            border_alpha=225, border_width=1, inner_groove=False, top_sheen=False,
        )
        img.alpha_composite(lane_plaque, (px0, py0))
        draw = ImageDraw.Draw(img)
        hx.draw_mixed_text(draw, cx, py0 + pill_h / 2.0, lane_lbl, lane_sz, HEX_GOLD, bold=True, align='center')

    # Tapered metallic gold separator below header
    sep1_y = head_y + avatar_sz + px(11)
    hx.draw_tapered_divider(
        img, pad, sep1_y, w - pad, sep1_y,
        color=hx.GOLD_ANTIQUE, max_alpha=185, diamond=True, diamond_radius=max(2.0, 2.3 * scale),
    )

    # 2. De-nested Dual Hero Metrics (ZERO inner boxes — pure whitespace + vertical hairline)
    metrics_top = sep1_y + px(10)
    metrics_h = px(50)
    hx.draw_tapered_divider(
        img, cx, metrics_top + px(3), cx, metrics_top + metrics_h - px(3),
        color=hx.GOLD_ANTIQUE, max_alpha=140, diamond=False,
    )
    draw = ImageDraw.Draw(img)

    solo_rate = card_data.get('soloKillRate')
    solo_games = int(card_data.get('soloKillGames') or 0)
    delta = card_data.get('matchupDelta')

    # Left column: Solo-Kill Power (oversized Beaufort hero figure + crisp status cue)
    l_cx = pad + (cx - pad) / 2.0
    sk_title = f'对线单杀力 · {solo_games}场' if solo_games > 0 else '对线单杀力'
    hx.draw_mixed_text(draw, l_cx, metrics_top + px(7), sk_title, label_sz, HEX_MUTED, bold=False, align='center')

    if isinstance(solo_rate, (int, float)):
        sr = float(solo_rate)
        if sr >= 0.515:
            sk_num, sk_tag, sk_col = f'{sr * 100:.1f}%', '占优', HEX_POS
        elif sr <= 0.485:
            sk_num, sk_tag, sk_col = f'{(1.0 - sr) * 100:.1f}%', '敌压', HEX_NEG
        else:
            sk_num, sk_tag, sk_col = f'{sr * 100:.1f}%', '均势', HEX_IVORY
        num_w = hx.measure_mixed(sk_num, hero_num_sz, bold=True, numeric_ascii=True)
        tag_w = hx.measure_mixed(sk_tag, sub_tag_sz, bold=True)
        gap_nt = px(5)
        start_x = l_cx - (num_w + gap_nt + tag_w) / 2.0
        hx.draw_mixed_text(
            draw, start_x, metrics_top + px(32), sk_num, hero_num_sz, sk_col,
            bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )
        hx.draw_mixed_text(
            draw, start_x + num_w + gap_nt, metrics_top + px(35), sk_tag, sub_tag_sz, sk_col,
            bold=True,
        )
    else:
        hx.draw_mixed_text(draw, l_cx, metrics_top + px(32), '暂无样本', max(10, px(13)), HEX_MUTED,
                           bold=True, align='center')

    # Right column: Overall Matchup Delta (oversized Beaufort hero figure)
    r_cx = cx + (w - pad - cx) / 2.0
    hx.draw_mixed_text(draw, r_cx, metrics_top + px(7), '整局克制差 · 双源', label_sz, HEX_MUTED, bold=False, align='center')

    if isinstance(delta, (int, float)):
        d_pct = float(delta) * 100.0
        d_num = f'{d_pct:+.1f}%' if abs(d_pct) >= 0.05 else '+0.0%'
        if d_pct >= 0.8:
            d_tag, d_col = '优势', HEX_POS
        elif d_pct <= -0.8:
            d_tag, d_col = '略劣', HEX_NEG
        else:
            d_tag, d_col = '均势', HEX_IVORY
        num_w = hx.measure_mixed(d_num, hero_num_sz, bold=True, numeric_ascii=True)
        tag_w = hx.measure_mixed(d_tag, sub_tag_sz, bold=True)
        gap_nt = px(5)
        start_x = r_cx - (num_w + gap_nt + tag_w) / 2.0
        hx.draw_mixed_text(
            draw, start_x, metrics_top + px(32), d_num, hero_num_sz, d_col,
            bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )
        hx.draw_mixed_text(
            draw, start_x + num_w + gap_nt, metrics_top + px(35), d_tag, sub_tag_sz, d_col,
            bold=True,
        )
    else:
        hx.draw_mixed_text(draw, r_cx, metrics_top + px(32), '暂无数据', max(10, px(13)), HEX_MUTED,
                           bold=True, align='center')

    # 3. Subtle Feathered Tactical Conclusion Ribbon (NO heavy nested border box!)
    conc_y = metrics_top + metrics_h + px(6)
    conc_h = px(24)
    tone = str(card_data.get('tone') or 'neutral')
    if tone == 'pos':
        rib_rgb, line_rgb, c_txt = (43, 196, 179), (43, 196, 179), HEX_POS
    elif tone == 'neg':
        rib_rgb, line_rgb, c_txt = (217, 104, 104), (206, 104, 100), (236, 152, 146, 255)
    else:
        rib_rgb, line_rgb, c_txt = (200, 162, 86), (186, 154, 92), HEX_GOLD

    _draw_feathered_ribbon(img, pad, conc_y, w - 2 * pad, conc_h, rib_rgb, max_alpha=46)
    hx.draw_tapered_divider(img, pad, conc_y, w - pad, conc_y, color=line_rgb, max_alpha=150, diamond=False)
    hx.draw_tapered_divider(img, pad, conc_y + conc_h, w - pad, conc_y + conc_h, color=line_rgb, max_alpha=150, diamond=False)
    draw = ImageDraw.Draw(img)

    conclusion = str(card_data.get('conclusion') or '')
    conc_cy = conc_y + conc_h / 2.0
    if conclusion:
        cw_txt = hx.draw_mixed_text(
            draw, cx, conc_cy, conclusion, conc_sz, c_txt,
            bold=True, numeric_ascii=True, align='center',
            stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )
        pip_off = cw_txt / 2.0 + px(9)
        for sign in (-1.0, 1.0):
            hx.draw_hex_diamond(draw, cx + sign * pip_off, conc_cy, max(1.6, 1.9 * scale), (*line_rgb, 215))

    # 4. 3-Segment Playtime Winrate Curve with Sleek Hextech Dual-Tone Luminous Tracks
    curve_top = conc_y + conc_h + px(13)
    hx.draw_mixed_text(draw, pad, curve_top, '发力期胜率曲线', label_sz, HEX_GOLD, bold=True)

    # Diamond legend on top right: ◆ 我方  ◆ 敌方
    leg_en_w = hx.measure_mixed('敌方', hint_sz, bold=False)
    leg_my_w = hx.measure_mixed('我方', hint_sz, bold=False)
    dr = max(2.2, 2.6 * scale)
    ex_txt = w - pad - leg_en_w
    hx.draw_mixed_text(draw, ex_txt, curve_top, '敌方', hint_sz, HEX_MUTED)
    hx.draw_hex_diamond(draw, ex_txt - px(6), curve_top, dr, HEX_ENEMY_COLOR)
    mx_txt = ex_txt - px(18) - leg_my_w
    hx.draw_mixed_text(draw, mx_txt, curve_top, '我方', hint_sz, HEX_MUTED)
    hx.draw_hex_diamond(draw, mx_txt - px(6), curve_top, dr, HEX_MY_COLOR)

    my_curve = card_data.get('myCurve') or {}
    en_curve = card_data.get('enemyCurve') or {}
    rows_spec = (('early', '<25m'), ('mid', '25-35m'), ('late', '35m+'))
    row_start_y = curve_top + px(17)
    row_step = px(23)
    lbl_w = px(52)
    val_w = px(98)
    bar_x0 = pad + lbl_w
    bar_x1 = w - pad - val_w - px(8)
    bar_span = max(30, bar_x1 - bar_x0)
    bar_h = max(3, px(4.0))
    mid_tick_x = bar_x0 + round(bar_span * _curve_ratio_to_bar_frac(0.50))

    for idx, (bkey, blabel) in enumerate(rows_spec):
        ry = row_start_y + idx * row_step
        row_cy = ry + px(6)
        hx.draw_mixed_text(draw, pad, row_cy, blabel, num_sz, HEX_IVORY, bold=True, numeric_ascii=True)

        my_wr = my_curve.get(bkey)
        en_wr = en_curve.get(bkey)
        my_leads = isinstance(my_wr, (int, float)) and isinstance(en_wr, (int, float)) and my_wr >= en_wr + 0.005
        en_leads = isinstance(my_wr, (int, float)) and isinstance(en_wr, (int, float)) and en_wr >= my_wr + 0.005

        by1 = ry + px(1)
        hx.draw_luminous_bar(
            img, bar_x0, by1, bar_x1, by1 + bar_h,
            _curve_ratio_to_bar_frac(my_wr) if isinstance(my_wr, (int, float)) else 0.0,
            track_color=HEX_TRACK_BG,
            bar_left=HEX_MY_BAR_LEFT if not en_leads else HEX_MY_BAR_DIM_L,
            bar_right=HEX_MY_BAR_RIGHT if not en_leads else HEX_MY_BAR_DIM_R,
            tip_glow=HEX_MY_TIP if not en_leads else (122, 186, 180),
        )

        by2 = by1 + bar_h + px(3)
        hx.draw_luminous_bar(
            img, bar_x0, by2, bar_x1, by2 + bar_h,
            _curve_ratio_to_bar_frac(en_wr) if isinstance(en_wr, (int, float)) else 0.0,
            track_color=HEX_TRACK_BG,
            bar_left=HEX_ENEMY_BAR_LEFT if not my_leads else HEX_ENEMY_BAR_DIM_L,
            bar_right=HEX_ENEMY_BAR_RIGHT if not my_leads else HEX_ENEMY_BAR_DIM_R,
            tip_glow=HEX_ENEMY_TIP if not my_leads else (188, 134, 130),
        )
        draw = ImageDraw.Draw(img)

        # Crisp 50% antique-gold vertical reference tick
        draw.line((mid_tick_x, by1 - 2, mid_tick_x, by2 + bar_h + 2), fill=HEX_MID_TICK, width=1)

        # Right dual percentage readout in Beaufort bold
        my_s = f'{my_wr * 100:.1f}%' if isinstance(my_wr, (int, float)) else '—'
        en_s = f'{en_wr * 100:.1f}%' if isinstance(en_wr, (int, float)) else '—'
        vx = w - pad - val_w
        m_adv = hx.draw_mixed_text(
            draw, vx, row_cy, my_s, num_sz, HEX_POS if my_leads else HEX_IVORY,
            bold=True, numeric_ascii=True,
        )
        s_adv = hx.draw_mixed_text(
            draw, vx + m_adv + px(3), row_cy, '/', num_sz, HEX_MUTED,
            bold=False, numeric_ascii=True,
        )
        hx.draw_mixed_text(
            draw, vx + m_adv + px(6) + s_adv, row_cy, en_s, num_sz,
            HEX_NEG if en_leads else HEX_MUTED, bold=True, numeric_ascii=True,
        )

    # Subtle bottom-right hint
    hx.draw_mixed_text(
        draw, w - pad, h - px(11), '松开 ~ 隐藏', hint_sz, (138, 134, 122, 210),
        bold=False, align='right',
    )

    anchor = compute_matchup_card_anchor(viewport_width, viewport_height, (w, h))
    return img, anchor


__all__ = [
    'CARD_HEIGHT',
    'CARD_WIDTH',
    'compute_matchup_card_anchor',
    'render_matchup_card',
]
