"""Tiny project-authored outline fonts for format compatibility tests."""

import io
from typing import Any

from fontTools import ttLib, varLib
from fontTools.designspaceLib import (
    AxisDescriptor,
    DesignSpaceDocument,
    SourceDescriptor,
)
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.ttGlyphPen import TTGlyphPen


def _master(cff: bool, width: int) -> ttLib.TTFont:
    builder = FontBuilder(1000, isTTF=not cff)
    order = [".notdef", "space", "A"]
    builder.setupGlyphOrder(order)
    builder.setupCharacterMap({32: "space", 65: "A"})
    glyphs = {}
    for name in order:
        pen: Any = T2CharStringPen(600, None) if cff else TTGlyphPen(None)
        if name != "space":
            pen.moveTo((50, 0))
            pen.lineTo((width, 0))
            pen.lineTo((width, 700))
            pen.lineTo((50, 700))
            pen.closePath()
        glyphs[name] = pen.getCharString() if cff else pen.glyph()
    if cff:
        builder.setupCFF(
            "Probe-Regular",
            {"FullName": "Probe Regular", "FamilyName": "Probe"},
            glyphs,
            {},
        )
    else:
        builder.setupGlyf(glyphs)
    builder.setupHorizontalMetrics(dict.fromkeys(order, (600, 50)))
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    builder.setupNameTable({
        "familyName": "Probe",
        "styleName": "Regular",
        "uniqueFontIdentifier": "Probe Regular",
        "fullName": "Probe Regular",
        "psName": "Probe-Regular",
    })
    builder.setupOS2(
        sTypoAscender=800,
        sTypoDescender=-200,
        usWinAscent=800,
        usWinDescent=200,
    )
    builder.setupPost()
    builder.setupMaxp()
    return builder.font


def make_font(*, cff: bool, variable: bool = False) -> ttLib.TTFont:
    if not variable:
        return _master(cff, 450)
    document = DesignSpaceDocument()
    axis = AxisDescriptor()
    axis.name, axis.tag = "Weight", "wght"
    axis.minimum, axis.default, axis.maximum = 400, 400, 700
    document.addAxis(axis)
    masters = []
    for weight, width in ((400, 450), (700, 550)):
        source = SourceDescriptor()
        source.name = str(weight)
        source.location = {"Weight": weight}
        source.font = _master(cff, width)
        masters.append(source.font)
        document.addSource(source)
    try:
        font, _, _ = varLib.build(document)
        return font
    finally:
        for master in masters:
            master.close()


def encode_font(font: ttLib.TTFont, flavor: str | None = None) -> bytes:
    font.flavor = flavor
    font.recalcTimestamp = False
    output = io.BytesIO()
    font.save(output)
    return output.getvalue()
