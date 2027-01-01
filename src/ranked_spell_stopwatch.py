"""Pure-local manual enemy summoner-spell & ultimate stopwatch for Ranked Mode.

Safety & performance contract:
  - Strictly opt-in (`ranked_spell_stopwatch_enabled` defaults to False).
  - 100% pure local manual timer: zero memory reads, zero injection, zero LCU writes,
    zero screen capture / OCR, zero extra in-game HTTP requests.
  - Consumes only already-fetched local `127.0.0.1:2999/liveclientdata` visible fields
    (`summonerSpells`, `items`, `level`, `gameTime`) and offline `ranked-insights-dual.json`
    tables (`ultCooldowns`, `itemAbilityHaste`, `itemUltimateHaste`, `itemSummonerHaste`).
"""
from __future__ import annotations

import math
import os
import re
import time
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image

import ranked_insights as ri
from runtime_paths import HERE, PROBE, ROOT

# Standard Summoner's Rift summoner spells (9 official spells).
STANDARD_SUMMONER_SPELLS: dict[int, dict[str, Any]] = {
    1: {'id': 1, 'key': 'SummonerBoost', 'en': 'Cleanse', 'zh': '净化', 'baseCd': 240},
    3: {'id': 3, 'key': 'SummonerExhaust', 'en': 'Exhaust', 'zh': '虚弱', 'baseCd': 240},
    4: {'id': 4, 'key': 'SummonerFlash', 'en': 'Flash', 'zh': '闪现', 'baseCd': 300},
    6: {'id': 6, 'key': 'SummonerHaste', 'en': 'Ghost', 'zh': '疾跑', 'baseCd': 240},
    7: {'id': 7, 'key': 'SummonerHeal', 'en': 'Heal', 'zh': '治疗', 'baseCd': 240},
    11: {'id': 11, 'key': 'SummonerSmite', 'en': 'Smite', 'zh': '惩戒', 'baseCd': 90},
    12: {'id': 12, 'key': 'SummonerTeleport', 'en': 'Teleport', 'zh': '传送', 'baseCd': 300, 'unleashedCd': 240},
    14: {'id': 14, 'key': 'SummonerDot', 'en': 'Ignite', 'zh': '点燃', 'baseCd': 180},
    21: {'id': 21, 'key': 'SummonerBarrier', 'en': 'Barrier', 'zh': '屏障', 'baseCd': 180},
}

UNLEASHED_TELEPORT_TIME_S = 600.0
SHORT_ULT_THRESHOLD_S = 15.0
# Champions whose R is a form-swap / level-1 resettable mantra / fury bar where a fixed timer is meaningless.
SHORT_OR_RESET_ULT_CHAMPION_IDS: frozenset[int] = frozenset({
    43,   # Karma (Mantra available Lv1, heavily reduced by passive)
    102,  # Shyvana (Fury-based transformation, 0s CD in DDragon)
})

DOUBLE_CLICK_THROTTLE_S = 0.4
ADJUST_STEP_S = 10.0
DEFAULT_CLICK_DELAY_S = 5.0
URGENT_REMAINING_S = 30.0
CORNER_URGENT_REMAINING_S = 20.0
CORNER_EDGE_INSET_PX = 8
CORNER_RIGHT_INSET_PX = CORNER_EDGE_INSET_PX
CORNER_ANCHOR_Y_RATIO = 0.18
CORNER_MAX_VISIBLE = 8
CORNER_MAX_SPELLS_PER_NODE = 3
SLOTS: tuple[str, str, str] = ('D', 'F', 'R')

_SPELL_MATCH_RULES: tuple[tuple[int, tuple[str, ...]], ...] = (
    (4, ('summonerflash', 'flash', '闪现', '閃現')),
    (12, ('unleashedteleport', 'summonerteleport', 'teleportupgrade', 'teleport', '传送', '傳送')),
    (1, ('summonerboost', 'cleanse', '净化', '淨化')),
    (3, ('summonerexhaust', 'exhaust', '虚弱', '虛弱')),
    (6, ('summonerhaste', 'ghost', '疾跑', '幽灵疾步', '幽靈疾步')),
    (7, ('summonerheal', 'heal', '治疗', '治療')),
    (11, ('summonersmite', 'smite', '惩戒', '懲戒')),
    (14, ('summonerdot', 'ignite', '点燃', '引燃', '點燃')),
    (21, ('summonerbarrier', 'barrier', '屏障')),
)

_INITIAL_PROBE = PROBE


def _active_probe_dir() -> Path:
    if PROBE != _INITIAL_PROBE:
        return PROBE
    env_probe = os.environ.get('LOL_PROBE')
    return Path(env_probe) if env_probe else PROBE


def spell_asset_search_dirs() -> list[Path]:
    probe = _active_probe_dir()
    dirs = [
        probe / 'ranked-assets' / 'spells',
        HERE.parent / 'assets' / 'spells',
        HERE.parent / 'mvp-src' / 'assets' / 'spells',
        ROOT / 'mvp' / 'assets' / 'spells',
        ROOT / 'mvp-src' / 'assets' / 'spells',
    ]
    seen: set[Path] = set()
    out: list[Path] = []
    for d in dirs:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


@lru_cache(maxsize=64)
def _load_spell_icon_cached(spell_id: int, size: int, search_key: tuple[str, ...]) -> Image.Image | None:
    if spell_id not in STANDARD_SUMMONER_SPELLS or size <= 0:
        return None
    for dir_str in search_key:
        path = Path(dir_str) / f'{spell_id}.png'
        if not path.is_file():
            continue
        try:
            with Image.open(path) as img:
                rgba = img.convert('RGBA')
                if rgba.size != (size, size):
                    rgba = rgba.resize((size, size), Image.Resampling.LANCZOS)
                return rgba
        except OSError:
            continue
    return None


def load_spell_icon(spell_id: int | None, size: int) -> Image.Image | None:
    if not isinstance(spell_id, int) or spell_id not in STANDARD_SUMMONER_SPELLS:
        return None
    dirs = tuple(str(d) for d in spell_asset_search_dirs())
    return _load_spell_icon_cached(spell_id, max(8, int(size)), dirs)


def clear_spell_icon_cache() -> None:
    _load_spell_icon_cached.cache_clear()
    _render_orbital_spell_badge_cached.cache_clear()


def _positive_int(val: Any) -> int | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val if val > 0 else None
    if isinstance(val, str) and val.strip().isdigit():
        num = int(val.strip())
        return num if num > 0 else None
    return None


def parse_summoner_spell_id(raw: Any) -> int | None:
    """Resolve a 2999 `summonerSpells` entry (dict, rawDisplayName, displayName, or int ID) to standard spell ID."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw in STANDARD_SUMMONER_SPELLS else None

    candidates: list[str] = []
    if isinstance(raw, dict):
        sid = _positive_int(raw.get('id') if 'id' in raw else raw.get('spellId'))
        if sid in STANDARD_SUMMONER_SPELLS:
            return sid
        for key in ('rawDisplayName', 'rawDescription', 'displayName', 'name'):
            val = raw.get(key)
            if isinstance(val, str) and val.strip():
                candidates.append(val.strip())
    elif isinstance(raw, str):
        s = raw.strip()
        if s.isdigit():
            sid = int(s)
            return sid if sid in STANDARD_SUMMONER_SPELLS else None
        if s:
            candidates.append(s)

    for text in candidates:
        low = text.lower()
        compact = re.sub(r'[\s_\-]+', '', low)
        for spell_id, tokens in _SPELL_MATCH_RULES:
            for tok in tokens:
                if tok in low or tok in compact:
                    return spell_id
    return None


def effective_cooldown(base_cd: float | int, haste: int = 0) -> int:
    """Apply League's exact haste formula: `round(base_cd * 100 / (100 + haste))`."""
    cd = float(base_cd)
    if cd <= 0.0:
        return 0
    h = max(0, int(haste))
    return max(1, int(round(cd * 100.0 / (100.0 + h))))


