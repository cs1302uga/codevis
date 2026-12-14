"""Lay out a Java stack and heap with one route per reference target."""

import dataclasses
import json
import math
import pathlib
import struct
import textwrap
from collections import Counter
from collections.abc import Mapping
from xml.etree import ElementTree

import codevis_core as core
from codevis_core import java
from PIL import ImageFont

from codevis_renderer_memory_map._svg import Arrow, Canvas

FONT = pathlib.Path(__file__).parent / "assets" / "Recursive_VF_1.085.ttf"
_MARGIN = 13


class LayoutError(Exception):
    """The selected state exceeds the diagram's drawing limits."""


@dataclasses.dataclass(frozen=True)
class _Row:
    """A single local, field, array element or scalar payload.

    Attributes:
        name: Label printed on the left.
        value: Text printed on the right.
        target: Referenced object, if identity is certain.
        declared: Type and modifiers shown before the binding name.
    """

    name: str
    value: str
    target: str | None = None
    declared: str = ""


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
    declared = ""
    if declaration:
        prefix = "final " if declaration.final else ""
        declared = _text(prefix + declaration.type_name)
    name = _text(name)
    if isinstance(value, core.Reference):
        return _Row(name, _text(value.object_id), value.object_id, declared)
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
    return _Row(name, label, declared=declared)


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


