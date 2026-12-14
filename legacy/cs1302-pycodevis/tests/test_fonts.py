import concurrent.futures
import hashlib
import io
import pickle
import struct
import subprocess
import sys
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
from fontTools import ttLib
from fontTools.ttLib.tables.DefaultTable import DefaultTable
from fontTools.ttLib.woff2 import packBase128

from pycodevis import errors, fonts
from tests._font_fixtures import encode_font, make_font

WOFF2_FIXTURE = (
    Path(__file__).parent / "fixtures/fonts/Recursive_VF_1.085.woff2"
)


@pytest.mark.parametrize("mono,weight", [(0.0, 400.0), (1.0, 700.0)])
def test_woff2_matches_recursive_metrics_and_outlines(
    tmp_path: Path, mono: float, weight: float
) -> None:
    raw = WOFF2_FIXTURE.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "145e9fc086d13403528384bdace7f2a4d5ecef72a2b10a749e99382dbecfce79"
    )
    # Signature, not filename extension, determines the input format.
    path = tmp_path / "font.ttf"
    path.write_bytes(raw)
    reference = fonts.default_font_engine()
    style = fonts.FontStyle(
        "Recursive",
        12.0,
        variations=(("MONO", mono), ("wght", weight), ("slnt", -5.0)),
        features=(("liga", 0),),
    )
    for engine in (
        fonts.FontMetricsEngine(font_bytes=raw),
        fonts.FontMetricsEngine(font_path=path),
    ):
        assert engine.available_axes() == reference.available_axes()
        assert engine.vertical_metrics(style) == reference.vertical_metrics(
            style
        )
        for text in ("iiii", "WWWW", "Hi fi 42"):
            assert engine.measure_text(text, style) == reference.measure_text(
                text, style
            )
            glyphs = engine.shape_run(text, style)
            assert glyphs == reference.shape_run(text, style)
            assert all(g.glyph_id > 0 for g in glyphs)
            for glyph in glyphs:
                assert engine.glyph_outline_svg(
                    glyph.glyph_id, style.variations
                ) == reference.glyph_outline_svg(
                    glyph.glyph_id, style.variations
                )
        source = engine.font_source
        assert source.data[:4] == b"\x00\x01\x00\x00"
        assert source.sha256 == hashlib.sha256(source.data).hexdigest()


@pytest.mark.parametrize("cff", [False, True], ids=["glyf", "cff"])
@pytest.mark.parametrize("variable", [False, True], ids=["static", "variable"])
def test_woff2_outline_formats_and_sfnt_passthrough(
    tmp_path: Path, cff: bool, variable: bool
) -> None:
    with make_font(cff=cff, variable=variable) as font:
        assert ("CFF2" in font) == (cff and variable)
        original = encode_font(font)
        compressed = encode_font(font, "woff2")
    path = tmp_path / "uncompressed.woff2"
    path.write_bytes(original)
    reference = fonts.FontMetricsEngine(font_bytes=original)
    assert reference.font_source.data is original
    assert fonts.FontMetricsEngine(font_path=path).font_source == (
        reference.font_source
    )
    assert reference.font_source.sha256 == hashlib.sha256(original).hexdigest()
    engine = fonts.FontMetricsEngine(font_bytes=compressed)
    assert engine.font_source.data[:4] == original[:4]
    assert engine.available_axes() == reference.available_axes()
    outlines = []
    for weight in (400.0, 700.0) if variable else (None,):
        variations = (("wght", weight),) if weight is not None else ()
        style = fonts.FontStyle("Probe", 12.0, variations=variations)
        assert engine.vertical_metrics(style) == reference.vertical_metrics(
            style
        )
        assert engine.measure_text("AA A", style) == reference.measure_text(
            "AA A", style
        )
        glyphs = engine.shape_run("AA A", style)
        assert glyphs == reference.shape_run("AA A", style)
        outline = engine.glyph_outline_svg(glyphs[0].glyph_id, variations)
        assert outline == reference.glyph_outline_svg(
            glyphs[0].glyph_id, variations
        )
        assert outline
        outlines.append(outline)
    if variable:
        assert outlines[0] != outlines[1]
    else:
        with pytest.raises(errors.FontMetricsError, match="Unknown variation"):
            engine.measure_text(
                "A", fonts.FontStyle("Probe", 12.0, (("wght", 700.0),))
            )


def test_woff2_source_determinism_pickle_and_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = WOFF2_FIXTURE.read_bytes()
    sources = []
    for timestamp in (3_700_000_000, 3_800_000_000):
        monkeypatch.setattr(
            "fontTools.ttLib.tables._h_e_a_d.timestampNow",
            lambda t=timestamp: t,
        )
        sources.append(fonts.FontMetricsEngine(font_bytes=raw).font_source)
    first, second = sources
    assert first == second
    assert first.data == second.data
    restored = pickle.loads(pickle.dumps(first))
    assert restored == first
    assert restored.data == first.data
    assert fonts.font_engine_for_source(
        restored
    ) is fonts.font_engine_for_source(second)
    assert fonts.FontMetricsEngine(font_bytes=first.data).font_source == first
    assert first.sha256 != fonts.BUNDLED_FONT_SHA256
    assert (
        fonts.font_engine_for_source(first) is not fonts.default_font_engine()
    )
    assert first.family == fonts.bundled_font_source().family
    assert len(pickle.dumps(fonts.bundled_font_source())) < 200


