"""Accessible SVG serialization via stdlib ``xml.etree.ElementTree``.

Generates standalone, accessible, theme-scoped SVG documents from routed
diagrams without mutating process-global XML namespace state or embedding
binary font files.
"""

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Literal
from xml.etree import ElementTree as ET

from pycodevis import errors, measure, model, routing, themes
from pycodevis.routing import _geometry

SVG_NS = "http://www.w3.org/2000/svg"
XML_NS = "http://www.w3.org/XML/1998/namespace"
_XML_SPACE = f"{{{XML_NS}}}space"
_XML_LANG = f"{{{XML_NS}}}lang"
_ID_PREFIX_RE = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_-]*)?$")


def _sanitize_xml_text(text: str) -> str:
    """Replace XML 1.0 illegal control characters and surrogates with escapes.

    Args:
        text: Raw string destined for XML element text or attributes.

    Returns:
        XML 1.0-safe string.
    """
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        is_valid = (
            ch in {"\t", "\n", "\r"}
            or 0x20 <= code <= 0xD7FF
            or 0xE000 <= code <= 0xFFFD
            or 0x10000 <= code <= 0x10FFFF
        )
        out.append(ch if is_valid else f"\\u{code:04x}")
    return "".join(out)


@dataclass(frozen=True)
class SvgOptions:
    """Presentation and accessibility options for SVG serialization.

    Attributes:
        color_mode: One of ``"light"``, ``"dark"``, ``"auto"``, or
            ``"adaptive"``.
        scale: Positive finite multiplier applied to outer ``width``/``height``
            attributes while preserving ``viewBox`` user coordinates.
        id_prefix: Optional XML NCName prefix prepended to ARIA IDs
            (``title`` and ``desc``).
        lang: BCP 47 language tag emitted on both ``lang`` and ``xml:lang``.
        format: Read-only canonical output format identifier (``"svg"``).
    """

    color_mode: themes.ColorMode = "adaptive"
    scale: float = 1.0
    id_prefix: str = ""
    lang: str = "en"
    format: Literal["svg"] = field(default="svg", init=False)

    def __post_init__(self) -> None:
        """Validate ``color_mode``, ``scale``, and ``id_prefix``.

        Raises:
            ValidationError: If any field violates SVG or XML constraints.
        """
        if self.color_mode not in themes.COLOR_MODES:
            raise errors.ValidationError(
                f"Invalid color_mode {self.color_mode!r}; expected one of "
                f"{themes.COLOR_MODES}."
            )
        if (
            isinstance(self.scale, bool)
            or not isinstance(self.scale, (int, float))
            or not math.isfinite(self.scale)
            or self.scale <= 0.0
        ):
            raise errors.ValidationError(
                f"SVG scale must be finite and positive; got {self.scale!r}."
            )
        if not _ID_PREFIX_RE.match(self.id_prefix):
            raise errors.ValidationError(
                f"Invalid SVG id_prefix {self.id_prefix!r}; must match "
                "^(?:[A-Za-z_][A-Za-z0-9_-]*)?$."
            )
        if not self.lang.strip():
            raise errors.ValidationError("SVG lang must be non-empty.")


@dataclass(frozen=True)
class DescriptionSection:
    """Structured accessibility section describing one diagram region.

    Attributes:
        title: Section heading (e.g., ``"Static fields"``, ``"Call stack"``,
            ``"Heap"``).
        items: Ordered human-readable item descriptions.
    """

    title: str
    items: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize this section to a JSON-compatible dictionary.

        Returns:
            Dictionary with ``title`` and ``items`` list.
        """
        return {"title": self.title, "items": list(self.items)}


@dataclass(frozen=True)
class DiagramDescription:
    """Structured accessible description backing SVG and raster metadata.

    Attributes:
        title: Short accessible diagram title.
        summary: Full plain-text description emitted in ``<desc>`` and raster
            metadata chunks.
        sections: Structured sections emitted in ``<metadata>`` JSON.
    """

    title: str
    summary: str
    sections: tuple[DescriptionSection, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize description to JSON-compatible metadata payload.

        Returns:
            Dictionary matching ``<metadata data-description="1">`` schema.
        """
        return {
            "title": self.title,
            "summary": self.summary,
            "sections": [s.to_dict() for s in self.sections],
        }


