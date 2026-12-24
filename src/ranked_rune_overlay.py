"""Minimalist icon-only bottom recommended rune bar renderer & geometry for Ranked BP.

Visual & UX contract:
  - Anchored horizontally centered outside the bottom edge of LeagueClientUx (gap ~6px @ 1280x720).
  - Ultra-compact single-row Hextech dark-blue capsule (~46px tall @ 1280x720, scaled proportionally).
  - Strictly icon-only (ZERO Chinese prose, ZERO winrate/champ labels):
      [Keystone 34px, bright gold ring]
      [3 Primary runes 24px, dark-gold hairline rings] |
      [2 Secondary runes 24px, dark-gold hairline rings] |
      [3 Stat shards 18px, compact micro-rings]
      (| [1] [2] tiny non-activating page switcher dots when >= 2 pages exist)
  - Smoothly clamps upward inside monitor work area when the client sits near the screen bottom,
    never covering the Windows taskbar.
  - 100% local read-only offline rendering.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

from ranked_runes import build_rune_hover_summary, perk_icon_path, rune_page_diff_slots

# Logical dimensions at scale=1.0 (client height = 720px).
BAR_HEIGHT = 46
OUTER_BOTTOM_GAP = 6
SCREEN_MARGIN = 4

KEYSTONE_SIZE = 34
MINOR_SIZE = 24
SHARD_SIZE = 18
SWITCH_DOT_SIZE = 18

# Hextech palette tokens
HEX_BAR_BG = (8, 19, 27, 244)
HEX_BAR_BORDER = (166, 134, 72, 248)
HEX_BAR_INNER_BEVEL = (88, 70, 38, 125)
HEX_DIVIDER = (142, 112, 58, 160)

HEX_WELL_BG = (6, 14, 21, 255)
HEX_KEYSTONE_RING = (228, 191, 108, 255)
HEX_KEYSTONE_GLOW = (200, 162, 82, 90)
HEX_MINOR_RING = (150, 120, 66, 242)
HEX_SHARD_RING = (128, 106, 66, 228)
# Hextech cyan-teal highlight ring for slots differing from Page 1 when viewing Page 2 / 3.
HEX_DIFF_RING = (10, 200, 185, 255)      # #0ac8b9
HEX_DIFF_GLOW = (10, 200, 185, 105)

# Single-line hover micro-tooltip tokens
TIP_HEIGHT = 24
TIP_GAP = 4
HEX_TIP_BG = (8, 20, 29, 248)
HEX_TIP_BORDER = (168, 138, 78, 246)
HEX_TIP_TITLE = (232, 200, 128, 255)
HEX_TIP_TEXT = (240, 232, 214, 255)
HEX_TIP_MUTED = (168, 174, 178, 244)
HEX_TIP_POS = (114, 244, 230, 255)
HEX_TIP_NEG = (245, 151, 143, 255)

HEX_DOT_ACTIVE_BG = (46, 38, 22, 252)
HEX_DOT_ACTIVE_BORDER = (228, 191, 108, 255)
HEX_DOT_ACTIVE_TEXT = (248, 235, 198, 255)
HEX_DOT_IDLE_BG = (12, 26, 36, 236)
HEX_DOT_IDLE_BORDER = (108, 86, 48, 218)
HEX_DOT_IDLE_TEXT = (176, 168, 148, 236)
HEX_DOT_HOVER_BG = (22, 44, 58, 248)
HEX_DOT_HOVER_BORDER = (196, 162, 96, 245)


@lru_cache(maxsize=32)
def _digit_font(size: int) -> ImageFont.FreeTypeFont:
    for name in ('consolab.ttf', 'segoeuib.ttf', 'msyhbd.ttc'):
        try:
            return ImageFont.truetype(str(Path('C:/Windows/Fonts') / name), max(8, int(size)))
        except OSError:
            continue
    return ImageFont.load_default()


@lru_cache(maxsize=32)
def _tip_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    name = 'msyhbd.ttc' if bold else 'msyh.ttc'
    try:
        return ImageFont.truetype(str(Path('C:/Windows/Fonts') / name), max(9, int(size)))
    except OSError:
        return ImageFont.load_default()


def _has_meaningful_transparency(rgba: Image.Image) -> bool:
    alpha = rgba.getchannel('A')
    lo, hi = alpha.getextrema()
    return lo < 220 and hi > 0


@lru_cache(maxsize=256)
def _load_perk_icon_at(perk_id: int, size: int, path_str: str, is_shard: bool) -> Image.Image | None:
    try:
        with Image.open(path_str) as src:
            rgba = src.convert('RGBA')
            transparent = _has_meaningful_transparency(rgba)
            if is_shard:
                # Fit stat shard cleanly inside circular well with delicate padding.
                inner = max(10, size - max(3, round(size * 0.22)))
                fitted = ImageOps.contain(rgba, (inner, inner), method=Image.Resampling.LANCZOS)
                out = Image.new('RGBA', (size, size), (0, 0, 0, 0))
                out.alpha_composite(fitted, ((size - fitted.width) // 2, (size - fitted.height) // 2))
            elif transparent:
                # Keystones and transparent emblems preserve their crisp silhouette inside the circle.
                fitted = ImageOps.contain(rgba, (size, size), method=Image.Resampling.LANCZOS)
                out = Image.new('RGBA', (size, size), (0, 0, 0, 0))
                out.alpha_composite(fitted, ((size - fitted.width) // 2, (size - fitted.height) // 2))
            else:
                # Opaque square minor rune icons get a tiny edge trim + smooth circular mask.
                inset = max(0, rgba.width // 18)
                if inset and rgba.width > 2 * inset + 4:
                    rgba = rgba.crop((inset, inset, rgba.width - inset, rgba.height - inset))
                out = ImageOps.fit(rgba, (size, size), method=Image.Resampling.LANCZOS)
    except (OSError, ValueError):
        return None

    mask = Image.new('L', (size * 2, size * 2), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 2 - 1, size * 2 - 1), fill=255)
    mask = mask.resize((size, size), Image.Resampling.LANCZOS)
    out.putalpha(ImageChops.multiply(out.getchannel('A'), mask))
    return out


def _perk_icon(
    perk_id: int,
    size: int,
    *,
    is_shard: bool = False,
    asset_dir: str | Path | None = None,
) -> Image.Image | None:
    if type(perk_id) is not int or perk_id <= 0 or size < 8:
        return None
    resolved = perk_icon_path(perk_id, asset_dir=asset_dir)
    if resolved is None:
        return None
    return _load_perk_icon_at(perk_id, size, str(resolved), is_shard)


def _draw_fallback_emblem(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    radius: float,
    color: tuple[int, int, int, int],
) -> None:
    """Minimal geometric Hextech diamond fallback when a PNG icon is unavailable."""
    r = max(3.0, radius * 0.45)
    pts = [(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)]
    draw.polygon(pts, fill=color)


def monitor_work_area(monitor: dict[str, int]) -> dict[str, int]:
    """Query Windows monitor rcWork (excluding taskbar) for `monitor`, with safe fallback."""
    fallback = {
        'left': int(monitor['left']),
        'top': int(monitor['top']),
        'width': int(monitor['width']),
        'height': int(monitor['height']),
    }
    try:
        class _MONITORINFO(ctypes.Structure):
            _fields_ = [
                ('cbSize', wt.DWORD),
                ('rcMonitor', wt.RECT),
                ('rcWork', wt.RECT),
                ('dwFlags', wt.DWORD),
            ]

        u32 = ctypes.windll.user32
        cx = fallback['left'] + fallback['width'] // 2
        cy = fallback['top'] + fallback['height'] // 2
        pt = wt.POINT(cx, cy)
        hmon = u32.MonitorFromPoint(pt, 2)
        if not hmon:
            return fallback
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if not u32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            return fallback
        rc = info.rcWork
        if rc.right > rc.left and rc.bottom > rc.top:
            return {
                'left': int(rc.left),
                'top': int(rc.top),
                'width': int(rc.right - rc.left),
                'height': int(rc.bottom - rc.top),
            }
    except Exception:
        pass
    return fallback


def compute_rune_bar_geometry(
    monitor: dict[str, int],
    client_rect: tuple[int, int, int, int],
    bar_size: tuple[int, int],
    *,
    work_area: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Compute bottom-outside centered screen position with smooth upward taskbar clamping.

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
    gap = max(3, round(OUTER_BOTTOM_GAP * scale))
    margin = SCREEN_MARGIN

    raw_x = cl + (cw - bar_w) // 2
    x = max(wl + margin, min(raw_x, wr - margin - bar_w))

    raw_y = cb + gap
    if raw_y + bar_h <= wb - margin:
        y = raw_y
        mode = 'outer-bottom'
    else:
        y = max(wt_top + margin, wb - margin - bar_h)
        mode = 'clamped-bottom'

    # Final hard clamp inside exact work area / monitor rectangle.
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


def render_rune_bar(
    pages: list[dict[str, Any]],
    *,
    active_index: int = 0,
    scale: float = 1.0,
    hover_index: int | None = None,
    asset_dir: str | Path | None = None,
) -> tuple[Image.Image, dict[str, tuple[int, int, int, int]]] | None:
    """Render the minimalist icon-only single-row Hextech rune capsule bar.

    Returns `(image, hotspots)` where `hotspots` maps `'rune-page:{i}' -> (l, t, r, b)`
    only when `len(pages) > 1`, or `None` if `pages` is empty.
    """
    if not pages:
        return None

    idx = active_index if 0 <= active_index < len(pages) else 0
    page = pages[idx]
    primary = list(page.get('primaryRunes') or ())[:4]
    secondary = list(page.get('secondaryRunes') or ())[:2]
    shards = list(page.get('statShards') or ())[:3]
    if len(primary) != 4 or len(secondary) != 2 or len(shards) != 3:
        return None

    s = max(0.45, min(float(scale), 2.5))
    bar_h = max(24, round(BAR_HEIGHT * s))
    pad_x = max(6, round(11 * s))

    keystone_sz = max(18, min(bar_h - 8, round(KEYSTONE_SIZE * s)))
    minor_sz = max(14, min(bar_h - 12, round(MINOR_SIZE * s)))
    shard_sz = max(12, min(bar_h - 14, round(SHARD_SIZE * s)))
    dot_sz = max(13, min(bar_h - 14, round(SWITCH_DOT_SIZE * s)))

    gap_ks = max(4, round(7 * s))
    gap_minor = max(3, round(5 * s))
    gap_shard = max(3, round(4 * s))
    gap_dot = max(3, round(4 * s))
    div_pad = max(5, round(8 * s))
    div_w = max(1, round(1 * s))

    page_count = min(len(pages), 3)
    has_switcher = page_count > 1

    # Compute exact capsule width from contents so there is zero wasted horizontal space.
    cursor = pad_x
    ks_x = cursor
    cursor += keystone_sz + gap_ks

    prim_xs: list[int] = []
    for i in range(3):
        prim_xs.append(cursor)
        cursor += minor_sz + (gap_minor if i < 2 else 0)

    cursor += div_pad
    div1_x = cursor
    cursor += div_w + div_pad

    sec_xs: list[int] = []
    for i in range(2):
        sec_xs.append(cursor)
        cursor += minor_sz + (gap_minor if i < 1 else 0)

    cursor += div_pad
    div2_x = cursor
    cursor += div_w + div_pad

    shard_xs: list[int] = []
    for i in range(3):
        shard_xs.append(cursor)
        cursor += shard_sz + (gap_shard if i < 2 else 0)

    div3_x: int | None = None
    dot_xs: list[int] = []
    if has_switcher:
        cursor += div_pad
        div3_x = cursor
        cursor += div_w + max(4, round(7 * s))
        for i in range(page_count):
            dot_xs.append(cursor)
            cursor += dot_sz + (gap_dot if i < page_count - 1 else 0)

    bar_w = int(cursor + pad_x)

    image = Image.new('RGBA', (bar_w, bar_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    radius = max(6, min(bar_h // 2, round(11 * s)))

    # Outer Hextech capsule background + dark gold hairline border + subtle inner bevel.
    draw.rounded_rectangle(
        (0, 0, bar_w - 1, bar_h - 1),
        radius=radius,
        fill=HEX_BAR_BG,
        outline=HEX_BAR_BORDER,
        width=max(1, round(1.25 * s)),
    )
    if bar_w > 6 and bar_h > 6:
        draw.rounded_rectangle(
            (2, 2, bar_w - 3, bar_h - 3),
            radius=max(4, radius - 2),
            outline=HEX_BAR_INNER_BEVEL,
            width=1,
        )

    cy = bar_h / 2.0

    def _draw_rune_slot(
        x: int,
        sz: int,
        perk_id: int,
        ring_color: tuple[int, int, int, int],
        ring_width: int,
        *,
        is_keystone: bool = False,
        is_shard: bool = False,
        is_diff: bool = False,
    ) -> None:
        y = round(cy - sz / 2.0)
        eff_ring = HEX_DIFF_RING if is_diff else ring_color
        eff_w = max(ring_width, round((2.0 if is_keystone else 1.6) * s)) if is_diff else ring_width
        if is_diff:
            g = max(1, round((1.6 if is_keystone else 1.2) * s))
            draw.ellipse(
                (x - eff_w - g, y - eff_w - g,
                 x + sz + eff_w + g - 1, y + sz + eff_w + g - 1),
                outline=HEX_DIFF_GLOW,
                width=max(1, g),
            )
        elif is_keystone:
            # Subtle outer halo behind keystone ring.
            g = max(1, round(1.5 * s))
            draw.ellipse(
                (x - eff_w - g, y - eff_w - g,
                 x + sz + eff_w + g - 1, y + sz + eff_w + g - 1),
                outline=HEX_KEYSTONE_GLOW,
                width=max(1, g),
            )
        draw.ellipse(
            (x - eff_w, y - eff_w, x + sz + eff_w - 1, y + sz + eff_w - 1),
            fill=HEX_WELL_BG,
            outline=eff_ring,
            width=eff_w,
        )
        icon = _perk_icon(perk_id, sz, is_shard=is_shard, asset_dir=asset_dir)
        if icon is not None:
            image.alpha_composite(icon, (x, y))
        else:
            _draw_fallback_emblem(draw, x + sz / 2.0, y + sz / 2.0, sz / 2.0, eff_ring)
        draw.ellipse(
            (x - eff_w, y - eff_w, x + sz + eff_w - 1, y + sz + eff_w - 1),
            outline=eff_ring,
            width=eff_w,
        )

    ks_ring_w = max(2, round(1.8 * s))
    minor_ring_w = max(1, round(1.2 * s))
    shard_ring_w = max(1, round(1.0 * s))
    diffs = rune_page_diff_slots(pages, idx)

    # 1. Keystone
    _draw_rune_slot(
        ks_x, keystone_sz, primary[0], HEX_KEYSTONE_RING, ks_ring_w,
        is_keystone=True, is_diff=diffs['primary'][0],
    )

    # 2. Three primary minor runes
    for i, (x, pid) in enumerate(zip(prim_xs, primary[1:4])):
        _draw_rune_slot(x, minor_sz, pid, HEX_MINOR_RING, minor_ring_w, is_diff=diffs['primary'][i + 1])

    # Hairline vertical dividers
    div_half = max(6, round(11 * s))
    div_top = max(5, round(cy - div_half))
    div_bot = min(bar_h - 6, round(cy + div_half))
    for dx in (div1_x, div2_x, div3_x):
        if dx is not None:
            draw.line((dx, div_top, dx, div_bot), fill=HEX_DIVIDER, width=div_w)

    # 3. Two secondary runes
    for i, (x, pid) in enumerate(zip(sec_xs, secondary[:2])):
        _draw_rune_slot(x, minor_sz, pid, HEX_MINOR_RING, minor_ring_w, is_diff=diffs['secondary'][i])

    # 4. Three stat shards
    for i, (x, pid) in enumerate(zip(shard_xs, shards[:3])):
        _draw_rune_slot(x, shard_sz, pid, HEX_SHARD_RING, shard_ring_w, is_shard=True, is_diff=diffs['shards'][i])

    # 5. Minimalist `1` `2` (`3`) page switcher dots when multiple pages exist
    hotspots: dict[str, tuple[int, int, int, int]] = {}
    if has_switcher:
        font = _digit_font(max(9, round(10.5 * s)))
        hit_top = max(2, round(4 * s))
        hit_bot = min(bar_h - 2, bar_h - hit_top)
        for i, dx in enumerate(dot_xs):
            dy = round(cy - dot_sz / 2.0)
            is_active = i == idx
            is_hover = hover_index == i and not is_active
            if is_active:
                fill, border, txt_col = HEX_DOT_ACTIVE_BG, HEX_DOT_ACTIVE_BORDER, HEX_DOT_ACTIVE_TEXT
            elif is_hover:
                fill, border, txt_col = HEX_DOT_HOVER_BG, HEX_DOT_HOVER_BORDER, HEX_DOT_ACTIVE_TEXT
            else:
                fill, border, txt_col = HEX_DOT_IDLE_BG, HEX_DOT_IDLE_BORDER, HEX_DOT_IDLE_TEXT

            draw.ellipse(
                (dx, dy, dx + dot_sz - 1, dy + dot_sz - 1),
                fill=fill,
                outline=border,
                width=max(1, round(1.2 * s)) if is_active else 1,
            )
            label = str(i + 1)
            bbox = draw.textbbox((0, 0), label, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            tx = dx + (dot_sz - tw) / 2.0 - bbox[0]
            ty = dy + (dot_sz - th) / 2.0 - bbox[1]
            draw.text((tx, ty), label, font=font, fill=txt_col)

            hit_pad = max(1, gap_dot // 2)
            hotspots[f'rune-page:{i}'] = (
                max(0, int(dx - hit_pad)),
                int(hit_top),
                min(bar_w, int(dx + dot_sz + hit_pad)),
                int(hit_bot),
            )

    return image, hotspots


def compute_rune_tooltip_geometry(
    monitor: dict[str, int],
    bar_geo: dict[str, Any],
    tip_size: tuple[int, int],
    client_rect: tuple[int, int, int, int],
    *,
    work_area: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Center the single-line hover micro-tooltip directly above the rune capsule."""
    cl, ct, _, _ = map(int, client_rect)
    scale = float(bar_geo.get('scale', 1.0))
    bounds = work_area if work_area is not None else monitor
    wl = int(bounds['left'])
    wt_top = int(bounds['top'])
    wr = wl + int(bounds['width'])
    wb = wt_top + int(bounds['height'])

    tip_w, tip_h = int(tip_size[0]), int(tip_size[1])
    gap = max(3, round(TIP_GAP * scale))
    margin = SCREEN_MARGIN

    raw_x = int(bar_geo['x']) + (int(bar_geo['width']) - tip_w) // 2
    x = max(wl + margin, min(raw_x, wr - margin - tip_w))

    raw_y = int(bar_geo['y']) - gap - tip_h
    y = max(wt_top + margin, min(raw_y, wb - margin - tip_h))

    x = max(wl, min(x, wr - tip_w))
    y = max(wt_top, min(y, wb - tip_h))
    return {
        'x': int(x),
        'y': int(y),
        'width': int(tip_w),
        'height': int(tip_h),
        'scale': scale,
        'anchor': (int(x - cl), int(y - ct)),
    }


