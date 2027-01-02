"""为游戏浮层读取英雄位次、对局状态和策略数据。

用法:
    python state_overlay.py                运行统一浮层入口
    python state_overlay.py --check        只渲染一张图到 out/state-preview.png，不上屏

状态来源（由 game_states.py 写）:
    %LOCALAPPDATA%\\Temp\\lol-probe\\out\\states.jsonl
"""
import argparse
import json
import os
import subprocess
import sys
import time
from runtime_paths import node_executable

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
PROBE = os.environ.get('LOL_PROBE') or os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Temp', 'lol-probe')
OUT = os.path.join(PROBE, 'out')
STATES = os.path.join(OUT, 'states.jsonl')
MVP = os.path.dirname(HERE)
ADVISE = os.path.join(MVP, 'advise.js')
SELFCHECK_LOG = os.path.join(OUT, 'state-overlay.log')

TIERS = ((11, 'prismatic'), (7, 'gold'), (0, 'silver'))
_cache = {}


def log(msg):
    line = f'[{time.strftime("%F %T")}] {msg}'
    try:
        print(line, flush=True)
    except (OSError, ValueError):
        pass
    try:
        with open(SELFCHECK_LOG, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except OSError:
        pass


def tier_for(level):
    for floor, name in TIERS:
        if (level or 0) >= floor:
            return name
    return 'silver'


def winrate_for(hero_id, level=None, *, full_rankings=False):
    """向 advise.js 要这个英雄的胜率表（三档完整榜），按英雄缓存 5 分钟。

    不猜档位：银/金/棱彩不是按等级固定升级阶，没有原生档位证据时 tier 留空，
    由 render_death 自己决定展示哪几档。
    """
    from data_snapshot import resolve, period_revision
    _, revision, _, meta = resolve()
    key = (hero_id, revision, period_revision(meta.get('patch')), full_rankings)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    inp = {'heroId': hero_id, 'slots': [[], [], []], 'liveData': None, 'riotId': None}
    if full_rankings:
        inp['fullRankings'] = True
    try:
        p = subprocess.run([node_executable(), ADVISE], input=json.dumps(inp), capture_output=True, creationflags=0x08000000,
                           text=True, encoding='utf-8', timeout=20)
        wr = json.loads(p.stdout).get('winrate')
    except Exception as e:
        log(f'advise.js 调用失败: {e}')
        return None
    if wr:
        wr['tier'] = None          # 不猜档位
    _cache[key] = (time.time(), wr)
    return wr


def build_event(ev):
    loading = ev.get('state') in ('loading', 'waiting')
    hero_id = ev.get('heroId')
    needs_full_rankings = loading or bool(ev.get('draft'))
    if ev.get('state') == 'champ_select' and not hero_id:
        # Initial candidate readings use the local overview for each visible
        # portrait. A synchronous advisor process has no selected hero yet.
        wr = None
    else:
        wr = winrate_for(hero_id, full_rankings=True) if needs_full_rankings and hero_id else winrate_for(hero_id)
    out = {'hero': ev.get('hero'), 'heroId': ev.get('heroId'), 'respawn': ev.get('respawn'),
           'state': ev.get('state'), 'winrate': wr}
    # 死亡页要分阶段（3/7/11/15 哪一档已过、哪些卡已拿），把原始线索一并透传，不在这里判断
    if ev.get('level') is not None:
        out['level'] = ev.get('level')
    if ev.get('heldCoverage') is not None:
        out['heldCoverage'] = ev.get('heldCoverage')
    if ev.get('draft') is not None:
        out['draft'] = ev.get('draft')
    if ev.get('queueId') is not None:
        out['queueId'] = ev.get('queueId')
    if ev.get('gameMode') is not None:
        out['gameMode'] = ev.get('gameMode')
    if isinstance(ev.get('isCustomGame'), bool):
        out['isCustomGame'] = ev.get('isCustomGame')
    if type(ev.get('mapId')) is int and ev['mapId'] > 0:
        out['mapId'] = ev.get('mapId')
    if loading:
        out['loadingRoster'] = ev.get('loadingRoster')
    return out


# ---------------------------------------------------------------------------
# 玩法卡（供「空闲/阵亡时展示玩法」用）
#
# 只放有来源、能追溯的内容。status 三种：
#   video-sourced —— 有具体视频来源，关键卡面/装备文本已核对，但未在实局独立复现
#   placeholder   —— 项目里还没有可核实的攻略，只有设计占位
# 渲染侧拿到 None 或 status=placeholder 时，请照常出块、写「待补充」。
# ---------------------------------------------------------------------------
STRATEGY = {
    119: {
        'id': 'draven-home-office',
        'name': '德莱文 · 居家流（王冠之重）',
        'one_liner': '王冠之重叠层换攻击力，无穷饥渴把攻击力换成技能急速，大招压到约 30 秒，站自家泉水打对面泉水。',
        'status': 'video-sourced',
        'source': {
            'platform': 'bilibili', 'bv': 'BV1etxh61EEP', 'up': '乱斗螃蟹',
            'title': '王冠居家德莱文', 'duration': '104s', 'analyzed_at': '2026-11-14',
        },
        'core': [
            {'name': '王冠之重', 'kind': 'augment', 'tier': 'gold', 'role': '引擎（无限叠层）',
             'evidence': '卡面全文可读 00:15.5：参与击杀 +1 层，每层额外AD/法强/攻速 +5%'},
            {'name': '无穷饥渴', 'kind': 'item', 'tier': '-', 'role': '枢纽（额外攻击力→技能急速）',
             'evidence': 'DDragon 16.22.1 装备文本「饥馑：基于额外攻击力获得技能急速」'},
            {'name': '珠光护手', 'kind': 'augment', 'tier': 'prismatic', 'role': '暴击乘区',
             'evidence': '卡面部分可读：技能可暴击 + 25% 暴击几率'},
            {'name': '大腕', 'kind': 'augment', 'tier': 'prismatic', 'role': '爆伤放大',
             'evidence': '卡面：35% 暴伤 + 25% 额外AD；75% 攻速转爆伤（前几期已核，本片复现）'},
        ],
        'subs': [
            {'name': '珠光手镯', 'kind': 'augment', 'tier': 'gold', 'note': '冷却型技能可暴击；小字百分比待核'},
            {'name': '旋转至胜', 'note': '作者列为备选，未展开机制'},
            {'name': '亮出你的剑', 'note': '作者列为备选，未展开机制'},
            {'name': '科学狂人', 'note': '作者列为备选，未展开机制'},
            {'name': '巨人杀手', 'note': '作者列为备选，未展开机制'},
        ],
        'build': {
            'common': ['多米尼克领主的致意', '无尽之刃', '收集者', '公理圆弧', '无穷饥渴'],
            'slot3': {'亮剑套': '狂妄', '常规套': '电震涡流剑', '大腕套': '猎魔人弩箭'},
            'note': '三套只差第 3 格；猎魔人弩箭图标匹配分数 0.479，标待核',
        },
        'ops': [
            '站自家泉水正中间：大招 7.5 秒刚好飞到对面泉水落地',
            '开大同时开 W：满级 W +40% 攻速，配合大腕转爆伤',
            'CD 压到约 30 秒后可反复「压起身」，对面复活即被点名',
            '前期按正常 AD 走 A 吃经济，成型前不要指望大招斩杀',
        ],
        'caveats': [
            '王冠每层加成：卡面写 5%，口播说 10%，以卡面为准',
            '1700 攻击力 / 6000+ 伤害 / 30 秒 CD 均为口播，未画面核实',
            '层数上限与一局能叠多少层，视频未给',
            '空大、护盾/位移/魔抗、被切后排，视频完全没讨论',
            '本会话未在实局复现，属「视频来源 · 未独立验证」',
        ],
    },
}


UPDATES = os.path.join(MVP, 'data', 'strategy-updates')
_dyn_cache = {}


def load_strategy_update(hero_id, path=None):
    """优先读 mvp/data/strategy-updates/<heroId>.json（子 Agent 写入），按 mtime 缓存。

    没有文件就返回 None，由调用方回落到内置的 STRATEGY / 占位。
    """
    if not hero_id:
        return None
    p = path or os.path.join(UPDATES, f'{int(hero_id)}.json')
    try:
        mtime = os.path.getmtime(p)
    except OSError:
        _dyn_cache.pop(hero_id, None)
        return None
    hit = _dyn_cache.get(hero_id)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        with open(p, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    _dyn_cache[hero_id] = (mtime, data)
    return data


def _normalise(s):
    """外部 JSON 可能缺字段；补齐成渲染侧能直接用的形状。"""
    s = dict(s or {})
    s.setdefault('id', None)
    s.setdefault('name', '待补充')
    s.setdefault('one_liner', '')
    s.setdefault('status', 'placeholder')
    s.setdefault('source', None)
    for k in ('core', 'subs', 'ops', 'caveats'):
        s.setdefault(k, [])
    if not isinstance(s.get('build'), dict):
        s['build'] = None
    return s


def strategy_for(hero_id):
    """拿这个英雄的玩法卡：动态 JSON 优先，其次内置，最后占位（不编造）。"""
    dyn = load_strategy_update(hero_id)
    if dyn:
        return _normalise(dyn)
    s = STRATEGY.get(hero_id or 0)
    if s:
        return _normalise(s)
    return _normalise({'name': '待补充', 'status': 'placeholder',
                       'one_liner': '这个英雄还没有核实过的套路，先按表格里的目标卡选。'})


def build_strategy_event(ev):
    """空闲/阵亡时展示玩法用的事件：英雄 + 统计 + 玩法卡，字段与 build_event 同源。"""
    out = build_event(ev)
    out['state'] = ev.get('state') or 'idle'
    out['strategy'] = strategy_for(ev.get('heroId'))
    return out


def follow(path):
    """从文件末尾开始跟，返回新增的 JSON 行。"""
    pos = os.path.getsize(path) if os.path.exists(path) else 0
    while True:
        if not os.path.exists(path):
            time.sleep(0.5)
            continue
        size = os.path.getsize(path)
        if size < pos:
            pos = 0
        if size > pos:
            with open(path, 'r', encoding='utf-8') as f:
                f.seek(pos)
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            yield json.loads(line)
                        except json.JSONDecodeError:
                            pass
                pos = f.tell()
        time.sleep(0.25)


def check():
    from death_rune_leaders import render
    img = render(119, width=620, scale=2.0)
    if img is None:
        log('当前没有可展示的同阶位次')
        return 1
    out = os.path.join(OUT, 'state-preview.png')
    img.save(out)
    print('saved', out, img.size)
    return 0


def main():
    from overlay import main as run_overlay
    return run_overlay()


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--check', action='store_true')
    a = ap.parse_args()
    sys.exit(check() if a.check else main())

