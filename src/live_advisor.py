"""实时顾问: 跟随监视器写的 slot-log, 弹窗里读到候选卡后, 立刻给出推荐并打印 (同时追加到 out/advice.jsonl)。
只读日志与本机游戏接口 (2999), 不截屏、不改游戏。推荐计算交给 mvp/advise.js (即 pipeline.js)。

用法:
  python -I live_advisor.py            跟随日志尾部, 一直运行 (Ctrl+C 或创建 out/STOP 退出)
  python -I live_advisor.py --replay   从头读完整份日志后退出 (用来测试, 不会等待新行)

规则: 经原生卡框确认的精确三卡立即输出；模糊匹配两帧投票，缺卡最多等三帧后保留空位;
之后只有候选变化 (刷新卡牌, 或之前漏读的卡位读到了) 才再给一次。窗口关闭后清空。
"""
import sys, os, json, time, ssl, argparse, subprocess, urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, suppress
from perf_runtime import Metrics
METRICS=Metrics('advisor')

for _s in (sys.stdout, sys.stderr):      # pythonw 下 stdout 是 None, 不能直接 reconfigure
    if _s is not None:
        try:
            _s.reconfigure(encoding='utf-8')
        except (AttributeError, ValueError):
            pass
HERE = os.path.dirname(os.path.abspath(__file__))
MVP = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from popup_state import PopupStateMachine, OPEN
from window_vote import split_popups, slot_votes, observed_slots

from runtime_paths import OUT as _OUT, node_executable
OUT = str(_OUT)
LOG, ADVICE, STOP = OUT + '/slot-log.jsonl', OUT + '/advice.jsonl', OUT + '/STOP'
CTX = ssl._create_unverified_context()


def hero_from_live(live, heroes):
    """从 2999 的 allgamedata 找到本人英雄的 id; 找不到返回 (None, None)。
    先用 rawChampionName 末段 (英文别名) 对 heroes[].alias, 再用中文名对 heroes[].name。"""
    try:
        me_id = live['activePlayer']['riotId']
        me = next(p for p in live['allPlayers'] if p['riotId'] == me_id)
    except (KeyError, StopIteration, TypeError):
        return None, None
    alias = (me.get('rawChampionName') or '').split('_')[-1].lower()
    for h in heroes:
        if alias and h.get('alias', '').lower() == alias:
            return h['id'], h['name']
    for h in heroes:
        if h['name'] == me.get('championName'):
            return h['id'], h['name']
    return None, me.get('championName')


