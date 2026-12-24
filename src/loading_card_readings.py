"""Historical hero readings on the dark space left of League's loading portraits."""
from PIL import Image, ImageDraw

from panel_design import number, percent
from panel_tactical import font
from player_overview import snapshot


# Both spell frames span 125 px, centered 157.5 px right of the portrait in 4K.
CENTERS = (730, 1322, 1915, 2505, 3097)
ROW_TOPS = (885, 1932)
READOUT_OFFSET = 158
READOUT_WIDTH = 125
READOUT_HEIGHT = 74
# Logical pixels on the 4K reference. Quarter-pixel ink keeps the rank heavier
# without filling its counters at 1080p or widening the spell-pair column.
RATE_SIZE, RANK_SIZE, ORDINAL_SIZE = 32, 36, 18
INK_SAMPLING = 4
# Native loading names are below the round portraits. League paints the local
# summoner name in saturated RGB (250,190,10) on either team.
NAME_TOP = 93
NAME_HEIGHT = 33
NAME_HALF_WIDTH = 155


def positions(width, height):
    scale = min(width / 3840, height / 2160)
    left, top = (width - 3840*scale)/2, (height - 2160*scale)/2
    return scale, [round(left+x*scale) for x in CENTERS], [round(top+y*scale) for y in ROW_TOPS]


