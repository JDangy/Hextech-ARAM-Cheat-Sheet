"""One-shot convergence around the newly leading draft bench portrait."""
from math import cos, exp, pi, sin

from PIL import Image, ImageDraw

from choice_glow_hud import animations_enabled

DURATION = .84


class DraftBenchFlash:
    def __init__(self):
        self.leader = None
        self.started = float('-inf')

    def show(self, key, now):
        if key != self.leader:
            self.leader = key
            self.started = now if key and animations_enabled() else float('-inf')
        return min(21, int(max(0., now-self.started)*25)) if now-self.started < DURATION else None


def draw_flash(image, anchor, portrait, phase, client_width):
    """Clip to the bench strip, above the client's countdown."""
    origin_x, origin_y = anchor
    x,y,w,h = portrait
    unit = w/60
    left = max(0, min(origin_x, round(x-117*unit)))
    right = min(client_width, max(origin_x+image.width, round(x+w+117*unit)))
    bottom = origin_y+image.height
    frame = Image.new('RGBA', (right-left, bottom))
    frame.alpha_composite(image, (origin_x-left, origin_y))
    light = Image.new('RGBA', frame.size)
    draw = ImageDraw.Draw(light)
    elapsed = phase/25
    progress = min(1, elapsed/.33)
    energy = sin(pi*progress)
    if 0 < progress < 1:
        for i in range(22):
            angle = i*pi/11
            dx,dy = cos(angle),sin(angle)
            tip_x = x-left + w/2 + dx*(w/2+2*unit)
            tip_y = y+h/2 + dy*(h/2+3*unit)
            distance = (1-progress)*(64+i%6*7)*unit
            length = (14+i%4*4)*unit
            tail = (tip_x+dx*(distance+length),tip_y+dy*(distance+length))
            head = (tip_x+dx*distance,tip_y+dy*distance)
            alpha = round(205*energy*(.65+i%4*.1))
            ink = (255,230,152) if i%5 else (255,249,218)
            draw.line((tail,head), fill=(*ink,alpha), width=max(1,round((1.3+i%3*.5)*unit)))
    if elapsed >= .25:
        strength = exp(-(elapsed-.25)*8.8)
        for px,py in ((x-left,y),(x+w-left,y),(x-left,y+h),(x+w-left,y+h)):
            radius = (7+22*strength)*unit
            power = round(242*strength)
            draw.polygon(((px-radius,py),(px-2*unit,py-unit),(px,py-radius*.78),
                          (px+2*unit,py-unit),(px+radius,py),(px+2*unit,py+unit),
                          (px,py+radius*.78),(px-2*unit,py+unit)),fill=(255,235,169,power))
    frame.alpha_composite(light)
    return frame, (left,0)
