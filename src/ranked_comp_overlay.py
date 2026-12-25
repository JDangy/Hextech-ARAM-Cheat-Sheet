"""Unified flat architectural top-outside BP comp health & power-spike bar for Ranked BP.

Visual & UX contract (v5 · aligned with docs/images/champ-select.jpg):
  - Anchored horizontally centered outside the TOP edge of LeagueClientUx.
  - Purely click-through (`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`), zero focus stealing.
  - ONE unified flat 90-degree dark-gold hairline bar (replacing multiple fragmented chamfered
    capsules), with clean 1px interior vertical hairlines separating 1-3 items and 13-14px
    high-contrast typography.
  - Ultra-restrained: completely hidden (returns None) when no hard comp warning or clear
    power-spike advantage triggers.
  - Smoothly clamps downward inside monitor work area when the client sits near the top edge.
"""
from __future__ import annotations

from typing import Any

from PIL import Image, ImageDraw

from ranked_rune_overlay import monitor_work_area
import ranked_ui_style as hx

# Logical dimensions at scale=1.0 (client height = 720px).
PILL_HEIGHT = 34
PILL_GAP = 10
OUTER_TOP_GAP = 6
SCREEN_MARGIN = 4

# Restrained semantic text & icon accents per tone (text_rgba, accent_rgba)
_TONE_ACCENTS: dict[str, tuple[tuple[int, int, int, int], tuple[int, int, int, int]]] = {
    'warn': ((240, 212, 146, 255), (226, 182, 92, 255)),
    'early': ((166, 236, 226, 255), (43, 196, 179, 255)),
    'mid': ((236, 220, 180, 255), (208, 174, 106, 255)),
    'late': ((242, 222, 170, 255), (223, 192, 122, 255)),
}


def _draw_warn_icon(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    size: float,
    color: tuple[int, int, int, int],
) -> None:
    """Draw a crisp geometric warning triangle with an inner exclamation stem."""
    half_w = size * 0.56
    top_y = cy - size * 0.48
    bot_y = cy + size * 0.48
    pts = [(cx, top_y), (cx + half_w, bot_y), (cx - half_w, bot_y)]
    draw.polygon(pts, fill=(color[0], color[1], color[2], 32))
    draw.line([pts[0], pts[1], pts[2], pts[0]], fill=color, width=max(1, round(size * 0.14)))
    draw.line(
        [(cx, top_y + size * 0.28), (cx, bot_y - size * 0.30)],
        fill=color,
        width=max(1, round(size * 0.15)),
    )
    dot_r = max(0.9, size * 0.08)
    draw.ellipse((cx - dot_r, bot_y - size * 0.17 - dot_r, cx + dot_r, bot_y - size * 0.17 + dot_r), fill=color)


def _draw_spike_pip(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    size: float,
    color: tuple[int, int, int, int],
    tone: str,
) -> None:
    """Draw a clean geometric chevron or diamond indicator for power-spike items."""
    r = size * 0.38
    if tone == 'early':
        pts = [(cx - r, cy + r * 0.30), (cx, cy - r * 0.65), (cx + r, cy + r * 0.30)]
        draw.line(pts, fill=color, width=max(1, round(size * 0.17)), joint='curve')
        pts2 = [(cx - r * 0.65, cy + r * 0.80), (cx, cy + r * 0.12), (cx + r * 0.65, cy + r * 0.80)]
        draw.line(pts2, fill=(color[0], color[1], color[2], 175), width=max(1, round(size * 0.13)), joint='curve')
    else:
        hx.draw_hex_diamond(draw, cx, cy, r, color)


