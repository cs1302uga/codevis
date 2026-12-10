"""Built-in high-contrast theme exceeding WCAG AAA text and AA+ non-text."""

from pycodevis.themes import _base

HIGH_CONTRAST_LIGHT_PALETTE = _base.Palette(
    canvas="#ffffff",
    stack="#f5f5f5",
    active_stack="#ebf2ff",
    object="#eef0f4",
    value="#e8f0ff",
    text="#000000",
    muted="#222222",
    border="#4a5568",
    arrow="#0033cc",
    inactive_arrow="#4a5568",
    special="#7a0026",
)

HIGH_CONTRAST_DARK_PALETTE = _base.Palette(
    canvas="#000000",
    stack="#0d0f12",
    active_stack="#102038",
    object="#161b22",
    value="#142642",
    text="#ffffff",
    muted="#e2e8f0",
    border="#a0aec0",
    arrow="#66b2ff",
    inactive_arrow="#9aa8bc",
    special="#ffbfd0",
)

HIGH_CONTRAST_THEME = _base.ThemeSpec(
    name="high-contrast",
    light=HIGH_CONTRAST_LIGHT_PALETTE,
    dark=HIGH_CONTRAST_DARK_PALETTE,
    typography=_base.default_typography(),
)

_base.register_theme(HIGH_CONTRAST_THEME)
