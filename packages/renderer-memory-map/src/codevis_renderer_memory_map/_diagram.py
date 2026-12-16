"""Lay out a Java stack and heap with one route per reference target."""

import collections
import dataclasses
import functools
import json
import math
import pathlib
import re
import struct
import textwrap
from collections.abc import Mapping
from xml.etree import ElementTree

import codevis_core as core
from codevis_core import java
from PIL import ImageFont

from codevis_renderer_memory_map import _svg

FONT = pathlib.Path(__file__).parent / "assets" / "Recursive_VF_1.085.ttf"
_MARGIN = 7


@functools.cache
def _id_font() -> ImageFont.FreeTypeFont:
    """Loads the bundled font at design scale for compact object IDs.

    Returns:
        A font that avoids rounding each digit to a whole display pixel.
    """
    return ImageFont.truetype(str(FONT), 1000)


class LayoutError(Exception):
    """The selected state exceeds the diagram's drawing limits."""


@dataclasses.dataclass(frozen=True)
class _Row:
    """A single local, field, array element or scalar payload.

    Attributes:
        name: Label printed on the left.
        label: Text printed on the right.
        observed: The original value or observation marker.
        declared: Type and modifiers shown before the binding name.
    """

    name: str
    label: str
    observed: core.Value | java.String
    declared: str = ""

    @property
    def target(self) -> str | None:
        """The object ID when the reference value has a known target."""
        if isinstance(self.observed, core.Reference):
            return self.observed.object_id
        return None


def _text(text: str) -> str:
    """Escapes controls and characters outside the font's ASCII repertoire.

    Args:
        text: A guest label or identifier.

    Returns:
        Single-line text safe to display even for isolated UTF-16 surrogates.
    """
    return json.dumps(text, ensure_ascii=True)[1:-1]


def _type_label(name: str) -> str:
    """Keeps the supported lambda glyph distinct from literal escapes.

    Args:
        name: Java type name as recorded.

    Returns:
        The escaped label with any lambda markers intact.
    """
    return "λ".join(map(_text, name.split("λ")))


