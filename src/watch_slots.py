# 整局主题和当前选卡窗口独立识别；只在原生边框出现后才读取卡名。
# 死亡和升级用作触发旁证；不硬要求升到节点以后再死亡，避免漏掉复活后升级的卡页。
# 进程内完成, 不存图, 不弹窗, 不启动子进程。停止: 在 out 目录创建名为 STOP 的文件。
import sys, os, json, time, ssl, urllib.request, mss,ctypes
try:ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:pass
from perf_runtime import configure_threads,Metrics,HEAVY_WORK
configure_threads()
from PIL import Image
from region_ocr import band_box
from ocr_cards import ordinary_ids, refresh_catalog
from card_reader import CardReader,covered_title_slots
from button import ButtonDetector, button_box, button_state, cv2
from slots import slot_of
from popup_state import PopupStateMachine
from scan_gate import ScanGate,ScanWindow,NODES
from scan_flow import ChoiceObservation,NameSchedule,intersects,page_frames,title_region
from win_overlay import (_window_pid, choice_visibility_occlusions, find_game, foreground_target,
                         passive_choice_target, visible_panel_rects)
from concurrent.futures import ThreadPoolExecutor
from match_headliner import MatchHeadliner,read_announcements,kda_reward_visible
from data_update import installed_game_build

CTX = ssl._create_unverified_context()
_LOCAL_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPSHandler(context=CTX),
)
from runtime_paths import OUT as _OUT
BASE = str(_OUT)
OUT = BASE + '/slot-log.jsonl'
STATES_PATH = BASE + '/states.jsonl'
STOP = BASE + '/STOP'
END = time.time() + 12 * 3600   # 原来写死 2 小时, 到点自己退出 (11-14 19:2x 就因此停了); 现在 12 小时, 随时可用 out/STOP 停止
det = ButtonDetector()
LIVE_EVERY = 1.0   # 游戏接口 2999 的查询间隔 (秒)
METRICS=Metrics('detection')
reader=CardReader(METRICS)
HEARTBEAT = 5.0    # 空闲时的心跳间隔 (秒)


def should_hibernate_watch(state):
    """Hibernate all mss screen capture, OpenCV scanning, and OCR outside Hextech ARAM (KIWI)."""
    return not isinstance(state, dict) or state.get('gameMode') != 'KIWI'


def _player_identities(player):
    """Case-insensitive public identity set for safe local 2999 activePlayer matching."""
    if not isinstance(player, dict):
        return set()
    ids = set()
    for key in ('riotId', 'summonerName'):
        val = player.get(key)
        if isinstance(val, str) and val.strip():
            ids.add(val.strip().casefold())
    gn, tl = player.get('riotIdGameName'), player.get('riotIdTagLine')
    if isinstance(gn, str) and isinstance(tl, str) and gn.strip() and tl.strip():
        ids.add(f'{gn.strip()}#{tl.strip()}'.casefold())
    return ids


def live():
    try:
        with _LOCAL_OPENER.open('https://127.0.0.1:2999/liveclientdata/allgamedata', timeout=.35) as r:
            g = json.loads(r.read().decode('utf-8'))
    except Exception:
        return None
    if not isinstance(g, dict):
        return None
    ap = g.get('activePlayer')
    all_players = g.get('allPlayers')
    game_data = g.get('gameData')
    if not isinstance(ap, dict) or not isinstance(all_players, list) or not isinstance(game_data, dict):
        return None
    ap_ids = _player_identities(ap)
    if not ap_ids:
        return None
    me = next((p for p in all_players if isinstance(p, dict) and (_player_identities(p) & ap_ids)), None)
    if not me:
        return None
    try:
        return {
            'gt': round(game_data['gameTime']),
            'lv': me['level'],
            'dead': me['isDead'],
            'resp': round(me['respawnTimer'], 1),
            'gameMode': game_data.get('gameMode'),
            'champion': me.get('rawChampionName') or me.get('championName'),
        }
    except (KeyError, TypeError, ValueError):
        return None


