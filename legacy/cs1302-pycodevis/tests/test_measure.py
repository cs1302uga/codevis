"""Tests for pure typography-driven box measurement."""

from dataclasses import replace
from pathlib import Path

import pytest

from pycodevis import fonts, measure, model, themes

FIXTURES = Path(__file__).parent / "fixtures"


def _load_fixture_steps(
    filename: str,
    model_opts: model.ModelOptions | None = None,
) -> tuple[model.PreparedStep, ...]:
    trace = model.parse_modern_trace(
        (FIXTURES / filename).read_text(encoding="utf-8")
    )
    opts = model_opts or model.ModelOptions()
    return tuple(model.prepare_step(step, opts) for step in trace.steps)


def test_cross_step_reserved_stack_column_widths() -> None:
    """Stack type and name columns reserve maxima across every measured step."""
    steps = _load_fixture_steps("modern_person_087ff44.json")
    engine = fonts.default_font_engine()
    typo = themes.default_typography()

    diagrams = measure.measure_steps(
        steps, measure.MeasureOptions(include_types=True), typo, engine
    )
    assert len(diagrams) == len(steps)
    type_widths = {d.type_col_width for d in diagrams}
    name_widths = {d.name_col_width for d in diagrams}
    assert len(type_widths) == 1
    assert len(name_widths) == 1
    assert diagrams[0].type_col_width > 0.0
    assert diagrams[0].name_col_width > 0.0

    # Without types, type_col_width collapses to 0.0.
    no_types = measure.measure_steps(
        steps, measure.MeasureOptions(include_types=False), typo, engine
    )
    assert all(d.type_col_width == pytest.approx(0.0) for d in no_types)


def test_dynamic_typography_scales_box_heights() -> None:
    """Larger TypographySpec sizes scale box heights without fixed assumptions."""
    steps = _load_fixture_steps("modern_person_087ff44.json")
    engine = fonts.default_font_engine()
    base_typo = themes.default_typography()
    large_typo = replace(
        base_typo,
        frame_header=replace(base_typo.frame_header, size_px=22.0),
        var_name=replace(base_typo.var_name, size_px=20.0),
        value_text=replace(base_typo.value_text, size_px=20.0),
        heap_header=replace(base_typo.heap_header, size_px=18.0),
    )

    base_diag = measure.measure_steps(
        [steps[-1]], measure.MeasureOptions(), base_typo, engine
    )[0]
    large_diag = measure.measure_steps(
        [steps[-1]], measure.MeasureOptions(), large_typo, engine
    )[0]

    assert large_diag.stack_boxes[0].height > base_diag.stack_boxes[0].height
    assert large_diag.heap_boxes[0].height > base_diag.heap_boxes[0].height


def test_text_memory_labels_suppress_global_connectors_upstream() -> None:
    """text_memory_labels=True emits zero global ports and renders @id text."""
    steps = _load_fixture_steps("modern_complex_087ff44.json")
    engine = fonts.default_font_engine()
    typo = themes.default_typography()

    with_arrows = measure.measure_steps(
        [steps[-1]],
        measure.MeasureOptions(text_memory_labels=False),
        typo,
        engine,
    )[0]
    with_labels = measure.measure_steps(
        [steps[-1]],
        measure.MeasureOptions(text_memory_labels=True),
        typo,
        engine,
    )[0]

    assert len(with_arrows.connectors) > 0
    assert with_labels.connectors == ()
    assert all(
        box.ports == ()
        for box in (*with_labels.stack_boxes, *with_labels.heap_boxes)
    )
    all_texts = [
        run.text
        for box in (*with_labels.stack_boxes, *with_labels.heap_boxes)
        for run in box.texts
    ]
    assert any(t.startswith("@") for t in all_texts)


def test_compact_string_emits_local_arrow_and_extra_width() -> None:
    """Compact string mode keeps strings inline with a short local arrow."""
    steps_default = _load_fixture_steps(
        "modern_person_087ff44.json",
        model.ModelOptions(string_style="default"),
    )
    steps_compact = _load_fixture_steps(
        "modern_person_087ff44.json",
        model.ModelOptions(string_style="compact"),
    )
    engine = fonts.default_font_engine()
    typo = themes.default_typography()

    d_def = measure.measure_steps(
        [steps_default[-1]], measure.MeasureOptions(), typo, engine
    )[0]
    d_cmp = measure.measure_steps(
        [steps_compact[-1]], measure.MeasureOptions(), typo, engine
    )[0]

    local_arrows = [
        arrow
        for box in (*d_cmp.stack_boxes, *d_cmp.heap_boxes)
        for arrow in box.local_arrows
    ]
    assert len(local_arrows) > 0
    assert len(d_cmp.heap_boxes) < len(d_def.heap_boxes)


def test_sans_vs_mono_assignment_and_equalized_value_boxes() -> None:
    """Headers use Recursive Sans (MONO=0); identifiers/values use Mono."""
    steps = _load_fixture_steps("modern_complex_087ff44.json")
    engine = fonts.default_font_engine()
    typo = themes.default_typography()

    diag = measure.measure_steps(
        [steps[-1]], measure.MeasureOptions(), typo, engine
    )[0]

    # Stack frame header is Sans; value-box shapes in a frame have equal width.
    frame = next(b for b in diag.stack_boxes if b.kind == "frame")
    assert dict(frame.texts[0].style.variations).get(
        "MONO", 0.0
    ) == pytest.approx(0.0)
    var_runs = [t for t in frame.texts[1:] if t.style == typo.var_name]
    assert var_runs
    assert all(
        dict(r.style.variations).get("MONO", 0.0) == pytest.approx(1.0)
        for r in var_runs
    )

    value_boxes = [s.rect for s in frame.shapes if s.fill_role == "value"]
    assert value_boxes
    assert len({round(r.width, 3) for r in value_boxes}) == 1
