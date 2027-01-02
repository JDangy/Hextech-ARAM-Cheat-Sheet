"""Find the native shop's gold lintel and close mark in client coordinates.

Read two narrow strips for the shop, then its right seam only while open.
The purchase list sits outside the shop, so no equipment-slot geometry is
inferred from a prior screenshot or a key press.
"""
import cv2
import numpy as np


def _gold(image):
    return cv2.inRange(image, (24, 64, 82), (110, 151, 171)) & (
        (image[..., 2].astype('int16') - image[..., 0]) > 25).astype('uint8')


def shop_lane_box(rect):
    left, top, right, bottom = rect
    zoom = min((bottom-top)/1080, (right-left)/1300)
    return dict(left=left+(right-left)//2-round(30*zoom), top=top,
                width=round(56*zoom), height=round((bottom-top)*.44))


def locate_shop(capture, rect):
    """Return (right edge, top, icon scale) only on an unambiguous open frame."""
    left, top, right, bottom = rect
    w, h = right-left, bottom-top
    if w < 800 or h < 510:
        return None
    zoom = min(h/1080, w/1300)

    def patch(x, y, width, height):
        m = dict(left=left+x, top=top+y, width=width, height=height)
        frame = np.asarray(capture.grab(m))
        return np.ascontiguousarray(frame[:, :, :3])

    # Cheap rejection first, even in 4K. The trim is uninterrupted across
    # the middle of the screen and sits immediately over a deep blue band.
    box = shop_lane_box(rect)
    x = box['left']-left
    lane = patch(x, 0, box['width'], box['height'])
    rows = np.flatnonzero(_gold(lane).mean(axis=1)>.87)
    if not len(rows):
        return None
    for y in rows[np.r_[True, np.diff(rows)>1]][:6]:
        y = int(y)
        below = lane[y+round(5*zoom):y+round(11*zoom)]
        if not below.size or below[...,2].mean()>43 or below[...,0].mean()<below[...,2].mean()+6:
            continue
        # Inspect a horizontal strip only after finding the trim. Its end
        # and the ivory X constrain both attachment point and native UI scale.
        band = patch(x, y, min(w-x, round(820*zoom)), round(64*zoom))
        line = _gold(band[:max(2,round(3*zoom))]).max(axis=0)
        line = cv2.morphologyEx(line[None,:], cv2.MORPH_CLOSE, np.ones((1,3),'uint8'))[0]
        spans = np.flatnonzero(np.diff(np.r_[False,line>0,False]))
        for a,b in spans.reshape(-1,2):
            if a>4*zoom or b<205*zoom or b>=band.shape[1]-2:
                continue
            b = int(b)
            for s in (1, .86, 1.14, .72, 1.28, .60, 1.44):
                z = zoom*s
                # Exact geometry and contrast of both diagonals relative to
                # the frame. A generic gold line or scoreboard cannot trigger it.
                cx,cy = round(b-20*z), round(19*z)
                px = max(3,round(7*z))
                marker = band[cy-px:cy+px+1,cx-px:cx+px+1,1]
                if marker.shape != (2*px+1,2*px+1):
                    continue
                profile = cv2.resize(marker,(13,13),interpolation=cv2.INTER_LINEAR)
                diag = np.minimum(np.diag(profile),np.diag(profile[:,::-1]))
                spaces = profile[[1,6,6,11],[6,1,11,6]]
                if diag[1:-1].mean()<56 or spaces.mean()>66 or marker.max()<105:
                    continue
                if not 0 < x+b < w-round(76*z) or y+round(524*z)>h:
                    continue
                return x+b, y, round(z,4)
    return None


def shop_tooltip(capture, rect, anchor):
    """Client Y interval where a native item tooltip crosses the dock seam.

    Read just inside the game shop, never the dock. This signal stays the
    same when the overlay becomes transparent, even on composited captures.
    """
    left, top, _, bottom = rect
    edge, y, z = anchor
    width = round(23*z)
    start = y + round(18*z)
    end = min(bottom-top, y+round(600*z))
    frame = np.asarray(capture.grab(dict(left=left+edge-width, top=top+start,
                                        width=width, height=end-start)))
    lane = np.ascontiguousarray(frame[:, :, :3])
    gold = _gold(lane)
    # Native tooltip covers the shop's continuous vertical gold border.
    # Bridge brief strokes inside this gap (text, price, horizontal rule).
    seam = gold[:, -round(3*z)-2:].max(axis=1)
    kernel = np.ones((2*round(7*z)+1, 1), 'uint8')
    gap = cv2.morphologyEx(seam[:, None], cv2.MORPH_OPEN, kernel)[:, 0] == 0
    bounds = np.flatnonzero(np.diff(np.r_[False, gap, False]))
    for a, b in bounds.reshape(-1, 2):
        if b-a < 36*z:
            continue
        # Require both a horizontal gold lip and the characteristic near-black
        # tooltip fill. Missing trim alone could be a different HUD scale.
        rim = gold[max(0, a-round(5*z)):a+1].mean(axis=1)
        if rim.max() < .55:
            continue
        fill = cv2.inRange(lane[a:b], (9, 5, 1), (23, 19, 15))
        if cv2.countNonZero(fill) > fill.size*.33:
            return start+int(a)-round(4*z), start+int(b)+round(3*z)
    return None


