"""Tests for accessible SVG serialization and staged pipeline caching."""

import json
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from pycodevis import (
    errors,
    measure,
    model,
    pipeline,
    routing,
    svg,
    themes,
)
from pycodevis import (
    layout as layout_mod,
)

FIXTURES = Path(__file__).parent / "fixtures"
SVG_NS = "http://www.w3.org/2000/svg"
XML_NS = "http://www.w3.org/XML/1998/namespace"


def _load_fixture(name: str) -> model.Trace:
    return model.parse_modern_trace(
        (FIXTURES / name).read_text(encoding="utf-8")
    )


def test_svg_options_validation() -> None:
    """SvgOptions rejects invalid color_mode, scale, or XML id_prefix."""
    with pytest.raises(errors.ValidationError):
        svg.SvgOptions(scale=0.0)
    with pytest.raises(errors.ValidationError):
        svg.SvgOptions(scale=float("nan"))
    with pytest.raises(errors.ValidationError):
        svg.SvgOptions(id_prefix="1bad-start")
    with pytest.raises(errors.ValidationError):
        svg.SvgOptions(id_prefix="has space")
    with pytest.raises(errors.ValidationError):
        svg.SvgOptions(lang="  ")

    ok = svg.SvgOptions(
        color_mode="adaptive", scale=2.0, id_prefix="fig1-", lang="en-US"
    )
    assert ok.id_prefix == "fig1-"


