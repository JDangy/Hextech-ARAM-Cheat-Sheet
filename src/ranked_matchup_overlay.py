"""In-game Ranked `~` Playbook-style centered widescreen two-column matchup quick-reference card.

Visual & UX contract (v5 · aligned with docs/images/playbook.png):
  - Shown ONLY while holding `~` (VK_OEM_3) in Ranked (420/440) in-game. Hidden (0 draw cost) otherwise.
  - Purely click-through (`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`), zero focus stealing.
  - Horizontally centered in the upper-middle safe zone (~19-21% screen height), strictly clear
    of bottom-center skill HUD and bottom-right minimap:
      * Solo lanes (top/jungle/mid): spacious ~760x286 two-column card
      * Bot-duo lanes (bottom/utility): ~890x412 side-by-side dual-column + full-width bottom synergy strip
  - Native Playbook architectural aesthetic:
      * Crisp 90-degree deep-obsidian panel + 1px dark-gold outer hairline + soft top inner sheen
      * Subtle hero-side radial atmospheric glow in the header
      * Strong typographic contrast (18-22px bold Beaufort primary figures, quiet muted captions)
      * Zero nested heavy boxes — structured cleanly with 1px architectural hairlines
"""
from __future__ import annotations

from functools import lru_cache
import math
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

import panel_design as data
import ranked_ui_style as hx

# Logical widescreen card dimensions at 1080p (scale = 1.0).
CARD_WIDTH = 760
CARD_HEIGHT = 286
BOT_DUO_CARD_WIDTH = 890
BOT_DUO_CARD_HEIGHT = 412

CURVE_PHASE_KEYS: tuple[str, str, str] = ('early', 'mid', 'late')
CURVE_PHASE_LABELS: tuple[str, str, str] = ('<25m', '25-35m', '35m+')
CURVE_PHASE_NAMES_ZH: tuple[str, str, str] = ('前期', '中期', '后期')
LIVE_GOLD_BUCKET_SIZE = 100

# Restrained Hextech palette tokens
HEX_MY_COLOR = hx.SEM_TEAL               # #2BC4B3 restrained Hextech teal for local player
HEX_MY_BAR_LEFT = (18, 92, 90)
HEX_MY_BAR_RIGHT = (48, 200, 184)
HEX_MY_BAR_DIM_L = (16, 62, 64)
HEX_MY_BAR_DIM_R = (38, 128, 124)
HEX_MY_TIP = (176, 240, 232)

HEX_ENEMY_COLOR = hx.SEM_NEG             # #D96868 restrained muted crimson for opponent
HEX_ENEMY_BAR_LEFT = (104, 42, 44)
HEX_ENEMY_BAR_RIGHT = (212, 102, 98)
HEX_ENEMY_BAR_DIM_L = (72, 34, 36)
HEX_ENEMY_BAR_DIM_R = (146, 76, 74)
HEX_ENEMY_TIP = (242, 178, 172)

HEX_TRACK_BG = (11, 21, 33, 232)
HEX_MID_TICK = (196, 166, 100, 195)

HEX_IVORY = hx.TEXT_IVORY
HEX_GOLD = (223, 192, 122, 255)
HEX_MUTED = hx.TEXT_MUTED
HEX_DIM_NUM = (118, 120, 114, 185)       # Clearly dimmed trailing figure in power-spike comparison
HEX_MY_SOFT = (112, 184, 178, 232)
HEX_ENEMY_SOFT = (186, 118, 116, 228)
HEX_POS = hx.SEM_POS
HEX_NEG = hx.SEM_NEG


def format_matchup_delta_label(delta: float | None) -> tuple[str, str]:
    """Format dual-source matchup delta strictly from MY perspective in plain Chinese.

    Returns `(text, tone)` where tone is `'pos'`, `'neg'`, `'neutral'`, or `'muted'`:
      - `delta >= +0.5%`  -> `打他 +X.X%` (`pos`)
      - `delta <= -0.5%`  -> `难打 -X.X%` (`neg`)
      - `(-0.5%, +0.5%)`  -> `五五开`     (`neutral`)
      - `None`            -> `暂无克制`   (`muted`)
    """
    if not isinstance(delta, (int, float)) or isinstance(delta, bool):
        return '暂无克制', 'muted'
    d_pct = float(delta) * 100.0
    if d_pct >= 0.5:
        return f'打他 +{d_pct:.1f}%', 'pos'
    if d_pct <= -0.5:
        return f'难打 {d_pct:.1f}%', 'neg'
    return '五五开', 'neutral'


def solo_kill_status_tag(my_rate: float | None) -> tuple[str, str]:
    """Return concise status word (`压制`/`均势`/`被压`) and tone from MY solo-kill share."""
    if not isinstance(my_rate, (int, float)) or isinstance(my_rate, bool):
        return '', 'muted'
    r = float(my_rate)
    if r >= 0.515:
        return '压制', 'pos'
    if r <= 0.485:
        return '被压', 'neg'
    return '均势', 'neutral'


def resolve_live_curve_phase(game_time_seconds: float | None) -> int | None:
    """Map live in-game elapsed seconds onto existing power-spike curve buckets:
      - `0`: `<25m`   (`early`)
      - `1`: `25-35m` (`mid`)
      - `2`: `35m+`   (`late`)
      - `None`: game time unavailable
    """
    if isinstance(game_time_seconds, bool) or not isinstance(game_time_seconds, (int, float)):
        return None
    sec = float(game_time_seconds)
    if not math.isfinite(sec) or sec < 0.0:
        return None
    minutes = sec / 60.0
    if minutes < 25.0:
        return 0
    if minutes < 35.0:
        return 1
    return 2


def live_phase_tempo_advice(
    phase: int | None,
    my_curve: dict[str, Any] | None,
    enemy_curve: dict[str, Any] | None,
) -> tuple[str, str] | None:
    """Return concise real-time tempo guidance for the active curve phase (`0`/`1`/`2`)."""
    if not isinstance(phase, int) or isinstance(phase, bool) or phase not in (0, 1, 2):
        return None
    bkey = CURVE_PHASE_KEYS[phase]
    mc = my_curve if isinstance(my_curve, dict) else {}
    ec = enemy_curve if isinstance(enemy_curve, dict) else {}
    my_wr = mc.get(bkey)
    en_wr = ec.get(bkey)
    has_my = isinstance(my_wr, (int, float)) and not isinstance(my_wr, bool) and math.isfinite(float(my_wr))
    has_en = isinstance(en_wr, (int, float)) and not isinstance(en_wr, bool) and math.isfinite(float(en_wr))
    if has_my and has_en:
        diff = float(my_wr) - float(en_wr)
        if diff >= 0.005:
            return '当前强势期 · 主动寻战', 'pos'
        if diff <= -0.005:
            return '当前弱势期 · 稳发育避战', 'neg'
        return '当前均势期 · 看细节换血', 'neutral'
    if has_my:
        v = float(my_wr)
        if v >= 0.51:
            return '当前强势期 · 主动寻战', 'pos'
        if v <= 0.49:
            return '当前弱势期 · 稳发育避战', 'neg'
        return '当前均势期 · 看细节换血', 'neutral'
    return None


def _lookup_champion_visible_gold(
    item_gold: dict[str, Any] | None,
    champ_id: int | None,
    live_team: str | None = None,
) -> int | None:
    """Strictly look up real visible equipment gold for `champ_id`; returns None when absent (never fakes 0)."""
    if not isinstance(item_gold, dict) or not isinstance(champ_id, int) or isinstance(champ_id, bool) or champ_id <= 0:
        return None
    if live_team:
        by_tc = item_gold.get('byTeamChampion')
        if isinstance(by_tc, dict):
            for key in ((live_team, champ_id), (live_team, str(champ_id))):
                val = by_tc.get(key)
                if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)) and val >= 0:
                    return int(round(float(val)))
    by_c = item_gold.get('byChampionId')
    if isinstance(by_c, dict):
        for key in (champ_id, str(champ_id)):
            val = by_c.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)) and val >= 0:
                return int(round(float(val)))
    return None


def _pair_gold_dict(my_gold: int | None, enemy_gold: int | None) -> dict[str, int] | None:
    if my_gold is None or enemy_gold is None:
        return None
    return {'myGold': int(my_gold), 'enemyGold': int(enemy_gold), 'diff': int(my_gold) - int(enemy_gold)}


def extract_matchup_item_gold(
    card_data: dict[str, Any] | None,
    item_gold: dict[str, Any] | None,
    *,
    my_team: str | None = None,
) -> dict[str, Any] | None:
    """Extract real visible equipment gold comparison for solo 1v1 or bot-duo matchup cards.

    Never fabricates 0 when live equipment gold is unavailable for either side.
    """
    if not isinstance(card_data, dict):
        return None
    if not isinstance(item_gold, dict):
        return None

    # Allow already-structured live equipment gold payloads to pass through cleanly.
    if 'myGold' in item_gold and 'enemyGold' in item_gold:
        mg = item_gold.get('myGold')
        eg = item_gold.get('enemyGold')
        if isinstance(mg, (int, float)) and isinstance(eg, (int, float)) and not isinstance(mg, bool) and not isinstance(eg, bool):
            return {'kind': 'solo', **_pair_gold_dict(int(round(mg)), int(round(eg)))}
        return None
    if item_gold.get('kind') == 'bot_duo':
        adc = item_gold.get('adc') if isinstance(item_gold.get('adc'), dict) else None
        sup = item_gold.get('support') if isinstance(item_gold.get('support'), dict) else None
        tot = item_gold.get('duoTotal') if isinstance(item_gold.get('duoTotal'), dict) else None
        if adc or sup or tot:
            return {'kind': 'bot_duo', 'adc': adc, 'support': sup, 'duoTotal': tot}
        return None

    mt = str(my_team or '').strip()
    if mt in ('teamOne', 'ORDER'):
        ally_team, enemy_team = 'ORDER', 'CHAOS'
    elif mt in ('teamTwo', 'CHAOS'):
        ally_team, enemy_team = 'CHAOS', 'ORDER'
    else:
        ally_team, enemy_team = None, None

    if card_data.get('kind') == 'bot_duo':
        a_adc = _lookup_champion_visible_gold(item_gold, card_data.get('allyAdcId'), ally_team)
        e_adc = _lookup_champion_visible_gold(item_gold, card_data.get('enemyAdcId'), enemy_team)
        a_sup = _lookup_champion_visible_gold(item_gold, card_data.get('allySupportId'), ally_team)
        e_sup = _lookup_champion_visible_gold(item_gold, card_data.get('enemySupportId'), enemy_team)
        adc_pair = _pair_gold_dict(a_adc, e_adc)
        sup_pair = _pair_gold_dict(a_sup, e_sup)
        duo_total = (
            _pair_gold_dict(a_adc + a_sup, e_adc + e_sup)
            if (adc_pair is not None and sup_pair is not None)
            else None
        )
        if adc_pair is None and sup_pair is None:
            return None
        return {'kind': 'bot_duo', 'adc': adc_pair, 'support': sup_pair, 'duoTotal': duo_total}

    my_g = _lookup_champion_visible_gold(item_gold, card_data.get('myChampionId'), ally_team)
    en_g = _lookup_champion_visible_gold(item_gold, card_data.get('enemyChampionId'), enemy_team)
    pair = _pair_gold_dict(my_g, en_g)
    if pair is None:
        return None
    return {'kind': 'solo', **pair}


