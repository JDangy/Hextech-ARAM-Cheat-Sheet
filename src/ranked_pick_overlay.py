"""Bottom-edge BP late-pick weighted Top 3 recommendation plaque & hover breakdown renderer.

Visual & UX contract:
  - Reuses the exact bottom-outside centered slot of LeagueClientUx that stays empty while
    the local player has not yet locked a champion.
  - Strictly mutually exclusive with the bottom recommended rune bar:
      * Late-pick & local player unlocked -> show `尾选推荐(分路)` Top 3 plaque
      * Local player locks in -> immediately hide and hand off the slot to the rune bar
  - Native Hextech metallic obsidian-gold 45-degree chamfered plaque (`46px` tall @ 1280x720):
      [尾选推荐(中路)] | [Avatar #1 +3.6%]  [Avatar #2 +2.9%]  [Avatar #3 +2.4%]
  - Hovering any candidate portrait floats a single-line ultra-thin breakdown plaque cleanly
    above the client's 1px bottom gold border (e.g. `沙皇 · 对位 +5.4% · 队友 +1.2% · 补AP`).
  - Zero focus stealing (`WS_EX_NOACTIVATE` + `MA_NOACTIVATE`), 100% pure offline rendering.
"""
from __future__ import annotations

from typing import Any

from PIL import Image, ImageDraw

from ranked_matchup_overlay import _champion_name
from ranked_rune_overlay import (
    BAR_HEIGHT,
    CLIENT_BOTTOM_BORDER_CLEARANCE,
    OUTER_BOTTOM_GAP,
    SCREEN_MARGIN,
    TIP_GAP,
    TIP_HEIGHT,
    compute_rune_bar_geometry,
    compute_rune_tooltip_geometry,
)
import ranked_ui_style as hx

PORTRAIT_SIZE = 30

HEX_GOLD = (223, 192, 122, 255)
HEX_IVORY = hx.TEXT_IVORY
HEX_MUTED = hx.TEXT_MUTED
HEX_POS = hx.SEM_POS
HEX_NEG = hx.SEM_NEG
HEX_TEAL = hx.SEM_TEAL


