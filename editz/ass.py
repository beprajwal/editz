"""ASS (Advanced SubStation Alpha) text for libass: styles, layout, events.

Shared by `editz text-preview` (Plan 2c) and `editz compose` (Plan 2d), so a preview is rendered by exactly the
same ASS + libass path as the final video.

Sizes are in pixels of the output frame (PlayResX/Y = frame size). The spec's minimums (hook >= 72 px, captions
and CTA >= 48 at 1080x1920; defaults 176 / 104 / 116 since issue #55) are ASS font sizes, scaled with the frame height.
Other output formats (Plan 5) scale with their SHORT side instead, through reference_height(): text is as large
as in the 9:16 frame with the same short side, so a caption wraps the same in 9:16, 4:5 and 1:1; a landscape
frame takes LANDSCAPE_SCALE of that (a 1080p 16:9 caption is 62 px, 5.8% of its height). libass sizes fonts the way
VSFilter does: a font size of S makes the font's Windows ascent + descent (OS/2 usWinAscent + usWinDescent)
S pixels tall, so one em is S * unitsPerEm / (winAscent + winDescent) pixels and a line is about S tall.
Text width is measured from the font's advance widths (no kerning: slightly wide, which is the safe side).
editz breaks lines itself (WrapStyle 2 = no libass wrapping) so the layout here is the layout rendered.
"""
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from fontTools.ttLib import TTFont

from editz.platforms import SafeRect

Role = Literal["hook", "caption", "cta"]
Preset = Literal["outline", "shadow", "box"]
Align = Literal["left", "center", "right"]
Animation = Literal["none", "pop", "slide", "fade", "typewriter", "words", "bounce", "mask"]
Position = Literal["top", "middle", "bottom"] | tuple[float, float]

REFERENCE_HEIGHT = 1920
# Issue #55 (first real reel: the hook was a third of the width, captions tiny on a phone): defaults as a share of
# the 9:16 frame height: hook ~9%, captions ~5.5%, CTA 6%. Shrink-to-fit still goes down to the spec's minimums.
MIN_SIZE: dict[str, int] = {"hook": 72, "caption": 48, "cta": 48}
DEFAULT_SIZE: dict[str, int] = {"hook": 176, "caption": 104, "cta": 116}
LANDSCAPE_SCALE = 0.6  # a landscape frame's text: the same share of ITS height as in 9:16 (1080p 16:9 caption 62 px)
BOX_ALPHA = 0x40  # ASS alpha: 0x00 opaque .. 0xFF invisible; 0x40 = 75% opaque (contrast.BOX_OPACITY)
ANIMATION_MS = 240
WORD_STEP_MS = 250  # `words` without a beat grid: one word every quarter second
WORD_FADE_MS = 90
WORD_JOINER = "\u2060"  # zero width: keeps a literal backslash from starting an ASS tag


def reference_height(frame: tuple[int, int]) -> float:
    """What min_size/default_size scale with: the height of the 9:16 frame with this frame's short side (portrait
    and square frames: 4:5 and 1:1 wrap like 9:16), times LANDSCAPE_SCALE for a landscape frame, whose text would
    otherwise be ~10% of its height for a caption."""
    ref = min(frame) * REFERENCE_HEIGHT / 1080
    return ref * LANDSCAPE_SCALE if frame[0] > frame[1] else ref


def min_size(role: str, frame_height: float) -> int:
    return round(MIN_SIZE[role] * frame_height / REFERENCE_HEIGHT)


def default_size(role: str, frame_height: float) -> int:
    return round(DEFAULT_SIZE[role] * frame_height / REFERENCE_HEIGHT)


@dataclass(frozen=True)
class Metrics:
    upem: int
    win_height: int  # usWinAscent + usWinDescent
    advances: dict[int, int]  # codepoint -> advance width (font units)
    fallback: int  # advance used for characters the font lacks

    def em_px(self, size: float) -> float:
        return size * self.upem / self.win_height

    def width(self, text: str, size: float) -> float:
        total = sum(0 if c == WORD_JOINER else self.advances.get(ord(c), self._missing_advance(c)) for c in text)
        return total * self.em_px(size) / self.upem

    def _missing_advance(self, c: str) -> int:
        """Advance (font units) for a character the font lacks: a fallback font will draw it, so be generous:
        wide East-Asian characters take a full em, others at least 0.6 em."""
        if unicodedata.east_asian_width(c) in ("W", "F"):
            return self.upem
        return max(self.fallback, round(0.6 * self.upem))

    def missing(self, text: str) -> list[str]:
        return sorted({c for c in text if ord(c) not in self.advances and not c.isspace() and c != WORD_JOINER})