def _bucket_gold_val(value: int | None, bucket: int = LIVE_GOLD_BUCKET_SIZE) -> int | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    b = max(1, int(bucket))
    return int(round(float(value) / float(b)))


def matchup_live_cache_key(
    game_time_seconds: float | None,
    live_gold: dict[str, Any] | None,
    *,
    gold_bucket: int = LIVE_GOLD_BUCKET_SIZE,
) -> tuple[Any, ...]:
    """Stable render cache key using ONLY curve phase (`0`/`1`/`2`/`None`) + bucketed visible gold.

    Explicitly excludes raw elapsed seconds so the matchup card never redraws once per second.
    """
    phase = resolve_live_curve_phase(game_time_seconds)
    if not isinstance(live_gold, dict):
        return (phase, None)
    if live_gold.get('kind') == 'bot_duo':
        adc = live_gold.get('adc') if isinstance(live_gold.get('adc'), dict) else None
        sup = live_gold.get('support') if isinstance(live_gold.get('support'), dict) else None
        adc_k = (_bucket_gold_val(adc.get('myGold'), gold_bucket), _bucket_gold_val(adc.get('enemyGold'), gold_bucket)) if adc else None
        sup_k = (_bucket_gold_val(sup.get('myGold'), gold_bucket), _bucket_gold_val(sup.get('enemyGold'), gold_bucket)) if sup else None
        return (phase, 'bot_duo', adc_k, sup_k)
    if 'myGold' in live_gold and 'enemyGold' in live_gold:
        return (
            phase,
            'solo',
            _bucket_gold_val(live_gold.get('myGold'), gold_bucket),
            _bucket_gold_val(live_gold.get('enemyGold'), gold_bucket),
        )
    return (phase, None)


def _format_live_gold_k(gold: int) -> str:
    val = max(0, int(round(gold)))
    if val >= 1000:
        tenths = (val + 50) // 100
        return f'{tenths / 10.0:.1f}k'
    return f'{val}g'


def _format_live_gold_diff(diff: int) -> tuple[str, tuple[int, int, int, int]]:
    d = int(round(diff))
    if abs(d) < 100:
        return '经济持平', HEX_IVORY
    sign = '+' if d > 0 else '-'
    abs_g = abs(d)
    if abs_g >= 1000:
        tenths = (abs_g + 50) // 100
        txt = f'{sign}{tenths / 10.0:.1f}k'
    else:
        txt = f'{sign}{abs_g}g'
    col = hx.SEM_GOLD_LEAD if d >= 200 else (HEX_NEG if d <= -200 else HEX_IVORY)
    return txt, col


def _resolve_my_enemy_solo_rates(payload: dict[str, Any]) -> tuple[float | None, float | None]:
    """Resolve explicit `(my_rate, enemy_rate)` clamped to [0, 1], ALWAYS left=me / right=enemy."""
    raw_my = payload.get('mySoloKillRate')
    if not isinstance(raw_my, (int, float)) or isinstance(raw_my, bool):
        raw_my = payload.get('soloKillRate')
    if not isinstance(raw_my, (int, float)) or isinstance(raw_my, bool):
        return None, None
    my_r = max(0.0, min(1.0, float(raw_my)))
    raw_en = payload.get('enemySoloKillRate')
    if isinstance(raw_en, (int, float)) and not isinstance(raw_en, bool):
        en_r = max(0.0, min(1.0, float(raw_en)))
    else:
        en_r = max(0.0, min(1.0, 1.0 - my_r))
    return my_r, en_r


def _draw_tug_of_war_bar(
    img: Image.Image,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    my_rate: float,
    *,
    scale: float = 1.0,
) -> None:
    """Draw a bold symmetric left-me (Hextech teal) vs right-enemy (soft crimson) tug-of-war bar with 50% gold tick."""
    w = max(16, int(x1 - x0))
    h = max(4, int(y1 - y0))
    r = max(0.06, min(0.94, float(my_rate)))
    split_w = max(2, min(w - 2, round(w * r)))
    en_w = w - split_w

    my_leads = my_rate >= 0.515
    en_leads = my_rate <= 0.485

    arr = np.zeros((h, w, 4), dtype=np.uint8)
    # Left segment (Me — Hextech teal, brighter toward the clash center)
    l_col0 = HEX_MY_BAR_LEFT if not en_leads else HEX_MY_BAR_DIM_L
    l_col1 = HEX_MY_BAR_RIGHT if not en_leads else HEX_MY_BAR_DIM_R
    t_l = np.linspace(0.0, 1.0, split_w, dtype=np.float32)
    for ch in range(3):
        vals = l_col0[ch] + (l_col1[ch] - l_col0[ch]) * (t_l ** 0.82)
        arr[:, :split_w, ch] = np.rint(np.clip(vals, 0, 255)).astype(np.uint8)
    arr[:, :split_w, 3] = 248

    # Right segment (Enemy — muted crimson, brighter near the clash center, deeper to the right)
    r_col0 = HEX_ENEMY_BAR_RIGHT if not my_leads else HEX_ENEMY_BAR_DIM_R
    r_col1 = HEX_ENEMY_BAR_LEFT if not my_leads else HEX_ENEMY_BAR_DIM_L
    t_r = np.linspace(0.0, 1.0, en_w, dtype=np.float32)
    for ch in range(3):
        vals = r_col0[ch] + (r_col1[ch] - r_col0[ch]) * (t_r ** 0.82)
        arr[:, split_w:, ch] = np.rint(np.clip(vals, 0, 255)).astype(np.uint8)
    arr[:, split_w:, 3] = 248

    if h >= 4:
        arr[0, :, :3] = np.rint(np.clip(arr[0, :, :3].astype(np.float32) * 1.18, 0, 255)).astype(np.uint8)

    draw = ImageDraw.Draw(img)
    draw.rectangle((x0 - 1, y0 - 1, x1 + 1, y1 + 1), fill=HEX_TRACK_BG, outline=(52, 64, 78, 190))
    img.alpha_composite(Image.fromarray(arr, mode='RGBA'), (int(x0), int(y0)))

    draw = ImageDraw.Draw(img)
    sx = x0 + split_w
    draw.line((sx, y0, sx, y1 - 1), fill=(248, 240, 222, 244), width=max(1, round(1.5 * scale)))
    mid_x = x0 + w // 2
    over = max(2, round(3.0 * scale))
    draw.line((mid_x, y0 - over, mid_x, y1 - 1 + over), fill=(*hx.GOLD_BRIGHT, 240), width=1)


def _circle_portrait(champion_id: int | None, size: int) -> Image.Image | None:
    return hx.circle_portrait(champion_id, size)


_circle_portrait_at = hx.circle_portrait_at


_HERO_SHORT_NAMES = {
    20: '努努',
    136: '龙王',
    888: '烈娜塔',
}


@lru_cache(maxsize=1)
def _bundled_champion_names() -> dict[int, str]:
    """Load concise champion names (`id -> zh`) from bundled `champion-names.json`."""
    import json
    candidates = (
        Path(__file__).resolve().parent.parent / 'data' / 'champion-names.json',
        Path(data.ASSETS).parent.parent / 'mvp' / 'data' / 'champion-names.json',
    )
    for path in candidates:
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if isinstance(raw, dict):
            mapping = {
                int(meta['id']): str(meta['zh']).strip()
                for meta in raw.values()
                if isinstance(meta, dict) and isinstance(meta.get('id'), int) and str(meta.get('zh') or '').strip()
            }
            if mapping:
                return mapping
    return {}


def _champion_name(champion_id: int | None) -> str:
    """Resolve concise champion name (e.g. `德莱厄斯`, `凯尔`) before long epithets (`诺克萨斯之手`)."""
    if type(champion_id) is not int or champion_id <= 0:
        return '未匹配'
    if champion_id in _HERO_SHORT_NAMES:
        return _HERO_SHORT_NAMES[champion_id]
    try:
        import game_states
        for meta in (game_states.CHAMPS or {}).values():
            if isinstance(meta, dict) and meta.get('id') == champion_id and meta.get('zh'):
                name = str(meta['zh']).strip()
                if name:
                    return name
        for meta in (getattr(game_states, '_NEW_CHAMPIONS_FALLBACK', None) or {}).values():
            if isinstance(meta, dict) and meta.get('id') == champion_id and meta.get('zh'):
                name = str(meta['zh']).strip()
                if name:
                    return name
    except Exception:
        pass
    bundled = _bundled_champion_names().get(champion_id)
    if bundled:
        return bundled
    try:
        from champion_titles import champion_title
        title = champion_title(champion_id, '')
        if title:
            return title
    except Exception:
        pass
    return f'#{champion_id}'


def _fit_header_name(name: str, max_width: float, base_size: int) -> tuple[str, int]:
    """Keep concise & up-to-6-char Chinese names intact by stepping down font size before ellipsizing."""
    min_sz = max(11, base_size - 4)
    for sz in range(base_size, min_sz - 1, -1):
        if hx.measure_mixed(name, sz, bold=True) <= max_width:
            return name, sz
    return hx.fit_mixed_text(name, max_width, min_sz, bold=True), min_sz


def _curve_ratio_to_bar_frac(wr: float | None) -> float:
    """Map winrate in [0.42, 0.58] smoothly into [0.14, 0.96] bar width so differences read clearly."""
    if wr is None:
        return 0.0
    clamped = max(0.42, min(0.58, float(wr)))
    return 0.14 + (clamped - 0.42) / 0.16 * 0.82


