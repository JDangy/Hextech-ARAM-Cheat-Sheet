"""选海克斯界面的状态机 (纯逻辑, 不做任何截屏或 OCR)。

输入每一次采样: names (名字行识别出的海克斯, 列表) 和 sim (按钮相似度)。
状态:
  NONE        没有选择界面
  TRANSITION  按钮亮了, 但名字还没读到 (界面刚出现, 或 OCR 暂时漏读)
  OPEN        名字行读到 >=2 张卡: 界面打开, 正在选

规则 (2026-11-13, 按回放修正):
  - 只有名字行 >=2 个海克斯才算 OPEN。按钮亮度不能单独让它保持 OPEN (旧版这样做导致关闭被拖后)。
  - 连续 close_confirm 秒都没有名字 -> 关闭, 回到 NONE。时间用 update 的 dt (本次采样距上次的秒数, 默认 1.0)累加,
    所以采样频率变化 (每秒 1 次或每秒 5 次) 不会改变关闭时机; 默认每秒 1 次时等同于 4 次采样。
  - 没有名字但按钮亮 -> TRANSITION (不算打开)。
  - 当前不区分"待选" (关闭后又在等玩家选): 数据里没有观察到独立的待选状态, 窗口关闭即视为无界面。
"""

NONE, OPEN, TRANSITION = 'NONE', 'OPEN', 'TRANSITION'
NODE_LEVELS = (3, 7, 11, 15)   # 海克斯节点等级 (旧方案规则; 回放数据里按钮只在这些等级亮过)


class PopupStateMachine:
    def __init__(self, open_names=2, bright=0.90, close_confirm=4, node_levels=NODE_LEVELS):
        self.open_names = open_names
        self.bright = bright
        self.close_confirm = close_confirm
        self.node_levels = node_levels
        self.state = NONE
        self.cards = []    # OPEN 时的候选卡 [{'id':..,'name':..}]
        self._miss_t = 0.0   # 连续没有名字的累计秒数

    def update(self, names, sim, level=None, dt=1.0):
        """返回事件列表。事件: ('state', 旧, 新) 或 ('cards', 新的卡列表)。level 为当前等级 (可选)。
        dt: 本次采样距上一次采样的秒数 (默认 1.0, 即每秒采样一次)。"""
        events = []
        old = self.state
        if len(names) >= self.open_names:
            self._miss_t = 0.0
            new = OPEN
            if [c['id'] for c in names] != [c['id'] for c in self.cards]:
                self.cards = list(names)
                if old == OPEN:
                    events.append(('cards', self.cards))   # 界面没关, 卡变了 (刷新)
        else:
            self._miss_t += dt
            if old == OPEN:
                new = NONE if self._miss_t >= self.close_confirm - 1e-9 else OPEN
            elif sim >= self.bright and (level is None or level in self.node_levels):
                new = TRANSITION
            else:
                new = NONE
        if new != old:
            self.state = new
            if new == NONE:
                self.cards = []
            events.append(('state', old, new))
            if new == OPEN and self.cards:
                events.append(('cards', self.cards))
        return events
