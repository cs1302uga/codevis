"""Adversarial tests for multi-format output (SVG, PNG, WebP, JPEG) & CLI."""

from __future__ import annotations

import builtins
import hashlib
import io
import math
import pickle
import struct
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from unittest import mock

import pytest
from fontTools import ttLib
from PIL import Image

import pycodevis
from pycodevis import cli, errors, fonts, measure, model, output, routing, svg

FIXTURES = Path(__file__).parent / "fixtures"


def _load_fixture(name: str) -> model.Trace:
    raw = (FIXTURES / name).read_text(encoding="utf-8")
    return pycodevis.parse_modern_trace(raw)


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    c = hex_color.lstrip("#")
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))


def _jpeg_sampling_factors(data: bytes) -> list[tuple[int, int]]:
    """Parse JPEG SOF0/SOF2 marker to return component ``(H, V)`` factors."""
    assert data[:2] == b"\xff\xd8"
    pos = 2
    n = len(data)
    while pos < n:
        while pos < n and data[pos] != 0xFF:
            pos += 1
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break
        marker = data[pos]
        pos += 1
        if marker in {0xD8, 0xD9, 0x01} or 0xD0 <= marker <= 0xD7:
            continue
        seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
        if marker in {0xC0, 0xC1, 0xC2}:
            num_comp = data[pos + 7]
            factors: list[tuple[int, int]] = []
            offset = pos + 8
            for _ in range(num_comp):
                hv = data[offset + 1]
                factors.append((hv >> 4, hv & 0x0F))
                offset += 3
            return factors
        pos += seg_len
    raise AssertionError("No SOF marker found in JPEG stream.")


def _unicode_trace() -> model.Trace:
    return pycodevis.parse_modern_trace({
        "mainClass": "UniDemo",
        "code": "class UniDemo {}",
        "steps": [
            {
                "line": 7,
                "method": "main",
                "class": "UniDemo",
                "callStack": [
                    {
                        "method": "main",
                        "class": "UniDemo",
                        "line": 7,
                        "callId": 1,
                        "locals": [
                            {
                                "name": "msg",
                                "type": "String",
                                "value": {"ref": 1},
                            },
                            {"name": "x", "type": "int", "value": 42},
                        ],
                    }
                ],
                "heap": {
                    "1": {
                        "id": 1,
                        "kind": "string",
                        "type": "String",
                        "value": "hi \u2192 \U0001f680 \u4e2d\u6587",
                    }
                },
            }
        ],
    })


# ---------------------------------------------------------------------------
# 1. Lazy import & missing optional dependency isolation
# ---------------------------------------------------------------------------


