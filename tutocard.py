"""The tutorial as a picture: the page $tuto sends.

Laid out like a game's tutorial archive rather than a wall of embed text: an
icon rail on the far left (main chapters, Pro tiers), the list of chapters
beside it with the one being read highlighted, and on the right a framed
panel holding every challenge of that chapter, with the chapter's title and
reward underneath. Buttons under the message page through it.

Wide, like boardcard.py, because Discord shrinks a picture to about 550 by
350 and a wide one keeps its text readable. Plain Pillow with the font
Pillow carries, so no font files ship with the bot. Everything is drawn
here - no artwork is borrowed from anywhere.
"""
import io
import math
import random

from PIL import Image, ImageDraw, ImageFilter

from rankcard import _font, drawable

WIDTH, HEIGHT = 1280, 800
LIST_X0, LIST_X1 = 118, 462
PANEL_X0, PANEL_X1 = 500, 1244
VISIBLE = 10                     # chapters shown in the list at once
ROW_H, ROW_GAP = 58, 8

CREAM = (236, 229, 216)
INK = (52, 58, 76)
SLATE = (50, 58, 80)
SLATE_EDGE = (78, 88, 116)
WHITE = (240, 244, 250)
DIM = (150, 160, 184)
FAINT = (98, 108, 134)
GOLD = (255, 204, 102)
CYAN = (120, 220, 255)
GREEN = (110, 214, 140)
RED = (226, 84, 84)