def _row(
    name: str,
    observed: core.Value | java.String,
    declaration: java.Declaration | None = None,
) -> _Row:
    """Formats observed Java values without resolving uncertain handles.

    Args:
        name: Binding name or array index.
        observed: Recorded state.
        declaration: Type and modifier evidence, when available.

    Returns:
        The visible label, value and optional arrow destination.

    Raises:
        LayoutError: The value has no Java presentation.
    """
    declared = ""
    if declaration:
        prefix = "final " if declaration.final else ""
        declared = _type_label(prefix + declaration.type_name)
    name = _text(name)
    if isinstance(observed, core.Reference):
        label = "@" + _text(observed.object_id)
    elif isinstance(observed, core.UncertainReference):
        label = "uncertain " + _text(observed.handle)
    elif isinstance(observed, core.Unavailable):
        label = "unavailable"
    elif isinstance(observed, core.Omitted):
        label = "omitted"
        if observed.reason:
            label += " (" + _text(observed.reason) + ")"
    elif isinstance(observed, java.Null):
        label = "null"
    elif isinstance(observed, java.String):
        label = json.dumps(observed.value)
    elif isinstance(observed, java.Primitive):
        if observed.type_name == "char":
            label = "'" + _text(str(observed.value)).replace("'", r"\'") + "'"
        elif observed.type_name in ("float", "double"):
            fmt = ">f" if observed.type_name == "float" else ">d"
            label = str(
                struct.unpack(fmt, bytes.fromhex(str(observed.value)))[0]
            )
        else:
            label = str(observed.value).lower()
    else:
        raise LayoutError("Unsupported Java value")
    return _Row(name, label, observed, declared)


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
        detail: Active call status, collection kind or recorded length.
        rows: Bindings in display order.
        kind: Presentation for a frame, statics or a heap object.
        collection: Collection kind for grouping rows and spacing routes.
        code: Reconstructed method lines, separate from recorded bindings.
        code_height: Space for the method including padding.
        left_px: Left edge.
        top_px: Top edge.
        width: Full card width.
        header: Height reserved for the heading.
        cell: Width of one value box.
        inset: Space beside the value boxes for downward turns.
        is_split: Put a type above its field name in narrow cards.
        height: Full card height.
        pitch: Vertical space per binding.
    """

    title: str
    detail: str
    rows: list[_Row]
    kind: str = "object"
    left_px: int = 0
    top_px: int = 0
    width: int = 0
    header: int = 30
    cell: int = 48
    is_split: bool = False
    inset: int = 0
    code: tuple[str, ...] = ()
    collection: str | None = None

    @property
    def code_height(self) -> int:
        """Space occupied by reconstructed code below any captured fields."""
        return 18 * len(self.code) + 14 if self.code else 0

    def paint_code(
        self, canvas: _svg.Canvas, code_x: int, code_y: int, width: int
    ) -> None:
        """Draws the method without introducing value boxes or references.

        Args:
            canvas: Drawing surface.
            code_x: Left edge of the object.
            code_y: Top of the code block.
            width: Width of the object.
        """
        if self.rows:
            canvas.path(f"M{code_x + 1} {code_y}h{width - 2}", canvas.edge, 0.6)
        for i, line in enumerate(self.code):
            canvas.text(code_x + 10, code_y + 20 + 18 * i, line)

    @property
    def pitch(self) -> int:
        """Height of a binding, including spacing."""
        return 44 if self.is_split else 34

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
        return self.header + self.pitch * count + 6 + self.code_height

    def measure(self, font: ImageFont.FreeTypeFont, is_narrow: bool) -> None:
        """Fits names and values using the actual bundled font.

        Args:
            font: Measurement font at 14 px.
            is_narrow: Allow length or declaration wrapping.

        Raises:
            LayoutError: A single label exceeds drawing limits.
        """

        def width(
            text: str, size: int = 14, *, has_target: bool = False
        ) -> int:
            """Measures a label before adding its padding.

            Args:
                text: Escaped text.
                size: Intended text size.
                has_target: Measure the full ID before scaling to display size.

            Returns:
                Rounded up width in pixels.

            Raises:
                LayoutError: The text exceeds the label limit.
            """
            if len(text) > 4096:
                raise LayoutError("Label too long to draw")
            metrics = _id_font() if has_target else font
            return math.ceil(metrics.getlength(text) * size / metrics.size)

        title = width(self.title) + 20
        self.width = title
        if self.detail:
            detail = width(self.detail, 12) + 8
            if is_narrow and self.detail.startswith("(length"):
                self.header = 47
                self.width = max(title, detail + 12)
            else:
                self.width += detail
        self.cell = max(
            48,
            max(
                (
                    width(r.label, has_target=r.target is not None)
                    + (26 if r.target is not None else 14)
                    for r in self.rows
                ),
                default=0,
            ),
        )
        if self.kind == "array":
            if is_narrow:
                self.cell = max(
                    (
                        width(r.label, has_target=r.target is not None)
                        + (21 if r.target is not None else 8)
                        for r in self.rows
                    ),
                    default=0,
                )
            self.cell = max(
                self.cell,
                max((width(r.name, 12) + 6 for r in self.rows), default=0),
            )
            self.width = max(self.width, (self.cell + 4) * len(self.rows) + 12)
        elif self.kind == "string":
            self.width = max(self.width, self.cell + 12, 102)
        else:
            self.is_split = is_narrow and any(r.declared for r in self.rows)
            for display_row in self.rows:
                typ = width(display_row.declared, 12)
                name = width(display_row.name)
                label = (
                    max(typ, name)
                    if self.is_split
                    else typ + name + (10 if typ else 0)
                )
                self.width = max(
                    self.width,
                    label + self.cell + (22 if self.is_split else 30),
                )
            self.width = max(self.width, 131 if is_narrow else 184)
        for line in self.code:
            self.width = max(self.width, width(line) + 20)

    def describe(self) -> str:
        """Describes stored values and the IDs of objects they refer to.

        Returns:
            The card's text alternative in logical reading order.
        """
        entries = [f"{self.title} {self.detail}".rstrip()]
        for row in self.rows:
            name = f"{row.declared} {row.name}".strip()
            if self.kind in ("array", "outer"):
                name = f"Component {name}"
            if isinstance(row.observed, core.Reference | java.Null):
                if (
                    not self.collection
                    and self.kind not in ("array", "outer")
                    and row.name != "this"
                ):
                    name = f"Reference variable {name}"
                if isinstance(row.observed, java.Null):
                    entries.append(f"{name} is null and refers to no object")
                else:
                    target = _text(row.observed.object_id)
                    if self.collection or row.name == "this":
                        entries.append(
                            f"{name} refers to the object with ID {target}"
                        )
                    else:
                        entries.append(
                            f"{name} stores a reference value "
                            f"for the object with ID {target}"
                        )
            elif isinstance(
                row.observed,
                core.Omitted | core.Unavailable | core.UncertainReference,
            ):
                entries.append(f"{name} observation: {row.label}")
            else:
                entries.append(
                    f"{name} stores {row.label}" if name else row.label
                )
        if self.code:
            entries.append("Reconstructed method " + "\n".join(self.code))
        return ". ".join(entries) + "."

    def paint(self, canvas: _svg.Canvas) -> list[tuple[int, int, str]]:
        """Draws the card and collects origins for the routing pass.

        Args:
            canvas: Drawing surface.

        Returns:
            Dot coordinates and destinations in binding order.
        """
        card_x, card_y, card_width = self.left_px, self.top_px, self.width
        if self.kind == "frame":
            canvas.rect(card_x, card_y, card_width, self.height, canvas.frame)
            canvas.path(
                f"M{card_x} {card_y + self.height}V{card_y}"
                f"H{card_x + card_width}V{card_y + self.height}",
                canvas.edge,
            )
        else:
            canvas.rect(
                card_x,
                card_y,
                card_width,
                self.height,
                canvas.card,
                canvas.edge,
                4,
            )
            if self.rows or self.code:
                canvas.path(
                    f"M{card_x + 1} {card_y + self.header}h{card_width - 2}",
                    canvas.edge,
                    0.6,
                )
        if self.code:
            self.paint_code(
                canvas,
                card_x,
                card_y + self.header + self.pitch * len(self.rows),
                card_width,
            )
        canvas.text(card_x + 10, card_y + 20, self.title, is_bold=True)
        if self.detail:
            if self.header > 30:
                canvas.text(
                    card_x + 10,
                    card_y + 38,
                    self.detail,
                    12,
                    color=canvas.muted,
                )
            else:
                canvas.text(
                    card_x + card_width - 10,
                    card_y + 20,
                    self.detail,
                    12,
                    color=canvas.muted,
                    is_end_aligned=True,
                )
        dots = []
        for row_index, row in enumerate(self.rows):
            mid = card_y + self.header + 20 + row_index * self.pitch
            if self.collection == "map" and row_index and row_index % 2 == 0:
                canvas.path(
                    f"M{card_x + 8} {mid - self.pitch // 2}h{card_width - 16}",
                    canvas.edge,
                    0.6,
                )
            cell_x = card_x + card_width - self.cell - 10 - self.inset
            cell_width = self.cell
            if self.kind == "array":
                # Round each boundary to distribute spare pixels.
                pitch = (card_width - 12) / len(self.rows)
                cell_x = card_x + 8 + round(row_index * pitch)
                cell_width = (
                    round((row_index + 1) * pitch)
                    - round(row_index * pitch)
                    - 4
                )
                mid = card_y + self.header + 38
                canvas.text(
                    cell_x + cell_width // 2,
                    mid - 18,
                    row.name,
                    12,
                    is_centered=True,
                    color=canvas.muted,
                )
            elif self.kind == "string":
                cell_x = card_x + 6
                cell_width = card_width - 12
            elif self.is_split:
                canvas.text(
                    card_x + 10, mid - 3, row.declared, 12, color=canvas.muted
                )
                canvas.text(card_x + 10, mid + 13, row.name)
            else:
                if row.declared:
                    canvas.text(
                        card_x + 10,
                        mid + 5,
                        row.declared,
                        12,
                        color=canvas.muted,
                    )
                canvas.text(
                    cell_x - 10,
                    mid + 5,
                    row.name,
                    12 if self.kind == "outer" else 14,
                    is_end_aligned=True,
                )
            has_target = row.target is not None
            canvas.rect(
                cell_x,
                mid - 13,
                cell_width,
                26,
                canvas.cell,
                canvas.blue if has_target else canvas.edge,
                3,
            )
            if self.kind == "array":
                canvas.text(
                    cell_x + (cell_width - (12 if has_target else 0)) // 2,
                    mid + 5,
                    row.label,
                    is_centered=True,
                )
            else:
                canvas.text(cell_x + 7, mid + 5, row.label)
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
    key, object_state = next(iter(first.objects.items()))
    return (
        key
        if object_state.type_name == "String[]" and object_state.contents == ()
        else None
    )


def _stack(snapshot: core.Snapshot) -> list[_Card]:
    """Creates static and method cards in display order.

    Args:
        snapshot: Observed program state.

    Returns:
        Statics followed by calls, newest first per thread.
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
        for frame_index, frame in enumerate(reversed(thread.frames)):
            title = frame.method
            if len(snapshot.threads) > 1:
                title = thread.id + " / " + title
            if frame.line is not None:
                title += f":{frame.line}"
            status = (
                ("waiting" if frame_index else "active")
                if len(thread.frames) > 1
                else ""
            )
            stack.append(
                _Card(
                    _text(title),
                    status,
                    _fields(frame.locals, frame.declarations),
                    "frame",
                )
            )
    return stack


