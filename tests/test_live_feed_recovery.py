"""Offline feed failures must not stop the watcher or mask the next draft."""
import ast
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, MagicMock, call, patch

import game_states as gs
import live_advisor as advisor
import live_feed


def detector():
    # Load only the request function. The module body starts a real screen capture.
    path = Path(gs.__file__).with_name('watch_slots.py')
    tree = ast.parse(path.read_text(encoding='utf-8'))
    body = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name == 'live')
            or (isinstance(n, ast.ImportFrom) and n.module == 'game_states')]
    scope = {'live_feed': live_feed}
    exec(compile(ast.Module(body=body, type_ignores=[]), str(path), 'exec'), scope)
    return scope['live']


class LiveFeedRecovery(unittest.TestCase):
    def setUp(self):
        self.player = dict(riotId='local', level=3, championName='Smolder', isDead=False, respawnTimer=0)
        self.raw = dict(activePlayer=dict(riotId='local'), allPlayers=[self.player],
                        gameData=dict(gameMode='KIWI', gameTime=10.3))

    def test_error_payload_reopens_draft_on_same_tick(self):
        draft = dict(state=gs.CHAMP_SELECT, source='fixture', heroId=1, hero='A')
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(gs._pt_cache, {'phase': None, 'log_phase': None}), \
                patch.object(gs, 'champ_select_payload', side_effect=[None, draft]), \
                patch.object(gs, 'fetch', side_effect=[self.raw, dict(errorCode='NOT_READY')]), \
                patch.object(gs, '_refresh_champions'):
            out = Path(folder) / 'state.jsonl'
            gs.run(str(out), interval=0, max_ticks=2)
            events = [json.loads(line)['state'] for line in out.read_text(encoding='utf-8').splitlines()]
            self.assertEqual(events, [gs.IN_GAME, gs.CHAMP_SELECT])

    def test_slow_discovery_still_allows_fast_log_polls_before_retry(self):
        # Preserve v0.1.122 R2 WeGame WMI backoff (10s after 1 empty probe) while
        # verifying fast 0.4s log polls do not re-trigger PowerShell during cooldown.
        for timed_out in (True, False):
            clock = [100.]

            def slow_discovery(*args, **kwargs):
                clock[0] += 5.
                if timed_out:
                    raise gs.subprocess.TimeoutExpired('fixture', 5)
                return Mock(stdout='')

            with self.subTest(timed_out=timed_out), \
                    patch.dict(gs._pt_cache, dict(pt=None, at=0., neg_at=0.), clear=True), \
                    patch.object(gs.time, 'time', side_effect=lambda: clock[0]), \
                    patch.object(gs, '_lcu_process_ids', return_value=(7,)), \
                    patch.object(gs.subprocess, 'run', side_effect=slow_discovery) as run:
                gs.lcu_port_token()
                for _ in range(4):
                    clock[0] += .4
                    gs.lcu_port_token()
                self.assertEqual(run.call_count, 1)
                clock[0] += 10.
                gs.lcu_port_token()
                self.assertEqual(run.call_count, 2)

    def test_local_request_and_recovery(self):
        live = detector()
        for raw in ({'errorCode':'NOT_READY'}, dict(self.raw, activePlayer={}),
                    dict(self.raw, allPlayers=[None]), dict(self.raw, gameData={}),
                    dict(self.raw, allPlayers=[dict(self.player, level=None)]), self.raw):
            with self.subTest(raw=raw), \
                    patch.object(gs.urllib.request, 'urlopen', side_effect=AssertionError('system proxy')), \
                    patch.object(gs._OPENER, 'open', side_effect=lambda *a,**k: io.BytesIO(json.dumps(raw).encode())) as local:
                status = live()
                if raw is self.raw:
                    self.assertEqual((status['lv'],status['champion']), (3,'Smolder'))
                    self.assertEqual(advisor.fetch_live(), raw)
                else:
                    self.assertIsNone(status)
                    if raw.get('activePlayer') != self.raw['activePlayer']:
                        self.assertIsNone(advisor.fetch_live())
                self.assertEqual(local.call_args.args[0], gs.URL)

    def test_failed_worker_cannot_delay_the_next_live_offer_for_twenty_seconds(self):
        worker = Mock()
        worker.query.return_value = None
        req = dict(offerScope=('one','Smolder',1),gt=10,lv=3,slots=[['A'],['B'],[]])
        with patch.object(advisor,'open',return_value=io.StringIO('{"heroes":[{"id":901,"name":"Smolder"}]}')), \
                patch.object(advisor,'fetch_live',return_value=self.raw), \
                patch.object(advisor.subprocess,'run',return_value=Mock(returncode=0, stdout=b'{}')) as retry:
            self.assertEqual(advisor.make_advise_fn(worker)(req)['heroId'], 901)
            self.assertLessEqual(retry.call_args.kwargs['timeout'], 2.)

    def test_nested_errors_cannot_crash_or_poison_the_next_read(self):
        live = detector()
        for bad in (dict(self.raw, gameData={'gameTime':10**400}),
                    dict(self.raw, gameData={'gameTime':float('nan')}),
                    dict(self.raw, gameData={'gameTime':1, 'gameMode':{}}),
                    dict(self.raw, activePlayer=[]), dict(self.raw, allPlayers={}),
                    dict(self.raw, activePlayer={'riotId':['not hashable']}),
                    *(dict(self.raw, allPlayers=[dict(self.player, **invalid)]) for invalid in
                      ({'championName':[]}, {'rawChampionName':42}, {'summonerName':{}},
                       {'isDead':'false'}, {'respawnTimer':float('inf')}, {'level':True}))):
            with self.subTest(data=bad), patch.object(gs, 'fetch', side_effect=[bad,self.raw]):
                self.assertIsNone(gs.sample_of(bad))
                self.assertIsNone(live())
                self.assertEqual(live()['lv'],3)

    def test_detector_rejects_conflicting_kiwi_data_like_the_state_worker(self):
        live = detector()
        for key in ('isSpectator','isCoopVsAI','isSpectating','isTutorial'):
            bad = dict(self.raw, **{key: True})
            with self.subTest(key=key), patch.object(gs, 'fetch', return_value=bad), \
                    patch.object(gs, '_refresh_champions'):
                self.assertIsNone(gs.sample_of(bad)['gameMode'])
                self.assertIsNone(live()['gameMode'])

    def test_unrelated_player_fields_cannot_remove_local_state_or_shift_loading_slots(self):
        live = detector()
        local = dict(self.player, team='ORDER')
        other = dict(riotId='other', level=3., isDead=0, respawnTimer='unknown',
                     rawChampionName=['broken'], championName={}, summonerName=[], team='CHAOS')
        for clock in (.05, 50.):
            raw = dict(self.raw, gameData=dict(gameMode='KIWI', gameTime=clock), allPlayers=[other,local])
            with self.subTest(clock=clock), patch.object(gs,'fetch',return_value=raw), \
                    patch.object(gs,'_refresh_champions'), \
                    patch.dict(gs.CHAMPS,{'Smolder':dict(zh='Smolder',id=901)}):
                state = gs.sample_of(raw)
                self.assertEqual((state['gameMode'],state['heroId'],state['level'],state['isDead']),
                                 ('KIWI',901,3,False))
                self.assertEqual(live()['champion'],'Smolder')
                if clock<1:
                    self.assertEqual(state['loadingRoster'],{'allies':[901],'enemies':[None]})
                raw['gameData']['isSpectating']=True
                self.assertIsNone(gs.sample_of(raw)['gameMode'])
                self.assertIsNone(live()['gameMode'])

    def test_same_malformed_fields_on_local_player_still_fail_closed(self):
        live = detector()
        for bad in (dict(level=3.), dict(isDead=0), dict(respawnTimer='unknown')):
            for field in ('activePlayer','allPlayers'):
                raw = dict(self.raw)
                if field=='activePlayer':
                    raw[field] = dict(raw[field],**bad)
                else:
                    raw[field] = [dict(self.player,**bad)]
                with self.subTest(field=field,bad=bad), patch.object(gs,'fetch',return_value=raw):
                    self.assertIsNone(gs.sample_of(raw))
                    self.assertIsNone(live())

    def test_live_errors_use_bounded_counters_and_never_log_exception_contents(self):
        live = detector()
        metrics = Mock()
        health = gs.LiveFeedHealth(metrics)
        payload = lambda body: io.BytesIO(json.dumps(body).encode())
        failures = [gs.urllib.error.URLError(TimeoutError('private')),
                    gs.urllib.error.URLError(ConnectionRefusedError('private')),
                    gs.urllib.error.HTTPError('private',404,'private',{},None),
                    ConnectionResetError('private'),io.BytesIO(b'invalid'),
                    payload(dict(self.raw, activePlayer={}))]
        other = dict(self.raw, gameData=dict(gameTime=1,gameMode='ARAM'))
        with patch.object(gs._OPENER,'open',side_effect=[TimeoutError(),payload(self.raw),*failures,
                                                      payload(other),payload(other)]) as opener:
            for _ in range(len(failures)+4):
                health.observe(live(health))
            self.assertEqual(opener.call_count,len(failures)+4)
        self.assertEqual(metrics.count.call_args_list, [
            call('game_api_'+key) for key in ('not_ready','lost','timeout','refused','http_error',
                                              'transport_error','invalid_response','player_unavailable',
                                              'recovered','mode_changed')])

    def test_initial_transport_reasons_are_bounded_and_not_lost_events(self):
        err = gs.urllib.error
        for tag,reason in (
                ('initial_timeout',TimeoutError('private')),
                ('initial_refused',err.URLError(ConnectionRefusedError('private'))),
                ('initial_denied',PermissionError('private')),
                ('initial_tls',err.URLError(gs.ssl.SSLError('private'))),
                ('initial_reset',ConnectionResetError('private')),
                ('initial_invalid_response',ValueError('private')),
                ('initial_http_404',err.HTTPError('private',404,'private',{},None)),
                ('initial_http_403',err.HTTPError('private',403,'private',{},None)),
                ('http_429',err.HTTPError('private',429,'private',{},None)),
                ('http_503',err.HTTPError('private',503,'private',{},None))):
            with self.subTest(tag=tag), patch.object(gs,'_read_local_json',side_effect=reason) as hit:
                metrics = Mock()
                health = gs.LiveFeedHealth(metrics)
                health.read_pause=gs._ReadPause()
                self.assertIsNone(health.observe(gs.fetch(health=health)))
                self.assertEqual(hit.call_count,1)
                self.assertEqual(metrics.count.call_args_list,[
                    call('game_api_'+tag),call('game_api_not_ready')])
                self.assertEqual(health.read_pause.waiting(),tag in ('http_429','http_503'))
                metrics.flush.assert_not_called()
                health.observe(dict(gameMode='KIWI'))
                metrics.reset_mock()
                hit.side_effect=TimeoutError('private')
                health.observe(gs.fetch(health=health))
                self.assertEqual(metrics.count.call_args_list,[call('game_api_lost'),call('game_api_timeout')])

    def test_inprogress_gap_withdraws_mode_once_without_extra_loading_queries(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(gs._pt_cache, {'phase':'InProgress','log_phase':None}), \
                patch.object(gs,'champ_select_payload', return_value=None), \
                patch.object(gs,'lcu_champion',side_effect=AssertionError('champion query')), \
                patch.object(gs,'lcu_draft',side_effect=AssertionError('draft query')), \
                patch.object(gs,'_gameflow_session',side_effect=AssertionError('roster query')), \
                patch.object(gs,'_refresh_champions'), \
                patch.object(gs,'fetch',side_effect=[self.raw,None,None,None,self.raw]) as fetch:
            path = Path(folder) / 'states.jsonl'
            gs.run(str(path), interval=0, heartbeat=3600, max_ticks=5)
            self.assertEqual(fetch.call_count,5)
            events = [json.loads(line) for line in path.read_text(encoding='utf8').splitlines()]
        self.assertEqual([e['state'] for e in events], [gs.IN_GAME,gs.WAITING,gs.IN_GAME])
        self.assertEqual([e.get('gameMode') for e in events], ['KIWI',None,'KIWI'])
        self.assertNotIn('heroId',events[1])

    def test_feedback_reads_transition_reason_and_recovery_without_waiting_for_heartbeat(self):
        with tempfile.TemporaryDirectory() as folder:
            metrics = gs.Metrics('state', folder=folder, enabled=True)
            health = gs.LiveFeedHealth(metrics)
            def rows():
                return [json.loads(line)['counters'] for line in metrics.path.read_text('utf8').splitlines()]
            try:
                kiwi = dict(gameMode='KIWI')
                health.observe(kiwi)
                self.assertFalse(metrics.path.exists())
                health.error='timeout'
                health.observe(None)
                self.assertEqual(rows(),[dict(game_api_lost=1,game_api_timeout=1)])
                health.observe(kiwi)
                self.assertEqual(rows()[-1],dict(game_api_recovered=1))
                health.observe(dict(gameMode='ARAM'))
                self.assertEqual(rows()[-1],dict(game_api_mode_changed=1))
                self.assertEqual(len(rows()),3)
            finally:
                metrics.close()

    def test_rapid_changes_are_rate_limited_and_no_game_does_not_force_writes(self):
        metrics=Mock()
        health=gs.LiveFeedHealth(metrics)
        kiwi=dict(gameMode='KIWI')
        with patch.object(gs.time,'monotonic',return_value=10.) as clock:
            for _ in range(20):
                health.observe(None)
            health.observe(kiwi)
            metrics.flush.assert_not_called()
            for _ in range(10):
                health.observe(None)
                health.observe(None)
                health.observe(kiwi)
            self.assertEqual(metrics.flush.call_args_list,[call(force=True)]*2)
            clock.return_value=15.
            health.observe(None)
            health.observe(dict(gameMode='ARAM'))
            self.assertEqual(metrics.flush.call_args_list,[call(force=True)]*4)
            self.assertEqual(metrics.count.call_args_list.count(call('game_api_lost')),11)

    def test_detector_poll_rate_withdrawal_and_recovery_without_capturing(self):
        # Isolate the real polling block, stopping before any game window lookup.
        path = Path(gs.__file__).with_name('watch_slots.py')
        mod = ast.parse(path.read_text(encoding='utf8'))
        loop = next(n for n in ast.walk(mod) if isinstance(n,ast.While))
        steps = next(n for n in loop.body if isinstance(n,ast.Try)).body
        start = next(i for i,n in enumerate(steps) if isinstance(n,ast.If) and 'live_interval' in ast.unparse(n.test))
        stop = next(i for i,n in enumerate(steps) if isinstance(n,ast.Assign) and ast.unparse(n.targets[0])=='front')
        once = ast.parse('for _ in range(1): pass').body[0]
        once.body = steps[start:stop]+[ast.parse('scans.append(now)').body[0]]
        interval = next(n for n in mod.body if isinstance(n,ast.FunctionDef) and n.name=='live_interval')
        block = compile(ast.fix_missing_locations(ast.Module(body=[interval,once],type_ignores=[])),str(path),'exec')
        metrics,clock = MagicMock(),Mock()
        valid = dict(lv=3,dead=False,gameMode='KIWI')
        query = Mock(side_effect=[None,valid,None,valid,dict(valid,gameMode='ARAM'),None])
        env = dict(st=None,st_t=float('-inf'),in_game=False,health=gs.LiveFeedHealth(metrics),live_feed=live_feed,
                   METRICS=metrics,time=clock,LIVE_EVERY=1.,live=query,scans=[],warmup=Mock(ready=True),
                   **{key:Mock() for key in ('gate','reader','names_schedule','scan_window','log','match',
                                             'ScanGate','PopupStateMachine','publish_names','publish_unreadable')})
        for t in (0.,.5,1.,1.5,2.,2.5,3.,4.,4.5,5.):
            clock.time.return_value = clock.monotonic.return_value = env['now'] = t
            exec(block,env)
        self.assertEqual(query.call_count,6)
        self.assertEqual(env['scans'],[1.,1.5,3.])
        env['log'].assert_called_once_with({'t':4.,'event':'game_end'})
        self.assertEqual(env['publish_unreadable'].call_count,2)


@unittest.skipUnless(os.name == 'nt', 'uses a Windows named memory mapping')
class ManagedFeed(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {live_feed.ENV: os.urandom(16).hex()})
        env.start()
        self.addCleanup(env.stop)
        self.player = dict(riotId='PRIVATE#TEST', level=3, isDead=False, respawnTimer=0,
                           rawChampionName='game_Annie', championName='安妮',
                           summonerSpells={'D':{'rawDisplayName':'GeneratedTip_Spell_Augment_Demo_DisplayName',
                                                'description':'UNUSED'},
                                           'F':{'rawDisplayName':'NotUsed'}}, items=[1, 2])
        self.raw = dict(gameData=dict(gameMode='KIWI',gameTime=20.1),
                        activePlayer={'riotId':self.player['riotId']},
                        allPlayers=[dict(riotId='PRIVATE#OTHER', championName='Other'), self.player])
        self.sample = dict(gameMode='KIWI',t=20.1)
        self.live = detector()

    def writer(self):
        writer = live_feed.Publisher()
        self.addCleanup(writer.close)
        writer.update(self.sample,self.player)
        return writer

    def test_no_mapping_does_not_kill_draft_and_retries_only_fresh_data(self):
        with patch.object(live_feed, '_open', side_effect=OSError(1455, 'low commit')) as alloc, \
                patch.object(gs, '_run_state') as loop:
            gs.run()
            loop.assert_called_once()
            alloc.assert_called_once()
        with patch.object(live_feed.time, 'monotonic', return_value=10.) as clock:
            with patch.object(live_feed, '_open', side_effect=MemoryError) as alloc:
                writer = self.writer()
                clock.return_value = 10.9
                writer.update(self.sample, self.player)
                alloc.assert_called_once()
            self.assertIsNone(self.live())
            clock.return_value = 11.
            writer.update(self.sample, dict(self.player, level=4))
            self.assertEqual(self.live()['lv'], 4)

    def test_readers_have_no_network_fallback_or_private_payload(self):
        with patch.object(gs,'fetch',side_effect=AssertionError('duplicate 2999 fetch')):
            self.assertIsNone(self.live())
            self.assertIsNone(advisor.fetch_live())
            writer = self.writer()
            state = self.live()
            self.assertEqual(state['champion'],'game_Annie')
            self.assertEqual(state['gt'],20)
            self.assertNotIn('spells',state)
            data = advisor.fetch_live(state['liveSession'])
            self.assertEqual(data['allPlayers'][0]['summonerSpells'],
                             {'0':{'rawDisplayName':'GeneratedTip_Spell_Augment_Demo_DisplayName'}})
            for field in (b'PRIVATE',b'UNUSED',b'NotUsed',b'riotId',b'items'):
                self.assertNotIn(field,writer.page[:])
            self.assertIsNone(advisor.fetch_live('wrong'))
            writer.close()
            self.assertIsNone(self.live())
            self.assertIsNone(advisor.fetch_live(state['liveSession']))
            self.writer()
            self.assertNotEqual(self.live()['liveSession'],state['liveSession'])
            self.assertIsNone(advisor.fetch_live(state['liveSession']))

    def test_tick_has_one_transport_read_including_gap_mode_change_and_recovery(self):
        raw = self.raw
        frames = [raw,None,dict(raw, allPlayers=[dict(self.player,level=4,isDead=True,respawnTimer=7.1)]),
                  dict(raw, gameData=dict(gameMode='ARAM',gameTime=21.)),raw,
                  dict(raw, gameData=dict(gameMode='KIWI',gameTime=0.,isSpectating=True))]
        results = []
        def inspect(_):
            frame = self.live()
            results.append(frame)
            for _ in range(5):
                self.assertEqual(frame,self.live())
                result = advisor.fetch_live((frame or {}).get('liveSession'))
                self.assertEqual(bool(result),bool(frame and frame['gameMode']=='KIWI'))
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(gs._pt_cache,{'phase':'InProgress','log_phase':None}), \
                patch.object(gs,'champ_select_payload',return_value=None), \
                patch.object(gs,'_refresh_champions'), \
                patch.object(gs,'fetch',side_effect=frames) as transport, \
                patch.object(gs.time,'sleep',side_effect=inspect):
            gs.run(str(Path(folder)/'states.jsonl'),interval=0,max_ticks=len(frames))
        self.assertEqual(transport.call_count,len(frames))
        first,gap,restored,other,next_match,spectator = results
        self.assertIsNone(gap)
        self.assertEqual(first['liveSession'],restored['liveSession'])
        self.assertEqual((restored['lv'],restored['dead'],restored['resp']),(4,True,7.1))
        self.assertEqual(other,dict(gameMode=None))
        self.assertNotEqual(first['liveSession'],next_match['liveSession'])
        self.assertEqual(spectator,dict(gameMode=None))
        self.assertIsNone(self.live())

    def test_expiry_torn_frame_and_incomplete_player_fail_closed(self):
        with patch.object(live_feed.time,'monotonic',return_value=100.) as clock:
            writer = self.writer()
            old = self.live()['liveSession']
            clock.return_value += live_feed.MAX_AGE+.01
            self.assertIsNone(self.live())
            self.assertIsNone(advisor.fetch_live(old))
            clock.return_value += 2.
            writer.update(self.sample,self.player)
            self.assertNotEqual(self.live()['liveSession'],old)
            writer.page[22] ^= 1
            self.assertIsNone(self.live())
            writer.update(self.sample,dict(self.player,level=None))
            self.assertIsNone(self.live())
            writer.update(self.sample,self.player)
            fresh = self.live()['liveSession']
            writer.update(dict(self.sample,t=.1),self.player)
            self.assertNotEqual(self.live()['liveSession'],fresh)

    def test_managed_offers_reject_stale_rows_and_retry_exact_hand(self):
        writer = self.writer()
        row = dict(self.live(),state='OPEN',offerId='first',t=100,
                   visible_slots=[['a'],['b'],['c']])
        worker = Mock()
        def switch(*_):
            writer.end()
            return {'candidates':[]}
        worker.query.side_effect = switch
        with patch.object(advisor,'open',return_value=io.StringIO(
                '{"heroes":[{"id":1,"name":"安妮","alias":"Annie"}]}')):
            offers = advisor.ObservedOffers(advisor.make_advise_fn(worker))
        self.assertIsNone(offers.feed(row))
        worker.query.assert_called_once()
        writer.update(self.sample,self.player)
        self.assertIsNone(offers.feed(row))
        worker.query.assert_called_once()
        row.update(self.live())
        writer.update(None,None)
        self.assertIsNone(offers.feed(row))
        worker.query.assert_called_once()
        writer.update(self.sample,self.player)
        worker.query.side_effect = lambda *_: {'candidates':[]}
        self.assertIsNone(offers.feed(row))
        row.update(self.live())
        self.assertEqual(offers.feed(row)['heroId'],1)
        self.assertNotIn(b'PRIVATE',worker.query.call_args.args[1])
        self.assertEqual(worker.query.call_count,2)

    def test_busy_detector_misses_gap_and_same_hand_is_reissued_once(self):
        writer = self.writer()
        row = dict(self.live(), state='OPEN', offerId='hand', t=100,
                   visible_slots=[['a'], ['b'], ['c']])
        query = Mock(return_value={'heroId': 1})
        close = Mock()
        offers = advisor.ObservedOffers(query, close)
        self.assertEqual(offers.feed(row)['offerId'], 'hand')
        close.reset_mock()
        writer.update(None, None)
        writer.update(None, None)
        writer.update(self.sample, self.player)
        frame = self.live()
        self.assertEqual(frame['liveSession'], row['liveSession'])
        self.assertEqual(frame['liveRecovery'], row['liveRecovery'] + 1)
        self.assertIsNone(advisor.fetch_live(row['liveSession'], row['liveRecovery']))
        row.update(frame)
        self.assertEqual(offers.feed(row)['offerId'], 'hand')
        for i in range(6):
            writer.update(self.sample, self.player)
            row.update(self.live(), t=101+i)
            self.assertIsNone(offers.feed(row))
        close.assert_not_called()
        self.assertEqual(query.call_count, 2)

    def test_recovery_during_calculation_discards_old_result(self):
        writer = self.writer()
        row = dict(self.live(), state='OPEN', offerId='hand', t=100,
                   visible_slots=[['a'], ['b'], ['c']])
        worker = Mock()
        def recover(*_):
            writer.update(None, None)
            writer.update(self.sample, self.player)
            return {'candidates': []}
        worker.query.side_effect = recover
        with patch.object(advisor,'open',return_value=io.StringIO(
                '{"heroes":[{"id":1,"name":"安妮","alias":"Annie"}]}')):
            offers = advisor.ObservedOffers(advisor.make_advise_fn(worker))
        self.assertIsNone(offers.feed(row))
        row.update(self.live())
        worker.query.side_effect = lambda *_: {'candidates': []}
        self.assertEqual(offers.feed(row)['heroId'], 1)
