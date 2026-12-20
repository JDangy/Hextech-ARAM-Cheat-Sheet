"""The only route selector in the shop lives alongside the top rune."""
from PIL import Image,ImageDraw
import panel_tactical as ui
from game_playbook import _Section, _assemble, _chevron, _gear_icon, _mark_owned, _dismiss, _wrapped
from route_progress import bought_slots, credit_label, SWAPS, primary_rune_id
from single_line import fit_label

_GOLD=(246,212,130)
_AQUA=(42,200,203)
_OWNED_LABEL=(208,221,214)
_RAIL=75
_DRAWER_MIN=112
_HOVER_MIN=80


def _plate(w,h,scale):
    card=_Section(w,h,scale)
    W,H=card.image.size
    card.draw.rectangle((0,0,W-1,H-1),fill=(2,25,34,253),outline=(138,112,74),width=max(1,card.s(1)))
    return card


def _credit(card,route,center,y,room):
    """A handle must fit in full. A missing byline leaves its row empty."""
    label=credit_label(route)
    if not label:
        return False
    for size in (12,11,10,9):
        face=ui.font(card.s(size),text=label)
        if face.getlength(label)+2<=card.s(room):
            ui.draw_credit(card.draw,(card.s(center),card.s(y)),label,face)
            return True
    return False


def _hover_size(text,width,scale):
    pad=5 if width<112 else 10
    for fs in (14,13,12,11):
        if len(_wrapped(text,width-pad*2,fs,scale,True))<=2:
            return fs,pad
    return None


def _title(card,route):
    """One title and one optional byline. Neither field changes the rail."""
    center=card.w//2
    room=card.w-7
    _emblem(card,route,center-18,3,36)
    title=route['title']
    size=next((s for s in (13,12,11) if card.text_width(title,s,True)<=room),11)
    name=fit_label(title,room,lambda v:card.text_width(v,size,True))
    if name.endswith('…'):
        name=name[:-1].rstrip(' （(【[「·、，：-')+'…'
    card.centered(center,41,name,size,_GOLD,True)
    return _credit(card,route,center,65,room)


def _emblem(card,route,x,y,diameter=36):
    size=card.s(diameter)
    ref=primary_rune_id(route)
    art=ui.icon('aug',ref,size) if ref else ui.icon('hero',route['heroId'],size)
    disc=Image.new('RGBA',(size,size),(5,16,22,255))
    if art:disc.alpha_composite(art)
    mask=Image.new('L',(size,size))
    ImageDraw.Draw(mask).ellipse((0,0,size-1,size-1),fill=255)
    card.image.paste(disc,(card.s(x),card.s(y)),mask)
    card.draw.ellipse((card.s(x),card.s(y),card.s(x)+size-1,card.s(y)+size-1),
                      outline=ui.BRASS,width=max(1,card.s(1)))


def _yield_to_tooltip(image, buttons, interval):
    """Cut through the assembled rail, drawer, labels and Win32 input windows."""
    start, end = max(0, interval[0]), min(image.height, interval[1])
    if start >= end:
        return
    image.paste((0, 0, 0, 0), (0, start, image.width, end))

    def visible(rect):
        l, t, r, b = rect
        if b <= start or t >= end:
            return rect
        # A hotspot is a single rectangle. Retain the larger exposed part.
        if start-t > b-end:
            b = start
        else:
            t = end
        return (l, t, r, b) if t < b else None

    for key, rect in list(buttons.items()):
        area = visible(rect)
        if area:
            buttons[key] = area
        else:
            del buttons[key]
    buttons.title_rect = visible(buttons.title_rect) or (0, 0, 0, 0)


