"""Unified full-height architectural side wings, compact lane dropdowns, and geometry for Ranked BP.

Visual contract (v5 · aligned with docs/images/champ-select.jpg):
  - Flush outside LeagueClientUx left & right edges, rendered as ONE continuous full-height
    architectural obsidian panel spanning all 5 pick slots with crisp 90-degree corners,
    1px dark-gold outer frame, and faint 1px horizontal hairlines aligned 1:1 with client rows.
  - Wide-screen adaptive width: expands gracefully to 248-252px when outer screen margin is ample
    (e.g., centered 1280x720 on 1920x1080/2K) and contracts smoothly down to ~176px on tight
    margins, always strictly clamped inside monitor bounds with zero client overlap.
  - Generous typography & 4x supersampled metallic portrait bezels (consensus gold vs single-source
    bronze), bold 14px Beaufort winrate deltas, clean 13px ally stats / enemy 14m ledger top-row
    readouts, and restrained flat 90-degree dark-gold hairline lane dropdown buttons.
  - Main wing surface remains click-through; ONLY the compact lane buttons and open dropdown
    menu rows expose non-activating hotspot hit regions.
"""
from __future__ import annotations

from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from ranked_counter_data import CANONICAL_LANES, LANE_FULL_LABELS_ZH, LANE_LABELS_ZH
from ranked_stats import resolve_display_winrate
from ranked_stats_views import (
    format_loading_tier,
    format_loading_tier_compact,
    select_player_micro_badges,
    tier_color,
    wr_color,
)
import panel_design as data
import ranked_ui_style as hx

# Client vertical slot layout matching draft_attached.py (861px reference viewport).
REF_VIEWPORT_HEIGHT = 861.0
REF_FIRST_SLOT_TOP = 112.0
REF_SLOT_HEIGHT = 96.0
SLOT_COUNT = 5

# Logical dimensions at scale=1.0 (720px tall client).
FULL_STRIP_WIDTH = 248
COMPACT_STRIP_WIDTH = 176
OUTER_GAP = 6
SCREEN_MARGIN = 4

# Dropdown popup logical dimensions at scale=1.0.
DROPDOWN_WIDTH = 132
DROPDOWN_ROW_HEIGHT = 28
DROPDOWN_PAD_X = 6
DROPDOWN_PAD_Y = 6
DROPDOWN_DIVIDER_GAP = 9

# Restrained architectural Hextech color tokens
HEX_CARD_BG = (7, 15, 26, 242)
HEX_CARD_BG_SELF = (20, 24, 22, 244)
HEX_OUTER_BORDER = (132, 106, 60, 238)
HEX_SELF_BORDER = (208, 168, 86, 255)
HEX_CONSENSUS_RING = (200, 155, 60, 255)     # Antique Hextech gold mid-band for dual-source consensus
HEX_FALLBACK_RING = (118, 108, 90, 255)      # Matte iron-bronze mid-band for single-source fallback
HEX_AVATAR_BG = (4, 10, 18, 255)

# Lane selector trigger button tokens (3 low-noise states + hover/open feedback)
HEX_BADGE_BG = (10, 20, 32, 246)
HEX_BADGE_BORDER = (168, 134, 72, 255)
HEX_BADGE_TEXT = (224, 206, 166, 255)
HEX_BADGE_HOVER_BG = (18, 34, 48, 252)
HEX_BADGE_HOVER_BORDER = (212, 178, 110, 255)

HEX_FLEX_BG = (28, 22, 15, 250)
HEX_FLEX_BORDER = (218, 174, 86, 255)
HEX_FLEX_TEXT = (242, 214, 146, 255)
HEX_FLEX_HOVER_BG = (40, 31, 19, 252)

HEX_MANUAL_BG = (8, 30, 36, 252)
HEX_MANUAL_BORDER = (43, 196, 179, 255)      # #2BC4B3 restrained Hextech teal
HEX_MANUAL_TEXT = (146, 232, 222, 255)
HEX_MANUAL_HOVER_BG = (12, 42, 49, 254)
HEX_MANUAL_CARD_BORDER = (43, 168, 156, 245)

