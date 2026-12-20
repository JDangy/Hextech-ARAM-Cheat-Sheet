# 只识别「海克斯选择弹窗的名字行」这一小条, 不处理整屏, 不存图。
# 区域用屏幕比例表示 (依据 3840x2160 实测: 名字行 y=868~912, 三张卡的名字横跨 x 约 1077~2810)。
import sys, os
from ocr_cards import ocr_lines, find_augments, card_row
BAND = (0.22, 0.385, 0.78, 0.43)   # (x0, y0, x1, y1) 占屏幕宽高的比例

def band_box(w, h, left=0, top=0, frames=None):
    x0, y0, x1, y1 = BAND
    if frames:
        x0=frames[0][0]/w
        x1=(frames[-1][0]+frames[-1][2])/w
    return {'left': left + round(w * x0), 'top': top + round(h * y0), 'width': round(w * (x1 - x0)), 'height': round(h * (y1 - y0))}

def scan_crop(crop):
    """crop: 已裁好的名字行图片。返回 (候选卡组 [{id,name,rarity,x}], 全部命中)"""
    lines = ocr_lines(crop)
    hits = find_augments(crop, lines)
    row = card_row(hits, tol=25)
    return [{'id': h['id'], 'name': h['name'], 'rarity': h['rarity'], 'x': h['x']} for h in row], hits

def scan_full_image(img):
    """离线测试用: 从整屏图里按比例裁出名字行再识别。"""
    w, h = img.size
    b = band_box(w, h)
    crop = img.crop((b['left'], b['top'], b['left'] + b['width'], b['top'] + b['height']))
    return scan_crop(crop)