def compute_late_pick_bar_geometry(
    monitor: dict[str, int],
    client_rect: tuple[int, int, int, int],
    bar_size: tuple[int, int],
    *,
    work_area: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Place the late-pick plaque centered outside the client bottom edge with taskbar clamping."""
    return compute_rune_bar_geometry(monitor, client_rect, bar_size, work_area=work_area)


def compute_late_pick_tooltip_geometry(
    monitor: dict[str, int],
    bar_geo: dict[str, Any],
    tip_size: tuple[int, int],
    client_rect: tuple[int, int, int, int],
    *,
    work_area: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Place the single-line breakdown tooltip cleanly above the bar without slicing client border."""
    return compute_rune_tooltip_geometry(monitor, bar_geo, tip_size, client_rect, work_area=work_area)


def _format_pct_delta(val: float | None) -> str:
    if not isinstance(val, (int, float)):
        return '+0.0%'
    pct = float(val) * 100.0
    if abs(pct) < 0.05:
        return '+0.0%'
    return f'{pct:+.1f}%'


def _delta_color(val: float | None) -> tuple[int, int, int, int]:
    if not isinstance(val, (int, float)):
        return HEX_MUTED
    pct = float(val) * 100.0
    if pct >= 0.4:
        return HEX_POS
    if pct <= -0.4:
        return HEX_NEG
    return HEX_IVORY


def build_late_pick_hover_segments(
    rec: dict[str, Any] | None,
    *,
    champion_name: str | None = None,
) -> list[tuple[str, bool, tuple[int, int, int, int]]]:
    """Build colored single-line breakdown segments for a hovered late-pick recommendation."""
    if not isinstance(rec, dict) or not rec.get('championId'):
        return []
    cid = int(rec['championId'])
    name = (str(champion_name).strip() if champion_name else '') or _champion_name(cid)
    m_src = str(rec.get('matchupSource') or 'direct')
    m_label = '版本 ' if m_src == 'meta_base' else '对位 '
    m_delta = rec.get('matchupDelta')
    s_delta = rec.get('synergyDelta')
    s_matched = int(rec.get('synergyMatchedAllies') or 0)
    comp_tags = [str(t).strip() for t in (rec.get('compTags') or ()) if str(t).strip()]

    segments: list[tuple[str, bool, tuple[int, int, int, int]]] = [
        (name, True, HEX_GOLD),
        (' · ', False, HEX_MUTED),
        (m_label, False, hx.TEXT_SECONDARY),
        (_format_pct_delta(m_delta), True, _delta_color(m_delta)),
    ]
    if s_matched > 0 or (isinstance(s_delta, (int, float)) and abs(float(s_delta)) >= 0.0005):
        segments.append((' · ', False, HEX_MUTED))
        segments.append(('队友 ', False, hx.TEXT_SECONDARY))
        segments.append((_format_pct_delta(s_delta), True, _delta_color(s_delta)))
    else:
        segments.append((' · ', False, HEX_MUTED))
        segments.append(('队友 ', False, HEX_MUTED))
        segments.append(('+0.0%', False, HEX_MUTED))

    for tag in comp_tags[:2]:
        segments.append((' · ', False, HEX_MUTED))
        segments.append((tag, True, HEX_TEAL))
    return segments


def format_late_pick_breakdown(
    rec: dict[str, Any] | None,
    *,
    champion_name: str | None = None,
) -> str:
    """Return plain single-line text breakdown (e.g. `沙皇 · 对位 +5.4% · 队友 +1.2% · 补AP`)."""
    return ''.join(txt for txt, _, _ in build_late_pick_hover_segments(rec, champion_name=champion_name))


def render_late_pick_bar(
    pick_data: dict[str, Any] | None,
    *,
    scale: float = 1.0,
    hover_index: int | None = None,
) -> tuple[Image.Image, dict[str, tuple[int, int, int, int]]] | None:
    """Render the bottom-edge 45-degree chamfered Hextech `尾选推荐(分路)` Top 3 plaque.

    Returns `(image, hotspots)` where `hotspots` maps `'pick-cand:{i}' -> (l, t, r, b)`,
    or `None` when `pick_data` is inactive or has no recommendations.
    """
    if not isinstance(pick_data, dict) or not pick_data.get('active'):
        return None
    recs = [r for r in (pick_data.get('recommendations') or ()) if isinstance(r, dict) and r.get('championId')][:3]
    if not recs:
        return None

    s = max(0.45, min(float(scale), 2.5))
    bar_h = max(26, round(BAR_HEIGHT * s))
    pad_x = max(8, round(13 * s))
    avatar_sz = max(18, min(bar_h - 10, round(PORTRAIT_SIZE * s)))
    title_sz = max(9, round(11.0 * s))
    score_sz = max(9, round(11.6 * s))
    div_pad = max(6, round(9 * s))
    div_w = max(1, round(1 * s))
    gap_av_score = max(4, round(6.5 * s))
    gap_item = max(8, round(12.5 * s))

    lane_full = str(pick_data.get('laneFullLabel') or pick_data.get('laneLabel') or '').strip()
    title_txt = f'尾选推荐({lane_full})' if lane_full else '尾选推荐'
    title_w = round(hx.measure_mixed(title_txt, title_sz, bold=True))

    score_texts = [
        str(r.get('scoreLabel') or _format_pct_delta(r.get('weightedDelta')))
        for r in recs
    ]
    score_widths = [
        max(round(34 * s), round(hx.measure_mixed(st, score_sz, bold=True, numeric_ascii=True)))
        for st in score_texts
    ]

    cursor = pad_x
    title_x = cursor
    cursor += title_w + div_pad
    div_x = cursor
    cursor += div_w + div_pad

    item_positions: list[tuple[int, int, int]] = []  # (avatar_x, score_x, item_right)
    for i, sw in enumerate(score_widths):
        av_x = cursor
        sc_x = av_x + avatar_sz + gap_av_score
        item_r = sc_x + sw
        item_positions.append((av_x, sc_x, item_r))
        cursor = item_r + (gap_item if i < len(recs) - 1 else 0)

    bar_w = int(cursor + pad_x)
    cut = max(5, round(7.5 * s))

    image = hx.render_chamfer_plaque(
        bar_w,
        bar_h,
        cut,
        fill_top=hx.OBSIDIAN_TOP,
        fill_bot=hx.OBSIDIAN_BOT,
        fill_alpha=246,
        border_top=hx.GOLD_SPECULAR,
        border_mid=hx.GOLD_MAIN,
        border_bot=hx.GOLD_SHADOW,
        border_alpha=250,
        border_width=max(1, round(1.2 * s)),
        inner_groove=True,
        top_sheen=True,
        diamond_top=True,
        diamond_bottom=False,
    ).copy()

    cy = bar_h / 2.0
    draw = ImageDraw.Draw(image)
    hx.draw_mixed_text(
        draw,
        title_x,
        cy,
        title_txt,
        title_sz,
        HEX_GOLD,
        bold=True,
        stroke_width=1,
        stroke_fill=hx.TEXT_SHADOW,
    )

    div_half = max(7, round(12 * s))
    hx.draw_tapered_divider(
        image,
        div_x,
        max(5, round(cy - div_half)),
        div_x,
        min(bar_h - 6, round(cy + div_half)),
        color=hx.GOLD_ANTIQUE,
        max_alpha=185,
        thickness=div_w,
        diamond=True,
        diamond_radius=max(1.6, 1.9 * s),
    )

    hotspots: dict[str, tuple[int, int, int, int]] = {}
    ring_w = max(2, round(1.8 * s))
    hit_pad = max(2, round(gap_item * 0.35))

    for i, (rec, stxt, (av_x, sc_x, item_r)) in enumerate(zip(recs, score_texts, item_positions)):
        cid = int(rec['championId'])
        is_hover = (hover_index == i)
        preset = 'keystone' if is_hover else ('self' if i == 0 else 'consensus')
        eff_ring_w = max(ring_w, round(2.1 * s)) if is_hover else ring_w
        av_y = round(cy - avatar_sz / 2.0)

        hx.composite_metallic_circle(
            image,
            av_x,
            av_y,
            avatar_sz,
            hx.circle_portrait(cid, avatar_sz),
            preset=preset,
            ring_width=eff_ring_w,
            fallback_text=str(i + 1),
            fallback_color=HEX_GOLD,
        )
        draw = ImageDraw.Draw(image)

        w_delta = rec.get('weightedDelta')
        s_col = HEX_GOLD if is_hover else _delta_color(w_delta)
        hx.draw_mixed_text(
            draw,
            sc_x,
            cy,
            stxt,
            score_sz,
            s_col,
            bold=True,
            numeric_ascii=True,
            stroke_width=1,
            stroke_fill=hx.TEXT_SHADOW,
        )

        hotspots[f'pick-cand:{i}'] = (
            max(0, int(av_x - hit_pad)),
            0,
            min(bar_w, int(item_r + hit_pad)),
            int(bar_h),
        )

    return image, hotspots


def render_late_pick_hover_tooltip(
    rec: dict[str, Any] | None,
    *,
    scale: float = 1.0,
    champion_name: str | None = None,
) -> Image.Image | None:
    """Render an ultra-thin 45-degree chamfered single-line breakdown plaque above the bar."""
    segments = build_late_pick_hover_segments(rec, champion_name=champion_name)
    if not segments:
        return None

    s = max(0.45, min(float(scale), 2.5))
    tip_h = max(20, round(TIP_HEIGHT * s))
    pad_x = max(9, round(12 * s))
    font_sz = max(9, round(10.4 * s))

    total_text_w = sum(
        hx.measure_mixed(txt, font_sz, bold=b, numeric_ascii=True)
        for txt, b, _ in segments
    )
    tip_w = int(round(pad_x * 2 + total_text_w))
    if tip_w <= 0:
        return None

    cut = max(4, round(4.8 * s))
    image = hx.render_chamfer_plaque(
        tip_w,
        tip_h,
        cut,
        fill_top=hx.OBSIDIAN_TOP,
        fill_bot=hx.OBSIDIAN_BOT,
        fill_alpha=248,
        border_top=hx.GOLD_SPECULAR,
        border_mid=hx.GOLD_MAIN,
        border_bot=hx.GOLD_SHADOW,
        border_alpha=248,
        border_width=1,
        inner_groove=True,
        top_sheen=True,
    ).copy()
    draw = ImageDraw.Draw(image)

    cy = tip_h / 2.0
    cursor_x = float(pad_x)
    for txt, is_bold, col in segments:
        adv = hx.draw_mixed_text(
            draw,
            cursor_x,
            cy,
            txt,
            font_sz,
            col,
            bold=is_bold,
            numeric_ascii=True,
            stroke_width=1,
            stroke_fill=hx.TEXT_SHADOW,
        )
        cursor_x += adv

    return image


__all__ = [
    'BAR_HEIGHT',
    'CLIENT_BOTTOM_BORDER_CLEARANCE',
    'OUTER_BOTTOM_GAP',
    'PORTRAIT_SIZE',
    'SCREEN_MARGIN',
    'TIP_GAP',
    'TIP_HEIGHT',
    'build_late_pick_hover_segments',
    'compute_late_pick_bar_geometry',
    'compute_late_pick_tooltip_geometry',
    'format_late_pick_breakdown',
    'render_late_pick_bar',
    'render_late_pick_hover_tooltip',
]