@dataclasses.dataclass
class _Card:
    """One component measured before positioning and routing.

    Attributes:
        title: Method, static scope or type with object identity.
        detail: Active call status or recorded length.
        rows: Bindings in display order.
        kind: Frame, static, object, string or horizontal array.
        x: Left edge.
        y: Top edge.
        width: Full card width.
        header: Height reserved for the heading.
        cell: Width of one value box.
        inset: Space beside the value boxes for downward turns.
        split: Put a type above its field name in narrow cards.
        height: Full card height.
        pitch: Vertical space per binding.
    """

    title: str
    detail: str
    rows: list[_Row]
    kind: str = "object"
    x: int = 0
    y: int = 0
    width: int = 0
    header: int = 30
    cell: int = 48
    split: bool = False
    inset: int = 0

    @property
    def pitch(self) -> int:
        """Height of a binding, including spacing."""
        return 44 if self.split else 34

    @property
    def height(self) -> int:
        """Intrinsic height including any horizontal array row."""
        if self.kind == "array" and self.rows:
            return self.header + 58
        if self.kind == "string":
            return self.header + 38
        count = len(self.rows)
        if self.kind == "frame" and self.inset >= 58:
            count = max(count, 2)
        return self.header + self.pitch * count + 6

    def measure(self, font: ImageFont.FreeTypeFont, narrow: bool) -> None:
        """Fits names and values using the actual bundled font.

        Args:
            font: Measurement font at 14 px.
            narrow: Allow length or declaration wrapping.

        Raises:
            LayoutError: A single label exceeds drawing limits.
        """

        def width(text: str, size: int = 14) -> int:
            """Measures a label before adding its padding.

            Args:
                text: Escaped text.
                size: Intended text size.

            Returns:
                Rounded up width in pixels.

            Raises:
                LayoutError: The text exceeds the label limit.
            """
            if len(text) > 4096:
                raise LayoutError("Label too long to draw")
            return math.ceil(font.getlength(text) * size / 14)

        title = width(self.title) + 20
        self.width = title
        if self.detail:
            detail = width(self.detail, 12) + 8
            if narrow and self.detail.startswith("(length"):
                self.header = 47
                self.width = max(title, detail + 12)
            else:
                self.width += detail
        self.cell = max(
            48,
            max(
                (
                    width(r.value) + (26 if r.target is not None else 14)
                    for r in self.rows
                ),
                default=0,
            ),
        )
        if self.kind == "array":
            self.cell = max(
                self.cell,
                max((width(r.name, 12) + 6 for r in self.rows), default=0),
            )
            self.width = max(self.width, (self.cell + 4) * len(self.rows) + 12)
        elif self.kind == "string":
            self.width = max(self.width, self.cell + 12, 102)
        else:
            self.split = narrow and any(r.declared for r in self.rows)
            for r in self.rows:
                typ = width(r.declared, 12)
                name = width(r.name)
                label = (
                    max(typ, name)
                    if self.split
                    else typ + name + (10 if typ else 0)
                )
                self.width = max(self.width, label + self.cell + 30)
            self.width = max(self.width, 131 if narrow else 184)

    def describe(self) -> str:
        """Summarizes each binding, distinguishing references from values.

        Returns:
            The card's text alternative in logical reading order.
        """
        entries = [f"{self.title} {self.detail}".rstrip()]
        for row in self.rows:
            name = f"{row.declared} {row.name}".strip()
            if row.target is not None:
                entries.append(f"{name} refers to object {row.value}")
            else:
                entries.append(
                    f"{name} stores {row.value}" if name else row.value
                )
        return ". ".join(entries) + "."

    def paint(self, c: Canvas) -> list[tuple[int, int, str]]:
        """Draws the card and collects origins for the routing pass.

        Args:
            c: Drawing surface.

        Returns:
            Dot coordinates and destinations in binding order.
        """
        x, y, w = self.x, self.y, self.width
        if self.kind == "frame":
            c.rect(x, y, w, self.height, c.frame)
            c.path(
                f"M{x} {y + self.height}V{y}H{x + w}V{y + self.height}", c.edge
            )
        else:
            c.rect(x, y, w, self.height, c.card, c.edge, 4)
            if self.rows:
                c.path(f"M{x + 1} {y + self.header}h{w - 2}", c.edge, 0.6)
        c.text(x + 10, y + 20, self.title, bold=True)
        if self.detail:
            if self.header > 30:
                c.text(x + 10, y + 38, self.detail, 12, color=c.muted)
            else:
                c.text(
                    x + w - 10, y + 20, self.detail, 12, color=c.muted, end=True
                )
        dots = []
        for i, row in enumerate(self.rows):
            mid = y + self.header + 20 + i * self.pitch
            cell_x = x + w - self.cell - 10 - self.inset
            cell_width = self.cell
            if self.kind == "array":
                cell_x = x + 8 + i * (self.cell + 4)
                mid = y + self.header + 38
                c.text(
                    cell_x + self.cell // 2,
                    mid - 18,
                    row.name,
                    12,
                    center=True,
                    color=c.muted,
                )
            elif self.kind == "string":
                cell_x = x + 6
                cell_width = w - 12
            elif self.split:
                c.text(x + 10, mid - 3, row.declared, 12, color=c.muted)
                c.text(x + 10, mid + 13, row.name)
            else:
                if row.declared:
                    c.text(x + 10, mid + 5, row.declared, 12, color=c.muted)
                c.text(cell_x - 10, mid + 5, row.name, end=True)
            ref = row.target is not None
            c.rect(
                cell_x,
                mid - 13,
                cell_width,
                26,
                c.cell,
                c.blue if ref else c.edge,
                3,
            )
            c.text(cell_x + 7, mid + 5, row.value)
            if row.target is not None:
                dots.append((cell_x + cell_width - 10, mid, row.target))
        return dots


def _startup_array(first: core.Snapshot) -> str | None:
    """Recognizes the lone empty array recorded before main has any locals.

    Args:
        first: Initial observation of this run.

    Returns:
        Object ID matching the hidden argument convention, if unambiguous.
    """
    if first.statics or len(first.objects) != 1 or len(first.threads) != 1:
        return None
    frames = first.threads[0].frames
    if len(frames) != 1 or frames[0].method != "main" or frames[0].locals:
        return None
    key, obj = next(iter(first.objects.items()))
    return key if obj.type_name == "String[]" and obj.contents == () else None


