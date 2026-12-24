"""Minimalist top-outside BP comp health & power-spike micro-pills for Ranked BP.

Visual & UX contract:
  - Anchored horizontally centered outside the TOP edge of LeagueClientUx.
  - Purely click-through (`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`), zero focus stealing.
  - Ultra-restrained: completely hidden (returns None) when no hard comp warning or clear
    power-spike advantage triggers. At most 3 narrow Hextech micro-pills (~26px tall @ 720p).
  - Smoothly clamps downward inside monitor work area when the client sits near the top edge.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from ranked_rune_overlay import monitor_work_area

# Logical dimensions at scale=1.0 (client height = 720px).
PILL_HEIGHT = 26
PILL_GAP = 7
OUTER_TOP_GAP = 6
SCREEN_MARGIN = 4

# Hextech palette tokens per pill tone
_TONE_STYLES: dict[str, tuple[tuple[int, int, int, int], tuple[int, int, int, int], tuple[int, int, int, int], tuple[int, int, int, int]]] = {
    # tone: (fill, border, text, accent_glyph)
    'warn': (
        (30, 20, 17, 242),
        (216, 156, 70, 248),
        (248, 214, 138, 255),
        (244, 184, 78, 255),
    ),
    'early': (
        (9, 34, 42, 242),
        (24, 198, 184, 248),
        (142, 244, 234, 255),
        (24, 214, 198, 255),
    ),
    'mid': (
        (12, 30, 44, 242),
        (178, 148, 86, 248),
        (238, 218, 166, 255),
        (214, 180, 108, 255),
    ),
    'late': (
        (26, 23, 16, 244),
        (216, 180, 104, 252),
        (246, 226, 168, 255),
        (236, 198, 114, 255),
    ),
}


@lru_cache(maxsize=32)
def _font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    name = 'msyhbd.ttc' if bold else 'msyh.ttc'
    try:
        return ImageFont.truetype(str(Path('C:/Windows/Fonts') / name), max(9, int(size)))
    except OSError:
        return ImageFont.load_default()


def _draw_warn_icon(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    size: float,
    color: tuple[int, int, int, int],
) -> None:
    """Draw a crisp geometric warning triangle with an inner exclamation stem."""
    half_w = size * 0.56
    top_y = cy - size * 0.50
    bot_y = cy + size * 0.48
    pts = [(cx, top_y), (cx + half_w, bot_y), (cx - half_w, bot_y)]
    draw.polygon(pts, outline=color, fill=(color[0], color[1], color[2], 38))
    draw.line([pts[0], pts[1], pts[2], pts[0]], fill=color, width=max(1, round(size * 0.14)))
    # Exclamation bar + dot
    draw.line(
        [(cx, top_y + size * 0.30), (cx, bot_y - size * 0.30)],
        fill=color,
        width=max(1, round(size * 0.15)),
    )
    dot_r = max(0.8, size * 0.08)
    draw.ellipse((cx - dot_r, bot_y - size * 0.18 - dot_r, cx + dot_r, bot_y - size * 0.18 + dot_r), fill=color)


def _draw_spike_pip(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    size: float,
    color: tuple[int, int, int, int],
    tone: str,
) -> None:
    """Draw a subtle geometric Hextech diamond or chevron pip for power-spike pills."""
    r = size * 0.38
    if tone == 'early':
        # Crisp upward-right energy chevron
        pts = [(cx - r, cy + r * 0.35), (cx, cy - r * 0.65), (cx + r, cy + r * 0.35)]
        draw.line(pts, fill=color, width=max(1, round(size * 0.18)), joint='curve')
        pts2 = [(cx - r * 0.65, cy + r * 0.85), (cx, cy + r * 0.15), (cx + r * 0.65, cy + r * 0.85)]
        draw.line(pts2, fill=(color[0], color[1], color[2], 180), width=max(1, round(size * 0.14)), joint='curve')
    else:
        # Hextech diamond emblem
        pts = [(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)]
        draw.polygon(pts, fill=color)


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
    """Render 1~3 compact Hextech micro-pills for BP comp warnings & power-spike summary.

    Returns `None` when there are no active pills (zero draw overhead when quiet).
    """
    if not isinstance(analysis, dict):
        return None
    pills = [p for p in (analysis.get('pills') or ()) if isinstance(p, dict) and p.get('text')][:3]
    if not pills:
        return None

    s = max(0.45, min(float(scale), 2.5))
    pill_h = max(18, round(PILL_HEIGHT * s))
    gap = max(4, round(PILL_GAP * s))
    pad_l = max(7, round(9 * s))
    pad_r = max(7, round(10 * s))
    icon_sz = max(9, round(11 * s))
    icon_gap = max(4, round(5 * s))
    font = _font(max(9, round(11.5 * s)), bold=True)

    probe = ImageDraw.Draw(Image.new('RGBA', (1, 1)))
    measured: list[tuple[dict[str, Any], str, int]] = []
    for pill in pills:
        raw_txt = str(pill.get('text') or '').strip()
        display_txt = raw_txt.lstrip('⚠').strip() if raw_txt.startswith('⚠') else raw_txt
        tw = probe.textlength(display_txt, font=font)
        pw = int(round(pad_l + icon_sz + icon_gap + tw + pad_r))
        measured.append((pill, display_txt, pw))

    total_w = sum(w for _, _, w in measured) + gap * (len(measured) - 1)
    if total_w <= 0:
        return None

    image = Image.new('RGBA', (total_w, pill_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    radius = max(5, pill_h // 2)
    border_w = max(1, round(1.15 * s))
    cy = pill_h / 2.0

    cursor_x = 0
    for pill, display_txt, pw in measured:
        tone = str(pill.get('tone') or 'warn')
        fill, border, txt_col, accent = _TONE_STYLES.get(tone, _TONE_STYLES['warn'])
        draw.rounded_rectangle(
            (cursor_x, 0, cursor_x + pw - 1, pill_h - 1),
            radius=radius,
            fill=fill,
            outline=border,
            width=border_w,
        )
        icon_cx = cursor_x + pad_l + icon_sz * 0.5
        if tone == 'warn':
            _draw_warn_icon(draw, icon_cx, cy, icon_sz, accent)
        else:
            _draw_spike_pip(draw, icon_cx, cy, icon_sz, accent, tone)

        tx = cursor_x + pad_l + icon_sz + icon_gap
        bbox = draw.textbbox((0, 0), display_txt, font=font)
        th = bbox[3] - bbox[1]
        ty = (pill_h - th) / 2.0 - bbox[1]
        draw.text((tx, ty), display_txt, font=font, fill=txt_col)
        cursor_x += pw + gap

    return image


__all__ = [
    'compute_comp_bar_geometry',
    'monitor_work_area',
    'render_bp_comp_pills',
]
