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
_LOAD_HIDDEN_INK = (196, 190, 178, 248)
_LOAD_META_INK = (204, 195, 174, 248)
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
LOADING_LAYOUT_VERSION = 'v13-above-name'
LOAD_CENTERS = (730, 1322, 1915, 2505, 3097)
LOAD_ROW_TOPS = (885, 1932)
LOAD_READOUT_OFFSET = 158
LOAD_READOUT_WIDTH = 168
LOAD_LINE1_MAX_WIDTH = 160
LOAD_LINE2_MAX_WIDTH = 162
LOAD_READOUT_HEIGHT = 74
# Measured 4K loading card frame bounds (504x918 card; card top = LOAD_ROW_TOPS[s] - 747).
# Band sits strictly at 58%~70% of card height with ~5.2% left/right inset:
#   - strictly below 15%~55% splash art portrait/face area
#   - strictly above 72%~78% champion/skin name
#   - strictly above 79%~88% keystone+secondary runes / summoner icon / summoner spells bar
#   - strictly above 89%~98% summoner name / loading progress bar
LOAD_CARD_WIDTH = 504
LOAD_CARD_HEIGHT = 918
LOAD_CARD_TOPS = (138, 1185)
LOAD_BAND_INSET_X = 26
LOAD_BAND_WIDTH = LOAD_CARD_WIDTH - 2 * LOAD_BAND_INSET_X  # 452px (~2.69x legacy left-of-portrait width)
LOAD_BAND_TOP_RATIO = 0.58
LOAD_BAND_BOT_RATIO = 0.70
LOAD_BAND_TOP_OFFSET = round(LOAD_CARD_HEIGHT * LOAD_BAND_TOP_RATIO)  # 532px in 4K
LOAD_BAND_BOT_OFFSET = round(LOAD_CARD_HEIGHT * LOAD_BAND_BOT_RATIO)  # 642px in 4K
LOAD_BAND_HEIGHT = LOAD_BAND_BOT_OFFSET - LOAD_BAND_TOP_OFFSET        # 110px in 4K (55px @1080p)
LOAD_HIDDEN_BAND_HEIGHT = 56  # Single-line sleek strip flush to 70% baseline (63.9%~70.0%, 28px @1080p)
LOAD_CHAMP_NAME_TOP_RATIO = 0.72
LOAD_RUNE_BAR_TOP_RATIO = 0.79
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


def loading_slot_rects(width: int, height: int, side_index: int) -> list[dict[str, Any]]:
    """Compute exact per-card native geometry & above-name ranked band rects for one 5-card row.

    Handles standard 16:9 (1280x720..3840x2160), 21:9 ultrawide (2560x1080 centered horizontally),
    and 16:10 (1920x1200 centered vertically) via identical aspect-fit origins as League's loading grid.
    """
    if side_index not in (0, 1) or width < 800 or height < 600:
        return []
    scale = min(width / 3840.0, height / 2160.0)
    left_origin = (width - 3840.0 * scale) / 2.0
    top_origin = (height - 2160.0 * scale) / 2.0
    card_top_4k = LOAD_CARD_TOPS[side_index]

    card_t = round(top_origin + card_top_4k * scale)
    card_b = round(top_origin + (card_top_4k + LOAD_CARD_HEIGHT) * scale)
    band_t = round(top_origin + (card_top_4k + LOAD_BAND_TOP_OFFSET) * scale)
    band_b = round(top_origin + (card_top_4k + LOAD_BAND_BOT_OFFSET) * scale)
    hidden_h = max(16, round(LOAD_HIDDEN_BAND_HEIGHT * scale))
    hidden_t = max(band_t, band_b - hidden_h)
    champ_name_top = round(top_origin + (card_top_4k + LOAD_CARD_HEIGHT * LOAD_CHAMP_NAME_TOP_RATIO) * scale)
    rune_bar_top = round(top_origin + (card_top_4k + LOAD_CARD_HEIGHT * LOAD_RUNE_BAR_TOP_RATIO) * scale)

    half_card = (LOAD_CARD_WIDTH / 2.0) * scale
    half_band = (LOAD_BAND_WIDTH / 2.0) * scale

    slots: list[dict[str, Any]] = []
    for idx, cx_4k in enumerate(LOAD_CENTERS):
        cx = left_origin + cx_4k * scale
        card_l = round(cx - half_card)
        card_r = round(cx + half_card)
        band_l = round(cx - half_band)
        band_r = round(cx + half_band)
        slots.append({
            'slot': idx,
            'scale': scale,
            'card': (card_l, card_t, card_r, card_b),
            'band': (band_l, band_t, band_r, band_b),
            'hiddenBand': (band_l, hidden_t, band_r, band_b),
            'champNameTop': champ_name_top,
            'runeBarTop': rune_bar_top,
        })
    return slots


def _format_loading_tier_with_lp(player: dict[str, Any] | None) -> str:
    """Format full Chinese tier + LP for wide above-name loading band (e.g. '翡翠I 62LP', '大师 145LP')."""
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
                return f'{zh}{div} {lp}LP'
            return f'{zh}{div}'
    raw = str(player.get('tierLabel') or '未定级').strip()
    return raw or '未定级'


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


_CANONICAL_LANES_TUPLE = ('top', 'jungle', 'middle', 'bottom', 'utility')


def align_team_to_canonical_slots(
    players: list[dict[str, Any] | None],
    *,
    lane_map: dict[int, str] | None = None,
) -> list[dict[str, Any] | None]:
    """Shared 5-slot canonical lane aligner (`top, jungle, middle, bottom, utility`) for Tab, Loading, and Stopwatch.

    Guarantees:
      - Players with known canonical lanes ALWAYS land in their exact canonical slot (`0..4`).
      - When 4 players have known lanes and 1 player has an empty/unknown lane (e.g. hidden/streamer-mode
        Top laner), that 5th player is automatically placed into the sole empty canonical slot (`top`)
        instead of sinking to index 4 and shifting the other 4 lanes!
      - When a team truly has fewer than 5 players (e.g. 4v5 missing Top), empty canonical slots remain
        `None` so the remaining 4 lanes stay 100% aligned with the opposing team / physical loading cards.
      - Never mutates caller dicts.
    """
    raw = list(players or ())[:5]
    if not raw:
        return [None, None, None, None, None]

    valid: list[tuple[int, dict[str, Any]]] = [
        (idx, p) for idx, p in enumerate(raw) if isinstance(p, dict)
    ]
    if not valid:
        return [None, None, None, None, None]

    def _eff_lane(p: dict[str, Any]) -> str | None:
        cid = p.get('championId')
        if isinstance(lane_map, dict) and type(cid) is int and cid > 0:
            mapped = _normalize_pos(lane_map.get(cid))
            if mapped is not None:
                return mapped
        return _normalize_pos(p.get('position'))

    lanes_of = [(idx, p, _eff_lane(p)) for idx, p in valid]
    has_any_lane = any(ln is not None for _, _, ln in lanes_of)
    if not has_any_lane:
        slots: list[dict[str, Any] | None] = [None, None, None, None, None]
        if len(raw) == 5 and any(item is None for item in raw):
            for idx, p in valid:
                slots[idx] = p
        else:
            for out_idx, (_, p) in enumerate(valid):
                slots[out_idx] = p
        return slots

    slots = [None, None, None, None, None]
    unassigned: list[tuple[int, dict[str, Any]]] = []
    for orig_idx, p, ln in lanes_of:
        if ln in _LANE_ORDER:
            s_idx = _LANE_ORDER[ln]
            if slots[s_idx] is None:
                slots[s_idx] = p
            else:
                unassigned.append((orig_idx, p))
        else:
            unassigned.append((orig_idx, p))

    if unassigned:
        empty_indices = [i for i in range(5) if slots[i] is None]
        # Sole unknown-lane player + sole empty canonical slot -> deduce exact missing lane (e.g. hidden Top!).
        if len(unassigned) == 1 and len(empty_indices) == 1:
            target_idx = empty_indices[0]
            _, player = unassigned[0]
            if not _normalize_pos(player.get('position')):
                player = {**player, 'position': _CANONICAL_LANES_TUPLE[target_idx]}
            slots[target_idx] = player
        else:
            remaining: list[tuple[int, dict[str, Any]]] = []
            # If the input was already a 5-slot list with explicit None gaps, respect preserved empty index first.
            preserve_idx = len(raw) == 5 and any(item is None for item in raw)
            if preserve_idx:
                for orig_idx, player in unassigned:
                    if orig_idx in empty_indices:
                        slots[orig_idx] = player
                        empty_indices.remove(orig_idx)
                    else:
                        remaining.append((orig_idx, player))
            else:
                remaining = list(unassigned)
            for (_, player), target_idx in zip(remaining, empty_indices):
                slots[target_idx] = player

    return slots


def order_loading_team_players(
    players: list[dict[str, Any] | None],
    *,
    card_row: list[int | None] | None = None,
    lane_map: dict[int, str] | None = None,
) -> list[dict[str, Any] | None]:
    """Order 5 team players to match physical loading-screen columns (shared 5-slot canonical aligner)."""
    raw = list(players or ())[:5]
    valid = [p for p in raw if isinstance(p, dict)]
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

    # Single-player Practice Tool / Custom (no canonical opponent row): keep at slot 0 unless explicitly slot-padded.
    if len(valid) == 1 and not (len(raw) == 5 and any(item is None for item in raw)):
        return [valid[0]]

    aligned = align_team_to_canonical_slots(raw, lane_map=lane_map)
    return aligned if any(item is not None for item in aligned) else []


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


