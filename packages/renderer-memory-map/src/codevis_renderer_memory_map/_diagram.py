"""Lay out a Java stack and heap with one route per reference target."""

import dataclasses
import json
import math
import pathlib
import struct
from collections.abc import Mapping
from xml.etree import ElementTree

import codevis_core as core
from codevis_core import java
from PIL import ImageFont

FONT = pathlib.Path(__file__).parent / "assets" / "Recursive_VF_1.085.ttf"
_ROW = 38
_HEADER = 46
_MARGIN = 28


class LayoutError(Exception):
    """The selected state exceeds the diagram's drawing limits."""


@dataclasses.dataclass(frozen=True)
class _Row:
    """A single local, field, array element or scalar payload.

    Attributes:
        name: Label printed on the left.
        value: Text printed on the right.
        target: Referenced object, if identity is certain.
    """

    name: str
    value: str
    target: str | None = None


@dataclasses.dataclass(frozen=True)
class _Card:
    """A frame, static scope or heap object.

    Attributes:
        title: Method or type name.
        detail: Location, invocation or object identifier.
        rows: Ordered bindings.
        height: Total height in pixels.
    """

    title: str
    detail: str
    rows: list[_Row]

    @property
    def height(self) -> int:
        """Height including the header and all rows, in pixels."""
        return _HEADER + _ROW * len(self.rows)


def _text(value: str) -> str:
    """Escapes controls and characters outside the font's ASCII repertoire.

    Args:
        value: A guest label or identifier.

    Returns:
        Single-line text safe to display even for isolated UTF-16 surrogates.
    """
    return json.dumps(value, ensure_ascii=True)[1:-1]


def _row(
    name: str,
    value: core.Value | java.String,
    declaration: java.Declaration | None = None,
) -> _Row:
    """Formats observed Java values without resolving uncertain handles.

    Args:
        name: Binding name or array index.
        value: Recorded state.
        declaration: Type and modifier evidence, when available.

    Returns:
        The visible label, value and optional arrow destination.

    Raises:
        LayoutError: The value has no Java presentation.
    """
    if declaration:
        prefix = "final " if declaration.final else ""
        name = f"{prefix}{declaration.type_name} {name}"
    name = _text(name)
    if isinstance(value, core.Reference):
        return _Row(name, "#" + _text(value.object_id), value.object_id)
    if isinstance(value, core.UncertainReference):
        label = "uncertain " + _text(value.handle)
    elif isinstance(value, core.Unavailable):
        label = "unavailable"
    elif isinstance(value, core.Omitted):
        label = "omitted"
        if value.reason:
            label += " (" + _text(value.reason) + ")"
    elif isinstance(value, java.Null):
        label = "null"
    elif isinstance(value, java.String):
        label = json.dumps(value.value)
    elif isinstance(value, java.Primitive):
        if value.type_name == "char":
            label = "'" + _text(str(value.value)).replace("'", r"\'") + "'"
        elif value.type_name in ("float", "double"):
            fmt = ">f" if value.type_name == "float" else ">d"
            label = str(struct.unpack(fmt, bytes.fromhex(str(value.value)))[0])
        else:
            label = str(value.value).lower()
    else:
        raise LayoutError("Unsupported Java value")
    return _Row(name, label)


def _fields(
    values: Mapping[str, core.Value],
    declarations: Mapping[str, java.Declaration],
) -> list[_Row]:
    """Converts bindings in recorded order.

    Args:
        values: A frame, static scope or object field table.
        declarations: Recorded metadata for those bindings.

    Returns:
        Rows in the same order.
    """
    return [_row(k, v, declarations.get(k)) for k, v in values.items()]