def test_svg_accessibility_metadata_and_elementtree_roundtrip() -> None:
    """Generated SVG parses cleanly, has ARIA links, textLength, and CSS."""
    trace = _load_fixture("modern_complex_087ff44.json")
    cfg = pipeline.RenderConfig(
        output=svg.SvgOptions(
            color_mode="adaptive",
            scale=1.5,
            id_prefix="demo-",
            lang="en",
        )
    )
    rendered = pipeline.render_trace(trace, config=cfg)
    assert rendered.format == "svg"
    assert rendered.mime_type == "image/svg+xml"
    assert rendered.extension == ".svg"
    assert rendered.width_px is None
    assert rendered.height_px is None
    xml_text = rendered.text

    # No ns0 prefixes emitted.
    assert "ns0:" not in xml_text
    assert 'xmlns="http://www.w3.org/2000/svg"' in xml_text

    root = ET.fromstring(xml_text)
    assert root.tag == f"{{{SVG_NS}}}svg"
    assert root.attrib["role"] == "img"
    assert root.attrib["aria-labelledby"] == "demo-codevis-title"
    assert root.attrib["aria-describedby"] == "demo-codevis-desc"
    assert root.attrib["lang"] == "en"
    assert root.attrib[f"{{{XML_NS}}}lang"] == "en"
    assert root.attrib["data-codevis-palette"] == "default"
    assert "data-codevis-theme" not in root.attrib

    # Outer width/height reflect scale while viewBox preserves user coords.
    vb_parts = [float(p) for p in root.attrib["viewBox"].split()]
    assert len(vb_parts) == 4
    assert float(root.attrib["width"]) == pytest.approx(
        vb_parts[2] * 1.5, abs=0.05
    )
    assert float(root.attrib["height"]) == pytest.approx(
        vb_parts[3] * 1.5, abs=0.05
    )

    # Resolvable <title>, <desc>, and <metadata data-description="1">.
    title_el = root.find(f"{{{SVG_NS}}}title")
    desc_el = root.find(f"{{{SVG_NS}}}desc")
    meta_el = root.find(f"{{{SVG_NS}}}metadata")
    style_el = root.find(f"{{{SVG_NS}}}style")
    assert (
        title_el is not None and title_el.attrib["id"] == "demo-codevis-title"
    )
    assert desc_el is not None and desc_el.attrib["id"] == "demo-codevis-desc"
    assert meta_el is not None and meta_el.attrib["data-description"] == "1"
    meta_json = json.loads(meta_el.text or "")
    assert "sections" in meta_json
    assert any(s["title"] == "Call stack" for s in meta_json["sections"])
    assert any(s["title"] == "Heap" for s in meta_json["sections"])

    # Theme-scoped CSS includes adaptive selectors and print media query.
    assert style_el is not None and style_el.text is not None
    assert '[data-codevis-palette="default"]' in style_el.text
    assert '[data-theme="dark"]' in style_el.text
    assert '[data-theme="auto"]' in style_el.text
    assert "@media print" in style_el.text
    assert ":not(:root) .codevis-canvas" in style_el.text

    # Live <text> uses style for font-variation-settings, never an XML attr,
    # and always emits textLength + spacingAndGlyphs on positive-advance runs.
    text_els = list(root.iter(f"{{{SVG_NS}}}text"))
    assert len(text_els) > 5
    for tel in text_els:
        assert "font-variation-settings" not in tel.attrib
        assert "font-variation-settings:" in tel.attrib.get("style", "")
        assert "white-space:pre" in tel.attrib.get("style", "")
        assert tel.attrib.get(f"{{{XML_NS}}}space") == "preserve"
        if tel.text:
            assert "textLength" in tel.attrib
            assert tel.attrib["lengthAdjust"] == "spacingAndGlyphs"

    # Shapes carry pointer-events="none".
    for tag in ("rect", "path", "circle", "polygon"):
        for el in root.iter(f"{{{SVG_NS}}}{tag}"):
            assert el.attrib.get("pointer-events") == "none"

    # Optional xmllint --noout verification when available on host.
    xmllint = shutil.which("xmllint")
    if xmllint is not None:
        proc = subprocess.run(
            [xmllint, "--noout", "-"],
            input=xml_text,
            text=True,
            capture_output=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr


def test_svg_handles_nul_control_chars_and_cycles_safely() -> None:
    """XML 1.0 illegal NUL characters are escaped and cycles terminate."""
    raw = {
        "mainClass": "Edge",
        "code": "class Edge {}",
        "steps": [
            {
                "line": 3,
                "method": "main",
                "class": "Edge",
                "callStack": [
                    {
                        "method": "main",
                        "class": "Edge",
                        "line": 3,
                        "callId": 1,
                        "locals": [
                            {
                                "name": "s",
                                "type": "String",
                                "value": {"ref": 1},
                            },
                            {"name": "n", "type": "Node", "value": {"ref": 2}},
                        ],
                    }
                ],
                "heap": {
                    "1": {
                        "id": 1,
                        "kind": "string",
                        "type": "String",
                        "value": "hi\u0000\u0007bye",
                    },
                    "2": {
                        "id": 2,
                        "kind": "object",
                        "type": "Node",
                        "fields": [
                            {
                                "name": "self",
                                "type": "Node",
                                "value": {"ref": 2},
                            }
                        ],
                    },
                },
            }
        ],
    }
    trace = model.parse_modern_trace(raw)
    xml_text = pipeline.render_trace(trace).text
    assert "\x00" not in xml_text
    assert "\x07" not in xml_text
    root = ET.fromstring(xml_text)
    assert root.tag == f"{{{SVG_NS}}}svg"


def test_multistep_svg_shares_viewbox_and_distinct_aria_ids() -> None:
    """Multi-step renders share union viewBox and distinct step-suffixed IDs."""
    trace = _load_fixture("modern_person_087ff44.json")
    svgs = pipeline.render_trace_steps(
        trace,
        all_steps=True,
        config=pipeline.RenderConfig(output=svg.SvgOptions(id_prefix="seq-")),
    )
    assert len(svgs) == len(trace.steps)
    viewboxes = set()
    title_ids = set()
    for idx, doc in enumerate(svgs):
        root = ET.fromstring(doc.text)
        viewboxes.add(root.attrib["viewBox"])
        tid = root.attrib["aria-labelledby"]
        did = root.attrib["aria-describedby"]
        assert tid == f"seq-step-{idx}-codevis-title"
        assert did == f"seq-step-{idx}-codevis-desc"
        title_ids.add(tid)
    assert len(viewboxes) == 1
    assert len(title_ids) == len(svgs)


def test_routed_scene_theme_swap_reuses_layout_and_rejects_typo_mismatch() -> (
    None
):
    """Swapping color theme reuses RoutedScene; typography mismatch raises."""
    trace = _load_fixture("modern_person_087ff44.json")

    layout_calls = 0
    router_calls = 0

    class CountingLayout:
        name = "counting-layout"

        def layout(
            self,
            diagram: measure.MeasuredDiagram,
            *,
            previous: layout_mod.LaidOutDiagram | None = None,
        ) -> layout_mod.LaidOutDiagram:
            nonlocal layout_calls
            layout_calls += 1
            return layout_mod.ROW_PACKING_LAYOUT.layout(
                diagram, previous=previous
            )

    class CountingRouter:
        name = "counting-router"

        def route(
            self, diagram: layout_mod.LaidOutDiagram
        ) -> routing.RoutedDiagram:
            nonlocal router_calls
            router_calls += 1
            return routing.ORTHOGONAL_ROUTER.route(diagram)

    cfg = pipeline.RenderConfig(
        layout=CountingLayout(),
        router=CountingRouter(),
    )
    scene = pipeline.build_routed_scene(trace.steps[-1:], cfg)
    assert layout_calls == 1
    assert router_calls == 1

    svg_default = pipeline.render_scene_step(
        scene, 0, theme="default", options=svg.SvgOptions(color_mode="light")
    ).text
    svg_hc = pipeline.render_scene_step(
        scene,
        0,
        theme="high-contrast",
        options=svg.SvgOptions(color_mode="dark"),
    ).text
    # Neither re-render re-invoked layout or routing.
    assert layout_calls == 1
    assert router_calls == 1
    assert 'data-codevis-palette="default"' in svg_default
    assert 'data-codevis-palette="high-contrast"' in svg_hc

    # Mismatched TypographySpec raises ValidationError cleanly.
    alt_typo = replace(
        themes.default_typography(),
        value_text=replace(
            themes.default_typography().value_text, size_px=18.0
        ),
    )
    bad_theme = themes.ThemeSpec(
        name="custom-big",
        light=themes.DEFAULT_THEME.light,
        dark=themes.DEFAULT_THEME.dark,
        typography=alt_typo,
    )
    with pytest.raises(errors.ValidationError):
        pipeline.render_scene_step(scene, 0, theme=bad_theme)


def test_same_theme_different_color_modes_emit_disjoint_css_selectors() -> None:
    """Light, dark, auto, and adaptive SVGs of one theme never collide in CSS."""
    trace = _load_fixture("modern_person_087ff44.json")
    scene = pipeline.build_routed_scene(trace.steps[-1:])

    s_light = pipeline.render_scene_step(
        scene, 0, theme="default", options=svg.SvgOptions(color_mode="light")
    ).text
    s_dark = pipeline.render_scene_step(
        scene, 0, theme="default", options=svg.SvgOptions(color_mode="dark")
    ).text
    s_auto = pipeline.render_scene_step(
        scene, 0, theme="default", options=svg.SvgOptions(color_mode="auto")
    ).text
    s_adapt = pipeline.render_scene_step(
        scene, 0, theme="default", options=svg.SvgOptions(color_mode="adaptive")
    ).text

    assert (
        '[data-codevis-palette="default"][data-codevis-theme="light"]'
        in s_light
    )
    assert (
        '[data-codevis-palette="default"][data-codevis-theme="dark"]' in s_dark
    )
    assert (
        '[data-codevis-palette="default"][data-codevis-theme="auto"]' in s_auto
    )
    assert (
        '[data-codevis-palette="default"]:not([data-codevis-theme])' in s_adapt
    )