def _stack_space(
    trace: core.Trace,
    step: int,
    width: int,
    height: int,
    inset: int,
    font: ImageFont.FreeTypeFont,
) -> tuple[int, int]:
    """Reserves room above a caller while its heap membership stays fixed.

    Args:
        trace: Observations in execution order.
        step: Selected one-based position.
        width: Current stack width.
        height: Current frame extent including inter-frame gaps.
        inset: Caller routing allowance.
        font: Font used for the selected frame.

    Returns:
        Common width and frame extent for this run of related snapshots.
    """
    current = trace.steps[step - 1]
    if (
        len(current.threads) != 1
        or not current.threads[0].frames
        or not current.objects
    ):
        return width, height
    caller = current.threads[0].frames[0].id
    for direction in (-1, 1):
        index = step - 1 + direction
        while 0 <= index < len(trace.steps):
            other = trace.steps[index]
            if (
                len(other.threads) != 1
                or not other.threads[0].frames
                or other.threads[0].frames[0].id != caller
                or other.objects.keys() != current.objects.keys()
                or other.statics.keys() != current.statics.keys()
            ):
                break
            frames = _stack(other)[int(bool(other.statics)) :]
            frames[-1].inset = inset
            try:
                for card in frames:
                    card.measure(font, False)
            except LayoutError:
                break
            span = max(c.width + c.inset for c in frames)
            extent = sum(c.height + 14 for c in frames)
            # Bound the space left empty by a large neighboring call.
            if span > max(width, 640) or extent > max(height, 640):
                break
            width = max(width, span)
            height = max(height, extent)
            index += direction
    return width, height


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
    stack = _stack(snapshot)
    heap = {}
    for key, object_state in snapshot.objects.items():
        contents = object_state.contents
        title = _type_label(object_state.type_name) + "@" + _text(key)
        kind = "object"
        detail = ""
        collection = None
        code = ()
        if object_state.lambda_method is not None:
            kind = "lambda"
            rows = (
                _fields(contents, object_state.declarations)
                if isinstance(contents, Mapping)
                else []
            )
            code = tuple(
                "".join(ch if " " <= ch <= "~" else _text(ch) for ch in line)
                for line in object_state.lambda_method.sam.expandtabs(
                    4
                ).splitlines()
            )
        elif isinstance(contents, Mapping):
            rows = _fields(contents, object_state.declarations)
        elif isinstance(contents, tuple):
            rows = [_row(str(i), v) for i, v in enumerate(contents)]
            detail = f"(length {len(contents)})"
            kind = (
                "outer" if object_state.type_name.endswith("[][]") else "array"
            )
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
        elif isinstance(contents, java.Set):
            collection = "set"
            rows = [
                _row(f"element {i}", element)
                for i, element in enumerate(contents.elements, 1)
            ]
        elif isinstance(contents, java.Map):
            collection = "map"
            rows = []
            for i, (map_key, mapped_slot) in enumerate(contents.entries, 1):
                rows.append(_row(f"key {i}", map_key))
                rows.append(_row(f"value {i}", mapped_slot))
        else:
            raise LayoutError("Unsupported Java object")
        heap[key] = _Card(
            title,
            f"({collection})" if collection else detail,
            rows,
            kind,
            code=code,
            collection=collection,
        )
    ordered: dict[str, _Card] = {}
    # Keep the caller’s roots first when a new frame borrows a reference.
    pending = [r.target for card in stack for r in reversed(card.rows)]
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


