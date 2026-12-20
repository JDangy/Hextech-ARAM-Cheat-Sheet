"""窗口切分与按卡位投票 (纯逻辑, 不依赖截屏或 OCR)。

输入: 每次采样一行 {'t': 秒, 'state': 状态机状态, 's1': [名字], 's2': [名字], 's3': [名字]}。
输出: 弹窗窗口列表, 每个窗口给出每个卡位的候选名字、读到次数和覆盖率。

为什么需要切分: 状态机只看"有没有名字", 集锦录像把相邻的几次选择拼在一起、没有空档,
live 对局里也可能在关闭宽限期内出现下一次弹窗。这时窗口里会混进两组完全不同的卡。
规则: 新读到的名字 >=2 个, 且与上一次 >=2 个名字的读数完全没有交集 -> 视为新的弹窗。
刷新 (reroll) 一次只换一张卡, 仍有交集, 不会被切开。
"""
from collections import Counter

def observed_slots(row):
    count=row.get('slotCount',4 if 's4' in row else 3)
    return [row.get(f's{i}',[]) for i in range(1,(4 if count==4 else 3)+1)]


def _names(row):
    return {name for slot in observed_slots(row) for name in slot}


def split_popups(rows):
    wins, cur, last_full = [], None, None
    for r in rows:
        if r.get('state') != 'OPEN':
            if cur is not None:
                wins.append(cur)
            cur, last_full = None, None
            continue
        names = _names(r)
        slots=observed_slots(r)
        if cur is not None and (len(slots)!=len(cur['slots']) or
                (len(names) >= 2 and last_full is not None and not (names & last_full))):
            wins.append(cur)
            cur = None
            last_full=None
        if cur is None:
            cur = {'start': r['t'], 'end': r['t'], 'frames': 0, 'slots': [Counter() for _ in slots]}
        cur['end'] = r['t']
        cur['frames'] += 1
        for counter,values in zip(cur['slots'],slots):
            counter.update(values)
        if len(names) >= 2:
            last_full = names
    if cur is not None:
        wins.append(cur)
    return wins


def slot_votes(window, top=2):
    """每个卡位: [(名字, 次数)...] 前 top 名、读到总次数、覆盖率 = 第一名次数 / 窗口帧数。
    覆盖率低 (或候选为空) 表示这个卡位"没读清", 下游应当当作未知, 不能当作"没有这张卡"。"""
    out = []
    for c in window['slots']:
        ranked = c.most_common(top)
        n = ranked[0][1] if ranked else 0
        out.append({'top': ranked, 'name': ranked[0][0] if ranked else None, 'reads': n,
                    'coverage': round(n / window['frames'], 2) if window['frames'] else 0.0})
    return out