def _describe_value(value: model.Value) -> str:
    """Format a prepared value for accessible text descriptions.

    Args:
        value: Prepared ``Value`` union member.

    Returns:
        Concise human-readable description.
    """
    if isinstance(value, model.NullValue):
        return "null"
    if isinstance(
        value,
        (
            model.PrimitiveValue,
            model.CharValue,
            model.SpecialFloatValue,
            model.InlineStringValue,
        ),
    ):
        return value.display
    if isinstance(value, model.CompactStringRef):
        return f"{value.display} (object @{value.target_id})"
    if isinstance(value, model.ObjectRef):
        return f"reference to @{value.target_id}"
    return "unknown"


def _describe_var(var: model.Variable, *, include_types: bool) -> str:
    """Format a variable or field entry for accessible descriptions.

    Args:
        var: Prepared variable or field.
        include_types: Whether declared type names are included.

    Returns:
        Human-readable variable assignment string.
    """
    name = "Return value" if var.name == "__return__" else var.name
    val_str = _describe_value(var.value)
    if include_types and var.type_name and var.name != "__return__":
        return f"{var.type_name} {name} = {val_str}"
    return f"{name} = {val_str}"


def _describe_heap_object(obj: model.HeapObject, *, include_types: bool) -> str:
    """Format one heap object for accessible descriptions without recursion.

    Args:
        obj: Prepared heap object.
        include_types: Whether declared field types are included.

    Returns:
        Single-line description of ``obj``.
    """
    if isinstance(obj, model.StringObject):
        return (
            f"{obj.type_name}@{obj.id} (length {obj.utf16_len}): {obj.display}"
        )
    if isinstance(obj, model.BoxObject):
        return f"{obj.type_name}@{obj.id}: {_describe_value(obj.value)}"
    if isinstance(obj, model.ArrayObject):
        elems = ", ".join(
            f"[{i}]={_describe_value(v)}" for i, v in enumerate(obj.elements)
        )
        suffix = f": {elems}" if elems else " (empty)"
        return f"{obj.type_name}@{obj.id} (length {len(obj.elements)}){suffix}"
    if isinstance(obj, model.CollectionObject):
        elems = ", ".join(
            f"[{i}]={_describe_value(v)}" for i, v in enumerate(obj.elements)
        )
        suffix = f": {elems}" if elems else " (empty)"
        return f"{obj.type_name}@{obj.id} (size {len(obj.elements)}){suffix}"
    if isinstance(obj, model.MapObject):
        pairs = ", ".join(
            f"{e.key_label} -> {_describe_value(e.value)}" for e in obj.entries
        )
        suffix = f": {pairs}" if pairs else " (empty)"
        return f"{obj.type_name}@{obj.id} (size {len(obj.entries)}){suffix}"
    if isinstance(obj, model.InstanceObject):
        fields = ", ".join(
            _describe_var(f, include_types=include_types) for f in obj.fields
        )
        suffix = f": {fields}" if fields else " (no fields)"
        return f"{obj.type_name}@{obj.id}{suffix}"
    # FallbackObject
    if obj.fields:
        fields = ", ".join(
            _describe_var(f, include_types=include_types) for f in obj.fields
        )
        return f"{obj.type_name}@{obj.id} ({obj.kind}): {fields}"
    return f"{obj.type_name}@{obj.id} ({obj.kind}): {obj.summary}"