class Advisor:
    """纯逻辑: 一行一行喂 slot-log, 需要给建议时调用 advise_fn(请求) 并返回它的结果。"""

    def __init__(self, advise_fn, min_frames=2, vote_rows=2, settle_rows=3):
        # vote_rows: 只用最近几次识别投票 (刷新卡牌后, 旧卡的历史票数不能压住新卡)
        # settle_rows: 第一次建议时如果还没读到 3 个卡位, 最多等这么多次识别 (等漏读的那张)
        self.advise_fn, self.min_frames, self.vote_rows, self.settle_rows = advise_fn, min_frames, vote_rows, settle_rows
        self.reset()

    def reset(self):
        self.sm, self.rows, self.prev_t, self.last_key = PopupStateMachine(), [], None, None
        self.closed = False   # 刚从弹窗打开变成关闭; 调用方读取后自行清零
        self.slot_count=None

    def feed(self, row):
        if row.get('event') == 'headliner':return None
        if row.get('event') == 'game_end':
            self.reset()
            return None
        if 'gt' not in row:
            return None
        if row.get('page_visible') is False:
            had_rows=bool(self.rows) or self.last_key is not None;self.reset();self.closed=had_rows
            return None
        slots=observed_slots(row)
        if self.slot_count!=len(slots):
            self.reset()
            self.slot_count=len(slots)
        if rerolled := row.get('reroll_slots'):
            self.rows.clear()
            if self.last_key is not None:
                self.last_key = tuple(None if i in rerolled else name
                                      for i, name in enumerate(self.last_key))
        if row.get('edges_only'):
            return None
        dt = 1.0 if self.prev_t is None else min(max(row['t'] - self.prev_t, 0.0), 2.0)
        self.prev_t = row['t']
        names = [{'id': i, 'name': n} for i, group in enumerate(slots) for n in group]
        native_open=row.get('page_visible') is True
        self.sm.update(names, row.get('sim', 0), level=row.get('lv'), dt=dt)
        if not native_open and self.sm.state != OPEN:
            if self.rows:
                self.closed = True
            self.rows, self.last_key = [], None
            return None
        if row.get('fast_complete') and row.get('page_visible') is True and all(len(s)==1 for s in slots) and len({s[0] for s in slots})==len(slots):
            key=tuple(s[0] for s in slots)
            self.rows=[]
            if key==self.last_key:return None
            self.last_key=key
            return self.advise_fn({'gt':row['gt'],'lv':row.get('lv'),'slots':slots,'capturedAt':row.get('captured_at',row['t'])})
        self.rows.append(dict(row,t=row['gt'],state=OPEN))
        del self.rows[:-max(self.vote_rows,self.settle_rows,self.min_frames)]
        w = split_popups(self.rows[-self.vote_rows:])[-1]
        if w['frames'] < self.min_frames:
            return None
        votes = slot_votes(w)
        key = tuple(v['name'] for v in votes)
        if native_open and self.last_key is not None:
            # A clipped title is an unread slot. Only a freshly confirmed
            # title may replace its last known value in this same open offer.
            key=tuple(new if new and (old is None or vote['reads']>=self.min_frames) else old
                      for old,new,vote in zip(self.last_key,key,votes))
            known=[name for name in key if name]
            if len(set(known))!=len(known):return None
        named = sum(k is not None for k in key)
        if named < 2 or key == self.last_key:
            return None
        if named < len(slots) and self.last_key is None and len(self.rows) < self.settle_rows:
            return None   # 第一次建议: 还差一张没读到, 再等一会儿, 免得先给出一个缺卡的建议又马上改
        self.last_key = key
        return self.advise_fn({'gt':row['gt'],'lv':row.get('lv'),'slots':[[name] if name else [] for name in key],'capturedAt':row.get('captured_at',row['t'])})


def fetch_live():
    try:
        with urllib.request.urlopen('https://127.0.0.1:2999/liveclientdata/allgamedata', context=CTX, timeout=2) as r:
            return json.loads(r.read().decode('utf-8'))
    except Exception:
        return None


class OfferWorker:
    """A single synchronous request at a time, with a bounded pipe round trip."""
    def __init__(self):
        self.process = self.executor = self.key = None

    def close(self):
        proc = self.process
        if proc is None:
            return
        # Also breaks a stalled read or write before closing the pipe handles.
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        if self.executor is not None:
            self.executor.shutdown()
        with suppress(BrokenPipeError):
            proc.stdin.close()
        proc.stdout.close()
        self.process = self.executor = self.key = None

    @staticmethod
    def _exchange(proc, payload):
        proc.stdin.write(payload + b'\n')
        proc.stdin.flush()
        response = json.loads(proc.stdout.readline())
        if not isinstance(response, dict) or 'candidates' not in response:
            raise ValueError('Invalid offer response')
        return response

    def query(self, key, payload):
        try:
            return self._query(key, payload)
        except (OSError, ValueError, subprocess.SubprocessError):
            self.close()
            METRICS.count('recommendation_worker_retry')
            return None

    def _query(self, key, payload):
        if self.key != key or self.process is None or self.process.poll() is not None:
            self.close()
            self.process = subprocess.Popen(
                [node_executable(), os.path.join(MVP, 'advise.js'), '--offer'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW)
            self.key = key
            self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='advisor-pipe')
        return self.executor.submit(self._exchange, self.process, payload).result(timeout=2.)