def visible_cells(capture, rect, centers, tops, scale):
    """Vote across three heights without adding screen capture calls."""
    import numpy as np
    left, top, right, _ = rect
    visible = []
    radius = max(1, round(8 * scale))
    for y in tops:
        shot = capture.grab(dict(left=left, top=top+y+round(38*scale)-radius,
                                 width=right-left, height=2*radius+1))
        bgr = np.asarray(shot)[::radius, :, :3].astype(np.int16)
        difference = np.abs(bgr - np.array((19,16,13), dtype=np.int16)).max(axis=2)
        cells = []
        for x in centers:
            # Stay outside our lettering. A single particle, cursor edge or
            # dark stripe through an animated portrait cannot invalidate a row.
            dark = difference[:, x-round(246*scale):x-round(229*scale)]
            portrait = difference[:, x-round(35*scale):x+round(35*scale)]
            votes = ((dark < 12).mean(axis=1) >= .70) & ((portrait > 26).mean(axis=1) >= .18)
            cells.append(bool(votes.sum() > len(votes)//2))
        visible.append(tuple(cells) if sum(cells) >= 3 else (False,)*5)
    return tuple(visible)


def own_name_columns(capture, rect, centers, row_top, scale):
    """Find columns with the native local-player gold, away from our own ink."""
    import numpy as np

    left, top, right, _ = rect
    shot = capture.grab(dict(left=left, top=top+row_top+round(NAME_TOP*scale),
                             width=right-left, height=max(1,round(NAME_HEIGHT*scale))))
    pixels = np.asarray(shot)[:,:,:3].astype(np.int16)
    blue, green, red = pixels.transpose(2,0,1)
    gold = (red >= 218) & (green >= 154) & (green <= 202) & (blue <= 36)
    gold &= (red-green >= 39) & (red-green <= 83)
    half_width = round(NAME_HALF_WIDTH*scale)
    minimum = max(3,round(35*scale*scale))
    columns = []
    for index, center in enumerate(centers):
        glyphs = gold[:,center-half_width:center+half_width]
        if glyphs.sum() >= minimum and np.count_nonzero(glyphs.any(axis=1)) >= max(2,round(6*scale)):
            columns.append(index)
    return columns


def place_own_card(row, own, column):
    """The API preserves teammate order, but can move the local name's entry."""
    canonical = list(row)
    canonical.remove(own)
    canonical.insert(column,own)
    return canonical


def render_row(champions, visible, table, self_id, centers, y, scale):
    height = max(1, round(READOUT_HEIGHT*scale))
    strip_width = max(1, round(READOUT_WIDTH*scale))
    offset = round(READOUT_OFFSET*scale)
    left = centers[0] - offset - strip_width//2
    right = centers[-1] - offset - strip_width//2 + strip_width
    image = Image.new('RGBA', (right-left, height))
    unit = scale * INK_SAMPLING
    tile_size = (strip_width * INK_SAMPLING, height * INK_SAMPLING)
    rate_face = font(round(RATE_SIZE * unit), bold=True)
    rank_face = font(round(RANK_SIZE * unit), bold=True, numeric=True)
    # Hint this tiny, dense Chinese glyph on the final pixel grid.
    ordinal_face = font(max(10, round(ORDINAL_SIZE * scale)), bold=True, text='第')
    contrast_stroke = max(1, round(1.25 * unit))
    rate_weight = max(1, round(.375 * unit))
    rank_weight = max(1, round(.75 * unit))

    def ink(draw, x, cy, text, face, color, weight):
        a, b, c, d = face.getbbox(text)
        point = (round(x - (a + c) / 2), round(cy - (b + d) / 2))
        draw.text(point, text, font=face, fill=color, stroke_width=contrast_stroke + weight,
                  stroke_fill=(5, 10, 14, 225))
        draw.text(point, text, font=face, fill=color, stroke_width=weight, stroke_fill=color)
    for i, identifier in enumerate(champions):
        if not identifier or not visible[i]:
            continue
        row = table.get(str(identifier)) or {}
        wr, rank = row.get('wr'), row.get('rank')
        tile = Image.new('RGBA', tile_size)
        draw = ImageDraw.Draw(tile)
        x = tile.width / 2
        if number(wr) and 0 <= wr <= 1:
            rate = percent(wr)
            face = rate_face
            if face.getlength(rate) + 2 * (contrast_stroke + rate_weight) > tile.width:
                face = font(round(30 * unit), bold=True)
            ink(draw, x, 18 * unit, rate, face, '#ffdf9b' if identifier == self_id else '#fff3dc', rate_weight)
        has_rank = type(rank) is int and rank > 0
        if has_rank:
            digits = str(rank)
            gap = max(INK_SAMPLING, round(4 * unit))
            prefix = ordinal_face.getlength('第') * INK_SAMPLING
            ink(draw, x+(prefix+gap)/2, 54 * unit, digits, rank_face, '#f6d599', rank_weight)
        cell = tile.resize((strip_width, height), Image.Resampling.LANCZOS)
        if has_rank:
            prefix_x = (x - (rank_face.getlength(digits) + gap) / 2) / INK_SAMPLING
            ImageDraw.Draw(cell).text((round(prefix_x), round(56 * scale)), '第', font=ordinal_face,
                                      anchor='mm', fill='#e4c48d', stroke_width=max(1, round(scale)),
                                      stroke_fill=(5, 10, 14, 225))
        image.paste(cell, (centers[i] - offset - strip_width//2 - left, 0))
    return (image, (left,y)) if image.getbbox() else None


class LoadingReadings:
    def __init__(self, log=None):
        self.log = log
        self.last_seen = [None, None]
        self.windows = [None, None]
        self.keys = [None, None]
        self.next_check = 0.
        self.own_seat = None

    def hide(self):
        self.last_seen = [None, None]
        for window in self.windows:
            if window and window.desired:
                window.hide()
        self.keys = [None, None]
        self.next_check = 0.
        self.own_seat = None

    def close(self):
        self.hide()
        for window in self.windows:
            if window: window.close()
        self.windows = [None, None]
        self.own_seat = None

    def _confirm_kiwi_rows(self, capture, owner, own, own_line, teams, centers, tops, scale):
        own_rows = [index for index, row in enumerate(teams) if own and row.count(own) == 1]
        if own_line not in (0,1):
            own_line = own_rows[0] if len(own_rows) == 1 else None
        if own_line is None:
            self.own_seat = None
            # A partial non-canonical roster can still have the other team.
            return teams
        result = list(teams)
        if own_line not in own_rows:
            self.own_seat = None
            result[own_line] = [None]*5
            return result
        # Physical seats never change within this loading lineup. Once a
        # unique name has confirmed a seat, a title animation or cover must
        # not move four teammates or hide their numbers.
        key = (owner.target_hwnd, tuple(owner.target_rect), own, own_line,
               tuple(tuple(row) for row in teams))
        if self.own_seat is None or self.own_seat[0] != key:
            columns = own_name_columns(capture,owner.target_rect,centers,tops[own_line],scale)
            self.own_seat = (key, columns[0]) if len(columns) == 1 else None
            if self.log and self.own_seat:
                self.log(f'加载页确认本人位置：第{own_line+1}排第{columns[0]+1}格')
        result[own_line] = place_own_card(teams[own_line],own,self.own_seat[1]) if self.own_seat else [None]*5
        return result

    def refresh(self, owner, event, capture, make_window, now, *, force=False, table=None):
        if (not isinstance(event, dict)
                or event.get('queueId') in (420, 440)
                or event.get('gameMode') not in (None, '', 'KIWI')):
            self.hide()
            return
        if not force and now < self.next_check:
            return
        self.next_check = now + .5
        roster = event.get('loadingRoster') or {}
        teams = roster.get('cardRows') or ()
        # Side membership alone says nothing about the physical row or column.
        if len(teams) != 2 or any(len(team) != 5 for team in teams) or not any(any(teamside) for teamside in teams):
            self.hide()
            return
        l,t,r,b = owner.target_rect
        scale, centers, tops = positions(r-l,b-t)
        try:
            frames = capture()
            visible = visible_cells(frames, owner.target_rect, centers, tops, scale)
            own_line = roster.get('localCardRow')
            if own_line is not None or event.get('gameMode') == 'KIWI':
                teams = self._confirm_kiwi_rows(frames,owner,event.get('heroId'),own_line,teams,centers,tops,scale)
        except (OSError, RuntimeError, ValueError):
            self.hide()
            self.next_check = now + .5
            return
        if table is None:
            table = snapshot().get('rows') or {}
        own = event.get('heroId')
        context = (owner.target_hwnd, tuple(owner.target_rect), tuple(map(tuple, teams)), own, own_line)
        for side, team in enumerate(teams):
            cells = visible[side]
            last = self.last_seen[side]
            window = self.windows[side]
            # Bridge one isolated row miss only. Never bridge a scene change,
            # real card flip, changed roster, lost owner or both rows absent.
            if any(cells):
                self.last_seen[side] = (context, cells, now)
            elif (last and last[0] == context and any(visible[1-side]) and
                  window and window.desired and window.visible and 0 <= now-last[2] <= .8):
                cells = last[1]
            else:
                self.last_seen[side] = None
            key = (owner.target_hwnd, tuple(owner.target_rect), tuple(team), cells, own, id(table))
            if key == self.keys[side]:
                # A cached bitmap alone is not proof of a live display.
                # Focus-hidden windows are restored by Panel.tick, without
                # raising an overlay over a different foreground application.
                if not any(team) or not any(cells):
                    continue
                if window and window.desired and (window.visible or getattr(window,'hidden_by_focus',False)):
                    continue
                if self.log:
                    self.log(f'加载页第{side+1}排窗口失效，重新显示')
            self.keys[side] = key
            row = render_row(team, cells, table, own, centers, tops[side], scale) if any(team) and any(cells) else None
            if row is None:
                if self.log:
                    reason = '座位未确认' if not any(team) else '未检测到卡片' if not any(cells) else '缺少统计'
                    self.log(f'加载页第{side+1}排隐藏：{reason}')
                if window and window.desired: window.hide()
                continue
            if window is None:
                window = self.windows[side] = make_window(owner.mon, log_path=owner.log_path, decorative=True)
            image, window.inline_anchor = row
            window.mon, window.target_hwnd, window.target_rect = owner.mon, owner.target_hwnd, owner.target_rect
            window.target_kind = 'game'
            window.view_kind = 'loading-reading'
            if not window.show_image(image, persistent=True) or not window.visible:
                self.keys[side] = None
