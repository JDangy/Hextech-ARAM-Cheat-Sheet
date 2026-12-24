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

# Loading card geometry — 100% aligned with loading_card_readings.py (4K 3840x2160 reference).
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
    mask = Image.new('L', (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    mask = mask.resize((size, size), Image.Resampling.BOX)
    face.putalpha(ImageChops.multiply(face.getchannel('A'), mask))
    return face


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
    if not segments:
        return
    limit = max(8.0, float(max_width) - 2.0 * stroke)

    candidates: list[list[tuple[str, tuple[int, int, int, int]]]] = [segments]
    if len(segments) == 3 and segments[1][0] == ' · ':
        candidates.append([segments[0], ('·', segments[1][1]), segments[2]])
        if segments[2][0].endswith('KDA'):
            candidates.append([segments[0], ('·', segments[1][1]), (segments[2][0][:-2], segments[2][1])])
        candidates.append([segments[0]])

    chosen_segs = candidates[-1]
    chosen_sz = max(9, int(min_size))
    hi = max(9, int(start_size))
    lo = max(9, min(hi, int(min_size)))
    found = False
    for cand in candidates:
        full = ''.join(t for t, _ in cand)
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
            h_sz, h_text = _fit_mixed_size('隐藏/暂无', max_w1, hidden_sz, max(9, round(16 * scale)),
                                           bold=False, stroke=stroke)
            hx.draw_mixed_text(
                cdraw, cx, cell_h * 0.5, h_text, h_sz, _LOAD_HIDDEN_INK,
                bold=False, numeric_ascii=True, align='center',
                stroke_width=stroke, stroke_fill=_LOAD_STROKE,
            )
        else:
            tier_txt = format_loading_tier(player)
            sub_parts = format_loading_subline_parts(player)
            primary = player.get('primaryRank') or {}
            tier_key = str(primary.get('tier') or 'NONE').upper() if isinstance(primary, dict) else 'NONE'
            if player.get('isSelf') and tier_key in ('', 'NONE', 'UNRANKED'):
                t_col = _LOAD_SELF_GOLD
            else:
                t_col = tier_color(player)

            t_sz, t_fitted = _fit_mixed_size(tier_txt, max_w1, size1_hi, size1_lo, bold=True, stroke=stroke)
            if sub_parts:
                cy1 = round(20 * scale)
                cy2 = round(53 * scale)
                if cy2 - cy1 < 12:
                    cy1 = max(6, round(cell_h * 0.27))
                    cy2 = min(cell_h - 6, round(cell_h * 0.74))
                hx.draw_mixed_text(
                    cdraw, cx, cy1, t_fitted, t_sz, t_col,
                    bold=True, numeric_ascii=True, align='center',
                    stroke_width=stroke, stroke_fill=_LOAD_STROKE,
                )
                _draw_centered_segments(cdraw, cx, cy2, sub_parts, max_w2, size2_hi, size2_lo,
                                        bold=True, stroke=stroke)
            else:
                hx.draw_mixed_text(
                    cdraw, cx, cell_h * 0.5, t_fitted, t_sz, t_col,
                    bold=True, numeric_ascii=True, align='center',
                    stroke_width=stroke, stroke_fill=_LOAD_STROKE,
                )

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
            return hx.SEM_GOLD_LEAD          # Restrained warm antique gold for lane gold lead
        if diff <= -300:
            return (142, 138, 128, 224)      # Quiet muted ash for trailing opponent
    return (214, 206, 190, 245)


def _draw_self_row_wash(image: Image.Image, x0: int, y0: int, width: int, height: int) -> None:
    """Draw a soft horizontally-tapered obsidian-gold wash behind the local player's row (no hard box)."""
    w = max(8, int(width))
    h = max(4, int(height))
    u = np.linspace(0.0, 1.0, w, dtype=np.float32)
    # Strongest near left accent bar, dissolving smoothly toward right
    alpha = (1.0 - (u ** 1.45) * 0.78) * 96.0
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[:, :, 0] = 200
    arr[:, :, 1] = 166
    arr[:, :, 2] = 96
    arr[:, :, 3] = np.rint(np.clip(alpha, 0, 255)).astype(np.uint8)[None, :]
    image.alpha_composite(Image.fromarray(arr, mode='RGBA'), (int(x0), int(y0)))
    # Crisp 2px antique gold vertical accent on the far left of the row
    draw = ImageDraw.Draw(image)
    draw.rectangle((x0, y0 + 2, x0 + 1, y0 + h - 3), fill=(*hx.GOLD_BRIGHT, 235))


def render_tab_ranked_board(
    team_one: list[dict[str, Any]],
    team_two: list[dict[str, Any]],
    width: int,
    height: int,
    *,
    queue_id: int | None = None,
    item_gold: dict[str, Any] | None = None,
) -> tuple[Image.Image, tuple[int, int]] | None:
    """Render a frameless alpha-feathered Hextech 5v5 ranked stats banner above the in-game Tab scoreboard."""
    if width < 800 or height < 600 or (not team_one and not team_two):
        return None
    from ranked_insights import format_gold_compact

    has_gold = bool(
        isinstance(item_gold, dict)
        and (item_gold.get('byChampionId') or item_gold.get('orderTotal') or item_gold.get('chaosTotal'))
    )
    scale = max(0.6, min(height / 1080.0, width / 1920.0, 2.2))
    logical_w = 1260 if has_gold else 1180
    logical_h = 244
    pw = min(width - 16, round(logical_w * scale))
    ph = min(round(height * 0.245), round(logical_h * scale))
    s = min(pw / logical_w, ph / logical_h)
    img_w = round(logical_w * s)
    img_h = round(logical_h * s)

    def px(v: float) -> int:
        return round(v * s)

    wing_fade = max(24, px(54))
    img = hx.render_feathered_banner(
        img_w,
        img_h,
        fade_x=wing_fade,
        fade_top=max(6, px(10)),
        rule_y_offset=max(4, px(5)),
    )
    draw = ImageDraw.Draw(img)

    head_sz = max(10, px(13.5))
    sub_head_sz = max(9, px(12.2))
    row_sz = max(10, px(12.8))
    num_sz = max(10, px(13.0))
    tag_sz = max(9, px(11.6))

    safe_l = wing_fade + px(4)
    safe_r = img_w - wing_fade - px(4)
    mid_x = img_w // 2
    head_cy = px(18)

    mode_label = '单双排战绩速览' if queue_id == 420 else ('灵活排位战绩速览' if queue_id == 440 else '排位战绩速览')
    blue_title = '蓝方阵容'
    red_title = '红方阵容'

    # Left team header
    blue_w = hx.draw_mixed_text(
        draw, safe_l, head_cy, blue_title, head_sz, HEX_BLUE,
        bold=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )
    # Center mode title with flanking micro-diamonds
    tw = hx.draw_serif_display(
        draw, mid_x, head_cy, mode_label, head_sz, (*hx.GOLD_BRIGHT, 255),
        align='center', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )
    flank_off = tw / 2.0 + px(11)
    for sign in (-1.0, 1.0):
        hx.draw_hex_diamond(draw, mid_x + sign * flank_off, head_cy, max(1.8, 2.2 * s), (*hx.GOLD_MAIN, 210))

    # Right team header
    red_w = hx.draw_mixed_text(
        draw, safe_r, head_cy, red_title, head_sz, HEX_RED,
        bold=True, align='right', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )

    # Team visible equipment gold totals beside each side header
    if has_gold and isinstance(item_gold, dict):
        order_g = int(item_gold.get('orderTotal') or 0)
        chaos_g = int(item_gold.get('chaosTotal') or 0)
        if order_g > 0 or chaos_g > 0:
            blue_col = hx.SEM_GOLD_LEAD if order_g >= chaos_g + 500 else hx.TEXT_SECONDARY
            red_col = hx.SEM_GOLD_LEAD if chaos_g >= order_g + 500 else hx.TEXT_SECONDARY
            b_txt = f'装备 {format_gold_compact(order_g)}'
            r_txt = f'装备 {format_gold_compact(chaos_g)}'
            b_dot_x = safe_l + blue_w + px(10)
            hx.draw_hex_diamond(draw, b_dot_x, head_cy, max(1.5, 1.8 * s), (*hx.GOLD_ANTIQUE, 165))
            hx.draw_mixed_text(
                draw, b_dot_x + px(8), head_cy, b_txt, sub_head_sz, blue_col,
                bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
            )
            r_dot_x = safe_r - red_w - px(10)
            hx.draw_hex_diamond(draw, r_dot_x, head_cy, max(1.5, 1.8 * s), (*hx.GOLD_ANTIQUE, 165))
            hx.draw_mixed_text(
                draw, r_dot_x - px(8), head_cy, r_txt, sub_head_sz, red_col,
                bold=True, numeric_ascii=True, align='right', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
            )

    # Delicate tapered header separator & subtle vertical center divider
    hx.draw_tapered_divider(
        img, safe_l - px(16), px(34), safe_r + px(16), px(34),
        color=hx.GOLD_ANTIQUE, max_alpha=135, diamond=False,
    )
    hx.draw_tapered_divider(
        img, mid_x, px(40), mid_x, img_h - px(14),
        color=hx.GOLD_ANTIQUE, max_alpha=125, diamond=False,
    )

    def _draw_side(
        players: list[dict[str, Any]],
        opponents: list[dict[str, Any]],
        team_key: str,
        opp_team_key: str,
        x_start: int,
        col_w: int,
    ) -> None:
        nonlocal draw
        row_h = px(38)
        y0 = px(38)
        avatar_sz = max(16, px(28))
        ring_w = max(1, round(1.5 * s))
        gold_col_w = px(50) if has_gold else 0
        side_preset = 'ally' if team_key == 'ORDER' else 'enemy'

        for idx in range(5):
            y = y0 + idx * row_h
            cy = y + row_h / 2.0
            p = players[idx] if idx < len(players) else None
            if p is None:
                continue
            opp = _find_lane_opponent(p, opponents, idx)
            is_self = bool(p.get('isSelf'))

            if is_self:
                _draw_self_row_wash(img, x_start + px(2), y + px(3), col_w - px(10), row_h - px(6))
                draw = ImageDraw.Draw(img)

            # Ultra-faint row hairline separator for horizontal readability without grid clutter
            if idx > 0:
                hx.draw_tapered_divider(
                    img, x_start + px(42), y, x_start + col_w - px(10), y,
                    color=(126, 114, 88), max_alpha=44, diamond=False,
                )
                draw = ImageDraw.Draw(img)

            cid = p.get('championId')
            ax = x_start + px(8)
            ay = y + (row_h - avatar_sz) // 2
            portrait = _circle_portrait(cid, avatar_sz) if cid else None
            hx.composite_metallic_circle(
                img,
                ax,
                ay,
                avatar_sz,
                portrait,
                preset='self' if is_self else side_preset,
                ring_width=ring_w,
            )
            draw = ImageDraw.Draw(img)

            tx = ax + avatar_sz + px(11)

            # Rightmost lane visible equipment gold column (always shown even if ranked stats hidden)
            if has_gold:
                my_g = _player_visible_gold(p, team_key, item_gold)
                opp_g = _player_visible_gold(opp, opp_team_key, item_gold)
                g_txt = format_gold_compact(my_g) if my_g is not None else '—'
                hx.draw_mixed_text(
                    draw,
                    x_start + col_w - px(12),
                    cy,
                    g_txt,
                    num_sz,
                    _gold_value_color(my_g, opp_g),
                    bold=True,
                    numeric_ascii=True,
                    align='right',
                    stroke_width=1,
                    stroke_fill=hx.TEXT_SHADOW,
                )

            if p.get('status') != 'ok':
                hx.draw_mixed_text(
                    draw, tx, cy, '隐藏/暂无', row_sz, HEX_MUTED,
                    bold=False, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
                )
                continue

            # Column 1: Tier label
            tier_txt = p.get('tierLabel') or '未定级'
            hx.draw_mixed_text(
                draw, tx, cy, tier_txt, row_sz, tier_color(p),
                bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
            )

            # Column 2: Winrate (ivory/soft semantic) + games (muted ash)
            primary = p.get('primaryRank') or {}
            wr = primary.get('winRate') if primary.get('games', 0) > 0 else p.get('recentWinRate')
            wr_txt = f'{wr * 100:.0f}%' if wr is not None else '—'
            games_n = primary.get('games') or p.get('recentGames') or 0
            wr_x = x_start + px(176)
            if games_n > 0:
                w_adv = hx.draw_mixed_text(
                    draw, wr_x, cy, wr_txt, num_sz, wr_color(wr),
                    bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
                )
                hx.draw_mixed_text(
                    draw, wr_x + w_adv + px(2), cy, f'({games_n}场)', tag_sz, HEX_MUTED,
                    bold=False, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
                )
            else:
                hx.draw_mixed_text(
                    draw, wr_x, cy, '—', row_sz, HEX_MUTED,
                    bold=False, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
                )

            # Column 3: KDA (muted label + crisp Beaufort ivory numeral)
            kda = p.get('kda')
            kda_x = x_start + px(282)
            lbl_adv = hx.draw_mixed_text(
                draw, kda_x, cy, 'KDA ', tag_sz, HEX_MUTED,
                bold=False, numeric_ascii=False, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
            )
            kda_val = f'{kda:.1f}' if kda is not None else '—'
            hx.draw_mixed_text(
                draw, kda_x + lbl_adv, cy, kda_val, num_sz, HEX_IVORY,
                bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
            )

            # Column 4: Champion games & WR
            champ_g = int(p.get('champGames') or 0)
            champ_wr = p.get('champWinRate')
            if champ_g > 0 and champ_wr is not None:
                champ_txt = f'英雄 {champ_wr * 100:.0f}%/{champ_g}'
                hx.draw_mixed_text(
                    draw, x_start + px(356), cy, champ_txt, tag_sz, hx.TEXT_SECONDARY,
                    bold=False, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
                )

            # Column 5: Streak tag (restrained teal win streak / muted crimson loss streak)
            streak = p.get('streakTag') or ''
            if streak:
                s_col = hx.SEM_TEAL if '连胜' in streak else hx.SEM_NEG
                right_edge = x_start + col_w - px(14) - (gold_col_w + px(8) if has_gold else 0)
                hx.draw_mixed_text(
                    draw, right_edge, cy, streak, tag_sz, s_col,
                    bold=True, numeric_ascii=True, align='right',
                    stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
                )

    left_w = (mid_x - px(6)) - safe_l
    right_x = mid_x + px(8)
    right_w = safe_r - right_x
    _draw_side(team_one, team_two, 'ORDER', 'CHAOS', safe_l, left_w)
    _draw_side(team_two, team_one, 'CHAOS', 'ORDER', right_x, right_w)

    anchor_x = (width - img_w) // 2
    anchor_y = max(4, round(height * 0.010))
    return img, (anchor_x, anchor_y)
