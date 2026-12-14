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
    assert "362" not in heap  # unreferenced map-key string pruned by default

    # With include_unreachable_heap_objects=True, enum-only filter still drops
    # 322 & 323 while preserving unrelated unreachable map-key string 362.
    prep_keep = model.prepare_step(
        step,
        model.ModelOptions(
            array_orientation="horizontal",
            alternate_array_orientations=True,
            include_unreachable_heap_objects=True,
        ),
    )
    heap_keep = prep_keep.heap_map()
    assert "288" in heap_keep
    assert "322" not in heap_keep
    assert "323" not in heap_keep
    assert "362" in heap_keep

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


def test_unreachable_heap_pruning_args_statics_edges_and_cycles() -> None:
    """Prune unreachable heap objects by default while keeping frame+static roots."""
    # 1. Person fixture: orphan main(String[] args) array pruned by default,
    # preserved on opt-in, and raw parsed Step stays lossless.
    person_raw = (FIXTURES / "modern_person_087ff44.json").read_text(
        encoding="utf-8"
    )
    person_trace = model.parse_modern_trace(person_raw)
    last_step = person_trace.steps[-1]
    raw_ids = set(last_step.heap_map())
    prep_default = model.prepare_step(last_step, model.ModelOptions())
    prep_keep = model.prepare_step(
        last_step,
        model.ModelOptions(include_unreachable_heap_objects=True),
    )
    assert set(prep_keep.heap_map()) == raw_ids
    dropped = raw_ids - set(prep_default.heap_map())
    assert len(dropped) == 1
    dropped_obj = last_step.heap_map()[next(iter(dropped))]
    assert isinstance(dropped_obj, model.ArrayObject)
    assert dropped_obj.type_name == "String[]"

    # 2. Complex fixture with include_enum_static_fields=True keeps static-only
    # enum objects (322, 323, 366) while pruning truly unreachable orphans.
    complex_raw = (FIXTURES / "modern_complex_087ff44.json").read_text(
        encoding="utf-8"
    )
    complex_step = model.parse_modern_trace(complex_raw).steps[-1]
    prep_enum = model.prepare_step(
        complex_step,
        model.ModelOptions(include_enum_static_fields=True),
    )
    enum_heap = prep_enum.heap_map()
    assert {"288", "322", "323", "366"}.issubset(enum_heap)
    assert "362" not in enum_heap

    # 3. Synthetic graph covering static-only root, all 7 heap object variants,
    # reachable cycle/self-loop, detached cycle, dangling ref, and Box->String.
    payload = {
        "mainClass": "GraphDemo",
        "code": "class GraphDemo {}",
        "steps": [
            {
                "line": 12,
                "method": "main",
                "class": "GraphDemo",
                "statics": [
                    {
                        "name": "GraphDemo.CONFIG",
                        "type": "Config",
                        "value": {"ref": 10},
                        "final": True,
                    }
                ],
                "callStack": [
                    {
                        "method": "helper",
                        "class": "GraphDemo",
                        "line": 12,
                        "callId": 1,
                        "this": {"ref": 1},
                        "locals": [
                            {
                                "name": "box",
                                "type": "Box",
                                "value": {"ref": 6},
                            },
                            {
                                "name": "dangling",
                                "type": "Ghost",
                                "value": {"ref": 999},
                            },
                            {
                                "name": "__return__",
                                "type": "Ret",
                                "value": {"ref": 8},
                            },
                        ],
                    }
                ],
                "heap": {
                    # 1 (this) -> 2 (Map) -> 3 (Array) -> 4 (Collection) -> 5 (Fallback) -> 1 (cycle)
                    "1": {
                        "id": 1,
                        "kind": "object",
                        "type": "GraphDemo",
                        "fields": [
                            {"name": "m", "type": "Map", "value": {"ref": 2}},
                            {
                                "name": "self",
                                "type": "GraphDemo",
                                "value": {"ref": 1},
                            },
                        ],
                    },
                    "2": {
                        "id": 2,
                        "kind": "object",
                        "type": "LinkedHashMap",
                        "fields": [
                            {"name": "k", "type": "entry", "value": {"ref": 3}}
                        ],
                    },
                    "3": {
                        "id": 3,
                        "kind": "array",
                        "type": "Object[]",
                        "elements": [{"ref": 4}],
                    },
                    "4": {
                        "id": 4,
                        "kind": "array",
                        "type": "ArrayList",
                        "elements": [{"ref": 5}],
                    },
                    "5": {
                        "id": 5,
                        "kind": "custom_opaque",
                        "type": "Opaque",
                        "fields": [
                            {
                                "name": "back",
                                "type": "GraphDemo",
                                "value": {"ref": 1},
                            }
                        ],
                    },
                    # 6 (Box) -> 7 (String)
                    "6": {
                        "id": 6,
                        "kind": "box",
                        "type": "Holder",
                        "value": {"ref": 7},
                    },
                    "7": {
                        "id": 7,
                        "kind": "string",
                        "type": "String",
                        "value": "boxed-str",
                    },
                    # 8 (__return__)
                    "8": {
                        "id": 8,
                        "kind": "object",
                        "type": "Ret",
                        "fields": [],
                    },
                    # 10 (static-only) -> 11 (String)
                    "10": {
                        "id": 10,
                        "kind": "object",
                        "type": "Config",
                        "fields": [
                            {
                                "name": "label",
                                "type": "String",
                                "value": {"ref": 11},
                            }
                        ],
                    },
                    "11": {
                        "id": 11,
                        "kind": "string",
                        "type": "String",
                        "value": "prod",
                    },
                    # Detached cycle (20 <-> 21) + detached orphan array (22)
                    "20": {
                        "id": 20,
                        "kind": "object",
                        "type": "Leak",
                        "fields": [
                            {
                                "name": "next",
                                "type": "Leak",
                                "value": {"ref": 21},
                            }
                        ],
                    },
                    "21": {
                        "id": 21,
                        "kind": "object",
                        "type": "Leak",
                        "fields": [
                            {
                                "name": "next",
                                "type": "Leak",
                                "value": {"ref": 20},
                            }
                        ],
                    },
                    "22": {
                        "id": 22,
                        "kind": "array",
                        "type": "int[]",
                        "elements": [1, 2],
                    },
                },
            }
        ],
    }
    step = model.parse_modern_trace(payload).steps[0]
    prep = model.prepare_step(
        step,
        model.ModelOptions(array_orientations=(("22", "vertical"),)),
    )
    prep_map = prep.heap_map()
    assert isinstance(prep_map["1"], model.InstanceObject)
    assert isinstance(prep_map["2"], model.MapObject)
    assert isinstance(prep_map["3"], model.ArrayObject)
    assert isinstance(prep_map["4"], model.CollectionObject)
    assert isinstance(prep_map["5"], model.FallbackObject)
    assert isinstance(prep_map["6"], model.BoxObject)
    assert isinstance(prep_map["7"], model.StringObject)
    assert set(prep_map) == {
        "1",
        "2",
        "3",
        "4",
        "5",
        "6",
        "7",
        "8",
        "10",
        "11",
    }
    assert tuple(k for k, _ in prep.heap) == (
        "1",
        "2",
        "3",
        "4",
        "5",
        "6",
        "7",
        "8",
        "10",
        "11",
    )

    # BoxObject -> StringObject rewrites cleanly under compact/inline styles.
    for style in ("compact", "inline"):
        styled = model.prepare_step(
            step, model.ModelOptions(string_style=style)
        )
        s_heap = styled.heap_map()
        assert "7" not in s_heap and "11" not in s_heap
        box_obj = s_heap["6"]
        assert isinstance(box_obj, model.BoxObject)
        if style == "compact":
            assert isinstance(box_obj.value, model.CompactStringRef)
        else:
            assert isinstance(box_obj.value, model.InlineStringValue)