def describe_step(
    step: model.PreparedStep,
    *,
    include_types: bool = True,
) -> DiagramDescription:
    """Build cycle-safe structured accessibility text for ``step``.

    Traverses static fields, call stack frames (oldest to newest), and each
    heap object at most once so cyclic object graphs always terminate.

    Args:
        step: Prepared execution step.
        include_types: Whether declared type names appear in descriptions.

    Returns:
        Frozen ``DiagramDescription`` with XML-safe title, summary, and
        sections.
    """
    multi_file = model.step_has_multiple_files(step)
    active_frame = next(
        (f for f in reversed(step.call_stack) if f.is_highlighted),
        step.call_stack[-1] if step.call_stack else None,
    )
    if active_frame is not None:
        loc = model.format_frame_location(active_frame, include_file=multi_file)
        raw_title = f"Memory map at {loc}"
    else:
        raw_title = f"Memory map (step {step.step_number})"
    title = _sanitize_xml_text(raw_title)

    sections: list[DescriptionSection] = []
    if step.statics:
        static_items = tuple(
            _sanitize_xml_text(_describe_var(v, include_types=include_types))
            for v in step.statics
        )
        sections.append(
            DescriptionSection(title="Static fields", items=static_items)
        )

    if step.call_stack:
        frame_items: list[str] = []
        for frame in step.call_stack:
            marker = " (active)" if frame.is_highlighted else ""
            loc = model.format_frame_location(frame, include_file=multi_file)
            if frame.locals:
                vars_text = "; ".join(
                    _describe_var(v, include_types=include_types)
                    for v in frame.locals
                )
                line_text = f"{loc}{marker}: {vars_text}"
            else:
                line_text = f"{loc}{marker}: (empty)"
            frame_items.append(_sanitize_xml_text(line_text))
        sections.append(
            DescriptionSection(title="Call stack", items=tuple(frame_items))
        )

    visited_heap: set[str] = set()
    heap_items: list[str] = []
    for obj_id, obj in step.heap:
        if obj_id in visited_heap:
            continue
        visited_heap.add(obj_id)
        heap_items.append(
            _sanitize_xml_text(
                _describe_heap_object(obj, include_types=include_types)
            )
        )
    if heap_items:
        sections.append(
            DescriptionSection(title="Heap", items=tuple(heap_items))
        )

    if sections:
        summary_parts = [
            f"{sec.title}: {'; '.join(sec.items)}." for sec in sections
        ]
        summary = _sanitize_xml_text(" ".join(summary_parts))
    else:
        summary = "Empty memory map."

    return DiagramDescription(
        title=title,
        summary=summary,
        sections=tuple(sections),
    )


def _css_escape_attr_value(value: str) -> str:
    """Escape backslashes and double quotes for a CSS attribute selector.

    Args:
        value: Raw attribute value.

    Returns:
        Escaped CSS string literal content.
    """
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _css_vars_block(palette: themes.Palette) -> str:
    """Format semantic CSS custom property declarations for ``palette``.

    Args:
        palette: Light or dark ``Palette``.

    Returns:
        Semicolon-separated CSS variable declarations.
    """
    return "".join(
        f"--codevis-{role}:{color};" for role, color in palette.as_css_roles()
    )


def _build_theme_css(
    theme: themes.Theme,
    color_mode: themes.ColorMode,
) -> str:
    """Generate theme-scoped CSS with print and embedded-canvas rules.

    Args:
        theme: Active theme supplying light and dark palettes.
        color_mode: Requested ``ColorMode``.

    Returns:
        CSS stylesheet text scoped strictly to ``data-codevis-palette``.
    """
    pal = _css_escape_attr_value(theme.name)
    mode_sel = (
        ":not([data-codevis-theme])"
        if color_mode == "adaptive"
        else f'[data-codevis-theme="{color_mode}"]'
    )
    sel = f'svg[data-codevis-palette="{pal}"]{mode_sel}'
    light_vars = _css_vars_block(theme.light)
    dark_vars = _css_vars_block(theme.dark)

    if color_mode == "light":
        rules = [f"{sel}{{{light_vars}}}"]
    elif color_mode == "dark":
        rules = [f"{sel}{{{dark_vars}}}"]
    elif color_mode == "auto":
        rules = [
            f"{sel}{{{light_vars}}}",
            f"@media (prefers-color-scheme:dark){{{sel}{{{dark_vars}}}}}",
        ]
    else:
        # adaptive: light default, explicit [data-theme="dark"] ancestor,
        # plus prefers-color-scheme: dark for [data-theme="auto"] or default.
        rules = [
            f"{sel}{{{light_vars}}}",
            f'[data-theme="dark"] {sel}{{{dark_vars}}}',
            (
                "@media (prefers-color-scheme:dark){"
                f'[data-theme="auto"] {sel},'
                f':not([data-theme="light"]) {sel}{{{dark_vars}}}'
                "}"
            ),
        ]

    # Transparent canvas when embedded inline in HTML; opaque when standalone,
    # plus crisp light print styling regardless of screen color mode.
    rules.extend((
        f"{sel}:not(:root) .codevis-canvas{{fill:transparent;}}",
        (
            "@media print{"
            f"{sel}{{{light_vars}}}"
            f"{sel} .codevis-canvas{{fill:#ffffff;}}"
            "}"
        ),
    ))
    return "\n".join(rules)