@lru_cache(maxsize=64)
def load_metrics(path: Path) -> Metrics:
    font = TTFont(str(path), lazy=True)
    upem = font["head"].unitsPerEm
    os2 = font["OS/2"]
    win = os2.usWinAscent + os2.usWinDescent
    if win <= 0:
        win = font["hhea"].ascent - font["hhea"].descent
    hmtx = font["hmtx"]
    advances = {cp: hmtx[name][0] for cp, name in font.getBestCmap().items()}
    fallback = hmtx[".notdef"][0] if ".notdef" in hmtx.metrics else upem // 2
    return Metrics(upem, win, advances, fallback)


_UNIT = re.compile(r"\\\u2060|.", re.S)


def units(text: str) -> list[str]:
    """Characters, except that an escaped backslash (backslash + word joiner) is one indivisible unit."""
    return _UNIT.findall(text)


def _break_word(metrics: Metrics, word: str, size: float, max_width: float) -> list[str]:
    """Split a token wider than max_width by character (also what CJK text without spaces needs)."""
    parts: list[str] = []
    cur = ""
    for ch in units(word):
        if cur and metrics.width(cur + ch, size) > max_width:
            parts.append(cur)
            cur = ch
        else:
            cur += ch
    return parts + [cur]


def wrap(metrics: Metrics, text: str, size: float, max_width: float) -> list[str]:
    """Greedy word wrap; explicit newlines are kept. A token still wider than max_width is broken by character."""
    lines: list[str] = []
    for para in text.splitlines() or [""]:
        line = ""
        for word in para.split():
            pieces = _break_word(metrics, word, size, max_width) if metrics.width(word, size) > max_width else [word]
            for j, piece in enumerate(pieces):
                if j > 0:  # continuation of a broken word: the previous piece is a full line
                    lines.append(line)
                    line = piece
                elif line and metrics.width(f"{line} {piece}", size) <= max_width:
                    line = f"{line} {piece}"
                else:
                    if line:
                        lines.append(line)
                    line = piece
        lines.append(line)
    return lines


@dataclass(frozen=True)
class TextStyle:
    """How a text item is drawn (colours are '#RRGGBB')."""

    preset: Preset
    text_colour: str
    outline_colour: str
    outline: float  # px: outline thickness, or the box padding for the box preset
    shadow: float  # px


def style_for(preset: Preset, size: float, text_colour: str, outline_colour: str, heavy: bool = False) -> TextStyle:
    """heavy (the hook's default, #55): a thicker outline plus a drop shadow, so it reads over any frame."""
    if preset == "outline":
        if heavy:
            return TextStyle(preset, text_colour, outline_colour, max(3.0, round(size * 0.09, 1)),
                             max(2.0, round(size * 0.05, 1)))
        return TextStyle(preset, text_colour, outline_colour, max(2.0, round(size * 0.07, 1)), 0.0)
    if preset == "shadow":
        return TextStyle(preset, text_colour, outline_colour, max(1.0, round(size * 0.025, 1)),
                    max(2.0, round(size * 0.06, 1)))
    return TextStyle(preset, text_colour, outline_colour, max(8.0, round(size * 0.22, 1)), 0.0)


@dataclass(frozen=True)
class Laid:
    lines: list[str]
    an: int  # ASS \an alignment (numpad layout)
    x: float
    y: float
    box: tuple[float, float, float, float]  # visible extent incl. outline/box/shadow: x0, y0, x1, y1
    inside: bool  # whether the box fits inside the safe rect
    overflow: bool  # a line is wider than the allowed width
    size: float | None = None  # font size used (after shrink-to-fit)


