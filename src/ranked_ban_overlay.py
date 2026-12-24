"""Minimalist top-outside personal nemesis Ban recommendation capsule for Ranked BP.

Visual & UX contract:
  - Reuses the exact top-outside centered slot of LeagueClientUx (`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`).
  - Mutually exclusive with `ranked_comp_overlay`: ONLY appears during ban phase when
    top-edge comp health pills are NOT active, immediately yielding the top edge once
    comp health pills trigger (never stacking two rows).
  - Completely hidden (`None`) when the local ledger has zero qualifying nemeses (`< 3` games)
    in the player's current lane.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from ranked_bp_overlay import _champion_monogram, _circle_portrait
from ranked_comp_overlay import compute_comp_bar_geometry, monitor_work_area
from ranked_counter_data import LANE_LABELS_ZH, normalize_lane

# Logical dimensions at scale=1.0 (client height = 720px).
BAN_BAR_HEIGHT = 44
AVATAR_SIZE = 24

HEX_BAN_BG = (11, 20, 28, 244)
HEX_BAN_BORDER = (196, 118, 86, 246)
HEX_BAN_INNER_BEVEL = (112, 66, 48, 125)
HEX_BAN_DIVIDER = (158, 98, 68, 155)
HEX_BAN_ACCENT = (238, 114, 102, 255)
HEX_BAN_TITLE = (244, 214, 174, 255)
HEX_BAN_GOLD_NEG = (248, 152, 142, 255)
HEX_BAN_RING = (218, 112, 98, 248)
HEX_WELL_BG = (6, 14, 20, 255)
HEX_IVORY = (240, 230, 210, 255)


@lru_cache(maxsize=32)
def _font(size: int, bold: bool = True, numeric: bool = False) -> ImageFont.FreeTypeFont:
    name = ('consolab.ttf' if bold else 'consola.ttf') if numeric else ('msyhbd.ttc' if bold else 'msyh.ttc')
    try:
        return ImageFont.truetype(str(Path('C:/Windows/Fonts') / name), max(8, int(size)))
    except OSError:
        return ImageFont.load_default()


def is_ban_phase(bp_state: dict[str, Any] | None) -> bool:
    """True while Ranked BP still has pending ban actions (or pre-ban planning)."""
    if not isinstance(bp_state, dict) or not bp_state.get('isRanked'):
        return False
    pending = bp_state.get('hasPendingBans')
    if isinstance(pending, bool):
        return pending
    timer_phase = str(bp_state.get('timerPhase') or '').upper()
    if timer_phase == 'PLANNING':
        return True
    if timer_phase in ('FINALIZATION', 'GAME_STARTING'):
        return False
    # Fallback when synthetic bp_state omits hasPendingBans: ban phase until picks lock or 10 bans finish.
    bans = bp_state.get('bans') or ()
    picked = bp_state.get('pickedIds') or ()
    return len(bans) < 10 and not picked


def should_show_personal_bans(
    bp_state: dict[str, Any] | None,
    comp_analysis: dict[str, Any] | None,
    *,
    ledger_enabled: bool = True,
    comp_enabled: bool = True,
) -> bool:
    """Strict top-edge mutual exclusion: personal bans show ONLY in ban phase AND when comp pills are inactive."""
    if not ledger_enabled or not is_ban_phase(bp_state):
        return False
    if comp_enabled and isinstance(comp_analysis, dict) and comp_analysis.get('active'):
        return False
    return True


def _draw_ban_slash_icon(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    radius: float,
    color: tuple[int, int, int, int],
) -> None:
    w = max(1, round(radius * 0.28))
    draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline=color, width=w)
    d = radius * 0.68
    draw.line((cx - d, cy - d, cx + d, cy + d), fill=color, width=w)


def compute_ban_bar_geometry(
    monitor: dict[str, int],
    client_rect: tuple[int, int, int, int],
    bar_size: tuple[int, int],
    *,
    work_area: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Reuse the exact top-outside centered geometry & clamping as `ranked_comp_overlay`."""
    return compute_comp_bar_geometry(monitor, client_rect, bar_size, work_area=work_area)