def read_latest_state_record(path=STATES_PATH, *, tail_bytes=16384):
    """Read the last valid JSON object from `states.jsonl` via bounded tail seek."""
    try:
        size = os.path.getsize(path)
        if size <= 0:
            return None
        offset = max(0, size - max(1024, int(tail_bytes)))
        with open(path, 'rb') as f:
            if offset > 0:
                f.seek(offset)
            chunk = f.read()
    except OSError:
        return None
    lines = chunk.splitlines()
    if offset > 0 and lines:
        lines = lines[1:]
    for raw in reversed(lines):
        raw = raw.strip()
        if not raw:
            continue
        try:
            rec = json.loads(raw)
        except (ValueError, UnicodeError):
            continue
        if isinstance(rec, dict):
            return rec
    return None


def should_skip_live_poll(state_rec, now, *, max_age=15.0):
    """Skip 127.0.0.1:2999 polling while `states.jsonl` freshly confirms non-KIWI or out-of-match state."""
    if not isinstance(state_rec, dict):
        return False
    wall = state_rec.get('wall')
    if not isinstance(wall, (int, float)) or isinstance(wall, bool):
        return False
    if now - float(wall) > max_age or float(wall) - now > 5.0:
        return False
    mode = state_rec.get('gameMode')
    if mode == 'KIWI':
        return False
    st_kind = state_rec.get('state')
    if st_kind in ('offline', 'champ_select', 'loading', 'waiting'):
        return True
    if st_kind in ('in_game', 'death') and (mode not in (None, '', 'KIWI') or state_rec.get('queueId') in (420, 440)):
        return True
    return False


def log(rec):
    with open(OUT, 'a', encoding='utf-8') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')


def publish_names(now, names=None, kind=None, *, confirmed_close=False):
    notice = observation.emit(now, names, kind)
    if notice:
        if notice['state'] == 'NONE' and confirmed_close:
            notice['confirmedClose'] = True
        log({**(st or {}), 'choiceReason':choice_reason, **notice})

def publish_unreadable(now, reason):
    gate.interrupt()
    notice = observation.temporarily_unreadable(now)
    if notice:
        log({**(st or {}), 'choiceReason':choice_reason, 'sourceUnavailable':True,
             'sourceUnavailableReason':reason, **notice})


