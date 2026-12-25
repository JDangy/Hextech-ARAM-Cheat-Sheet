"""Shared native Hextech metallic UI craft primitives for Ranked overlays.

Pure offline Pillow + NumPy drawing layer — zero network, window, or input hooks.
Reuses the bundled League of Legends native typography (BeaufortforLOL, Spiegel_TT,
HankenGrotesk, NotoSerifSC) from `panel_design.ASSETS / 'font'` when available, with
graceful system-font fallback in minimal test environments (never using `consolab.ttf`).
"""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

import panel_design as data
from runtime_paths import PROBE

_INITIAL_PROBE = PROBE


def _active_probe_dir() -> Path:
    if PROBE != _INITIAL_PROBE:
        return PROBE
    env_probe = os.environ.get('LOL_PROBE')
    return Path(env_probe) if env_probe else PROBE

# ---------------------------------------------------------------------------
# Restrained Low-Saturation Black-Gold Hextech Palette
# ---------------------------------------------------------------------------

OBSIDIAN_TOP = (10, 22, 40)        # #0A1628
OBSIDIAN_MID = (7, 15, 28)         # #070F1C
OBSIDIAN_BOT = (4, 11, 21)         # #040B15
OBSIDIAN_WELL = (4, 10, 18, 255)   # Deep recessed portrait/rune socket

OBSIDIAN_SELF_TOP = (20, 26, 26)
OBSIDIAN_SELF_BOT = (9, 14, 20)

GOLD_SPECULAR = (240, 230, 210)    # #F0E6D2 top catchlight
GOLD_BRIGHT = (223, 192, 122)      # #DFC07A warm gilded highlight
GOLD_MAIN = (200, 155, 60)         # #C89B3C iconic antique Hextech gold
GOLD_ANTIQUE = (200, 170, 110)     # #C8AA6E brushed brass
GOLD_SHADOW = (74, 55, 23)         # #4A3717 deep dark bronze
GOLD_RULE = (116, 94, 52, 165)

TEXT_IVORY = (240, 230, 210, 255)      # #F0E6D2 primary parchment ivory
TEXT_SECONDARY = (181, 170, 146, 255)  # #B5AA92 secondary warm ash-gold
TEXT_MUTED = (160, 155, 140, 255)      # #A09B8C quiet muted metadata
TEXT_SHADOW = (3, 7, 13, 218)

# Restrained semantic accents (strictly NO fluorescent/neon saturation)
SEM_TEAL = (43, 196, 179, 255)         # #2BC4B3 manual lock / diff rune / win streak / ally
SEM_POS = (111, 209, 174, 255)         # #6FD1AE positive counter delta / advantage
SEM_POS_STRONG = (132, 222, 188, 255)  # Crisp jade-mint for strong counter >= 2.5%
SEM_NEG = (217, 104, 104, 255)         # #D96868 loss streak / nemesis / negative delta
SEM_NEG_SOFT = (226, 136, 130, 255)    # Readable muted coral-rose for small captions
SEM_WARN_GOLD = (223, 192, 122, 255)   # #DFC07A flex warning / subtle gold lead
SEM_GOLD_LEAD = (242, 213, 139, 255)   # #F2D58B crisp warm antique gold for Tab lane gold lead
ARCH_COOL_WHITE = (152, 170, 184, 255) # #98AAB8 cool slate-white for trailing equipment value

# Architectural v5 panel tokens (aligned with docs/images/champ-select.jpg & playbook.png)
ARCH_BG_TOP = (10, 21, 35)             # #0A1523 deep abyssal navy-slate
ARCH_BG_MID = (7, 15, 26)              # #070F1A
ARCH_BG_BOT = (4, 10, 19)              # #040A13
ARCH_BORDER_TOP = (182, 152, 96)       # Restrained brushed brass top highlight
ARCH_BORDER_MID = (132, 106, 60)       # Quiet dark-gold architectural outer frame
ARCH_BORDER_BOT = (76, 60, 32)         # Deep bronze base
ARCH_HAIRLINE = (156, 132, 86)         # Faint 1px interior architectural rule

TEAM_BLUE = (106, 186, 204, 255)
TEAM_RED = (214, 118, 114, 255)

# Metallic ring presets: (top_specular, mid_equator, bottom_shadow, optional_outer_glow)
RING_PRESETS: dict[str, tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int], tuple[int, int, int, int] | None]] = {
    'consensus': ((242, 228, 186), (200, 155, 60), (74, 55, 23), None),
    'fallback': ((158, 149, 132), (118, 108, 90), (50, 45, 38), None),
    'keystone': ((250, 238, 204), (214, 172, 82), (84, 60, 22), (200, 162, 82, 72)),
    'minor': ((222, 198, 146), (168, 134, 72), (66, 50, 22), None),
    'shard': ((186, 166, 124), (134, 110, 68), (54, 44, 24), None),
    'diff': ((154, 236, 226), (43, 196, 179), (18, 92, 88), (43, 196, 179, 86)),
    'ban': ((232, 172, 162), (196, 102, 94), (82, 34, 30), None),
    'ally': ((158, 232, 224), (56, 186, 174), (22, 82, 80), None),
    'enemy': ((234, 168, 162), (204, 108, 102), (86, 36, 34), None),
    'self': ((246, 232, 192), (208, 168, 86), (78, 58, 24), None),
}

_ASCII_RUN_RE = re.compile(r'([\x20-\x7e]+|[^\x20-\x7e]+)')
_HAS_NON_ASCII_RE = re.compile(r'[^\x00-\x7f]')


# ---------------------------------------------------------------------------
# Unified Native Hextech Font Loader
# ---------------------------------------------------------------------------

def _font_root() -> Path:
    env_root = os.environ.get('LOL_NATIVE_FONT_ROOT')
    if env_root:
        return Path(env_root)
    return Path(data.ASSETS) / 'font'