def _cards(snapshot: core.Snapshot) -> tuple[list[_Card], dict[str, _Card]]:
    """Collects stack and heap entries without walking reference chains.

    Args:
        snapshot: A single validated Java state.

    Returns:
        Active calls followed by statics, and one card per heap identity.

    Raises:
        LayoutError: The object has no Java presentation.
    """
    stack = []
    for thread in snapshot.threads:
        for frame in reversed(thread.frames):
            title = frame.method
            if len(snapshot.threads) > 1:
                title = thread.id + " / " + title
            location = frame.file or ""
            if frame.line is not None:
                location += f":{frame.line}"
            detail = f"call {frame.id}  {location}".rstrip()
            stack.append(
                _Card(
                    _text(title),
                    _text(detail),
                    _fields(frame.locals, frame.declarations),
                )
            )
    if snapshot.statics:
        stack.append(
            _Card(
                "Static fields",
                "",
                _fields(snapshot.statics, snapshot.declarations),
            )
        )
    heap = {}
    for key, obj in snapshot.objects.items():
        contents = obj.contents
        if isinstance(contents, Mapping):
            rows = _fields(contents, obj.declarations)
        elif isinstance(contents, tuple):
            rows = [_row(f"[{i}]", v) for i, v in enumerate(contents)]
        elif isinstance(contents, java.String | java.Primitive):
            rows = [_row("value", contents)]
        elif isinstance(contents, core.Omitted | core.Unavailable):
            rows = [_row("state", contents)]
        else:
            raise LayoutError("Unsupported Java object")
        heap[key] = _Card(_text(obj.type_name), "#" + _text(key), rows)
    return stack, heap