def _svg_tag(local: str) -> str:
    """Return an unprefixed SVG element tag serialized under root ``xmlns``.

    Stdlib ``ElementTree.tostring(..., default_namespace=...)`` rejects
    unqualified XML attributes like ``viewBox``. Emitting ``xmlns`` on the root
    ``<svg>`` element with local tags and Clark-notation ``xml:*`` attributes
    produces canonical default-namespace SVG without mutating global
    ``ElementTree.register_namespace`` state.

    Args:
        local: Unqualified SVG element tag (e.g., ``"rect"``).

    Returns:
        Unqualified element tag name.
    """
    return local


def _append_box_elements(
    parent: ET.Element,
    placed: routing.RoutedDiagram,
) -> None:
    """Append all placed stack and heap boxes to ``parent``.

    Args:
        parent: Parent ``<g data-layer="boxes">`` element.
        placed: Routed diagram containing placed boxes.
    """
    for pb in placed.laid_out.all_boxes():
        box = pb.box
        grp = ET.SubElement(
            parent,
            _svg_tag("g"),
            {
                "data-box-id": box.id,
                "data-box-kind": box.kind,
            },
        )
        for shape in box.shapes:
            r = shape.rect.translate(pb.x, pb.y)
            attrs: dict[str, str] = {
                "x": f"{r.x:.2f}",
                "y": f"{r.y:.2f}",
                "width": f"{r.width:.2f}",
                "height": f"{r.height:.2f}",
                "fill": (
                    f"var(--codevis-{shape.fill_role})"
                    if shape.fill_role is not None
                    else "none"
                ),
                "pointer-events": "none",
            }
            if shape.stroke_role is not None:
                attrs["stroke"] = f"var(--codevis-{shape.stroke_role})"
                attrs["stroke-width"] = f"{shape.stroke_width:g}"
            if shape.rx > 0.0:
                attrs["rx"] = f"{shape.rx:g}"
            ET.SubElement(grp, _svg_tag("rect"), attrs)

        for local_arrow in box.local_arrows:
            start = local_arrow.start.translate(pb.x, pb.y)
            tip = local_arrow.tip.translate(pb.x, pb.y)
            color_var = f"var(--codevis-{local_arrow.role})"
            head = _geometry.make_arrowhead(start, tip)
            ET.SubElement(
                grp,
                _svg_tag("circle"),
                {
                    "cx": f"{start.x:.2f}",
                    "cy": f"{start.y:.2f}",
                    "r": f"{_geometry.DOT_RADIUS:g}",
                    "fill": color_var,
                    "pointer-events": "none",
                },
            )
            ET.SubElement(
                grp,
                _svg_tag("line"),
                {
                    "x1": f"{start.x:.2f}",
                    "y1": f"{start.y:.2f}",
                    "x2": f"{tip.x - _geometry.ARROW_LENGTH * 0.55:.2f}",
                    "y2": f"{tip.y:.2f}",
                    "stroke": color_var,
                    "stroke-width": f"{_geometry.STROKE_WIDTH:g}",
                    "pointer-events": "none",
                },
            )
            ET.SubElement(
                grp,
                _svg_tag("polygon"),
                {
                    "points": head.polygon_points(),
                    "fill": color_var,
                    "pointer-events": "none",
                },
            )

        for run in box.texts:
            safe_text = _sanitize_xml_text(run.text)
            css_var = run.style.css_variation_settings()
            style_parts = [
                "white-space:pre",
                f"font-variation-settings:{css_var}",
            ]
            if run.style.features:
                feat_css = ", ".join(
                    f'"{tag}" {val}' for tag, val in run.style.features
                )
                style_parts.append(f"font-feature-settings:{feat_css}")
            t_attrs: dict[str, str] = {
                "x": f"{pb.x + run.x:.2f}",
                "y": f"{pb.y + run.y:.2f}",
                "fill": f"var(--codevis-{run.role})",
                "font-family": run.style.family,
                "font-size": f"{run.style.size_px:g}px",
                "style": ";".join(style_parts),
                _XML_SPACE: "preserve",
            }
            if run.advance_width > 0.0 and safe_text:
                t_attrs["textLength"] = f"{run.advance_width:.2f}"
                t_attrs["lengthAdjust"] = "spacingAndGlyphs"
            text_el = ET.SubElement(grp, _svg_tag("text"), t_attrs)
            text_el.text = safe_text


