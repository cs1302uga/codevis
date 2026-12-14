"""Core theme types, typography defaults, WCAG contrast helpers, and registry."""

from dataclasses import dataclass, field
from typing import Literal, Protocol

from pycodevis import fonts, registry

type ColorMode = Literal["light", "dark", "auto", "adaptive"]

COLOR_MODES: tuple[ColorMode, ...] = ("light", "dark", "auto", "adaptive")

SANS_FALLBACK_STACK = 'Recursive, "DejaVu Sans", Arial, sans-serif'
MONO_FALLBACK_STACK = 'Recursive, "DejaVu Sans Mono", monospace'


@dataclass(frozen=True)
class Palette:
    """Eleven semantic paint roles for a single light or dark color mode.

    Attributes:
        canvas: Diagram outer background color.
        stack: Inactive stack frame and static-fields background color.
        active_stack: Highlighted active stack frame background color.
        object: Heap object table background color.
        value: Value-box cell background color.
        text: Primary text color.
        muted: Secondary metadata text color (types, indices, heap headers).
        border: Frame, table, and value-box border color.
        arrow: Active reference arrow and dot color.
        inactive_arrow: Muted reference arrow color from inactive frames.
        special: Highlight text color for ``this`` and ``Return value``.
    """

    canvas: str
    stack: str
    active_stack: str
    object: str
    value: str
    text: str
    muted: str
    border: str
    arrow: str
    inactive_arrow: str
    special: str

    def as_css_roles(self) -> tuple[tuple[str, str], ...]:
        """Return ``(css_role_name, hex_color)`` pairs matching CSS custom vars.

        Returns:
            Tuple of 11 ``(camelCase_role, hex_color)`` pairs.
        """
        return (
            ("canvas", self.canvas),
            ("stack", self.stack),
            ("activeStack", self.active_stack),
            ("object", self.object),
            ("value", self.value),
            ("text", self.text),
            ("muted", self.muted),
            ("border", self.border),
            ("arrow", self.arrow),
            ("inactiveArrow", self.inactive_arrow),
            ("special", self.special),
        )


@dataclass(frozen=True)
class TypographySpec:
    """Font styles assigning Recursive Sans and Mono to diagram roles.

    Attributes:
        section_header: Style for section headings such as ``Static fields``.
        frame_header: Style for stack frame headers such as ``main:5``.
        type_label: Style for declared variable and field type labels.
        heap_header: Style for heap headers such as ``Person@92 (length 5)``.
        array_index: Style for array index header labels.
        var_name: Style for variable, static, field, and map key names.
        value_text: Style for scalar and literal values inside value boxes.
        object_id: Style for compact-string and text-memory-label object IDs.
    """

    section_header: fonts.FontStyle
    frame_header: fonts.FontStyle
    type_label: fonts.FontStyle
    heap_header: fonts.FontStyle
    array_index: fonts.FontStyle
    var_name: fonts.FontStyle
    value_text: fonts.FontStyle
    object_id: fonts.FontStyle


def default_typography() -> TypographySpec:
    """Construct the default Recursive Sans + Recursive Mono typography.

    Uses Recursive Sans (``MONO=0``) for structural headers, types, and array
    indices, and Recursive Mono (``MONO=1``) for code identifiers and values.

    Returns:
        Frozen ``TypographySpec`` configured for Recursive v1.085.
    """
    sans_regular = (("MONO", 0.0), ("wght", 400.0))
    sans_medium = (("MONO", 0.0), ("wght", 600.0))
    mono_regular = (("MONO", 1.0), ("wght", 400.0))
    return TypographySpec(
        section_header=fonts.FontStyle(
            family=SANS_FALLBACK_STACK,
            size_px=13.0,
            variations=sans_medium,
        ),
        frame_header=fonts.FontStyle(
            family=SANS_FALLBACK_STACK,
            size_px=13.0,
            variations=sans_medium,
        ),
        type_label=fonts.FontStyle(
            family=SANS_FALLBACK_STACK,
            size_px=10.5,
            variations=sans_regular,
        ),
        heap_header=fonts.FontStyle(
            family=SANS_FALLBACK_STACK,
            size_px=10.5,
            variations=sans_medium,
        ),
        array_index=fonts.FontStyle(
            family=SANS_FALLBACK_STACK,
            size_px=9.5,
            variations=sans_regular,
        ),
        var_name=fonts.FontStyle(
            family=MONO_FALLBACK_STACK,
            size_px=12.5,
            variations=mono_regular,
        ),
        value_text=fonts.FontStyle(
            family=MONO_FALLBACK_STACK,
            size_px=11.0,
            variations=mono_regular,
        ),
        object_id=fonts.FontStyle(
            family=MONO_FALLBACK_STACK,
            size_px=10.5,
            variations=mono_regular,
        ),
    )


class Theme(Protocol):
    """Swappable theme seam supplying light/dark palettes and typography.

    Attributes:
        name: Unique theme identifier.
        light: Light-mode semantic ``Palette``.
        dark: Dark-mode semantic ``Palette``.
        typography: Canonical ``TypographySpec`` used for measurement and SVG.
    """

    @property
    def name(self) -> str:
        """Unique theme identifier."""
        ...

    @property
    def light(self) -> Palette:
        """Light-mode semantic palette."""
        ...

    @property
    def dark(self) -> Palette:
        """Dark-mode semantic palette."""
        ...

    @property
    def typography(self) -> TypographySpec:
        """Canonical typography specification."""
        ...