def summoner_base_cooldown(spell_id: int | None, *, game_time: float | None = None) -> int | None:
    """Return base cooldown for one of the 9 standard SR spells (Teleport -> 240s at >= 10:00)."""
    if not isinstance(spell_id, int) or spell_id not in STANDARD_SUMMONER_SPELLS:
        return None
    spec = STANDARD_SUMMONER_SPELLS[spell_id]
    if spell_id == 12 and isinstance(game_time, (int, float)) and not isinstance(game_time, bool):
        if float(game_time) >= UNLEASHED_TELEPORT_TIME_S:
            return int(spec['unleashedCd'])
    return int(spec['baseCd'])


def summoner_effective_cooldown(
    spell_id: int | None,
    *,
    game_time: float | None = None,
    summoner_haste: int = 0,
) -> int | None:
    base = summoner_base_cooldown(spell_id, game_time=game_time)
    if base is None:
        return None
    return effective_cooldown(base, summoner_haste)


def compute_player_item_haste(
    items: Any,
    *,
    snapshot: dict[str, Any] | None = None,
) -> dict[str, int]:
    """Compute visible `(abilityHaste, ultimateHaste, summonerHaste)` from a 2999 player's `items` list.

    - General `abilityHaste` sums across equipped items.
    - Unique-passive `ultimateHaste` and `summonerHaste` deduplicate by `itemID` to prevent double-counting.
    """
    if not isinstance(items, list) or not items:
        return {'abilityHaste': 0, 'ultimateHaste': 0, 'summonerHaste': 0}

    ah_map = ri.get_item_ability_haste(snapshot=snapshot)
    uh_map = ri.get_item_ultimate_haste(snapshot=snapshot)
    sh_map = ri.get_item_summoner_haste(snapshot=snapshot)

    total_ah = 0
    total_uh = 0
    total_sh = 0
    seen_uh: set[int] = set()
    seen_sh: set[int] = set()

    for row in items:
        if not isinstance(row, dict):
            continue
        iid = _positive_int(row.get('itemID') if 'itemID' in row else row.get('itemId'))
        if iid is None:
            continue
        if iid in ah_map:
            total_ah += ah_map[iid]
        if iid in uh_map and iid not in seen_uh:
            seen_uh.add(iid)
            total_uh += uh_map[iid]
        if iid in sh_map and iid not in seen_sh:
            seen_sh.add(iid)
            total_sh += sh_map[iid]

    return {
        'abilityHaste': total_ah,
        'ultimateHaste': total_uh,
        'summonerHaste': total_sh,
    }