def compute_comp_bar_geometry(
    monitor: dict[str, int],
    client_rect: tuple[int, int, int, int],
    bar_size: tuple[int, int],
    *,
    work_area: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Compute top-outside centered screen position with smooth downward top-edge clamping.

    Guaranteed invariant (with bounds = work_area or monitor):
      bounds.left <= x and x + width  <= bounds.left + bounds.width
      bounds.top  <= y and y + height <= bounds.top  + bounds.height
    """
    cl, ct, cr, cb = map(int, client_rect)
    cw = max(1, cr - cl)
    ch = max(300, cb - ct)
    scale = max(0.45, min(ch / 720.0, 2.5))

    bounds = work_area if work_area is not None else monitor
    wl = int(bounds['left'])
    wt_top = int(bounds['top'])
    wr = wl + int(bounds['width'])
    wb = wt_top + int(bounds['height'])

    bar_w = int(bar_size[0])
    bar_h = int(bar_size[1])
    gap = max(3, round(OUTER_TOP_GAP * scale))
    margin = SCREEN_MARGIN

    raw_x = cl + (cw - bar_w) // 2
    x = max(wl + margin, min(raw_x, wr - margin - bar_w))

    raw_y = ct - gap - bar_h
    if raw_y >= wt_top + margin:
        y = raw_y
        mode = 'outer-top'
    else:
        y = min(wb - margin - bar_h, wt_top + margin)
        mode = 'clamped-top'

    x = max(wl, min(x, wr - bar_w))
    y = max(wt_top, min(y, wb - bar_h))

    return {
        'mode': mode,
        'scale': scale,
        'x': int(x),
        'y': int(y),
        'width': int(bar_w),
        'height': int(bar_h),
        'anchor': (int(x - cl), int(y - ct)),
    }


def render_bp_comp_pills(
    analysis: dict[str, Any] | None,
    *,
    scale: float = 1.0,
) -> Image.Image | None:
    """Render one unified flat 90-degree dark-gold hairline bar for 1-3 BP comp & spike hints.

    Returns `None` when there are no active items (zero draw overhead when quiet).
    """
    if not isinstance(analysis, dict):
        return None
    pills = [p for p in (analysis.get('pills') or ()) if isinstance(p, dict) and p.get('text')][:3]
    if not pills:
        return None

    s = max(0.45, min(float(scale), 2.5))
    bar_h = max(22, round(PILL_HEIGHT * s))
    outer_pad = max(12, round(16.0 * s))
    seg_pad = max(11, round(15.0 * s))
    icon_sz = max(11, round(12.8 * s))
    icon_gap = max(6, round(7.0 * s))
    font_sz = max(11, round(13.5 * s))

    measured: list[tuple[dict[str, Any], str, int]] = []
    for pill in pills:
        raw_txt = str(pill.get('text') or '').strip()
        display_txt = raw_txt.lstrip('⚠').strip() if raw_txt.startswith('⚠') else raw_txt
        tw = hx.measure_mixed(display_txt, font_sz, bold=True, numeric_ascii=True)
        item_w = int(round(icon_sz + icon_gap + tw))
        measured.append((pill, display_txt, item_w))

    sep_span = seg_pad * 2 + 1
    total_w = outer_pad * 2 + sum(w for _, _, w in measured) + sep_span * max(0, len(measured) - 1)
    if total_w <= 0:
        return None

    image = hx.render_arch_panel(
        total_w,
        bar_h,
        fill_top=hx.ARCH_BG_TOP,
        fill_bot=hx.ARCH_BG_BOT,
        fill_alpha=244,
        border_top=(182, 152, 96),
        border_mid=(140, 112, 64),
        border_bot=(74, 58, 30),
        border_alpha=240,
        border_width=1,
        inner_groove=True,
        top_highlight=True,
        bottom_highlight=False,
    ).copy()
    draw = ImageDraw.Draw(image)

    cy = bar_h / 2.0
    cursor_x = outer_pad
    div_top = max(5, round(bar_h * 0.22))
    div_bot = min(bar_h - 6, round(bar_h * 0.78))

    for idx, (pill, display_txt, item_w) in enumerate(measured):
        tone = str(pill.get('tone') or 'warn')
        txt_col, accent = _TONE_ACCENTS.get(tone, _TONE_ACCENTS['warn'])

        icon_cx = cursor_x + icon_sz * 0.48
        if tone == 'warn':
            _draw_warn_icon(draw, icon_cx, cy, icon_sz, accent)
        else:
            _draw_spike_pip(draw, icon_cx, cy, icon_sz, accent, tone)

        tx = cursor_x + icon_sz + icon_gap
        hx.draw_mixed_text(
            draw,
            tx,
            cy,
            display_txt,
            font_sz,
            txt_col,
            bold=True,
            numeric_ascii=True,
            stroke_width=1,
            stroke_fill=hx.TEXT_SHADOW,
        )
        cursor_x += item_w

        if idx < len(measured) - 1:
            sep_x = cursor_x + seg_pad
            hx.draw_arch_vline(image, sep_x, div_top, div_bot, color=hx.ARCH_HAIRLINE, alpha=96, thickness=1, feather=2)
            draw = ImageDraw.Draw(image)
            cursor_x = sep_x + 1 + seg_pad

    return image


__all__ = [
    'PILL_HEIGHT',
    'compute_comp_bar_geometry',
    'monitor_work_area',
    'render_bp_comp_pills',
]