def render_rune_hover_tooltip(
    pages: list[dict[str, Any]],
    page_index: int,
    *,
    base_winrate: float | None = None,
    scale: float = 1.0,
) -> Image.Image | None:
    """Render an ultra-thin single-line hover tooltip showing WR, +pt vs hero base WR, pick share & games."""
    summary = build_rune_hover_summary(pages, page_index, base_winrate=base_winrate)
    if summary is None:
        return None

    s = max(0.45, min(float(scale), 2.5))
    tip_h = max(18, round(TIP_HEIGHT * s))
    pad_x = max(7, round(10 * s))
    font_b = _tip_font(max(9, round(10.5 * s)), bold=True)
    font_r = _tip_font(max(9, round(10.5 * s)), bold=False)

    segments: list[tuple[str, ImageFont.FreeTypeFont, tuple[int, int, int, int]]] = [
        (f'方案{summary["pageNumber"]}', font_b, HEX_TIP_TITLE),
    ]
    if summary['wrText']:
        segments.append((' · ', font_r, HEX_TIP_MUTED))
        segments.append((summary['wrText'], font_b, HEX_TIP_TEXT))
        if summary['deltaText']:
            delta_pt = summary['winRateDeltaPt']
            d_col = HEX_TIP_POS if (delta_pt is not None and delta_pt > 0) else (
                HEX_TIP_NEG if (delta_pt is not None and delta_pt < 0) else HEX_TIP_MUTED
            )
            segments.append((' ', font_r, HEX_TIP_MUTED))
            segments.append((summary['deltaText'], font_b, d_col))
    if summary['pickShare'] is not None and len(pages) > 1:
        segments.append((' · ', font_r, HEX_TIP_MUTED))
        segments.append((f'{round(summary["pickShare"] * 100)}%选', font_r, HEX_TIP_TEXT))
    if summary['games'] > 0:
        segments.append((' · ', font_r, HEX_TIP_MUTED))
        segments.append((f'{summary["games"]:,}场', font_r, HEX_TIP_MUTED))

    probe = ImageDraw.Draw(Image.new('RGBA', (1, 1)))
    total_text_w = sum(probe.textlength(txt, font=fnt) for txt, fnt, _ in segments)
    tip_w = int(round(pad_x * 2 + total_text_w))
    if tip_w <= 0:
        return None

    image = Image.new('RGBA', (tip_w, tip_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    radius = max(5, tip_h // 2)
    draw.rounded_rectangle(
        (0, 0, tip_w - 1, tip_h - 1),
        radius=radius,
        fill=HEX_TIP_BG,
        outline=HEX_TIP_BORDER,
        width=max(1, round(1.1 * s)),
    )

    cursor_x = float(pad_x)
    for txt, fnt, col in segments:
        bbox = draw.textbbox((0, 0), txt, font=fnt)
        th = bbox[3] - bbox[1]
        ty = (tip_h - th) / 2.0 - bbox[1]
        draw.text((cursor_x, ty), txt, font=fnt, fill=col)
        cursor_x += probe.textlength(txt, font=fnt)

    return image