def _targets(card: _Card) -> list[str]:
    """Lists outgoing references in display order.

    Args:
        card: Measured or unmeasured component.

    Returns:
        Object IDs, including repeated references.
    """
    return [r.target for r in card.rows if r.target is not None]


def _place_arrays(
    heap: dict[str, _Card],
    stack: list[_Card],
    font: ImageFont.FreeTypeFont,
    top: int,
    left: int,
) -> tuple[int, int, dict[str, int]] | None:
    """Packs a forest of arrays with sibling rows before shared records.

    Args:
        heap: Visible objects, positioned in place on success.
        stack: Positioned frames and static fields.
        font: Font used for measurement.
        top: First available heap coordinate.
        left: Horizontal origin of the heap.

    Returns:
        Width, bottom and record lanes.
        Returns None for graphs requiring general routing.
    """
    refs = [k for c in stack for k in _targets(c)]
    roots = list(
        dict.fromkeys(
            k
            for c in reversed(stack)
            for k in _targets(c)
            if heap[k].kind in ("outer", "array")
        )
    )
    if not roots:
        return None
    rows = [
        k
        for root in roots
        if heap[root].kind == "outer"
        for k in _targets(heap[root])
    ]
    if (
        len(set(rows)) != len(rows)
        or set(rows).intersection(roots)
        or any(heap[k].kind != "array" for k in rows)
    ):
        return None
    arrays = rows + [k for k in roots if heap[k].kind == "array"]
    records = list(
        dict.fromkeys(k for row in arrays for k in _targets(heap[row]))
    )
    if not rows and not records:
        return None
    if set(refs) - set(roots) - set(records) or any(
        heap[k].kind != "object" for k in records
    ):
        return None
    strings = [k for record in records for k in _targets(heap[record])]
    if (
        any(heap[k].kind != "string" for k in strings)
        or len(set(strings)) != len(strings)
        or len(heap) != len(roots) + len(rows) + len(records) + len(strings)
    ):
        return None

    for card in heap.values():
        card.measure(font, True)
        if card.kind == "outer":
            index_width = math.ceil(font.getlength(str(len(card.rows))))
            card.width = max(
                114,
                math.ceil(font.getlength(card.title)) + 20,
                card.cell + index_width + 30,
                math.ceil(font.getlength(card.detail) * 12 / 14) + 20,
            )
    card_y = top
    width = 184
    for key in roots:
        root = heap[key]
        root.left_px, root.top_px = left, card_y
        right = root.left_px + root.width
        if root.kind == "array":
            root.width = max(root.width, 234)
            right = root.left_px + root.width
        end = root.top_px + root.height
        if root.kind == "array":
            end += 8 * len(_targets(root))
        if root.kind == "outer":
            children = [heap[k] for k in _targets(root)]
            minimum = 108
            column = max([minimum, *(c.width for c in children)])
            row_y = root.top_px
            for child in children:
                child.width = column
                child.left_px = right + 18
                child.top_px = row_y
                row_y += child.height + 14 + 8 * len(_targets(child))
            if children:
                end = max(end, row_y - 14)
                right = max(right, children[0].left_px + column)
        width = max(width, right - left)
        card_y = end + 30
    lanes = {}
    for key in records:
        target_card = heap[key]
        target_card.left_px, target_card.top_px = left, card_y
        end = card_y + target_card.height
        child_y = card_y
        for target in _targets(target_card):
            child = heap[target]
            child.left_px, child.top_px = left + target_card.width + 17, child_y
            child_y += child.height + 10
            end = max(end, child_y - 10)
            width = max(width, child.left_px + child.width - left)
        width = max(width, target_card.width)
        card_y = end + 30
    for i, key in enumerate(records):
        lanes[key] = left + width + 8 + 7 * i
    width += 7 * len(lanes) + 1
    return width, card_y - 30, lanes


