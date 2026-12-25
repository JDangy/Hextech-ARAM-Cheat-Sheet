"""Native Hextech renderers for read-only ranked player statistics.

Covers:
  1. Compact text formatting for ChampSelect teammate strips.
  2. Loading screen frameless ranked stats overlay rows (aligned to the 2x5 native cards).
  3. In-game Tab scoreboard frameless alpha-feathered obsidian banner (matching `tab_banner.py`
     and `docs/images/scoreboard.jpg`, with a tapered metallic gold bottom rule & central diamond).

Pure Pillow + NumPy rendering — no network calls, no window/input hooks.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageOps

import panel_design as data
from ranked_stats import resolve_display_winrate
import ranked_ui_style as hx

# Restrained low-saturation Hextech palette
HEX_BG = (7, 15, 28, 240)
HEX_CARD = (10, 22, 36, 242)
HEX_SELF_BG = (22, 26, 24, 240)
HEX_BORDER_GOLD = (200, 170, 110, 255)
HEX_BORDER_DARK = (116, 94, 52, 240)
HEX_RULE = (86, 74, 48, 220)
HEX_IVORY = hx.TEXT_IVORY
HEX_MUTED = hx.TEXT_MUTED
HEX_POS = hx.SEM_POS
HEX_NEG = hx.SEM_NEG
HEX_BLUE = hx.TEAM_BLUE
HEX_RED = hx.TEAM_RED

# Harmonized low-saturation tier palette (readable on dark obsidian without neon glare)
TIER_COLORS = {
    'IRON': (176, 170, 162, 255),
    'BRONZE': (206, 158, 122, 255),
    'SILVER': (198, 208, 218, 255),
    'GOLD': (226, 196, 128, 255),
    'PLATINUM': (138, 206, 196, 255),
    'EMERALD': (122, 210, 174, 255),
    'DIAMOND': (146, 188, 232, 255),
    'MASTER': (198, 164, 232, 255),
    'GRANDMASTER': (228, 146, 142, 255),
    'CHALLENGER': (240, 214, 138, 255),
    'NONE': (240, 230, 210, 255),
}

_TIER_ZH = {
    'IRON': '黑铁',
    'BRONZE': '青铜',
    'SILVER': '白银',
    'GOLD': '黄金',
    'PLATINUM': '铂金',
    'EMERALD': '翡翠',
    'DIAMOND': '钻石',
    'MASTER': '大师',
    'GRANDMASTER': '宗师',
    'CHALLENGER': '王者',
    'NONE': '未定级',
    '': '未定级',
}
_TIER_SHORT_ZH = {
    'IRON': '铁',
    'BRONZE': '铜',
    'SILVER': '银',
    'GOLD': '黄',
    'PLATINUM': '铂',
    'EMERALD': '翡',
    'DIAMOND': '钻',
    'MASTER': '大师',
    'GRANDMASTER': '宗师',
    'CHALLENGER': '王者',
    'NONE': '未定级',
    '': '未定级',
}
_APEX_TIERS = frozenset(('MASTER', 'GRANDMASTER', 'CHALLENGER'))

# Native loading-screen readout palette (matches loading_card_readings.py frameless aesthetic)
_LOAD_STROKE = (4, 9, 14, 228)
_LOAD_HIDDEN_INK = (174, 168, 156, 240)
_LOAD_WR_NEUTRAL = (240, 230, 210, 255)
_LOAD_WR_HIGH = (132, 218, 184, 255)
_LOAD_WR_LOW = (226, 138, 132, 255)
_LOAD_DOT_INK = (156, 148, 130, 220)
_LOAD_KDA_INK = (220, 200, 156, 255)
_LOAD_STREAK_WIN = (118, 218, 188, 255)
_LOAD_STREAK_LOSS = (228, 136, 130, 255)
_LOAD_SELF_GOLD = (246, 218, 148, 255)

# Harmonized low-saturation premade group palette: (text_rgba, border_rgba, fill_rgba)
PREMADE_GROUP_STYLES: tuple[
    tuple[tuple[int, int, int, int], tuple[int, int, int, int], tuple[int, int, int, int]],
    ...,
] = (
    # Group 1: Warm Antique Gold #E6C472
    ((230, 196, 114, 255), (230, 196, 114, 196), (42, 33, 16, 174)),
    # Group 2: Hextech Cyan #58C7D4
    ((88, 199, 212, 255), (88, 199, 212, 196), (14, 38, 44, 174)),
    # Group 3+: Soft Wisteria #B99BE0
    ((185, 155, 224, 255), (185, 155, 224, 196), (32, 24, 44, 174)),
)
# Restrained obsidian-gold micro-badge palette
TILT_TAG_COLOR: tuple[int, int, int, int] = (232, 118, 114, 255)      # Restrained crimson (红温)
CORE_TAG_COLOR: tuple[int, int, int, int] = (242, 206, 122, 255)      # Hextech bright gold (核心)
AUTOFILL_TAG_COLOR: tuple[int, int, int, int] = (226, 168, 92, 255)   # Warm amber (补位 / 补(X))
OTP_TAG_COLOR: tuple[int, int, int, int] = (108, 212, 198, 255)       # Hextech cyan-gold (绝活)
DEBUT_TAG_COLOR: tuple[int, int, int, int] = (226, 152, 156, 255)     # Soft rose pink (首秀)

ARCHETYPE_TAG_COLORS: dict[str, tuple[int, int, int, int]] = {
    '绝活': OTP_TAG_COLOR,
    '补位': AUTOFILL_TAG_COLOR,
    '补(上)': AUTOFILL_TAG_COLOR,
    '补(野)': AUTOFILL_TAG_COLOR,
    '补(中)': AUTOFILL_TAG_COLOR,
    '补(下)': AUTOFILL_TAG_COLOR,
    '补(辅)': AUTOFILL_TAG_COLOR,
    '首秀': DEBUT_TAG_COLOR,
}
MICRO_BADGE_COLORS: dict[str, tuple[int, int, int, int]] = {
    '红温': TILT_TAG_COLOR,
    '核心': CORE_TAG_COLOR,
    **ARCHETYPE_TAG_COLORS,
}


def premade_group_style(
    group_id: int | None,
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int], tuple[int, int, int, int]]:
    idx = (max(1, int(group_id)) - 1) if isinstance(group_id, int) and group_id > 0 else 0
    return PREMADE_GROUP_STYLES[idx % len(PREMADE_GROUP_STYLES)]


def is_autofill_tag(tag: str | None) -> bool:
    t = str(tag or '').strip()
    return t == '补位' or (t.startswith('补(') and t.endswith(')') and len(t) >= 4)


def archetype_tag_color(tag: str | None) -> tuple[int, int, int, int]:
    t = str(tag or '').strip()
    if t in MICRO_BADGE_COLORS:
        return MICRO_BADGE_COLORS[t]
    if is_autofill_tag(t):
        return AUTOFILL_TAG_COLOR
    return HEX_IVORY


def select_player_micro_badges(
    player: dict[str, Any] | None,
    *,
    max_badges: int = 2,
) -> list[tuple[str, tuple[int, int, int, int]]]:
    """Select up to `max_badges` restrained non-premade micro-badges in strict priority order.

    Priority: `红温` > `补(X)`/`补位` > `绝活` > `核心` > `首秀`.
    Enforces mutual exclusions: `红温` excludes `核心`; `绝活` excludes `首秀`.
    """
    if not isinstance(player, dict) or player.get('status') != 'ok' or player.get('isBot'):
        return []
    limit = max(0, int(max_badges))
    if limit == 0:
        return []

    tilt = str(player.get('tiltTag') or '').strip()
    arch = str(player.get('archetypeTag') or '').strip()
    core = str(player.get('coreTag') or '').strip()

    badges: list[tuple[str, tuple[int, int, int, int]]] = []
    has_tilt = tilt == '红温'
    if has_tilt:
        badges.append(('红温', TILT_TAG_COLOR))
    if is_autofill_tag(arch):
        badges.append((arch, AUTOFILL_TAG_COLOR))
    has_otp = arch == '绝活'
    if has_otp:
        badges.append(('绝活', OTP_TAG_COLOR))
    if core == '核心' and not has_tilt:
        badges.append(('核心', CORE_TAG_COLOR))
    if arch == '首秀' and not has_otp:
        badges.append(('首秀', DEBUT_TAG_COLOR))
    return badges[:limit]


# Loading card geometry — 100% aligned with loading_card_readings.py (4K 3840x2160 reference).
LOAD_CENTERS = (730, 1322, 1915, 2505, 3097)
LOAD_ROW_TOPS = (885, 1932)
LOAD_READOUT_OFFSET = 158
LOAD_READOUT_WIDTH = 168
LOAD_LINE1_MAX_WIDTH = 160
LOAD_LINE2_MAX_WIDTH = 162
LOAD_READOUT_HEIGHT = 74
# Backward-compatible aliases
_LOAD_CENTERS = LOAD_CENTERS
_LOAD_ROW_TOPS = LOAD_ROW_TOPS
_LOAD_LEFT_OFFSET = LOAD_READOUT_OFFSET
_LOAD_BADGE_W = LOAD_READOUT_WIDTH
_LOAD_BADGE_H = LOAD_READOUT_HEIGHT
_LANE_ORDER = {'top': 0, 'jungle': 1, 'middle': 2, 'bottom': 3, 'utility': 4}


def loading_card_positions(width: int, height: int) -> tuple[float, list[int], list[int]]:
    """Compute (scale, portrait_centers_x, row_tops_y) matching loading_card_readings.positions()."""
    scale = min(width / 3840.0, height / 2160.0)
    left_origin = (width - 3840.0 * scale) / 2.0
    top_origin = (height - 2160.0 * scale) / 2.0
    return (
        scale,
        [round(left_origin + cx * scale) for cx in LOAD_CENTERS],
        [round(top_origin + ry * scale) for ry in LOAD_ROW_TOPS],
    )


def _loading_wr_color(wr: float | None) -> tuple[int, int, int, int]:
    if wr is None:
        return _LOAD_HIDDEN_INK
    if wr >= 0.55:
        return _LOAD_WR_HIGH
    if wr <= 0.45:
        return _LOAD_WR_LOW
    return _LOAD_WR_NEUTRAL


def format_loading_tier(player: dict[str, Any] | None) -> str:
    """Format compact primary line for loading card readout (e.g. '翡翠I 64', '大师 124', '人机', '隐藏/暂无')."""
    if isinstance(player, dict) and (player.get('isBot') or player.get('status') == 'bot'):
        return '人机'
    if not isinstance(player, dict) or player.get('status') != 'ok':
        return '隐藏/暂无'
    primary = player.get('primaryRank') or {}
    if isinstance(primary, dict):
        tier = str(primary.get('tier') or '').upper()
        if tier and tier not in ('NONE', 'UNRANKED'):
            zh = _TIER_ZH.get(tier, tier)
            div = '' if tier in _APEX_TIERS else str(primary.get('division') or '').upper()
            if div in ('NA', 'NONE'):
                div = ''
            lp = primary.get('lp')
            if not isinstance(lp, int):
                lp = primary.get('leaguePoints')
            if isinstance(lp, int) and lp >= 0:
                return f'{zh}{div} {lp}'
    raw = str(player.get('tierLabel') or '未定级').strip()
    if raw.upper().endswith('LP'):
        raw = raw[:-2].rstrip()
    return raw or '未定级'


def format_loading_tier_compact(player: dict[str, Any] | None) -> str:
    """Format compact primary tier for loading readout (e.g. '翡I 62', '钻IV 28', '大师 145', '人机', '隐藏/暂无')."""
    if isinstance(player, dict) and (player.get('isBot') or player.get('status') == 'bot'):
        return '人机'
    if not isinstance(player, dict) or player.get('status') != 'ok':
        return '隐藏/暂无'
    primary = player.get('primaryRank') or {}
    if isinstance(primary, dict):
        tier = str(primary.get('tier') or '').upper()
        if tier and tier not in ('NONE', 'UNRANKED'):
            short_zh = _TIER_SHORT_ZH.get(tier, tier)
            div = '' if tier in _APEX_TIERS else str(primary.get('division') or '').upper()
            if div in ('NA', 'NONE'):
                div = ''
            lp = primary.get('lp')
            if not isinstance(lp, int):
                lp = primary.get('leaguePoints')
            if isinstance(lp, int) and lp >= 0:
                return f'{short_zh}{div} {lp}'
            return f'{short_zh}{div}'
    raw = format_loading_tier(player)
    for full_zh, short_zh in (('黑铁', '铁'), ('青铜', '铜'), ('白银', '银'), ('黄金', '黄'),
                              ('铂金', '铂'), ('翡翠', '翡'), ('钻石', '钻')):
        if raw.startswith(full_zh):
            return short_zh + raw[len(full_zh):]
    return raw


def format_loading_subline_parts(player: dict[str, Any] | None) -> list[tuple[str, tuple[int, int, int, int]]]:
    """Return colored (text, rgba) segments for loading card secondary line.

    Prioritizes top smart micro-badge (`红温` > `补(X)` > `绝活` > `核心` > `首秀`) beside winrate;
    falls back to streak or KDA when no badge applies.
    """
    if not isinstance(player, dict) or player.get('status') != 'ok':
        return []
    wr, games_n, is_recent = resolve_display_winrate(player)
    badges = select_player_micro_badges(player, max_badges=2)
    streak = str(player.get('streakTag') or '').strip()
    kda = player.get('kda')

    wr_part = (f'{wr * 100:.0f}%', _loading_wr_color(wr)) if wr is not None else None
    tail_part: tuple[str, tuple[int, int, int, int]] | None = None
    if badges:
        tail_part = badges[0]
    elif streak:
        tail_col = _LOAD_STREAK_WIN if '连胜' in streak else (_LOAD_STREAK_LOSS if '连败' in streak else _LOAD_KDA_INK)
        tail_part = (streak, tail_col)
    elif isinstance(kda, (int, float)):
        tail_part = (f'{kda:.1f}KDA', _LOAD_KDA_INK)

    if wr_part and tail_part:
        return [wr_part, (' · ', _LOAD_DOT_INK), tail_part]
    if wr_part:
        if games_n > 0:
            games_lbl = f'近{games_n}场' if is_recent else f'{games_n}场'
            return [wr_part, (' · ', _LOAD_DOT_INK), (games_lbl, _LOAD_KDA_INK)]
        return [(f'{wr_part[0]} 胜率', wr_part[1])]
    if tail_part:
        return [tail_part]
    return []


def _circle_portrait(champion_id: int, size: int) -> Image.Image | None:
    return hx.circle_portrait(champion_id, size)


_circle_portrait_at = hx.circle_portrait_at


def order_loading_team_players(
    players: list[dict[str, Any]],
    *,
    card_row: list[int | None] | None = None,
) -> list[dict[str, Any] | None]:
    """Order 5 team players to match physical loading-screen columns (I5)."""
    valid = [p for p in (players or ()) if isinstance(p, dict)]
    if not valid:
        return []
    if card_row and len(card_row) == 5 and any(card_row):
        remaining = list(valid)
        ordered: list[dict[str, Any] | None] = []
        matched_count = 0
        for cid in card_row:
            found = next((p for p in remaining if cid and p.get('championId') == cid), None)
            if found is not None:
                remaining.remove(found)
                ordered.append(found)
                matched_count += 1
            else:
                ordered.append(None)
        if matched_count >= 3:
            for idx, item in enumerate(ordered):
                if item is None and remaining:
                    ordered[idx] = remaining.pop(0)
            return ordered

    positions = [p.get('position') for p in valid]
    known = [pos for pos in positions if pos in _LANE_ORDER]
    if len(known) >= 3 and len(set(known)) == len(known):
        return sorted(
            valid,
            key=lambda p: (_LANE_ORDER.get(p.get('position') or '', 99), p.get('slot') if p.get('slot') is not None else 99),
        )[:5]
    return list(valid[:5])


def tier_color(player: dict[str, Any] | None) -> tuple[int, int, int, int]:
    if not isinstance(player, dict) or player.get('status') != 'ok':
        return HEX_MUTED
    primary = player.get('primaryRank') or {}
    tier = str(primary.get('tier') or 'NONE').upper()
    return TIER_COLORS.get(tier, HEX_IVORY)


def wr_color(wr: float | None) -> tuple[int, int, int, int]:
    if wr is None:
        return HEX_MUTED
    if wr >= 0.56:
        return HEX_POS
    if wr <= 0.45:
        return HEX_NEG
    return HEX_IVORY


def format_compact_summary(player: dict[str, Any] | None) -> tuple[str, str]:
    """Return two concise lines (headline, subline) for a player's ranked stats."""
    if isinstance(player, dict) and (player.get('isBot') or player.get('status') == 'bot'):
        return '人机', ''
    if not isinstance(player, dict) or player.get('status') != 'ok':
        return '隐藏/暂无', ''
    tier = player.get('tierLabel') or '未定级'
    wr, games_n, is_recent = resolve_display_winrate(player)
    recent_wr = player.get('recentWinRate')
    recent_n = int(player.get('recentGames') or 0)
    kda = player.get('kda')
    streak = player.get('streakTag') or ''

    headline = tier
    if wr is not None and games_n > 0:
        if is_recent:
            headline = f'{tier} · 近{games_n}场{wr * 100:.0f}%'
        else:
            headline = f'{tier} · {wr * 100:.0f}%'

    parts: list[str] = []
    if recent_n > 0 and recent_wr is not None:
        parts.append(f'近{recent_n}场 {recent_wr * 100:.0f}%')
    if kda is not None:
        parts.append(f'KDA {kda:.1f}')
    champ_g = int(player.get('champGames') or 0)
    champ_wr = player.get('champWinRate')
    if champ_g > 0 and champ_wr is not None:
        parts.append(f'本英雄 {champ_g}场{champ_wr * 100:.0f}%')
    if streak:
        parts.append(streak)
    return headline, ' · '.join(parts) if parts else '近期暂无排位记录'


