"""Native-resolution artwork for the engraved match status badge."""
import math
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps


BRAND = '海克斯符文助手'
INK = '#EDDFBF'
GROUP_GAP = 11
SIGNALS = {
    '运行中': ('#62FF9A', '#37EF86'),
    '识别中': ('#465E70', '#98B5C4'),
    '选卡中': ('#DBAF49', '#E1C860'),
}


@lru_cache(maxsize=64)
def _face(size):
    from runtime_paths import ROOT
    ui = ROOT / 'resources' / 'desktop'
    if not ui.is_dir():
        ui = Path(__file__).resolve().parents[1] / 'desktop-resources'
    system_face = Path('C:/Windows/Fonts/msyh.ttc')
    path = system_face if system_face.is_file() else ui / 'DesktopUI-Regular.ttf'
    return ImageFont.truetype(str(path), max(8, size))


def _ink_rows(face, text):
    mask, (_, y) = face.getmask2(text, mode='L', anchor='ls')
    _, top, _, bottom = mask.getbbox()
    return y + top, y + bottom


@lru_cache(maxsize=32)
def _layout(height):
    scale = height / 18
    face = _face(round(11*scale))
    brand_x = round(7*scale) + round(13*scale) + round(3*scale)
    end = brand_x + math.ceil(face.getlength(BRAND))
    top, bottom = _ink_rows(face, BRAND + '运行中')
    baseline = round((height-top-bottom)/2)
    return face, baseline, brand_x, end, end + round(GROUP_GAP*scale)


@lru_cache(maxsize=72)
def _lamp(label, size):
    core, rim = SIGNALS.get(label, SIGNALS['识别中'])
    lamp = Image.new('RGBA', (56, 56))
    pen = ImageDraw.Draw(lamp)
    if label == '运行中':
        pen.ellipse((4,4,51,51), fill=core)
    else:
        pen.ellipse((1,1,55,55), fill='#010A13')
        pen.ellipse((6,6,50,50), fill=rim)
        pen.ellipse((15,15,41,41), fill=core)
    return lamp.resize((size, size), Image.Resampling.LANCZOS)


@lru_cache(maxsize=72)
def engraved_signal_overlay(label, height):
    """Return the separate light pass, its device-pixel origin and its period in ms."""
    if label not in SIGNALS:
        return None
    scale = height / 18
    lamp_size = max(1, round(7*scale))
    left = round(3*scale)
    right = round(3*scale)
    surface = Image.new('L', (left + lamp_size + right, height))
    pen = ImageDraw.Draw(surface)
    y = (height - lamp_size)//2
    bounds = (left, y, left + lamp_size - 1, y + lamp_size - 1)
    if label == '运行中':
        surface.paste(_lamp(label, lamp_size).getchannel('A'), (left, y))
    else:
        pen.ellipse(bounds, fill=255)
    halo = surface.filter(ImageFilter.GaussianBlur(1.75*scale))
    if label == '运行中':
        halo = ImageChops.multiply(halo, ImageChops.invert(surface))
        halo = halo.point(lambda alpha:min(255, round(2.4*alpha)))
        light = SIGNALS[label][1]
    elif label == '识别中':
        halo = halo.point(lambda alpha:round(.45*alpha))
        light = '#BAD6E1'
    else:
        light = '#FBE58A'
    layer = Image.new('RGBA', halo.size, light)
    layer.putalpha(halo)
    return layer, _layout(height)[-1] - left, 0, 2200 if label == '识别中' else 2600


def engraved_signal_opacity(label, phase):
    """Use the same rise and fall as the review at a normalized cycle position."""
    phase %= 1
    peak = .1285 if label == '选卡中' else .5
    at = phase/peak if phase < peak else (1-phase)/(1-peak)
    eased = at*at*(3-2*at)
    return .18 + .57*eased if label == '运行中' else eased


def _round_portrait(image, scale):
    size = image.width
    fine = size * 4
    mask = Image.new('L', (fine, fine))
    rim = Image.new('RGBA', mask.size)
    bounds = (0, 0, fine-1, fine-1)
    ImageDraw.Draw(mask).ellipse(bounds, fill=255)
    ImageDraw.Draw(rim).ellipse(bounds, outline='#BC9D67', width=max(1,round(2.6*scale)))
    portrait = image.copy()
    portrait.putalpha(ImageChops.multiply(image.getchannel('A'),mask.resize(image.size,Image.Resampling.LANCZOS)))
    portrait.alpha_composite(rim.resize(image.size,Image.Resampling.LANCZOS))
    return portrait


