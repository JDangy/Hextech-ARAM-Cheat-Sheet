"""Minimalist icon-only bottom recommended rune bar renderer & geometry for Ranked BP.

Visual & UX contract (v5 · aligned with docs/images/champ-select.jpg):
  - Anchored horizontally centered outside the bottom edge of LeagueClientUx (gap ~6px @ 1280x720).
  - Flat 90-degree architectural dark-gold hairline bar (`50px` tall @ 720p) with subtle 1px
    vertical interior hairlines — zero 45-degree chamfered clutter or busy micro-diamonds.
  - Strictly icon-only (ZERO Chinese prose, ZERO winrate/champ labels):
      [Keystone 36px, radiant antique-gold metallic bezel]
      [3 Primary runes 26px] | [2 Secondary runes 26px] | [3 Stat shards 19px]
      (| [1] [2] [3] flat 90-degree dark-gold switcher buttons when >= 2 pages exist)
  - Diff slots on Page 2/3 receive restrained Hextech teal (`#2BC4B3`) metallic bezels.
  - Hover single-line tooltip renders as a crisp 90-degree dark-gold bar (13px bold) positioned
    cleanly above the client's 1px bottom gold border.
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

from PIL import Image, ImageChops, ImageDraw, ImageOps

from ranked_runes import build_rune_hover_summary, perk_icon_path, rune_page_diff_slots
import ranked_ui_style as hx

# Logical dimensions at scale=1.0 (client height = 720px).
BAR_HEIGHT = 50
OUTER_BOTTOM_GAP = 6
SCREEN_MARGIN = 4

KEYSTONE_SIZE = 36
MINOR_SIZE = 26
SHARD_SIZE = 19
SWITCH_DOT_SIZE = 22

# Restrained architectural Hextech palette tokens
HEX_BAR_BG = (7, 15, 26, 246)
HEX_BAR_BORDER = (156, 126, 70, 244)
HEX_BAR_INNER_BEVEL = (74, 55, 23, 145)
HEX_DIVIDER = (156, 132, 86, 105)

HEX_WELL_BG = hx.OBSIDIAN_WELL
HEX_KEYSTONE_RING = (214, 172, 82, 255)
HEX_KEYSTONE_GLOW = (200, 162, 82, 72)
HEX_MINOR_RING = (168, 134, 72, 248)
HEX_SHARD_RING = (134, 110, 68, 236)
# Restrained Hextech teal highlight ring for slots differing from Page 1 when viewing Page 2 / 3.
HEX_DIFF_RING = (43, 196, 179, 255)      # #2BC4B3
HEX_DIFF_GLOW = (43, 196, 179, 86)

# Single-line hover micro-tooltip tokens
TIP_HEIGHT = 28
TIP_GAP = 4
CLIENT_BOTTOM_BORDER_CLEARANCE = 6
HEX_TIP_BG = (7, 16, 28, 248)
HEX_TIP_BORDER = (176, 144, 82, 246)
HEX_TIP_TITLE = (223, 192, 122, 255)
HEX_TIP_TEXT = hx.TEXT_IVORY
HEX_TIP_MUTED = hx.TEXT_MUTED
HEX_TIP_POS = hx.SEM_POS
HEX_TIP_NEG = hx.SEM_NEG

HEX_DOT_ACTIVE_TOP = (44, 34, 18)
HEX_DOT_ACTIVE_BOT = (22, 17, 10)
HEX_DOT_ACTIVE_TEXT = (246, 232, 196, 255)
HEX_DOT_IDLE_TOP = (12, 24, 38)
HEX_DOT_IDLE_BOT = (6, 14, 24)
HEX_DOT_IDLE_TEXT = (176, 166, 144, 238)
HEX_DOT_HOVER_TOP = (22, 42, 58)
HEX_DOT_HOVER_BOT = (11, 23, 35)


def _has_meaningful_transparency(rgba: Image.Image) -> bool:
    alpha = rgba.getchannel('A')
    lo, hi = alpha.getextrema()
    return lo < 220 and hi > 0


@lru_cache(maxsize=256)
def _load_perk_icon_at(perk_id: int, size: int, path_str: str, is_shard: bool, mtime_ns: int = 0) -> Image.Image | None:
    try:
        with Image.open(path_str) as src:
            rgba = src.convert('RGBA')
            transparent = _has_meaningful_transparency(rgba)
            if is_shard:
                inner = max(10, size - max(3, round(size * 0.22)))
                fitted = ImageOps.contain(rgba, (inner, inner), method=Image.Resampling.LANCZOS)
                out = Image.new('RGBA', (size, size), (0, 0, 0, 0))
                out.alpha_composite(fitted, ((size - fitted.width) // 2, (size - fitted.height) // 2))
            elif transparent:
                fitted = ImageOps.contain(rgba, (size, size), method=Image.Resampling.LANCZOS)
                out = Image.new('RGBA', (size, size), (0, 0, 0, 0))
                out.alpha_composite(fitted, ((size - fitted.width) // 2, (size - fitted.height) // 2))
            else:
                inset = max(0, rgba.width // 18)
                if inset and rgba.width > 2 * inset + 4:
                    rgba = rgba.crop((inset, inset, rgba.width - inset, rgba.height - inset))
                out = ImageOps.fit(rgba, (size, size), method=Image.Resampling.LANCZOS)
    except (OSError, ValueError):
        return None

    mask = Image.new('L', (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    mask = mask.resize((size, size), Image.Resampling.BOX)
    out.putalpha(ImageChops.multiply(out.getchannel('A'), mask))
    return out


def clear_perk_icon_cache() -> None:
    _load_perk_icon_at.cache_clear()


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
    try:
        mtime_ns = resolved.stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    return _load_perk_icon_at(perk_id, size, str(resolved), is_shard, mtime_ns)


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
    """Render the minimalist icon-only single-row flat 90-degree architectural rune bar.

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
    bar_h = max(26, round(BAR_HEIGHT * s))
    pad_x = max(10, round(15 * s))

    keystone_sz = max(20, min(bar_h - 10, round(KEYSTONE_SIZE * s)))
    minor_sz = max(16, min(bar_h - 14, round(MINOR_SIZE * s)))
    shard_sz = max(13, min(bar_h - 18, round(SHARD_SIZE * s)))
    dot_sz = max(16, min(bar_h - 14, round(SWITCH_DOT_SIZE * s)))

    gap_ks = max(6, round(10 * s))
    gap_minor = max(5, round(7.5 * s))
    gap_shard = max(4, round(6 * s))
    gap_dot = max(4, round(5.5 * s))
    div_pad = max(8, round(11 * s))
    div_w = 1

    page_count = min(len(pages), 3)
    has_switcher = page_count > 1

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
        cursor += div_w + max(7, round(10 * s))
        for i in range(page_count):
            dot_xs.append(cursor)
            cursor += dot_sz + (gap_dot if i < page_count - 1 else 0)

    bar_w = int(cursor + pad_x)

    image = hx.render_arch_panel(
        bar_w,
        bar_h,
        fill_top=hx.ARCH_BG_TOP,
        fill_bot=hx.ARCH_BG_BOT,
        fill_alpha=246,
        border_top=(186, 156, 98),
        border_mid=HEX_BAR_BORDER[:3],
        border_bot=(74, 58, 30),
        border_alpha=244,
        border_width=1,
        inner_groove=True,
        top_highlight=True,
        bottom_highlight=False,
    ).copy()

    cy = bar_h / 2.0

    def _draw_rune_slot(
        x: int,
        sz: int,
        perk_id: int,
        preset: str,
        ring_width: int,
        *,
        is_keystone: bool = False,
        is_shard: bool = False,
        is_diff: bool = False,
    ) -> None:
        y = round(cy - sz / 2.0)
        eff_preset = 'diff' if is_diff else preset
        eff_w = max(ring_width, round((2.0 if is_keystone else 1.7) * s)) if is_diff else ring_width
        icon = _perk_icon(perk_id, sz, is_shard=is_shard, asset_dir=asset_dir)
        hx.composite_metallic_circle(
            image,
            x,
            y,
            sz,
            icon,
            preset=eff_preset,
            ring_width=eff_w,
        )
        if icon is None:
            draw_fb = ImageDraw.Draw(image)
            r_col = HEX_DIFF_RING if is_diff else (HEX_KEYSTONE_RING if is_keystone else HEX_MINOR_RING)
            hx.draw_hex_diamond(draw_fb, x + sz / 2.0, y + sz / 2.0, max(3.0, sz * 0.22), r_col)

    ks_ring_w = max(2, round(2.0 * s))
    minor_ring_w = max(1, round(1.4 * s))
    shard_ring_w = max(1, round(1.2 * s))
    diffs = rune_page_diff_slots(pages, idx)

    # 1. Keystone
    _draw_rune_slot(
        ks_x, keystone_sz, primary[0], 'keystone', ks_ring_w,
        is_keystone=True, is_diff=diffs['primary'][0],
    )

    # 2. Three primary minor runes
    for i, (x, pid) in enumerate(zip(prim_xs, primary[1:4])):
        _draw_rune_slot(x, minor_sz, pid, 'minor', minor_ring_w, is_diff=diffs['primary'][i + 1])

    # Crisp 1px vertical interior hairlines
    div_top = max(7, round(bar_h * 0.22))
    div_bot = min(bar_h - 8, round(bar_h * 0.78))
    for dx in (div1_x, div2_x, div3_x):
        if dx is not None:
            hx.draw_arch_vline(image, dx, div_top, div_bot, color=hx.ARCH_HAIRLINE, alpha=96, thickness=1, feather=3)

    # 3. Two secondary runes
    for i, (x, pid) in enumerate(zip(sec_xs, secondary[:2])):
        _draw_rune_slot(x, minor_sz, pid, 'minor', minor_ring_w, is_diff=diffs['secondary'][i])

    # 4. Three stat shards
    for i, (x, pid) in enumerate(zip(shard_xs, shards[:3])):
        _draw_rune_slot(x, shard_sz, pid, 'shard', shard_ring_w, is_shard=True, is_diff=diffs['shards'][i])

    # 5. Restrained flat 90-degree `1` `2` (`3`) page switcher buttons
    hotspots: dict[str, tuple[int, int, int, int]] = {}
    if has_switcher:
        digit_sz = max(10, round(12.5 * s))
        hit_top = max(2, round(4 * s))
        hit_bot = min(bar_h - 2, bar_h - hit_top)
        for i, dx in enumerate(dot_xs):
            dy = round(cy - dot_sz / 2.0)
            is_active = i == idx
            is_hover = hover_index == i and not is_active
            if is_active:
                ft, fb = HEX_DOT_ACTIVE_TOP, HEX_DOT_ACTIVE_BOT
                bc = (204, 168, 90, 255)
                txt_col = HEX_DOT_ACTIVE_TEXT
            elif is_hover:
                ft, fb = HEX_DOT_HOVER_TOP, HEX_DOT_HOVER_BOT
                bc = (192, 158, 92, 245)
                txt_col = HEX_DOT_ACTIVE_TEXT
            else:
                ft, fb = HEX_DOT_IDLE_TOP, HEX_DOT_IDLE_BOT
                bc = (112, 92, 54, 215)
                txt_col = HEX_DOT_IDLE_TEXT

            dot_btn = hx.render_arch_button(
                dot_sz,
                dot_sz,
                fill_top=ft,
                fill_bot=fb,
                fill_alpha=248 if is_active else 236,
                border_color=bc,
                top_gleam_alpha=48 if (is_active or is_hover) else 20,
            )
            image.alpha_composite(dot_btn, (dx, dy))
            draw = ImageDraw.Draw(image)
            hx.draw_mixed_text(
                draw,
                dx + dot_sz / 2.0,
                dy + dot_sz / 2.0,
                str(i + 1),
                digit_sz,
                txt_col,
                bold=True,
                numeric_ascii=True,
                align='center',
            )

            hit_pad = max(1, round(gap_dot / 2.0))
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
    """Center the single-line hover tooltip above the rune bar without touching the client's 1px bottom border."""
    cl, ct, _, cb = map(int, client_rect)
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

    bar_y = int(bar_geo['y'])
    raw_y = bar_y - gap - tip_h
    if bar_y >= cb:
        border_clearance = max(5, round(CLIENT_BOTTOM_BORDER_CLEARANCE * scale))
        raw_y = min(raw_y, cb - border_clearance - tip_h)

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
    """Render a crisp flat 90-degree single-line hover bar showing WR, +pt, pick share & games."""
    summary = build_rune_hover_summary(pages, page_index, base_winrate=base_winrate)
    if summary is None:
        return None

    s = max(0.45, min(float(scale), 2.5))
    tip_h = max(22, round(TIP_HEIGHT * s))
    pad_x = max(11, round(14 * s))
    font_sz = max(11, round(13.0 * s))

    segments: list[tuple[str, bool, tuple[int, int, int, int]]] = [
        (f'方案{summary["pageNumber"]}', True, HEX_TIP_TITLE),
    ]
    if summary['wrText']:
        segments.append((' · ', False, HEX_TIP_MUTED))
        segments.append((summary['wrText'], True, HEX_TIP_TEXT))
        if summary['deltaText']:
            delta_pt = summary['winRateDeltaPt']
            d_col = HEX_TIP_POS if (delta_pt is not None and delta_pt > 0) else (
                HEX_TIP_NEG if (delta_pt is not None and delta_pt < 0) else HEX_TIP_MUTED
            )
            segments.append((' ', False, HEX_TIP_MUTED))
            segments.append((summary['deltaText'], True, d_col))
    if summary['pickShare'] is not None and len(pages) > 1:
        segments.append((' · ', False, HEX_TIP_MUTED))
        segments.append((f'{round(summary["pickShare"] * 100)}%选', False, hx.TEXT_SECONDARY))
    if summary['games'] > 0:
        segments.append((' · ', False, HEX_TIP_MUTED))
        segments.append((f'{summary["games"]:,}场', False, HEX_TIP_MUTED))

    total_text_w = sum(hx.measure_mixed(txt, font_sz, bold=b, numeric_ascii=True) for txt, b, _ in segments)
    tip_w = int(round(pad_x * 2 + total_text_w))
    if tip_w <= 0:
        return None

    image = hx.render_arch_panel(
        tip_w,
        tip_h,
        fill_top=hx.ARCH_BG_TOP,
        fill_bot=hx.ARCH_BG_BOT,
        fill_alpha=248,
        border_top=(196, 166, 104),
        border_mid=HEX_TIP_BORDER[:3],
        border_bot=(76, 58, 28),
        border_alpha=246,
        border_width=1,
        inner_groove=True,
        top_highlight=True,
        bottom_highlight=False,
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