def render_personal_ban_bar(
    bans: list[dict[str, Any]] | None,
    lane: str | None,
    *,
    scale: float = 1.0,
) -> Image.Image | None:
    """Render minimalist Hextech top-edge capsule: `个人天敌Ban(上)` + 2~3 portraits + `-620g`.

    Returns `None` when `bans` is empty so nothing is drawn.
    """
    items = [b for b in (bans or ()) if isinstance(b, dict) and b.get('championId')][:3]
    if not items:
        return None

    s = max(0.45, min(float(scale), 2.5))
    bar_h = max(28, round(BAN_BAR_HEIGHT * s))
    pad_x = max(7, round(10 * s))
    icon_r = max(4.0, 5.2 * s)
    icon_gap = max(4, round(5 * s))
    div_pad = max(6, round(8 * s))
    div_w = max(1, round(1 * s))

    norm_lane = normalize_lane(lane) if lane else None
    lane_zh = LANE_LABELS_ZH.get(norm_lane or '', '')
    title = f'个人天敌Ban({lane_zh})' if lane_zh else '个人天敌Ban'

    title_font = _font(max(9, round(11 * s)), bold=True)
    gold_font = _font(max(8, round(9.2 * s)), bold=True, numeric=True)
    mono_font = _font(max(8, round(9 * s)), bold=True)

    probe = ImageDraw.Draw(Image.new('RGBA', (1, 1)))
    title_w = probe.textlength(title, font=title_font)

    gold_h = max(9, round(10.5 * s))
    gap_ag = max(1, round(1.5 * s))
    avatar_sz = max(16, min(round(AVATAR_SIZE * s), bar_h - gold_h - gap_ag - max(5, round(6 * s))))
    col_w = max(avatar_sz + max(10, round(12 * s)), round(42 * s))
    col_gap = max(4, round(6 * s))

    cursor = pad_x + icon_r * 2 + icon_gap + title_w + div_pad
    div_x = int(round(cursor))
    cursor = div_x + div_w + div_pad
    items_start_x = int(round(cursor))
    total_w = int(round(items_start_x + len(items) * col_w + max(0, len(items) - 1) * col_gap + pad_x))

    image = Image.new('RGBA', (total_w, bar_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    radius = max(6, min(bar_h // 2, round(10 * s)))
    border_w = max(1, round(1.2 * s))

    draw.rounded_rectangle(
        (0, 0, total_w - 1, bar_h - 1),
        radius=radius,
        fill=HEX_BAN_BG,
        outline=HEX_BAN_BORDER,
        width=border_w,
    )
    if total_w > 6 and bar_h > 6:
        draw.rounded_rectangle(
            (2, 2, total_w - 3, bar_h - 3),
            radius=max(4, radius - 2),
            outline=HEX_BAN_INNER_BEVEL,
            width=1,
        )

    cy = bar_h / 2.0
    _draw_ban_slash_icon(draw, pad_x + icon_r, cy, icon_r, HEX_BAN_ACCENT)
    tx = pad_x + icon_r * 2 + icon_gap
    tbbox = draw.textbbox((0, 0), title, font=title_font)
    th = tbbox[3] - tbbox[1]
    draw.text((tx, (bar_h - th) / 2.0 - tbbox[1]), title, font=title_font, fill=HEX_BAN_TITLE)

    div_half = max(6, round(11 * s))
    draw.line((div_x, round(cy - div_half), div_x, round(cy + div_half)), fill=HEX_BAN_DIVIDER, width=div_w)

    block_h = avatar_sz + gap_ag + gold_h
    top_y = max(2, round((bar_h - block_h) / 2.0))
    ring_w = max(1, round(1.3 * s))

    for i, item in enumerate(items):
        cx = items_start_x + i * (col_w + col_gap) + col_w / 2.0
        ax = round(cx - avatar_sz / 2.0)
        ay = top_y
        draw.ellipse(
            (ax - ring_w, ay - ring_w, ax + avatar_sz + ring_w - 1, ay + avatar_sz + ring_w - 1),
            fill=HEX_WELL_BG,
            outline=HEX_BAN_RING,
            width=ring_w,
        )
        cid = int(item['championId'])
        portrait = _circle_portrait(cid, avatar_sz)
        if portrait is not None:
            image.alpha_composite(portrait, (ax, ay))
        else:
            mono = _champion_monogram(cid)
            mw = draw.textlength(mono, font=mono_font)
            draw.text((ax + (avatar_sz - mw) / 2.0, ay + (avatar_sz - round(10 * s)) / 2.0),
                      mono, font=mono_font, fill=HEX_IVORY)
        draw.ellipse(
            (ax - ring_w, ay - ring_w, ax + avatar_sz + ring_w - 1, ay + avatar_sz + ring_w - 1),
            outline=HEX_BAN_RING,
            width=ring_w,
        )

        gold_label = str(item.get('goldLabel') or f"{int(round(item.get('avgGoldDiff14') or 0)):+d}g")
        gw = draw.textlength(gold_label, font=gold_font)
        gy = ay + avatar_sz + gap_ag
        draw.text(
            (cx - gw / 2.0, gy),
            gold_label,
            font=gold_font,
            fill=HEX_BAN_GOLD_NEG,
            stroke_width=1,
            stroke_fill=(5, 10, 14, 220),
        )

    return image


__all__ = [
    'compute_ban_bar_geometry',
    'is_ban_phase',
    'monitor_work_area',
    'render_personal_ban_bar',
    'should_show_personal_bans',
]