def _fit_mixed_size(
    text: str,
    max_width: float,
    start_size: int,
    min_size: int,
    *,
    bold: bool = True,
    stroke: int = 1,
) -> tuple[int, str]:
    hi = max(9, int(start_size))
    lo = max(9, min(hi, int(min_size)))
    limit = max(8.0, float(max_width) - 2.0 * stroke)
    for sz in range(hi, lo - 1, -1):
        if hx.measure_mixed(text, sz, bold=bold, numeric_ascii=True) <= limit:
            return sz, text
    clipped = hx.fit_mixed_text(text, limit, lo, bold=bold, numeric_ascii=True)
    return lo, clipped


def _draw_loading_headline(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    player: dict[str, Any],
    tier_col: tuple[int, int, int, int],
    max_width: float,
    start_size: int,
    min_size: int,
    *,
    scale: float,
    stroke: int = 1,
) -> None:
    """Draw loading-card line 1: compact tier + optional group-colored premade tag with strict width fit."""
    compact_tier = format_loading_tier_compact(player)
    premade_label = str(player.get('premadeLabel') or '').strip()
    premade_gid = player.get('premadeGroupId')
    if not premade_label:
        t_sz, t_fitted = _fit_mixed_size(compact_tier, max_width, start_size, min_size, bold=True, stroke=stroke)
        hx.draw_mixed_text(
            draw, cx, cy, t_fitted, t_sz, tier_col,
            bold=True, numeric_ascii=True, align='center',
            stroke_width=stroke, stroke_fill=_LOAD_STROKE,
        )
        return

    pm_col = premade_group_style(premade_gid)[0]
    limit = max(8.0, float(max_width) - 2.0 * stroke)
    hi = max(9, int(start_size))
    lo = max(9, min(hi, int(min_size)))
    dot_r = max(1.6, 2.2 * scale)
    dot_gap = max(1.6, 2.2 * scale)
    mid_gap = max(4.5, 7.2 * scale)

    tier_variants = [compact_tier]
    if ' ' in compact_tier:
        no_space = compact_tier.replace(' ', '')
        if no_space != compact_tier:
            tier_variants.append(no_space)
        head_only = compact_tier.split()[0]
        if head_only and head_only not in tier_variants:
            tier_variants.append(head_only)

    chosen_tier = tier_variants[-1]
    chosen_sz = lo
    chosen_pm_sz = max(9, lo - 1)
    chosen_gap = max(3.5, mid_gap * 0.72)
    found = False
    for tv in tier_variants:
        for sz in range(hi, lo - 1, -1):
            pm_sz = max(9, sz - 1)
            for gap_try in (mid_gap, max(3.5, mid_gap * 0.72)):
                tw = hx.measure_mixed(tv, sz, bold=True, numeric_ascii=True)
                pw = (2.0 * dot_r) + dot_gap + hx.measure_mixed(premade_label, pm_sz, bold=True, numeric_ascii=True)
                if tw + gap_try + pw <= limit:
                    chosen_tier = tv
                    chosen_sz = sz
                    chosen_pm_sz = pm_sz
                    chosen_gap = gap_try
                    found = True
                    break
            if found:
                break
        if found:
            break

    tw = hx.measure_mixed(chosen_tier, chosen_sz, bold=True, numeric_ascii=True)
    pm_tw = hx.measure_mixed(premade_label, chosen_pm_sz, bold=True, numeric_ascii=True)
    pw = (2.0 * dot_r) + dot_gap + pm_tw
    total_w = tw + chosen_gap + pw
    if total_w > limit:
        # Extreme narrow safety fallback: clip tier while preserving premade tag intact.
        rem = max(8.0, limit - chosen_gap - pw)
        chosen_tier = hx.fit_mixed_text(chosen_tier, rem, chosen_sz, bold=True, numeric_ascii=True)
        tw = hx.measure_mixed(chosen_tier, chosen_sz, bold=True, numeric_ascii=True)
        total_w = tw + chosen_gap + pw

    x0 = cx - total_w / 2.0
    adv = hx.draw_mixed_text(
        draw, x0, cy, chosen_tier, chosen_sz, tier_col,
        bold=True, numeric_ascii=True, stroke_width=stroke, stroke_fill=_LOAD_STROKE,
    )
    dot_cx = x0 + adv + chosen_gap + dot_r
    # Tiny dark-haloed group dot to instantly link premade pairs/groups by color
    draw.ellipse(
        (dot_cx - dot_r - 1, cy - dot_r - 1, dot_cx + dot_r + 1, cy + dot_r + 1),
        fill=_LOAD_STROKE,
    )
    draw.ellipse(
        (dot_cx - dot_r, cy - dot_r, dot_cx + dot_r, cy + dot_r),
        fill=pm_col,
    )
    hx.draw_mixed_text(
        draw, dot_cx + dot_r + dot_gap, cy, premade_label, chosen_pm_sz, pm_col,
        bold=True, numeric_ascii=True, stroke_width=stroke, stroke_fill=_LOAD_STROKE,
    )


