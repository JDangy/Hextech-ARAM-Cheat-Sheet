"""Native Hextech outer side-strip renderer and geometry for Ranked BP Top 3 Counters.

Visual contract:
  - Flush outside LeagueClientUx left & right edges, vertically aligned to the 5 pick slots.
  - Deep blue Hextech surface (#09141b), dark gold hairline border, circular portraits,
    compact net winrate delta (+3.4%), minimal flex-pick lane corner badge.
  - Dual-source consensus items wear a bright Hextech gold circular rim; single-source
    fallback items wear a softer muted secondary rim.
  - Strictly click-through (used with decorative layered Panel) and gracefully clamped
    inside monitor bounds when the client sits near screen edges.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

import panel_design as data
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

# Hextech color tokens
HEX_CARD_BG = (9, 20, 27, 238)
HEX_CARD_BG_SELF = (16, 26, 30, 244)
HEX_OUTER_BORDER = (120, 90, 40, 235)
HEX_SELF_BORDER = (200, 170, 110, 255)
HEX_CONSENSUS_RING = (216, 180, 104, 255)   # Bright Hextech dark-gold rim for dual-source consensus
HEX_FALLBACK_RING = (95, 112, 123, 225)     # Softer secondary rim for single-source fallback
HEX_AVATAR_BG = (6, 14, 20, 255)
HEX_BADGE_BG = (11, 24, 33, 248)
HEX_BADGE_BORDER = (158, 126, 68, 255)
HEX_BADGE_TEXT = (224, 195, 132, 255)
HEX_DELTA_POS = (137, 228, 201, 255)
HEX_DELTA_STRONG = (98, 255, 130, 255)
HEX_DELTA_NEG = (245, 151, 143, 255)
HEX_DELTA_MUTED = (187, 181, 164, 255)
HEX_IVORY = (240, 230, 210, 255)
HEX_MUTED = (168, 164, 150, 255)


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


def render_bp_counter_strip(
    slots: list[dict[str, Any]],
    geometry: dict[str, Any],
    *,
    teammate_stats: list[dict[str, Any] | None] | None = None,
) -> Image.Image | None:
    """Render one vertical outer strip (left or right) aligned with the 5 pick slots.

    Returns an RGBA Pillow Image sized `(geometry['width'], geometry['height'])`, or None
    if no slot on this side has locked counters or teammate stats to display.
    """
    width = int(geometry['width'])
    height = int(geometry['height'])
    scale = float(geometry['scale'])
    compact = bool(geometry.get('compact'))
    bands = geometry['slotBands']

    # Check if there is anything to paint on this side.
    has_content = False
    for idx in range(SLOT_COUNT):
        slot = slots[idx] if idx < len(slots) else None
        stats = teammate_stats[idx] if (teammate_stats and idx < len(teammate_stats)) else None
        if slot and slot.get('locked') and slot.get('counters'):
            has_content = True
            break
        if stats is not None:
            has_content = True
            break
    if not has_content:
        return None

    image = Image.new('RGBA', (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    delta_font = _font(max(9, round((10 if compact else 11) * scale)), bold=True, numeric=True)
    badge_font = _font(max(9, round(9.5 * scale)), bold=True)
    mono_font = _font(max(9, round(10 * scale)), bold=True)
    stats_font = _font(max(9, round(10 * scale)), bold=True)

    pad_x = max(4, round((5 if compact else 7) * scale))
    pad_y = max(3, round(4 * scale))

    for idx in range(SLOT_COUNT):
        if idx >= len(bands):
            break
        top_y, bot_y = bands[idx]
        top_y = max(0, min(height - 2, top_y))
        bot_y = max(top_y + 1, min(height, bot_y))
        slot = slots[idx] if idx < len(slots) else None
        stats = teammate_stats[idx] if (teammate_stats and idx < len(teammate_stats)) else None
        counters = (slot.get('counters') or [])[:3] if (slot and slot.get('locked')) else []

        if not counters and stats is None:
            continue

        card_top = top_y + max(2, round(3 * scale))
        card_bot = bot_y - max(2, round(3 * scale))
        if card_bot - card_top < 24:
            continue

        is_self = bool(slot and slot.get('isSelf'))
        bg = HEX_CARD_BG_SELF if is_self else HEX_CARD_BG
        border = HEX_SELF_BORDER if is_self else HEX_OUTER_BORDER
        radius = max(3, round(5 * scale))
        draw.rounded_rectangle(
            (0, card_top, width - 1, card_bot - 1),
            radius=radius,
            fill=bg,
            outline=border,
            width=max(1, round(scale)),
        )

        # Optional Flex 440 teammate ranked stats header strip (non-anonymous only).
        content_top = card_top + pad_y
        if stats is not None:
            headline, subline = format_compact_summary(stats)
            text_line = headline
            if subline and not compact:
                # Keep one crisp compact line: tier + recent WR or streak
                streak = stats.get('streakTag') or ''
                kda = stats.get('kda')
                extra = f' · {streak}' if streak else (f' · KDA {kda:.1f}' if kda is not None else '')
                text_line = headline + extra
            avail_w = width - 2 * pad_x - (round(20 * scale) if (slot and slot.get('showLaneBadge')) else 0)
            while len(text_line) > 2 and draw.textlength(text_line, font=stats_font) > avail_w:
                text_line = text_line[:-2] + '…'
            draw.text((pad_x, content_top), text_line, font=stats_font, fill=tier_color(stats))
            content_top += max(12, round(15 * scale))

        # Minimal flex-pick lane corner badge (上/野/中/下/辅).
        if slot and slot.get('showLaneBadge') and slot.get('laneLabel'):
            lbl = str(slot['laneLabel'])
            bw = max(14, round(draw.textlength(lbl, font=badge_font) + 6 * scale))
            bh = max(13, round(14 * scale))
            bx1 = width - max(3, round(4 * scale))
            bx0 = bx1 - bw
            by0 = card_top + max(2, round(3 * scale))
            draw.rounded_rectangle(
                (bx0, by0, bx1, by0 + bh),
                radius=max(2, round(3 * scale)),
                fill=HEX_BADGE_BG,
                outline=HEX_BADGE_BORDER,
                width=1,
            )
            lw = draw.textlength(lbl, font=badge_font)
            draw.text((bx0 + (bw - lw) / 2, by0 + max(0, (bh - round(11 * scale)) // 2)),
                      lbl, font=badge_font, fill=HEX_BADGE_TEXT)

        if not counters:
            continue

        # Draw 3 circular portraits + compact net counter delta (+3.4%) evenly spaced.
        avail_h = card_bot - content_top - pad_y
        delta_h = max(11, round(13 * scale))
        max_avatar_from_h = max(18, avail_h - delta_h - max(2, round(3 * scale)))
        col_w = (width - 2 * pad_x) / 3.0
        max_avatar_from_w = max(18, int(col_w - max(4, round(6 * scale))))
        avatar_sz = min(max_avatar_from_h, max_avatar_from_w, round((42 if not compact else 34) * scale))
        avatar_sz = max(16, avatar_sz)

        # Center vertically inside the counter region.
        block_h = avatar_sz + max(2, round(3 * scale)) + delta_h
        start_y = content_top + max(0, (avail_h - block_h) // 2)

        for c_idx, item in enumerate(counters[:3]):
            cx = pad_x + (c_idx + 0.5) * col_w
            ax = round(cx - avatar_sz / 2)
            ay = round(start_y)
            consensus = bool(item.get('consensus'))
            ring_color = HEX_CONSENSUS_RING if consensus else HEX_FALLBACK_RING
            ring_width = max(2, round(1.8 * scale)) if consensus else max(1, round(1.0 * scale))

            # Subtle dark disc + consensus/fallback circular ring.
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

            # Re-stroke crisp ring on top of portrait edge so circular crop looks razor sharp.
            draw.ellipse(
                (ax - ring_width, ay - ring_width, ax + avatar_sz + ring_width - 1, ay + avatar_sz + ring_width - 1),
                outline=ring_color,
                width=ring_width,
            )

            delta_txt = format_delta_pct(item.get('delta'))
            dw = draw.textlength(delta_txt, font=delta_font)
            dy = ay + avatar_sz + max(2, round(2.5 * scale))
            draw.text(
                (cx - dw / 2, dy),
                delta_txt,
                font=delta_font,
                fill=_delta_color(item.get('delta')),
                stroke_width=1,
                stroke_fill=(4, 10, 14, 220),
            )

    return image
