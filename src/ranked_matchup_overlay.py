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
BOT_DUO_CARD_WIDTH = 398
BOT_DUO_CARD_HEIGHT = 518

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
    return hx.circle_portrait(champion_id, size)


_circle_portrait_at = hx.circle_portrait_at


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


def _draw_left_accent_wash(
    image: Image.Image,
    x0: int,
    y0: int,
    width: int,
    height: int,
    rgb: tuple[int, int, int] = (212, 174, 96),
    max_alpha: int = 28,
) -> None:
    """Subtle left-anchored highlight bar + fading warm wash (zero hard inner box)."""
    w = max(8, int(width))
    h = max(6, int(height))
    u = np.linspace(0.0, 1.0, w, dtype=np.float32)
    fade = np.maximum(0.0, 1.0 - (u ** 0.72))
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[:, :, 0] = rgb[0]
    arr[:, :, 1] = rgb[1]
    arr[:, :, 2] = rgb[2]
    arr[:, :, 3] = np.rint(np.clip(fade * max_alpha, 0, 255)).astype(np.uint8)[None, :]
    image.alpha_composite(Image.fromarray(arr, mode='RGBA'), (int(x0), int(y0)))
    draw = ImageDraw.Draw(image)
    bar_w = max(2, round(width * 0.006))
    draw.rectangle((x0, y0 + 2, x0 + bar_w, y0 + h - 3), fill=(*hx.GOLD_BRIGHT, 235))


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
    if ch > round(vh * 0.30):
        # Taller bot-duo panoramic card sits slightly higher while keeping >= 28% bottom clearance for minimap.
        preferred_y = round(vh * 0.16)
        max_y = max(12, round(vh * 0.69) - ch)
    else:
        preferred_y = round(vh * 0.24)
        max_y = max(8, round(vh * 0.66) - ch)
    y = max(12, min(preferred_y, max_y))
    return int(x), int(y)