def _draw_feathered_ribbon(
    image: Image.Image,
    x0: int,
    y0: int,
    width: int,
    height: int,
    rgb: tuple[int, int, int],
    max_alpha: int = 44,
    *,
    accent_left: bool = False,
) -> None:
    """Soft horizontally-feathered translucent ribbon (no hard inner box walls)."""
    w = max(8, int(width))
    h = max(4, int(height))
    u = np.linspace(0.0, 1.0, w, dtype=np.float32)
    fade = (1.0 - 0.72 * (u ** 1.15)) if accent_left else (np.maximum(0.0, np.sin(u * np.pi)) ** 0.75)
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[:, :, 0] = rgb[0]
    arr[:, :, 1] = rgb[1]
    arr[:, :, 2] = rgb[2]
    arr[:, :, 3] = np.rint(np.clip(fade * max_alpha, 0, 255)).astype(np.uint8)[None, :]
    image.alpha_composite(Image.fromarray(arr, mode='RGBA'), (int(x0), int(y0)))
    if accent_left:
        draw = ImageDraw.Draw(image)
        draw.rectangle((x0, y0 + 1, x0 + 2, y0 + h - 2), fill=(rgb[0], rgb[1], rgb[2], 235))


def _draw_top_column_accent(
    image: Image.Image,
    x0: int,
    y0: int,
    width: int,
    height: int,
    rgb: tuple[int, int, int] = (212, 174, 96),
    max_alpha: int = 24,
) -> None:
    """Subtle architectural highlight wash for the local player's lane column in bot-duo view."""
    w = max(8, int(width))
    h = max(8, int(height))
    v = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    fade = np.maximum(0.0, 1.0 - (v ** 0.75))
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[:, :, 0] = rgb[0]
    arr[:, :, 1] = rgb[1]
    arr[:, :, 2] = rgb[2]
    arr[:, :, 3] = np.rint(np.clip(fade * max_alpha, 0, 255)).astype(np.uint8)
    image.alpha_composite(Image.fromarray(arr, mode='RGBA'), (int(x0), int(y0)))
    draw = ImageDraw.Draw(image)
    draw.rectangle((x0, y0, x0 + w - 1, y0 + 1), fill=(*hx.GOLD_BRIGHT, 215))


def _delta_tone_color(tone: str) -> tuple[int, int, int, int]:
    if tone == 'pos':
        return HEX_POS
    if tone == 'neg':
        return HEX_NEG
    if tone == 'neutral':
        return HEX_IVORY
    return HEX_MUTED