def _place_heap(
    heap: dict[str, _Card],
    stack: list[_Card],
    font: ImageFont.FreeTypeFont,
    top: int,
    left: int,
) -> tuple[int, int, dict[str, int]]:
    """Places singly owned strings beside records and reserves route lanes.

    Args:
        heap: Measured objects in reading order.
        stack: Static and frame cards.
        font: Font for measuring the optional narrow rows.
        top: Space above the first object.
        left: Left edge of the primary column.

    Returns:
        Width, bottom coordinate and right-hand lanes by target.
    """
    incoming = collections.Counter(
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
    if (
        len(heap) - len(leaves) < 2
        or not roots
        or not stack[-1].inset
        or (
            len(set(roots)) > 1
            and any(k not in leaves for c in heap.values() for k in _targets(c))
        )
    ):
        leaves.clear()
    keys = [k for k in heap if k not in leaves]
    primary = [heap[k] for k in keys]
    if leaves:
        for card in heap.values():
            card.measure(font, True)
    if not leaves:
        for card, following in zip(primary, keys[1:], strict=False):
            if card.kind == "object" and [
                r.target for r in card.rows if r.target is not None
            ] == [following]:
                card.inset = 48
    minimum = 131 if leaves else 262
    span = max([minimum, *(c.width + c.inset for c in primary)])
    side = max((heap[k].width for k in leaves), default=0)
    lanes: dict[str, int] = {}
    card_y = top
    for index, card in enumerate(primary):
        card.left_px, card.top_px, card.width = left, card_y, span
        bottom = card_y + card.height
        next_y = card_y
        for row_index, row in enumerate(card.rows):
            key = row.target
            if key is None:
                continue
            if key in leaves:
                child = heap[key]
                child.top_px = max(
                    next_y,
                    card_y
                    + card.header
                    + 20
                    + row_index * card.pitch
                    - child.height // 2,
                )
                next_y = child.top_px + child.height + 10
                bottom = max(bottom, next_y - 10)
            elif not (
                card.kind == "object"
                and (card.inset or row_index == len(card.rows) - 1)
                and index + 1 < len(keys)
                and key == keys[index + 1]
            ):
                lanes.setdefault(key, left + span + 16 + 12 * len(lanes))
        card_y = bottom + 24
        if card.kind == "array":
            card_y += 10 * sum(r.target is not None for r in card.rows)
    gap = 17 + 12 * len(lanes)
    for k in leaves:
        heap[k].left_px, heap[k].width = left + span + gap, side
    width = span + (gap + side if leaves else gap if lanes else 0)
    return width, max(top + 30, card_y - 24), lanes


def _bounds_notice(trace: core.Trace) -> list[str]:
    """Explains a terminal Java diagnostic corroborated by the final frame.

    Args:
        trace: Recording with at least one committed snapshot.

    Returns:
        Short visible lines, or none if the evidence is ambiguous.
    """
    error = "java.lang.ArrayIndexOutOfBoundsException"
    threads = trace.steps[-1].threads
    if (
        trace.guest_outcome.exception_type != error
        or trace.stop_reason
        or trace.stderr.truncated
        or len(threads) != 1
        or not threads[0].frames
    ):
        return []
    frame = threads[0].frames[-1]
    if not frame.file or not frame.line:
        return []
    lines = trace.output("stderr").splitlines()
    if (
        len(lines) < 2
        or not lines[1].startswith("\tat ")
        or not lines[1].endswith(f".{frame.method}({frame.file}:{frame.line})")
    ):
        return []
    match = re.fullmatch(
        r'Exception in thread "[^"]+" '
        + re.escape(error)
        + r": Index (-?[0-9]{1,10}) out of bounds for length ([0-9]{1,10})",
        lines[0],
    )
    if not match:
        return []
    index, size = map(int, match.groups())
    if 0 <= index < size:
        return []
    return [
        f"Program stopped at line {frame.line}",
        "ArrayIndexOutOfBoundsException",
        f"Index {index} is out of bounds.",
        f"Valid indices are 0-{size - 1}." if size else "The array is empty.",
    ]


def draw_compact(
    snapshot: core.Snapshot,
    step: int,
    theme: str,
    warning: str,
    trace: core.Trace,
) -> str:
    """Draws a compact snapshot with all objects below the stack.

    Args:
        snapshot: Validated Java state.
        step: Displayed step number.
        theme: Validated palette name.
        warning: Optional incomplete-run message.
        trace: Source of adjacent frames, initial state and terminal evidence.

    Returns:
        Standalone SVG markup without the embedded font.

    Raises:
        LayoutError: A value or the drawing exceeds the layout limits.
        OSError: The packaged font cannot be opened.
    """
    stack, heap = _cards(snapshot, _startup_array(trace.steps[0]))
    font = ImageFont.truetype(str(FONT), 14)
    for card in [*stack, *heap.values()]:
        card.measure(font, False)
    statics = stack[0] if snapshot.statics else None
    frames = stack[1:] if statics else stack
    if statics and statics.width > 262:
        statics.measure(font, True)
    if frames and heap:
        last = frames[-1]
        destinations = [r.target for r in last.rows if r.target is not None]
        if destinations and destinations[0] == next(iter(heap)):
            # Linked objects need a turn below the frame.
            root = heap[destinations[0]]
            is_linked = any(
                r.target is not None and heap[r.target].kind != "string"
                for r in root.rows
            )
            last.inset = 20 if is_linked else 58
    frame_width = max([262, *(c.width + c.inset for c in stack)])
    extent = sum(c.height + 14 for c in frames)
    frame_width, reserved = _stack_space(
        trace,
        step,
        frame_width,
        extent,
        frames[-1].inset if frames else 0,
        font,
    )
    stack_ids: dict[str, int] = {}
    for card in reversed(stack):
        for row in card.rows:
            if row.target is not None:
                stack_ids.setdefault(row.target, len(stack_ids))
    notice = _text(warning)
    if len(notice) > 4096:
        raise LayoutError("Warning too long to draw")
    lines = [notice] if notice else []
    if notice:
        lines = textwrap.wrap(notice, width=30, replace_whitespace=False)
    details = _bounds_notice(trace) if warning else []
    if details:
        lines = ["Incomplete run", *details]
    top = 33 + (10 + len(lines) * 20 if lines else 0)
    if statics:
        statics.left_px, statics.top_px, statics.width = (
            _MARGIN,
            top,
            frame_width,
        )
        top += statics.height + 12
    frame_y = top + 32 + reserved - extent
    for card in frames:
        card.left_px, card.top_px, card.width = _MARGIN, frame_y, frame_width
        frame_y += card.height + 14
    bottom = frame_y - 14 if frames else frame_y + 24
    heap_x = _MARGIN
    heap_y = bottom + 46
    packed = _place_arrays(heap, stack, font, heap_y, heap_x)
    if packed:
        heap_w, heap_end, lanes = packed
    else:
        heap_w, heap_end, lanes = _place_heap(heap, stack, font, heap_y, heap_x)
    heap_edge = heap_x + heap_w
    # The heap width includes lanes for references from array components.
    # Stack arrows to other objects must stay outside those lanes.
    outer_edge = max(_MARGIN + frame_width, heap_edge)
    # Packing can move the first referenced object below an array.
    first = next(iter(heap.values()), None)
    direct = (
        first is not None
        and first.top_px == heap_y
        and bool(stack and stack[-1].inset)
    )
    outside = len(stack_ids) - int(direct)
    width = outer_edge + max(_MARGIN, 8 * outside + 4)
    width = max(width, 288)
    for line in lines:
        width = max(width, math.ceil(font.getlength(line)) + 2 * _MARGIN)
    height = max(bottom, heap_end) + _MARGIN
    if width > 16384 or height > 16384 or width * height > 32_000_000:
        raise LayoutError("Memory map exceeds the image size limit")
    title = f"Java memory map, step {step}"
    if warning:
        title += f" — {notice}"
    description = [notice, *details] if notice else []
    if statics:
        description.append(statics.describe())
    description.append("Stack memory.")
    description.extend(c.describe() for c in frames)
    description.append("Heap memory.")
    description.extend(c.describe() for c in heap.values())
    canvas = _svg.Canvas(
        width, height, theme == "dark", title, " ".join(description)
    )
    canvas.text(_MARGIN, 20, f"Step {step}", 12, color=canvas.muted)
    for index, line in enumerate(lines):
        canvas.text(
            _MARGIN, 45 + 20 * index, line, color=canvas.warning, is_bold=True
        )
    for name, region_x, base, span in (
        ("Stack memory", _MARGIN, top, frame_width),
        ("Heap memory", heap_x, heap_y - 32, heap_w),
    ):
        canvas.text(
            region_x + span // 2,
            base + 16,
            name,
            is_bold=True,
            is_centered=True,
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

    paths: dict[str, list[_svg.Arrow]] = {}
    crossing: set[int] = set()
    for card in stack:
        for region_x, mid, key in card.paint(canvas):
            target = heap[key]
            lane = outer_edge + 8 * (stack_ids[key] + 1 - int(direct))
            if target is first and direct:
                right = card.left_px + card.width
                if (
                    heap_w > target.width
                    or frame_width != target.width
                    or stack[-1].inset < 58
                ):
                    entry = heap_x + 68
                    turn = right - 12 if card is stack[-1] else right + 4
                    bends = f"H{turn} V{bottom + 12} H{entry}"
                else:
                    entry = right - 20
                    bends = (
                        f"H{entry}"
                        if card is stack[-1]
                        else f"H{right + 6} V{bottom + 12} H{entry}"
                    )
                arrow = _svg.Arrow(
                    region_x, mid, bends, entry, target.top_px, "top"
                )
                crossing.add(entry)
            elif packed or target.width < heap_w and not lanes:
                if packed and key in lanes:
                    # Share the array components' approach to this object.
                    entry = target.left_px + target.width // 2
                    turn = target.top_px - 12
                else:
                    entry = target.left_px + 55
                    turn = target.top_px - 14
                arrow = _svg.Arrow(
                    region_x,
                    mid,
                    f"H{lane} V{turn} H{entry}",
                    entry,
                    target.top_px,
                    "top",
                )
            else:
                end = target.top_px + 16
                arrow = _svg.Arrow(
                    region_x,
                    mid,
                    f"H{lane} V{end}",
                    target.left_px + target.width,
                    end,
                    "right",
                )
            paths.setdefault(key, []).append(arrow)
    center = heap_x + heap_w // 2
    for start, end in ((_MARGIN, center - 56), (center + 56, heap_edge)):
        canvas.divider(heap_y - 21, start, end, crossing, is_vertical=False)
    _connect_heap(canvas, heap, lanes, paths, bool(packed), first)
    canvas.arrows(paths, is_wide=any(card.collection for card in heap.values()))
    return ElementTree.tostring(canvas.root, encoding="unicode")


def _connect_heap(
    canvas: _svg.Canvas,
    heap: dict[str, _Card],
    lanes: dict[str, int],
    paths: dict[str, list[_svg.Arrow]],
    is_packed: bool,
    first: _Card | None,
) -> None:
    """Draws objects and appends their outgoing routes to the stack paths.

    Args:
        canvas: Drawing surface.
        heap: Objects at their final positions.
        lanes: Outside track coordinates by destination.
        paths: Routes grouped by target for a shared arrowhead.
        is_packed: Whether array rows sit together beside their parent.
        first: First visible object in the heap.
    """
    for card in heap.values():
        origins = card.paint(canvas)
        destinations = collections.Counter(key for _, _, key in origins)
        for origin_index, (origin_x, mid, key) in enumerate(origins):
            target = heap[key]
            if is_packed and card.kind == "array":
                lane = lanes[key]
                if (
                    card.top_px + card.height
                    < target.top_px
                    <= card.top_px + card.height + 30 + 8 * len(origins)
                    and target.left_px + 10
                    <= origin_x
                    <= target.left_px + target.width - 10
                    and destinations[key] == 1
                    and card is first
                ):
                    arrow = _svg.Arrow(
                        origin_x, mid, "", origin_x, target.top_px, "top"
                    )
                else:
                    entry = target.left_px + target.width // 2
                    turn = card.top_px + card.height + 8 + origin_index * 8
                    arrow = _svg.Arrow(
                        origin_x,
                        mid,
                        f"V{turn} H{lane} V{target.top_px - 12} H{entry}",
                        entry,
                        target.top_px,
                        "top",
                    )
            elif (
                is_packed
                and card.kind == "outer"
                and target.left_px == card.left_px
            ):
                lane = (
                    card.left_px
                    + max(target.width, card.width)
                    + 12
                    + origin_index * 10
                )
                end = target.top_px + target.height // 2
                arrow = _svg.Arrow(
                    origin_x,
                    mid,
                    f"H{lane} V{end}",
                    target.left_px + target.width,
                    end,
                    "right",
                )
            elif target.left_px > card.left_px:
                end = min(
                    max(mid, target.top_px + 12),
                    target.top_px + target.height - 12,
                )
                bends = f"H{target.left_px - 14} V{end}"
                arrow = _svg.Arrow(
                    origin_x, mid, bends, target.left_px, end, "left"
                )
            elif key not in lanes:
                entry = (
                    card.left_px + card.width - 30 if card.inset else origin_x
                )
                arrow = _svg.Arrow(
                    origin_x, mid, f"H{entry}", entry, target.top_px, "top"
                )
            else:
                lane = lanes[key]
                bends = f"H{lane}"
                if card.kind == "array":
                    bends = (
                        f"V{card.top_px + card.height + 10 + origin_index * 10}"
                        f" H{lane}"
                    )
                end = target.top_px + 16
                arrow = _svg.Arrow(
                    origin_x,
                    mid,
                    f"{bends} V{end}",
                    target.left_px + target.width,
                    end,
                    "right",
                )
            paths.setdefault(key, []).append(arrow)
