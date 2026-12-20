import unittest
from types import SimpleNamespace
from unittest.mock import patch

from choice_native_light import PRESENT_FRAME_SECONDS, duration, tier_duration
from choice_glow_hud import ChoiceGlow, recommendations
from PIL import Image
import win_overlay


class RecommendationTest(unittest.TestCase):
    def test_cue_volume_is_per_voice_and_never_changes_cached_pcm(self):
        from pathlib import Path
        from struct import pack
        from choice_audio import ChoiceAudio, QueuedChoiceAudio
        fmt = SimpleNamespace(bits=16)
        pcm = pack('<hhhh', -32768, -42, 40, 32767)
        path = Path('stage.wav')
        with (patch('choice_audio._read_pcm',return_value=(fmt,pcm)),
              patch('choice_audio._Voice') as voice):
            audio = ChoiceAudio(self.fail)
            audio.play(path, volume=0)
            voice.assert_not_called()
            queued = QueuedChoiceAudio(lambda message: None)
            queued.play(path, volume=0)
            self.assertIsNone(queued.worker)
            try:
                queued.play(path, volume=50)
                queued.play(path, volume=100)
                queued.worker.submit(lambda: None).result(timeout=2)
            finally:
                queued.close()
            self.assertEqual(voice.call_args_list[0].args, (fmt, pack('<hhhh', -16384, -21, 20, 16383)))
            self.assertIs(voice.call_args_list[1].args[1], pcm)

    def test_static_or_hidden_light_keeps_cue_independent_without_replays(self):
        from choice_square_light import DEFAULT_STYLE
        lights, owner, layout = self.released_light_harness()
        with (patch('choice_glow_hud.square.render') as entry,
              patch('choice_glow_hud.square.render_tail', return_value=(object(), 5, 8)) as tail,
              patch('choice_glow_hud.square.render_tail_cycle') as cycle,
              patch.object(lights.audio, 'play') as audio):
            def show(mode, hand, sound=True, volume=45, interactive=True):
                lights.show(owner, layout, ((0, 5, 'gold', 'route'),), (hand, 0), [{}], interactive,
                            style=DEFAULT_STYLE, sound=sound, effect_mode=mode, volume=volume)
            show('static', 1)
            show('static', 1)
            tail.assert_called_once()
            self.assertIsNotNone(lights.slots[0].drawn)
            self.assertFalse(lights.slots[0].playing)
            audio.assert_called_once()
            self.assertEqual(audio.call_args.kwargs['volume'], 45)
            show('off', 1)
            self.assertIsNone(lights.slots[0].drawn)
            show('off', 2, volume=0)
            show('off', 2)
            show('static', 3, sound=False)
            show('off', 4, interactive=False)
            audio.assert_called_once()
            show('off', 4)
            show('off', 4)
            self.assertEqual(audio.call_count, 2)
            self.assertEqual(audio.call_args.args[0].name, 'acquire.wav')
            entry.assert_not_called()
            cycle.assert_not_called()

    def test_internal_layout_pause_freezes_entry_clock_and_resumes_audio_once(self):
        from unittest.mock import Mock
        from choice_glow_hud import ChoiceLights
        from choice_square_light import DEFAULT_STYLE

        lights = ChoiceLights(lambda message: None)
        lights.slots = [Mock() for _ in range(4)]
        for slot in lights.slots:
            slot.show.return_value, slot.playing, slot.began = True, True, 10.
        card = (1, 1336, 'gold', 'win')
        def show(visit):
            lights.show(SimpleNamespace(), {'frames': [(), (), ()]}, (card,),
                        visit, [{}, {}, {}], True, style=DEFAULT_STYLE)
        with (patch.object(lights.audio, 'play') as player,
              patch.object(lights.audio, 'pause') as pause,
              patch.object(lights.audio, 'resume') as resume,
              patch('choice_glow_hud.time.monotonic', return_value=10.2) as clock):
            show((1, 0))
            self.assertEqual(player.call_count, 1)
            clock.return_value = 10.5
            lights.keep_during_layout()
            clock.return_value = 12.5
            lights.keep_during_layout()  # repeated invalidation does not restart the pause
            self.assertEqual(pause.call_count, 1)
            show((1, 0))
            self.assertEqual(lights.slots[1].began, 12.)
            self.assertEqual(resume.call_count, 1)
            self.assertEqual(player.call_count, 1)

    def test_layout_pause_is_discarded_when_hand_changes_or_user_hides(self):
        from unittest.mock import Mock
        from choice_glow_hud import ChoiceLights
        from choice_square_light import DEFAULT_STYLE
        for end in ('new-hand', 'user-hide'):
            with self.subTest(end=end):
                lights = ChoiceLights(lambda message: None)
                lights.slots = [Mock() for _ in range(4)]
                for slot in lights.slots:
                    slot.show.return_value, slot.playing, slot.began = True, True, 1.
                card = (1, 1336, 'gold', 'win')
                def show(visit):
                    lights.show(SimpleNamespace(), {'frames': [(), (), ()]}, (card,),
                                visit, [{}, {}, {}], True, style=DEFAULT_STYLE)
                with (patch.object(lights.audio, 'play'), patch.object(lights.audio, 'stop') as stop,
                      patch.object(lights.audio, 'pause'), patch.object(lights.audio, 'resume') as resume,
                      patch('choice_glow_hud.time.monotonic', return_value=2.) as clock):
                    show((1, 0))
                    lights.keep_during_layout()
                    clock.return_value = 5.
                    if end == 'user-hide':
                        lights.hide()
                        show((1, 0))
                    else:
                        show((2, 0))
                    self.assertIsNone(lights.layout_pause_at)
                    resume.assert_not_called()
                    self.assertGreaterEqual(stop.call_count, 1)
                    self.assertEqual(lights.slots[1].began, 1.)

    def test_layout_resume_does_not_restart_muted_or_changed_sound(self):
        from unittest.mock import Mock
        from choice_glow_hud import ChoiceLights
        from choice_square_light import DEFAULT_STYLE
        for reason in ('muted', 'signal-changed'):
            with self.subTest(reason=reason):
                lights = ChoiceLights(lambda message: None)
                lights.slots = [Mock() for _ in range(4)]
                for slot in lights.slots:
                    slot.show.return_value, slot.playing, slot.began = True, True, 1.
                original = (1, 1336, 'gold', 'win')
                changed = (1, 1336, 'gold', 'both')
                with (patch.object(lights.audio, 'play') as player,
                      patch.object(lights.audio, 'stop') as stop,
                      patch.object(lights.audio, 'pause'), patch.object(lights.audio, 'resume') as resume,
                      patch('choice_glow_hud.time.monotonic', return_value=2.) as clock):
                    lights.show(SimpleNamespace(), {'frames': [(), (), ()]}, (original,),
                                (1, 0), [{}, {}, {}], True, style=DEFAULT_STYLE)
                    self.assertEqual(player.call_count, 1)
                    lights.keep_during_layout()
                    clock.return_value = 3.
                    lights.show(SimpleNamespace(), {'frames': [(), (), ()]},
                                (changed if reason == 'signal-changed' else original,), (1, 0),
                                [{}, {}, {}], True, style=DEFAULT_STYLE, sound=(reason != 'muted'))
                    resume.assert_not_called()
                    self.assertGreaterEqual(stop.call_count, 2)
                    self.assertEqual(player.call_count, 1)

    def test_layout_then_detector_gap_does_not_double_count_hidden_time(self):
        from unittest.mock import Mock
        from choice_glow_hud import ChoiceLights
        from choice_square_light import DEFAULT_STYLE
        lights = ChoiceLights(lambda message: None)
        lights.slots = [Mock() for _ in range(4)]
        for slot in lights.slots:
            slot.show.return_value, slot.playing, slot.began = True, True, 1.
        card = (1, 1336, 'gold', 'win')
        def show():
            lights.show(SimpleNamespace(), {'frames':[(), (), ()]}, (card,),
                        (1, 0), [{}, {}, {}], True, style=DEFAULT_STYLE)
        with (patch.object(lights.audio, 'play'), patch.object(lights.audio, 'pause'),
              patch.object(lights.audio, 'resume'),
              patch('choice_glow_hud.time.monotonic', return_value=2.) as clock):
            show()
            lights.keep_during_layout()
            # The detector loses one title while the internal layout is hidden.
            clock.return_value = 2.3
            lights.suspend_detection(now=2.3, evidence_at=2.3)
            clock.return_value = 2.5
            lights.confirm_detection_recovery(now=2.5, evidence_at=2.5)
            clock.return_value = 2.6
            show()
            self.assertAlmostEqual(lights.slots[1].began, 1.6)
            self.assertIsNone(lights.layout_pause_at)


    def test_transient_render_error_only_disables_current_hand(self):
        """A temporary upload/decoder failure must not mute later hands forever."""
        owner = SimpleNamespace(target_hwnd=1, target_kind='game', target_rect=(0, 0, 1280, 720), mon={}, log_path=None)
        messages = []
        glow = ChoiceGlow(messages.append)
        frames = [(20, 30, 200, 330)]
        selected = (0, 123, 'gold', 'win')
        with (patch('choice_glow_hud.animations_enabled', return_value=True),
              patch.object(glow, '_show_square', side_effect=[RuntimeError('temporary decoder failure'), True]) as render):
            self.assertIsNone(glow.show(owner, frames, selected, ('hand-1', 0), style='square-native'))
            self.assertTrue(glow.disabled)
            # The same hand should not repeatedly spawn a failed decoder.
            self.assertIsNone(glow.show(owner, frames, selected, ('hand-1', 0), style='square-native'))
            self.assertEqual(render.call_count, 1)
            # A late recommendation change in the same hand is not a new
            # visit and must not retry the failing resource on each update.
            changed = (0, 123, 'gold', 'both')
            self.assertIsNone(glow.show(owner, frames, changed, ('hand-1', 0), style='square-native'))
            self.assertEqual(render.call_count, 1)
            # A genuinely new hand gets a fresh chance even on the same card.
            self.assertTrue(glow.show(owner, frames, selected, ('hand-2', 0), style='square-native'))
            self.assertEqual(render.call_count, 2)
            self.assertFalse(glow.disabled)

    def test_render_error_recovers_for_new_game_window(self):
        owner = SimpleNamespace(target_hwnd=1, target_kind='game', target_rect=(0, 0, 1280, 720), mon={}, log_path=None)
        glow = ChoiceGlow(lambda message: None)
        frames, card = [(20, 30, 200, 330)], (0, 123, 'gold', 'win')
        with (patch('choice_glow_hud.animations_enabled', return_value=True),
              patch.object(glow, '_show_square', side_effect=[RuntimeError('window lost'), True]) as render):
            glow.show(owner, frames, card, ('hand', 0), style='square-native')
            owner.target_hwnd = 2
            self.assertTrue(glow.show(owner, frames, card, ('hand', 0), style='square-native'))
            self.assertEqual(render.call_count, 2)

    def test_audio_pause_and_resume_cover_all_voices_and_report_failure(self):
        from unittest.mock import Mock
        from choice_audio import ChoiceAudio
        messages = []
        audio = ChoiceAudio(messages.append)
        first, second = Mock(), Mock()
        first.pause.side_effect = OSError('device rejected pause')
        audio.voices = [first, second]
        audio.pause()
        first.pause.assert_called_once()
        second.pause.assert_called_once()
        self.assertTrue(any('推荐音效暂停失败' in message for message in messages))
        first.close.assert_called_once_with(stop=True)
        audio.resume()
        first.resume.assert_not_called()
        second.resume.assert_called_once()
        audio.stop()
        first.close.assert_called_once_with(stop=True)
        second.close.assert_called_once_with(stop=True)
        self.assertEqual(audio.voices, [])

    def test_layout_refresh_preserves_unpresented_entry_without_replaying_audio(self):
        from unittest.mock import Mock
        from choice_glow_hud import ChoiceLights
        from choice_square_light import DEFAULT_STYLE

        lights = ChoiceLights(lambda message: None)
        lights.slots = [Mock() for _ in range(4)]
        for slot in lights.slots:
            slot.show.return_value = False
            slot.playing = True
            slot.began = None
        card = (1, 1336, 'gold', 'win')
        def show(visit):
            lights.show(SimpleNamespace(), {'frames': [(), (), ()]}, (card,),
                        visit, [{}, {}, {}], True, style=DEFAULT_STYLE)
        with patch.object(lights.audio, 'play') as audio, patch('choice_glow_hud.time.monotonic', return_value=2.):
            # Layout refresh before the background renderer has produced a frame.
            show((1, 0))
            self.assertTrue(lights.slots[1].show.call_args.kwargs['allow_entry'])
            lights.keep_during_layout()
            lights.slots[1].show.return_value = True
            lights.slots[1].began = 0.
            show((1, 0))
            self.assertTrue(lights.slots[1].show.call_args.kwargs['allow_entry'])
            self.assertEqual(audio.call_count, 1)
            # An internal redraw after submission must not play the sound again.
            lights.keep_during_layout()
            show((1, 0))
            self.assertEqual(audio.call_count, 1)
            # Real occlusion uses hide and must not replay the same hand.
            lights.hide()
            show((1, 0))
            self.assertFalse(lights.slots[1].show.call_args.kwargs['allow_entry'])
            self.assertEqual(audio.call_count, 1)
            show((2, 0))
            self.assertTrue(lights.slots[1].show.call_args.kwargs['allow_entry'])
            self.assertEqual(audio.call_count, 2)

    def test_internal_layout_refresh_requires_same_confirmed_cards_and_owner(self):
        from choice_glow_hud import same_confirmed_layout_hand
        key = ('offer', 11, (0, 0, 1920, 1080), 'build-a', (90, None, 90),
               'card-style', 123, False, (('甲',), ('乙',), ('丙',)))
        revised = list(key)
        revised[3], revised[4], revised[7] = 'build-b', (90, 90, 90), True
        self.assertTrue(same_confirmed_layout_hand(key, tuple(revised)))
        for i, replacement in ((0, 'other'), (1, 12), (6, 456),
                               (8, (('甲',), ('丁',), ('丙',))),
                               (8, (('甲',), (), ('丙',)))):
            changed = list(revised)
            changed[i] = replacement
            self.assertFalse(same_confirmed_layout_hand(key, tuple(changed)))
        self.assertFalse(same_confirmed_layout_hand(None, key))

    def test_first_available_recommendation_enters_once_per_hand(self):
        from unittest.mock import Mock
        from choice_glow_hud import ChoiceLights
        from choice_square_light import DEFAULT_STYLE

        events = []
        lights = ChoiceLights(events.append)
        lights.slots = [Mock() for _ in range(4)]
        for slot in lights.slots:
            slot.show.return_value = True
            slot.playing = True
            slot.began = 0.
        rows = [{}, {}, {}]
        winner = (1, 1336, 'gold', 'win')
        core = (2, 3118, 'gold', 'route')
        def show(visit, choices, interactive=True):
            lights.show(SimpleNamespace(), {'frames':[(), (), ()]}, choices,
                        visit, rows, interactive, style=DEFAULT_STYLE)

        with patch.object(lights.audio, 'play') as audio, patch('choice_glow_hud.time.monotonic', return_value=2.):
            # Names or statistics can be incomplete during the first observation.
            show(('hand-1', 0), ())
            show(('hand-1', 0), (winner,))
            self.assertTrue(lights.slots[1].show.call_args.kwargs['allow_entry'])
            self.assertEqual(audio.call_count, 1)
            # Statistics arriving after a recommendation was already admitted
            # update the persistent indication without another strong entry.
            show(('hand-1', 0), (winner, core))
            self.assertFalse(lights.slots[2].show.call_args.kwargs['allow_entry'])
            lights.hide()
            show(('hand-1', 0), (winner, core))
            self.assertFalse(lights.slots[1].show.call_args.kwargs['allow_entry'])
            self.assertEqual(audio.call_count, 1)
            # A truly changed hand gets a new entry even for the same winner.
            show(('hand-2', 0), (winner,))
            self.assertTrue(lights.slots[1].show.call_args.kwargs['allow_entry'])
            self.assertEqual(audio.call_count, 2)
        self.assertTrue(any('推荐入场帧已提交窗口' in event for event in events))
        self.assertTrue(any('推荐音效请求' in event for event in events))

    def test_late_first_decision_respects_focus_and_follow_change(self):
        from unittest.mock import Mock
        from choice_glow_hud import ChoiceLights
        from choice_square_light import DEFAULT_STYLE
        lights = ChoiceLights(lambda message: self.fail(message) if '失败' in message else None)
        lights.slots = [Mock() for _ in range(4)]
        for slot in lights.slots:
            slot.show.return_value, slot.playing, slot.began = True, True, 0.
        winner, core = (0, 1, 'gold', 'win'), (1, 2, 'gold', 'route')
        def show(visit, choices, focused=True):
            lights.show(SimpleNamespace(), {'frames':[(), (), ()]}, choices,
                        visit, [{}, {}, {}], focused, style=DEFAULT_STYLE)
        with patch.object(lights.audio, 'play') as audio, patch('choice_glow_hud.time.monotonic', return_value=2.):
            show(('hand', 0), (), False)
            show(('hand', 0), (winner,), False)
            self.assertFalse(lights.slots[0].show.call_args.kwargs['allow_entry'])
            show(('hand', 0), (winner,))
            self.assertTrue(lights.slots[0].show.call_args.kwargs['allow_entry'])
            self.assertEqual(audio.call_count, 1)
            # Switching the followed route may replay a matching core, but
            # does not replay the unchanged statistics winner.
            show(('hand', 1), (winner,))
            self.assertFalse(lights.slots[0].show.call_args.kwargs['allow_entry'])
            show(('hand', 1), (winner, core))
            self.assertFalse(lights.slots[0].show.call_args.kwargs['allow_entry'])
            self.assertTrue(lights.slots[1].show.call_args.kwargs['allow_entry'])
            self.assertEqual(audio.call_count, 2)

    def test_audio_log_reports_mixer_submission_or_failure(self):
        from pathlib import Path
        from unittest.mock import Mock
        from choice_audio import ChoiceAudio
        events = []
        audio = ChoiceAudio(events.append)
        voice = Mock()
        with patch('choice_audio._read_pcm', return_value=(None, b'')), patch('choice_audio._Voice', return_value=voice):
            audio.play(Path('stage.wav'))
        self.assertIn('推荐音效已提交播放：stage.wav', events)
        events.clear()
        voice.start.side_effect = OSError('mixer unavailable')
        with patch('choice_audio._read_pcm', return_value=(None, b'')), patch('choice_audio._Voice', return_value=voice):
            audio.play(Path('stage.wav'))
        self.assertTrue(any('推荐音效播放失败' in event for event in events))
        self.assertFalse(any('已提交播放' in event for event in events))

    def test_queued_audio_drops_stale_cue_while_device_is_opening(self):
        from pathlib import Path
        from threading import Event
        from unittest.mock import Mock
        from choice_audio import QueuedChoiceAudio
        started,release=Event(),Event()
        stale,current=Mock(),Mock()
        def open_device(fmt,pcm):
            if not started.is_set():
                started.set()
                release.wait(2)
                return stale
            return current
        audio=QueuedChoiceAudio(lambda _:None)
        with (patch('choice_audio._read_pcm',return_value=(None,b'')),
              patch('choice_audio._Voice',side_effect=open_device)):
            try:
                audio.play(Path('stage.wav'))
                self.assertTrue(started.wait(1))
                audio.stop()
                audio.play(Path('skill.wav'))
                release.set()
                audio.pause()
                audio.resume()
                audio.worker.submit(lambda:None).result(timeout=2)
            finally:
                release.set()
                audio.close()
        stale.start.assert_not_called()
        stale.close.assert_called_once_with(stop=True)
        current.start.assert_called_once()
        current.pause.assert_called_once()
        current.resume.assert_called_once()
        current.close.assert_called_once_with(stop=True)

    def test_square_ranks_only_comparable_placements_and_keeps_route_independent(self):
        from choice_glow_hud import _rank_winner
        for row,r in zip(self.rows,(14,12,4)):
            row.update(ranked=True,rank=r,total=51)
        self.rows[2]['tier']='silver'
        self.assertEqual(_rank_winner(self.rows,range(3)),1)
        routes=(None,SimpleNamespace(routes=((0,True),)),SimpleNamespace(routes=((0,True),)))
        with patch('choice_glow_hud.match_offer',return_value=((),routes)):
            self.assertEqual(recommendations(self.offer,self.rows,self.slots,style='square-native'),
                             ((1,2,'gold','both'),(2,3,'silver','route')))
            self.rows[0]['rank']=12
            self.assertEqual(recommendations(self.offer,self.rows,self.slots,style='square-native-original'),
                             ((1,2,'gold','route'),(2,3,'silver','route')))
        self.rows[0]['rank']=1
        for edits in ({'low':True},{'ranked':False},{'rank':0},{'total':50}):
            rows=[dict(self.rows[0],**edits),*self.rows[1:]]
            self.assertIsNone(_rank_winner(rows,range(3)))
        rows=[*self.rows,dict(self.rows[2],rank=2)]
        self.assertIsNone(_rank_winner(rows,range(4)))

    def test_reroll_immediately_hides_old_square_while_new_frame_is_decoding(self):
        from concurrent.futures import Future
        from unittest.mock import Mock
        owner=SimpleNamespace(target_hwnd=1,target_kind='game',target_rect=(0,0,1280,720),mon={},log_path=None)
        glow=ChoiceGlow(self.fail)
        glow.panel=Mock(desired=True)
        glow.worker=Mock()
        first,old_next,new=Future(),Future(),Future()
        old_next.set_running_or_notify_cancel()
        glow.worker.submit.side_effect=[first,old_next,new]
        frames=[(20,30,200,330)]
        def show(id,visit):
            glow.show(owner,frames,(0,id,'gold','win'),visit,style='square-native')
        with patch('choice_glow_hud.animations_enabled',return_value=True):
            show(8,1)
            first.set_result((object(),-10,-10))
            show(8,1)
            self.assertEqual(glow.panel.show_decoration.call_count,1)
            glow.panel.hide.reset_mock()
            show(9,2)
            glow.panel.hide.assert_called_once()
            old_next.set_result((object(),-90,-90))
            show(9,2)
            self.assertEqual(glow.panel.show_decoration.call_count,1)
            self.assertIs(glow.pending[2],new)

    def test_sound_follows_each_presented_effect_and_its_own_onset(self):
        from unittest.mock import Mock
        from choice_glow_hud import ChoiceLights
        lights=ChoiceLights(self.fail)
        lights.slots=[Mock(),Mock(),Mock()]
        choices=((0,1,'gold','route'),(1,2,'gold','both'))
        args=(SimpleNamespace(),{'frames':[(),(),()]},choices,1,[{}, {}, {}],True)
        lights.slots[0].began = 10.
        lights.slots[1].began = 10.2
        with (patch.object(lights.audio, 'play') as player,
              patch('choice_glow_hud.time.monotonic', return_value=10.05) as clock):
            lights.slots[0].show.return_value=True
            lights.slots[1].show.return_value=False
            lights.show(*args)
            player.assert_not_called()
            clock.return_value = 10.10
            lights.show(*args)
            self.assertEqual(player.call_args.args[0].name, 'stage.wav')
            clock.return_value = 10.35
            lights.show(*args)
            player.assert_called_once()
            lights.slots[1].show.return_value=True
            clock.return_value = 10.51
            lights.show(*args)
            player.assert_called_once()
            clock.return_value = 10.52
            lights.show(*args)
            lights.show(*args)
            self.assertEqual([call.args[0].name for call in player.call_args_list], ['stage.wav', 'skill.wav'])

    def test_square_full_plate_without_reading_mask_at_recorded_peaks(self):
        import numpy as np
        import choice_square_light as fx
        for signal,index in [('win',78),('both',79),('route',20)]:
            def render(protect):
                image,dx,dy=fx.render(444,730,signal,index,protect=protect)
                self.assertEqual((dx,dy,image.size),(-282,-268,(1008,1152)))
                return np.frombuffer(image.bgra,np.uint8).reshape(1152,1008,4)
            original,protected=render(False),render(True)
            self.assertTrue(np.array_equal(original[:268],protected[:268]))
            self.assertGreater(int(original[:268].max()),30)
            np.testing.assert_array_equal(original,protected)
            self.assertTrue(np.all(protected[:,:,:3]<=protected[:,:,3,None]))

    def test_sound_tracks_visible_entry_once_per_offer(self):
        from unittest.mock import Mock
        from choice_glow_hud import ChoiceLights

        lights = ChoiceLights(self.fail)
        lights.slots = [Mock() for _ in range(3)]
        owner = SimpleNamespace(target_hwnd=1)
        rows = [{}, {}, {}]
        signals = [(0, 1, 'gold', 'route'), (1, 2, 'silver', 'win'), (2, 3, 'gold', 'both')]
        def show(visit, selected, **options):
            lights.show(owner, {'frames':[(), (), ()]}, selected, visit, rows,
                        interactive=options.pop('interactive', True), **options)
        with patch.object(lights.audio, 'play') as player:
            for slot in lights.slots:
                slot.show.return_value = False
            show(1, signals)
            player.assert_not_called()
            for slot in lights.slots:
                slot.show.return_value = True
                slot.began = 0.
            with patch('choice_glow_hud.time.monotonic', return_value=.25):
                show(1, signals)
                self.assertEqual([call.args[0].name for call in player.call_args_list], ['stage.wav'])
            show(1, signals)
            show(1, signals)
            lights.hide()
            show(1, signals)
            show(2, signals[:2])
            show(3, signals[:1], sound=False)
            show(3, signals[:1])
            show(4, signals[:1], interactive=False)
            show(4, signals[:1])
            paths = [call.args[0].name for call in player.call_args_list]
            self.assertEqual(paths, ['stage.wav', 'acquire.wav', 'skill.wav', 'stage.wav', 'acquire.wav', 'stage.wav'])

    def test_recommendation_sound_setting_preserves_display_preferences(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from choice_square_light import DEFAULT_STYLE
        from playbook_overlay import read_game_preferences
        with TemporaryDirectory() as directory:
            path = Path(directory)/'settings.json'
            initial = read_game_preferences(path, with_audio=True)
            self.assertEqual(initial[1], DEFAULT_STYLE)
            self.assertTrue(initial[-1])
            path.write_text('{"choiceLightStyle":"tier-motion","preserve_recommendation_text":false,'
                            '"recommendation_sound":false,"game_badge_identity":true}', encoding='utf-8')
            self.assertEqual(read_game_preferences(path)[1], DEFAULT_STYLE)
            self.assertEqual(read_game_preferences(path, with_audio=True), read_game_preferences(path)+(False,))
            self.assertTrue(read_game_preferences(path)[-1])

    def setUp(self):
        self.slots = [['胜率卡'], ['核心卡'], ['备选卡']]
        self.offer = {'heroId': 'test', 'slots': self.slots}
        self.rows = [
            {'id': i, 'tier': 'gold', 'best': i == 1, 'choiceContext': {'kind': 'augment'}}
            for i in range(1, 4)
        ]

    def choose(self, routes, *, following=False, observed=None, route=0):
        cards = tuple(SimpleNamespace(routes=matches) if matches else None for matches in routes)
        with patch('choice_glow_hud.match_offer', return_value=((), cards)):
            return recommendations(self.offer, self.rows, observed or self.slots, route if following else None)

    def test_split_winner_and_core(self):
        self.assertEqual(self.choose(((), ((0, True),), ((0, False),))),
                         ((0,1,'gold','win'), (1,2,'gold','route')))

    def test_double_hit_and_follow_filter(self):
        routes=(((0,True),), ((1,True),), ((1,False),))
        self.assertEqual(self.choose(routes), ((0,1,'gold','both'),(1,2,'gold','route')))
        self.assertEqual(self.choose(routes, following=True, route=1),
                         ((0,1,'gold','win'),(1,2,'gold','route')))

    def test_tied_absent_and_uncertain_cards(self):
        self.rows[1]['best']=True
        self.assertEqual(self.choose(((),(),())), ())
        self.assertEqual(self.choose(((),(),()),observed=[self.slots[0],[],self.slots[2]]), ())
        for field in ('recognizing','statisticsCurrent'):
            self.offer[field]=field=='recognizing'
            self.assertEqual(self.choose((((0,True),),(),())), ())
            del self.offer[field]

    def official_offer(self, tiers=('gold', 'silver', 'prismatic'),
                       rates=(.51, .61, .56)):
        self.offer['choiceContext'] = {'kind': 'augment', 'rankScope': 'per-candidate-tier'}
        self.offer['winrate'] = {
            'bestIds': [2], 'choiceContext': self.offer['choiceContext'],
        }
        for row, tier, rate, rank, total in zip(self.rows, tiers, rates, (1, 25, 5), (49, 66, 42)):
            row.update(tier=tier, wr=rate, games=10000, usable=True, measured=True,
                       currentSnapshot=True, low=False, ranked=True, rank=rank, total=total,
                       best=row['id'] == 2, choiceContext={'kind': 'augment', 'rankScope': 'tier'})

    def choose_official(self, routes, *, observed=None, followed=None):
        from choice_square_light import DEFAULT_STYLE

        cards = tuple(SimpleNamespace(routes=items) if items else None for items in routes)
        with patch('choice_glow_hud.match_offer', return_value=((), cards)):
            return recommendations(self.offer, self.rows, self.slots if observed is None else observed,
                                   followed, style=DEFAULT_STYLE)

    def test_released_style_compares_actual_holding_winrate_across_ordinary_tiers(self):
        self.official_offer()
        self.assertEqual(self.choose_official(((), (), ())), ((1, 2, 'silver', 'win'),))
        routes = (((0, True),), ((1, True),), ((1, False),))
        self.assertEqual(self.choose_official(routes), ((0, 1, 'gold', 'route'), (1, 2, 'silver', 'both')))
        self.assertEqual(self.choose_official(routes, followed=0),
                         ((0, 1, 'gold', 'route'), (1, 2, 'silver', 'win')))

    def test_released_style_uses_visible_rates_despite_legacy_best_ids(self):
        from panel_design import normalize, percent

        # 16.24, 2026-12-13 11:00. The old payload marked the middle card best.
        sample = [(1062, '全能龙魂', .539801, 2412, True),
                  (1243, '质变：混沌', .530362, 11577, False),
                  (3159, '登峰造极境', .454126, 21450, False)]
        context = {'kind': 'augment', 'rankScope': 'tier', 'poolId': 'prismatic'}
        self.slots = [[name] for _, name, *_ in sample]
        raw = [dict(id=i, name=name, tier='prismatic', choiceContext=context,
                    stat=dict(wr=wr, games=games, low=low))
               for i, name, wr, games, low in reversed(sample)]
        self.offer = dict(heroId=904, slots=self.slots, statisticsCurrent=True,
                          winrate=dict(bestIds=[1243], choiceContext=context, rows=raw))
        self.rows = normalize(self.offer, 'popup')['rows']
        self.assertEqual([percent(r['wr']) for r in self.rows], ['54.0%', '53.0%', '45.4%'])
        self.assertTrue(self.rows[0]['low'])
        self.assertEqual([r['best'] for r in self.rows], [True, False, False])
        self.assertEqual(self.choose_official(((), (), ())), ((0, 1062, 'prismatic', 'win'),))
        self.assertEqual(self.choose_official((((0, True),), (), ())), ((0, 1062, 'prismatic', 'both'),))

    def test_released_style_includes_all_low_sample_hands_and_matches_display_precision(self):
        self.official_offer(rates=(.5401, .5404, .53))
        self.assertEqual(self.choose_official(((), (), ())), ())
        self.offer['winrate']['bestIds'] = []
        for row in self.rows:
            row.update(low=True, usable=False, ranked=False)
        self.rows[2]['wr'] = .5409
        self.assertEqual(self.choose_official(((), (), ())), ((2, 3, 'prismatic', 'win'),))

    def test_released_style_rejects_ties_invalid_samples_and_other_choice_contexts(self):
        self.official_offer(rates=(.51, .61, .61))
        self.offer['winrate']['bestIds'] = [2, 3]
        self.assertEqual(self.choose_official(((), (), ((0, True),))), ((2, 3, 'prismatic', 'route'),))
        self.official_offer()
        self.rows[0].update(usable=False, measured=False, games=0)
        self.rows[2].update(usable=False, measured=False, wr=None)
        self.assertEqual(self.choose_official(((), (), ())), ())
        self.official_offer()
        self.offer['choiceContext']['rankScope'] = 'none'
        self.rows[1]['choiceContext'] = {'kind': 'theme_ability', 'rankScope': 'none'}
        self.assertEqual(self.choose_official(((), ((0, True),), ())), ())
        self.official_offer()
        self.offer['statisticsCurrent'] = False
        self.assertEqual(self.choose_official((((0, True),), (), ())), ((0, 1, 'gold', 'route'),))
        self.offer.pop('statisticsCurrent')
        self.assertEqual(self.choose_official(((), (), ()), observed=[*self.slots[:2], []]), ())

    def released_light_harness(self):
        from concurrent.futures import Future
        from unittest.mock import Mock
        from choice_glow_hud import ChoiceLights

        def submit(function, *args, **options):
            finished = Future()
            finished.set_result(function(*args, **options))
            return finished

        lights = ChoiceLights(lambda message: self.fail(message) if '失败' in message else None)
        for glow in lights.slots[:2]:
            glow.panel = Mock(desired=True)
            glow.digit_panel = Mock(desired=True)
            glow.worker = Mock()
            glow.worker.submit.side_effect = submit
        owner = SimpleNamespace(target_hwnd=1, target_rect=(0, 0, 1280, 720),
                                target_kind='game', mon={}, log_path=None)
        return lights, owner, {'frames': [(300, 100, 200, 330), (520, 100, 200, 330)]}

    def test_released_signals_render_native_clip_then_cycle_without_replaying(self):
        from choice_square_light import CLIPS, DEFAULT_STYLE, entry_frame_count

        cases = (('win', 'route', False, 'stage.wav', .099, 3),
                 ('both', 'both', False, 'skill.wav', .316, 19),
                 ('route', 'win', False, 'acquire.wav', .316, 19))
        for signal, clip_signal, protect, filename, onset, start in cases:
            with self.subTest(signal=signal):
                clip_name, _ = CLIPS[clip_signal]
                frame_count = entry_frame_count(clip_signal)
                self.assertEqual(clip_name + '.wav', filename)
                lights, owner, layout = self.released_light_harness()
                with (patch('choice_glow_hud.animations_enabled', return_value=True),
                      patch('choice_glow_hud.time.monotonic', return_value=10.) as clock,
                      patch('choice_glow_hud.square.render', return_value=(object(), 0, 0)) as entry,
                      patch('choice_glow_hud.square.render_tail', return_value=(object(), 25, 10)) as tail,
                      patch('choice_glow_hud.square.render_tail_cycle',
                            side_effect=lambda *args, initial, **kwargs:
                            (initial, (object(), 25, 10), (object(), 25, 10),
                             (object(), 25, 10), (object(), 25, 10), initial)) as cycle,
                      patch('choice_glow_hud.render_idle_digit') as sweep,
                      patch.object(lights.audio, 'play') as audio):
                    def show(interactive=True, ranked=True):
                        row = {'measured': True, 'ranked': ranked, 'rank': 17, 'total': 43}
                        lights.show(owner, layout, ((0, 5, 'gold', signal),), (1, 0), [row],
                                    interactive, style=DEFAULT_STYLE)

                    # Render returns the settled (already trimmed) tail at the
                    # final sample. Poll every displayed frame, not just the
                    # wall clock after a simulated multi-second UI stall.
                    entry.side_effect = lambda *args, **kw: (tail.return_value
                        if args[3] == frame_count-1 else (object(), 0, 0))
                    show()
                    self.assertEqual(entry.call_args_list[0].args[2:], (clip_signal, start))
                    audio.assert_not_called()
                    self.assertEqual(entry.call_args.kwargs['protect'], protect)
                    self.assertEqual(entry.call_args.kwargs['tier'], 'gold')
                    self.assertTrue(entry.call_args.kwargs['extend'])
                    for frame in range(start,frame_count):
                        clock.return_value = 10.02 + (frame-start)*PRESENT_FRAME_SECONDS
                        show()
                        self.assertEqual(lights.slots[0].entry_frame, frame)
                        if frame*PRESENT_FRAME_SECONDS < onset:
                            audio.assert_not_called()
                        else:
                            self.assertEqual(audio.call_args.args[0].name, filename)
                    self.assertEqual([c.args[3] for c in entry.call_args_list],list(range(start,frame_count)))
                    sweep.assert_not_called()
                    glow = lights.slots[0]
                    jobs = entry.call_count
                    tail.assert_not_called()
                    self.assertEqual(glow.panel.inline_anchor, (325, 110))
                    self.assertFalse(glow.playing)
                    self.assertEqual(glow.tail_alpha, 0)
                    cycle.assert_called_once()
                    image = glow.tail_image
                    clock.return_value += .4
                    show()
                    self.assertGreater(glow.tail_alpha, 0)
                    self.assertIs(glow.tail_image, image)
                    show(ranked=False)
                    self.assertIs(glow.tail_image, image)
                    tail.assert_not_called()
                    show(interactive=False)
                    self.assertIsNone(glow.drawn)
                    self.assertIsNone(glow.tail_image)
                    show(ranked=False)
                    show(ranked=False)
                    self.assertIsNotNone(glow.tail_image)
                    tail.assert_called_once_with(200, 330, clip_signal, bounds=(-300, -100, 980, 620), tier='gold', slot=0)
                    self.assertEqual(entry.call_count, jobs)
                    sweep.assert_not_called()
                    audio.assert_called_once()

    def test_fixed_parallel_upload_cost_and_small_jitter_keep_each_sample(self):
        from choice_square_light import DEFAULT_STYLE
        lights, owner, layout = self.released_light_harness()
        with (patch('choice_glow_hud.animations_enabled', return_value=True),
              patch('choice_glow_hud.time.monotonic', return_value=10.) as clock,
              patch('choice_glow_hud.square.render', side_effect=lambda w,h,s,i,**kw:(i,0,0)),
              patch.object(lights.audio,'play') as audio):
            def upload(_):
                # Second slot crosses the old rounding boundary after a 3.33 ms upload.
                clock.return_value += .2*PRESENT_FRAME_SECONDS
                return True

            def present(at):
                clock.return_value = at
                lights.show(owner, layout, ((0,1,'gold','win'),(1,2,'gold','route')),
                            (1,0), [{},{}], True, style=DEFAULT_STYLE)

            lights.slots[1].panel.show_decoration.side_effect = upload
            present(10.)
            for k in range(50):
                jitter = .0002*(-1)**k if k else 0.
                present(10.02+k*PRESENT_FRAME_SECONDS+jitter)
                self.assertEqual([g.entry_frame for g in lights.slots[:2]], [3+k,19+k])
            self.assertEqual([call.args[0].name for call in audio.call_args_list],
                             ['acquire.wav','stage.wav'])

    def test_fixed_stream_stalls_hold_time_and_never_replay_skipped_cues(self):
        from choice_square_light import DEFAULT_STYLE
        from unittest.mock import Mock
        lights,owner,layout = self.released_light_harness()
        with (patch('choice_glow_hud.animations_enabled',return_value=True),
              patch('choice_glow_hud.time.monotonic',return_value=20.) as clock,
              patch('choice_glow_hud.square.render',side_effect=lambda w,h,s,i,**kw:(i,0,0)),
              patch.object(lights.audio,'play') as audio):
            def present(at,card=9,visit=1):
                clock.return_value=at
                lights.show(owner,layout,((0,card,'gold','win'),),(visit,0),[{}],
                            True,style=DEFAULT_STYLE)
            glow=lights.slots[0]
            present(20.)
            self.assertLessEqual(len(glow.buffer),3)
            glow.panel.show_decoration.return_value=False
            present(20.02)
            self.assertIsNone(glow.entry_frame)
            glow.panel.show_decoration.return_value=True
            present(20.26)
            self.assertEqual(glow.entry_frame,3)
            text=Mock(visible=True)
            lights.keep_text_above(text)
            lights.keep_text_above(text)
            text.keep_above.assert_called_once_with(glow.panel.hwnd)
            present(20.52) # > 15 ticks lost
            self.assertEqual(glow.entry_frame,4)
            present(20.525) # no burst to catch up
            self.assertEqual(glow.entry_frame,4)
            audio.assert_not_called()
            for index in range(1,3):
                present(20.52 + index*PRESENT_FRAME_SECONDS)
            self.assertEqual(glow.entry_frame,6)
            audio.assert_called_once()
            present(20.64,card=10,visit=2)
            self.assertIsNone(glow.entry_frame)
            self.assertIsNone(glow.drawn)
            present(20.76,card=10,visit=2)
            self.assertEqual(glow.entry_frame,3)
            audio.assert_called_once()

    def test_fixed_decoder_backlog_is_bounded_and_cancelled_on_focus_loss(self):
        from concurrent.futures import Future
        from choice_square_light import DEFAULT_STYLE
        lights,owner,layout = self.released_light_harness()
        owner.target_rect=(0,0,3840,2160)
        layout['frames'][0]=(1600,390,640,1056)
        glow=lights.slots[0]
        jobs=[]
        def defer(*args,**kwargs):
            job=Future()
            jobs.append(job)
            return job
        glow.worker.submit.side_effect=defer
        with (patch('choice_glow_hud.animations_enabled',return_value=True),
              patch('choice_glow_hud.time.monotonic',return_value=1.) as clock,
              patch.object(lights.audio,'play') as audio):
            def present(at,focused=True):
                clock.return_value=at
                lights.show(owner,layout,((0,7,'prismatic','both'),),(1,0),[{}],
                            focused,style=DEFAULT_STYLE)
            present(1.)
            self.assertEqual(len(jobs),2)
            present(1.12)
            self.assertIsNone(glow.drawn)
            audio.assert_not_called()
            jobs[0].set_result((object(),0,0))
            present(1.20)
            self.assertEqual(glow.entry_frame,19)
            present(1.68)
            audio.assert_called_once()
            jobs[1].set_result((object(),0,0))
            present(1.70)
            self.assertEqual(glow.entry_frame,20)
            self.assertEqual(len(glow.buffer),2)
            present(1.71,False)
            self.assertTrue(all(job.cancelled() for job in jobs[2:]))
            self.assertFalse(glow.buffer)
            self.assertIsNone(glow.drawn)
            audio.assert_called_once()

    def test_real_clip_tails_have_bright_glints_and_continuous_handoff(self):
        import numpy as np
        import choice_square_light as square

        # Highest-win-rate middle card in the 1920×1080 gold selection replay.
        x, y, width, height = 800, 193, 321, 527
        bounds = (-x, -y, 1920-x, 1080-y)

        def canvas(layer, left, top):
            w, h = layer.size
            pixels = np.frombuffer(layer.bgra, np.uint8).reshape(h, w, 4)
            result = np.zeros((1080, 1920, 4), dtype=np.int16)
            result[y+top:y+top+h, x+left:x+left+w] = pixels
            return result

        for signal in square.CLIPS:
            with self.subTest(signal=signal):
                count = square.entry_frame_count(signal)
                options = dict(protect=signal != 'both', bounds=bounds)
                first = canvas(*square.render(width, height, signal, 0, **options))
                extended_first = canvas(*square.render(width, height, signal, 0, extend=True, **options))
                np.testing.assert_array_equal(first, extended_first)
                raw_end = canvas(*square.render(width, height, signal, count-2, **options))
                settled = canvas(*square.render_tail(width, height, signal, bounds=bounds))
                self.assertFalse(np.array_equal(raw_end,settled))
                end_frames = [canvas(*square.render(width, height, signal, index, extend=True, **options))
                              for index in range(count-4, count)]
                np.testing.assert_array_equal(end_frames[-1], settled)
                for previous, current in zip(end_frames, end_frames[1:]):
                    self.assertLessEqual(int(np.max(np.abs(previous-current))), 5)
                alpha = settled[:, :, 3]
                # Sustained light must be perceivable on the full card, rather
                # than a single low-alpha star lost at game scale.
                self.assertGreater(int(np.count_nonzero(alpha > 30)), 5000)
                self.assertGreater(int(alpha.sum()), 2_000_000)
                self.assertGreater(int(np.max(alpha)), 200)
                rank_y = y + round(height * .405)
                self.assertLessEqual(int(alpha[rank_y-10:rank_y+10, x+width//2-30:x+width//2+30].max()), 8)
                cycle = square.render_tail_cycle(width, height, signal, bounds=bounds)
                np.testing.assert_array_equal(canvas(*cycle[0]), settled)
                # The final sample now flows into frame zero instead of holding
                # a duplicate. The wrap must be as gentle as a normal step.
                jump = np.abs(canvas(*cycle[-1])-settled)
                self.assertGreater(int(jump.max()), 0)
                self.assertLess(float(jump.mean()), .5)
                self.assertGreater(int(np.max(np.abs(canvas(*cycle[1])-settled))), 0)
                self.assertEqual(square.tail_step(0.), 0)
                self.assertEqual(square.tail_step(square.TAIL_CYCLE_STEP), 1)
                self.assertEqual(square.tail_step(square.TAIL_CYCLE_STEP * len(cycle))%len(cycle), 0)

    def test_recorded_three_metals_keep_copy_clear_and_offset_adjacent_cards(self):
        from concurrent.futures import CancelledError
        from threading import Event
        import numpy as np
        import choice_square_light as fx
        for tier in fx.TIERS:
            stop=Event()
            cycle=fx.render_tail_cycle(321,527,'route',tier=tier,cancel_event=stop)
            self.assertEqual(len(cycle),fx.IDLE_LENGTH[tier])
            self.assertGreater(len(cycle)*fx.TAIL_CYCLE_STEP, 3.)
            def read(sample):
                image,x,y=sample
                p=np.frombuffer(image.bgra,np.uint8).reshape(*image.size[::-1],4)
                self.assertFalse(p[:-y-15].any())
                self.assertFalse(p[55-y:475-y,50-x:271-x].any())
                self.assertTrue((p[:,:,:3]<=p[:,:,3:]).all())
                return p
            first=read(cycle[0])
            other=read(fx.render_tail(321,527,'route',tier=tier,slot=1))
            self.assertFalse(np.array_equal(first,other))
            np.testing.assert_array_equal(read(cycle[len(cycle)//4]),other)
            stop.set()
            with self.assertRaises(CancelledError):
                cycle[2]

    def test_rank_sweep_stays_on_rank_numeral_in_native_three_and_four_card_replays(self):
        from pathlib import Path

        import numpy as np
        from card_presets import RANK_CENTER_Y, rank_06
        from choice_layout import locate, render_ranks
        from choice_native_light import render_idle_digit

        scenes = Path(__file__).resolve().parent/'research/display-logic-20261118/card-review/scene-assets'
        for count, filename in ((3, 'gold-full.webp'), (4, 'four-card-native-blue.png')):
            with Image.open(scenes/filename) as original:
                for viewport in ((1920, 1080), (3840, 2160)):
                    with self.subTest(viewport=viewport, cards=count):
                        native = original.resize(viewport, Image.Resampling.LANCZOS)
                        layout = locate(native, expected_count=count, footer_heights=[90] * count)
                        self.assertIsNotNone(layout)
                        frames = layout['frames']
                        self.assertEqual(len(frames), count)
                        rows = [{'ranked': True, 'measured': True, 'rank': number, 'total': 173}
                                for number in (1, 17, 107, 8)[:count]]
                        ranks, (rank_left, rank_top) = render_ranks(layout, rows)
                        ranks_alpha = np.asarray(ranks.getchannel('A'))
                        for (x, y, width, height), row in zip(frames, rows, strict=True):
                            numerator = rank_06(row, numerator_only=True).getchannel('A')
                            template_height = round(numerator.height * width / numerator.width)
                            numerator = numerator.resize((width, template_height), Image.Resampling.LANCZOS)
                            numbers = numerator.getbbox()
                            digits = np.asarray(numerator.crop(numbers)) >= 230
                            left, top, right, bottom = numbers
                            origin = round(height * RANK_CENTER_Y - template_height / 2)
                            original_digits = ranks_alpha[y+origin+top-rank_top:y+origin+bottom-rank_top,
                                                          x+left-rank_left:x+right-rank_left]
                            self.assertTrue(np.all(original_digits[digits] >= 230))
                            old_labels = rank_06(row).getchannel('A')
                            old_labels = old_labels.resize((width, template_height), Image.Resampling.LANCZOS)
                            labels = (np.asarray(old_labels) >= 64) & (np.asarray(numerator) == 0)
                            for phase in (0, 10, 22):
                                glyph, (gx, gy) = render_idle_digit(width, height, 'win', phase,
                                                                    (row['rank'], row['total']), tier='gold')
                                on_card = Image.new('L', (width, height))
                                on_card.paste(glyph.getchannel('A'), (gx, gy))
                                animated = np.asarray(on_card)
                                self.assertTrue(np.all(animated[origin+top:origin+bottom, left:right][digits] >= 230))
                                self.assertFalse(np.any((animated[origin:origin+template_height] >= 32) & labels))

    def test_released_same_visit_stops_on_occlusion_and_reenters_only_on_new_visit(self):
        from choice_square_light import DEFAULT_STYLE

        lights, owner, layout = self.released_light_harness()
        with (patch('choice_glow_hud.animations_enabled', return_value=True),
              patch('choice_glow_hud.time.monotonic', return_value=10.) as clock,
              patch('choice_glow_hud.square.render', return_value=(object(), 0, 0)) as entry,
              patch.object(lights.audio, 'play') as audio,
              patch.object(lights.audio, 'stop') as stop):
            def show(visit, card, routes):
                lights.show(owner, layout, ((0, card, 'gold', 'win'),) + routes, visit, [{}, {}], True,
                            style=DEFAULT_STYLE)

            def advance(visit, card, at, routes=()):
                for frame in range(37):
                    clock.return_value = at + frame*PRESENT_FRAME_SECONDS
                    show(visit, card, routes)

            advance((1, 0), 5, 10.)
            audio.assert_called_once()
            calls = entry.call_count
            lights.hide()
            stop.assert_called()
            advance((1, 0), 5, 11.)
            self.assertEqual(entry.call_count, calls)
            audio.assert_called_once()
            self.assertIsNotNone(lights.slots[0].tail_image)
            self.assertFalse(lights.slots[0].playing)
            advance((2, 0), 6, 12.)
            self.assertEqual(audio.call_count, 2)
            self.assertGreater(entry.call_count, calls)
            win_jobs = sum(call.args[0] is entry for call in lights.slots[0].worker.submit.call_args_list)
            advance((2, 1), 6, 13., routes=((1, 8, 'silver', 'route'),))
            self.assertEqual([call.args[0].name for call in audio.call_args_list],
                             ['stage.wav', 'stage.wav', 'acquire.wav'])
            self.assertEqual(sum(call.args[0] is entry for call in
                                 lights.slots[0].worker.submit.call_args_list), win_jobs)
            self.assertGreater(lights.slots[1].worker.submit.call_count, 0)

    def test_detector_gap_resumes_existing_dual_hit_and_plays_the_bound_sound_once(self):
        from choice_square_light import DEFAULT_STYLE

        lights, owner, layout = self.released_light_harness()
        card = ((0, 3116, 'gold', 'both'),)
        with (patch('choice_glow_hud.animations_enabled', return_value=True),
              patch('choice_glow_hud.time.monotonic', return_value=10.) as clock,
              patch('choice_glow_hud.square.render', return_value=(object(), 0, 0)) as render,
              patch.object(lights.audio, 'play') as audio):
            def show(at):
                clock.return_value = at
                lights.show(owner, layout, card, (1, 0), [{}], True, style=DEFAULT_STYLE)

            show(10.)
            show(10.02)
            for k in range(1,6):
                show(10.02+k*PRESENT_FRAME_SECONDS)
            lights.suspend_detection(now=10.12)
            self.assertIsNone(lights.slots[0].drawn)
            show(10.55)
            audio.assert_called_once()
            self.assertGreater(render.call_args.args[-1], 19)
            show(10.57)
            for k in range(1,14):
                show(10.57+k*PRESENT_FRAME_SECONDS)
            audio.assert_called_once()
            show(10.57+14*PRESENT_FRAME_SECONDS)
            self.assertEqual(audio.call_args.args[0].name, 'skill.wav')
            lights.suspend_detection(now=10.81)
            show(10.91)
            show(11.)
            audio.assert_called_once()

    def test_layout_refresh_before_first_frame_keeps_real_entry_and_one_sound(self):
        from choice_square_light import DEFAULT_STYLE

        lights, owner, layout = self.released_light_harness()
        selected = ((0, 3116, 'gold', 'win'),)
        with (patch('choice_glow_hud.animations_enabled', return_value=True),
              patch('choice_glow_hud.time.monotonic', return_value=10.) as clock,
              patch('choice_glow_hud.square.render', return_value=(object(), 0, 0)) as entry,
              patch.object(lights.audio, 'play') as audio):
            def show(at):
                clock.return_value = at
                lights.show(owner, layout, selected, (1, 0), [{}], True, style=DEFAULT_STYLE)

            show(10.)  # Frame queued, but not yet submitted to the window.
            self.assertIsNone(lights.slots[0].drawn)
            lights.keep_during_layout()
            show(10.02)
            show(10.04)  # First frame presented.
            self.assertIsNotNone(lights.slots[0].drawn)
            for k in range(1,8):
                show(10.04+k*PRESENT_FRAME_SECONDS)
            self.assertEqual([call.args[0].name for call in audio.call_args_list], ['stage.wav'])
            jobs = entry.call_count
            lights.keep_during_layout()
            show(10.18)
            show(10.20)
            self.assertGreater(entry.call_count, jobs)
            audio.assert_called_once()

    def test_long_detector_gap_and_user_occlusion_discard_pending_admission(self):
        from choice_square_light import DEFAULT_STYLE

        for user_occlusion in (False, True):
            with self.subTest(user_occlusion=user_occlusion):
                lights, owner, layout = self.released_light_harness()
                with (patch('choice_glow_hud.animations_enabled', return_value=True),
                      patch('choice_glow_hud.time.monotonic', return_value=10.) as clock,
                      patch('choice_glow_hud.square.render', return_value=(object(), 0, 0)) as render,
                      patch.object(lights.audio, 'play') as audio):
                    def show(at):
                        clock.return_value = at
                        lights.show(owner, layout, ((0, 3116, 'gold', 'win'),), (1, 0), [{}],
                                    True, style=DEFAULT_STYLE)

                    show(10.)
                    show(10.02)
                    lights.suspend_detection(now=10.12)
                    if user_occlusion:
                        lights.hide()
                    admitted_frames = render.call_count
                    show(10.35 if user_occlusion else 10.85)
                    show(11.)
                    self.assertEqual(render.call_count, admitted_frames)
                    audio.assert_not_called()

    def test_confirmed_same_hand_waits_for_layout_without_consuming_ocr_budget(self):
        from choice_square_light import DEFAULT_STYLE

        lights, owner, layout = self.released_light_harness()
        selected = ((0, 3116, 'gold', 'both'),)
        with (patch('choice_glow_hud.animations_enabled', return_value=True),
              patch('choice_glow_hud.time.monotonic', return_value=10.) as clock,
              patch('choice_glow_hud.square.render', return_value=(object(), 0, 0)) as entry,
              patch.object(lights.audio, 'play') as audio):
            def show(at):
                clock.return_value = at
                lights.show(owner, layout, selected, (1, 0), [{}], True, style=DEFAULT_STYLE)

            show(10.)
            show(10.02)
            for k in range(1,6):
                show(10.02+k*PRESENT_FRAME_SECONDS)
            lights.suspend_detection(now=10.12, evidence_at=10.11)
            active_jobs = entry.call_count
            lights.confirm_detection_recovery(now=10.63, evidence_at=10.41)
            show(10.94)
            self.assertGreater(entry.call_count, active_jobs)
            audio.assert_called_once()
            show(10.96)
            audio.assert_called_once()
            for k in range(1,15):
                show(10.96+k*PRESENT_FRAME_SECONDS)
            self.assertEqual([call.args[0].name for call in audio.call_args_list], ['skill.wav'])

    def test_same_hand_cannot_reset_ocr_budget_by_alternating_partial_reads(self):
        from choice_square_light import DEFAULT_STYLE

        lights, owner, layout = self.released_light_harness()
        selected = ((0, 3116, 'gold', 'both'),)
        with (patch('choice_glow_hud.animations_enabled', return_value=True),
              patch('choice_glow_hud.time.monotonic', return_value=10.) as clock,
              patch('choice_glow_hud.square.render', return_value=(object(), 0, 0)) as entry,
              patch.object(lights.audio, 'play') as audio):
            def show(at):
                clock.return_value = at
                lights.show(owner, layout, selected, (1, 0), [{}], True, style=DEFAULT_STYLE)

            show(10.)
            show(10.02)
            admitted = entry.call_count
            lights.suspend_detection(now=10.12, evidence_at=10.10)
            lights.confirm_detection_recovery(now=10.43, evidence_at=10.43)
            lights.suspend_detection(now=10.48, evidence_at=10.46)
            lights.confirm_detection_recovery(now=10.78, evidence_at=10.78)
            show(10.90)
            show(11.60)
            self.assertEqual(entry.call_count, admitted)
            audio.assert_called_once()

    def test_released_offer_identity_uses_verified_cards_and_confirmed_closure(self):
        from overlay_policy import DisplayPolicy

        self.official_offer()
        policy = DisplayPolicy()
        visit = policy.recommendation_visit
        first = visit.observe(100, 'test', self.offer, self.rows, self.slots)
        self.assertIsNotNone(first)
        self.assertIsNone(visit.observe(100, 'test', self.offer, self.rows, [*self.slots[:2], []]))
        self.assertIsNone(visit.observe(100, 'test', dict(self.offer, recognizing=True), self.rows, self.slots))
        policy.observe_choice(dict(event='choice_observation', state='NONE', t=10.))
        self.assertEqual(visit.observe(100, 'test', dict(self.offer, offerId=7), self.rows, self.slots), first)
        replaced_rows = [*self.rows[:2], dict(self.rows[2], id=7)]
        replaced_slots = [*self.slots[:2], ['重掷后']]
        replaced_offer = dict(self.offer, slots=replaced_slots, offerId=7)
        changed = visit.observe(100, 'test', replaced_offer, replaced_rows, replaced_slots)
        self.assertGreater(changed, first)
        self.assertEqual(visit.observe(100, 'test', replaced_offer, replaced_rows, replaced_slots), changed)
        policy.observe_choice(dict(event='choice_observation', state='NONE', t=11., confirmedClose=True))
        self.assertGreater(visit.observe(100, 'test', replaced_offer, replaced_rows, replaced_slots), changed)

    def test_appearance_completed_and_reroll(self):
        from unittest.mock import Mock
        owner=SimpleNamespace(target_hwnd=1,target_kind='game',target_rect=(0,0,1280,720),mon={},log_path=None)
        frames=[(30,12,100,165)]
        first=(0,101,'gold','both')
        glow=ChoiceGlow(self.fail)
        glow.panel=Mock(visible=True)
        frame=Image.new('RGBA',(110,175))
        with (patch('choice_glow_hud.time.monotonic',return_value=20.) as mono,
              patch('choice_glow_hud.animations_enabled',return_value=True),
              patch('choice_glow_hud.render_entry_upload',return_value=(frame,5,3)) as entry):
            glow.show(owner,frames,first,1,interactive=False)
            self.assertEqual(entry.call_args.args[4],tier_duration('both')-1)
            mono.return_value=30.
            glow.show(owner,frames,first,1)
            self.assertEqual(entry.call_args.args[2:5],('gold','both',0))
            mono.return_value=30.334
            glow.show(owner,frames,first,1)
            self.assertEqual(entry.call_args.args[4],20)
            mono.return_value=36.
            glow.show(owner,frames,first,1)
            self.assertEqual(entry.call_args.args[4],tier_duration('both')-1)
            count=entry.call_count
            mono.return_value+=2
            glow.show(owner,frames,first,1)
            self.assertEqual(count,entry.call_count)
            glow.hide()
            glow.show(owner,frames,first,1)
            self.assertEqual(entry.call_args.args[4],tier_duration('both')-1)
            glow.show(owner,frames,first,2)
            self.assertEqual(entry.call_args.args[4],0)
            glow.show(owner,frames,first,2,style='frame-fold')
            self.assertEqual(entry.call_args.kwargs['style'],'frame-fold')
            self.assertEqual(entry.call_args.args[4],0)
            with patch('choice_glow_hud.animations_enabled',return_value=False):
                glow.show(owner,frames,first,3)
                self.assertEqual(entry.call_args.args[4],tier_duration('both')-1)

    def test_live_tiers_change_shape_and_color_at_sixty_distinct_samples(self):
        from choice_tier_light import CONTACT, FPS, STYLES, render
        self.assertEqual(PRESENT_FRAME_SECONDS,1/60)
        for signal,contact in CONTACT.items():
            split = round(contact*FPS*.7)
            shapes = set()
            for tier in STYLES:
                old = render(tier,signal,split)
                current = render(tier,signal,split+1)
                self.assertNotEqual(old.tobytes(),current.tobytes())
                shapes.add(current.getchannel('A').tobytes())
            self.assertEqual(len(shapes),3)

    def test_decorative_window_does_not_block_name_capture(self):
        windows = {win_overlay.PANEL_TITLE: 1, win_overlay.GLOW_TITLE: 2, win_overlay.TAIL_TITLE: 3}

        def find(_, after, cls, title):
            return 0 if after else windows[title]

        def bounds(hwnd, ptr):
            ptr._obj.left, ptr._obj.right = {1: (10, 30), 2: (100, 400), 3: (200, 260)}[hwnd]
            ptr._obj.top, ptr._obj.bottom = 0, 150
            return True

        with (
            patch.object(win_overlay.u32, 'FindWindowExW', side_effect=find),
            patch.object(win_overlay.u32, 'IsWindowVisible', return_value=True),
            patch.object(win_overlay.u32, 'GetWindowRect', side_effect=bounds),
        ):
            self.assertEqual(win_overlay.visible_panel_rects(),
                             [(10, 0, 30, 150), (100, 0, 400, 150), (200, 0, 260, 150)])
            self.assertEqual(win_overlay.visible_panel_rects(include_decoration=False),
                             [(10, 0, 30, 150)])
            self.assertEqual(win_overlay.choice_visibility_occlusions(),
                             ([(10, 0, 30, 150), (100, 0, 400, 150)], [(200, 0, 260, 150)]))

    def test_two_idle_cycles_change_only_numerator_and_its_local_halo(self):
        from choice_native_light import render_idle, render_idle_digit, IDLE_FRAMES
        from PIL import ImageChops
        width,height = 322,529
        for signal in ('both','win','route'):
            for rank in ((1,36),(17,36)):
                frames=[]
                for i in range(2*IDLE_FRAMES+1):
                    image,pad = render_idle(width,height,'gold',signal,i,rank)
                    gray = image.convert('RGB').convert('L')
                    frames.append(gray)
                self.assertEqual(frames[0].tobytes(),frames[IDLE_FRAMES].tobytes())
                for i in range(IDLE_FRAMES):
                    self.assertEqual(frames[i].tobytes(),frames[i+IDLE_FRAMES].tobytes())
                glyph,(x,y)=render_idle_digit(width,height,signal,0,rank)
                self.assertLess(glyph.width*glyph.height,width*height*.025)
                guard=Image.new('L',frames[0].size)
                guard.paste(255,(pad+x,pad+y,pad+x+glyph.width,pad+y+glyph.height))
                seen=set()
                for current in frames[1:IDLE_FRAMES]:
                    diff=ImageChops.difference(current,frames[0])
                    self.assertIsNone(ImageChops.subtract(diff,guard).getbbox())
                    seen.add(diff.tobytes())
                self.assertGreater(len(seen),16)

    def test_rank_light_presets_keep_the_pale_gold_ink(self):
        from choice_native_light import IDLE_FRAMES, IDLE_STYLES, _idle_shape, render_idle_digit
        import numpy as np

        width, height, rank = 322, 529, (1, 31)
        ink, _, _, _, _ = _idle_shape(width, rank)
        strokes = ink >= .99
        samples = []
        for style in IDLE_STYLES:
            cycle = np.array([
                np.asarray(render_idle_digit(width, height, 'both', phase, rank, style)[0])[strokes, :3]
                for phase in range(IDLE_FRAMES)
            ])
            self.assertTrue(np.all(cycle >= (239, 214, 160)), style)
            self.assertGreater(np.ptp(cycle[:, :, 2].mean(axis=1)), 25, style)
            samples.append(cycle.tobytes())
        self.assertEqual(len(set(samples)), len(IDLE_STYLES))

    def test_idle_clock_reuses_outer_window_and_respects_focus_and_reopen(self):
        from unittest.mock import Mock
        from choice_native_light import IDLE_FRAME_SECONDS
        owner=SimpleNamespace(target_hwnd=1,target_kind='game',target_rect=(0,0,1280,720),mon={},log_path=None)
        glow=ChoiceGlow(self.fail)
        glow.panel=Mock(visible=True)
        glow.digit_panel=Mock(visible=True)
        with (patch('choice_glow_hud.time.monotonic',return_value=10.) as clock,
              patch('choice_glow_hud.animations_enabled',return_value=True)):
            def show(visit='a',focused=True):
                glow.show(owner,[(60,22,215,351)],(0,1,'gold','route'),visit,interactive=focused,rank=(17,36))
            show()
            end=10.+tier_duration('route')*PRESENT_FRAME_SECONDS
            for i in range(61):
                clock.return_value=end+i*IDLE_FRAME_SECONDS+.001
                show()
            self.assertEqual(glow.panel.show_decoration.call_count,2)
            calls=glow.digit_panel.show_decoration.call_args_list
            self.assertEqual(len(calls),61)
            self.assertLess(calls[0].args[0].width*calls[0].args[0].height,215*351*.025)
            self.assertEqual(calls[0].args[0].tobytes(),calls[60].args[0].tobytes())
            self.assertNotEqual(calls[0].args[0].tobytes(),calls[21].args[0].tobytes())
            show(focused=False)
            self.assertFalse(glow.idle_playing)
            show(visit='b')
            self.assertTrue(glow.playing)
            self.assertFalse(glow.idle_playing)
            glow.hide()
            self.assertIsNone(glow.digit_drawn)
            with patch('choice_glow_hud.animations_enabled',return_value=False):
                show(visit='c')
                clock.return_value+=10
                show(visit='c')
                self.assertFalse(glow.idle_playing)


class ArchivedChoiceAtlasTest(unittest.TestCase):
    """Exercise offline review assets retained in the source tree."""

    def test_quest_light_passes_from_entry_to_loop_and_freezes_when_unfocused(self):
        from unittest.mock import Mock
        from choice_native_light import quest_timing
        owner=SimpleNamespace(target_hwnd=1,target_kind='game',target_rect=(0,0,1280,720),mon={},log_path=None)
        glow=ChoiceGlow(self.fail)
        glow.panel=Mock(visible=True)
        args=(owner,[(10,15,180,295)],(0,123,'silver','route'),1)
        timing=quest_timing()
        entry_end=timing['signals']['route']['frames']
        with (patch('choice_glow_hud.animations_enabled',return_value=True),
              patch('choice_glow_hud.time.monotonic',return_value=10.),
              patch('choice_glow_hud.render_entry_upload',return_value=(object(),5,3)) as draw):
            glow.show(*args,now=10.,style='quest-rim')
            self.assertEqual(draw.call_args.args[3:5],('route',0))
            for frames in (0,1,timing['idleFrames'],2*timing['idleFrames']+29):
                glow.show(*args,now=10.+(entry_end+frames+.25)*PRESENT_FRAME_SECONDS,style='quest-rim')
                self.assertEqual(draw.call_args.args[3:6],('idle',(timing['idleOffset']+frames)%timing['idleFrames'],None))
            glow.show(*args,now=30.,style='quest-rim',interactive=False)
            self.assertEqual(draw.call_args.args[3:5],('route',entry_end-1))
            self.assertFalse(glow.playing)

    def test_three_real_assets_keep_light_continuous_behind_the_title(self):
        from choice_native_light import render
        from PIL import ImageChops
        atlases=[]
        for signal in ('both','win','route'):
            index=7 if signal=='route' else 21
            self.assertGreater(duration(signal),index)
            image,pad=render(232,386,'gold',signal,index,(13,64))
            alpha=image.getchannel('A')
            title=alpha.crop((pad+30,pad+170,pad+200,pad+196))
            self.assertGreater(title.getextrema()[1], 0)
            self.assertLess(title.getextrema()[1], 90)
            self.assertGreater(alpha.getextrema()[1],110)
            self.assertGreater(alpha.crop((pad-4,pad+80,pad+12,pad+150)).getextrema()[1],15)
            atlases.append(image)
        self.assertIsNotNone(ImageChops.difference(atlases[0],atlases[1]).getbbox())

    def test_all_three_impacts_light_only_the_true_06_numerator(self):
        from PIL import ImageChops
        from card_presets import RANK_CENTER_Y, rank_06
        from choice_native_light import render
        from choice_layout import render_ranks
        width,height = 322,529
        for rank in (1,17):
            row = dict(ranked=True, measured=True, rank=rank, total=36)
            for footer in (90,180):
                bands = [(0,height-footer,width,height)]
                _, (_, rank_top) = render_ranks({'frames':[(0,0,width,height)],'bands':bands},[row])
                self.assertLess(rank_top, height*.405)
                for signal,peak in (('route',7),('both',22),('win',22)):
                    lit,pad = render(width,height,'gold',signal,peak,(rank,36))
                    unlettered,_ = render(width,height,'gold',signal,peak)
                    # Compare composited RGB. Source alpha is saturated by the
                    # brightest particles at the center of a double hit.
                    ground=Image.new('RGBA',lit.size,(4,12,18,255))
                    a=Image.alpha_composite(ground,lit).convert('RGB')
                    b=Image.alpha_composite(ground,unlettered).convert('RGB')
                    changed=ImageChops.difference(a,b)
                    glyph=rank_06(row,numerator_only=True).getchannel('A')
                    glyph=glyph.resize((width,round(glyph.height*width/glyph.width)),Image.Resampling.LANCZOS)
                    y=pad+round(height*RANK_CENTER_Y-glyph.height/2)
                    left,top,right,bottom=glyph.getbbox()
                    ink=(pad+left,y+top,pad+right,y+bottom)
                    evidence=changed.getbbox()
                    self.assertTrue(all(abs(a-b)<=3 for a,b in zip(ink,evidence)), (signal,ink,evidence))
                    self.assertGreater(max(ch for _,ch in changed.crop(ink).getextrema()),100)
                    self.assertTrue(all(lit.getchannel('A').crop(box).getextrema()[1]>20 for box in (
                        (pad-2,pad+100,pad+14,pad+170),
                        (pad+width-14,pad+100,pad+width+2,pad+170),
                        (pad+90,pad-2,pad+160,pad+14),
                        (pad+90,pad+height-14,pad+160,pad+height+2))))

if __name__ == '__main__':
    unittest.main()
