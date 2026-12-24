"""Minimalist top-outside personal nemesis Ban recommendation plaque for Ranked BP.

Visual & UX contract:
  - Reuses the exact top-outside centered slot of LeagueClientUx (`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`).
  - Sharp 45-degree chamfered Hextech obsidian & muted crimson-bronze metallic plaque,
    4x supersampled metallic portrait rings, tapered micro-diamond divider, and Beaufort numerals.
  - Mutually exclusive with `ranked_comp_overlay`: ONLY appears during ban phase when
    top-edge comp health plaques are NOT active, immediately yielding the top edge once
    comp health plaques trigger (never stacking two rows).
  - Completely hidden (`None`) when the local ledger has zero qualifying nemeses (`< 3` games)
    in the player's current lane.
"""
from __future__ import annotations

from typing import Any

from PIL import Image, ImageDraw

from ranked_bp_overlay import _champion_monogram, _circle_portrait
from ranked_comp_overlay import compute_comp_bar_geometry, monitor_work_area
from ranked_counter_data import LANE_LABELS_ZH, normalize_lane
import ranked_ui_style as hx

# Logical dimensions at scale=1.0 (client height = 720px).
BAN_BAR_HEIGHT = 48
AVATAR_SIZE = 24

HEX_BAN_BG_TOP = (14, 19, 30)
HEX_BAN_BG_BOT = (6, 10, 18)
HEX_BAN_BORDER_TOP = (232, 184, 168)
HEX_BAN_BORDER_MID = (188, 104, 92)
HEX_BAN_BORDER_BOT = (76, 36, 32)
HEX_BAN_ACCENT = (217, 104, 104, 255)
HEX_BAN_TITLE = (238, 214, 174, 255)
HEX_BAN_GOLD_NEG = (228, 140, 134, 255)
HEX_IVORY = hx.TEXT_IVORY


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
    d = radius * 0.66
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
    """Render minimalist 45-degree chamfered Hextech top-edge plaque: `个人天敌Ban(上)` + 2~3 portraits + `-620g`.

    Returns `None` when `bans` is empty so nothing is drawn.
    """
    items = [b for b in (bans or ()) if isinstance(b, dict) and b.get('championId')][:3]
    if not items:
        return None

    s = max(0.45, min(float(scale), 2.5))
    bar_h = max(34, round(BAN_BAR_HEIGHT * s))
    pad_x = max(9, round(12 * s))
    icon_r = max(4.0, 5.0 * s)
    icon_gap = max(5, round(6 * s))
    div_pad = max(7, round(9 * s))
    div_w = max(1, round(1 * s))

    norm_lane = normalize_lane(lane) if lane else None
    lane_zh = LANE_LABELS_ZH.get(norm_lane or '', '')
    title = f'个人天敌Ban({lane_zh})' if lane_zh else '个人天敌Ban'

    title_sz = max(9, round(11.0 * s))
    gold_sz = max(8, round(9.6 * s))
    mono_font = hx.hex_font(max(8, round(9 * s)), bold=True)

    title_w = hx.measure_mixed(title, title_sz, bold=True, numeric_ascii=True)

    gold_h = max(9, round(11.0 * s))
    gap_ag = max(2, round(2.2 * s))
    ring_w = max(1, round(1.5 * s))
    avatar_sz = max(16, min(round(AVATAR_SIZE * s), bar_h - gold_h - gap_ag - ring_w * 2 - max(4, round(5 * s))))
    col_w = max(avatar_sz + max(12, round(14 * s)), round(44 * s))
    col_gap = max(5, round(7 * s))

    cursor = pad_x + icon_r * 2 + icon_gap + title_w + div_pad
    div_x = int(round(cursor))
    cursor = div_x + div_w + div_pad
    items_start_x = int(round(cursor))
    total_w = int(round(items_start_x + len(items) * col_w + max(0, len(items) - 1) * col_gap + pad_x))

    cut = max(5, round(6.5 * s))
    image = hx.render_chamfer_plaque(
        total_w,
        bar_h,
        cut,
        fill_top=HEX_BAN_BG_TOP,
        fill_bot=HEX_BAN_BG_BOT,
        fill_alpha=246,
        border_top=HEX_BAN_BORDER_TOP,
        border_mid=HEX_BAN_BORDER_MID,
        border_bot=HEX_BAN_BORDER_BOT,
        border_alpha=248,
        border_width=max(1, round(1.15 * s)),
        inner_groove=True,
        top_sheen=True,
        diamond_top=False,
        diamond_bottom=False,
    ).copy()
    draw = ImageDraw.Draw(image)

    cy = bar_h / 2.0
    _draw_ban_slash_icon(draw, pad_x + icon_r, cy, icon_r, HEX_BAN_ACCENT)
    tx = pad_x + icon_r * 2 + icon_gap
    hx.draw_mixed_text(
        draw,
        tx,
        cy,
        title,
        title_sz,
        HEX_BAN_TITLE,
        bold=True,
        numeric_ascii=True,
        stroke_width=1,
        stroke_fill=hx.TEXT_SHADOW,
    )

    div_half = max(7, round(12.5 * s))
    hx.draw_tapered_divider(
        image,
        div_x,
        round(cy - div_half),
        div_x,
        round(cy + div_half),
        color=(188, 120, 102),
        max_alpha=185,
        thickness=div_w,
        diamond=True,
        diamond_radius=max(1.8, 2.0 * s),
        diamond_color=(226, 152, 136, 235),
    )

    block_h = avatar_sz + gap_ag + gold_h
    top_y = max(ring_w + 2, round((bar_h - block_h) / 2.0))

    for i, item in enumerate(items):
        cx = items_start_x + i * (col_w + col_gap) + col_w / 2.0
        ax = round(cx - avatar_sz / 2.0)
        ay = top_y
        cid = int(item['championId'])
        portrait = _circle_portrait(cid, avatar_sz)
        hx.composite_metallic_circle(
            image,
            ax,
            ay,
            avatar_sz,
            portrait,
            preset='ban',
            ring_width=ring_w,
            fallback_text=_champion_monogram(cid),
            fallback_font=mono_font,
            fallback_color=HEX_IVORY,
        )
        draw = ImageDraw.Draw(image)

        gold_label = str(item.get('goldLabel') or f"{int(round(item.get('avgGoldDiff14') or 0)):+d}g")
        gold_cy = ay + avatar_sz + gap_ag + gold_h * 0.45
        hx.draw_mixed_text(
            draw,
            cx,
            gold_cy,
            gold_label,
            gold_sz,
            HEX_BAN_GOLD_NEG,
            bold=True,
            numeric_ascii=True,
            align='center',
            stroke_width=1,
            stroke_fill=hx.TEXT_SHADOW,
        )

    return image


__all__ = [
    'compute_ban_bar_geometry',
    'is_ban_phase',
    'monitor_work_area',
    'render_personal_ban_bar',
    'should_show_personal_bans',
]
