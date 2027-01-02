"""Per-match headliner evidence from the visible game UI. Store no OCR text."""
import json
from pathlib import Path
import re
import unicodedata
from functools import lru_cache


def key(text):
    return ''.join(ch for ch in unicodedata.normalize('NFKC', text).casefold() if ch.isalnum())


CATALOG = json.loads((Path(__file__).resolve().parents[1] / 'data/headliners.json').read_text('utf-8'))


def rule_pack(build,cache=None):
    """A reviewed local data pack may extend this client without replacing the exe."""
    if not isinstance(build,str) or not re.fullmatch(r'\d+\.\d+\.\d+\.\d+',build):
        return CATALOG
    if cache is None:
        from data_snapshot import CACHE
        cache=CACHE
    path=Path(cache)/'headliner-rules'/(build+'.json')
    try:
        if path.stat().st_size>262144:return CATALOG
        value=json.loads(path.read_text('utf-8'))
        if not isinstance(value['reviewedBuilds'],list) or build not in value['reviewedBuilds'] or value['patch']!=build.rsplit('.',2)[0]:return CATALOG
        entries=value['headliners']
        if not 1<=len(entries)<=80 or len({v['id'] for v in entries})!=len(entries):return CATALOG
        for v in entries:
            if (not re.fullmatch('[a-z][a-z0-9_]{0,39}',v['id']) or not isinstance(v['name'],str)
                    or not 1<=len(v['name'].strip())<=32):return CATALOG
            if not v['cues'] or any(not isinstance(cue,str) or not 5<=len(key(cue))<=100 for cue in v['cues']):return CATALOG
            if not isinstance(v.get('aliases',[]),list) or any(not isinstance(n,str) for n in v.get('aliases',[])):return CATALOG
            if v.get('choices',3) not in (3,4) or any(type(n)!=int or not 3<n<=30 for n in v.get('extraNodes',[])):return CATALOG
        return value
    except (OSError,KeyError,TypeError,ValueError):return CATALOG


def cue_index(catalog):
    cues={}
    for entry in catalog['headliners']:
        names=[entry['name'],*entry.get('aliases',[])]
        cues[entry['id']]=tuple(key(cue) for cue in entry['cues'])+tuple(key('赛季之星'+name) for name in names)
    return cues


CUES=cue_index(CATALOG)


def from_game_text(lines,index=CUES):
    # UI settings, player chat and the scoreboard can list several bands. A bare
    # skin/hero name, card title, mission or conflicting evidence proves nothing.
    parts = [key(line) for line in lines if line and not re.search(r'\[(?:所有人|小队|队伍|队伍聊天)\]',line)]
    spans = parts + [a+b for a,b in zip(parts,parts[1:])]
    matches = [identifier for identifier, cues in index.items()
               if any(cue in span for span in spans for cue in cues)]
    return matches[0] if len(matches)==1 else None


class MatchHeadliner:
    def __init__(self, build=None):
        self.use_build(build)
        self.clear()

    def use_build(self,build):
        self.build=build
        self.catalog=rule_pack(build)
        self.by_id={entry['id']:entry for entry in self.catalog['headliners']}
        self.index=cue_index(self.catalog)

    def clear(self):
        self.session = None
        self.gt = None
        self.identifier = None
        self.source = None
        self.last_text = None
        self.next_probe = 0

    def observe_game(self, session, gt):
        restarted = self.session != session or (self.gt is not None and gt < self.gt-8)
        if restarted:
            self.clear()
        self.session, self.gt = session, gt
        return restarted

    def observe_text(self, lines):
        identifier = from_game_text(lines,self.index)
        previous, self.last_text = self.last_text, identifier
        if identifier and previous == identifier and self.source != 'native_text':
            self.identifier, self.source = identifier, 'native_text'

    def observe_choices(self, count, level, gt, verified_names):
        # A later personal reward can have its own layout. Only the opening
        # ordinary pick on a reviewed client build supports this inference.
        if (self.identifier is None and count==4 and len(set(verified_names))==4 and level==3 and 0<=gt<=90
                and self.build in self.catalog['reviewedBuilds']):
            candidates=[entry['id'] for entry in self.by_id.values() if entry.get('choices')==4]
            if len(candidates)==1:
                self.identifier, self.source = candidates[0], 'opening_four'

    def observe_kda_reward(self):
        if 'kda' in self.by_id and (self.source!='native_text' or self.identifier=='kda'):
            self.identifier,self.source='kda','native_badge'

    @property
    def rules(self):
        return self.by_id.get(self.identifier,{})

    def as_event(self):
        return {'id':self.identifier,'name':self.rules.get('name'),'source':self.source or 'unknown',
                'gameBuild':self.build,'rule':self.rules.get('rule'),
                'reviewedBuild':self.build in self.catalog['reviewedBuilds']}


