import unittest
import game_states as gs
import panel_phase_views as phase
import panel_tactical as ui
import re
import io,json
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from PIL import Image, ImageDraw, ImageEnhance

import initial_draft_cards as cards


class InitialChoices(unittest.TestCase):
    def test_dark_portrait_fallback_does_not_load_the_ocr_modules(self):
        # No text can pass the existing brightness gate. This also has
        # to work when the packaged OCR components are not available.
        with patch.dict('sys.modules', {'ocr_cards': None, 'ocr_runtime': None}):
            for level in (0, 109):
                image = Image.new('L', (224, 362), level)
                self.assertIsNone(cards._read_card_title(image, (0, 0, 224, 362), {}))

    def test_title_result_rechecks_card_layout_and_discards_a_lost_capture(self):
        state = cards.InitialDraftCards()
        self.addCleanup(state.close)
        target = (1, (0,0,1538,864), 'client')
        scene = Image.new('RGB', (cards.CAPTURE_WIDTH,cards.CAPTURE_HEIGHT))
        shot = SimpleNamespace(size=scene.size,rgb=scene.tobytes())
        capture = lambda: SimpleNamespace(grab=lambda _:shot)
        lost = lambda: SimpleNamespace(grab=lambda _:None)
        pair = ((227,49,223,360),(485,49,223,360))
        future = Future()
        future.set_result((901,11))
        with patch.object(state.worker,'submit',return_value=future), \
             patch.object(cards,'locate_cards',side_effect=[(),pair,(),(),(),pair,(),pair]), \
             patch.object(cards,'render_readings',return_value=('confirmed', (0,0))):
            self.assertIsNone(state.find(target,(),capture,now=1.,read_titles=True))
            # First recognition finishes after both card frames disappeared.
            self.assertIsNone(state.find(target,(),capture,now=1.02,read_titles=True))
            self.assertIsNone(state.find(target,(),capture,now=1.2,read_titles=True))
            self.assertIsNotNone(state.find(target,(),capture,now=1.22,read_titles=True))
            self.assertIsNone(state.find(target,(),lost,now=1.4,read_titles=True))
            self.assertIsNone(state.painted)
            self.assertFalse(state.heroes)

    def test_missing_offer_ids_and_partial_nami_caption_use_real_card_portraits(self):
        import game_status_badge
        fixture = Path(__file__).parent/'verification/release-replay/initial-nami-yi.png'
        with cards.np.load(ui.asset_root()/'splash'/cards.PORTRAIT_INDEX, allow_pickle=False) as index:
            self.assertEqual(index['heroes'].tolist(), sorted(game_status_badge.hero_titles()))
        with Image.open(fixture) as image:
            frames = cards.locate_cards(image, 2)
            self.assertEqual(cards.identify_visible_titles(image, frames), (267, 11))
            with patch('ocr_cards.ocr_lines', return_value=[{'text': '唤潮'}]):
                self.assertEqual(cards.identify_visible_titles(image, frames[::-1]), (11, 267))
                hidden = image.copy()
                x, y, w, h = frames[0]
                hidden.paste('#071224', (x, y, x+w, y+h))
                self.assertEqual(cards.identify_visible_titles(hidden, frames), (None, 11))

    def test_portrait_fallback_cannot_erase_valid_title_or_guess_a_close_match(self):
        from itertools import chain, repeat
        image = Image.new('RGB', (936,474), '#111a21')
        frames = ((226,49,223,360), (485,49,223,360))
        for votes in ([38,38], [12,10], [11,0]):
            with self.subTest(votes=votes), patch.object(cards, '_read_card_title', side_effect=[RuntimeError(), 11]), \
                    patch.object(cards, '_votes', side_effect=chain(votes, repeat(0))):
                self.assertEqual(cards.identify_visible_titles(image, frames), (None, 11))
        with patch.object(cards, '_read_card_title', side_effect=[None, 11]), \
                patch.object(cards, '_match_unreadable', return_value={0:11}):
            self.assertEqual(cards.identify_visible_titles(image, frames), (None, 11))
        with patch.object(cards, '_read_card_title', side_effect=[None, 11]), \
                patch.object(cards, '_match_unreadable', side_effect=OSError):
            self.assertEqual(cards.identify_visible_titles(image, frames), (None, 11))

    def test_reported_kayle_portrait_mismatch_keeps_all_three_card_readings(self):
        root = Path(__file__).resolve().parent
        fixture = root/'verification/release-replay/initial-kayle-bard-darius.webp'
        portraits = ui.asset_root()/'splash'
        if not portraits.is_dir():
            portraits = root/'standalone-build/payload/dist/assets/splash'
        offer = (122, 10, 432)
        with Image.open(fixture) as captured:
            frames = cards.locate_cards(captured, len(offer), partial=True)
            self.assertEqual(len(frames), 3)
            self.assertTrue(all(frames))
            confirmed = cards.identify_offer(captured, frames, offer, portraits)
        self.assertEqual(confirmed, (10, 432, 122))
        image, (left, _) = cards.render_readings(frames, confirmed)
        for x, _, width, _ in frames:
            self.assertIsNotNone(image.crop((x-left, 0, x+width-left, image.height)).getbbox())

    def test_unmatched_art_uses_only_the_unique_native_title_in_this_offer(self):
        photo = Image.new('RGB',(936,474),'#151324')
        frames = ((95,49,224,362),(354,49,224,362),(613,49,224,362))
        offer = (10,122,432)
        with patch.object(cards,'identify_cards',return_value=(None,432,122)), \
                patch.object(cards,'_read_card_title',side_effect=lambda _, frame, names, compact: names.get('正义天使')) as ocr:
            self.assertEqual(cards.identify_offer(photo,frames,offer,Path('.')),(10,432,122))
        self.assertEqual(ocr.call_count,1)
        self.assertEqual(ocr.call_args.args[1],frames[0])
        with patch.object(cards,'identify_cards',return_value=(None,432,122)), \
                patch.object(cards,'_read_card_title',return_value=432):
            self.assertEqual(cards.identify_offer(photo,frames,offer,Path('.')),(None,432,122))
        with patch.object(cards,'identify_cards',return_value=(None,432,122)), \
                patch.object(cards,'_read_card_title',side_effect=RuntimeError):
            self.assertEqual(cards.identify_offer(photo,frames,offer,Path('.')),(None,432,122))

    def test_dim_native_cards_and_one_unreadable_slot_keep_confirmed_readings(self):
        root = Path(__file__).resolve().parent
        media = root/'research/display-logic-20261118/card-review/style-gallery/media'
        portraits = ui.asset_root()/'splash'
        if not portraits.is_dir():
            portraits = root/'standalone-build/payload/dist/assets/splash'
        for filename, offer, expected in (
            ('initial-three-client.png', (54,28,41), (54,41,28)),
            ('current-draft-hover.webp', (78,875), (875,78)),
        ):
            with self.subTest(filename=filename), Image.open(media/filename) as photo:
                client = ImageEnhance.Brightness(photo.convert('RGB')).enhance(.72)
                box = cards.capture_box((0,0,*client.size))
                x,y,w,h = (box[key] for key in ('left','top','width','height'))
                capture = client.crop((x,y,x+w,y+h)).resize((cards.CAPTURE_WIDTH,cards.CAPTURE_HEIGHT))
                slots = cards.locate_cards(capture,len(offer),partial=True)
                art = tuple(cards._art(capture, slot) if slot else None for slot in slots)
                self.assertEqual(cards.identify_cards(art,offer,portraits,partial=True),expected)
                x,y,w,h = slots[-1]
                covered = capture.copy()
                ImageDraw.Draw(covered).rectangle((x-6,y-4,x+w+6,y+h),fill='#081018')
                remaining = cards.locate_cards(covered,len(offer),partial=True)
                self.assertEqual(sum(slot is not None for slot in remaining),len(offer)-1)
                crops = tuple(cards._art(covered,slot) if slot else None for slot in remaining)
                self.assertEqual(cards.identify_cards(crops,offer,portraits,partial=True),(*expected[:-1],None))

    def test_compact_offer_rechecks_only_unresolved_visible_slots(self):
        photo = Image.new('RGB',(936,474),'#151324')
        frames = ((95,49,224,362),(354,49,224,362),None)
        offer = (10,122,432)
        self.assertIsNotNone(cards.capture_box((0,0,640,360)))
        self.assertIsNone(cards.capture_box((0,0,180,120)))
        with (patch.object(cards,'identify_cards',side_effect=[(None,432,None),(10,)]) as match,
              patch.object(cards,'_read_card_title') as title):
            self.assertEqual(cards.identify_offer(photo,frames,offer,Path('.'),True),(10,432,None))
            self.assertEqual(len(match.call_args.args[0]),1)
            title.assert_not_called()
        with (patch.object(cards,'identify_cards',side_effect=[(None,432,None),(432,)]),
              patch.object(cards,'_read_card_title',return_value=None)):
            self.assertEqual(cards.identify_offer(photo,frames,offer,Path('.'),True),(None,432,None))

    def test_compact_ocr_retries_only_after_a_miss_and_requires_exact_text(self):
        photo = Image.new('RGB',(936,474),'#e5eeee')
        frame = (95,49,224,362)
        for retry,expected in [('熔岩巨兽',54),('熔岩巨轔',None),('熔岩',None)]:
            with patch('ocr_cards.ocr_lines', side_effect=[[],[],[{'text':retry}]]):
                self.assertEqual(cards._read_card_title(photo,frame,{'熔岩巨兽':54},True),expected)
        with patch('ocr_cards.ocr_lines', side_effect=[[{'text':'甲'}],[{'text':'乙'}]]) as ocr:
            self.assertIsNone(cards._read_card_title(photo,frame,{'甲':11,'乙':54},True))
            self.assertEqual(ocr.call_count,2)

    def test_lost_bevel_or_capture_drops_old_reading_after_hover_grace(self):
        target=(1,(0,0,640,360),'client')
        frames=((227,49,223,360),(485,49,223,360))
        shot=SimpleNamespace(size=(390,198),rgb=bytes(390*198*3))
        future=Future()
        future.set_result((875,78))
        for lost in (shot,None):
            state=cards.InitialDraftCards()
            self.addCleanup(state.close)
            with (patch.object(state.worker,'submit',return_value=future) as submit,
                  patch.object(cards,'locate_cards',side_effect=[frames,(None,None),(None,None)])):
                grab=SimpleNamespace(grab=lambda box: shot)
                probe=lambda t:state.find(target,(78,875),lambda:grab,now=t)
                self.assertIsNone(probe(1.))
                self.assertIs(submit.call_args.args[-1],True)
                first=probe(1.02)
                self.assertIsNotNone(first)
                grab.grab=lambda box:lost
                self.assertIs(probe(1.2),first)
                self.assertIsNone(probe(1.4))
                self.assertFalse(state.heroes)

    def test_readings_ignore_bevel_jitter_and_keep_following_actual_hover_resize(self):
        state = cards.InitialDraftCards()
        self.addCleanup(state.close)
        target = (1,(0,0,1538,864),'client')
        scene = Image.new('RGB',(cards.CAPTURE_WIDTH,cards.CAPTURE_HEIGHT))
        shot = SimpleNamespace(size=scene.size,rgb=scene.tobytes())
        capture = lambda: SimpleNamespace(grab=lambda _:shot)
        normal = ((227,49,223,360),(485,49,223,360))
        normal_jitter = ((225,51,226,365),(486,48,221,357))
        hovered = ((227,49,223,360),(472,24,252,407))
        hover_jitter = ((227,49,223,360),(471,26,254,410))
        future = Future()
        future.set_result((875,78))
        with patch.object(state.worker,'submit',return_value=future) as submit, \
             patch.object(cards,'locate_cards',
                          side_effect=(normal,normal_jitter,(),hovered,hover_jitter,(),())):
            self.assertIsNone(state.find(target,(78,875),capture,now=1.))
            first = state.find(target,(78,875),capture,now=1.02)
            self.assertIsNotNone(first)
            self.assertIs(state.find(target,(78,875),capture,now=1.16),first)
            self.assertIs(state.find(target,(78,875),capture,now=1.33),first)
            shifted = state.find(target,(78,875),capture,now=1.49)
            self.assertIsNot(shifted,first)
            self.assertIs(state.find(target,(78,875),capture,now=1.65),shifted)
            self.assertIs(state.find(target,(78,875),capture,now=1.81),shifted)
            self.assertIsNone(state.find(target,(54,875),capture,now=1.97))
        submit.assert_called_once()

    def test_card_emphasizes_rank_and_uses_each_snapshots_rank_total(self):
        stats = {54:{'rank':115,'total':173,'wr':.483,'games':281}, 41:{'rank':92,'total':178,'wr':.493,'games':555},
                 28:{'wr':.466,'total':178}}
        for identifiers in ((54,41),(54,41,28)):
            with self.subTest(identifiers=identifiers):
                frames = [(100 + i*260, 215, 224, 362) for i in range(len(identifiers))]
                calls = []
                original = ImageDraw.ImageDraw.text
                def collect(draw,xy,label,**kwargs):
                    calls.append((label,kwargs))
                    return original(draw,xy,label,**kwargs)
                with patch.object(cards,'hero_stats',side_effect=stats.__getitem__), \
                     patch.object(ImageDraw.ImageDraw,'text',collect):
                    image,_ = cards.render_readings(frames,identifiers)
                self.assertIsNotNone(image.getbbox())
                self.assertEqual([label for label,_ in calls if label.startswith('/')], ['/ 173','/ 178'])
                values = {label:ink for label,ink in calls}
                self.assertGreater(values['115']['font'].size,values['48.3%']['font'].size)
                self.assertGreater(values['48.3%']['font'].size,values['/ 173']['font'].size)
                self.assertEqual(values['48.3%']['fill'],values['115']['fill'])
                self.assertEqual(values['115']['fill'],cards.rank_ink(stats[54]))
                self.assertEqual(values['49.3%']['fill'],values['92']['fill'])

    def bench_rows(self):
        bounds = ui.CAPTURE_METRICS[-1]['bounds']
        heading = next(row for row in bounds if row['text'] == '备选席')
        return [row for row in bounds if row['box'][1] > heading['box'][3]]

    def bench_ranks(self, rows):
        bounds = ui.CAPTURE_METRICS[-1]['bounds']
        edge = next(row['box'][2] for row in bounds if row['text'] == '全英雄位次')
        return [row for row in rows if re.fullmatch(r'\d+', row['text'])
                and abs(row['box'][2] - edge) < 3]

    def session(self,completed=False):
        return {'localPlayerCellId':2,'allowSubsetChampionPicks':True,
                'myTeam':[{'cellId':2,'championId':112},{'cellId':3,'championId':57}],
                'benchChampions':[{'championId':163}],
                'actions':[[{'actorCellId':2,'type':'pick','completed':completed}]]}

    def test_unconfirmed_background_champion_is_not_selected(self):
        draft=gs._parse_draft(self.session(),[92,901,112])
        self.assertIsNone(draft['selfChampionId'])
        self.assertIsNone(draft['team'][0]['championId'])
        self.assertEqual(draft['team'][1]['championId'],57)
        self.assertEqual(draft['initialChoices'],[92,901,112])
        self.assertEqual(draft['bench'],[163])

    def test_confirmation_restores_selected_view_and_drops_offers(self):
        draft=gs._parse_draft(self.session(True),[92,901])
        self.assertEqual(draft['selfChampionId'],112)
        self.assertFalse(draft['initialSelectionPending'])
        self.assertEqual(draft['initialChoices'],[])

    def test_failed_offer_request_stays_pending_instead_of_background(self):
        draft=gs._parse_draft(self.session())
        self.assertTrue(draft['initialSelectionPending'])
        self.assertIsNone(draft['selfChampionId'])
        self.assertEqual(draft['initialChoices'],[])

    def test_owned_champion_list_or_invalid_payload_is_not_an_offer(self):
        for value in ([1,2,3,4],[112,112],[True,57],{'championIds':[112,57]},'112,57',None):
            self.assertEqual(gs.validate_initial_choices(value),[])

    def test_live_reader_requests_only_the_separate_readonly_offer_endpoint(self):
        calls=[]
        def open_request(request,timeout):
            calls.append((request.get_method(),request.full_url))
            value=[92,901,112] if request.full_url.endswith('/subset-champion-list') else self.session()
            return io.BytesIO(json.dumps(value).encode())
        with patch.object(gs,'lcu_phase',return_value='ChampSelect'), \
             patch.object(gs,'lcu_port_token',return_value=('12345','fixture-only')), \
             patch.object(gs._OPENER,'open',side_effect=open_request), \
             patch.dict(gs._draft,{'data':None,'at':0,'phase':None},clear=True):
            result=gs.lcu_draft()
        self.assertEqual(result['initialChoices'],[92,901,112])
        self.assertEqual([method for method,url in calls],['GET','GET'])
        self.assertTrue(calls[1][1].endswith('/lol-lobby-team-builder/champ-select/v1/subset-champion-list'))

    def test_initial_three_rendered_without_background_or_bench(self):
        phase.draft_sheet({'heroId':112,'hero':'维克托','draft':gs._parse_draft(self.session(),[92,901,163])})
        texts=[v['text'] for v in ui.CAPTURE_METRICS[-1]['bounds']]
        self.assertIn('初始英雄候选',texts)
        self.assertIn('锐雯',texts)
        self.assertIn('斯莫德',texts)
        self.assertIn('塔莉垭',texts)
        self.assertNotIn('维克托',texts)
        self.assertNotIn('备选席',texts)

    def test_bench_winrate_and_large_rank_have_a_visible_gap(self):
        original=phase.hero_stats
        samples={950:{'name':'纳亚菲利','rank':164,'total':173,'wr':.456},
                 85:{'name':'凯南','rank':168,'total':173,'wr':.448},
                 497:{'name':'洛','rank':138,'total':173,'wr':.471}}
        with patch.object(phase,'hero_stats',side_effect=lambda key:samples[key] if key in samples else original(key)):
            phase.draft_sheet({'state':'champ_select','heroId':112,'draft':{'selfChampionId':112,'bench':[950,85,497]}},1.2)
        metrics=self.bench_rows()
        ranks=self.bench_ranks(metrics)
        self.assertEqual(len(ranks),3)
        for rank in ranks:
            rates=[r for r in metrics if r['text'].endswith('%') and abs(r['box'][1]-rank['box'][1])<3]
            self.assertTrue(rates)
            self.assertGreaterEqual(rank['box'][0]-rates[0]['box'][2],4)

    def test_population_is_preserved_below_the_prominent_rank(self):
        phase.draft_sheet({'state':'champ_select','heroId':112,'draft':{'selfChampionId':112,'bench':[950,85,497]}},1.2)
        metrics=self.bench_rows()
        ranks=self.bench_ranks(metrics)
        self.assertEqual(len(ranks),3)
        for rank in ranks:
            totals=[r for r in metrics if r['text'].startswith('共 ') and 0<r['box'][1]-rank['box'][1]<30]
            self.assertTrue(totals)
            total=totals[0]
            self.assertGreater(total['box'][1],rank['box'][3])
            self.assertGreater(rank['box'][3]-rank['box'][1],total['box'][3]-total['box'][1]+3)

    def test_full_bench_keeps_every_champion_and_their_stats_on_one_screen(self):
        # Same champion, allies and bench order as the reported selection screen.
        bench = [526, 63, 107, 888, 800, 112, 23, 36, 64, 33]
        team = [{'championId': key, 'isSelf': key == 11} for key in [114, 777, 11, 1, 3]]
        for count in (9, 10):
            for scale in (.8, 1, 1.2):
                with self.subTest(count=count, scale=scale):
                    event = {'state': 'champ_select', 'hotkeyLabel': 'Alt+B', 'pageIndex': 1,
                             'draft': {'selfChampionId': 11, 'team': team, 'bench': bench[:count]}}
                    image = phase.data.render(event, 'draft', scale)
                    self.assertEqual(image.size, (round(360 * scale), round(720 * scale)))
                    rows = self.bench_rows()
                    self.assertFalse(any('翻页' in row['text'] for row in rows))
                    self.assertFalse(any(row['text'] in ('Alt+B', 'Ctrl+Alt+K', '展开玩法') for row in rows))
                    last_bottom = 0
                    for seat, key in enumerate(bench[:count], 1):
                        stats = phase.hero_stats(key)
                        name = next(row for row in rows if row['text'] == stats['name'])
                        top = name['box'][1]
                        self.assertGreater(top, last_bottom)
                        on_line = [row for row in rows if abs(row['box'][1] - top) < 4]
                        rate = next(row for row in on_line if row['text'] == phase.data.percent(stats['wr']))
                        rank = next(row for row in on_line if row['text'] == str(stats['rank']))
                        self.assertTrue(any(row['text'] == f'{seat:02d}' and row['box'][2] < name['box'][0]
                                            and 0 <= row['box'][1] - top < 16 for row in rows))
                        self.assertGreater(rate['box'][0], name['box'][2])
                        self.assertGreater(rank['box'][0], rate['box'][2])
                        population = next(row for row in rows if row['text'] == phase.population_label(stats)
                                          and rank['box'][3] < row['box'][1] < top + 32)
                        last_bottom = population['box'][3]
                    self.assertLess(last_bottom, 686)

    def test_bench_overflow_is_reachable_and_refilling_drops_the_old_page(self):
        bench = [526, 63, 107, 888, 800, 112, 23, 36, 64, 33, 85]
        event = {'state': 'champ_select', 'pageIndex': 1, 'draft': {'bench': bench}}
        phase.data.render(event, 'draft')
        texts = [row['text'] for row in self.bench_rows()]
        self.assertIn(phase.hero_stats(85)['name'], texts)
        self.assertNotIn(phase.hero_stats(33)['name'], texts)
        self.assertTrue(any('翻页' in value for value in texts))
        event['draft']['bench'] = bench[:10]
        phase.data.render(event, 'draft')
        texts = [row['text'] for row in self.bench_rows()]
        self.assertIn(phase.hero_stats(526)['name'], texts)
        self.assertIn(phase.hero_stats(33)['name'], texts)
        self.assertNotIn(phase.hero_stats(85)['name'], texts)

    def test_team_ranks_fit_beside_portraits_at_compact_and_normal_scales(self):
        stats = {'name': '纳亚菲利', 'rank': 164, 'total': 173, 'wr': .456}
        draft = {'team': [{'championId': 950}]}
        event = {'state': 'champ_select', 'draft': draft}
        with patch.object(phase, 'hero_stats', return_value=stats):
            for scale in (.45, .55, .6, .8, 1, 1.2, 2):
                with self.subTest(scale=scale):
                    phase.data.render(event, 'draft', scale)
                    bounds = ui.CAPTURE_METRICS[-1]['bounds']
                    rows = {row['text']: row['box'] for row in bounds if 132 < row['box'][1] < 235}
                    heading, caption = rows['队伍已选'], rows['头像旁为全英雄位次']
                    floor, rank = rows['1楼'], rows['164']
                    winrate = rows['45.6%']
                    name = next(box for label, box in rows.items() if label.startswith('纳亚'))
                    portrait_right = 20 + (26 if scale < .6 else 32)
                    self.assertLess(heading[2], caption[0])
                    self.assertLessEqual(caption[3], floor[1])
                    self.assertGreater(floor[0], portrait_right)
                    self.assertGreater(rank[0], portrait_right)
                    self.assertLessEqual(floor[3], rank[1])
                    self.assertLess(rank[3], name[1])
                    self.assertLessEqual(name[3], winrate[1])
                    self.assertLess(winrate[3], 236)

    def test_team_slots_survive_an_empty_pick_and_bench_reordering(self):
        session = {'localPlayerCellId': 7, 'myTeam': [
            {'cellId': cell, 'championId': key} for cell, key in
            [(5,114),(6,0),(7,11),(8,1),(9,3)]],
            'benchChampions': [{'championId': 526}, {'championId': 63}]}
        event = {'state': 'champ_select', 'draft': gs._parse_draft(session)}
        phase.data.render(event, 'draft')
        before = ui.CAPTURE_METRICS[-1]['bounds']
        def label(rows, text):
            return next(row['box'] for row in rows if row['text'] == text)
        team_top = label(before,'队伍已选')[3]
        team_bottom = label(before,'备选席')[1]
        def team_x(rows, text):
            return next(row['box'][0] for row in rows if row['text'] == text
                        and team_top < row['box'][1] < team_bottom)
        def team_ranks(rows):
            # The visible end of a digit varies with the rank in this batch.
            # Assign the reading to its seat using the slot boundaries.
            return {int((row['box'][0] - 20) // 65): row['text'] for row in rows
                    if team_top < row['box'][1] < team_bottom and row['text'].isdigit()}
        self.assertLess(team_x(before,'待选'), team_x(before,'易'))
        self.assertEqual(team_ranks(before)[0], phase.rank_value(phase.hero_stats(114)))
        self.assertNotIn(1, team_ranks(before))
        for seat in range(1,6):
            self.assertIn(f'{seat}楼', [row['text'] for row in before])
        session['myTeam'][1]['championId'] = 777
        session['myTeam'][0]['championId'] = 57
        session['benchChampions'].reverse()
        event['draft'] = gs._parse_draft(session)
        phase.data.render(event, 'draft')
        after = ui.CAPTURE_METRICS[-1]['bounds']
        self.assertEqual(team_ranks(after)[0], phase.rank_value(phase.hero_stats(57)))
        self.assertEqual(team_ranks(after)[1], phase.rank_value(phase.hero_stats(777)))
        self.assertEqual(label(before,'待选')[:2], label(after,'永恩')[:2])
        self.assertEqual(team_x(before,'易'), team_x(after,'易'))
        self.assertEqual(team_x(before,'菲奥娜'), team_x(after,'茂凯'))
        self.assertEqual(label(before,'芮尔')[1], label(after,'布兰德')[1])
        self.assertEqual(label(before,'布兰德')[1], label(after,'芮尔')[1])


class ClientPortReconnect(unittest.TestCase):
    def test_refused_old_port_is_rediscovered_without_waiting_for_ten_minute_ttl(self):
        from urllib.error import URLError
        cache = {'pt': ('11111', 'fixture-old'), 'at': 1000.0, 'phase': None,
                 'phase_at': 0.0, 'neg_at': 1009.0}
        def opening(req, timeout):
            if ':11111/' in req.full_url:
                raise URLError(ConnectionRefusedError(10061, 'connection refused'))
            return io.BytesIO(b'"ChampSelect"')
        with patch.dict(gs._pt_cache, cache, clear=True), \
             patch.object(gs._OPENER, 'open', side_effect=opening), \
             patch.object(gs.subprocess, 'run', return_value=SimpleNamespace(
                 stdout='--app-port=22222 --remoting-auth-token=fixture-new')) as discover:
            with patch.object(gs.time, 'time', return_value=1010.0):
                self.assertIsNone(gs.lcu_phase(min_gap=0))
            with patch.object(gs.time, 'time', return_value=1012.0):
                self.assertEqual(gs.lcu_phase(min_gap=0), 'ChampSelect')
            self.assertEqual(discover.call_count, 1)

    def test_transient_timeout_and_http_404_do_not_discard_credentials(self):
        from urllib.error import HTTPError, URLError
        cache = {'pt': ('11111', 'fixture-old'), 'at': 1000.0, 'phase': None,
                 'phase_at': 0.0, 'neg_at': 0.0}
        for failure in (URLError(TimeoutError('timed out')),
                        HTTPError('https://127.0.0.1:11111/', 404, 'not found', {}, None)):
            with self.subTest(failure=type(failure).__name__), \
                 patch.dict(gs._pt_cache, cache, clear=True), \
                 patch.object(gs.time, 'time', return_value=1010.0), \
                 patch.object(gs._OPENER, 'open', side_effect=failure):
                self.assertIsNone(gs.lcu_phase(min_gap=0))
                self.assertEqual(gs._pt_cache['pt'], ('11111', 'fixture-old'))

    def test_continuously_refused_rediscovered_port_does_not_repeat_discovery_every_poll(self):
        from urllib.error import URLError
        cache = {'pt': ('11111', 'fixture-old'), 'at': 1000.0, 'phase': None,
                 'phase_at': 0.0, 'neg_at': 0.0}
        # Hold the client identity fixed. Detecting a new process deliberately
        # cancels the delay, and must not depend on a real client on the host.
        ids = (12345,)
        cache.update(process_last_ids=ids, endpoint_owner=ids)
        with patch.object(gs, '_lcu_process_ids', return_value=ids), \
             patch.dict(gs._pt_cache, cache, clear=True), \
             patch.object(gs._OPENER, 'open', side_effect=URLError(
                 ConnectionRefusedError(10061, 'connection refused'))), \
             patch.object(gs.subprocess, 'run', return_value=SimpleNamespace(
                 stdout='--app-port=11111 --remoting-auth-token=fixture-old')) as discover:
            # Preserve v0.1.122 R2 WeGame WMI backoff (10s cooldown after rediscovery).
            for now in (1010.0, 1012.0, 1014.0, 1016.0, 1018.0):
                with patch.object(gs.time, 'time', return_value=now):
                    self.assertIsNone(gs.lcu_phase(min_gap=0))
            self.assertEqual(discover.call_count, 1)
            for now in (1021.0, 1023.0):
                with patch.object(gs.time, 'time', return_value=now):
                    self.assertIsNone(gs.lcu_phase(min_gap=0))
            self.assertEqual(discover.call_count, 2)


if __name__=='__main__':unittest.main()