def _render_loading_band_plate(
    width: int,
    height: int,
    side_index: int,
    *,
    is_self: bool = False,
    is_hidden: bool = False,
    scale: float = 0.5,
) -> Image.Image:
    """Render one translucent obsidian-black + antique-gold glass horizontal band for a loading card."""
    w = max(8, int(width))
    h = max(8, int(height))

    y_t = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    if is_hidden:
        top_rgb, bot_rgb = (6.0, 10.0, 16.0), (5.0, 8.0, 13.0)
        a_top, a_bot = 204.0, 216.0
    elif is_self:
        top_rgb, bot_rgb = (20.0, 23.0, 22.0), (10.0, 13.0, 17.0)
        a_top, a_bot = 214.0, 226.0
    else:
        top_rgb, bot_rgb = (7.0, 12.0, 20.0), (5.0, 8.0, 14.0)
        a_top, a_bot = 208.0, 222.0

    arr = np.zeros((h, w, 4), dtype=np.uint8)
    for ch in range(3):
        col_grad = top_rgb[ch] + (bot_rgb[ch] - top_rgb[ch]) * y_t
        arr[:, :, ch] = np.rint(np.clip(col_grad, 0.0, 255.0)).astype(np.uint8)
    alpha_grad = a_top + (a_bot - a_top) * y_t
    arr[:, :, 3] = np.rint(np.clip(alpha_grad, 0.0, 255.0)).astype(np.uint8)

    # Local player subtle horizontal warm-gold inner sheen (left-to-right fade)
    if is_self and not is_hidden:
        u = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
        wash = (1.0 - (u ** 1.35) * 0.82) * 0.22
        for ch, gval in enumerate((226.0, 190.0, 108.0)):
            blended = arr[:, :, ch].astype(np.float32) * (1.0 - wash) + gval * wash
            arr[:, :, ch] = np.rint(np.clip(blended, 0.0, 255.0)).astype(np.uint8)

    # Top & bottom tapered antique-gold 1px hairlines (#C8AA6E / bright gold for self)
    x_u = np.linspace(-1.0, 1.0, w, dtype=np.float32)
    taper = 1.0 - 0.36 * (x_u ** 2)
    if is_hidden:
        hr_rgb = (166, 142, 92)
        hr_a_max = 132.0
    elif is_self:
        hr_rgb = (228, 196, 122)
        hr_a_max = 242.0
    else:
        hr_rgb = (200, 170, 110)
        hr_a_max = 196.0
    hr_alpha = np.rint(np.clip(taper * hr_a_max, 0.0, 255.0)).astype(np.uint8)
    for row_y in (0, h - 1):
        arr[row_y, :, 0] = hr_rgb[0]
        arr[row_y, :, 1] = hr_rgb[1]
        arr[row_y, :, 2] = hr_rgb[2]
        arr[row_y, :, 3] = hr_alpha

    # Subtle 1px dark inner groove below top hairline for crisp separation
    if h >= 6:
        arr[1, :, 0] = np.maximum(0, arr[1, :, 0].astype(np.int16) - 4).astype(np.uint8)
        arr[1, :, 1] = np.maximum(0, arr[1, :, 1].astype(np.int16) - 6).astype(np.uint8)
        arr[1, :, 2] = np.maximum(0, arr[1, :, 2].astype(np.int16) - 8).astype(np.uint8)

    # Subtle 1px right border on self card for crisp frame highlight
    if is_self and not is_hidden and w >= 8 and h >= 4:
        arr[1:h - 1, w - 1, 0] = 216
        arr[1:h - 1, w - 1, 1] = 184
        arr[1:h - 1, w - 1, 2] = 112
        arr[1:h - 1, w - 1, 3] = 148

    # Restrained left accent bar (self=bright gold, blue=Hextech cyan-blue, red=restrained crimson)
    accent_w = max(2, round(4.0 * scale))
    if is_self and not is_hidden:
        acc_rgba = (236, 202, 122, 245)
    elif side_index == 0:
        acc_rgba = (96, 182, 202, 115 if is_hidden else 200)
    else:
        acc_rgba = (214, 116, 112, 115 if is_hidden else 200)
    arr[1:h - 1, 0:min(w, accent_w), 0] = acc_rgba[0]
    arr[1:h - 1, 0:min(w, accent_w), 1] = acc_rgba[1]
    arr[1:h - 1, 0:min(w, accent_w), 2] = acc_rgba[2]
    arr[1:h - 1, 0:min(w, accent_w), 3] = acc_rgba[3]

    return Image.fromarray(arr, mode='RGBA')


