"""Tests for swappable layout adapters (row-packing and layered)."""

from pathlib import Path

import pytest

from pycodevis import fonts, layout, measure, model, themes

FIXTURES = Path(__file__).parent / "fixtures"


def _assert_no_box_overlap(laid: layout.LaidOutDiagram) -> None:
    boxes = laid.all_boxes()
    for i, a in enumerate(boxes):
        for b in boxes[i + 1 :]:
            assert not a.bounds.intersects(b.bounds, eps=1e-6), (
                f"Boxes {a.box.id} {a.bounds} and {b.box.id} {b.bounds} overlap"
            )


def _measure_fixture(filename: str) -> tuple[measure.MeasuredDiagram, ...]:
    trace = model.parse_modern_trace(
        (FIXTURES / filename).read_text(encoding="utf-8")
    )
    opts = model.ModelOptions()
    steps = tuple(model.prepare_step(step, opts) for step in trace.steps)
    return measure.measure_steps(
        steps,
        measure.MeasureOptions(),
        themes.default_typography(),
        fonts.default_font_engine(),
    )


def test_layout_registry_lists_both_builtins() -> None:
    """Both row-packing and layered layouts are registered by default."""
    assert layout.list_layouts() == ("layered", "row-packing")
    assert layout.get_layout("row-packing").name == "row-packing"
    assert layout.get_layout("layered").name == "layered"


@pytest.mark.parametrize("adapter_name", ["row-packing", "layered"])
@pytest.mark.parametrize(
    "fixture_name",
    ["modern_person_087ff44.json", "modern_complex_087ff44.json"],
)
def test_layouts_produce_non_overlapping_coordinates(
    adapter_name: str, fixture_name: str
) -> None:
    """Both built-in layouts place all stack and heap boxes without overlap."""
    diagrams = _measure_fixture(fixture_name)
    adapter = layout.get_layout(adapter_name)
    prev: layout.LaidOutDiagram | None = None
    for diag in diagrams:
        laid = adapter.layout(diag, previous=prev)
        _assert_no_box_overlap(laid)
        assert len(laid.stack_boxes) == len(diag.stack_boxes)
        assert len(laid.heap_boxes) == len(diag.heap_boxes)
        if laid.stack_boxes and laid.heap_boxes:
            stack_right = max(b.bounds.right for b in laid.stack_boxes)
            heap_left = min(b.bounds.left for b in laid.heap_boxes)
            assert heap_left > stack_right
        prev = laid


def test_row_packing_warm_start_preserves_existing_rows() -> None:
    """Passing previous layout keeps surviving heap boxes in prior row order."""
    diagrams = _measure_fixture("modern_person_087ff44.json")
    adapter = layout.RowPackingLayout()
    prev: layout.LaidOutDiagram | None = None
    for diag in diagrams:
        laid = adapter.layout(diag, previous=prev)
        _assert_no_box_overlap(laid)
        if prev is not None and prev.heap_rows and laid.heap_rows:
            prev_first_row = set(prev.heap_rows[0])
            curr_ids = {b.box.id for b in laid.heap_boxes}
            surviving = prev_first_row & curr_ids
            if surviving:
                # Surviving items from prior row 0 remain grouped together
                # in the earliest non-empty row.
                assert surviving.issubset(set(laid.heap_rows[0]))
        prev = laid


def test_layered_layout_handles_cycles_self_loops_and_unreachable_nodes() -> (
    None
):
    """Layered layout terminates cleanly on cycles, self-loops, and islands."""
    raw = {
        "mainClass": "CycleDemo",
        "code": "class CycleDemo {}",
        "steps": [
            {
                "line": 10,
                "method": "main",
                "class": "CycleDemo",
                "callStack": [
                    {
                        "method": "main",
                        "class": "CycleDemo",
                        "line": 10,
                        "callId": 1,
                        "locals": [
                            {
                                "name": "a",
                                "type": "Node",
                                "value": {"ref": 1},
                            }
                        ],
                    }
                ],
                "heap": {
                    "1": {
                        "id": 1,
                        "kind": "object",
                        "type": "Node",
                        "fields": [
                            {
                                "name": "next",
                                "type": "Node",
                                "value": {"ref": 2},
                            },
                            {
                                "name": "selfRef",
                                "type": "Node",
                                "value": {"ref": 1},
                            },
                        ],
                    },
                    "2": {
                        "id": 2,
                        "kind": "object",
                        "type": "Node",
                        "fields": [
                            {
                                "name": "next",
                                "type": "Node",
                                "value": {"ref": 1},
                            }
                        ],
                    },
                    "3": {
                        "id": 3,
                        "kind": "object",
                        "type": "Island",
                        "fields": [{"name": "x", "type": "int", "value": 42}],
                    },
                },
            }
        ],
    }
    trace = model.parse_modern_trace(raw)
    step = model.prepare_step(
        trace.steps[0],
        model.ModelOptions(include_unreachable_heap_objects=True),
    )
    diag = measure.measure_steps(
        [step],
        measure.MeasureOptions(),
        themes.default_typography(),
        fonts.default_font_engine(),
    )[0]

    for adapter in (layout.RowPackingLayout(), layout.LayeredLayout()):
        laid = adapter.layout(diag)
        _assert_no_box_overlap(laid)
        bmap = laid.box_map()
        assert {"heap:1", "heap:2", "heap:3"}.issubset(bmap.keys())
