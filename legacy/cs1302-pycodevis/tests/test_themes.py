import pytest

from pycodevis import themes


def test_builtin_themes_registered() -> None:
    assert themes.list_themes() == ("default", "high-contrast")
    assert themes.get_theme("default") == themes.DEFAULT_THEME
    assert themes.get_theme("high-contrast") == themes.HIGH_CONTRAST_THEME


@pytest.mark.parametrize(
    ("theme_name", "min_text", "min_non_text"),
    [
        ("default", 7.0, 3.0),
        ("high-contrast", 7.0, 4.5),
    ],
)
def test_builtin_palettes_meet_wcag_contrast(
    theme_name: str,
    min_text: float,
    min_non_text: float,
) -> None:
    theme = themes.get_theme(theme_name)
    light_violations = themes.verify_palette_contrast(
        theme.light,
        min_text=min_text,
        min_non_text=min_non_text,
    )
    dark_violations = themes.verify_palette_contrast(
        theme.dark,
        min_text=min_text,
        min_non_text=min_non_text,
    )
    assert light_violations == ()
    assert dark_violations == ()


def test_high_contrast_primary_text_exceeds_ten_to_one() -> None:
    hc = themes.HIGH_CONTRAST_THEME
    for palette in (hc.light, hc.dark):
        for bg in (
            palette.canvas,
            palette.stack,
            palette.active_stack,
            palette.object,
            palette.value,
        ):
            assert themes.contrast_ratio(palette.text, bg) >= 10.0


def test_contrast_ratio_rejects_bad_hex() -> None:
    assert themes.contrast_ratio("#000000", "#ffffff") == pytest.approx(21.0)
    with pytest.raises(ValueError):
        themes.contrast_ratio("white", "#000000")