def render_dock(progress,index,drawer,scale,room,*,hover=None,tooltip=None):
    current=progress.route(index)
    items=current.get('items') or ()
    if not 1<=len(items)<=6 or room<round(_RAIL*scale):
        raise ValueError('No displayable shop rail')
    paid=bought_slots(items,progress.inventory)
    # The playbook lists equipment, without a verified purchase sequence.
    selectable=[(j,route) for j,route in enumerate(progress.routes)
                if 1<=len(route.get('items') or ())<=6]
    # Space is scarce next to the shop. Keep the top and width anchored;
    # only the bottom edge follows the number of real items.
    height=84+65*len(items)
    available=int(room/scale)
    # Never size the rail to the longest name. Hover reveals the full text.
    rail=_RAIL
    side=min(236,available-rail-2)
    center=rail//2
    card=_plate(rail,height,scale)
    spots={}
    if len(selectable)>1 and side>=_DRAWER_MIN:
        _chevron(card,rail-10,21,-1 if drawer=='routes' else 1,_AQUA,5)
        spots['shop-routes']=(4,3,rail-2,74)
    credited=_title(card,current)
    card.line(75,2,rail-2)
    for j,item in enumerate(items):
        y=83+j*65
        key='gear-'+str(j)
        _gear_icon(card,item,center-18,y,36)
        color=ui.IVORY
        if paid and j in paid:
            _mark_owned(card,center-18,y,36)
            color=_OWNED_LABEL
        name=fit_label(item['name'],rail-7,lambda v:card.text_width(v,14,True))
        card.centered(center,y+41,name,14,color,True)
        if side>=_HOVER_MIN:
            spots[key]=(5,y-4,rail-5,y+60)
    elements=[(card,0,0,spots)]
    width=card.image.width
    # This passive label adds no mouse region. Title and equipment name are
    # separate source fields; neither is a per-item recommendation.
    if hover and not drawer and side>=_HOVER_MIN:
        is_title=hover=='title'
        index_at_cursor=None if is_title else int(hover.split('-')[1])
        if is_title or 0<=index_at_cursor<len(items):
            text=current['title'] if is_title else items[index_at_cursor]['name']
            author=credit_label(current) if is_title and not credited else ''
            w=min(side,max(round(card.text_width(text,14,True)),round(card.text_width(author,12)))+24)
            # A hover label must reveal the full name, never another ellipsis.
            fit=_hover_size(text,w,scale)
            if fit:
                fs,pad=fit
                label=_Section(w, height, scale)
                used=label.wrap(pad,8,text,fs,ui.IVORY,width=w-pad*2,lines=2,line_height=19,bold=True)
                h=16+used+(18 if author else 0)
                popup=_plate(w,h,scale)
                popup.image.alpha_composite(label.image)
                if author:
                    _credit(popup,current,w/2,h-12,w-12)
                middle=38 if is_title else 101+index_at_cursor*65
                top=max(0,min(height-h,middle-h//2))
                dx=width+round(scale)
                elements.append((popup,dx,round(top*scale),{}))
                width=dx+popup.image.width
    if drawer and side>=_DRAWER_MIN:
        selector=drawer=='routes'
        slot=int(drawer.split('-')[1]) if not selector else 0
        if selector or slot<len(items):
            swap=(not selector and current['id']=='draven-home-office' and current.get('swaps') is None
                  and progress.routes[index]['items'][slot]['id']==6699)
            dh=63+46*len(selectable) if selector else 92 if swap else 72
            dx=width+round(scale)
            tail=_plate(side,dh,scale)
            region=_dismiss(tail,'shop-close')
            top=0 if selector else min(height-dh,79+slot*65)
            if selector:
                tail.text(10,8,'切换套路',12,ui.BRASS,True)
                for position,(j,route) in enumerate(selectable):
                    y=30+position*46
                    if j==index:
                        tail.rect((4,y,side-5,y+43),fill=(18,52,61),outline=ui.BRASS,radius=0)
                    left=51 if side>=190 else 7
                    span=side-left-7
                    _credit(tail,route,left+span/2,y+31,span)
                    tail.centered(left+span/2,y+6,fit_label(route['title'],span,lambda v:tail.text_width(v,13,True)),
                                  13,_GOLD if j==index else ui.IVORY,True)
                    if left==51:
                        _emblem(tail,route,9,y+4)
                    region['route-'+str(j)]=(4,y,side-5,y+43)
                tail.line(dh-30,6,side-6)
                tail.centered(side/2,dh-22,'恢复随发牌' if progress.policy!='auto' else '随发牌中',12,ui.CYAN,True)
                region['policy-auto']=(4,dh-29,side-5,dh-2)
            else:
                item=items[slot]
                state='背包未确认' if paid is None else '已购' if slot in paid else '未购'
                tail.text(11,9,state,12,ui.BRASS,True)
                tail.wrap(11,30,item['name'],14,ui.IVORY,width=side-22,lines=2,line_height=17,bold=True)
                if swap and SWAPS.keys() <= progress.held:
                    other=3018 if progress.branch==1134 else 1134
                    note='换为'+SWAPS[other][1]+'  ›'
                    region['swap']=(5,dh-28,side-5,dh-2)
                elif swap:
                    owned=next((rid for rid in SWAPS if rid in progress.held),None)
                    note={1134:'已拿亮出你的剑',3018:'已拿大腕'}.get(owned,'随亮剑或大腕替换')
                if swap:
                    tail.text(11,dh-21,note,11,ui.CYAN,max_width=side-22)
            elements.append((tail,dx,round(top*scale),region))
            width=dx+tail.image.width
    canvas_height=max(y+panel.image.height for panel,_,y,_ in elements)
    image,buttons=_assemble((width,canvas_height),elements,False)
    full_title=side>=_HOVER_MIN and _hover_size(current['title'],side,scale)
    buttons.title_rect=(0,0,card.image.width,card.s(75)) if full_title else (0,0,0,0)
    if tooltip:
        _yield_to_tooltip(image,buttons,tooltip)
    # Probe hover labels separately from the Win32 click regions. A narrow
    # gutter may hold a name, but cannot open a drawer or capture a click.
    buttons.shop_regions={f'gear-{j}':buttons[f'gear-{j}'] for j,item in enumerate(items)
                          if f'gear-{j}' in buttons and _hover_size(item['name'],side,scale)}
    if buttons.title_rect[2]:
        buttons.shop_regions['title']=buttons.title_rect
    if side<_DRAWER_MIN:
        buttons.clear()
    return image,buttons

