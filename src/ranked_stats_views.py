"""Native Hextech renderers for read-only ranked player statistics.

Covers:
  1. Compact text formatting for ChampSelect teammate strips.
  2. Loading screen ranked stats overlay rows (aligned to the 2x5 native cards).
  3. In-game Tab scoreboard ranked stats board (click-through, top-center Hextech sheet).

Pure Pillow rendering — no network calls, no window/input hooks.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

import panel_design as data

# Native Hextech palette matching panel_tactical.py / draft_attached.py
HEX_BG = (9, 20, 27, 244)
HEX_CARD = (13, 31, 41, 246)
HEX_SELF_BG = (26, 27, 21, 248)
HEX_BORDER_GOLD = (200, 170, 110, 255)
HEX_BORDER_DARK = (120, 90, 40, 255)
HEX_RULE = (70, 65, 46, 255)
HEX_IVORY = (240, 230, 210, 255)
HEX_MUTED = (180, 174, 158, 255)
HEX_POS = (137, 228, 201, 255)
HEX_NEG = (245, 151, 143, 255)
HEX_BLUE = (98, 202, 211, 255)
HEX_RED = (235, 130, 124, 255)

TIER_COLORS = {
    'IRON': (184, 178, 170, 255),
    'BRONZE': (216, 160, 122, 255),
    'SILVER': (207, 220, 232, 255),
    'GOLD': (240, 208, 138, 255),
    'PLATINUM': (140, 224, 210, 255),
    'EMERALD': (125, 232, 178, 255),
    'DIAMOND': (148, 196, 255, 255),
    'MASTER': (216, 168, 255, 255),
    'GRANDMASTER': (255, 148, 144, 255),
    'CHALLENGER': (255, 226, 138, 255),
    'NONE': (255, 243, 220, 255),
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
_APEX_TIERS = frozenset(('MASTER', 'GRANDMASTER', 'CHALLENGER'))

# Native loading-screen readout palette (matches loading_card_readings.py frameless aesthetic)
_LOAD_STROKE = (5, 10, 14, 228)
_LOAD_HIDDEN_INK = (176, 171, 158, 240)
_LOAD_WR_NEUTRAL = (242, 232, 212, 255)
_LOAD_WR_HIGH = (150, 230, 190, 255)
_LOAD_WR_LOW = (242, 159, 151, 255)
_LOAD_DOT_INK = (156, 150, 132, 220)
_LOAD_KDA_INK = (224, 206, 162, 255)
_LOAD_STREAK_WIN = (134, 232, 186, 255)
_LOAD_STREAK_LOSS = (244, 150, 142, 255)
_LOAD_SELF_GOLD = (255, 223, 155, 255)

# Loading card geometry — 100% aligned with loading_card_readings.py (4K 3840x2160 reference).
# Each native loading card has a dark safe-zone directly LEFT of the circular portrait:
#   - Card inner left border: center - 252
#   - Top-right diagonal bevel above portrait: center - 88 (y = row_top + 8..18)
#   - Portrait circle left edge: center - 55 (y = row_top + 36..66)
#   - Summoner name starts below at y = row_top + 93
# Centering our frameless readout at x = center - 158 (exact mirror of the two summoner
# spells on the right at +157.5) with width 160px ([center - 238, center - 78]) and height
# 74px matches loading_card_readings.py pixel-for-pixel and guarantees zero overlap.
LOAD_CENTERS = (730, 1322, 1915, 2505, 3097)
LOAD_ROW_TOPS = (885, 1932)
LOAD_READOUT_OFFSET = 158
LOAD_READOUT_WIDTH = 160
LOAD_LINE1_MAX_WIDTH = 142
LOAD_LINE2_MAX_WIDTH = 154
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
    """Format compact primary line for loading card readout (e.g. '翡翠I 64', '大师 124', '隐藏/暂无')."""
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


def format_loading_subline_parts(player: dict[str, Any] | None) -> list[tuple[str, tuple[int, int, int, int]]]:
    """Return colored (text, rgba) segments for loading card secondary line."""
    if not isinstance(player, dict) or player.get('status') != 'ok':
        return []
    primary = player.get('primaryRank') or {}
    wr = primary.get('winRate') if isinstance(primary, dict) and primary.get('games', 0) > 0 else player.get('recentWinRate')
    streak = str(player.get('streakTag') or '').strip()
    kda = player.get('kda')

    wr_part = (f'{wr * 100:.0f}%', _loading_wr_color(wr)) if isinstance(wr, (int, float)) else None
    tail_part: tuple[str, tuple[int, int, int, int]] | None = None
    if streak:
        tail_col = _LOAD_STREAK_WIN if '连胜' in streak else (_LOAD_STREAK_LOSS if '连败' in streak else _LOAD_KDA_INK)
        tail_part = (streak, tail_col)
    elif isinstance(kda, (int, float)):
        tail_part = (f'{kda:.1f}KDA', _LOAD_KDA_INK)

    if wr_part and tail_part:
        return [wr_part, (' · ', _LOAD_DOT_INK), tail_part]
    if wr_part:
        return [(f'{wr_part[0]} 胜率', wr_part[1])]
    if tail_part:
        return [tail_part]
    return []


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


@lru_cache(maxsize=96)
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


def order_loading_team_players(
    players: list[dict[str, Any]],
    *,
    card_row: list[int | None] | None = None,
) -> list[dict[str, Any] | None]:
    """Order 5 team players to match physical loading-screen columns (I5).

    Priority:
      1. Exact physical `card_row` champion ID sequence from `loadingRoster['cardRows']`
      2. Canonical SR lane order (`top`, `jungle`, `middle`, `bottom`, `utility`) when distinct
      3. Original API order
    """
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
            # Fill any remaining None slots with unmatched players if lengths allow.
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
    if wr >= 0.54:
        return HEX_POS
    if wr <= 0.46:
        return HEX_NEG
    return HEX_IVORY


def format_compact_summary(player: dict[str, Any] | None) -> tuple[str, str]:
    """Return two concise lines (headline, subline) for a player's ranked stats."""
    if not isinstance(player, dict) or player.get('status') != 'ok':
        return '隐藏/暂无', ''
    tier = player.get('tierLabel') or '未定级'
    primary = player.get('primaryRank') or {}
    season_wr = primary.get('winRate')
    recent_wr = player.get('recentWinRate')
    recent_n = int(player.get('recentGames') or 0)
    kda = player.get('kda')
    streak = player.get('streakTag') or ''

    headline = tier
    if season_wr is not None and primary.get('games', 0) > 0:
        headline = f'{tier} · {season_wr * 100:.0f}%'
    elif recent_wr is not None and recent_n > 0:
        headline = f'{tier} · 近{recent_n}场{recent_wr * 100:.0f}%'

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


