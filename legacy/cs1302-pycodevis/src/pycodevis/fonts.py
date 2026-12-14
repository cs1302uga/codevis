"""Cross-platform font metrics engine backed by bundled Recursive VF.

Measures text runs in SVG user units using ``uharfbuzz`` and ``fontTools`` so
box widths, baselines, and ink bounds are identical across macOS, Linux, and
Windows without depending on system-installed fonts or rasterizer hinting.
"""

import functools
import hashlib
import io
import math
import re
import threading
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

import uharfbuzz
from fontTools import ttLib

from pycodevis import errors

# uharfbuzz exports Cython symbols via `from ._harfbuzz import *` without .pyi
# stubs; bind through a typed boundary handle for static type checking.
_HB: Any = uharfbuzz

BUNDLED_FONT_FILENAME = "Recursive_VF_1.085.ttf"
BUNDLED_FONT_SHA256 = (
    "653221ca467f4732fe6856ac493f6c409e9f56a7674abe36b2364acc89796f7c"
)

_USE_TYPO_METRICS_BIT = 1 << 7
_ZWJ = "\u200d"
_VARIATION_SELECTORS = frozenset(("\ufe0e", "\ufe0f"))
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _canonicalize_pairs[V](
    pairs: tuple[tuple[str, V], ...],
) -> tuple[tuple[str, V], ...]:
    """Return tag/value pairs deduplicated and sorted by tag."""
    deduped: dict[str, V] = {}
    for tag, value in pairs:
        deduped[tag] = value
    return tuple(sorted(deduped.items(), key=lambda item: item[0]))


@dataclass(frozen=True)
class FontStyle:
    """Immutable, hashable font specification for shaping and SVG styling.

    Attributes:
        family: Primary CSS font-family stack (e.g., ``"Recursive"``).
        size_px: Font size in SVG CSS pixels (finite and strictly positive).
        variations: Canonical sorted OpenType variation axis settings such as
            ``(("MONO", 1.0), ("wght", 400.0))``.
        features: Canonical sorted OpenType feature flags such as
            ``(("liga", 0),)``.
    """

    family: str
    size_px: float
    variations: tuple[tuple[str, float], ...] = ()
    features: tuple[tuple[str, int], ...] = ()

    def __post_init__(self) -> None:
        """Validate ``size_px`` and canonicalize variation/feature tuples.

        Raises:
            FontMetricsError: If ``size_px`` is not finite and positive or if
                any variation value is non-finite.
        """
        if not math.isfinite(self.size_px) or self.size_px <= 0.0:
            raise errors.FontMetricsError(
                f"Font size must be finite and positive; got {self.size_px!r}."
            )
        for axis, value in self.variations:
            if not math.isfinite(value):
                raise errors.FontMetricsError(
                    f"Variation axis {axis!r} must be finite; got {value!r}."
                )
        object.__setattr__(
            self,
            "variations",
            _canonicalize_pairs(
                tuple((tag, float(val)) for tag, val in self.variations)
            ),
        )
        object.__setattr__(
            self,
            "features",
            _canonicalize_pairs(
                tuple((tag, int(val)) for tag, val in self.features)
            ),
        )

    def css_variation_settings(self) -> str:
        """Format OpenType variation axes as a CSS property value.

        Returns:
            Comma-separated CSS ``font-variation-settings`` string, or
            ``"normal"`` when no axes are specified.
        """
        if not self.variations:
            return "normal"
        parts: list[str] = []
        for tag, value in self.variations:
            formatted = str(int(value)) if value.is_integer() else f"{value:g}"
            parts.append(f'"{tag}" {formatted}')
        return ", ".join(parts)


