"""Session-local playbook state. Seeing a card never establishes ownership."""
from collections import Counter
import re

# Only these two substitutions are backed by the reviewed home-office build.
SWAPS = {1134: (6697,'狂妄'), 3018: (2512,'猎魔人弩箭')}


def _as_ids(raw):
    if not isinstance(raw,(list,tuple)) or any(type(i) is not int or i <= 0 for i in raw):
        return None
    return tuple(sorted(raw))


def _ids(slots):
    return frozenset(row['id'] for row in slots or () if isinstance(row, dict)
                     and type(row.get('id')) is int and 0 < row['id'] < 2**31)


def primary_rune_id(route):
    """Use an explicit route emblem when provided, otherwise the first core."""
    chosen = route.get('primaryRuneId')
    if type(chosen) is int and chosen in _ids(route.get('runes')):
        return chosen
    for group in ('runes', 'backup'):
        for rune in route.get(group) or ():
            ident = rune.get('id') if isinstance(rune, dict) else None
            if type(ident) is int and 0 < ident < 2**31:
                return ident
    return None


def held_rate(row, meta):
    """A valid zero is a rate. Unknown denominators never qualify for a ranking."""
    if not isinstance(row, (tuple, list)) or len(row) < 3:
        return None
    games, rate, low = row[:3]
    if (type(games) is not int or games <= 0 or type(rate) not in (int, float)
            or not 0 <= rate <= 1 or low not in (0, 1)):
        return None
    if len(row) >= 4:
        wins = row[3]
        if type(wins) is not int or not 0 <= wins <= games or abs(wins / games - rate) > .000001:
            return None
    threshold = meta.get('lowSampleThreshold')
    return rate, games, bool(low or type(threshold) is not int or threshold <= 0 or games < threshold)


PROJECT_CREDIT = '@百香里_'


def _credit_alias(label):
    # Some older cached exports placed the underscore before this exact handle.
    return PROJECT_CREDIT if label in ('_百香里', '@' + '_百香里', '＠_百香里') else label


def credit_label(route):
    """Use only the credit on this route or its reviewed ID-specific display label."""
    source = route.get('source') or {}
    if route.get('kind') == 'stats' or source.get('stressOnly') is True:
        return PROJECT_CREDIT
    sources = route.get('sources') or ()
    credit = source.get('credit')
    if sources and isinstance(sources[0], dict):
        first = sources[0]
        scope, name = first.get('scope'), first.get('name')
        kind, bvid = first.get('kind'), first.get('bvid')
    elif isinstance(credit, dict):
        scope, name = credit.get('kind'), credit.get('nickname')
        kind, bvid = 'video', credit.get('bvid')
    else:
        label = route.get('_displayCredit')
        if not isinstance(label,str) or not label.isprintable():
            return ''
        return _credit_alias(label.strip().removeprefix('出装参考 ').removeprefix('参考 '))
    if kind not in ('video', 'site', 'local') or scope not in ('reference', 'equipment'):
        return ''
    if kind == 'video' and (not isinstance(bvid, str) or not re.fullmatch(r'BV[A-Za-z0-9]{10}', bvid)):
        return ''
    if not isinstance(name, str) or not name.isprintable():
        return ''
    name = name.strip().lstrip('@＠').strip()
    if not name or (kind == 'video' and len(name) > 32):
        return ''
    return _credit_alias('@'+name) if kind == 'video' else name


def abbreviated(route):
    name = route['title'].split('（',1)[0].split('(',1)[0].strip()
    return '居家办公' if route['id']=='draven-home-office' else name.removesuffix('流') or route['title']


def bought_slots(items, inventory):
    """Each copy pays for one matching slot. None means no reliable inventory."""
    if inventory is None:
        return None
    count = Counter(inventory)
    slots = set()
    for index,item in enumerate(items):
        ident = item.get('id') if isinstance(item,dict) else None
        if type(ident) is int and count[ident]:
            count[ident] -= 1
            slots.add(index)
    return frozenset(slots)


def _swap_items(record, held, selected):
    rules = record.get('swaps')
    if rules is None and record['id'] == 'draven-home-office':
        rules = [{'whenHeld': rid, 'replace': 6699, 'with': {'id': iid, 'name': name}}
                 for rid, (iid, name) in SWAPS.items()]
    if not held or not rules:
        return record
    base = record.get('items') or []
    counts = Counter(item['id'] for item in base if isinstance(item, dict) and type(item.get('id')) is int)
    available = _ids(record.get('runes')) | _ids(record.get('backup'))
    candidates = {}
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        rid, target, item = rule.get('whenHeld'), rule.get('replace'), rule.get('with')
        if (type(rid) is not int or rid not in held or rid not in available
                or type(target) is not int or counts[target] != 1
                or not isinstance(item, dict) or type(item.get('id')) is not int or item['id'] <= 0
                or not isinstance(item.get('name'), str) or not item['name'].strip()):
            continue
        candidates.setdefault(target, []).append((rid, item))
    replacements = {}
    for target, options in candidates.items():
        if len(options) > 1:
            options = [pair for pair in options if pair[0] == selected]
        if len(options) == 1:
            replacements[target] = options[0][1]
    if not replacements:
        return record
    # Resolve against original slots in one pass. Never chain A -> B -> C.
    return dict(record, items=[replacements.get(item['id'], item) if isinstance(item, dict)
                               and type(item.get('id')) is int else item for item in base])