def make_advise_fn(worker=None):
    with open(os.path.join(MVP, 'data', 'mvp-data.json'), encoding='utf-8') as source:
        heroes = json.load(source)['heroes']
    cache = {}

    def advise(req):
        scope = req.get('offerScope')
        if scope != cache.get('scope'):
            cache.clear()
            cache['scope'] = scope
        live = fetch_live()
        if live is not None:
            cache['live'] = live
        live = cache.get('live')
        hero_id, hero_name = hero_from_live(live, heroes) if live else (None, None)
        inp = {'heroId': hero_id, 'slots': req['slots'], 'liveData': live,
               'riotId': live['activePlayer']['riotId'] if live else None}
        # CREATE_NO_WINDOW: 后台没有控制台时, 子进程否则会弹出一个控制台窗口并抢走焦点
        with METRICS.span('recommendation_node'):
            payload = json.dumps(inp, ensure_ascii=False).encode('utf8')
            res = worker.query((scope, hero_id), payload) if worker and scope else None
            if res is None:
                p = subprocess.run([node_executable(), os.path.join(MVP, 'advise.js')],
                                   input=payload, creationflags=subprocess.CREATE_NO_WINDOW,
                                   capture_output=True, timeout=20)
                if p.returncode != 0:
                    return {'gt': req['gt'], 'lv': req['lv'],
                            'error': p.stderr.decode('utf8', errors='replace').strip()[-300:]}
                res = json.loads(p.stdout)
        res.update({'gt':req['gt'],'lv':req['lv'],'hero':hero_name,'heroId':hero_id,'slots':req['slots'],
                    'capturedAt':req.get('capturedAt'),'advisedAt':round(time.time(),3)})
        if isinstance(req.get('capturedAt'),(int,float)) and time.time()>=req['capturedAt']:
            METRICS.record('capture_to_advice',time.time()-req['capturedAt'])
        return res

    return advise


TIER_TEXT = {'silver': '银色', 'gold': '金色', 'prismatic': '棱彩'}
TOP_N = 5   # 每档列出胜率最高的前几个; 候选卡进了这个榜就在卡片旁边标出来 (advise.js 的 top 长度要与它一致)


def _pct(x):
    return f'{x * 100:.1f}%'


def build_panel(a):
    """把一次推荐结果变成屏幕上要显示的行: [[kind, text], ...]。
    kind: title 标题 / best 推荐 / row 候选卡 / head 小标题 / top 榜单项 / dim 说明。"""
    if 'error' in a:
        return [['title', '海克斯顾问'], ['dim', '推荐计算失败']]
    hero, wr = a.get('hero'), a.get('winrate')
    head = [hero or '未识别英雄']
    if wr and wr.get('tier'):
        head.append(TIER_TEXT.get(wr['tier'], wr['tier']))
    head.append(f"Lv{a.get('lv')}")
    lines = [['title', ' · '.join(head)]]
    if a.get('pick'):
        why = next((c['label'] for c in a['cards'] if c['name'] == a['pick']), '')
        lines.append(['best', f"套路推荐「{a['pick']}」({why})"])
    if not wr:
        for c in a.get('candidates', []):
            lines.append(['row', c['name']])
        lines.append(['dim', '没有这个英雄的胜率数据' if hero else '没能识别出你的英雄'])
        return lines
    best = next((r for r in wr['rows'] if r['id'] == wr['best']), None)
    if best and not a.get('pick'):
        lines.append(['best', f"胜率最高「{best['name']}」{_pct(best['stat']['wr'])}"])
    for r in wr['rows']:
        mark = '▶' if r['id'] == wr['best'] else '　'
        name = r['name'] or '?'
        if not r['stat']:
            txt = f'{mark}{name}  无数据'
        else:
            rank=r.get('rankInTier')
            position=f"#{rank}/{r['tierTotal']}" if rank is not None else '—'
            flag=' ! 低样本' if r['stat']['low'] else ' ★' if rank is not None and rank<=TOP_N else ''
            txt=f"{mark}{name}  {position}{flag}  {_pct(r['stat']['wr'])}"
            if r['stat'].get('delta') is not None:txt+=f"  {r['stat']['delta'] * 100:+.1f}"
        lines.append(['row', txt])
    cand = {r['id'] for r in wr['rows']}
    lines.append(['head', f'{hero}各档胜率最高'])
    order = ['silver', 'gold', 'prismatic']
    if wr.get('tier') in order:
        order.remove(wr['tier'])
        order.insert(0, wr['tier'])
    for t in order:
        items = wr['top'].get(t, [])[:TOP_N]
        if not items:
            continue
        lines.append(['head', TIER_TEXT[t]])
        for x in items:
            lines.append(['top', f"{x.get('rank','—')} {x['name']}  {_pct(x['wr'])}" + ('  ◀本次候选' if x['id'] in cand else '')])
    lines.append(['dim', f"国服 {wr.get('patch', '')} 持有胜率; 数字为相对该英雄平均的百分点, #为本档排名"])
    return lines


