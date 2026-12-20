"""叠加层面板的显示计划 (纯逻辑, 不碰窗口)。决定「现在该显示什么、什么时候收起」。

  - 整局常驻: 对局开始、认出英雄后, 一直显示「本局各档胜率最高」(rest);
  - 弹窗期间: 显示带候选卡的面板 (popup), 并按候选卡多数所在的档把那一档放最上面;
  - 弹窗关闭 close_delay 秒后, 回到常驻面板; 最长显示 max_show 秒也会回去 (防止弹窗面板卡住);
  - 对局结束: 收起, 清掉常驻面板。

每个方法返回要执行的动作: None / ('show', lines) / ('hide',)。
"""


class PanelPlan:
    def __init__(self, close_delay=1.5, max_show=60.0):
        self.close_delay, self.max_show = close_delay, max_show
        self.rest = None        # 常驻面板内容
        self.showing = None     # 'rest' / 'popup' / None
        self.shown_at = self.hide_at = 0.0

    def set_rest(self, lines):
        self.rest = lines
        if self.showing != 'popup':
            self.showing = 'rest'
            return ('show', lines)
        return None   # 弹窗面板正在显示, 关闭后自然回到新的常驻面板

    def popup(self, lines, now):
        self.showing, self.shown_at, self.hide_at = 'popup', now, 0.0
        return ('show', lines)

    def close(self, now):
        if self.showing == 'popup' and not self.hide_at:
            self.hide_at = now + self.close_delay

    def end(self):
        self.rest, self.showing, self.hide_at = None, None, 0.0
        return ('hide',)

    def tick(self, now):
        if self.showing != 'popup':
            return None
        if (self.hide_at and now >= self.hide_at) or now - self.shown_at > self.max_show:
            self.hide_at = 0.0
            if self.rest:
                self.showing = 'rest'
                return ('show', self.rest)
            self.showing = None
            return ('hide',)
        return None


def pick_monitor(mons, game_rect, blocked=False):
    """选面板放在哪块屏 (纯逻辑)。mons: [{'left','top','width','height','is_primary'}, ...] (不含 mss 的第 0 项「全部屏幕」)。
    默认放在游戏窗口所在的屏 (老版本就是这样做的); 游戏保护触发过 (blocked) 或找不到游戏时,
    放到一块不是主屏的横屏, 再不行就放主屏。返回 (在 mons 里的下标, 是否盖在游戏上)。"""
    if game_rect and not blocked:
        cx, cy = (game_rect[0] + game_rect[2]) // 2, (game_rect[1] + game_rect[3]) // 2
        for i, m in enumerate(mons):
            if m['left'] <= cx < m['left'] + m['width'] and m['top'] <= cy < m['top'] + m['height']:
                return i, True
    for i, m in enumerate(mons):
        if not m.get('is_primary') and m['width'] >= m['height']:
            return i, False
    return 0, False


def bg_ratio(pixels, bg, tol=45):
    """像素里接近面板底色的比例。面板真的画在屏幕上时这个比例很高 (实测约 0.7); 被游戏盖住时接近 0。"""
    if not pixels:
        return 0.0
    near = sum(1 for p in pixels if abs(p[0] - bg[0]) <= tol and abs(p[1] - bg[1]) <= tol and abs(p[2] - bg[2]) <= tol)
    return near / len(pixels)


class VisibilityWatch:
    """连续 need 次「面板不在屏幕上」才判定丢失 (偶尔一次抖动不算)。每次重新显示面板时 reset。"""

    def __init__(self, threshold=0.3, need=2):
        self.threshold, self.need = threshold, need
        self.reset()

    def reset(self):
        self.low = 0

    def feed(self, ratio):
        self.low = self.low + 1 if ratio < self.threshold else 0
        return 'lost' if self.low >= self.need else 'ok'
