"""Cross-platform font metrics engine backed by bundled Recursive VF.

Measures text runs in SVG user units using ``uharfbuzz`` and ``fontTools`` so
box widths, baselines, and ink bounds are identical across macOS, Linux, and
Windows without depending on system-installed fonts or rasterizer hinting.
"""

import functools
import io
import math
import threading
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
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


def _count_grapheme_clusters(segment: str) -> tuple[int, int]:
    """Count ``(wide_clusters, narrow_clusters)`` in a ``.notdef`` text slice.

    Groups combining marks, variation selectors, skin-tone modifiers, ZWJ
    sequences, and regional-indicator flag pairs so multi-codepoint emoji count
    as one visible glyph rather than one per code point.

    Args:
        segment: Substring mapped to ``.notdef`` glyphs.

    Returns:
        Tuple ``(wide_count, narrow_count)`` of visual fallback clusters.
    """
    if not segment:
        return (0, 0)
    wide = 0
    narrow = 0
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
        if cluster_wide:
            wide += 1
        else:
            narrow += 1
    return (wide, narrow)


class FontMetricsEngine:
    """Thread-safe cross-platform font metrics engine using HarfBuzz.

    Loads a pinned variable or static SFNT font, validates requested variation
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
            font_bytes: Optional raw TTF/OTF bytes.
            font_path: Optional path to a TTF/OTF file.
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

        try:
            tt_font = ttLib.TTFont(io.BytesIO(raw_bytes))
            blob = _HB.Blob(raw_bytes)
            self._face: Any = _HB.Face(blob)
        except Exception as exc:
            raise errors.FontMetricsError(
                f"Failed to parse OpenType font data: {exc}"
            ) from exc

        self._upem: int = int(self._face.upem)
        if self._upem <= 0:
            raise errors.FontMetricsError(
                f"Font has invalid unitsPerEm: {self._upem}."
            )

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

        tt_font.close()

        self._lock = threading.Lock()
        self._hb_fonts: dict[tuple[tuple[str, float], ...], Any] = {}
        self._measure_cached = functools.lru_cache(maxsize=cache_maxsize)(
            self._measure_uncached
        )
        self._vertical_cached = functools.lru_cache(maxsize=256)(
            self._vertical_uncached
        )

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
                    start_cluster = int(info.cluster)
                    end_idx = idx + 1
                    while (
                        end_idx < num_glyphs and infos[end_idx].codepoint == 0
                    ):
                        end_idx += 1
                    end_cluster = (
                        int(infos[end_idx].cluster)
                        if end_idx < num_glyphs
                        else len(text)
                    )
                    lo = min(start_cluster, end_cluster)
                    hi = max(start_cluster, end_cluster)
                    wide, narrow = _count_grapheme_clusters(text[lo:hi])
                    fallback_adv = (wide * 1.0 + narrow * 0.6) * size_px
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