class Progress:
    def __init__(self, routes=(), *, insights=()):
        self.routes = routes
        self.insights = insights
        self.held = frozenset()
        self.skills = {}
        self.completed = set()
        self.authoritative = False
        self.inventory = None
        self.policy = 'auto'
        self.pinned = None
        self.auto = None
        self.branch = None
        self.conflict = False
        self.core = [_ids(row.get('runes')) for row in routes]
        self.available = frozenset().union(*self.core, *(_ids(row.get('backup')) for row in routes))

    @property
    def main(self):
        return self.auto if self.policy == 'auto' else self.pinned

    def restore(self, previous):
        """Carry same-match state across a statistics refresh."""
        self.authoritative = previous.authoritative
        self.inventory = previous.inventory
        self.skills = previous.skills.copy()
        self.completed = previous.completed.copy()
        self._update(previous.held & self.available)
        if previous.pinned is not None:
            chosen = previous.routes[previous.pinned]['id']
            for index, row in enumerate(self.routes):
                if row['id'] == chosen:
                    self.select(index, previous.policy)
                    if previous.branch in self.held:
                        self.branch = previous.branch
                    break

    @property
    def signature(self):
        return self.held,self.inventory,self.policy,self.main,self.authoritative,self.branch

    def feed(self, state):
        self.inventory = _as_ids(state.get('inventoryIds'))
        actual = _as_ids(state.get('confirmedAugmentIds'))
        signals = state.get('held')
        if isinstance(signals, list):
            confirmed = {}
            for signal in signals:
                if (not isinstance(signal, dict) or signal.get('evidence') not in ('confirmed', 'manual')
                        or type(signal.get('runeId')) is not int or signal['runeId'] not in self.available):
                    continue
                rid = signal['runeId']
                key = signal.get('skill')
                key = key if key in ('Q','W','E','R') else None
                confirmed[rid] = key if confirmed.get(rid, key) == key else None
            if 'confirmedAugmentIds' not in state:
                actual = tuple(confirmed)
            self.skills = {rid:key for rid,key in confirmed.items() if key and rid in (actual or ())}
        elif 'confirmedAugmentIds' in state or 'held' in state:
            self.skills.clear()
        if actual is not None:
            self.authoritative = True
            self._update(frozenset(actual) & self.available)
        elif ('confirmedAugmentIds' in state or 'held' in state) and self.authoritative:
            self.authoritative = False
            self._update(frozenset())
        if 'selectedSwapRuneId' in state:
            selected = state['selectedSwapRuneId']
            self.branch = selected if type(selected) is int and selected in self.held else None

    def take_completion(self):
        """Called only outside a deal. A core list alone is never a completion rule."""
        index = self.main
        if index is None:
            if len(self.routes) != 1:
                return None
            index = 0
        route = self.routes[index]
        required = route.get('completionAll')
        if not required or route['id'] in self.completed:
            return None

        def met(option):
            if not isinstance(option, dict):
                return False
            rid = option.get('runeId')
            return (type(rid) is int and rid in self.held and
                    ('skill' not in option or (option['skill'] in ('Q','W','E','R') and
                                               self.skills.get(rid) == option['skill'])))

        if isinstance(required, list) and all(isinstance(group,list) and any(map(met, group))
                                               for group in required):
            rid = primary_rune_id(route)
            if rid:
                self.completed.add(route['id'])
                return rid
        return None

    def mark(self, ident):
        if not self.authoritative and ident in self.available:
            self._update(self.held ^ {ident})

    def _update(self, held):
        if held == self.held:
            return
        self.held = held
        # A shared core never breaks ties. If multiple routes have their own
        # decisive runes, preserve a valid choice until the player intervenes.
        # A statistical fallback should neither take over the user's author
        # route nor make its unique core ambiguous after a stats update.
        authored = {i: group for i, group in enumerate(self.core)
                    if self.routes[i].get('kind') != 'stats'}
        signals = {i for i,cores in authored.items() for rid in cores & held
                   if sum(rid in group for group in authored.values())==1}
        self.conflict = len(signals)>1
        if len(signals)==1:
            self.auto=next(iter(signals))
        elif self.auto not in signals:
            self.auto=None
        if self.branch not in held:
            self.branch = None

    def select(self, idx, mode):
        if mode not in ('auto','follow','lock') or not 0 <= idx < len(self.routes):
            return
        self.policy = mode
        self.pinned = None if mode=='auto' else idx

    def route(self, index):
        return _swap_items(self.routes[index], self.held, self.branch)

    def status(self, index):
        if self.policy == 'lock':
            return '已锁定'
        if self.policy == 'follow':
            return '可转'+abbreviated(self.routes[self.auto]) if self.auto not in (None,index) else '已关注'
        if self.conflict:
            return '多套可用'
        return '随发牌' if self.main is None or self.main==index else '预览'