def _draw_loading_micro_pill(
    img: Image.Image,
    x0: float,
    cy: float,
    label: str,
    color: tuple[int, int, int, int],
    font_size: int,
    pill_h: float,
    pad_x: float,
    scale: float,
) -> float:
    """Draw a compact tinted micro-badge pill (e.g. 红温 / 补(辅) / 绝活 / 核心 / 首秀) on a loading band."""
    tw = hx.measure_mixed(label, font_size, bold=True, numeric_ascii=True)
    w = tw + 2.0 * pad_x
    rx0 = round(x0)
    ry0 = round(cy - pill_h / 2.0)
    rx1 = round(x0 + w)
    ry1 = round(cy + pill_h / 2.0)
    radius = max(2, round(5.5 * scale))

    r, g, b = color[0], color[1], color[2]
    fill_rgba = (max(8, r // 5), max(10, g // 5), max(12, b // 5), 182)
    border_rgba = (r, g, b, 158)
    pill = Image.new('RGBA', (max(1, rx1 - rx0 + 1), max(1, ry1 - ry0 + 1)), (0, 0, 0, 0))
    pdraw = ImageDraw.Draw(pill)
    pdraw.rounded_rectangle((0, 0, rx1 - rx0, ry1 - ry0), radius=radius, fill=fill_rgba, outline=border_rgba, width=1)
    img.alpha_composite(pill, (rx0, ry0))

    draw = ImageDraw.Draw(img)
    hx.draw_mixed_text(
        draw,
        x0 + pad_x,
        cy,
        label,
        font_size,
        color,
        bold=True,
        numeric_ascii=True,
        stroke_width=1,
        stroke_fill=_LOAD_STROKE,
    )
    return w


def _measure_loading_premade_pill(
    label: str,
    font_size: int,
    scale: float,
    *,
    tight: bool = False,
    stroke: int = 1,
) -> tuple[float, float, float, float]:
    pad_x = max(2.8, (5.2 if tight else 7.8) * scale)
    dot_r = max(1.4, (3.0 if tight else 3.6) * scale)
    dot_gap = max(2.2, (3.6 if tight else 4.8) * scale)
    tw = hx.measure_mixed(label, font_size, bold=True, numeric_ascii=True) + 2.0 * max(0, int(stroke))
    return pad_x + 2.0 * dot_r + dot_gap + tw + pad_x, pad_x, dot_r, dot_gap


def _reserve_loading_premade_pill(
    cell: Image.Image,
    cy: float,
    premade_label: str,
    premade_gid: Any,
    *,
    left_x: float,
    right_x: float,
    scale: float,
    max_height: float | None = None,
) -> float:
    """Measure, reserve, and draw the right-aligned `[• 双排]`/`[• 3黑]` capsule; returns remaining `avail_right`."""
    lbl = str(premade_label or '').strip()
    if not lbl:
        return float(right_x)
    span = max(24.0, float(right_x - left_x))
    base_sz = max(9, round(19.0 * scale))
    pm_h = max(12.5, round(30.0 * scale))
    if max_height is not None:
        pm_h = min(pm_h, max(11.0, float(max_height)))
    pm_gap = max(4.0, 9.0 * scale)
    max_pm_share = span * 0.48

    chosen: tuple[float, float, float, float, int, float] | None = None
    tight_first = span < max(155.0, 320.0 * scale)
    tight_order = (True,) if tight_first else (False, True)
    for tight_try in tight_order:
        for sz_try in range(base_sz, 8, -1):
            gap_try = pm_gap if not tight_try else max(3.5, pm_gap * 0.8)
            pm_w, pad_x, dot_r, dot_gap = _measure_loading_premade_pill(lbl, sz_try, scale, tight=tight_try, stroke=1)
            if pm_w + gap_try <= max_pm_share:
                chosen = (pm_w, pad_x, dot_r, dot_gap, sz_try, gap_try)
                break
        if chosen is not None:
            break

    if chosen is None:
        sz_try = 9
        gap_try = max(3.0, pm_gap * 0.72)
        pm_w, pad_x, dot_r, dot_gap = _measure_loading_premade_pill(lbl, sz_try, scale, tight=True, stroke=1)
        if pm_w + gap_try >= span * 0.60:
            return float(right_x)
        chosen = (pm_w, pad_x, dot_r, dot_gap, sz_try, gap_try)

    pm_w, pad_x, dot_r, dot_gap, sz_use, gap_use = chosen
    pm_x0 = max(float(left_x) + 12.0, float(right_x) - pm_w)
    _draw_tab_premade_pill(
        cell, pm_x0, cy, pm_w, pm_h,
        lbl, premade_gid, sz_use, scale * 1.45,
        pad_x=pad_x, dot_r=dot_r, dot_gap=dot_gap,
    )
    return pm_x0 - gap_use


def _draw_loading_band_line1(
    cell: Image.Image,
    cy: float,
    player: dict[str, Any],
    tier_col: tuple[int, int, int, int],
    *,
    left_x: float,
    right_x: float,
    scale: float,
    stroke: int = 1,
) -> None:
    """Draw Line 1 of the above-name loading band: Tier+LP + Unified WR/Games on left, Premade pill on right."""
    premade_label = str(player.get('premadeLabel') or '').strip()
    premade_gid = player.get('premadeGroupId')

    # 1) Measure & reserve right-aligned premade capsule FIRST so Line 1 NEVER overlaps or clips it.
    avail_right = _reserve_loading_premade_pill(
        cell, cy, premade_label, premade_gid,
        left_x=left_x, right_x=right_x, scale=scale,
    )
    draw = ImageDraw.Draw(cell)

    # Subtract 2 * stroke_width from available text width so outlined glyphs stay strictly left of avail_right.
    avail_w = max(20.0, avail_right - left_x - 2.0 * max(0, int(stroke)))

    # 2) Build progressive Tier + WR/Games candidate waterfall (never drops tier or WR%).
    tier_lp = _format_loading_tier_with_lp(player)
    tier_full = format_loading_tier(player)
    tier_short = format_loading_tier_compact(player)
    tier_tight = tier_short.replace(' ', '')
    tier_levels: list[str] = []
    for tv in (tier_lp, tier_full, tier_short, tier_tight):
        if tv and tv not in tier_levels:
            tier_levels.append(tv)

    wr, games_n, is_recent = resolve_display_winrate(player)
    wr_col = _loading_wr_color(wr)
    games_col = _LOAD_META_INK
    dot_col = _LOAD_DOT_INK

    wr_levels: list[list[tuple[str, tuple[int, int, int, int], int]]] = []
    if wr is not None:
        wr_txt = f'{wr * 100:.0f}%'
        if games_n > 0:
            full_g = f'近{games_n}场' if is_recent else f'{games_n}场'
            short_g = f'近{games_n}' if is_recent else f'{games_n}场'
            wr_levels.append([(wr_txt, wr_col, 0), (' · ', dot_col, -1), (full_g, games_col, -1)])
            wr_levels.append([(wr_txt, wr_col, 0), ('·', dot_col, -1), (short_g, games_col, -1)])
        wr_levels.append([(wr_txt, wr_col, 0)])
    else:
        wr_levels.append([])

    sz_hi = max(10, round(24.5 * scale))
    sz_mid = max(9, round(22.0 * scale))
    sz_lo = max(9, round(19.0 * scale))
    sep_gap = max(4.5, 11.0 * scale)

    def _seg_size(base_sz: int, delta: int) -> int:
        return max(9, base_sz + delta)

    def _measure_combo(t_txt: str, w_segs: list[tuple[str, tuple[int, int, int, int], int]], sz: int, gap_v: float) -> float:
        tw = hx.measure_mixed(t_txt, sz, bold=True, numeric_ascii=True)
        if not w_segs:
            return tw
        ww = sum(hx.measure_mixed(st, _seg_size(sz, sd), bold=(sd == 0), numeric_ascii=True) for st, _, sd in w_segs)
        return tw + gap_v + ww

    chosen: tuple[str, list[tuple[str, tuple[int, int, int, int], int]], int, float] | None = None
    # Prefer rich text (full tier + full WR/games) at crisp sizes first, gracefully degrading on narrow screens.
    trial_plan: list[tuple[str, list[tuple[str, tuple[int, int, int, int], int]], int, int, float]] = []
    for w_idx, w_segs in enumerate(wr_levels):
        for t_idx, t_txt in enumerate(tier_levels):
            hi_try = sz_hi if (w_idx == 0 and t_idx <= 1) else (sz_hi if t_idx == 0 else sz_mid)
            lo_try = sz_mid if (w_idx == 0 and t_idx == 0) else sz_lo
            g_try = sep_gap if t_idx <= 1 else max(3.5, sep_gap * 0.75)
            trial_plan.append((t_txt, w_segs, hi_try, lo_try, g_try))

    for t_txt, w_segs, hi_try, lo_try, g_try in trial_plan:
        for sz in range(hi_try, lo_try - 1, -1):
            if _measure_combo(t_txt, w_segs, sz, g_try) <= avail_w:
                chosen = (t_txt, w_segs, sz, g_try)
                break
        if chosen is not None:
            break

    if chosen is None:
        # Extreme safety fallback: preserve WR% intact and fit compact tier in remaining room.
        w_segs = wr_levels[-1]
        sz = sz_lo
        g_try = max(3.0, sep_gap * 0.65)
        ww = sum(hx.measure_mixed(st, _seg_size(sz, sd), bold=(sd == 0), numeric_ascii=True) for st, _, sd in w_segs)
        rem_t = max(14.0, avail_w - (g_try + ww if w_segs else 0.0))
        t_txt = hx.fit_mixed_text(tier_levels[-1], rem_t, sz, bold=True, numeric_ascii=True)
        chosen = (t_txt, w_segs, sz, g_try)

    t_txt, w_segs, sz, g_use = chosen
    cur_x = float(left_x) + float(stroke)
    adv = hx.draw_mixed_text(
        draw, cur_x, cy, t_txt, sz, tier_col,
        bold=True, numeric_ascii=True, stroke_width=stroke, stroke_fill=_LOAD_STROKE,
    )
    if w_segs:
        cur_x += adv + g_use
        for st, sc, sd in w_segs:
            cur_x += hx.draw_mixed_text(
                draw, cur_x, cy, st, _seg_size(sz, sd), sc,
                bold=(sd == 0), numeric_ascii=True, stroke_width=stroke, stroke_fill=_LOAD_STROKE,
            )


def _draw_loading_band_line2(
    cell: Image.Image,
    cy: float,
    player: dict[str, Any],
    *,
    left_x: float,
    right_x: float,
    scale: float,
    stroke: int = 1,
) -> bool:
    """Draw Line 2 of the above-name loading band: KDA + champ WR on left, micro-badges + streak on right.

    Returns True if any content was drawn on Line 2.
    """
    kda = player.get('kda')
    has_kda = isinstance(kda, (int, float)) and not isinstance(kda, bool)
    champ_g = int(player.get('champGames') or 0)
    champ_wr = player.get('champWinRate')
    has_champ = champ_g > 0 and isinstance(champ_wr, (int, float)) and not isinstance(champ_wr, bool)

    badges = select_player_micro_badges(player, max_badges=2)
    streak = str(player.get('streakTag') or '').strip()
    if any(lbl == '红温' for lbl, _ in badges) and '连败' in streak:
        streak = ''

    if not (has_kda or has_champ or badges or streak):
        return False

    avail_w = max(24.0, float(right_x - left_x))
    sz_hi = max(9, round(21.0 * scale))
    sz_lo = max(9, round(18.0 * scale))
    pill_h = max(12.0, round(28.0 * scale))
    badge_pad_x = max(2.8, 7.2 * scale)
    badge_gap = max(3.5, 8.5 * scale)
    streak_gap = max(4.2, 10.0 * scale)
    mid_gap = max(5.0, 12.0 * scale)

    kda_val_txt = f'{float(kda):.1f}' if has_kda else ''
    kda_unit_txt = 'KDA' if has_kda else ''
    champ_col = _loading_wr_color(float(champ_wr)) if has_champ else _LOAD_WR_NEUTRAL

    def _left_segs(mode: str) -> list[tuple[str, tuple[int, int, int, int], bool]]:
        segs: list[tuple[str, tuple[int, int, int, int], bool]] = []
        if has_kda:
            segs.append((kda_val_txt, _LOAD_KDA_INK, True))
            segs.append((kda_unit_txt, _LOAD_META_INK, False))
        if has_champ and mode != 'kda_only':
            if segs:
                segs.append((' · ', _LOAD_DOT_INK, False))
            segs.append((f'{float(champ_wr) * 100:.0f}%', champ_col, True))
            g_lbl = f'/{champ_g}场' if mode == 'full' else f'/{champ_g}'
            segs.append((g_lbl, _LOAD_META_INK, False))
        return segs

    def _measure_left(segs: list[tuple[str, tuple[int, int, int, int], bool]], sz: int) -> float:
        return sum(hx.measure_mixed(t, sz, bold=b, numeric_ascii=True) for t, _, b in segs)

    def _measure_right(
        use_badges: list[tuple[str, tuple[int, int, int, int]]],
        use_streak: str,
        sz: int,
        b_pad: float,
        b_gap: float,
    ) -> float:
        b_sz = max(9, sz - 1) if sz >= 11 else sz
        total = 0.0
        for idx_b, (lbl, _) in enumerate(use_badges):
            if idx_b > 0:
                total += b_gap
            total += hx.measure_mixed(lbl, b_sz, bold=True, numeric_ascii=True) + 2.0 * b_pad
        if use_streak:
            if use_badges:
                total += max(b_gap, streak_gap * (0.76 if b_gap < badge_gap else 1.0))
            total += hx.measure_mixed(use_streak, b_sz, bold=True, numeric_ascii=True)
        return total

    # Graceful candidate waterfall: trim secondary items before ever clipping or overlapping.
    cand_specs: list[tuple[str, list[tuple[str, tuple[int, int, int, int]]], str]] = [
        ('full', badges, streak),
        ('short_champ', badges, streak),
    ]
    if streak and (badges or has_champ):
        cand_specs.append(('full', badges, ''))
        cand_specs.append(('short_champ', badges, ''))
    if has_champ:
        cand_specs.append(('kda_only', badges, streak))
        if streak:
            cand_specs.append(('kda_only', badges, ''))
    if len(badges) > 1:
        cand_specs.append(('kda_only', badges[:1], ''))
    if has_kda and badges:
        cand_specs.append(('kda_only', [], ''))

    chosen = None
    for l_mode, use_badges, use_streak in cand_specs:
        l_segs = _left_segs(l_mode)
        for sz in range(sz_hi, sz_lo - 1, -1):
            for tight_b in (False, True):
                bp = badge_pad_x * (0.72 if tight_b else 1.0)
                bg = badge_gap * (0.72 if tight_b else 1.0)
                lw = _measure_left(l_segs, sz)
                rw = _measure_right(use_badges, use_streak, sz, bp, bg)
                need = lw + rw + (mid_gap if (lw > 0 and rw > 0) else 0.0)
                if need <= avail_w:
                    chosen = (l_segs, use_badges, use_streak, sz, bp, bg, lw, rw)
                    break
            if chosen is not None:
                break
        if chosen is not None:
            break

    if chosen is None:
        # Extreme narrow fallback: show whichever primary datum fits cleanly.
        l_segs = _left_segs('kda_only')
        sz = sz_lo
        lw = _measure_left(l_segs, sz)
        if lw > 0 and lw <= avail_w:
            chosen = (l_segs, [], '', sz, badge_pad_x, badge_gap, lw, 0.0)
        elif badges:
            chosen = ([], badges[:1], '', sz, max(2.2, badge_pad_x * 0.7), badge_gap, 0.0, 0.0)
        elif streak:
            chosen = ([], [], streak, sz, badge_pad_x, badge_gap, 0.0, 0.0)
        else:
            return False

    l_segs, use_badges, use_streak, sz, bp, bg, lw, rw = chosen
    draw = ImageDraw.Draw(cell)
    if l_segs:
        cur_x = float(left_x)
        for st, sc, sb in l_segs:
            cur_x += hx.draw_mixed_text(
                draw, cur_x, cy, st, sz, sc,
                bold=sb, numeric_ascii=True, stroke_width=stroke, stroke_fill=_LOAD_STROKE,
            )

    if use_badges or use_streak:
        b_sz = max(9, sz - 1) if sz >= 11 else sz
        actual_rw = _measure_right(use_badges, use_streak, sz, bp, bg)
        # If left side is empty (e.g. 首秀 with no KDA yet), anchor badges cleanly on the left; otherwise right-align.
        rx = float(left_x) if not l_segs else max(float(left_x) + lw + mid_gap, float(right_x) - actual_rw)
        for idx_b, (lbl, col) in enumerate(use_badges):
            if idx_b > 0:
                rx += bg
            w_pill = _draw_loading_micro_pill(cell, rx, cy, lbl, col, b_sz, pill_h, bp, scale)
            rx += w_pill
        if use_streak:
            if use_badges:
                rx += max(bg, streak_gap * (0.76 if bg < badge_gap else 1.0))
            draw = ImageDraw.Draw(cell)
            s_col = (
                _LOAD_STREAK_WIN if '连胜' in use_streak
                else (_LOAD_STREAK_LOSS if '连败' in use_streak else _LOAD_KDA_INK)
            )
            hx.draw_mixed_text(
                draw, rx, cy, use_streak, b_sz, s_col,
                bold=True, numeric_ascii=True, stroke_width=stroke, stroke_fill=_LOAD_STROKE,
            )
    return True


def render_loading_ranked_row(
    players: list[dict[str, Any] | None],
    width: int,
    height: int,
    side_index: int,
    *,
    card_row: list[int | None] | None = None,
) -> tuple[Image.Image, tuple[int, int]] | None:
    """Render one 5-slot translucent obsidian-gold ranked stats band strip above each card's champion name.

    Anchors each card's band strictly at 58%~70% of card height with ~5.2% left/right inset so it
    completely clears native keystone/secondary runes, summoner portrait, summoner spells, champion
    name, metal rank borders, and upper splash-art faces across all aspect ratios (16:9, 21:9, 16:10).
    """
    if side_index not in (0, 1) or width < 800 or height < 600:
        return None
    # Preserve explicit None slots when players is already 5-slot aligned!
    ordered = order_loading_team_players(list(players or ()), card_row=card_row)
    if not ordered or not any(p is not None for p in ordered):
        return None

    slots = loading_slot_rects(width, height, side_index)
    if not slots:
        return None

    scale = float(slots[0]['scale'])
    strip_left = max(0, slots[0]['band'][0])
    strip_right = min(width, slots[-1]['band'][2])
    strip_top = max(0, slots[0]['band'][1])
    strip_bot = min(height, slots[0]['band'][3])
    strip_h = strip_bot - strip_top
    if strip_right <= strip_left or strip_h < 16:
        return None

    image = Image.new('RGBA', (strip_right - strip_left, strip_h), (0, 0, 0, 0))
    stroke = max(1, round(1.4 * scale))
    accent_w = max(2, round(4.0 * scale))
    pad_l = accent_w + max(5, round(12.0 * scale))
    pad_r = max(5, round(12.0 * scale))
    hidden_sz_hi = max(9, round(21.0 * scale))
    hidden_sz_lo = max(9, round(16.0 * scale))

    drawn = False
    for idx in range(5):
        player = ordered[idx] if idx < len(ordered) else None
        if player is None:
            continue
        drawn = True
        slot_geo = slots[idx]
        bl, bt, br, bb = slot_geo['band']
        band_w = max(24, br - bl)
        band_h = max(16, bb - bt)

        if player.get('status') != 'ok':
            hl, ht, hr, hb = slot_geo['hiddenBand']
            hw = max(24, hr - hl)
            hh = max(16, hb - ht)
            cell = _render_loading_band_plate(
                hw, hh, side_index, is_self=False, is_hidden=True, scale=scale,
            )
            is_bot_p = bool(player.get('isBot') or player.get('status') == 'bot')
            placeholder = '人机' if is_bot_p else '隐藏/暂无'
            pm_label = '' if is_bot_p else str(player.get('premadeLabel') or '').strip()
            if pm_label:
                avail_r = _reserve_loading_premade_pill(
                    cell, hh * 0.5, pm_label, player.get('premadeGroupId'),
                    left_x=pad_l, right_x=hw - pad_r, scale=scale, max_height=max(11.0, hh - 4.0),
                )
                cdraw = ImageDraw.Draw(cell)
                h_sz, h_text = _fit_mixed_size(
                    placeholder, max(16.0, avail_r - pad_l), hidden_sz_hi, hidden_sz_lo,
                    bold=False, stroke=stroke,
                )
                hx.draw_mixed_text(
                    cdraw, float(pad_l) + float(stroke), hh * 0.5, h_text, h_sz, _LOAD_HIDDEN_INK,
                    bold=False, numeric_ascii=True, align='left',
                    stroke_width=stroke, stroke_fill=_LOAD_STROKE,
                )
            else:
                cdraw = ImageDraw.Draw(cell)
                h_sz, h_text = _fit_mixed_size(
                    placeholder, max(16.0, hw - pad_l - pad_r), hidden_sz_hi, hidden_sz_lo,
                    bold=False, stroke=stroke,
                )
                hx.draw_mixed_text(
                    cdraw, hw / 2.0, hh * 0.5, h_text, h_sz, _LOAD_HIDDEN_INK,
                    bold=False, numeric_ascii=True, align='center',
                    stroke_width=stroke, stroke_fill=_LOAD_STROKE,
                )
            image.alpha_composite(cell, (hl - strip_left, ht - strip_top))
            continue

        is_self = bool(player.get('isSelf'))
        cell = _render_loading_band_plate(
            band_w, band_h, side_index, is_self=is_self, is_hidden=False, scale=scale,
        )
        primary = player.get('primaryRank') or {}
        tier_key = str(primary.get('tier') or 'NONE').upper() if isinstance(primary, dict) else 'NONE'
        if is_self and tier_key in ('', 'NONE', 'UNRANKED'):
            t_col = _LOAD_SELF_GOLD
        else:
            t_col = tier_color(player)

        has_line2_data = bool(
            (isinstance(player.get('kda'), (int, float)) and not isinstance(player.get('kda'), bool))
            or (int(player.get('champGames') or 0) > 0 and isinstance(player.get('champWinRate'), (int, float)))
            or select_player_micro_badges(player, max_badges=2)
            or str(player.get('streakTag') or '').strip()
        )

        if has_line2_data:
            cy1 = round(band_h * 0.30)
            cy2 = round(band_h * 0.72)
            if cy2 - cy1 < 12:
                cy1 = max(7, round(band_h * 0.28))
                cy2 = min(band_h - 7, round(band_h * 0.74))
            _draw_loading_band_line1(
                cell, cy1, player, t_col,
                left_x=pad_l, right_x=band_w - pad_r, scale=scale, stroke=stroke,
            )
            _draw_loading_band_line2(
                cell, cy2, player,
                left_x=pad_l, right_x=band_w - pad_r, scale=scale, stroke=stroke,
            )
        else:
            _draw_loading_band_line1(
                cell, band_h * 0.5, player, t_col,
                left_x=pad_l, right_x=band_w - pad_r, scale=scale, stroke=stroke,
            )

        image.alpha_composite(cell, (bl - strip_left, bt - strip_top))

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
    When 4 of 5 players have unique canonical lanes and 1 has an empty/unknown lane (e.g. hidden
    streamer-mode Top laner), places that 5th player into the sole missing canonical lane instead
    of sinking them to index 4. Duplicate lanes stably preserve their original relative order.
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

    lanes = [_effective_lane(p) for p in valid]
    known = [ln for ln in lanes if ln in _LANE_ORDER]
    if len(valid) == 5 and len(known) == 4 and len(set(known)) == 4:
        aligned = align_team_to_canonical_slots(valid, lane_map=lane_map)
        return [p for p in aligned if p is not None]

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


def tab_ranked_board_geometry(
    width: int,
    height: int,
    *,
    with_stopwatch: bool = False,
) -> dict[str, Any] | None:
    """Shared exact layout geometry for the Ranked Tab banner and its centered horizontal enemy stopwatch dock."""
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

    # Native scoreboard reference coordinates (matching playbook_overlay.scoreboard_box: 580/2160)
    scoreboard_divider_top = round(height * (580.0 / 2160.0))
    native_scoreboard_top = round(height * 0.252)
    dock_gap = max(3, min(6, round(4.5 * s)))
    dock_h = max(26, round(38 * s))

    if with_stopwatch:
        # Ensure Tab banner + gap + centered horizontal stopwatch dock stay strictly above native scoreboard.
        safe_ceiling = min(
            scoreboard_divider_top - max(6, round(10 * s)),
            native_scoreboard_top - max(3, round(6 * s)),
        )
        needed_bottom = anchor_y + img_h + dock_gap + dock_h
        if needed_bottom > safe_ceiling:
            anchor_y = max(4, safe_ceiling - dock_h - dock_gap - img_h)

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
        'dockGap': dock_gap,
        'dockHeight': dock_h,
        'scoreboardTop': scoreboard_divider_top,
        'nativeScoreboardTop': native_scoreboard_top,
    }


def render_tab_ranked_board(
    team_one: list[dict[str, Any]],
    team_two: list[dict[str, Any]],
    width: int,
    height: int,
    *,
    queue_id: int | None = None,
    item_gold: dict[str, Any] | None = None,
    with_stopwatch: bool = False,
) -> tuple[Image.Image, tuple[int, int]] | None:
    """Render Plan A · Esports Center-Axis Equipment Gold Clash banner above the Tab scoreboard.

    Visual grammar (v5 · aligned with docs/images/scoreboard.jpg):
      - Frameless left/right alpha-feathered dark obsidian veil framed by fine top & bottom gold rules.
      - Center top bar spotlight: large team equipment totals (`22.9k` ◀ `+3.1k` `19.8k`) + dual-color
        team gold proportion bar with 50% gold tick (zero filler header prose).
      - Strictly mirrored 5-row layout converging on a dedicated center axis that shows oversized
        19px Beaufort personal equipment values + normalized horizontal gold bars + per-lane diffs.
    """
    geo = tab_ranked_board_geometry(width, height, with_stopwatch=with_stopwatch)
    raw_one = list(team_one or ())[:5]
    raw_two = list(team_two or ())[:5]
    valid_one = [p for p in raw_one if isinstance(p, dict)]
    valid_two = [p for p in raw_two if isinstance(p, dict)]
    if geo is None or (not valid_one and not valid_two):
        return None
    from ranked_insights import format_gold_compact

    use_canonical_slots = (
        len(valid_one) >= 2
        or len(valid_two) >= 2
        or any(p is None for p in raw_one)
        or any(p is None for p in raw_two)
    )
    if use_canonical_slots:
        blue_slots = align_team_to_canonical_slots(raw_one)
        red_slots = align_team_to_canonical_slots(raw_two)
    else:
        blue_slots = [valid_one[0] if valid_one else None, None, None, None, None]
        red_slots = [valid_two[0] if valid_two else None, None, None, None, None]

    has_any_blue = any(p is not None for p in blue_slots)
    has_any_red = any(p is not None for p in red_slots)

    def _slot_gold(player: dict[str, Any] | None, team_key: str, slot_idx: int) -> int | None:
        if player is not None:
            g = _player_visible_gold(player, team_key, item_gold)
            if g is not None:
                return g
        if isinstance(item_gold, dict) and 0 <= slot_idx < 5:
            by_tp = item_gold.get('byTeamPosition')
            lane_key = _CANONICAL_LANES_TUPLE[slot_idx]
            if isinstance(by_tp, dict) and (team_key, lane_key) in by_tp and by_tp[(team_key, lane_key)] is not None:
                return max(0, int(round(float(by_tp[(team_key, lane_key)]))))
        return None

    blue_golds = [_slot_gold(blue_slots[i], 'ORDER', i) for i in range(5)]
    red_golds = [_slot_gold(red_slots[i], 'CHAOS', i) for i in range(5)]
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
        p_blue = blue_slots[idx]
        p_red = red_slots[idx]
        # In extreme 4v5 where one side is missing a canonical lane slot while the opposing team has that lane
        # (and this side is non-empty, i.e. not 1v0 Practice Tool), render an explicit `隐藏/暂无` placeholder
        # so the remaining 4 lanes stay 100% locked to their opposing lanes!
        render_missing_blue = (p_blue is None and p_red is not None and has_any_blue and use_canonical_slots)
        render_missing_red = (p_red is None and p_blue is not None and has_any_red and use_canonical_slots)

        # Ultra-faint horizontal row hairline
        if idx > 0:
            hx.draw_arch_hline(img, safe_l + px(30), axis_l - px(4), ry, color=(132, 120, 94), alpha=42, feather=px(14))
            hx.draw_arch_hline(img, axis_r + px(4), safe_r - px(30), ry, color=(132, 120, 94), alpha=42, feather=px(14))
            draw = ImageDraw.Draw(img)

        # --- BLUE SIDE (Left -> Right converging toward center axis) ---
        blue_g: int | None = None
        opp_for_blue = p_red if p_red is not None else (_find_lane_opponent(p_blue, valid_two, idx) if p_blue is not None else None)
        opp_blue_g = red_golds[idx] if (has_gold and red_golds[idx] is not None) else (_player_visible_gold(opp_for_blue, 'CHAOS', item_gold) if has_gold else None)

        if p_blue is not None or render_missing_blue:
            is_self = bool(p_blue and p_blue.get('isSelf'))
            if is_self:
                _draw_self_row_wash(img, safe_l - px(4), ry + px(2), (axis_l - safe_l) + px(2), row_h - px(4))
                draw = ImageDraw.Draw(img)

            cid = p_blue.get('championId') if p_blue is not None else None
            ax = safe_l + px(2)
            ay = ry + (row_h - avatar_sz) // 2
            hx.composite_metallic_circle(
                img, ax, ay, avatar_sz, _circle_portrait(cid, avatar_sz) if cid else None,
                preset='self' if is_self else 'ally', ring_width=ring_w,
            )
            draw = ImageDraw.Draw(img)

            # Personal equipment gold bar + oversized Beaufort numeral (ALWAYS shown even if stats hidden!)
            if has_gold:
                blue_g = blue_golds[idx]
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
            if p_blue is None or p_blue.get('status') != 'ok':
                blue_placeholder = '人机' if (p_blue and (p_blue.get('isBot') or p_blue.get('status') == 'bot')) else '隐藏/暂无'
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
        opp_for_red = p_blue if p_blue is not None else (_find_lane_opponent(p_red, valid_one, idx) if p_red is not None else None)
        opp_red_g = blue_golds[idx] if (has_gold and blue_golds[idx] is not None) else (_player_visible_gold(opp_for_red, 'ORDER', item_gold) if has_gold else None)

        if p_red is not None or render_missing_red:
            is_self = bool(p_red and p_red.get('isSelf'))
            if is_self:
                _draw_self_row_wash(img, axis_r + px(2), ry + px(2), (safe_r - axis_r) + px(2), row_h - px(4),
                                    anchor_right=True)
                draw = ImageDraw.Draw(img)

            cid = p_red.get('championId') if p_red is not None else None
            ax = safe_r - px(2) - avatar_sz
            ay = ry + (row_h - avatar_sz) // 2
            hx.composite_metallic_circle(
                img, ax, ay, avatar_sz, _circle_portrait(cid, avatar_sz) if cid else None,
                preset='self' if is_self else 'enemy', ring_width=ring_w,
            )
            draw = ImageDraw.Draw(img)

            # Personal equipment gold bar (growing rightward from center axis) + oversized Beaufort numeral
            if has_gold:
                red_g = red_golds[idx]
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
            if p_red is None or p_red.get('status') != 'ok':
                red_placeholder = '人机' if (p_red and (p_red.get('isBot') or p_red.get('status') == 'bot')) else '隐藏/暂无'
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


_LANE_SHORT_GLYPHS: tuple[str, str, str, str, str] = ('上', '野', '中', '下', '辅')


def _render_horizontal_stopwatch_dock(width: int, height: int) -> Image.Image:
    """Obsidian dark-gold horizontal dock container harmonized with the Ranked Tab banner above."""
    w = max(48, int(width))
    h = max(24, int(height))
    radius = max(4, min(8, h // 5))
    y = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    top_rgb = np.array((10.0, 18.0, 30.0), dtype=np.float32)
    bot_rgb = np.array((5.0, 10.0, 18.0), dtype=np.float32)
    rgb = top_rgb[None, None, :] + (bot_rgb - top_rgb)[None, None, :] * y[:, :, None]
    arr = np.empty((h, w, 4), dtype=np.uint8)
    arr[:, :, :3] = np.rint(np.clip(rgb, 0, 255)).astype(np.uint8)
    arr[:, :, 3] = 232
    grad = Image.fromarray(arr, mode='RGBA')

    mask = Image.new('L', (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    from PIL import ImageChops
    grad.putalpha(ImageChops.multiply(grad.getchannel('A'), mask))

    draw = ImageDraw.Draw(grad)
    draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, outline=(*hx.GOLD_ANTIQUE, 152), width=1)
    hx.draw_arch_hline(grad, radius + 4, w - radius - 5, 1, color=hx.GOLD_BRIGHT, alpha=110, feather=max(10, w // 12))
    hx.draw_arch_hline(grad, radius + 4, w - radius - 5, h - 2, color=hx.GOLD_ANTIQUE, alpha=125, feather=max(10, w // 12))
    return grad


def render_tab_stopwatch_strip(
    enemy_rows: list[dict[str, Any]],
    width: int,
    height: int,
    *,
    dock_side: str = 'right',
    hover_action: str | None = None,
    layout_gen: int | None = None,
) -> tuple[Image.Image, tuple[int, int], dict[str, tuple[int, int, int, int]]] | None:
    """Render Plan A centered horizontal enemy `[Avatar D F R]` manual stopwatch dock below Tab banner.

    Renders only real present enemy champions in canonical 5-lane order (supporting 1v1/2v2/5v5),
    horizontally centered directly beneath `render_tab_ranked_board` and strictly above the native
    Tab scoreboard. `dock_side` is accepted for caller compatibility.
    Returns `(image, (anchor_x, anchor_y), hotspots)` where `hotspots` contains ONLY clickable buttons.
    """
    from ranked_spell_stopwatch import CORNER_URGENT_REMAINING_S, SLOTS, load_spell_icon

    del dock_side  # Plan A always centers horizontally directly beneath the Tab banner.
    geo = tab_ranked_board_geometry(width, height, with_stopwatch=True)
    if geo is None or not enemy_rows:
        return None

    active_rows = [
        (idx, row)
        for idx, row in enumerate(enemy_rows[:5])
        if isinstance(row, dict) and row.get('championId')
    ]
    if not active_rows:
        return None

    s = float(geo['scale'])
    dock_h = int(geo['dockHeight'])
    dock_gap = int(geo['dockGap'])

    def px(v: float) -> int:
        return round(v * s)

    # Compact per-enemy obsidian-gold capsule (1080p: ~120x34 inside 38px dock; 5 slots = ~640x38px)
    portrait_sz = max(16, px(24))
    btn_sz = max(16, px(24))
    gap_p_b = max(2, px(4))
    btn_gap = max(2, px(3))
    cap_pad_x = max(4, px(6))
    cap_w = cap_pad_x * 2 + portrait_sz + gap_p_b + 3 * btn_sz + 2 * btn_gap
    cap_h = max(btn_sz + 4, dock_h - max(4, px(4)))
    if dock_h < cap_h + 4:
        dock_h = cap_h + 4

    cap_gap = max(3, px(6))
    outer_pad_x = max(5, px(8))
    count = len(active_rows)
    panel_w = outer_pad_x * 2 + count * cap_w + max(0, count - 1) * cap_gap
    # Never exceed viewport width on narrow screens
    max_panel_w = max(80, width - 16)
    if panel_w > max_panel_w and count > 0:
        cap_gap = max(2, cap_gap - 2)
        outer_pad_x = max(4, outer_pad_x - 2)
        panel_w = min(max_panel_w, outer_pad_x * 2 + count * cap_w + max(0, count - 1) * cap_gap)

    img = _render_horizontal_stopwatch_dock(panel_w, dock_h)
    draw = ImageDraw.Draw(img)

    hotspots: dict[str, tuple[int, int, int, int]] = {}
    cd_font_sz = max(9, px(11.6))
    cd_small_sz = max(8, px(10.0))
    dim_font_sz = max(7, px(8.8))
    lane_font_sz = max(7, px(8.2))
    cap_radius = max(3, px(5))
    cap_y = (dock_h - cap_h) // 2
    show_lane_tag = count >= 2

    for slot_pos, (row_idx, row) in enumerate(active_rows):
        cx0 = outer_pad_x + slot_pos * (cap_w + cap_gap)
        cx1 = cx0 + cap_w - 1
        cy0 = cap_y
        cy1 = cap_y + cap_h - 1
        slots_map = row.get('slots') if isinstance(row.get('slots'), dict) else {}

        # Highlight capsule subtly if any of this champion's timers is <20s warm-gold urgent
        cap_urgent = any(
            isinstance(slots_map.get(sn), dict)
            and bool(slots_map[sn].get('running'))
            and float(slots_map[sn].get('remaining') or 999.0) < CORNER_URGENT_REMAINING_S
            for sn in SLOTS
        )
        cap_fill = (32, 23, 11, 218) if cap_urgent else (11, 19, 31, 210)
        cap_outline = (224, 178, 76, 175) if cap_urgent else (132, 116, 84, 96)
        draw.rounded_rectangle((cx0, cy0, cx1, cy1), radius=cap_radius, fill=cap_fill, outline=cap_outline, width=1)

        # 24x24 circular enemy champion portrait
        p_x = cx0 + cap_pad_x
        p_y = cy0 + (cap_h - portrait_sz) // 2
        cid = row.get('championId')
        hx.composite_metallic_circle(
            img, p_x, p_y, portrait_sz, hx.circle_portrait(cid, portrait_sz),
            preset='self' if cap_urgent else 'enemy', ring_width=max(1, round(1.2 * s)),
            fallback_text='?' if not cid else '', fallback_color=(160, 155, 140, 255),
        )
        draw = ImageDraw.Draw(img)

        # Subtle micro lane glyph at bottom-right corner of portrait (top/jg/mid/bot/sup)
        if show_lane_tag and 0 <= row_idx < len(_LANE_SHORT_GLYPHS):
            badge_d = max(9, px(11))
            lbx = p_x + portrait_sz - badge_d + 1
            lby = p_y + portrait_sz - badge_d + 1
            draw.ellipse((lbx, lby, lbx + badge_d - 1, lby + badge_d - 1),
                         fill=(8, 13, 21, 236), outline=(172, 146, 94, 190), width=1)
            hx.draw_mixed_text(
                draw, lbx + badge_d / 2.0, lby + badge_d / 2.0 - 0.5,
                _LANE_SHORT_GLYPHS[row_idx], lane_font_sz, (226, 206, 158, 245),
                bold=True, align='center',
            )

        # Horizontal [D][F][R] 24x24 buttons right beside portrait
        btn_x0 = p_x + portrait_sz + gap_p_b
        by = cy0 + (cap_h - btn_sz) // 2
        inner_sz = max(8, btn_sz - 2)

        for s_idx, slot_name in enumerate(SLOTS):
            bx = btn_x0 + s_idx * (btn_sz + btn_gap)
            spec = slots_map.get(slot_name) if isinstance(slots_map, dict) else None
            if not isinstance(spec, dict):
                spec = {'slot': slot_name, 'clickable': False, 'status': 'empty', 'disabledLabel': ''}

            player_key = row.get('playerKey')
            spell_id_key = int(spec.get('spellId') or 0) if slot_name in ('D', 'F') else 0
            if layout_gen is not None:
                if isinstance(player_key, str) and player_key.strip():
                    action_name = f'timer-id:{int(layout_gen)}:{slot_name}:{spell_id_key}:{player_key.strip()}'
                else:
                    action_name = None
            else:
                action_name = f'timer:{row_idx}:{slot_name}'
            clickable = bool(spec.get('clickable')) and (action_name is not None)
            running = bool(spec.get('running')) and clickable
            rem_s = float(spec.get('remaining') or 0.0)
            urgent = running and (rem_s < CORNER_URGENT_REMAINING_S)
            hovered = clickable and (hover_action == action_name)

            if clickable and action_name is not None:
                hotspots[action_name] = (bx, by, bx + btn_sz, by + btn_sz)

            if not clickable:
                is_short_ult = (slot_name == 'R' and spec.get('status') == 'disabled_short_ult')
                if is_short_ult:
                    # Distinct cool-slate micro-badge (`短R`) so deliberate short-CD/form-swap ults
                    # never visually look like an empty/missing `—` summoner-spell slot.
                    draw.rectangle((bx, by, bx + btn_sz - 1, by + btn_sz - 1),
                                   fill=(12, 21, 34, 218), outline=(92, 108, 126, 180), width=1)
                    hx.draw_mixed_text(
                        draw, bx + btn_sz / 2.0, by + btn_sz / 2.0, '短R', dim_font_sz,
                        (166, 182, 198, 224), bold=False, numeric_ascii=True, align='center',
                    )
                else:
                    draw.rectangle((bx, by, bx + btn_sz - 1, by + btn_sz - 1),
                                   fill=(8, 14, 24, 214), outline=(74, 78, 86, 165), width=1)
                    lbl = str(spec.get('disabledLabel') or '—')
                    if lbl:
                        hx.draw_mixed_text(
                            draw, bx + btn_sz / 2.0, by + btn_sz / 2.0, lbl, dim_font_sz,
                            (142, 146, 154, 210), bold=False, align='center',
                        )
                continue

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
                        max(9, px(11)), (222, 198, 138, 245), bold=True, numeric_ascii=True, align='center',
                    )
            else:
                r_tile = _render_r_badge(inner_sz, active=True, urgent=urgent, hovered=hovered)
                img.alpha_composite(r_tile, (bx + 1, by + 1))

            if running:
                veil = Image.new('RGBA', (inner_sz, inner_sz), (4, 8, 14, 182))
                img.alpha_composite(veil, (bx + 1, by + 1))
                draw = ImageDraw.Draw(img)

                disp_sec = max(1, int(spec.get('displaySec') or 1))
                sec_text = str(disp_sec)
                num_sz = cd_small_sz if len(sec_text) >= 3 else cd_font_sz
                num_col = (255, 214, 102, 255) if urgent else (246, 238, 222, 255)
                hx.draw_mixed_text(
                    draw, bx + btn_sz / 2.0, by + btn_sz / 2.0 - 1.0, sec_text, num_sz, num_col,
                    bold=True, numeric_ascii=True, align='center',
                    stroke_width=1, stroke_fill=(2, 5, 10, 248),
                )

                bar_h = max(2, px(2.0))
                bar_y0 = by + btn_sz - 1 - bar_h
                bar_y1 = by + btn_sz - 2
                draw.rectangle((bx + 1, bar_y0, bx + btn_sz - 2, bar_y1), fill=(14, 20, 30, 225))
                prog = max(0.0, min(1.0, float(spec.get('progress') or 0.0)))
                fill_w = max(1, round(inner_sz * prog))
                bar_col = (255, 200, 80, 252) if urgent else (216, 182, 104, 242)
                draw.rectangle((bx + 1, bar_y0, bx + fill_w, bar_y1), fill=bar_col)
            else:
                draw = ImageDraw.Draw(img)

            if hovered:
                draw.rectangle((bx, by, bx + btn_sz - 1, by + btn_sz - 1), outline=(248, 222, 144, 255), width=1)
                glow_veil = Image.new('RGBA', (inner_sz, inner_sz), (242, 212, 132, 34))
                img.alpha_composite(glow_veil, (bx + 1, by + 1))
                draw = ImageDraw.Draw(img)
            elif urgent:
                draw.rectangle((bx, by, bx + btn_sz - 1, by + btn_sz - 1), outline=(245, 196, 81, 252), width=1)
            elif running:
                draw.rectangle((bx, by, bx + btn_sz - 1, by + btn_sz - 1), outline=(176, 144, 80, 238), width=1)
            else:
                draw.rectangle((bx, by, bx + btn_sz - 1, by + btn_sz - 1), outline=(146, 118, 66, 222), width=1)

    # Horizontally centered beneath Tab banner, strictly above native scoreboard
    tab_cx = int(geo['anchorX']) + int(geo['width']) / 2.0
    dock_x = round(tab_cx - panel_w / 2.0)
    dock_x = max(4, min(width - panel_w - 4, dock_x))
    dock_y = int(geo['anchorY']) + int(geo['height']) + dock_gap

    return img, (dock_x, dock_y), hotspots


# ---------------------------------------------------------------------------
# Enemy Jungler Scout Bar (Loading Bottom Capsule + Shared Inline Strip Craft)
# ---------------------------------------------------------------------------

_SCOUT_GOLD = (228, 198, 126, 255)
_SCOUT_IVORY = (242, 234, 216, 255)
_SCOUT_CYAN = (108, 214, 200, 255)
_SCOUT_CORAL = (232, 134, 128, 255)
_SCOUT_AMBER = (236, 186, 108, 255)
_SCOUT_SAMPLE = (196, 174, 126, 242)
_SCOUT_DIV = (146, 124, 80, 152)
_SCOUT_DOT = (156, 146, 124, 210)


def _scout_sample_label(scout: dict[str, Any]) -> str:
    """Guarantee a non-empty mandatory reference sample count label for every scout status."""
    raw = str(scout.get('sampleLabel') or '').strip()
    if raw:
        return raw
    status = str(scout.get('status') or '')
    sn = int(scout.get('summarySampleCount') or 0)
    dk = int(scout.get('detailsSampleCount') or 0)
    tn = max(sn, int(scout.get('totalTargetCount') or sn))
    if status == 'insufficient':
        return f'仅 {sn} 局打野样本'
    if status == 'loading_details':
        if dk > 0:
            return f'参考 {dk}/{tn} 局 · 补拉中'
        return f'汇总参考 {sn} 局 · 正在补齐开野...'
    if dk > 0:
        return f'参考 {dk} 局'
    return f'汇总参考 {sn} 局'


def build_jungler_scout_display_groups(
    scout: dict[str, Any] | None,
) -> list[list[tuple[str, tuple[int, int, int, int], bool]]]:
    """Build ordered color-coded display groups for the enemy jungler scout bar.

    Each group is a list of `(text, rgba, bold)` runs separated visually by subtle gold hairlines.
    Always preserves the leading `敌方打野 · <英雄>` group and the trailing sample-count group.
    """
    if not isinstance(scout, dict):
        return []
    status = str(scout.get('status') or '').strip()
    if status not in ('loading_details', 'ready', 'partial', 'insufficient'):
        return []

    champ = str(scout.get('enemyChampionName') or '打野').strip() or '打野'
    head_group: list[tuple[str, tuple[int, int, int, int], bool]] = [
        ('敌方打野', _SCOUT_GOLD, True),
        (' · ', _SCOUT_DOT, False),
        (champ, _SCOUT_IVORY, True),
    ]

    if status == 'insufficient':
        sn = int(scout.get('summarySampleCount') or 0)
        msg = str(scout.get('openingText') or f'仅 {sn} 局打野样本，暂无开野偏好').strip()
        return [
            head_group,
            [(msg, _SCOUT_SAMPLE, False)],
        ]

    groups: list[list[tuple[str, tuple[int, int, int, int], bool]]] = [head_group]

    opening = str(scout.get('openingText') or '').strip()
    same_champ = str(scout.get('sameChampText') or '').strip()
    if opening:
        g_open: list[tuple[str, tuple[int, int, int, int], bool]] = [(opening, _SCOUT_IVORY, True)]
        if same_champ:
            g_open.append((' · ', _SCOUT_DOT, False))
            g_open.append((same_champ, _SCOUT_CYAN, True))
        groups.append(g_open)

    gank = str(scout.get('gankText') or '').strip()
    if gank:
        g_col = _SCOUT_AMBER if '偏抓' in gank else (_SCOUT_CORAL if '野区' in gank else _SCOUT_SAMPLE)
        groups.append([(gank, g_col, True)])

    style_tag = str(scout.get('styleTag') or '').strip()
    invade_tag = str(scout.get('invadeTag') or '').strip()
    obj_tag = str(scout.get('objectiveTag') or '').strip()
    trait_runs: list[tuple[str, tuple[int, int, int, int], bool]] = []
    for tag, col, is_b in (
        (style_tag, _SCOUT_IVORY, False),
        (invade_tag, _SCOUT_CORAL, True),
        (obj_tag, _SCOUT_CYAN, False),
    ):
        if not tag:
            continue
        if trait_runs:
            trait_runs.append((' · ', _SCOUT_DOT, False))
        trait_runs.append((tag, col, is_b))
    if not trait_runs:
        raw_trait = str(scout.get('traitText') or '').strip()
        if raw_trait:
            trait_runs.append((raw_trait, _SCOUT_IVORY, False))
    if trait_runs:
        groups.append(trait_runs)

    sample_lbl = _scout_sample_label(scout)
    groups.append([(sample_lbl, _SCOUT_SAMPLE, False)])
    return groups


def _measure_scout_groups(
    groups: list[list[tuple[str, tuple[int, int, int, int], bool]]],
    font_size: int,
    sep_w: float,
) -> float:
    if not groups:
        return 0.0
    total = 0.0
    for idx, grp in enumerate(groups):
        if idx > 0:
            total += sep_w
        for txt, _, is_b in grp:
            total += hx.measure_mixed(txt, font_size, bold=is_b, numeric_ascii=True)
    return total


def fit_jungler_scout_groups(
    scout: dict[str, Any] | None,
    max_width: float,
    start_size: int,
    min_size: int,
    sep_w: float,
) -> tuple[list[list[tuple[str, tuple[int, int, int, int], bool]]], int, float] | None:
    """Fit color-coded scout groups into `max_width` via graceful compaction without dropping head or sample count."""
    base_groups = build_jungler_scout_display_groups(scout)
    if not base_groups:
        return None
    hi = max(9, int(start_size))
    lo = max(9, min(hi, int(min_size)))
    limit = max(40.0, float(max_width))

    # Build progressive compaction candidates: full -> trim sameChamp -> trim objective -> drop traits -> drop gank
    candidates: list[list[list[tuple[str, tuple[int, int, int, int], bool]]]] = [base_groups]
    if len(base_groups) >= 3:
        # Candidate 2: drop same-champ suffix from opening group if present
        c2 = [list(g) for g in base_groups]
        if len(c2[1]) >= 3:
            c2[1] = [c2[1][0]]
            candidates.append(c2)

        # Candidate 3: keep only first trait run if multiple traits exist
        base_c3 = c2 if len(candidates) > 1 else [list(g) for g in base_groups]
        if len(base_c3) >= 4:
            # Find trait group (immediately before sample group)
            t_idx = len(base_c3) - 2
            if t_idx >= 2 and len(base_c3[t_idx]) >= 3:
                c3 = [list(g) for g in base_c3]
                c3[t_idx] = [c3[t_idx][0]]
                candidates.append(c3)

        # Candidate 4: drop trait group while keeping head + opening + gank + sample
        if len(base_c3) >= 4:
            c4 = [list(g) for g in base_c3[:-2]] + [list(base_c3[-1])]
            candidates.append(c4)

        # Candidate 5: keep head + opening + sample
        if len(base_c3) >= 3:
            c5 = [list(base_c3[0]), list(base_c3[1]), list(base_c3[-1])]
            candidates.append(c5)

    for cand in candidates:
        for sz in range(hi, lo - 1, -1):
            sw = max(6.0, sep_w * (0.82 if sz < hi else 1.0))
            w = _measure_scout_groups(cand, sz, sw)
            if w <= limit:
                return cand, sz, sw

    # Final safety fallback at min_size: preserve head + sample intact, ellipsize middle if needed.
    sw = max(6.0, sep_w * 0.78)
    head = list(base_groups[0])
    sample = list(base_groups[-1])
    if len(base_groups) == 2:
        head_w = _measure_scout_groups([head], lo, sw)
        rem = max(24.0, limit - head_w - sw)
        clipped = hx.fit_mixed_text(sample[0][0], rem, lo, bold=sample[0][2], numeric_ascii=True)
        return [head, [(clipped, sample[0][1], sample[0][2])]], lo, sw

    mid_txt = base_groups[1][0][0]
    mid_col = base_groups[1][0][1]
    mid_b = base_groups[1][0][2]
    fixed_w = _measure_scout_groups([head], lo, sw) + _measure_scout_groups([sample], lo, sw) + 2.0 * sw
    rem = limit - fixed_w
    if rem >= 28.0:
        clipped_mid = hx.fit_mixed_text(mid_txt, rem, lo, bold=mid_b, numeric_ascii=True)
        return [head, [(clipped_mid, mid_col, mid_b)], sample], lo, sw
    return [head, sample], lo, sw


def draw_jungler_scout_inline_content(
    img: Image.Image,
    x0: float,
    x1: float,
    cy: float,
    groups: list[list[tuple[str, tuple[int, int, int, int], bool]]],
    font_size: int,
    sep_w: float,
    *,
    centered: bool = True,
    div_half_h: float = 5.5,
    diamond_r: float = 2.6,
    stroke_width: int = 1,
) -> None:
    """Render fitted enemy jungler scout groups with subtle gold dividers onto `img`."""
    if not groups:
        return
    draw = ImageDraw.Draw(img)
    lead_w = (2.0 * diamond_r + max(5.0, sep_w * 0.48)) if diamond_r > 0 else 0.0
    content_w = _measure_scout_groups(groups, font_size, sep_w)
    total_w = lead_w + content_w
    if centered:
        cur_x = (x0 + x1) / 2.0 - total_w / 2.0
    else:
        cur_x = float(x0)

    if diamond_r > 0:
        hx.draw_hex_diamond(draw, cur_x + diamond_r, cy, diamond_r, _SCOUT_GOLD)
        cur_x += lead_w

    for idx, grp in enumerate(groups):
        if idx > 0:
            div_x = round(cur_x + sep_w / 2.0)
            draw.line((div_x, round(cy - div_half_h), div_x, round(cy + div_half_h)), fill=_SCOUT_DIV, width=1)
            cur_x += sep_w
        for txt, col, is_b in grp:
            cur_x += hx.draw_mixed_text(
                draw, cur_x, cy, txt, font_size, col,
                bold=is_b, numeric_ascii=True,
                stroke_width=stroke_width, stroke_fill=_LOAD_STROKE,
            )


def compute_loading_jungler_scout_rect(width: int, height: int) -> dict[str, Any] | None:
    """Compute non-overlapping bottom-center safe rect below the lower 5 loading cards.

    Strictly guarantees `top > bottom_card_bottom` and `bottom <= height` across 1280x720,
    1600x900, 1920x1080, 2560x1440, 2560x1080 (21:9), and 1920x1200 (16:10).
    """
    slots_bot = loading_slot_rects(width, height, 1)
    if not slots_bot:
        return None
    scale = float(slots_bot[0]['scale'])
    card_bot = int(slots_bot[0]['card'][3])
    grid_l = int(slots_bot[0]['card'][0])
    grid_r = int(slots_bot[-1]['card'][2])
    grid_cx = (grid_l + grid_r) / 2.0
    grid_w = max(120, grid_r - grid_l)

    avail_bot = height - card_bot
    if avail_bot < 16:
        return None

    pref_h = max(17, round(52.0 * scale))
    max_h = max(15, avail_bot - 2)
    cap_h = min(pref_h, max_h)
    top_gap = min(max(1, round(10.0 * scale)), max(1, (avail_bot - cap_h) // 2))
    cap_y = card_bot + top_gap
    if cap_y + cap_h > height:
        cap_y = max(card_bot + 1, height - cap_h)
    if cap_y <= card_bot or cap_y + cap_h > height:
        return None

    max_w = min(width - 12, grid_w)
    return {
        'scale': scale,
        'cardBot': card_bot,
        'gridLeft': grid_l,
        'gridRight': grid_r,
        'gridCx': grid_cx,
        'maxWidth': max_w,
        'top': cap_y,
        'height': cap_h,
        'bottom': cap_y + cap_h,
    }


def render_loading_jungler_scout_bar(
    scout: dict[str, Any] | None,
    width: int,
    height: int,
) -> tuple[Image.Image, tuple[int, int]] | None:
    """Render the bottom-center translucent obsidian-gold enemy jungler scout capsule on loading screen."""
    if not isinstance(scout, dict):
        return None
    geo = compute_loading_jungler_scout_rect(width, height)
    if geo is None:
        return None

    scale = float(geo['scale'])
    cap_h = int(geo['height'])
    max_w = int(geo['maxWidth'])

    pad_x = max(10, round(24.0 * scale))
    diamond_r = max(2.0, round(4.8 * scale))
    lead_w = 2.0 * diamond_r + max(5.0, round(12.0 * scale))
    sep_w = max(10.0, round(26.0 * scale))

    start_sz = max(10, min(cap_h - 6, round(25.0 * scale)))
    min_sz = max(9, min(start_sz, round(18.0 * scale)))
    avail_text_w = max(40.0, max_w - 2.0 * pad_x - lead_w)

    fitted = fit_jungler_scout_groups(scout, avail_text_w, start_sz, min_sz, sep_w)
    if fitted is None:
        return None
    groups, font_sz, used_sep = fitted

    content_w = lead_w + _measure_scout_groups(groups, font_sz, used_sep)
    cap_w = min(max_w, max(120, int(round(content_w + 2.0 * pad_x))))

    # Build translucent obsidian pill with fine antique-gold 1px border & top highlight
    y_t = np.linspace(0.0, 1.0, cap_h, dtype=np.float32)[:, None]
    arr = np.zeros((cap_h, cap_w, 4), dtype=np.uint8)
    for ch, (t_v, b_v) in enumerate(((10.0, 5.0), (16.0, 9.0), (26.0, 16.0))):
        arr[:, :, ch] = np.rint(t_v + (b_v - t_v) * y_t).astype(np.uint8)
    arr[:, :, 3] = np.rint(224.0 + 14.0 * y_t).astype(np.uint8)

    radius = max(4, min(cap_h // 2, round(10.0 * scale)))
    mask = Image.new('L', (cap_w, cap_h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, cap_w - 1, cap_h - 1), radius=radius, fill=255)
    img = Image.fromarray(arr, mode='RGBA')
    img.putalpha(ImageChops.multiply(img.getchannel('A'), mask))

    border_layer = Image.new('RGBA', (cap_w, cap_h), (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(border_layer)
    bdraw.rounded_rectangle(
        (0, 0, cap_w - 1, cap_h - 1),
        radius=radius,
        outline=(200, 170, 110, 198),
        width=1,
    )
    img.alpha_composite(border_layer)
    if cap_w > 2 * radius + 12 and cap_h >= 6:
        hx.draw_arch_hline(img, radius + 2, cap_w - radius - 3, 1, color=hx.GOLD_SPECULAR, alpha=46, feather=max(6, cap_w // 8))

    draw_jungler_scout_inline_content(
        img,
        pad_x,
        cap_w - pad_x,
        cap_h / 2.0,
        groups,
        font_sz,
        used_sep,
        centered=True,
        div_half_h=max(3.5, cap_h * 0.24),
        diamond_r=diamond_r,
        stroke_width=1,
    )

    cap_x = round(float(geo['gridCx']) - cap_w / 2.0)
    cap_x = max(4, min(width - cap_w - 4, cap_x))
    return img, (cap_x, int(geo['top']))
