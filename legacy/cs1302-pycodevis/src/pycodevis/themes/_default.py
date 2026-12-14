"""Built-in default theme matching ``cs1302-code-visualizer`` WCAG palettes."""

from pycodevis.themes import _base

DEFAULT_LIGHT_PALETTE = _base.Palette(
    canvas="#ffffff",
    stack="#f8f9fb",
    active_stack="#eff3fa",
    object="#e9edf3",
    value="#e6efff",
    text="#1e1e1e",
    muted="#454950",
    border="#718096",
    arrow="#2757dd",
    inactive_arrow="#788496",
    special="#8a1c3a",
)

DEFAULT_DARK_PALETTE = _base.Palette(
    canvas="#131416",
    stack="#1a1c1e",
    active_stack="#1c2736",
    object="#252b34",
    value="#233754",
    text="#cfd0d0",
    muted="#c9cdd3",
    border="#8b98aa",
    arrow="#5ca5ff",
    inactive_arrow="#758397",
    special="#ffd0dc",
)

DEFAULT_THEME = _base.ThemeSpec(
    name="default",
    light=DEFAULT_LIGHT_PALETTE,
    dark=DEFAULT_DARK_PALETTE,
    typography=_base.default_typography(),
)

_base.register_theme(DEFAULT_THEME)
