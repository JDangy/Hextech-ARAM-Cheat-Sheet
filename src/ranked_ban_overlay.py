"""Unified flat architectural top-outside personal nemesis Ban bar for Ranked BP.

Visual & UX contract (v5 · aligned with docs/images/champ-select.jpg):
  - Reuses the exact top-outside centered slot of LeagueClientUx (`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`).
  - Flat 90-degree dark-gold architectural hairline strip with horizontal portrait + Beaufort
    gold-diff readouts (34px portraits + 13.5-14px bold numerals) and clean 1px vertical dividers.
  - Mutually exclusive with `ranked_comp_overlay`: ONLY appears during ban phase when
    top-edge comp health bar is NOT active, immediately yielding the top edge once
    comp health bar triggers (never stacking two rows).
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
AVATAR_SIZE = 32

HEX_BAN_BG_TOP = (15, 19, 30)
HEX_BAN_BG_BOT = (6, 10, 18)
HEX_BAN_BORDER_TOP = (206, 152, 134)
HEX_BAN_BORDER_MID = (164, 96, 86)
HEX_BAN_BORDER_BOT = (72, 36, 32)
HEX_BAN_ACCENT = (217, 104, 104, 255)
HEX_BAN_TITLE = (238, 214, 174, 255)
HEX_BAN_GOLD_NEG = (236, 142, 136, 255)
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
    """Strict top-edge mutual exclusion: personal bans show ONLY in ban phase AND when comp bar is inactive."""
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
    """Render flat 90-degree architectural top-edge bar: `个人天敌Ban(上)` | 2-3 large portraits + `-620g`.

    Returns `None` when `bans` is empty so nothing is drawn.
    """
    items = [b for b in (bans or ()) if isinstance(b, dict) and b.get('championId')][:3]
    if not items:
        return None

    s = max(0.45, min(float(scale), 2.5))
    bar_h = max(34, round(BAN_BAR_HEIGHT * s))
    pad_x = max(12, round(15 * s))
    icon_r = max(4.5, 5.8 * s)
    icon_gap = max(6, round(7.5 * s))
    div_pad = max(10, round(13 * s))

    norm_lane = normalize_lane(lane) if lane else None
    lane_zh = LANE_LABELS_ZH.get(norm_lane or '', '')
    title = f'个人天敌Ban({lane_zh})' if lane_zh else '个人天敌Ban'

    title_sz = max(11, round(13.5 * s))
    gold_sz = max(11, round(13.8 * s))
    mono_font = hx.hex_font(max(9, round(10.5 * s)), bold=True)

    title_w = hx.measure_mixed(title, title_sz, bold=True, numeric_ascii=True)
    ring_w = max(1, round(1.6 * s))
    avatar_sz = max(20, min(round(AVATAR_SIZE * s), bar_h - ring_w * 2 - max(8, round(10 * s))))
    gap_ag = max(6, round(7.5 * s))
    item_gap = max(12, round(16 * s))

    gold_labels = [
        str(item.get('goldLabel') or f"{int(round(item.get('avgGoldDiff14') or 0)):+d}g")
        for item in items
    ]
    gold_widths = [
        max(round(38 * s), round(hx.measure_mixed(lbl, gold_sz, bold=True, numeric_ascii=True)))
        for lbl in gold_labels
    ]

    cursor = pad_x + icon_r * 2 + icon_gap + title_w + div_pad
    div_x = int(round(cursor))
    cursor = div_x + 1 + div_pad

    item_layouts: list[tuple[int, int]] = []  # (avatar_x, text_x)
    for i, gw in enumerate(gold_widths):
        av_x = int(round(cursor))
        txt_x = av_x + avatar_sz + gap_ag
        item_layouts.append((av_x, txt_x))
        cursor = txt_x + gw + (item_gap if i < len(items) - 1 else 0)

    total_w = int(round(cursor + pad_x))

    image = hx.render_arch_panel(
        total_w,
        bar_h,
        fill_top=HEX_BAN_BG_TOP,
        fill_bot=HEX_BAN_BG_BOT,
        fill_alpha=246,
        border_top=HEX_BAN_BORDER_TOP,
        border_mid=HEX_BAN_BORDER_MID,
        border_bot=HEX_BAN_BORDER_BOT,
        border_alpha=242,
        border_width=1,
        inner_groove=True,
        top_highlight=True,
        bottom_highlight=False,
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

    div_top = max(6, round(bar_h * 0.20))
    div_bot = min(bar_h - 7, round(bar_h * 0.80))
    hx.draw_arch_vline(image, div_x, div_top, div_bot, color=(188, 120, 102), alpha=110, thickness=1, feather=3)

    ay = round(cy - avatar_sz / 2.0)
    for item, gold_label, (av_x, txt_x) in zip(items, gold_labels, item_layouts):
        cid = int(item['championId'])
        portrait = _circle_portrait(cid, avatar_sz)
        hx.composite_metallic_circle(
            image,
            av_x,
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
        hx.draw_mixed_text(
            draw,
            txt_x,
            cy,
            gold_label,
            gold_sz,
            HEX_BAN_GOLD_NEG,
            bold=True,
            numeric_ascii=True,
            stroke_width=1,
            stroke_fill=hx.TEXT_SHADOW,
        )

    return image


__all__ = [
    'BAN_BAR_HEIGHT',
    'compute_ban_bar_geometry',
    'is_ban_phase',
    'monitor_work_area',
    'render_personal_ban_bar',
    'should_show_personal_bans',
]