def _cards(
    snapshot: core.Snapshot, startup: str | None
) -> tuple[list[_Card], dict[str, _Card]]:
    """Orders calls newest first and objects by first visible reference.

    Args:
        snapshot: Recorded state, never mutated.
        startup: ID of a possible hidden argument array.

    Returns:
        Static fields followed by calls, and ordered heap cards.

    Raises:
        LayoutError: A heap payload cannot be drawn.
    """
    stack = []
    if snapshot.statics:
        stack.append(
            _Card(
                "Static fields",
                "heap memory",
                _fields(snapshot.statics, snapshot.declarations),
                "static",
            )
        )
    for thread in snapshot.threads:
        for i, frame in enumerate(reversed(thread.frames)):
            title = frame.method
            if len(snapshot.threads) > 1:
                title = thread.id + " / " + title
            if frame.line is not None:
                title += f":{frame.line}"
            status = (
                ("waiting" if i else "active") if len(thread.frames) > 1 else ""
            )
            stack.append(
                _Card(
                    _text(title),
                    status,
                    _fields(frame.locals, frame.declarations),
                    "frame",
                )
            )
    heap = {}
    for key, obj in snapshot.objects.items():
        contents = obj.contents
        title = _text(obj.type_name) + "@" + _text(key)
        kind = "object"
        detail = ""
        if isinstance(contents, Mapping):
            rows = _fields(contents, obj.declarations)
        elif isinstance(contents, tuple):
            rows = [_row(f"[{i}]", v) for i, v in enumerate(contents)]
            detail = f"(length {len(contents)})"
            if not obj.type_name.endswith("[][]"):
                kind = "array"
        elif isinstance(contents, java.String):
            rows = [_row("", contents)]
            units = (
                len(contents.value.encode("utf-16-le", "surrogatepass")) // 2
            )
            detail = f"(length {units})"
            kind = "string"
        elif isinstance(contents, java.Primitive):
            rows = [_row("value", contents)]
        elif isinstance(contents, core.Omitted | core.Unavailable):
            rows = [_row("state", contents)]
        else:
            raise LayoutError("Unsupported Java object")
        heap[key] = _Card(title, detail, rows, kind)
    ordered: dict[str, _Card] = {}
    pending = [
        r.target for card in reversed(stack) for r in reversed(card.rows)
    ]
    while pending:
        target = pending.pop()
        if target is not None and target not in ordered:
            card = ordered[target] = heap[target]
            pending.extend(r.target for r in reversed(card.rows))
    # Preserve even disconnected objects with an incoming reference.
    if startup is not None and startup in heap and startup not in ordered:
        card = heap[startup]
        if (
            card.kind == "array"
            and not card.rows
            and snapshot.objects[startup].type_name == "String[]"
            and not any(
                r.target == startup for c in heap.values() for r in c.rows
            )
        ):
            del heap[startup]
    for key, card in heap.items():
        ordered.setdefault(key, card)
    return stack, ordered


def _place_heap(
    heap: dict[str, _Card],
    stack: list[_Card],
    compact: bool,
    font: ImageFont.FreeTypeFont,
    top: int,
    left: int,
) -> tuple[int, int, dict[str, int]]:
    """Places singly owned strings beside records and reserves route lanes.

    Args:
        heap: Measured objects in reading order.
        stack: Static and frame cards.
        compact: Whether to pack the phone view.
        font: Font for measuring the optional narrow rows.
        top: Space above the first object.
        left: Left edge of the primary column.

    Returns:
        Width, bottom coordinate and right-hand lanes by target.
    """
    incoming = Counter(
        r.target
        for c in [*stack, *heap.values()]
        for r in c.rows
        if r.target is not None
    )
    leaves = {
        r.target
        for c in heap.values()
        if c.kind == "object"
        for r in c.rows
        if r.target is not None
        and incoming[r.target] == 1
        and heap[r.target].kind == "string"
    }
    roots = [r.target for c in stack for r in c.rows if r.target is not None]
    # A side column must leave the stack's entry routes unobstructed.
    if compact and (
        len(heap) - len(leaves) < 2 or len(roots) != 1 or not stack[-1].inset
    ):
        leaves.clear()
    keys = [k for k in heap if k not in leaves]
    primary = [heap[k] for k in keys]
    if compact and leaves:
        for card in heap.values():
            card.measure(font, True)
    if compact and not leaves:
        for card, following in zip(primary, keys[1:], strict=False):
            if card.kind == "object" and [
                r.target for r in card.rows if r.target is not None
            ] == [following]:
                card.inset = 48
    minimum = (131 if leaves else 262) if compact else 184
    span = max([minimum, *(c.width + c.inset for c in primary)])
    side = max((heap[k].width for k in leaves), default=0)
    lanes: dict[str, int] = {}
    y = top
    for index, card in enumerate(primary):
        card.x, card.y, card.width = left, y, span
        bottom = y + card.height
        next_y = y
        for i, row in enumerate(card.rows):
            key = row.target
            if key is None:
                continue
            if key in leaves:
                child = heap[key]
                child.y = max(
                    next_y,
                    y + card.header + 20 + i * card.pitch - child.height // 2,
                )
                next_y = child.y + child.height + 10
                bottom = max(bottom, next_y - 10)
            elif not (
                card.kind == "object"
                and (card.inset or i == len(card.rows) - 1)
                and index + 1 < len(keys)
                and key == keys[index + 1]
            ):
                lanes.setdefault(key, left + span + 16 + 12 * len(lanes))
        y = bottom + 24
        if card.kind == "array":
            y += 10 * sum(r.target is not None for r in card.rows)
    gap = (29 if compact else 46) + 12 * len(lanes)
    for k in leaves:
        heap[k].x, heap[k].width = left + span + gap, side
    width = span + (gap + side if leaves else gap if lanes else 0)
    return width, max(top + 30, y - 24), lanes


