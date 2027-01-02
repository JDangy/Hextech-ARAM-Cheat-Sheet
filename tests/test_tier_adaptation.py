"""Regression checks for all three real card-light tiers and transitions."""
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import choice_square_light as light
from choice_glow_hud import ChoiceGlow


def raster(result):
    layer, x, y = result
    return np.frombuffer(layer.bgra, np.uint8).reshape(layer.size[1], layer.size[0], 4), (x, y)


class TierAdaptation(unittest.TestCase):
    def test_unshared_reader_retrieves_same_sample_after_releasing_rgb(self):
        light.release_entry_cache(anchors=True)
        self.addCleanup(light.release_entry_cache, anchors=True)
        for signal in light.CLIPS:
            sample=light.ENTRY_START[signal]+2
            kwargs=dict(tier='gold',extend=True,protect=False,shared=False)
            first,p=raster(light.render(260,427,signal,sample,**kwargs))
            second,q=raster(light.render(260,427,signal,sample,**kwargs))
            np.testing.assert_array_equal(first,second)
            self.assertEqual(p,q)
            self.assertIsNone(light._film(*light.CLIPS[signal],'gold').pixels)
        self.assertEqual(light._source.cache_info().currsize,0)

    def test_parallel_slots_share_entry_pixels_but_keep_bounds_and_tail_phase(self):
        light.release_entry_cache(anchors=True)
        self.addCleanup(light.release_entry_cache, anchors=True)
        kwargs=dict(tier='prismatic',extend=True,protect=False,shared=True)
        args=(320,528,'win',79)
        first,p=raster(light.render(*args,slot=0,**kwargs))
        second,q=raster(light.render(*args,slot=1,**kwargs))
        self.assertTrue(np.shares_memory(first,second))
        self.assertEqual(p,q)
        clipped,origin=raster(light.render(*args,slot=2,bounds=(0,0,320,528),**kwargs))
        self.assertEqual(origin,(0,0))
        x,y=p
        np.testing.assert_array_equal(clipped,first[-y:528-y,-x:320-x])
        tail_a,_=raster(light.render(320,528,'win',143,slot=0,**kwargs))
        tail_b,_=raster(light.render(320,528,'win',143,slot=1,**kwargs))
        self.assertFalse(np.array_equal(tail_a,tail_b))
        # Clearing a stale reader must not invalidate in-flight ctypes uploads.
        light.release_entry_cache(anchors=True)
        self.assertTrue(first.any())
        np.testing.assert_array_equal(first,second)

    def test_precise_idle_release_with_reopen_and_no_repeated_jobs(self):
        from choice_glow_hud import ChoiceLights
        light.release_entry_cache(anchors=True)
        self.addCleanup(light.release_entry_cache, anchors=True)
        hud=ChoiceLights(self.fail)
        self.addCleanup(hud.close)
        rows=[(0,1,'silver','win'),(1,2,'silver','route'),(2,3,'silver','route')]
        hud.prewarm(rows)
        hud.warmer.submit(lambda:None).result(timeout=5)
        self.assertEqual([g.shared_source for g in hud.slots[:3]],[False,True,True])
        self.assertEqual(light._film.cache_info().currsize,2)
        hud.hide()
        due=hud.trim_at
        hud.trim_idle(due-.01)
        hud.prewarm(rows)
        hud.trim_idle(due+1)
        self.assertEqual(light._film.cache_info().currsize,2)
        hud.hide()
        due=hud.trim_at
        hud.trim_idle(due+.01)
        hud.warmer.submit(lambda:None).result(timeout=5)
        for cache in (light._film,light._source,light._anchor):
            self.assertEqual(cache.cache_info().currsize,0)
        self.assertFalse(hud.warmed)
        hud.hide()
        self.assertIsNone(hud.trim_at)
        hud.prewarm(rows)
        hud.warmer.submit(lambda:None).result(timeout=5)
        self.assertEqual(light._film.cache_info().currsize,2)
        # Hold the first decoder lock until the next prewarm has cancelled the
        # previous visit's trim. A live decoder must survive this race.
        reader=light._film(*light.CLIPS['route'],'silver')
        with next(iter(light._locks.values())):
            hud.hide()
            hud.trim_idle(hud.trim_at+.01)
            cancel=hud.trim_cancel
            hud.prewarm(rows)
            self.assertTrue(cancel.is_set())
        hud.warmer.submit(lambda:None).result(timeout=5)
        self.assertIs(reader,light._film(*light.CLIPS['route'],'silver'))

    def test_only_reviewed_entry_and_particle_layers_are_used(self):
        from hashlib import sha256
        # Pin the bytes from the reviewed asset manifests. The public build
        # uses processed media from the seed, without the private artwork tree.
        assets = {
            "stage-gold.webm": "2eebf979eb81afa9976261bafbc49bc31bf86117329bd48c41ce0a9df468c1be",
            "stage-silver.webm": "2580a7776c5842ab298d9145608c73ff8b6bc8e593784664413c20fb78de88cb",
            "stage-prismatic.webm": "074a052caae28b52e41793afba76117c199d69420311c1a2869268f2a6f6258c",
            "acquire-gold.webm": "4145eb24c43304bd65d0f078172fc371653fe9842b8375e2e96f9c8c68bae36c",
            "acquire-silver.webm": "4ccfb7cc312afb93bb7533e100707030d4b1778a1206e3b3069918e0d5799a36",
            "acquire-prismatic.webm": "c1a4867d0ee0bab68ed172bdd1af523bb73f7c32cae82a5a08671f880369cac4",
            "skill-gold.webm": "a32a86c4009e43de5e0ddcbfe40ee373231082f8d2751fdbe9a99f7ec95470d5",
            "skill-silver.webm": "27d6c94adc19e05f497ed7fdddc64f02207a50b3582c7141b1af97d9f0b746cc",
            "skill-prismatic.webm": "f2484c53d352c941a4a744697d4b2d9e16b96eec1033238bde3914a1bfb44ad4",
            "rim-silver.webm": "f069d8362cbd78edc9c6939970e80ec21031e565d2ceb955503ac9e323a3c1e6",
            "rim-gold.webm": "f204f9834a0ad2974e4e8a18b46a5b13bbec58f03a28d26aff972f89c8a8c4a8",
            "rim-prismatic.webm": "9dbae214ed06e3cfa4198482f4202486fb1ce27a7b78f35fcc05b6ecc9adc3b8",
            "rune-glints.z": "aa911635673c4dded2439b2bf4f68940199236270f3ebe0a5f8acb8b7ac66d15"
        }
        for filename, digest in assets.items():
            self.assertEqual(sha256((light.FX/'linked'/filename).read_bytes()).hexdigest(),digest,filename)
        self.assertEqual(sha256((light.FX/'hover-blue.png').read_bytes()).hexdigest(),
                         '28c4bed21ec6b73f6a55cb674368999e4db256061c41cdd7600fe87c59795d7c')

    def test_ekko_silver_reroll_enters_stage_then_reaches_first_live_sample(self):
        from choice_glow_hud import recommendations, _entry_effect
        from panel_design import normalize, percent
        sample = [(1026, '唯快不破', .55450369635, 78591),
                  (1415, '双生火焰', .52851232236, 61149),
                  (3134, '孤勇者', .48731170336, 17260)]
        ctx = dict(kind='augment', rankScope='tier', poolId='silver')
        slots = [[name] for _,name,_,_ in sample]
        raw = [dict(id=i, name=name, tier='silver', choiceContext=ctx, stat=dict(wr=rate,games=n,low=False))
               for i,name,rate,n in sample]
        offer = dict(heroId=245, slots=slots, statisticsCurrent=True, winrate=dict(choiceContext=ctx,rows=raw))
        rows = normalize(offer,'popup')['rows']
        self.assertEqual([percent(r['wr']) for r in rows], ['55.5%', '52.9%', '48.7%'])
        # Only the recorded best-rate signal, independent of later guide catalogs.
        with patch('choice_glow_hud.match_offer', return_value=((), (None,)*3)):
            selected = recommendations(offer,rows,slots,style=light.DEFAULT_STYLE)
        self.assertEqual(selected, ((0,1026,'silver','win'),))
        signal = _entry_effect(selected[0][-1], light.DEFAULT_STYLE)
        self.assertEqual(light.CLIPS[signal][0], 'stage')
        last = light.render(642,1054,signal,light.entry_frame_count(signal)-1,
                            protect=False,extend=True,tier='silver')
        stream = light.render_tail_cycle(642,1054,signal,tier='silver')
        self.assertEqual(raster(last)[1],raster(stream[0])[1])
        np.testing.assert_array_equal(raster(last)[0],raster(stream[0])[0])

    def test_all_idle_frames_have_active_stars_and_clean_falloff(self):
        # Check the decoded client pixels at the native plate size. A motion
        # test based on adjacent frames alone used to accept compression noise.
        for tier in light.TIERS:
            cycle = light.render_tail_cycle(428,704,'route',tier=tier)
            low = np.full(light.IDLE_PLATE[::-1],255,np.uint8)
            high = np.zeros_like(low)
            for index in range(len(cycle)):
                image,_ = raster(cycle[index])
                alpha = image[:,:,3]
                self.assertFalse(alpha[:35].any(), (tier,index,'banner'))
                self.assertFalse(alpha[130:-130,120:-120].any(), (tier,index,'text'))
                self.assertGreater(np.count_nonzero(alpha>=238),40,(tier,index,'no star'))
                # Text/terrain in the old clip made sharp vertical cuts in the
                # left spill. A clean glow fades gradually across this strip.
                slope = np.diff(alpha[100:707,14:46].astype(np.int16),axis=1)
                self.assertLess(int(np.abs(slope).max()),35,(tier,index,'debris'))
                np.maximum(high,alpha,out=high)
                np.minimum(low,alpha,out=low)
            pulse = high-low
            for side in (pulse[100:-100,50:75],pulse[100:-100,-75:-50],
                         pulse[55:80,100:-100],pulse[-80:-55,100:-100]):
                self.assertGreater(np.count_nonzero(side>85),side.size*.04,(tier,'flat border'))

    def test_three_tiers_have_distinct_frames_and_premultiplied_pixels(self):
        for signal, (_, count) in light.CLIPS.items():
            begin, settled = light.PEAK_FRAME[signal]+45, light.entry_frame_count(signal)-1
            indices = (15, 20 if signal == 'route' else 78, begin, settled, count-1)
            for index in indices:
                images = []
                for tier in light.TIERS:
                    rgba, anchor = raster(light.render(444,730,signal,index,
                                                       protect=True,extend=True,tier=tier))
                    self.assertTrue(np.all(rgba[:,:,:3] <= rgba[:,:,3,None]), (signal,tier,index))
                    images.append((rgba.copy(),anchor))
                self.assertTrue(any(not np.array_equal(images[0][0], item[0]) for item in images[1:]), (signal,index))
                if index >= settled:
                    # The three isolated light loops have different glints
                    # and exposure. Check geometric alignment of every rail
                    # directly instead of matching their brightness patterns.
                    for rgba,(x,y) in images:
                        alpha=rgba[:,:,3]
                        self.assertEqual((x,y,alpha.shape),(-52,-57,(844,548)))
                        for band,offset in ((alpha[150:-150,:110],-x),
                                            (alpha[150:-150,::-1][:,:110],-x),
                                            (alpha[:110,138:-138].T,-y),
                                            (alpha[::-1,138:-138][:110].T,-y)):
                            self.assertTrue(np.all(band.max(1)>100))
                            centroid=(band*np.arange(band.shape[1])).sum(1)/band.sum(1)
                            self.assertLess(abs(float(np.median(centroid))-offset-14),6.)
                        self.assertFalse(alpha[130:-130,120:-120].any())
                    continue
                # Tier colour changes affect max-channel alpha; compare the
                # spatial pattern after restoring each cropped layer's anchor.
                planes = []
                for rgba, (x, y) in images:
                    plane = np.zeros((1152,1008),np.uint8)
                    plane[y+268:y+268+rgba.shape[0],x+282:x+282+rgba.shape[1]] = rgba[:,:,3]
                    # Check geometry in 24px cells, independent of the fine
                    # tier-specific glints and grain of the encoded beam.
                    planes.append(plane.reshape(48,24,42,24).mean(axis=(1,3)))
                for plane in planes[1:]:
                    similarity = np.corrcoef(planes[0].ravel(),plane.ravel())[0,1]
                    self.assertGreater(float(similarity),.98,(signal,index,'light geometry'))

    def test_last_frame_is_continuous_and_tier_cache_isolation(self):
        for signal, (_, count) in light.CLIPS.items():
            saved = {}
            for tier in light.TIERS:
                last, last_anchor = raster(light.render(444,730,signal,count-1,protect=True,extend=True,tier=tier))
                tail, tail_anchor = raster(light.render_tail(444,730,signal,tier=tier))
                self.assertEqual(last_anchor,tail_anchor)
                self.assertTrue(np.array_equal(last,tail),(signal,tier))
                saved[tier] = tail.copy()
            self.assertEqual(len({item.tobytes() for item in saved.values()}),3,signal)
            for tier in reversed(light.TIERS):
                again, _ = raster(light.render_tail(444,730,signal,tier=tier))
                self.assertTrue(np.array_equal(again,saved[tier]),(signal,tier,'cache'))
            unknown, _ = raster(light.render_tail(444,730,signal,tier='unknown'))
            self.assertTrue(np.array_equal(unknown,saved['gold']),(signal,'fallback'))

    def test_linked_effect_never_masks_a_section_of_the_card(self):
        for signal, (_, count) in light.CLIPS.items():
            index = 20 if signal == 'route' else 78
            for tier in light.TIERS:
                raw, _ = raster(light.render(444,730,signal,index,protect=False,tier=tier))
                protected, _ = raster(light.render(444,730,signal,index,protect=True,tier=tier))
                self.assertGreater(int(raw[:,:,3].max()),100,(signal,tier))
                np.testing.assert_array_equal(raw,protected)
                # The original skill burst has very thin rays crossing the
                # text. They must remain intact without a broad opaque wash.
                center = raw[268+315:268+480,282+110:282+334,3]
                self.assertLessEqual(center.mean(),8,(signal,tier))
                if signal == 'both':
                    self.assertGreater(center.max(),200,(signal,tier))
                else:
                    self.assertLessEqual(center.max(),8,(signal,tier))

    def test_selected_tier_reaches_async_runtime_renderer(self):
        owner=SimpleNamespace(target_hwnd=1,target_kind='game',target_rect=(0,0,1280,720),mon={},log_path=None)
        for signal, clip in (('win','route'), ('route','win'), ('both','both')):
            for tier in light.TIERS:
                with self.subTest(signal=signal,tier=tier):
                    glow=ChoiceGlow(self.fail)
                    glow.worker=Mock()
                    glow.worker.submit.return_value=Future()
                    with patch('choice_glow_hud.animations_enabled',return_value=True):
                        glow.show(owner,[(20,30,200,330)],(0,5,tier,signal),1,style='square-fixed')
                    args, kwargs = glow.worker.submit.call_args
                    self.assertIs(args[0],light.render)
                    self.assertEqual(args[3],clip)
                    self.assertEqual(kwargs['tier'],tier)
                    glow._cancel_square()

    def test_official_event_clips_and_bound_audio_are_readable(self):
        # Run against the candidate EXE's extracted resources at release time.
        import wave
        from choice_glow_hud import ENTRY_SOUNDS, _entry_effect
        expected = {'win': ('stage', 143), 'route': ('acquire', 304), 'both': ('skill', 304)}
        for signal, (name, count) in expected.items():
            clip = _entry_effect(signal, light.DEFAULT_STYLE)
            self.assertEqual(light.CLIPS[clip], (name, count))
            self.assertEqual(ENTRY_SOUNDS[clip][0], name + '.wav')
            with wave.open(str(light.FX/'audio'/ENTRY_SOUNDS[clip][0]), 'rb') as cue:
                self.assertGreater(cue.getnframes(), 0)
                self.assertGreater(cue.getframerate(), 0)
            for tier in light.TIERS:
                with self.subTest(signal=signal,tier=tier):
                    # The clip ends one frame before the settled light. Its
                    # terminal packet must really decode, never use the cache.
                    played = light.entry_frame_count(clip) - 1
                    reader = light._Film(name,count,tier)
                    try:
                        self.assertEqual(reader.frame_count,played)
                        self.assertEqual(reader.frame(played-1).shape, (1152,1008,3))
                        with self.assertRaises(IndexError):
                            reader.frame(played)
                    finally:
                        reader.reader.release()

    def test_entry_stops_decoding_after_light_has_settled(self):
        for signal in light.CLIPS:
            with self.subTest(signal=signal):
                light.prewarm(signal,'gold')
                layer, dx, dy = light.render_tail(320,528,signal,tier='gold')
                with patch.object(light, '_source', side_effect=AssertionError('unused video frame')):
                    for i in (light.entry_frame_count(signal)-1,light.CLIPS[signal][1]-1):
                        settled,x,y = light.render(320,528,signal,i,extend=True,protect=True)
                        self.assertEqual((dx,dy),(x,y))
                        self.assertEqual(bytes(layer.bgra),bytes(settled.bgra))

    def test_prewarm_does_not_seek_on_playing_reader(self):
        light._anchor.cache_clear()
        reader = light._film(*light.CLIPS['route'],'silver')
        reader.frame(45)
        try:
            light.prewarm('route','silver')
            self.assertEqual(reader.index,45)
            with patch.object(light,'_Film',side_effect=AssertionError('unexpected seek')):
                light.render(320,528,'route',46,extend=True,protect=True,tier='silver')
        finally:
            light._anchor.cache_clear()

    def test_parallel_same_event_and_tier_seeking_keeps_correct_frames(self):
        # Independent overlay workers can seek the same media reader while
        # other cards request different tiers or different points in time.
        requests = [(tier,index) for index in (0,30,1,100,20,78) for tier in light.TIERS]
        def render(request):
            tier,index = request
            rgba,anchor = raster(light.render(200,330,'route',index,protect=True,extend=True,tier=tier))
            return anchor, rgba.copy().tobytes()
        expected = {request:render(request) for request in requests}
        with ThreadPoolExecutor(max_workers=6) as pool:
            actual = list(pool.map(render,reversed(requests)))
        self.assertEqual(actual,[expected[request] for request in reversed(requests)])
