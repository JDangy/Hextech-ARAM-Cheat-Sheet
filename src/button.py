"""海克斯强化按钮检测 (移植自旧方案 dist/main.py 的 ButtonDetector, 算法保持不变)。

按钮 = 屏幕下方正中的蓝色卡牌按钮。选择界面打开时它明亮 (相似度约 0.99); 收起、淡入淡出时相似度会下降。
只处理一小块区域 (约 415x135 像素), 不处理整屏。
"""
import os
from perf_runtime import configure_threads
configure_threads()
import cv2
import numpy as np
from PIL import Image
cv2.setNumThreads(1)

# 来自旧方案 config.json (已在 4K 下核对: 区域覆盖按钮, 与实测画面一致)
DEFAULT_CFG = {
    'BUTTON_TOP': 0.7628,
    'BUTTON_LEFT_OFFSET': 0.000785,
    'BUTTON_WIDTH': 0.1081,
    'BUTTON_HEIGHT': 0.0625,
}
TEMPLATE_PATH = os.environ.get('LOL_BUTTON_TEMPLATE') or os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'resources', '海克斯强化按钮.png')


def button_observation(score, dark_fraction, contrast):
    """True = can still open, False = clearly absent, None = unreliable view."""
    if score >= .45:
        return True
    # Hover descriptions cover the blue opener with flat near-black fill.
    # A faded button or an empty capture cannot vote for closing either.
    if score >= .30 or dark_fraction >= .45 or contrast < 24:
        return None
    return False


def button_state(crop, score):
    if score >= .45:
        return True
    rgb = np.asarray(crop)[::5, ::5, :3].astype(np.int16)
    if not rgb.size:
        return None
    dark = np.mean(np.max(np.abs(rgb - (8, 12, 16)), axis=2) <= 9)
    return button_observation(score, dark, np.ptp(rgb[:, :, 1]))


def button_box(sw, sh, left=0, top=0, cfg=None):
    """按钮检测区域 (像素)。sw/sh 为屏幕宽高; left/top 为该屏幕在桌面上的偏移。"""
    c = dict(DEFAULT_CFG, **(cfg or {}))
    w = int(sw * c['BUTTON_WIDTH'])
    h = int(sh * c['BUTTON_HEIGHT'])
    x = int((sw - w) / 2 + sw * c['BUTTON_LEFT_OFFSET'])
    y = int(sh * c['BUTTON_TOP'])
    return {'left': left + x, 'top': top + y, 'width': w, 'height': h}


class ButtonDetector:
    def __init__(self, template_path=None):
        path = template_path or TEMPLATE_PATH
        # 用 PIL + numpy 读取, 避免 cv2.imread 不支持中文路径
        with Image.open(path) as source:
            pil = source.convert('RGB')
        self.template = cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)
        self._scaled_key = None
        self._scaled_template = None

    def similarity(self, crop):
        """crop: PIL 图片 (按钮区域)。返回 0~1 的最大相似度。"""
        arr = np.array(crop.convert('RGB'))
        img = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
        th, tw = self.template.shape[:2]
        scale = min(img.shape[1] / tw, img.shape[0] / th)
        tpl = self.template
        if 0.1 < scale < 10:
            nw, nh = int(tw * scale), int(th * scale)
            if nw >= 10 and nh >= 10:
                if self._scaled_key != (nw, nh):
                    self._scaled_template = cv2.resize(self.template, (nw, nh), interpolation=cv2.INTER_AREA)
                    self._scaled_key = (nw, nh)
                tpl = self._scaled_template
        res = cv2.matchTemplate(img, tpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, _ = cv2.minMaxLoc(res)
        return float(max_val)
