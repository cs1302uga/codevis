"""Unified multi-format output IR, typed options, and lazy format registry.

Defines ``RenderedDiagram``, the open ``OutputOptions`` protocol, built-in
typed option classes (``SvgOptions``, ``PngOptions``, ``WebpOptions``,
``JpegOptions``), and the symmetric ``output_registry`` without eagerly
importing optional raster dependencies (``resvg_py`` or ``PIL``).
"""

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

from pycodevis import errors, fonts, measure, registry, routing, svg, themes

type RasterColorMode = Literal["light", "dark"]
type RasterBackground = Literal["opaque", "transparent"]
type JpegSubsampling = Literal[0, 1, 2]

DEFAULT_MAX_PIXELS = 40_000_000
_ASCII_BCP47_RE = re.compile(r"^[A-Za-z0-9-]+$")

_FORMAT_ALIASES: dict[str, str] = {
    "jpg": "jpeg",
}
_SUFFIX_TO_FORMAT: dict[str, str] = {
    ".svg": "svg",
    ".png": "png",
    ".webp": "webp",
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
}


def normalize_output_format(fmt: str) -> str:
    """Normalize an output format name (e.g., ``"JPG"`` -> ``"jpeg"``).

    Args:
        fmt: Raw format name or alias.

    Returns:
        Canonical lowercase format identifier.

    Raises:
        ValidationError: If ``fmt`` is empty after stripping whitespace.
    """
    cleaned = fmt.strip().lower()
    if not cleaned:
        raise errors.ValidationError("Output format must be non-empty.")
    return _FORMAT_ALIASES.get(cleaned, cleaned)


def format_from_suffix(path: Path | str) -> str | None:
    """Infer canonical output format from ``path``'s filename suffix.

    Args:
        path: Output file path or string.

    Returns:
        Canonical format name if ``path`` has a recognized image extension,
        ``None`` if ``path`` has no suffix.

    Raises:
        ValidationError: If ``path`` has an unrecognized non-empty suffix.
    """
    path_obj = Path(path)
    suffix = path_obj.suffix.lower()
    if not suffix:
        return None
    inferred = _SUFFIX_TO_FORMAT.get(suffix)
    if inferred is None:
        known = ", ".join(sorted(_SUFFIX_TO_FORMAT))
        raise errors.ValidationError(
            f"Unrecognized output file suffix {path_obj.suffix!r}; pass "
            f"--format explicitly or use one of: {known}."
        )
    return inferred


def _validate_raster_common(
    *,
    color_mode: str,
    scale: float,
    max_pixels: int,
    lang: str,
    include_metadata: bool,
    fmt_label: str,
) -> None:
    """Validate fields shared across built-in raster option dataclasses.

    Raises:
        ValidationError: If any shared raster option is invalid.
    """
    if color_mode not in {"light", "dark"}:
        if color_mode in {"auto", "adaptive"}:
            raise errors.ValidationError(
                f"{fmt_label} output does not support dynamic color_mode "
                f"{color_mode!r}; specify 'light' or 'dark'."
            )
        raise errors.ValidationError(
            f"Invalid {fmt_label} color_mode {color_mode!r}; expected 'light' "
            "or 'dark'."
        )
    if (
        isinstance(scale, bool)
        or not isinstance(scale, (int, float))
        or not math.isfinite(scale)
        or scale <= 0.0
    ):
        raise errors.ValidationError(
            f"{fmt_label} scale must be finite and positive; got {scale!r}."
        )
    if (
        isinstance(max_pixels, bool)
        or not isinstance(max_pixels, int)
        or max_pixels < 1
    ):
        raise errors.ValidationError(
            f"{fmt_label} max_pixels must be a positive integer; got "
            f"{max_pixels!r}."
        )
    if not isinstance(include_metadata, bool):
        raise errors.ValidationError(
            f"{fmt_label} include_metadata must be bool; got "
            f"{include_metadata!r}."
        )
    if not isinstance(lang, str) or not _ASCII_BCP47_RE.match(lang):
        raise errors.ValidationError(
            f"{fmt_label} lang must be a non-empty ASCII BCP 47 tag "
            f"(letters, digits, '-'); got {lang!r}."
        )