@pytest.mark.parametrize("length", [301 * 1024 * 1024, 2 * 1024 * 1024])
def test_woff2_rejects_oversized_declared_stream(length: int) -> None:
    # A one-byte payload claiming an excessive table size/expansion ratio.
    directory = b"\x01" + packBase128(length)
    header = struct.pack(
        ">4s4sIHHIIHHIIIII",
        b"wOF2",
        b"\x00\x01\x00\x00",
        48 + len(directory) + 1,
        1,
        0,
        1,
        1,
        1,
        0,
        0,
        0,
        0,
        0,
        0,
    )
    with pytest.raises(
        errors.FontMetricsError, match="exceeds maximum"
    ) as caught:
        fonts.FontMetricsEngine(font_bytes=header + directory + b"\x00")
    assert caught.value.__cause__ is not None


def test_woff2_advisory_size_and_invalid_inputs(tmp_path: Path) -> None:
    raw = WOFF2_FIXTURE.read_bytes()
    expected = fonts.FontMetricsEngine(font_bytes=raw).font_source
    advisory = raw[:16] + struct.pack(">I", 1) + raw[20:]
    assert fonts.FontMetricsEngine(font_bytes=advisory).font_source == expected
    corrupt = bytearray(raw)
    corrupt[len(corrupt) // 2] ^= 0xFF
    for invalid in (
        b"",
        b"not a font",
        b"wOF2",
        raw[:48],
        raw[:-20],
        raw + b"garbage",
        bytes(corrupt),
    ):
        with pytest.raises(errors.FontMetricsError) as caught:
            fonts.FontMetricsEngine(font_bytes=invalid)
        assert caught.value.__cause__ is not None
    for invalid, message in (
        (b"wOFF", "WOFF1"),
        (b"ttcf", "collections"),
        (b"wOF2ttcf", "collections"),
    ):
        with pytest.raises(errors.FontMetricsError, match=message):
            fonts.FontMetricsEngine(font_bytes=invalid)
    with pytest.raises(errors.FontMetricsError, match="at most one"):
        fonts.FontMetricsEngine(font_bytes=raw, font_path=WOFF2_FIXTURE)
    with pytest.raises(errors.FontMetricsError, match="Failed to read"):
        fonts.FontMetricsEngine(font_path=tmp_path / "missing.ttf")
    with pytest.raises(errors.FontMetricsError, match="Failed to read"):
        fonts.FontMetricsEngine(font_path=tmp_path)


def test_missing_woff2_decoder_keeps_sfnt_usable() -> None:
    # Use a fresh interpreter so fontTools cannot reuse an imported decoder.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import importlib.abc
import sys
class BlockBrotli(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname in {"brotli", "brotlicffi", "_brotli"}:
            raise ModuleNotFoundError(fullname)
sys.meta_path.insert(0, BlockBrotli())
from pathlib import Path
from pycodevis import fonts, errors
assert fonts.default_font_engine().units_per_em == 1000
try:
    fonts.FontMetricsEngine(font_path=Path(sys.argv[1]))
except errors.FontMetricsError as exc:
    assert "Brotli" in str(exc) and "fonttools[woff]" in str(exc)
    assert isinstance(exc.__cause__, ImportError)
else:
    raise AssertionError("Missing decoder must fail")
""",
            str(WOFF2_FIXTURE),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_empty_face_and_corrupt_metadata_fail_at_load() -> None:
    with make_font(cff=False) as font:
        original = encode_font(font)
        damaged_name = DefaultTable("name")
        damaged_name.data = b"\x00"
        font["name"] = damaged_name
        bad_sfnt = encode_font(font)
        bad_woff2 = encode_font(font, "woff2")
    with ttLib.TTFont(io.BytesIO(original)) as font:
        # fontTools exposes table-directory offsets dynamically.
        reader: Any = font.reader
        maxp_offset = reader.tables["maxp"].offset
    no_glyphs = bytearray(original)
    struct.pack_into(">H", no_glyphs, maxp_offset + 4, 0)
    with pytest.raises(errors.FontMetricsError, match="no usable glyphs"):
        fonts.FontMetricsEngine(font_bytes=bytes(no_glyphs))
    for raw in (bad_sfnt, bad_woff2):
        with pytest.raises(
            errors.FontMetricsError, match="parse OpenType"
        ) as err:
            fonts.FontMetricsEngine(font_bytes=raw)
        assert err.value.__cause__ is not None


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
