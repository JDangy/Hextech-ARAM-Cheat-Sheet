"""Native Hextech outer side-strip renderer, compact lane dropdowns, and geometry for Ranked BP Top 3 Counters.

Visual contract:
  - Flush outside LeagueClientUx left & right edges, vertically aligned to the 5 pick slots.
  - Deep blue Hextech surface (#09141b), dark gold hairline border, circular portraits,
    compact net winrate delta (+3.4%), and a compact lane selector trigger on every locked slot.
  - Three low-noise button states:
      * Auto/default lane: Hextech dark-gold hairline border (`上▾`)
      * Enemy flex pick (unpinned): warm amber-gold cue (`辅?▾`)
      * Manual user lock: Hextech cyan-teal highlight (`#0ac8b9`) with subtle cyan dot
  - Non-activating Hextech dropdown popup with 6 items (`自动 (X)` + 5 lanes), hover highlight,
    active checkmark, unavailable-lane dimming, and automatic upward/downward monitor clamping.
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
DROPDOWN_WIDTH = 116
DROPDOWN_ROW_HEIGHT = 24
DROPDOWN_PAD_X = 4
DROPDOWN_PAD_Y = 5
DROPDOWN_DIVIDER_GAP = 7

# Hextech color tokens
HEX_CARD_BG = (9, 20, 27, 238)
HEX_CARD_BG_SELF = (16, 26, 30, 244)
HEX_OUTER_BORDER = (120, 90, 40, 235)
HEX_SELF_BORDER = (200, 170, 110, 255)
HEX_CONSENSUS_RING = (216, 180, 104, 255)   # Bright Hextech dark-gold rim for dual-source consensus
HEX_FALLBACK_RING = (95, 112, 123, 225)     # Softer secondary rim for single-source fallback
HEX_AVATAR_BG = (6, 14, 20, 255)

# Lane selector trigger button tokens (3 low-noise states + hover/open feedback)
HEX_BADGE_BG = (12, 26, 36, 248)
HEX_BADGE_BORDER = (146, 117, 63, 248)
HEX_BADGE_TEXT = (228, 203, 148, 255)
HEX_BADGE_HOVER_BG = (20, 41, 55, 252)
HEX_BADGE_HOVER_BORDER = (202, 168, 102, 255)

HEX_FLEX_BG = (34, 27, 17, 250)
HEX_FLEX_BORDER = (224, 168, 72, 255)
HEX_FLEX_TEXT = (248, 210, 120, 255)
HEX_FLEX_HOVER_BG = (48, 38, 22, 252)

HEX_MANUAL_BG = (10, 39, 45, 252)
HEX_MANUAL_BORDER = (10, 200, 185, 255)      # #0ac8b9 Hextech cyan-teal
HEX_MANUAL_TEXT = (114, 244, 233, 255)
HEX_MANUAL_HOVER_BG = (14, 52, 60, 254)
HEX_MANUAL_CARD_BORDER = (34, 148, 140, 240)

# Dropdown popup tokens
HEX_DD_BG = (8, 19, 27, 252)
HEX_DD_BORDER = (182, 146, 82, 255)
HEX_DD_INNER_BORDER = (86, 68, 38, 145)
HEX_DD_DIVIDER = (128, 100, 50, 130)
HEX_DD_HOVER_BG = (25, 51, 67, 252)
HEX_DD_HOVER_BORDER = (176, 144, 84, 190)
HEX_DD_ACTIVE_AUTO_BG = (24, 36, 42, 248)
HEX_DD_ACTIVE_AUTO_ACCENT = (216, 180, 104, 255)
HEX_DD_ACTIVE_MANUAL_BG = (11, 44, 50, 250)
HEX_DD_ACTIVE_MANUAL_ACCENT = (10, 200, 185, 255)
HEX_DD_TEXT = (238, 229, 208, 255)
HEX_DD_SUBTEXT = (176, 164, 134, 255)
HEX_DD_DISABLED_TEXT = (122, 131, 138, 220)
HEX_DD_NODATA_TEXT = (134, 142, 148, 215)

HEX_DELTA_POS = (137, 228, 201, 255)
HEX_DELTA_STRONG = (98, 255, 130, 255)
HEX_DELTA_NEG = (245, 151, 143, 255)
HEX_DELTA_MUTED = (187, 181, 164, 255)
HEX_IVORY = (240, 230, 210, 255)
HEX_MUTED = (168, 164, 150, 255)

# Personal 14m matchup ledger micro-tag tokens (disadvantage / advantage / even)
HEX_LEDGER_TAG_STYLES = {
    'disadvantage': (
        (46, 18, 22, 236),
        (214, 98, 90, 228),
        (252, 168, 158, 255),
    ),
    'advantage': (
        (10, 38, 36, 236),
        (24, 198, 184, 228),
        (126, 244, 228, 255),
    ),
    'even': (
        (20, 30, 38, 232),
        (138, 124, 92, 206),
        (218, 212, 196, 255),
    ),
}


@lru_cache(maxsize=64)
def _font(size: int, bold: bool = False, numeric: bool = False) -> ImageFont.FreeTypeFont:
    name = ('consolab.ttf' if bold else 'consola.ttf') if numeric else ('msyhbd.ttc' if bold else 'msyh.ttc')
    try:
        return ImageFont.truetype(str(Path('C:/Windows/Fonts') / name), max(9, int(size)))
    except OSError:
        return ImageFont.load_default()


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
    mask = Image.new('L', (size * 2, size * 2), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 2 - 1, size * 2 - 1), fill=255)
    mask = mask.resize((size, size), Image.Resampling.LANCZOS)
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
    """Draw a razor-sharp geometric Hextech dropdown triangle (no font-glyph fallback risk)."""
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

    # Ensure strip height fits within monitor height.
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

    # Final hard clamp against monitor boundaries.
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

    Every locked slot receives a compact Hextech lane dropdown button in the top-right corner
    of its card (3 low-noise visual states: auto dark-gold, enemy flex warm-amber, manual cyan-teal).
    Unlocked/hovered slots stay blank and produce no hotspots.

    Returns an RGBA Pillow Image sized `(geometry['width'], geometry['height'])` by default,
    or `(image, hotspots)` when `return_hotspots=True`, or `None` if nothing is visible.
    """
    width = int(geometry['width'])
    height = int(geometry['height'])
    scale = float(geometry['scale'])
    compact = bool(geometry.get('compact'))
    side = str(geometry.get('side') or 'right')
    action_side = 'myTeam' if side == 'left' else 'theirTeam'
    bands = geometry['slotBands']

    # Check if there is anything to paint on this side.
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

    delta_font = _font(max(9, round((10 if compact else 10.5) * scale)), bold=True, numeric=True)
    badge_font = _font(max(9, round(9.5 * scale)), bold=True)
    mono_font = _font(max(9, round(10 * scale)), bold=True)
    stats_font = _font(max(9, round(9.5 * scale)), bold=True)

    pad_x = max(4, round((5 if compact else 7) * scale))
    pad_y = max(2, round(3 * scale))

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

        card_top = top_y + max(2, round(3 * scale))
        card_bot = bot_y - max(2, round(3 * scale))
        if card_bot - card_top < 24:
            continue

        is_self = bool(slot and slot.get('isSelf'))
        is_manual = bool(is_locked and slot and slot.get('isManualLane'))
        bg = HEX_CARD_BG_SELF if is_self else HEX_CARD_BG
        if is_manual:
            border = HEX_MANUAL_CARD_BORDER
        elif is_self:
            border = HEX_SELF_BORDER
        else:
            border = HEX_OUTER_BORDER
        radius = max(3, round(5 * scale))
        draw.rounded_rectangle(
            (0, card_top, width - 1, card_bot - 1),
            radius=radius,
            fill=bg,
            outline=border,
            width=max(1, round(scale)),
        )

        # Compact top header row: optional teammate stats on left + lane trigger button on right.
        btn_rect: tuple[int, int, int, int] | None = None
        header_bottom = card_top + pad_y
        if is_locked and slot is not None:
            btn_state = _lane_button_state(slot, side)
            is_open = active_slot == idx
            is_hover = hover_slot == idx
            base_lbl = str(slot.get('laneLabel') or LANE_LABELS_ZH.get(slot.get('lane') or '', '') or '路')
            btn_label = f'{base_lbl}?' if btn_state == 'flex' else base_lbl

            if btn_state == 'manual':
                btn_fill = HEX_MANUAL_HOVER_BG if (is_open or is_hover) else HEX_MANUAL_BG
                btn_border = HEX_MANUAL_BORDER
                btn_text = HEX_MANUAL_TEXT
            elif btn_state == 'flex':
                btn_fill = HEX_FLEX_HOVER_BG if (is_open or is_hover) else HEX_FLEX_BG
                btn_border = HEX_FLEX_BORDER
                btn_text = HEX_FLEX_TEXT
            else:
                btn_fill = HEX_BADGE_HOVER_BG if (is_open or is_hover) else HEX_BADGE_BG
                btn_border = HEX_BADGE_HOVER_BORDER if (is_open or is_hover) else HEX_BADGE_BORDER
                btn_text = HEX_IVORY if (is_open or is_hover) else HEX_BADGE_TEXT

            dot_r = max(2, round(2.1 * scale)) if btn_state == 'manual' else 0
            dot_span = (dot_r * 2 + max(2, round(3 * scale))) if dot_r else 0
            label_w = draw.textlength(btn_label, font=badge_font)
            chev_hw = max(2.2, 2.7 * scale)
            chev_hh = max(1.8, 2.0 * scale)
            inner_pad = max(4, round(5 * scale))
            gap_tc = max(3, round(3.5 * scale))

            bw = max(round(26 * scale), round(inner_pad * 2 + dot_span + label_w + gap_tc + chev_hw * 2))
            bh = max(14, round(15.5 * scale))
            bx1 = width - max(3, round(4 * scale))
            bx0 = max(pad_x, bx1 - bw)
            by0 = card_top + max(2, round(2.5 * scale))
            by1 = min(card_bot - 2, by0 + bh)
            btn_rect = (int(bx0), int(by0), int(bx1), int(by1))
            hotspots[f'lane-btn:{action_side}:{idx}'] = btn_rect

            draw.rounded_rectangle(
                (bx0, by0, bx1 - 1, by1 - 1),
                radius=max(2, round(3 * scale)),
                fill=btn_fill,
                outline=btn_border,
                width=max(1, round(1.1 * scale)),
            )

            cursor_x = bx0 + inner_pad
            mid_y = (by0 + by1) / 2.0
            if dot_r:
                draw.ellipse(
                    (cursor_x, mid_y - dot_r, cursor_x + dot_r * 2, mid_y + dot_r),
                    fill=HEX_MANUAL_BORDER,
                )
                cursor_x += dot_span
            ty = _text_visual_top(by0, by1 - by0, btn_label, badge_font, draw)
            draw.text((cursor_x, ty), btn_label, font=badge_font, fill=btn_text)
            chev_cx = bx1 - inner_pad - chev_hw
            _draw_chevron(draw, chev_cx, mid_y + (0.4 if not is_open else -0.3), chev_hw, chev_hh, btn_text, upward=is_open)
            header_bottom = max(header_bottom, by1 + max(1, round(2 * scale)))

        # Optional Flex 440 teammate ranked stats header strip (non-anonymous only).
        if stats is not None:
            headline, subline = format_compact_summary(stats)
            text_line = headline
            if subline and not compact:
                streak = stats.get('streakTag') or ''
                kda = stats.get('kda')
                extra = f' · {streak}' if streak else (f' · KDA {kda:.1f}' if kda is not None else '')
                text_line = headline + extra
            right_limit = (btn_rect[0] - max(3, round(4 * scale))) if btn_rect is not None else (width - pad_x)
            avail_w = max(12, right_limit - pad_x)
            while len(text_line) > 2 and draw.textlength(text_line, font=stats_font) > avail_w:
                text_line = text_line[:-2] + '…'
            stats_top = card_top + max(2, round(3 * scale))
            if btn_rect is not None:
                stats_y = _text_visual_top(btn_rect[1], btn_rect[3] - btn_rect[1], text_line, stats_font, draw)
            else:
                stats_y = stats_top
            draw.text((pad_x, stats_y), text_line, font=stats_font, fill=tier_color(stats))
            header_bottom = max(header_bottom, stats_top + max(13, round(15 * scale)))

        personal_matchup = slot.get('personalMatchup') if (is_locked and isinstance(slot, dict)) else None
        has_personal_tag = isinstance(personal_matchup, dict) and bool(personal_matchup.get('tag'))
        footer_h = max(12, round(13.5 * scale)) if has_personal_tag else 0
        footer_gap = max(1, round(2 * scale)) if has_personal_tag else 0

        if counters:
            # Draw 3 circular portraits + compact net counter delta (+3.4%) evenly spaced below header.
            content_top = header_bottom
            content_bot = card_bot - pad_y - footer_h - footer_gap
            avail_h = max(18, content_bot - content_top)
            delta_h = max(9, round((10.5 if has_personal_tag else 12) * scale))
            gap_ad = max(1, round((1.2 if has_personal_tag else 2.0) * scale))
            max_avatar_from_h = max(14, avail_h - delta_h - gap_ad)
            col_w = (width - 2 * pad_x) / 3.0
            max_avatar_from_w = max(14, int(col_w - max(4, round(6 * scale))))
            cap_avatar = round(((30 if has_personal_tag else 38) if not compact else (26 if has_personal_tag else 32)) * scale)
            avatar_sz = min(max_avatar_from_h, max_avatar_from_w, cap_avatar)
            avatar_sz = max(14, avatar_sz)

            block_h = avatar_sz + gap_ad + delta_h
            start_y = content_top + max(0, (avail_h - block_h) // 2)

            for c_idx, item in enumerate(counters[:3]):
                cx = pad_x + (c_idx + 0.5) * col_w
                ax = round(cx - avatar_sz / 2)
                ay = round(start_y)
                consensus = bool(item.get('consensus'))
                ring_color = HEX_CONSENSUS_RING if consensus else HEX_FALLBACK_RING
                ring_width = max(2, round(1.8 * scale)) if consensus else max(1, round(1.0 * scale))

                draw.ellipse(
                    (ax - ring_width, ay - ring_width, ax + avatar_sz + ring_width - 1, ay + avatar_sz + ring_width - 1),
                    fill=HEX_AVATAR_BG,
                    outline=ring_color,
                    width=ring_width,
                )

                cid = int(item['championId'])
                portrait = _circle_portrait(cid, avatar_sz)
                if portrait is not None:
                    image.alpha_composite(portrait, (ax, ay))
                else:
                    mono = _champion_monogram(cid)
                    mw = draw.textlength(mono, font=mono_font)
                    draw.text((ax + (avatar_sz - mw) / 2, ay + (avatar_sz - round(11 * scale)) / 2),
                              mono, font=mono_font, fill=HEX_IVORY)

                draw.ellipse(
                    (ax - ring_width, ay - ring_width, ax + avatar_sz + ring_width - 1, ay + avatar_sz + ring_width - 1),
                    outline=ring_color,
                    width=ring_width,
                )

                delta_txt = format_delta_pct(item.get('delta'))
                dw = draw.textlength(delta_txt, font=delta_font)
                dy = ay + avatar_sz + gap_ad
                draw.text(
                    (cx - dw / 2, dy),
                    delta_txt,
                    font=delta_font,
                    fill=_delta_color(item.get('delta')),
                    stroke_width=1,
                    stroke_fill=(4, 10, 14, 220),
                )

        if has_personal_tag:
            tone = str(personal_matchup.get('tone') or 'even')
            tag_fill, tag_border, tag_text_col = HEX_LEDGER_TAG_STYLES.get(tone, HEX_LEDGER_TAG_STYLES['even'])
            tag_font = _font(max(8, round((8.8 if compact else 9.3) * scale)), bold=True)
            tag_txt = str(personal_matchup['tag']).strip()
            tx0 = max(3, pad_x - 1)
            tx1 = width - max(3, pad_x - 1)
            ty1 = card_bot - max(2, round(2.5 * scale))
            ty0 = max(header_bottom + 1, ty1 - footer_h)
            draw.rounded_rectangle(
                (tx0, ty0, tx1 - 1, ty1 - 1),
                radius=max(2, round(3 * scale)),
                fill=tag_fill,
                outline=tag_border,
                width=1,
            )
            avail_tag_w = max(12, (tx1 - tx0) - max(4, round(6 * scale)))
            while len(tag_txt) > 3 and draw.textlength(tag_txt, font=tag_font) > avail_tag_w:
                tag_txt = tag_txt[:-2] + '…'
            tw = draw.textlength(tag_txt, font=tag_font)
            t_x = tx0 + (tx1 - tx0 - tw) / 2.0
            t_y = _text_visual_top(ty0, ty1 - ty0, tag_txt, tag_font, draw)
            draw.text((t_x, t_y), tag_txt, font=tag_font, fill=tag_text_col)

    if return_hotspots:
        return image, hotspots
    return image


# ---------------------------------------------------------------------------
# Native Hextech Lane Dropdown Popup (Geometry + Rendering + Hit-Testing)
# ---------------------------------------------------------------------------

def dropdown_dimensions(scale: float) -> tuple[int, int]:
    """Return physical pixel `(width, height)` for the 6-item Hextech lane dropdown."""
    s = max(0.45, min(float(scale), 2.5))
    menu_w = max(86, round(DROPDOWN_WIDTH * s))
    row_h = max(18, round(DROPDOWN_ROW_HEIGHT * s))
    pad_y = max(3, round(DROPDOWN_PAD_Y * s))
    div_gap = max(5, round(DROPDOWN_DIVIDER_GAP * s))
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

    # Right-align popup with trigger button's right edge so it hugs the strip cleanly.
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
    # Final hard clamp against exact monitor bounds.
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
    """Render the 6-item native Hextech lane selector dropdown popup.

    Items:
      0. `自动 (X)` — clears manual override and reverts to automatic inference
      1..5. `上单`, `打野`, `中单`, `下路`, `辅助`
    Lanes absent from `slot['availableLanes']` (when provided) are dimmed and marked `无数据`.

    Returns `(image, hotspots, row_meta)`.
    """
    s = max(0.45, min(float(scale), 2.5))
    menu_w, menu_h = dropdown_dimensions(s)
    row_h = max(18, round(DROPDOWN_ROW_HEIGHT * s))
    pad_x = max(3, round(DROPDOWN_PAD_X * s))
    pad_y = max(3, round(DROPDOWN_PAD_Y * s))
    div_gap = max(5, round(DROPDOWN_DIVIDER_GAP * s))

    is_manual = bool(slot.get('isManualLane'))
    active_lane = slot.get('lane')
    auto_lbl = str(slot.get('autoLaneLabel') or slot.get('laneLabel') or '')
    avail_raw = slot.get('availableLanes')
    available_set: set[str] | None = set(avail_raw) if isinstance(avail_raw, (list, tuple, set, frozenset)) else None

    image = Image.new('RGBA', (menu_w, menu_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    radius = max(3, round(4 * s))
    # Outer Hextech deep-blue card + dark gold frame + delicate inner bevel.
    draw.rounded_rectangle(
        (0, 0, menu_w - 1, menu_h - 1),
        radius=radius,
        fill=HEX_DD_BG,
        outline=HEX_DD_BORDER,
        width=max(1, round(1.3 * s)),
    )
    if menu_w > 6 and menu_h > 6:
        draw.rounded_rectangle(
            (2, 2, menu_w - 3, menu_h - 3),
            radius=max(2, radius - 1),
            outline=HEX_DD_INNER_BORDER,
            width=1,
        )

    item_font = _font(max(9, round(11 * s)), bold=False)
    item_bold_font = _font(max(9, round(11 * s)), bold=True)
    sub_font = _font(max(8, round(9.5 * s)), bold=False)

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
    row_radius = max(2, round(3 * s))
    accent_w = max(2, round(2.5 * s))
    text_left = pad_x + max(6, round(8 * s))
    right_margin = pad_x + max(5, round(6 * s))

    for idx, item in enumerate(items):
        if idx == 1:
            div_y = cur_y + div_gap // 2
            draw.line(
                (pad_x + 3, div_y, menu_w - pad_x - 4, div_y),
                fill=HEX_DD_DIVIDER,
                width=1,
            )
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
            draw.rounded_rectangle(
                (rx0, ry0, rx1 - 1, ry1 - 1),
                radius=row_radius,
                fill=HEX_DD_HOVER_BG,
                outline=HEX_DD_HOVER_BORDER,
                width=1,
            )
        elif is_active:
            fill_active = HEX_DD_ACTIVE_MANUAL_BG if item['isManualActive'] else HEX_DD_ACTIVE_AUTO_BG
            draw.rounded_rectangle(
                (rx0, ry0, rx1 - 1, ry1 - 1),
                radius=row_radius,
                fill=fill_active,
            )

        if is_active:
            accent = HEX_DD_ACTIVE_MANUAL_ACCENT if item['isManualActive'] else HEX_DD_ACTIVE_AUTO_ACCENT
            draw.rounded_rectangle(
                (rx0, ry0 + max(2, round(3 * s)), rx0 + accent_w, ry1 - max(2, round(3 * s))),
                radius=1,
                fill=accent,
            )

        if not enabled:
            lbl_color = HEX_DD_DISABLED_TEXT
            font_use = item_font
        elif is_active:
            lbl_color = HEX_MANUAL_TEXT if item['isManualActive'] else HEX_DD_ACTIVE_AUTO_ACCENT
            font_use = item_bold_font
        elif is_hover:
            lbl_color = HEX_IVORY
            font_use = item_bold_font
        else:
            lbl_color = HEX_DD_TEXT
            font_use = item_font

        lbl_y = _text_visual_top(ry0, row_h, item['label'], font_use, draw)
        draw.text((text_left, lbl_y), item['label'], font=font_use, fill=lbl_color)

        if key == 'auto' and item['sub']:
            lw = draw.textlength(item['label'], font=font_use)
            sub_x = text_left + lw + max(3, round(4 * s))
            sub_y = _text_visual_top(ry0, row_h, item['sub'], sub_font, draw)
            sub_col = HEX_DD_ACTIVE_AUTO_ACCENT if is_active else HEX_DD_SUBTEXT
            draw.text((sub_x, sub_y), item['sub'], font=sub_font, fill=sub_col)
        elif not enabled and item['sub']:
            sw = draw.textlength(item['sub'], font=sub_font)
            sub_y = _text_visual_top(ry0, row_h, item['sub'], sub_font, draw)
            draw.text((menu_w - right_margin - sw, sub_y), item['sub'], font=sub_font, fill=HEX_DD_NODATA_TEXT)

        if is_active:
            check_sz = max(7.0, 8.5 * s)
            check_x = menu_w - right_margin - check_sz
            check_cy = (ry0 + ry1) / 2.0
            check_col = HEX_DD_ACTIVE_MANUAL_ACCENT if item['isManualActive'] else HEX_DD_ACTIVE_AUTO_ACCENT
            _draw_checkmark(draw, check_x, check_cy, check_sz, check_col, width=max(1, round(1.7 * s)))

        action_name = f'lane-select:{key}' if enabled else f'lane-disabled:{key}'
        hotspots[action_name] = rect
        row_meta.append({'key': key, 'enabled': enabled, 'rect': rect})
        cur_y = ry1

    return image, hotspots, row_meta