@runtime_checkable
class OutputOptions(Protocol):
    """Open protocol satisfied by built-in and custom output option types.

    Any custom renderer registered via ``register_output_renderer`` may define
    its own options dataclass implementing ``format``.
    """

    @property
    def format(self) -> str:
        """Canonical registered output format name."""
        ...


@dataclass(frozen=True)
class PngOptions:
    """Presentation and encoding options for PNG output.

    Attributes:
        color_mode: Static palette variant (``"light"`` or ``"dark"``).
        scale: Positive finite pixel scale factor (default ``2.0`` for HiDPI).
        background: ``"opaque"`` (paints theme canvas) or ``"transparent"``.
        include_metadata: Embed UTF-8 ``iTXt`` ``Title`` and ``Description``.
        max_pixels: Maximum allowed pixel count before raising
            ``ValidationError``.
        lang: BCP 47 language tag written to PNG ``iTXt`` chunks.
        format: Read-only canonical output format identifier (``"png"``).
    """

    color_mode: RasterColorMode = "light"
    scale: float = 2.0
    background: RasterBackground = "opaque"
    include_metadata: bool = True
    max_pixels: int = DEFAULT_MAX_PIXELS
    lang: str = "en"
    format: Literal["png"] = field(default="png", init=False)

    def __post_init__(self) -> None:
        """Validate PNG raster options.

        Raises:
            ValidationError: If any option is invalid.
        """
        _validate_raster_common(
            color_mode=self.color_mode,
            scale=self.scale,
            max_pixels=self.max_pixels,
            lang=self.lang,
            include_metadata=self.include_metadata,
            fmt_label="PNG",
        )
        if self.background not in {"opaque", "transparent"}:
            raise errors.ValidationError(
                f"Invalid PNG background {self.background!r}; expected "
                "'opaque' or 'transparent'."
            )


@dataclass(frozen=True)
class WebpOptions:
    """Presentation and encoding options for WebP output.

    Attributes:
        color_mode: Static palette variant (``"light"`` or ``"dark"``).
        scale: Positive finite pixel scale factor (default ``2.0`` for HiDPI).
        background: ``"opaque"`` (paints theme canvas) or ``"transparent"``.
        lossless: Encode lossless WebP (default ``True`` for crisp diagrams).
        quality: Encoder quality ``0..100`` (when ``None``, defaults to ``0``
            for fast lossless compression and ``90`` for lossy encoding).
        method: libwebp compression effort ``0..6`` (default ``1``).
        include_metadata: Embed UTF-8 Dublin Core XMP title and description.
        max_pixels: Maximum allowed pixel count before raising
            ``ValidationError``.
        lang: BCP 47 language tag written to XMP ``xml:lang``.
        format: Read-only canonical output format identifier (``"webp"``).
    """

    color_mode: RasterColorMode = "light"
    scale: float = 2.0
    background: RasterBackground = "opaque"
    lossless: bool = True
    quality: int | None = None
    method: int = 1
    include_metadata: bool = True
    max_pixels: int = DEFAULT_MAX_PIXELS
    lang: str = "en"
    format: Literal["webp"] = field(default="webp", init=False)

    def __post_init__(self) -> None:
        """Validate WebP raster options.

        Raises:
            ValidationError: If any option is invalid.
        """
        _validate_raster_common(
            color_mode=self.color_mode,
            scale=self.scale,
            max_pixels=self.max_pixels,
            lang=self.lang,
            include_metadata=self.include_metadata,
            fmt_label="WebP",
        )
        if self.background not in {"opaque", "transparent"}:
            raise errors.ValidationError(
                f"Invalid WebP background {self.background!r}; expected "
                "'opaque' or 'transparent'."
            )
        if not isinstance(self.lossless, bool):
            raise errors.ValidationError(
                f"WebP lossless must be bool; got {self.lossless!r}."
            )
        if self.quality is not None and (
            isinstance(self.quality, bool)
            or not isinstance(self.quality, int)
            or not (0 <= self.quality <= 100)
        ):
            raise errors.ValidationError(
                f"WebP quality must be an integer in 0..100; got "
                f"{self.quality!r}."
            )
        if (
            isinstance(self.method, bool)
            or not isinstance(self.method, int)
            or not (0 <= self.method <= 6)
        ):
            raise errors.ValidationError(
                f"WebP method must be an integer in 0..6; got {self.method!r}."
            )

    @property
    def resolved_quality(self) -> int:
        """Effective quality value passed to Pillow's WebP encoder."""
        if self.quality is not None:
            return self.quality
        return 0 if self.lossless else 90