@dataclass(frozen=True)
class FontSource:
    """Immutable, picklable SFNT font resource identity and bytes.

    Engine-created sources contain uncompressed TTF/OTF data, including when
    the input was WOFF2. The digest identifies these stored bytes, not the
    original compressed file. Normalization may differ across fontTools
    versions; restoring an existing source preserves its bytes unchanged.

    Attributes:
        family: Preferred typographic family name (SFNT ``nameID 16``, falling
            back to ``nameID 1``).
        sha256: Lowercase 64-character hex SHA-256 digest of ``data``.
        data: Raw TTF/OTF font bytes (excluded from ``repr`` and equality).
    """

    family: str
    sha256: str
    data: bytes = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        """Validate ``data`` and verify ``sha256`` matches ``data``.

        Raises:
            FontMetricsError: If ``data`` is not ``bytes``, ``sha256`` is not a
                64-character lowercase hex digest, or the digest does not match
                ``data``.
        """
        if not isinstance(self.data, bytes):
            raise errors.FontMetricsError(
                f"FontSource.data must be bytes; got {type(self.data).__name__}."
            )
        if not isinstance(self.sha256, str) or not _SHA256_HEX_RE.fullmatch(
            self.sha256
        ):
            raise errors.FontMetricsError(
                f"FontSource.sha256 must be a 64-character lowercase hex "
                f"digest; got {self.sha256!r}."
            )
        actual = hashlib.sha256(self.data).hexdigest()
        if actual != self.sha256:
            raise errors.FontMetricsError(
                f"FontSource.sha256 mismatch: expected {self.sha256}, "
                f"actual {actual}."
            )

    def __reduce__(self) -> tuple[Any, tuple[Any, ...]]:
        """Pickle bundled Recursive VF as a tiny singleton reference.

        Returns:
            Pickle reduction tuple.
        """
        if self.sha256 == BUNDLED_FONT_SHA256:
            return (bundled_font_source, ())
        return (FontSource, (self.family, self.sha256, self.data))


@dataclass(frozen=True)
class PositionedGlyph:
    """Single shaped glyph placement in SVG pixel units.

    Attributes:
        glyph_id: OpenType glyph ID (``0`` for ``.notdef`` fallback runs).
        x_advance: Horizontal logical advance in SVG pixels.
        x_offset: Horizontal glyph offset from pen origin in SVG pixels.
        y_offset: Vertical glyph offset (positive upward) in SVG pixels.
    """

    glyph_id: int
    x_advance: float
    x_offset: float
    y_offset: float


def _extract_sfnt_family(tt_font: ttLib.TTFont) -> str:
    """Extract preferred typographic family name (nameID 16, else nameID 1).

    Returns:
        Extracted family name, or empty string if absent.
    """
    if "name" not in tt_font:
        return ""
    name_table: Any = tt_font["name"]
    for name_id in (16, 1):
        val = name_table.getDebugName(name_id)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


@functools.lru_cache(maxsize=1)
def bundled_font_source() -> FontSource:
    """Return the singleton ``FontSource`` for bundled Recursive VF.

    Returns:
        Frozen ``FontSource`` for ``Recursive_VF_1.085.ttf``.
    """
    raw = (
        resources
        .files("pycodevis.assets")
        .joinpath(BUNDLED_FONT_FILENAME)
        .read_bytes()
    )
    digest = hashlib.sha256(raw).hexdigest()
    return FontSource(family="Recursive", sha256=digest, data=raw)


@dataclass(frozen=True)
class VerticalMetrics:
    """Font-wide vertical metrics scaled to SVG pixels.

    Attributes:
        ascender: Distance above the baseline (positive).
        descender: Distance below the baseline (positive magnitude).
        line_gap: Recommended inter-line leading gap (non-negative).
        line_height: Total line-box height ``ascender + descender + line_gap``.
        cap_height: Capital letter height above the baseline.
    """

    ascender: float
    descender: float
    line_gap: float
    line_height: float
    cap_height: float


@dataclass(frozen=True)
class TextMeasurement:
    """Separated logical-advance and ink-box measurements for a shaped run.

    Attributes:
        advance_width: Total horizontal logical advance in SVG pixels.
        ink_left: Leftmost painted ink coordinate relative to pen origin
            (may be negative for overhangs).
        ink_right: Rightmost painted ink coordinate relative to pen origin.
        ink_top: Highest painted ink coordinate relative to baseline
            (negative is above baseline).
        ink_bottom: Lowest painted ink coordinate relative to baseline
            (positive is below baseline).
        baseline_offset: Vertical offset from line-box top to baseline.
    """

    advance_width: float
    ink_left: float
    ink_right: float
    ink_top: float
    ink_bottom: float
    baseline_offset: float