@dataclass(frozen=True)
class ThemeSpec:
    """Concrete frozen implementation of the ``Theme`` protocol.

    Attributes:
        name: Unique theme identifier.
        light: Light-mode semantic ``Palette``.
        dark: Dark-mode semantic ``Palette``.
        typography: Canonical ``TypographySpec``.
    """

    name: str
    light: Palette
    dark: Palette
    typography: TypographySpec = field(default_factory=default_typography)


def _hex_to_rgb(hex_color: str) -> tuple[float, float, float]:
    """Parse ``#RRGGBB`` into sRGB channels normalized to ``[0.0, 1.0]``.

    Args:
        hex_color: Six-digit hex color string starting with ``"#"``.

    Returns:
        Tuple ``(r, g, b)`` normalized to ``[0.0, 1.0]``.

    Raises:
        ValueError: If ``hex_color`` is not a valid ``#RRGGBB`` string.
    """
    cleaned = hex_color.strip()
    if len(cleaned) != 7 or not cleaned.startswith("#"):
        raise ValueError(f"Expected #RRGGBB hex color; got {hex_color!r}.")
    r = int(cleaned[1:3], 16) / 255.0
    g = int(cleaned[3:5], 16) / 255.0
    b = int(cleaned[5:7], 16) / 255.0
    return (r, g, b)


def _linearize_channel(channel: float) -> float:
    """Convert an sRGB channel in ``[0, 1]`` to WCAG relative luminance.

    Args:
        channel: sRGB channel value in ``[0.0, 1.0]``.

    Returns:
        Linearized channel intensity.
    """
    if channel <= 0.04045:
        return channel / 12.92
    return ((channel + 0.055) / 1.055) ** 2.4


def relative_luminance(hex_color: str) -> float:
    """Compute WCAG 2.2 relative luminance for ``hex_color``.

    Args:
        hex_color: ``#RRGGBB`` hex color string.

    Returns:
        Relative luminance in ``[0.0, 1.0]``.
    """
    r, g, b = _hex_to_rgb(hex_color)
    return (
        0.2126 * _linearize_channel(r)
        + 0.7152 * _linearize_channel(g)
        + 0.0722 * _linearize_channel(b)
    )


def contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    """Compute WCAG 2.2 contrast ratio between ``fg_hex`` and ``bg_hex``.

    Args:
        fg_hex: Foreground ``#RRGGBB`` hex color.
        bg_hex: Background ``#RRGGBB`` hex color.

    Returns:
        Contrast ratio in ``[1.0, 21.0]``.
    """
    lum1 = relative_luminance(fg_hex)
    lum2 = relative_luminance(bg_hex)
    lighter = max(lum1, lum2)
    darker = min(lum1, lum2)
    return (lighter + 0.05) / (darker + 0.05)


def verify_palette_contrast(
    palette: Palette,
    *,
    min_text: float = 7.0,
    min_non_text: float = 3.0,
) -> tuple[str, ...]:
    """Verify WCAG contrast across text and non-text semantic roles.

    Checks ``text``, ``muted``, and ``special`` against all five surfaces
    (``canvas``, ``stack``, ``active_stack``, ``object``, ``value``) at
    ``min_text``, and checks ``border``, ``arrow``, and ``inactive_arrow``
    against structural surfaces at ``min_non_text``.

    Args:
        palette: Semantic ``Palette`` to check.
        min_text: Minimum text contrast ratio (default ``7.0`` for WCAG AAA).
        min_non_text: Minimum non-text contrast ratio (default ``3.0`` for
            WCAG AA).

    Returns:
        Tuple of violation messages (empty when compliant).
    """
    violations: list[str] = []
    surfaces = (
        ("canvas", palette.canvas),
        ("stack", palette.stack),
        ("active_stack", palette.active_stack),
        ("object", palette.object),
        ("value", palette.value),
    )
    text_roles = (
        ("text", palette.text),
        ("muted", palette.muted),
        ("special", palette.special),
    )
    for role_name, fg in text_roles:
        for surf_name, bg in surfaces:
            ratio = contrast_ratio(fg, bg)
            if ratio < min_text:
                violations.append(
                    f"{role_name} ({fg}) on {surf_name} ({bg}): "
                    f"{ratio:.2f}:1 < {min_text:.1f}:1"
                )

    non_text_surfaces = surfaces[:4]
    non_text_roles = (
        ("border", palette.border),
        ("arrow", palette.arrow),
        ("inactive_arrow", palette.inactive_arrow),
    )
    for role_name, fg in non_text_roles:
        for surf_name, bg in non_text_surfaces:
            ratio = contrast_ratio(fg, bg)
            if ratio < min_non_text:
                violations.append(
                    f"{role_name} ({fg}) on {surf_name} ({bg}): "
                    f"{ratio:.2f}:1 < {min_non_text:.1f}:1"
                )
    return tuple(violations)


theme_registry: registry.Registry[Theme] = registry.Registry("theme")


def register_theme(theme: Theme, *, replace: bool = False) -> None:
    """Register a custom theme in the default ``theme_registry``.

    Args:
        theme: Theme adapter satisfying the ``Theme`` protocol.
        replace: When ``True``, overwrite an existing theme with the same name.
    """
    theme_registry.register(theme, replace=replace)


def get_theme(name: str) -> Theme:
    """Look up a registered theme by name.

    Args:
        name: Registered theme name (e.g., ``"default"`` or
            ``"high-contrast"``).

    Returns:
        Registered ``Theme`` adapter.
    """
    return theme_registry.get(name)


def list_themes() -> tuple[str, ...]:
    """List registered theme names in sorted order.

    Returns:
        Sorted tuple of registered theme names.
    """
    return theme_registry.names()
