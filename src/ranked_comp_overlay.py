"""Minimalist top-outside BP comp health & power-spike plaques for Ranked BP.

Visual & UX contract:
  - Anchored horizontally centered outside the TOP edge of LeagueClientUx.
  - Purely click-through (`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`), zero focus stealing.
  - Sharp 45-degree chamfered Hextech bronze-gold metallic plaques (replacing rounded web pills),
    obsidian vertical gradients, recessed inner grooves, and native Beaufort/Spiegel mixed typography.
  - Ultra-restrained: completely hidden (returns None) when no hard comp warning or clear
    power-spike advantage triggers. At most 3 narrow Hextech plaques (~27px tall @ 720p).
  - Smoothly clamps downward inside monitor work area when the client sits near the top edge.
"""
from __future__ import annotations

from typing import Any

from PIL import Image, ImageDraw

from ranked_rune_overlay import monitor_work_area
import ranked_ui_style as hx

# Logical dimensions at scale=1.0 (client height = 720px).
PILL_HEIGHT = 27
PILL_GAP = 10
OUTER_TOP_GAP = 6
SCREEN_MARGIN = 4

# Restrained Hextech metallic plaque styles per tone:
# (fill_top, fill_bot, border_top, border_mid, border_bot, text_rgba, accent_rgba)
_TONE_STYLES: dict[str, tuple[
    tuple[int, int, int],
    tuple[int, int, int],
    tuple[int, int, int],
    tuple[int, int, int],
    tuple[int, int, int],
    tuple[int, int, int, int],
    tuple[int, int, int, int],
]] = {
    'warn': (
        (24, 19, 14),
        (10, 10, 12),
        (242, 224, 178),
        (200, 155, 60),
        (78, 56, 22),
        (236, 210, 146, 255),
        (223, 180, 92, 255),
    ),
    'early': (
        (8, 26, 36),
        (4, 12, 20),
        (158, 234, 224),
        (43, 196, 179),
        (20, 82, 80),
        (178, 236, 228, 255),
        (43, 196, 179, 255),
    ),
    'mid': (
        (11, 24, 38),
        (5, 12, 22),
        (232, 214, 172),
        (182, 148, 86),
        (68, 52, 24),
        (234, 218, 176, 255),
        (208, 174, 106, 255),
    ),
    'late': (
        (20, 20, 18),
        (8, 11, 16),
        (244, 230, 190),
        (204, 164, 80),
        (74, 54, 22),
        (240, 222, 172, 255),
        (223, 192, 122, 255),
    ),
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
    dot_r = max(0.8, size * 0.08)
    draw.ellipse((cx - dot_r, bot_y - size * 0.17 - dot_r, cx + dot_r, bot_y - size * 0.17 + dot_r), fill=color)


def _draw_spike_pip(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    size: float,
    color: tuple[int, int, int, int],
    tone: str,
) -> None:
    """Draw a subtle geometric Hextech diamond or chevron pip for power-spike plaques."""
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
    """Render 1~3 sharp 45-degree chamfered Hextech bronze-gold plaques for BP comp & spike hints.

    Returns `None` when there are no active pills (zero draw overhead when quiet).
    """
    if not isinstance(analysis, dict):
        return None
    pills = [p for p in (analysis.get('pills') or ()) if isinstance(p, dict) and p.get('text')][:3]
    if not pills:
        return None

    s = max(0.45, min(float(scale), 2.5))
    pill_h = max(19, round(PILL_HEIGHT * s))
    gap = max(6, round(PILL_GAP * s))
    pad_l = max(8, round(10.5 * s))
    pad_r = max(8, round(11.0 * s))
    icon_sz = max(9, round(10.8 * s))
    icon_gap = max(4, round(5.5 * s))
    font_sz = max(9, round(11.2 * s))
    cut = max(4, round(5.5 * s))

    measured: list[tuple[dict[str, Any], str, int]] = []
    for pill in pills:
        raw_txt = str(pill.get('text') or '').strip()
        display_txt = raw_txt.lstrip('⚠').strip() if raw_txt.startswith('⚠') else raw_txt
        tw = hx.measure_mixed(display_txt, font_sz, bold=True, numeric_ascii=True)
        pw = int(round(pad_l + icon_sz + icon_gap + tw + pad_r))
        measured.append((pill, display_txt, pw))

    total_w = sum(w for _, _, w in measured) + gap * (len(measured) - 1)
    if total_w <= 0:
        return None

    image = Image.new('RGBA', (total_w, pill_h), (0, 0, 0, 0))
    cy = pill_h / 2.0

    cursor_x = 0
    for idx, (pill, display_txt, pw) in enumerate(measured):
        tone = str(pill.get('tone') or 'warn')
        f_top, f_bot, b_top, b_mid, b_bot, txt_col, accent = _TONE_STYLES.get(tone, _TONE_STYLES['warn'])
        plaque = hx.render_chamfer_plaque(
            pw,
            pill_h,
            cut,
            fill_top=f_top,
            fill_bot=f_bot,
            fill_alpha=244,
            border_top=b_top,
            border_mid=b_mid,
            border_bot=b_bot,
            border_alpha=248,
            border_width=max(1, round(1.1 * s)),
            inner_groove=True,
            top_sheen=True,
        )
        image.alpha_composite(plaque, (cursor_x, 0))
        draw = ImageDraw.Draw(image)

        icon_cx = cursor_x + pad_l + icon_sz * 0.48
        if tone == 'warn':
            _draw_warn_icon(draw, icon_cx, cy, icon_sz, accent)
        else:
            _draw_spike_pip(draw, icon_cx, cy, icon_sz, accent, tone)

        tx = cursor_x + pad_l + icon_sz + icon_gap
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

        # Delicate bronze micro-diamond separator between adjacent plaques
        if idx < len(measured) - 1:
            sep_x = cursor_x + pw + gap / 2.0
            hx.draw_hex_diamond(draw, sep_x, cy, max(1.6, 2.0 * s), (*hx.GOLD_ANTIQUE, 185))

        cursor_x += pw + gap

    return image


__all__ = [
    'compute_comp_bar_geometry',
    'monitor_work_area',
    'render_bp_comp_pills',
]