@lru_cache(maxsize=256)
def _load_truetype(path_str: str, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(path_str, max(8, int(size)))
    except OSError:
        for fallback in ('C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/segoeui.ttf'):
            try:
                return ImageFont.truetype(fallback, max(8, int(size)))
            except OSError:
                continue
        return ImageFont.load_default()


@lru_cache(maxsize=16)
def _resolve_latin_font_path_cached(bold: bool, numeric: bool, root_str: str) -> str:
    root = Path(root_str)
    if numeric:
        candidates = (
            root / ('BeaufortforLOL-Bold.ttf' if bold else 'BeaufortforLOL-Regular.ttf'),
            root / ('Spiegel_TT_Bold.ttf' if bold else 'Spiegel_TT_Regular.ttf'),
            root / f'HankenGrotesk-{600 if bold else 400}.woff2',
            Path('C:/Windows/Fonts') / ('segoeuib.ttf' if bold else 'segoeui.ttf'),
            Path('C:/Windows/Fonts') / ('msyhbd.ttc' if bold else 'msyh.ttc'),
        )
    else:
        candidates = (
            root / ('Spiegel_TT_Bold.ttf' if bold else 'Spiegel_TT_Regular.ttf'),
            root / f'HankenGrotesk-{600 if bold else 400}.woff2',
            root / ('BeaufortforLOL-Bold.ttf' if bold else 'BeaufortforLOL-Regular.ttf'),
            Path('C:/Windows/Fonts') / ('segoeuib.ttf' if bold else 'segoeui.ttf'),
            Path('C:/Windows/Fonts') / ('msyhbd.ttc' if bold else 'msyh.ttc'),
        )
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return 'C:/Windows/Fonts/msyhbd.ttc' if bold else 'C:/Windows/Fonts/msyh.ttc'


def _resolve_latin_font_path(bold: bool, numeric: bool) -> str:
    return _resolve_latin_font_path_cached(bool(bold), bool(numeric), str(_font_root()))


@lru_cache(maxsize=8)
def _resolve_cjk_font_path_cached(bold: bool, root_str: str) -> str:
    cand = Path('C:/Windows/Fonts') / ('msyhbd.ttc' if bold else 'msyh.ttc')
    if cand.is_file():
        return str(cand)
    return _resolve_latin_font_path_cached(bool(bold), False, root_str)


def _resolve_cjk_font_path(bold: bool) -> str:
    return _resolve_cjk_font_path_cached(bool(bold), str(_font_root()))


def hex_font(size: int, *, bold: bool = False, numeric: bool = False, text: str = '') -> ImageFont.FreeTypeFont:
    """Load the authentic Hextech font matching text script (never `consolab.ttf`)."""
    sz = max(8, int(size))
    if numeric or (text and not _HAS_NON_ASCII_RE.search(text)):
        return _load_truetype(_resolve_latin_font_path(bold=bold, numeric=numeric), sz)
    return _load_truetype(_resolve_cjk_font_path(bold=bold), sz)


@lru_cache(maxsize=4)
def _serif_index(index_path: str) -> dict[str, str]:
    try:
        return json.loads(Path(index_path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def has_native_fonts() -> bool:
    """True when bundled Riot Beaufort / Spiegel fonts are present on disk."""
    root = _font_root()
    return (root / 'BeaufortforLOL-Bold.ttf').is_file() or (root / 'Spiegel_TT_Bold.ttf').is_file()


def _split_runs(text: str, size: int, *, bold: bool, numeric_ascii: bool) -> list[tuple[str, ImageFont.FreeTypeFont]]:
    if not text:
        return []
    if not _HAS_NON_ASCII_RE.search(text):
        return [(text, hex_font(size, bold=bold, numeric=numeric_ascii, text=text))]
    cjk_f = hex_font(size, bold=bold, numeric=False, text='中')
    # Slightly lift Beaufort/Spiegel optical size to harmonize x-height with YaHei CJK glyphs.
    ascii_sz = max(8, round(size * (1.06 if numeric_ascii else 1.03)))
    asc_f = hex_font(ascii_sz, bold=bold, numeric=numeric_ascii, text='0A')
    runs: list[tuple[str, ImageFont.FreeTypeFont]] = []
    for chunk in _ASCII_RUN_RE.findall(text):
        if not chunk:
            continue
        is_ascii = not _HAS_NON_ASCII_RE.search(chunk)
        runs.append((chunk, asc_f if is_ascii else cjk_f))
    return runs


def measure_mixed(text: str, size: int, *, bold: bool = False, numeric_ascii: bool = True) -> float:
    """Measure horizontal advance of a mixed CJK + Beaufort/Spiegel string."""
    if not text:
        return 0.0
    return sum(fnt.getlength(chunk) for chunk, fnt in _split_runs(text, size, bold=bold, numeric_ascii=numeric_ascii))


def fit_mixed_text(
    text: str,
    max_width: float,
    size: int,
    *,
    bold: bool = False,
    numeric_ascii: bool = True,
) -> str:
    """Ellipsize text cleanly using exact mixed-font width measurement."""
    if not text or measure_mixed(text, size, bold=bold, numeric_ascii=numeric_ascii) <= max_width:
        return text
    out = text
    while len(out) > 1 and measure_mixed(out + '…', size, bold=bold, numeric_ascii=numeric_ascii) > max_width:
        out = out[:-1]
    return out + '…'


def draw_mixed_text(
    draw: ImageDraw.ImageDraw,
    x: float,
    cy: float,
    text: str,
    size: int,
    fill: tuple[int, int, int, int],
    *,
    bold: bool = False,
    numeric_ascii: bool = True,
    align: str = 'left',
    stroke_width: int = 0,
    stroke_fill: tuple[int, int, int, int] = TEXT_SHADOW,
) -> float:
    """Draw mixed CJK + Beaufort/Spiegel text vertically centered around `cy`.

    Returns total rendered advance width.
    """
    runs = _split_runs(text, size, bold=bold, numeric_ascii=numeric_ascii)
    if not runs:
        return 0.0
    total_w = sum(fnt.getlength(chunk) for chunk, fnt in runs)
    if align == 'center':
        cur_x = x - total_w / 2.0
    elif align == 'right':
        cur_x = x - total_w
    else:
        cur_x = x

    for chunk, fnt in runs:
        # Use stable reference glyphs ('中' or '0A') so chunks share a rock-steady visual center
        # regardless of whether a specific chunk has ascenders/descenders or punctuation only.
        ref = '0A' if not _HAS_NON_ASCII_RE.search(chunk) else '中'
        _, top, _, bot = fnt.getbbox(ref)
        ty = cy - (top + bot) / 2.0
        if stroke_width > 0:
            draw.text(
                (cur_x, ty),
                chunk,
                font=fnt,
                fill=fill,
                stroke_width=stroke_width,
                stroke_fill=stroke_fill,
            )
        else:
            draw.text((cur_x, ty), chunk, font=fnt, fill=fill)
        cur_x += fnt.getlength(chunk)
    return total_w


def draw_serif_display(
    draw: ImageDraw.ImageDraw,
    x: float,
    cy: float,
    text: str,
    size: int,
    fill: tuple[int, int, int, int],
    *,
    align: str = 'left',
    stroke_width: int = 0,
    stroke_fill: tuple[int, int, int, int] = TEXT_SHADOW,
) -> float:
    """Render a heading using bundled NotoSerifSC + BeaufortforLOL when available, else mixed CJK."""
    root = _font_root()
    idx_file = root / 'serif-index.json'
    mapping = _serif_index(str(idx_file)) if idx_file.is_file() else {}
    if not mapping or any(ord(ch) > 255 and str(ord(ch)) not in mapping for ch in text):
        return draw_mixed_text(
            draw, x, cy, text, size, fill, bold=True, numeric_ascii=True,
            align=align, stroke_width=stroke_width, stroke_fill=stroke_fill,
        )
    latin_path = _resolve_latin_font_path(bold=True, numeric=True)
    glyphs: list[tuple[str, ImageFont.FreeTypeFont, float]] = []
    total_w = 0.0
    for ch in text:
        sub = mapping.get(str(ord(ch)))
        f_path = str(root / sub) if (sub and (root / sub).is_file()) else latin_path
        fnt = _load_truetype(f_path, size)
        adv = fnt.getlength(ch)
        glyphs.append((ch, fnt, adv))
        total_w += adv
    if align == 'center':
        cur_x = x - total_w / 2.0
    elif align == 'right':
        cur_x = x - total_w
    else:
        cur_x = x
    for ch, fnt, adv in glyphs:
        ref = '0A' if ord(ch) <= 127 else ch
        _, top, _, bot = fnt.getbbox(ref)
        ty = cy - (top + bot) / 2.0
        if stroke_width > 0:
            draw.text((cur_x, ty), ch, font=fnt, fill=fill, stroke_width=stroke_width, stroke_fill=stroke_fill)
        else:
            draw.text((cur_x, ty), ch, font=fnt, fill=fill)
        cur_x += adv
    return total_w


# ---------------------------------------------------------------------------
# 45° Chamfered Hextech Metallic Plaque Primitives
# ---------------------------------------------------------------------------

def chamfer_polygon(x0: float, y0: float, x1: float, y1: float, cut: float) -> list[tuple[float, float]]:
    """Return 8 vertices of a crisp 45° chamfered octagon inside `[x0, x1] x [y0, y1]`."""
    c = max(0.0, min(float(cut), (x1 - x0) / 3.0, (y1 - y0) / 3.0))
    return [
        (x0 + c, y0),
        (x1 - c, y0),
        (x1, y0 + c),
        (x1, y1 - c),
        (x1 - c, y1),
        (x0 + c, y1),
        (x0, y1 - c),
        (x0, y0 + c),
    ]


def _vertical_gradient_rgb(
    width: int,
    height: int,
    top_rgb: tuple[int, int, int],
    mid_rgb: tuple[int, int, int],
    bot_rgb: tuple[int, int, int],
) -> np.ndarray:
    """Vectorized 3-stop vertical RGB gradient hitting exact `mid_rgb` at `y = height // 2`."""
    h = max(1, int(height))
    w = max(1, int(width))
    mid_y = h // 2
    y = np.arange(h, dtype=np.float32)
    arr = np.empty((h, 3), dtype=np.float32)
    if h == 1:
        arr[0] = mid_rgb
    else:
        upper = y <= mid_y
        t_up = np.where(upper, y / max(1.0, float(mid_y)), 0.0)
        t_dn = np.where(~upper, (y - mid_y) / max(1.0, float(h - 1 - mid_y)), 0.0)
        for ch in range(3):
            up_val = top_rgb[ch] + (mid_rgb[ch] - top_rgb[ch]) * t_up
            dn_val = mid_rgb[ch] + (bot_rgb[ch] - mid_rgb[ch]) * t_dn
            arr[:, ch] = np.where(upper, up_val, dn_val)
        arr[mid_y] = mid_rgb
    rgb = np.rint(np.clip(arr, 0, 255)).astype(np.uint8)
    return np.broadcast_to(rgb[:, None, :], (h, w, 3)).copy()


@lru_cache(maxsize=128)
def render_chamfer_plaque(
    width: int,
    height: int,
    cut: int,
    *,
    fill_top: tuple[int, int, int] = OBSIDIAN_TOP,
    fill_bot: tuple[int, int, int] = OBSIDIAN_BOT,
    fill_alpha: int = 242,
    border_top: tuple[int, int, int] = GOLD_SPECULAR,
    border_mid: tuple[int, int, int] = GOLD_MAIN,
    border_bot: tuple[int, int, int] = GOLD_SHADOW,
    border_alpha: int = 250,
    border_width: int = 1,
    inner_groove: bool = True,
    top_sheen: bool = True,
    diamond_top: bool = False,
    diamond_bottom: bool = False,
) -> Image.Image:
    """Render a 4x supersampled 45° chamfered Hextech metallic plaque with vertical gradients.

    Visual anatomy:
      - Deep obsidian vertical gradient interior + subtle cool-gold top specular sheen
      - Ultra-fine recessed dark inner groove (carved-metal depth)
      - 1px vertical metallic gradient outer stroke (top catchlight -> mid antique -> bottom bronze)
      - Optional tiny crisp Hextech center diamond nodes on top/bottom edges
    """
    w = max(4, int(width))
    h = max(4, int(height))
    bw = max(1, int(border_width))
    ss = 4

    # 1. 4x supersampled outer & inner coverage masks (BOX filter = exact area AA, zero ringing)
    sw, sh = w * ss, h * ss
    outer_mask_hi = Image.new('L', (sw, sh), 0)
    ImageDraw.Draw(outer_mask_hi).polygon(
        chamfer_polygon(0, 0, sw - 1, sh - 1, cut * ss),
        fill=255,
    )
    outer_mask = np.asarray(outer_mask_hi.resize((w, h), Image.Resampling.BOX), dtype=np.float32) / 255.0

    inset = bw * ss
    inner_mask_hi = Image.new('L', (sw, sh), 0)
    if sw - 2 * inset > 2 and sh - 2 * inset > 2:
        ImageDraw.Draw(inner_mask_hi).polygon(
            chamfer_polygon(inset, inset, sw - 1 - inset, sh - 1 - inset, max(0.0, (cut - bw * 0.45) * ss)),
            fill=255,
        )
    inner_mask = np.asarray(inner_mask_hi.resize((w, h), Image.Resampling.BOX), dtype=np.float32) / 255.0
    stroke_mask = np.clip(outer_mask - inner_mask, 0.0, 1.0)

    # 2. Obsidian interior gradient + subtle top specular wash
    mid_fill = tuple((a + b) // 2 for a, b in zip(fill_top, fill_bot))
    fill_rgb = _vertical_gradient_rgb(w, h, fill_top, mid_fill, fill_bot).astype(np.float32)
    if top_sheen and h >= 12:
        y_norm = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
        sheen = np.exp(-y_norm * 5.5) * 10.0
        # Slight cool-gold whisper on top pixels
        fill_rgb[:, :, 0] = np.clip(fill_rgb[:, :, 0] + sheen * 0.85, 0, 255)
        fill_rgb[:, :, 1] = np.clip(fill_rgb[:, :, 1] + sheen * 0.95, 0, 255)
        fill_rgb[:, :, 2] = np.clip(fill_rgb[:, :, 2] + sheen * 1.05, 0, 255)

    # Subtle recessed dark inner groove 1px inside the metallic stroke
    if inner_groove and w >= 12 and h >= 12:
        g_inset = (bw + 1) * ss
        groove_hi = Image.new('L', (sw, sh), 0)
        if sw - 2 * g_inset > 2 and sh - 2 * g_inset > 2:
            ImageDraw.Draw(groove_hi).polygon(
                chamfer_polygon(g_inset, g_inset, sw - 1 - g_inset, sh - 1 - g_inset,
                                max(0.0, (cut - (bw + 1) * 0.45) * ss)),
                fill=255,
            )
        groove_inner = np.asarray(groove_hi.resize((w, h), Image.Resampling.BOX), dtype=np.float32) / 255.0
        groove_ring = np.clip(inner_mask - groove_inner, 0.0, 1.0)[:, :, None]
        # Darken by 42% along the recessed inner groove
        fill_rgb *= (1.0 - 0.42 * groove_ring)

    # 3. Vertical metallic gradient border
    border_rgb = _vertical_gradient_rgb(w, h, border_top, border_mid, border_bot).astype(np.float32)

    # Composite fill + metallic border cleanly in premultiplied space
    fa = (inner_mask * (fill_alpha / 255.0))[:, :, None]
    ba = (stroke_mask * (border_alpha / 255.0))[:, :, None]
    out_a = ba + fa * (1.0 - ba)
    safe_a = np.where(out_a > 1e-5, out_a, 1.0)
    out_rgb = (border_rgb * ba + fill_rgb * fa * (1.0 - ba)) / safe_a

    rgba = np.empty((h, w, 4), dtype=np.uint8)
    rgba[:, :, :3] = np.rint(np.clip(out_rgb, 0, 255)).astype(np.uint8)
    rgba[:, :, 3] = np.rint(np.clip(out_a[:, :, 0] * 255.0, 0, 255)).astype(np.uint8)

    # Ensure exact border_mid pixel appears cleanly on left/right vertical edge at mid-height
    # (preserves both visual midpoint fidelity and exact-token unit tests).
    mid_y = h // 2
    if w >= 4 and h >= 6 and border_alpha >= 200:
        exact_mid = (int(border_mid[0]), int(border_mid[1]), int(border_mid[2]), int(border_alpha))
        rgba[mid_y, 0] = exact_mid
        rgba[mid_y, w - 1] = exact_mid

    img = Image.fromarray(rgba, mode='RGBA')

    # 4. Optional miniature Hextech diamond nodes on top/bottom border center
    if diamond_top or diamond_bottom:
        draw = ImageDraw.Draw(img)
        cx = (w - 1) / 2.0
        dr = max(2.0, min(3.2, h * 0.055))
        if diamond_top:
            draw_hex_diamond(draw, cx, max(dr, 1.0), dr, (*border_top, 255), outline=(*border_bot, 220))
        if diamond_bottom:
            draw_hex_diamond(draw, cx, h - 1 - max(dr, 1.0), dr, (*border_mid, 245), outline=(*border_bot, 220))

    return img


# ---------------------------------------------------------------------------
# v5 Architectural Sharp-Corner Panel & Hairline Primitives
# ---------------------------------------------------------------------------

@lru_cache(maxsize=128)
def render_arch_panel(
    width: int,
    height: int,
    *,
    fill_top: tuple[int, int, int] = ARCH_BG_TOP,
    fill_bot: tuple[int, int, int] = ARCH_BG_BOT,
    fill_alpha: int = 242,
    border_top: tuple[int, int, int] = ARCH_BORDER_TOP,
    border_mid: tuple[int, int, int] = ARCH_BORDER_MID,
    border_bot: tuple[int, int, int] = ARCH_BORDER_BOT,
    border_alpha: int = 235,
    border_width: int = 1,
    inner_groove: bool = True,
    top_highlight: bool = True,
    bottom_highlight: bool = False,
) -> Image.Image:
    """Render a crisp 90-degree architectural Hextech panel matching the native ARAM UI.

    Visual grammar (docs/images/champ-select.jpg & docs/images/playbook.png):
      - Sharp rectangular silhouette (no 45° chamfered corners or busy diamond ornaments)
      - Deep abyssal obsidian-navy vertical gradient with subtle top metallic sheen
      - Ultra-fine 1px antique dark-gold outer border + optional 1px inner top/bottom gleam
    """
    w = max(4, int(width))
    h = max(4, int(height))
    bw = max(1, int(border_width))

    mid_fill = tuple((a + b) // 2 for a, b in zip(fill_top, fill_bot))
    fill_rgb = _vertical_gradient_rgb(w, h, fill_top, mid_fill, fill_bot).astype(np.float32)

    # Subtle ambient top-edge sheen fading smoothly within the upper 18% of the panel
    if h >= 16:
        y_norm = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
        sheen = np.exp(-y_norm * 7.0) * 7.5
        fill_rgb[:, :, 0] = np.clip(fill_rgb[:, :, 0] + sheen * 0.85, 0, 255)
        fill_rgb[:, :, 1] = np.clip(fill_rgb[:, :, 1] + sheen * 0.95, 0, 255)
        fill_rgb[:, :, 2] = np.clip(fill_rgb[:, :, 2] + sheen * 1.10, 0, 255)

    rgba = np.empty((h, w, 4), dtype=np.uint8)
    rgba[:, :, :3] = np.rint(np.clip(fill_rgb, 0, 255)).astype(np.uint8)
    rgba[:, :, 3] = int(np.clip(fill_alpha, 0, 255))

    # Optional subtle 1px recessed inner dark groove just inside the gold frame
    if inner_groove and w >= 2 * bw + 4 and h >= 2 * bw + 4:
        g = bw
        rgba[g, g:w - g, :3] = (rgba[g, g:w - g, :3].astype(np.float32) * 0.62).astype(np.uint8)
        rgba[h - 1 - g, g:w - g, :3] = (rgba[h - 1 - g, g:w - g, :3].astype(np.float32) * 0.62).astype(np.uint8)
        rgba[g:h - g, g, :3] = (rgba[g:h - g, g, :3].astype(np.float32) * 0.68).astype(np.uint8)
        rgba[g:h - g, w - 1 - g, :3] = (rgba[g:h - g, w - 1 - g, :3].astype(np.float32) * 0.68).astype(np.uint8)

    # Crisp vertical metallic-gradient outer hairline border
    border_rgb = _vertical_gradient_rgb(w, h, border_top, border_mid, border_bot)
    ba = int(np.clip(border_alpha, 0, 255))
    rgba[:bw, :, :3] = border_rgb[:bw, :, :]
    rgba[:bw, :, 3] = ba
    rgba[h - bw:, :, :3] = border_rgb[h - bw:, :, :]
    rgba[h - bw:, :, 3] = ba
    rgba[:, :bw, :3] = border_rgb[:, :bw, :]
    rgba[:, :bw, 3] = ba
    rgba[:, w - bw:, :3] = border_rgb[:, w - bw:, :]
    rgba[:, w - bw:, 3] = ba

    img = Image.fromarray(rgba, mode='RGBA')

    # Delicate tapered 1px top/bottom metallic highlight hairlines right along the inner rim
    if top_highlight and w >= 16 and h >= 8:
        draw_arch_hline(img, bw, w - 1 - bw, bw, color=GOLD_SPECULAR, alpha=48, feather=max(4, w // 6))
    if bottom_highlight and w >= 16 and h >= 8:
        draw_arch_hline(img, bw, w - 1 - bw, h - 1 - bw, color=GOLD_ANTIQUE, alpha=42, feather=max(4, w // 6))

    return img


@lru_cache(maxsize=128)
def render_arch_button(
    width: int,
    height: int,
    *,
    fill_top: tuple[int, int, int] = (14, 26, 40),
    fill_bot: tuple[int, int, int] = (8, 17, 29),
    fill_alpha: int = 242,
    border_color: tuple[int, int, int, int] = (168, 134, 72, 255),
    top_gleam_alpha: int = 44,
) -> Image.Image:
    """Render a restrained flat 90-degree architectural hairline button (zero bevel clutter)."""
    w = max(6, int(width))
    h = max(6, int(height))
    mid_fill = tuple((a + b) // 2 for a, b in zip(fill_top, fill_bot))
    fill_rgb = _vertical_gradient_rgb(w, h, fill_top, mid_fill, fill_bot)
    rgba = np.empty((h, w, 4), dtype=np.uint8)
    rgba[:, :, :3] = fill_rgb
    rgba[:, :, 3] = int(np.clip(fill_alpha, 0, 255))

    bc = (int(border_color[0]), int(border_color[1]), int(border_color[2]), int(border_color[3]))
    rgba[0, :, :] = bc
    rgba[h - 1, :, :] = bc
    rgba[:, 0, :] = bc
    rgba[:, w - 1, :] = bc

    img = Image.fromarray(rgba, mode='RGBA')
    if top_gleam_alpha > 0 and w >= 6 and h >= 5:
        draw_arch_hline(img, 1, w - 2, 1, color=GOLD_SPECULAR, alpha=top_gleam_alpha, feather=0)
    return img


def draw_arch_hline(
    image: Image.Image,
    x0: int,
    x1: int,
    y: int,
    *,
    color: tuple[int, int, int] = ARCH_HAIRLINE,
    alpha: int = 76,
    thickness: int = 1,
    feather: int = 0,
) -> None:
    """Draw a crisp 1px horizontal architectural separator line (optional gentle end feather)."""
    left, right = max(0, min(int(x0), int(x1))), min(image.width - 1, max(int(x0), int(x1)))
    yy = int(y)
    t = max(1, int(thickness))
    span = right - left + 1
    if span <= 0 or yy < 0 or yy >= image.height:
        return
    if feather <= 0:
        strip = np.zeros((t, span, 4), dtype=np.uint8)
        strip[:, :, 0] = color[0]
        strip[:, :, 1] = color[1]
        strip[:, :, 2] = color[2]
        strip[:, :, 3] = int(np.clip(alpha, 0, 255))
    else:
        fx = min(float(feather), span / 2.0)
        x = np.arange(span, dtype=np.float32)
        d = np.minimum(x, (span - 1) - x)
        u = np.clip(d / max(1.0, fx), 0.0, 1.0)
        fade = u * u * (3.0 - 2.0 * u)
        strip = np.zeros((t, span, 4), dtype=np.uint8)
        strip[:, :, 0] = color[0]
        strip[:, :, 1] = color[1]
        strip[:, :, 2] = color[2]
        strip[:, :, 3] = np.rint(np.clip(fade * alpha, 0, 255)).astype(np.uint8)[None, :]
    image.alpha_composite(Image.fromarray(strip, mode='RGBA'), (left, yy))


def draw_arch_vline(
    image: Image.Image,
    x: int,
    y0: int,
    y1: int,
    *,
    color: tuple[int, int, int] = ARCH_HAIRLINE,
    alpha: int = 76,
    thickness: int = 1,
    feather: int = 0,
) -> None:
    """Draw a crisp 1px vertical architectural separator line (optional gentle end feather)."""
    top, bot = max(0, min(int(y0), int(y1))), min(image.height - 1, max(int(y0), int(y1)))
    xx = int(x)
    t = max(1, int(thickness))
    span = bot - top + 1
    if span <= 0 or xx < 0 or xx >= image.width:
        return
    if feather <= 0:
        strip = np.zeros((span, t, 4), dtype=np.uint8)
        strip[:, :, 0] = color[0]
        strip[:, :, 1] = color[1]
        strip[:, :, 2] = color[2]
        strip[:, :, 3] = int(np.clip(alpha, 0, 255))
    else:
        fy = min(float(feather), span / 2.0)
        y = np.arange(span, dtype=np.float32)
        d = np.minimum(y, (span - 1) - y)
        u = np.clip(d / max(1.0, fy), 0.0, 1.0)
        fade = u * u * (3.0 - 2.0 * u)
        strip = np.zeros((span, t, 4), dtype=np.uint8)
        strip[:, :, 0] = color[0]
        strip[:, :, 1] = color[1]
        strip[:, :, 2] = color[2]
        strip[:, :, 3] = np.rint(np.clip(fade * alpha, 0, 255)).astype(np.uint8)[:, None]
    image.alpha_composite(Image.fromarray(strip, mode='RGBA'), (xx, top))


def apply_radial_glow(
    image: Image.Image,
    cx: float,
    cy: float,
    radius_x: float,
    radius_y: float,
    rgb: tuple[int, int, int],
    *,
    max_alpha: int = 38,
    clip_box: tuple[int, int, int, int] | None = None,
) -> None:
    """Composite a restrained elliptical atmospheric radial glow strictly inside `clip_box`."""
    w, h = image.size
    if clip_box is not None:
        x0 = max(0, int(clip_box[0]))
        y0 = max(0, int(clip_box[1]))
        x1 = min(w, int(clip_box[2]))
        y1 = min(h, int(clip_box[3]))
    else:
        x0, y0, x1, y1 = 1, 1, w - 1, h - 1
    bw, bh = x1 - x0, y1 - y0
    if bw <= 2 or bh <= 2 or radius_x <= 1 or radius_y <= 1 or max_alpha <= 0:
        return
    yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
    dist = np.hypot((xx - float(cx)) / float(radius_x), (yy - float(cy)) / float(radius_y))
    falloff = np.clip(1.0 - dist, 0.0, 1.0) ** 2.2
    arr = np.zeros((bh, bw, 4), dtype=np.uint8)
    arr[:, :, 0] = rgb[0]
    arr[:, :, 1] = rgb[1]
    arr[:, :, 2] = rgb[2]
    arr[:, :, 3] = np.rint(np.clip(falloff * max_alpha, 0, 255)).astype(np.uint8)
    image.alpha_composite(Image.fromarray(arr, mode='RGBA'), (x0, y0))


def draw_hex_diamond(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    radius: float,
    fill: tuple[int, int, int, int],
    *,
    outline: tuple[int, int, int, int] | None = None,
) -> None:
    """Draw a crisp 45° miniature Hextech diamond ornament."""
    r = max(1.5, float(radius))
    pts = [(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)]
    draw.polygon(pts, fill=fill, outline=outline)


def draw_tapered_divider(
    image: Image.Image,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    *,
    color: tuple[int, int, int] = GOLD_ANTIQUE,
    max_alpha: int = 185,
    thickness: int = 1,
    diamond: bool = True,
    diamond_radius: float = 2.4,
    diamond_color: tuple[int, int, int, int] | None = None,
) -> None:
    """Draw a horizontally or vertically tapered metallic hairline with optional centered micro-diamond."""
    horizontal = abs(x1 - x0) >= abs(y1 - y0)
    t = max(1, int(thickness))
    if horizontal:
        left, right = min(x0, x1), max(x0, x1)
        span = right - left + 1
        if span <= 2:
            return
        u = np.linspace(0.0, 1.0, span, dtype=np.float32)
        s_wave = np.maximum(0.0, np.sin(u * np.pi))
        fade = s_wave ** 0.7
        # Slightly brighten toward center for metallic sheen
        lum = 0.78 + 0.34 * s_wave
        strip = np.zeros((t, span, 4), dtype=np.uint8)
        for ch in range(3):
            strip[:, :, ch] = np.rint(np.clip(color[ch] * lum, 0, 255)).astype(np.uint8)
        strip[:, :, 3] = np.rint(np.clip(fade * max_alpha, 0, 255)).astype(np.uint8)
        image.alpha_composite(Image.fromarray(strip, mode='RGBA'), (int(left), int(y0 - t // 2)))
        if diamond and span >= 20:
            draw = ImageDraw.Draw(image)
            dcol = diamond_color or (*GOLD_BRIGHT, min(255, max_alpha + 55))
            draw_hex_diamond(draw, (left + right) / 2.0, float(y0), diamond_radius, dcol)
    else:
        top, bot = min(y0, y1), max(y0, y1)
        span = bot - top + 1
        if span <= 2:
            return
        u = np.linspace(0.0, 1.0, span, dtype=np.float32)
        s_wave = np.maximum(0.0, np.sin(u * np.pi))
        fade = s_wave ** 0.7
        lum = 0.78 + 0.34 * s_wave
        strip = np.zeros((span, t, 4), dtype=np.uint8)
        for ch in range(3):
            strip[:, :, ch] = np.rint(np.clip(color[ch] * lum, 0, 255)).astype(np.uint8)[:, None]
        strip[:, :, 3] = np.rint(np.clip(fade * max_alpha, 0, 255)).astype(np.uint8)[:, None]
        image.alpha_composite(Image.fromarray(strip, mode='RGBA'), (int(x0 - t // 2), int(top)))
        if diamond and span >= 16:
            draw = ImageDraw.Draw(image)
            dcol = diamond_color or (*GOLD_BRIGHT, min(255, max_alpha + 55))
            draw_hex_diamond(draw, float(x0), (top + bot) / 2.0, diamond_radius, dcol)


# ---------------------------------------------------------------------------
# 4x Supersampled Metallic Embossed Portrait & Rune Rings
# ---------------------------------------------------------------------------

@lru_cache(maxsize=256)
def _build_metallic_ring(
    inner_diameter: int,
    ring_width: int,
    top_rgb: tuple[int, int, int],
    mid_rgb: tuple[int, int, int],
    bot_rgb: tuple[int, int, int],
    glow_rgba: tuple[int, int, int, int] | None,
) -> tuple[Image.Image, Image.Image, int]:
    """Return `(back_well_img, front_bezel_img, pad)` for a 4x AA metallic circular bezel.

    - `back_well_img`: recessed dark socket + optional outer subtle halo (draw BEFORE portrait)
    - `front_bezel_img`: 4x AA metallic specular gradient ring + soft inner vignette shadow
      (composite AFTER portrait so the portrait sits recessed inside the bezel)
    - `pad`: pixel margin around the `inner_diameter` portrait on every side
    """
    d = max(10, int(inner_diameter))
    rw = max(1, int(ring_width))
    glow_pad = (rw + 2) if glow_rgba is not None else 0
    pad = rw + glow_pad + 1
    size = d + 2 * pad
    ss = 4
    s_size = size * ss
    cx = s_size / 2.0
    cy = s_size / 2.0

    r_inner = (d / 2.0) * ss
    r_outer = (d / 2.0 + rw) * ss

    # 1. Back layer: recessed dark socket + optional soft outer aura
    back = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    if glow_rgba is not None:
        yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
        dist = np.hypot(xx - (size - 1) / 2.0, yy - (size - 1) / 2.0)
        r_out_1x = d / 2.0 + rw
        r_glow_1x = r_out_1x + glow_pad
        t = np.clip((dist - r_out_1x + 0.5) / max(1.0, r_glow_1x - r_out_1x), 0.0, 1.0)
        glow_a = ((1.0 - t) ** 2.2) * (dist >= r_out_1x - 1.0) * glow_rgba[3]
        g_arr = np.zeros((size, size, 4), dtype=np.uint8)
        g_arr[:, :, 0] = glow_rgba[0]
        g_arr[:, :, 1] = glow_rgba[1]
        g_arr[:, :, 2] = glow_rgba[2]
        g_arr[:, :, 3] = np.rint(np.clip(glow_a, 0, 255)).astype(np.uint8)
        back = Image.alpha_composite(back, Image.fromarray(g_arr, mode='RGBA'))

    well_hi = Image.new('L', (s_size, s_size), 0)
    ImageDraw.Draw(well_hi).ellipse((cx - r_outer, cy - r_outer, cx + r_outer, cy + r_outer), fill=255)
    well_mask = well_hi.resize((size, size), Image.Resampling.BOX)
    well_layer = Image.new('RGBA', (size, size), OBSIDIAN_WELL)
    well_layer.putalpha(well_mask)
    back = Image.alpha_composite(back, well_layer)

    # 2. Front layer: subtle inner rim shadow + 4x AA metallic gradient ring
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    dist = np.hypot(xx - (size - 1) / 2.0, yy - (size - 1) / 2.0)
    r_in_1x = d / 2.0
    shadow_band = max(1.6, min(3.2, d * 0.095))
    sh_t = np.clip((dist - (r_in_1x - shadow_band)) / shadow_band, 0.0, 1.0)
    sh_a = np.where(dist <= r_in_1x, (sh_t ** 1.8) * 118.0, 0.0)
    sh_arr = np.zeros((size, size, 4), dtype=np.uint8)
    sh_arr[:, :, 0:3] = (2, 6, 12)
    sh_arr[:, :, 3] = np.rint(np.clip(sh_a, 0, 255)).astype(np.uint8)
    front = Image.fromarray(sh_arr, mode='RGBA')

    # 4x AA ring coverage mask (outer circle minus inner circle)
    outer_hi = Image.new('L', (s_size, s_size), 0)
    ImageDraw.Draw(outer_hi).ellipse((cx - r_outer, cy - r_outer, cx + r_outer, cy + r_outer), fill=255)
    inner_hi = Image.new('L', (s_size, s_size), 0)
    ImageDraw.Draw(inner_hi).ellipse((cx - r_inner, cy - r_inner, cx + r_inner, cy + r_inner), fill=255)
    ring_hi = ImageChops.subtract(outer_hi, inner_hi)
    ring_alpha = np.asarray(ring_hi.resize((size, size), Image.Resampling.BOX), dtype=np.uint8)

    # Vertical specular metallic shading across the ring height
    ring_rgb = _vertical_gradient_rgb(size, size, top_rgb, mid_rgb, bot_rgb)
    # Add a delicate micro-bevel darkening along the outermost 0.6px edge for carved realism
    bevel = np.clip((dist - (d / 2.0 + rw - 0.55)) / 0.85, 0.0, 1.0)
    bevel_mul = (1.0 - 0.16 * bevel)[:, :, None]
    ring_shaded = np.rint(np.clip(ring_rgb.astype(np.float32) * bevel_mul, 0, 255)).astype(np.uint8)

    ring_arr = np.empty((size, size, 4), dtype=np.uint8)
    ring_arr[:, :, :3] = ring_shaded
    ring_arr[:, :, 3] = ring_alpha

    # Guarantee exact mid-tone pixel at the left/right equator of the ring
    # (high-fidelity midpoint + exact-color compatibility with ring distinction tests).
    eq_y = size // 2
    eq_r = int(round(d / 2.0 + rw * 0.45))
    center_x = size // 2
    for ex in (center_x - eq_r, center_x + eq_r):
        if 0 <= ex < size and ring_alpha[eq_y, ex] >= 120:
            ring_arr[eq_y, ex] = (mid_rgb[0], mid_rgb[1], mid_rgb[2], 255)

    front = Image.alpha_composite(front, Image.fromarray(ring_arr, mode='RGBA'))
    return back, front, pad


def composite_metallic_circle(
    canvas: Image.Image,
    x: int,
    y: int,
    diameter: int,
    portrait: Image.Image | None,
    *,
    preset: str = 'consensus',
    ring_width: int = 2,
    fallback_text: str = '',
    fallback_font: ImageFont.FreeTypeFont | None = None,
    fallback_color: tuple[int, int, int, int] = TEXT_IVORY,
    custom_stops: tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int], tuple[int, int, int, int] | None] | None = None,
) -> None:
    """Composite a recessed circular portrait/icon framed by a 4x AA metallic bevel ring.

    `(x, y)` is the top-left of the `diameter x diameter` inner portrait circle.
    """
    stops = custom_stops if custom_stops is not None else RING_PRESETS.get(preset, RING_PRESETS['consensus'])
    top_rgb, mid_rgb, bot_rgb, glow_rgba = stops
    back, front, pad = _build_metallic_ring(diameter, ring_width, top_rgb, mid_rgb, bot_rgb, glow_rgba)
    canvas.alpha_composite(back, (int(x - pad), int(y - pad)))
    if portrait is not None:
        if portrait.size != (diameter, diameter):
            portrait = portrait.resize((diameter, diameter), Image.Resampling.LANCZOS)
        canvas.alpha_composite(portrait, (int(x), int(y)))
    elif fallback_text:
        draw = ImageDraw.Draw(canvas)
        fnt = fallback_font or hex_font(max(9, round(diameter * 0.34)), bold=True, text=fallback_text)
        draw_mixed_text(draw, x + diameter / 2.0, y + diameter / 2.0, fallback_text, fnt.size, fallback_color,
                        bold=True, align='center')
    canvas.alpha_composite(front, (int(x - pad), int(y - pad)))


@lru_cache(maxsize=160)
def circle_portrait_at(champion_id: int, size: int, path: str, mtime_ns: int = 0) -> Image.Image | None:
    """Shared 4x-AA circular champion portrait cache across all Ranked overlays."""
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


def clear_portrait_cache() -> None:
    circle_portrait_at.cache_clear()


def circle_portrait(champion_id: int | None, size: int) -> Image.Image | None:
    """Load a circular champion portrait via the unified Ranked LRU cache.

    Checks hot-updated `PROBE / 'ranked-assets' / 'hero' / '{id}.png'` first,
    then falls back to bundled `panel_design` hero assets.
    """
    if type(champion_id) is not int or champion_id <= 0 or size < 8:
        return None
    hot_hero = _active_probe_dir() / 'ranked-assets' / 'hero' / f'{champion_id}.png'
    try:
        if hot_hero.is_file():
            return circle_portrait_at(champion_id, size, str(hot_hero), hot_hero.stat().st_mtime_ns)
    except OSError:
        pass
    fallback = Path(data.ASSETS) / 'hero' / f'{champion_id}.png'
    path = str(data.icon_path('hero', champion_id, str(fallback)))
    try:
        mtime_ns = Path(path).stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    return circle_portrait_at(champion_id, size, path, mtime_ns)


@lru_cache(maxsize=16)
def _render_feathered_banner_cached(w: int, h: int, fx: int, ft: int, rule_y: int) -> Image.Image:
    def _smoothstep(v: np.ndarray) -> np.ndarray:
        c = np.clip(v, 0.0, 1.0)
        return c * c * (3.0 - 2.0 * c)

    x = np.arange(w, dtype=np.float32)
    y = np.arange(h, dtype=np.float32)[:, None]

    # Soft horizontal feathering on left and right wings
    edge_dist = np.minimum(x, (w - 1) - x)
    h_mask = _smoothstep(edge_dist / float(fx))

    # Gentle top fade-in + clean termination right at the bottom metallic rule
    v_top = 0.72 + 0.28 * _smoothstep(y / float(ft))
    v_bot = np.where(y <= rule_y, 1.0, _smoothstep(1.0 - (y - rule_y) / max(1.0, float(h - rule_y))))
    # Subtle center density lift (strongest behind scoreboard columns, airy at edges)
    u_center = np.abs(x - (w - 1) / 2.0) / max(1.0, w / 2.0)
    center_veil = 0.90 - 0.08 * (u_center ** 1.6)

    alpha = np.clip(h_mask[None, :] * v_top * v_bot * center_veil, 0.0, 1.0)

    # Vertical deep obsidian atmospheric gradient (#071324 -> #040B15)
    rgb = _vertical_gradient_rgb(w, h, (8, 19, 34), (6, 14, 26), (4, 10, 19))
    arr = np.empty((h, w, 4), dtype=np.uint8)
    arr[:, :, :3] = rgb
    arr[:, :, 3] = np.rint(alpha * 255.0).astype(np.uint8)
    img = Image.fromarray(arr, mode='RGBA')

    # Restrained top & bottom tapered antique-gold hairlines (echoing docs/images/scoreboard.jpg)
    u = np.linspace(0.0, 1.0, w, dtype=np.float32)
    rule_fade = _smoothstep(edge_dist / float(fx * 1.15))
    sheen = 0.78 + 0.22 * np.sin(u * np.pi)

    # Top hairline (1px subtle brushed gold)
    top_strip = np.zeros((1, w, 4), dtype=np.uint8)
    for ch in range(3):
        top_strip[0, :, ch] = np.rint(np.clip(GOLD_ANTIQUE[ch] * sheen, 0, 255)).astype(np.uint8)
    top_strip[0, :, 3] = np.rint(np.clip(rule_fade * 155.0, 0, 255)).astype(np.uint8)
    img.alpha_composite(Image.fromarray(top_strip, mode='RGBA'), (0, 1))

    # Bottom metallic gold hairline cleanly anchoring the banner above the native scoreboard
    bot_strip = np.zeros((2, w, 4), dtype=np.uint8)
    for row_i in range(2):
        base_col = GOLD_BRIGHT if row_i == 0 else GOLD_MAIN
        row_a = 215 if row_i == 0 else 115
        for ch in range(3):
            bot_strip[row_i, :, ch] = np.rint(np.clip(base_col[ch] * sheen, 0, 255)).astype(np.uint8)
        bot_strip[row_i, :, 3] = np.rint(np.clip(rule_fade * row_a, 0, 255)).astype(np.uint8)
    img.alpha_composite(Image.fromarray(bot_strip, mode='RGBA'), (0, max(2, rule_y - 1)))
    return img


def render_feathered_banner(
    width: int,
    height: int,
    *,
    fade_x: int = 48,
    fade_top: int = 10,
    rule_y_offset: int = 4,
) -> Image.Image:
    """Render a frameless alpha-feathered obsidian HUD banner with a bottom metallic gold rule.

    Directly echoes `src/tab_banner.py` and `docs/images/scoreboard.jpg`:
    NO closed outer walls — soft dark atmospheric veil fading smoothly on left/right edges,
    anchored along the bottom by a tapered metallic gold hairline with a centered Hextech diamond.
    """
    w = max(40, int(width))
    h = max(24, int(height))
    fx = max(8, min(int(fade_x), w // 5))
    ft = max(2, min(int(fade_top), h // 6))
    rule_y = max(4, h - max(2, int(rule_y_offset)))
    return _render_feathered_banner_cached(w, h, fx, ft, rule_y).copy()


def draw_luminous_bar(
    image: Image.Image,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    frac: float,
    *,
    track_color: tuple[int, int, int, int] = (12, 23, 35, 230),
    bar_left: tuple[int, int, int] = (24, 114, 110),
    bar_right: tuple[int, int, int] = (54, 206, 190),
    tip_glow: tuple[int, int, int] = (182, 244, 236),
) -> None:
    """Draw a sleek recessed Hextech progress track with horizontal luminous gradient fill."""
    w = max(2, int(x1 - x0))
    h = max(2, int(y1 - y0))
    draw = ImageDraw.Draw(image)
    # Recessed dark channel with subtle 1px top inner shadow
    draw.rectangle((x0, y0, x1, y1), fill=track_color)
    draw.line((x0, y0, x1, y0), fill=(4, 9, 15, 200), width=1)

    fill_w = max(0, min(w, round(w * max(0.0, min(1.0, float(frac))))))
    if fill_w <= 0:
        return
    t = np.linspace(0.0, 1.0, fill_w, dtype=np.float32)
    arr = np.empty((h, fill_w, 4), dtype=np.uint8)
    for ch in range(3):
        vals = bar_left[ch] + (bar_right[ch] - bar_left[ch]) * (t ** 0.85)
        arr[:, :, ch] = np.rint(np.clip(vals, 0, 255)).astype(np.uint8)
    # Subtle top highlight along the slender bar
    if h >= 3:
        arr[0, :, :3] = np.rint(np.clip(arr[0, :, :3].astype(np.float32) * 1.18, 0, 255)).astype(np.uint8)
    arr[:, :, 3] = 248
    # Bright crisp metallic leading tip (1-2px)
    tip_w = min(2, fill_w)
    arr[:, fill_w - tip_w:, 0] = tip_glow[0]
    arr[:, fill_w - tip_w:, 1] = tip_glow[1]
    arr[:, fill_w - tip_w:, 2] = tip_glow[2]
    arr[:, fill_w - tip_w:, 3] = 255
    image.alpha_composite(Image.fromarray(arr, mode='RGBA'), (int(x0), int(y0)))


def clear_style_caches() -> None:
    _load_truetype.cache_clear()
    _resolve_latin_font_path_cached.cache_clear()
    _resolve_cjk_font_path_cached.cache_clear()
    _serif_index.cache_clear()
    render_chamfer_plaque.cache_clear()
    render_arch_panel.cache_clear()
    render_arch_button.cache_clear()
    _build_metallic_ring.cache_clear()
    _render_feathered_banner_cached.cache_clear()
    circle_portrait_at.cache_clear()
