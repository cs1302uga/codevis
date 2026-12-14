"""Lazy raster rendering (PNG, WebP, JPEG) via HarfBuzz outlines and resvg.

This module is imported lazily only when a raster output format is requested
so SVG-only execution incurs zero import or memory overhead.

Architecture (Contender C):
1. Validate theme typography, pixel bounds, ``max_pixels``, and per-codec
   dimension caps before allocating any raster buffers.
2. Shape every ``TextRun`` with the exact ``FontMetricsEngine`` backing the
   diagram (preserving variable-font axes, OpenType features, and ``.notdef``
   fallback advances) and emit cached glyph ``<path>`` outlines into
   ``<defs>/<use>`` inside a literal-color static SVG.
3. Rasterize via ``resvg_py.svg_to_bytes(..., skip_system_fonts=True)`` with
   zero TTF file I/O and zero system-font discovery.
4. For PNG, splice UTF-8 ``iTXt`` metadata directly via stdlib ``struct`` +
   ``zlib.crc32`` (no Pillow import or PNG re-encode). For WebP and JPEG,
   encode via Pillow with UTF-8 Dublin Core XMP metadata.
"""

import contextlib
import io
import math
import struct
import zlib
from typing import Any

from pycodevis import errors, fonts, measure, output, routing, svg, themes
from pycodevis.routing import _geometry

_INSTALL_HINT = (
    "Install optional raster support via: "
    "pip install 'cs1302-pycodevis[raster]' (or `uv add 'cs1302-pycodevis[raster]'`)."
)
_WEBP_MAX_DIM = 16_383
_JPEG_MAX_DIM = 65_535
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _import_resvg() -> Any:
    """Lazily import ``resvg_py`` or raise ``RasterError``.

    Returns:
        Imported ``resvg_py`` module.

    Raises:
        RasterError: If ``resvg_py`` is not installed.
    """
    try:
        import resvg_py
    except ImportError as exc:
        raise errors.RasterError(
            f"Optional dependency 'resvg-py' is required for raster output. "
            f"{_INSTALL_HINT}"
        ) from exc
    return resvg_py


def _import_pillow_image() -> Any:
    """Lazily import ``PIL.Image`` or raise ``RasterError``.

    Returns:
        Imported ``PIL.Image`` module.

    Raises:
        RasterError: If ``Pillow`` is not installed.
    """
    try:
        from PIL import Image
    except ImportError as exc:
        raise errors.RasterError(
            f"Optional dependency 'Pillow' is required for WebP and JPEG "
            f"output. {_INSTALL_HINT}"
        ) from exc
    return Image


def check_raster_available(*, needs_pillow: bool) -> None:
    """Verify required optional raster dependencies are importable.

    Args:
        needs_pillow: Whether Pillow is also required (``True`` for WebP/JPEG,
            ``False`` for PNG).

    Raises:
        RasterError: If a required optional dependency is missing.
    """
    _import_resvg()
    if needs_pillow:
        _import_pillow_image()