def _draw_centered_segments(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    segments: list[tuple[str, tuple[int, int, int, int]]],
    max_width: float,
    start_size: int,
    min_size: int,
    *,
    bold: bool = True,
    stroke: int = 1,
    extra_candidates: list[list[tuple[str, tuple[int, int, int, int]]]] | None = None,
    extra_min_size: int | None = None,
) -> None:
    if not segments:
        return
    limit = max(8.0, float(max_width) - 2.0 * stroke)
    hi = max(9, int(start_size))
    lo = max(9, min(hi, int(min_size)))

    chosen_segs: list[tuple[str, tuple[int, int, int, int]]] | None = None
    chosen_sz = lo

    # Optional spacious layout candidates (e.g. `59% 绝活 4连胜`) tried ONLY above `extra_min_size`
    if extra_candidates:
        ex_lo = max(lo, int(extra_min_size)) if extra_min_size is not None else lo
        for cand in extra_candidates:
            full = ''.join(t for t, _ in cand)
            for sz in range(hi, ex_lo - 1, -1):
                if hx.measure_mixed(full, sz, bold=bold, numeric_ascii=True) <= limit:
                    chosen_segs = cand
                    chosen_sz = sz
                    break
            if chosen_segs is not None:
                break

    if chosen_segs is None:
        candidates: list[list[tuple[str, tuple[int, int, int, int]]]] = [segments]
        if len(segments) == 3 and segments[1][0] == ' · ':
            candidates.append([segments[0], ('·', segments[1][1]), segments[2]])
            if segments[2][0].endswith('KDA'):
                candidates.append([segments[0], ('·', segments[1][1]), (segments[2][0][:-2], segments[2][1])])
            candidates.append([segments[0]])

        chosen_segs = candidates[-1]
        for cand in candidates:
            full = ''.join(t for t, _ in cand)
            found = False
            for sz in range(hi, lo - 1, -1):
                if hx.measure_mixed(full, sz, bold=bold, numeric_ascii=True) <= limit:
                    chosen_segs = cand
                    chosen_sz = sz
                    found = True
                    break
            if found:
                break

    total_w = sum(hx.measure_mixed(t, chosen_sz, bold=bold, numeric_ascii=True) for t, _ in chosen_segs)
    if total_w <= 0:
        return
    cur_x = cx - total_w / 2.0
    for seg_text, seg_color in chosen_segs:
        adv = hx.draw_mixed_text(
            draw,
            cur_x,
            cy,
            seg_text,
            chosen_sz,
            seg_color,
            bold=bold,
            numeric_ascii=True,
            stroke_width=stroke,
            stroke_fill=_LOAD_STROKE,
        )
        cur_x += adv