def _append_connector_elements(
    parent: ET.Element,
    diagram: routing.RoutedDiagram,
) -> None:
    """Append connector dots, shafts, trunks, and arrowheads in 4 paint passes.

    Emits inactive edges, then inactive trunks, then active edges, then active
    trunks so active strokes and arrowheads always paint cleanly over inactive
    strokes at crossings. Joined edges omit their own ``<polygon>`` arrowhead
    because their ``SharedTrunk`` owns the single deduplicated arrowhead.

    Args:
        parent: Parent ``<g data-layer="connectors">`` element.
        diagram: Routed diagram containing connector and trunk geometry.
    """

    def _emit_edge(edge: routing.RoutedEdge) -> None:
        color_var = (
            "var(--codevis-arrow)"
            if edge.is_active
            else "var(--codevis-inactiveArrow)"
        )
        attrs: dict[str, str] = {
            "data-edge-id": edge.port_id,
            "data-owner": edge.owner_id,
            "data-target": edge.target_id,
        }
        if edge.trunk_id is not None:
            attrs["data-trunk-id"] = edge.trunk_id
        eg = ET.SubElement(parent, _svg_tag("g"), attrs)
        ET.SubElement(
            eg,
            _svg_tag("circle"),
            {
                "cx": f"{edge.dot.x:.2f}",
                "cy": f"{edge.dot.y:.2f}",
                "r": f"{_geometry.DOT_RADIUS:g}",
                "fill": color_var,
                "pointer-events": "none",
            },
        )
        ET.SubElement(
            eg,
            _svg_tag("path"),
            {
                "d": edge.path_d,
                "fill": "none",
                "stroke": color_var,
                "stroke-width": f"{_geometry.STROKE_WIDTH:g}",
                "stroke-linecap": "round",
                "stroke-linejoin": "round",
                "pointer-events": "none",
            },
        )
        if edge.trunk_id is None:
            ET.SubElement(
                eg,
                _svg_tag("polygon"),
                {
                    "points": edge.arrowhead.polygon_points(),
                    "fill": color_var,
                    "pointer-events": "none",
                },
            )

    def _emit_trunk(trunk: routing.SharedTrunk) -> None:
        color_var = (
            "var(--codevis-arrow)"
            if trunk.is_active
            else "var(--codevis-inactiveArrow)"
        )
        tg = ET.SubElement(
            parent,
            _svg_tag("g"),
            {
                "data-trunk-id": trunk.id,
                "data-target": trunk.target_id,
                "data-edge-ids": " ".join(trunk.edge_ids),
            },
        )
        ET.SubElement(
            tg,
            _svg_tag("path"),
            {
                "d": trunk.path_d,
                "fill": "none",
                "stroke": color_var,
                "stroke-width": f"{_geometry.STROKE_WIDTH:g}",
                "stroke-linecap": "round",
                "stroke-linejoin": "round",
                "pointer-events": "none",
            },
        )
        if trunk.arrowhead is not None:
            ET.SubElement(
                tg,
                _svg_tag("polygon"),
                {
                    "points": trunk.arrowhead.polygon_points(),
                    "fill": color_var,
                    "pointer-events": "none",
                },
            )

    for edge in diagram.edges:
        if not edge.is_active:
            _emit_edge(edge)
    for trunk in diagram.trunks:
        if not trunk.is_active:
            _emit_trunk(trunk)
    for edge in diagram.edges:
        if edge.is_active:
            _emit_edge(edge)
    for trunk in diagram.trunks:
        if trunk.is_active:
            _emit_trunk(trunk)