@dataclass(frozen=True)
class JpegOptions:
    """Presentation and encoding options for JPEG output.

    JPEG has no alpha channel; diagrams always render onto the opaque theme
    canvas background with 4:4:4 chroma subsampling by default to preserve
    crisp lines and text.

    Attributes:
        color_mode: Static palette variant (``"light"`` or ``"dark"``).
        scale: Positive finite pixel scale factor (default ``2.0`` for HiDPI).
        quality: JPEG quality ``1..100`` (default ``92``).
        subsampling: Chroma subsampling mode (``0`` = 4:4:4, ``1`` = 4:2:2,
            ``2`` = 4:2:0; default ``0``).
        progressive: Emit progressive JPEG (default ``False`` for speed).
        optimize: Run extra Huffman optimization pass (default ``False``).
        include_metadata: Embed UTF-8 Dublin Core XMP title and description.
        max_pixels: Maximum allowed pixel count before raising
            ``ValidationError``.
        lang: BCP 47 language tag written to XMP ``xml:lang``.
        format: Read-only canonical output format identifier (``"jpeg"``).
    """

    color_mode: RasterColorMode = "light"
    scale: float = 2.0
    quality: int = 92
    subsampling: JpegSubsampling = 0
    progressive: bool = False
    optimize: bool = False
    include_metadata: bool = True
    max_pixels: int = DEFAULT_MAX_PIXELS
    lang: str = "en"
    format: Literal["jpeg"] = field(default="jpeg", init=False)

    def __post_init__(self) -> None:
        """Validate JPEG raster options.

        Raises:
            ValidationError: If any option is invalid.
        """
        _validate_raster_common(
            color_mode=self.color_mode,
            scale=self.scale,
            max_pixels=self.max_pixels,
            lang=self.lang,
            include_metadata=self.include_metadata,
            fmt_label="JPEG",
        )
        if (
            isinstance(self.quality, bool)
            or not isinstance(self.quality, int)
            or not (1 <= self.quality <= 100)
        ):
            raise errors.ValidationError(
                f"JPEG quality must be an integer in 1..100; got "
                f"{self.quality!r}."
            )
        if (
            isinstance(self.subsampling, bool)
            or not isinstance(self.subsampling, int)
            or self.subsampling not in {0, 1, 2}
        ):
            raise errors.ValidationError(
                f"JPEG subsampling must be integer 0, 1, or 2; got "
                f"{self.subsampling!r}."
            )
        if not isinstance(self.progressive, bool):
            raise errors.ValidationError(
                f"JPEG progressive must be bool; got {self.progressive!r}."
            )
        if not isinstance(self.optimize, bool):
            raise errors.ValidationError(
                f"JPEG optimize must be bool; got {self.optimize!r}."
            )


type BuiltinOutputOptions = (
    svg.SvgOptions | PngOptions | WebpOptions | JpegOptions
)


def _parse_svg_color_mode(value: str | None) -> themes.ColorMode:
    """Validate and narrow an SVG color mode string.

    Returns:
        Validated ``ColorMode`` literal.

    Raises:
        ValidationError: If ``value`` is not a valid ``ColorMode``.
    """
    if value is None:
        return "adaptive"
    if value == "light":
        return "light"
    if value == "dark":
        return "dark"
    if value == "auto":
        return "auto"
    if value == "adaptive":
        return "adaptive"
    raise errors.ValidationError(
        f"Invalid color_mode {value!r}; expected one of {themes.COLOR_MODES}."
    )