def layout(metrics: Metrics, text: str, size: float, style: TextStyle, rect: SafeRect, frame: tuple[int, int],
           position: Position = "middle", align: Align = "center", max_width: float = 1.0) -> Laid:
    """Wrap and place a text block inside the safe rect (see the module docstring for the size model)."""
    width, height = frame
    pad = style.outline + style.shadow
    allowed = (rect.width - 2 * pad) * max_width
    lines = wrap(metrics, escape(text), size, allowed)  # measure what is actually drawn
    block_w = max((metrics.width(line, size) for line in lines), default=0.0)
    block_h = size * len(lines)
    half_w, half_h = block_w / 2 + pad, block_h / 2 + pad
    if isinstance(position, tuple):
        cx = min(max(position[0] * width, rect.x0 + half_w), rect.x1 - half_w)
        cy = min(max(position[1] * height, rect.y0 + half_h), rect.y1 - half_h)
    else:
        cy = {"top": rect.y0 + half_h, "middle": (rect.y0 + rect.y1) / 2, "bottom": rect.y1 - half_h}[position]
        cx = (rect.x0 + rect.x1) / 2
    if align == "left":
        cx = rect.x0 + half_w if not isinstance(position, tuple) else cx
    elif align == "right":
        cx = rect.x1 - half_w if not isinstance(position, tuple) else cx
    box = (cx - half_w, cy - half_h, cx + half_w, cy + half_h)
    col = {"left": 0, "center": 1, "right": 2}[align]
    an = 4 + col  # middle row: \an4/5/6, anchored at the block's vertical centre
    x = {"left": box[0] + pad, "center": cx, "right": box[2] - pad}[align]
    return Laid(lines, an, round(x, 1), round(cy, 1), tuple(round(v, 1) for v in box),
                rect.contains(*box), any(metrics.width(line, size) > allowed + 0.5 for line in lines), size)


def fit(metrics: Metrics, text: str, size: float, floor: float, make_style: Callable[[float], TextStyle],
        rect: SafeRect, frame: tuple[int, int], position: Position = "middle", align: Align = "center"
        ) -> tuple[float, TextStyle, Laid]:
    """Layout at `size`; while the text overflows or leaves the safe rect, shrink it by ~6% steps down to `floor`
    (the role's minimum). Returns (size, style, laid); `laid.inside`/`overflow` tell whether it finally fits."""
    while True:
        style = make_style(size)
        laid = layout(metrics, text, size, style, rect, frame, position, align)
        if (laid.inside and not laid.overflow) or size <= floor:
            return size, style, laid
        size = max(floor, size - max(1, round(size * 0.06)))


def ass_colour(hex_rgb: str, alpha: int = 0) -> str:
    """'#RRGGBB' -> '&HAABBGGRR' (ASS stores blue first; alpha 0 = opaque)."""
    h = hex_rgb.lstrip("#")
    if len(h) != 6:
        raise ValueError(f"colour must be #RRGGBB, got {hex_rgb!r}")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def escape(text: str) -> str:
    """Make user text literal for ASS. Braces would start override blocks, so they are drawn as parentheses; a
    backslash stays a backslash but is followed by a zero-width word joiner so it can't start a tag."""
    return text.replace("\\", "\\" + WORD_JOINER).replace("{", "(").replace("}", ")")


def substitutions(text: str) -> list[str]:
    """What escape() changes visibly, for the text-preview report."""
    return [f"{a} -> {b}" for a, b in (("{", "("), ("}", ")")) if a in text]


