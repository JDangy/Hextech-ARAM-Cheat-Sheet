"""Native Hextech outer side-strip renderer, compact lane dropdowns, and geometry for Ranked BP Top 3 Counters.

Visual contract:
  - Flush outside LeagueClientUx left & right edges, vertically aligned to the 5 pick slots.
  - 45-degree chamfered Hextech obsidian gradient plaques with 1px vertical metallic gold
    hairline borders, recessed dark inner grooves, 4x supersampled metallic embossed circular
    portraits, Beaufort numeric deltas (+3.4%), and a compact chamfered lane trigger button
    on every locked slot with guaranteed breathing clearance above the 3rd portrait.
  - Three low-noise button states:
      * Auto/default lane: Hextech antique brass border (`上▾`)
      * Enemy flex pick (unpinned): restrained warm amber-gold cue (`辅?▾`)
      * Manual user lock: restrained Hextech teal (`#2BC4B3`) with miniature teal diamond
  - Non-activating chamfered Hextech dropdown popup with 6 items (`自动 (X)` + 5 lanes),
    hover highlight, active checkmark, unavailable-lane dimming, and automatic monitor clamping.
  - Main strip surface remains strictly click-through; ONLY the compact lane buttons and open
    dropdown menu rows expose non-activating hotspot hit regions.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

import panel_design as data
from ranked_counter_data import CANONICAL_LANES, LANE_FULL_LABELS_ZH, LANE_LABELS_ZH
from ranked_stats_views import format_compact_summary, tier_color
import ranked_ui_style as hx

# Client vertical slot layout matching draft_attached.py (861px reference viewport).
REF_VIEWPORT_HEIGHT = 861.0
REF_FIRST_SLOT_TOP = 112.0
REF_SLOT_HEIGHT = 96.0
SLOT_COUNT = 5

# Logical dimensions at scale=1.0 (720px tall client).
FULL_STRIP_WIDTH = 176
COMPACT_STRIP_WIDTH = 142
OUTER_GAP = 4
SCREEN_MARGIN = 4

# Dropdown popup logical dimensions at scale=1.0.
DROPDOWN_WIDTH = 118
DROPDOWN_ROW_HEIGHT = 24
DROPDOWN_PAD_X = 5
DROPDOWN_PAD_Y = 5
DROPDOWN_DIVIDER_GAP = 8

# Restrained Hextech metallic color tokens
HEX_CARD_BG = (7, 15, 28, 240)
HEX_CARD_BG_SELF = (15, 21, 24, 246)
HEX_OUTER_BORDER = (168, 134, 72, 242)
HEX_SELF_BORDER = (208, 168, 86, 255)
HEX_CONSENSUS_RING = (200, 155, 60, 255)     # Antique Hextech gold mid-band for dual-source consensus
HEX_FALLBACK_RING = (118, 108, 90, 255)      # Matte iron-bronze mid-band for single-source fallback
HEX_AVATAR_BG = (4, 10, 18, 255)

# Lane selector trigger button tokens (3 low-noise states + hover/open feedback)
HEX_BADGE_BG = (8, 18, 30, 248)
HEX_BADGE_BORDER = (168, 134, 72, 255)
HEX_BADGE_TEXT = (224, 204, 160, 255)
HEX_BADGE_HOVER_BG = (16, 32, 46, 252)
HEX_BADGE_HOVER_BORDER = (212, 178, 110, 255)

HEX_FLEX_BG = (28, 22, 15, 250)
HEX_FLEX_BORDER = (218, 174, 86, 255)
HEX_FLEX_TEXT = (240, 212, 144, 255)
HEX_FLEX_HOVER_BG = (40, 31, 19, 252)

HEX_MANUAL_BG = (8, 30, 36, 252)
HEX_MANUAL_BORDER = (43, 196, 179, 255)      # #2BC4B3 restrained Hextech teal
HEX_MANUAL_TEXT = (146, 232, 222, 255)
HEX_MANUAL_HOVER_BG = (12, 42, 49, 254)
HEX_MANUAL_CARD_BORDER = (43, 168, 156, 245)

# Dropdown popup tokens
HEX_DD_BG = (6, 14, 25, 252)
HEX_DD_BORDER = (200, 155, 60, 255)
HEX_DD_INNER_BORDER = (74, 55, 23, 155)
HEX_DD_DIVIDER = (156, 126, 70, 165)
HEX_DD_HOVER_BG = (19, 39, 54, 250)
HEX_DD_HOVER_BORDER = (188, 154, 92, 138)
HEX_DD_ACTIVE_AUTO_BG = (20, 30, 38, 248)
HEX_DD_ACTIVE_AUTO_ACCENT = (223, 192, 122, 255)
HEX_DD_ACTIVE_MANUAL_BG = (9, 36, 42, 250)
HEX_DD_ACTIVE_MANUAL_ACCENT = (43, 196, 179, 255)
HEX_DD_TEXT = (240, 230, 210, 255)
HEX_DD_SUBTEXT = (181, 170, 146, 255)
HEX_DD_DISABLED_TEXT = (120, 126, 132, 215)
HEX_DD_NODATA_TEXT = (134, 138, 142, 210)

HEX_DELTA_POS = hx.SEM_POS
HEX_DELTA_STRONG = hx.SEM_POS_STRONG
HEX_DELTA_NEG = hx.SEM_NEG
HEX_DELTA_MUTED = hx.TEXT_MUTED
HEX_IVORY = hx.TEXT_IVORY
HEX_MUTED = hx.TEXT_MUTED

# Personal 14m matchup ledger micro-tag tokens (disadvantage / advantage / even)
HEX_LEDGER_TAG_STYLES = {
    'disadvantage': (
        (28, 14, 19, 212),
        (192, 92, 88, 232),
        (232, 152, 146, 255),
    ),
    'advantage': (
        (9, 28, 31, 212),
        (43, 196, 179, 232),
        (134, 224, 212, 255),
    ),
    'even': (
        (14, 23, 33, 210),
        (146, 126, 88, 214),
        (216, 206, 186, 255),
    ),
}


def _font(size: int, bold: bool = False, numeric: bool = False) -> ImageFont.FreeTypeFont:
    return hx.hex_font(size, bold=bold, numeric=numeric, text='0' if numeric else '中')


def _circle_portrait(champion_id: int, size: int) -> Image.Image | None:
    if type(champion_id) is not int or champion_id <= 0 or size < 8:
        return None
    fallback = Path(data.ASSETS) / 'hero' / f'{champion_id}.png'
    path = str(data.icon_path('hero', champion_id, str(fallback)))
    return _circle_portrait_at(champion_id, size, path)


@lru_cache(maxsize=128)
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


def _draw_chevron(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    half_w: float,
    half_h: float,
    color: tuple[int, int, int, int],
    *,
    upward: bool = False,
) -> None:
    """Draw a razor-sharp geometric Hextech dropdown triangle."""
    if upward:
        pts = [(cx - half_w, cy + half_h), (cx + half_w, cy + half_h), (cx, cy - half_h)]
    else:
        pts = [(cx - half_w, cy - half_h), (cx + half_w, cy - half_h), (cx, cy + half_h)]
    draw.polygon(pts, fill=color)


def _draw_checkmark(
    draw: ImageDraw.ImageDraw,
    x0: float,
    cy: float,
    size: float,
    color: tuple[int, int, int, int],
    *,
    width: int = 2,
) -> None:
    pts = [
        (x0, cy + size * 0.05),
        (x0 + size * 0.36, cy + size * 0.42),
        (x0 + size, cy - size * 0.38),
    ]
    draw.line(pts, fill=color, width=max(1, int(width)), joint='curve')


def format_delta_pct(delta: float | None) -> str:
    if delta is None or isinstance(delta, bool):
        return '—'
    pct = float(delta) * 100.0
    if abs(pct) < 0.05:
        return '+0.0%'
    return f'{pct:+.1f}%'


def _delta_color(delta: float | None) -> tuple[int, int, int, int]:
    if delta is None:
        return HEX_DELTA_MUTED
    if delta >= 0.025:
        return HEX_DELTA_STRONG
    if delta > 0.0:
        return HEX_DELTA_POS
    if delta < 0.0:
        return HEX_DELTA_NEG
    return HEX_DELTA_MUTED


def slot_vertical_bands(client_height: int) -> list[tuple[int, int]]:
    """Return client-relative (top, bottom) pixel coordinates for the 5 pick slots."""
    ch = max(1, int(client_height))
    bands: list[tuple[int, int]] = []
    for idx in range(SLOT_COUNT):
        top = round((REF_FIRST_SLOT_TOP + idx * REF_SLOT_HEIGHT) * ch / REF_VIEWPORT_HEIGHT)
        bottom = round((REF_FIRST_SLOT_TOP + (idx + 1) * REF_SLOT_HEIGHT) * ch / REF_VIEWPORT_HEIGHT)
        bands.append((top, max(top + 1, bottom)))
    return bands


def compute_strip_geometry(
    monitor: dict[str, int],
    client_rect: tuple[int, int, int, int],
    side: str,
    *,
    has_stats_header: bool = False,
) -> dict[str, Any]:
    """Compute outer side-strip screen rect and placement mode with monitor-edge clamping.

    Guaranteed invariant:
      monitor.left <= x and x + width <= monitor.left + monitor.width
      monitor.top  <= y and y + height <= monitor.top + monitor.height
    """
    if side not in ('left', 'right'):
        raise ValueError(f'Invalid side: {side!r}')
    cl, ct, cr, cb = client_rect
    ch = max(300, cb - ct)
    scale = max(0.45, min(ch / 720.0, 2.5))

    bands = slot_vertical_bands(ch)
    strip_top_rel = bands[0][0]
    strip_bottom_rel = bands[-1][1]
    strip_h = max(100, strip_bottom_rel - strip_top_rel)

    ml = int(monitor['left'])
    mt = int(monitor['top'])
    mr = ml + int(monitor['width'])
    mb = mt + int(monitor['height'])

    extra_w = 18 if has_stats_header else 0
    full_w = max(96, round((FULL_STRIP_WIDTH + extra_w) * scale))
    compact_w = max(84, round(COMPACT_STRIP_WIDTH * scale))
    gap = max(2, round(OUTER_GAP * scale))
    margin = SCREEN_MARGIN

    max_h = max(100, (mb - mt) - 2 * margin)
    strip_h = min(strip_h, max_h)
    raw_y = ct + strip_top_rel
    clamped_y = max(mt + margin, min(raw_y, mb - strip_h - margin))

    if side == 'left':
        avail = cl - (ml + margin)
        if avail >= full_w + gap:
            width = full_w
            x = cl - width - gap
            mode = 'outer'
        elif avail >= compact_w + 2:
            width = compact_w
            x = max(ml + margin, cl - width - 2)
            mode = 'outer-compact'
        else:
            width = min(compact_w, max(80, (mr - ml) - 2 * margin))
            x = ml + margin
            mode = 'clamped-compact'
    else:
        avail = (mr - margin) - cr
        if avail >= full_w + gap:
            width = full_w
            x = cr + gap
            mode = 'outer'
        elif avail >= compact_w + 2:
            width = compact_w
            x = min(mr - margin - width, cr + 2)
            mode = 'outer-compact'
        else:
            width = min(compact_w, max(80, (mr - ml) - 2 * margin))
            x = mr - margin - width
            mode = 'clamped-compact'

    x = max(ml, min(x, mr - width))
    clamped_y = max(mt, min(clamped_y, mb - strip_h))
    compact = mode != 'outer'

    return {
        'side': side,
        'mode': mode,
        'compact': compact,
        'scale': scale,
        'x': int(x),
        'y': int(clamped_y),
        'width': int(width),
        'height': int(strip_h),
        'anchor': (int(x - cl), int(clamped_y - ct)),
        'slotBands': [(b0 - strip_top_rel, b1 - strip_top_rel) for b0, b1 in bands],
    }


def _champion_monogram(champion_id: int) -> str:
    try:
        from champion_titles import champion_title
        title = champion_title(champion_id, '')
        if title:
            return title[:2]
    except Exception:
        pass
    return str(champion_id)[-2:]


def _lane_button_state(slot: dict[str, Any], side: str) -> str:
    if slot.get('isManualLane'):
        return 'manual'
    if slot.get('isFlexUnpinned') or (side == 'right' and slot.get('isFlex')):
        return 'flex'
    return 'auto'


def _text_visual_top(y0: int, box_h: int, text: str, font: ImageFont.FreeTypeFont, draw: ImageDraw.ImageDraw) -> float:
    bbox = draw.textbbox((0, 0), text, font=font)
    th = bbox[3] - bbox[1]
    return y0 + (box_h - th) / 2.0 - bbox[1]


def render_bp_counter_strip(
    slots: list[dict[str, Any]],
    geometry: dict[str, Any],
    *,
    teammate_stats: list[dict[str, Any] | None] | None = None,
    active_slot: int | None = None,
    hover_slot: int | None = None,
    return_hotspots: bool = False,
) -> Image.Image | tuple[Image.Image, dict[str, tuple[int, int, int, int]]] | None:
    """Render one vertical outer strip (left or right) aligned with the 5 pick slots.

    Every locked slot receives a chamfered Hextech lane dropdown button in the top-right corner
    of its card (3 low-noise visual states: auto antique-gold, enemy flex warm-amber, manual teal),
    with explicit vertical breathing clearance above the 3rd circular portrait.
    """
    width = int(geometry['width'])
    height = int(geometry['height'])
    scale = float(geometry['scale'])
    compact = bool(geometry.get('compact'))
    side = str(geometry.get('side') or 'right')
    action_side = 'myTeam' if side == 'left' else 'theirTeam'
    bands = geometry['slotBands']

    has_content = False
    for idx in range(SLOT_COUNT):
        slot = slots[idx] if idx < len(slots) else None
        stats = teammate_stats[idx] if (teammate_stats and idx < len(teammate_stats)) else None
        if slot and slot.get('locked') and (slot.get('counters') or slot.get('championId')):
            has_content = True
            break
        if stats is not None:
            has_content = True
            break
    if not has_content:
        return None

    image = Image.new('RGBA', (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    hotspots: dict[str, tuple[int, int, int, int]] = {}

    delta_sz = max(9, round((10.0 if compact else 10.8) * scale))
    delta_font = _font(delta_sz, bold=True, numeric=True)
    badge_sz = max(9, round(9.3 * scale))
    mono_font = _font(max(9, round(10 * scale)), bold=True)
    stats_sz = max(9, round(9.3 * scale))

    pad_x = max(5, round((5.5 if compact else 7.5) * scale))
    pad_y = max(2, round(3.0 * scale))
    card_cut = max(4, round(5.5 * scale))

    for idx in range(SLOT_COUNT):
        if idx >= len(bands):
            break
        top_y, bot_y = bands[idx]
        top_y = max(0, min(height - 2, top_y))
        bot_y = max(top_y + 1, min(height, bot_y))
        slot = slots[idx] if idx < len(slots) else None
        stats = teammate_stats[idx] if (teammate_stats and idx < len(teammate_stats)) else None
        is_locked = bool(slot and slot.get('locked') and (slot.get('championId') or slot.get('counters')))
        counters = (slot.get('counters') or [])[:3] if is_locked else []

        if not is_locked and stats is None:
            continue

        card_top = top_y + max(2, round(2.5 * scale))
        card_bot = bot_y - max(2, round(2.5 * scale))
        card_h = card_bot - card_top
        if card_h < 24:
            continue

        is_self = bool(slot and slot.get('isSelf'))
        is_manual = bool(is_locked and slot and slot.get('isManualLane'))

        if is_manual:
            b_top, b_mid, b_bot = (138, 224, 214), HEX_MANUAL_CARD_BORDER[:3], (20, 74, 72)
            f_top, f_bot = (8, 22, 34), (4, 11, 20)
        elif is_self:
            b_top, b_mid, b_bot = hx.GOLD_SPECULAR, HEX_SELF_BORDER[:3], hx.GOLD_SHADOW
            f_top, f_bot = hx.OBSIDIAN_SELF_TOP, hx.OBSIDIAN_SELF_BOT
        else:
            b_top, b_mid, b_bot = (224, 202, 154), HEX_OUTER_BORDER[:3], (68, 52, 24)
            f_top, f_bot = hx.OBSIDIAN_TOP, hx.OBSIDIAN_BOT

        plaque = hx.render_chamfer_plaque(
            width,
            card_h,
            card_cut,
            fill_top=f_top,
            fill_bot=f_bot,
            fill_alpha=242 if not is_self else 246,
            border_top=b_top,
            border_mid=b_mid,
            border_bot=b_bot,
            border_alpha=248 if is_self else 238,
            border_width=max(1, round(scale)),
            inner_groove=True,
            top_sheen=True,
            diamond_top=False,
            diamond_bottom=False,
        )
        image.alpha_composite(plaque, (0, card_top))
        draw = ImageDraw.Draw(image)

        # Compact top header row: optional teammate stats on left + chamfered lane trigger button on right.
        btn_rect: tuple[int, int, int, int] | None = None
        header_bottom = card_top + pad_y
        if is_locked and slot is not None:
            btn_state = _lane_button_state(slot, side)
            is_open = active_slot == idx
            is_hover = hover_slot == idx
            base_lbl = str(slot.get('laneLabel') or LANE_LABELS_ZH.get(slot.get('lane') or '', '') or '路')
            btn_label = f'{base_lbl}?' if btn_state == 'flex' else base_lbl

            if btn_state == 'manual':
                bf_top = (14, 46, 54) if (is_open or is_hover) else (9, 32, 38)
                bf_bot = (8, 28, 34) if (is_open or is_hover) else (5, 20, 25)
                bb_top, bb_mid, bb_bot = (154, 236, 226), HEX_MANUAL_BORDER[:3], (18, 90, 86)
                bb_alpha = HEX_MANUAL_BORDER[3]
                btn_text = HEX_MANUAL_TEXT
            elif btn_state == 'flex':
                bf_top = (44, 34, 20) if (is_open or is_hover) else (30, 23, 15)
                bf_bot = (24, 18, 11) if (is_open or is_hover) else (16, 13, 9)
                bb_top, bb_mid, bb_bot = (246, 224, 168), HEX_FLEX_BORDER[:3], (86, 62, 24)
                bb_alpha = HEX_FLEX_BORDER[3]
                btn_text = HEX_FLEX_TEXT
            else:
                bf_top = (18, 36, 50) if (is_open or is_hover) else (11, 23, 36)
                bf_bot = (10, 21, 32) if (is_open or is_hover) else (6, 14, 24)
                mid_col = HEX_BADGE_HOVER_BORDER if (is_open or is_hover) else HEX_BADGE_BORDER
                bb_top, bb_mid, bb_bot = (232, 214, 170), mid_col[:3], (68, 52, 24)
                bb_alpha = mid_col[3]
                btn_text = HEX_IVORY if (is_open or is_hover) else HEX_BADGE_TEXT

            dot_r = max(2.0, 2.2 * scale) if btn_state == 'manual' else 0.0
            dot_span = (dot_r * 2.0 + max(2.5, 3.0 * scale)) if dot_r else 0.0
            label_w = hx.measure_mixed(btn_label, badge_sz, bold=True, numeric_ascii=True)
            chev_hw = max(2.1, 2.5 * scale)
            chev_hh = max(1.6, 1.9 * scale)
            inner_pad = max(4, round(4.8 * scale))
            gap_tc = max(3, round(3.2 * scale))

            bw = max(round(26 * scale), round(inner_pad * 2 + dot_span + label_w + gap_tc + chev_hw * 2))
            bh = max(13, round(14.5 * scale))
            bx1 = width - max(4, round(5 * scale))
            bx0 = max(pad_x, bx1 - bw)
            by0 = card_top + max(2, round(2.5 * scale))
            by1 = min(card_bot - 2, by0 + bh)
            btn_rect = (int(bx0), int(by0), int(bx1), int(by1))
            hotspots[f'lane-btn:{action_side}:{idx}'] = btn_rect

            btn_plaque = hx.render_chamfer_plaque(
                int(bx1 - bx0),
                int(by1 - by0),
                max(2, round(3 * scale)),
                fill_top=bf_top,
                fill_bot=bf_bot,
                fill_alpha=248,
                border_top=bb_top,
                border_mid=bb_mid,
                border_bot=bb_bot,
                border_alpha=bb_alpha,
                border_width=1,
                inner_groove=False,
                top_sheen=True,
            )
            image.alpha_composite(btn_plaque, (int(bx0), int(by0)))
            draw = ImageDraw.Draw(image)

            cursor_x = bx0 + inner_pad
            mid_y = (by0 + by1) / 2.0
            if dot_r:
                hx.draw_hex_diamond(draw, cursor_x + dot_r, mid_y, dot_r, HEX_MANUAL_BORDER)
                cursor_x += dot_span
            hx.draw_mixed_text(draw, cursor_x, mid_y, btn_label, badge_sz, btn_text, bold=True, numeric_ascii=True)
            chev_cx = bx1 - inner_pad - chev_hw
            _draw_chevron(draw, chev_cx, mid_y + (0.4 if not is_open else -0.3), chev_hw, chev_hh, btn_text, upward=is_open)
            header_bottom = max(header_bottom, by1)

        # Optional Flex 440 teammate ranked stats header strip (non-anonymous only).
        if stats is not None:
            headline, subline = format_compact_summary(stats)
            text_line = headline
            if subline and not compact:
                streak = stats.get('streakTag') or ''
                kda = stats.get('kda')
                extra = f' · {streak}' if streak else (f' · KDA {kda:.1f}' if kda is not None else '')
                text_line = headline + extra
            right_limit = (btn_rect[0] - max(4, round(5 * scale))) if btn_rect is not None else (width - pad_x)
            avail_w = max(12, right_limit - pad_x)
            text_line = hx.fit_mixed_text(text_line, avail_w, stats_sz, bold=True, numeric_ascii=True)
            stats_cy = ((btn_rect[1] + btn_rect[3]) / 2.0) if btn_rect is not None else (card_top + max(8, round(9 * scale)))
            hx.draw_mixed_text(draw, pad_x, stats_cy, text_line, stats_sz, tier_color(stats), bold=True, numeric_ascii=True)
            header_bottom = max(header_bottom, round(stats_cy + stats_sz * 0.55))

        personal_matchup = slot.get('personalMatchup') if (is_locked and isinstance(slot, dict)) else None
        has_personal_tag = isinstance(personal_matchup, dict) and bool(personal_matchup.get('tag'))
        footer_h = max(11, round(11.8 * scale)) if has_personal_tag else 0
        footer_gap = max(2, round(2.5 * scale)) if has_personal_tag else 0

        if counters:
            # Explicit breathing clearance below the lane button so button NEVER kisses/touches the 3rd portrait ring!
            header_clearance = max(4, round((3.5 if has_personal_tag else 4.5) * scale))
            content_top = header_bottom + header_clearance
            content_bot = card_bot - (footer_h + footer_gap + max(2, round(2 * scale)) if has_personal_tag else max(3, round(3 * scale)))
            avail_h = max(16, content_bot - content_top)

            ring_w = max(1, round((1.5 if has_personal_tag else 1.8) * scale))
            ring_top_pad = ring_w + 1
            delta_h = max(9, round((9.5 if has_personal_tag else 11.2) * scale))
            gap_ad = max(1, round((1.5 if has_personal_tag else 2.2) * scale))

            max_avatar_from_h = max(14, int(avail_h - ring_top_pad - gap_ad - delta_h))
            col_w = (width - 2 * pad_x) / 3.0
            max_avatar_from_w = max(14, int(col_w - max(5, round(6.5 * scale))))
            cap_avatar = round(((23 if has_personal_tag else 32) if not compact else (20 if has_personal_tag else 28)) * scale)
            avatar_sz = max(14, min(max_avatar_from_h, max_avatar_from_w, cap_avatar))

            block_h = ring_top_pad + avatar_sz + gap_ad + delta_h
            start_y = content_top + ring_top_pad + max(0, (avail_h - block_h) // 2)
            # Hard safety floor: outer metallic ring top MUST stay >= 3px below btn_rect bottom!
            if btn_rect is not None:
                min_ay = btn_rect[3] + max(3, round(3.5 * scale)) + ring_w
                if start_y < min_ay:
                    start_y = min_ay

            for c_idx, item in enumerate(counters[:3]):
                cx = pad_x + (c_idx + 0.5) * col_w
                ax = round(cx - avatar_sz / 2.0)
                ay = round(start_y)
                consensus = bool(item.get('consensus'))
                preset = 'consensus' if consensus else 'fallback'
                r_w = ring_w if consensus else max(1, round(1.2 * scale))

                cid = int(item['championId'])
                portrait = _circle_portrait(cid, avatar_sz)
                hx.composite_metallic_circle(
                    image,
                    ax,
                    ay,
                    avatar_sz,
                    portrait,
                    preset=preset,
                    ring_width=r_w,
                    fallback_text=_champion_monogram(cid),
                    fallback_font=mono_font,
                    fallback_color=HEX_IVORY,
                )
                draw = ImageDraw.Draw(image)

                delta_txt = format_delta_pct(item.get('delta'))
                delta_cy = ay + avatar_sz + gap_ad + delta_h * 0.5
                hx.draw_mixed_text(
                    draw,
                    cx,
                    delta_cy,
                    delta_txt,
                    delta_sz if not has_personal_tag else max(8, round(delta_sz * 0.90)),
                    _delta_color(item.get('delta')),
                    bold=True,
                    numeric_ascii=True,
                    align='center',
                    stroke_width=1,
                    stroke_fill=hx.TEXT_SHADOW,
                )

        if has_personal_tag:
            # Integrate 14m personal matchup smoothly into the recessed dark bottom trough of the chamfered slot.
            tone = str(personal_matchup.get('tone') or 'even')
            tag_fill, tag_border, tag_text_col = HEX_LEDGER_TAG_STYLES.get(tone, HEX_LEDGER_TAG_STYLES['even'])
            tag_sz = max(8, round((8.5 if compact else 9.0) * scale))
            tag_txt = str(personal_matchup['tag']).strip()
            inset_x = max(3, round(card_cut * 0.72))
            tx0 = inset_x
            tx1 = width - inset_x
            ty1 = card_bot - max(2, round(2.5 * scale))
            ty0 = max(header_bottom + 1, ty1 - footer_h)

            # Recessed bottom groove fill + crisp accent top hairline (no harsh floating pill box!)
            draw.polygon(
                hx.chamfer_polygon(tx0, ty0, tx1 - 1, ty1 - 1, max(1.5, round(2.0 * scale))),
                fill=tag_fill,
            )
            draw.line((tx0 + 2, ty0, tx1 - 3, ty0), fill=tag_border, width=1)
            # Subtle center accent diamond on the trough hairline
            hx.draw_hex_diamond(draw, (tx0 + tx1) / 2.0, float(ty0), max(1.5, 1.8 * scale), tag_border)

            avail_tag_w = max(12, (tx1 - tx0) - max(4, round(6 * scale)))
            tag_txt = hx.fit_mixed_text(tag_txt, avail_tag_w, tag_sz, bold=True, numeric_ascii=True)
            hx.draw_mixed_text(
                draw,
                (tx0 + tx1) / 2.0,
                (ty0 + ty1) / 2.0 + 0.5,
                tag_txt,
                tag_sz,
                tag_text_col,
                bold=True,
                numeric_ascii=True,
                align='center',
            )

    if return_hotspots:
        return image, hotspots
    return image


# ---------------------------------------------------------------------------
# Native Hextech Lane Dropdown Popup (Geometry + Rendering + Hit-Testing)
# ---------------------------------------------------------------------------

def dropdown_dimensions(scale: float) -> tuple[int, int]:
    """Return physical pixel `(width, height)` for the 6-item Hextech lane dropdown."""
    s = max(0.45, min(float(scale), 2.5))
    menu_w = max(88, round(DROPDOWN_WIDTH * s))
    row_h = max(18, round(DROPDOWN_ROW_HEIGHT * s))
    pad_y = max(3, round(DROPDOWN_PAD_Y * s))
    div_gap = max(6, round(DROPDOWN_DIVIDER_GAP * s))
    menu_h = pad_y * 2 + row_h * 6 + div_gap
    return int(menu_w), int(menu_h)


def compute_dropdown_geometry(
    monitor: dict[str, int],
    strip_geometry: dict[str, Any],
    button_rect: tuple[int, int, int, int],
    menu_size: tuple[int, int],
    client_rect: tuple[int, int, int, int] | None = None,
) -> dict[str, Any]:
    """Position the dropdown flush next to `button_rect`, flipping upward when near bottom edge.

    Guaranteed invariant:
      monitor.left <= x and x + width <= monitor.left + monitor.width
      monitor.top  <= y and y + height <= monitor.top + monitor.height
    """
    ml = int(monitor['left'])
    mt = int(monitor['top'])
    mr = ml + int(monitor['width'])
    mb = mt + int(monitor['height'])

    scale = float(strip_geometry.get('scale', 1.0))
    sx = int(strip_geometry['x'])
    sy = int(strip_geometry['y'])
    bx0, by0, bx1, by1 = map(int, button_rect)
    btn_l, btn_t, btn_r, btn_b = sx + bx0, sy + by0, sx + bx1, sy + by1

    menu_w = min(int(menu_size[0]), max(40, (mr - ml) - 2 * SCREEN_MARGIN))
    menu_h = min(int(menu_size[1]), max(40, (mb - mt) - 2 * SCREEN_MARGIN))
    gap = max(2, round(3 * scale))
    margin = SCREEN_MARGIN

    raw_x = btn_r - menu_w
    x = max(ml + margin, min(raw_x, mr - margin - menu_w))

    space_below = (mb - margin) - (btn_b + gap)
    space_above = (btn_t - gap) - (mt + margin)
    if space_below >= menu_h:
        direction = 'down'
        raw_y = btn_b + gap
    elif space_above >= menu_h:
        direction = 'up'
        raw_y = btn_t - gap - menu_h
    elif space_above > space_below:
        direction = 'up'
        raw_y = btn_t - gap - menu_h
    else:
        direction = 'down'
        raw_y = btn_b + gap

    y = max(mt + margin, min(raw_y, mb - margin - menu_h))
    x = max(ml, min(x, mr - menu_w))
    y = max(mt, min(y, mb - menu_h))

    cl = int(client_rect[0]) if client_rect is not None else sx - int(strip_geometry.get('anchor', (0, 0))[0])
    ct = int(client_rect[1]) if client_rect is not None else sy - int(strip_geometry.get('anchor', (0, 0))[1])

    return {
        'x': int(x),
        'y': int(y),
        'width': int(menu_w),
        'height': int(menu_h),
        'direction': direction,
        'scale': scale,
        'anchor': (int(x - cl), int(y - ct)),
        'buttonScreenRect': (int(btn_l), int(btn_t), int(btn_r), int(btn_b)),
    }


def hit_test_dropdown_row(
    row_meta: list[dict[str, Any]] | None,
    local_x: int,
    local_y: int,
) -> str | None:
    """Return the key of the enabled dropdown row containing `(local_x, local_y)`, or None."""
    if not row_meta:
        return None
    for row in row_meta:
        if not row.get('enabled'):
            continue
        l, t, r, b = row['rect']
        if l <= local_x < r and t <= local_y < b:
            return str(row['key'])
    return None


def render_lane_dropdown(
    slot: dict[str, Any],
    scale: float,
    *,
    hover_key: str | None = None,
) -> tuple[Image.Image, dict[str, tuple[int, int, int, int]], list[dict[str, Any]]]:
    """Render the 6-item 45-degree chamfered Hextech lane selector dropdown popup."""
    s = max(0.45, min(float(scale), 2.5))
    menu_w, menu_h = dropdown_dimensions(s)
    row_h = max(18, round(DROPDOWN_ROW_HEIGHT * s))
    pad_x = max(4, round(DROPDOWN_PAD_X * s))
    pad_y = max(3, round(DROPDOWN_PAD_Y * s))
    div_gap = max(6, round(DROPDOWN_DIVIDER_GAP * s))

    is_manual = bool(slot.get('isManualLane'))
    active_lane = slot.get('lane')
    auto_lbl = str(slot.get('autoLaneLabel') or slot.get('laneLabel') or '')
    avail_raw = slot.get('availableLanes')
    available_set: set[str] | None = set(avail_raw) if isinstance(avail_raw, (list, tuple, set, frozenset)) else None

    cut = max(4, round(5.5 * s))
    image = hx.render_chamfer_plaque(
        menu_w,
        menu_h,
        cut,
        fill_top=(9, 20, 35),
        fill_bot=(4, 10, 19),
        fill_alpha=250,
        border_top=hx.GOLD_SPECULAR,
        border_mid=HEX_DD_BORDER[:3],
        border_bot=hx.GOLD_SHADOW,
        border_alpha=255,
        border_width=max(1, round(1.2 * s)),
        inner_groove=True,
        top_sheen=True,
        diamond_top=True,
        diamond_bottom=False,
    ).copy()
    draw = ImageDraw.Draw(image)

    # Subtle top metallic gleam bar just below upper edge
    hx.draw_tapered_divider(image, cut + 4, 2, menu_w - cut - 5, 2, color=hx.GOLD_SPECULAR, max_alpha=110, diamond=False)

    item_sz = max(9, round(11.0 * s))
    sub_sz = max(8, round(9.4 * s))

    items: list[dict[str, Any]] = [
        {
            'key': 'auto',
            'label': '自动',
            'sub': f'({auto_lbl})' if auto_lbl else '',
            'active': not is_manual,
            'enabled': True,
            'isManualActive': False,
        }
    ]
    for lane in CANONICAL_LANES:
        has_data = True if available_set is None else (lane in available_set)
        items.append({
            'key': lane,
            'label': LANE_FULL_LABELS_ZH[lane],
            'sub': '' if has_data else '无数据',
            'active': is_manual and active_lane == lane,
            'enabled': has_data,
            'isManualActive': is_manual and active_lane == lane,
        })

    hotspots: dict[str, tuple[int, int, int, int]] = {}
    row_meta: list[dict[str, Any]] = []
    cur_y = pad_y
    row_cut = max(2, round(2.5 * s))
    accent_w = max(2, round(2.2 * s))
    text_left = pad_x + max(7, round(8.5 * s))
    right_margin = pad_x + max(5, round(6 * s))

    for idx, item in enumerate(items):
        if idx == 1:
            div_y = cur_y + div_gap // 2
            hx.draw_tapered_divider(
                image,
                pad_x + 3,
                div_y,
                menu_w - pad_x - 4,
                div_y,
                color=hx.GOLD_ANTIQUE,
                max_alpha=175,
                diamond=True,
                diamond_radius=max(1.8, 2.0 * s),
            )
            draw = ImageDraw.Draw(image)
            cur_y += div_gap

        ry0 = cur_y
        ry1 = cur_y + row_h
        rx0 = pad_x
        rx1 = menu_w - pad_x
        rect = (int(rx0), int(ry0), int(rx1), int(ry1))
        key = item['key']
        enabled = bool(item['enabled'])
        is_active = bool(item['active'])
        is_hover = enabled and hover_key == key

        if is_hover:
            draw.polygon(
                hx.chamfer_polygon(rx0, ry0 + 1, rx1 - 1, ry1 - 2, row_cut),
                fill=HEX_DD_HOVER_BG,
                outline=HEX_DD_HOVER_BORDER,
            )
        elif is_active:
            fill_active = HEX_DD_ACTIVE_MANUAL_BG if item['isManualActive'] else HEX_DD_ACTIVE_AUTO_BG
            draw.polygon(
                hx.chamfer_polygon(rx0, ry0 + 1, rx1 - 1, ry1 - 2, row_cut),
                fill=fill_active,
            )

        if is_active:
            accent = HEX_DD_ACTIVE_MANUAL_ACCENT if item['isManualActive'] else HEX_DD_ACTIVE_AUTO_ACCENT
            draw.rectangle(
                (rx0 + 1, ry0 + max(3, round(3.5 * s)), rx0 + 1 + accent_w, ry1 - max(3, round(3.5 * s))),
                fill=accent,
            )

        if not enabled:
            lbl_color = HEX_DD_DISABLED_TEXT
            bold_use = False
        elif is_active:
            lbl_color = HEX_MANUAL_TEXT if item['isManualActive'] else HEX_DD_ACTIVE_AUTO_ACCENT
            bold_use = True
        elif is_hover:
            lbl_color = HEX_IVORY
            bold_use = True
        else:
            lbl_color = HEX_DD_TEXT
            bold_use = False

        mid_y = (ry0 + ry1) / 2.0
        lw = hx.draw_mixed_text(draw, text_left, mid_y, item['label'], item_sz, lbl_color, bold=bold_use, numeric_ascii=True)

        if key == 'auto' and item['sub']:
            sub_x = text_left + lw + max(3, round(4 * s))
            sub_col = HEX_DD_ACTIVE_AUTO_ACCENT if is_active else HEX_DD_SUBTEXT
            hx.draw_mixed_text(draw, sub_x, mid_y, item['sub'], sub_sz, sub_col, bold=False, numeric_ascii=True)
        elif not enabled and item['sub']:
            hx.draw_mixed_text(
                draw,
                menu_w - right_margin,
                mid_y,
                item['sub'],
                sub_sz,
                HEX_DD_NODATA_TEXT,
                bold=False,
                numeric_ascii=True,
                align='right',
            )

        if is_active:
            check_sz = max(7.0, 8.2 * s)
            check_x = menu_w - right_margin - check_sz
            check_col = HEX_DD_ACTIVE_MANUAL_ACCENT if item['isManualActive'] else HEX_DD_ACTIVE_AUTO_ACCENT
            _draw_checkmark(draw, check_x, mid_y, check_sz, check_col, width=max(1, round(1.6 * s)))

        action_name = f'lane-select:{key}' if enabled else f'lane-disabled:{key}'
        hotspots[action_name] = rect
        row_meta.append({'key': key, 'enabled': enabled, 'rect': rect})
        cur_y = ry1

    return image, hotspots, row_meta