def compute_matchup_card_anchor(
    viewport_width: int,
    viewport_height: int,
    card_size: tuple[int, int],
) -> tuple[int, int]:
    """Place the widescreen matchup card horizontally centered in the upper-middle safe zone.

    Strictly avoids bottom-center skill bar and bottom-right minimap across 1080p / 2K / 4K.
    """
    vw = max(1, int(viewport_width))
    vh = max(1, int(viewport_height))
    cw, ch = int(card_size[0]), int(card_size[1])
    x = max(8, (vw - cw) // 2)
    if ch > round(vh * 0.30):
        # Bot-duo panoramic widescreen card (~19% from top, bottom <= 72% screen height)
        preferred_y = round(vh * 0.19)
        max_y = max(12, round(vh * 0.72) - ch)
    else:
        # Solo 1v1 widescreen card (~21% from top, bottom <= 70% screen height)
        preferred_y = round(vh * 0.21)
        max_y = max(12, round(vh * 0.70) - ch)
    y = max(12, min(preferred_y, max_y))
    return int(x), int(y)


def _draw_curve_rows(
    img: Image.Image,
    my_curve: dict[str, Any],
    en_curve: dict[str, Any],
    *,
    x0: int,
    x1: int,
    start_y: int,
    row_step: float,
    scale: float,
    lbl_sz: int,
    num_sz: int,
    bar_h: int,
    lbl_w: int,
    val_w: int,
    active_phase: int | None = None,
) -> None:
    """Render spacious 3-segment playtime power-spike curves (<25m / 25-35m / 35m+), highlighting active phase & leader."""
    def px(v: float) -> int:
        return round(v * scale)

    has_active = isinstance(active_phase, int) and active_phase in (0, 1, 2)
    eff_lbl_w = max(lbl_w, px(88)) if has_active else lbl_w

    draw = ImageDraw.Draw(img)
    rows_spec = (('early', '<25m'), ('mid', '25-35m'), ('late', '35m+'))
    bar_x0 = x0 + eff_lbl_w
    bar_x1 = x1 - val_w - px(10)
    bar_span = max(36, bar_x1 - bar_x0)
    mid_tick_x = bar_x0 + round(bar_span * _curve_ratio_to_bar_frac(0.50))
    gap_bars = max(2, px(3.0))

    for idx, (bkey, blabel) in enumerate(rows_spec):
        ry = round(start_y + idx * row_step)
        track_total_h = bar_h * 2 + gap_bars
        row_cy = ry + track_total_h / 2.0
        is_active = has_active and idx == active_phase

        if is_active:
            pad_v = max(4, px(5.5))
            hl_y0 = ry - pad_v
            hl_h = track_total_h + pad_v * 2
            _draw_feathered_ribbon(img, x0 - px(6), hl_y0, (x1 - x0) + px(12), hl_h, (212, 174, 96), max_alpha=44, accent_left=True)
            draw = ImageDraw.Draw(img)

        lbl_col = HEX_GOLD if is_active else HEX_IVORY
        lbl_adv = hx.draw_mixed_text(
            draw, x0 + (px(4) if is_active else 0), row_cy, blabel, lbl_sz, lbl_col,
            bold=True, numeric_ascii=True,
            stroke_width=1 if is_active else 0, stroke_fill=hx.TEXT_SHADOW,
        )
        if is_active:
            tag_sz = max(9, px(10.0))
            tag_txt = '当前'
            tag_w = max(px(26), round(hx.measure_mixed(tag_txt, tag_sz, bold=True) + px(8)))
            tag_h = max(14, px(16))
            tx0 = min(bar_x0 - tag_w - px(4), round(x0 + px(4) + lbl_adv + px(5)))
            ty0 = round(row_cy - tag_h / 2.0)
            draw.rounded_rectangle(
                (tx0, ty0, tx0 + tag_w, ty0 + tag_h),
                radius=max(2, px(3)),
                fill=(46, 36, 18, 240),
                outline=(*hx.GOLD_BRIGHT, 245),
                width=1,
            )
            hx.draw_mixed_text(
                draw, tx0 + tag_w / 2.0, ty0 + tag_h / 2.0, tag_txt, tag_sz, HEX_GOLD,
                bold=True, align='center',
            )

        my_wr = my_curve.get(bkey)
        en_wr = en_curve.get(bkey)
        my_leads = isinstance(my_wr, (int, float)) and isinstance(en_wr, (int, float)) and my_wr > en_wr + 0.002
        en_leads = isinstance(my_wr, (int, float)) and isinstance(en_wr, (int, float)) and en_wr > my_wr + 0.002

        by1 = ry
        hx.draw_luminous_bar(
            img, bar_x0, by1, bar_x1, by1 + bar_h,
            _curve_ratio_to_bar_frac(my_wr) if isinstance(my_wr, (int, float)) else 0.0,
            track_color=HEX_TRACK_BG,
            bar_left=HEX_MY_BAR_LEFT if not en_leads else HEX_MY_BAR_DIM_L,
            bar_right=HEX_MY_BAR_RIGHT if not en_leads else HEX_MY_BAR_DIM_R,
            tip_glow=HEX_MY_TIP if not en_leads else (122, 186, 180),
        )

        by2 = by1 + bar_h + gap_bars
        hx.draw_luminous_bar(
            img, bar_x0, by2, bar_x1, by2 + bar_h,
            _curve_ratio_to_bar_frac(en_wr) if isinstance(en_wr, (int, float)) else 0.0,
            track_color=HEX_TRACK_BG,
            bar_left=HEX_ENEMY_BAR_LEFT if not my_leads else HEX_ENEMY_BAR_DIM_L,
            bar_right=HEX_ENEMY_BAR_RIGHT if not my_leads else HEX_ENEMY_BAR_DIM_R,
            tip_glow=HEX_ENEMY_TIP if not my_leads else (188, 134, 130),
        )
        draw = ImageDraw.Draw(img)
        draw.line((mid_tick_x, by1 - 2, mid_tick_x, by2 + bar_h + 2), fill=HEX_MID_TICK, width=1)

        my_s = f'{my_wr * 100:.1f}%' if isinstance(my_wr, (int, float)) else '—'
        en_s = f'{en_wr * 100:.1f}%' if isinstance(en_wr, (int, float)) else '—'
        my_num_col = HEX_POS if my_leads else (HEX_DIM_NUM if en_leads else HEX_IVORY)
        en_num_col = HEX_NEG if en_leads else (HEX_DIM_NUM if my_leads else HEX_IVORY)

        # Right-align the full `XX.X% / XX.X%` block neatly to `x1`
        w_my = hx.measure_mixed(my_s, num_sz, bold=my_leads or not en_leads, numeric_ascii=True)
        w_sl = hx.measure_mixed(' / ', num_sz, bold=False, numeric_ascii=True)
        w_en = hx.measure_mixed(en_s, num_sz, bold=en_leads or not my_leads, numeric_ascii=True)
        vx = x1 - (w_my + w_sl + w_en)
        m_adv = hx.draw_mixed_text(
            draw, vx, row_cy, my_s, num_sz, my_num_col,
            bold=my_leads or not en_leads, numeric_ascii=True,
            stroke_width=1 if my_leads else 0, stroke_fill=hx.TEXT_SHADOW,
        )
        s_adv = hx.draw_mixed_text(
            draw, vx + m_adv, row_cy, ' / ', num_sz, HEX_DIM_NUM,
            bold=False, numeric_ascii=True,
        )
        hx.draw_mixed_text(
            draw, vx + m_adv + s_adv, row_cy, en_s, num_sz, en_num_col,
            bold=en_leads or not my_leads, numeric_ascii=True,
            stroke_width=1 if en_leads else 0, stroke_fill=hx.TEXT_SHADOW,
        )


def _draw_duo_column(
    img: Image.Image,
    matchup: dict[str, Any] | None,
    *,
    fallback_ally_id: int | None,
    fallback_enemy_id: int | None,
    lane_badge: str,
    is_my_lane: bool,
    col_x0: int,
    col_x1: int,
    top_y: int,
    bot_y: int,
    scale: float,
    active_phase: int | None = None,
    lane_gold: dict[str, int] | None = None,
) -> None:
    """Render one full lane matchup column (left=ADC, right=Support) inside the widescreen bot-duo card."""
    def px(v: float) -> int:
        return round(v * scale)

    col_w = col_x1 - col_x0
    pad = px(20)
    ix0 = col_x0 + pad
    ix1 = col_x1 - pad
    cx = (col_x0 + col_x1) // 2

    if is_my_lane:
        _draw_top_column_accent(img, col_x0 + 1, top_y + 1, col_w - 2, px(76))

    # Subtle hero-side radial atmospheric glow inside header band
    hx.apply_radial_glow(
        img, ix0 + px(24), top_y + px(34), px(120), px(44), (43, 196, 179),
        max_alpha=24, clip_box=(col_x0 + 1, top_y + 1, col_x1 - 1, top_y + px(72)),
    )
    hx.apply_radial_glow(
        img, ix1 - px(24), top_y + px(34), px(120), px(44), (217, 104, 104),
        max_alpha=22, clip_box=(col_x0 + 1, top_y + 1, col_x1 - 1, top_y + px(72)),
    )

    draw = ImageDraw.Draw(img)
    m = matchup if isinstance(matchup, dict) else {}
    ally_id = m.get('myChampionId') or fallback_ally_id
    enemy_id = m.get('enemyChampionId') or fallback_enemy_id

    avatar_sz = max(32, px(46))
    ring_w = max(2, round(1.8 * scale))
    name_sz = max(13, px(17.5))
    sub_sz = max(10, px(11.2))
    lane_sz = max(10, px(11.2))

    # 1. Column Header: 46px Ally portrait + 17.5px Name | VS + flat lane badge | Enemy Name + 46px portrait
    head_y = top_y + px(11)
    hx.composite_metallic_circle(
        img, ix0, head_y, avatar_sz, _circle_portrait(ally_id, avatar_sz),
        preset='self' if is_my_lane else 'ally', ring_width=ring_w,
        fallback_text='?' if not ally_id else '', fallback_color=HEX_MUTED,
    )
    en_ax = ix1 - avatar_sz
    hx.composite_metallic_circle(
        img, en_ax, head_y, avatar_sz, _circle_portrait(enemy_id, avatar_sz),
        preset='enemy', ring_width=ring_w,
        fallback_text='?' if not enemy_id else '', fallback_color=HEX_MUTED,
    )
    draw = ImageDraw.Draw(img)

    pill_w = max(px(40), round(hx.measure_mixed(lane_badge, lane_sz, bold=True) + px(16)))
    center_half = max(px(22), pill_w // 2 + px(6))

    ally_name_raw = (str(m.get('myChampionName') or '').strip() or _champion_name(ally_id)) if ally_id else '未匹配'
    ally_nx = ix0 + avatar_sz + px(11)
    ally_avail_w = max(px(56), (cx - center_half) - ally_nx)
    ally_name, ally_nsz = _fit_header_name(ally_name_raw, ally_avail_w, name_sz)
    hx.draw_mixed_text(
        draw, ally_nx, head_y + px(14), ally_name, ally_nsz, HEX_IVORY,
        bold=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )
    hx.draw_mixed_text(
        draw, ally_nx, head_y + px(35), '本机' if is_my_lane else '我方', sub_sz,
        HEX_GOLD if is_my_lane else HEX_MY_COLOR, bold=True,
    )

    enemy_name_raw = (str(m.get('enemyChampionName') or '').strip() or _champion_name(enemy_id)) if enemy_id else '未匹配'
    enemy_nx = en_ax - px(11)
    enemy_avail_w = max(px(56), enemy_nx - (cx + center_half))
    enemy_name, enemy_nsz = _fit_header_name(enemy_name_raw, enemy_avail_w, name_sz)
    hx.draw_mixed_text(
        draw, enemy_nx, head_y + px(14), enemy_name, enemy_nsz, HEX_IVORY,
        bold=True, align='right', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )
    hx.draw_mixed_text(
        draw, enemy_nx, head_y + px(35), '敌方' if enemy_id else '暂无对位', sub_sz,
        HEX_ENEMY_COLOR if enemy_id else HEX_MUTED, bold=True, align='right',
    )

    hx.draw_mixed_text(
        draw, cx, head_y + px(11), 'VS', max(10, px(12.0)), HEX_GOLD,
        bold=True, numeric_ascii=True, align='center',
    )
    pill_h = max(17, px(19))
    px0 = cx - pill_w // 2
    py0 = head_y + px(24)
    lane_btn = hx.render_arch_button(
        pill_w, pill_h,
        fill_top=(24, 30, 36) if is_my_lane else (12, 22, 34),
        fill_bot=(12, 18, 26) if is_my_lane else (7, 14, 24),
        border_color=(*hx.GOLD_BRIGHT, 245) if is_my_lane else (146, 120, 70, 220),
        top_gleam_alpha=46 if is_my_lane else 24,
    )
    img.alpha_composite(lane_btn, (px0, py0))
    draw = ImageDraw.Draw(img)
    hx.draw_mixed_text(draw, cx, py0 + pill_h / 2.0, lane_badge, lane_sz, HEX_GOLD, bold=True, align='center')

    # 2. Solo-Kill Tug-of-War + Bold Matchup Verdict
    my_rate, en_rate = _resolve_my_enemy_solo_rates(m)
    solo_games = int(m.get('soloKillGames') or 0)
    delta = m.get('matchupDelta')

    lbl_sz = max(10, px(11.6))
    tag_sz = max(10, px(12.2))
    delta_sz = max(13, px(16.8))
    pct_sz = max(12, px(15.2))

    row1_cy = head_y + avatar_sz + px(19)
    sk_title = f'对线单杀 · {solo_games}场' if solo_games > 0 else '对线单杀'
    t_adv = hx.draw_mixed_text(draw, ix0, row1_cy, sk_title, lbl_sz, HEX_MUTED, bold=False)

    sk_tag, sk_tone = solo_kill_status_tag(my_rate)
    if sk_tag:
        sk_col = HEX_POS if sk_tone == 'pos' else (HEX_NEG if sk_tone == 'neg' else HEX_IVORY)
        hx.draw_mixed_text(
            draw, ix0 + t_adv + px(7), row1_cy, sk_tag, tag_sz, sk_col,
            bold=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )

    d_text, d_tone = format_matchup_delta_label(delta)
    hx.draw_mixed_text(
        draw, ix1, row1_cy, d_text, delta_sz, _delta_tone_color(d_tone),
        bold=(d_tone != 'muted'), numeric_ascii=True, align='right',
        stroke_width=1 if d_tone != 'muted' else 0, stroke_fill=hx.TEXT_SHADOW,
    )

    bar_cy = row1_cy + px(26)
    bar_h = max(8, px(10.0))
    bar_y0 = round(bar_cy - bar_h / 2.0)
    bar_y1 = bar_y0 + bar_h

    if my_rate is not None and en_rate is not None:
        my_pct = int(round(my_rate * 100.0))
        en_pct = max(0, min(100, 100 - my_pct))
        my_leads = my_rate >= 0.515
        en_leads = my_rate <= 0.485
        my_col = HEX_MY_COLOR if my_leads else (HEX_IVORY if not en_leads else HEX_MY_SOFT)
        en_col = HEX_ENEMY_COLOR if en_leads else (HEX_IVORY if not my_leads else HEX_ENEMY_SOFT)

        side_w = max(px(58), round(hx.measure_mixed('我 100%', pct_sz, bold=True, numeric_ascii=True)))
        hx.draw_mixed_text(
            draw, ix0, bar_cy, f'我 {my_pct}%', pct_sz, my_col,
            bold=my_leads or not en_leads, numeric_ascii=True,
            stroke_width=1 if my_leads else 0, stroke_fill=hx.TEXT_SHADOW,
        )
        hx.draw_mixed_text(
            draw, ix1, bar_cy, f'{en_pct}% 敌', pct_sz, en_col,
            bold=en_leads or not my_leads, numeric_ascii=True, align='right',
            stroke_width=1 if en_leads else 0, stroke_fill=hx.TEXT_SHADOW,
        )
        _draw_tug_of_war_bar(img, ix0 + side_w + px(8), bar_y0, ix1 - side_w - px(8), bar_y1, my_rate, scale=scale)
    else:
        draw.rectangle((ix0, bar_y0, ix1, bar_y1), fill=HEX_TRACK_BG, outline=(46, 56, 68, 175))
        hx.draw_mixed_text(draw, cx, bar_cy, '暂无对线单杀样本', lbl_sz, HEX_MUTED, align='center')

    # Faint separator between solo-kill block and playtime curve
    sep_y = bar_y1 + px(14)
    hx.draw_arch_hline(img, ix0, ix1, sep_y, color=hx.ARCH_HAIRLINE, alpha=58, feather=px(10))
    draw = ImageDraw.Draw(img)

    # 3. 3-Segment Playtime Curve (<25m / 25-35m / 35m+)
    curve_head_y = sep_y + px(14)
    hx.draw_mixed_text(draw, ix0, curve_head_y, '发力期胜率曲线', max(10, px(11.8)), HEX_GOLD, bold=True)
    tempo = live_phase_tempo_advice(active_phase, m.get('myCurve'), m.get('enemyCurve'))
    if tempo is not None:
        t_txt, t_tone = tempo
        hx.draw_mixed_text(
            draw, ix1, curve_head_y, t_txt, max(9, px(11.0)), _delta_tone_color(t_tone),
            bold=True, align='right', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )

    _draw_curve_rows(
        img,
        m.get('myCurve') or {},
        m.get('enemyCurve') or {},
        x0=ix0,
        x1=ix1,
        start_y=curve_head_y + px(15),
        row_step=max(22.0, 27.0 * scale),
        scale=scale,
        lbl_sz=max(10, px(12.2)),
        num_sz=max(11, px(13.2)),
        bar_h=max(3, px(4.0)),
        lbl_w=px(56),
        val_w=px(110),
        active_phase=active_phase,
    )

    if isinstance(lane_gold, dict) and 'myGold' in lane_gold and 'enemyGold' in lane_gold:
        draw = ImageDraw.Draw(img)
        g_cy = min(bot_y - px(12), curve_head_y + px(15) + round(3 * max(22.0, 27.0 * scale)) + px(4))
        g_sz = max(9, px(11.2))
        my_g_txt = _format_live_gold_k(lane_gold['myGold'])
        en_g_txt = _format_live_gold_k(lane_gold['enemyGold'])
        diff_txt, diff_col = _format_live_gold_diff(lane_gold['diff'])
        cur = float(ix0)
        cur += hx.draw_mixed_text(draw, cur, g_cy, '可见装备  ', g_sz, HEX_MUTED)
        cur += hx.draw_mixed_text(draw, cur, g_cy, f'我 {my_g_txt}', g_sz, HEX_MY_COLOR, bold=True, numeric_ascii=True)
        cur += hx.draw_mixed_text(draw, cur, g_cy, '  vs  ', g_sz, HEX_DIM_NUM, numeric_ascii=True)
        hx.draw_mixed_text(draw, cur, g_cy, f'敌 {en_g_txt}', g_sz, HEX_ENEMY_COLOR, bold=True, numeric_ascii=True)
        hx.draw_mixed_text(
            draw, ix1, g_cy, diff_txt, max(10, px(12.0)), diff_col,
            bold=True, numeric_ascii=True, align='right', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )


def _draw_bot_synergy_cell(
    img: Image.Image,
    side_label: str,
    side_color: tuple[int, int, int, int],
    ring_preset: str,
    adc_id: int | None,
    sup_id: int | None,
    synergy: dict[str, Any] | None,
    *,
    x0: int,
    x1: int,
    y_top: int,
    cell_h: int,
    scale: float,
) -> None:
    """Render one side-by-side bot-duo synergy block inside the bottom full-width strip."""
    def px(v: float) -> int:
        return round(v * scale)

    draw = ImageDraw.Draw(img)
    cy = y_top + cell_h / 2.0
    lbl_sz = max(10, px(12.2))
    main_sz = max(11, px(13.6))
    delta_sz = max(12, px(14.5))
    sub_sz = max(9, px(11.0))

    hx.draw_mixed_text(draw, x0, cy, side_label, lbl_sz, side_color, bold=True)
    av_sz = max(22, px(30))
    av_y = round(cy - av_sz / 2.0)
    av1_x = x0 + px(32)
    av2_x = av1_x + av_sz + px(5)
    ring_w = max(1, round(1.5 * scale))

    hx.composite_metallic_circle(
        img, av1_x, av_y, av_sz, _circle_portrait(adc_id, av_sz),
        preset=ring_preset, ring_width=ring_w,
        fallback_text='?' if not adc_id else '', fallback_color=HEX_MUTED,
    )
    hx.composite_metallic_circle(
        img, av2_x, av_y, av_sz, _circle_portrait(sup_id, av_sz),
        preset=ring_preset, ring_width=ring_w,
        fallback_text='?' if not sup_id else '', fallback_color=HEX_MUTED,
    )
    draw = ImageDraw.Draw(img)

    info_x = av2_x + av_sz + px(12)
    if not isinstance(synergy, dict) or synergy.get('winRate') is None:
        hx.draw_mixed_text(draw, info_x, cy, '暂无组合样本', max(10, px(12.2)), HEX_MUTED, bold=False)
        return

    wr = float(synergy['winRate']) * 100.0
    games = int(synergy.get('games') or 0)
    adc_wr = synergy.get('adcBaseWr')
    sup_wr = synergy.get('supBaseWr')
    eff_delta = synergy.get('shrunkDelta')
    if not isinstance(eff_delta, (int, float)) or isinstance(eff_delta, bool):
        eff_delta = synergy.get('synergyDelta') or 0.0
    delta_pt = float(eff_delta) * 100.0
    tone = str(synergy.get('tone') or 'neutral')
    tag = str(synergy.get('label') or '常规')
    d_col = _delta_tone_color(tone)

    line1_y = y_top + px(13)
    line2_y = y_top + px(34)
    line3_y = y_top + px(53)

    wr_adv = hx.draw_mixed_text(
        draw, info_x, line1_y, f'组合 {wr:.1f}%', main_sz, HEX_IVORY,
        bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )
    if games > 0:
        hx.draw_mixed_text(
            draw, info_x + wr_adv + px(5), line1_y + px(0.5), f'({games}场)', sub_sz, HEX_MUTED,
            bold=False, numeric_ascii=True,
        )

    hx.draw_mixed_text(
        draw, info_x, line2_y, f'{delta_pt:+.1f}pt {tag}', delta_sz, d_col,
        bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )

    if isinstance(adc_wr, (int, float)) and isinstance(sup_wr, (int, float)):
        base_txt = f'单 {float(adc_wr) * 100:.1f}% / {float(sup_wr) * 100:.1f}%'
    else:
        base_txt = '单英雄基准缺失'
    hx.draw_mixed_text(draw, info_x, line3_y, base_txt, sub_sz, hx.TEXT_SECONDARY, numeric_ascii=True)


def _draw_matchup_jungler_footer(
    img: Image.Image,
    scout: dict[str, Any] | None,
    *,
    base_h: int,
    footer_h: int,
    scale: float,
) -> None:
    """Render the restrained bottom obsidian-gold enemy jungler scout intelligence row on `~` card."""
    if not isinstance(scout, dict) or footer_h <= 0:
        return
    from ranked_stats_views import draw_jungler_scout_inline_content, fit_jungler_scout_groups

    def px(v: float) -> int:
        return round(v * scale)

    w = img.width
    pad = px(18)
    hx.draw_arch_hline(img, 2, w - 3, base_h, color=hx.ARCH_HAIRLINE, alpha=104, feather=px(14))

    # Subtle obsidian-gold ambient tint along the footer strip
    wash_h = max(4, footer_h - 2)
    wash = Image.new('RGBA', (max(4, w - 4), wash_h), (16, 20, 26, 72))
    img.alpha_composite(wash, (2, base_h + 1))

    diamond_r = max(2.2, 2.8 * scale)
    sep_w = max(10.0, 16.0 * scale)
    lead_w = 2.0 * diamond_r + max(5.0, sep_w * 0.48)
    start_sz = max(10, px(12.2))
    min_sz = max(9, px(10.2))
    avail_w = max(60.0, (w - 2 * pad) - lead_w)

    fitted = fit_jungler_scout_groups(scout, avail_w, start_sz, min_sz, sep_w)
    if fitted is None:
        return
    groups, font_sz, used_sep = fitted
    draw_jungler_scout_inline_content(
        img,
        pad,
        w - pad,
        base_h + footer_h / 2.0,
        groups,
        font_sz,
        used_sep,
        centered=True,
        div_half_h=max(4.0, footer_h * 0.24),
        diamond_r=diamond_r,
        stroke_width=1,
    )


def _has_renderable_scout(scout: dict[str, Any] | None) -> bool:
    return (
        isinstance(scout, dict)
        and str(scout.get('status') or '').strip() in ('loading_details', 'ready', 'partial', 'insufficient')
    )


def _render_bot_duo_card(
    card_data: dict[str, Any],
    viewport_width: int,
    viewport_height: int,
    *,
    jungler_scout: dict[str, Any] | None = None,
    active_phase: int | None = None,
    live_gold: dict[str, Any] | None = None,
) -> tuple[Image.Image, tuple[int, int]] | None:
    """Render the widescreen Bot-Duo panoramic `~` card: Left ADC | Right Support + Bottom Synergy & 2v2 Strip."""
    scale = max(0.65, min(viewport_height / 1080.0, viewport_width / 1920.0, 2.0))

    def px(v: float) -> int:
        return round(v * scale)

    scout = jungler_scout if _has_renderable_scout(jungler_scout) else (
        card_data.get('junglerScout') if _has_renderable_scout(card_data.get('junglerScout')) else None
    )
    duo_gold = live_gold if (isinstance(live_gold, dict) and live_gold.get('kind') == 'bot_duo') else None
    w = px(BOT_DUO_CARD_WIDTH)
    base_h = px(BOT_DUO_CARD_HEIGHT)
    footer_h = max(30, px(38)) if scout is not None else 0
    h = base_h + footer_h

    img = hx.render_arch_panel(
        w,
        h,
        fill_top=hx.ARCH_BG_TOP,
        fill_bot=hx.ARCH_BG_BOT,
        fill_alpha=246,
        border_top=hx.ARCH_BORDER_TOP,
        border_mid=hx.ARCH_BORDER_MID,
        border_bot=hx.ARCH_BORDER_BOT,
        border_alpha=242,
        border_width=1,
        inner_groove=True,
        top_highlight=True,
        bottom_highlight=True,
    ).copy()
    draw = ImageDraw.Draw(img)

    pad = px(20)
    mid_x = w // 2
    top_bar_h = px(38)
    title_cy = top_bar_h / 2.0
    title_sz = max(12, px(14.5))
    hint_sz = max(9, px(11.2))

    # 1. Compact Architectural Top Bar
    title_txt = str(card_data.get('laneLabel') or '下路双人路全景')
    tw = hx.draw_serif_display(
        draw, pad, title_cy, title_txt, title_sz, HEX_GOLD,
        align='left', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )

    my_lane = str(card_data.get('myLane') or '')
    role_badge = '本机 · 下路' if my_lane == 'bottom' else ('本机 · 辅助' if my_lane == 'utility' else '')
    cursor_x = pad + round(tw) + px(14)
    if role_badge:
        rb_w = hx.draw_mixed_text(draw, cursor_x, title_cy, role_badge, max(10, px(11.8)), HEX_MY_COLOR, bold=True)
        cursor_x += round(rb_w) + px(14)

    # Top-right legend + release hint
    release_txt = '按住 ~ 或 Alt+~ 开关'
    rel_w = hx.draw_mixed_text(
        draw, w - pad, title_cy, release_txt, hint_sz, (150, 148, 138, 215), align='right',
    )
    dr = max(2.2, 2.6 * scale)
    leg_en_x = w - pad - rel_w - px(20)
    en_w = hx.draw_mixed_text(draw, leg_en_x, title_cy, '敌方', hint_sz, HEX_MUTED, align='right')
    hx.draw_hex_diamond(draw, leg_en_x - en_w - px(7), title_cy, dr, HEX_ENEMY_COLOR)
    leg_my_x = leg_en_x - en_w - px(20)
    my_w = hx.draw_mixed_text(draw, leg_my_x, title_cy, '我方', hint_sz, HEX_MUTED, align='right')
    hx.draw_hex_diamond(draw, leg_my_x - my_w - px(7), title_cy, dr, HEX_MY_COLOR)
    right_limit = leg_my_x - my_w - px(20)

    # Compact duo live summary pill in top bar center when space allows
    duo_tot = duo_gold.get('duoTotal') if isinstance(duo_gold, dict) else None
    if isinstance(duo_tot, dict) or (isinstance(active_phase, int) and active_phase in (0, 1, 2)):
        parts: list[tuple[str, tuple[int, int, int, int], bool]] = []
        if isinstance(active_phase, int) and active_phase in (0, 1, 2):
            parts.append((f'当前 {CURVE_PHASE_LABELS[active_phase]}', HEX_GOLD, True))
        if isinstance(duo_tot, dict):
            if parts:
                parts.append((' · ', HEX_DIM_NUM, False))
            d_txt, d_col = _format_live_gold_diff(duo_tot['diff'])
            parts.append((f"双人装备 {_format_live_gold_k(duo_tot['myGold'])}/{_format_live_gold_k(duo_tot['enemyGold'])} ", HEX_IVORY, False))
            parts.append((d_txt, d_col, True))
        s_sz = max(9, px(11.2))
        tot_w = sum(hx.measure_mixed(t, s_sz, bold=b, numeric_ascii=True) for t, _, b in parts)
        if cursor_x + tot_w + px(8) <= right_limit:
            cx_cur = float(cursor_x)
            for t, col, b in parts:
                cx_cur += hx.draw_mixed_text(draw, cx_cur, title_cy, t, s_sz, col, bold=b, numeric_ascii=True)

    hx.draw_arch_hline(img, 2, w - 3, top_bar_h, color=hx.ARCH_HAIRLINE, alpha=92, feather=px(14))

    # 2. Upper Dual-Column Body: Left = ADC vs ADC | Right = Support vs Support
    upper_bot = px(296)
    hx.draw_arch_vline(img, mid_x, top_bar_h + px(10), upper_bot - px(10), color=hx.ARCH_HAIRLINE, alpha=86, feather=px(10))

    _draw_duo_column(
        img,
        card_data.get('adcMatchup'),
        fallback_ally_id=card_data.get('allyAdcId'),
        fallback_enemy_id=card_data.get('enemyAdcId'),
        lane_badge='下路',
        is_my_lane=(my_lane == 'bottom'),
        col_x0=0,
        col_x1=mid_x,
        top_y=top_bar_h,
        bot_y=upper_bot,
        scale=scale,
        active_phase=active_phase,
        lane_gold=duo_gold.get('adc') if isinstance(duo_gold, dict) else None,
    )
    _draw_duo_column(
        img,
        card_data.get('supportMatchup'),
        fallback_ally_id=card_data.get('allySupportId'),
        fallback_enemy_id=card_data.get('enemySupportId'),
        lane_badge='辅助',
        is_my_lane=(my_lane == 'utility'),
        col_x0=mid_x,
        col_x1=w,
        top_y=top_bar_h,
        bot_y=upper_bot,
        scale=scale,
        active_phase=active_phase,
        lane_gold=duo_gold.get('support') if isinstance(duo_gold, dict) else None,
    )

    # 3. Bottom Full-Width Synergy Comparison + 2v2 Comprehensive Outlook Spotlight
    hx.draw_arch_hline(img, 2, w - 3, upper_bot, color=hx.ARCH_HAIRLINE, alpha=96, feather=px(14))
    draw = ImageDraw.Draw(img)

    out_div_x = px(618)
    hx.draw_arch_vline(img, out_div_x, upper_bot + px(12), base_h - px(12), color=hx.ARCH_HAIRLINE, alpha=88, feather=px(8))

    # Left & Middle: Synergy Header + Side-by-Side Ally & Enemy Synergy Cells
    syn_head_y = upper_bot + px(15)
    hx.draw_mixed_text(draw, pad, syn_head_y, '下路组合配合度', max(11, px(12.6)), HEX_GOLD, bold=True)
    hx.draw_mixed_text(
        draw, out_div_x - px(18), syn_head_y, '贝叶斯平滑 · 对比单英雄基准', max(9, px(10.8)), HEX_MUTED, align='right',
    )

    syn_mid_x = (pad + (out_div_x - px(18))) // 2
    cell_top = upper_bot + px(32)
    cell_h = base_h - cell_top - px(8)
    hx.draw_arch_vline(img, syn_mid_x, cell_top + px(6), base_h - px(16), color=hx.ARCH_HAIRLINE, alpha=56, feather=px(6))

    _draw_bot_synergy_cell(
        img, '我方', HEX_MY_COLOR, 'ally',
        card_data.get('allyAdcId'), card_data.get('allySupportId'),
        card_data.get('allySynergy'),
        x0=pad, x1=syn_mid_x - px(10), y_top=cell_top, cell_h=cell_h, scale=scale,
    )
    _draw_bot_synergy_cell(
        img, '敌方', HEX_ENEMY_COLOR, 'enemy',
        card_data.get('enemyAdcId'), card_data.get('enemySupportId'),
        card_data.get('enemySynergy'),
        x0=syn_mid_x + px(14), x1=out_div_x - px(14), y_top=cell_top, cell_h=cell_h, scale=scale,
    )

    # Right Spotlight: 2v2 Comprehensive Outlook (Estimated)
    spot_x0 = out_div_x + px(12)
    spot_x1 = w - px(14)
    spot_cx = (spot_x0 + spot_x1) / 2.0
    spot_y0 = upper_bot + px(10)
    spot_h = base_h - spot_y0 - px(10)

    outlook = card_data.get('outlook2v2')
    if isinstance(outlook, dict) and isinstance(outlook.get('winRate'), (int, float)):
        o_tone = str(outlook.get('tone') or 'neutral')
        if o_tone == 'pos':
            rib_rgb, o_col = (43, 196, 179), HEX_POS
        elif o_tone == 'neg':
            rib_rgb, o_col = (217, 104, 104), HEX_NEG
        else:
            rib_rgb, o_col = (200, 162, 86), HEX_IVORY
        hx.apply_radial_glow(
            img, spot_cx, spot_y0 + spot_h * 0.52, (spot_x1 - spot_x0) * 0.65, spot_h * 0.65,
            rib_rgb, max_alpha=36, clip_box=(spot_x0, spot_y0, spot_x1, spot_y0 + spot_h),
        )
        draw = ImageDraw.Draw(img)
        hx.draw_mixed_text(draw, spot_cx, spot_y0 + px(15), '2v2 综合估算', max(11, px(12.6)), HEX_GOLD, bold=True, align='center')
        o_wr = float(outlook['winRate']) * 100.0
        o_lbl = str(outlook.get('label') or '均势')
        hx.draw_mixed_text(
            draw, spot_cx, spot_y0 + px(50), f'{o_wr:.1f}% {o_lbl}', max(16, px(22.0)), o_col,
            bold=True, numeric_ascii=True, align='center',
            stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )
        o_note = str(outlook.get('note') or '不含跨位克制')
        hx.draw_mixed_text(draw, spot_cx, spot_y0 + px(80), o_note, max(9, px(11.0)), HEX_MUTED, align='center')
    else:
        draw = ImageDraw.Draw(img)
        hx.draw_mixed_text(draw, spot_cx, spot_y0 + px(22), '2v2 综合估算', max(11, px(12.6)), HEX_GOLD, bold=True, align='center')
        hx.draw_mixed_text(draw, spot_cx, spot_y0 + px(54), '样本不足', max(13, px(15.0)), HEX_MUTED, bold=True, align='center')
        hx.draw_mixed_text(draw, spot_cx, spot_y0 + px(78), '不含跨位克制', max(9, px(11.0)), HEX_MUTED, align='center')

    if scout is not None and footer_h > 0:
        _draw_matchup_jungler_footer(img, scout, base_h=base_h, footer_h=footer_h, scale=scale)

    anchor = compute_matchup_card_anchor(viewport_width, viewport_height, (w, h))
    return img, anchor


def _render_practice_no_enemy_card(
    card_data: dict[str, Any],
    viewport_width: int,
    viewport_height: int,
) -> tuple[Image.Image, tuple[int, int]] | None:
    """Compact obsidian-and-gold hint card for 1v0 Practice Tool / Custom SR when no enemy bot was added."""
    scale = max(0.65, min(viewport_height / 1080.0, viewport_width / 1920.0, 2.0))

    def px(v: float) -> int:
        return round(v * scale)

    my_curve = card_data.get('myCurve') if isinstance(card_data.get('myCurve'), dict) else None
    w = px(580)
    h = px(164 if my_curve else 142)

    img = hx.render_arch_panel(
        w,
        h,
        fill_top=hx.ARCH_BG_TOP,
        fill_bot=hx.ARCH_BG_BOT,
        fill_alpha=246,
        border_top=hx.ARCH_BORDER_TOP,
        border_mid=hx.ARCH_BORDER_MID,
        border_bot=hx.ARCH_BORDER_BOT,
        border_alpha=242,
        border_width=1,
        inner_groove=True,
        top_highlight=True,
        bottom_highlight=True,
    ).copy()

    pad = px(20)
    head_bot = px(66)
    hx.apply_radial_glow(
        img, pad + px(22), px(34), px(150), px(46), (43, 196, 179),
        max_alpha=28, clip_box=(1, 1, w - 1, head_bot),
    )

    my_id = card_data.get('myChampionId')
    avatar_sz = max(32, px(42))
    ring_w = max(2, round(1.8 * scale))
    hx.composite_metallic_circle(
        img, pad, px(13), avatar_sz, _circle_portrait(my_id, avatar_sz),
        preset='self', ring_width=ring_w,
        fallback_text='?' if not my_id else '', fallback_color=HEX_MUTED,
    )

    draw = ImageDraw.Draw(img)
    name_raw = str(card_data.get('myChampionName') or '').strip() or _champion_name(my_id)
    name_x = pad + avatar_sz + px(13)
    name_sz = max(13, px(17.5))
    name_txt, fit_sz = _fit_header_name(name_raw, px(210), name_sz)
    n_adv = hx.draw_mixed_text(
        draw, name_x, px(26), name_txt, fit_sz, HEX_IVORY,
        bold=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )

    badge_lbl = str(card_data.get('laneLabel') or '训练模式')
    badge_sz = max(9, px(11.0))
    badge_w = max(px(54), round(hx.measure_mixed(badge_lbl, badge_sz, bold=True) + px(16)))
    badge_h = max(17, px(19))
    bx0 = round(name_x + n_adv + px(10))
    by0 = px(17)
    badge_btn = hx.render_arch_button(
        badge_w, badge_h,
        fill_top=(18, 30, 44), fill_bot=(9, 17, 28),
        border_color=(168, 134, 72, 232), top_gleam_alpha=38,
    )
    img.alpha_composite(badge_btn, (bx0, by0))
    draw = ImageDraw.Draw(img)
    hx.draw_mixed_text(draw, bx0 + badge_w / 2.0, by0 + badge_h / 2.0, badge_lbl, badge_sz, HEX_GOLD, bold=True, align='center')

    hx.draw_mixed_text(
        draw, name_x, px(47), '对线速查卡已就绪（测试模式）', max(10, px(11.6)), HEX_MY_COLOR, bold=True,
    )
    hx.draw_mixed_text(
        draw, w - px(16), px(14), '按住 ~ 或 Alt+~ 开关', max(9, px(10.8)), (150, 148, 138, 215),
        align='right',
    )

    hx.draw_arch_hline(img, 2, w - 3, head_bot, color=hx.ARCH_HAIRLINE, alpha=94, feather=px(14))

    title_txt = str(card_data.get('title') or '对线速查卡已就绪 · 当前无敌方英雄')
    hint_txt = str(card_data.get('hint') or '当前训练模式无敌方英雄 · 请在房间点「+ 添加电脑」后查看 1v1 对线速查卡')
    body_w = w - pad * 2
    _draw_feathered_ribbon(img, pad, head_bot + px(10), body_w, px(50), (200, 162, 86), max_alpha=26, accent_left=True)
    draw = ImageDraw.Draw(img)
    hx.draw_mixed_text(
        draw, pad + px(12), head_bot + px(24), title_txt, max(11, px(13.6)), HEX_GOLD,
        bold=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )
    hint_fit = hx.fit_mixed_text(hint_txt, body_w - px(20), max(10, px(12.2)), bold=False)
    hx.draw_mixed_text(
        draw, pad + px(12), head_bot + px(46), hint_fit, max(10, px(12.2)), HEX_IVORY, bold=False,
    )

    if my_curve:
        parts = []
        for bk, bl in (('early', '<25m'), ('mid', '25-35m'), ('late', '35m+')):
            v = my_curve.get(bk)
            if isinstance(v, (int, float)):
                parts.append(f'{bl} {float(v) * 100:.1f}%')
        if parts:
            curve_line = '本英雄发力期基准：' + '  ·  '.join(parts)
            hx.draw_mixed_text(
                draw, pad, h - px(18), curve_line, max(9, px(11.0)), HEX_MUTED, numeric_ascii=True,
            )

    anchor = compute_matchup_card_anchor(viewport_width, viewport_height, (w, h))
    return img, anchor


def render_matchup_card(
    card_data: dict[str, Any] | None,
    viewport_width: int,
    viewport_height: int,
    *,
    jungler_scout: dict[str, Any] | None = None,
    live_game_time: float | None = None,
    live_item_gold: dict[str, Any] | None = None,
    my_team: str | None = None,
) -> tuple[Image.Image, tuple[int, int]] | None:
    """Render the widescreen centered in-game Ranked `~` matchup card (`solo` 1v1, `bot_duo` panoramic, or 1v0 test hint).

    Returns `(image, (anchor_x, anchor_y))` relative to the game viewport, or `None`.
    """
    if not isinstance(card_data, dict):
        return None
    if viewport_width < 640 or viewport_height < 480:
        return None
    if card_data.get('kind') == 'practice_no_enemy':
        if not card_data.get('myChampionId'):
            return None
        return _render_practice_no_enemy_card(card_data, viewport_width, viewport_height)

    eff_gt = live_game_time if live_game_time is not None else card_data.get('liveGameTime')
    active_phase = resolve_live_curve_phase(eff_gt)
    if active_phase is None and isinstance(card_data.get('livePhase'), int) and card_data.get('livePhase') in (0, 1, 2):
        active_phase = int(card_data['livePhase'])
    raw_gold = live_item_gold if live_item_gold is not None else card_data.get('liveEquipmentGold')
    live_gold = extract_matchup_item_gold(card_data, raw_gold, my_team=my_team)

    if card_data.get('kind') == 'bot_duo':
        if not (card_data.get('myChampionId') or card_data.get('allyAdcId') or card_data.get('allySupportId')):
            return None
        return _render_bot_duo_card(
            card_data,
            viewport_width,
            viewport_height,
            jungler_scout=jungler_scout,
            active_phase=active_phase,
            live_gold=live_gold,
        )
    if not card_data.get('myChampionId'):
        return None

    scale = max(0.65, min(viewport_height / 1080.0, viewport_width / 1920.0, 2.0))

    def px(v: float) -> int:
        return round(v * scale)

    scout = jungler_scout if _has_renderable_scout(jungler_scout) else (
        card_data.get('junglerScout') if _has_renderable_scout(card_data.get('junglerScout')) else None
    )
    solo_gold = live_gold if (isinstance(live_gold, dict) and live_gold.get('kind') == 'solo') else None
    tempo = live_phase_tempo_advice(active_phase, card_data.get('myCurve'), card_data.get('enemyCurve'))
    has_live_strip = (solo_gold is not None) or (active_phase is not None)
    live_strip_h = px(32) if has_live_strip else 0

    w = px(CARD_WIDTH)
    base_h = px(CARD_HEIGHT) + live_strip_h
    footer_h = max(30, px(38)) if scout is not None else 0
    h = base_h + footer_h

    # Crisp 90-degree architectural obsidian panel (aligned with docs/images/playbook.png)
    img = hx.render_arch_panel(
        w,
        h,
        fill_top=hx.ARCH_BG_TOP,
        fill_bot=hx.ARCH_BG_BOT,
        fill_alpha=245,
        border_top=hx.ARCH_BORDER_TOP,
        border_mid=hx.ARCH_BORDER_MID,
        border_bot=hx.ARCH_BORDER_BOT,
        border_alpha=240,
        border_width=1,
        inner_groove=True,
        top_highlight=True,
        bottom_highlight=True,
    ).copy()

    pad = px(24)
    head_bot = px(90)

    # Restrained hero-side radial atmospheric glow inside header band
    hx.apply_radial_glow(
        img, pad + px(28), px(50), px(185), px(58), (43, 196, 179),
        max_alpha=30, clip_box=(1, 1, w - 1, head_bot),
    )
    hx.apply_radial_glow(
        img, w - pad - px(28), px(50), px(185), px(58), (217, 104, 104),
        max_alpha=28, clip_box=(1, 1, w - 1, head_bot),
    )

    draw = ImageDraw.Draw(img)
    name_sz = max(14, px(20.5))
    lane_sz = max(10, px(12.2))
    sub_sz = max(10, px(12.0))
    hint_sz = max(9, px(11.0))

    # Top-right quiet dismiss hint (generous vertical clearance above enemy portrait ring)
    hx.draw_mixed_text(
        draw, w - px(16), px(10.5), '按住 ~ 或 Alt+~ 开关', hint_sz, (148, 146, 136, 210),
        bold=False, align='right',
    )

    # 1. Widescreen Header: 52px Ally portrait + 20.5px Name | VS + flat lane badge | Enemy Name + 52px portrait
    my_id = card_data.get('myChampionId')
    en_id = card_data.get('enemyChampionId')
    avatar_sz = max(38, px(52))
    ring_w = max(2, round(2.0 * scale))
    head_y = px(25)

    my_ax = pad
    en_ax = w - pad - avatar_sz
    hx.composite_metallic_circle(
        img, my_ax, head_y, avatar_sz, _circle_portrait(my_id, avatar_sz),
        preset='ally', ring_width=ring_w,
    )
    hx.composite_metallic_circle(
        img, en_ax, head_y, avatar_sz, _circle_portrait(en_id, avatar_sz),
        preset='enemy', ring_width=ring_w,
        fallback_text='?' if not en_id else '', fallback_color=HEX_MUTED,
    )
    draw = ImageDraw.Draw(img)

    cx = w // 2
    lane_lbl = str(card_data.get('laneLabel') or '')
    pill_w = max(px(44), round(hx.measure_mixed(lane_lbl, lane_sz, bold=True) + px(20))) if lane_lbl else px(36)
    center_half = max(px(28), pill_w // 2 + px(10))

    my_name_raw = str(card_data.get('myChampionName') or '').strip() or _champion_name(my_id)
    my_name_x = my_ax + avatar_sz + px(14)
    my_avail_w = max(px(80), (cx - center_half) - my_name_x)
    my_name, my_name_sz = _fit_header_name(my_name_raw, my_avail_w, name_sz)
    hx.draw_mixed_text(
        draw, my_name_x, head_y + px(17), my_name, my_name_sz, HEX_IVORY,
        bold=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )
    hx.draw_mixed_text(draw, my_name_x, head_y + px(41), '我方', sub_sz, HEX_MY_COLOR, bold=True)

    en_name_raw = (str(card_data.get('enemyChampionName') or '').strip() or _champion_name(en_id)) if en_id else '未匹配'
    en_name_x = en_ax - px(14)
    en_avail_w = max(px(80), en_name_x - (cx + center_half))
    en_name, en_name_sz = _fit_header_name(en_name_raw, en_avail_w, name_sz)
    hx.draw_mixed_text(
        draw, en_name_x, head_y + px(17), en_name, en_name_sz, HEX_IVORY,
        bold=True, align='right', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
    )
    hx.draw_mixed_text(
        draw, en_name_x, head_y + px(41), '对位' if en_id else '暂无对位', sub_sz,
        HEX_ENEMY_COLOR if en_id else HEX_MUTED, bold=True, align='right',
    )

    hx.draw_mixed_text(
        draw, cx, head_y + px(13), 'VS', max(12, px(14.5)), HEX_GOLD,
        bold=True, numeric_ascii=True, align='center',
    )
    if lane_lbl:
        pill_h = max(19, px(22))
        px0 = cx - pill_w // 2
        py0 = head_y + px(28)
        lane_btn = hx.render_arch_button(
            pill_w, pill_h,
            fill_top=(16, 28, 42), fill_bot=(8, 16, 26),
            border_color=(168, 134, 72, 235), top_gleam_alpha=42,
        )
        img.alpha_composite(lane_btn, (px0, py0))
        draw = ImageDraw.Draw(img)
        hx.draw_mixed_text(draw, cx, py0 + pill_h / 2.0, lane_lbl, lane_sz, HEX_GOLD, bold=True, align='center')

    # Crisp 1px horizontal divider below header
    hx.draw_arch_hline(img, 2, w - 3, head_bot, color=hx.ARCH_HAIRLINE, alpha=94, feather=px(16))

    # Optional Live Progress & Visible Equipment Gold Strip (0 extra requests; phase-bucketed)
    body_top = head_bot
    if has_live_strip:
        strip_cy = head_bot + live_strip_h / 2.0
        wash = Image.new('RGBA', (max(4, w - 4), max(4, live_strip_h - 1)), (16, 23, 33, 96))
        img.alpha_composite(wash, (2, head_bot + 1))
        draw = ImageDraw.Draw(img)
        ls_sz = max(10, px(12.2))

        cur_x = float(pad)
        if solo_gold is not None:
            my_g_s = _format_live_gold_k(solo_gold['myGold'])
            en_g_s = _format_live_gold_k(solo_gold['enemyGold'])
            diff_s, diff_col = _format_live_gold_diff(solo_gold['diff'])
            cur_x += hx.draw_mixed_text(draw, cur_x, strip_cy, '当前可见装备  ', ls_sz, HEX_MUTED)
            cur_x += hx.draw_mixed_text(
                draw, cur_x, strip_cy, f'我 {my_g_s}', max(11, px(13.0)), HEX_MY_COLOR,
                bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
            )
            cur_x += hx.draw_mixed_text(draw, cur_x, strip_cy, '  vs  ', ls_sz, HEX_DIM_NUM, numeric_ascii=True)
            cur_x += hx.draw_mixed_text(
                draw, cur_x, strip_cy, f'敌 {en_g_s}', max(11, px(13.0)), HEX_ENEMY_COLOR,
                bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
            )
            cur_x += px(10)
            hx.draw_mixed_text(
                draw, cur_x, strip_cy, diff_s, max(11, px(13.2)), diff_col,
                bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
            )
        elif active_phase is not None:
            p_name = CURVE_PHASE_NAMES_ZH[active_phase]
            p_lbl = CURVE_PHASE_LABELS[active_phase]
            cur_x += hx.draw_mixed_text(draw, cur_x, strip_cy, '实时对局进度  ', ls_sz, HEX_MUTED)
            hx.draw_mixed_text(
                draw, cur_x, strip_cy, f'{p_name}阶段（{p_lbl}）', max(11, px(12.8)), HEX_GOLD,
                bold=True, numeric_ascii=True,
            )

        if tempo is not None:
            t_txt, t_tone = tempo
            t_col = _delta_tone_color(t_tone)
            t_w = hx.draw_mixed_text(
                draw, w - pad, strip_cy, t_txt, max(11, px(12.8)), t_col,
                bold=True, align='right', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
            )
            hx.draw_hex_diamond(draw, w - pad - t_w - px(8), strip_cy, max(2.4, 2.8 * scale), t_col)
        elif active_phase is not None and solo_gold is not None:
            p_name = CURVE_PHASE_NAMES_ZH[active_phase]
            p_lbl = CURVE_PHASE_LABELS[active_phase]
            hx.draw_mixed_text(
                draw, w - pad, strip_cy, f'当前 {p_name}（{p_lbl}）', ls_sz, HEX_GOLD,
                bold=True, numeric_ascii=True, align='right',
            )

        body_top = head_bot + live_strip_h
        hx.draw_arch_hline(img, 2, w - 3, body_top, color=hx.ARCH_HAIRLINE, alpha=76, feather=px(16))

    split_x = round(w * 0.515)
    hx.draw_arch_vline(img, split_x, body_top + px(12), base_h - px(14), color=hx.ARCH_HAIRLINE, alpha=84, feather=px(10))

    # --- LEFT COLUMN: Oversized Solo-Kill Ratio + Tug-of-War + Big Matchup Delta + Conclusion ---
    lx0 = pad
    lx1 = split_x - px(22)
    draw = ImageDraw.Draw(img)

    my_rate, en_rate = _resolve_my_enemy_solo_rates(card_data)
    solo_games = int(card_data.get('soloKillGames') or 0)
    delta = card_data.get('matchupDelta')

    sec_lbl_sz = max(11, px(12.8))
    big_pct_sz = max(16, px(21.0))
    big_delta_sz = max(15, px(19.5))
    conc_sz = max(11, px(13.6))

    row1_cy = body_top + px(20)
    sk_title = f'对线单杀 · {solo_games}场' if solo_games > 0 else '对线单杀'
    t_adv = hx.draw_mixed_text(draw, lx0, row1_cy, sk_title, sec_lbl_sz, HEX_MUTED, bold=False)
    sk_tag, sk_tone = solo_kill_status_tag(my_rate)
    if sk_tag:
        sk_col = HEX_POS if sk_tone == 'pos' else (HEX_NEG if sk_tone == 'neg' else HEX_IVORY)
        hx.draw_mixed_text(
            draw, lx0 + t_adv + px(8), row1_cy, sk_tag, max(11, px(13.5)), sk_col,
            bold=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )

    pct_cy = body_top + px(48)
    bar_y0 = body_top + px(66)
    bar_h = max(9, px(12.0))
    bar_y1 = bar_y0 + bar_h

    if my_rate is not None and en_rate is not None:
        my_pct = int(round(my_rate * 100.0))
        en_pct = max(0, min(100, 100 - my_pct))
        my_leads = my_rate >= 0.515
        en_leads = my_rate <= 0.485
        my_col = HEX_MY_COLOR if my_leads else (HEX_IVORY if not en_leads else HEX_MY_SOFT)
        en_col = HEX_ENEMY_COLOR if en_leads else (HEX_IVORY if not my_leads else HEX_ENEMY_SOFT)

        hx.draw_mixed_text(
            draw, lx0, pct_cy, f'我 {my_pct}%', big_pct_sz, my_col,
            bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )
        hx.draw_mixed_text(
            draw, lx1, pct_cy, f'{en_pct}% 敌', big_pct_sz, en_col,
            bold=True, numeric_ascii=True, align='right', stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )
        _draw_tug_of_war_bar(img, lx0, bar_y0, lx1, bar_y1, my_rate, scale=scale)
    else:
        draw.rectangle((lx0, bar_y0, lx1, bar_y1), fill=HEX_TRACK_BG, outline=(46, 56, 68, 175))
        hx.draw_mixed_text(draw, (lx0 + lx1) / 2.0, pct_cy, '暂无对线单杀样本', sec_lbl_sz, HEX_MUTED, align='center')

    # Faint separator above matchup delta & conclusion
    sub_sep_y = bar_y1 + px(16)
    hx.draw_arch_hline(img, lx0, lx1, sub_sep_y, color=hx.ARCH_HAIRLINE, alpha=56, feather=px(10))
    draw = ImageDraw.Draw(img)

    delta_cy = sub_sep_y + px(22)
    hx.draw_mixed_text(draw, lx0, delta_cy, '整局克制差', sec_lbl_sz, hx.TEXT_SECONDARY, bold=False)
    d_text, d_tone = format_matchup_delta_label(delta)
    hx.draw_mixed_text(
        draw, lx1, delta_cy, d_text, big_delta_sz, _delta_tone_color(d_tone),
        bold=(d_tone != 'muted'), numeric_ascii=True, align='right',
        stroke_width=1 if d_tone != 'muted' else 0, stroke_fill=hx.TEXT_SHADOW,
    )

    # Tactical conclusion ribbon at bottom of left column
    conclusion = str(card_data.get('conclusion') or '')
    if conclusion:
        conc_y = delta_cy + px(21)
        conc_h = max(24, px(30))
        tone = str(card_data.get('tone') or 'neutral')
        if tone == 'pos':
            rib_rgb, c_txt = (43, 196, 179), HEX_POS
        elif tone == 'neg':
            rib_rgb, c_txt = (217, 104, 104), (240, 154, 148, 255)
        else:
            rib_rgb, c_txt = (200, 162, 86), HEX_GOLD
        _draw_feathered_ribbon(img, lx0, conc_y, lx1 - lx0, conc_h, rib_rgb, max_alpha=40, accent_left=True)
        draw = ImageDraw.Draw(img)
        hx.draw_mixed_text(
            draw, lx0 + px(12), conc_y + conc_h / 2.0, conclusion, conc_sz, c_txt,
            bold=True, numeric_ascii=True, stroke_width=1, stroke_fill=hx.TEXT_SHADOW,
        )

    # --- RIGHT COLUMN: Spacious 3-Segment Playtime Winrate Curve ---
    rx0 = split_x + px(22)
    rx1 = w - pad
    draw = ImageDraw.Draw(img)

    curve_head_cy = body_top + px(20)
    hx.draw_mixed_text(draw, rx0, curve_head_cy, '发力期胜率曲线', max(11, px(13.2)), HEX_GOLD, bold=True)

    # Compact diamond legend on right column top-right
    dr = max(2.2, 2.6 * scale)
    en_w = hx.draw_mixed_text(draw, rx1, curve_head_cy, '敌方', hint_sz, HEX_MUTED, align='right')
    hx.draw_hex_diamond(draw, rx1 - en_w - px(7), curve_head_cy, dr, HEX_ENEMY_COLOR)
    my_x = rx1 - en_w - px(20)
    my_w = hx.draw_mixed_text(draw, my_x, curve_head_cy, '我方', hint_sz, HEX_MUTED, align='right')
    hx.draw_hex_diamond(draw, my_x - my_w - px(7), curve_head_cy, dr, HEX_MY_COLOR)

    _draw_curve_rows(
        img,
        card_data.get('myCurve') or {},
        card_data.get('enemyCurve') or {},
        x0=rx0,
        x1=rx1,
        start_y=body_top + px(48),
        row_step=max(32.0, 44.0 * scale),
        scale=scale,
        lbl_sz=max(12, px(13.5)),
        num_sz=max(12, px(14.8)),
        bar_h=max(4, px(5.0)),
        lbl_w=px(58),
        val_w=px(106),
        active_phase=active_phase,
    )

    draw = ImageDraw.Draw(img)
    hx.draw_mixed_text(
        draw, rx1, base_h - px(16), '50% 金线基准 · 高亮当前阶段与强势方' if active_phase is not None else '50% 金线基准 · 高亮各阶段强势方',
        max(9, px(10.5)), (134, 138, 142, 188),
        align='right',
    )

    if scout is not None and footer_h > 0:
        _draw_matchup_jungler_footer(img, scout, base_h=base_h, footer_h=footer_h, scale=scale)

    anchor = compute_matchup_card_anchor(viewport_width, viewport_height, (w, h))
    return img, anchor


__all__ = [
    'BOT_DUO_CARD_HEIGHT',
    'BOT_DUO_CARD_WIDTH',
    'CARD_HEIGHT',
    'CARD_WIDTH',
    'CURVE_PHASE_KEYS',
    'CURVE_PHASE_LABELS',
    'LIVE_GOLD_BUCKET_SIZE',
    'compute_matchup_card_anchor',
    'extract_matchup_item_gold',
    'format_matchup_delta_label',
    'live_phase_tempo_advice',
    'matchup_live_cache_key',
    'render_matchup_card',
    'resolve_live_curve_phase',
    'solo_kill_status_tag',
]
