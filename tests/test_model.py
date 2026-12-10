import json
from pathlib import Path

import pytest

from pycodevis import errors, model

FIXTURES = Path(__file__).parent / "fixtures"


def test_parse_real_087ff44_person_fixture_and_string_styles() -> None:
    raw = (FIXTURES / "modern_person_087ff44.json").read_text(encoding="utf-8")
    trace = model.parse_modern_trace(raw)
    assert len(trace.steps) >= 3
    selected = model.select_steps(trace)
    assert len(selected) == 1
    final_step = selected[0]

    # Default string style retains separate String heap object with UTF-16 len.
    prep_default = model.prepare_step(final_step, model.ModelOptions())
    heap_default = prep_default.heap_map()
    strings = [
        o for o in heap_default.values() if isinstance(o, model.StringObject)
    ]
    assert any(o.raw == "Alice" and o.utf16_len == 5 for o in strings)

    # Compact string style removes String heap objects and preserves target IDs.
    prep_compact = model.prepare_step(
        final_step,
        model.ModelOptions(string_style="compact"),
    )
    assert not any(
        isinstance(o, model.StringObject) for _, o in prep_compact.heap
    )
    frame_locals = {v.name: v.value for v in prep_compact.call_stack[-1].locals}
    assert isinstance(frame_locals["greeting"], model.CompactStringRef)
    assert frame_locals["greeting"].display == '"Alice"'

    # Inline string style puts InlineStringValue directly in slots.
    prep_inline = model.prepare_step(
        final_step,
        model.ModelOptions(string_style="inline"),
    )
    inline_locals = {v.name: v.value for v in prep_inline.call_stack[-1].locals}
    assert isinstance(inline_locals["greeting"], model.InlineStringValue)
    assert inline_locals["greeting"].display == '"Alice"'


def test_real_087ff44_complex_enum_filter_maps_arrays_and_primitives() -> None:
    raw = (FIXTURES / "modern_complex_087ff44.json").read_text(encoding="utf-8")
    trace = model.parse_modern_trace(raw)
    step = model.select_steps(trace)[0]

    # Default: enum $VALUES and Demo$Color.RED/GREEN stripped; Demo.FAVORITE and
    # Demo$Color.customCount preserved; orphaned GREEN (322) & $VALUES (323)
    # pruned while RED (288) and map key string "alice" (362) survive!
    prep = model.prepare_step(
        step,
        model.ModelOptions(
            array_orientation="horizontal",
            alternate_array_orientations=True,
        ),
    )
    static_names = [s.name for s in prep.statics]
    assert "Demo.FAVORITE" in static_names
    assert "Demo$Color.customCount" in static_names
    assert "Demo$Color.$VALUES" not in static_names
    assert "Demo$Color.RED" not in static_names
    assert "Demo$Color.GREEN" not in static_names

    heap = prep.heap_map()
    assert "288" in heap  # RED still referenced by Demo.FAVORITE and local c
    assert "322" not in heap  # GREEN exclusively referenced by stripped enum
    assert "323" not in heap  # $VALUES array exclusively referenced by stripped
    assert "362" in heap  # "alice" unrelated to stripped enum statics survives

    # Maps: both non-empty and empty LinkedHashMap classify as MapObject with
    # literal key strings (never parsed as ObjectRef).
    scores = heap["295"]
    assert isinstance(scores, model.MapObject)
    assert scores.entries[0].key_label == "Reference[ref=362]"
    assert isinstance(scores.entries[0].value, model.ObjectRef)
    empty_map = heap["296"]
    assert isinstance(empty_map, model.MapObject)
    assert empty_map.entries == ()

    # Array vs Collection & alternating orientation: 2D int[][] -> vertical,
    # 1D int[] -> horizontal, ArrayList<Integer> -> CollectionObject.
    grid = heap["291"]
    assert isinstance(grid, model.ArrayObject)
    assert grid.orientation == "vertical"
    row0 = heap["329"]
    assert isinstance(row0, model.ArrayObject)
    assert row0.orientation == "horizontal"
    arr_list = heap["293"]
    assert isinstance(arr_list, model.CollectionObject)

    # Char NUL escaped to XML 1.0-safe literal; NaN confined to SpecialFloatValue
    # so PreparedStep is hashable and equal to itself!
    locals_map = {v.name: v.value for v in prep.call_stack[-1].locals}
    assert isinstance(locals_map["nul"], model.CharValue)
    assert locals_map["nul"].display == "'\\u0000'"
    assert isinstance(locals_map["nan"], model.SpecialFloatValue)
    assert locals_map["nan"].text == "NaN"
    prep2 = model.prepare_step(
        step,
        model.ModelOptions(
            array_orientation="horizontal",
            alternate_array_orientations=True,
        ),
    )
    assert prep == prep2
    assert hash(prep) == hash(prep2)