def _parse_raster_color_mode(
    value: str | None,
    fmt_label: str,
) -> RasterColorMode:
    """Validate and narrow a static raster color mode string.

    Returns:
        Validated ``RasterColorMode`` literal (``"light"`` or ``"dark"``).

    Raises:
        ValidationError: If ``value`` is dynamic or unrecognized.
    """
    if value is None or value == "light":
        return "light"
    if value == "dark":
        return "dark"
    if value in {"auto", "adaptive"}:
        raise errors.ValidationError(
            f"{fmt_label} output does not support dynamic color_mode "
            f"{value!r}; specify 'light' or 'dark'."
        )
    raise errors.ValidationError(
        f"Invalid {fmt_label} color_mode {value!r}; expected 'light' or 'dark'."
    )


def _parse_raster_background(
    value: str | None,
    fmt_label: str,
) -> RasterBackground:
    """Validate and narrow a raster background mode string.

    Returns:
        Validated ``RasterBackground`` literal.

    Raises:
        ValidationError: If ``value`` is not ``"opaque"`` or ``"transparent"``.
    """
    if value is None or value == "opaque":
        return "opaque"
    if value == "transparent":
        return "transparent"
    raise errors.ValidationError(
        f"Invalid {fmt_label} background {value!r}; expected 'opaque' or "
        "'transparent'."
    )


def output_options_for(
    fmt: str,
    *,
    color_mode: str | None = None,
    scale: float | None = None,
    id_prefix: str | None = None,
    lang: str = "en",
    background: str | None = None,
    quality: int | None = None,
    lossless: bool | None = None,
    method: int | None = None,
    include_metadata: bool = True,
    max_pixels: int | None = None,
) -> BuiltinOutputOptions:
    """Build a validated built-in output options object for ``fmt``.

    Fails closed when format-incompatible options are supplied (for example,
    ``background="transparent"`` with ``"jpeg"``, ``--background`` with
    ``"svg"``, ``--id-prefix`` with raster formats, or ``--quality`` with
    lossless WebP).

    Args:
        fmt: Output format name or alias (``"svg"``, ``"png"``, ``"webp"``,
            ``"jpeg"``, ``"jpg"``).
        color_mode: Optional palette color mode (defaults to ``"adaptive"``
            for SVG and ``"light"`` for raster formats).
        scale: Optional scale factor (defaults to ``1.0`` for SVG and ``2.0``
            for raster formats).
        id_prefix: SVG ARIA ID prefix (SVG only).
        lang: BCP 47 language tag.
        background: ``"opaque"`` or ``"transparent"`` (PNG/WebP only).
        quality: Quality ``1..100`` for JPEG or lossy WebP.
        lossless: WebP lossless flag (WebP only).
        method: WebP compression effort ``0..6`` (WebP only).
        include_metadata: Embed UTF-8 metadata in raster formats.
        max_pixels: Optional pixel ceiling for raster formats.

    Returns:
        Typed ``SvgOptions``, ``PngOptions``, ``WebpOptions``, or
        ``JpegOptions`` instance.

    Raises:
        ValidationError: If ``fmt`` is unknown or any option is incompatible
            with ``fmt``.
    """
    canonical = normalize_output_format(fmt)
    if canonical == "svg":
        if background is not None:
            raise errors.ValidationError(
                "--background is not supported for SVG output."
            )
        if quality is not None:
            raise errors.ValidationError(
                "--quality is not supported for SVG output."
            )
        if lossless is not None:
            raise errors.ValidationError(
                "--lossless/--lossy is only supported for WebP output."
            )
        if method is not None:
            raise errors.ValidationError(
                "method is only supported for WebP output."
            )
        if max_pixels is not None:
            raise errors.ValidationError(
                "--max-pixels is not supported for SVG output."
            )
        return svg.SvgOptions(
            color_mode=_parse_svg_color_mode(color_mode),
            scale=scale if scale is not None else 1.0,
            id_prefix=id_prefix if id_prefix is not None else "",
            lang=lang,
        )

    if id_prefix is not None:
        raise errors.ValidationError(
            f"--id-prefix is only supported for SVG output, not {canonical!r}."
        )

    eff_scale = scale if scale is not None else 2.0
    eff_max_px = max_pixels if max_pixels is not None else DEFAULT_MAX_PIXELS

    if canonical == "png":
        if quality is not None:
            raise errors.ValidationError(
                "--quality is not supported for PNG output."
            )
        if lossless is not None:
            raise errors.ValidationError(
                "--lossless/--lossy is only supported for WebP output."
            )
        if method is not None:
            raise errors.ValidationError(
                "method is only supported for WebP output."
            )
        return PngOptions(
            color_mode=_parse_raster_color_mode(color_mode, "PNG"),
            scale=eff_scale,
            background=_parse_raster_background(background, "PNG"),
            include_metadata=include_metadata,
            max_pixels=eff_max_px,
            lang=lang,
        )

    if canonical == "webp":
        eff_lossless = True if lossless is None else lossless
        if quality is not None and eff_lossless:
            raise errors.ValidationError(
                "--quality requires --lossy for WebP output (WebP defaults "
                "to lossless)."
            )
        return WebpOptions(
            color_mode=_parse_raster_color_mode(color_mode, "WebP"),
            scale=eff_scale,
            background=_parse_raster_background(background, "WebP"),
            lossless=eff_lossless,
            quality=quality,
            method=method if method is not None else 1,
            include_metadata=include_metadata,
            max_pixels=eff_max_px,
            lang=lang,
        )

    if canonical == "jpeg":
        if background is not None and background != "opaque":
            raise errors.ValidationError(
                "JPEG does not support transparent backgrounds; use 'opaque' "
                "or choose PNG/WebP."
            )
        if lossless is not None:
            raise errors.ValidationError(
                "--lossless/--lossy is only supported for WebP output."
            )
        if method is not None:
            raise errors.ValidationError(
                "method is only supported for WebP output."
            )
        return JpegOptions(
            color_mode=_parse_raster_color_mode(color_mode, "JPEG"),
            scale=eff_scale,
            quality=quality if quality is not None else 92,
            include_metadata=include_metadata,
            max_pixels=eff_max_px,
            lang=lang,
        )

    raise errors.ValidationError(
        f"No built-in output options factory for format {fmt!r}; construct "
        "your custom renderer's options object directly."
    )