def _sky(seed: int) -> Image.Image:
    """A deep blue night with soft glows and scattered stars."""
    small = Image.new("RGB", (WIDTH // 4, HEIGHT // 4), (14, 18, 40))
    d = ImageDraw.Draw(small)
    d.ellipse((150, -60, 330, 90), fill=(44, 52, 110))
    d.ellipse((-40, 120, 120, 230), fill=(34, 40, 88))
    d.ellipse((230, 120, 360, 220), fill=(54, 40, 96))
    base = small.filter(ImageFilter.GaussianBlur(30)).resize((WIDTH, HEIGHT), Image.BICUBIC)
    d = ImageDraw.Draw(base)
    rng = random.Random(seed)
    for _ in range(260):
        x, y = rng.randrange(WIDTH), rng.randrange(HEIGHT)
        shade = rng.randint(90, 230)
        r = rng.choice((0, 0, 0, 1))
        d.ellipse((x - r, y - r, x + r, y + r), fill=(shade, shade, min(255, shade + 20)))
    return base


def _text(d, xy, text, size, fill, anchor="la", bold=False):
    d.text(xy, drawable(text), font=_font(size), fill=fill, anchor=anchor,
           stroke_width=1 if bold else 0, stroke_fill=fill)


def _fit(text: str, size: int, width: int) -> str:
    """Cut text to fit `width` pixels, with an ellipsis if it was cut."""
    text = drawable(text)
    font = _font(size)
    if font.getlength(text) <= width:
        return text
    while text and font.getlength(text + "...") > width:
        text = text[:-1]
    return text.rstrip() + "..."


def _wrap(text: str, size: int, width: int, lines: int) -> list:
    font = _font(size)
    out, line = [], ""
    for word in drawable(text).split():
        trial = f"{line} {word}".strip()
        if font.getlength(trial) <= width:
            line = trial
            continue
        out.append(line)
        line = word
        if len(out) == lines:
            break
    if len(out) < lines and line:
        out.append(line)
    return out[:lines]


def _star(d, cx, cy, r, fill):
    """A four-pointed sparkle."""
    pts = []
    for i in range(8):
        a = math.pi / 4 * i - math.pi / 2
        rr = r if i % 2 == 0 else r * 0.32
        pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
    d.polygon(pts, fill=fill)


def _book(d, cx, cy, fill):
    d.rounded_rectangle((cx - 18, cy - 14, cx - 2, cy + 14), 3, fill=fill)
    d.rounded_rectangle((cx + 2, cy - 14, cx + 18, cy + 14), 3, fill=fill)


def _lock(d, cx, cy, fill):
    d.arc((cx - 7, cy - 14, cx + 7, cy), 180, 360, fill=fill, width=3)
    d.rounded_rectangle((cx - 10, cy - 6, cx + 10, cy + 10), 3, fill=fill)


def _tick(d, cx, cy, r, fill, mark=(20, 26, 44)):
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=fill)
    d.line((cx - r * 0.45, cy, cx - r * 0.1, cy + r * 0.4, cx + r * 0.5, cy - r * 0.4),
           fill=mark, width=max(2, r // 4), joint="curve")


def _rail(d, section: str):
    """The icon strip down the left: main chapters, then Pro tiers."""
    d.rounded_rectangle((18, 18, 92, HEIGHT - 18), 14, fill=(30, 36, 58),
                        outline=SLATE_EDGE, width=2)
    # A small emblem at the top, like an archive's crest.
    d.regular_polygon((55, 62, 20), 4, rotation=45, fill=(60, 70, 104), outline=GOLD)
    _star(d, 55, 62, 10, GOLD)
    for y, key in ((170, "main"), (250, "pro")):
        active = key == section
        if active:
            # The selected tab sticks out past the rail, in cream.
            d.rounded_rectangle((8, y - 32, 112, y + 32), 18, fill=CREAM)
        colour = INK if active else DIM
        if key == "main":
            _book(d, 55, y, colour)
        else:
            _star(d, 55, y, 22, colour)


def _list(d, chapters: list, selected: int):
    """The chapter list, scrolled so the selected one is in view."""
    count = len(chapters)
    start = max(0, min(selected - 1 - VISIBLE // 2, count - VISIBLE))
    shown = chapters[start:start + VISIBLE]
    y = 110
    for chapter in shown:
        number, title, state = chapter["number"], chapter["title"], chapter["state"]
        box = (LIST_X0, y, LIST_X1 - 22, y + ROW_H)
        if number == selected:
            d.rounded_rectangle(box, 6, fill=CREAM)
            d.polygon([(LIST_X0 - 16, y + ROW_H / 2 - 8), (LIST_X0 - 6, y + ROW_H / 2),
                       (LIST_X0 - 16, y + ROW_H / 2 + 8)], fill=WHITE)
            colour = INK
        else:
            d.rounded_rectangle(box, 6, fill=SLATE, outline=SLATE_EDGE, width=1)
            colour = FAINT if state == "locked" else WHITE
        label = _fit(f"{number}. {title}", 22, LIST_X1 - LIST_X0 - 80)
        _text(d, (LIST_X0 + 16, y + ROW_H / 2), label, 22, colour, "lm", bold=True)
        mx = LIST_X1 - 46
        if state == "done":
            _tick(d, mx, y + ROW_H / 2, 10, GREEN)
        elif state == "current":
            d.ellipse((LIST_X1 - 36, y - 5, LIST_X1 - 22, y + 9), fill=RED)
        elif state == "locked":
            _lock(d, mx, y + ROW_H / 2 + 2, FAINT if number != selected else INK)
        y += ROW_H + ROW_GAP
    # The scrollbar: where this window sits in the whole list.
    track = (LIST_X1 - 8, 110, LIST_X1 - 4, 110 + VISIBLE * (ROW_H + ROW_GAP) - ROW_GAP)
    d.rounded_rectangle(track, 2, fill=(40, 48, 72))
    span = track[3] - track[1]
    top = track[1] + span * start / count
    bottom = track[1] + span * min(count, start + VISIBLE) / count
    d.rounded_rectangle((track[0] - 1, top, track[2] + 1, bottom), 3, fill=DIM)


def _corners(d, box, colour, size=18, width=4):
    """Bright corner brackets around the selected panel."""
    x0, y0, x1, y1 = box
    for cx, cy, sx, sy in ((x0, y0, 1, 1), (x1, y0, -1, 1), (x0, y1, 1, -1), (x1, y1, -1, -1)):
        d.line((cx, cy + sy * size, cx, cy, cx + sx * size, cy), fill=colour, width=width)


def _panel(d, page: dict):
    """The framed list of challenges for the chapter being read: one column
    for a short chapter, two side by side for a long one."""
    box = (PANEL_X0, 96, PANEL_X1, 556)
    d.rectangle(box, fill=(22, 28, 50), outline=(70, 96, 140), width=2)
    _corners(d, box, CYAN)
    subs = page["substeps"]
    columns = 2 if len(subs) > 6 else 1
    per_column = max(1, math.ceil(len(subs) / columns))
    row_h = min(80, (box[3] - box[1] - 40) // per_column)
    col_w = (box[2] - box[0] - 30) // columns
    top = box[1] + (box[3] - box[1] - per_column * row_h) // 2
    hint_size = 18 if columns == 1 else 16
    for index, sub in enumerate(subs):
        x = box[0] + 10 + (index // per_column) * col_w
        cy = top + (index % per_column) * row_h + row_h / 2
        if sub["done"]:
            _tick(d, x + 28, cy - 8, 13, GREEN)
            title_colour, hint_colour = DIM, FAINT
        else:
            d.ellipse((x + 15, cy - 21, x + 41, cy + 5),
                      outline=CYAN if not page["locked"] else FAINT, width=3)
            title_colour, hint_colour = WHITE, DIM
        width = col_w - 70
        title = _fit(sub["title"], 22, width)
        _text(d, (x + 56, cy - 12), title, 22, title_colour, "lm", bold=not sub["done"])
        if sub["done"]:
            d.line((x + 56, cy - 12, x + 56 + _font(22).getlength(title), cy - 12),
                   fill=DIM, width=2)
        # Two short lines of hint in a two-column panel, one long one alone.
        lines = (_wrap(sub["hint"], hint_size, width, 2) if columns == 2
                 else [_fit(sub["hint"], hint_size, width)])
        for n, line in enumerate(lines):
            if n == len(lines) - 1 and len(lines) == 2 and                     " ".join(lines) != drawable(sub["hint"]):
                line = _fit(line + " ...", hint_size, width)
            _text(d, (x + 56, cy + 12 + n * (hint_size + 2)), line, hint_size,
                  hint_colour, "lm")
    if page["locked"]:
        _lock(d, PANEL_X1 - 40, box[1] + 34, GOLD)


def _footer(d, page: dict):
    """Title, progress and reward under the panel."""
    mid = (PANEL_X0 + PANEL_X1) / 2
    _text(d, (mid, 596), page["title"], 38, WHITE, "mm", bold=True)
    ticked, total = page["ticked"], page["total"]
    bar = (PANEL_X0 + 120, 640, PANEL_X1 - 120, 654)
    d.rounded_rectangle(bar, 7, fill=(40, 48, 72))
    if ticked:
        d.rounded_rectangle((bar[0], bar[1], bar[0] + (bar[2] - bar[0]) * ticked / total, bar[3]),
                            7, fill=GREEN if ticked == total else CYAN)
    _text(d, (mid, 676), f"{ticked} of {total} challenges done", 20, DIM, "mm")
    reward = "Reward: "
    font = _font(24)
    lines = _wrap(page["reward"], 24, PANEL_X1 - PANEL_X0 - 200, 2)
    first = lines[0] if lines else ""
    width = font.getlength(reward) + font.getlength(first)
    x = mid - width / 2
    _text(d, (x, 716), reward, 24, WHITE, "lm")
    _text(d, (x + font.getlength(reward), 716), first, 24, GOLD, "lm", bold=True)
    if len(lines) > 1:
        _text(d, (mid, 746), lines[1], 24, GOLD, "mm", bold=True)
    if page["status"]:
        _text(d, (PANEL_X1, 770), page["status"], 18, FAINT, "rm")


def render(page: dict) -> bytes:
    """PNG bytes for one tutorial page.

    page: section ("main"/"pro"), heading, finished, total_chapters,
    chapters [{number, title, state: done|current|locked}], selected,
    title, substeps [{title, hint, done}], ticked, total, reward, locked,
    status.
    """
    image = _sky(7)
    d = ImageDraw.Draw(image)
    _rail(d, page["section"])
    _text(d, (LIST_X0, 56), page["heading"], 26, CREAM, "lm", bold=True)
    label = "Chapters finished: "
    count = f"{page['finished']} / {page['total_chapters']}"
    font = _font(22)
    right = PANEL_X1
    _text(d, (right, 56), count, 22, WHITE, "rm", bold=True)
    _text(d, (right - font.getlength(count) - 4, 56), label, 22, GOLD, "rm")
    _list(d, page["chapters"], page["selected"])
    _panel(d, page)
    _footer(d, page)
    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    return out.getvalue()