def test_call_stack_preserves_oldest_to_newest_and_rejects_pytutor() -> None:
    with pytest.raises(errors.TraceParseError):
        model.parse_modern_trace({"code": "", "trace": [{"line": 1}]})

    payload = {
        "format": "modern",
        "code": "",
        "steps": [
            {
                "step": 1,
                "line": 10,
                "callStack": [
                    {
                        "callId": 0,
                        "methodName": "main",
                        "line": 5,
                        "isHighlighted": False,
                        "locals": [
                            {"name": "omittedNull", "type": "Object"},
                            {"name": "flag", "type": "boolean", "value": True},
                            {
                                "name": "negZero",
                                "type": "double",
                                "value": -0.0,
                            },
                        ],
                    },
                    {
                        "callId": 1,
                        "methodName": "helper",
                        "line": 10,
                        "isHighlighted": True,
                        "this": {"ref": 7},
                        "locals": [
                            {
                                "name": "this",
                                "type": "Foo",
                                "value": {"ref": 7},
                            },
                            {"name": "x", "type": "int", "value": 3},
                        ],
                    },
                ],
                "heap": {
                    "7": {
                        "id": 7,
                        "type": "java.lang.Foo",
                        "kind": "object",
                        "fields": [],
                    },
                    "8": {
                        "id": 8,
                        "type": "java.awt.Color",
                        "kind": "color",
                        "value": "#FF0000",
                    },
                },
            }
        ],
    }
    trace = model.parse_modern_trace(json.dumps(payload))
    step = trace.steps[0]
    assert [f.method_name for f in step.call_stack] == ["main", "helper"]
    assert step.call_stack[0].is_highlighted is False
    assert step.call_stack[1].is_highlighted is True
    assert [v.name for v in step.call_stack[1].locals] == ["this", "x"]

    main_locals = {v.name: v.value for v in step.call_stack[0].locals}
    assert isinstance(main_locals["omittedNull"], model.NullValue)
    assert isinstance(main_locals["flag"], model.PrimitiveValue)
    assert main_locals["flag"].display == "true"
    assert isinstance(main_locals["negZero"], model.PrimitiveValue)
    assert main_locals["negZero"].display == "-0.0"

    heap = step.heap_map()
    assert isinstance(heap["8"], model.FallbackObject)
    assert heap["8"].summary == "#FF0000"


def test_utf16_surrogate_safety_and_dot_boundary_prefix_stripping() -> None:
    assert model.utf16_length("A😀") == 3
    assert model.utf16_length("\ud800") == 1
    assert model.format_java_string("a\nb\x00\ud800") == '"a\\nb\\u0000\\ud800"'
    assert (
        model.strip_type_prefixes(
            "my.pkg2.Box<my.pkg.Item, java.lang.String>",
            ("my.pkg", "java.lang."),
        )
        == "my.pkg2.Box<Item, String>"
    )


def test_breakpoints_ordering_and_empty_selection_error() -> None:
    payload = {
        "format": "modern",
        "code": "",
        "breakpoints": {
            "10": {"line": 10, "callStack": []},
            "2": [{"line": 2, "callStack": []}, {"line": 2, "callStack": []}],
        },
    }
    trace = model.parse_modern_trace(payload)
    assert [s.line for s in trace.steps] == [2, 2, 10]
    assert [s.line for s in model.select_steps(trace)] == [10]
    assert [s.line for s in model.select_steps(trace, breakpoints=[2])] == [2]
    assert [
        s.line
        for s in model.select_steps(trace, breakpoints=[2], all_steps=True)
    ] == [2, 2]
    with pytest.raises(errors.TraceParseError):
        model.select_steps(trace, breakpoints=[99])