def _is_regional_indicator(ch: str) -> bool:
    """Return whether ``ch`` is a Unicode Regional Indicator Symbol."""
    code = ord(ch)
    return 0x1F1E6 <= code <= 0x1F1FF


def _is_skin_tone_modifier(ch: str) -> bool:
    """Return whether ``ch`` is an emoji Fitzpatrick skin-tone modifier."""
    code = ord(ch)
    return 0x1F3FB <= code <= 0x1F3FF


def _is_wide_or_emoji(ch: str) -> bool:
    """Return whether ``ch`` should receive wide (1 em) fallback advance."""
    code = ord(ch)
    if code > 0xFFFF:
        return True
    if unicodedata.east_asian_width(ch) in {"W", "F"}:
        return True
    return 0x2600 <= code <= 0x27BF


def _grapheme_em_widths(segment: str) -> tuple[float, ...]:
    """Return per-cluster fallback advance multipliers (em) for ``segment``.

    Groups combining marks, variation selectors, skin-tone modifiers, ZWJ
    sequences, and regional-indicator flag pairs so multi-codepoint emoji count
    as one visible glyph (``1.0`` em) and narrow scripts count as ``0.6`` em.

    Args:
        segment: Substring mapped to ``.notdef`` glyphs.

    Returns:
        Tuple of per-grapheme-cluster advance widths in em units.
    """
    if not segment:
        return ()
    widths: list[float] = []
    idx = 0
    length = len(segment)
    while idx < length:
        ch = segment[idx]
        cluster_wide = _is_wide_or_emoji(ch)
        is_ri = _is_regional_indicator(ch)
        idx += 1
        if is_ri and idx < length and _is_regional_indicator(segment[idx]):
            idx += 1
            cluster_wide = True
        while idx < length:
            nxt = segment[idx]
            cat = unicodedata.category(nxt)
            if (
                cat in {"Mn", "Me"}
                or nxt in _VARIATION_SELECTORS
                or _is_skin_tone_modifier(nxt)
                or nxt == "\u20e3"
            ):
                if nxt == "\ufe0f" or _is_skin_tone_modifier(nxt):
                    cluster_wide = True
                idx += 1
                continue
            if nxt == _ZWJ and idx + 1 < length:
                idx += 2
                cluster_wide = True
                continue
            break
        widths.append(1.0 if cluster_wide else 0.6)
    return tuple(widths)


def _notdef_run_slice(
    text: str,
    infos: Any,
    start_idx: int,
    end_idx: int,
    *,
    is_rtl: bool,
) -> str:
    """Slice the logical substring covered by a contiguous ``.notdef`` run.

    Handles both LTR (non-decreasing HarfBuzz clusters) and RTL (non-increasing
    HarfBuzz clusters) buffers without double-counting shared clusters.

    Args:
        text: Full input string passed to HarfBuzz.
        infos: ``buf.glyph_infos`` sequence from HarfBuzz.
        start_idx: Inclusive start index of the ``.notdef`` run in ``infos``.
        end_idx: Exclusive end index of the ``.notdef`` run in ``infos``.
        is_rtl: Whether ``buf.direction == "rtl"``.

    Returns:
        Logical slice of ``text`` belonging to ``infos[start_idx:end_idx]``.
    """
    num_glyphs = len(infos)
    if is_rtl:
        lo = int(infos[end_idx - 1].cluster)
        hi = int(infos[start_idx - 1].cluster) if start_idx > 0 else len(text)
    else:
        lo = int(infos[start_idx].cluster)
        hi = int(infos[end_idx].cluster) if end_idx < num_glyphs else len(text)
    if hi <= lo:
        return ""
    return text[lo:hi]


