"""Pure typography-driven box measurement, column budgets, and local ports.

Translates ``PreparedStep`` IR objects into ``MeasuredDiagram`` geometry with
finalized box sizes, equalized value-box widths, cross-step reserved stack
column widths, and local departure ports. Every ``LayoutAlgorithm`` adapter
consumes the same ``MeasuredDiagram`` IR.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pycodevis import fonts, model, themes

type PaintRole = Literal[
    "canvas",
    "stack",
    "activeStack",
    "object",
    "value",
    "text",
    "muted",
    "border",
    "arrow",
    "inactiveArrow",
    "special",
]

SOURCE_INSET = 8.0
COMPACT_ARROW_GAP = 18.0
VALUE_BOX_PAD_LEFT = 6.0
VALUE_BOX_PAD_RIGHT = 14.0
VALUE_BOX_BORDER_TOTAL = 2.0
VALUE_BOX_MIN_WIDTH = 40.0
EMPTY_HEAP_MIN_WIDTH = 40.0
FRAME_PAD_X = 8.0
FRAME_PAD_Y = 6.0
COL_GAP = 6.0
ROW_GAP = 4.0
HEADER_GAP = 4.0
CELL_PAD_X = 6.0
CELL_PAD_Y = 3.0


@dataclass(frozen=True)
class Point:
    """Immutable 2D point in SVG user units.

    Attributes:
        x: Horizontal coordinate.
        y: Vertical coordinate.
    """

    x: float
    y: float

    def translate(self, dx: float, dy: float) -> Point:
        """Return a translated copy of this point.

        Args:
            dx: Horizontal offset.
            dy: Vertical offset.

        Returns:
            New ``Point(x + dx, y + dy)``.
        """
        return Point(self.x + dx, self.y + dy)


@dataclass(frozen=True)
class Rect:
    """Immutable axis-aligned rectangle in SVG user units.

    Attributes:
        x: Left coordinate.
        y: Top coordinate.
        width: Rectangle width (non-negative).
        height: Rectangle height (non-negative).
    """

    x: float
    y: float
    width: float
    height: float

    @property
    def left(self) -> float:
        """Left edge coordinate."""
        return self.x

    @property
    def top(self) -> float:
        """Top edge coordinate."""
        return self.y

    @property
    def right(self) -> float:
        """Right edge coordinate."""
        return self.x + self.width

    @property
    def bottom(self) -> float:
        """Bottom edge coordinate."""
        return self.y + self.height

    @property
    def cx(self) -> float:
        """Horizontal midpoint."""
        return self.x + self.width / 2.0

    @property
    def cy(self) -> float:
        """Vertical midpoint."""
        return self.y + self.height / 2.0

    def translate(self, dx: float, dy: float) -> Rect:
        """Return a translated copy of this rectangle.

        Args:
            dx: Horizontal offset.
            dy: Vertical offset.

        Returns:
            Translated ``Rect``.
        """
        return Rect(self.x + dx, self.y + dy, self.width, self.height)

    def expand(self, pad: float) -> Rect:
        """Return a rectangle expanded outward by ``pad`` on all sides.

        Args:
            pad: Outward expansion margin in pixels.

        Returns:
            Expanded ``Rect``.
        """
        return Rect(
            self.x - pad,
            self.y - pad,
            self.width + 2.0 * pad,
            self.height + 2.0 * pad,
        )

    def intersects(self, other: Rect, *, eps: float = 0.0) -> bool:
        """Return whether this rectangle overlaps ``other``.

        Args:
            other: Rectangle to test against.
            eps: Optional shrinkage tolerance (positive shrinks interior).

        Returns:
            ``True`` when the two rectangles have positive overlap.
        """
        return (
            self.left + eps < other.right
            and self.right - eps > other.left
            and self.top + eps < other.bottom
            and self.bottom - eps > other.top
        )


@dataclass(frozen=True)
class TextRun:
    """Positioned live ``<text>`` run in local or world SVG coordinates.

    Attributes:
        x: Horizontal start coordinate.
        y: Baseline vertical coordinate.
        text: XML 1.0-safe display text.
        style: Canonical ``FontStyle`` used for measurement and SVG styling.
        role: Semantic paint role for fill color.
        advance_width: Shaped logical advance width in SVG pixels.
        bounds: Bounding rectangle covering the text run.
    """

    x: float
    y: float
    text: str
    style: fonts.FontStyle
    role: PaintRole
    advance_width: float
    bounds: Rect


@dataclass(frozen=True)
class BoxRect:
    """Rectangular visual primitive inside a measured box.

    Attributes:
        rect: Local or world bounding rectangle.
        fill_role: Semantic paint role for fill, or ``None`` for unfilled.
        stroke_role: Semantic paint role for stroke, or ``None`` for none.
        rx: Corner radius in SVG pixels.
        stroke_width: Border stroke width in SVG pixels.
    """

    rect: Rect
    fill_role: PaintRole | None
    stroke_role: PaintRole | None = None
    rx: float = 0.0
    stroke_width: float = 1.0


@dataclass(frozen=True)
class LocalArrow:
    """Short inline horizontal arrow used by ``compact`` string presentation.

    Attributes:
        start: Departure dot center inside the value box.
        tip: Arrowhead tip point adjacent to the string literal.
        role: Semantic paint role (``"arrow"`` or ``"inactiveArrow"``).
    """

    start: Point
    tip: Point
    role: PaintRole


@dataclass(frozen=True)
class PortSpec:
    """Connector departure specification anchored inside a measured box.

    Attributes:
        id: Deterministic unique connector identifier.
        owner_id: Enclosing box ID (``"statics"``, ``"frame:<call_id>"``, or
            ``"heap:<id>"``).
        local_anchor: Departure dot coordinate relative to owner box origin.
        local_source_box: Value-box rectangle relative to owner box origin.
        target_id: Target heap box ID (``"heap:<id>"``).
        is_active: ``True`` for active stack frame and heap-to-heap edges.
        is_stack: ``True`` for statics/stack-originating edges.
    """

    id: str
    owner_id: str
    local_anchor: Point
    local_source_box: Rect
    target_id: str
    is_active: bool
    is_stack: bool


@dataclass(frozen=True)
class MeasuredBox:
    """Fully measured stack, statics, or heap box with local primitives.

    Attributes:
        id: Stable box identifier (``"statics"``, ``"frame:<id>"``, or
            ``"heap:<id>"``).
        kind: Box category (``"statics"``, ``"frame"``, or ``"heap"``).
        width: Total outer box width.
        height: Total outer box height.
        body_rect: Inner attachable table rectangle relative to box origin
            (excludes heap ``typeLabel`` header so arrows attach to the body).
        shapes: Ordered background/border/cell rectangles.
        texts: Ordered text runs.
        local_arrows: Inline compact-string arrows.
        ports: Outgoing global reference ports (empty when
            ``text_memory_labels=True``).
        is_active: ``True`` for highlighted stack frame or heap boxes.
        struct_signature: Structural equivalence key for ``RowPackingLayout``.
    """

    id: str
    kind: Literal["statics", "frame", "heap"]
    width: float
    height: float
    body_rect: Rect
    shapes: tuple[BoxRect, ...]
    texts: tuple[TextRun, ...]
    local_arrows: tuple[LocalArrow, ...]
    ports: tuple[PortSpec, ...]
    is_active: bool
    struct_signature: tuple[Any, ...]


@dataclass(frozen=True)
class MeasureOptions:
    """Measurement options decoupled from layout, routing, and SVG options.

    Attributes:
        include_types: Reserve and render declared type labels.
        text_memory_labels: Show object IDs textually inside value boxes and
            emit zero global connector ports.
    """

    include_types: bool = True
    text_memory_labels: bool = False


@dataclass(frozen=True)
class MeasuredDiagram:
    """Measured single-step diagram ready for any ``LayoutAlgorithm``.

    Attributes:
        step: Source ``PreparedStep`` IR.
        typography: Canonical ``TypographySpec`` used for all measurements.
        stack_boxes: Measured statics and stack-frame boxes (top-to-bottom).
        heap_boxes: Measured heap object boxes in step order.
        connectors: All outgoing global ``PortSpec``s (empty when
            ``text_memory_labels=True``).
        type_col_width: Reserved stack/static declared-type column width.
        name_col_width: Reserved stack/static variable-name column width.
    """

    step: model.PreparedStep
    typography: themes.TypographySpec
    stack_boxes: tuple[MeasuredBox, ...]
    heap_boxes: tuple[MeasuredBox, ...]
    connectors: tuple[PortSpec, ...]
    type_col_width: float
    name_col_width: float


def _text_visual_width(meas: fonts.TextMeasurement) -> float:
    """Return effective horizontal span covering advance and ink overhang."""
    ink_span = meas.ink_right - min(0.0, meas.ink_left)
    return max(meas.advance_width, ink_span)


def _make_text_run(
    x: float,
    box_top: float,
    box_height: float,
    text: str,
    style: fonts.FontStyle,
    role: PaintRole,
    engine: fonts.FontMetricsEngine,
) -> TextRun:
    """Measure ``text`` and vertically center its baseline in ``box_height``.

    Args:
        x: Horizontal start coordinate.
        box_top: Top edge of the vertical container.
        box_height: Height of the vertical container.
        text: XML-safe display text.
        style: Canonical font style.
        role: Semantic paint role.
        engine: Font metrics engine.

    Returns:
        Positioned ``TextRun``.
    """
    meas = engine.measure_text(text, style)
    vm = engine.vertical_metrics(style)
    top_pad = max(0.0, (box_height - vm.line_height) / 2.0)
    baseline_y = box_top + top_pad + vm.ascender + (vm.line_gap / 2.0)
    bounds = Rect(
        x=x + min(0.0, meas.ink_left),
        y=box_top + top_pad,
        width=max(meas.advance_width, meas.ink_right - min(0.0, meas.ink_left)),
        height=vm.line_height,
    )
    return TextRun(
        x=x,
        y=baseline_y,
        text=text,
        style=style,
        role=role,
        advance_width=meas.advance_width,
        bounds=bounds,
    )


def _value_display_and_style(
    value: model.Value,
    typography: themes.TypographySpec,
    *,
    text_memory_labels: bool,
) -> tuple[str, fonts.FontStyle, PaintRole]:
    """Return ``(box_text, style, role)`` rendered inside a value box."""
    if isinstance(value, model.NullValue):
        return (value.display, typography.value_text, "muted")
    if isinstance(
        value,
        (
            model.PrimitiveValue,
            model.CharValue,
            model.SpecialFloatValue,
            model.InlineStringValue,
        ),
    ):
        return (value.display, typography.value_text, "text")
    if isinstance(value, model.CompactStringRef):
        return (value.target_id, typography.object_id, "muted")
    if isinstance(value, model.ObjectRef):
        if text_memory_labels:
            return (f"@{value.target_id}", typography.object_id, "muted")
        return ("", typography.value_text, "text")
    return ("", typography.value_text, "text")


def _value_box_required_width(
    value: model.Value,
    typography: themes.TypographySpec,
    engine: fonts.FontMetricsEngine,
    *,
    text_memory_labels: bool,
) -> float:
    """Compute required ``.value-box`` width including padding and dot inset.

    Args:
        value: Prepared variable/field/element value.
        typography: Active typography specification.
        engine: Font metrics engine.
        text_memory_labels: Whether ``@id`` labels replace connector arrows.

    Returns:
        Required value-box width in SVG user units.
    """
    text, style, _role = _value_display_and_style(
        value,
        typography,
        text_memory_labels=text_memory_labels,
    )
    if not text:
        return VALUE_BOX_MIN_WIDTH
    meas = engine.measure_text(text, style)
    content = math.ceil(_text_visual_width(meas))
    return max(
        VALUE_BOX_MIN_WIDTH,
        float(content)
        + VALUE_BOX_PAD_LEFT
        + VALUE_BOX_PAD_RIGHT
        + VALUE_BOX_BORDER_TOTAL,
    )


def _compact_literal_extra_width(
    value: model.Value,
    typography: themes.TypographySpec,
    engine: fonts.FontMetricsEngine,
    *,
    text_memory_labels: bool,
) -> float:
    """Compute extra width needed to the right of ``.value-box`` for compact.

    Args:
        value: Prepared variable/field/element value.
        typography: Active typography specification.
        engine: Font metrics engine.
        text_memory_labels: Whether inline arrows are suppressed.

    Returns:
        Additional width in SVG user units (``0.0`` unless compact string).
    """
    if not isinstance(value, model.CompactStringRef):
        return 0.0
    meas = engine.measure_text(value.display, typography.value_text)
    gap = COL_GAP if text_memory_labels else COMPACT_ARROW_GAP
    return gap + math.ceil(_text_visual_width(meas))


def _place_value_cell(
    *,
    x: float,
    y: float,
    box_width: float,
    box_height: float,
    value: model.Value,
    owner_id: str,
    port_id: str,
    is_active: bool,
    is_stack: bool,
    options: MeasureOptions,
    typography: themes.TypographySpec,
    engine: fonts.FontMetricsEngine,
    shapes: list[BoxRect],
    texts: list[TextRun],
    local_arrows: list[LocalArrow],
    ports: list[PortSpec],
) -> None:
    """Emit `.value-box` shape, text, compact arrow, and optional port."""
    vbox = Rect(x=x, y=y, width=box_width, height=box_height)
    shapes.append(
        BoxRect(rect=vbox, fill_role="value", stroke_role="border", rx=3.0)
    )
    box_text, box_style, box_role = _value_display_and_style(
        value,
        typography,
        text_memory_labels=options.text_memory_labels,
    )
    if box_text:
        texts.append(
            _make_text_run(
                x=x + VALUE_BOX_PAD_LEFT,
                box_top=y,
                box_height=box_height,
                text=box_text,
                style=box_style,
                role=box_role,
                engine=engine,
            )
        )

    if isinstance(value, model.CompactStringRef):
        arrow_role: PaintRole = "arrow" if is_active else "inactiveArrow"
        if not options.text_memory_labels:
            local_arrows.append(
                LocalArrow(
                    start=Point(vbox.right - SOURCE_INSET, vbox.cy),
                    tip=Point(vbox.right + COMPACT_ARROW_GAP - 3.0, vbox.cy),
                    role=arrow_role,
                )
            )
            lit_x = vbox.right + COMPACT_ARROW_GAP
        else:
            lit_x = vbox.right + COL_GAP
        texts.append(
            _make_text_run(
                x=lit_x,
                box_top=y,
                box_height=box_height,
                text=value.display,
                style=typography.value_text,
                role="text",
                engine=engine,
            )
        )
    elif isinstance(value, model.ObjectRef) and not options.text_memory_labels:
        ports.append(
            PortSpec(
                id=port_id,
                owner_id=owner_id,
                local_anchor=Point(vbox.right - SOURCE_INSET, vbox.cy),
                local_source_box=vbox,
                target_id=f"heap:{value.target_id}",
                is_active=is_active,
                is_stack=is_stack,
            )
        )


def _measure_var_table_box(
    *,
    box_id: str,
    kind: Literal["statics", "frame"],
    header: str,
    variables: tuple[model.Variable, ...],
    is_active: bool,
    type_col_width: float,
    name_col_width: float,
    options: MeasureOptions,
    typography: themes.TypographySpec,
    engine: fonts.FontMetricsEngine,
) -> MeasuredBox:
    """Measure a static-fields or stack-frame box with aligned columns.

    Args:
        box_id: Stable box identifier.
        kind: Box kind (``"statics"`` or ``"frame"``).
        header: Header label text.
        variables: Ordered variables in the table.
        is_active: Whether this box is highlighted.
        type_col_width: Reserved declared-type column width.
        name_col_width: Reserved variable-name column width.
        options: Measurement options.
        typography: Active typography specification.
        engine: Font metrics engine.

    Returns:
        Measured stack or statics ``MeasuredBox``.
    """
    header_style = (
        typography.section_header
        if kind == "statics"
        else typography.frame_header
    )
    header_vm = engine.vertical_metrics(header_style)
    header_meas = engine.measure_text(header, header_style)
    header_height = math.ceil(header_vm.line_height) + 4.0

    val_vm = engine.vertical_metrics(typography.value_text)
    var_vm = engine.vertical_metrics(typography.var_name)
    vbox_height = max(19.0, math.ceil(val_vm.line_height) + 4.0)
    row_height = max(vbox_height, math.ceil(var_vm.line_height) + 2.0)

    eq_val_width = (
        max(
            _value_box_required_width(
                v.value,
                typography,
                engine,
                text_memory_labels=options.text_memory_labels,
            )
            for v in variables
        )
        if variables
        else VALUE_BOX_MIN_WIDTH
    )
    max_compact_extra = (
        max(
            _compact_literal_extra_width(
                v.value,
                typography,
                engine,
                text_memory_labels=options.text_memory_labels,
            )
            for v in variables
        )
        if variables
        else 0.0
    )

    type_part = (
        type_col_width + COL_GAP
        if options.include_types and type_col_width > 0.0
        else 0.0
    )
    label_total = type_part + name_col_width
    row_content_width = (
        label_total + COL_GAP + eq_val_width + max_compact_extra
        if variables
        else 0.0
    )
    inner_width = max(
        math.ceil(_text_visual_width(header_meas)),
        row_content_width,
        96.0,
    )
    total_width = inner_width + 2.0 * FRAME_PAD_X
    rows_height = (
        len(variables) * row_height + max(0, len(variables) - 1) * ROW_GAP
    )
    total_height = (
        FRAME_PAD_Y
        + header_height
        + (HEADER_GAP + rows_height if variables else 0.0)
        + FRAME_PAD_Y
    )

    fill_role: PaintRole = "activeStack" if is_active else "stack"
    outer = Rect(0.0, 0.0, total_width, total_height)
    shapes: list[BoxRect] = [
        BoxRect(
            rect=outer,
            fill_role=fill_role,
            stroke_role="border",
            rx=4.0,
        )
    ]
    texts: list[TextRun] = [
        _make_text_run(
            x=FRAME_PAD_X,
            box_top=FRAME_PAD_Y,
            box_height=header_height,
            text=header,
            style=header_style,
            role="text",
            engine=engine,
        )
    ]
    local_arrows: list[LocalArrow] = []
    ports: list[PortSpec] = []

    cur_y = FRAME_PAD_Y + header_height + HEADER_GAP
    val_x = FRAME_PAD_X + label_total + COL_GAP
    for idx, var in enumerate(variables):
        is_return = var.name == "__return__"
        is_this = var.name == "this"
        display_name = "Return value" if is_return else var.name
        name_role: PaintRole = "special" if (is_return or is_this) else "text"

        if (
            options.include_types
            and not is_return
            and var.type_name
            and type_col_width > 0.0
        ):
            texts.append(
                _make_text_run(
                    x=FRAME_PAD_X,
                    box_top=cur_y,
                    box_height=row_height,
                    text=var.type_name,
                    style=typography.type_label,
                    role="muted",
                    engine=engine,
                )
            )

        name_meas = engine.measure_text(display_name, typography.var_name)
        name_x = (
            FRAME_PAD_X + label_total - math.ceil(_text_visual_width(name_meas))
        )
        texts.append(
            _make_text_run(
                x=max(FRAME_PAD_X, name_x),
                box_top=cur_y,
                box_height=row_height,
                text=display_name,
                style=typography.var_name,
                role=name_role,
                engine=engine,
            )
        )

        vbox_y = cur_y + (row_height - vbox_height) / 2.0
        _place_value_cell(
            x=val_x,
            y=vbox_y,
            box_width=eq_val_width,
            box_height=vbox_height,
            value=var.value,
            owner_id=box_id,
            port_id=f"{box_id}:var:{idx}:{var.name}",
            is_active=is_active,
            is_stack=True,
            options=options,
            typography=typography,
            engine=engine,
            shapes=shapes,
            texts=texts,
            local_arrows=local_arrows,
            ports=ports,
        )
        cur_y += row_height + ROW_GAP

    return MeasuredBox(
        id=box_id,
        kind=kind,
        width=total_width,
        height=total_height,
        body_rect=outer,
        shapes=tuple(shapes),
        texts=tuple(texts),
        local_arrows=tuple(local_arrows),
        ports=tuple(ports),
        is_active=is_active,
        struct_signature=(kind,),
    )


def _heap_header_text(obj: model.HeapObject) -> str:
    """Build the heap object header label (``Type@id`` + optional length).

    Args:
        obj: Prepared heap object.

    Returns:
        Formatted header text.
    """
    if isinstance(obj, model.StringObject):
        return f"{obj.type_name}@{obj.id} (length {obj.utf16_len})"
    if isinstance(obj, model.ArrayObject):
        return f"{obj.type_name}@{obj.id} (length {len(obj.elements)})"
    if isinstance(obj, model.CollectionObject):
        return f"{obj.type_name}@{obj.id} (size {len(obj.elements)})"
    if isinstance(obj, model.MapObject):
        return f"{obj.type_name}@{obj.id} (size {len(obj.entries)})"
    return f"{obj.type_name}@{obj.id}"


def _struct_signature(obj: model.HeapObject) -> tuple[Any, ...]:
    """Compute structural equivalence signature for ``RowPackingLayout``.

    Args:
        obj: Prepared heap object.

    Returns:
        Hashable structural equivalence tuple.
    """
    if isinstance(obj, model.InstanceObject):
        return ("instance", tuple(f.name for f in obj.fields))
    if isinstance(obj, model.MapObject):
        return ("map", len(obj.entries))
    if isinstance(obj, model.ArrayObject):
        return ("array", obj.orientation, len(obj.elements))
    if isinstance(obj, model.CollectionObject):
        return ("collection", len(obj.elements))
    if isinstance(obj, model.StringObject):
        return ("string",)
    if isinstance(obj, model.BoxObject):
        return ("box", obj.type_name)
    return ("fallback", obj.kind)


def _measure_heap_object(
    obj: model.HeapObject,
    options: MeasureOptions,
    typography: themes.TypographySpec,
    engine: fonts.FontMetricsEngine,
) -> MeasuredBox:
    """Measure one heap object box with inner ``body_rect`` and local ports.

    Args:
        obj: Prepared heap object.
        options: Measurement options.
        typography: Active typography specification.
        engine: Font metrics engine.

    Returns:
        Measured heap ``MeasuredBox``.
    """
    box_id = f"heap:{obj.id}"
    header_text = _heap_header_text(obj)
    hdr_vm = engine.vertical_metrics(typography.heap_header)
    hdr_meas = engine.measure_text(header_text, typography.heap_header)
    hdr_height = math.ceil(hdr_vm.line_height) + 2.0
    body_top = hdr_height + 2.0

    val_vm = engine.vertical_metrics(typography.value_text)
    var_vm = engine.vertical_metrics(typography.var_name)
    vbox_height = max(19.0, math.ceil(val_vm.line_height) + 4.0)
    row_height = max(vbox_height, math.ceil(var_vm.line_height) + 2.0)
    empty_min_h = max(24.0, vbox_height + 5.0)

    shapes: list[BoxRect] = []
    texts: list[TextRun] = [
        _make_text_run(
            x=0.0,
            box_top=0.0,
            box_height=hdr_height,
            text=header_text,
            style=typography.heap_header,
            role="muted",
            engine=engine,
        )
    ]
    local_arrows: list[LocalArrow] = []
    ports: list[PortSpec] = []

    if isinstance(obj, model.StringObject):
        lit_meas = engine.measure_text(obj.display, typography.value_text)
        body_w = max(
            EMPTY_HEAP_MIN_WIDTH,
            math.ceil(_text_visual_width(lit_meas)) + 2.0 * CELL_PAD_X + 4.0,
        )
        body_h = max(empty_min_h, vbox_height + 2.0 * CELL_PAD_Y)
        body_rect = Rect(0.0, body_top, body_w, body_h)
        shapes.append(
            BoxRect(
                rect=body_rect, fill_role="value", stroke_role="border", rx=3.0
            )
        )
        texts.append(
            _make_text_run(
                x=CELL_PAD_X + 2.0,
                box_top=body_top,
                box_height=body_h,
                text=obj.display,
                style=typography.value_text,
                role="text",
                engine=engine,
            )
        )

    elif isinstance(obj, model.BoxObject):
        req_w = _value_box_required_width(
            obj.value,
            typography,
            engine,
            text_memory_labels=options.text_memory_labels,
        )
        body_w = req_w + 2.0 * CELL_PAD_X
        body_h = vbox_height + 2.0 * CELL_PAD_Y
        body_rect = Rect(0.0, body_top, body_w, body_h)
        shapes.append(
            BoxRect(
                rect=body_rect, fill_role="object", stroke_role="border", rx=3.0
            )
        )
        _place_value_cell(
            x=CELL_PAD_X,
            y=body_top + CELL_PAD_Y,
            box_width=req_w,
            box_height=vbox_height,
            value=obj.value,
            owner_id=box_id,
            port_id=f"{box_id}:box",
            is_active=True,
            is_stack=False,
            options=options,
            typography=typography,
            engine=engine,
            shapes=shapes,
            texts=texts,
            local_arrows=local_arrows,
            ports=ports,
        )

    elif isinstance(obj, (model.ArrayObject, model.CollectionObject)):
        elements = obj.elements
        vertical = (
            isinstance(obj, model.ArrayObject) and obj.orientation == "vertical"
        )
        if not elements:
            body_rect = Rect(0.0, body_top, EMPTY_HEAP_MIN_WIDTH, empty_min_h)
            shapes.append(
                BoxRect(
                    rect=body_rect,
                    fill_role="object",
                    stroke_role="border",
                    rx=3.0,
                )
            )
        elif vertical:
            idx_vm = engine.vertical_metrics(typography.array_index)
            idx_w = max(
                math.ceil(
                    _text_visual_width(
                        engine.measure_text(str(i), typography.array_index)
                    )
                )
                for i in range(len(elements))
            )
            eq_w = max(
                _value_box_required_width(
                    e,
                    typography,
                    engine,
                    text_memory_labels=options.text_memory_labels,
                )
                for e in elements
            )
            extra = max(
                _compact_literal_extra_width(
                    e,
                    typography,
                    engine,
                    text_memory_labels=options.text_memory_labels,
                )
                for e in elements
            )
            cell_h = max(vbox_height, math.ceil(idx_vm.line_height) + 4.0)
            body_w = CELL_PAD_X + idx_w + COL_GAP + eq_w + extra + CELL_PAD_X
            body_h = (
                2.0 * CELL_PAD_Y
                + len(elements) * cell_h
                + max(0, len(elements) - 1) * ROW_GAP
            )
            body_rect = Rect(0.0, body_top, body_w, body_h)
            shapes.append(
                BoxRect(
                    rect=body_rect,
                    fill_role="object",
                    stroke_role="border",
                    rx=3.0,
                )
            )
            cur_y = body_top + CELL_PAD_Y
            val_x = CELL_PAD_X + idx_w + COL_GAP
            for i, elem in enumerate(elements):
                idx_label = str(i)
                im = engine.measure_text(idx_label, typography.array_index)
                ix = CELL_PAD_X + idx_w - math.ceil(_text_visual_width(im))
                texts.append(
                    _make_text_run(
                        x=ix,
                        box_top=cur_y,
                        box_height=cell_h,
                        text=idx_label,
                        style=typography.array_index,
                        role="muted",
                        engine=engine,
                    )
                )
                _place_value_cell(
                    x=val_x,
                    y=cur_y + (cell_h - vbox_height) / 2.0,
                    box_width=eq_w,
                    box_height=vbox_height,
                    value=elem,
                    owner_id=box_id,
                    port_id=f"{box_id}:elt:{i}",
                    is_active=True,
                    is_stack=False,
                    options=options,
                    typography=typography,
                    engine=engine,
                    shapes=shapes,
                    texts=texts,
                    local_arrows=local_arrows,
                    ports=ports,
                )
                cur_y += cell_h + ROW_GAP
        else:
            idx_vm = engine.vertical_metrics(typography.array_index)
            idx_h = math.ceil(idx_vm.line_height) + 2.0
            eq_w = max(
                _value_box_required_width(
                    e,
                    typography,
                    engine,
                    text_memory_labels=options.text_memory_labels,
                )
                for e in elements
            )
            slot_widths = [
                eq_w
                + _compact_literal_extra_width(
                    e,
                    typography,
                    engine,
                    text_memory_labels=options.text_memory_labels,
                )
                for e in elements
            ]
            body_w = (
                2.0 * CELL_PAD_X
                + sum(slot_widths)
                + max(0, len(elements) - 1) * COL_GAP
            )
            body_h = 2.0 * CELL_PAD_Y + idx_h + 2.0 + vbox_height
            body_rect = Rect(0.0, body_top, body_w, body_h)
            shapes.append(
                BoxRect(
                    rect=body_rect,
                    fill_role="object",
                    stroke_role="border",
                    rx=3.0,
                )
            )
            cur_x = CELL_PAD_X
            for i, (elem, slot_w) in enumerate(
                zip(elements, slot_widths, strict=True)
            ):
                idx_label = str(i)
                texts.append(
                    _make_text_run(
                        x=cur_x + 2.0,
                        box_top=body_top + CELL_PAD_Y,
                        box_height=idx_h,
                        text=idx_label,
                        style=typography.array_index,
                        role="muted",
                        engine=engine,
                    )
                )
                _place_value_cell(
                    x=cur_x,
                    y=body_top + CELL_PAD_Y + idx_h + 2.0,
                    box_width=eq_w,
                    box_height=vbox_height,
                    value=elem,
                    owner_id=box_id,
                    port_id=f"{box_id}:elt:{i}",
                    is_active=True,
                    is_stack=False,
                    options=options,
                    typography=typography,
                    engine=engine,
                    shapes=shapes,
                    texts=texts,
                    local_arrows=local_arrows,
                    ports=ports,
                )
                cur_x += slot_w + COL_GAP

    elif isinstance(obj, model.MapObject):
        entries = obj.entries
        if not entries:
            body_rect = Rect(0.0, body_top, EMPTY_HEAP_MIN_WIDTH, empty_min_h)
            shapes.append(
                BoxRect(
                    rect=body_rect,
                    fill_role="object",
                    stroke_role="border",
                    rx=3.0,
                )
            )
        else:
            key_w = max(
                math.ceil(
                    _text_visual_width(
                        engine.measure_text(e.key_label, typography.var_name)
                    )
                )
                for e in entries
            )
            eq_w = max(
                _value_box_required_width(
                    e.value,
                    typography,
                    engine,
                    text_memory_labels=options.text_memory_labels,
                )
                for e in entries
            )
            extra = max(
                _compact_literal_extra_width(
                    e.value,
                    typography,
                    engine,
                    text_memory_labels=options.text_memory_labels,
                )
                for e in entries
            )
            body_w = CELL_PAD_X + key_w + COL_GAP + eq_w + extra + CELL_PAD_X
            body_h = (
                2.0 * CELL_PAD_Y
                + len(entries) * row_height
                + max(0, len(entries) - 1) * ROW_GAP
            )
            body_rect = Rect(0.0, body_top, body_w, body_h)
            shapes.append(
                BoxRect(
                    rect=body_rect,
                    fill_role="object",
                    stroke_role="border",
                    rx=3.0,
                )
            )
            cur_y = body_top + CELL_PAD_Y
            val_x = CELL_PAD_X + key_w + COL_GAP
            for i, entry in enumerate(entries):
                km = engine.measure_text(entry.key_label, typography.var_name)
                kx = CELL_PAD_X + key_w - math.ceil(_text_visual_width(km))
                texts.append(
                    _make_text_run(
                        x=kx,
                        box_top=cur_y,
                        box_height=row_height,
                        text=entry.key_label,
                        style=typography.var_name,
                        role="text",
                        engine=engine,
                    )
                )
                _place_value_cell(
                    x=val_x,
                    y=cur_y + (row_height - vbox_height) / 2.0,
                    box_width=eq_w,
                    box_height=vbox_height,
                    value=entry.value,
                    owner_id=box_id,
                    port_id=f"{box_id}:map:{i}",
                    is_active=True,
                    is_stack=False,
                    options=options,
                    typography=typography,
                    engine=engine,
                    shapes=shapes,
                    texts=texts,
                    local_arrows=local_arrows,
                    ports=ports,
                )
                cur_y += row_height + ROW_GAP

    elif isinstance(obj, (model.InstanceObject, model.FallbackObject)):
        fields = obj.fields
        summary = obj.summary if isinstance(obj, model.FallbackObject) else ""
        if not fields and not summary:
            body_rect = Rect(0.0, body_top, EMPTY_HEAP_MIN_WIDTH, empty_min_h)
            shapes.append(
                BoxRect(
                    rect=body_rect,
                    fill_role="object",
                    stroke_role="border",
                    rx=3.0,
                )
            )
        elif not fields and summary:
            sm = engine.measure_text(summary, typography.value_text)
            body_w = max(
                EMPTY_HEAP_MIN_WIDTH,
                math.ceil(_text_visual_width(sm)) + 2.0 * CELL_PAD_X,
            )
            body_h = max(empty_min_h, vbox_height + 2.0 * CELL_PAD_Y)
            body_rect = Rect(0.0, body_top, body_w, body_h)
            shapes.append(
                BoxRect(
                    rect=body_rect,
                    fill_role="object",
                    stroke_role="border",
                    rx=3.0,
                )
            )
            texts.append(
                _make_text_run(
                    x=CELL_PAD_X,
                    box_top=body_top,
                    box_height=body_h,
                    text=summary,
                    style=typography.value_text,
                    role="text",
                    engine=engine,
                )
            )
        else:
            f_type_w = (
                max(
                    (
                        math.ceil(
                            _text_visual_width(
                                engine.measure_text(
                                    f.type_name, typography.type_label
                                )
                            )
                        )
                        for f in fields
                        if f.type_name
                    ),
                    default=0,
                )
                if options.include_types
                else 0
            )
            f_name_w = max(
                math.ceil(
                    _text_visual_width(
                        engine.measure_text(f.name, typography.var_name)
                    )
                )
                for f in fields
            )
            eq_w = max(
                _value_box_required_width(
                    f.value,
                    typography,
                    engine,
                    text_memory_labels=options.text_memory_labels,
                )
                for f in fields
            )
            extra = max(
                _compact_literal_extra_width(
                    f.value,
                    typography,
                    engine,
                    text_memory_labels=options.text_memory_labels,
                )
                for f in fields
            )
            t_part = f_type_w + COL_GAP if f_type_w > 0 else 0.0
            lbl_total = t_part + f_name_w
            body_w = (
                CELL_PAD_X + lbl_total + COL_GAP + eq_w + extra + CELL_PAD_X
            )
            body_h = (
                2.0 * CELL_PAD_Y
                + len(fields) * row_height
                + max(0, len(fields) - 1) * ROW_GAP
            )
            body_rect = Rect(0.0, body_top, body_w, body_h)
            shapes.append(
                BoxRect(
                    rect=body_rect,
                    fill_role="object",
                    stroke_role="border",
                    rx=3.0,
                )
            )
            cur_y = body_top + CELL_PAD_Y
            val_x = CELL_PAD_X + lbl_total + COL_GAP
            for i, fld in enumerate(fields):
                if options.include_types and fld.type_name and f_type_w > 0:
                    texts.append(
                        _make_text_run(
                            x=CELL_PAD_X,
                            box_top=cur_y,
                            box_height=row_height,
                            text=fld.type_name,
                            style=typography.type_label,
                            role="muted",
                            engine=engine,
                        )
                    )
                nm = engine.measure_text(fld.name, typography.var_name)
                nx = CELL_PAD_X + lbl_total - math.ceil(_text_visual_width(nm))
                texts.append(
                    _make_text_run(
                        x=max(CELL_PAD_X, nx),
                        box_top=cur_y,
                        box_height=row_height,
                        text=fld.name,
                        style=typography.var_name,
                        role="text",
                        engine=engine,
                    )
                )
                _place_value_cell(
                    x=val_x,
                    y=cur_y + (row_height - vbox_height) / 2.0,
                    box_width=eq_w,
                    box_height=vbox_height,
                    value=fld.value,
                    owner_id=box_id,
                    port_id=f"{box_id}:field:{i}:{fld.name}",
                    is_active=True,
                    is_stack=False,
                    options=options,
                    typography=typography,
                    engine=engine,
                    shapes=shapes,
                    texts=texts,
                    local_arrows=local_arrows,
                    ports=ports,
                )
                cur_y += row_height + ROW_GAP
    else:
        body_rect = Rect(0.0, body_top, EMPTY_HEAP_MIN_WIDTH, empty_min_h)
        shapes.append(
            BoxRect(
                rect=body_rect, fill_role="object", stroke_role="border", rx=3.0
            )
        )

    total_width = max(
        math.ceil(_text_visual_width(hdr_meas)),
        body_rect.right,
    )
    total_height = body_rect.bottom
    return MeasuredBox(
        id=box_id,
        kind="heap",
        width=total_width,
        height=total_height,
        body_rect=body_rect,
        shapes=tuple(shapes),
        texts=tuple(texts),
        local_arrows=tuple(local_arrows),
        ports=tuple(ports),
        is_active=True,
        struct_signature=_struct_signature(obj),
    )


def measure_steps(
    steps: Sequence[model.PreparedStep],
    options: MeasureOptions,
    typography: themes.TypographySpec,
    engine: fonts.FontMetricsEngine,
) -> tuple[MeasuredDiagram, ...]:
    """Measure one or more prepared steps sharing stack column width budgets.

    Reserves stack/static declared-type and variable-name widths across every
    supplied step so column alignment never shifts during step playback.

    Args:
        steps: Sequence of ``PreparedStep`` snapshots.
        options: Measurement options (``include_types``,
            ``text_memory_labels``).
        typography: Canonical ``TypographySpec`` defining Sans and Mono styles.
        engine: ``FontMetricsEngine`` providing cross-platform text metrics.

    Returns:
        Tuple of ``MeasuredDiagram`` instances matching ``steps`` in order.
    """
    type_col_width = 0.0
    name_col_width = 0.0

    for step in steps:
        all_stack_vars: list[model.Variable] = list(step.statics)
        for frame in step.call_stack:
            all_stack_vars.extend(frame.locals)
        for var in all_stack_vars:
            if (
                options.include_types
                and var.name != "__return__"
                and var.type_name
            ):
                tm = engine.measure_text(var.type_name, typography.type_label)
                type_col_width = max(
                    type_col_width, float(math.ceil(_text_visual_width(tm)))
                )
            display_name = (
                "Return value" if var.name == "__return__" else var.name
            )
            nm = engine.measure_text(display_name, typography.var_name)
            name_col_width = max(
                name_col_width, float(math.ceil(_text_visual_width(nm)))
            )

    diagrams: list[MeasuredDiagram] = []
    for step in steps:
        stack_boxes: list[MeasuredBox] = []
        any_frame_active = any(f.is_highlighted for f in step.call_stack)
        if step.statics:
            stack_boxes.append(
                _measure_var_table_box(
                    box_id="statics",
                    kind="statics",
                    header="Static fields",
                    variables=step.statics,
                    is_active=not any_frame_active,
                    type_col_width=type_col_width,
                    name_col_width=name_col_width,
                    options=options,
                    typography=typography,
                    engine=engine,
                )
            )
        multi_file = model.step_has_multiple_files(step)
        for frame in step.call_stack:
            header = model.format_frame_location(frame, include_file=multi_file)
            stack_boxes.append(
                _measure_var_table_box(
                    box_id=f"frame:{frame.call_id}",
                    kind="frame",
                    header=header,
                    variables=frame.locals,
                    is_active=frame.is_highlighted,
                    type_col_width=type_col_width,
                    name_col_width=name_col_width,
                    options=options,
                    typography=typography,
                    engine=engine,
                )
            )

        heap_boxes = [
            _measure_heap_object(obj, options, typography, engine)
            for _id, obj in step.heap
        ]

        valid_targets = {hb.id for hb in heap_boxes}
        connectors: list[PortSpec] = []
        if not options.text_memory_labels:
            for box in (*stack_boxes, *heap_boxes):
                for port in box.ports:
                    if port.target_id in valid_targets:
                        connectors.append(port)

        diagrams.append(
            MeasuredDiagram(
                step=step,
                typography=typography,
                stack_boxes=tuple(stack_boxes),
                heap_boxes=tuple(heap_boxes),
                connectors=tuple(connectors),
                type_col_width=type_col_width,
                name_col_width=name_col_width,
            )
        )

    return tuple(diagrams)