def build_marks(a):
    """要在卡片旁边标出来的: 候选卡进了「它所在那一档的胜率前 TOP_N」才标 (样本少的不标)。
    返回 [{'slot': 1..3, 'text': ...}]; slot 是卡位 (1=左, 2=中, 3=右), 用 a['slots'] 对回卡位。"""
    wr = a.get('winrate')
    if not wr:
        return []
    by_name = {r['name']: r for r in wr['rows']}
    marks = []
    for k, names in enumerate(a.get('slots', [])):
        r = by_name.get(names[0]) if names else None
        if not r or not r['stat'] or r['stat']['low'] or r['rankInTier'] is None or r['rankInTier'] > TOP_N:
            continue
        marks.append({'slot': k + 1, 'text': f"★ {TIER_TEXT.get(r['tier'], '')}胜率第{r['rankInTier']}  {_pct(r['stat']['wr'])}"})
    return marks


def build_base_panel(a):
    """整局常驻的面板: 这个英雄银/金/棱彩各档胜率最高的前 TOP_N 个 (没有弹窗时看这个)。"""
    wr, hero = a.get('winrate'), a.get('hero') or '?'
    lines = [['title', f'{hero} · 本局各档胜率最高']]
    for t in ('silver', 'gold', 'prismatic'):
        items = (wr or {}).get('top', {}).get(t, [])[:TOP_N]
        if not items:
            continue
        lines.append(['head', TIER_TEXT[t]])
        for i, x in enumerate(items, 1):
            lines.append(['top', f"{i} {x['name']}  {_pct(x['wr'])}"])
    lines.append(['dim', f"国服 {(wr or {}).get('patch', '')} 持有胜率; 选海克斯时这里会换成本次候选的对比"])
    return lines


def show(a):
    head = f"[{a['gt']}s Lv{a.get('lv')}]"
    if 'error' in a:
        return f"{head} 推荐计算失败: {a['error']}"
    cands = ' | '.join(c['name'] + ('' if c['id'] else '(没查到)') for c in a['candidates'])
    if a.get('hero') is None:
        return f'{head} 候选: {cands}  → 没能识别出你的英雄, 无法推荐'
    if not a.get('playsForHero') and not (a.get('winrate') and a['winrate'].get('best')):
        return f"{head} 候选: {cands}  → 套路库和胜率库里都没有「{a['hero']}」的可用数据, 不推荐"
    held = ('  已拿: ' + '、'.join(a['held'])) if a['held'] else ''
    if a['pick']:
        why = next((c['label'] for c in a['cards'] if c['name'] == a['pick']), '')
        return f"{head} {a['hero']}  候选: {cands}  → 推荐「{a['pick']}」({why}){held}"
    wr = a.get('winrate')
    if wr and wr.get('best'):
        b = next(r for r in wr['rows'] if r['id'] == wr['best'])
        return f"{head} {a['hero']}  候选: {cands}  → 没有匹配的套路; 按持有胜率最高: 「{b['name']}」{b['stat']['wr'] * 100:.1f}%{held}"
    return f"{head} {a['hero']}  候选: {cands}  → 没有匹配的套路, 不硬凑{held}"