# Dropdown popup tokens
HEX_DD_BG = (6, 14, 24, 252)
HEX_DD_BORDER = (168, 134, 72, 250)
HEX_DD_INNER_BORDER = (74, 55, 23, 155)
HEX_DD_DIVIDER = (156, 126, 70, 140)
HEX_DD_HOVER_BG = (19, 39, 54, 250)
HEX_DD_HOVER_BORDER = (188, 154, 92, 145)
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

# Personal 14m matchup ledger top-row micro-badge tokens (disadvantage / advantage / even)
HEX_LEDGER_TAG_STYLES = {
    'disadvantage': (
        (32, 15, 20, 208),
        (192, 92, 88, 232),
        (240, 154, 148, 255),
    ),
    'advantage': (
        (9, 30, 33, 208),
        (43, 196, 179, 232),
        (134, 228, 216, 255),
    ),
    'even': (
        (14, 23, 33, 206),
        (146, 126, 88, 214),
        (216, 206, 186, 255),
    ),
}


def _font(size: int, bold: bool = False, numeric: bool = False) -> ImageFont.FreeTypeFont:
    return hx.hex_font(size, bold=bold, numeric=numeric, text='0' if numeric else '中')


def _circle_portrait(champion_id: int, size: int) -> Image.Image | None:
    return hx.circle_portrait(champion_id, size)


