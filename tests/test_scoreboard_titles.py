"""Exercise the real watcher decisions without loading its Win32 entry point."""
import ast
from contextlib import nullcontext
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from PIL import Image, ImageDraw

if not any(Path(p).name == 'vision' for p in sys.path if p):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import scan_flow
SRC = Path(scan_flow.__file__).resolve().parent
from choice_layout import viewport_frames
from scan_flow import ChoiceObservation, NameSchedule
from scan_gate import ScanGate


def probe_code(after_ocr):
    path = SRC / 'watch_slots.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    funcs = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
             and n.name in {'title_band', 'scoreboard_divider', 'publish_unreadable'}]
    scan = next(n for n in ast.walk(tree) if isinstance(n, ast.If)
                and ast.unparse(n.test) == 'now >= next_capture')
    result = 'current_band' if after_ocr else 'band'
    start = next(i for i, n in enumerate(scan.body) if ast.unparse(n) == result + ' = title_band()')
    loop = ast.parse('for _ in range(1): reached = True').body[0]
    loop.body[:0] = scan.body[start:start+2]
    return compile(ast.Module(body=funcs+[loop], type_ignores=[]), str(path), 'exec')


READ, RECHECK = probe_code(False), probe_code(True)


def title_fixture(count, *, board=False, reverse=False):
    frames = viewport_frames(3840, 2160, count)
    offset = frames[0][0]
    width = 3840-2*offset
    strip = Image.new('RGB', (width, 97), '#03131a')
    draw = ImageDraw.Draw(strip)
    if board:
        center = width // 2
        blue, dark = (8, 22, 32), (22, 14, 18)
        if reverse:
            blue, dark = dark, blue
        draw.rectangle((0, 0, center, 96), fill=blue)
        draw.rectangle((center, 0, width-1, 96), fill=dark)
        draw.rectangle((center-3, 0, center+1, 96), fill=(52, 46, 28))
    else:
        for left, _, w, _ in frames:
            x = left - offset + w // 2
            for dx in range(-64, 65, 16):
                draw.rectangle((x+dx, 33, x+dx+6, 73), fill='#ebdfc3')
    return strip, frames, offset


def run_probe(strip, *, down=0, focused=True, after_ocr=False, count=3):
    normal, frames, offset = title_fixture(count)
    schedule, obs, gate = NameSchedule(), ChoiceObservation(), ScanGate()
    names = list('ABCD'[:count])
    obs.emit(35.584, names)
    schedule.observe_titles(normal, frames, offset)
    schedule.recognized(35.584, True, .004, tuple((n,) for n in names), exact=True)
    gate.observe(35.584, 3)
    gate.page(35.584, True, button=True)
    reader, grab, get_key = Mock(), Mock(), Mock(return_value=down)
    grab.return_value = SimpleNamespace(size=strip.size, raw=strip.tobytes('raw', 'BGRX'))
    events = []
    env = dict(Image=Image, W=3840, nbox={'left': offset-500}, view_left=-500,
               front=int(focused), target=1, METRICS=Mock(span=lambda _: nullcontext()),
               st={}, choice_reason=None, time=SimpleNamespace(time=lambda: 35.993, sleep=Mock()),
               sct=SimpleNamespace(grab=grab), gate=gate, observation=obs, log=events.append,
               ctypes=SimpleNamespace(windll=SimpleNamespace(user32=SimpleNamespace(GetAsyncKeyState=get_key))),
               reader=reader, reached=False)
    exec(RECHECK if after_ocr else READ, env)
    return SimpleNamespace(**env, events=events, schedule=schedule, key=get_key, normal=normal,
                           frames=frames, offset=offset, names=names, captures=grab.call_count)


class ScoreboardTitleTest(unittest.TestCase):
    def test_held_tab_blocks_before_capture_only_in_foreground(self):
        strip, _, _ = title_fixture(3)
        p = run_probe(strip, down=0x8000)
        self.assertFalse(p.reached)
        self.assertEqual(p.captures, 0)
        p.key.assert_called_once_with(9)
        self.assertTrue(run_probe(strip, down=1).reached)
        passive = run_probe(strip, down=0x8000, focused=False)
        passive.key.assert_not_called()
        self.assertTrue(passive.reached)

    def test_visible_rails_with_scoreboard_do_not_replace_any_identity(self):
        for count in (3, 4):
            for reverse in (False, True):
                with self.subTest(count=count, reverse=reverse):
                    p = run_probe(title_fixture(count, board=True, reverse=reverse)[0], count=count)
                    self.assertFalse(p.reached)
                    self.assertEqual(p.captures, 1)
                    self.assertTrue(p.gate.open and p.gate.hidden)
                    self.assertEqual(p.events[0]['sourceUnavailableReason'], 'scoreboard')
                    self.assertEqual(p.events[0]['visible_slots'], [[]]*count)
                    p.schedule.observe_titles(p.normal, p.frames, p.offset)
                    self.assertEqual(p.schedule.visible_names, p.names)
                    # The first actual reroll after release must still invalidate immediately.
                    changed = p.normal.copy()
                    changed.paste((3, 19, 26), (0, 0, 644, 97))
                    for dx in range(130, 231, 16):
                        ImageDraw.Draw(changed).rectangle((dx, 33, dx+6, 73), fill='white')
                    self.assertEqual(p.schedule.observe_titles(changed, p.frames, p.offset), [0])
                    self.assertEqual(p.schedule.visible_names[1:], p.names[1:])
                    self.assertEqual(p.schedule.next, 0.)

    def test_overlay_appearing_during_ocr_discards_unconfirmed_result(self):
        for down in (0, 0x8000):
            p = run_probe(title_fixture(3, board=True)[0], down=down, after_ocr=True)
            self.assertFalse(p.reached)
            p.reader.clear.assert_called_once()
            self.assertEqual(p.events[0]['sourceUnavailableReason'], 'scoreboard')

    def test_plain_gold_or_dark_card_is_not_a_scoreboard(self):
        for count in (3, 4):
            strip, _, _ = title_fixture(count)
            for after_ocr in (False, True):
                p = run_probe(strip, count=count, after_ocr=after_ocr)
                self.assertTrue(p.reached)
                self.assertEqual(p.captures, 1)
                self.assertFalse(p.events)
            x = strip.width // 2
            ImageDraw.Draw(strip).rectangle((x-3, 0, x+1, 96), fill=(52, 46, 28))
            self.assertTrue(run_probe(strip, count=count).reached)
            dark = Image.new('RGB', strip.size, '#111111')
            self.assertTrue(run_probe(dark, count=count).reached)


if __name__ == '__main__':
    unittest.main()
