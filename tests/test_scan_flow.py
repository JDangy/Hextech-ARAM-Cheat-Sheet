"""Behavioral checks for page-gated capture, fast advice and low-cost idle work."""
import unittest
from unittest.mock import patch
from PIL import Image,ImageDraw,ImageFont
from scan_gate import ScanGate,ScanWindow
from scan_flow import ChoiceObservation,NameSchedule,page_visible,page_frames,intersects
from live_advisor import Advisor,ChoicePublisher


def row(t=0,slots=('甲','乙','丙'),**extra):
    return dict(t=t,gt=t,lv=7,sim=.99,s1=[slots[0]],s2=[slots[1]],s3=[slots[2]],**extra)


class Flow(unittest.TestCase):
    def test_birth_and_respawn_can_extend_but_never_reset_the_opening(self):
        gate = ScanGate()
        self.assertFalse(gate.observe(0, 2))
        self.assertTrue(gate.observe(1, 3))
        self.assertEqual(gate.probe_every(1), .1)
        self.assertTrue(gate.frames_due(1, None))
        self.assertFalse(gate.frames_due(1.1, 1))
        self.assertTrue(gate.frames_due(1.2, 1))
        self.assertTrue(gate.observe(3, 4, True))
        self.assertEqual(gate.trigger_until, 16)
        self.assertTrue(gate.observe(14, 4, False))
        self.assertFalse(gate.observe(17, 4, False))
        self.assertEqual(gate.trigger_until, 19)
        self.assertEqual(gate.probe_every(19), .5)
        self.assertTrue(gate.frames_due(19, 18.9))
        direct = ScanGate()
        direct.observe(0, 3)
        self.assertEqual(direct.trigger_until, 15)

    def test_delayed_death_and_level_ups_preserve_pending_until_closed(self):
        gate = ScanGate()
        gate.observe(0, 10)  # Mid-game join
        self.assertEqual(gate.pending, set())
        self.assertEqual(gate.probe_every(4), .1)
        self.assertEqual(gate.probe_every(5), 3.)
        self.assertTrue(gate.observe(10, 11))
        self.assertFalse(gate.observe(60, 14))
        self.assertEqual(gate.probe_every(177), .5)
        self.assertTrue(gate.observe(178, 14, True))
        self.assertEqual(gate.probe_every(182), .1)
        self.assertEqual(gate.probe_every(183), .25)
        self.assertTrue(gate.observe(185, 16, True))
        self.assertEqual(gate.pending, {11, 15})
        gate.page(186, True, button=True)
        self.assertEqual(gate.probe_every(186), .12)
        gate.ordinary_seen = True
        for now in (186.12, 186.24, 186.36):
            gate.page(now, False, button=False)
        self.assertEqual(gate.pending, {15})
        self.assertEqual(gate.probe_every(191), .25)

    def test_confirmed_close_then_quiet_death_and_next_level(self):
        gate = ScanGate()
        gate.observe(0, 3)
        gate.page(1, True, button=True)
        gate.ordinary_seen = True
        for now in (1.12, 1.24, 1.36):
            gate.page(now, False, button=False)
        self.assertEqual(gate.probe_every(9.35), .5)
        self.assertFalse(gate.observe(10, 5, True))
        self.assertEqual(gate.probe_every(10), 3.)
        self.assertTrue(gate.frames_due(10, 7))
        self.assertTrue(gate.observe(11, 7, True))
        self.assertEqual(gate.probe_every(11), .1)
        self.assertTrue(gate.observe(13, 7, False))
        self.assertEqual(gate.trigger_until, 18)
        self.assertEqual(gate.probe_every(18), .5)

    def test_real_shard_labels_bypass_augment_matching(self):
        from ocr_cards import match_name, stat_shard_title
        for name in ('法术穿透碎片','生命值与体型碎片','全能吸血碎片','力量碎片','暴击碎片','法术强度碎片'):
            self.assertEqual(stat_shard_title(name), name)
            self.assertIsNone(match_name(name))
        self.assertIsNone(stat_shard_title('珠光护手'))
        self.assertEqual(match_name('珠光护手')[1], 1.)

    def test_folded_opener_and_dark_tooltip_keep_the_same_ordinary_offer(self):
        from button import button_state
        button = Image.new('RGB',(415,135),(8,12,16))
        self.assertIsNone(button_state(button,.06))
        self.assertIsNone(button_state(Image.new('RGB',button.size,'grey'),.01))
        self.assertIs(button_state(button,.99),True)
        game = Image.linear_gradient('L').convert('RGB')
        self.assertIsNone(button_state(game,.38))
        self.assertIs(button_state(game,.07),False)
        gate=ScanGate()
        gate.observe(0,7)
        gate.page(0,True,button=True)
        gate.ordinary_seen=True
        for i in range(1,151):
            # An interrupted view in the middle of an 18 s fold.
            raw = None if i in (50,51,52) else i not in (35,36,149,150)
            self.assertFalse(gate.page(i*.12,False,button=raw))
            self.assertTrue(gate.open and gate.hidden)
            self.assertIn(7,gate.pending)
        self.assertFalse(gate.page(18.12,True,button=True))
        self.assertFalse(gate.hidden)
        self.assertEqual(gate.cur,7)
        self.assertEqual(gate.mode(18.12),'scan')

    def test_missing_card_button_alone_or_interrupted_view_never_confirms_close(self):
        gate=ScanGate()
        gate.observe(0,3)
        gate.page(0,True,button=True)
        gate.ordinary_seen=True
        for i in range(1,10):
            self.assertFalse(gate.page(i*.12,True,button=False))
        for t in (1.2,1.32):
            self.assertFalse(gate.page(t,False,button=False))
        gate.interrupt()  # Tab / loss of foreground
        for t in (1.44,1.56,2.4,2.52):
            self.assertFalse(gate.page(t,False,button=False))
        self.assertTrue(gate.page(2.64,False,button=False))
        self.assertEqual(gate.acquisition,{3:'unknown'})
        self.assertFalse(gate.page(2.76,False,button=False))
        gate.page(3.,True,button=True)
        self.assertTrue(gate.open and not gate.hidden)

    def test_unverified_titles_shards_and_unseen_opener_cannot_exhaust_level(self):
        for seen,ordinary in ((False,True),(True,False),(False,False)):
            gate=ScanGate()
            gate.observe(0,3)
            gate.page(0,True,button=seen)
            gate.ordinary_seen=ordinary
            for t in (.12,.24,.36):
                self.assertFalse(gate.page(t,False,button=False))
            self.assertFalse(gate.open)
            self.assertIn(3,gate.pending)
            self.assertFalse(gate.acquisition)

    def test_press_samples_only_the_title_strip_and_rejects_blank_capture(self):
        from choice_layout import viewport_frames
        from overlay import choice_exit_pixels
        import numpy as np
        rect=(0,0,1920,1080)
        for n in (3,4):
            frames=viewport_frames(1920,1080,n)
            class Capture:
                blank=False
                def grab(self,box):
                    self.box=box
                    pixels=np.zeros((box['height'],box['width'],4),dtype=np.uint8)
                    if not self.blank:
                        pixels[:,:box['width']//2,1]=60
                    return pixels
            capture=Capture()
            with patch('choice_layout._visible_reroll', side_effect=AssertionError):
                self.assertTrue(choice_exit_pixels(capture,rect,frames,0))
                self.assertLess(capture.box['height'],50)
                capture.blank=True
                self.assertFalse(choice_exit_pixels(capture,rect,frames,0))

    def test_visible_secondary_focus_game_can_open_first_or_next_offer(self):
        # The game started while the other display already owned focus.
        rect=(0,0,1920,1080)
        target=(11,rect,'game')
        visible={target}
        window=ScanWindow(lambda:(11,rect), lambda hwnd:81,
                          lambda value,pid:value if value in visible and pid==81 else None)
        gate=ScanGate()
        gate.observe(1,3)
        for now in (1.,2.):
            self.assertFalse(gate.open)
            self.assertEqual(window.resolve(None,now), target)
            gate.page(now,True,button=True)
            self.assertTrue(window.still_visible(target,None))
            for offset in (.12, .24, .36):
                gate.page(now+offset,False,button=False)
        visible.clear()
        self.assertIsNone(window.resolve(None,3.))
        self.assertFalse(window.still_visible(target,None))

    def test_passive_game_geometry_and_pid_are_rechecked_after_focus_loss(self):
        old=(11,(0,0,1920,1080),'game')
        after=(11,(-1920,0,0,1080),'game')
        from unittest.mock import Mock
        finder=Mock(return_value=after[:2])
        verifier=Mock(side_effect=lambda target,pid:target if target==after and pid==82 else None)
        window=ScanWindow(finder,lambda hwnd:82,verifier)
        self.assertEqual(window.resolve(old,1),old)
        self.assertEqual(window.resolve(None,2),after)
        self.assertFalse(window.still_visible(old,None))
        self.assertEqual(window.resolve(None,3),after)
        finder.assert_called_once()
        verifier.side_effect=lambda target,pid:None
        self.assertIsNone(window.resolve(None,3.2))
        self.assertIsNone(window.resolve(None,3.3))
        self.assertEqual(finder.call_count,2)

    def test_suspending_covered_offer_preserves_pending_node_and_revokes_old_identity(self):
        gate=ScanGate();gate.observe(10.,3);gate.page(10.,True,button=True)
        obs=ChoiceObservation()
        before=obs.emit(10.,['王冠之重','暴击律动','屹立不倒'])
        gate.suspend_page()
        self.assertFalse(gate.open)
        self.assertIn(3,gate.pending)
        self.assertEqual(obs.emit(11.)['state'],'NONE')
        gate.page(12.,True,button=True)
        after=obs.emit(12.,[None,None,None])
        self.assertNotEqual(after['offerId'],before['offerId'])
        self.assertEqual(after['visible_slots'],[[],[],[]])

    def test_single_changed_glyph_in_long_catalog_name_revokes_identity(self):
        for size in (14,24,43):
            font = ImageFont.truetype('C:/Windows/Fonts/msyhbd.ttc', size)
            w, h = size*12, size*2
            frames = [(0,0,w,h)]
            def band(name):
                im = Image.new('L',(w,h),15)
                ImageDraw.Draw(im).text((w//2,h//2),name,fill=230,font=font,anchor='mm')
                return im
            schedule = NameSchedule()
            first, second = '更万用的瞄准镜', '最万用的瞄准镜'
            original, swapped = band(first), band(second)
            schedule.observe_titles(original,frames)
            schedule.recognized(1,True,.01,((first,),),True)
            self.assertEqual(schedule.visible_names,[first])
            self.assertFalse(schedule.still_current(swapped,frames,0,set()))
            schedule.observe_titles(swapped,frames)
            self.assertEqual(schedule.visible_names,[None])
            self.assertTrue(schedule.due(swapped,1.02))

    def test_swap_capture_clock_preserves_tooltip_and_heartbeat(self):
        seen = ChoiceObservation()
        old, masked, fresh = ['A','B','C'], ['A',None,'C'], ['A','D','C']
        self.assertEqual(seen.emit(5, old)['appearanceAt'], 5)
        seen.emit(7, masked)
        self.assertEqual(seen.emit(8, old)['appearanceAt'], 5)
        seen.emit(9, masked)
        self.assertEqual(seen.emit(10, fresh)['appearanceAt'], 9)
        self.assertEqual(seen.emit(12, fresh)['appearanceAt'], 9)

    def test_inlays_clipping_the_rails_never_close_a_stable_choice(self):
        import numpy as np
        from choice_layout import viewport_frames
        rect=(-1280,90,0,810)
        class Capture:
            def grab(inner,box):
                x,y,w,h=(box[k] for k in ('left','top','width','height'))
                self.assertFalse(any(intersects((x,y,x+w,y+h),r) for r in covers))
                return np.asarray(frame.crop((x-rect[0],y-rect[1],x+w-rect[0],y+h-rect[1])))[:,:,::-1]
        for count in (3,4):
            with self.subTest(cards=count):
                frames=viewport_frames(1280,720,count)
                frame=Image.new('RGB',(1280,720))
                for x,y,w,h in frames:
                    ImageDraw.Draw(frame).rectangle((x,y,x+w-1,y+h-1),outline=(195,170,140),width=8)
                x,y,w,h=frames[0]
                inlay=(rect[0]+x+w//8,rect[1]+y+round(h*.73),rect[0]+frames[-1][0]+w-w//8,rect[1]+y+h)
                covers=[]
                gate=ScanGate();gate.observe(0,3)
                for i in range(16):
                    gate.page(i*.12,bool(page_frames(Capture(),rect,count,covers)),button=True)
                    self.assertTrue(gate.open)
                    covers=[inlay]
                frame=Image.new('RGB',frame.size)
                for i in (16,17,18):
                    gate.page(i*.12,bool(page_frames(Capture(),rect,count,covers)),button=False)
                self.assertFalse(gate.open)

    def test_level_and_death_only_arm_probes_and_button_alone_never_ocr(self):
        g=ScanGate();g.observe(0,2,False);g.probe(0,.99)
        self.assertEqual(g.mode(.01),'idle')
        g.observe(1,3,False);self.assertEqual(g.mode(1),'probe')
        g.probe(1,.99);self.assertEqual(g.mode(1.1),'probe')
        self.assertEqual(g.ocr_every(g.mode(1.1)),float('inf'))
        g.page(1.2,True,button=True);self.assertEqual(g.mode(1.2),'burst')
        g.page(1.4,False,button=False);self.assertEqual(g.mode(1.4),'burst')
        g.page(1.52,False,button=False);self.assertTrue(g.open)
        g.page(1.64,False,button=False);self.assertNotIn(g.mode(1.64),('scan','burst'))
        self.assertIn(3,g.pending)  # No ordinary card title was confirmed.
    def test_midgame_reopen_and_death_before_level_are_not_lost(self):
        g=ScanGate();g.observe(0,18,False);self.assertEqual(g.mode(9),'idle')
        g.probe(9,.99);self.assertEqual(g.probe_every(9),.2)
        g.page(9,True,button=True);self.assertEqual(g.mode(9),'burst')
        h=ScanGate();h.observe(0,14,True);h.observe(1,15,False);h.probe(1,.99);h.page(1,True,button=True)
        self.assertEqual(h.mode(1),'burst')
        h.ordinary_seen=True
        h.page(2,False,button=False);h.page(2.12,False,button=False)
        self.assertTrue(h.page(2.24,False,button=False))
        self.assertEqual(h.acquisition[15],'unknown')
    def test_interrupted_frame_misses_keep_same_choice_until_stable_absence(self):
        gate=ScanGate();gate.observe(1,8,True);gate.probe(1,.99)
        gate.page(1,True,button=True)
        for now,visible in ((1.12,False),(1.24,True),(1.36,False),(1.48,True)):
            gate.page(now,visible,button=visible)
            self.assertTrue(gate.open)
            self.assertEqual(gate.page_misses,0 if visible else 1)
            self.assertAlmostEqual(gate.probe_every(now),.12)
            self.assertEqual(gate.burst_until,4)
        gate.page(1.60,False,button=False);gate.page(1.72,False,button=False)
        self.assertTrue(gate.open)
        gate.page(1.84,False,button=False)
        self.assertFalse(gate.open)
    def test_stable_complete_page_avoids_ocr_and_reroll_bypasses_two_second_check(self):
        n=NameSchedule();image=Image.new('RGB',(576,36),'black')
        self.assertTrue(n.due(image,0));n.recognized(0,True,.05,('a','b','c'),True)
        for t in (.1,.2,.5,1.9):self.assertFalse(n.due(image,t))
        changed=image.copy();ImageDraw.Draw(changed).rectangle((80,10,130,30),fill='white')
        self.assertTrue(n.due(changed,.3))
    def test_fuzzy_complete_read_confirms_quickly_before_slow_recheck(self):
        n=NameSchedule();image=Image.new('RGB',(576,36),'black')
        self.assertTrue(n.due(image,0));n.recognized(0,True,.01,('a','b','c'),False)
        self.assertTrue(n.due(image,.21));n.recognized(.21,True,.01,('a','b','c'),False)
        self.assertFalse(n.due(image,.5));self.assertTrue(n.due(image,2.22))

    def test_visible_title_replacement_bypasses_ocr_cadence_but_hover_and_tooltips_do_not(self):
        from choice_layout import viewport_frames

        original = ('灵魂虹吸', '小蜜蜂！！！', '钢化你心', '家园卫士')
        reroll = ('灵魂虹吸', '火上浇油', '钢化你心', '家园卫士')
        for width, height, count in ((1280, 720, 3), (1920, 1080, 4), (3840, 2160, 3)):
            with self.subTest(height=height, cards=count):
                frames = viewport_frames(width, height, count)
                offset = frames[0][0]
                band_size = (frames[-1][0]+frames[-1][2]-offset, round(height*.045))
                font = ImageFont.truetype('C:/Windows/Fonts/msyhbd.ttc', round(height*.02))

                def image(names, text_color, background=15, shift=0):
                    band = Image.new('L', band_size, color=background)
                    for (x, _, span, _), name in zip(frames, names):
                        ImageDraw.Draw(band).text((x-offset+span/2+shift, band.height*.58),
                                                  name, text_color, font=font, anchor='mm')
                    return band

                schedule = NameSchedule()
                old = image(original, 230)
                self.assertEqual(schedule.observe_titles(old, frames, offset), [])
                self.assertTrue(schedule.due(old, 0))
                schedule.recognized(0, True, .01, tuple((name,) for name in original[:count]), True)
                self.assertEqual(schedule.visible_names, list(original[:count]))

                hovered = image(original, 205, background=30, shift=1)
                self.assertTrue(schedule.still_current(hovered, frames, offset, set()))
                self.assertEqual(schedule.observe_titles(hovered, frames, offset), [])
                self.assertEqual(schedule.visible_names, list(original[:count]))
                # A large luminance change in the surrounding map or frame
                # must not launch OCR while the title glyphs still verify.
                self.assertFalse(schedule.due(hovered, .07))
                new = image(reroll, 230)
                self.assertFalse(schedule.still_current(new, frames, offset, set()))
                self.assertFalse(schedule.still_current(old, frames, offset, {1}))
                self.assertEqual(schedule.observe_titles(new, frames, offset, {1}), [])
                self.assertEqual(schedule.visible_names, [original[0], None, *original[2:count]])
                self.assertEqual(schedule.observe_titles(old, frames, offset), [])
                self.assertEqual(schedule.visible_names, list(original[:count]))
                self.assertEqual(schedule.observe_titles(new, frames, offset), [1])
                self.assertEqual(schedule.visible_names, [original[0], None, *original[2:count]])
                self.assertTrue(schedule.due(new, .08))
                self.assertEqual(schedule.observe_titles(new, frames, offset), [])
                schedule.recognized(.08, False, .01, ((), (reroll[1],)), verified_slots={1})
                self.assertEqual(schedule.visible_names, list(reroll[:count]))

    def test_current_card_snapshot_revokes_only_affected_slots_and_uses_unique_tokens(self):
        observation = ChoiceObservation()
        opened = observation.emit(100., [None, None, None])
        self.assertEqual(opened['visible_slots'], [[], [], []])
        visible = observation.emit(100.08, ['灵魂虹吸', '火上浇油', None])
        self.assertEqual(visible['offerId'], opened['offerId'])
        self.assertEqual(visible['visible_slots'], [['灵魂虹吸'], ['火上浇油'], []])
        self.assertIsNone(observation.emit(100.55, ['灵魂虹吸', '火上浇油', None]))
        obscured = observation.emit(100.60, ['灵魂虹吸', None, None])
        self.assertEqual(obscured['offerId'], opened['offerId'])
        self.assertEqual(obscured['visible_slots'], [['灵魂虹吸'], [], []])
        self.assertEqual(observation.emit(101.62, ['灵魂虹吸', None, None])['state'], 'OPEN')
        variant = observation.emit(102., [None, None, None], 'stat_shard')
        self.assertNotEqual(variant['offerId'], opened['offerId'])
        self.assertEqual(variant['choiceKind'], 'stat_shard')
        closed = observation.emit(103.)
        self.assertEqual(closed['state'], 'NONE')
        self.assertEqual(closed['offerId'], variant['offerId'])
        self.assertIsNone(observation.emit(103.1))
        self.assertNotEqual(observation.emit(104., [None]*3)['offerId'], closed['offerId'])
        self.assertNotEqual(ChoiceObservation().emit(104., [None]*3)['offerId'],
                            observation.offer_id)

    def test_focus_interruption_keeps_advice_for_same_verified_offer(self):
        from overlay_policy import DisplayPolicy
        observation, policy = ChoiceObservation(), DisplayPolicy()
        names = ('远射天资', '暗影疾奔', '大力')
        opened = observation.emit(100., names)
        policy.observe_choice(opened)
        advice = dict(offerId=opened['offerId'], capturedAt=100., slots=opened['visible_slots'], candidates=[])
        policy.advice(advice, 100.)
        epoch = policy.epoch
        unreadable = observation.temporarily_unreadable(100.2)
        self.assertTrue(policy.observe_choice(unreadable))
        self.assertEqual(policy.window_slots, [[], [], []])
        self.assertIs(policy.pick, advice)
        recovered = observation.emit(100.35, names)
        policy.observe_choice(recovered)
        self.assertEqual(recovered['offerId'], opened['offerId'])
        self.assertEqual(policy.epoch, epoch)
        self.assertIs(policy.pick, advice)
        self.assertTrue(policy.observe_choice(observation.emit(101., (*names[:2], '灵魂虹吸'))))
        self.assertTrue(policy.observe_choice(observation.emit(102.)))
        self.assertIsNone(policy.pick)

    def test_exact_three_slot_read_and_reroll_publish_on_first_frame(self):
        a=Advisor(lambda request:request)
        publisher = ChoicePublisher()
        initial = row(page_visible=True,fast_complete=True)
        result=a.feed(initial);self.assertEqual(result['slots'],[['甲'],['乙'],['丙']])
        self.assertEqual(publisher.observe(a.sm.state,initial,0)['slots'],result['slots'])
        self.assertIsNone(a.feed(row(.2,page_visible=True,fast_complete=True)))
        self.assertIsNone(publisher.observe(a.sm.state,initial,.2))
        rerolled = row(.4,('甲','新卡','丙'),page_visible=True,fast_complete=True)
        result=a.feed(rerolled)
        self.assertEqual(result['slots'][1],['新卡'])
        self.assertEqual(publisher.observe(a.sm.state,rerolled,.4)['slots'],result['slots'])
    def test_fast_flag_does_not_bypass_wrong_slots_duplicates_or_missing_page(self):
        for extra in ({'s2':['甲']},{'s2':[]},{'page_visible':False}):
            r=row(page_visible=True,fast_complete=True);r.update(extra)
            self.assertIsNone(Advisor(lambda request:request).feed(r))
    def test_visual_close_clears_advice_without_four_second_ocr_timeout(self):
        a=Advisor(lambda request:request);a.feed(row(page_visible=True,fast_complete=True))
        self.assertIsNone(a.feed(row(.12,page_visible=False)))
        self.assertTrue(a.closed);self.assertIsNone(a.last_key);self.assertEqual(a.sm.state,'NONE')

    def test_obscured_titles_hold_confirmed_slots_until_native_close(self):
        from overlay_policy import DisplayPolicy
        for count in (3,4):
            with self.subTest(cards=count):
                advisor=Advisor(lambda req:dict(req,candidates=[]))
                publisher,display=ChoicePublisher(),DisplayPolicy()
                original=('死之舞','歌利亚巨人','大法师','科学狂人')[:count]
                def sample(t,slots,**flags):
                    data=dict(t=t,gt=t,lv=3,sim=.99,slotCount=count,page_visible=True)
                    data.update({f's{i}':[name] if name else [] for i,name in enumerate(slots,1)})
                    data.update(flags)
                    event=advisor.feed(data)
                    notice=publisher.observe(advisor.sm.state,data,t)
                    if notice:display.advice(notice,t)
                    if event:display.advice(event,t)
                    if advisor.closed:
                        display.advice({'event':'close'},t)
                        advisor.closed=False
                    return event
                sample(0,original,fast_complete=True)
                for t in range(1,91):
                    read=[None]*count
                    if t%3==0:read[-1]=original[-1]
                    self.assertIsNone(sample(t,read,edges_only=t%5==0))
                    self.assertEqual(display.choose(t),'pick')
                    self.assertEqual(advisor.last_key,original)
                # Only the exposed card is rerolled while the others are hidden.
                changed=[None]*(count-1)+['泰坦的坚决']
                sample(91,changed)
                self.assertEqual(sample(92,changed)['slots'],[[n] for n in (*original[:-1],changed[-1])])
                sample(93,[],page_visible=False)
                self.assertIsNone(display.choose(95))
                self.assertIsNone(advisor.last_key)
                sample(96,[],edges_only=True)
                self.assertIsNone(display.pick)
                self.assertEqual(display.choose(96),'recognizing')

    def test_legacy_ocr_only_log_still_expires(self):
        advisor=Advisor(lambda req:req)
        advisor.feed(row(0));advisor.feed(row(1))
        for t in (2,3,4,5,6):
            advisor.feed(dict(t=t,gt=t,lv=3,sim=.99))
        self.assertIsNone(advisor.last_key)

    def test_known_layout_survives_one_rail_under_a_tall_native_tooltip(self):
        import numpy as np
        from choice_layout import viewport_frames
        rect=(0,0,1280,720)
        frames=viewport_frames(1280,720,3)
        class Capture:
            def grab(self,box):
                x,y,w,h=(box[k] for k in ('left','top','width','height'))
                return np.asarray(frame.crop((x,y,x+w,y+h)))[:,:,::-1]
        frame=Image.new('RGB',(1280,720))
        draw=ImageDraw.Draw(frame)
        for x,y,w,h in frames:
            draw.rectangle((x,y,x+w-1,y+h-1),outline=(195,170,140),width=8)
        x,y,w,h=frames[1]
        tooltip=(x-w//8,y-10,x+w+10,y+h+10)
        draw.rectangle(tooltip,fill=(8,12,16),outline=(139,113,59),width=2)
        self.assertFalse(page_frames(Capture(),rect))
        self.assertEqual(page_frames(Capture(),rect,active_count=3),frames)
        frame=Image.new('RGB',frame.size)
        ImageDraw.Draw(frame).rectangle(tooltip,fill=(8,12,16),outline=(139,113,59),width=2)
        self.assertFalse(page_frames(Capture(),rect,active_count=3))
    def test_fuzzy_reroll_uses_recent_two_frames_instead_of_old_majority(self):
        a=Advisor(lambda request:request)
        a.feed(row(0));self.assertIsNotNone(a.feed(row(.2)))
        result=None
        for t in (.4,.6):
            value=a.feed(row(t,('甲','新卡','丙')))
            if value:result=value
        self.assertIsNotNone(result);self.assertEqual(result['slots'][1],['新卡'])
    def test_only_two_small_edge_probes_are_ever_captured_from_gameplay(self):
        import numpy as np
        class Capture:
            def __init__(self):self.pixels=0
            def grab(self,box):
                self.pixels+=box['width']*box['height']
                return np.zeros((box['height'],box['width'],4),dtype=np.uint8)
        c=Capture();self.assertFalse(page_visible(c,(0,0,3840,2160)))
        self.assertLess(c.pixels,3840*2160*.01)
    def test_already_current_advice_is_not_queried_again_in_overlay(self):
        from overlay import fresh_candidate_event
        event={'heroId':904,'slots':[['a'],['b'],['c']],'winrate':{'meta':{'manifestSha256':'same','periodComparisonVersion':2,
               'rankPolicyVersion':3,'rankPopulation':'hero-rarity-non-low-sample-normal-pool-only',
               'lowSampleRankPopulation':'hero-rarity-all-observed-normal-pool','referenceRevision':None}}}
        with patch('data_snapshot.resolve',return_value=(None,None,None,{'manifestSha256':'same'})),patch('overlay.subprocess.run',side_effect=AssertionError('duplicate query')):
            self.assertEqual(fresh_candidate_event(event,904,'unused'),event)

    def test_old_low_sample_denominators_are_recomputed_on_the_same_snapshot(self):
        import overlay
        import json
        from types import SimpleNamespace
        event={'heroId':904,'slots':[['甲'],['乙'],['丙']],
               'winrate':{'meta':{'manifestSha256':'same','periodComparisonVersion':1,'referenceRevision':None,
                                  'rankPopulation':'hero-rarity-non-low-sample-normal-pool-only'}}}
        computed={'heroName':'亚恒','winrate':{'rows':[{'rankInTier':47,'tierTotal':50}]}}
        with patch('data_snapshot.resolve',return_value=(None,None,None,{'manifestSha256':'same'})), \
             patch('data_snapshot.revision',return_value='same'),patch('data_snapshot.period_revision',return_value=None), \
             patch.dict(overlay._candidate_cache,clear=True),patch.object(overlay.subprocess,'run',
                    return_value=SimpleNamespace(returncode=0,stdout=json.dumps(computed))) as run:
            result=overlay.fresh_candidate_event(event,904,__file__)
            self.assertEqual(result['winrate'],computed['winrate'])
            self.assertEqual(result['slots'],event['slots'])
            run.assert_called_once()

    def test_old_all_sample_card_rank_is_recomputed_with_unchanged_data(self):
        import overlay
        import json
        from types import SimpleNamespace
        event={'heroId':157,'slots':[['鼓声暴起 低音轰鸣'],['暴击律动']],
               'winrate':{'rows':[{'id':3078,'rankInTier':4,'tierTotal':47}],
                          'meta':{'manifestSha256':'same','periodComparisonVersion':2,'referenceRevision':None,
                                  'rankPopulation':'hero-rarity-all-observed-normal-pool'}}}
        computed={'heroName':'亚索','winrate':{'rows':[{'id':3078,'rankInTier':1,'tierTotal':42}]}}
        with patch('data_snapshot.resolve',return_value=(None,None,None,{'manifestSha256':'same'})), \
             patch('data_snapshot.revision',return_value='same'),patch('data_snapshot.period_revision',return_value=None), \
             patch.dict(overlay._candidate_cache,clear=True),patch.object(overlay.subprocess,'run',
                    return_value=SimpleNamespace(returncode=0,stdout=json.dumps(computed))) as run:
            first=overlay.fresh_candidate_event(event,157,__file__)
            second=overlay.fresh_candidate_event(event,157,__file__)
            self.assertEqual(first['winrate'],computed['winrate'])
            self.assertEqual(second['winrate'],computed['winrate'])
            run.assert_called_once()


class RefreshConfirmation(unittest.TestCase):
    """Detector/overlay replay, without windows, frame capture or player data."""
    def reset_offer(self):
        from overlay_policy import DisplayPolicy
        self.scan, self.policy = ChoiceObservation(), DisplayPolicy()

    def feed(self, at, hand, *, late=False):
        event = self.scan.emit(at, [str(v) if v else None for v in hand])
        if event is None:
            return None
        self.policy.observe_choice(event)
        if not all(hand):
            self.assertFalse(self.policy.choice_evidence_complete)
            self.assertEqual(event['visible_slots'][hand.index(None)], [])
        elif not late:
            return self.policy.recommendation_visit.observe(
                1, 112, dict(heroId=112, offerId=event['offerId'], slots=event['visible_slots']),
                [dict(id=i, tier='silver') for i in hand], self.policy.window_slots,
                evidence_time=self.policy.window_at, evidence_complete=self.policy.choice_evidence_complete)

    def reroll(self, old, new, gap, first, second, *, late=False):
        self.reset_offer()
        self.assertIsNone(self.feed(gap-3, old))
        self.assertEqual(self.feed(gap-2, old), 1)
        missing = [a if a == b else None for a,b in zip(old, new)]
        self.feed(gap, missing)
        self.assertIsNone(self.feed(first, new, late=late))
        self.feed(second, missing)
        return self.feed(second, new)

    def test_dec24_middle_reroll_same_frame_recheck(self):
        for late in (False, True):
            with self.subTest(late=late):
                # 21:37:40.853, .930 and 41.264. The last capture emits a
                # provisional missing title, then verifies the same new title.
                self.assertEqual(self.reroll([1237,1318,1138], [1237,1097,1138],
                                             40.853, 40.930, 41.264, late=late), 2)

    def test_dec24_right_reroll_needs_another_real_capture(self):
        new = [1237,1097,3059]
        self.assertIsNone(self.reroll([1237,1097,1138], new, 43.147, 43.242, 43.395))
        self.assertIsNone(self.feed(43.395, new))
        self.assertIsNone(self.feed(43.435, new))
        # The log has no intermediate heartbeat. Simulate the next verified
        # title check, never an elapsed-time tick or a duplicate screenshot.
        self.assertEqual(self.feed(43.475, new), 2)
        self.assertIsNone(self.scan.emit(44.394, list(map(str,new))))
        self.assertTrue(self.scan.emit(44.395, list(map(str,new))))

    def test_cross_frame_gap_and_changed_title_keep_protection(self):
        old, new = [1,2,3,4], [1,5,3,4]
        for recovery, hand in ((4.21, new), (4.2, [1,6,3,4])):
            with self.subTest(recovery=recovery):
                self.reset_offer()
                self.feed(1., old)
                self.assertEqual(self.feed(2., old), 1)
                self.feed(3.8, [1,None,3,4])
                self.assertIsNone(self.feed(3.9, new))
                self.feed(4.2, [1,None,3,4])
                self.assertIsNone(self.feed(recovery, hand))
                self.assertIsNone(self.scan.emit(4.5, list(map(str,hand))))
                self.assertEqual(self.feed(5.22, hand), 2)

    def test_same_capture_never_counts_twice_or_forgives_earlier_gap(self):
        old, new = [1,2,3], [1,5,3]
        self.assertIsNone(self.reroll(old, new, 10., 10.1, 10.1))
        self.feed(10.2, [1,None,3])
        self.assertIsNone(self.feed(10.3, new))
        self.feed(10.6, [1,None,3])
        self.assertIsNone(self.feed(10.6, new))
        self.assertEqual(self.feed(11.61, new), 2)

    def test_recheck_does_not_forgive_different_slot_or_tab(self):
        old, new = [1,2,3], [1,5,3]
        for obscured in ([None,5,3], [None]*3):
            with self.subTest(obscured=obscured):
                self.reset_offer()
                self.feed(1., old)
                self.assertEqual(self.feed(2., old), 1)
                self.feed(3.8, [1,None,3])
                self.assertIsNone(self.feed(3.9, new))
                self.feed(4.2, obscured)
                self.assertIsNone(self.feed(4.2, new))
                self.assertIsNone(self.scan.emit(4.5, list(map(str,new))))
                self.assertEqual(self.feed(5.21, new), 2)


if __name__=='__main__':unittest.main()