def _fit_font_size(
    draw: ImageDraw.ImageDraw,
    text: str,
    max_width: float,
    start_size: int,
    min_size: int,
    *,
    bold: bool = True,
    stroke: int = 1,
) -> tuple[ImageFont.FreeTypeFont, str]:
    """Pick the largest font size in [min_size, start_size] that fits text within max_width."""
    hi = max(9, int(start_size))
    lo = max(9, min(hi, int(min_size)))
    limit = max(8.0, float(max_width) - 2.0 * stroke)
    for sz in range(hi, lo - 1, -1):
        f = _font(sz, bold=bold)
        if draw.textlength(text, font=f) <= limit:
            return f, text
    f = _font(lo, bold=bold)
    clipped = text
    while len(clipped) > 2 and draw.textlength(clipped, font=f) > limit:
        clipped = clipped[:-2] + '…'
    return f, clipped


def _draw_centered_text(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    text: str,
    font_obj: ImageFont.FreeTypeFont,
    fill: tuple[int, int, int, int],
    *,
    stroke: int = 1,
) -> None:
    """Draw single-color text centered on (cx, cy) with native dark contrast halo."""
    if not text:
        return
    a, b, c, d = font_obj.getbbox(text)
    x = round(cx - (a + c) / 2.0)
    y = round(cy - (b + d) / 2.0)
    draw.text((x, y), text, font=font_obj, fill=fill, stroke_width=stroke, stroke_fill=_LOAD_STROKE)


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
) -> None:
    """Draw multi-colored segments on one shared baseline, centered on (cx, cy)."""
    if not segments:
        return
    limit = max(8.0, float(max_width) - 2.0 * stroke)

    # Candidate layouts from most spacious to most compact (never overflowing cell bounds)
    candidates: list[list[tuple[str, tuple[int, int, int, int]]]] = [segments]
    if len(segments) == 3 and segments[1][0] == ' · ':
        candidates.append([segments[0], ('·', segments[1][1]), segments[2]])
        if segments[2][0].endswith('KDA'):
            candidates.append([segments[0], ('·', segments[1][1]), (segments[2][0][:-2], segments[2][1])])
        candidates.append([segments[0]])

    chosen_segs = candidates[-1]
    chosen_font = _font(max(9, min_size), bold=bold)
    hi = max(9, int(start_size))
    lo = max(9, min(hi, int(min_size)))
    found = False
    for cand in candidates:
        full = ''.join(t for t, _ in cand)
        for sz in range(hi, lo - 1, -1):
            f = _font(sz, bold=bold)
            if draw.textlength(full, font=f) <= limit:
                chosen_segs = cand
                chosen_font = f
                found = True
                break
        if found:
            break

    full = ''.join(t for t, _ in chosen_segs)
    if not full:
        return
    # Compute shared baseline using full string bbox so every segment aligns cleanly.
    a, b, c, d = chosen_font.getbbox(full)
    total_w = draw.textlength(full, font=chosen_font)
    cur_x = cx - total_w / 2.0
    y = round(cy - (b + d) / 2.0)
    for seg_text, seg_color in chosen_segs:
        draw.text((round(cur_x), y), seg_text, font=chosen_font, fill=seg_color,
                  stroke_width=stroke, stroke_fill=_LOAD_STROKE)
        cur_x += draw.textlength(seg_text, font=chosen_font)


