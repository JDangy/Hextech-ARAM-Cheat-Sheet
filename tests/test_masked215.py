"""Offline replay of the actual watcher-to-reader call, no live worker import."""
import ast
from collections import Counter
from contextlib import nullcontext
from importlib import util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

here = Path(__file__).resolve().parent
for item in (here/'src', here.parent/'src',here):
    if (item/'card_reader.py').is_file():
        sys.path.append(str(item))
import choice_layout
source = Path(util.find_spec('card_reader').origin).parent


def decisions(source):
    # Stub the platform OCR boundary before loading the real reader and slots.
    dummy = SimpleNamespace(ocr_lines=None,find_augments=None,stat_shard_title=lambda _:None,
                            recover_short_title=None)
    with patch.dict(sys.modules, ocr_cards=dummy):
        spec = util.spec_from_file_location('_probe_card_reader',source/'card_reader.py')
        reader = util.module_from_spec(spec)
        spec.loader.exec_module(reader)
    filename = source/'watch_slots.py'
    module = ast.parse(filename.read_text(encoding='utf-8'))
    block = next(node.body for node in ast.walk(module) if isinstance(node, ast.If)
                 and ast.unparse(node.test)=='now >= next_capture')
    start = next(i for i,n in enumerate(block) if isinstance(n,ast.AugAssign) and 'ocr' in ast.unparse(n.target))
    end = next(i for i,n in enumerate(block) if isinstance(n,ast.Try) and 'reader.read(' in ast.unparse(n))
    return reader, compile(ast.Module(body=block[start+1:end+1],type_ignores=[]), str(filename),'exec')


class Fixture:
    def __init__(self, count=3, source=source):
        self.reader, self.code = decisions(source)
        self.frames = [(20+120*i,0,100,180) for i in range(count)]
        self.band = Image.new('RGB',(120*count,32),'black')
        draw = ImageDraw.Draw(self.band)
        for x,_,_,_ in self.frames:
            for j in range(4):
                a=x+15+j*7
                draw.rectangle((a,9,a+2,23),fill='white')
        self.calls = Counter()
        self.metrics = SimpleNamespace(span=lambda _:nullcontext(), count=lambda _:None)
        self.card = self.reader.CardReader(self.metrics, lambda:10.)
        self.reader.ocr_lines = self.ocr
        self.reader.recover_short_title = self.short
        self.primary_miss = self.weak = self.shard = self.slot_only = None
        self.reader.stat_shard_title=lambda text:text if self.shard else None
        self.captured=[]
        self.reader.find_augments=lambda image,lines:[] if self.shard else [dict(h) for h in lines]

    def short(self, image):
        self.calls['short']+=1
        return []

    def ocr(self, image):
        if image.width == 350:
            self.calls['slot']+=1
            if image.getbbox() is None:
                self.calls['blank']+=1
                return []
            return [dict(name='hit',id=50,score=1.,x=170,text='hit')]
        self.captured.append(image.copy())
        primary = image.width == self.band.width
        self.calls['primary' if primary else 'band']+=1
        scale = image.width/self.band.width
        hits=[]
        for i in range(len(self.frames)):
            x = 120*i
            if i==self.slot_only or (primary and i==self.primary_miss):
                continue
            if not image.crop((round(x*scale),0,round((x+100)*scale),image.height)).getbbox():
                continue
            hits.append(dict(name=str(i),text=str(i),id=i+1,score=.9 if i==self.weak else 1.,
                             x=round((x+50)*scale)))
        return hits

    def read(self, assistant=()):
        band=self.band.copy()
        native = {n-1 for n in self.reader.covered_title_slots(band,self.frames,20)}
        state=dict(band=band,assistant_covered=set(assistant),covered=native | set(assistant),
                   offset=20,frames=self.frames,nbox={'left':35},view_left=15,W=500,
                   F=1.,mode='burst',reader=self.card,METRICS=self.metrics,merge=False,
                   time=SimpleNamespace(perf_counter=lambda:0.))
        exec(self.code,state)
        return [h['name'] for h in state['hits']]