def _normalize_font_bytes(data: bytes) -> bytes:
    """Decode single-face WOFF2 to SFNT; preserve existing TTF/OTF bytes.

    Container metadata/private blocks are discarded. Upstream fontTools
    decompression limits remain enabled; these are not a process resource
    sandbox for hostile font uploads.

    Returns:
        Uncompressed SFNT bytes, unchanged for existing TTF/OTF inputs.

    Raises:
        FontMetricsError: If the container is unsupported or decoding fails.
    """
    if data[:4] == b"wOFF":
        raise errors.FontMetricsError(
            "WOFF1 fonts are not supported; use TTF/OTF or WOFF2."
        )
    if data[:4] == b"ttcf" or (data[:4] == b"wOF2" and data[4:8] == b"ttcf"):
        raise errors.FontMetricsError(
            "Font collections are not supported; provide a single-face font."
        )
    if data[:4] != b"wOF2":
        return data
    try:
        with ttLib.TTFont(
            io.BytesIO(data), recalcTimestamp=False, recalcBBoxes=False
        ) as font:
            font.flavor = None
            font.flavorData = None
            output = io.BytesIO()
            font.save(output, reorderTables=True)
            return output.getvalue()
    except ImportError as exc:
        raise errors.FontMetricsError(
            "WOFF2 decoding requires Brotli; reinstall cs1302-pycodevis "
            "with its required fonttools[woff] dependency."
        ) from exc
    except Exception as exc:
        raise errors.FontMetricsError(
            f"Failed to decode WOFF2 font data: {exc}"
        ) from exc