def render_loading_ranked_row(
    players: list[dict[str, Any] | None],
    width: int,
    height: int,
    side_index: int,
    *,
    card_row: list[int | None] | None = None,
) -> tuple[Image.Image, tuple[int, int]] | None:
    """Render one 5-slot frameless ranked stats strip in the dark zone left of each loading portrait.

    Preserves the exact 4K card geometry and frameless typography layout of `loading_card_readings.py`,
    enhanced with native Beaufort/Spiegel numerals when bundled fonts are present.
    """
    if side_index not in (0, 1) or width < 800 or height < 600:
        return None
    ordered = order_loading_team_players([p for p in players if p is not None], card_row=card_row)
    if not ordered:
        return None

    scale, centers, tops = loading_card_positions(width, height)
    offset_x = round(LOAD_READOUT_OFFSET * scale)
    cell_w = max(48, round(LOAD_READOUT_WIDTH * scale))
    cell_h = max(20, round(LOAD_READOUT_HEIGHT * scale))
    strip_left = max(0, centers[0] - offset_x - cell_w // 2)
    strip_right = min(width, centers[-1] - offset_x - cell_w // 2 + cell_w)
    strip_top = max(0, min(height - cell_h, tops[side_index]))
    if strip_right <= strip_left:
        return None

    image = Image.new('RGBA', (strip_right - strip_left, cell_h), (0, 0, 0, 0))
    stroke = max(1, round(1.5 * scale))
    max_w1 = max(24, round(LOAD_LINE1_MAX_WIDTH * scale))
    max_w2 = max(24, round(LOAD_LINE2_MAX_WIDTH * scale))
    size1_hi = max(9, round(26 * scale))
    size1_lo = max(9, round(18 * scale))
    size2_hi = max(9, round(21 * scale))
    size2_lo = max(9, round(15 * scale))
    hidden_sz = max(9, round(22 * scale))

    drawn = False
    for idx in range(5):
        player = ordered[idx] if idx < len(ordered) else None
        if player is None:
            continue
        drawn = True
        cell = Image.new('RGBA', (cell_w, cell_h), (0, 0, 0, 0))
        cdraw = ImageDraw.Draw(cell)
        cx = cell_w / 2.0

        if player.get('status') != 'ok':
            placeholder = '人机' if (player.get('isBot') or player.get('status') == 'bot') else '隐藏/暂无'
            h_sz, h_text = _fit_mixed_size(placeholder, max_w1, hidden_sz, max(9, round(16 * scale)),
                                           bold=False, stroke=stroke)
            hx.draw_mixed_text(
                cdraw, cx, cell_h * 0.5, h_text, h_sz, _LOAD_HIDDEN_INK,
                bold=False, numeric_ascii=True, align='center',
                stroke_width=stroke, stroke_fill=_LOAD_STROKE,
            )
        else:
            sub_parts = format_loading_subline_parts(player)
            primary = player.get('primaryRank') or {}
            tier_key = str(primary.get('tier') or 'NONE').upper() if isinstance(primary, dict) else 'NONE'
            if player.get('isSelf') and tier_key in ('', 'NONE', 'UNRANKED'):
                t_col = _LOAD_SELF_GOLD
            else:
                t_col = tier_color(player)

            # Optional spacious 3-segment line 2 (`59% 绝活 核心` or `59% 绝活 4连胜`) ONLY when room allows.
            extra_sub: list[list[tuple[str, tuple[int, int, int, int]]]] | None = None
            badges = select_player_micro_badges(player, max_badges=2)
            streak_tag = str(player.get('streakTag') or '').strip()
            if len(badges) >= 2 and len(sub_parts) == 3:
                extra_sub = [
                    [sub_parts[0], (' ', _LOAD_DOT_INK), badges[0], (' ', _LOAD_DOT_INK), badges[1]],
                ]
            elif len(badges) == 1 and streak_tag and len(sub_parts) == 3 and not (badges[0][0] == '红温' and '连败' in streak_tag):
                s_col = (
                    _LOAD_STREAK_WIN if '连胜' in streak_tag
                    else (_LOAD_STREAK_LOSS if '连败' in streak_tag else _LOAD_KDA_INK)
                )
                extra_sub = [
                    [sub_parts[0], (' ', _LOAD_DOT_INK), badges[0], (' ', _LOAD_DOT_INK), (streak_tag, s_col)],
                ]

            if sub_parts:
                cy1 = round(20 * scale)
                cy2 = round(53 * scale)
                if cy2 - cy1 < 12:
                    cy1 = max(6, round(cell_h * 0.27))
                    cy2 = min(cell_h - 6, round(cell_h * 0.74))
                _draw_loading_headline(
                    cdraw, cx, cy1, player, t_col, max_w1, size1_hi, size1_lo,
                    scale=scale, stroke=stroke,
                )
                _draw_centered_segments(
                    cdraw, cx, cy2, sub_parts, max_w2, size2_hi, size2_lo,
                    bold=True, stroke=stroke,
                    extra_candidates=extra_sub,
                    extra_min_size=max(9, round(19 * scale)),
                )
            else:
                _draw_loading_headline(
                    cdraw, cx, cell_h * 0.5, player, t_col, max_w1, size1_hi, size1_lo,
                    scale=scale, stroke=stroke,
                )

        paste_x = centers[idx] - offset_x - cell_w // 2 - strip_left
        image.alpha_composite(cell, (paste_x, 0))

    return (image, (strip_left, strip_top)) if drawn else None


def _player_visible_gold(
    player: dict[str, Any] | None,
    team_key: str,
    item_gold: dict[str, Any] | None,
) -> int | None:
    """Resolve one player's visible equipment gold regardless of ranked stats status (`ok`/`hidden`/`unavailable`/etc.)."""
    if not isinstance(player, dict):
        return None
    raw_cid = player.get('championId')
    cid: int | None = None
    if type(raw_cid) is int and raw_cid > 0:
        cid = raw_cid
    elif isinstance(raw_cid, str) and raw_cid.strip().isdigit():
        parsed = int(raw_cid.strip())
        if parsed > 0:
            cid = parsed

    if isinstance(item_gold, dict):
        if cid is not None:
            by_tc = item_gold.get('byTeamChampion')
            if isinstance(by_tc, dict):
                if (team_key, cid) in by_tc and by_tc[(team_key, cid)] is not None:
                    return max(0, int(round(float(by_tc[(team_key, cid)]))))
                if (team_key, str(cid)) in by_tc and by_tc[(team_key, str(cid))] is not None:
                    return max(0, int(round(float(by_tc[(team_key, str(cid))]))))
            by_c = item_gold.get('byChampionId')
            if isinstance(by_c, dict):
                if cid in by_c and by_c[cid] is not None:
                    return max(0, int(round(float(by_c[cid]))))
                if str(cid) in by_c and by_c[str(cid)] is not None:
                    return max(0, int(round(float(by_c[str(cid)]))))
        by_tp = item_gold.get('byTeamPosition')
        pos = _normalize_pos(player.get('position'))
        if isinstance(by_tp, dict) and pos and (team_key, pos) in by_tp and by_tp[(team_key, pos)] is not None:
            return max(0, int(round(float(by_tp[(team_key, pos)]))))

    direct = player.get('itemGold')
    if isinstance(direct, (int, float)) and not isinstance(direct, bool) and direct >= 0:
        return int(round(float(direct)))
    return None


def _normalize_pos(pos: Any) -> str | None:
    if not isinstance(pos, str):
        return None
    p = pos.strip().lower()
    if p in _LANE_ORDER:
        return p
    if p == 'mid':
        return 'middle'
    if p in ('bot', 'adc'):
        return 'bottom'
    if p in ('sup', 'supp', 'support'):
        return 'utility'
    if p in ('jg', 'jng'):
        return 'jungle'
    return None


def order_team_players_by_lane(
    players: list[dict[str, Any]],
    *,
    lane_map: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    """Stably order up to 5 team players by canonical lane (TOP -> JUNGLE -> MID -> BOTTOM -> SUPPORT).

    Prefers authoritative `lane_map[championId]` when supplied, falling back to `player['position']`.
    Missing or duplicate lanes stably preserve their original relative order.
    """
    valid = [p for p in (players or ()) if isinstance(p, dict)][:5]
    if len(valid) <= 1:
        return list(valid)

    def _effective_lane(player: dict[str, Any]) -> str | None:
        cid = player.get('championId')
        if isinstance(lane_map, dict) and type(cid) is int and cid > 0:
            mapped = _normalize_pos(lane_map.get(cid))
            if mapped is not None:
                return mapped
        return _normalize_pos(player.get('position'))

    indexed = list(enumerate(valid))
    indexed.sort(key=lambda pair: (_LANE_ORDER.get(_effective_lane(pair[1]) or '', 99), pair[0]))
    return [player for _, player in indexed]


def _find_lane_opponent(
    player: dict[str, Any] | None,
    opponents: list[dict[str, Any]],
    fallback_idx: int,
) -> dict[str, Any] | None:
    """Pair Tab equipment-gold comparison by normalized lane position first, falling back to row index."""
    if isinstance(player, dict):
        pos = _normalize_pos(player.get('position'))
        if pos is not None:
            for cand in opponents:
                if isinstance(cand, dict) and _normalize_pos(cand.get('position')) == pos:
                    return cand
    return opponents[fallback_idx] if 0 <= fallback_idx < len(opponents) else None


def _gold_value_color(my_gold: int | None, opp_gold: int | None) -> tuple[int, int, int, int]:
    if my_gold is None:
        return HEX_MUTED
    if opp_gold is not None:
        diff = my_gold - opp_gold
        if diff >= 300:
            return hx.SEM_GOLD_LEAD          # #F2D58B crisp warm gold for lane gold lead
        if diff <= -300:
            return hx.ARCH_COOL_WHITE        # #98AAB8 cool slate-white for trailing side
    return hx.TEXT_IVORY


def _format_tab_tier(player: dict[str, Any] | None) -> str:
    """Compact low-noise tier label for Tab rows (e.g. `翡I 62`, `钻IV 28`, `大师 145`, `人机`, `隐藏/暂无`)."""
    if isinstance(player, dict) and (player.get('isBot') or player.get('status') == 'bot'):
        return '人机'
    if not isinstance(player, dict) or player.get('status') != 'ok':
        return '隐藏/暂无'
    primary = player.get('primaryRank') or {}
    if isinstance(primary, dict):
        tier = str(primary.get('tier') or '').upper()
        if tier and tier not in ('NONE', 'UNRANKED'):
            short_zh = _TIER_SHORT_ZH.get(tier, tier)
            div = '' if tier in _APEX_TIERS else str(primary.get('division') or '').upper()
            if div in ('NA', 'NONE'):
                div = ''
            lp = primary.get('lp')
            if not isinstance(lp, int):
                lp = primary.get('leaguePoints')
            if isinstance(lp, int) and lp >= 0:
                return f'{short_zh}{div} {lp}'
            return f'{short_zh}{div}'
    raw = str(player.get('tierLabel') or '未定级').strip()
    if raw.upper().endswith('LP'):
        raw = raw[:-2].rstrip()
    for full_zh, short_zh in (('黑铁', '铁'), ('青铜', '铜'), ('白银', '银'), ('黄金', '黄'),
                              ('铂金', '铂'), ('翡翠', '翡'), ('钻石', '钻')):
        if raw.startswith(full_zh):
            raw = short_zh + raw[len(full_zh):]
            break
    return raw or '未定级'


def _format_gold_diff_compact(diff_gold: int) -> str:
    """Format signed equipment gold difference (e.g. `+3.1k`, `+0.7k`)."""
    abs_g = abs(int(diff_gold))
    if abs_g >= 200:
        return f'+{abs_g / 1000.0:.1f}k'
    return '0'


def _draw_lead_arrow(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    half_w: float,
    half_h: float,
    fill: tuple[int, int, int, int],
    *,
    direction: str = 'left',
) -> None:
    """Draw a razor-sharp geometric Hextech directional triangle (avoids missing Unicode glyphs)."""
    if direction == 'left':
        pts = [(cx - half_w, cy), (cx + half_w, cy - half_h), (cx + half_w, cy + half_h)]
    else:
        pts = [(cx + half_w, cy), (cx - half_w, cy - half_h), (cx - half_w, cy + half_h)]
    draw.polygon(pts, fill=fill)


def _draw_centered_diff_with_arrow(
    draw: ImageDraw.ImageDraw,
    mid_x: float,
    cy: float,
    text: str,
    size: int,
    fill: tuple[int, int, int, int],
    *,
    direction: str,
    scale: float,
) -> float:
    """Draw a centered gold-diff numeral flanked by a crisp geometric left/right lead arrow."""
    tw = hx.measure_mixed(text, size, bold=True, numeric_ascii=True)
    aw = max(4.5, 5.4 * scale)
    ah = max(3.6, 4.3 * scale)
    gap = max(4.0, 5.0 * scale)
    total_w = aw + gap + tw
    x0 = mid_x - total_w / 2.0
    if direction == 'left':
        _draw_lead_arrow(draw, x0 + aw / 2.0, cy, aw / 2.0, ah, fill, direction='left')
        hx.draw_mixed_text(
            draw, x0 + aw + gap, cy, text, size, fill,
            bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )
    else:
        hx.draw_mixed_text(
            draw, x0, cy, text, size, fill,
            bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )
        _draw_lead_arrow(draw, x0 + tw + gap + aw / 2.0, cy, aw / 2.0, ah, fill, direction='right')
    return total_w


def _draw_self_row_wash(
    image: Image.Image,
    x0: int,
    y0: int,
    width: int,
    height: int,
    *,
    anchor_right: bool = False,
) -> None:
    """Draw a soft horizontally-tapered warm-gold wash behind the local player's row."""
    w = max(8, int(width))
    h = max(4, int(height))
    u = np.linspace(0.0, 1.0, w, dtype=np.float32)
    if anchor_right:
        u = u[::-1]
    alpha = (1.0 - (u ** 1.45) * 0.80) * 86.0
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[:, :, 0] = 212
    arr[:, :, 1] = 176
    arr[:, :, 2] = 98
    arr[:, :, 3] = np.rint(np.clip(alpha, 0, 255)).astype(np.uint8)[None, :]
    image.alpha_composite(Image.fromarray(arr, mode='RGBA'), (int(x0), int(y0)))
    draw = ImageDraw.Draw(image)
    bx = (x0 + w - 2) if anchor_right else x0
    draw.rectangle((bx, y0 + 2, bx + 1, y0 + h - 3), fill=(*hx.GOLD_BRIGHT, 240))


def _draw_axis_gold_bar(
    image: Image.Image,
    axis_edge_x: int,
    y0: int,
    height: int,
    bar_len: int,
    *,
    grow_left: bool,
    rgb: tuple[int, int, int],
    max_alpha: int = 86,
) -> None:
    """Draw a translucent horizontal equipment-value proportion bar extending away from the center axis."""
    w = max(0, int(bar_len))
    h = max(4, int(height))
    if w <= 2:
        return
    u = np.linspace(0.0, 1.0, w, dtype=np.float32)
    # Strongest right next to the center axis, dissolving smoothly outward
    fade = (u ** 0.72) if grow_left else ((1.0 - u) ** 0.72)
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[:, :, 0] = rgb[0]
    arr[:, :, 1] = rgb[1]
    arr[:, :, 2] = rgb[2]
    arr[:, :, 3] = np.rint(np.clip((0.28 + 0.72 * fade) * max_alpha, 0, 255)).astype(np.uint8)[None, :]
    x0 = int(axis_edge_x - w) if grow_left else int(axis_edge_x)
    image.alpha_composite(Image.fromarray(arr, mode='RGBA'), (x0, int(y0)))
    # Crisp 2px vertical edge accent right on the center axis
    draw = ImageDraw.Draw(image)
    ex = (axis_edge_x - 2) if grow_left else axis_edge_x
    draw.rectangle((ex, y0, ex + 1, y0 + h - 1), fill=(rgb[0], rgb[1], rgb[2], min(225, max_alpha + 110)))


def _draw_tab_premade_pill(
    img: Image.Image,
    x0: float,
    cy: float,
    width: float,
    height: float,
    label: str,
    group_id: int | None,
    font_size: int,
    scale: float,
    *,
    pad_x: float | None = None,
    dot_r: float | None = None,
    dot_gap: float | None = None,
) -> None:
    """Draw a restrained group-colored premade micro-capsule with a crisp matching dot."""
    text_col, border_col, fill_col = premade_group_style(group_id)
    rx0 = round(x0)
    ry0 = round(cy - height / 2.0)
    rx1 = round(x0 + width)
    ry1 = round(cy + height / 2.0)
    radius = max(3, round(4.0 * scale))

    overlay = Image.new('RGBA', (max(1, rx1 - rx0 + 1), max(1, ry1 - ry0 + 1)), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    odraw.rounded_rectangle(
        (0, 0, rx1 - rx0, ry1 - ry0),
        radius=radius,
        fill=fill_col,
        outline=border_col,
        width=1,
    )
    img.alpha_composite(overlay, (rx0, ry0))

    draw = ImageDraw.Draw(img)
    px_val = max(3.0, 5.2 * scale) if pad_x is None else pad_x
    dr_val = max(1.6, 2.3 * scale) if dot_r is None else dot_r
    dg_val = max(2.2, 3.6 * scale) if dot_gap is None else dot_gap
    dot_cx = x0 + px_val + dr_val
    draw.ellipse((dot_cx - dr_val, cy - dr_val, dot_cx + dr_val, cy + dr_val), fill=text_col)
    hx.draw_mixed_text(
        draw,
        dot_cx + dr_val + dg_val,
        cy,
        label,
        font_size,
        text_col,
        bold=True,
        numeric_ascii=True,
        stroke_width=1,
        stroke_fill=hx.TEXT_SHADOW,
    )


def _draw_tab_tag_channel(
    img: Image.Image,
    *,
    anchor_x: float,
    cy: float,
    avail_width: float,
    align_right: bool,
    premade_label: str,
    premade_gid: int | None,
    archetype_tag: str = '',
    streak_tag: str = '',
    micro_badges: list[tuple[str, tuple[int, int, int, int]]] | None = None,
    scale: float,
) -> None:
    """Render premade pill + up to 2 prioritized micro-badges (`红温`/`补(X)`/`绝活`/`核心`/`首秀`) + optional streak.

    Uses exact mixed-font pixel-width budgeting with smooth size/padding fallback so wide combos
    like `双排 + 补(辅)` or `核心 + 绝活` never collide with `KDA · 英雄` or gold bars across
    1280x720, 1600x900, 1920x1080, 2560x1440, and 125% DPI.
    """
    if avail_width < max(16.0, 20.0 * scale):
        return

    pm_lbl = premade_label.strip()
    if micro_badges is not None:
        badges = [(lbl.strip(), col) for lbl, col in micro_badges if lbl and lbl.strip()][:2]
    else:
        arch_s = archetype_tag.strip()
        badges = [(arch_s, archetype_tag_color(arch_s))] if (arch_s in MICRO_BADGE_COLORS or is_autofill_tag(arch_s)) else []
    has_tilt = any(lbl == '红温' for lbl, _ in badges)
    st_lbl = streak_tag.strip()
    # Never duplicate redundant loss streak alongside `红温`, and keep at most 2 non-premade items.
    if has_tilt or len(badges) >= 2:
        st_lbl = ''
    if not (pm_lbl or badges or st_lbl):
        return

    base_pm_sz = max(9, round(10.8 * scale))
    base_tag_sz = max(9, round(11.6 * scale))
    pm_h = max(14.0, 17.5 * scale)

    def _build_items(
        use_badges: list[tuple[str, tuple[int, int, int, int]]],
        use_streak: str,
        pm_sz: int,
        tag_sz: int,
        tight: bool,
    ) -> list[tuple[str, float, dict[str, Any]]]:
        pad_x = max(2.8, (3.4 if tight else 5.2) * scale)
        dot_r = max(1.6, (1.9 if tight else 2.3) * scale)
        dot_gap = max(2.0, (2.4 if tight else 3.6) * scale)
        out: list[tuple[str, float, dict[str, Any]]] = []
        if pm_lbl:
            pm_tw = hx.measure_mixed(pm_lbl, pm_sz, bold=True, numeric_ascii=True)
            pm_w = pad_x + 2.0 * dot_r + dot_gap + pm_tw + pad_x
            out.append(('premade', pm_w, {
                'label': pm_lbl, 'gid': premade_gid, 'sz': pm_sz, 'h': pm_h,
                'pad_x': pad_x, 'dot_r': dot_r, 'dot_gap': dot_gap,
            }))
        for b_idx, (b_lbl, b_col) in enumerate(use_badges):
            bw = hx.measure_mixed(b_lbl, tag_sz, bold=True, numeric_ascii=True)
            out.append((f'badge{b_idx}', bw, {'label': b_lbl, 'sz': tag_sz, 'col': b_col}))
        if use_streak:
            st_w = hx.measure_mixed(use_streak, tag_sz, bold=True, numeric_ascii=True)
            st_col = hx.SEM_TEAL if '连胜' in use_streak else hx.SEM_NEG
            out.append(('streak', st_w, {'label': use_streak, 'sz': tag_sz, 'col': st_col}))
        return out

    def _try_fit(
        use_badges: list[tuple[str, tuple[int, int, int, int]]],
        use_streak: str,
    ) -> tuple[list[tuple[str, float, dict[str, Any]]], float] | None:
        size_steps = [
            (base_pm_sz, base_tag_sz, False),
            (base_pm_sz, base_tag_sz, True),
        ]
        if base_tag_sz > 9 or base_pm_sz > 9:
            size_steps.append((max(9, base_pm_sz - 1), max(9, base_tag_sz - 1), True))
        if base_tag_sz > 10:
            size_steps.append((max(9, base_pm_sz - 2), max(9, base_tag_sz - 2), True))
        gap_steps = (max(4.5, 6.5 * scale), max(3.0, 4.0 * scale), max(2.2, 2.8 * scale))
        for pm_sz, tag_sz, tight in size_steps:
            cand = _build_items(use_badges, use_streak, pm_sz, tag_sz, tight)
            if not cand:
                return None
            w_sum = sum(w for _, w, _ in cand)
            for gap_try in gap_steps:
                if w_sum + gap_try * (len(cand) - 1) <= avail_width:
                    return cand, gap_try
        return None

    # Graceful shedding order: full -> drop streak -> keep primary badge only -> keep premade/first badge only.
    candidates: list[tuple[list[tuple[str, tuple[int, int, int, int]]], str]] = [(badges, st_lbl)]
    if st_lbl:
        candidates.append((badges, ''))
    if len(badges) > 1:
        candidates.append((badges[:1], ''))
    if pm_lbl and badges:
        candidates.append(([], ''))

    chosen_pair = None
    for cand_badges, cand_streak in candidates:
        chosen_pair = _try_fit(cand_badges, cand_streak)
        if chosen_pair is not None:
            break
    if chosen_pair is None:
        return
    chosen, gap = chosen_pair

    cur_x = float(anchor_x)
    for kind, item_w, meta in chosen:
        item_x0 = (cur_x - item_w) if align_right else cur_x
        if kind == 'premade':
            _draw_tab_premade_pill(
                img, item_x0, cy, item_w, meta['h'],
                meta['label'], meta['gid'], meta['sz'], scale,
                pad_x=meta['pad_x'], dot_r=meta['dot_r'], dot_gap=meta['dot_gap'],
            )
        else:
            draw = ImageDraw.Draw(img)
            hx.draw_mixed_text(
                draw, item_x0, cy, meta['label'], meta['sz'], meta['col'],
                bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
            )
        if align_right:
            cur_x = item_x0 - gap
        else:
            cur_x = item_x0 + item_w + gap


def _draw_team_gold_progress_bar(
    image: Image.Image,
    x0: int,
    y0: int,
    width: int,
    height: int,
    order_g: int,
    chaos_g: int,
) -> None:
    """Draw the centered dual-tone team equipment proportion bar with a 50% gold center tick."""
    w = max(24, int(width))
    h = max(3, int(height))
    tot = max(1, int(order_g) + int(chaos_g))
    frac = max(0.10, min(0.90, float(order_g) / float(tot)))
    split = max(2, min(w - 2, round(w * frac)))

    arr = np.zeros((h, w, 4), dtype=np.uint8)
    # Left (Blue) gradient: deep cyan-blue -> bright aqua near split
    t_l = np.linspace(0.0, 1.0, split, dtype=np.float32)
    for ch, (c0, c1) in enumerate(zip((32, 108, 128), (82, 198, 208))):
        arr[:, :split, ch] = np.rint(c0 + (c1 - c0) * (t_l ** 0.8)).astype(np.uint8)
    arr[:, :split, 3] = 236

    # Right (Red) gradient: bright coral near split -> deep crimson outward
    rw = w - split
    t_r = np.linspace(0.0, 1.0, rw, dtype=np.float32)
    for ch, (c0, c1) in enumerate(zip((222, 112, 106), (118, 46, 48))):
        arr[:, split:, ch] = np.rint(c0 + (c1 - c0) * (t_r ** 0.8)).astype(np.uint8)
    arr[:, split:, 3] = 236

    draw = ImageDraw.Draw(image)
    draw.rectangle((x0 - 1, y0 - 1, x0 + w, y0 + h), fill=(5, 11, 19, 215))
    image.alpha_composite(Image.fromarray(arr, mode='RGBA'), (int(x0), int(y0)))
    draw = ImageDraw.Draw(image)
    # Crisp clash seam & exact 50% antique-gold midpoint tick
    draw.line((x0 + split, y0, x0 + split, y0 + h - 1), fill=(246, 238, 220, 235), width=1)
    mid_x = x0 + w // 2
    draw.line((mid_x, y0 - 2, mid_x, y0 + h + 1), fill=(*hx.GOLD_BRIGHT, 240), width=1)


def tab_ranked_board_geometry(width: int, height: int) -> dict[str, Any] | None:
    """Shared exact layout geometry for the Ranked Tab banner and its optional enemy stopwatch companion strip."""
    if width < 800 or height < 600:
        return None
    scale = max(0.6, min(height / 1080.0, width / 1920.0, 2.2))
    logical_w = 1220
    logical_h = 208
    pw = min(width - 16, round(logical_w * scale))
    ph = min(round(height * 0.215), round(logical_h * scale))
    s = min(pw / logical_w, ph / logical_h)
    img_w = round(logical_w * s)
    img_h = round(logical_h * s)
    wing_fade = max(24, round(54 * s))
    safe_l = wing_fade + round(6 * s)
    safe_r = img_w - wing_fade - round(6 * s)
    top_h = round(46 * s)
    y0 = top_h + round(2 * s)
    row_h = round(31 * s)
    anchor_x = (width - img_w) // 2
    anchor_y = max(4, round(height * 0.010))
    return {
        'scale': s,
        'width': img_w,
        'height': img_h,
        'wingFade': wing_fade,
        'safeLeft': safe_l,
        'safeRight': safe_r,
        'topHeight': top_h,
        'rowStartY': y0,
        'rowHeight': row_h,
        'anchorX': anchor_x,
        'anchorY': anchor_y,
    }


def render_tab_ranked_board(
    team_one: list[dict[str, Any]],
    team_two: list[dict[str, Any]],
    width: int,
    height: int,
    *,
    queue_id: int | None = None,
    item_gold: dict[str, Any] | None = None,
) -> tuple[Image.Image, tuple[int, int]] | None:
    """Render Plan A · Esports Center-Axis Equipment Gold Clash banner above the Tab scoreboard.

    Visual grammar (v5 · aligned with docs/images/scoreboard.jpg):
      - Frameless left/right alpha-feathered dark obsidian veil framed by fine top & bottom gold rules.
      - Center top bar spotlight: large team equipment totals (`22.9k` ◀ `+3.1k` `19.8k`) + dual-color
        team gold proportion bar with 50% gold tick (zero filler header prose).
      - Strictly mirrored 5-row layout converging on a dedicated center axis that shows oversized
        19px Beaufort personal equipment values + normalized horizontal gold bars + per-lane diffs.
    """
    geo = tab_ranked_board_geometry(width, height)
    if geo is None or (not team_one and not team_two):
        return None
    from ranked_insights import format_gold_compact

    team_one = order_team_players_by_lane(team_one)
    team_two = order_team_players_by_lane(team_two)

    blue_golds = [_player_visible_gold(p, 'ORDER', item_gold) for p in team_one[:5]]
    red_golds = [_player_visible_gold(p, 'CHAOS', item_gold) for p in team_two[:5]]
    has_gold = bool(
        any(g is not None for g in blue_golds)
        or any(g is not None for g in red_golds)
        or (
            isinstance(item_gold, dict)
            and (
                item_gold.get('byChampionId')
                or item_gold.get('byTeamChampion')
                or item_gold.get('byTeamPosition')
                or item_gold.get('orderTotal')
                or item_gold.get('chaosTotal')
            )
        )
    )
    s = float(geo['scale'])
    img_w = int(geo['width'])
    img_h = int(geo['height'])

    def px(v: float) -> int:
        return round(v * s)

    wing_fade = int(geo['wingFade'])
    img = hx.render_feathered_banner(
        img_w,
        img_h,
        fade_x=wing_fade,
        fade_top=max(5, px(8)),
        rule_y_offset=max(3, px(4)),
    )
    draw = ImageDraw.Draw(img)

    safe_l = int(geo['safeLeft'])
    safe_r = int(geo['safeRight'])
    mid_x = img_w // 2
    axis_half = px(44)
    axis_l = mid_x - axis_half
    axis_r = mid_x + axis_half

    # --- Top Bar: Golden C-Position Team Equipment Gold Clash + Quiet Column Hints ---
    top_h = int(geo['topHeight'])
    team_num_sz = max(14, px(21.0))
    team_lbl_sz = max(10, px(12.8))
    diff_badge_sz = max(11, px(14.5))
    col_hint_sz = max(9, px(10.6))
    hint_col = (154, 160, 166, 178)

    sum_blue_g = sum(g for g in blue_golds if isinstance(g, int) and g > 0)
    sum_red_g = sum(g for g in red_golds if isinstance(g, int) and g > 0)
    raw_order_g = int(item_gold.get('orderTotal') or 0) if (has_gold and isinstance(item_gold, dict)) else 0
    raw_chaos_g = int(item_gold.get('chaosTotal') or 0) if (has_gold and isinstance(item_gold, dict)) else 0
    order_g = max(raw_order_g, sum_blue_g) if has_gold else 0
    chaos_g = max(raw_chaos_g, sum_red_g) if has_gold else 0

    if has_gold and (order_g > 0 or chaos_g > 0):
        tot_diff = order_g - chaos_g
        badge_cy = px(16.0)
        if tot_diff >= 200:
            diff_txt = _format_gold_diff_compact(tot_diff)
            badge_col = (128, 228, 218, 255) if tot_diff < 1500 else hx.SEM_GOLD_LEAD
            b_num_col = hx.SEM_GOLD_LEAD
            r_num_col = hx.ARCH_COOL_WHITE
            badge_w = _draw_centered_diff_with_arrow(
                draw, mid_x, badge_cy, diff_txt, diff_badge_sz, badge_col,
                direction='left', scale=s,
            )
        elif tot_diff <= -200:
            diff_txt = _format_gold_diff_compact(tot_diff)
            badge_col = (238, 128, 122, 255)
            b_num_col = hx.ARCH_COOL_WHITE
            r_num_col = (242, 152, 146, 255)
            badge_w = _draw_centered_diff_with_arrow(
                draw, mid_x, badge_cy, diff_txt, diff_badge_sz, badge_col,
                direction='right', scale=s,
            )
        else:
            badge_col = HEX_MUTED
            b_num_col = HEX_IVORY
            r_num_col = HEX_IVORY
            badge_w = hx.draw_mixed_text(
                draw, mid_x, badge_cy, '均势', diff_badge_sz, badge_col,
                bold=True, align='center', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
            )

        side_gap = max(px(54), round(badge_w / 2.0) + px(18))

        # Left (Blue): `蓝方` + oversized `22.9k`
        b_num_txt = format_gold_compact(order_g)
        b_num_x = mid_x - side_gap
        b_num_w = hx.draw_mixed_text(
            draw, b_num_x, badge_cy, b_num_txt, team_num_sz, b_num_col,
            bold=True, numeric_ascii=True, align='right',
            stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )
        hx.draw_mixed_text(
            draw, b_num_x - b_num_w - px(8), badge_cy + px(1), '蓝方', team_lbl_sz, HEX_BLUE,
            bold=True, align='right', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )

        # Right (Red): oversized `19.8k` + `红方`
        r_num_txt = format_gold_compact(chaos_g)
        r_num_x = mid_x + side_gap
        r_num_w = hx.draw_mixed_text(
            draw, r_num_x, badge_cy, r_num_txt, team_num_sz, r_num_col,
            bold=True, numeric_ascii=True, align='left',
            stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )
        hx.draw_mixed_text(
            draw, r_num_x + r_num_w + px(8), badge_cy + px(1), '红方', team_lbl_sz, HEX_RED,
            bold=True, align='left', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )

        # Dual-color team equipment proportion bar snugly beneath the clash readout (zero overlap with column hints)
        pbar_w = px(164)
        _draw_team_gold_progress_bar(img, mid_x - pbar_w // 2, px(34), pbar_w, max(3, px(4.5)), order_g, chaos_g)
        draw = ImageDraw.Draw(img)
    else:
        head_cy = px(20)
        hx.draw_mixed_text(draw, mid_x, head_cy, 'VS', max(12, px(15.0)), (*hx.GOLD_BRIGHT, 240),
                           bold=True, numeric_ascii=True, align='center')
        hx.draw_mixed_text(draw, mid_x - px(48), head_cy, '蓝方', max(11, px(14.0)), HEX_BLUE,
                           bold=True, align='right', stroke_width=1, stroke_fill=hx.TEXT_SHADOW)
        hx.draw_mixed_text(draw, mid_x + px(48), head_cy, '红方', max(11, px(14.0)), HEX_RED,
                           bold=True, align='left', stroke_width=1, stroke_fill=hx.TEXT_SHADOW)

    # Quiet subtle column headers on outer wings to decode denoised numeric columns at a glance
    hint_y = px(34)
    hx.draw_mixed_text(draw, safe_l + px(34), hint_y, '段位', col_hint_sz, hint_col)
    hx.draw_mixed_text(draw, safe_l + px(106), hint_y, '胜率', col_hint_sz, hint_col)
    hx.draw_mixed_text(draw, safe_l + px(184), hint_y, 'KDA · 英雄', col_hint_sz, hint_col)
    if has_gold:
        hx.draw_mixed_text(draw, mid_x - px(96), hint_y, '装备价值', col_hint_sz, (*hx.GOLD_ANTIQUE, 195), align='right')
        hx.draw_mixed_text(draw, mid_x + px(96), hint_y, '装备价值', col_hint_sz, (*hx.GOLD_ANTIQUE, 195), align='left')
    hx.draw_mixed_text(draw, safe_r - px(184), hint_y, 'KDA · 英雄', col_hint_sz, hint_col, align='right')
    hx.draw_mixed_text(draw, safe_r - px(106), hint_y, '胜率', col_hint_sz, hint_col, align='right')
    hx.draw_mixed_text(draw, safe_r - px(34), hint_y, '段位', col_hint_sz, hint_col, align='right')

    # Clean 1px header hairline separator
    hx.draw_arch_hline(img, safe_l - px(18), safe_r + px(18), top_h, color=hx.GOLD_ANTIQUE, alpha=105, feather=px(30))

    # Recessed center-axis vertical glass track spanning the 5 rows
    y0 = top_h + px(2)
    row_h = px(31)
    rows_bot = min(img_h - px(5), y0 + 5 * row_h)
    if has_gold:
        axis_bg = Image.new('RGBA', (axis_r - axis_l, max(1, rows_bot - y0)), (4, 10, 18, 86))
        img.alpha_composite(axis_bg, (axis_l, y0))
        hx.draw_arch_vline(img, axis_l, y0, rows_bot - 1, color=hx.ARCH_HAIRLINE, alpha=68, feather=px(8))
        hx.draw_arch_vline(img, axis_r, y0, rows_bot - 1, color=hx.ARCH_HAIRLINE, alpha=68, feather=px(8))
    else:
        hx.draw_arch_vline(img, mid_x, y0, rows_bot - 1, color=hx.ARCH_HAIRLINE, alpha=78, feather=px(10))
    draw = ImageDraw.Draw(img)

    # Pre-collect all 10 visible equipment gold values so personal bars normalize to the richest player
    all_golds: list[int] = [
        g for g in (*blue_golds, *red_golds)
        if has_gold and isinstance(g, int) and g > 0
    ]
    max_player_gold = max(all_golds) if all_golds else 1000

    # Typography sizes for the 5 mirrored rows
    tier_sz = max(10, px(13.0))
    wr_sz = max(11, px(14.0))
    sub_sz = max(9, px(11.6))
    kda_sz = max(10, px(12.5))
    streak_sz = max(9, px(12.0))
    gold_sz = max(13, px(19.0))
    axis_diff_sz = max(10, px(13.2))
    avatar_sz = max(18, px(26))
    ring_w = max(1, round(1.5 * s))
    max_bar_w = px(104)

    for idx in range(5):
        ry = y0 + idx * row_h
        cy = ry + row_h / 2.0
        p_blue = team_one[idx] if idx < len(team_one) else None
        p_red = team_two[idx] if idx < len(team_two) else None

        # Ultra-faint horizontal row hairline
        if idx > 0:
            hx.draw_arch_hline(img, safe_l + px(30), axis_l - px(4), ry, color=(132, 120, 94), alpha=42, feather=px(14))
            hx.draw_arch_hline(img, axis_r + px(4), safe_r - px(30), ry, color=(132, 120, 94), alpha=42, feather=px(14))
            draw = ImageDraw.Draw(img)

        # --- BLUE SIDE (Left -> Right converging toward center axis) ---
        blue_g: int | None = None
        opp_for_blue = p_red if p_red is not None else (_find_lane_opponent(p_blue, team_two, idx) if p_blue is not None else None)
        opp_blue_g = _player_visible_gold(opp_for_blue, 'CHAOS', item_gold) if has_gold else None

        if p_blue is not None:
            is_self = bool(p_blue.get('isSelf'))
            if is_self:
                _draw_self_row_wash(img, safe_l - px(4), ry + px(2), (axis_l - safe_l) + px(2), row_h - px(4))
                draw = ImageDraw.Draw(img)

            cid = p_blue.get('championId')
            ax = safe_l + px(2)
            ay = ry + (row_h - avatar_sz) // 2
            hx.composite_metallic_circle(
                img, ax, ay, avatar_sz, _circle_portrait(cid, avatar_sz) if cid else None,
                preset='self' if is_self else 'ally', ring_width=ring_w,
            )
            draw = ImageDraw.Draw(img)

            # Personal equipment gold bar + oversized Beaufort numeral (ALWAYS shown even if stats hidden!)
            if has_gold:
                blue_g = _player_visible_gold(p_blue, 'ORDER', item_gold)
                if isinstance(blue_g, int) and blue_g > 0:
                    bar_len = max(px(14), round(max_bar_w * (blue_g / float(max_player_gold))))
                    leads = (opp_blue_g is not None and blue_g >= opp_blue_g + 300)
                    bar_rgb = (212, 178, 96) if leads else (72, 152, 174)
                    _draw_axis_gold_bar(
                        img, axis_l - px(2), ry + px(4), row_h - px(8), bar_len,
                        grow_left=True, rgb=bar_rgb, max_alpha=76 if leads else 54,
                    )
                    draw = ImageDraw.Draw(img)
                g_txt = format_gold_compact(blue_g) if blue_g is not None else '—'
                hx.draw_mixed_text(
                    draw, axis_l - px(9), cy, g_txt, gold_sz, _gold_value_color(blue_g, opp_blue_g),
                    bold=True, numeric_ascii=True, align='right',
                    stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
                )

            tier_x = safe_l + px(34)
            if p_blue.get('status') != 'ok':
                blue_placeholder = '人机' if (p_blue.get('isBot') or p_blue.get('status') == 'bot') else '隐藏/暂无'
                hx.draw_mixed_text(
                    draw, tier_x, cy, blue_placeholder, tier_sz, (148, 152, 158, 210),
                    bold=False, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
                )
            else:
                # 1. Compact Tier
                hx.draw_mixed_text(
                    draw, tier_x, cy, _format_tab_tier(p_blue), tier_sz, tier_color(p_blue),
                    bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
                )
                # 2. Winrate + (games)
                wr, games_n, is_recent = resolve_display_winrate(p_blue)
                wr_x = safe_l + px(106)
                wr_end_x = float(wr_x + px(48))
                if wr is not None:
                    w_adv = hx.draw_mixed_text(
                        draw, wr_x, cy, f'{wr * 100:.0f}%', wr_sz, wr_color(wr),
                        bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
                    )
                    wr_end_x = wr_x + w_adv
                    if games_n > 0:
                        games_txt = f'(近{games_n}场)' if is_recent else f'({games_n}场)'
                        g_adv = hx.draw_mixed_text(
                            draw, wr_x + w_adv + px(3), cy + px(0.5), games_txt, sub_sz, HEX_MUTED,
                            bold=False, numeric_ascii=True,
                        )
                        wr_end_x = wr_x + w_adv + px(3) + g_adv
                else:
                    hx.draw_mixed_text(draw, wr_x, cy, '—', tier_sz, HEX_MUTED)

                # 3. Denoised KDA · Champ WR/games (zero redundant `KDA` / `英雄` labels!)
                kda = p_blue.get('kda')
                champ_g = int(p_blue.get('champGames') or 0)
                champ_wr = p_blue.get('champWinRate')
                meta_parts: list[str] = []
                if isinstance(kda, (int, float)):
                    meta_parts.append(f'{kda:.1f}')
                if champ_g > 0 and isinstance(champ_wr, (int, float)):
                    meta_parts.append(f'{champ_wr * 100:.0f}%/{champ_g}')
                meta_x = max(float(safe_l + px(184)), wr_end_x + px(6))
                meta_end_x = wr_end_x
                if meta_parts:
                    meta_w = hx.draw_mixed_text(
                        draw, meta_x, cy, ' · '.join(meta_parts), kda_sz, hx.TEXT_SECONDARY,
                        bold=False, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
                    )
                    meta_end_x = meta_x + meta_w

                # 4. Tag Channel: Premade Pill + prioritized micro-badges + optional streak (collision-guarded)
                tag_anchor_x = (axis_l - px(108)) if has_gold else (mid_x - px(14))
                avail_tag_w = max(0.0, tag_anchor_x - (meta_end_x + px(7)))
                _draw_tab_tag_channel(
                    img,
                    anchor_x=tag_anchor_x,
                    cy=cy,
                    avail_width=avail_tag_w,
                    align_right=True,
                    premade_label=str(p_blue.get('premadeLabel') or ''),
                    premade_gid=p_blue.get('premadeGroupId'),
                    micro_badges=select_player_micro_badges(p_blue, max_badges=2),
                    streak_tag=str(p_blue.get('streakTag') or ''),
                    scale=s,
                )
                draw = ImageDraw.Draw(img)

        # --- RED SIDE (Exact Mirror: Center Axis -> Right) ---
        red_g: int | None = None
        opp_for_red = p_blue if p_blue is not None else (_find_lane_opponent(p_red, team_one, idx) if p_red is not None else None)
        opp_red_g = _player_visible_gold(opp_for_red, 'ORDER', item_gold) if has_gold else None

        if p_red is not None:
            is_self = bool(p_red.get('isSelf'))
            if is_self:
                _draw_self_row_wash(img, axis_r + px(2), ry + px(2), (safe_r - axis_r) + px(2), row_h - px(4),
                                    anchor_right=True)
                draw = ImageDraw.Draw(img)

            cid = p_red.get('championId')
            ax = safe_r - px(2) - avatar_sz
            ay = ry + (row_h - avatar_sz) // 2
            hx.composite_metallic_circle(
                img, ax, ay, avatar_sz, _circle_portrait(cid, avatar_sz) if cid else None,
                preset='self' if is_self else 'enemy', ring_width=ring_w,
            )
            draw = ImageDraw.Draw(img)

            # Personal equipment gold bar (growing rightward from center axis) + oversized Beaufort numeral
            if has_gold:
                red_g = _player_visible_gold(p_red, 'CHAOS', item_gold)
                if isinstance(red_g, int) and red_g > 0:
                    bar_len = max(px(14), round(max_bar_w * (red_g / float(max_player_gold))))
                    leads = (opp_red_g is not None and red_g >= opp_red_g + 300)
                    bar_rgb = (212, 178, 96) if leads else (188, 92, 90)
                    _draw_axis_gold_bar(
                        img, axis_r + px(2), ry + px(4), row_h - px(8), bar_len,
                        grow_left=False, rgb=bar_rgb, max_alpha=76 if leads else 54,
                    )
                    draw = ImageDraw.Draw(img)
                g_txt = format_gold_compact(red_g) if red_g is not None else '—'
                hx.draw_mixed_text(
                    draw, axis_r + px(9), cy, g_txt, gold_sz, _gold_value_color(red_g, opp_red_g),
                    bold=True, numeric_ascii=True, align='left',
                    stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
                )

            tier_rx = safe_r - px(34)
            if p_red.get('status') != 'ok':
                red_placeholder = '人机' if (p_red.get('isBot') or p_red.get('status') == 'bot') else '隐藏/暂无'
                hx.draw_mixed_text(
                    draw, tier_rx, cy, red_placeholder, tier_sz, (148, 152, 158, 210),
                    bold=False, align='right', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
                )
            else:
                # 1. Compact Tier (right-aligned)
                hx.draw_mixed_text(
                    draw, tier_rx, cy, _format_tab_tier(p_red), tier_sz, tier_color(p_red),
                    bold=True, numeric_ascii=True, align='right', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
                )
                # 2. Winrate + (games) (mirrored, right-aligned to `safe_r - 106`)
                wr, games_n, is_recent = resolve_display_winrate(p_red)
                wr_rx = safe_r - px(106)
                wr_left_x = float(wr_rx - px(48))
                if wr is not None:
                    g_adv = 0.0
                    if games_n > 0:
                        games_txt = f'(近{games_n}场)' if is_recent else f'({games_n}场)'
                        g_adv = hx.draw_mixed_text(
                            draw, wr_rx, cy + px(0.5), games_txt, sub_sz, HEX_MUTED,
                            bold=False, numeric_ascii=True, align='right',
                        ) + px(3)
                    w_adv = hx.draw_mixed_text(
                        draw, wr_rx - g_adv, cy, f'{wr * 100:.0f}%', wr_sz, wr_color(wr),
                        bold=True, numeric_ascii=True, align='right', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
                    )
                    wr_left_x = wr_rx - g_adv - w_adv
                else:
                    hx.draw_mixed_text(draw, wr_rx, cy, '—', tier_sz, HEX_MUTED, align='right')

                # 3. Denoised KDA · Champ WR/games (right-aligned)
                kda = p_red.get('kda')
                champ_g = int(p_red.get('champGames') or 0)
                champ_wr = p_red.get('champWinRate')
                meta_parts = []
                if isinstance(kda, (int, float)):
                    meta_parts.append(f'{kda:.1f}')
                if champ_g > 0 and isinstance(champ_wr, (int, float)):
                    meta_parts.append(f'{champ_wr * 100:.0f}%/{champ_g}')
                meta_rx = min(float(safe_r - px(184)), wr_left_x - px(6))
                meta_left_x = wr_left_x
                if meta_parts:
                    meta_w = hx.draw_mixed_text(
                        draw, meta_rx, cy, ' · '.join(meta_parts), kda_sz, hx.TEXT_SECONDARY,
                        bold=False, numeric_ascii=True, align='right', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
                    )
                    meta_left_x = meta_rx - meta_w

                # 4. Tag Channel: Premade Pill + prioritized micro-badges + optional streak (mirrored, collision-guarded)
                tag_anchor_x = (axis_r + px(108)) if has_gold else (mid_x + px(14))
                avail_tag_w = max(0.0, (meta_left_x - px(7)) - tag_anchor_x)
                _draw_tab_tag_channel(
                    img,
                    anchor_x=tag_anchor_x,
                    cy=cy,
                    avail_width=avail_tag_w,
                    align_right=False,
                    premade_label=str(p_red.get('premadeLabel') or ''),
                    premade_gid=p_red.get('premadeGroupId'),
                    micro_badges=select_player_micro_badges(p_red, max_badges=2),
                    streak_tag=str(p_red.get('streakTag') or ''),
                    scale=s,
                )
                draw = ImageDraw.Draw(img)

        # --- CENTER AXIS: Per-Lane Equipment Gold Diff (`◀ +1.2k` / `+0.4k ▶` / `—`) ---
        if has_gold and blue_g is not None and red_g is not None:
            # Both teams are canonically lane-ordered, so row `idx` always pairs left vs right consistently.
            lane_diff = blue_g - red_g
            if lane_diff >= 200:
                strong = lane_diff >= 1000
                d_txt = _format_gold_diff_compact(lane_diff)
                d_col = hx.SEM_GOLD_LEAD if strong else (126, 224, 214, 255)
                _draw_centered_diff_with_arrow(
                    draw, mid_x, cy, d_txt, axis_diff_sz + (1 if strong else 0), d_col,
                    direction='left', scale=s * 0.92,
                )
            elif lane_diff <= -200:
                strong = lane_diff <= -1000
                d_txt = _format_gold_diff_compact(lane_diff)
                d_col = (242, 132, 126, 255) if strong else (222, 124, 118, 245)
                _draw_centered_diff_with_arrow(
                    draw, mid_x, cy, d_txt, axis_diff_sz + (1 if strong else 0), d_col,
                    direction='right', scale=s * 0.92,
                )
            else:
                hx.draw_mixed_text(draw, mid_x, cy, '—', axis_diff_sz, (132, 136, 140, 175), align='center')

    anchor_x = int(geo['anchorX'])
    anchor_y = int(geo['anchorY'])
    return img, (anchor_x, anchor_y)


def _render_stopwatch_backdrop(
    width: int,
    height: int,
    *,
    dock_side: str,
    fade_outer: int,
    fade_top: int,
    rule_y_offset: int,
) -> Image.Image:
    """Deep obsidian feathered companion backdrop harmonized with the v5/v6 Tab banner."""
    w = max(24, int(width))
    h = max(32, int(height))
    y = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    x = np.arange(w, dtype=np.float32)[None, :]

    top_rgb = np.array((8.0, 17.0, 30.0), dtype=np.float32)
    bot_rgb = np.array((4.0, 10.0, 19.0), dtype=np.float32)
    rgb = top_rgb[None, None, :] + (bot_rgb - top_rgb)[None, None, :] * y[:, :, None]

    # Soft horizontal feather on the outer edge away from the Tab banner; crisp inner seam.
    fo = max(6.0, float(fade_outer))
    if dock_side == 'left':
        u_out = np.clip(x / fo, 0.0, 1.0)
        u_in = np.clip(((w - 1) - x) / 3.0, 0.0, 1.0)
    else:
        u_out = np.clip(((w - 1) - x) / fo, 0.0, 1.0)
        u_in = np.clip(x / 3.0, 0.0, 1.0)
    fade_x = (u_out * u_out * (3.0 - 2.0 * u_out)) * (0.86 + 0.14 * u_in)

    ft = max(3.0, float(fade_top))
    y_px = np.arange(h, dtype=np.float32)[:, None]
    u_top = np.clip(y_px / ft, 0.0, 1.0)
    fade_v = 0.50 + 0.50 * (u_top * u_top * (3.0 - 2.0 * u_top))
    u_bot = np.clip(((h - 1) - y_px) / max(3.0, float(rule_y_offset)), 0.0, 1.0)
    fade_b = 0.72 + 0.28 * u_bot

    alpha = fade_x * fade_v * fade_b * 230.0
    rgba = np.empty((h, w, 4), dtype=np.uint8)
    rgba[:, :, :3] = np.rint(np.clip(rgb, 0, 255)).astype(np.uint8)
    rgba[:, :, 3] = np.rint(np.clip(alpha, 0, 255)).astype(np.uint8)
    img = Image.fromarray(rgba, mode='RGBA')

    # Matching top & bottom ultra-fine antique-gold rules aligned with Tab banner
    rule_y_top = max(1, min(h - 3, int(rule_y_offset)))
    rule_y_bot = max(rule_y_top + 4, h - max(2, int(rule_y_offset)))
    feather_h = max(6, int(fade_outer))
    hx.draw_arch_hline(img, 2, w - 3, rule_y_top, color=hx.GOLD_ANTIQUE, alpha=125, feather=feather_h)
    hx.draw_arch_hline(img, 2, w - 3, rule_y_bot, color=hx.GOLD_ANTIQUE, alpha=165, feather=feather_h)

    # Subtle inner vertical antique-gold hairline separating enemy avatars from [D][F][R] strip
    seam_x = (w - 2) if dock_side == 'left' else 1
    hx.draw_arch_vline(img, seam_x, rule_y_top + 2, rule_y_bot - 2, color=hx.GOLD_ANTIQUE, alpha=95, feather=10)
    return img


def _render_r_badge(size: int, *, active: bool = True, urgent: bool = False, hovered: bool = False) -> Image.Image:
    """Render a crisp Hextech dark-gold geometric 'R' emblem (far cleaner than shrunk 25px skill art)."""
    sz = max(14, int(size))
    tile = Image.new('RGBA', (sz, sz), (0, 0, 0, 0))
    y = np.linspace(0.0, 1.0, sz, dtype=np.float32)[:, None]
    top_rgb = np.array((24.0, 30.0, 40.0) if active else (10.0, 15.0, 24.0), dtype=np.float32)
    bot_rgb = np.array((10.0, 14.0, 22.0) if active else (6.0, 10.0, 16.0), dtype=np.float32)
    rgb = top_rgb[None, None, :] + (bot_rgb - top_rgb)[None, None, :] * y[:, :, None]
    arr = np.empty((sz, sz, 4), dtype=np.uint8)
    arr[:, :, :3] = np.rint(np.clip(rgb, 0, 255)).astype(np.uint8)
    arr[:, :, 3] = 244 if active else 175
    tile = Image.fromarray(arr, mode='RGBA')

    draw = ImageDraw.Draw(tile)
    # Subtle inner metallic corner ticks for Hextech medallion feel
    if active and sz >= 18:
        tick_col = (224, 192, 120, 115) if hovered else (164, 132, 72, 92)
        draw.line((2, 2, 5, 2), fill=tick_col, width=1)
        draw.line((2, 2, 2, 5), fill=tick_col, width=1)
        draw.line((sz - 6, sz - 3, sz - 3, sz - 3), fill=tick_col, width=1)
        draw.line((sz - 3, sz - 6, sz - 3, sz - 3), fill=tick_col, width=1)

    if active:
        r_col = (248, 228, 168, 255) if hovered else ((255, 206, 98, 255) if urgent else (228, 198, 128, 255))
        r_sz = max(10, round(sz * 0.56))
        hx.draw_mixed_text(
            draw, sz / 2.0, sz / 2.0, 'R', r_sz, r_col,
            bold=True, numeric_ascii=True, align='center',
            stroke_width=1, stroke_fill=(4, 8, 14, 235),
        )
    return tile


def render_tab_stopwatch_strip(
    enemy_rows: list[dict[str, Any]],
    width: int,
    height: int,
    *,
    dock_side: str = 'right',
    hover_action: str | None = None,
) -> tuple[Image.Image, tuple[int, int], dict[str, tuple[int, int, int, int]]] | None:
    """Render the narrow non-activating enemy `[D][F][R]` manual stopwatch companion strip.

    Aligns 1:1 with the 5 enemy rows of `render_tab_ranked_board`, docking immediately outside
    the enemy side (`right` when local player is Blue, `left` when local player is Red).
    Returns `(image, (anchor_x, anchor_y), hotspots)` where `hotspots` contains ONLY clickable buttons.
    """
    from ranked_spell_stopwatch import SLOTS, load_spell_icon

    geo = tab_ranked_board_geometry(width, height)
    if geo is None or not enemy_rows or not any(isinstance(r, dict) and r.get('championId') for r in enemy_rows):
        return None

    s = float(geo['scale'])
    img_h = int(geo['height'])
    top_h = int(geo['topHeight'])
    y0 = int(geo['rowStartY'])
    row_h = int(geo['rowHeight'])

    def px(v: float) -> int:
        return round(v * s)

    side = 'left' if dock_side == 'left' else 'right'
    logical_strip_w = 104
    panel_w = max(76, px(logical_strip_w))
    btn_sz = max(16, px(25))
    btn_gap = max(2, px(4))
    group_w = 3 * btn_sz + 2 * btn_gap
    if panel_w < group_w + px(16):
        panel_w = group_w + px(16)

    img = _render_stopwatch_backdrop(
        panel_w,
        img_h,
        dock_side=side,
        fade_outer=max(6, px(9)),
        fade_top=max(5, px(8)),
        rule_y_offset=max(3, px(4)),
    )
    draw = ImageDraw.Draw(img)

    # Top column hint aligned with Tab column headers (`hint_y = px(34)`)
    hint_sz = max(9, px(10.5))
    hint_y = px(34)
    # Center the 3 buttons closer to the inner Tab seam so outer feather stays outside all buttons
    inner_pad = max(5, px(8))
    if side == 'left':
        x_start = max(4, panel_w - inner_pad - group_w)
    else:
        x_start = inner_pad
    group_cx = x_start + group_w / 2.0
    hx.draw_mixed_text(
        draw, group_cx, hint_y, '手点计时', hint_sz, (*hx.GOLD_ANTIQUE, 212),
        bold=False, align='center', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )
    hx.draw_arch_hline(img, 4, panel_w - 5, top_h, color=hx.GOLD_ANTIQUE, alpha=105, feather=max(6, px(10)))
    draw = ImageDraw.Draw(img)

    hotspots: dict[str, tuple[int, int, int, int]] = {}
    cd_font_sz = max(10, px(12.2))
    cd_small_sz = max(9, px(10.6))
    dim_font_sz = max(8, px(9.5))

    for idx in range(5):
        ry = y0 + idx * row_h
        if idx > 0:
            hx.draw_arch_hline(img, 6, panel_w - 7, ry, color=(132, 120, 94), alpha=40, feather=max(4, px(8)))
            draw = ImageDraw.Draw(img)

        row = enemy_rows[idx] if idx < len(enemy_rows) else None
        if not isinstance(row, dict) or not row.get('championId'):
            continue
        slots_map = row.get('slots') or {}
        by = ry + (row_h - btn_sz) // 2

        for s_idx, slot_name in enumerate(SLOTS):
            bx = x_start + s_idx * (btn_sz + btn_gap)
            spec = slots_map.get(slot_name) if isinstance(slots_map, dict) else None
            if not isinstance(spec, dict):
                spec = {'slot': slot_name, 'clickable': False, 'status': 'empty', 'disabledLabel': ''}

            action_name = f'timer:{idx}:{slot_name}'
            clickable = bool(spec.get('clickable'))
            running = bool(spec.get('running')) and clickable
            urgent = bool(spec.get('urgent')) and running
            hovered = clickable and (hover_action == action_name)

            if clickable:
                hotspots[action_name] = (bx, by, bx + btn_sz, by + btn_sz)

            inner_sz = max(8, btn_sz - 2)
            if not clickable:
                # Disabled pre-6 or form-swap R / empty slot: low-contrast, non-clickable
                draw.rectangle((bx, by, bx + btn_sz - 1, by + btn_sz - 1),
                               fill=(8, 14, 24, 214), outline=(74, 78, 86, 165), width=1)
                lbl = str(spec.get('disabledLabel') or '—')
                if lbl:
                    hx.draw_mixed_text(
                        draw, bx + btn_sz / 2.0, by + btn_sz / 2.0, lbl, dim_font_sz,
                        (142, 146, 154, 210), bold=False, align='center',
                    )
                continue

            # Base button face: official 64x64 spell icon for D/F, geometric Hextech 'R' badge for R.
            if slot_name in ('D', 'F'):
                spell_id = spec.get('spellId')
                icon = load_spell_icon(spell_id, inner_sz)
                if icon is not None:
                    draw.rectangle((bx, by, bx + btn_sz - 1, by + btn_sz - 1), fill=(5, 10, 18, 242))
                    img.alpha_composite(icon, (bx + 1, by + 1))
                else:
                    draw.rectangle((bx, by, bx + btn_sz - 1, by + btn_sz - 1), fill=(16, 26, 40, 242))
                    hx.draw_mixed_text(
                        ImageDraw.Draw(img), bx + btn_sz / 2.0, by + btn_sz / 2.0, slot_name,
                        max(10, px(12)), (222, 198, 138, 245), bold=True, numeric_ascii=True, align='center',
                    )
            else:
                r_tile = _render_r_badge(inner_sz, active=True, urgent=urgent, hovered=hovered)
                img.alpha_composite(r_tile, (bx + 1, by + 1))

            # Running countdown state: darken base icon + centered bold remaining seconds + 2px bottom progress bar
            if running:
                veil = Image.new('RGBA', (inner_sz, inner_sz), (4, 8, 14, 182))
                img.alpha_composite(veil, (bx + 1, by + 1))
                draw = ImageDraw.Draw(img)

                disp_sec = max(1, int(spec.get('displaySec') or 1))
                sec_text = str(disp_sec)
                # Slightly tighten 3-digit numbers so they sit cleanly inside 25px without touching borders.
                num_sz = cd_small_sz if len(sec_text) >= 3 else cd_font_sz
                num_col = (255, 206, 92, 255) if urgent else (246, 238, 222, 255)
                hx.draw_mixed_text(
                    draw, bx + btn_sz / 2.0, by + btn_sz / 2.0 - 1.0, sec_text, num_sz, num_col,
                    bold=True, numeric_ascii=True, align='center',
                    stroke_width=1, stroke_fill=(2, 5, 10, 248),
                )

                # 2px dynamic progress bar along bottom edge of button
                bar_h = max(2, px(2.0))
                bar_y0 = by + btn_sz - 1 - bar_h
                bar_y1 = by + btn_sz - 2
                draw.rectangle((bx + 1, bar_y0, bx + btn_sz - 2, bar_y1), fill=(14, 20, 30, 225))
                prog = max(0.0, min(1.0, float(spec.get('progress') or 0.0)))
                fill_w = max(1, round(inner_sz * prog))
                bar_col = (255, 196, 76, 250) if urgent else (216, 182, 104, 242)
                draw.rectangle((bx + 1, bar_y0, bx + fill_w, bar_y1), fill=bar_col)
            else:
                draw = ImageDraw.Draw(img)

            # Frame outline: warm gilded highlight on hover, amber glow on urgent, refined antique gold otherwise
            if hovered:
                border_col = (248, 222, 144, 255)
                # Crisp 1px warm-gold frame + subtle inner top catchlight
                draw.rectangle((bx, by, bx + btn_sz - 1, by + btn_sz - 1), outline=border_col, width=1)
                glow_veil = Image.new('RGBA', (inner_sz, inner_sz), (242, 212, 132, 34))
                img.alpha_composite(glow_veil, (bx + 1, by + 1))
                draw = ImageDraw.Draw(img)
            elif urgent:
                draw.rectangle((bx, by, bx + btn_sz - 1, by + btn_sz - 1), outline=(238, 178, 70, 248), width=1)
            elif running:
                draw.rectangle((bx, by, bx + btn_sz - 1, by + btn_sz - 1), outline=(176, 144, 80, 238), width=1)
            else:
                draw.rectangle((bx, by, bx + btn_sz - 1, by + btn_sz - 1), outline=(146, 118, 66, 222), width=1)

    # Dock flush outside the enemy side of the Tab banner without overlapping enemy portraits
    anchor_x = int(geo['anchorX'])
    anchor_y = int(geo['anchorY'])
    safe_l = int(geo['safeLeft'])
    safe_r = int(geo['safeRight'])
    gutter = px(10)
    if side == 'left':
        strip_x = anchor_x + safe_l - gutter - panel_w
    else:
        strip_x = anchor_x + safe_r + gutter
    strip_x = max(4, min(width - panel_w - 4, strip_x))

    return img, (strip_x, anchor_y), hotspots