def ultimate_slot_spec(
    champion_id: int | None,
    level: int | None,
    *,
    ability_haste: int = 0,
    ultimate_haste: int = 0,
    snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve enemy ultimate `R` slot state and effective cooldown.

    Rules:
      - Form-swap / ultra-short ult (rank-1 base CD < 15s, or Karma/Shyvana) -> `disabled_short_ult` (`—`).
      - Enemy `level < 6` -> `locked_pre6` (`6级`), disabled.
      - Rank mapping: `6..10` -> rank 1, `11..15` -> rank 2, `>= 16` -> rank 3.
      - Effective CD applies `ability_haste + ultimate_haste`.
    """
    cid = _positive_int(champion_id)
    if cid is None:
        return {
            'status': 'disabled_short_ult',
            'clickable': False,
            'rank': 0,
            'baseCd': None,
            'effectiveCd': None,
            'disabledLabel': '—',
        }

    ult_table = ri.get_ult_cooldowns(snapshot=snapshot)
    cds = ult_table.get(cid)
    if (not cds or all(float(v) <= 0.0 for v in cds)) and cid in ri.ULT_COOLDOWN_FALLBACKS:
        cds = tuple(float(v) for v in ri.ULT_COOLDOWN_FALLBACKS[cid])
    if cid in SHORT_OR_RESET_ULT_CHAMPION_IDS or not cds:
        return {
            'status': 'disabled_short_ult',
            'clickable': False,
            'rank': 0,
            'baseCd': float(cds[0]) if cds else None,
            'effectiveCd': None,
            'disabledLabel': '—',
        }

    rank1_cd = float(cds[0])
    if rank1_cd < SHORT_ULT_THRESHOLD_S:
        return {
            'status': 'disabled_short_ult',
            'clickable': False,
            'rank': 0,
            'baseCd': rank1_cd,
            'effectiveCd': None,
            'disabledLabel': '—',
        }

    if isinstance(level, int) and not isinstance(level, bool) and level < 6:
        return {
            'status': 'locked_pre6',
            'clickable': False,
            'rank': 0,
            'baseCd': rank1_cd,
            'effectiveCd': None,
            'disabledLabel': '6级',
        }

    eff_level = level if (isinstance(level, int) and not isinstance(level, bool) and level >= 6) else 6
    if eff_level >= 16:
        rank = 3
    elif eff_level >= 11:
        rank = 2
    else:
        rank = 1
    idx = min(rank - 1, len(cds) - 1)
    base_cd = float(cds[idx])
    eff_cd = effective_cooldown(base_cd, max(0, int(ability_haste)) + max(0, int(ultimate_haste)))
    return {
        'status': 'ready',
        'clickable': True,
        'rank': rank,
        'baseCd': base_cd,
        'effectiveCd': eff_cd,
        'abilityHaste': max(0, int(ability_haste)),
        'ultimateHaste': max(0, int(ultimate_haste)),
        'disabledLabel': '',
    }


def resolve_enemy_side(
    team_one: list[dict[str, Any]],
    team_two: list[dict[str, Any]],
    *,
    my_team: str | None = None,
    my_champion_id: int | None = None,
) -> tuple[str, str, str]:
    """Determine which side is the enemy team and where to dock the companion stopwatch bar.

    Returns `(enemy_team_key, enemy_live_team, dock_side)`:
      - Local player on Blue (`teamOne`/`ORDER`) -> enemy is `('teamTwo', 'CHAOS', 'right')`
      - Local player on Red (`teamTwo`/`CHAOS`) -> enemy is `('teamOne', 'ORDER', 'left')`
    """
    mt = str(my_team or '').strip()
    if mt in ('teamOne', 'ORDER'):
        return 'teamTwo', 'CHAOS', 'right'
    if mt in ('teamTwo', 'CHAOS'):
        return 'teamOne', 'ORDER', 'left'

    if any(isinstance(p, dict) and p.get('isSelf') for p in (team_two or ())):
        return 'teamOne', 'ORDER', 'left'
    if any(isinstance(p, dict) and p.get('isSelf') for p in (team_one or ())):
        return 'teamTwo', 'CHAOS', 'right'

    my_id = _positive_int(my_champion_id)
    if my_id is not None:
        in_one = any(isinstance(p, dict) and _positive_int(p.get('championId')) == my_id for p in (team_one or ()))
        in_two = any(isinstance(p, dict) and _positive_int(p.get('championId')) == my_id for p in (team_two or ()))
        if in_two and not in_one:
            return 'teamOne', 'ORDER', 'left'
        if in_one and not in_two:
            return 'teamTwo', 'CHAOS', 'right'

    return 'teamTwo', 'CHAOS', 'right'


def _live_player_champion_id(row: dict[str, Any]) -> int | None:
    cid = _positive_int(row.get('championId'))
    if cid is not None:
        return cid
    try:
        from game_states import _champion_key
        return _positive_int(_champion_key(row)[2])
    except Exception:
        return None


def _clip_diag_text(value: Any, limit: int = 48) -> str:
    if value is None:
        return ''
    s = str(value).replace('\r', ' ').replace('\n', ' ').strip()
    return s[:limit] + ('...' if len(s) > limit else '')


def _summarize_diag_spell(raw: Any) -> str:
    if raw is None:
        return 'none'
    if isinstance(raw, dict):
        rd = _clip_diag_text(raw.get('rawDisplayName'))
        dn = _clip_diag_text(raw.get('displayName'))
        return f'raw={rd!r}/disp={dn!r}'
    return _clip_diag_text(raw)


def _resolve_slot_spell_id(
    slot_name: str,
    live_row: dict[str, Any] | None,
    player: dict[str, Any],
    cid: int | None,
    sticky_spells: dict[tuple[int, str], int] | None,
) -> int | None:
    """Resolve D/F spell ID with non-short-circuiting fallback: live -> player.summonerSpells -> LCU spellId -> sticky."""
    live_key = 'summonerSpellOne' if slot_name == 'D' else 'summonerSpellTwo'
    lcu_key = 'spell1Id' if slot_name == 'D' else 'spell2Id'

    candidates: list[Any] = []
    if isinstance(live_row, dict):
        lsp = live_row.get('summonerSpells')
        if isinstance(lsp, dict) and live_key in lsp:
            candidates.append(lsp.get(live_key))
    psp = player.get('summonerSpells')
    if isinstance(psp, dict) and live_key in psp:
        candidates.append(psp.get(live_key))
    if lcu_key in player:
        candidates.append(player.get(lcu_key))

    for cand in candidates:
        sid = parse_summoner_spell_id(cand)
        if sid is not None:
            if sticky_spells is not None and cid is not None:
                sticky_spells[(cid, slot_name)] = sid
            return sid

    if sticky_spells is not None and cid is not None:
        cached = sticky_spells.get((cid, slot_name))
        if isinstance(cached, int) and cached in STANDARD_SUMMONER_SPELLS:
            return cached
    return None


def _resolve_player_identity_key(player: dict[str, Any], team_cid_counts: dict[int, int]) -> str | None:
    """Compute a stable within-match enemy player identity key (PUUID first, else team-unique championId)."""
    if not isinstance(player, dict):
        return None
    raw_puuid = player.get('puuid')
    if isinstance(raw_puuid, str):
        cleaned = raw_puuid.strip().lower()
        if cleaned and cleaned != '00000000-0000-0000-0000-000000000000' and len(cleaned) >= 8:
            return f'puuid:{cleaned}'
    cid = _positive_int(player.get('championId'))
    if cid is not None and team_cid_counts.get(cid, 0) == 1:
        return f'cid:{cid}'
    return None


def make_stopwatch_timer_key(
    match_key: Any,
    enemy_team: str | None,
    player_key: str,
    slot: str,
    spell_id: int | None = None,
) -> tuple[Any, str, str, str, int]:
    """Canonical identity key `(match_key, enemy_team, player_identity_key, slot, spell_id)`."""
    sid = int(spell_id) if (slot in ('D', 'F') and isinstance(spell_id, int) and spell_id > 0) else 0
    return (match_key, str(enemy_team or '').upper(), str(player_key), str(slot), sid)


def build_enemy_stopwatch_rows(
    enemy_team: list[dict[str, Any]],
    live_playerlist: list[dict[str, Any]] | None = None,
    *,
    enemy_live_team: str | None = None,
    game_time: float | None = None,
    snapshot: dict[str, Any] | None = None,
    sticky_spells: dict[tuple[Any, str], int] | None = None,
    diag_log: Any = None,
    diag_seen: set[tuple[Any, ...]] | None = None,
) -> list[dict[str, Any]]:
    """Build 5 row specs aligned 1:1 with the enemy team rows in `render_tab_ranked_board`."""
    from ranked_counter_data import normalize_lane

    raw_team = list(enemy_team or ())[:5]
    valid_team = [p for p in raw_team if isinstance(p, dict)]
    if len(valid_team) >= 2 or any(p is None for p in raw_team):
        from ranked_stats_views import align_team_to_canonical_slots
        aligned_team: list[dict[str, Any] | None] = align_team_to_canonical_slots(raw_team)
    else:
        aligned_team = [valid_team[0] if valid_team else None, None, None, None, None]

    team_cid_counts: dict[int, int] = {}
    for p in valid_team:
        pcid = _positive_int(p.get('championId'))
        if pcid is not None:
            team_cid_counts[pcid] = team_cid_counts.get(pcid, 0) + 1

    # 3-tier 2999 lookup: (enemy_live_team, championId) -> (enemy_live_team, unique canonical_position) -> cross-team unique championId.
    live_by_team_cid: dict[int, dict[str, Any]] = {}
    live_by_team_pos_raw: dict[str, list[dict[str, Any]]] = {}
    live_by_any_cid_raw: dict[int, list[dict[str, Any]]] = {}
    target_team = str(enemy_live_team or '').upper()
    if isinstance(live_playerlist, list):
        for prow in live_playerlist:
            if not isinstance(prow, dict):
                continue
            pteam = str(prow.get('team') or '').upper()
            cid = _live_player_champion_id(prow)
            if cid is not None:
                live_by_any_cid_raw.setdefault(cid, []).append(prow)
            if target_team and pteam and pteam != target_team:
                continue
            if cid is not None and cid not in live_by_team_cid:
                live_by_team_cid[cid] = prow
            pos_live = normalize_lane(prow.get('position'))
            if pos_live:
                live_by_team_pos_raw.setdefault(pos_live, []).append(prow)
    live_by_team_pos: dict[str, dict[str, Any]] = {
        pos: items[0] for pos, items in live_by_team_pos_raw.items() if len(items) == 1
    }
    live_by_unique_cid: dict[int, dict[str, Any]] = {
        c_id: items[0] for c_id, items in live_by_any_cid_raw.items() if len(items) == 1
    }

    rows: list[dict[str, Any]] = []
    for row_idx in range(5):
        player = aligned_team[row_idx] if row_idx < len(aligned_team) else None
        if not isinstance(player, dict):
            rows.append({
                'rowIndex': row_idx,
                'championId': None,
                'playerKey': None,
                'enemyTeam': target_team,
                'level': None,
                'abilityHaste': 0,
                'ultimateHaste': 0,
                'summonerHaste': 0,
                'slots': {
                    'D': {'slot': 'D', 'spellId': None, 'status': 'empty', 'clickable': False, 'effectiveCd': None, 'disabledLabel': ''},
                    'F': {'slot': 'F', 'spellId': None, 'status': 'empty', 'clickable': False, 'effectiveCd': None, 'disabledLabel': ''},
                    'R': {'slot': 'R', 'spellId': None, 'status': 'empty', 'clickable': False, 'effectiveCd': None, 'disabledLabel': ''},
                },
            })
            continue

        cid = _positive_int(player.get('championId'))
        player_key = _resolve_player_identity_key(player, team_cid_counts)
        player_pos = normalize_lane(player.get('position'))
        live_row = live_by_team_cid.get(cid) if cid is not None else None
        if live_row is None and player_pos is not None:
            cand_live = live_by_team_pos.get(player_pos)
            if isinstance(cand_live, dict):
                cand_cid = _live_player_champion_id(cand_live)
                if cid is None or cand_cid is None or cand_cid == cid:
                    live_row = cand_live
        if live_row is None and cid is not None:
            live_row = live_by_unique_cid.get(cid)
        if live_row is None and isinstance(player.get('livePlayer'), dict):
            live_row = player['livePlayer']

        # Level & items from 2999 live playerlist (or direct fields on preview/test player dicts).
        raw_level = (live_row or {}).get('level')
        if raw_level is None:
            raw_level = player.get('level')
        level = int(raw_level) if isinstance(raw_level, int) and not isinstance(raw_level, bool) else None

        items = (live_row or {}).get('items')
        if items is None:
            items = player.get('items')
        haste = compute_player_item_haste(items, snapshot=snapshot)

        # Summoner spells D / F (non-short-circuiting multi-source + per-match sticky cache)
        d_id = _resolve_slot_spell_id('D', live_row, player, cid, sticky_spells)
        f_id = _resolve_slot_spell_id('F', live_row, player, cid, sticky_spells)
        d_cd = summoner_effective_cooldown(d_id, game_time=game_time, summoner_haste=haste['summonerHaste'])
        f_cd = summoner_effective_cooldown(f_id, game_time=game_time, summoner_haste=haste['summonerHaste'])

        # Rate-limited, strictly sanitized diagnostic log (zero riotId / summonerName / puuid)
        if (
            callable(diag_log)
            and isinstance(live_playerlist, list)
            and live_playerlist
            and (live_row is None or d_id is None or f_id is None)
        ):
            diag_key = (cid, player_pos, live_row is not None, d_id is None, f_id is None)
            if diag_seen is None or diag_key not in diag_seen:
                if diag_seen is not None:
                    diag_seen.add(diag_key)
                l_spells = live_row.get('summonerSpells') if isinstance(live_row, dict) else None
                spell_keys = sorted(str(k) for k in l_spells.keys()) if isinstance(l_spells, dict) else []
                d_diag = _summarize_diag_spell(l_spells.get('summonerSpellOne') if isinstance(l_spells, dict) else None)
                f_diag = _summarize_diag_spell(l_spells.get('summonerSpellTwo') if isinstance(l_spells, dict) else None)
                raw_cn = _clip_diag_text(live_row.get('rawChampionName')) if isinstance(live_row, dict) else ''
                disp_cn = _clip_diag_text(live_row.get('championName')) if isinstance(live_row, dict) else ''
                try:
                    diag_log(
                        f'秒表技能诊断：cid={cid} pos={player_pos} live_hit={live_row is not None} '
                        f'rawChampionName={raw_cn!r} championName={disp_cn!r} '
                        f'spell_keys={spell_keys} D=({d_id}:{d_diag}) F=({f_id}:{f_diag})'
                    )
                except Exception:
                    pass

        d_slot = {
            'slot': 'D',
            'spellId': d_id,
            'status': 'ready' if d_cd else 'empty',
            'clickable': bool(d_cd),
            'baseCd': summoner_base_cooldown(d_id, game_time=game_time),
            'effectiveCd': d_cd,
            'disabledLabel': '—' if not d_cd else '',
        }
        f_slot = {
            'slot': 'F',
            'spellId': f_id,
            'status': 'ready' if f_cd else 'empty',
            'clickable': bool(f_cd),
            'baseCd': summoner_base_cooldown(f_id, game_time=game_time),
            'effectiveCd': f_cd,
            'disabledLabel': '—' if not f_cd else '',
        }
        r_spec = ultimate_slot_spec(
            cid,
            level,
            ability_haste=haste['abilityHaste'],
            ultimate_haste=haste['ultimateHaste'],
            snapshot=snapshot,
        )
        r_slot = {'slot': 'R', 'spellId': None, **r_spec}

        rows.append({
            'rowIndex': row_idx,
            'championId': cid,
            'playerKey': player_key,
            'enemyTeam': target_team,
            'level': level,
            'abilityHaste': haste['abilityHaste'],
            'ultimateHaste': haste['ultimateHaste'],
            'summonerHaste': haste['summonerHaste'],
            'slots': {'D': d_slot, 'F': f_slot, 'R': r_slot},
        })

    return rows


class RankedSpellStopwatch:
    """In-memory pure-local manual countdown state machine for the 5 enemy rows x [D, F, R].

    Running timers bind to stable identity keys `(match_key, enemy_team, player_identity_key, slot, spell_id)`
    so lane reordering never transfers a running timer to a different champion.
    Legacy `(row_idx, slot)` calls remain supported for offline previews and unit tests.
    """

    def __init__(
        self,
        *,
        throttle_seconds: float = DOUBLE_CLICK_THROTTLE_S,
        adjust_step: float = ADJUST_STEP_S,
        click_delay_seconds: float = DEFAULT_CLICK_DELAY_S,
    ):
        self.throttle_seconds = max(0.0, float(throttle_seconds))
        self.adjust_step = max(1.0, float(adjust_step))
        self.click_delay_seconds = max(0.0, float(click_delay_seconds))
        self._match_key: Any = None
        self._timers: dict[Any, dict[str, float]] = {}
        self._sticky_spells: dict[tuple[Any, str], int] = {}
        self._diag_logged: set[tuple[Any, ...]] = set()
        self._anchor_game_time: float | None = None
        self._anchor_mono: float | None = None

    @property
    def sticky_spells(self) -> dict[tuple[Any, str], int]:
        return self._sticky_spells

    @property
    def diag_seen(self) -> set[tuple[Any, ...]]:
        return self._diag_logged

    def clear(self) -> None:
        self._timers.clear()
        self._sticky_spells.clear()
        self._diag_logged.clear()
        self._anchor_game_time = None
        self._anchor_mono = None

    def sync_match(self, match_key: Any, *, active: bool = True) -> bool:
        """Reset all timers on match switch or when leaving `InProgress`. Returns True if cleared."""
        if not active:
            had = bool(self._timers) or self._match_key is not None
            self.clear()
            self._match_key = None
            return had
        if self._match_key != match_key:
            self.clear()
            self._match_key = match_key
            return True
        return False

    def _resolve_now(self, game_time: float | None = None, *, mono: float | None = None) -> tuple[float, float]:
        m = time.monotonic() if mono is None else float(mono)
        if isinstance(game_time, (int, float)) and not isinstance(game_time, bool) and math.isfinite(float(game_time)) and float(game_time) >= 0.0:
            gt = float(game_time)
            # Detect a match restart / reset if gameTime jumped sharply backward (> 15s).
            if self._anchor_game_time is not None and gt < self._anchor_game_time - 15.0:
                self._timers.clear()
            elif self._anchor_game_time is None and self._timers:
                # Re-anchor any timers that started before gameTime was received.
                old_now = m
                for entry in self._timers.values():
                    rem = max(0.0, entry['readyAt'] - old_now)
                    entry['readyAt'] = gt + rem
                    entry['startedAt'] = gt - max(0.0, entry['duration'] - rem)
            self._anchor_game_time = gt
            self._anchor_mono = m
            return gt, m

        if self._anchor_game_time is not None and self._anchor_mono is not None:
            return self._anchor_game_time + max(0.0, m - self._anchor_mono), m
        return m, m

    def prune_expired(self, *, game_time: float | None = None, mono: float | None = None) -> int:
        now, _ = self._resolve_now(game_time, mono=mono)
        expired = [k for k, v in self._timers.items() if v['readyAt'] <= now]
        for k in expired:
            del self._timers[k]
        return len(expired)

    def timer_key_for(
        self,
        *,
        player_key: str,
        slot: str,
        enemy_team: str | None = None,
        spell_id: int | None = None,
    ) -> tuple[Any, str, str, str, int]:
        return make_stopwatch_timer_key(self._match_key, enemy_team, player_key, slot, spell_id)

    def handle_click(
        self,
        row_idx: int,
        slot: str,
        button: str,
        effective_cd: int | float | None,
        *,
        player_key: str | None = None,
        enemy_team: str | None = None,
        spell_id: int | None = None,
        game_time: float | None = None,
        mono: float | None = None,
    ) -> bool:
        """Process a left/right click on a stable player identity (or legacy `(row_idx, slot)`).

        - Left click idle -> start countdown using `effective_cd`.
        - Left click running -> after 0.4s anti-double-click throttle, subtract 10s (<= 0 resets to idle).
        - Right click running -> immediately clear back to idle.
        """
        if slot not in SLOTS:
            return False
        if player_key is not None:
            if not isinstance(player_key, str) or not player_key.strip():
                return False
            key: Any = self.timer_key_for(
                player_key=player_key.strip(),
                slot=slot,
                enemy_team=enemy_team,
                spell_id=spell_id,
            )
        else:
            if not (0 <= int(row_idx) < 5):
                return False
            key = (int(row_idx), slot)
        now, mono_now = self._resolve_now(game_time, mono=mono)
        self.prune_expired(game_time=game_time, mono=mono_now)
        btn = str(button or '').lower()

        if btn == 'right':
            if key in self._timers:
                del self._timers[key]
                return True
            return False

        if btn != 'left':
            return False

        existing = self._timers.get(key)
        if existing is None:
            if not isinstance(effective_cd, (int, float)) or isinstance(effective_cd, bool) or float(effective_cd) <= 0.0:
                return False
            dur = max(1.0, float(effective_cd) - self.click_delay_seconds)
            self._timers[key] = {
                'startedAt': now,
                'readyAt': now + dur,
                'duration': dur,
                'lastClickMono': mono_now,
            }
            return True

        # Running timer: guard against accidental double-clicks within 0.4s.
        if mono_now - existing['lastClickMono'] < self.throttle_seconds:
            return False

        existing['readyAt'] -= self.adjust_step
        existing['lastClickMono'] = mono_now
        if existing['readyAt'] <= now:
            del self._timers[key]
        return True

    def set_timer_for_preview(
        self,
        row_idx: int,
        slot: str,
        remaining: float,
        duration: float,
        *,
        player_key: str | None = None,
        enemy_team: str | None = None,
        spell_id: int | None = None,
        game_time: float = 900.0,
        mono: float = 100.0,
    ) -> None:
        """Helper for deterministic offline previews and unit tests."""
        now, mono_now = self._resolve_now(game_time, mono=mono)
        dur = max(1.0, float(duration))
        rem = max(0.1, min(dur, float(remaining)))
        key: Any = (
            self.timer_key_for(player_key=player_key, slot=slot, enemy_team=enemy_team, spell_id=spell_id)
            if player_key
            else (int(row_idx), slot)
        )
        self._timers[key] = {
            'startedAt': now - (dur - rem),
            'readyAt': now + rem,
            'duration': dur,
            'lastClickMono': mono_now - 1.0,
        }

    def get_remaining(
        self,
        row_idx: int,
        slot: str,
        *,
        player_key: str | None = None,
        enemy_team: str | None = None,
        spell_id: int | None = None,
        game_time: float | None = None,
        mono: float | None = None,
    ) -> float:
        now, _ = self._resolve_now(game_time, mono=mono)
        key: Any = (
            self.timer_key_for(player_key=player_key, slot=slot, enemy_team=enemy_team, spell_id=spell_id)
            if player_key
            else (int(row_idx), slot)
        )
        entry = self._timers.get(key)
        if entry is None:
            return 0.0
        rem = entry['readyAt'] - now
        if rem <= 0.0:
            del self._timers[key]
            return 0.0
        return rem

    def has_active_timers(self, *, game_time: float | None = None, mono: float | None = None) -> bool:
        self.prune_expired(game_time=game_time, mono=mono)
        return bool(self._timers)

    def render_tick_signature(self, *, game_time: float | None = None, mono: float | None = None) -> tuple[tuple[str, int], ...]:
        """Compact 1Hz-granular signature of running timers (integer ceiling seconds)."""
        now, _ = self._resolve_now(game_time, mono=mono)
        self.prune_expired(game_time=game_time, mono=mono)
        out: list[tuple[str, int]] = []
        for k, entry in sorted(self._timers.items(), key=lambda kv: repr(kv[0])):
            rem = max(0.0, entry['readyAt'] - now)
            if rem > 0.0:
                out.append((repr(k), int(math.ceil(rem))))
        return tuple(out)

    def apply_to_rows(
        self,
        row_specs: list[dict[str, Any]],
        *,
        game_time: float | None = None,
        mono: float | None = None,
    ) -> list[dict[str, Any]]:
        """Return shallow-copied row specs enriched with live timer countdown fields."""
        now, _ = self._resolve_now(game_time, mono=mono)
        self.prune_expired(game_time=game_time, mono=mono)
        out: list[dict[str, Any]] = []
        for row in row_specs:
            r_idx = int(row.get('rowIndex', len(out)))
            player_key = row.get('playerKey')
            enemy_team = row.get('enemyTeam')
            new_slots: dict[str, dict[str, Any]] = {}
            for slot_name in SLOTS:
                spec = dict((row.get('slots') or {}).get(slot_name) or {'slot': slot_name, 'clickable': False})
                lookup_key: Any = None
                entry = None
                if isinstance(player_key, str) and player_key.strip():
                    id_key = self.timer_key_for(
                        player_key=player_key.strip(),
                        slot=slot_name,
                        enemy_team=enemy_team,
                        spell_id=spec.get('spellId'),
                    )
                    if id_key in self._timers:
                        lookup_key = id_key
                        entry = self._timers[id_key]
                if entry is None and (r_idx, slot_name) in self._timers:
                    lookup_key = (r_idx, slot_name)
                    entry = self._timers[lookup_key]
                if entry is not None and spec.get('clickable'):
                    rem = max(0.0, entry['readyAt'] - now)
                    if rem > 0.0:
                        dur = max(1.0, entry['duration'])
                        spec.update({
                            'running': True,
                            'remaining': rem,
                            'displaySec': int(math.ceil(rem)),
                            'progress': max(0.0, min(1.0, rem / dur)),
                            'urgent': rem < URGENT_REMAINING_S,
                            'duration': dur,
                        })
                    else:
                        del self._timers[lookup_key]
                        spec.update({'running': False, 'remaining': 0.0, 'displaySec': 0, 'progress': 0.0, 'urgent': False})
                else:
                    spec.update({'running': False, 'remaining': 0.0, 'displaySec': 0, 'progress': 0.0, 'urgent': False})
                new_slots[slot_name] = spec
            out.append({**row, 'slots': new_slots})
        return out


def format_corner_remaining(seconds: int | float) -> str:
    """Format compact remaining countdown text strictly in pure seconds (`14s` / `86s` / `248s`)."""
    sec = max(1, int(math.ceil(float(seconds))))
    return f'{sec}s'


def collect_corner_stopwatch_entries(enriched_rows: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Collect active (`remaining > 0`) enemy timers sorted ascending by remaining seconds.

    Marks `urgent=True` strictly when `remaining < 20.0` seconds for warm-gold highlighting.
    """
    if not isinstance(enriched_rows, list) or not enriched_rows:
        return []
    entries: list[dict[str, Any]] = []
    for row in enriched_rows:
        if not isinstance(row, dict):
            continue
        r_idx = int(row.get('rowIndex', 0))
        cid = _positive_int(row.get('championId'))
        slots_map = row.get('slots') if isinstance(row.get('slots'), dict) else {}
        for slot_name in SLOTS:
            spec = slots_map.get(slot_name)
            if not isinstance(spec, dict) or not spec.get('running'):
                continue
            rem = float(spec.get('remaining') or 0.0)
            if rem <= 0.0:
                continue
            dur = max(1.0, float(spec.get('duration') or spec.get('effectiveCd') or rem))
            disp_sec = max(1, int(spec.get('displaySec') or math.ceil(rem)))
            entries.append({
                'rowIndex': r_idx,
                'championId': cid,
                'slot': slot_name,
                'spellId': _positive_int(spec.get('spellId')),
                'remaining': rem,
                'displaySec': disp_sec,
                'timeLabel': format_corner_remaining(rem),
                'duration': dur,
                'progress': max(0.0, min(1.0, rem / dur)),
                'urgent': rem < CORNER_URGENT_REMAINING_S,
            })
    entries.sort(key=lambda e: (e['remaining'], e['rowIndex'], SLOTS.index(e['slot'])))
    return entries


def group_corner_stopwatch_nodes(
    entries: list[dict[str, Any]] | None,
    max_spells_per_node: int = CORNER_MAX_SPELLS_PER_NODE,
) -> list[dict[str, Any]]:
    """Group all active (`remaining > 0`) D/F/R entries for the same enemy hero into ONE orbital orb.

    Strict spatial convention:
      - `summoners`: up to 2 active Summoner Spells (`D` / `F`), sorted ascending by remaining seconds (always LEFT).
      - `ultimate`: active Ultimate (`R`) or None (always RIGHT).
      - `spells`: all active spells for this hero sorted ascending by remaining seconds.
      - Nodes are ordered ascending by each hero's fastest-recovering spell.
    """
    del max_spells_per_node  # All D/F/R for one enemy hero always merge onto 1 orb (left=D/F, right=R).
    if not isinstance(entries, list) or not entries:
        return []
    grouped: dict[tuple[int, int | None], dict[str, dict[str, Any]]] = {}
    for raw in entries:
        if not isinstance(raw, dict):
            continue
        rem = float(raw.get('remaining') or 0.0)
        if rem <= 0.0:
            continue
        r_idx = int(raw.get('rowIndex', 0))
        cid = _positive_int(raw.get('championId'))
        slot_name = str(raw.get('slot') or '')
        if slot_name not in SLOTS:
            continue
        dur = max(1.0, float(raw.get('duration') or rem))
        disp_sec = max(1, int(raw.get('displaySec') or math.ceil(rem)))
        item = {
            **raw,
            'rowIndex': r_idx,
            'championId': cid,
            'slot': slot_name,
            'remaining': rem,
            'displaySec': disp_sec,
            'timeLabel': str(raw.get('timeLabel') or format_corner_remaining(rem)),
            'duration': dur,
            'progress': max(0.0, min(1.0, float(raw.get('progress') if raw.get('progress') is not None else rem / dur))),
            'urgent': bool(rem < CORNER_URGENT_REMAINING_S),
        }
        grouped.setdefault((r_idx, cid), {})[slot_name] = item

    nodes: list[dict[str, Any]] = []
    for (r_idx, cid), by_slot in grouped.items():
        summoners = [by_slot[s] for s in ('D', 'F') if s in by_slot]
        summoners.sort(key=lambda e: (e['remaining'], SLOTS.index(e['slot'])))
        ultimate = by_slot.get('R')
        all_spells = sorted(by_slot.values(), key=lambda e: (e['remaining'], SLOTS.index(e['slot'])))
        if not all_spells:
            continue
        nodes.append({
            'rowIndex': r_idx,
            'championId': cid,
            'summoners': summoners,
            'ultimate': ultimate,
            'spells': all_spells,
            'minRemaining': all_spells[0]['remaining'],
            'urgent': any(e['urgent'] for e in all_spells),
            'primaryProgress': all_spells[0]['progress'],
        })

    nodes.sort(key=lambda n: (n['minRemaining'], n['rowIndex'], SLOTS.index(n['spells'][0]['slot'])))
    return nodes


def should_show_corner_stopwatch(
    *,
    enabled: bool,
    tab_held: bool,
    entries: list[dict[str, Any]] | None,
) -> bool:
    """Corner strip is shown ONLY when opt-in toggle is ON, Tab is NOT held, and >=1 timer is running."""
    return bool(enabled and not tab_held and entries and len(entries) > 0)


def resolve_corner_stopwatch_side(enemy_side: str | None) -> str:
    """Resolve screen edge for the frameless orbital stopwatch by OWN team side.

    - Own team is Blue (`enemy_side == 'right'`) -> dock on screen `'left'` edge.
    - Own team is Red (`enemy_side == 'left'`) -> dock on screen `'right'` edge.
    """
    return 'left' if str(enemy_side or 'right').strip().lower() == 'right' else 'right'


def compute_corner_stopwatch_anchor(
    viewport_width: int,
    viewport_height: int,
    strip_size: tuple[int, int],
    *,
    side: str = 'right',
) -> tuple[int, int]:
    """Anchor the click-through orbital stopwatch on the screen safe edge (`y ~= 18%`, inset `8px` @ 1080p).

    - `side == 'left'` (own team Blue): docks along left safe edge, clearing top-left target bar & bottom-left chat.
    - `side == 'right'` (own team Red): docks along right safe edge, clearing top-right HUD & bottom-right minimap.
    """
    vw = max(1, int(viewport_width))
    vh = max(1, int(viewport_height))
    sw, sh = int(strip_size[0]), int(strip_size[1])
    scale = max(0.7, min(vh / 1080.0, vw / 1920.0, 2.0))
    inset = max(4, round(CORNER_RIGHT_INSET_PX * scale))
    if str(side or 'right').strip().lower() == 'left':
        x = max(4, min(vw - sw - 4, inset))
    else:
        x = max(4, vw - sw - inset)
    preferred_y = round(vh * CORNER_ANCHOR_Y_RATIO)
    min_y = max(12, round(vh * 0.08))
    max_y = max(min_y, round(vh * 0.68) - sh)
    y = max(min_y, min(preferred_y, max_y))
    return int(x), int(y)


def _render_orbital_orb(
    champion_id: int | None,
    progress: float,
    *,
    urgent: bool,
    portrait_d: int,
    dark_ring_w: int,
    ring_w: int,
    glow_pad: int,
) -> Image.Image:
    """Render a 2x-supersampled circular enemy portrait with dark separator and 360-deg cooldown ring."""
    from PIL import ImageDraw
    import ranked_ui_style as hx

    ss = 2
    outer_r = portrait_d / 2.0 + dark_ring_w + ring_w
    tile_d = int(math.ceil((outer_r + glow_pad) * 2.0))
    if (tile_d - portrait_d) % 2 != 0:
        tile_d += 1
    big_d = tile_d * ss
    c = big_d / 2.0

    canvas = Image.new('RGBA', (big_d, big_d), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    r_out = outer_r * ss
    r_in = (portrait_d / 2.0 + dark_ring_w) * ss
    r_port = (portrait_d / 2.0) * ss
    ring_thick = max(2, round(ring_w * ss))

    # Subtle warm-gold outer halo for urgent (<20s) orbs
    if urgent and glow_pad > 0:
        for step, alpha in ((glow_pad * ss, 26), (glow_pad * ss * 0.62, 54), (glow_pad * ss * 0.28, 86)):
            gr = r_out + step
            draw.ellipse((c - gr, c - gr, c + gr, c + gr), fill=(245, 196, 81, alpha))

    # Anti-blend dark backdrop circle behind ring groove + portrait
    r_bg = r_out + max(1.0, 0.7 * ss)
    draw.ellipse((c - r_bg, c - r_bg, c + r_bg, c + r_bg), fill=(8, 12, 18, 224))

    # 360-deg muted groove track
    ring_bbox = (c - r_out, c - r_out, c + r_out, c + r_out)
    draw.arc(ring_bbox, start=0, end=360, fill=(22, 32, 46, 212), width=ring_thick)

    # Clockwise 360-deg progress arc starting from 12 o'clock (-90 deg)
    prog = max(0.0, min(1.0, float(progress)))
    arc_col = (245, 196, 81, 255) if urgent else (91, 184, 200, 248)
    if prog > 0.005:
        sweep = 360.0 * prog
        if sweep >= 359.0:
            draw.arc(ring_bbox, start=0, end=360, fill=arc_col, width=ring_thick)
        else:
            draw.arc(ring_bbox, start=-90.0, end=-90.0 + sweep, fill=arc_col, width=ring_thick)
            # Round end-caps for smooth Hextech finish
            mid_r = (r_in + r_out) / 2.0
            cap_r = max(1.0, (ring_thick - 0.8) / 2.0)
            for deg in (-90.0, -90.0 + sweep):
                rad = math.radians(deg)
                cx_cap = c + mid_r * math.cos(rad)
                cy_cap = c + mid_r * math.sin(rad)
                draw.ellipse((cx_cap - cap_r, cy_cap - cap_r, cx_cap + cap_r, cy_cap + cap_r), fill=arc_col)

    # Crisp dark anti-blend inner ring separating portrait from progress ring
    draw.ellipse((c - r_in, c - r_in, c + r_in, c + r_in), fill=(7, 11, 17, 248))

    # Subtle outer hairline on ring rim
    rim_col = (255, 222, 134, 118) if urgent else (154, 196, 212, 68)
    draw.ellipse((c - r_out, c - r_out, c + r_out, c + r_out), outline=rim_col, width=max(1, ss // 2))

    # Downsample ring + halo 2x -> 1x with LANCZOS for silky AA
    orb = canvas.resize((tile_d, tile_d), Image.Resampling.LANCZOS)

    # Composite crisp circular enemy champion portrait centered inside the dark ring
    p_off = (tile_d - portrait_d) // 2
    portrait = hx.circle_portrait(champion_id, portrait_d)
    if portrait is not None:
        orb.alpha_composite(portrait, (p_off, p_off))
    else:
        pdraw = ImageDraw.Draw(orb)
        pdraw.ellipse((p_off, p_off, p_off + portrait_d - 1, p_off + portrait_d - 1), fill=(20, 28, 38, 255))
        hx.draw_mixed_text(
            pdraw, tile_d / 2.0, tile_d / 2.0, '?', max(11, round(portrait_d * 0.45)),
            (180, 174, 158, 255), bold=True, numeric_ascii=True, align='center',
        )
    return orb


@lru_cache(maxsize=64)
def _render_orbital_spell_badge_cached(
    slot_name: str,
    spell_id: int | None,
    size: int,
    urgent: bool,
    search_key: tuple[str, ...],
) -> Image.Image:
    """Cached 2x-supersampled circular spell/R badge with 1.5px dark outline (gold accent when <20s)."""
    from PIL import ImageChops, ImageDraw
    import ranked_ui_style as hx

    s = max(11, int(size))
    ss = 2
    big = s * ss
    badge_big = Image.new('RGBA', (big, big), (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(badge_big)

    # 1.5px dark outer outline + crisp accent ring
    bdraw.ellipse((0, 0, big - 1, big - 1), fill=(7, 11, 17, 248))
    ring_inset = max(2, round(1.4 * ss))
    accent_col = (245, 196, 81, 255) if urgent else (164, 184, 198, 215)
    bdraw.ellipse((ring_inset, ring_inset, big - 1 - ring_inset, big - 1 - ring_inset), fill=accent_col)

    inner_inset = ring_inset + max(1, round(1.0 * ss))
    inner_d = max(4, big - 2 * inner_inset)
    if slot_name == 'R':
        bg = (46, 33, 12, 255) if urgent else (16, 26, 40, 255)
        bdraw.ellipse((inner_inset, inner_inset, big - 1 - inner_inset, big - 1 - inner_inset), fill=bg)
        badge = badge_big.resize((s, s), Image.Resampling.LANCZOS)
        fg = (255, 218, 112, 255) if urgent else (240, 222, 166, 255)
        hx.draw_mixed_text(
            ImageDraw.Draw(badge), s / 2.0, s / 2.0, 'R', max(8, round(s * 0.62)),
            fg, bold=True, numeric_ascii=True, align='center',
            stroke_width=1, stroke_fill=(4, 7, 12, 240),
        )
        return badge

    s_icon = _load_spell_icon_cached(spell_id, max(8, int(inner_d)), search_key) if isinstance(spell_id, int) else None
    if s_icon is not None:
        mask = Image.new('L', (inner_d, inner_d), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, inner_d - 1, inner_d - 1), fill=255)
        clipped = s_icon.convert('RGBA')
        clipped.putalpha(ImageChops.multiply(clipped.getchannel('A'), mask))
        badge_big.alpha_composite(clipped, (inner_inset, inner_inset))
        return badge_big.resize((s, s), Image.Resampling.LANCZOS)

    bdraw.ellipse((inner_inset, inner_inset, big - 1 - inner_inset, big - 1 - inner_inset), fill=(12, 20, 32, 255))
    badge = badge_big.resize((s, s), Image.Resampling.LANCZOS)
    hx.draw_mixed_text(
        ImageDraw.Draw(badge), s / 2.0, s / 2.0, slot_name or '?', max(8, round(s * 0.58)),
        (240, 224, 176, 255), bold=True, numeric_ascii=True, align='center',
    )
    return badge


def _render_orbital_spell_badge(
    slot_name: str,
    spell_id: int | None,
    size: int,
    *,
    urgent: bool,
) -> Image.Image:
    """Render (with LRU cache) a 2x-supersampled circular spell/R badge."""
    sid = spell_id if isinstance(spell_id, int) and spell_id in STANDARD_SUMMONER_SPELLS else None
    dirs = tuple(str(d) for d in spell_asset_search_dirs())
    return _render_orbital_spell_badge_cached(str(slot_name or ''), sid, max(11, int(size)), bool(urgent), dirs)


def _draw_compact_time_pill(
    canvas: Image.Image,
    rect: tuple[int, int, int, int],
    label: str,
    font_size: int,
    *,
    urgent: bool,
    align: str = 'center',
    text_x: float | None = None,
) -> None:
    """Draw a sleek translucent dark countdown pill with crisp outlined typography."""
    from PIL import ImageDraw
    import ranked_ui_style as hx

    x0, y0, x1, y1 = rect
    h = max(8, y1 - y0 + 1)
    radius = max(3, h // 2)
    draw = ImageDraw.Draw(canvas)
    fill_col = (34, 24, 10, 228) if urgent else (10, 14, 20, 220)
    border_col = (245, 196, 81, 195) if urgent else (152, 174, 192, 92)
    draw.rounded_rectangle((x0, y0, x1, y1), radius=radius, fill=fill_col, outline=border_col, width=1)
    tx = text_x if text_x is not None else ((x0 + x1) / 2.0)
    ty = (y0 + y1) / 2.0
    fg = (255, 214, 102, 255) if urgent else (243, 246, 250, 255)
    hx.draw_mixed_text(
        draw, tx, ty, label, font_size, fg,
        bold=True, numeric_ascii=True, align=align,
        stroke_width=1, stroke_fill=(4, 7, 12, 236),
    )


def _measure_time_label_width(label: str, font_size: int) -> int:
    import ranked_ui_style as hx

    try:
        font = hx.hex_font(font_size, bold=True, numeric=True, text=label)
        # +2px accounts for stroke_width=1 on both horizontal edges without allocating a temporary canvas.
        return max(10, int(math.ceil(font.getlength(label))) + 2)
    except Exception:
        return max(12, round(len(label) * font_size * 0.62))


def render_corner_stopwatch_strip(
    entries: list[dict[str, Any]] | None,
    viewport_width: int,
    viewport_height: int,
    *,
    side: str = 'right',
) -> tuple[Image.Image, tuple[int, int]] | None:
    """Render mirrored frameless orbital enemy champion portraits with 360-deg rings.

    Strict inner/outer symmetry (pure seconds, D+F+R merged onto 1 orb):
      - `side == 'right'` (own Red team, right edge): inner LEFT = Summoner Spells (D/F), outer RIGHT = Ultimate (R).
      - `side == 'left'` (own Blue team, left edge): outer LEFT = Ultimate (R), inner RIGHT = Summoner Spells (D/F).
    """
    if not isinstance(entries, list) or not entries:
        return None
    if viewport_width < 640 or viewport_height < 480:
        return None

    nodes = group_corner_stopwatch_nodes(entries)[:CORNER_MAX_VISIBLE]
    if not nodes:
        return None

    is_left_dock = str(side or 'right').strip().lower() == 'left'
    scale = max(0.7, min(viewport_height / 1080.0, viewport_width / 1920.0, 2.0))

    def px(v: float) -> int:
        return round(v * scale)

    portrait_d = max(26, px(36))
    dark_ring_w = max(2, px(2))
    ring_w = max(2, px(3))
    glow_pad = max(1, px(2))
    orb_outer_r = portrait_d / 2.0 + dark_ring_w + ring_w  # 23px at 1080p
    orb_d = int(round(orb_outer_r * 2.0))                  # 46px at 1080p

    badge_sz = max(11, px(14))
    pill_h = max(12, px(14))
    tag_font_sz = max(9, px(10.6))
    tag_font_sz_3d = max(8, px(9.8))
    node_gap = max(6, px(8))
    pad_y = max(2, px(2))

    has_summ = any(len(n['summoners']) > 0 for n in nodes)
    has_ult = any(n['ultimate'] is not None for n in nodes)
    has_left_wing = has_ult if is_left_dock else has_summ
    has_right_wing = has_summ if is_left_dock else has_ult

    wing_w = max(35, px(43))
    bare_margin = max(2, px(3))
    left_space = wing_w if has_left_wing else bare_margin
    right_space = wing_w if has_right_wing else bare_margin

    # 1080p widths: single wing = 92px (<=96), both wings = 132px (<=136); fits 3-digit '300s' cleanly
    strip_w = left_space + orb_d + right_space
    orb_cx = left_space + orb_outer_r

    # Node height strictly <=48px at 1080p (46px orb, no bottom 6-o'clock pill)
    node_h = orb_d
    strip_h = pad_y * 2 + len(nodes) * node_h + max(0, len(nodes) - 1) * node_gap

    img = Image.new('RGBA', (strip_w, strip_h), (0, 0, 0, 0))

    def _draw_left_tag(sp: dict[str, Any], orb_cy: float, dy: float) -> None:
        urgent = bool(sp['urgent'])
        tag_cy = orb_cy + dy
        slot_name = str(sp['slot'])
        badge = _render_orbital_spell_badge(slot_name, sp.get('spellId') if slot_name != 'R' else None, badge_sz, urgent=urgent)
        icon_cx = orb_cx - px(20.0)
        ix = round(icon_cx - badge_sz / 2.0)
        iy = round(tag_cy - badge_sz / 2.0)

        lbl = str(sp['timeLabel'])
        fsz = tag_font_sz_3d if len(lbl) >= 4 else tag_font_sz
        tw = _measure_time_label_width(lbl, fsz)
        text_right = ix - px(2.5)
        px0 = max(1, round(text_right - tw - px(5.0)))
        px1 = min(strip_w - 2, round(icon_cx))
        py0 = round(tag_cy - pill_h / 2.0)
        py1 = py0 + pill_h - 1
        _draw_compact_time_pill(
            img, (px0, py0, px1, py1), lbl, fsz,
            urgent=urgent, align='right', text_x=text_right,
        )
        img.alpha_composite(badge, (ix, iy))

    def _draw_right_tag(sp: dict[str, Any], orb_cy: float, dy: float) -> None:
        urgent = bool(sp['urgent'])
        tag_cy = orb_cy + dy
        slot_name = str(sp['slot'])
        badge = _render_orbital_spell_badge(slot_name, sp.get('spellId') if slot_name != 'R' else None, badge_sz, urgent=urgent)
        icon_cx = orb_cx + px(20.0)
        ix = round(icon_cx - badge_sz / 2.0)
        iy = round(tag_cy - badge_sz / 2.0)

        lbl = str(sp['timeLabel'])
        fsz = tag_font_sz_3d if len(lbl) >= 4 else tag_font_sz
        tw = _measure_time_label_width(lbl, fsz)
        text_left = ix + badge_sz + px(2.5)
        px0 = max(1, round(icon_cx))
        px1 = min(strip_w - 2, round(text_left + tw + px(5.0)))
        py0 = round(tag_cy - pill_h / 2.0)
        py1 = py0 + pill_h - 1
        _draw_compact_time_pill(
            img, (px0, py0, px1, py1), lbl, fsz,
            urgent=urgent, align='left', text_x=text_left,
        )
        img.alpha_composite(badge, (ix, iy))

    for idx, node in enumerate(nodes):
        cur_y = pad_y + idx * (node_h + node_gap)
        orb_cy = cur_y + orb_outer_r

        orb = _render_orbital_orb(
            node['championId'],
            node['primaryProgress'],
            urgent=node['urgent'],
            portrait_d=portrait_d,
            dark_ring_w=dark_ring_w,
            ring_w=ring_w,
            glow_pad=glow_pad,
        )
        ox = round(orb_cx - orb.width / 2.0)
        oy = round(orb_cy - orb.height / 2.0)
        img.alpha_composite(orb, (ox, oy))

        summoners = node['summoners']
        if len(summoners) == 1:
            summ_offsets = (0.0,)                # 9 o'clock (right dock) / 3 o'clock (left dock)
        elif len(summoners) >= 2:
            summ_offsets = (-px(9.5), px(9.5))   # 10 & 8 o'clock (right dock) / 2 & 4 o'clock (left dock)
        else:
            summ_offsets = ()

        ult = node['ultimate']
        if is_left_dock:
            # Own Blue (left edge): outer LEFT = R, inner RIGHT = Summoner Spells (D/F)
            if isinstance(ult, dict):
                _draw_left_tag(ult, orb_cy, 0.0)
            for sp, dy in zip(summoners[:2], summ_offsets):
                _draw_right_tag(sp, orb_cy, dy)
        else:
            # Own Red (right edge): inner LEFT = Summoner Spells (D/F), outer RIGHT = R
            for sp, dy in zip(summoners[:2], summ_offsets):
                _draw_left_tag(sp, orb_cy, dy)
            if isinstance(ult, dict):
                _draw_right_tag(ult, orb_cy, 0.0)

    anchor = compute_corner_stopwatch_anchor(viewport_width, viewport_height, (strip_w, strip_h), side=side)
    return img, anchor


__all__ = [
    'ADJUST_STEP_S',
    'CORNER_ANCHOR_Y_RATIO',
    'CORNER_EDGE_INSET_PX',
    'CORNER_MAX_SPELLS_PER_NODE',
    'CORNER_MAX_VISIBLE',
    'CORNER_RIGHT_INSET_PX',
    'CORNER_URGENT_REMAINING_S',
    'DEFAULT_CLICK_DELAY_S',
    'DOUBLE_CLICK_THROTTLE_S',
    'RankedSpellStopwatch',
    'SHORT_OR_RESET_ULT_CHAMPION_IDS',
    'SHORT_ULT_THRESHOLD_S',
    'SLOTS',
    'STANDARD_SUMMONER_SPELLS',
    'UNLEASHED_TELEPORT_TIME_S',
    'URGENT_REMAINING_S',
    'build_enemy_stopwatch_rows',
    'clear_spell_icon_cache',
    'collect_corner_stopwatch_entries',
    'compute_corner_stopwatch_anchor',
    'compute_player_item_haste',
    'effective_cooldown',
    'format_corner_remaining',
    'group_corner_stopwatch_nodes',
    'load_spell_icon',
    'parse_summoner_spell_id',
    'render_corner_stopwatch_strip',
    'resolve_corner_stopwatch_side',
    'resolve_enemy_side',
    'should_show_corner_stopwatch',
    'spell_asset_search_dirs',
    'summoner_base_cooldown',
    'summoner_effective_cooldown',
    'ultimate_slot_spec',
]