@dataclass(frozen=True)
class RenderedDiagram:
    """Encoded diagram output with format metadata and accessible description.

    Attributes:
        data: Encoded UTF-8 SVG or binary raster bytes (omitted from ``repr``).
        format: Canonical lowercase output format identifier.
        mime_type: Standard MIME type (e.g., ``"image/svg+xml"``,
            ``"image/png"``, ``"image/webp"``, ``"image/jpeg"``).
        extension: Canonical file extension including leading dot (e.g.,
            ``".svg"``, ``".png"``, ``".webp"``, ``".jpg"``).
        width: Logical diagram width in SVG user units.
        height: Logical diagram height in SVG user units.
        width_px: Output pixel width for raster formats, or ``None`` for SVG.
        height_px: Output pixel height for raster formats, or ``None`` for SVG.
        description: Cycle-safe structured ``DiagramDescription``.
    """

    data: bytes = field(repr=False)
    format: str
    mime_type: str
    extension: str
    width: float
    height: float
    width_px: int | None
    height_px: int | None
    description: svg.DiagramDescription

    @property
    def is_text(self) -> bool:
        """Whether this rendered payload is a UTF-8 text format."""
        return self.mime_type == "image/svg+xml" or self.mime_type.startswith(
            "text/"
        )

    @property
    def text(self) -> str:
        """Decoded UTF-8 text payload for text formats such as SVG.

        Raises:
            ValidationError: If this rendered output is a binary format.
        """
        if not self.is_text:
            raise errors.ValidationError(
                f"RenderedDiagram with format {self.format!r} "
                f"({self.mime_type}) is binary; access .data instead of .text."
            )
        try:
            return self.data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise errors.ValidationError(
                f"RenderedDiagram {self.format!r} payload is not valid UTF-8: "
                f"{exc}"
            ) from exc

    def save(self, path: Path | str) -> Path:
        """Write encoded bytes to ``path``, creating missing parent directories.

        Args:
            path: Destination file path.

        Returns:
            Resolved ``Path`` written to disk.
        """
        out_path = Path(path).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(self.data)
        return out_path