class ChoicePublisher:
    """Export the same popup detector; liveness never means selection completed."""
    def __init__(self):
        self.state, self.written, self.count = None, 0.0, None
        self.last_slots = []
        self.headliner=None
        self.changed_at = None

    def observe(self, state, row, now):
        slots=observed_slots(row)
        if row.get('page_visible') is True:state=OPEN
        rerolled = row.get('reroll_slots') or ()
        same_page = self.state==state==OPEN and len(self.last_slots)==len(slots)
        if not same_page:
            self.changed_at = None
        if row.get('edges_only') and same_page:
            slots = [[] if i in rerolled else old for i, old in enumerate(self.last_slots)]
        # Send an exposed new card before the heartbeat so a match tag follows
        # a reroll on the same observation as the recommendation.
        slot_changed = state == OPEN and any(len(new) == 1 and new != old
                                             for new,old in zip(slots,self.last_slots))
        replaced = same_page and row.get('fast_complete') and any(
            len(old)==len(new)==1 and old!=new for old,new in zip(self.last_slots,slots))
        if rerolled or replaced:
            self.changed_at = row.get('captured_at', row.get('t', now))
        self.last_slots=slots
        context=row.get('headliner')
        if (state != self.state or len(slots)!=self.count or context!=self.headliner
                or rerolled or slot_changed or now-self.written >= (2 if state==OPEN else 5)):
            self.state,self.written,self.count=state,now,len(slots)
            self.headliner=context
            return {'event':'choice_state','state':state,'ts':now,
                    'gt':row.get('gt'),'lv':row.get('lv'),
                    'slots':slots,'headliner':context,'offerChangedAt':self.changed_at}
        return None


class ObservedOffers:
    """Request statistics only for identities confirmed by the native detector."""
    def __init__(self, advise, on_close=None):
        self.advise = advise
        self.on_close = on_close
        self.scope = None
        self.last = None

    def reset(self):
        if self.on_close:
            self.on_close()
        self.last = self.scope = None

    def feed(self, row, revision=None):
        offer = row.get('offerId')
        slots = row.get('visible_slots') or []
        if row.get('state') != OPEN or row.get('choiceKind') == 'stat_shard':
            self.reset()
            return None
        scope = (offer, row.get('champion'), revision)
        if scope != self.scope:
            self.reset()
            self.scope = scope
        if not offer or len(slots) not in (3, 4) or not any(slots):
            return None
        names = tuple(tuple(slot) for slot in slots)
        if self.last is not None:
            # A tooltip only removes identities. The existing rows can be
            # masked and later restored without another statistics lookup.
            if (len(names) == len(self.last)
                    and all(not new or new == old for old, new in zip(self.last, names))):
                return None
        stamp = row.get('captured_at', row['t'])
        result = self.advise({
            'gt': row['gt'], 'lv': row.get('lv'), 'slots': slots, 'capturedAt': stamp, 'offerScope': scope,
        })
        if not result or 'error' in result or result.get('heroId') is None:
            return None
        self.last = names
        return dict(result, offerId=offer, slots=slots, capturedAt=stamp,
                    headliner=row.get('headliner'), choiceReason=row.get('choiceReason'))