def _engraved_plate(width, height, rules):
    """Draw the bevel and section marks at subpixel precision."""
    size = (width * 4, height * 4)
    unit = size[1] / 18
    right, bottom = size[0] - 1, size[1] - 1

    def outline(inset):
        left = top = round(inset * unit)
        r, b = right - left, bottom - top
        shoulder = round(1.35 * unit)
        chamfer = round(4.6 * unit) - left
        return [(left + shoulder, top), (r - shoulder, top), (r, top + shoulder),
                (r, b - chamfer), (r - chamfer, b), (left + chamfer, b),
                (left, b - chamfer), (left, top + shoulder)]

    edge = outline(.16)
    coverage = Image.new('L', size)
    ImageDraw.Draw(coverage).polygon(edge, fill=248)
    gradient = Image.linear_gradient('L').resize(size, Image.Resampling.BILINEAR)
    plate = ImageOps.colorize(gradient, '#17262E', '#0A141B').convert('RGBA')
    plate.putalpha(coverage)
    pen = ImageDraw.Draw(plate)
    pen.line(edge + edge[:1], fill='#080D13', width=max(1, round(1.15 * unit)), joint='curve')

    # The metal catches more light across the lower chamfers.
    rail = outline(.85)
    trace = Image.new('L', size)
    ImageDraw.Draw(trace).line(rail + rail[:1], fill=255,
                               width=max(1, round(.78 * unit)), joint='curve')
    metal = ImageOps.colorize(gradient, '#806748', '#B39966').convert('RGBA')
    metal.putalpha(trace)
    plate.alpha_composite(metal)
    inner = outline(1.72)
    pen.line(inner + inner[:1], fill='#37443F', width=max(1, round(.45 * unit)), joint='curve')
    foot_extension = round(3.2 * unit)
    right_foot, left_foot = rail[4:6]
    highlight = {'fill':'#D3B47A', 'width':max(1, round(.64 * unit))}
    pen.line((rail[3], right_foot, (right_foot[0] - foot_extension, right_foot[1])), **highlight)
    pen.line((rail[6], left_foot, (left_foot[0] + foot_extension, left_foot[1])), **highlight)

    center = (size[1] - 1) / 2
    for rule in rules:
        x = round(rule * 4)
        tip, span = 1.75 * unit, 4.8 * unit
        pen.line((x, center - span, x, center + span),
                 fill='#61533C', width=max(1, round(.65 * unit)))
        lozenge = [(x, center - tip), (x + 1.42*unit, center),
                   (x, center + tip), (x - 1.42*unit, center)]
        pen.polygon(lozenge, fill='#9B8156')
        pen.polygon([lozenge[0], lozenge[1], lozenge[3]], fill='#C3A877')
    return plate.resize((width, height), Image.Resampling.LANCZOS)


@lru_cache(maxsize=128)
def render_engraved(label, height, hero_id):
    from game_status_badge import badge_logo, hero_titles
    from panel_tactical import icon
    scale = height / 18
    def px(value):
        return round(value*scale)
    face, baseline, brand_x, brand_end, lamp_x = _layout(height)
    lamp = _lamp(label, max(1, px(7)))
    status_x = lamp_x + lamp.width + px(3)
    status_end = status_x + math.ceil(face.getlength(label))
    title = hero_titles().get(hero_id, '')
    portrait = None
    if title:
        top, bottom = _ink_rows(face, title)
        # The rim and softened edge use part of the outer diameter.
        size = bottom - top + px(2)
        portrait = icon('hero', hero_id, size)
        portrait_y = baseline + round((top + bottom - size)/2)
    portrait_x = status_end + px(GROUP_GAP)
    title_x = portrait_x + (portrait.width + px(4) if portrait else 0)
    width = (title_x + math.ceil(face.getlength(title)) if portrait else status_end) + px(7)
    rules = [(brand_end + lamp_x)/2]
    if portrait:
        rules.append((status_end + portrait_x)/2)
    image = _engraved_plate(width, height, rules)
    pen = ImageDraw.Draw(image)

    logo = badge_logo(px(13))
    image.alpha_composite(logo, (px(7), (height-logo.height)//2))
    pen.text((brand_x, baseline), BRAND, font=face, fill=INK, anchor='ls')
    image.alpha_composite(lamp, (lamp_x, (height-lamp.height)//2))
    pen.text((status_x, baseline), label, font=face, fill=INK, anchor='ls')
    if portrait:
        image.alpha_composite(_round_portrait(portrait, scale), (portrait_x, portrait_y))
        pen.text((title_x, baseline), title, font=face, fill=INK, anchor='ls')
    return image