@runtime_checkable
class OutputRenderer(Protocol):
    """Protocol implemented by built-in and custom output format renderers."""

    @property
    def name(self) -> str:
        """Canonical lowercase registry format name."""
        ...

    @property
    def mime_type(self) -> str:
        """MIME type emitted by this renderer."""
        ...

    @property
    def extension(self) -> str:
        """Canonical filename extension including leading dot."""
        ...

    @property
    def is_text(self) -> bool:
        """Whether this format encodes UTF-8 text rather than binary pixels."""
        ...

    def check_available(self) -> None:
        """Verify runtime dependencies required for this format.

        Raises:
            RasterError: If an optional dependency required for this format is
                not installed.
        """
        ...

    def render(
        self,
        diagram: routing.RoutedDiagram,
        *,
        theme: themes.Theme,
        options: OutputOptions | None = None,
        canvas_bounds: measure.Rect | None = None,
        font_source: fonts.FontSource | None = None,
    ) -> RenderedDiagram:
        """Render ``diagram`` into an encoded ``RenderedDiagram``.

        Args:
            diagram: Routed diagram geometry.
            theme: Active ``Theme`` matching ``diagram``'s typography.
            options: Optional format-specific ``OutputOptions``.
            canvas_bounds: Optional shared union bounds across steps.
            font_source: Optional immutable ``FontSource`` used for text.

        Returns:
            Encoded ``RenderedDiagram``.
        """
        ...


class _SvgOutputRenderer:
    """Built-in accessible SVG output renderer."""

    name: str = "svg"
    mime_type: str = "image/svg+xml"
    extension: str = ".svg"
    is_text: bool = True

    def check_available(self) -> None:
        """SVG rendering uses stdlib only and is always available."""

    def render(
        self,
        diagram: routing.RoutedDiagram,
        *,
        theme: themes.Theme,
        options: OutputOptions | None = None,
        canvas_bounds: measure.Rect | None = None,
        font_source: fonts.FontSource | None = None,
    ) -> RenderedDiagram:
        """Render ``diagram`` as standalone accessible SVG.

        Returns:
            Encoded SVG ``RenderedDiagram``.

        Raises:
            ValidationError: If ``options`` is not ``SvgOptions``.
        """
        _ = font_source
        if options is None:
            svg_opts = svg.SvgOptions()
        elif isinstance(options, svg.SvgOptions):
            svg_opts = options
        else:
            raise errors.ValidationError(
                f"SVG renderer requires SvgOptions; got {type(options).__name__}."
            )
        bounds = (
            canvas_bounds
            if canvas_bounds is not None
            else routing.compute_union_bounds((diagram,), padding=4.0)
        )
        step = diagram.laid_out.measured.step
        desc = svg.describe_step(step, include_types=step.include_types)
        svg_text = svg.render_svg(
            diagram,
            theme=theme,
            options=svg_opts,
            canvas_bounds=bounds,
        )
        return RenderedDiagram(
            data=svg_text.encode("utf-8"),
            format=self.name,
            mime_type=self.mime_type,
            extension=self.extension,
            width=bounds.width,
            height=bounds.height,
            width_px=None,
            height_px=None,
            description=desc,
        )


class _PngOutputRenderer:
    """Built-in lazy PNG output renderer."""

    name: str = "png"
    mime_type: str = "image/png"
    extension: str = ".png"
    is_text: bool = False

    def check_available(self) -> None:
        """Verify optional ``resvg-py`` dependency is installed."""
        from pycodevis import raster

        raster.check_raster_available(needs_pillow=False)

    def render(
        self,
        diagram: routing.RoutedDiagram,
        *,
        theme: themes.Theme,
        options: OutputOptions | None = None,
        canvas_bounds: measure.Rect | None = None,
        font_source: fonts.FontSource | None = None,
    ) -> RenderedDiagram:
        """Render ``diagram`` as PNG bytes via lazy ``pycodevis.raster``.

        Returns:
            Encoded PNG ``RenderedDiagram``.

        Raises:
            ValidationError: If ``options`` is not ``PngOptions``.
        """
        from pycodevis import raster

        if options is None:
            png_opts = PngOptions()
        elif isinstance(options, PngOptions):
            png_opts = options
        else:
            raise errors.ValidationError(
                f"PNG renderer requires PngOptions; got {type(options).__name__}."
            )
        return raster.render_png(
            diagram,
            theme=theme,
            options=png_opts,
            canvas_bounds=canvas_bounds,
            font_source=font_source,
        )