_circle_portrait_at = hx.circle_portrait_at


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
    """Compute adaptive outer side-wing screen rect and placement mode with monitor-edge clamping.

    Wide-screen adaptive policy:
      - Ample outer margin (avail >= wide_w + gap): spacious 248-252px wing (`mode='outer'`)
      - Moderate outer margin (compact_w + 2 <= avail < wide_w + gap): smooth width contraction
        down to ~176px (`mode='outer-compact'`) with zero client overlap
      - Tight / flush edge: safely clamped inside monitor bounds (`mode='clamped-compact'`)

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

    extra_w = 4 if has_stats_header else 0
    full_w = max(140, round((FULL_STRIP_WIDTH + extra_w) * scale))
    compact_w = max(120, round(COMPACT_STRIP_WIDTH * scale))
    gap = max(3, round(OUTER_GAP * scale))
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
            eff_gap = min(gap, max(2, avail - compact_w))
            width = min(full_w, max(compact_w, avail - eff_gap))
            x = max(ml + margin, cl - width - eff_gap)
            mode = 'outer-compact'
        else:
            width = min(compact_w, max(100, (mr - ml) - 2 * margin))
            x = ml + margin
            mode = 'clamped-compact'
    else:
        avail = (mr - margin) - cr
        if avail >= full_w + gap:
            width = full_w
            x = cr + gap
            mode = 'outer'
        elif avail >= compact_w + 2:
            eff_gap = min(gap, max(2, avail - compact_w))
            width = min(full_w, max(compact_w, avail - eff_gap))
            x = min(mr - margin - width, cr + eff_gap)
            mode = 'outer-compact'
        else:
            width = min(compact_w, max(100, (mr - ml) - 2 * margin))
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


def _draw_slot_tint(
    image: Image.Image,
    y0: int,
    y1: int,
    width: int,
    rgb: tuple[int, int, int],
    *,
    max_alpha: int = 34,
    accent_bar_x: int | None = None,
    accent_rgba: tuple[int, int, int, int] | None = None,
) -> None:
    """Paint a subtle horizontal architectural tint wash inside one slot band."""
    h = max(1, int(y1 - y0))
    w = max(2, int(width) - 2)
    u = np.linspace(0.0, 1.0, w, dtype=np.float32)
    fade = 1.0 - 0.55 * (u ** 1.2)
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[:, :, 0] = rgb[0]
    arr[:, :, 1] = rgb[1]
    arr[:, :, 2] = rgb[2]
    arr[:, :, 3] = np.rint(np.clip(fade * max_alpha, 0, 255)).astype(np.uint8)[None, :]
    image.alpha_composite(Image.fromarray(arr, mode='RGBA'), (1, int(y0)))
    if accent_bar_x is not None and accent_rgba is not None:
        draw = ImageDraw.Draw(image)
        draw.rectangle((accent_bar_x, y0 + 1, accent_bar_x + 1, y1 - 2), fill=accent_rgba)


def _format_ally_header_segments(
    stats: dict[str, Any],
    *,
    compact: bool = False,
) -> list[tuple[str, bool, tuple[int, int, int, int]]]:
    """Build crisp high-signal ally header segments (e.g. `翡翠I 62 · 59% · 4连胜` or `隐藏`)."""
    if isinstance(stats, dict) and (stats.get('isBot') or stats.get('status') == 'bot'):
        return [('人机', False, (148, 152, 158, 210))]
    if not isinstance(stats, dict) or stats.get('status') != 'ok':
        return [('隐藏', False, (148, 152, 158, 210))]

    tier_txt = format_loading_tier(stats)
    t_col = tier_color(stats)
    wr, _games_n, _is_recent = resolve_display_winrate(stats)
    streak = str(stats.get('streakTag') or '').strip()
    kda = stats.get('kda')

    segs: list[tuple[str, bool, tuple[int, int, int, int]]] = [(tier_txt, True, t_col)]
    dot_col = (164, 162, 152, 225)
    if wr is not None:
        segs.append((' · ', False, dot_col))
        segs.append((f'{wr * 100:.0f}%', True, wr_color(wr)))
    if not compact:
        badges = select_player_micro_badges(stats, max_badges=1)
        if badges:
            b_txt, b_col = badges[0]
            segs.append((' · ', False, dot_col))
            segs.append((b_txt, True, b_col))
        elif streak:
            s_col = hx.SEM_TEAL if '连胜' in streak else hx.SEM_NEG
            segs.append((' · ', False, dot_col))
            segs.append((streak, True, s_col))
        elif isinstance(kda, (int, float)):
            segs.append((' · ', False, dot_col))
            segs.append((f'{kda:.1f}', False, hx.TEXT_SECONDARY))
    return segs


def _draw_fitted_segments(
    draw: ImageDraw.ImageDraw,
    x: float,
    cy: float,
    segments: list[tuple[str, bool, tuple[int, int, int, int]]],
    max_width: float,
    size: int,
    *,
    min_size: int = 10,
    compact_head_text: str | None = None,
) -> None:
    """Draw multi-colored segments left-aligned with stroke budget, compact-tier fallback, then size/tail stepping."""
    if not segments or max_width <= 8:
        return
    stroke_w = 1
    budget = max(8.0, float(max_width) - 2.0 * stroke_w)
    floor_sz = max(min_size, size - 2)

    compact_segments: list[tuple[str, bool, tuple[int, int, int, int]]] | None = None
    if compact_head_text and compact_head_text != segments[0][0]:
        compact_segments = [(compact_head_text, segments[0][1], segments[0][2]), *segments[1:]]

    # Build tier-level groups (keep all info first -> drop trailing optional group -> tier only).
    groups: list[list[list[tuple[str, bool, tuple[int, int, int, int]]]]] = []
    full_group = [segments]
    if compact_segments is not None:
        full_group.append(compact_segments)
    groups.append(full_group)

    if len(segments) >= 5:
        mid_group = [segments[:3]]
        if compact_segments is not None:
            mid_group.append(compact_segments[:3])
        groups.append(mid_group)
    if len(segments) >= 3:
        head_group = [segments[:1]]
        if compact_segments is not None:
            head_group.append(compact_segments[:1])
        groups.append(head_group)

    chosen = groups[-1][-1]
    chosen_sz = floor_sz
    found = False
    for variants in groups:
        # At each font size (starting full size), try full tier first then compact tier before shrinking font.
        for sz in range(size, floor_sz - 1, -1):
            for cand in variants:
                w_tot = sum(hx.measure_mixed(txt, sz, bold=b, numeric_ascii=True) for txt, b, _ in cand)
                if w_tot <= budget:
                    chosen = cand
                    chosen_sz = sz
                    found = True
                    break
            if found:
                break
        if found:
            break

    cur_x = float(x) + stroke_w
    remaining = float(budget)
    for txt, is_bold, col in chosen:
        if remaining <= 4:
            break
        adv_need = hx.measure_mixed(txt, chosen_sz, bold=is_bold, numeric_ascii=True)
        draw_txt = txt if adv_need <= remaining else hx.fit_mixed_text(
            txt, remaining, chosen_sz, bold=is_bold, numeric_ascii=True
        )
        adv = hx.draw_mixed_text(
            draw,
            cur_x,
            cy,
            draw_txt,
            chosen_sz,
            col,
            bold=is_bold,
            numeric_ascii=True,
            stroke_width=stroke_w,
            stroke_fill=hx.TEXT_SHADOW,
        )
        cur_x += adv
        remaining -= adv


def _format_ledger_top_text(raw_tag: str) -> str:
    txt = str(raw_tag or '').strip()
    if txt.startswith('你14m'):
        return txt[1:].strip()
    return txt


def render_bp_counter_strip(
    slots: list[dict[str, Any]],
    geometry: dict[str, Any],
    *,
    teammate_stats: list[dict[str, Any] | None] | None = None,
    active_slot: int | None = None,
    hover_slot: int | None = None,
    return_hotspots: bool = False,
) -> Image.Image | tuple[Image.Image, dict[str, tuple[int, int, int, int]]] | None:
    """Render one unified full-height architectural side wing aligned 1:1 with the 5 pick slots."""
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

    # One unified full-height deep-obsidian architectural panel spanning all 5 slots
    image = hx.render_arch_panel(
        width,
        height,
        fill_top=hx.ARCH_BG_TOP,
        fill_bot=hx.ARCH_BG_BOT,
        fill_alpha=240,
        border_top=(174, 146, 92),
        border_mid=HEX_OUTER_BORDER[:3],
        border_bot=(70, 54, 28),
        border_alpha=235,
        border_width=1,
        inner_groove=True,
        top_highlight=True,
        bottom_highlight=True,
    ).copy()
    draw = ImageDraw.Draw(image)
    hotspots: dict[str, tuple[int, int, int, int]] = {}

    delta_sz = max(11, round((13.0 if compact else 14.2) * scale))
    badge_sz = max(10, round((11.2 if compact else 12.2) * scale))
    stats_sz = max(10, round((11.5 if compact else 13.0) * scale))
    ledger_sz = max(10, round((11.2 if compact else 12.6) * scale))
    empty_sz = max(10, round(12.0 * scale))
    mono_font = _font(max(10, round(11.5 * scale)), bold=True)

    pad_x = max(7, round((8.0 if compact else 11.0) * scale))

    for idx in range(SLOT_COUNT):
        if idx >= len(bands):
            break
        top_y, bot_y = bands[idx]
        top_y = max(1, min(height - 2, top_y))
        bot_y = max(top_y + 1, min(height - 1, bot_y))
        slot_h = bot_y - top_y

        # Faint 1px horizontal hairline separating adjacent slots 1:1 with client rows
        if idx > 0:
            hx.draw_arch_hline(
                image, 2, width - 3, top_y,
                color=hx.ARCH_HAIRLINE, alpha=72, thickness=1, feather=max(4, round(8 * scale)),
            )
            draw = ImageDraw.Draw(image)

        slot = slots[idx] if idx < len(slots) else None
        stats = teammate_stats[idx] if (teammate_stats and idx < len(teammate_stats)) else None
        is_locked = bool(slot and slot.get('locked') and (slot.get('championId') or slot.get('counters')))
        counters = (slot.get('counters') or [])[:3] if is_locked else []

        if not is_locked and stats is None:
            # Keep unified wing surface continuous with a restrained low-noise pending hint
            hx.draw_mixed_text(
                draw, width / 2.0, (top_y + bot_y) / 2.0, '待选', empty_sz,
                (136, 144, 152, 74), bold=False, align='center',
            )
            continue

        if slot_h < 28:
            continue

        is_self = bool(slot and slot.get('isSelf'))
        is_manual = bool(is_locked and slot and slot.get('isManualLane'))

        if is_manual:
            accent_x = 1 if side == 'left' else width - 3
            _draw_slot_tint(
                image, top_y + 1, bot_y, width, (43, 196, 179),
                max_alpha=24, accent_bar_x=accent_x, accent_rgba=HEX_MANUAL_BORDER,
            )
            draw = ImageDraw.Draw(image)
        elif is_self:
            accent_x = 1 if side == 'left' else width - 3
            _draw_slot_tint(
                image, top_y + 1, bot_y, width, (212, 174, 96),
                max_alpha=34, accent_bar_x=accent_x, accent_rgba=HEX_SELF_BORDER,
            )
            draw = ImageDraw.Draw(image)

        # --- Top Row: Ally stats / Enemy 14m ledger on left + restrained flat lane button on right ---
        btn_rect: tuple[int, int, int, int] | None = None
        btn_h = max(16, round(18.0 * scale))
        row_top_y = top_y + max(2, round(2.0 * scale))
        header_cy = row_top_y + btn_h / 2.0
        header_bottom = row_top_y + btn_h

        if is_locked and slot is not None:
            btn_state = _lane_button_state(slot, side)
            is_open = active_slot == idx
            is_hover = hover_slot == idx
            base_lbl = str(slot.get('laneLabel') or LANE_LABELS_ZH.get(slot.get('lane') or '', '') or '路')
            btn_label = f'{base_lbl}?' if btn_state == 'flex' else base_lbl

            if btn_state == 'manual':
                bf_top = (14, 46, 54) if (is_open or is_hover) else (9, 32, 38)
                bf_bot = (8, 28, 34) if (is_open or is_hover) else (5, 20, 25)
                b_col = HEX_MANUAL_BORDER
                btn_text = HEX_MANUAL_TEXT
            elif btn_state == 'flex':
                bf_top = (42, 33, 20) if (is_open or is_hover) else (28, 22, 15)
                bf_bot = (24, 18, 11) if (is_open or is_hover) else (16, 13, 9)
                b_col = HEX_FLEX_BORDER
                btn_text = HEX_FLEX_TEXT
            else:
                bf_top = (20, 36, 50) if (is_open or is_hover) else (11, 22, 34)
                bf_bot = (11, 22, 33) if (is_open or is_hover) else (6, 14, 24)
                b_col = HEX_BADGE_HOVER_BORDER if (is_open or is_hover) else HEX_BADGE_BORDER
                btn_text = HEX_IVORY if (is_open or is_hover) else HEX_BADGE_TEXT

            dot_r = max(2.0, 2.2 * scale) if btn_state == 'manual' else 0.0
            dot_span = (dot_r * 2.0 + max(3.0, 3.5 * scale)) if dot_r else 0.0
            label_w = hx.measure_mixed(btn_label, badge_sz, bold=True, numeric_ascii=True)
            chev_hw = max(2.4, 2.8 * scale)
            chev_hh = max(1.8, 2.1 * scale)
            inner_pad = max(5, round(6.5 * scale))
            gap_tc = max(3, round(4.0 * scale))

            bw = max(round(36 * scale), round(inner_pad * 2 + dot_span + label_w + gap_tc + chev_hw * 2))
            bx1 = width - pad_x
            bx0 = max(pad_x, bx1 - bw)
            by0 = row_top_y
            by1 = min(bot_y - 2, by0 + btn_h)
            btn_rect = (int(bx0), int(by0), int(bx1), int(by1))
            hotspots[f'lane-btn:{action_side}:{idx}'] = btn_rect

            btn_img = hx.render_arch_button(
                int(bx1 - bx0),
                int(by1 - by0),
                fill_top=bf_top,
                fill_bot=bf_bot,
                fill_alpha=246,
                border_color=b_col,
                top_gleam_alpha=52 if (is_open or is_hover) else 32,
            )
            image.alpha_composite(btn_img, (int(bx0), int(by0)))
            draw = ImageDraw.Draw(image)

            cursor_x = bx0 + inner_pad
            mid_y = (by0 + by1) / 2.0
            if dot_r:
                hx.draw_hex_diamond(draw, cursor_x + dot_r, mid_y, dot_r, HEX_MANUAL_BORDER)
                cursor_x += dot_span
            hx.draw_mixed_text(draw, cursor_x, mid_y, btn_label, badge_sz, btn_text, bold=True, numeric_ascii=True)
            chev_cx = bx1 - inner_pad - chev_hw
            _draw_chevron(draw, chev_cx, mid_y + (0.5 if not is_open else -0.3), chev_hw, chev_hh, btn_text, upward=is_open)
            header_bottom = max(header_bottom, by1)

        right_limit = (btn_rect[0] - max(8, round(9 * scale))) if btn_rect is not None else (width - pad_x)
        left_avail_w = max(12, right_limit - pad_x)

        # Left wing: concise ally ranked stats (non-anonymous only)
        if stats is not None:
            segs = _format_ally_header_segments(stats, compact=compact)
            compact_head = format_loading_tier_compact(stats) if (isinstance(stats, dict) and stats.get('status') == 'ok') else None
            _draw_fitted_segments(
                draw, pad_x, header_cy, segs, left_avail_w, stats_sz,
                min_size=max(9, round(10.0 * scale)),
                compact_head_text=compact_head,
            )

        # Right wing (or any slot with 14m personal ledger record): clean top-row left micro-badge
        personal_matchup = slot.get('personalMatchup') if (is_locked and isinstance(slot, dict)) else None
        has_personal_tag = isinstance(personal_matchup, dict) and bool(personal_matchup.get('tag'))
        if has_personal_tag and stats is None:
            tone = str(personal_matchup.get('tone') or 'even')
            tag_fill, tag_border, tag_text_col = HEX_LEDGER_TAG_STYLES.get(tone, HEX_LEDGER_TAG_STYLES['even'])
            tag_txt = _format_ledger_top_text(str(personal_matchup['tag']))
            inner_l = max(5, round(6 * scale))
            inner_r = max(5, round(6 * scale))
            avail_txt_w = max(16, left_avail_w - inner_l - inner_r)
            fitted_tag = hx.fit_mixed_text(tag_txt, avail_txt_w, ledger_sz, bold=True, numeric_ascii=True)
            tag_tw = hx.measure_mixed(fitted_tag, ledger_sz, bold=True, numeric_ascii=True)
            pill_w = min(left_avail_w, int(round(inner_l + tag_tw + inner_r)))
            pill_h = max(16, btn_h - 1)
            tx0 = pad_x
            ty0 = round(header_cy - pill_h / 2.0)
            tx1 = tx0 + pill_w
            ty1 = ty0 + pill_h
            # Subtle tinted architectural tag + 2px semantic left accent bar
            draw.rectangle((tx0, ty0, tx1 - 1, ty1 - 1), fill=tag_fill)
            draw.rectangle((tx0, ty0, tx0 + 1, ty1 - 1), fill=tag_border)
            hx.draw_mixed_text(
                draw,
                tx0 + inner_l,
                header_cy,
                fitted_tag,
                ledger_sz,
                tag_text_col,
                bold=True,
                numeric_ascii=True,
                stroke_width=1,
                stroke_fill=hx.TEXT_SHADOW,
            )

        # --- Counter Portraits Row (3 large 4x AA circles + bold 14px Beaufort deltas) ---
        if counters:
            # Hard breathing clearance below lane button so button NEVER touches the 3rd portrait ring
            ring_w = max(1, round(1.8 * scale))
            air_gap = max(3, round(3.0 * scale))
            content_top = header_bottom + air_gap
            content_bot = bot_y - max(1, round(1.5 * scale))
            avail_h = max(20, content_bot - content_top)

            delta_h = max(10, round((11.0 if compact else 11.8) * scale))
            gap_ad = max(1, round(1.2 * scale))

            # Fit largest possible smooth portrait inside the slot band (40-44px @ 720p, 48px+ @ 900p)
            max_avatar_from_h = max(18, int(avail_h - ring_w * 2 - gap_ad - delta_h))
            col_w = (width - 2 * pad_x) / 3.0
            max_avatar_from_w = max(18, int(col_w - max(8, round(10 * scale))))
            cap_avatar = round((46 if not compact else 40) * scale)
            avatar_sz = max(18, min(max_avatar_from_h, max_avatar_from_w, cap_avatar))

            block_h = ring_w * 2 + avatar_sz + gap_ad + delta_h
            start_y = content_top + ring_w + max(0, (avail_h - block_h) // 2)
            # Strict non-collision floor below button bottom
            if btn_rect is not None:
                min_ay = btn_rect[3] + air_gap + ring_w
                if start_y < min_ay:
                    start_y = min_ay

            for c_idx, item in enumerate(counters[:3]):
                cx = pad_x + (c_idx + 0.5) * col_w
                ax = round(cx - avatar_sz / 2.0)
                ay = round(start_y)
                consensus = bool(item.get('consensus'))
                preset = 'consensus' if consensus else 'fallback'
                r_w = ring_w if consensus else max(1, round(1.3 * scale))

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
                delta_cy = min(bot_y - delta_h * 0.45, ay + avatar_sz + ring_w + gap_ad + delta_h * 0.42)
                hx.draw_mixed_text(
                    draw,
                    cx,
                    delta_cy,
                    delta_txt,
                    delta_sz,
                    _delta_color(item.get('delta')),
                    bold=True,
                    numeric_ascii=True,
                    align='center',
                    stroke_width=1,
                    stroke_fill=hx.TEXT_SHADOW,
                )

    if return_hotspots:
        return image, hotspots
    return image


# ---------------------------------------------------------------------------
# Architectural Lane Dropdown Popup (Geometry + Rendering + Hit-Testing)
# ---------------------------------------------------------------------------

def dropdown_dimensions(scale: float) -> tuple[int, int]:
    """Return physical pixel `(width, height)` for the 6-item architectural lane dropdown."""
    s = max(0.45, min(float(scale), 2.5))
    menu_w = max(96, round(DROPDOWN_WIDTH * s))
    row_h = max(20, round(DROPDOWN_ROW_HEIGHT * s))
    pad_y = max(4, round(DROPDOWN_PAD_Y * s))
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
    """Render the 6-item crisp 90-degree architectural lane selector dropdown popup."""
    s = max(0.45, min(float(scale), 2.5))
    menu_w, menu_h = dropdown_dimensions(s)
    row_h = max(20, round(DROPDOWN_ROW_HEIGHT * s))
    pad_x = max(5, round(DROPDOWN_PAD_X * s))
    pad_y = max(4, round(DROPDOWN_PAD_Y * s))
    div_gap = max(6, round(DROPDOWN_DIVIDER_GAP * s))

    is_manual = bool(slot.get('isManualLane'))
    active_lane = slot.get('lane')
    auto_lbl = str(slot.get('autoLaneLabel') or slot.get('laneLabel') or '')
    avail_raw = slot.get('availableLanes')
    available_set: set[str] | None = set(avail_raw) if isinstance(avail_raw, (list, tuple, set, frozenset)) else None

    image = hx.render_arch_panel(
        menu_w,
        menu_h,
        fill_top=(10, 21, 36),
        fill_bot=(5, 11, 20),
        fill_alpha=250,
        border_top=(198, 168, 108),
        border_mid=HEX_DD_BORDER[:3],
        border_bot=(74, 56, 26),
        border_alpha=252,
        border_width=1,
        inner_groove=True,
        top_highlight=True,
        bottom_highlight=False,
    ).copy()
    draw = ImageDraw.Draw(image)

    item_sz = max(10, round(12.8 * s))
    sub_sz = max(9, round(10.8 * s))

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
    accent_w = max(2, round(2.2 * s))
    text_left = pad_x + max(8, round(10.0 * s))
    right_margin = pad_x + max(6, round(7 * s))

    for idx, item in enumerate(items):
        if idx == 1:
            div_y = cur_y + div_gap // 2
            hx.draw_arch_hline(
                image,
                pad_x + 2,
                menu_w - pad_x - 3,
                div_y,
                color=hx.ARCH_HAIRLINE,
                alpha=100,
                thickness=1,
                feather=4,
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
            draw.rectangle((rx0, ry0 + 1, rx1 - 1, ry1 - 2), fill=HEX_DD_HOVER_BG, outline=HEX_DD_HOVER_BORDER)
        elif is_active:
            fill_active = HEX_DD_ACTIVE_MANUAL_BG if item['isManualActive'] else HEX_DD_ACTIVE_AUTO_BG
            draw.rectangle((rx0, ry0 + 1, rx1 - 1, ry1 - 2), fill=fill_active)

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
            sub_x = text_left + lw + max(3, round(4.5 * s))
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
            check_sz = max(7.5, 9.0 * s)
            check_x = menu_w - right_margin - check_sz
            check_col = HEX_DD_ACTIVE_MANUAL_ACCENT if item['isManualActive'] else HEX_DD_ACTIVE_AUTO_ACCENT
            _draw_checkmark(draw, check_x, mid_y, check_sz, check_col, width=max(1, round(1.8 * s)))

        action_name = f'lane-select:{key}' if enabled else f'lane-disabled:{key}'
        hotspots[action_name] = rect
        row_meta.append({'key': key, 'enabled': enabled, 'rect': rect})
        cur_y = ry1

    return image, hotspots, row_meta