def test_unreachable_heap_empty_stack_multistep_and_cli(
    tmp_path: Path,
) -> None:
    """Empty stacks prune heap; multi-step prunes per step; CLI flag opts in."""
    from pycodevis import cli, pipeline, svg

    # Empty stack + empty statics -> empty heap by default, kept on opt-in.
    empty_payload = {
        "mainClass": "Empty",
        "code": "",
        "steps": [
            {
                "line": 1,
                "callStack": [],
                "heap": {
                    "1": {
                        "id": 1,
                        "kind": "object",
                        "type": "Orphan",
                        "fields": [],
                    }
                },
            }
        ],
    }
    empty_step = model.parse_modern_trace(empty_payload).steps[0]
    assert model.prepare_step(empty_step, model.ModelOptions()).heap == ()
    assert (
        len(
            model.prepare_step(
                empty_step,
                model.ModelOptions(include_unreachable_heap_objects=True),
            ).heap
        )
        == 1
    )

    # Multi-step: object reachable in step 1, dropped in step 2.
    multi_payload = {
        "mainClass": "Multi",
        "code": "",
        "steps": [
            {
                "line": 1,
                "callStack": [
                    {
                        "method": "main",
                        "line": 1,
                        "callId": 1,
                        "locals": [
                            {"name": "a", "type": "A", "value": {"ref": 1}}
                        ],
                    }
                ],
                "heap": {
                    "1": {"id": 1, "kind": "object", "type": "A", "fields": []}
                },
            },
            {
                "line": 2,
                "callStack": [
                    {
                        "method": "main",
                        "line": 2,
                        "callId": 1,
                        "locals": [{"name": "a", "type": "A", "value": None}],
                    }
                ],
                "heap": {
                    "1": {"id": 1, "kind": "object", "type": "A", "fields": []}
                },
            },
        ],
    }
    multi_trace = model.parse_modern_trace(multi_payload)
    scene = pipeline.build_routed_scene(multi_trace.steps)
    step0_desc = svg.describe_step(scene.diagrams[0].laid_out.measured.step)
    step1_desc = svg.describe_step(scene.diagrams[1].laid_out.measured.step)
    assert "A@1" in step0_desc.summary
    assert "A@1" not in step1_desc.summary

    # CLI --include-unreachable-heap-objects restores orphan String[] args.
    fixture = FIXTURES / "modern_person_087ff44.json"
    out_default = tmp_path / "default.svg"
    out_keep = tmp_path / "keep.svg"
    assert cli.main(["render", str(fixture), "-o", str(out_default)]) == 0
    assert (
        cli.main([
            "render",
            str(fixture),
            "--include-unreachable-heap-objects",
            "-o",
            str(out_keep),
        ])
        == 0
    )
    assert "String[]" not in out_default.read_text(encoding="utf-8")
    assert "String[]" in out_keep.read_text(encoding="utf-8")