class CompleteLineReader:
    """Binary complete-line JSONL cursor mirroring `overlay_policy.JsonTail`.

    Never consumes an unterminated trailing line until `\\n` is written, and counts & skips
    corrupt complete lines instead of letting `json.loads` crash the advisor process.
    """

    def __init__(self, path, *, start_at_end=False):
        self.path = path
        self.pos = os.path.getsize(path) if (start_at_end and os.path.exists(path)) else 0
        self.bad_lines = 0

    def read_records(self, *, allow_unterminated_eof=False):
        records = []
        try:
            size = os.path.getsize(self.path)
            if size < self.pos:
                self.pos = 0
            if size == self.pos:
                return records
            with open(self.path, 'rb') as stream:
                stream.seek(self.pos)
                while True:
                    line = stream.readline()
                    if not line:
                        break
                    if not line.endswith(b'\n'):
                        if not allow_unterminated_eof:
                            break
                        self.pos = stream.tell()
                    else:
                        self.pos = stream.tell()
                    if not line.strip():
                        continue
                    try:
                        value = json.loads(line.decode('utf-8'))
                        if isinstance(value, dict):
                            records.append(value)
                        else:
                            self.bad_lines += 1
                    except (ValueError, UnicodeError):
                        self.bad_lines += 1
                        continue
        except OSError:
            return records
        return records


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--replay', action='store_true')
    a = ap.parse_args()
    worker = OfferWorker()
    advise = make_advise_fn(worker)
    adv = Advisor(advise)
    publisher = ChoicePublisher()
    observations = ObservedOffers(advise, worker.close)
    native = False
    active_offer_until = 0.
    from data_snapshot import resolve, revision, period_revision

    def write(obj):
        with open(ADVICE, 'a', encoding='utf-8') as g:
            g.write(json.dumps(obj, ensure_ascii=False) + '\n')

    reader = CompleteLineReader(LOG, start_at_end=not a.replay)
    if not a.replay:
        print('实时顾问已启动, 等待弹窗...', flush=True)

    with closing(worker):
        while not os.path.exists(STOP):
            METRICS.flush()
            prev_bad = reader.bad_lines
            rows = reader.read_records(allow_unterminated_eof=bool(a.replay))
            if reader.bad_lines > prev_bad:
                METRICS.count('advisor_bad_json_line', reader.bad_lines - prev_bad)
            if not rows:
                if a.replay:
                    break
                if worker.process is not None and time.monotonic() >= active_offer_until:
                    worker.close()
                time.sleep(.025 if time.monotonic() < active_offer_until else .1)
                continue
            for row in rows:
                if os.path.exists(STOP):
                    break
                if row.get('event') == 'choice_observation':
                    native = True
                    if not a.replay and time.time() - row['t'] > 3:
                        continue
                    active_offer_until = time.monotonic()+3. if row.get('state') == OPEN else 0.
                    snapshot = resolve()[3]
                    try:
                        result = observations.feed(row, (revision(), period_revision(snapshot.get('patch'))))
                    except (OSError, ValueError, subprocess.SubprocessError):
                        METRICS.count('observed_offer_query_failed')
                        result = None
                    if result:
                        write(result)
                    continue
                if row.get('event') == 'headliner':
                    write(dict(row,ts=time.time()))
                    continue
                if row.get('event') == 'game_end':
                    observations.reset()
                    active_offer_until = 0.
                    write({'event': 'game_end', 'ts': time.time()})
                    adv.reset()
                    publisher=ChoicePublisher()
                    continue
                if native or not a.replay:
                    continue
                # Export the existing detector's state, including a cheap liveness
                # heartbeat. Publish visual replacement before calculating statistics.
                native_open = row.get('page_visible') is True
                if native_open:
                    notice = publisher.observe(OPEN,row,time.time())
                    if notice:
                        write(notice)
                        # The exact read can overtake a prior partial vote for the
                        # same names. Publish fresh statistics after the cutoff.
                        if row.get('fast_complete') and notice['offerChangedAt'] is not None:
                            captured = row.get('captured_at', row.get('t', 0))
                            if notice['offerChangedAt'] == captured:
                                adv.last_key = None
                res = adv.feed(row)
                if not native_open:
                    notice = publisher.observe(adv.sm.state,row,time.time())
                    if notice: write(notice)
                if res:
                    res['headliner']=row.get('headliner')
                    res['choiceReason']=row.get('choiceReason')
                    print(show(res), flush=True)
                    res['panel'] = build_panel(res)
                    res['marks'] = build_marks(res)
                    write(res)
                if adv.closed:
                    adv.closed = False
                    write({'event': 'close', 'ts': time.time()})
            if a.replay:
                break


if __name__ == '__main__':
    main()