def label(context):
    if not context:return ''
    if not context.get('name'):return '新版赛季之星待核对' if context.get('reviewedBuild') is False else '赛季之星待确认'
    return context['name']+('（四选一推断）' if context.get('source')=='opening_four' else '')


@lru_cache(maxsize=1)
def kda_mark():
    import numpy as np
    from PIL import Image
    with Image.open(Path(__file__).resolve().parents[1] / 'data/kda-bonus-mark.png') as template:
        return np.asarray(template.convert('L'),dtype=np.float32)


def kda_reward_visible(capture, rect, frames):
    """Require the distinctive native K/DA wordmark above two separate cards."""
    import cv2
    import numpy as np
    if len(frames)!=3:return False
    votes=0
    for index,(x,y,cw,ch) in enumerate(frames):
        box={'left':rect[0]+x+round(cw*.172),'top':rect[1]+y-round(ch*.111),
             'width':round(cw*.656),'height':round(ch*.097)}
        bgr=np.asarray(capture.grab(box))[:,:,:3].astype(np.float32)
        score=bgr[:,:,2]-bgr[:,:,1]*.62-bgr[:,:,0]*.12
        small=cv2.resize(score,(104,25),interpolation=cv2.INTER_AREA)
        edges=small-cv2.GaussianBlur(small,(7,7),0)
        padded=cv2.copyMakeBorder(edges,2,2,3,3,cv2.BORDER_CONSTANT)
        if cv2.matchTemplate(padded,kda_mark(),cv2.TM_CCOEFF_NORMED).max()>.54:
            votes+=1
        # With two matching or two absent badges, card three cannot change
        # the majority. Only a split vote requires the third read.
        if index==1 and votes!=1:
            return votes==2
        del bgr,score
    return votes>=2


def read_announcements(target, expected_pid=None):
    """Read announcements only while the same game remains visible; exclude player chat."""
    from PIL import Image, ImageDraw
    from win_overlay import foreground_target, passive_choice_target, visible_panel_rects
    from ocr_cards import ocr_lines
    import mss
    def visible():
        return (foreground_target() == target or
                (expected_pid and passive_choice_target(target, expected_pid) == target))
    if not visible():return []
    _,rect,_=target
    left,top,right,bottom=rect
    w,h=right-left,bottom-top
    # The lower left includes player chat and the bottom rows contain the HUD.
    regions=((.02,.02,.80,.33),(.24,.33,.79,.67),(.29,.66,.74,.91))
    texts=[]
    for x0,y0,x1,y1 in regions:
        x,y=left+round(w*x0),top+round(h*y0)
        bounds={'left':x,'top':y,'width':round(w*(x1-x0)),'height':round(h*(y1-y0))}
        # Each region needs a different DIB anyway. MSS returns an owned
        # bytearray, so free the capture surface before RGB conversion and OCR.
        with mss.MSS() as capture:
            if not visible():return []
            shot=capture.grab(bounds)
        if not visible():return []
        image=Image.frombytes('RGB',shot.size,shot.raw,'raw','BGRX')
        del shot
        draw=ImageDraw.Draw(image)
        for l,t,r,b in visible_panel_rects():
            draw.rectangle((l-x,t-y,r-x,b-y),fill='black')
        # ImageDraw keeps the original unscaled surface alive. Release it
        # before recognition and before the next full-width capture.
        del draw
        if image.width>1600:
            image=image.resize((1600,round(image.height*1600/image.width)),Image.Resampling.LANCZOS)
        texts.extend(line['text'] for line in ocr_lines(image))
        del image
    return texts