gate, sm = ScanGate(), PopupStateMachine()
match=MatchHeadliner()
headliner_pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='headliner')
opening_job=None
generation=0
published=None
names_schedule=NameSchedule()
observation=ChoiceObservation()
scan_window = ScanWindow(find_game, _window_pid, passive_choice_target)
next_passive_check = 0.
st, st_t, in_game = None, 0.0, False
next_capture, next_probe, last_ocr_t, last_hb, last_mode = 0.0, 0.0, None, 0.0, 'idle'
last_miss = 0.0
last_live_success=0.
last_page_probe=None
foreground_game=False
frames=[]
choice_reason=None
stats = {'ticks': 0, 'ocr': 0, 'probes': 0, 'heartbeats': 0}
with mss.MSS() as sct:
    mon = sct.monitors[1]
    W, H = mon['width'], mon['height']
    view_left,view_top=mon['left'],mon['top']
    bbox = button_box(W, H, mon['left'], mon['top'])
    nbox = band_box(W, H, mon['left'], mon['top'])
    F = max(1.0, 2.0 * 1080.0 / H)   # 名字行放大倍数: 相当于 1080p 下放大 2 倍 (离线验证过的设置)

    def read_button():
        with METRICS.span('button_probe'):
            s = sct.grab(bbox)
            crop = Image.frombytes('RGB', s.size, s.bgra, 'raw', 'BGRX')
            return crop, round(det.similarity(crop), 2)

    def title_covers():
        opaque = visible_panel_rects(include_decoration=False)
        return {i for i, frame in enumerate(frames) if any(
            intersects(title_region(frame, nbox['height'], left=view_left, top=nbox['top']), window)
            for window in opaque)}

    def title_band():
        with METRICS.span('name_band_capture'):
            shot = sct.grab(nbox)
            return Image.frombytes('RGB', shot.size, shot.bgra, 'raw', 'BGRX')

    while time.time() < END and not os.path.exists(STOP):
        try:
            METRICS.flush()
            now = time.time()
            stats['ticks'] += 1
            if not HEAVY_WORK.allow():
                reader.clear()
                names_schedule.clear()
                publish_unreadable(now, 'low-commit')
                METRICS.count('scan_deferred_low_commit')
                time.sleep(.5)
                continue
            live_every=.5 if st and st['lv'] in (2,6,10,14) else LIVE_EVERY
            if st is None or should_hibernate_watch(st):
                state_rec = read_latest_state_record(STATES_PATH)
                if should_skip_live_poll(state_rec, now):
                    # Ranked (420/440), non-KIWI, or idle lobby confirmed by states.jsonl:
                    # 0 HTTP requests to 2999, 0 mss grabs, 0 OpenCV, 0 OCR.
                    if st is not None:
                        st = None
                    scan_window.clear()
                    reader.clear()
                    names_schedule.clear()
                    frames = []
                    publish_names(now)
                    if in_game:
                        log({'t': round(now, 2), 'event': 'game_end'})
                        match.clear()
                        published = None
                        in_game, gate, sm, next_capture, next_probe, last_ocr_t, last_mode = False, ScanGate(), PopupStateMachine(), 0.0, 0.0, None, 'idle'
                    time.sleep(.5)
                    continue
            if st is None or now - st_t >= live_every:
                with METRICS.span('game_api'):
                    fresh=live();st_t=now
                    if fresh is not None:st=fresh;last_live_success=now
                    elif now-last_live_success>2.5:st=None
                if st is not None:
                    in_game = True
                    if gate.observe(now,st['lv'],st['dead']):
                        next_probe=0.
                        last_page_probe=None
            if st is None:
                scan_window.clear()
                reader.clear()
                names_schedule.clear()
                publish_names(now)
                if in_game:
                    log({'t': round(now, 2), 'event': 'game_end'})
                    match.clear()
                    published=None
                    frames=[]
                    in_game, gate, sm, next_capture, next_probe, last_ocr_t, last_mode = False, ScanGate(), PopupStateMachine(), 0.0, 0.0, None, 'idle'
                time.sleep(.5)
                continue
            if should_hibernate_watch(st):
                # Ranked (420/440) & non-KIWI hard guarantee: zero mss grabs, zero OpenCV, zero OCR.
                scan_window.clear()
                reader.clear()
                names_schedule.clear()
                frames = []
                publish_names(now)
                time.sleep(.5)
                continue
            front = foreground_target()
            focused = bool(front and front[2] == 'game')
            if focused and not foreground_game:
                next_probe = next_capture = 0.
                last_page_probe = None
            foreground_game = focused
            if not front or front[2] != 'game':
                if now < next_passive_check:
                    time.sleep(.04)
                    continue
                next_passive_check = now + (.12 if gate.open else .35)
            target = scan_window.resolve(front, now)
            if not target:
                # Alt+Tab or a transient Z-order failure is not a native close.
                # Return through the rail probe and compare freshly captured titles.
                publish_unreadable(now, 'capture-owner-unavailable')
                next_probe = next_capture = 0.
                last_page_probe = None
                time.sleep(.12)
                continue
            rect=target[1]
            if match.observe_game((target[0],st['champion'],st['gameMode']),st['gt']):
                publish_names(now)
                if published is not None:log({'t':now,'event':'game_end'})
                generation+=1
                match.use_build(installed_game_build())
                published=None
                frames=[]
                gate,sm=ScanGate(),PopupStateMachine()
                gate.observe(now,st['lv'],st['dead'])
                reader.clear();names_schedule.clear();next_probe=0.
                last_page_probe = None
            if should_hibernate_watch(st):
                publish_names(now)
                time.sleep(.5)
                continue
            if opening_job and opening_job[1].done():
                job_generation,future=opening_job
                opening_job=None
                try:
                    if job_generation==generation:
                        match.observe_text(future.result())
                        if match.last_text and match.source!='native_text':match.next_probe=now+.15
                except (OSError,ValueError,RuntimeError,MemoryError):
                    METRICS.count('announcement_unreadable')
            early=st['gt']<=90
            if (match.build in match.catalog['reviewedBuilds'] and match.source not in ('native_text','native_badge')
                    and opening_job is None and now>=match.next_probe and (early or (gate.open and not gate.hidden))):
                opening_job=(generation,headliner_pool.submit(read_announcements,target,scan_window.pid))
                match.next_probe=now+(2.5 if early else 12.)
            context=match.as_event()
            if context!=published:
                gate.nodes=(*NODES,*match.rules.get('extraNodes',[]))
                log({'t':now,'event':'headliner','headliner':context,'gt':st['gt'],'build':match.build})
                published=context
            st['headliner']=context
            if (view_left,view_top,W,H)!=(rect[0],rect[1],rect[2]-rect[0],rect[3]-rect[1]):
                publish_unreadable(now, 'capture-bounds-changed')
                view_left,view_top,W,H=rect[0],rect[1],rect[2]-rect[0],rect[3]-rect[1]
                frames=[]
                bbox=button_box(W,H,view_left,view_top);nbox=band_box(W,H,view_left,view_top)
                F=max(1.0,2.0*1080.0/H)
                reader.clear();names_schedule.clear();next_probe=next_capture=0.
                last_page_probe = None
            if st['lv']<min(gate.nodes):
                publish_names(now)
                if now - last_hb >= HEARTBEAT:
                    last_hb = now
                    log({'t':round(now,3),**st,'sim':0,'s1':[],'s2':[],'s3':[],'m':'idle','page_visible':False})
                time.sleep(.2)
                continue
            if now>=next_probe:
                was_open=gate.open
                stats['probes'] += 1
                button_crop, sim = read_button()
                gate.probe(now, sim)
                with METRICS.span('native_page_probe'):
                    # A low-rate edge-only fallback survives a missed/dim button;
                    # unlike the old fallback, it never runs OCR over gameplay.
                    check_page=gate.frames_due(now,last_page_probe)
                    preferred=match.rules.get('choices',len(frames) or 3)
                    detected = []
                    if check_page:
                        occlusions, tails = choice_visibility_occlusions()
                        detected = page_frames(sct, rect, preferred, occlusions,
                                               active_count=len(frames) if was_open else None,
                                               tail_occlusions=tails, button_visible=sim>=.87)
                    visible=bool(detected)
                    page_changed=visible and (detected!=frames or not was_open)
                    if page_changed:
                        frames=detected
                        choice_reason=None
                        if kda_reward_visible(sct,rect,frames):
                            match.observe_kda_reward()
                            choice_reason='kda_bonus'
                        st['headliner']=match.as_event()
                        nbox=band_box(W,H,view_left,view_top,frames)
                        reader.clear();names_schedule.clear();next_capture=0.
                    if visible and (page_changed or now-last_hb>=HEARTBEAT):
                        # Rail evidence stays live even when OCR is skipped or a panel covers all titles.
                        last_hb=now
                        log({'t':now,**st,'sim':sim,'page_visible':True,'edges_only':True,'slotCount':len(frames),'choiceReason':choice_reason})
                    if check_page:last_page_probe=now
                # A recent match can wake the detector. Only the current
                # crop can establish disappearance; do not time the fade twice.
                opener = sim >= gate.bright
                suspended = None
                if was_open and not visible:
                    opener = None
                    if foreground_target() != target:
                        suspended = 'foreground-changed-during-probe'
                    elif ctypes.windll.user32.GetAsyncKeyState(0x09) & 0x8000:
                        suspended = 'scoreboard'
                    else:
                        opener = button_state(button_crop, sim)
                        if opener is True:
                            suspended = 'choice-button-visible'
                        elif opener is None:
                            suspended = 'choice-button-obscured'
                confirmed = gate.page(now, visible, button=opener)
                if suspended:
                    publish_unreadable(now, suspended)
                next_probe=now+gate.probe_every(now)
                if not gate.open:
                    publish_names(now, confirmed_close=confirmed)
                    reader.clear();names_schedule.clear();sm=PopupStateMachine()
                    if was_open or now-last_hb>=HEARTBEAT:
                        last_hb=now
                        log({'t':round(now,3),**st,'sim':sim,'s1':[],'s2':[],'s3':[],'m':gate.mode(now),'page_visible':False})
                elif not was_open:
                    names_schedule.clear();next_capture=0.
                if gate.open and page_changed and frames:
                    publish_names(now, [None]*len(frames), observation.kind)
            mode=gate.mode(now)
            if gate.hidden:
                time.sleep(.04)
                continue
            if not gate.open:
                time.sleep(min(.15, max(0., next_probe-time.time())))
                continue
            if now >= next_capture:
                # The recommendation rim is transparent over native titles.
                assistant_covered=title_covers()
                if len(assistant_covered)==len(frames):
                    publish_names(now, [None]*len(frames), observation.kind)
                    next_capture=now+.08
                    time.sleep(.04)
                    continue
                band = title_band()
                captured_at=round(time.time(),3)
                offset=nbox['left']-view_left
                covered={slot-1 for slot in covered_title_slots(band,frames,offset)}
                covered.update(assistant_covered)
                reroll_slots=names_schedule.observe_titles(band,frames,offset,covered)
                publish_names(captured_at, names_schedule.visible_names, observation.kind)
                if reroll_slots:
                    reader.clear()
                    log({'t':captured_at,**st,'sim':sim,'page_visible':True,'edges_only':True,'captured_at':captured_at,
                         'slotCount':len(frames),'choiceReason':choice_reason,'reroll_slots':reroll_slots})
                # Unchanged, fully verified stat shards have no advice. Keep
                # checking title shapes for replacement without repeating OCR.
                stable_shards = (observation.kind=='stat_shard' and names_schedule.complete
                                 and all(names_schedule.visible_names))
                if stable_shards or not names_schedule.due(band,now):
                    next_capture=now+.08
                    time.sleep(.04)
                    continue
                stats['ocr']+=1
                if assistant_covered:
                    band=band.copy()
                    for index in assistant_covered:
                        x,_,width,_=frames[index]
                        band.paste((0,0,0),(x-offset,0,x-offset+width,band.height))
                recognized_start=time.perf_counter()
                with METRICS.span('recognition_total'):
                    hits,lines,lines2=reader.read(band,F,mode,nbox['left'],view_left,W,frames)
                recognition_seconds=time.perf_counter()-recognized_start
                # OCR may run across a reroll, tooltip or focus change. Only
                # publish results that still match the currently visible glyphs.
                still_target = foreground_target()
                if not scan_window.still_visible(target, still_target):
                    publish_unreadable(time.time(), 'capture-owner-changed-during-ocr')
                    next_capture = next_probe = 0.
                    continue
                current_band = title_band()
                current_covered = title_covers()
                current_covered.update(i-1 for i in covered_title_slots(current_band, frames, offset))
                if not names_schedule.still_current(current_band, frames, offset, current_covered):
                    reader.clear()
                    names_schedule.observe_titles(current_band, frames, offset, current_covered)
                    publish_names(time.time(), names_schedule.visible_names, observation.kind)
                    names_schedule.key = None
                    names_schedule.streak = 0
                    names_schedule.next = next_capture = 0.
                    METRICS.count('ocr_superseded')
                    continue
                # Keep a bounded ring of failure evidence, never one new file per scan.
                if (mode in ('scan','burst') and not reader.shard_slots
                        and len({h['name'] for h in hits})<len(frames) and now-last_miss>5):
                    last_miss=now
                    stem=BASE+'/scan-miss-%02d' % (stats['ocr']%8)
                    try:
                        band.save(stem+'.png')
                        with open(stem+'.json','w',encoding='utf-8') as stream:
                            json.dump({'ts':now,'lv':st['lv'],'mode':mode,'F':F,
                                'slotCount':len(frames),'hits':[h['name'] for h in hits],
                                'lines':[line['text'] for line in lines],
                                'lines2':[line['text'] for line in lines2]},stream,ensure_ascii=False)
                    except OSError:pass
                refresh_catalog()
                slots = [[] for _ in frames]
                exact_slots=set()
                for h in hits:
                    index=slot_of(offset+h['x'],W,frames)-1
                    if index in covered:
                        continue
                    slots[index].append(h['name'])
                    if h.get('score',0)>=.99999:
                        exact_slots.add(index)
                complete=len(hits)==len(frames) and all(len(slot)==1 for slot in slots)
                exact=complete and len(exact_slots)==len(slots)
                choice_kind=observation.kind
                shard_names=reader.shard_slots
                if shard_names:
                    choice_kind='stat_shard'
                    slots=[[name] if name and i not in covered else [] for i, name in enumerate(shard_names)]
                    exact_slots={i for i, slot in enumerate(slots) if slot}
                    complete=exact=len(exact_slots)==len(slots)
                elif observation.kind=='stat_shard':
                    if exact and all(h['id'] in ordinary_ids for h in hits):
                        choice_kind=None
                    else:
                        slots=[[] for _ in frames]
                        exact_slots.clear()
                        complete=exact=False
                if choice_kind!=observation.kind:
                    names_schedule.forget_identities()
                if exact and choice_kind!='stat_shard':
                    match.observe_choices(len(frames),st['lv'],st['gt'],[h['id'] for h in hits if h['id'] in ordinary_ids])
                    st['headliner']=match.as_event()
                names_schedule.recognized(time.time(),complete,recognition_seconds,
                                          tuple(tuple(slot) for slot in slots),exact,
                                          verified_slots={i for i in exact_slots if len(slots[i])==1})
                if choice_kind == 'stat_shard':
                    gate.ordinary_seen = False
                elif any(h['id'] in ordinary_ids and h['name'] in names_schedule.visible_names for h in hits):
                    gate.ordinary_seen = True
                publish_names(captured_at, names_schedule.visible_names, choice_kind)
                if choice_kind=='stat_shard':
                    next_capture=time.time()+.08
                    continue
                dt = 1.0 if last_ocr_t is None else min(max(now - last_ocr_t, 0.0), 2.0)
                last_ocr_t = now
                sm.update([{'id': h['id'], 'name': h['name']} for h in hits], sim, level=st['lv'], dt=dt)
                gate.after(now, sm.state)
                last_hb=now
                log({'t':round(now,3),**st,'sim':sim,'slotCount':len(slots),'choiceReason':choice_reason,
                     **{f's{i}':names for i,names in enumerate(slots,1)},'m':mode,
                     'page_visible':True,'fast_complete':exact,'captured_at':captured_at,
                     'recognized_at':round(time.time(),3),'ocr_ms':round(recognition_seconds*1000,2)})
                next_capture=captured_at+.08
            time.sleep(.04)
        except mss.exception.ScreenShotError:
            publish_unreadable(time.time(), 'capture-failed')
            next_probe = next_capture = 0.
            time.sleep(.12)
        except (MemoryError,cv2.error) as error:
            if isinstance(error,cv2.error) and getattr(error,'code',None)!=-4:raise
            # A failed allocation is not evidence that a choice closed. Keep
            # the offer pending and restart the absence checks after recovery.
            reader.clear()
            names_schedule.clear()
            publish_unreadable(time.time(), 'capture-allocation-deferred')
            METRICS.count('allocation_failure_deferred')
            time.sleep(2)
publish_names(time.time())
log({'t': round(time.time(), 2), 'event': 'stopped', **stats})
headliner_pool.shutdown(wait=False,cancel_futures=True)
