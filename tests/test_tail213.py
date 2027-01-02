"""Offline restart snapshots. Import the configured policy, never open the native HUD."""
import ast
import importlib.util
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

if importlib.util.find_spec('overlay_policy') is None:
    root = Path(__file__).resolve().parent
    for candidate in (root / 'src', root.parent / 'src', root.parent):
        if (candidate / 'overlay_policy.py').is_file():
            sys.path.append(str(candidate))
            break
import overlay_policy as policy
import event_journal


def line(value):
    return json.dumps(value, ensure_ascii=False).encode('utf-8') + b'\r\n'


STATE = dict(state='in_game', wall=99., gameMode='KIWI', heroId=238)
SEEN = dict(event='choice_observation', gameMode='KIWI', t=99.5, state='OPEN', offerId='hand',
            visible_slots=[['甲'],['乙'],['丙']])
PICK = dict(heroId=238, offerId='hand', slots=SEEN['visible_slots'], capturedAt=99.5, candidates=[{}],
            winrate=dict(rows=[]))


class RestartTail(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(policy.__file__).with_name('overlay.py')
        module = ast.parse(path.read_bytes(), str(path))
        cls.defs = compile(ast.Module([n for n in module.body if getattr(n, 'name', None)
            in ('tail_event','recent_records','_resume_overlay','last_event')], []), str(path), 'exec')
        main = next(n for n in module.body if getattr(n, 'name', None) == 'main')
        sync = next(n for n in main.body if getattr(n, 'name', None) == 'sync_observations')
        replies = next(n for n in ast.walk(main) if isinstance(n,ast.For)
                       and ast.unparse(n.iter) == 'advice_tail.read()')
        cls.batch = compile(ast.Module([sync, replies], []), str(path), 'exec')

    def setUp(self):
        self.files = {'states':line(STATE), 'slot':line(SEEN), 'advice':line(PICK)}
        self.identity = {key:i for i,key in enumerate(self.files)}
        self.sizes = []
        files, sizes = self.files, self.sizes

        class Stream(io.BytesIO):
            def fileno(stream): return stream.name

            def read(stream, n=-1):
                sizes.append((stream.name,n))
                return super().read(n)

            def write(stream, data):
                stream.seek(0, 2)
                n = super().write(data)
                files[stream.name] = stream.getvalue()
                return n

        def open_file(path, mode='rb', **kwargs):
            if path not in files:
                raise FileNotFoundError(path)
            stream = Stream(files[path])
            stream.name = path
            return stream if 'b' in mode else io.TextIOWrapper(stream, encoding='utf-8')

        def stat(path):
            if path not in files:
                raise FileNotFoundError(path)
            return SimpleNamespace(st_size=len(files[path]), st_mtime_ns=len(files[path]), st_dev=1,
                                   st_ino=self.identity[path])
        mock_os = SimpleNamespace(stat=stat, fstat=stat, path=SimpleNamespace(getsize=lambda p:len(files[p])))
        self.enterContext(patch.multiple(policy, os=mock_os, open=open_file, create=True))
        self.enterContext(patch.object(event_journal, 'open', open_file, create=True))
        env = dict(JsonTail=policy.JsonTail, ADVICE='advice', time=SimpleNamespace(time=lambda:100.),
                   os=mock_os, open=open_file, json=json)
        exec(self.defs, env)
        self.hud = SimpleNamespace(**env)

    def resume(self):
        display = policy.DisplayPolicy()
        self.hud._resume_overlay(display, *(policy.JsonTail(k) for k in ('states','slot','advice')))
        return display

    def test_repaired_truncated_utf8_does_not_poison_restart_or_offline_view(self):
        for path, event in [('states',STATE),('slot',SEEN),('advice',PICK)]:
            self.files[path] = b'{"name":"\xe4\xb8'
            writer = event_journal.EventJournal(path, Mock())
            self.assertTrue(writer.write(event))
            self.assertEqual(self.hud.tail_event(path),event)
            self.assertEqual(list(self.hud.recent_records(path)),[event])
        self.assertEqual(self.hud.last_event(),PICK)
        self.assertEqual(self.resume().choose(100.),'pick')

    def test_trailing_garbage_or_missing_newline_never_authorizes_an_older_state(self):
        for suffix in [b'{"broken":', b'!\n', b'\xe4\xb8\n', b'[]\r\n', b'null\n',
                       line(STATE)[:-2],line(STATE)[:-1], b'['*2500+b']'*2500+b'\n']:
            with self.subTest(tail=suffix[:18]):
                self.files['states'] = line(STATE) + suffix
                self.assertIsNone(self.hud.tail_event('states'))
                self.assertEqual(list(self.hud.recent_records('states')),[])
                self.assertFalse(self.resume().state)
                self.files['states'] += b'\n' + line(STATE)
                self.assertEqual(self.hud.tail_event('states'),STATE)

    def test_partial_record_completed_after_start_is_delivered_once(self):
        new = dict(STATE,hero='中文',wall=100.)
        raw = line(new)
        for split in range(1,len(raw)):
            self.files['states'] = line(STATE) + raw[:split]
            tail = policy.JsonTail('states')
            self.assertIsNone(self.hud.tail_event(tail))
            self.assertEqual(tail.read(),[])
            self.files['states'] += raw[split:]
            self.assertEqual(tail.read(),[new])
            self.assertEqual(tail.read(),[])

    def test_snapshot_never_steals_a_new_append_or_reads_a_replacement_as_the_old_file(self):
        tail = policy.JsonTail('slot')
        close = dict(SEEN,t=100.,state='NONE')
        self.files['slot'] += line(close)
        self.assertEqual(list(self.hud.recent_records(tail)),[SEEN])
        self.assertEqual(tail.read(),[close])
        self.assertEqual(tail.read(),[])
        tail = policy.JsonTail('states')
        self.identity['states'] += 1
        self.files['states'] = line(dict(STATE,gameMode='ARAM'))
        self.assertIsNone(self.hud.tail_event(tail))
        self.assertEqual(tail.read(),[dict(STATE,gameMode='ARAM')])
        self.assertIsNone(self.hud.tail_event('missing'))

    def test_suffix_is_bounded_and_does_not_parse_a_truncated_prefix(self):
        cap = 262144
        # A fragment could be valid JSON by itself. Its preceding byte is not LF.
        fresh = line(STATE)
        fake = line(dict(STATE,heroId=1))
        suffix = fake + b' '*(cap-len(fake)-len(fresh)-1) + b'\n' + fresh
        self.files['states'] = b'x'*(cap*3) + suffix
        self.assertEqual(list(self.hud.recent_records('states')),[STATE])
        self.files['states'] = b'x'*(cap*3) + b'\n' + suffix
        self.assertEqual(list(self.hud.recent_records('states')),[dict(STATE,heroId=1),STATE])
        self.assertEqual(len(self.sizes),2)
        self.assertTrue(all(0<n<=cap+1 for _,n in self.sizes))

    def test_last_marker_controls_recovery(self):
        for marker in [dict(SEEN,state='NONE'),dict(event='game_end',t=99.8),dict(event='game_ready',t=99.8),
                       dict(SEEN,gameMode='ARAM'), dict(SEEN,t=96.99), dict(SEEN,t=100.002),
                       dict(SEEN,visible_slots=[1,2,3]),dict(SEEN,t=True)]:
            self.files['slot'] = line(SEEN) + line(marker)
            self.assertIsNone(self.resume().pick,marker)
        self.files['slot'] = line(SEEN) + line(dict(SEEN,state='NONE'))[:-1]
        self.assertIsNone(self.resume().pick)
        self.files['slot'] = line(dict(event='game_end',t=98.)) + line(SEEN)
        self.assertEqual(self.resume().pick,PICK)
        self.files['slot'] = line(dict(event='game_end',t=99.1)) + line(SEEN)
        self.assertFalse(self.resume().state)

    def test_advice_must_belong_to_current_observed_slots_and_hero(self):
        for event in [dict(PICK,offerId='old'),dict(PICK,heroId=1),dict(PICK,capturedAt=101.)]:
            self.files['advice'] = line(event)
            self.assertEqual(self.resume().choose(100.),'recognizing')
        self.files['advice'] = line(PICK)+b'{"event":"game_end"}'
        self.assertIsNone(self.resume().pick)
        self.files['advice'] = line(PICK)+line(dict(event='game_end',ts=100.))
        self.assertFalse(self.resume().state)

    def test_missing_hero_preserves_same_hand_and_explicit_session_conflicts_are_rejected(self):
        self.files['states'] = line(dict(STATE,heroId=None))
        self.files['slot'] = line(dict(SEEN,liveSession='new',liveRecovery=3))
        p = self.resume()
        self.assertEqual(p.pick,PICK)
        p.update_state(STATE,100.)
        self.assertEqual(p.pick['heroId'],p.state['heroId'])
        for conflict in (dict(liveSession='old'),dict(liveSession='new',liveRecovery=2)):
            self.files['advice'] = line(dict(PICK,**conflict))
            self.assertIsNone(self.resume().pick)
        self.files['advice'] = line(dict(PICK,liveSession='new',liveRecovery=3))
        self.assertEqual(self.resume().choose(100.),'pick')
        self.files['states'] = line(dict(STATE,liveSession='old'))
        self.assertIsNone(self.resume().pick)

    def test_new_reply_between_reads_resyncs_only_on_hand_or_token_change(self):
        for changes in ({},dict(offerId='hand2'),dict(liveSession='new'),dict(liveRecovery=1)):
            for landed in (True,False):
                with self.subTest(changes=changes,landed=landed):
                    p = policy.DisplayPolicy()
                    p.update_state(STATE,99.)
                    base = dict(liveSession='s',liveRecovery=0)
                    p.observe_choice(dict(SEEN,**base))
                    latest = {**SEEN,**base,**changes,'t':99.9}
                    answer = {**PICK,**base,**changes,'capturedAt':99.9}
                    detector, advice = Mock(), Mock()
                    detector.read.return_value = [latest] if landed else []
                    advice.read.return_value = [answer]
                    sh = Mock(mode=None)
                    sh.choice_glow.detection_pause_at = None
                    env = dict(detector_tail=detector, advice_tail=advice, sh=sh, policy=p,
                               live_match=True, now=100., time=SimpleNamespace(time=lambda:100.))
                    exec(self.batch, env)
                    self.assertEqual(detector.read.call_count,int(bool(changes)))
                    self.assertEqual(p.pick,answer if landed or not changes else None)

    def test_mode_authority_expiry_and_idle_paths(self):
        for state in [dict(STATE,gameMode='ARAM'),dict(STATE,wall=87.),dict(STATE,wall=101.)]:
            self.files['states'] = line(state)
            self.assertFalse(self.resume().state)
        self.files['states'] = line(dict(STATE,state='champ_select'))
        self.assertEqual(self.resume().choose(100.), 'champ_select')
        self.files['states'] = line(dict(STATE,state='death'))
        self.assertEqual(self.resume().choose(100.), 'pick')


if __name__ == '__main__':
    unittest.main()