def render_svg(
    diagram: routing.RoutedDiagram,
    *,
    theme: themes.Theme,
    options: SvgOptions | None = None,
    canvas_bounds: measure.Rect | None = None,
) -> str:
    """Serialize ``diagram`` into a standalone, accessible SVG string.

    Args:
        diagram: Routed diagram produced by ``pycodevis.routing``.
        theme: Theme whose ``typography`` matches ``diagram``'s measured
            typography and whose palettes supply CSS custom properties.
        options: Optional ``SvgOptions`` (defaults to adaptive mode, scale 1).
        canvas_bounds: Optional shared ``viewBox`` rectangle (e.g., union bounds
            across a multi-step sequence). When omitted, tight union bounds for
            ``diagram`` are computed automatically.

    Returns:
        Well-formed XML 1.0 SVG document string.

    Raises:
        ValidationError: If ``theme.typography`` differs from the typography
            used to measure ``diagram``.
    """
    measured_typo = diagram.laid_out.measured.typography
    if theme.typography != measured_typo:
        raise errors.ValidationError(
            f"Theme {theme.name!r} typography does not match diagram's "
            "measured typography; re-run measurement and layout before "
            "rendering with a different TypographySpec."
        )

    opts = options if options is not None else SvgOptions()
    bounds = (
        canvas_bounds
        if canvas_bounds is not None
        else routing.compute_union_bounds((diagram,), padding=4.0)
    )
    step = diagram.laid_out.measured.step
    desc = describe_step(step, include_types=step.include_types)

    title_id = f"{opts.id_prefix}codevis-title"
    desc_id = f"{opts.id_prefix}codevis-desc"

    root_attrs: dict[str, str] = {
        "xmlns": SVG_NS,
        "viewBox": (
            f"{bounds.x:.2f} {bounds.y:.2f} "
            f"{bounds.width:.2f} {bounds.height:.2f}"
        ),
        "width": f"{bounds.width * opts.scale:.2f}",
        "height": f"{bounds.height * opts.scale:.2f}",
        "role": "img",
        "aria-labelledby": title_id,
        "aria-describedby": desc_id,
        "lang": opts.lang,
        _XML_LANG: opts.lang,
        "class": "codevis-svg",
        "data-codevis-palette": theme.name,
    }
    if opts.color_mode != "adaptive":
        root_attrs["data-codevis-theme"] = opts.color_mode

    root = ET.Element(_svg_tag("svg"), root_attrs)

    title_el = ET.SubElement(root, _svg_tag("title"), {"id": title_id})
    title_el.text = desc.title

    desc_el = ET.SubElement(root, _svg_tag("desc"), {"id": desc_id})
    desc_el.text = desc.summary

    meta_el = ET.SubElement(
        root, _svg_tag("metadata"), {"data-description": "1"}
    )
    meta_el.text = json.dumps(desc.to_dict(), ensure_ascii=False)

    style_el = ET.SubElement(root, _svg_tag("style"))
    style_el.text = _build_theme_css(theme, opts.color_mode)

    ET.SubElement(
        root,
        _svg_tag("rect"),
        {
            "class": "codevis-canvas",
            "x": f"{bounds.x:.2f}",
            "y": f"{bounds.y:.2f}",
            "width": f"{bounds.width:.2f}",
            "height": f"{bounds.height:.2f}",
            "fill": "var(--codevis-canvas)",
            "pointer-events": "none",
        },
    )

    boxes_layer = ET.SubElement(root, _svg_tag("g"), {"data-layer": "boxes"})
    _append_box_elements(boxes_layer, diagram)

    conn_layer = ET.SubElement(
        root, _svg_tag("g"), {"data-layer": "connectors"}
    )
    _append_connector_elements(conn_layer, diagram)

    return ET.tostring(root, encoding="unicode")
