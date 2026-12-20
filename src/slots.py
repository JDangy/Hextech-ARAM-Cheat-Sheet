# 按卡位识别: 名字行的每个识别结果按 x 坐标归到 3 个卡位 (卡位中心之间的中点为边界), 不同卡位分开统计。
import sys, glob
from bisect import bisect_right
from ocr_cards import ocr_lines, find_augments
BOUND = (0.396, 0.596)   # 以屏幕宽度为 1 的比例; 由 3840x2160 实测卡位中心推得

def slot_of(x, W, frames=None):
    if frames:
        centers=[left+width/2 for left,_,width,_ in frames]
        return 1+bisect_right([(a+b)/2 for a,b in zip(centers,centers[1:])],x)
    f = x / W
    return 1 if f < BOUND[0] else (2 if f < BOUND[1] else 3)

def by_slot(img):
    W = img.size[0]
    lines = ocr_lines(img)
    hits = find_augments(img, lines)
    out = {1: [], 2: [], 3: []}
    for h in hits:
        out[slot_of(h['x'], W)].append(h['name'])
    return out