def ass_time(seconds: float) -> str:
    cs = max(0, round(seconds * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


@dataclass(frozen=True)
class Event:
    style: str  # style name
    laid: Laid
    start: float
    end: float
    animation: Animation = "none"
    beats: tuple[float, ...] = ()  # reel seconds of the beats (the `words` preset reveals a word on each)
    program: object = None  # a text-style asset's Program (editz.assetlib.textstyle), instead of `animation`
    scale: float = 1.0  # px@1080 -> this frame (the program's moves and borders)


def _entry_tags(ev: Event) -> tuple[str, list[str]]:
    """Override tags for the entry animation, and the (possibly per-character) text."""
    x, y = ev.laid.x, ev.laid.y
    text = r"\N".join(ev.laid.lines)
    ms = ANIMATION_MS
    if ev.animation == "slide":
        return rf"\move({x:g},{y + 60:g},{x:g},{y:g},0,{ms})\fad({ms // 2},0)", [text]
    tags = rf"\pos({x:g},{y:g})"
    if ev.animation == "fade":
        return tags + rf"\fad({ms},0)", [text]
    if ev.animation == "pop":
        return tags + rf"\fscx70\fscy70\t(0,{ms * 2 // 3},\fscx108\fscy108)\t({ms * 2 // 3},{ms},\fscx100\fscy100)", [text]
    if ev.animation == "bounce":  # scale bounce: small, overshoot, settle
        return tags + (rf"\fscx60\fscy60\t(0,{ms // 2},\fscx114\fscy114)\t({ms // 2},{ms * 5 // 6},\fscx96\fscy96)"
                       rf"\t({ms * 5 // 6},{ms + 40},\fscx100\fscy100)"), [text]
    if ev.animation == "mask":  # masked reveal: the block rises into a clip window that opens upwards
        x0, y0, x1, y1 = (round(v) for v in ev.laid.box)
        rise = max(8, round((y1 - y0) * 0.35))
        return (rf"\move({x:g},{y + rise:g},{x:g},{y:g},0,{ms})\clip({x0},{y1},{x1},{y1})"
                rf"\t(0,{ms},\clip({x0},{y0},{x1},{y1}))"), [text]
    if ev.animation == "words":  # each word fades in on its own beat (or every WORD_STEP_MS without beats)
        words = [w for line in ev.laid.lines for w in line.split(" ") if w]
        at = word_times(ev, len(words))
        parts, k = [], 0
        for i, line in enumerate(ev.laid.lines):
            if i:
                parts.append(r"\N")
            for j, w in enumerate(x for x in line.split(" ") if x):
                parts.append(("" if j == 0 else " ") + rf"{{\alpha&HFF&\t({at[k]},{at[k] + WORD_FADE_MS},\alpha&H00&)}}{w}")
                k += 1
        return tags, ["".join(parts)]
    if ev.animation == "typewriter":
        chars = [c for line in ev.laid.lines for c in units(line)] or [""]
        per_cs = max(1, round(ms * 2 / 10 / len(chars)))  # whole text revealed in ~2x the entry time
        parts = []
        for i, line in enumerate(ev.laid.lines):
            if i:
                parts.append(r"\N")
            parts += [rf"{{\ko{per_cs}}}{c}" for c in units(line)]
        return tags + r"\2a&HFF&", ["".join(parts)]
    return tags, [text]


def word_times(ev: Event, n: int) -> list[int]:
    """Milliseconds after the event's start at which each of n words appears: the first at once, then one per
    beat inside the event, keeping the last half second for the full line; without beats, every WORD_STEP_MS."""
    span = max(0, round((ev.end - ev.start) * 1000) - 500)
    beats = [round((b - ev.start) * 1000) for b in ev.beats if 0 < (b - ev.start) * 1000 <= span]
    out = [0]
    for k in range(1, n):
        nxt = next((b for b in beats if b > out[-1] + 120), None)  # at least 120 ms apart
        out.append(nxt if nxt is not None else min(span, out[-1] + WORD_STEP_MS))
    return out


def document(frame: tuple[int, int], styles: dict[str, tuple[str, float, bool, TextStyle]], events: list[Event]) -> str:
    """A complete .ass file. styles: name -> (Fontname, size, bold, TextStyle)."""
    w, h = frame
    for name, (fontname, *_rest) in styles.items():
        for label, value in (("style name", name), ("font name", fontname)):
            if re.search(r"[,\x00-\x1f\x7f]", value):
                raise ValueError(f"unsafe {label} {value!r}: no commas or control characters allowed in ASS styles")
    out = ["[Script Info]", "; written by editz", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}",
           "WrapStyle: 2", "ScaledBorderAndShadow: yes", "YCbCr Matrix: None", "", "[V4+ Styles]",
           "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
           "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
           "MarginL, MarginR, MarginV, Encoding"]
    for name, (fontname, size, bold, st) in styles.items():
        boxed = st.preset == "box"
        back = ass_colour(st.outline_colour, 0x80)
        outline_c = ass_colour(st.outline_colour, BOX_ALPHA if boxed else 0)
        out.append(f"Style: {name},{fontname},{size:g},{ass_colour(st.text_colour)},{ass_colour(st.text_colour)},"
                   f"{outline_c},{back},{-1 if bold else 0},0,0,0,100,100,0,0,{3 if boxed else 1},"
                   f"{st.outline:g},{st.shadow:g},5,0,0,0,1")
    out += ["", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    for ev in events:
        if ev.program is not None:
            from editz.assetlib.textstyle import compile_event
            tags, text = compile_event(ev.program, ev.laid, ev.scale)
        else:
            tags, (text,) = _entry_tags(ev)
        out.append(f"Dialogue: 0,{ass_time(ev.start)},{ass_time(ev.end)},{ev.style},,0,0,0,,"
                   f"{{\\an{ev.laid.an}{tags}}}{text}")
    return "\n".join(out) + "\n"