class FontMetricsEngine:
    """Thread-safe cross-platform font metrics engine using HarfBuzz.

    Loads a variable or static TTF/OTF or WOFF2 font, validates variation
    axes against ``fvar``, and caches vertical and shaped-run metrics in a
    bounded LRU cache.
    """

    def __init__(
        self,
        *,
        font_bytes: bytes | None = None,
        font_path: Path | None = None,
        cache_maxsize: int = 8192,
    ) -> None:
        """Initialize the metrics engine from bundled or explicit font data.

        Args:
            font_bytes: Optional TTF/OTF or WOFF2 bytes. WOFF2 is normalized
                to SFNT once; existing SFNT bytes are preserved unchanged.
            font_path: Optional path to a TTF/OTF or WOFF2 file. The format
                is detected from its contents, not its filename extension.
            cache_maxsize: Maximum entries retained in the text measurement
                LRU cache.

        Raises:
            FontMetricsError: If both ``font_bytes`` and ``font_path`` are
                supplied, or if the font file cannot be loaded.
        """
        if font_bytes is not None and font_path is not None:
            raise errors.FontMetricsError(
                "Specify at most one of font_bytes or font_path."
            )
        if font_bytes is not None:
            raw_bytes = font_bytes
        elif font_path is not None:
            try:
                raw_bytes = font_path.read_bytes()
            except OSError as exc:
                raise errors.FontMetricsError(
                    f"Failed to read font file {font_path}: {exc}"
                ) from exc
        else:
            raw_bytes = (
                resources
                .files("pycodevis.assets")
                .joinpath(BUNDLED_FONT_FILENAME)
                .read_bytes()
            )

        raw_bytes = _normalize_font_bytes(raw_bytes)
        try:
            with ttLib.TTFont(io.BytesIO(raw_bytes)) as tt_font:
                blob = _HB.Blob(raw_bytes)
                self._face: Any = _HB.Face(blob)
                self._upem: int = int(self._face.upem)
                self._glyph_count: int = int(self._face.glyph_count)
                if self._upem <= 0:
                    raise errors.FontMetricsError(
                        f"Font has invalid unitsPerEm: {self._upem}."
                    )

                if self._glyph_count <= 0:
                    raise errors.FontMetricsError("Font has no usable glyphs.")

                axes: dict[str, tuple[float, float, float]] = {}
                if "fvar" in tt_font:
                    fvar: Any = tt_font["fvar"]
                    for axis in fvar.axes:
                        axes[str(axis.axisTag)] = (
                            float(axis.minValue),
                            float(axis.defaultValue),
                            float(axis.maxValue),
                        )
                self._axes: dict[str, tuple[float, float, float]] = axes

                self._os2_use_typo: bool = False
                self._os2_typo: tuple[float, float, float] | None = None
                self._os2_win: tuple[float, float] | None = None
                self._os2_cap_height: float | None = None
                if "OS/2" in tt_font:
                    os2: Any = tt_font["OS/2"]
                    self._os2_use_typo = bool(
                        int(os2.fsSelection) & _USE_TYPO_METRICS_BIT
                    )
                    self._os2_typo = (
                        float(os2.sTypoAscender),
                        float(os2.sTypoDescender),
                        float(os2.sTypoLineGap),
                    )
                    self._os2_win = (
                        float(os2.usWinAscent),
                        float(os2.usWinDescent),
                    )
                    cap = getattr(os2, "sCapHeight", 0)
                    if cap and cap > 0:
                        self._os2_cap_height = float(cap)

                self._hhea_metrics: tuple[float, float, float] | None = None
                if "hhea" in tt_font:
                    hhea: Any = tt_font["hhea"]
                    self._hhea_metrics = (
                        float(hhea.ascent),
                        float(hhea.descent),
                        float(hhea.lineGap),
                    )

                family_name = _extract_sfnt_family(tt_font)
        except errors.FontMetricsError:
            raise
        except Exception as exc:
            raise errors.FontMetricsError(
                f"Failed to parse OpenType font data: {exc}"
            ) from exc

        raw_sha = hashlib.sha256(raw_bytes).hexdigest()
        self._font_source = (
            bundled_font_source()
            if raw_sha == BUNDLED_FONT_SHA256
            else FontSource(
                family=family_name or "Unknown",
                sha256=raw_sha,
                data=raw_bytes,
            )
        )

        self._lock = threading.Lock()
        self._hb_fonts: dict[tuple[tuple[str, float], ...], Any] = {}
        self._outline_cache: dict[
            tuple[tuple[tuple[str, float], ...], int], str
        ] = {}
        self._measure_cached = functools.lru_cache(maxsize=cache_maxsize)(
            self._measure_uncached
        )
        self._vertical_cached = functools.lru_cache(maxsize=256)(
            self._vertical_uncached
        )

    @property
    def font_source(self) -> FontSource:
        """Immutable SFNT font resource backing this metrics engine."""
        return self._font_source

    @property
    def units_per_em(self) -> int:
        """Font units per em (``head.unitsPerEm``)."""
        return self._upem

    def available_axes(self) -> Mapping[str, tuple[float, float, float]]:
        """Return ``axis_tag -> (min, default, max)`` for variable axes.

        Returns:
            Read-only mapping of available ``fvar`` axes.
        """
        return dict(self._axes)

    def _validate_variations(
        self,
        variations: tuple[tuple[str, float], ...],
    ) -> None:
        """Validate requested variation axes against the loaded font.

        Args:
            variations: Canonical ``(axis_tag, value)`` pairs.

        Raises:
            FontMetricsError: If an axis is absent or out of range.
        """
        for axis, value in variations:
            if axis not in self._axes:
                raise errors.FontMetricsError(
                    f"Unknown variation axis {axis!r}; available axes: "
                    f"{sorted(self._axes)}."
                )
            lo, _default, hi = self._axes[axis]
            if not (lo <= value <= hi):
                raise errors.FontMetricsError(
                    f"Variation axis {axis!r}={value} out of range "
                    f"[{lo}, {hi}]."
                )

    def _get_hb_font(
        self,
        variations: tuple[tuple[str, float], ...],
    ) -> Any:
        """Return a HarfBuzz font configured for ``variations`` (lock held).

        Args:
            variations: Validated canonical variation settings.

        Returns:
            ``uharfbuzz.Font`` scaled at ``(upem, upem)`` with ``variations``.
        """
        hb_font = self._hb_fonts.get(variations)
        if hb_font is None:
            hb_font = _HB.Font(self._face)
            hb_font.scale = (self._upem, self._upem)
            if variations:
                hb_font.set_variations(dict(variations))
            self._hb_fonts[variations] = hb_font
        return hb_font

    def vertical_metrics(self, style: FontStyle) -> VerticalMetrics:
        """Compute font-wide vertical metrics scaled to ``style.size_px``.

        Args:
            style: Font style specifying size and variation axes.

        Returns:
            ``VerticalMetrics`` in SVG pixel units.

        Raises:
            FontMetricsError: If ``style`` specifies invalid variation axes.
        """
        self._validate_variations(style.variations)
        return self._vertical_cached(style.size_px, style.variations)

    def _vertical_uncached(
        self,
        size_px: float,
        variations: tuple[tuple[str, float], ...],
    ) -> VerticalMetrics:
        """Compute uncached vertical metrics with OS/2 -> hhea -> Win fallback.

        Args:
            size_px: Font size in SVG pixels.
            variations: Validated canonical variation settings.

        Returns:
            Scaled ``VerticalMetrics``.
        """
        scale = size_px / float(self._upem)
        with self._lock:
            hb_font = self._get_hb_font(variations)
            extents = hb_font.get_font_extents("ltr")

        asc_fu = float(extents.ascender)
        desc_fu = float(extents.descender)
        gap_fu = float(extents.line_gap)

        if asc_fu <= 0.0 and desc_fu >= 0.0:
            if self._os2_use_typo and self._os2_typo is not None:
                asc_fu, desc_fu, gap_fu = self._os2_typo
            elif self._hhea_metrics is not None:
                asc_fu, desc_fu, gap_fu = self._hhea_metrics
            elif self._os2_win is not None:
                win_asc, win_desc = self._os2_win
                asc_fu, desc_fu, gap_fu = win_asc, -win_desc, 0.0
            else:
                asc_fu = 0.8 * float(self._upem)
                desc_fu = -0.2 * float(self._upem)
                gap_fu = 0.0

        ascender = max(0.0, asc_fu * scale)
        descender = abs(desc_fu) * scale
        line_gap = max(0.0, gap_fu * scale)
        line_height = ascender + descender + line_gap
        cap_height = (
            self._os2_cap_height * scale
            if self._os2_cap_height is not None
            else 0.7 * size_px
        )
        return VerticalMetrics(
            ascender=ascender,
            descender=descender,
            line_gap=line_gap,
            line_height=line_height,
            cap_height=cap_height,
        )

    def measure_text(self, text: str, style: FontStyle) -> TextMeasurement:
        """Shape and measure ``text`` in SVG pixel units.

        Args:
            text: Text run to shape as a single logical run.
            style: Font style specifying size, variation axes, and features.

        Returns:
            ``TextMeasurement`` with logical advance and ink bounding box.

        Raises:
            FontMetricsError: If ``style`` specifies invalid variation axes.
        """
        self._validate_variations(style.variations)
        return self._measure_cached(
            text,
            style.size_px,
            style.variations,
            style.features,
        )

    def _measure_uncached(
        self,
        text: str,
        size_px: float,
        variations: tuple[tuple[str, float], ...],
        features: tuple[tuple[str, int], ...],
    ) -> TextMeasurement:
        """Shape ``text`` via HarfBuzz and compute exact advance and ink box.

        Args:
            text: Text run to shape.
            size_px: Font size in SVG pixels.
            variations: Validated canonical variation settings.
            features: Canonical OpenType feature flags.

        Returns:
            Scaled ``TextMeasurement``.
        """
        vmetrics = self._vertical_cached(size_px, variations)
        baseline_offset = vmetrics.ascender + (vmetrics.line_gap / 2.0)
        if not text:
            return TextMeasurement(
                advance_width=0.0,
                ink_left=0.0,
                ink_right=0.0,
                ink_top=0.0,
                ink_bottom=0.0,
                baseline_offset=baseline_offset,
            )

        scale = size_px / float(self._upem)
        feature_dict = {tag: bool(val) for tag, val in features}

        with self._lock:
            hb_font = self._get_hb_font(variations)
            buf = _HB.Buffer()
            buf.add_str(text)
            buf.guess_segment_properties()
            _HB.shape(hb_font, buf, feature_dict or None)
            infos = buf.glyph_infos
            positions = buf.glyph_positions
            is_rtl = buf.direction == "rtl"

            pen_x = 0.0
            ink_left = math.inf
            ink_right = -math.inf
            ink_top = math.inf
            ink_bottom = -math.inf

            idx = 0
            num_glyphs = len(infos)
            while idx < num_glyphs:
                info = infos[idx]
                if info.codepoint == 0:
                    end_idx = idx + 1
                    while (
                        end_idx < num_glyphs and infos[end_idx].codepoint == 0
                    ):
                        end_idx += 1
                    em_widths = _grapheme_em_widths(
                        _notdef_run_slice(
                            text, infos, idx, end_idx, is_rtl=is_rtl
                        )
                    )
                    if em_widths:
                        fallback_adv = sum(em_widths) * size_px
                        ink_left = min(ink_left, pen_x)
                        ink_right = max(ink_right, pen_x + fallback_adv)
                        ink_top = min(ink_top, -vmetrics.ascender)
                        ink_bottom = max(ink_bottom, vmetrics.descender)
                        pen_x += fallback_adv
                    idx = end_idx
                    continue

                pos = positions[idx]
                x_off = float(pos.x_offset) * scale
                y_off = float(pos.y_offset) * scale
                x_adv = float(pos.x_advance) * scale

                glyph_extents = hb_font.get_glyph_extents(info.codepoint)
                if glyph_extents is not None:
                    gx0 = pen_x + x_off + float(glyph_extents.x_bearing) * scale
                    gx1 = gx0 + float(glyph_extents.width) * scale
                    gy_top = -(y_off + float(glyph_extents.y_bearing) * scale)
                    gy_bot = gy_top - float(glyph_extents.height) * scale
                    ink_left = min(ink_left, min(gx0, gx1))
                    ink_right = max(ink_right, max(gx0, gx1))
                    ink_top = min(ink_top, min(gy_top, gy_bot))
                    ink_bottom = max(ink_bottom, max(gy_top, gy_bot))

                pen_x += x_adv
                idx += 1

        if not math.isfinite(ink_left):
            ink_left = 0.0
            ink_right = pen_x
            ink_top = 0.0
            ink_bottom = 0.0

        return TextMeasurement(
            advance_width=pen_x,
            ink_left=ink_left,
            ink_right=ink_right,
            ink_top=ink_top,
            ink_bottom=ink_bottom,
            baseline_offset=baseline_offset,
        )

    def shape_run(
        self,
        text: str,
        style: FontStyle,
    ) -> tuple[PositionedGlyph, ...]:
        """Shape ``text`` into positioned glyphs matching ``measure_text``.

        Preserves exact HarfBuzz advances, variation axes, OpenType features,
        and grapheme-cluster fallback advances for ``.notdef`` runs.

        Args:
            text: Text run to shape.
            style: Font style specifying size, variation axes, and features.

        Returns:
            Ordered tuple of ``PositionedGlyph`` placements in SVG pixels.

        Raises:
            FontMetricsError: If ``style`` specifies invalid variation axes.
        """
        self._validate_variations(style.variations)
        if not text:
            return ()

        scale = style.size_px / float(self._upem)
        feature_dict = {tag: bool(val) for tag, val in style.features}
        out: list[PositionedGlyph] = []

        with self._lock:
            hb_font = self._get_hb_font(style.variations)
            buf = _HB.Buffer()
            buf.add_str(text)
            buf.guess_segment_properties()
            _HB.shape(hb_font, buf, feature_dict or None)
            infos = buf.glyph_infos
            positions = buf.glyph_positions
            is_rtl = buf.direction == "rtl"

            idx = 0
            num_glyphs = len(infos)
            while idx < num_glyphs:
                info = infos[idx]
                if info.codepoint == 0:
                    end_idx = idx + 1
                    while (
                        end_idx < num_glyphs and infos[end_idx].codepoint == 0
                    ):
                        end_idx += 1
                    em_widths = _grapheme_em_widths(
                        _notdef_run_slice(
                            text, infos, idx, end_idx, is_rtl=is_rtl
                        )
                    )
                    for em_w in em_widths:
                        out.append(
                            PositionedGlyph(
                                glyph_id=0,
                                x_advance=em_w * style.size_px,
                                x_offset=0.0,
                                y_offset=0.0,
                            )
                        )
                    idx = end_idx
                    continue

                pos = positions[idx]
                out.append(
                    PositionedGlyph(
                        glyph_id=int(info.codepoint),
                        x_advance=float(pos.x_advance) * scale,
                        x_offset=float(pos.x_offset) * scale,
                        y_offset=float(pos.y_offset) * scale,
                    )
                )
                idx += 1
        return tuple(out)

    def glyph_outline_svg(
        self,
        glyph_id: int,
        variations: tuple[tuple[str, float], ...] = (),
    ) -> str:
        """Return SVG path ``d`` commands for ``glyph_id`` in y-down font units.

        Results are cached per ``(variations, glyph_id)`` so repeated glyphs
        across multi-step traces or batch exports extract outlines once.

        Args:
            glyph_id: OpenType glyph ID.
            variations: Canonical variation axis pairs.

        Returns:
            SVG path ``d`` string in y-down font units (empty for blank glyphs).

        Raises:
            FontMetricsError: If ``glyph_id`` is out of range or ``variations``
                contains unknown, non-finite, or out-of-range axes.
        """
        if (
            isinstance(glyph_id, bool)
            or not isinstance(glyph_id, int)
            or glyph_id < 0
            or glyph_id >= self._glyph_count
        ):
            raise errors.FontMetricsError(
                f"glyph_id must be an int in [0, {self._glyph_count - 1}]; "
                f"got {glyph_id!r}."
            )
        for axis, value in variations:
            if (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(value)
            ):
                raise errors.FontMetricsError(
                    f"Variation axis {axis!r} must be finite; got {value!r}."
                )
        canonical_vars = _canonicalize_pairs(
            tuple((tag, float(val)) for tag, val in variations)
        )
        self._validate_variations(canonical_vars)
        key = (canonical_vars, glyph_id)
        with self._lock:
            cached = self._outline_cache.get(key)
            if cached is not None:
                return cached
            hb_font = self._get_hb_font(canonical_vars)
            cmds: list[str] = []

            def _move_to(x: float, y: float, _st: Any) -> None:
                cmds.append(f"M{x:g} {-y:g}")

            def _line_to(x: float, y: float, _st: Any) -> None:
                cmds.append(f"L{x:g} {-y:g}")

            def _quad_to(
                cx: float, cy: float, x: float, y: float, _st: Any
            ) -> None:
                cmds.append(f"Q{cx:g} {-cy:g} {x:g} {-y:g}")

            def _cubic_to(
                c1x: float,
                c1y: float,
                c2x: float,
                c2y: float,
                x: float,
                y: float,
                _st: Any,
            ) -> None:
                cmds.append(f"C{c1x:g} {-c1y:g} {c2x:g} {-c2y:g} {x:g} {-y:g}")

            def _close_path(_st: Any) -> None:
                cmds.append("Z")

            draw_funcs = _HB.DrawFuncs()
            draw_funcs.set_move_to_func(_move_to)
            draw_funcs.set_line_to_func(_line_to)
            draw_funcs.set_quadratic_to_func(_quad_to)
            draw_funcs.set_cubic_to_func(_cubic_to)
            draw_funcs.set_close_path_func(_close_path)
            hb_font.draw_glyph(glyph_id, draw_funcs)
            path_d = "".join(cmds)
            if len(self._outline_cache) >= 8192:
                self._outline_cache.clear()
            self._outline_cache[key] = path_d
            return path_d

    def cache_info(self) -> Any:
        """Return LRU cache statistics for text measurements.

        Returns:
            ``functools._CacheInfo`` for the text measurement cache.
        """
        return self._measure_cached.cache_info()


@functools.lru_cache(maxsize=1)
def default_font_engine() -> FontMetricsEngine:
    """Return the shared default ``FontMetricsEngine`` backed by Recursive VF.

    Returns:
        Singleton ``FontMetricsEngine`` loaded from bundled Recursive VF.
    """
    return FontMetricsEngine()


@functools.lru_cache(maxsize=8)
def font_engine_for_source(source: FontSource) -> FontMetricsEngine:
    """Return a cached ``FontMetricsEngine`` matching ``source``.

    Args:
        source: Immutable ``FontSource`` carried on a ``RoutedScene``.

    Returns:
        Shared ``default_font_engine()`` for bundled Recursive VF, or a cached
        custom ``FontMetricsEngine`` initialized from ``source.data``.
    """
    if source.sha256 == BUNDLED_FONT_SHA256:
        return default_font_engine()
    return FontMetricsEngine(font_bytes=source.data)
