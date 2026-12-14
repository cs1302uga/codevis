"""Tests for top-level facade, 2x2x2x4 adapter matrix, and CLI subcommands."""

import io
import json
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

import pycodevis
from pycodevis import cli

FIXTURES = Path(__file__).parent / "fixtures"
SVG_NS = "http://www.w3.org/2000/svg"


def test_top_level_facade_exports() -> None:
    """Top-level pycodevis package exposes version, adapters, and helpers."""
    assert pycodevis.__version__ == "0.1.0"
    assert pycodevis.list_layouts() == ("layered", "row-packing")
    assert pycodevis.list_routers() == ("curved", "orthogonal")
    assert pycodevis.list_themes() == ("default", "high-contrast")
    assert pycodevis.COLOR_MODES == ("light", "dark", "auto", "adaptive")


@pytest.mark.parametrize("layout_name", ["row-packing", "layered"])
@pytest.mark.parametrize("router_name", ["orthogonal", "curved"])
@pytest.mark.parametrize("theme_name", ["default", "high-contrast"])
@pytest.mark.parametrize("color_mode", ["light", "dark", "auto", "adaptive"])
def test_full_adapter_matrix_renders_valid_accessible_svg(
    layout_name: str,
    router_name: str,
    theme_name: str,
    color_mode: pycodevis.ColorMode,
) -> None:
    """All 32 (2x2x2x4) layout x router x theme x color-mode combinations work."""
    trace = pycodevis.parse_modern_trace(
        (FIXTURES / "modern_complex_087ff44.json").read_text(encoding="utf-8")
    )
    cfg = pycodevis.RenderConfig(
        layout=layout_name,
        router=router_name,
        theme=theme_name,
        output=pycodevis.SvgOptions(color_mode=color_mode),
    )
    doc = pycodevis.render_trace(trace, config=cfg).text
    root = ET.fromstring(doc)
    assert root.tag == f"{{{SVG_NS}}}svg"
    assert root.attrib["role"] == "img"
    assert root.attrib["data-codevis-palette"] == theme_name
    if color_mode == "adaptive":
        assert "data-codevis-theme" not in root.attrib
    else:
        assert root.attrib["data-codevis-theme"] == color_mode


def test_cli_list_human_and_json(capsys: pytest.CaptureFixture[str]) -> None:
    """pycodevis list prints registered adapters in human and JSON modes."""
    rc = cli.main(["list"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "row-packing" in out
    assert "orthogonal" in out
    assert "high-contrast" in out

    rc_json = cli.main(["list", "--json"])
    assert rc_json == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["formats"] == ["jpeg", "png", "svg", "webp"]
    assert payload["layouts"] == ["layered", "row-packing"]
    assert payload["routers"] == ["curved", "orthogonal"]
    assert payload["themes"] == ["default", "high-contrast"]
    assert payload["color_modes"] == ["light", "dark", "auto", "adaptive"]


def test_cli_render_json_single_and_multistep(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """pycodevis render writes single SVG to stdout and multi-step to files."""
    fixture = FIXTURES / "modern_person_087ff44.json"

    # Single-step to stdout.
    rc = cli.main([
        "render",
        str(fixture),
        "--layout",
        "layered",
        "--router",
        "curved",
        "--theme",
        "high-contrast",
        "--color-mode",
        "dark",
        "--string-style",
        "compact",
        "--no-types",
        "--text-memory-labels",
    ])
    assert rc == 0
    svg_out = capsys.readouterr().out
    root = ET.fromstring(svg_out)
    assert root.attrib["data-codevis-palette"] == "high-contrast"

    # Multi-step to -o writes stem.0.svg, ..., stem.svg.
    out_svg = tmp_path / "person.svg"
    rc_multi = cli.main(["render", str(fixture), "-a", "-o", str(out_svg)])
    assert rc_multi == 0
    trace = pycodevis.parse_modern_trace(fixture.read_text(encoding="utf-8"))
    assert out_svg.is_file()
    for idx in range(len(trace.steps)):
        step_file = tmp_path / f"person.{idx}.svg"
        assert step_file.is_file()
        assert ET.fromstring(step_file.read_text(encoding="utf-8")).tag == (
            f"{{{SVG_NS}}}svg"
        )
    assert out_svg.read_text(encoding="utf-8") == (
        tmp_path / f"person.{len(trace.steps) - 1}.svg"
    ).read_text(encoding="utf-8")


def test_cli_render_stdin_json(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """pycodevis render - --input-format json reads modern trace from stdin."""
    payload = (FIXTURES / "modern_person_087ff44.json").read_text(
        encoding="utf-8"
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(payload))
    rc = cli.main(["render", "-", "--input-format", "json"])
    assert rc == 0
    root = ET.fromstring(capsys.readouterr().out)
    assert root.tag == f"{{{SVG_NS}}}svg"


def test_cli_render_validation_rejections(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI rejects malformed stdin, Java-only flags on JSON, and multi stdout."""
    fixture = FIXTURES / "modern_person_087ff44.json"

    # '-' requires --input-format.
    assert cli.main(["render", "-"]) == 1
    assert "--input-format" in capsys.readouterr().err

    # '-' java with --stdin is rejected.
    assert (
        cli.main(["render", "-", "--input-format", "java", "--stdin", "hi"])
        == 1
    )
    assert "--stdin" in capsys.readouterr().err

    # Java-only flag on JSON is rejected.
    assert cli.main(["render", str(fixture), "--jdk", str(tmp_path)]) == 1
    assert "Java-only" in capsys.readouterr().err

    # Multi-step Java without -o fails BEFORE invoking ensure_toolchain.
    def _boom(**_kwargs: object) -> object:
        raise AssertionError("ensure_toolchain must not be called")

    monkeypatch.setattr(pycodevis.tracing, "ensure_toolchain", _boom)
    fake_java = tmp_path / "Demo.java"
    fake_java.write_text("class Demo {}", encoding="utf-8")
    assert cli.main(["render", str(fake_java), "-a"]) == 1
    assert "-o/--output" in capsys.readouterr().err

    assert cli.main(["render", str(fake_java), "-b", "2", "-b", "4"]) == 1
    assert "-o/--output" in capsys.readouterr().err

    assert cli.main(["render", str(fake_java), "--accumulate-breakpoints"]) == 1
    assert "-o/--output" in capsys.readouterr().err