class _WebpOutputRenderer:
    """Built-in lazy WebP output renderer."""

    name: str = "webp"
    mime_type: str = "image/webp"
    extension: str = ".webp"
    is_text: bool = False

    def check_available(self) -> None:
        """Verify optional ``resvg-py`` and ``Pillow`` dependencies."""
        from pycodevis import raster

        raster.check_raster_available(needs_pillow=True)

    def render(
        self,
        diagram: routing.RoutedDiagram,
        *,
        theme: themes.Theme,
        options: OutputOptions | None = None,
        canvas_bounds: measure.Rect | None = None,
        font_source: fonts.FontSource | None = None,
    ) -> RenderedDiagram:
        """Render ``diagram`` as WebP bytes via lazy ``pycodevis.raster``.

        Returns:
            Encoded WebP ``RenderedDiagram``.

        Raises:
            ValidationError: If ``options`` is not ``WebpOptions``.
        """
        from pycodevis import raster

        if options is None:
            webp_opts = WebpOptions()
        elif isinstance(options, WebpOptions):
            webp_opts = options
        else:
            raise errors.ValidationError(
                "WebP renderer requires WebpOptions; got "
                f"{type(options).__name__}."
            )
        return raster.render_webp(
            diagram,
            theme=theme,
            options=webp_opts,
            canvas_bounds=canvas_bounds,
            font_source=font_source,
        )


class _JpegOutputRenderer:
    """Built-in lazy JPEG output renderer."""

    name: str = "jpeg"
    mime_type: str = "image/jpeg"
    extension: str = ".jpg"
    is_text: bool = False

    def check_available(self) -> None:
        """Verify optional ``resvg-py`` and ``Pillow`` dependencies."""
        from pycodevis import raster

        raster.check_raster_available(needs_pillow=True)

    def render(
        self,
        diagram: routing.RoutedDiagram,
        *,
        theme: themes.Theme,
        options: OutputOptions | None = None,
        canvas_bounds: measure.Rect | None = None,
        font_source: fonts.FontSource | None = None,
    ) -> RenderedDiagram:
        """Render ``diagram`` as JPEG bytes via lazy ``pycodevis.raster``.

        Returns:
            Encoded JPEG ``RenderedDiagram``.

        Raises:
            ValidationError: If ``options`` is not ``JpegOptions``.
        """
        from pycodevis import raster

        if options is None:
            jpeg_opts = JpegOptions()
        elif isinstance(options, JpegOptions):
            jpeg_opts = options
        else:
            raise errors.ValidationError(
                "JPEG renderer requires JpegOptions; got "
                f"{type(options).__name__}."
            )
        return raster.render_jpeg(
            diagram,
            theme=theme,
            options=jpeg_opts,
            canvas_bounds=canvas_bounds,
            font_source=font_source,
        )


output_registry: registry.Registry[OutputRenderer] = registry.Registry("output")
output_registry.register(_SvgOutputRenderer())
output_registry.register(_PngOutputRenderer())
output_registry.register(_WebpOutputRenderer())
output_registry.register(_JpegOutputRenderer())


def get_output_renderer(name: str) -> OutputRenderer:
    """Look up a registered output renderer (normalizing aliases like ``jpg``).

    Args:
        name: Registered format name or alias.

    Returns:
        Matching ``OutputRenderer`` instance.

    Raises:
        RegistryError: If no renderer is registered under the canonical name.
        ValidationError: If ``name`` is empty.
    """
    return output_registry.get(normalize_output_format(name))


def register_output_renderer(
    renderer: OutputRenderer,
    *,
    replace: bool = False,
) -> None:
    """Register a custom output format renderer in ``output_registry``.

    Args:
        renderer: Adapter implementing ``OutputRenderer``.
        replace: When ``True``, replace an existing registration with the same
            name.
    """
    output_registry.register(renderer, replace=replace)


def list_output_formats() -> tuple[str, ...]:
    """Return sorted canonical names of all registered output formats.

    Returns:
        Sorted tuple of canonical output format names.
    """
    return output_registry.names()