def test_svg_rendering_never_imports_raster_dependencies() -> None:
    """Fresh subprocess rendering SVG must not import raster, resvg_py, or PIL."""
    code = (
        "import sys, pathlib, pycodevis; "
        "raw = pathlib.Path('tests/fixtures/modern_person_087ff44.json')"
        ".read_text(encoding='utf-8'); "
        "trace = pycodevis.parse_modern_trace(raw); "
        "out = pycodevis.render_trace(trace); "
        "assert '<svg' in out.text; "
        "assert 'pycodevis.raster' not in sys.modules; "
        "assert 'resvg_py' not in sys.modules; "
        "assert 'PIL' not in sys.modules"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_png_rendering_does_not_import_pillow() -> None:
    """PNG output splices iTXt via stdlib and never imports PIL."""
    code = (
        "import sys, pathlib, pycodevis; "
        "raw = pathlib.Path('tests/fixtures/modern_person_087ff44.json')"
        ".read_text(encoding='utf-8'); "
        "trace = pycodevis.parse_modern_trace(raw); "
        "cfg = pycodevis.RenderConfig(output=pycodevis.PngOptions()); "
        "out = pycodevis.render_trace(trace, config=cfg); "
        "assert out.data.startswith(b'\\x89PNG\\r\\n\\x1a\\n'); "
        "assert 'resvg_py' in sys.modules; "
        "assert 'PIL' not in sys.modules"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_missing_raster_extra_fails_before_java_tracing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI rejects missing [raster] extra before provisioning or tracing Java."""
    java_file = tmp_path / "Demo.java"
    java_file.write_text("public class Demo {}", encoding="utf-8")
    out_png = tmp_path / "demo.png"

    real_import = builtins.__import__

    def _block_resvg(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "resvg_py":
            raise ImportError("No module named 'resvg_py'")
        return real_import(name, *args, **kwargs)

    with (
        mock.patch.object(builtins, "__import__", side_effect=_block_resvg),
        mock.patch.object(
            cli,
            "_build_toolchain_and_cache",
            side_effect=AssertionError("Should not provision JDK/tracer"),
        ),
    ):
        rc = cli.main(["render", str(java_file), "-o", str(out_png)])

    assert rc == 1
    err = capsys.readouterr().err
    assert "cs1302-pycodevis[raster]" in err
    assert not out_png.exists()


def test_missing_pillow_allows_png_and_blocks_webp_jpeg_before_java(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """When Pillow is missing, PNG still works while WebP/JPEG fail pre-trace."""
    fixture = FIXTURES / "modern_person_087ff44.json"
    java_file = tmp_path / "Demo.java"
    java_file.write_text("public class Demo {}", encoding="utf-8")

    real_import = builtins.__import__

    def _block_pil(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError("No module named 'PIL'")
        return real_import(name, *args, **kwargs)

    out_png = tmp_path / "ok.png"
    with mock.patch.object(builtins, "__import__", side_effect=_block_pil):
        assert cli.main(["render", str(fixture), "-o", str(out_png)]) == 0
    assert out_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    for ext in (".webp", ".jpg"):
        out_path = tmp_path / f"blocked{ext}"
        with (
            mock.patch.object(builtins, "__import__", side_effect=_block_pil),
            mock.patch.object(
                cli,
                "_build_toolchain_and_cache",
                side_effect=AssertionError("Should not provision JDK/tracer"),
            ),
        ):
            rc = cli.main(["render", str(java_file), "-o", str(out_path)])
        assert rc == 1
        assert "cs1302-pycodevis[raster]" in capsys.readouterr().err
        assert not out_path.exists()


# ---------------------------------------------------------------------------
# 2. Format round-trips, role pixel probes, alpha, chroma, & UTF-8 metadata
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("theme_name", ["default", "high-contrast"])
@pytest.mark.parametrize("color_mode", ["light", "dark"])
@pytest.mark.parametrize("router_name", ["orthogonal", "curved"])
def test_png_webp_jpeg_roundtrip_dimensions_and_role_probes(
    theme_name: str,
    color_mode: output.RasterColorMode,
    router_name: str,
) -> None:
    """Verify PNG, WebP (lossless/lossy), and JPEG 4:4:4 fidelity and palette."""
    trace = _load_fixture("modern_complex_087ff44.json")
    cfg = pycodevis.RenderConfig(
        layout="row-packing",
        router=router_name,
        theme=theme_name,
    )
    scene = pycodevis.build_routed_scene((trace.steps[-1],), cfg)
    theme_obj = pycodevis.get_theme(theme_name)
    pal = theme_obj.light if color_mode == "light" else theme_obj.dark
    canvas_rgb = _hex_to_rgb(pal.canvas)

    scale = 1.5
    expected_w = math.ceil(scene.canvas_bounds.width * scale)
    expected_h = math.ceil(scene.canvas_bounds.height * scale)

    # Probe pixel inside the first box header background or canvas corner.
    # Canvas corner (1, 1) is always inside the 4px padding margin.
    for opts, expected_mime, expected_ext, pil_fmt, tol in (
        (
            pycodevis.PngOptions(color_mode=color_mode, scale=scale),
            "image/png",
            ".png",
            "PNG",
            0,
        ),
        (
            pycodevis.WebpOptions(
                color_mode=color_mode, scale=scale, lossless=True
            ),
            "image/webp",
            ".webp",
            "WEBP",
            0,
        ),
        (
            pycodevis.WebpOptions(
                color_mode=color_mode, scale=scale, lossless=False, quality=90
            ),
            "image/webp",
            ".webp",
            "WEBP",
            4,
        ),
        (
            pycodevis.JpegOptions(
                color_mode=color_mode, scale=scale, quality=92, subsampling=0
            ),
            "image/jpeg",
            ".jpg",
            "JPEG",
            2,
        ),
    ):
        res = pycodevis.render_scene_step(
            scene, 0, theme=theme_name, options=opts
        )
        assert res.mime_type == expected_mime
        assert res.extension == expected_ext
        assert res.width == pytest.approx(scene.canvas_bounds.width)
        assert res.height == pytest.approx(scene.canvas_bounds.height)
        assert res.width_px == expected_w
        assert res.height_px == expected_h
        assert res.is_text is False
        assert "data=" not in repr(res)
        with pytest.raises(errors.ValidationError):
            _ = res.text

        with Image.open(io.BytesIO(res.data)) as img:
            assert img.format == pil_fmt
            assert img.size == (expected_w, expected_h)
            if pil_fmt == "JPEG":
                assert img.mode == "RGB"
                assert _jpeg_sampling_factors(res.data) == [
                    (1, 1),
                    (1, 1),
                    (1, 1),
                ]
            rgb_img = img.convert("RGB")
            px = rgb_img.getpixel((expected_w - 2, expected_h - 2))
            assert isinstance(px, tuple)
            for c_got, c_exp in zip(px[:3], canvas_rgb, strict=True):
                assert abs(c_got - c_exp) <= tol

            # Probe first box interior to verify text ink contrasts with fill.
            first_box = scene.diagrams[0].laid_out.all_boxes()[0]
            bx0 = max(
                0,
                round(
                    (first_box.bounds.left + 2 - scene.canvas_bounds.x) * scale
                ),
            )
            by0 = max(
                0,
                round(
                    (first_box.bounds.top + 2 - scene.canvas_bounds.y) * scale
                ),
            )
            bx1 = min(
                expected_w,
                round(
                    (first_box.bounds.right - 2 - scene.canvas_bounds.x) * scale
                ),
            )
            by1 = min(
                expected_h,
                round(
                    (first_box.bounds.bottom - 2 - scene.canvas_bounds.y)
                    * scale
                ),
            )
            text_rgb = _hex_to_rgb(pal.text)
            has_text_ink = False
            for py in range(by0, by1, 2):
                for pxx in range(bx0, bx1, 2):
                    sample = rgb_img.getpixel((pxx, py))
                    assert isinstance(sample, tuple)
                    dist = sum(
                        abs(a - b)
                        for a, b in zip(sample[:3], text_rgb, strict=True)
                    )
                    if dist <= 90:
                        has_text_ink = True
                        break
                if has_text_ink:
                    break
            assert has_text_ink, (
                f"No visible text ink in {pil_fmt} ({color_mode})"
            )

            # Probe a connector dot center when present.
            if scene.diagrams[0].edges:
                edge = scene.diagrams[0].edges[0]
                dx = round((edge.dot.x - scene.canvas_bounds.x) * scale)
                dy = round((edge.dot.y - scene.canvas_bounds.y) * scale)
                dot_hex = pal.arrow if edge.is_active else pal.inactive_arrow
                dot_rgb = _hex_to_rgb(dot_hex)
                dpx = rgb_img.getpixel((dx, dy))
                assert isinstance(dpx, tuple)
                dot_tol = 10 if pil_fmt in {"JPEG", "WEBP"} and tol > 0 else tol
                for c_got, c_exp in zip(dpx[:3], dot_rgb, strict=True):
                    assert abs(c_got - c_exp) <= dot_tol


def test_transparent_background_and_negative_canvas_origin() -> None:
    """Transparent PNG/WebP keep outer corners alpha=0 and handle negative bounds."""
    trace = _load_fixture("modern_person_087ff44.json")
    scene = pycodevis.build_routed_scene((trace.steps[-1],))
    neg_bounds = measure.Rect(
        x=-30.5,
        y=-20.25,
        width=scene.canvas_bounds.width + 60.0,
        height=scene.canvas_bounds.height + 40.0,
    )
    shifted_scene = pycodevis.RoutedScene(
        diagrams=scene.diagrams,
        canvas_bounds=neg_bounds,
        typography=scene.typography,
        font_source=scene.font_source,
    )

    for opts in (
        pycodevis.PngOptions(background="transparent", scale=1.5),
        pycodevis.WebpOptions(background="transparent", scale=1.5),
    ):
        res = pycodevis.render_scene_step(shifted_scene, 0, options=opts)
        with Image.open(io.BytesIO(res.data)) as img:
            rgba = img.convert("RGBA")
            corner = rgba.getpixel((1, 1))
            assert isinstance(corner, tuple)
            assert corner[3] == 0
            # First box interior remains fully opaque.
            pb = shifted_scene.diagrams[0].laid_out.all_boxes()[0]
            bx = round((pb.bounds.left + 8.0 - neg_bounds.x) * 1.5)
            by = round((pb.bounds.top + 8.0 - neg_bounds.y) * 1.5)
            box_px = rgba.getpixel((bx, by))
            assert isinstance(box_px, tuple)
            assert box_px[3] == 255


def test_unicode_metadata_and_notdef_roundtrip_all_three_formats() -> None:
    """UTF-8 iTXt (PNG) and XMP (WebP/JPEG) preserve Unicode/emoji & .notdef."""
    trace = _unicode_trace()
    scene = pycodevis.build_routed_scene((trace.steps[0],))

    # PNG iTXt
    png_res = pycodevis.render_scene_step(
        scene,
        0,
        options=pycodevis.PngOptions(include_metadata=True, lang="en-US"),
    )
    with Image.open(io.BytesIO(png_res.data)) as pimg:
        assert pimg.info["Title"] == png_res.description.title
        assert "\u2192" in pimg.info["Description"]
        assert "\U0001f680" in pimg.info["Description"]

    png_no_meta = pycodevis.render_scene_step(
        scene, 0, options=pycodevis.PngOptions(include_metadata=False)
    )
    with Image.open(io.BytesIO(png_no_meta.data)) as pimg:
        assert "Title" not in pimg.info
        assert "Description" not in pimg.info

    # WebP & JPEG UTF-8 XMP
    for opts, no_meta_opts in (
        (
            pycodevis.WebpOptions(include_metadata=True, lang="en-US"),
            pycodevis.WebpOptions(include_metadata=False),
        ),
        (
            pycodevis.JpegOptions(include_metadata=True, lang="en-US"),
            pycodevis.JpegOptions(include_metadata=False),
        ),
    ):
        res = pycodevis.render_scene_step(scene, 0, options=opts)
        with Image.open(io.BytesIO(res.data)) as img:
            raw_xmp = img.info.get("xmp")
            assert isinstance(raw_xmp, bytes)
            xmp_text = raw_xmp.decode("utf-8")
            assert 'xml:lang="en-US"' in xmp_text
            assert res.description.title in xmp_text
            assert "\u2192" in xmp_text
            assert "\U0001f680" in xmp_text

        res_no = pycodevis.render_scene_step(scene, 0, options=no_meta_opts)
        with Image.open(io.BytesIO(res_no.data)) as img:
            assert "xmp" not in img.info


def test_notdef_multicluster_tofu_ink_and_rtl_measurement_parity() -> None:
    """Multi-cluster .notdef emits per-cluster tofu & RTL matches measure_text."""
    eng = fonts.default_font_engine()
    style = fonts.FontStyle(
        family="Recursive", size_px=11.0, variations=(("MONO", 1.0),)
    )
    for text, expected_adv, expected_notdef_count in (
        ("\u05e9\u05dc\u05d5\u05dd", 26.4, 4),
        ("\u05e9\u05dc\u05d5\u05ddx", 33.0, 4),
        ("x\u05e9\u05dc\u05d5\u05dd", 33.0, 4),
        ("\u4e2d\u6587\u4e2d\u6587", 44.0, 4),
    ):
        measured = eng.measure_text(text, style)
        shaped = eng.shape_run(text, style)
        assert measured.advance_width == pytest.approx(expected_adv, abs=1e-6)
        assert sum(g.x_advance for g in shaped) == pytest.approx(
            measured.advance_width, abs=1e-6
        )
        assert (
            sum(1 for g in shaped if g.glyph_id == 0) == expected_notdef_count
        )

    # Render "中文中文" and verify ink spans multiple horizontal quarters.
    cjk_trace = pycodevis.parse_modern_trace({
        "mainClass": "CjkDemo",
        "code": "class CjkDemo {}",
        "steps": [
            {
                "line": 1,
                "method": "main",
                "class": "CjkDemo",
                "callStack": [
                    {
                        "method": "main",
                        "class": "CjkDemo",
                        "line": 1,
                        "callId": 1,
                        "locals": [
                            {
                                "name": "s",
                                "type": "String",
                                "value": {"ref": 1},
                            }
                        ],
                    }
                ],
                "heap": {
                    "1": {
                        "id": 1,
                        "kind": "string",
                        "type": "String",
                        "value": "\u4e2d\u6587\u4e2d\u6587",
                    }
                },
            }
        ],
    })
    scene = pycodevis.build_routed_scene((cjk_trace.steps[0],))
    res = pycodevis.render_scene_step(
        scene, 0, options=pycodevis.PngOptions(scale=2.0)
    )
    heap_boxes = [
        b
        for b in scene.diagrams[0].laid_out.all_boxes()
        if b.box.id == "heap:1"
    ]
    assert len(heap_boxes) == 1
    sb = heap_boxes[0].bounds
    with Image.open(io.BytesIO(res.data)) as img:
        rgb = img.convert("RGB")
        # Scan interior value band across 4 horizontal quarters (below header).
        x0 = round((sb.left + 8 - scene.canvas_bounds.x) * 2.0)
        x1 = round((sb.right - 8 - scene.canvas_bounds.x) * 2.0)
        y0 = round((sb.top + 16 - scene.canvas_bounds.y) * 2.0)
        y1 = round((sb.bottom - 4 - scene.canvas_bounds.y) * 2.0)
        span = max(1, x1 - x0)
        quarters_with_ink = 0
        for q in range(4):
            qx0 = x0 + (q * span) // 4
            qx1 = x0 + ((q + 1) * span) // 4
            found = False
            for py in range(y0, y1):
                for pxx in range(qx0, qx1):
                    pixel = rgb.getpixel((pxx, py))
                    assert isinstance(pixel, tuple)
                    r, g, b_ch = pixel[:3]
                    if r < 100 and g < 100 and b_ch < 100:
                        found = True
                        break
                if found:
                    break
            if found:
                quarters_with_ink += 1
        assert quarters_with_ink >= 3


# ---------------------------------------------------------------------------
# 3. FontSource pickling, custom OutputRenderer extensibility, & streaming
# ---------------------------------------------------------------------------


def test_font_source_family_nameid16_and_tiny_pickle() -> None:
    """Bundled FontSource uses nameID 16 ('Recursive') and pickles in <200 B."""
    src = fonts.bundled_font_source()
    assert src.family == "Recursive"
    assert src.sha256 == fonts.BUNDLED_FONT_SHA256
    assert "data=" not in repr(src)

    blob = pickle.dumps(src)
    assert len(blob) < 200
    restored = pickle.loads(blob)
    assert restored == src
    assert restored.data == src.data

    # Forged digest or bad data type must fail closed.
    with pytest.raises(errors.FontMetricsError):
        fonts.FontSource(family="Fake", sha256="0" * 64, data=b"not-matching")
    with pytest.raises(errors.FontMetricsError):
        fonts.FontSource(family="Fake", sha256="bad-hex", data=b"abc")
    font_source_cls: Any = fonts.FontSource
    with pytest.raises(errors.FontMetricsError):
        font_source_cls(family="Fake", sha256="0" * 64, data="not-bytes")

    # glyph_outline_svg validates glyph_id range & variation axes.
    eng = fonts.default_font_engine()
    for bad_gid in (-1, True, 999_999):
        with pytest.raises(errors.FontMetricsError):
            eng.glyph_outline_svg(bad_gid)
    with pytest.raises(errors.FontMetricsError):
        eng.glyph_outline_svg(1, variations=(("NOPE", 1.0),))
    with pytest.raises(errors.FontMetricsError):
        eng.glyph_outline_svg(1, variations=(("MONO", math.nan),))


def test_custom_font_source_raster_render_and_pickle() -> None:
    """Custom FontSource (distinct SHA-256) renders raster PNG and pickles."""
    base_raw = fonts.bundled_font_source().data
    tt = ttLib.TTFont(io.BytesIO(base_raw))
    # Mutate nameID 16 to produce a valid SFNT font with a distinct SHA-256.
    tt["name"].setName("CustomMono", 16, 3, 1, 0x409)  # type: ignore[attr-defined]
    buf = io.BytesIO()
    tt.save(buf)
    tt.close()
    custom_bytes = buf.getvalue()
    custom_sha = hashlib.sha256(custom_bytes).hexdigest()
    assert custom_sha != fonts.BUNDLED_FONT_SHA256

    custom_engine = fonts.FontMetricsEngine(font_bytes=custom_bytes)
    assert custom_engine.font_source.family == "CustomMono"
    assert custom_engine.font_source.sha256 == custom_sha

    restored = pickle.loads(pickle.dumps(custom_engine.font_source))
    assert restored == custom_engine.font_source
    assert restored.data == custom_bytes

    trace = _load_fixture("modern_person_087ff44.json")
    cfg = pycodevis.RenderConfig(
        font_engine=custom_engine,
        output=pycodevis.PngOptions(scale=1.0),
    )
    res = pycodevis.render_trace(trace, config=cfg)
    assert res.data.startswith(b"\x89PNG\r\n\x1a\n")


def test_woff2_scene_rendering_and_fresh_process_restore(
    tmp_path: Path,
) -> None:
    """WOFF2-derived scenes retain metrics and pixels without the decoder."""
    engine = fonts.FontMetricsEngine(
        font_path=FIXTURES / "fonts/Recursive_VF_1.085.woff2"
    )
    trace = _load_fixture("modern_person_087ff44.json")
    scene = pycodevis.build_routed_scene(
        trace.steps, config=pycodevis.RenderConfig(font_engine=engine)
    )
    reference = pycodevis.build_routed_scene(trace.steps)
    assert scene.font_source == engine.font_source
    for options in (pycodevis.PngOptions(), pycodevis.SvgOptions()):
        rendered = pycodevis.render_scene_step(scene, 0, options=options)
        control = pycodevis.render_scene_step(reference, 0, options=options)
        assert rendered.data == control.data
    svg_text = pycodevis.render_scene_step(scene, 0).text
    assert 'role="img"' in svg_text and 'textLength="' in svg_text
    assert 'font-family="Recursive' in svg_text
    assert "data:font" not in svg_text and "@font-face" not in svg_text

    serialized = tmp_path / "scene.pickle"
    serialized.write_bytes(pickle.dumps(scene))
    output_path = tmp_path / "restored.png"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import importlib.abc
import pickle
import sys
from pathlib import Path
class BlockBrotli(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname in {"brotli", "brotlicffi", "_brotli"}:
            raise ModuleNotFoundError(fullname)
sys.meta_path.insert(0, BlockBrotli())
import pycodevis
from pycodevis import fonts
scene = pickle.loads(Path(sys.argv[1]).read_bytes())
assert scene.font_source.data[:4] != b"wOF2"
source = pickle.loads(pickle.dumps(scene.font_source))
assert source == scene.font_source
assert source.data == scene.font_source.data
assert fonts.font_engine_for_source(source) is fonts.font_engine_for_source(
    scene.font_source
)
pycodevis.render_scene_step(scene, 0, options=pycodevis.PngOptions()).save(
    sys.argv[2]
)
""",
            str(serialized),
            str(output_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        output_path.read_bytes()
        == pycodevis.render_scene_step(
            scene, 0, options=pycodevis.PngOptions()
        ).data
    )


def test_custom_output_renderer_and_open_options_protocol() -> None:
    """Custom OutputRenderer + custom OutputOptions integrate cleanly."""

    @dataclass(frozen=True)
    class _StubOptions:
        tag: str = "v1"
        format: Literal["stub"] = field(default="stub", init=False)

    class _StubRenderer:
        name = "stub"
        mime_type = "text/plain"
        extension = ".txt"
        is_text = True

        def check_available(self) -> None:
            pass

        def render(
            self,
            diagram: routing.RoutedDiagram,
            *,
            theme: pycodevis.Theme,
            options: pycodevis.OutputOptions | None = None,
            canvas_bounds: measure.Rect | None = None,
            font_source: fonts.FontSource | None = None,
        ) -> pycodevis.RenderedDiagram:
            _ = (theme, font_source)
            bounds = canvas_bounds or routing.compute_union_bounds((diagram,))
            tag = options.tag if isinstance(options, _StubOptions) else "none"
            desc = svg.describe_step(diagram.laid_out.measured.step)
            return pycodevis.RenderedDiagram(
                data=f"stub:{tag}".encode(),
                format=self.name,
                mime_type=self.mime_type,
                extension=self.extension,
                width=bounds.width,
                height=bounds.height,
                width_px=None,
                height_px=None,
                description=desc,
            )

    local_reg = pycodevis.output_registry.copy()
    local_reg.register(_StubRenderer())

    trace = _load_fixture("modern_person_087ff44.json")
    cfg = pycodevis.RenderConfig(
        output=_StubOptions(tag="custom"),
        output_registry=local_reg,
    )
    res = pycodevis.render_trace(trace, config=cfg)
    assert res.format == "stub"
    assert res.text == "stub:custom"


def test_streaming_iter_trace_steps_multistep_raster_and_save(
    tmp_path: Path,
) -> None:
    """Multi-step raster streaming handles step_id_suffix=True without error."""
    trace = _load_fixture("modern_person_087ff44.json")
    cfg = pycodevis.RenderConfig(output=pycodevis.PngOptions(scale=1.0))
    streamed = list(
        pycodevis.iter_trace_steps(trace, all_steps=True, config=cfg)
    )
    eager = pycodevis.render_trace_steps(trace, all_steps=True, config=cfg)
    assert len(streamed) == len(trace.steps)
    assert [s.data for s in streamed] == [e.data for e in eager]

    saved = streamed[-1].save(tmp_path / "nested" / "dir" / "diagram.png")
    assert saved.is_file()
    assert saved == (tmp_path / "nested" / "dir" / "diagram.png").resolve()
    assert saved.read_bytes() == streamed[-1].data

    # Invalid UTF-8 on text-declared RenderedDiagram raises ValidationError.
    bad_text_diag = pycodevis.RenderedDiagram(
        data=b"\xff\xfe",
        format="svg",
        mime_type="image/svg+xml",
        extension=".svg",
        width=10.0,
        height=10.0,
        width_px=None,
        height_px=None,
        description=streamed[-1].description,
    )
    with pytest.raises(errors.ValidationError, match="UTF-8"):
        _ = bad_text_diag.text

    # Top-level format_from_suffix export works.
    assert pycodevis.format_from_suffix("diagram.jpg") == "jpeg"
    assert pycodevis.format_from_suffix("diagram.png") == "png"
    assert pycodevis.format_from_suffix("diagram") is None


# ---------------------------------------------------------------------------
# 4. Option & pre-allocation memory/dimension guardrails
# ---------------------------------------------------------------------------


def test_raster_option_validation_and_memory_dimension_guards() -> None:
    """Reject dynamic color_mode, bool-as-int, bad quality, and huge canvases."""
    option_classes: tuple[Any, ...] = (
        pycodevis.PngOptions,
        pycodevis.WebpOptions,
        pycodevis.JpegOptions,
    )
    for cls in option_classes:
        with pytest.raises(errors.ValidationError):
            cls(color_mode="adaptive")
        with pytest.raises(errors.ValidationError):
            cls(color_mode="auto")
        with pytest.raises(errors.ValidationError):
            cls(scale=True)
        with pytest.raises(errors.ValidationError):
            cls(scale="2")
        with pytest.raises(errors.ValidationError):
            cls(scale=math.nan)
        with pytest.raises(errors.ValidationError):
            cls(max_pixels=True)
        with pytest.raises(errors.ValidationError):
            cls(include_metadata=1)
        with pytest.raises(errors.ValidationError):
            cls(lang="en\x00bad")
        with pytest.raises(errors.ValidationError):
            cls(lang="en\u00e9")

    svg_cls: Any = pycodevis.SvgOptions
    jpeg_cls: Any = pycodevis.JpegOptions
    with pytest.raises(errors.ValidationError):
        svg_cls(scale="2")
    with pytest.raises(errors.ValidationError):
        jpeg_cls(subsampling=0.0)
    with pytest.raises(errors.ValidationError):
        jpeg_cls(progressive=1)
    with pytest.raises(errors.ValidationError):
        jpeg_cls(optimize=1)

    with pytest.raises(errors.ValidationError):
        pycodevis.output_options_for("jpeg", background="transparent")
    with pytest.raises(errors.ValidationError):
        pycodevis.output_options_for("svg", background="opaque")
    with pytest.raises(errors.ValidationError):
        pycodevis.output_options_for("webp", quality=80)
    with pytest.raises(errors.ValidationError):
        pycodevis.output_options_for("webp", lossless=True, quality=80)
    with pytest.raises(errors.ValidationError):
        pycodevis.output_options_for("png", quality=80)
    with pytest.raises(errors.ValidationError):
        pycodevis.output_options_for("png", id_prefix="fig-")

    # Pre-allocation pixel bomb guard (zero giant allocation).
    trace = _load_fixture("modern_person_087ff44.json")
    scene = pycodevis.build_routed_scene((trace.steps[-1],))
    huge_bounds = measure.Rect(0.0, 0.0, 50_000.0, 50_000.0)
    huge_scene = pycodevis.RoutedScene(
        diagrams=scene.diagrams,
        canvas_bounds=huge_bounds,
        typography=scene.typography,
        font_source=scene.font_source,
    )
    with pytest.raises(errors.ValidationError, match="max_pixels"):
        pycodevis.render_scene_step(
            huge_scene, 0, options=pycodevis.PngOptions(scale=1.0)
        )

    # WebP 16,383 px dimension cap guard.
    wide_bounds = measure.Rect(0.0, 0.0, 20_000.0, 10.0)
    wide_scene = pycodevis.RoutedScene(
        diagrams=scene.diagrams,
        canvas_bounds=wide_bounds,
        typography=scene.typography,
        font_source=scene.font_source,
    )
    with pytest.raises(errors.ValidationError, match="16383"):
        pycodevis.render_scene_step(
            wide_scene,
            0,
            options=pycodevis.WebpOptions(scale=1.0, max_pixels=100_000_000),
        )

    # Non-finite origin and scaled float overflow must raise ValidationError.
    for bad_bounds in (
        measure.Rect(math.nan, 0.0, 100.0, 100.0),
        measure.Rect(0.0, math.inf, 100.0, 100.0),
        measure.Rect(0.0, 0.0, 1e308, 1e308),
    ):
        bad_scene = pycodevis.RoutedScene(
            diagrams=scene.diagrams,
            canvas_bounds=bad_bounds,
            typography=scene.typography,
            font_source=scene.font_source,
        )
        with pytest.raises(errors.ValidationError):
            pycodevis.render_scene_step(
                bad_scene, 0, options=pycodevis.PngOptions(scale=2.0)
            )


# ---------------------------------------------------------------------------
# 5. CLI suffix inference, fail-closed flags, binary stdout, & multi-step -a
# ---------------------------------------------------------------------------


def test_cli_raster_formats_inference_multistep_and_binary_stdout(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI infers formats, preserves .jpg on -a, and writes binary stdout."""
    fixture = FIXTURES / "modern_person_087ff44.json"

    # Infer PNG without --color-mode (must default to light, not crash!).
    out_png = tmp_path / "out.png"
    assert cli.main(["render", str(fixture), "-o", str(out_png)]) == 0
    assert out_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    # Infer WebP lossless & lossy with --quality.
    out_webp = tmp_path / "out.webp"
    assert (
        cli.main([
            "render",
            str(fixture),
            "-o",
            str(out_webp),
            "--lossy",
            "--quality",
            "85",
            "--background",
            "transparent",
        ])
        == 0
    )
    with Image.open(out_webp) as wimg:
        assert wimg.format == "WEBP"

    # Multi-step -a with .jpg preserves .jpg suffix & reuses final bytes.
    out_jpg = tmp_path / "steps.jpg"
    assert cli.main(["render", str(fixture), "-a", "-o", str(out_jpg)]) == 0
    assert (tmp_path / "steps.0.jpg").is_file()
    assert out_jpg.is_file()
    trace = _load_fixture("modern_person_087ff44.json")
    last_step_jpg = tmp_path / f"steps.{len(trace.steps) - 1}.jpg"
    assert last_step_jpg.read_bytes() == out_jpg.read_bytes()

    # Multi-step -a with suffixless -o writes stem.0.jpg ... stem.jpg.
    stem_out = tmp_path / "suffixless"
    assert (
        cli.main([
            "render",
            str(fixture),
            "-a",
            "--format",
            "jpg",
            "-o",
            str(stem_out),
        ])
        == 0
    )
    assert (tmp_path / "suffixless.0.jpg").is_file()
    assert (tmp_path / "suffixless.jpg").is_file()
    assert not stem_out.exists()

    # Direct unit test of multi-step stdout guard in _write_scene_outputs.
    multi_scene = pycodevis.build_routed_scene(tuple(trace.steps))
    with pytest.raises(errors.ValidationError, match="-o/--output"):
        cli._write_scene_outputs(
            multi_scene,
            render_cfg=pycodevis.RenderConfig(output=pycodevis.PngOptions()),
            output_path=None,
        )

    # Binary stdout via sys.stdout.buffer using --format jpg alias.
    fake_buf = io.BytesIO()
    fake_stdout = mock.MagicMock()
    fake_stdout.buffer = fake_buf
    with mock.patch.object(sys, "stdout", fake_stdout):
        rc = cli.main(["render", str(fixture), "--format", "jpg"])
    assert rc == 0
    assert fake_buf.getvalue().startswith(b"\xff\xd8\xff")

    # Fail-closed CLI rejections.
    bad_invocations = [
        ["render", str(fixture), "-o", str(tmp_path / "out.pdf")],
        [
            "render",
            str(fixture),
            "--format",
            "png",
            "-o",
            str(tmp_path / "out.unknown"),
        ],
        [
            "render",
            str(fixture),
            "--format",
            "png",
            "-o",
            str(tmp_path / "out.webp"),
        ],
        [
            "render",
            str(fixture),
            "-o",
            str(tmp_path / "bad.png"),
            "--color-mode",
            "adaptive",
        ],
        [
            "render",
            str(fixture),
            "-o",
            str(tmp_path / "bad.jpg"),
            "--background",
            "transparent",
        ],
        [
            "render",
            str(fixture),
            "-o",
            str(tmp_path / "bad.svg"),
            "--background",
            "transparent",
        ],
        [
            "render",
            str(fixture),
            "-o",
            str(tmp_path / "bad.webp"),
            "--quality",
            "80",
        ],
        [
            "render",
            str(fixture),
            "-o",
            str(tmp_path / "bad.png"),
            "--id-prefix",
            "fig-",
        ],
        [
            "render",
            str(fixture),
            "-o",
            str(tmp_path / "small.png"),
            "--max-pixels",
            "100",
        ],
    ]
    for argv in bad_invocations:
        assert cli.main(argv) == 1, f"Expected failure for {argv}"
        assert "pycodevis: error:" in capsys.readouterr().err


def test_cli_custom_registered_output_format(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Custom OutputRenderer registered in output_registry works via CLI."""

    class _CustomCliRenderer:
        name = "customstub"
        mime_type = "text/plain"
        extension = ".cst"
        is_text = True

        def check_available(self) -> None:
            pass

        def render(
            self,
            diagram: routing.RoutedDiagram,
            *,
            theme: pycodevis.Theme,
            options: pycodevis.OutputOptions | None = None,
            canvas_bounds: measure.Rect | None = None,
            font_source: fonts.FontSource | None = None,
        ) -> pycodevis.RenderedDiagram:
            _ = (theme, options, font_source)
            bounds = canvas_bounds or routing.compute_union_bounds((diagram,))
            return pycodevis.RenderedDiagram(
                data=b"custom-cli-ok",
                format=self.name,
                mime_type=self.mime_type,
                extension=self.extension,
                width=bounds.width,
                height=bounds.height,
                width_px=None,
                height_px=None,
                description=svg.describe_step(diagram.laid_out.measured.step),
            )

    fixture = FIXTURES / "modern_person_087ff44.json"
    out_file = tmp_path / "custom_out"
    pycodevis.output_registry.register(_CustomCliRenderer())
    try:
        rc = cli.main([
            "render",
            str(fixture),
            "--format",
            "customstub",
            "-o",
            str(out_file),
        ])
        assert rc == 0
        assert out_file.read_bytes() == b"custom-cli-ok"

        # Built-in-only output flags fail closed on custom CLI formats.
        rc_bad = cli.main([
            "render",
            str(fixture),
            "--format",
            "customstub",
            "--quality",
            "80",
        ])
        assert rc_bad == 1
        assert "pycodevis: error:" in capsys.readouterr().err
    finally:
        pycodevis.output_registry.unregister("customstub")