def draw(
    snapshot: core.Snapshot,
    step: int,
    theme: str,
    warning: str,
    compact: bool,
    first_snapshot: core.Snapshot,
) -> str:
    """Draws a snapshot with the stack beside or above the objects.

    Args:
        snapshot: Validated Java state.
        step: Displayed step number.
        theme: Validated palette name.
        warning: Optional incomplete-run message.
        compact: Stack the two regions in a narrow embed.
        first_snapshot: Initial state used to identify the startup array.

    Returns:
        Standalone SVG markup without the embedded font.

    Raises:
        LayoutError: A value or the drawing exceeds the layout limits.
        OSError: The packaged font cannot be opened.
    """
    stack, heap = _cards(snapshot, _startup_array(first_snapshot))
    font = ImageFont.truetype(str(FONT), 14)
    for card in [*stack, *heap.values()]:
        card.measure(font, False)
    statics = stack[0] if snapshot.statics else None
    frames = stack[1:] if statics else stack
    if compact and frames and heap:
        last = frames[-1]
        destinations = [r.target for r in last.rows if r.target is not None]
        if destinations and destinations[0] == next(iter(heap)):
            # A list enters on the left. Aliases enter on two parallel tracks.
            root = heap[destinations[0]]
            linked = any(
                r.target is not None and heap[r.target].kind != "string"
                for r in root.rows
            )
            last.inset = 20 if linked else 58
    frame_width = max(
        [262 if compact else 184, *(c.width + c.inset for c in stack)]
    )
    stack_ids: dict[str, int] = {}
    for card in stack:
        for row in card.rows:
            if row.target is not None:
                stack_ids.setdefault(row.target, len(stack_ids))
    gap = max(46, 32 + 12 * len(stack_ids))
    notice = _text(warning)
    if len(notice) > 4096:
        raise LayoutError("Warning too long to draw")
    lines = [notice] if notice else []
    if compact and notice:
        lines = textwrap.wrap(notice, width=30, replace_whitespace=False)
    top = 33 + (10 + len(lines) * 20 if lines else 0)
    if statics:
        statics.x, statics.y, statics.width = _MARGIN, top, frame_width
        top += statics.height + 12
    y = top + 32
    for card in frames:
        card.x, card.y, card.width = _MARGIN, y, frame_width
        y += card.height + 14
    bottom = y - 14 if frames else y + 24
    heap_x = _MARGIN if compact else _MARGIN + frame_width + gap
    heap_y = bottom + 46 if compact else top + 32
    heap_w, heap_end, lanes = _place_heap(
        heap, stack, compact, font, heap_y, heap_x
    )
    heap_edge = heap_x + heap_w
    width = max(_MARGIN + frame_width, heap_edge) + _MARGIN
    if compact and len(stack_ids) > 1:
        width += len(stack_ids) * 12 + 10
    for line in lines:
        width = max(width, math.ceil(font.getlength(line)) + 2 * _MARGIN)
    height = max(bottom, heap_end) + _MARGIN
    if width > 16384 or height > 16384 or width * height > 32_000_000:
        raise LayoutError("Memory map exceeds the image size limit")
    title = f"Java memory map, step {step}"
    if warning:
        title += f" — {notice}"
    description = []
    if statics:
        description.append(statics.describe())
    description.append("Stack memory.")
    description.extend(c.describe() for c in frames)
    description.append("Heap memory.")
    description.extend(c.describe() for c in heap.values())
    canvas = Canvas(
        width, height, theme == "dark", title, " ".join(description)
    )
    canvas.text(_MARGIN, 20, f"Step {step}", 12, color=canvas.muted)
    for index, line in enumerate(lines):
        canvas.text(
            _MARGIN, 45 + 20 * index, line, color=canvas.warning, bold=True
        )
    for name, x, base, span in (
        ("Stack memory", _MARGIN, top, frame_width),
        ("Heap memory", heap_x, heap_y - 32, heap_w),
    ):
        if not compact:
            canvas.rect(x, base, span, 23, canvas.band, radius=3)
        canvas.text(
            x + span // 2,
            base + 16,
            name,
            bold=True,
            center=True,
            color=canvas.heading,
        )
    if not frames:
        canvas.text(
            _MARGIN, top + 50, "No recorded entries", color=canvas.muted
        )
    if not heap:
        canvas.text(
            heap_x, heap_y + 18, "No recorded entries", color=canvas.muted
        )

    paths: dict[str, list[Arrow]] = {}
    crossing: set[int] = set()
    first = next(iter(heap.values()), None)
    for card in stack:
        for x, mid, key in card.paint(canvas):
            target = heap[key]
            slot = stack_ids[key]
            if compact and target is first and card is stack[-1] and card.inset:
                right = card.x + card.width
                if (
                    heap_w > target.width
                    or frame_width != target.width
                    or card.inset < 58
                ):
                    entry = heap_x + 68
                    bends = f"H{right - 12} V{bottom + 12} H{entry}"
                else:
                    slots = (right - 20, right - 46)
                    crossing.update(slots)
                    entry = slots[min(1, len(paths.get(key, [])))]
                    bends = f"H{entry}"
                arrow = Arrow(x, mid, bends, entry, target.y, "top")
                crossing.add(entry)
            elif compact:
                lane = max(heap_edge, _MARGIN + frame_width) + 8 + slot * 12
                end = target.y + 16
                arrow = Arrow(
                    x,
                    mid,
                    f"H{lane} V{end}",
                    target.x + target.width,
                    end,
                    "right",
                )
            else:
                lane = card.x + card.width + 12 + slot * 12
                end = (
                    mid
                    if target.y + 10 <= mid <= target.y + target.height - 10
                    else target.y + 16
                )
                arrow = Arrow(x, mid, f"H{lane} V{end}", target.x, end, "left")
                crossing.add(end)
                if target is first and target.height >= 94:
                    crossing.update((target.y + 50, target.y + 84))
            paths.setdefault(key, []).append(arrow)
    if compact:
        center = heap_x + heap_w // 2
        for start, end in ((_MARGIN, center - 56), (center + 56, heap_edge)):
            canvas.divider(heap_y - 21, start, end, crossing, vertical=False)
    else:
        canvas.divider(
            heap_x - 17, top, max(bottom, heap_end), crossing, vertical=True
        )
    for card in heap.values():
        for i, (x, mid, key) in enumerate(card.paint(canvas)):
            target = heap[key]
            if target.x > card.x:
                end = min(
                    max(mid, target.y + 12), target.y + target.height - 12
                )
                bends = f"H{target.x - 14} V{end}"
                arrow = Arrow(x, mid, bends, target.x, end, "left")
            elif key not in lanes:
                entry = card.x + card.width - 30 if card.inset else x
                arrow = Arrow(x, mid, f"H{entry}", entry, target.y, "top")
            else:
                lane = lanes[key]
                bends = f"H{lane}"
                if card.kind == "array":
                    bends = f"V{card.y + card.height + 10 + i * 10} H{lane}"
                end = target.y + 16
                arrow = Arrow(
                    x,
                    mid,
                    f"{bends} V{end}",
                    target.x + target.width,
                    end,
                    "right",
                )
            paths.setdefault(key, []).append(arrow)
    canvas.arrows(paths)
    return ElementTree.tostring(canvas.root, encoding="unicode")