class MaskedFallback(unittest.TestCase):
    def test_each_single_mask_and_reveal(self):
        for count in (3,4):
            for i in range(count):
                with self.subTest(count=count,index=i):
                    item=Fixture(count)
                    all_names=list(map(str,range(count)))
                    self.assertEqual(item.read(),all_names)
                    item.calls.clear()
                    self.assertEqual(item.read([i]),[name for name in all_names if name!=str(i)])
                    self.assertEqual(item.calls,dict(primary=1))
                    self.assertIsNone(item.captured[-1].crop((i*120,0,i*120+100,32)).getbbox())
                    self.assertEqual(item.read(),all_names)
                    self.assertEqual(item.calls['primary'],2)
                    self.assertEqual(item.read(),all_names)
                    self.assertEqual(item.calls['primary'],2)  # exact visible cache still works

    def test_visible_slot_miss_still_retries_band_and_slot(self):
        item=Fixture()
        item.primary_miss=2
        self.assertEqual(item.read([0]),['1','2'])
        self.assertEqual(item.calls,dict(primary=1,band=1))
        item=Fixture()
        item.slot_only=1
        self.assertEqual(item.read([2]),['0','hit'])
        self.assertEqual(item.calls,dict(primary=1,band=1,slot=1))

    def test_weak_visible_title_keeps_second_pass(self):
        item=Fixture()
        item.weak=2
        self.assertEqual(item.read([1]),['0','2'])
        self.assertEqual(item.calls,dict(primary=1,band=1))

    def test_original_coverage_used_once_and_native_weak_retry_unchanged(self):
        for native, assistant in ((False,()),(True,()),(False,(1,))):
            item=Fixture()
            item.weak=2
            if native:
                ImageDraw.Draw(item.band).rectangle((10,0,95,31),fill=(8,12,16),outline=(150,100,40))
            with patch.object(item.reader, 'covered_title_slots', wraps=item.reader.covered_title_slots) as detect:
                item.read(assistant)
            self.assertEqual(detect.call_count,1)
            self.assertEqual(item.calls['band'],int(bool(assistant)))

    def test_mixed_native_and_assistant_coverage(self):
        item=Fixture(4)
        draw=ImageDraw.Draw(item.band)
        draw.rectangle((20,0,180,31),fill=(8,12,16),outline=(150,100,40))
        self.assertEqual(item.reader.covered_title_slots(item.band,item.frames,20),{1,2})
        self.assertEqual(item.read([0,3]),['2'])
        self.assertEqual(item.calls,dict(primary=1))
        for x in (0,120,360):
            self.assertIsNone(item.captured[-1].crop((x,0,x+100,32)).getbbox())
        self.assertEqual(item.read([0,2,3]),[])
        self.assertEqual(item.calls,dict(primary=1))

    def test_shard_positions_and_fully_masked(self):
        item=Fixture(4)
        item.shard=True
        self.assertEqual(item.read([0,2]),[])
        self.assertEqual(item.card.shard_slots,(None,'1',None,'3'))
        self.assertEqual(item.calls,dict(primary=1))
        item.read([0,1,2,3])
        self.assertEqual(item.calls,dict(primary=1))
        self.assertEqual(item.card.shard_slots,())

    def test_standalone_reader_still_detects_native_tooltip(self):
        item=Fixture()
        ImageDraw.Draw(item.band).rectangle((10,0,95,31),fill=(8,12,16),outline=(150,100,40))
        before=item.band.tobytes()
        hits,_,_=item.card.read(item.band,1.,'burst',35,15,500,item.frames)
        self.assertEqual([h['name'] for h in hits],['1','2'])
        self.assertEqual(item.calls,dict(primary=1))
        self.assertEqual(item.band.tobytes(),before)


if __name__=='__main__':
    unittest.main()