def draw(snapshot: core.Snapshot, step: int, theme: str, warning: str) -> str:
    """Draws cards and routes references through the adjacent gutters.

    Args:
        snapshot: Validated Java state.
        step: Displayed step number.
        theme: Validated palette name.
        warning: Optional incomplete-run message.

    Returns:
        SVG markup without the export font payload.

    Raises:
        LayoutError: The diagram is too large or a value is unsupported.
        OSError: The packaged font cannot be opened.
    """
    stack, heap = _cards(snapshot)
    if theme == "dark":
        paper, surface, header = "#101922", "#192733", "#253947"
        ink, muted, rule = "#f3f8fa", "#c2d1dc", "#405566"
        accent, highlight = "#69dfca", "#ffd482"
    else:
        paper, surface, header = "#f3f6fa", "#ffffff", "#e4ecf5"
        ink, muted, rule = "#142b41", "#405b72", "#c6d4e1"
        accent, highlight = "#006d65", "#863e06"

    font = ImageFont.truetype(str(FONT), 16)

    def width(cards: list[_Card]) -> int:
        """Measures a column including padding and a gap between labels.

        Args:
            cards: Entries in this column.

        Returns:
            Width in logical pixels.

        Raises:
            LayoutError: A label exceeds the maximum canvas dimension.
        """
        widest = 0
        for card in cards:
            pairs = [(card.title, card.detail)]
            pairs.extend((row.name, row.value) for row in card.rows)
            for left, right in pairs:
                if len(left) + len(right) > 4096:
                    raise LayoutError("Label too long to draw")
                widest = max(
                    widest, font.getlength(left) + font.getlength(right)
                )
        return max(246, math.ceil(widest) + 86)

    objects = list(heap.values())
    left, right = width(stack), width(objects)
    # Repeated references converge on the same track. Heap links return
    # along the outside edge, so even a self-reference clears the card.
    lanes = []
    for column in (stack, objects):
        ids = dict.fromkeys(
            row.target
            for card in column
            for row in card.rows
            if row.target is not None
        )
        lanes.append({key: 32 + i * 14 for i, key in enumerate(ids)})
    gap = max(92, 56 + 14 * len(lanes[0]))
    heap_x = _MARGIN + left + gap
    outside = 32 + 14 * len(lanes[1]) if lanes[1] else 0
    w = heap_x + right + outside + _MARGIN
    top = 78
    if warning:
        warning = _text(warning)
        if len(warning) > 4096:
            raise LayoutError("Warning too long to draw")
        w = max(w, math.ceil(font.getlength(warning)) + 2 * _MARGIN)
        top += 40
    h = (
        top
        + max(
            60,
            sum(c.height + 16 for c in stack),
            sum(c.height + 16 for c in objects),
        )
        + 12
    )
    if w > 16384 or h > 16384 or w * h > 32_000_000:
        raise LayoutError("Memory map exceeds the image size limit")

    root = ElementTree.Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        width=str(w),
        height=str(h),
        viewBox=f"0 0 {w} {h}",
        role="img",
    )
    title = f"Java memory map, step {step}"
    if warning:
        title += f" — {warning}"
    ElementTree.SubElement(root, "title").text = title
    marker = ElementTree.SubElement(
        ElementTree.SubElement(root, "defs"),
        "marker",
        id=f"tip-{theme}",
        markerWidth="9",
        markerHeight="10",
        refX="9",
        refY="5",
        orient="auto",
        markerUnits="userSpaceOnUse",
    )
    ElementTree.SubElement(marker, "path", d="M0 0 L9 5 L0 10 Z", fill=accent)
    ElementTree.SubElement(
        root, "rect", width=str(w), height=str(h), fill=paper
    )

    def label(
        x: int,
        y: int,
        text: str,
        color: str,
        size: int = 16,
        *,
        end: bool = False,
        bold: bool = False,
    ) -> None:
        """Adds a text label at the indicated baseline.

        Args:
            x: Start or end coordinate in pixels.
            y: Baseline coordinate in pixels.
            text: Single-line display value.
            color: Text color.
            size: Font size in pixels.
            end: Right-align at x.
            bold: Emphasize a heading.
        """
        node = ElementTree.SubElement(
            root,
            "text",
            x=str(x),
            y=str(y),
            fill=color,
            stroke=color,
            **{
                "font-family": "Recursive",
                "font-size": str(size),
                "font-weight": "300",
                "stroke-width": "0.72" if bold else "0.3",
                "text-anchor": "end" if end else "start",
                "xml:space": "preserve",
            },
        )
        node.text = text

    label(_MARGIN, 46, "Stack", ink, 24, bold=True)
    label(heap_x, 46, "Heap", ink, 24, bold=True)
    label(heap_x + right, 45, f"Step {step}", accent, bold=True, end=True)
    if warning:
        label(_MARGIN, 86, warning, highlight, bold=True)

    starts = []
    routes: dict[tuple[int, str], list[str]] = {}
    targets = {}
    y = top
    for key, card in heap.items():
        targets[key] = y + _HEADER // 2
        y += card.height + 16

    for side, (column, x, span) in enumerate(
        ((stack, _MARGIN, left), (objects, heap_x, right))
    ):
        y = top
        edge = x + span
        if not column:
            label(x, y + 24, "No recorded entries", muted)
        for card in column:
            ElementTree.SubElement(
                root,
                "rect",
                x=str(x),
                y=str(y),
                width=str(span),
                height=str(card.height),
                rx="10",
                fill=surface if card.rows else header,
                stroke=rule,
            )
            if card.rows:
                ElementTree.SubElement(
                    root,
                    "path",
                    fill=header,
                    d=(
                        f"M{x + 1} {y + _HEADER} V{y + 11} q0 -10 10 -10 "
                        f"H{edge - 11} q10 0 10 10 V{y + _HEADER} Z"
                    ),
                )
            label(x + 16, y + 29, card.title, ink, bold=True)
            label(edge - 16, y + 29, card.detail, muted, 14, end=True)
            y += _HEADER
            for row in card.rows:
                ElementTree.SubElement(
                    root,
                    "path",
                    d=f"M{x} {y} H{edge}",
                    stroke=rule,
                    fill="none",
                )
                mid = y + _ROW // 2
                label(x + 16, mid + 6, row.name, muted)
                color = accent if row.target else ink
                label(edge - 18, mid + 6, row.value, color, end=True, bold=True)
                if row.target is not None:
                    track = edge + lanes[side][row.target]
                    dest = edge + 2 if side else heap_x - 2
                    starts.append((edge, mid))
                    route = (
                        f"M{edge} {mid} H{track} V{targets[row.target]} H{dest}"
                    )
                    routes.setdefault((side, row.target), []).append(route)
                y += _ROW
            y += 16
    # Draw a gap at crossings, keeping aliases on one continuous line.
    for paths in routes.values():
        for stroke, thickness in ((paper, "6"), (accent, "2")):
            for path in paths:
                line = ElementTree.SubElement(
                    root,
                    "path",
                    d=path,
                    stroke=stroke,
                    fill="none",
                    **{"stroke-width": thickness, "stroke-linejoin": "round"},
                )
                if stroke == accent:
                    line.set("marker-end", f"url(#tip-{theme})")
    for x, y in starts:
        ElementTree.SubElement(
            root, "circle", cx=str(x), cy=str(y), r="4", fill=accent
        )
    return ElementTree.tostring(root, encoding="unicode")