def render_loading_ranked_row(
    players: list[dict[str, Any] | None],
    width: int,
    height: int,
    side_index: int,
    *,
    card_row: list[int | None] | None = None,
) -> tuple[Image.Image, tuple[int, int]] | None:
    """Render one 5-slot frameless ranked stats strip in the dark zone left of each loading portrait.

    Uses the exact 4K card geometry and frameless typography style of `loading_card_readings.py`:
    centered at x = center - 158 (mirroring the summoner spells on the right), y = row_top,
    height 74px in 4K — strictly transparent background, zero rectangle boxes or borders,
    never touching splash art above, portrait circle on the right, or summoner name below.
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
            h_font, h_text = _fit_font_size(cdraw, '隐藏/暂无', max_w1, hidden_sz, max(9, round(16 * scale)),
                                            bold=False, stroke=stroke)
            _draw_centered_text(cdraw, cx, cell_h * 0.5, h_text, h_font, _LOAD_HIDDEN_INK, stroke=stroke)
        else:
            tier_txt = format_loading_tier(player)
            sub_parts = format_loading_subline_parts(player)
            primary = player.get('primaryRank') or {}
            tier_key = str(primary.get('tier') or 'NONE').upper() if isinstance(primary, dict) else 'NONE'
            if player.get('isSelf') and tier_key in ('', 'NONE', 'UNRANKED'):
                t_col = _LOAD_SELF_GOLD
            else:
                t_col = tier_color(player)

            t_font, t_fitted = _fit_font_size(cdraw, tier_txt, max_w1, size1_hi, size1_lo, bold=True, stroke=stroke)
            if sub_parts:
                cy1 = round(20 * scale)
                cy2 = round(53 * scale)
                # Ensure vertical separation when scale is small (e.g. 720p where minimum font is 9px)
                if cy2 - cy1 < 12:
                    cy1 = max(6, round(cell_h * 0.27))
                    cy2 = min(cell_h - 6, round(cell_h * 0.74))
                _draw_centered_text(cdraw, cx, cy1, t_fitted, t_font, t_col, stroke=stroke)
                _draw_centered_segments(cdraw, cx, cy2, sub_parts, max_w2, size2_hi, size2_lo,
                                        bold=True, stroke=stroke)
            else:
                _draw_centered_text(cdraw, cx, cell_h * 0.5, t_fitted, t_font, t_col, stroke=stroke)

        paste_x = centers[idx] - offset_x - cell_w // 2 - strip_left
        image.alpha_composite(cell, (paste_x, 0))

    return (image, (strip_left, strip_top)) if drawn else None


def _player_visible_gold(
    player: dict[str, Any] | None,
    team_key: str,
    item_gold: dict[str, Any] | None,
) -> int | None:
    if not isinstance(player, dict) or not isinstance(item_gold, dict):
        return None
    cid = player.get('championId')
    if type(cid) is not int or cid <= 0:
        return None
    by_tc = item_gold.get('byTeamChampion')
    if isinstance(by_tc, dict) and (team_key, cid) in by_tc:
        return int(by_tc[(team_key, cid)])
    by_c = item_gold.get('byChampionId')
    if isinstance(by_c, dict) and cid in by_c:
        return int(by_c[cid])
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
            return (242, 212, 130, 255)   # Soft Hextech gold highlight for lane gold lead
        if diff <= -300:
            return (136, 134, 126, 225)   # Dim gray for trailing opponent
    return (214, 208, 194, 245)


def render_tab_ranked_board(
    team_one: list[dict[str, Any]],
    team_two: list[dict[str, Any]],
    width: int,
    height: int,
    *,
    queue_id: int | None = None,
    item_gold: dict[str, Any] | None = None,
) -> tuple[Image.Image, tuple[int, int]] | None:
    """Render a compact Hextech 5v5 ranked stats overlay above the in-game Tab scoreboard."""
    if width < 800 or height < 600 or (not team_one and not team_two):
        return None
    from ranked_insights import format_gold_compact

    has_gold = bool(
        isinstance(item_gold, dict)
        and (item_gold.get('byChampionId') or item_gold.get('orderTotal') or item_gold.get('chaosTotal'))
    )
    scale = max(0.6, min(height / 1080.0, width / 1920.0, 2.2))
    logical_w = 1120 if has_gold else 1040
    logical_h = 224
    pw = min(width - 16, round(logical_w * scale))
    ph = min(round(height * 0.24), round(logical_h * scale))
    s = min(pw / logical_w, ph / logical_h)
    img_w = round(logical_w * s)
    img_h = round(logical_h * s)

    img = Image.new('RGBA', (img_w, img_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    def px(v: float) -> int:
        return round(v * s)

    # Outer Hextech frame
    draw.rounded_rectangle((0, 0, img_w - 1, img_h - 1), radius=max(4, px(8)),
                           fill=HEX_BG, outline=HEX_BORDER_GOLD, width=max(1, px(1.2)))
    draw.rounded_rectangle((px(3), px(3), img_w - 1 - px(3), img_h - 1 - px(3)),
                           radius=max(3, px(6)), outline=HEX_RULE, width=1)

    head_font = _font(px(13), bold=True)
    row_font = _font(px(12), bold=True)
    num_font = _font(px(12), bold=True, numeric=True)
    tag_font = _font(px(11), bold=True)

    mode_label = '单双排战绩速览' if queue_id == 420 else ('灵活排位战绩速览' if queue_id == 440 else '排位战绩速览')
    blue_title = '蓝方阵容'
    red_title = '红方阵容'
    blue_w = draw.textlength(blue_title, font=head_font)
    draw.text((px(16), px(9)), blue_title, font=head_font, fill=HEX_BLUE)
    tw = draw.textlength(mode_label, font=head_font)
    draw.text(((img_w - tw) / 2, px(9)), mode_label, font=head_font, fill=HEX_BORDER_GOLD)
    rw = draw.textlength(red_title, font=head_font)
    draw.text((img_w - px(16) - rw, px(9)), red_title, font=head_font, fill=HEX_RED)

    # Team visible equipment gold totals placed cleanly beside each side label (zero overlap with center title)
    mid_x = img_w // 2
    if has_gold and isinstance(item_gold, dict):
        order_g = int(item_gold.get('orderTotal') or 0)
        chaos_g = int(item_gold.get('chaosTotal') or 0)
        if order_g > 0 or chaos_g > 0:
            blue_col = (242, 212, 130, 255) if order_g >= chaos_g + 500 else HEX_MUTED
            red_col = (242, 212, 130, 255) if chaos_g >= order_g + 500 else HEX_MUTED
            b_txt = f'装备 {format_gold_compact(order_g)}'
            r_txt = f'装备 {format_gold_compact(chaos_g)}'
            r_gold_w = draw.textlength(r_txt, font=row_font)
            draw.text((px(16) + blue_w + px(14), px(10)), b_txt, font=row_font, fill=blue_col)
            draw.text((img_w - px(16) - rw - px(14) - r_gold_w, px(10)), r_txt, font=row_font, fill=red_col)

    draw.line((px(12), px(32), img_w - px(12), px(32)), fill=HEX_RULE, width=1)
    # Center vertical divider
    draw.line((mid_x, px(36), mid_x, img_h - px(10)), fill=HEX_RULE, width=1)

    def _draw_side(
        players: list[dict[str, Any]],
        opponents: list[dict[str, Any]],
        team_key: str,
        opp_team_key: str,
        x_start: int,
        col_w: int,
    ) -> None:
        row_h = px(35)
        y0 = px(38)
        avatar_sz = max(14, px(26))
        gold_col_w = px(48) if has_gold else 0
        for idx in range(5):
            y = y0 + idx * row_h
            p = players[idx] if idx < len(players) else None
            if p is None:
                continue
            opp = _find_lane_opponent(p, opponents, idx)
            is_self = bool(p.get('isSelf'))
            if is_self:
                draw.rounded_rectangle((x_start + px(4), y + px(1), x_start + col_w - px(6), y + row_h - px(2)),
                                       radius=px(4), fill=HEX_SELF_BG, outline=HEX_BORDER_DARK, width=1)
            cid = p.get('championId')
            ax = x_start + px(10)
            ay = y + (row_h - avatar_sz) // 2
            portrait = _circle_portrait(cid, avatar_sz) if cid else None
            draw.ellipse((ax - 1, ay - 1, ax + avatar_sz, ay + avatar_sz),
                         fill=HEX_CARD, outline=HEX_BORDER_GOLD if is_self else HEX_BORDER_DARK, width=1)
            if portrait is not None:
                img.alpha_composite(portrait, (ax, ay))

            tx = ax + avatar_sz + px(8)
            ty = y + (row_h - px(14)) // 2

            # Always render visible item gold column even if ranked stats are hidden!
            if has_gold:
                my_g = _player_visible_gold(p, team_key, item_gold)
                opp_g = _player_visible_gold(opp, opp_team_key, item_gold)
                g_txt = format_gold_compact(my_g) if my_g is not None else '—'
                gw = draw.textlength(g_txt, font=num_font)
                draw.text((x_start + col_w - px(12) - gw, ty), g_txt,
                          font=num_font, fill=_gold_value_color(my_g, opp_g))

            if p.get('status') != 'ok':
                draw.text((tx, ty), '隐藏/暂无', font=row_font, fill=HEX_MUTED)
                continue

            tier_txt = p.get('tierLabel') or '未定级'
            draw.text((tx, ty), tier_txt, font=row_font, fill=tier_color(p))

            primary = p.get('primaryRank') or {}
            wr = primary.get('winRate') if primary.get('games', 0) > 0 else p.get('recentWinRate')
            wr_txt = f'{wr * 100:.0f}%' if wr is not None else '—'
            games_n = primary.get('games') or p.get('recentGames') or 0
            wr_full = f'{wr_txt}({games_n}场)' if games_n > 0 else '—'
            draw.text((x_start + px(170), ty), wr_full, font=row_font, fill=wr_color(wr))

            kda = p.get('kda')
            kda_txt = f'KDA {kda:.1f}' if kda is not None else 'KDA —'
            draw.text((x_start + px(266), ty), kda_txt, font=num_font, fill=HEX_IVORY)

            champ_g = int(p.get('champGames') or 0)
            champ_wr = p.get('champWinRate')
            champ_txt = f'英雄 {champ_wr * 100:.0f}%/{champ_g}' if (champ_g > 0 and champ_wr is not None) else ''
            if champ_txt:
                draw.text((x_start + px(342), ty), champ_txt, font=tag_font, fill=HEX_MUTED)

            streak = p.get('streakTag') or ''
            if streak:
                s_col = HEX_POS if '连胜' in streak else HEX_NEG
                sw = draw.textlength(streak, font=tag_font)
                right_edge = x_start + col_w - px(12) - (gold_col_w + px(6) if has_gold else 0)
                draw.text((right_edge - sw, ty), streak, font=tag_font, fill=s_col)

    half_w = mid_x - px(4)
    _draw_side(team_one, team_two, 'ORDER', 'CHAOS', px(4), half_w)
    _draw_side(team_two, team_one, 'CHAOS', 'ORDER', mid_x + px(4), img_w - mid_x - px(8))

    anchor_x = (width - img_w) // 2
    anchor_y = max(4, round(height * 0.012))
    return img, (anchor_x, anchor_y)
