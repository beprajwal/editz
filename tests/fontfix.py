"""Tiny but valid TrueType fonts built with fontTools, so font tests need no downloads.

Every glyph is a rectangle `advance` units wide; a variable font gets a wght axis whose bold master widens
the glyphs, so instancing is observable.
"""
from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib.tables.TupleVariation import TupleVariation

CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 !?.,'"


def _box(width: int):
    pen = TTGlyphPen(None)
    pen.moveTo((50, 0))
    pen.lineTo((50, 700))
    pen.lineTo((width - 50, 700))
    pen.lineTo((width - 50, 0))
    pen.closePath()
    return pen.glyph()


def make_font(path: Path, family: str = "Test Sans", style: str = "Regular", weight: int = 400,
              advance: int = 600, variable: bool = False, opsz_axis: bool = False) -> Path:
    names = [".notdef"] + [f"g{ord(c)}" for c in CHARS]
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap({ord(c): f"g{ord(c)}" for c in CHARS})
    glyphs = {n: _box(advance) for n in names}
    glyphs["g32"] = TTGlyphPen(None).glyph()  # space: no outline
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics({n: (advance, 0 if n == "g32" else 50) for n in names})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    ps = family.replace(" ", "") + "-" + style.replace(" ", "")
    fb.setupNameTable({"familyName": family, "styleName": style, "uniqueFontIdentifier": ps,
                       "fullName": f"{family} {style}", "psName": ps, "version": "Version 1.000",
                       "copyright": f"Copyright 2026 The {family} Project Authors"})
    fb.setupOS2(usWeightClass=weight, sTypoAscender=800, sTypoDescender=-200, usWinAscent=900, usWinDescent=300,
                fsSelection=0x20 if style == "Bold" else 0x40)
    fb.setupPost()
    fb.setupHead(unitsPerEm=1000, created=3786912000, modified=3786912000)  # 2024, in seconds since 1904
    if variable:
        fb.setupFvar(axes=[("wght", 100, 400, 900, "Weight")] + ([("opsz", 14, 14, 32, "Optical size")] if opsz_axis else []),
                     instances=[{"location": {"wght": 400, **({"opsz": 14} if opsz_axis else {})}, "stylename": "Regular"},
                                {"location": {"wght": 700, **({"opsz": 14} if opsz_axis else {})}, "stylename": "Bold"}])
        def deltas(name):
            # at wght 900 the box's right edge moves +100 units and the advance +160 (4 phantom points last)
            outline = [] if name == "g32" else [(30, 0), (30, 0), (130, 0), (130, 0)]
            return [TupleVariation({"wght": (0, 1.0, 1.0)}, outline + [(0, 0), (160, 0), (0, 0), (0, 0)])]

        fb.setupGvar({n: deltas(n) for n in names})
    fb.save(str(path))
    return path