def _draw_duo_lane_section(
    img: Image.Image,
    matchup: dict[str, Any] | None,
    *,
    fallback_ally_id: int | None,
    fallback_enemy_id: int | None,
    lane_badge: str,
    is_my_lane: bool,
    top_y: int,
    section_h: int,
    w: int,
    pad: int,
    scale: float,
) -> None:
    """Render one compact lane matchup section (ADC vs ADC or Support vs Support) inside the bot-duo card."""
    def px(v: float) -> int:
        return round(v * scale)

    if is_my_lane:
        _draw_left_accent_wash(img, max(4, px(5)), top_y + px(2), w - px(14), section_h - px(4))

    draw = ImageDraw.Draw(img)
    cx = w // 2
    m = matchup if isinstance(matchup, dict) else {}
    ally_id = m.get('myChampionId') or fallback_ally_id
    enemy_id = m.get('enemyChampionId') or fallback_enemy_id

    avatar_sz = max(22, px(30))
    ring_w = max(2, round(1.6 * scale))
    name_sz = max(10, px(12.4))
    sub_sz = max(8, px(9.2))
    lane_sz = max(9, px(9.8))
    label_sz = max(8, px(9.6))
    metric_num_sz = max(12, px(16.2))
    metric_tag_sz = max(9, px(10.2))
    curve_num_sz = max(9, px(10.5))

    # 1. Sub-header: Ally portrait + name | VS + lane plaque | Enemy name + portrait
    head_y = top_y + px(5)
    hx.composite_metallic_circle(
        img, pad, head_y, avatar_sz, _circle_portrait(ally_id, avatar_sz),
        preset='self' if is_my_lane else 'ally', ring_width=ring_w,
        fallback_text='?' if not ally_id else '', fallback_color=HEX_MUTED,
    )
    en_ax = w - pad - avatar_sz
    hx.composite_metallic_circle(
        img, en_ax, head_y, avatar_sz, _circle_portrait(enemy_id, avatar_sz),
        preset='enemy', ring_width=ring_w,
        fallback_text='?' if not enemy_id else '', fallback_color=HEX_MUTED,
    )
    draw = ImageDraw.Draw(img)

    pill_w = max(px(30), round(hx.measure_mixed(lane_badge, lane_sz, bold=True) + px(12)))
    center_half = max(px(18), pill_w // 2 + px(6))

    ally_name_raw = (str(m.get('myChampionName') or '').strip() or _champion_name(ally_id)) if ally_id else '未匹配'
    ally_nx = pad + avatar_sz + px(8)
    ally_avail_w = max(px(42), (cx - center_half) - ally_nx)
    ally_name, ally_nsz = _fit_header_name(ally_name_raw, ally_avail_w, name_sz)
    hx.draw_mixed_text(
        draw, ally_nx, head_y + px(9), ally_name, ally_nsz, HEX_IVORY,
        bold=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )
    hx.draw_mixed_text(
        draw, ally_nx, head_y + px(23), '本机' if is_my_lane else '我方', sub_sz,
        HEX_GOLD if is_my_lane else HEX_MY_COLOR, bold=True,
    )

    enemy_name_raw = (str(m.get('enemyChampionName') or '').strip() or _champion_name(enemy_id)) if enemy_id else '未匹配'
    enemy_nx = en_ax - px(8)
    enemy_avail_w = max(px(42), enemy_nx - (cx + center_half))
    enemy_name, enemy_nsz = _fit_header_name(enemy_name_raw, enemy_avail_w, name_sz)
    hx.draw_mixed_text(
        draw, enemy_nx, head_y + px(9), enemy_name, enemy_nsz, HEX_IVORY,
        bold=True, align='right', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )
    hx.draw_mixed_text(
        draw, enemy_nx, head_y + px(23), '敌方' if enemy_id else '暂无对位', sub_sz,
        HEX_ENEMY_COLOR if enemy_id else HEX_MUTED, bold=True, align='right',
    )

    hx.draw_mixed_text(
        draw, cx, head_y + px(6), 'VS', max(9, px(10.5)), HEX_GOLD,
        bold=True, numeric_ascii=True, align='center',
    )
    pill_h = px(15)
    px0 = cx - pill_w // 2
    py0 = head_y + px(15)
    lane_plaque = hx.render_chamfer_plaque(
        pill_w, pill_h, max(2, px(2.8)),
        fill_top=(14, 26, 38), fill_bot=(7, 15, 24), fill_alpha=240,
        border_top=hx.GOLD_BRIGHT if is_my_lane else hx.GOLD_ANTIQUE,
        border_mid=hx.GOLD_MAIN if is_my_lane else (150, 122, 68),
        border_bot=hx.GOLD_SHADOW,
        border_alpha=230, border_width=1, inner_groove=False, top_sheen=False,
    )
    img.alpha_composite(lane_plaque, (px0, py0))
    draw = ImageDraw.Draw(img)
    hx.draw_mixed_text(draw, cx, py0 + pill_h / 2.0, lane_badge, lane_sz, HEX_GOLD, bold=True, align='center')

    # 2. Compact De-nested Dual Metrics (Solo-Kill Power | Dual-Source Matchup Delta)
    metrics_y = head_y + avatar_sz + px(8)
    metrics_h = px(32)
    hx.draw_tapered_divider(
        img, cx, metrics_y + px(2), cx, metrics_y + metrics_h - px(2),
        color=hx.GOLD_ANTIQUE, max_alpha=125, diamond=False,
    )
    draw = ImageDraw.Draw(img)

    solo_rate = m.get('soloKillRate')
    solo_games = int(m.get('soloKillGames') or 0)
    delta = m.get('matchupDelta')

    l_cx = pad + (cx - pad) / 2.0
    sk_title = f'对线单杀 · {solo_games}场' if solo_games > 0 else '对线单杀'
    hx.draw_mixed_text(draw, l_cx, metrics_y + px(5), sk_title, label_sz, HEX_MUTED, align='center')
    if isinstance(solo_rate, (int, float)):
        sr = float(solo_rate)
        if sr >= 0.515:
            sk_num, sk_tag, sk_col = f'{sr * 100:.1f}%', '占优', HEX_POS
        elif sr <= 0.485:
            sk_num, sk_tag, sk_col = f'{(1.0 - sr) * 100:.1f}%', '敌压', HEX_NEG
        else:
            sk_num, sk_tag, sk_col = f'{sr * 100:.1f}%', '均势', HEX_IVORY
        num_w = hx.measure_mixed(sk_num, metric_num_sz, bold=True, numeric_ascii=True)
        tag_w = hx.measure_mixed(sk_tag, metric_tag_sz, bold=True)
        gap_nt = px(4)
        sx = l_cx - (num_w + gap_nt + tag_w) / 2.0
        hx.draw_mixed_text(
            draw, sx, metrics_y + px(22), sk_num, metric_num_sz, sk_col,
            bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )
        hx.draw_mixed_text(draw, sx + num_w + gap_nt, metrics_y + px(24), sk_tag, metric_tag_sz, sk_col, bold=True)
    else:
        hx.draw_mixed_text(draw, l_cx, metrics_y + px(22), '暂无样本', max(9, px(11.2)), HEX_MUTED,
                           bold=True, align='center')

    r_cx = cx + (w - pad - cx) / 2.0
    hx.draw_mixed_text(draw, r_cx, metrics_y + px(5), '双源克制差', label_sz, HEX_MUTED, align='center')
    if isinstance(delta, (int, float)):
        d_pct = float(delta) * 100.0
        d_num = f'{d_pct:+.1f}%' if abs(d_pct) >= 0.05 else '+0.0%'
        if d_pct >= 0.8:
            d_tag, d_col = '优势', HEX_POS
        elif d_pct <= -0.8:
            d_tag, d_col = '略劣', HEX_NEG
        else:
            d_tag, d_col = '均势', HEX_IVORY
        num_w = hx.measure_mixed(d_num, metric_num_sz, bold=True, numeric_ascii=True)
        tag_w = hx.measure_mixed(d_tag, metric_tag_sz, bold=True)
        gap_nt = px(4)
        sx = r_cx - (num_w + gap_nt + tag_w) / 2.0
        hx.draw_mixed_text(
            draw, sx, metrics_y + px(22), d_num, metric_num_sz, d_col,
            bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )
        hx.draw_mixed_text(draw, sx + num_w + gap_nt, metrics_y + px(24), d_tag, metric_tag_sz, d_col, bold=True)
    else:
        hx.draw_mixed_text(draw, r_cx, metrics_y + px(22), '暂无数据', max(9, px(11.2)), HEX_MUTED,
                           bold=True, align='center')

    # 3. Compact 3-Segment Playtime Winrate Curve (<25m / 25-35m / 35m+)
    my_curve = m.get('myCurve') or {}
    en_curve = m.get('enemyCurve') or {}
    rows_spec = (('early', '<25m'), ('mid', '25-35m'), ('late', '35m+'))
    row_start_y = metrics_y + metrics_h + px(7)
    row_step = px(20.5)
    lbl_w = px(48)
    val_w = px(94)
    bar_x0 = pad + lbl_w
    bar_x1 = w - pad - val_w - px(8)
    bar_span = max(30, bar_x1 - bar_x0)
    bar_h = max(3, px(3.5))
    mid_tick_x = bar_x0 + round(bar_span * _curve_ratio_to_bar_frac(0.50))

    for idx, (bkey, blabel) in enumerate(rows_spec):
        ry = round(row_start_y + idx * row_step)
        row_cy = ry + px(5)
        hx.draw_mixed_text(draw, pad, row_cy, blabel, curve_num_sz, HEX_IVORY, bold=True, numeric_ascii=True)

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
        by2 = by1 + bar_h + px(2.5)
        hx.draw_luminous_bar(
            img, bar_x0, by2, bar_x1, by2 + bar_h,
            _curve_ratio_to_bar_frac(en_wr) if isinstance(en_wr, (int, float)) else 0.0,
            track_color=HEX_TRACK_BG,
            bar_left=HEX_ENEMY_BAR_LEFT if not my_leads else HEX_ENEMY_BAR_DIM_L,
            bar_right=HEX_ENEMY_BAR_RIGHT if not my_leads else HEX_ENEMY_BAR_DIM_R,
            tip_glow=HEX_ENEMY_TIP if not my_leads else (188, 134, 130),
        )
        draw = ImageDraw.Draw(img)
        draw.line((mid_tick_x, by1 - 1, mid_tick_x, by2 + bar_h + 1), fill=HEX_MID_TICK, width=1)

        my_s = f'{my_wr * 100:.1f}%' if isinstance(my_wr, (int, float)) else '—'
        en_s = f'{en_wr * 100:.1f}%' if isinstance(en_wr, (int, float)) else '—'
        vx = w - pad - val_w
        m_adv = hx.draw_mixed_text(
            draw, vx, row_cy, my_s, curve_num_sz, HEX_POS if my_leads else HEX_IVORY,
            bold=True, numeric_ascii=True,
        )
        s_adv = hx.draw_mixed_text(
            draw, vx + m_adv + px(3), row_cy, '/', curve_num_sz, HEX_MUTED,
            bold=False, numeric_ascii=True,
        )
        hx.draw_mixed_text(
            draw, vx + m_adv + px(6) + s_adv, row_cy, en_s, curve_num_sz,
            HEX_NEG if en_leads else HEX_MUTED, bold=True, numeric_ascii=True,
        )


def _draw_bot_synergy_row(
    img: Image.Image,
    side_label: str,
    side_color: tuple[int, int, int, int],
    ring_preset: str,
    adc_id: int | None,
    sup_id: int | None,
    synergy: dict[str, Any] | None,
    *,
    y_top: int,
    row_h: int,
    w: int,
    pad: int,
    scale: float,
) -> None:
    """Render one compact bot-duo synergy comparison row (Ally or Enemy)."""
    def px(v: float) -> int:
        return round(v * scale)

    draw = ImageDraw.Draw(img)
    cy = y_top + row_h / 2.0
    lbl_sz = max(9, px(10.2))
    main_sz = max(10, px(11.4))
    sub_sz = max(8, px(9.3))
    delta_sz = max(10, px(11.4))

    hx.draw_mixed_text(draw, pad, cy, side_label, lbl_sz, side_color, bold=True)
    av_sz = max(16, px(22))
    av_y = y_top + (row_h - av_sz) // 2
    av1_x = pad + px(28)
    av2_x = av1_x + av_sz + px(4)
    ring_w = max(1, round(1.4 * scale))

    hx.composite_metallic_circle(
        img, av1_x, av_y, av_sz, _circle_portrait(adc_id, av_sz),
        preset=ring_preset, ring_width=ring_w,
        fallback_text='?' if not adc_id else '', fallback_color=HEX_MUTED,
    )
    hx.composite_metallic_circle(
        img, av2_x, av_y, av_sz, _circle_portrait(sup_id, av_sz),
        preset=ring_preset, ring_width=ring_w,
        fallback_text='?' if not sup_id else '', fallback_color=HEX_MUTED,
    )
    draw = ImageDraw.Draw(img)

    info_x = av2_x + av_sz + px(10)
    if not isinstance(synergy, dict) or synergy.get('winRate') is None:
        hx.draw_mixed_text(draw, info_x, cy, '暂无组合样本', max(9, px(10.8)), HEX_MUTED, bold=False)
        return

    wr = float(synergy['winRate']) * 100.0
    games = int(synergy.get('games') or 0)
    adc_wr = synergy.get('adcBaseWr')
    sup_wr = synergy.get('supBaseWr')
    delta_pt = float(synergy.get('synergyDelta') or 0.0) * 100.0
    tone = str(synergy.get('tone') or 'neutral')
    tag = str(synergy.get('label') or '配合均衡')

    if tone == 'pos':
        d_col = HEX_POS
    elif tone == 'neg':
        d_col = HEX_NEG
    else:
        d_col = HEX_IVORY

    wr_txt = f'组合 {wr:.1f}%'
    wr_adv = hx.draw_mixed_text(
        draw, info_x, y_top + px(10), wr_txt, main_sz, HEX_IVORY,
        bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )
    if games > 0:
        hx.draw_mixed_text(
            draw, info_x + wr_adv + px(4), y_top + px(10.5), f'({games}场)', sub_sz, HEX_MUTED,
            bold=False, numeric_ascii=True,
        )

    if isinstance(adc_wr, (int, float)) and isinstance(sup_wr, (int, float)):
        base_txt = f'单 {float(adc_wr) * 100:.1f}% / {float(sup_wr) * 100:.1f}%'
    else:
        base_txt = '单英雄基准缺失'
    hx.draw_mixed_text(draw, info_x, y_top + px(24), base_txt, sub_sz, hx.TEXT_SECONDARY, numeric_ascii=True)

    delta_txt = f'{delta_pt:+.1f}pt {tag}'
    hx.draw_mixed_text(
        draw, w - pad, cy, delta_txt, delta_sz, d_col,
        bold=True, numeric_ascii=True, align='right',
        stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )


def _render_bot_duo_card(
    card_data: dict[str, Any],
    viewport_width: int,
    viewport_height: int,
) -> tuple[Image.Image, tuple[int, int]] | None:
    """Render the panoramic Bot-Duo `~` matchup card (ADC matchup + Support matchup + Duo synergies)."""
    scale = max(0.70, min(viewport_height / 1080.0, viewport_width / 1920.0, 2.0))

    def px(v: float) -> int:
        return round(v * scale)

    w = px(BOT_DUO_CARD_WIDTH)
    h = px(BOT_DUO_CARD_HEIGHT)
    cut = max(6, px(8.5))

    img = hx.render_chamfer_plaque(
        w,
        h,
        cut,
        fill_top=hx.OBSIDIAN_TOP,
        fill_bot=hx.OBSIDIAN_BOT,
        fill_alpha=246,
        border_top=hx.GOLD_SPECULAR,
        border_mid=hx.GOLD_MAIN,
        border_bot=hx.GOLD_SHADOW,
        border_alpha=252,
        border_width=max(1, px(1.2)),
        inner_groove=True,
        top_sheen=True,
        diamond_top=True,
        diamond_bottom=True,
    ).copy()
    draw = ImageDraw.Draw(img)

    pad = px(15)
    cx = w // 2
    title_sz = max(10, px(13.0))
    hint_sz = max(8, px(9.2))
    label_sz = max(9, px(10.2))

    # 1. Top Title Bar
    title_cy = px(20)
    title_txt = str(card_data.get('laneLabel') or '下路双人路对位')
    tw = hx.draw_serif_display(
        draw, cx, title_cy, title_txt, title_sz, HEX_GOLD,
        align='center', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )
    flank = tw / 2.0 + px(10)
    for sign in (-1.0, 1.0):
        hx.draw_hex_diamond(draw, cx + sign * flank, title_cy, max(1.6, 2.0 * scale), (*hx.GOLD_MAIN, 215))

    my_lane = str(card_data.get('myLane') or '')
    role_badge = '本机·下路' if my_lane == 'bottom' else ('本机·辅助' if my_lane == 'utility' else '')
    if role_badge:
        hx.draw_mixed_text(draw, w - pad, title_cy, role_badge, hint_sz, HEX_MY_COLOR, bold=True, align='right')

    sep0_y = px(37)
    hx.draw_tapered_divider(
        img, pad, sep0_y, w - pad, sep0_y,
        color=hx.GOLD_ANTIQUE, max_alpha=185, diamond=False,
    )

    # 2. Section A — ADC vs ADC
    sec_h = px(152)
    sec_a_top = sep0_y + px(4)
    _draw_duo_lane_section(
        img,
        card_data.get('adcMatchup'),
        fallback_ally_id=card_data.get('allyAdcId'),
        fallback_enemy_id=card_data.get('enemyAdcId'),
        lane_badge='下路',
        is_my_lane=(my_lane == 'bottom'),
        top_y=sec_a_top,
        section_h=sec_h,
        w=w,
        pad=pad,
        scale=scale,
    )

    sep1_y = sec_a_top + sec_h + px(3)
    hx.draw_tapered_divider(
        img, pad, sep1_y, w - pad, sep1_y,
        color=hx.GOLD_ANTIQUE, max_alpha=180, diamond=True, diamond_radius=max(1.8, 2.2 * scale),
    )

    # 3. Section B — Support vs Support
    sec_b_top = sep1_y + px(4)
    _draw_duo_lane_section(
        img,
        card_data.get('supportMatchup'),
        fallback_ally_id=card_data.get('allySupportId'),
        fallback_enemy_id=card_data.get('enemySupportId'),
        lane_badge='辅助',
        is_my_lane=(my_lane == 'utility'),
        top_y=sec_b_top,
        section_h=sec_h,
        w=w,
        pad=pad,
        scale=scale,
    )

    sep2_y = sec_b_top + sec_h + px(3)
    hx.draw_tapered_divider(
        img, pad, sep2_y, w - pad, sep2_y,
        color=hx.GOLD_ANTIQUE, max_alpha=180, diamond=True, diamond_radius=max(1.8, 2.2 * scale),
    )

    # 4. Section C — Bot Duo Synergy Comparison
    syn_head_y = sep2_y + px(11)
    draw = ImageDraw.Draw(img)
    hx.draw_mixed_text(draw, pad, syn_head_y, '下路组合配合度', label_sz, HEX_GOLD, bold=True)
    hx.draw_mixed_text(draw, w - pad, syn_head_y, '对比单英雄胜率基准', hint_sz, HEX_MUTED, align='right')

    syn_row_h = px(34)
    row1_y = syn_head_y + px(10)
    _draw_bot_synergy_row(
        img, '我方', HEX_MY_COLOR, 'ally',
        card_data.get('allyAdcId'), card_data.get('allySupportId'),
        card_data.get('allySynergy'),
        y_top=row1_y, row_h=syn_row_h, w=w, pad=pad, scale=scale,
    )

    mid_syn_y = row1_y + syn_row_h + px(2)
    hx.draw_tapered_divider(
        img, pad + px(28), mid_syn_y, w - pad, mid_syn_y,
        color=(136, 120, 84), max_alpha=80, diamond=False,
    )

    row2_y = mid_syn_y + px(2)
    _draw_bot_synergy_row(
        img, '敌方', HEX_ENEMY_COLOR, 'enemy',
        card_data.get('enemyAdcId'), card_data.get('enemySupportId'),
        card_data.get('enemySynergy'),
        y_top=row2_y, row_h=syn_row_h, w=w, pad=pad, scale=scale,
    )

    # 4b. Compact 2v2 Comprehensive Outlook (Estimated) Summary Row
    sep3_y = row2_y + syn_row_h + px(3)
    hx.draw_tapered_divider(
        img, pad, sep3_y, w - pad, sep3_y,
        color=hx.GOLD_ANTIQUE, max_alpha=145, diamond=False,
    )
    outlook = card_data.get('outlook2v2')
    out_y = sep3_y + px(3)
    out_h = px(24)
    out_cy = out_y + out_h / 2.0
    if isinstance(outlook, dict) and isinstance(outlook.get('winRate'), (int, float)):
        o_tone = str(outlook.get('tone') or 'neutral')
        if o_tone == 'pos':
            rib_rgb, o_col = (44, 152, 134), HEX_POS
        elif o_tone == 'neg':
            rib_rgb, o_col = (168, 66, 68), HEX_NEG
        else:
            rib_rgb, o_col = (158, 132, 78), HEX_IVORY
        _draw_feathered_ribbon(img, pad, out_y, w - 2 * pad, out_h, rib_rgb, max_alpha=36)
        draw = ImageDraw.Draw(img)
        hx.draw_mixed_text(draw, pad, out_cy, '2v2 综合估算', max(9, px(10.0)), HEX_GOLD, bold=True)
        o_wr = float(outlook['winRate']) * 100.0
        o_lbl = str(outlook.get('label') or '均势')
        o_val = f'{o_wr:.1f}% {o_lbl}'
        hx.draw_mixed_text(
            draw, cx + px(8), out_cy, o_val, max(10, px(12.2)), o_col,
            bold=True, numeric_ascii=True, align='center',
            stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )
        o_note = str(outlook.get('note') or '不含跨位克制')
        hx.draw_mixed_text(draw, w - pad, out_cy, o_note, max(8, px(8.8)), HEX_MUTED, align='right')
    else:
        draw = ImageDraw.Draw(img)
        hx.draw_mixed_text(draw, pad, out_cy, '2v2 综合估算', max(9, px(10.0)), HEX_GOLD, bold=True)
        hx.draw_mixed_text(draw, w - pad, out_cy, '样本不足 · 不含跨位克制', max(8, px(9.0)), HEX_MUTED, align='right')

    # 5. Footer: compact legend + release hint
    draw = ImageDraw.Draw(img)
    foot_y = h - px(11)
    dr = max(2.0, 2.3 * scale)
    hx.draw_hex_diamond(draw, pad + dr, foot_y, dr, HEX_MY_COLOR)
    w_my = hx.draw_mixed_text(draw, pad + px(8), foot_y, '我方', hint_sz, HEX_MUTED)
    en_dx = pad + px(16) + w_my
    hx.draw_hex_diamond(draw, en_dx + dr, foot_y, dr, HEX_ENEMY_COLOR)
    hx.draw_mixed_text(draw, en_dx + px(8), foot_y, '敌方', hint_sz, HEX_MUTED)

    hx.draw_mixed_text(
        draw, w - pad, foot_y, '松开 ~ 隐藏', hint_sz, (138, 134, 122, 210),
        bold=False, align='right',
    )

    anchor = compute_matchup_card_anchor(viewport_width, viewport_height, (w, h))
    return img, anchor


def render_matchup_card(
    card_data: dict[str, Any] | None,
    viewport_width: int,
    viewport_height: int,
) -> tuple[Image.Image, tuple[int, int]] | None:
    """Render the in-game Ranked `~` matchup card (`solo` 1v1 or `bot_duo` panoramic card).

    Returns `(image, (anchor_x, anchor_y))` relative to the game viewport, or `None`.
    """
    if not isinstance(card_data, dict):
        return None
    if viewport_width < 640 or viewport_height < 480:
        return None
    if card_data.get('kind') == 'bot_duo':
        if not (card_data.get('myChampionId') or card_data.get('allyAdcId') or card_data.get('allySupportId')):
            return None
        return _render_bot_duo_card(card_data, viewport_width, viewport_height)
    if not card_data.get('myChampionId'):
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
    'BOT_DUO_CARD_HEIGHT',
    'BOT_DUO_CARD_WIDTH',
    'CARD_HEIGHT',
    'CARD_WIDTH',
    'compute_matchup_card_anchor',
    'render_matchup_card',
]