def _xml_escape(text: str) -> str:
    """Escape XML special characters for attribute and element text.

    Returns:
        XML-escaped string.
    """
    return (
        text
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _make_xmp_bytes(desc: svg.DiagramDescription, lang: str) -> bytes:
    """Build a UTF-8 Dublin Core XMP packet carrying title and description.

    Returns:
        UTF-8 encoded XMP packet bytes.
    """
    safe_lang = _xml_escape(svg._sanitize_xml_text(lang))
    safe_title = _xml_escape(svg._sanitize_xml_text(desc.title))
    safe_summary = _xml_escape(svg._sanitize_xml_text(desc.summary))
    packet = (
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f'<dc:title><rdf:Alt><rdf:li xml:lang="{safe_lang}">'
        f"{safe_title}</rdf:li></rdf:Alt></dc:title>"
        f'<dc:description><rdf:Alt><rdf:li xml:lang="{safe_lang}">'
        f"{safe_summary}</rdf:li></rdf:Alt></dc:description>"
        "</rdf:Description></rdf:RDF></x:xmpmeta>"
        '<?xpacket end="w"?>'
    )
    return packet.encode("utf-8")


def _png_itxt_chunk(keyword: str, text: str, lang: str) -> bytes:
    """Build one uncompressed UTF-8 PNG ``iTXt`` chunk with CRC-32.

    Returns:
        Raw PNG chunk bytes.

    Raises:
        ValidationError: If ``keyword`` or ``lang`` contains NUL/non-ASCII or
            ``text`` contains NUL bytes.
    """
    if "\x00" in keyword or not keyword.isascii():
        raise errors.ValidationError(
            f"PNG iTXt keyword must be NUL-free ASCII; got {keyword!r}."
        )
    if "\x00" in lang or not lang.isascii():
        raise errors.ValidationError(
            f"PNG iTXt lang must be NUL-free ASCII; got {lang!r}."
        )
    if "\x00" in text:
        raise errors.ValidationError(
            "PNG iTXt text must not contain NUL bytes."
        )
    # PNG iTXt layout: keyword\0 + comp_flag(0) + comp_method(0) + lang\0
    # + translated_keyword(\0) + UTF-8 text.
    payload = (
        keyword.encode("latin-1")
        + b"\x00\x00\x00"
        + lang.encode("ascii")
        + b"\x00\x00"
        + text.encode("utf-8")
    )
    crc = zlib.crc32(b"iTXt" + payload) & 0xFFFFFFFF
    return (
        struct.pack(">I", len(payload))
        + b"iTXt"
        + payload
        + struct.pack(">I", crc)
    )


def _splice_png_itxt(
    png_bytes: bytes,
    desc: svg.DiagramDescription,
    lang: str,
) -> bytes:
    """Splice UTF-8 ``Title`` and ``Description`` ``iTXt`` chunks after IHDR.

    Returns:
        PNG byte stream with spliced ``iTXt`` metadata chunks.

    Raises:
        RasterError: If ``png_bytes`` does not contain a valid PNG header.
    """
    if len(png_bytes) < 33 or png_bytes[:8] != _PNG_SIGNATURE:
        raise errors.RasterError("Rasterizer produced an invalid PNG header.")
    ihdr_len = struct.unpack(">I", png_bytes[8:12])[0]
    insert_at = 8 + 4 + 4 + ihdr_len + 4
    if insert_at > len(png_bytes):
        raise errors.RasterError("Truncated PNG IHDR chunk.")
    chunks = _png_itxt_chunk("Title", desc.title, lang) + _png_itxt_chunk(
        "Description", desc.summary, lang
    )
    return png_bytes[:insert_at] + chunks + png_bytes[insert_at:]


def _validate_and_compute_pixel_size(
    bounds: measure.Rect,
    *,
    scale: float,
    max_pixels: int,
    max_dim: int | None,
    fmt_label: str,
) -> tuple[int, int]:
    """Compute pixel dimensions and enforce pixel/dimension guardrails.

    Returns:
        Tuple ``(width_px, height_px)``.

    Raises:
        ValidationError: If bounds are invalid or exceed pixel/dimension caps.
    """
    if (
        not math.isfinite(bounds.x)
        or not math.isfinite(bounds.y)
        or not math.isfinite(bounds.width)
        or not math.isfinite(bounds.height)
        or bounds.width < 0.0
        or bounds.height < 0.0
    ):
        raise errors.ValidationError(
            f"Invalid diagram bounds for {fmt_label}: {bounds!r}."
        )
    scaled_w = bounds.width * scale
    scaled_h = bounds.height * scale
    if not math.isfinite(scaled_w) or not math.isfinite(scaled_h):
        raise errors.ValidationError(
            f"Scaled {fmt_label} dimensions overflowed finite bounds for "
            f"{bounds!r} at scale={scale!r}."
        )
    width_px = max(1, math.ceil(scaled_w))
    height_px = max(1, math.ceil(scaled_h))
    total_px = width_px * height_px
    if total_px > max_pixels:
        raise errors.ValidationError(
            f"{fmt_label} output size {width_px}x{height_px} "
            f"({total_px:,} px) exceeds max_pixels={max_pixels:,}. "
            "Reduce --scale or increase --max-pixels."
        )
    if max_dim is not None and (width_px > max_dim or height_px > max_dim):
        raise errors.ValidationError(
            f"{fmt_label} output dimension {width_px}x{height_px} exceeds "
            f"format maximum ({max_dim} px)."
        )
    return (width_px, height_px)


def _build_static_outline_svg(
    diagram: routing.RoutedDiagram,
    *,
    theme: themes.Theme,
    bounds: measure.Rect,
    width_px: int,
    height_px: int,
    scale: float,
    color_mode: output.RasterColorMode,
    transparent: bool,
    font_source: fonts.FontSource | None,
) -> str:
    """Build literal-color static SVG with HarfBuzz glyph ``<defs>/<use>``.

    Returns:
        Self-contained static SVG document string.
    """
    roles = {
        k: _xml_escape(v)
        for k, v in (
            theme.light.as_css_roles()
            if color_mode == "light"
            else theme.dark.as_css_roles()
        )
    }
    engine = (
        fonts.font_engine_for_source(font_source)
        if font_source is not None
        else fonts.default_font_engine()
    )
    upem = float(engine.units_per_em)

    # Set viewBox to exact width_px/scale x height_px/scale so resvg maps
    # user units 1:1 with zero fractional-scale letterboxing or rounding drift.
    vb_w = width_px / scale
    vb_h = height_px / scale

    defs_map: dict[tuple[tuple[tuple[str, float], ...], int], str] = {}
    defs_paths: list[str] = []
    non_empty_glyphs: set[str] = set()
    body: list[str] = []

    if not transparent:
        body.append(
            f'<rect x="{bounds.x:.4f}" y="{bounds.y:.4f}" '
            f'width="{vb_w:.4f}" height="{vb_h:.4f}" fill="{roles["canvas"]}"/>'
        )

    for pb in diagram.laid_out.all_boxes():
        for shape in pb.box.shapes:
            r = shape.rect.translate(pb.x, pb.y)
            fill = roles[shape.fill_role] if shape.fill_role else "none"
            stroke_attr = (
                f' stroke="{roles[shape.stroke_role]}" '
                f'stroke-width="{shape.stroke_width:g}"'
                if shape.stroke_role
                else ""
            )
            rx_attr = f' rx="{shape.rx:g}"' if shape.rx > 0.0 else ""
            body.append(
                f'<rect x="{r.x:.2f}" y="{r.y:.2f}" width="{r.width:.2f}" '
                f'height="{r.height:.2f}" fill="{fill}"{stroke_attr}{rx_attr}/>'
            )

        for local_arrow in pb.box.local_arrows:
            col = roles[local_arrow.role]
            start = local_arrow.start.translate(pb.x, pb.y)
            tip = local_arrow.tip.translate(pb.x, pb.y)
            head = _geometry.make_arrowhead(start, tip)
            body.append(
                f'<circle cx="{start.x:.2f}" cy="{start.y:.2f}" '
                f'r="{_geometry.DOT_RADIUS:g}" fill="{col}"/>'
                f'<line x1="{start.x:.2f}" y1="{start.y:.2f}" '
                f'x2="{tip.x - _geometry.ARROW_LENGTH * 0.55:.2f}" '
                f'y2="{tip.y:.2f}" stroke="{col}" '
                f'stroke-width="{_geometry.STROKE_WIDTH:g}"/>'
                f'<polygon points="{head.polygon_points()}" fill="{col}"/>'
            )

        for run in pb.box.texts:
            safe_text = svg._sanitize_xml_text(run.text)
            if not safe_text:
                continue
            col = roles[run.role]
            glyphs = engine.shape_run(safe_text, run.style)
            u_scale = run.style.size_px / upem
            pen_x = pb.x + run.x
            base_y = pb.y + run.y
            uses: list[str] = []
            for glyph in glyphs:
                gkey = (run.style.variations, glyph.glyph_id)
                gid_ref = defs_map.get(gkey)
                if gid_ref is None:
                    d_str = engine.glyph_outline_svg(
                        glyph.glyph_id, run.style.variations
                    )
                    gid_ref = f"g{len(defs_map)}"
                    defs_map[gkey] = gid_ref
                    if d_str:
                        defs_paths.append(f'<path id="{gid_ref}" d="{d_str}"/>')
                        non_empty_glyphs.add(gid_ref)
                if gid_ref in non_empty_glyphs:
                    gx = pen_x + glyph.x_offset
                    gy = base_y - glyph.y_offset
                    uses.append(
                        f'<use href="#{gid_ref}" '
                        f'transform="translate({gx:.3f},{gy:.3f}) '
                        f'scale({u_scale:.6f})"/>'
                    )
                pen_x += glyph.x_advance
            if uses:
                body.append(f'<g fill="{col}">{"".join(uses)}</g>')

    def _emit_edge(edge: routing.RoutedEdge) -> None:
        col = roles["arrow" if edge.is_active else "inactiveArrow"]
        body.append(
            f'<circle cx="{edge.dot.x:.2f}" cy="{edge.dot.y:.2f}" '
            f'r="{_geometry.DOT_RADIUS:g}" fill="{col}"/>'
            f'<path d="{_xml_escape(edge.path_d)}" fill="none" stroke="{col}" '
            f'stroke-width="{_geometry.STROKE_WIDTH:g}" '
            'stroke-linecap="round" stroke-linejoin="round"/>'
        )
        if edge.trunk_id is None:
            body.append(
                f'<polygon points="{_xml_escape(edge.arrowhead.polygon_points())}" '
                f'fill="{col}"/>'
            )

    def _emit_trunk(trunk: routing.SharedTrunk) -> None:
        col = roles["arrow" if trunk.is_active else "inactiveArrow"]
        body.append(
            f'<path d="{_xml_escape(trunk.path_d)}" fill="none" stroke="{col}" '
            f'stroke-width="{_geometry.STROKE_WIDTH:g}" '
            'stroke-linecap="round" stroke-linejoin="round"/>'
        )
        if trunk.arrowhead is not None:
            body.append(
                f'<polygon points="{_xml_escape(trunk.arrowhead.polygon_points())}" '
                f'fill="{col}"/>'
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

    header = (
        '<svg xmlns="http://www.w3.org/2000/svg" '
        f'viewBox="{bounds.x:.4f} {bounds.y:.4f} {vb_w:.4f} {vb_h:.4f}" '
        f'width="{width_px}" height="{height_px}">'
    )
    parts = [header]
    if defs_paths:
        parts.append(f"<defs>{''.join(defs_paths)}</defs>")
    parts.extend(body)
    parts.append("</svg>")
    return "".join(parts)


def _rasterize_base_png(
    diagram: routing.RoutedDiagram,
    *,
    theme: themes.Theme,
    canvas_bounds: measure.Rect | None,
    font_source: fonts.FontSource | None,
    scale: float,
    color_mode: output.RasterColorMode,
    transparent: bool,
    max_pixels: int,
    max_dim: int | None,
    fmt_label: str,
) -> tuple[bytes, measure.Rect, int, int, svg.DiagramDescription]:
    """Validate typography & bounds, then rasterize diagram to base PNG.

    Returns:
        Tuple ``(png_bytes, bounds, width_px, height_px, description)``.

    Raises:
        ValidationError: If theme typography mismatches or bounds fail caps.
        RasterError: If ``resvg_py`` is missing or rasterization fails.
    """
    measured_typo = diagram.laid_out.measured.typography
    if theme.typography != measured_typo:
        raise errors.ValidationError(
            f"Theme {theme.name!r} typography does not match diagram's "
            "measured typography; re-run measurement and layout before "
            "rendering with a different TypographySpec."
        )
    bounds = (
        canvas_bounds
        if canvas_bounds is not None
        else routing.compute_union_bounds((diagram,), padding=4.0)
    )
    width_px, height_px = _validate_and_compute_pixel_size(
        bounds,
        scale=scale,
        max_pixels=max_pixels,
        max_dim=max_dim,
        fmt_label=fmt_label,
    )
    resvg_py = _import_resvg()
    static_svg = _build_static_outline_svg(
        diagram,
        theme=theme,
        bounds=bounds,
        width_px=width_px,
        height_px=height_px,
        scale=scale,
        color_mode=color_mode,
        transparent=transparent,
        font_source=font_source,
    )
    try:
        png_bytes = bytes(
            resvg_py.svg_to_bytes(
                svg_string=static_svg,
                skip_system_fonts=True,
            )
        )
    except Exception as exc:
        raise errors.RasterError(
            f"Failed to rasterize {fmt_label} output: {exc}"
        ) from exc

    step = diagram.laid_out.measured.step
    desc = svg.describe_step(step, include_types=step.include_types)
    return (png_bytes, bounds, width_px, height_px, desc)


def render_png(
    diagram: routing.RoutedDiagram,
    *,
    theme: themes.Theme,
    options: output.PngOptions | None = None,
    canvas_bounds: measure.Rect | None = None,
    font_source: fonts.FontSource | None = None,
) -> output.RenderedDiagram:
    """Render ``diagram`` as an encoded PNG ``RenderedDiagram``.

    Args:
        diagram: Routed diagram geometry.
        theme: Active theme matching ``diagram`` typography.
        options: Optional ``PngOptions``.
        canvas_bounds: Optional shared multi-step canvas bounds.
        font_source: Optional immutable ``FontSource``.

    Returns:
        Encoded PNG ``RenderedDiagram``.
    """
    opts = options if options is not None else output.PngOptions()
    png_bytes, bounds, width_px, height_px, desc = _rasterize_base_png(
        diagram,
        theme=theme,
        canvas_bounds=canvas_bounds,
        font_source=font_source,
        scale=opts.scale,
        color_mode=opts.color_mode,
        transparent=opts.background == "transparent",
        max_pixels=opts.max_pixels,
        max_dim=None,
        fmt_label="PNG",
    )
    if opts.include_metadata:
        png_bytes = _splice_png_itxt(png_bytes, desc, opts.lang)
    return output.RenderedDiagram(
        data=png_bytes,
        format="png",
        mime_type="image/png",
        extension=".png",
        width=bounds.width,
        height=bounds.height,
        width_px=width_px,
        height_px=height_px,
        description=desc,
    )


def render_webp(
    diagram: routing.RoutedDiagram,
    *,
    theme: themes.Theme,
    options: output.WebpOptions | None = None,
    canvas_bounds: measure.Rect | None = None,
    font_source: fonts.FontSource | None = None,
) -> output.RenderedDiagram:
    """Render ``diagram`` as an encoded WebP ``RenderedDiagram``.

    Args:
        diagram: Routed diagram geometry.
        theme: Active theme matching ``diagram`` typography.
        options: Optional ``WebpOptions``.
        canvas_bounds: Optional shared multi-step canvas bounds.
        font_source: Optional immutable ``FontSource``.

    Returns:
        Encoded WebP ``RenderedDiagram``.

    Raises:
        RasterError: If Pillow encoding fails.
    """
    opts = options if options is not None else output.WebpOptions()
    image_mod = _import_pillow_image()
    png_bytes, bounds, width_px, height_px, desc = _rasterize_base_png(
        diagram,
        theme=theme,
        canvas_bounds=canvas_bounds,
        font_source=font_source,
        scale=opts.scale,
        color_mode=opts.color_mode,
        transparent=opts.background == "transparent",
        max_pixels=opts.max_pixels,
        max_dim=_WEBP_MAX_DIM,
        fmt_label="WebP",
    )
    buf = io.BytesIO()
    try:
        with image_mod.open(io.BytesIO(png_bytes)) as img:
            save_kwargs: dict[str, Any] = {
                "format": "WEBP",
                "lossless": opts.lossless,
                "quality": opts.resolved_quality,
                "method": opts.method,
            }
            if opts.include_metadata:
                save_kwargs["xmp"] = _make_xmp_bytes(desc, opts.lang)
            if opts.background == "transparent":
                img.save(buf, **save_kwargs)
            else:
                with contextlib.closing(img.convert("RGB")) as rgb_img:
                    rgb_img.save(buf, **save_kwargs)
    except Exception as exc:
        raise errors.RasterError(
            f"Failed to encode WebP output: {exc}"
        ) from exc

    return output.RenderedDiagram(
        data=buf.getvalue(),
        format="webp",
        mime_type="image/webp",
        extension=".webp",
        width=bounds.width,
        height=bounds.height,
        width_px=width_px,
        height_px=height_px,
        description=desc,
    )


def render_jpeg(
    diagram: routing.RoutedDiagram,
    *,
    theme: themes.Theme,
    options: output.JpegOptions | None = None,
    canvas_bounds: measure.Rect | None = None,
    font_source: fonts.FontSource | None = None,
) -> output.RenderedDiagram:
    """Render ``diagram`` as an encoded JPEG ``RenderedDiagram``.

    Args:
        diagram: Routed diagram geometry.
        theme: Active theme matching ``diagram`` typography.
        options: Optional ``JpegOptions``.
        canvas_bounds: Optional shared multi-step canvas bounds.
        font_source: Optional immutable ``FontSource``.

    Returns:
        Encoded JPEG ``RenderedDiagram``.

    Raises:
        RasterError: If Pillow encoding fails.
    """
    opts = options if options is not None else output.JpegOptions()
    image_mod = _import_pillow_image()
    png_bytes, bounds, width_px, height_px, desc = _rasterize_base_png(
        diagram,
        theme=theme,
        canvas_bounds=canvas_bounds,
        font_source=font_source,
        scale=opts.scale,
        color_mode=opts.color_mode,
        transparent=False,
        max_pixels=opts.max_pixels,
        max_dim=_JPEG_MAX_DIM,
        fmt_label="JPEG",
    )
    buf = io.BytesIO()
    try:
        with (
            image_mod.open(io.BytesIO(png_bytes)) as img,
            contextlib.closing(img.convert("RGB")) as rgb_img,
        ):
            save_kwargs: dict[str, Any] = {
                "format": "JPEG",
                "quality": opts.quality,
                "subsampling": opts.subsampling,
                "progressive": opts.progressive,
                "optimize": opts.optimize,
            }
            if opts.include_metadata:
                save_kwargs["xmp"] = _make_xmp_bytes(desc, opts.lang)
            rgb_img.save(buf, **save_kwargs)
    except Exception as exc:
        raise errors.RasterError(
            f"Failed to encode JPEG output: {exc}"
        ) from exc

    return output.RenderedDiagram(
        data=buf.getvalue(),
        format="jpeg",
        mime_type="image/jpeg",
        extension=".jpg",
        width=bounds.width,
        height=bounds.height,
        width_px=width_px,
        height_px=height_px,
        description=desc,
    )
