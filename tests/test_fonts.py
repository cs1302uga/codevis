import concurrent.futures
import hashlib
from importlib import resources

import pytest

from pycodevis import errors, fonts


def test_bundled_recursive_sha256_and_axes() -> None:
    data = (
        resources
        .files("pycodevis.assets")
        .joinpath(fonts.BUNDLED_FONT_FILENAME)
        .read_bytes()
    )
    assert hashlib.sha256(data).hexdigest() == fonts.BUNDLED_FONT_SHA256

    engine = fonts.default_font_engine()
    assert engine.units_per_em == 1000
    axes = engine.available_axes()
    assert set(axes) == {"MONO", "CASL", "wght", "slnt", "CRSV"}
    assert axes["MONO"] == (0.0, 0.0, 1.0)
    assert axes["wght"] == (300.0, 300.0, 1000.0)


def test_font_style_canonical_equality_and_validation() -> None:
    s1 = fonts.FontStyle(
        family="Recursive",
        size_px=12.0,
        variations=(("wght", 400.0), ("MONO", 1.0)),
        features=(("liga", 0), ("calt", 1)),
    )
    s2 = fonts.FontStyle(
        family="Recursive",
        size_px=12.0,
        variations=(("MONO", 1.0), ("wght", 400.0)),
        features=(("calt", 1), ("liga", 0)),
    )
    assert s1 == s2
    assert hash(s1) == hash(s2)
    assert s1.css_variation_settings() == '"MONO" 1, "wght" 400'

    with pytest.raises(errors.FontMetricsError):
        fonts.FontStyle(family="Recursive", size_px=0.0)
    with pytest.raises(errors.FontMetricsError):
        fonts.FontStyle(family="Recursive", size_px=float("nan"))
    with pytest.raises(errors.FontMetricsError):
        fonts.FontStyle(
            family="Recursive",
            size_px=12.0,
            variations=(("MONO", float("inf")),),
        )


def test_recursive_sans_vs_mono_metrics_and_upem_scaling() -> None:
    engine = fonts.default_font_engine()
    sans_12 = fonts.FontStyle(
        family="Recursive",
        size_px=12.0,
        variations=(("MONO", 0.0), ("wght", 400.0)),
    )
    mono_12 = fonts.FontStyle(
        family="Recursive",
        size_px=12.0,
        variations=(("MONO", 1.0), ("wght", 400.0)),
    )
    mono_24 = fonts.FontStyle(
        family="Recursive",
        size_px=24.0,
        variations=(("MONO", 1.0), ("wght", 400.0)),
    )

    # Exact upem=1000 linear vector scaling (never /64 off-by-2x bug).
    m12 = engine.measure_text("iiii", mono_12)
    m24 = engine.measure_text("iiii", mono_24)
    assert m24.advance_width == pytest.approx(2.0 * m12.advance_width)

    # Recursive Mono gives uniform advance across narrow 'i' and wide 'W'.
    mono_i = engine.measure_text("iiii", mono_12).advance_width
    mono_w = engine.measure_text("WWWW", mono_12).advance_width
    assert mono_i == pytest.approx(mono_w)
    # 600 font units per em for Recursive Mono -> 4 * 0.6 * 12 = 28.8 px.
    assert mono_i == pytest.approx(28.8, rel=0.02)

    # Recursive Sans is proportional ('WWWW' is wider than 'iiii').
    sans_i = engine.measure_text("iiii", sans_12).advance_width
    sans_w = engine.measure_text("WWWW", sans_12).advance_width
    assert sans_w > sans_i * 1.8

    # Vertical metrics from OS/2 (950 ascender, 250 descender, 700 capHeight).
    vm = engine.vertical_metrics(mono_12)
    assert vm.ascender == pytest.approx(11.4, abs=0.2)
    assert vm.descender == pytest.approx(3.0, abs=0.2)
    assert vm.line_height == pytest.approx(14.4, abs=0.2)
    assert vm.cap_height == pytest.approx(8.4, abs=0.2)


def test_notdef_emoji_zwj_clusters_and_empty_text() -> None:
    engine = fonts.default_font_engine()
    mono_10 = fonts.FontStyle(
        family="Recursive",
        size_px=10.0,
        variations=(("MONO", 1.0), ("wght", 400.0)),
    )

    empty = engine.measure_text("", mono_10)
    assert empty.advance_width == pytest.approx(0.0)
    assert empty.ink_left == pytest.approx(0.0)
    assert empty.ink_right == pytest.approx(0.0)

    # Multi-codepoint ZWJ family emoji counts as 1 wide cluster (10 px), not 4+.
    family = engine.measure_text("👨‍👩‍👧‍👦", mono_10)
    assert family.advance_width == pytest.approx(10.0)

    # Regional-indicator flag counts as 1 wide cluster (10 px).
    flag = engine.measure_text("🇺🇸", mono_10)
    assert flag.advance_width == pytest.approx(10.0)


def test_axis_validation_thread_safety_and_bounded_cache() -> None:
    engine = fonts.FontMetricsEngine(cache_maxsize=16)
    bad_axis = fonts.FontStyle(
        family="Recursive",
        size_px=12.0,
        variations=(("wdth", 100.0),),
    )
    with pytest.raises(errors.FontMetricsError):
        engine.measure_text("hello", bad_axis)

    out_of_range = fonts.FontStyle(
        family="Recursive",
        size_px=12.0,
        variations=(("MONO", 2.0),),
    )
    with pytest.raises(errors.FontMetricsError):
        engine.measure_text("hello", out_of_range)

    sans = fonts.FontStyle(
        family="Recursive",
        size_px=12.0,
        variations=(("MONO", 0.0), ("wght", 400.0)),
    )
    mono = fonts.FontStyle(
        family="Recursive",
        size_px=12.0,
        variations=(("MONO", 1.0), ("wght", 400.0)),
    )
    expected_sans = engine.measure_text("iiWW", sans).advance_width
    expected_mono = engine.measure_text("iiWW", mono).advance_width
    assert expected_sans != expected_mono

    def _worker(index: int) -> bool:
        style = sans if index % 2 == 0 else mono
        expected = expected_sans if index % 2 == 0 else expected_mono
        got = engine.measure_text("iiWW", style).advance_width
        return abs(got - expected) < 1e-6

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_worker, range(64)))
    assert all(results)

    for i in range(40):
        engine.measure_text(f"item-{i}", mono)
    assert engine.cache_info().currsize <= 16
