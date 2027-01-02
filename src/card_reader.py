"""Bounded, sequential name-band recognition; retains the existing fallbacks."""
import time
from PIL import Image
from choice_layout import detail_span
from ocr_cards import ocr_lines,find_augments,recover_short_title,stat_shard_title
from slots import slot_of


def covered_title_slots(band,frames,offset):
    """Find card titles clipped by the game's tooltip, using the captured name band."""
    if not frames:return set()
    width=frames[0][2]
    covered=set()
    for fraction in (.38,.58,.72):
        y=round((band.height-1)*fraction)
        span=detail_span(band.crop((0,y,band.width,y+1)),width)
        if span is None:continue
        left,right=span[0]+offset,span[1]+offset
        for slot,(x,_,w,_) in enumerate(frames,1):
            if left<x+w*.88 and right>x+w*.12:covered.add(slot)
    return covered


class CardReader:
    def __init__(self,metrics,clock=time.monotonic):
        self.metrics,self.clock=metrics,clock
        self.clear()

    def clear(self):
        self._key=None;self._pixels=None;self._hits=None;self._at=0.
        self.shard_slots=()

    def _expire_frame(self):
        # Stable titles can postpone the next OCR for seconds. The old pixels
        # stop being reusable much earlier, independently of the shard result.
        if self._pixels is not None and self.clock()-self._at>=.75:
            self._key=self._pixels=self._hits=None

    def read(self,band,factor,mode,band_left,view_left,view_width,frames=None,*,
             masked_slots=None,assistant_masked=False):
        # Only an exact, complete, very recent result may be reused. Incomplete
        # reads always retry; any pixel change (including a reroll) invalidates it.
        count=len(frames) if frames else 3
        offset=band_left-view_left
        def slot_at(x):
            return slot_of(offset+x,view_width,frames)
        key=(band.size,factor,mode,band_left,view_left,view_width,tuple(frames or ()))
        self._expire_frame()
        if not masked_slots and key==self._key and self._hits is not None:
            if self._pixels==band.tobytes():
                self.metrics.count('ocr_exact_frame_reuse')
                return [dict(h) for h in self._hits],[],[]
        # No further reuse is possible. Release the previous full band before
        # making any enlarged fallback images, especially on rerolls.
        self.clear()
        # The watcher supplies the one-based slots already blacked out in
        # this very capture. Other callers retain automatic tooltip handling.
        covered=covered_title_slots(band,frames,offset) if masked_slots is None else masked_slots
        if covered:
            if len(covered)==count:
                self.clear()
                return [],[],[]
            if masked_slots is None:
                band=band.copy()
                for slot in covered:
                    x,_,width,_=frames[slot-1]
                    band.paste((0,0,0),(max(0,x-offset),0,min(band.width,x+width-offset),band.height))
        shards = {}

        def collect_shards(lines, left=0, scale=1):
            for line in lines:
                name = stat_shard_title(line['text'])
                if not name or not frames:
                    continue
                x = left + line['x'] / scale
                slot = slot_at(x)
                card_x, _, card_width, _ = frames[slot-1]
                if slot not in covered and card_x + card_width*.12 <= x+offset <= card_x + card_width*.88:
                    shards.setdefault(slot,set()).add(name)

        def parsed_slots():
            return {slot_at(hit['x']) for hit in hits} | set(shards)

        self.metrics.count('ocr_frames')
        with self.metrics.span('ocr_primary'):
            im=band.resize((int(band.width*factor),int(band.height*factor)),Image.Resampling.LANCZOS) if factor>1.01 else band
            lines=ocr_lines(im)
            for line in lines:line['x']/=factor
            collect_shards(lines)
            hits=[h for h in find_augments(im,lines) if slot_at(h['x']) not in covered]
            del im
        lines2=[]
        # An assistant mask used to trigger a larger read even with the
        # remaining slots filled. Keep that audit for uncertain neighbours.
        weak_visible = assistant_masked and any(h.get('score',0)<.99999 for h in hits)
        if mode in ('scan','burst') and (len(parsed_slots())<count-len(covered) or weak_visible):
            self.metrics.count('ocr_fallback_frames')
            f2=min(max(2.4,factor),4096/band.width)
            if f2>factor+.01:
                with self.metrics.span('ocr_fallback_band'):
                    im2=band.resize((int(band.width*f2),int(band.height*f2)),Image.Resampling.LANCZOS)
                    lines2=ocr_lines(im2)
                    for line in lines2:line['x']/=f2
                    collect_shards(lines2)
                    seen={h['name'] for h in hits}
                    for hit in find_augments(im2,lines2):
                        if slot_at(hit['x']) not in covered and hit['name'] not in seen:hits.append(hit);seen.add(hit['name'])
                    del im2
            for slot in range(1,count+1):
                if slot in covered or slot in parsed_slots():continue
                with self.metrics.span('ocr_fallback_slot'):
                    if frames:
                        left,_,width,_=frames[slot-1]
                        x0,x1=max(0,left-offset),min(band.width,left+width-offset)
                    else:
                        lo,hi=((0.,.314),(.314,.671),(.671,1.))[slot-1]
                        x0,x1=round(band.width*lo),round(band.width*hi)
                    sub=band.crop((x0,0,x1,band.height))
                    enlarged=sub.resize((int(sub.width*3.5),int(sub.height*3.5)),Image.Resampling.LANCZOS)
                    got=[]
                    slot_lines = ocr_lines(enlarged)
                    collect_shards(slot_lines, x0, 3.5)
                    slot_hits = find_augments(enlarged,slot_lines)
                    del enlarged
                    for hit in slot_hits:
                        x=x0+hit['x']/3.5
                        if slot_at(x)==slot:
                            hit['x']=x;got.append(hit)
                    if got:
                        top=max(got,key=lambda h:h['score'])
                        if top['name'] not in {h['name'] for h in hits}:hits.append(top)
                    elif slot not in shards:
                        for hit in recover_short_title(sub):
                            hit['x']+=x0
                            if (slot_at(hit['x'])==slot
                                    and hit['name'] not in {h['name'] for h in hits}):hits.append(hit)
        if shards and not any(hit.get('score',0)>=.99999 for hit in hits):
            names = tuple(next(iter(shards[slot])) if len(shards.get(slot,()))==1 else None
                          for slot in range(1,count+1))
            if any(names):
                self.shard_slots = names
                hits = []
        complete_augments = (len(hits)==count and len({h['id'] for h in hits})==count and
                             len({slot_at(h['x']) for h in hits})==count and
                             all(h.get('score',0)>=.99999 for h in hits))
        if not covered and (complete_augments or (self.shard_slots and all(self.shard_slots))):
            self._key,self._pixels,self._hits,self._at=key,band.tobytes(),[dict(h) for h in hits],self.clock()
        return hits,lines,lines2
